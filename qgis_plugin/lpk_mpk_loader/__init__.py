"""LPK/MPK Loader: open Esri layer and map packages in QGIS. MIT License."""


def classFactory(iface):  # noqa: N802 (name required by QGIS)
    from .plugin import PackageLoaderPlugin

    return PackageLoaderPlugin(iface)
