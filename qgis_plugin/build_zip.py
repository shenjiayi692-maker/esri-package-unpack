"""Write qgis_plugin/dist/lpk_mpk_loader.zip, the file to upload to plugins.qgis.org."""

import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
NAME = "lpk_mpk_loader"
target = HERE / "dist" / f"{NAME}.zip"
target.parent.mkdir(exist_ok=True)
with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
    for path in sorted((HERE / NAME).rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts and not path.name.startswith("."):
            archive.write(path, path.relative_to(HERE).as_posix())
    archive.write(HERE / "README.md", f"{NAME}/README.md")
print(target)
