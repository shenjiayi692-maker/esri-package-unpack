#!/usr/bin/env python3
"""esri_unpack.py - unpack Esri layer/map packages and convert the vector data inside.

Supported inputs:
  .lpk .lpkx .mpk .mpkx   Esri layer and map packages (7-Zip archives)
  .zip                    a zipped file geodatabase (.gdb folder inside)
  a folder                an already-extracted package or a .gdb folder

What it does:
  1. Extracts the archive (7-Zip binary if found, otherwise the py7zr module;
     plain zip files use Python's zipfile module).
  2. Finds the newest version folder (v10, v101 ... v108, p20, p30 ...), the
     commondata folder, every .gdb folder and every loose .shp file.
  3. Lists the layers, and - if GDAL's ogr2ogr is on PATH - converts every
     vector layer to Shapefile, GeoPackage, GeoJSON, KML or CSV.
     GeoJSON and KML are reprojected to WGS 84 (EPSG:4326).

Requires Python 3.9+ and only the standard library. Optional: py7zr
(pip install py7zr) when no 7-Zip program is installed.

This project is not affiliated with or endorsed by Esri.
License: MIT.
"""

from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

__version__ = "0.1.0"

PACKAGE_EXTENSIONS = {".lpk", ".lpkx", ".mpk", ".mpkx"}
SEVEN_ZIP_SIGNATURE = b"7z\xbc\xaf\x27\x1c"
SEVEN_ZIP_NAMES = ("7z", "7zz", "7za", "7zr")

# format key -> (GDAL driver, file extension, needs WGS 84, extra ogr2ogr args)
FORMATS: Dict[str, Tuple[str, str, bool, Tuple[str, ...]]] = {
    "shp": ("ESRI Shapefile", ".shp", False, ("-lco", "ENCODING=UTF-8", "-nlt", "CONVERT_TO_LINEAR")),
    "gpkg": ("GPKG", ".gpkg", False, ()),
    "geojson": ("GeoJSON", ".geojson", True, ("-lco", "RFC7946=YES", "-nlt", "CONVERT_TO_LINEAR")),
    "kml": ("KML", ".kml", True, ("-nlt", "CONVERT_TO_LINEAR")),
    "csv": ("CSV", ".csv", False, ("-lco", "GEOMETRY=AS_WKT")),
}
# Formats that cannot hold a table without geometry in a useful way.
SKIP_NO_GEOMETRY = {"kml", "geojson"}

INSTALL_HINTS_7Z = """\
No 7-Zip program (7z / 7zz / 7za) was found, and the Python module py7zr is not installed.
Install one of them:
  Any system : pip install py7zr
  Windows    : install 7-Zip from https://www.7-zip.org/ and add
               "C:\\Program Files\\7-Zip" to your PATH
  macOS      : brew install sevenzip      (or: brew install p7zip)
  Linux      : sudo apt install p7zip-full   (Debian/Ubuntu)
               sudo dnf install p7zip p7zip-plugins   (Fedora)"""

INSTALL_HINTS_GDAL = """\
GDAL's ogr2ogr / ogrinfo were not found on PATH.
Install GDAL, or point --gdal-dir at the folder that contains ogr2ogr:
  Windows : install QGIS (https://qgis.org) and run this script from the
            "OSGeo4W Shell", or: conda install -c conda-forge gdal
  macOS   : brew install gdal
            (QGIS also ships it: --gdal-dir /Applications/QGIS.app/Contents/MacOS/bin)
  Linux   : sudo apt install gdal-bin   (Debian/Ubuntu)
            sudo dnf install gdal       (Fedora)"""


class UnpackError(Exception):
    """Problem the user can fix (bad input, missing tool)."""

    def __init__(self, message: str, exit_code: int = 1):
        super().__init__(message)
        self.exit_code = exit_code


@dataclass
class Layer:
    name: str
    geometry: Optional[str] = None  # None = unknown, "None" = table without geometry
    feature_count: Optional[int] = None
    crs: Optional[str] = None

    @property
    def has_geometry(self) -> bool:
        return self.geometry is None or self.geometry.strip().lower() not in ("none", "")


@dataclass
class DataSource:
    path: Path
    kind: str  # "gdb" or "shp"
    layers: List[Layer] = field(default_factory=list)


@dataclass
class Discovery:
    root: Path
    version_folder: Optional[Path]
    version_folders: List[Path]
    sources: List[DataSource]


# --------------------------------------------------------------------------- tools


def find_tool(names: Sequence[str], extra_dir: Optional[str] = None) -> Optional[str]:
    """Return the full path of the first program found, or None."""
    for name in names:
        if extra_dir:
            found = shutil.which(name, path=extra_dir)
            if found:
                return found
        found = shutil.which(name)
        if found:
            return found
    return None


