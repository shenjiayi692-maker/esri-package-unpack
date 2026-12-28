"""Unpack .lpk/.lpkx/.mpk/.mpkx files and find the data inside. No QGIS GUI code here.

Layer and map packages are 7-Zip archives (some are plain zip files) with the data in
"commondata" or in a version folder such as "v108" or "p30".
"""

import os
import re
import shutil
import subprocess  # nosec B404 - only fixed programs are run, never through a shell
import sys
import tempfile
import zipfile
from pathlib import Path

PACKAGE_SUFFIXES = (".lpk", ".lpkx", ".mpk", ".mpkx")
RASTER_SUFFIXES = (".tif", ".tiff", ".img", ".jp2")
STYLE_SUFFIXES = (".lyr", ".lyrx", ".mxd", ".mapx")
SEVEN_ZIP_SIGNATURE = b"7z\xbc\xaf\x27\x1c"

NO_EXTRACTOR = (
    "No program that can unpack 7-Zip archives was found. Install 7-Zip "
    "(Windows: https://www.7-zip.org, macOS: brew install sevenzip, "
    "Linux: package 7zip or p7zip-full), then try again."
)


class UnpackError(Exception):
    """A problem to show to the user as it is."""


# ------------------------------------------------------------------ extraction


def is_package(path):
    return str(path).lower().endswith(PACKAGE_SUFFIXES)


def _run(cmd):
    """Run a program without a console window. Returns (ok, output)."""
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    try:
        proc = subprocess.run(  # nosec B603 - argument list, no shell
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            creationflags=flags,
            check=False,
        )
    except OSError as exc:
        return False, str(exc)
    return proc.returncode == 0, proc.stdout.decode("utf-8", "replace").strip()


def find_7zip():
    for name in ("7z", "7zz", "7za", "7zr"):
        found = shutil.which(name)
        if found:
            return found
    if sys.platform == "win32":
        folders = [os.environ.get(v) for v in ("ProgramFiles", "ProgramW6432", "ProgramFiles(x86)")]
        places = [os.path.join(f, "7-Zip", "7z.exe") for f in folders if f]
    else:  # programs started from the macOS Dock do not see the Homebrew folders
        places = ["/opt/homebrew/bin/7zz", "/usr/local/bin/7zz", "/opt/homebrew/bin/7z", "/usr/local/bin/7z"]
    return next((p for p in places if os.path.isfile(p)), None)


def find_bsdtar():
    """Windows 10+ and macOS ship a tar that is built on libarchive and can read 7-Zip files."""
    candidates = [shutil.which("bsdtar")]
    if sys.platform == "win32":
        candidates.append(os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "tar.exe"))
    else:
        candidates.append("/usr/bin/tar")
    for program in candidates:
        if program and os.path.isfile(program):
            ok, text = _run([program, "--version"])
            if ok and "bsdtar" in text.lower():
                return program
    return None


def _extract_with_7zip(archive, dest):
    program = find_7zip()
    return _run([program, "x", "-y", f"-o{dest}", str(archive)]) if program else None


def _extract_with_bsdtar(archive, dest):
    program = find_bsdtar()
    return _run([program, "-xf", str(archive), "-C", str(dest)]) if program else None


def _extract_with_gdal(archive, dest):
    """GDAL 3.7+ can read 7-Zip files if it was built with libarchive. Slow on big packages."""
    from osgeo import gdal

    if "/vsi7z/" not in gdal.GetFileSystemsPrefixes():
        return None
    root = "/vsi7z/{" + Path(archive).as_posix() + "}"
    entries = gdal.ReadDirRecursive(root)
    if not entries:
        return False, "GDAL could not list the archive"
    base = Path(dest).resolve()
    for entry in entries:
        target = (base / entry).resolve()
        if base != target and base not in target.parents:
            return False, f"Unsafe path in archive: {entry}"
        if entry.endswith("/"):
            target.mkdir(parents=True, exist_ok=True)
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        source = gdal.VSIFOpenL(f"{root}/{entry}", "rb")
        if source is None:
            return False, f"GDAL could not read {entry}"
        try:
            with open(target, "wb") as out:
                while True:
                    chunk = gdal.VSIFReadL(1, 1 << 20, source)
                    if not chunk:
                        break
                    out.write(chunk)
        finally:
            gdal.VSIFCloseL(source)
    return True, ""


