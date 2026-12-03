from unittest.mock import Mock

import numpy as np
import pytest
from qtpy.QtWidgets import QDialog, QMessageBox

from ilastik.applets.dataSelection import dataSelectionGui
from ilastik.applets.dataSelection.dataSelectionApplet import DataSelectionApplet
from lazyflow.graph import Graph, Operator


@pytest.fixture
def data_selection(qtbot, tmp_path):
    workflow = Operator(graph=Graph())
    workflow.shell = Mock()
    workflow.handleNewLanesAdded = Mock()
    applet = DataSelectionApplet(workflow, "Input Data", "Input Data")
    applet.topLevelOperator.WorkingDirectory.setValue(str(tmp_path))
    applet.topLevelOperator.DatasetRoles.setValue(["Raw Data"])
    gui = applet.getMultiLaneGui()
    qtbot.addWidget(gui)
    gui.showDataset = Mock()
    try:
        yield gui, gui._detailViewerWidgets[0]
    finally:
        gui.stopAndCleanUp()


@pytest.mark.parametrize("entry", ["file", "drop"])
@pytest.mark.parametrize("answer,should_replace", [(QMessageBox.Yes, True), (QMessageBox.No, False)])
def test_existing_image_replacement_requires_confirmation(
    data_selection, tmp_path, monkeypatch, entry, answer, should_replace
):
    gui, table = data_selection
    paths = [tmp_path / "original.npy", tmp_path / "replacement.npy"]
    for i, path in enumerate(paths):
        np.save(path, np.full((4, 6), i, dtype=np.uint8))
    question = Mock(return_value=answer)
    monkeypatch.setattr(QMessageBox, "question", question)
    dialog = Mock()
    monkeypatch.setattr(dataSelectionGui, "ImageFileDialog", Mock(return_value=dialog))

    dialog.getSelectedPaths.return_value = paths[:1]
    table.replaceWithFileRequested.emit(-1)
    question.assert_not_called()
    assert gui.getNumLanes() == 1

    dialog.getSelectedPaths.return_value = paths[1:]
    if entry == "file":
        table.replaceWithFileRequested.emit(0)
    else:
        table.addFilesRequestedDrop.emit(paths[1:], 0)

    question.assert_called_once()
    assert "annotations" in question.call_args.args[2]
    assert question.call_args.args[-1] == QMessageBox.No
    output = gui.topLevelOperator.ImageGroup[0][0][:].wait()
    assert np.all(output == int(should_replace))


def test_declining_stack_replacement_leaves_original_image(data_selection, tmp_path, monkeypatch):
    gui, table = data_selection
    original = tmp_path / "original.npy"
    np.save(original, np.zeros((4, 6), dtype=np.uint8))
    table.addFilesRequestedDrop.emit([original], -1)
    dialog = Mock()
    dialog.result.return_value = QDialog.Accepted
    dialog.selectedFiles = [str(tmp_path / "replacement.npy")]
    monkeypatch.setattr(dataSelectionGui, "StackFileSelectionWidget", Mock(return_value=dialog))
    question = Mock(return_value=QMessageBox.No)
    monkeypatch.setattr(QMessageBox, "question", question)
    construct = Mock()
    monkeypatch.setattr(gui, "instantiate_dataset_info", construct)

    table.replaceWithStackRequested.emit(0)

    question.assert_called_once()
    construct.assert_not_called()
    assert np.all(gui.topLevelOperator.ImageGroup[0][0][:].wait() == 0)
