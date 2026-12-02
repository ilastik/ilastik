from pathlib import Path
from unittest.mock import Mock

import pytest
from qtpy.QtWidgets import QMessageBox

from ilastik.applets.dataSelection import dataSelectionGui


@pytest.mark.parametrize("answer,should_replace", [(QMessageBox.Yes, True), (QMessageBox.No, False)])
def test_replacing_an_image_requires_confirmation(monkeypatch, answer, should_replace):
    path = Path("replacement.npy")
    dialog = Mock()
    dialog.getSelectedPaths.return_value = [path]
    monkeypatch.setattr(dataSelectionGui, "ImageFileDialog", Mock(return_value=dialog))
    question = Mock(return_value=answer)
    monkeypatch.setattr(QMessageBox, "question", question)

    class View:
        addFiles = dataSelectionGui.DataSelectionGui.addFiles
        addFileNames = Mock()

    view = View()
    dataSelectionGui.DataSelectionGui.handleReplaceFile(view, roleIndex=0, startingLaneNum=1)

    question.assert_called_once()
    assert "annotations" in question.call_args.args[2]
    assert question.call_args.args[-1] == QMessageBox.No
    if should_replace:
        view.addFileNames.assert_called_once_with([path], 1, 0)
    else:
        view.addFileNames.assert_not_called()
