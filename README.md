# esri-package-unpack

Open Esri layer packages and map packages (`.lpk`, `.lpkx`, `.mpk`, `.mpkx`) and zipped file
geodatabases without ArcGIS, and convert the vector layers inside to Shapefile, GeoPackage,
GeoJSON, KML or CSV.

This repository contains:

- an explanation of what is inside these files and how to open them by hand with free tools, and
- `esri_unpack.py`, a small Python script that does the same steps for you.

## What is inside a package file

Layer and map packages are ordinary **7-Zip archives** with a different file extension. A typical
package looks like this after extraction:

```
My Layer Package.lpk
├── esriinfo/            item description, thumbnail
├── v10/  v101/ ... v108/  layer (.lyr) or map (.mxd) files, one folder per ArcGIS Desktop version
├── p20/  p30/           ArcGIS Pro layer (.lyrx) or map (.mapx) files in .lpkx / .mpkx
└── commondata/
    └── <name>/
        └── <name>.gdb/  the actual data, usually a file geodatabase
```

- The version folders hold the same layer definition saved for different software versions. The
  newest one (highest `v` number, or a `p` folder for ArcGIS Pro packages) is the one to look at.
- The data itself is normally in `commondata`, as a file geodatabase (`.gdb` folder). Some packages
  put the `.gdb` or loose shapefiles inside the version folder instead.
- `.lyr` / `.lyrx` / `.mxd` / `.mapx` files describe symbology and map layout. They are not data and
  only ArcGIS reads them.

A "zipped .gdb" is simply a `.zip` file that contains a `something.gdb` folder.

## Manual method (no script)