def find_7z() -> Optional[str]:
    return find_tool(SEVEN_ZIP_NAMES)


def have_py7zr() -> bool:
    try:
        import py7zr  # noqa: F401
    except ImportError:
        return False
    return True


# --------------------------------------------------------------------------- extraction


def is_7z_file(path: Path) -> bool:
    with open(path, "rb") as fh:
        return fh.read(6) == SEVEN_ZIP_SIGNATURE


def _check_inside(dest: Path) -> None:
    """Refuse archives that wrote outside the destination (path traversal)."""
    dest_real = dest.resolve()
    for p in dest.rglob("*"):
        try:
            p.resolve().relative_to(dest_real)
        except ValueError:
            raise UnpackError(f"Archive entry points outside the output folder: {p}")


def extract_archive(archive: Path, dest: Path, seven_zip: Optional[str] = None,
                    use_py7zr: Optional[bool] = None) -> str:
    """Extract archive into dest. Returns the method used ("zipfile", "7z", "py7zr")."""
    dest.mkdir(parents=True, exist_ok=True)

    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as zf:
            zf.extractall(dest)  # zipfile strips ".." and absolute paths itself
        return "zipfile"

    if not is_7z_file(archive):
        raise UnpackError(
            f"{archive.name} is neither a 7-Zip nor a zip archive. "
            "Is the download complete? Tile packages (.tpk/.vtpk) and other formats are not supported."
        )

    if seven_zip is None:
        seven_zip = find_7z()
    if seven_zip:
        cmd = [seven_zip, "x", "-y", f"-o{dest}", str(archive)]
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        if proc.returncode != 0:
            raise UnpackError(f"7-Zip failed to extract {archive.name}:\n{proc.stdout.strip()}")
        _check_inside(dest)
        return "7z"

    if use_py7zr is None:
        use_py7zr = have_py7zr()
    if use_py7zr:
        import py7zr

        with py7zr.SevenZipFile(archive, mode="r") as zf:
            zf.extractall(path=dest)
        _check_inside(dest)
        return "py7zr"

    raise UnpackError(INSTALL_HINTS_7Z, exit_code=2)


# --------------------------------------------------------------------------- discovery

_VERSION_RE = re.compile(r"^([vp])(\d+)x?$", re.IGNORECASE)


def version_key(name: str) -> Optional[Tuple[int, float]]:
    """Sort key for package version folders, or None if name is not one.

    v10, v101 ... v108 are ArcMap/ArcGIS Desktop 10.x folders; p20, p30 ...
    are ArcGIS Pro folders and rank above every v folder.
    v10 -> 10.0, v101 -> 10.1, v1081 -> 10.81; p20 -> 2.0, p30 -> 3.0.
    """
    m = _VERSION_RE.match(name)
    if not m:
        return None
    prefix, digits = m.group(1).lower(), m.group(2)
    if prefix == "p":
        number = float(digits[0] + "." + (digits[1:] or "0"))
        return (1, number)
    number = float(digits[:2] + "." + (digits[2:] or "0")) if len(digits) >= 2 else float(digits)
    return (0, number)


def find_version_folders(root: Path) -> List[Path]:
    """Version folders directly in root (or one level down), oldest first."""
    candidates = []
    for base in [root] + [d for d in sorted(root.iterdir()) if d.is_dir()]:
        for d in sorted(base.iterdir()):
            if d.is_dir() and version_key(d.name) is not None:
                candidates.append(d)
        if candidates:
            break
    return sorted(candidates, key=lambda d: version_key(d.name))


def is_gdb_folder(path: Path) -> bool:
    return path.is_dir() and path.suffix.lower() == ".gdb"


def _walk_sources(base: Path, found: Dict[Path, DataSource]) -> None:
    if is_gdb_folder(base):
        found.setdefault(base.resolve(), DataSource(base, "gdb"))
        return
    for dirpath, dirnames, filenames in os.walk(base):
        here = Path(dirpath)
        keep = []
        for d in sorted(dirnames):
            p = here / d
            if is_gdb_folder(p):
                found.setdefault(p.resolve(), DataSource(p, "gdb"))
            else:
                keep.append(d)
        dirnames[:] = keep  # do not walk into .gdb folders
        for f in sorted(filenames):
            if f.lower().endswith(".shp"):
                p = here / f
                found.setdefault(p.resolve(), DataSource(p, "shp"))


