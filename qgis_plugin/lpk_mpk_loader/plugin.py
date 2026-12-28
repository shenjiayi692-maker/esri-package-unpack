"""QGIS side of LPK/MPK Loader: menu entry, drag and drop, layer selection."""

import os
from pathlib import Path

from qgis.core import (
    Qgis,
    QgsApplication,
    QgsProject,
    QgsProviderRegistry,
    QgsProviderSublayerDetails,
    QgsSettings,
    QgsTask,
)
from qgis.gui import QgsCustomDropHandler, QgsProviderSublayersDialog
from qgis.PyQt.QtCore import QCoreApplication
from qgis.PyQt.QtGui import QIcon
from qgis.PyQt.QtWidgets import QAction, QFileDialog

from .unpack import UnpackError, find_data, has_styles, is_package, unpack_next_to

NAME = "LPK/MPK Loader"
LAST_FOLDER = "lpk_mpk_loader/last_folder"


def tr(text):
    return QCoreApplication.translate("PackageLoader", text)


class UnpackTask(QgsTask):
    """Unpacks in the background, so QGIS stays usable with large packages."""

    def __init__(self, package, parent_folder, done):
        super().__init__(tr("Unpacking {}").format(package.name), QgsTask.Flag.Silent)
        self.package = package
        self.parent_folder = parent_folder
        self.done = done
        self.folder = None
        self.error = None

    def run(self):
        try:
            self.folder = unpack_next_to(self.package, self.parent_folder)
        except UnpackError as exc:
            self.error = str(exc)
        except Exception as exc:  # shown to the user instead of a lost traceback
            self.error = f"{type(exc).__name__}: {exc}"
        return self.error is None

    def finished(self, ok):
        self.done(self)


class PackageDropHandler(QgsCustomDropHandler):
    def __init__(self, plugin):
        super().__init__()
        self.plugin = plugin

    def handleFileDrop(self, file):  # noqa: N802
        if not is_package(file):
            return False
        self.plugin.open_package(file)
        return True


class PackageLoaderPlugin:
    def __init__(self, iface):
        self.iface = iface
        self.action = None
        self.drop_handler = None
        self.tasks = []

    # QGIS calls these two when the plugin is switched on and off.
    def initGui(self):  # noqa: N802
        icon = QIcon(str(Path(__file__).parent / "icon.svg"))
        self.action = QAction(icon, tr("Open LPK/MPK package…"), self.iface.mainWindow())
        self.action.setToolTip(tr("Open an Esri layer or map package (.lpk, .lpkx, .mpk, .mpkx)"))
        self.action.triggered.connect(lambda: self.choose_file())
        self.iface.addToolBarIcon(self.action)
        self.iface.addPluginToVectorMenu(NAME, self.action)
        self.drop_handler = PackageDropHandler(self)
        self.iface.registerCustomDropHandler(self.drop_handler)

    def unload(self):
        self.iface.unregisterCustomDropHandler(self.drop_handler)
        self.iface.removePluginVectorMenu(NAME, self.action)
        self.iface.removeToolBarIcon(self.action)
        self.drop_handler = None
        self.action.deleteLater()
        self.action = None

    # ---------------------------------------------------------------- steps

    def choose_file(self):
        settings = QgsSettings()
        path, _ = QFileDialog.getOpenFileName(
            self.iface.mainWindow(),
            tr("Open a layer or map package"),
            settings.value(LAST_FOLDER, "", type=str),
            tr("Layer and map packages") + " (*.lpk *.lpkx *.mpk *.mpkx *.LPK *.LPKX *.MPK *.MPKX)",
        )
        if path:
            settings.setValue(LAST_FOLDER, os.path.dirname(path))
            self.open_package(path)

    def open_package(self, path):
        package = Path(path)
        folder = package.parent
        if not os.access(folder, os.W_OK):
            chosen = QFileDialog.getExistingDirectory(
                self.iface.mainWindow(),
                tr("{} is in a read-only folder. Where should it be unpacked?").format(package.name),
            )
            if not chosen:
                return None
            folder = Path(chosen)
        task = UnpackTask(package, folder, self._unpacked)
        self.tasks.append(task)  # Python must keep a reference while the task runs
        self._message(tr("Unpacking {}…").format(package.name), Qgis.MessageLevel.Info)
        QgsApplication.taskManager().addTask(task)
        return task

    def _unpacked(self, task):
        if task in self.tasks:
            self.tasks.remove(task)
        if self.action is None:  # the plugin was switched off in the meantime
            return
        if task.error:
            self._message(task.error, Qgis.MessageLevel.Critical)
            return
        self.load_folder(task.folder, task.package.stem)

    def load_folder(self, folder, title):
        """Offer the layers found in an unpacked package. Returns the added layers."""
        sublayers = []
        for path in find_data(folder):
            sublayers += QgsProviderRegistry.instance().querySublayers(
                str(path), Qgis.SublayerQueryFlag.ResolveGeometryType
            )
        sublayers = [s for s in sublayers if not s.flags() & Qgis.SublayerFlag.SystemTable]
        if not sublayers:
            self._message(
                tr(
                    "No vector or raster data in {}. The package may only point to a web service "
                    "or a database. Unpacked files: {}"
                ).format(title, folder),
                Qgis.MessageLevel.Warning,
            )
            return []
        if len(sublayers) > 1:
            sublayers = self.ask_layers(sublayers, folder, title)
        return self.add_layers(sublayers, title, has_styles(folder))

    def ask_layers(self, sublayers, folder, title):
        dialog = QgsProviderSublayersDialog(
            str(folder), "", title, sublayers, parent=self.iface.mainWindow()
        )
        dialog.setWindowTitle(tr("Layers in {}").format(title))
        return dialog.selectedLayers() if dialog.exec() else []

    def add_layers(self, sublayers, title, styles):
        if not sublayers:
            return []
        project = QgsProject.instance()
        options = QgsProviderSublayerDetails.LayerOptions(project.transformContext())
        layers, failed = [], []
        for details in sublayers:
            layer = details.toLayer(options)
            if layer is not None and layer.isValid():
                layers.append(layer)
            else:
                failed.append(details.name())
        if layers:
            group = project.layerTreeRoot().insertGroup(0, title)
            for layer in layers:
                project.addMapLayer(layer, False)
                group.addLayer(layer)
        text = tr("{} layer(s) added from {}.").format(len(layers), title)
        if styles:
            text += " " + tr("Colours and labels stay in the package's ArcGIS layer files and are not applied.")
        if failed:
            text += " " + tr("Could not open: {}").format(", ".join(failed))
        level = Qgis.MessageLevel.Warning if failed else Qgis.MessageLevel.Success
        self._message(text, level)
        return layers

    def _message(self, text, level):
        self.iface.messageBar().pushMessage(NAME, text, level)
