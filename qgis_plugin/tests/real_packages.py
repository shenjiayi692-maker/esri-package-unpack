"""Open public sample packages from ArcGIS Online through the plugin code.

    QT_QPA_PLATFORM=offscreen python qgis_plugin/tests/real_packages.py [folder for downloads]

Needs a network connection. Every layer that QGIS offers must open and be readable, and all
extractors on this machine must give the same files.
"""

import hashlib
import os
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from qgis.core import Qgis, QgsApplication, QgsProject, QgsProviderRegistry, QgsProviderSublayerDetails  # noqa: E402

app = QgsApplication([], True)
app.initQgis()
from lpk_mpk_loader import unpack  # noqa: E402

SAMPLES = {
    "USA_States.lpk": "1a6cae723af14f9cae228b133aebc620",
    "USCitiesStates.mpk": "f652b9e15ef9409ea5ef30a260a56bf8",
    "Kelburn.mpk": "74c0e896a0ce42ddb65b37fbab5c93be",
    "HydrantInspectionData.mpk": "d1e748c1315449ce802b4bdc041c7936",
    "PointsofInterest.mpkx": "92ca5cdb3ff1461384bf80dc008e297b",
    "RelationshipID.mpkx": "85c34847bbe1402fa115a1b9b87561ce",
}
folder = Path(sys.argv[1] if len(sys.argv) > 1 else tempfile.mkdtemp())
folder.mkdir(parents=True, exist_ok=True)
failures = 0


def digest(root):
    return {
        str(p.relative_to(root)): hashlib.md5(p.read_bytes(), usedforsecurity=False).hexdigest()
        for p in root.rglob("*") if p.is_file()
    }


print("QGIS", Qgis.QGIS_VERSION, sys.platform, flush=True)
for name, item in SAMPLES.items():
    package = folder / name
    if not package.exists():
        urllib.request.urlretrieve(f"https://www.arcgis.com/sharing/rest/content/items/{item}/data", package)
    start = time.time()
    try:
        root = unpack.unpack_next_to(package)
        first = digest(root)
        same = []
        for method in unpack.EXTRACTORS:
            other = Path(tempfile.mkdtemp())
            try:
                unpack.extract(package, other, [method])
            except unpack.UnpackError as exc:
                if str(exc) != unpack.NO_EXTRACTOR:
                    raise
                continue
            same.append((method, digest(other) == first))
        layers = []
        for path in unpack.find_data(root):
            for details in QgsProviderRegistry.instance().querySublayers(
                str(path), Qgis.SublayerQueryFlag.ResolveGeometryType
            ):
                if details.flags() & Qgis.SublayerFlag.SystemTable:
                    continue
                layer = details.toLayer(QgsProviderSublayerDetails.LayerOptions(
                    QgsProject.instance().transformContext()))
                valid = layer is not None and layer.isValid()
                read = sum(1 for _ in layer.getFeatures()) if valid and hasattr(layer, "getFeatures") else -1
                count = layer.featureCount() if valid and hasattr(layer, "featureCount") else -1
                layers.append((details.name(), valid, read, count, layer.crs().authid() if valid else ""))
        ok = bool(layers) and all(x[1] and x[2] == x[3] for x in layers) and all(s for _, s in same)
        print("PASS" if ok else "FAIL", name, f"{package.stat().st_size / 1e6:.1f} MB, {time.time() - start:.1f} s", same)
        for x in layers:
            print("    ", x)
    except Exception as exc:
        ok = False
        print("FAIL", name, type(exc).__name__, exc)
    failures += not ok
    sys.stdout.flush()
print("failures:", failures, flush=True)
os._exit(1 if failures else 0)