EXTRACTORS = {
    "7-Zip": _extract_with_7zip,
    "bsdtar": _extract_with_bsdtar,
    "GDAL": _extract_with_gdal,
}


def _check_inside(dest):
    base = Path(dest).resolve()
    for path in base.rglob("*"):
        if path.is_symlink() and base not in path.resolve().parents:
            raise UnpackError(f"Unsafe link in the package: {path.name}")


def _empty(folder):
    for child in Path(folder).iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child, ignore_errors=True)
        else:
            child.unlink()


def extract(archive, dest, methods=None):
    """Extract into the existing folder dest. Returns the name of the method that worked."""
    archive = Path(archive)
    with open(archive, "rb") as handle:
        signature = handle.read(6)

    if signature != SEVEN_ZIP_SIGNATURE:
        if not zipfile.is_zipfile(archive):
            raise UnpackError(
                f"{archive.name} is not a layer or map package. The download may be incomplete, "
                "or a web page was saved instead of the file."
            )
        with zipfile.ZipFile(archive) as package:
            package.extractall(dest)  # zipfile drops ".." and absolute paths
        return "zip"

    problems = []
    for name in methods or EXTRACTORS:
        result = EXTRACTORS[name](archive, dest)
        if result is None:
            continue
        ok, text = result
        if ok:
            _check_inside(dest)
            return name
        problems.append(f"{name}: {text[-300:]}")
        _empty(dest)
    if problems:
        raise UnpackError(f"{archive.name} could not be unpacked. " + " | ".join(problems))
    raise UnpackError(NO_EXTRACTOR)


def unpack_next_to(archive, parent=None, methods=None):
    """Unpack into "<name>_unpacked" and return that folder.

    A folder left by an earlier run is used again unless the package is newer. The data is
    first written to a temporary folder, so an existing "_unpacked" folder is always complete.
    """
    archive = Path(archive)
    parent = Path(parent) if parent else archive.parent
    number = 1
    while True:
        suffix = "_unpacked" if number == 1 else f"_unpacked_{number}"
        final = parent / f"{archive.stem}{suffix}"
        if not final.exists():
            break
        if final.is_dir() and final.stat().st_mtime >= archive.stat().st_mtime and any(final.iterdir()):
            return final
        number += 1

    work = Path(tempfile.mkdtemp(prefix=".unpacking_", dir=parent))
    try:
        extract(archive, work, methods)
        os.utime(work)
        work.rename(final)
    except BaseException:
        shutil.rmtree(work, ignore_errors=True)
        raise
    os.chmod(final, 0o755)  # nosec B103 - mkdtemp makes it private to the user
    return final


# ------------------------------------------------------------------- discovery

_VERSION = re.compile(r"^([vp])(\d+)x?$", re.IGNORECASE)


def version_key(name):
    """v10 -> (0, 10.0), v108 -> (0, 10.8), p30 -> (1, 3.0); None for other names."""
    match = _VERSION.match(name)
    if not match:
        return None
    kind, digits = match.group(1).lower(), match.group(2)
    whole = 1 if kind == "p" else 2
    return (1 if kind == "p" else 0), float(f"{digits[:whole]}.{digits[whole:] or 0}")


def _data_in(folder):
    if folder.suffix.lower() == ".gdb":
        return [folder]
    found = []
    for here, folders, files in os.walk(folder):
        here = Path(here)
        found += [here / d for d in folders if d.lower().endswith(".gdb")]
        folders[:] = [d for d in folders if not d.lower().endswith(".gdb")]
        found += [here / f for f in files if f.lower().endswith((".shp", ".gpkg") + RASTER_SUFFIXES)]
    return found


def find_data(root):
    """Data sets in "commondata" and the newest version folder, or anywhere if there are none.

    A package holds the same layer saved for several ArcGIS versions. Older version folders
    are skipped, so that the same data is not offered twice.
    """
    root = Path(root)
    folders = [d for d in root.rglob("*") if d.is_dir() and ".gdb" not in str(d.relative_to(root)).lower()]
    versions = sorted((d for d in folders if version_key(d.name)), key=lambda d: version_key(d.name))
    places = [d for d in folders if d.name.lower() == "commondata"] + versions[-1:]
    found = {path for place in places for path in _data_in(place)}
    return sorted(found or _data_in(root), key=lambda p: str(p).lower())


def has_styles(root):
    return any(p.suffix.lower() in STYLE_SUFFIXES for p in Path(root).rglob("*"))
