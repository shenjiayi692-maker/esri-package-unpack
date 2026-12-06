"""Tests for esri_unpack.py. Run with:  python -m unittest   or   python -m pytest

Most tests use temporary folders and mocks, so they need neither 7-Zip nor GDAL.
The last test class runs a real end-to-end conversion and is skipped unless
the 7z, ogr2ogr and ogrinfo programs are installed.
"""

import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout, redirect_stderr
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import esri_unpack as eu  # noqa: E402


def make_gdb(path: Path) -> Path:
    """A folder that looks like a file geodatabase (contents do not matter here)."""
    path.mkdir(parents=True)
    (path / "gdb").write_bytes(b"\x05\x00\x00\x00")
    (path / "a00000001.gdbtable").write_bytes(b"")
    return path


def touch(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"")
    return path


class TempDirTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()


class VersionKeyTests(unittest.TestCase):
    def test_not_a_version_folder(self):
        for name in ("commondata", "esriinfo", "data", "v", "p", "x10"):
            self.assertIsNone(eu.version_key(name), name)

    def test_ordering(self):
        names = ["p30", "v10", "v108", "p20", "v101", "v106", "p35"]
        ordered = sorted(names, key=eu.version_key)
        self.assertEqual(ordered, ["v10", "v101", "v106", "v108", "p20", "p30", "p35"])

    def test_case_insensitive(self):
        self.assertEqual(eu.version_key("V101"), eu.version_key("v101"))


class DiscoveryTests(TempDirTest):
    def test_package_layout(self):
        root = self.tmp
        (root / "v10").mkdir()
        (root / "v101").mkdir()
        make_gdb(root / "v10" / "old copy.gdb")  # older version folder: ignored
        make_gdb(root / "p30" / "pro only.gdb")
        make_gdb(root / "commondata" / "my data" / "Roads and Rivers.gdb")
        touch(root / "commondata" / "my data" / "Roads and Rivers.gdb" / "inner.shp")  # inside gdb: ignored
        touch(root / "commondata" / "shapes" / "parcels 2020.shp")
        touch(root / "esriinfo" / "thumbnail.shp")  # outside search roots: ignored

        disc = eu.discover(root)

        self.assertEqual([d.name for d in disc.version_folders], ["v10", "v101", "p30"])
        self.assertEqual(disc.version_folder.name, "p30")
        found = {(s.kind, s.path.name) for s in disc.sources}
        self.assertEqual(found, {
            ("gdb", "Roads and Rivers.gdb"),
            ("gdb", "pro only.gdb"),
            ("shp", "parcels 2020.shp"),
        })

    def test_fallback_searches_whole_tree(self):
        make_gdb(self.tmp / "some folder" / "data.gdb")
        touch(self.tmp / "loose.SHP")
        disc = eu.discover(self.tmp)
        self.assertIsNone(disc.version_folder)
        self.assertEqual({s.path.name for s in disc.sources}, {"data.gdb", "loose.SHP"})

    def test_gdb_folder_as_root(self):
        gdb = make_gdb(self.tmp / "Only.gdb")
        disc = eu.discover(gdb)
        self.assertEqual(len(disc.sources), 1)
        self.assertEqual(disc.sources[0].kind, "gdb")

    def test_package_in_subfolder(self):
        # some zips wrap the package contents in one top-level folder
        make_gdb(self.tmp / "wrapper" / "commondata" / "x" / "a.gdb")
        (self.tmp / "wrapper" / "v106").mkdir()
        disc = eu.discover(self.tmp)
        self.assertEqual(disc.version_folder.name, "v106")
        self.assertEqual([s.path.name for s in disc.sources], ["a.gdb"])

    def test_nothing_found(self):
        touch(self.tmp / "readme.txt")
        self.assertEqual(eu.discover(self.tmp).sources, [])


class OgrinfoParsingTests(unittest.TestCase):
    SAMPLE = """INFO: Open of `/x/Test Data.gdb'
      using driver `OpenFileGDB' successful.

Layer name: sample_points
Geometry: Point
Feature Count: 2
Extent: (1.0, 2.0) - (3.0, 4.0)
Layer SRS WKT:
PROJCRS["WGS 84 / Pseudo-Mercator",
    BASEGEOGCRS["WGS 84",
FID Column = OBJECTID

Layer name: lookup table
Geometry: None
Feature Count: 7
"""

    def test_parse(self):
        layers = eu.parse_ogrinfo_summary(self.SAMPLE)
        self.assertEqual([l.name for l in layers], ["sample_points", "lookup table"])
        self.assertEqual(layers[0].geometry, "Point")
        self.assertEqual(layers[0].feature_count, 2)
        self.assertEqual(layers[0].crs, "WGS 84 / Pseudo-Mercator")
        self.assertTrue(layers[0].has_geometry)
        self.assertFalse(layers[1].has_geometry)
        self.assertIsNone(layers[1].crs)

    def test_list_layers_without_gdal(self):
        shp = eu.DataSource(Path("/x/parcels 2020.shp"), "shp")
        gdb = eu.DataSource(Path("/x/a.gdb"), "gdb")
        self.assertEqual([l.name for l in eu.list_layers(shp, None)], ["parcels 2020"])
        self.assertEqual(eu.list_layers(gdb, None), [])

    def test_list_layers_calls_ogrinfo(self):
        src = eu.DataSource(Path("/data/My Data.gdb"), "gdb")
        done = subprocess.CompletedProcess([], 0, stdout=self.SAMPLE, stderr="")
        with mock.patch.object(eu.subprocess, "run", return_value=done) as run:
            layers = eu.list_layers(src, "ogrinfo")
        self.assertEqual(run.call_args[0][0], ["ogrinfo", "-ro", "-so", "-al", "/data/My Data.gdb"])
        self.assertEqual(len(layers), 2)


