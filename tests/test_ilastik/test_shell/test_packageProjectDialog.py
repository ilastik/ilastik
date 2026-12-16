import threading
from pathlib import Path
from types import SimpleNamespace

import h5py
import numpy
from qtpy.QtCore import Qt
from qtpy.QtWidgets import QFileDialog, QMainWindow

from ilastik import __version__
from ilastik.shell.gui.ilastikShell import IlastikShell
from ilastik.shell.gui import packageProjectDialog
from ilastik.utility.gui.threadRouter import ThreadRouter


def test_shell_only_shows_packaging_when_no_project_is_open(qapp):
    # Exercise the shell menu without starting application-wide status timers.
    shell = IlastikShell.__new__(IlastikShell)
    QMainWindow.__init__(shell)
    shell.threadRouter = ThreadRouter(shell)
    shell.projectManager = None
    shell._projectMenu, shell._shellActions = shell._createProjectMenu()
    shell.updateShellProjectDisplay()
    shell.deleteLater()
    actions = shell._projectMenu.actions()
    package_action = shell._shellActions.packageProjectAction
    assert actions[actions.index(shell._shellActions.importProjectAction) + 1] == package_action
    assert package_action.isVisible()

    shell.projectManager = SimpleNamespace(
        closed=False,
        currentProjectPath="Example.ilp",
        currentProjectIsReadOnly=True,
        workflow=SimpleNamespace(workflowDisplayName="Pixel Classification"),
    )
    shell.updateShellProjectDisplay()
    assert not package_action.isVisible()

    shell.projectManager = None
    shell.updateShellProjectDisplay()
    assert package_action.isVisible()


def test_dialog_previews_and_exports_without_blocking_or_closing(qtbot, tmp_path, monkeypatch):
    project = tmp_path / "Training.ilp"
    with h5py.File(project, "w") as file:
        file["workflowName"] = "Neural Network Classification (Local)"
        file["ilastikVersion"] = __version__
        file["NNClassApplet/BIOModel"] = numpy.void(b"model")
        file["Input Data/Role Names"] = [b"Raw Data"]
        file.create_group("Input Data/infos")
    destination = tmp_path / "Export Location"
    destination.mkdir()
    initial_directory = str(tmp_path / "Recent")
    dialog = packageProjectDialog.PackageProjectDialog(initial_directory)
    qtbot.addWidget(dialog)
    dialog.show()

    def choose_project(_parent, _title, default, _filter, **_kwargs):
        assert default == initial_directory
        return str(project), ""

    monkeypatch.setattr(QFileDialog, "getOpenFileName", choose_project)
    monkeypatch.setattr(QFileDialog, "getExistingDirectory", lambda *args: str(destination))
    assert not dialog.folderName.isEnabled()
    assert not dialog.locationBrowseButton.isEnabled()
    assert not dialog.exportButton.isEnabled()

    qtbot.mouseClick(dialog.sourceBrowseButton, Qt.LeftButton)

    def eligible():
        assert dialog.exportButton.isEnabled(), dialog.info.text()

    qtbot.waitUntil(eligible)
    assert dialog.sourceProjectPath.text() == str(project)
    assert dialog.folderName.text() == "Training_packaged"
    assert dialog.exportLocation.text() == str(project.parent)
    assert dialog.preview.model().stringList() == [str(Path("Training_packaged/Training.ilp"))]

    dialog.folderName.setText("../bad")
    assert not dialog.exportButton.isEnabled()
    assert "valid name" in dialog.info.text()
    dialog.folderName.setText("Share")
    qtbot.mouseClick(dialog.locationBrowseButton, Qt.LeftButton)
    assert dialog.exportLocation.text() == str(destination)

    entered_worker = threading.Event()
    complete = threading.Event()
    export = packageProjectDialog.export_project_package

    def pause_in_export(plan, **kwargs):
        assert threading.current_thread() is not threading.main_thread()
        kwargs["progress"]("Copying the project", 50)
        entered_worker.set()
        assert complete.wait(10)
        return export(plan, **kwargs)

    monkeypatch.setattr(packageProjectDialog, "export_project_package", pause_in_export)
    try:
        qtbot.mouseClick(dialog.exportButton, Qt.LeftButton)
        qtbot.waitUntil(entered_worker.is_set)
        qtbot.waitUntil(lambda: dialog.progress.value() == 50)
        assert dialog.isVisible()
        assert dialog.cancelButton.isEnabled()
        assert not dialog.exportButton.isEnabled()
    finally:
        complete.set()
    qtbot.waitUntil(lambda: "Package exported to" in dialog.info.text())
    assert dialog.isVisible()
    assert (destination / "Share" / project.name).read_bytes() == project.read_bytes()
    qtbot.mouseClick(dialog.cancelButton, Qt.LeftButton)
    assert not dialog.isVisible()
