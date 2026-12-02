import os

import numpy as np
import tifffile
from qtpy.QtWidgets import QMessageBox, QWidget

from ilastik.applets.dataSelection.dataSelectionGui import DataSelectionGui
from ilastik.applets.dataSelection.opDataSelection import FilesystemDatasetInfo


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
