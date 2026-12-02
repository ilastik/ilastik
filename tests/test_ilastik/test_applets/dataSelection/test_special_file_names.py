import os
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import tifffile
from qtpy.QtWidgets import QMessageBox, QWidget

from ilastik.applets.dataSelection.dataSelectionGui import DataSelectionGui
from ilastik.applets.dataSelection.opDataSelection import FilesystemDatasetInfo, OpMultiLaneDataSelectionGroup
from lazyflow.graph import Graph, Operator


def test_file_input_explains_reserved_path_separator(qtbot, monkeypatch, tmp_path):
    pixels = np.arange(12, dtype=np.uint16).reshape(3, 4)
    special = tmp_path / f"input{os.pathsep}sample.tiff"
    ordinary = tmp_path / "sample input_01.tiff"
    for path in (special, ordinary):
        tifffile.imwrite(path, pixels)

    dialog = QWidget()
    qtbot.addWidget(dialog)
    dialog._get_dataset_full_path = lambda path, roleIndex: path
    dialog.instantiate_dataset_info = lambda url, role: FilesystemDatasetInfo(filePath=url)
    loaded = []
    dialog.addLanes = lambda infos, **kwargs: loaded.extend(infos)
    warnings = []
    monkeypatch.setattr(QMessageBox, "critical", lambda parent, title, message: warnings.append(message))

    DataSelectionGui.addFileNames(dialog, [special, ordinary], startingLaneNum=None, roleIndex=0)

    assert len(warnings) == 1
    assert special.name in warnings[0] and "rename" in warnings[0].lower()
    assert len(loaded) == 1
    assert loaded[0].filePath == str(ordinary)


def test_rejected_file_does_not_update_lanes_or_workflow(qtbot, monkeypatch, tmp_path):
    special = tmp_path / f"input{os.pathsep}sample.tiff"
    tifffile.imwrite(special, np.arange(12, dtype=np.uint16).reshape(3, 4))
    warning = Mock()
    monkeypatch.setattr(QMessageBox, "critical", warning)

    workflow = Operator(graph=Graph())
    workflow.shell = Mock()
    workflow.handleNewLanesAdded = Mock()
    operator = OpMultiLaneDataSelectionGroup(parent=workflow)
    operator.DatasetRoles.setValue(["Raw Data"])
    applet = SimpleNamespace(topLevelOperator=operator, appletStateUpdateRequested=Mock())
    dialog = DataSelectionGui(applet, operator, serializer=None, instructionText="")
    qtbot.addWidget(dialog)
    try:
        dialog.addFileNames([special], startingLaneNum=None, roleIndex=0)

        warning.assert_called_once()
        assert dialog.getNumLanes() == 0
        workflow.handleNewLanesAdded.assert_not_called()
        applet.appletStateUpdateRequested.assert_not_called()
    finally:
        dialog.stopAndCleanUp()
        workflow.cleanUp()