class CommandTests(unittest.TestCase):
    src = Path("/data/my data/Test Data.gdb")

    def test_geojson_and_kml_reproject(self):
        for fmt in ("geojson", "kml"):
            cmd = eu.build_ogr2ogr_command("ogr2ogr", self.src, "roads", Path("/o/roads.x"), fmt)
            i = cmd.index("-t_srs")
            self.assertEqual(cmd[i + 1], "EPSG:4326", fmt)

    def test_other_formats_keep_crs(self):
        for fmt in ("shp", "gpkg", "csv"):
            cmd = eu.build_ogr2ogr_command("ogr2ogr", self.src, "roads", Path("/o/roads.x"), fmt)
            self.assertNotIn("-t_srs", cmd, fmt)

    def test_drivers_and_argument_order(self):
        out = Path("/out dir/my roads.shp")
        cmd = eu.build_ogr2ogr_command("/usr/bin/ogr2ogr", self.src, "my roads", out, "shp")
        self.assertEqual(cmd[:3], ["/usr/bin/ogr2ogr", "-f", "ESRI Shapefile"])
        # paths and layer names with spaces stay single arguments; no shell involved
        self.assertEqual(cmd[-3:], [str(out), str(self.src), "my roads"])
        self.assertIn("ENCODING=UTF-8", cmd)
        csv = eu.build_ogr2ogr_command("ogr2ogr", self.src, "t", Path("/o/t.csv"), "csv")
        self.assertIn("GEOMETRY=AS_WKT", csv)
        self.assertEqual(csv[2], "CSV")

    def test_safe_name(self):
        self.assertEqual(eu.safe_name("Roads and Rivers"), "Roads_and_Rivers")
        self.assertEqual(eu.safe_name("a/b\\c:d"), "a_b_c_d")
        self.assertEqual(eu.safe_name("..."), "layer")
        self.assertEqual(eu.safe_name("道路"), "道路")

    def test_plan_outputs_unique_names_and_skips(self):
        a = eu.DataSource(Path("/x/first.gdb"), "gdb",
                          [eu.Layer("roads", "Line String"), eu.Layer("codes", "None")])
        b = eu.DataSource(Path("/x/second.gdb"), "gdb", [eu.Layer("roads", "Line String")])
        c = eu.DataSource(Path("/x/second/roads.shp"), "shp", [eu.Layer("roads")])
        stems = [stem for _s, _l, stem in eu.plan_outputs([a, b, c], "gpkg")]
        self.assertEqual(stems, ["roads", "codes", "second_roads", "roads_roads"])
        kml = [stem for _s, _l, stem in eu.plan_outputs([a], "kml")]
        self.assertEqual(kml, ["roads"])  # table without geometry skipped

    def test_convert_runs_one_command_per_layer(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "out folder"
            src = eu.DataSource(Path("/x/a.gdb"), "gdb", [eu.Layer("roads", "Line String"),
                                                          eu.Layer("wells", "Point")])

            def fake_run(cmd, **kwargs):
                Path(cmd[cmd.index("-nln") + 2]).write_text("{}")
                return subprocess.CompletedProcess(cmd, 0, "", "")

            with mock.patch.object(eu.subprocess, "run", side_effect=fake_run) as run, \
                    redirect_stdout(io.StringIO()):
                ok, failed = eu.convert([src], out, "geojson", "ogr2ogr")
            self.assertEqual((ok, failed), (2, 0))
            self.assertEqual(run.call_count, 2)
            self.assertTrue((out / "roads.geojson").exists())


class ExtractionTests(TempDirTest):
    def test_zipped_gdb(self):
        archive = self.tmp / "zipped gdb.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("My Data.gdb/gdb", b"x")
            zf.writestr("My Data.gdb/a00000001.gdbtable", b"x")
        dest = self.tmp / "out"
        self.assertEqual(eu.extract_archive(archive, dest), "zipfile")
        self.assertEqual([s.path.name for s in eu.discover(dest).sources], ["My Data.gdb"])

    def _fake_7z(self, name="Layer Package.lpk"):
        path = self.tmp / name
        path.write_bytes(eu.SEVEN_ZIP_SIGNATURE + b"\x00" * 26)
        return path

    def test_uses_7z_binary(self):
        archive = self._fake_7z()
        dest = self.tmp / "dest dir"
        done = subprocess.CompletedProcess([], 0, stdout="Everything is Ok", stderr=None)
        with mock.patch.object(eu.subprocess, "run", return_value=done) as run:
            method = eu.extract_archive(archive, dest, seven_zip="/usr/bin/7z")
        self.assertEqual(method, "7z")
        self.assertEqual(run.call_args[0][0], ["/usr/bin/7z", "x", "-y", f"-o{dest}", str(archive)])

    def test_7z_failure_is_reported(self):
        archive = self._fake_7z()
        bad = subprocess.CompletedProcess([], 2, stdout="ERROR: Data Error", stderr=None)
        with mock.patch.object(eu.subprocess, "run", return_value=bad):
            with self.assertRaises(eu.UnpackError) as ctx:
                eu.extract_archive(archive, self.tmp / "d", seven_zip="7z")
        self.assertIn("Data Error", str(ctx.exception))

    def test_missing_7z_and_py7zr(self):
        archive = self._fake_7z()
        with mock.patch.object(eu, "find_7z", return_value=None):
            with self.assertRaises(eu.UnpackError) as ctx:
                eu.extract_archive(archive, self.tmp / "d", use_py7zr=False)
        self.assertEqual(ctx.exception.exit_code, 2)
        self.assertIn("pip install py7zr", str(ctx.exception))
        self.assertIn("brew install", str(ctx.exception))

    def test_not_an_archive(self):
        bogus = self.tmp / "broken.lpk"
        bogus.write_text("<html>download page</html>")
        with self.assertRaises(eu.UnpackError):
            eu.extract_archive(bogus, self.tmp / "d")


class CliTests(TempDirTest):
    def _zip(self):
        archive = self.tmp / "My Package.zip"
        with zipfile.ZipFile(archive, "w") as zf:
            zf.writestr("commondata/x/Data.gdb/gdb", b"x")
            zf.writestr("v106/layer.lyr", b"x")
        return archive

    def test_without_gdal_keeps_extracted_files_and_explains(self):
        archive = self._zip()
        out = self.tmp / "out"
        buf = io.StringIO()
        with mock.patch.object(eu, "find_tool", return_value=None), redirect_stdout(buf):
            code = eu.main([str(archive), "-o", str(out)])
        self.assertEqual(code, 2)
        self.assertTrue((out / "extracted" / "commondata" / "x" / "Data.gdb").is_dir())
        text = buf.getvalue()
        self.assertIn("newest: v106", text)
        self.assertIn("brew install gdal", text)

    def test_list_mode_does_not_write_output(self):
        archive = self._zip()
        with mock.patch.object(eu, "find_tool", return_value=None), redirect_stdout(io.StringIO()):
            code = eu.main([str(archive), "--list"])
        self.assertEqual(code, 0)
        self.assertFalse((self.tmp / "My_Package_out").exists())

    def test_missing_input(self):
        with redirect_stderr(io.StringIO()):
            self.assertEqual(eu.main([str(self.tmp / "nope.lpk")]), 1)


HAVE_TOOLS = all(shutil.which(t) for t in ("7z", "ogr2ogr", "ogrinfo"))


@unittest.skipUnless(HAVE_TOOLS, "needs 7z, ogr2ogr and ogrinfo on PATH")
class EndToEndTests(TempDirTest):
    """Builds a real file geodatabase, packs it like an .lpkx and converts it."""

    def test_real_package(self):
        build = self.tmp / "build"
        gdb = build / "commondata" / "my data" / "Test Data.gdb"
        gdb.parent.mkdir(parents=True)
        (build / "p30").mkdir()
        (build / "p30" / "layer.lyrx").write_text("{}")
        pts = self.tmp / "pts.geojson"
        pts.write_text(json.dumps({
            "type": "FeatureCollection",
            "crs": {"type": "name", "properties": {"name": "urn:ogc:def:crs:EPSG::3857"}},
            "features": [{"type": "Feature", "properties": {"name": "A"},
                          "geometry": {"type": "Point", "coordinates": [13358338.9, 3503549.8]}}],
        }))
        subprocess.run(["ogr2ogr", "-f", "OpenFileGDB", str(gdb), str(pts), "-nln", "wells"],
                       check=True, capture_output=True)
        package = self.tmp / "Real Package.lpkx"
        subprocess.run(["7z", "a", "-t7z", str(package), "."], cwd=build, check=True, capture_output=True)

        out = self.tmp / "result folder"
        with redirect_stdout(io.StringIO()):
            code = eu.main([str(package), "-f", "geojson", "-o", str(out)])
        self.assertEqual(code, 0)
        data = json.loads((out / "wells.geojson").read_text())
        lon, lat = data["features"][0]["geometry"]["coordinates"]
        self.assertAlmostEqual(lon, 120.0, places=4)
        self.assertAlmostEqual(lat, 30.0, places=4)


if __name__ == "__main__":
    unittest.main()
