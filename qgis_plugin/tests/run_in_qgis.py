"""End-to-end test. Run it with a Python that can import qgis (no display needed):

    QT_QPA_PLATFORM=offscreen python qgis_plugin/tests/run_in_qgis.py

It builds small file geodatabases, packs them like real packages with every tool that is
available, and loads them through the plugin. Set REQUIRE to a comma separated list of
extractors (7-Zip, bsdtar, GDAL) that must be present on this machine.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unicodedata
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

from osgeo import gdal, ogr, osr  # noqa: E402
from qgis.core import Qgis, QgsApplication, QgsProject  # noqa: E402
from qgis.gui import QgsMessageBar  # noqa: E402
from qgis.PyQt.QtCore import QCoreApplication  # noqa: E402
from qgis.PyQt.QtWidgets import QMainWindow, QMenu, QToolBar  # noqa: E402

gdal.UseExceptions()
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
app = QgsApplication([], True)
app.initQgis()

import lpk_mpk_loader  # noqa: E402
from lpk_mpk_loader import unpack  # noqa: E402
from lpk_mpk_loader.plugin import PackageLoaderPlugin  # noqa: E402

failures = 0


def check(name, ok, detail=""):
    global failures
    failures += not ok
    print(("PASS " if ok else "FAIL ") + name + (f"  [{detail}]" if detail or not ok else ""), flush=True)


class Iface:
    """The few parts of QgisInterface the plugin uses."""

    def __init__(self):
        self.window = QMainWindow()
        self.bar = QgsMessageBar(self.window)
        self.toolbar, self.menu = QToolBar(self.window), QMenu(self.window)
        self.handlers, self.messages = [], []
        outer = self

        class Bar:
            def pushMessage(self, title, text, level):  # noqa: N802
                outer.messages.append((text, level))
                outer.bar.pushMessage(title, text, level)

        self.recorder = Bar()

    def mainWindow(self):  # noqa: N802
        return self.window

    def messageBar(self):  # noqa: N802
        return self.recorder

    def addToolBarIcon(self, action):  # noqa: N802
        self.toolbar.addAction(action)

    def removeToolBarIcon(self, action):  # noqa: N802
        self.toolbar.removeAction(action)

    def addPluginToVectorMenu(self, name, action):  # noqa: N802
        self.menu.addAction(action)

    def removePluginVectorMenu(self, name, action):  # noqa: N802
        self.menu.removeAction(action)

    def registerCustomDropHandler(self, handler):  # noqa: N802
        self.handlers.append(handler)

    def unregisterCustomDropHandler(self, handler):  # noqa: N802
        self.handlers.remove(handler)


def make_gdb(path, layers):
    srs = osr.SpatialReference()
    srs.ImportFromEPSG(26910)
    data = ogr.GetDriverByName("OpenFileGDB").CreateDataSource(str(path))
    for name, kind, count in layers:
        layer = data.CreateLayer(name, srs if kind != ogr.wkbNone else None, kind)
        layer.CreateField(ogr.FieldDefn("label", ogr.OFTString))
        for i in range(count):
            feature = ogr.Feature(layer.GetLayerDefn())
            feature.SetField("label", f"é {i}")
            if kind == ogr.wkbPoint:
                feature.SetGeometry(ogr.CreateGeometryFromWkt(f"POINT ({500000 + i} 5000000)"))
            elif kind == ogr.wkbMultiPolygon:
                feature.SetGeometry(ogr.CreateGeometryFromWkt(
                    f"MULTIPOLYGON ((({500000 + i * 10} 0,{500008 + i * 10} 0,{500008 + i * 10} 8,{500000 + i * 10} 0)))"))
            layer.CreateFeature(feature)
    data = None


def make_tree(root):
    """Two ArcMap versions of the same layer, data in commondata, one shapefile."""
    (root / "commondata" / "my data").mkdir(parents=True)
    make_gdb(root / "commondata" / "my data" / "Données.gdb",
             [("wells", ogr.wkbPoint, 5), ("parcels", ogr.wkbMultiPolygon, 3), ("owners", ogr.wkbNone, 2)])
    for version in ("v10", "v108"):
        (root / version).mkdir()
        (root / version / "wells.lyr").write_bytes(b"lyr")
        make_gdb(root / version / "extra.gdb", [("extra_" + version, ogr.wkbPoint, 1)])
    (root / "esriinfo").mkdir()
    (root / "esriinfo" / "iteminfo.xml").write_text("<x/>")


def pack(tree, target, tools):
    """Make a real 7-Zip file with 7-Zip or bsdtar."""
    target.unlink(missing_ok=True)
    if tools["7-Zip"]:
        cmd = [tools["7-Zip"], "a", "-t7z", str(target), "."]
    elif tools["bsdtar"]:
        cmd = [tools["bsdtar"], "--format=7zip", "-cf", str(target), "."]
    else:
        return False
    return subprocess.run(cmd, cwd=tree, stdout=subprocess.DEVNULL).returncode == 0


def wait(task):
    end = time.time() + 60
    while task.done is not None and time.time() < end and task in plugin.tasks:
        QCoreApplication.processEvents()
        time.sleep(0.01)
    QCoreApplication.processEvents()


print("QGIS", Qgis.QGIS_VERSION, "GDAL", gdal.VersionInfo("RELEASE_NAME"), sys.platform)
tools = {
    "7-Zip": unpack.find_7zip(),
    "bsdtar": unpack.find_bsdtar(),
    "GDAL": "/vsi7z/" in gdal.GetFileSystemsPrefixes(),
}
print("extractors:", tools)
for name in filter(None, os.environ.get("REQUIRE", "").split(",")):
    check(f"{name} is available", bool(tools[name]))

work = Path(tempfile.mkdtemp(prefix="lpk test é "))
tree = work / "tree"
tree.mkdir()
make_tree(tree)

# ---------------------------------------------------------------- unpacking
check("version order", sorted(["p30", "v108", "v10", "p20", "v101"], key=unpack.version_key)
      == ["v10", "v101", "v108", "p20", "p30"])

package = work / "Wells & parcels.lpk"
packed = pack(tree, package, tools)
check("made a 7-Zip package", packed)


def contents(root):
    """Relative path -> bytes. macOS may write accents in names in decomposed form."""
    return {
        unicodedata.normalize("NFC", p.relative_to(root).as_posix()): p.read_bytes()
        for p in root.rglob("*") if p.is_file()
    }


expected = contents(tree)
for name, present in tools.items():
    if not present:
        print("skip", name)
        continue
    dest = Path(tempfile.mkdtemp(dir=work))
    try:
        used = unpack.extract(package, dest, [name])
        got = contents(dest)
        wrong = sorted(set(got) ^ set(expected)) or [k for k in got if got[k] != expected[k]]
        check(f"unpack with {name}", used == name and not wrong, f"{len(got)} files" + (f", wrong: {wrong[:3]}" if wrong else ""))
    except unpack.UnpackError as exc:
        check(f"unpack with {name}", False, str(exc))

bad = work / "page.lpk"
bad.write_text("<html>")
try:
    unpack.unpack_next_to(bad)
    check("web page saved as .lpk is refused", False)
except unpack.UnpackError as exc:
    check("web page saved as .lpk is refused", "not a layer or map package" in str(exc))
cut = work / "cut.lpk"
cut.write_bytes(package.read_bytes()[:2000])
try:
    unpack.unpack_next_to(cut)
    check("cut-off download is refused", False)
except unpack.UnpackError as exc:
    check("cut-off download is refused", True)
check("nothing left behind after an error",
      not list(work.glob(".unpacking_*")) and not (work / "cut_unpacked").exists())

data = unpack.find_data(tree)
check("newest version folder only", [p.name for p in data] == ["Données.gdb", "extra.gdb"]
      and "v108" in str(data[1]), str([p.name for p in data]))

# --------------------------------------------------------------- the plugin
iface = Iface()
plugin = lpk_mpk_loader.classFactory(iface)
check("classFactory", isinstance(plugin, PackageLoaderPlugin))
plugin.initGui()
check("menu, button and drop handler", len(iface.menu.actions()) == 1 and len(iface.toolbar.actions()) == 1
      and len(iface.handlers) == 1 and not plugin.action.icon().isNull())
handler = iface.handlers[0]
check("other files are left to QGIS", not handler.handleFileDrop(str(work / "x.shp")))

offered = []


def choose_all(sublayers, folder, title):
    from qgis.gui import QgsProviderSublayersDialog
    dialog = QgsProviderSublayersDialog(str(folder), "", title, sublayers, parent=iface.mainWindow())
    dialog.show()
    QCoreApplication.processEvents()
    dialog.grab().save(str(HERE / "dialog.png")) if os.environ.get("SHOT") else None
    selected = dialog.selectedLayers()
    offered.append((len(sublayers), len(selected)))
    dialog.close()
    return selected


plugin.ask_layers = choose_all
check("drop starts", handler.handleFileDrop(str(package)))
wait(plugin.tasks[0])
names = sorted(l.name() for l in QgsProject.instance().mapLayers().values())
counts = {l.name(): l.featureCount() for l in QgsProject.instance().mapLayers().values()}
check("dialog offers every layer once", offered == [(4, 4)], str(offered))
check("layers in the project", len(names) == 4, str(counts))
check("feature counts", sorted(counts.values()) == [1, 2, 3, 5])
wells = next(l for l in QgsProject.instance().mapLayers().values() if "wells" in l.name())
check("CRS and accents survive", wells.crs().authid() == "EPSG:26910"
      and next(wells.getFeatures())["label"] == "é 0", wells.crs().authid())
group = QgsProject.instance().layerTreeRoot().children()[0]
check("layers are in one group", group.name() == "Wells & parcels" and len(group.children()) == 4)
check("message mentions styles", "not applied" in iface.messages[-1][0], iface.messages[-1][0])

before = sorted(p.name for p in work.iterdir())
wait(plugin.open_package(str(package)))
check("second run uses the same folder", sorted(p.name for p in work.iterdir()) == before)

# a plain zip with a new extension, one layer: no dialog
QgsProject.instance().clear()
offered.clear()
single = work / "single.mpkx"
make_gdb(work / "one.gdb", [("roads", ogr.wkbPoint, 7)])
with zipfile.ZipFile(single, "w") as archive:
    for item in (work / "one.gdb").iterdir():
        archive.write(item, f"p30/one.gdb/{item.name}")
wait(plugin.open_package(str(single)))
check("one layer is added without a dialog", not offered and len(QgsProject.instance().mapLayers()) == 1)

empty = work / "service.lpkx"
with zipfile.ZipFile(empty, "w") as archive:
    archive.writestr("p30/layer.lyrx", "{}")
wait(plugin.open_package(str(empty)))
check("package without data gives a message", "No vector or raster data" in iface.messages[-1][0])
wait(plugin.open_package(str(bad)))
check("error reaches the user", iface.messages[-1][1] == Qgis.MessageLevel.Critical)

plugin.unload()
check("unload", not iface.handlers and not iface.menu.actions() and not iface.toolbar.actions())

QgsProject.instance().clear()
shutil.rmtree(work, ignore_errors=True)
print("failures:", failures, flush=True)
os._exit(1 if failures else 0)
