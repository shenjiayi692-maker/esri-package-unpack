# LPK/MPK Loader (QGIS plugin)

Opens Esri layer packages and map packages (`.lpk`, `.lpkx`, `.mpk`, `.mpkx`) directly in QGIS.

QGIS reads file geodatabases, but not the packages they are often sent in. This plugin unpacks the
file, finds the data and lets you choose which layers to add.

## Use

- **Vector > LPK/MPK Loader > Open LPK/MPK package…**, or the toolbar button, or
- drag a package from your file manager onto the map.

The package is unpacked into a folder next to it (`My Package.lpk` → `My Package_unpacked`). The layers
in your project point to that folder, so keep it. Opening the same package again uses the same folder.

If the package holds the same layer for several ArcGIS versions (`v10`, `v101` … `v108`, `p30`), only
the newest version is offered.

## Requirements

- QGIS 3.34 or newer, including QGIS 4.
- Something that can unpack 7-Zip archives, because that is what packages are. The plugin tries, in
  this order:
  1. an installed [7-Zip](https://www.7-zip.org) (`7z`, `7zz`, `7za`),
  2. the `tar` program that comes with Windows and macOS,
  3. GDAL, if it was built with 7-Zip support.

  If none works, install 7-Zip (macOS: `brew install sevenzip`; Linux: package `7zip` or `p7zip-full`).

Nothing is uploaded and the plugin makes no network requests.

## Limits

- **Styles are not converted.** Colours, labels and layouts are in `.lyr`, `.lyrx`, `.mxd` and `.mapx`
  files, which stay in the unpacked folder.
- Tile packages (`.tpk`, `.tpkx`, `.vtpk`) and project packages (`.ppkx`) are not supported.
- Some packages only point to a web service or an enterprise database. They contain no data to load.

## Install from this repository

Run `python qgis_plugin/build_zip.py`, then in QGIS choose **Plugins > Manage and Install Plugins >
Install from ZIP** and pick `qgis_plugin/dist/lpk_mpk_loader.zip`.

## Test

```sh
QT_QPA_PLATFORM=offscreen python qgis_plugin/tests/run_in_qgis.py
```

It needs a Python that can `import qgis`. The test builds its own small geodatabases and packages.
`real_packages.py` in the same folder does the
same with six public packages from ArcGIS Online. GitHub Actions runs both with QGIS on Linux, Windows and
macOS.

## No QGIS on this computer?

[GeoUnpack](https://geounpack.com/open-lpk-in-qgis/), by the same author, opens the same files in a web
browser and saves GeoPackage, Shapefile, GeoJSON, KML or CSV. The file is not uploaded.

MIT License. Not affiliated with or endorsed by Esri.