def discover(root: Path) -> Discovery:
    """Find the data inside an extracted package (or any folder).

    Data is looked for in "commondata" and in the newest version folder. If
    nothing is found there, the whole tree is searched.
    """
    root = Path(root)
    versions = find_version_folders(root) if root.is_dir() and not is_gdb_folder(root) else []
    newest = versions[-1] if versions else None

    search_roots: List[Path] = []
    if not is_gdb_folder(root) and root.is_dir():
        for d in root.rglob("*"):
            if d.is_dir() and d.name.lower() == "commondata":
                search_roots.append(d)
    if newest is not None:
        search_roots.append(newest)

    found: Dict[Path, DataSource] = {}
    for base in search_roots:
        _walk_sources(base, found)
    if not found:
        _walk_sources(root, found)

    sources = sorted(found.values(), key=lambda s: (s.kind, str(s.path).lower()))
    return Discovery(root=root, version_folder=newest, version_folders=versions, sources=sources)


# --------------------------------------------------------------------------- layers


def parse_ogrinfo_summary(text: str) -> List[Layer]:
    """Parse the output of `ogrinfo -ro -so -al <source>`."""
    layers: List[Layer] = []
    current: Optional[Layer] = None
    crs_lines: List[str] = []
    for line in text.splitlines():
        if line.startswith("Layer name:"):
            current = Layer(name=line.split(":", 1)[1].strip())
            layers.append(current)
            crs_lines = []
        elif current is None:
            continue
        elif line.startswith("Geometry:"):
            current.geometry = line.split(":", 1)[1].strip()
        elif line.startswith("Feature Count:"):
            try:
                current.feature_count = int(line.split(":", 1)[1].strip())
            except ValueError:
                pass
        elif current.crs is None and re.match(r'^\s*(PROJCRS|GEOGCRS|PROJCS|GEOGCS|COMPOUNDCRS)\["', line):
            current.crs = re.match(r'^\s*\w+\["([^"]*)"', line).group(1)
    return layers


def list_layers(source: DataSource, ogrinfo: Optional[str]) -> List[Layer]:
    if ogrinfo:
        proc = subprocess.run([ogrinfo, "-ro", "-so", "-al", str(source.path)],
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                              encoding="utf-8", errors="replace")
        if proc.returncode == 0:
            return parse_ogrinfo_summary(proc.stdout)
        print(f"  ! ogrinfo could not read {source.path.name}: {proc.stderr.strip()}", file=sys.stderr)
        return []
    if source.kind == "shp":
        return [Layer(name=source.path.stem)]
    return []  # layers inside a .gdb need GDAL


# --------------------------------------------------------------------------- conversion


def safe_name(name: str) -> str:
    cleaned = re.sub(r"[^\w.-]+", "_", name, flags=re.UNICODE).strip("._")
    return cleaned or "layer"


def plan_outputs(sources: Sequence[DataSource], fmt: str) -> List[Tuple[DataSource, Layer, str]]:
    """Choose a unique output file stem for every layer."""
    plan: List[Tuple[DataSource, Layer, str]] = []
    used = set()
    for src in sources:
        for layer in src.layers:
            if fmt in SKIP_NO_GEOMETRY and not layer.has_geometry:
                continue
            stem = safe_name(layer.name)
            if stem.lower() in used:
                stem = safe_name(f"{src.path.stem}_{layer.name}")
            base, n = stem, 2
            while stem.lower() in used:
                stem = f"{base}_{n}"
                n += 1
            used.add(stem.lower())
            plan.append((src, layer, stem))
    return plan


def build_ogr2ogr_command(ogr2ogr: str, source: Path, layer: str, out_file: Path, fmt: str) -> List[str]:
    driver, _ext, to_wgs84, extra = FORMATS[fmt]
    cmd = [ogr2ogr, "-f", driver, "-overwrite"]
    if to_wgs84:
        cmd += ["-t_srs", "EPSG:4326"]
    cmd += list(extra)
    cmd += ["-nln", out_file.stem, str(out_file), str(source), layer]
    return cmd


def convert(sources: Sequence[DataSource], out_dir: Path, fmt: str, ogr2ogr: str) -> Tuple[int, int]:
    out_dir.mkdir(parents=True, exist_ok=True)
    ok = failed = 0
    ext = FORMATS[fmt][1]
    skipped = [(s, l) for s in sources for l in s.layers if fmt in SKIP_NO_GEOMETRY and not l.has_geometry]
    for src, layer in skipped:
        print(f"  - skipped {layer.name}: table without geometry (use csv or gpkg for tables)")
    for src, layer, stem in plan_outputs(sources, fmt):
        out_file = out_dir / f"{stem}{ext}"
        cmd = build_ogr2ogr_command(ogr2ogr, src.path, layer.name, out_file, fmt)
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                              encoding="utf-8", errors="replace")
        # a table without geometry written as "shapefile" is only a .dbf
        written = out_file.exists() or (fmt == "shp" and out_file.with_suffix(".dbf").exists())
        if proc.returncode == 0 and written:
            ok += 1
            shown = out_file if out_file.exists() else out_file.with_suffix(".dbf")
            print(f"  + {layer.name} -> {shown}")
        else:
            failed += 1
            print(f"  ! {layer.name} failed: {proc.stderr.strip() or 'no output written'}", file=sys.stderr)
    return ok, failed