1. **Extract the package.** Rename `.lpk` to `.7z` if your tool insists, or open it directly:
   - Windows: [7-Zip](https://www.7-zip.org/) (right-click, 7-Zip, Extract Here)
   - macOS: [Keka](https://www.keka.io/) or `brew install sevenzip` then `7zz x file.lpk`
   - Linux: `7z x file.lpk` (package `p7zip-full` or `7zip`)
2. **Open the data in QGIS.** Find the `.gdb` folder (usually under `commondata`) and drag the whole
   folder into [QGIS](https://qgis.org). QGIS reads file geodatabases with GDAL's OpenFileGDB driver
   and shows every layer. Right-click a layer, Export, Save Features As to write Shapefile,
   GeoPackage, GeoJSON, KML or CSV.
3. **Or convert on the command line with GDAL** (`ogr2ogr` ships with QGIS and with
   `brew install gdal` / `apt install gdal-bin`):

   ```sh
   # every layer of the geodatabase into one GeoPackage
   ogr2ogr -f GPKG out.gpkg "commondata/my data/My Data.gdb"

   # one layer to GeoJSON in WGS 84
   ogr2ogr -f GeoJSON -t_srs EPSG:4326 roads.geojson "commondata/my data/My Data.gdb" roads

   # list the layers first
   ogrinfo -ro -so "commondata/my data/My Data.gdb"
   ```

## Install

```sh
pip install esri-package-unpack
```

This installs the `esri-unpack` command (Python 3.9 or newer, no Python dependencies). It also
needs two external programs on your `PATH`, which pip cannot install:

- **7-Zip** (`7z`, `7zz` or `7za`) to extract `.lpk/.lpkx/.mpk/.mpkx`: Windows
  [7-Zip](https://www.7-zip.org/), macOS `brew install sevenzip`, Linux `apt install 7zip` (or
  `p7zip-full`). Without it, `pip install "esri-package-unpack[py7zr]"` adds the pure-Python
  `py7zr` extractor instead.
- **GDAL** (`ogr2ogr` and `ogrinfo`) to list and convert layers: comes with [QGIS](https://qgis.org),
  or `brew install gdal` / `apt install gdal-bin` / `conda install -c conda-forge gdal`. If it is
  installed but not on `PATH`, pass `--gdal-dir`.

```sh
esri-unpack --list "My Layer Package.lpk"
esri-unpack "My Layer Package.lpk" -f shp
```

You can also skip pip and run the single file directly: `python esri_unpack.py ...` (examples below).

## The script

`esri_unpack.py` needs Python 3.9 or newer and nothing outside the standard library, plus two
external tools:

| Step | Uses | If missing |
| --- | --- | --- |
| Extract `.lpk/.lpkx/.mpk/.mpkx` | `7z`, `7zz` or `7za` program; otherwise the `py7zr` module (`pip install py7zr`) | Prints install hints and stops |
| Extract zipped `.gdb` | Python's built-in `zipfile` | - |
| List and convert layers | GDAL `ogrinfo` and `ogr2ogr` | Extracts the files, keeps them in `<output>/extracted`, prints install hints |

### Usage

```sh
# list the layers in a package
python esri_unpack.py --list "My Layer Package.lpk"

# convert every vector layer to GeoPackage (default) into My_Layer_Package_out/
python esri_unpack.py "My Layer Package.lpk"

# convert to Shapefile into a chosen folder
python esri_unpack.py "Parcels.mpkx" -f shp -o parcels_shp

# GeoJSON and KML are reprojected to WGS 84 (EPSG:4326)
python esri_unpack.py data.zip -f geojson

# an already-extracted folder or a .gdb folder works too
python esri_unpack.py "C:\Downloads\Roads.gdb" -f csv

# GDAL not on PATH (for example on macOS with QGIS installed)
python esri_unpack.py file.lpk --gdal-dir /Applications/QGIS.app/Contents/MacOS/bin
```

Options:

```
-f, --format {csv,geojson,gpkg,kml,shp}   output format (default: gpkg)
-o, --output DIR                          output folder (default: <input name>_out)
--list                                    only list layers (uses ogrinfo -so when available)
--keep-extracted                          keep the extracted package in <output>/extracted
--gdal-dir DIR                            folder containing ogr2ogr and ogrinfo
```

What it does:

1. Extracts the archive into a temporary folder.
2. Picks the newest version folder and searches it and `commondata` for `.gdb` folders and loose
   `.shp` files. If nothing is found there, it searches the whole archive.
3. Lists each layer with geometry type, feature count and coordinate system.
4. Runs one `ogr2ogr` command per layer and writes one output file per layer. Layer names that
   occur twice get the source name as a prefix.

Format notes:

- **Shapefile**: written with UTF-8 encoding. Field names longer than 10 characters are shortened
  by GDAL. Tables without geometry are written as a `.dbf` only.
- **GeoJSON / KML**: reprojected to EPSG:4326 as the formats expect. Tables without geometry are
  skipped (use CSV or GeoPackage for those).
- **CSV**: geometry is written as WKT text (for geodatabase layers the column is usually called
  `SHAPE`), in the original coordinate system.
- Curved geometries are converted to straight segments for Shapefile, GeoJSON and KML.

### Tests

```sh
python -m unittest        # or: python -m pytest
```

The tests use temporary folders and mocks, so they run without 7-Zip or GDAL. One end-to-end test
builds a real file geodatabase, packs it like an `.lpkx` and converts it; it runs only when `7z`,
`ogr2ogr` and `ogrinfo` are installed and is skipped otherwise.

## Limitations

- **Vector data only.** Raster datasets inside a geodatabase are not converted.
- **Symbology is not converted.** `.lyr`, `.lyrx`, `.mxd` and `.mapx` files (colours, labels,
  layout) stay as they are; only ArcGIS can read them.
- **Other package types are not handled**: tile packages (`.tpk`, `.tpkx`, `.vtpk`), geoprocessing
  packages (`.gpk`), project packages (`.ppkx`), mobile map packages (`.mmpk`) and personal
  geodatabases (`.mdb`).
- File geodatabase features that GDAL does not support (some annotation and network classes,
  compressed geodatabases written by older versions) may fail to convert. The error from `ogr2ogr`
  is shown for each failed layer.
- Packages that only reference data on a server (enterprise geodatabase or web service) contain no
  data to extract.

## QGIS plugin

[`qgis_plugin/`](https://github.com/shenjiayi692-maker/esri-package-unpack/tree/main/qgis_plugin)
contains LPK/MPK Loader, a plugin that opens these packages directly in QGIS (menu, toolbar button or
drag and drop).

## No install? Use GeoUnpack in the browser

If you do not want to install Python, 7-Zip or GDAL, [GeoUnpack](https://geounpack.com/) does the
same thing in a web browser: open an `.lpk`, `.lpkx`, `.mpk`, `.mpkx` or zipped `.gdb` and download
Shapefile, GeoPackage, GeoJSON, KML or CSV. The file is processed on your own computer with
WebAssembly and is not uploaded. For the most common case there is a direct page:
[LPK to Shapefile](https://geounpack.com/lpk-to-shapefile/).

I built GeoUnpack, and this script is the command-line version of the same idea. It is free and has
the same limitations as listed above.

## License and trademarks

MIT License, see [LICENSE](https://github.com/shenjiayi692-maker/esri-package-unpack/blob/main/LICENSE).

This project is not affiliated with, endorsed by or sponsored by Esri. Esri, ArcGIS, ArcMap and
ArcGIS Pro are trademarks or registered trademarks of Esri. File format names are used only to
describe compatibility. Conversion is done by [GDAL](https://gdal.org) (MIT/X license), which is
not part of this repository.