# --------------------------------------------------------------------------- CLI


def describe(disc: Discovery) -> None:
    if disc.version_folders:
        names = ", ".join(d.name for d in disc.version_folders)
        print(f"Version folders: {names} (newest: {disc.version_folder.name})")
    if not disc.sources:
        print("No .gdb folders or .shp files found.")
        return
    for src in disc.sources:
        rel = src.path.relative_to(disc.root) if disc.root in src.path.parents else src.path
        print(f"\n{src.kind.upper()}: {rel}")
        if not src.layers:
            hint = " (install GDAL to list layers inside a .gdb)" if src.kind == "gdb" else ""
            print(f"  (no layers listed){hint}")
        for layer in src.layers:
            bits = [layer.geometry or "unknown geometry"]
            if layer.feature_count is not None:
                bits.append(f"{layer.feature_count} features")
            if layer.crs:
                bits.append(layer.crs)
            print(f"  - {layer.name}  [{'; '.join(bits)}]")


def _prog_name() -> str:
    """'esri-unpack' when installed with pip, 'esri_unpack.py' when run as a script."""
    name = os.path.basename(sys.argv[0]) if sys.argv and sys.argv[0] else ""
    return "esri-unpack" if name.startswith("esri-unpack") else "esri_unpack.py"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog=_prog_name(),
        description="Unpack Esri .lpk/.lpkx/.mpk/.mpkx packages or a zipped .gdb and convert "
                    "the vector layers with GDAL. Not affiliated with Esri.",
    )
    p.add_argument("input", help="package file, zipped .gdb, or an already-extracted folder")
    p.add_argument("-f", "--format", choices=sorted(FORMATS), default="gpkg",
                   help="output format (default: gpkg)")
    p.add_argument("-o", "--output", help="output folder (default: <input name>_out next to the input)")
    p.add_argument("--list", action="store_true", help="only list the layers, convert nothing")
    p.add_argument("--keep-extracted", action="store_true",
                   help="keep the extracted package in <output>/extracted")
    p.add_argument("--gdal-dir", help="folder that contains ogr2ogr/ogrinfo if they are not on PATH")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def run(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    src = Path(args.input).expanduser()
    if not src.exists():
        raise UnpackError(f"Not found: {src}")

    out_dir = Path(args.output).expanduser() if args.output else src.parent / f"{safe_name(src.stem)}_out"
    ogr2ogr = find_tool(["ogr2ogr"], args.gdal_dir)
    ogrinfo = find_tool(["ogrinfo"], args.gdal_dir)

    tmp: Optional[tempfile.TemporaryDirectory] = None
    try:
        if src.is_dir():
            root = src
        else:
            if src.suffix.lower() not in PACKAGE_EXTENSIONS | {".zip"}:
                print(f"Note: unexpected extension {src.suffix!r}; trying anyway.")
            keep = args.keep_extracted or (not args.list and not ogr2ogr)
            if keep:
                root = out_dir / "extracted"
            else:
                tmp = tempfile.TemporaryDirectory(prefix="esri_unpack_")
                root = Path(tmp.name)
            method = extract_archive(src, root)
            print(f"Extracted {src.name} with {method}" + (f" to {root}" if keep else ""))

        disc = discover(root)
        for s in disc.sources:
            s.layers = list_layers(s, ogrinfo)
        describe(disc)

        if not disc.sources:
            return 1
        if args.list:
            if not ogrinfo:
                print("\n" + INSTALL_HINTS_GDAL)
            return 0
        if not ogr2ogr:
            print("\nCannot convert: " + INSTALL_HINTS_GDAL)
            print(f"\nThe extracted files are in: {root}\n"
                  "You can also drag the .gdb folder into QGIS (it opens without GDAL tools on PATH).")
            return 2

        print(f"\nConverting to {args.format} in {out_dir}")
        ok, failed = convert(disc.sources, out_dir, args.format, ogr2ogr)
        print(f"\nDone: {ok} layer(s) written, {failed} failed.")
        return 0 if failed == 0 and ok > 0 else 1
    finally:
        if tmp is not None:
            tmp.cleanup()


def main(argv: Optional[Sequence[str]] = None) -> int:
    try:
        return run(argv)
    except UnpackError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return exc.exit_code
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
