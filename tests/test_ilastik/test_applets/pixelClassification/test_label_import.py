from types import SimpleNamespace

import numpy
import pytest
import vigra

from ilastik.applets.labeling import labelingImport
from lazyflow.graph import Operator
from lazyflow.operators import OpCompressedUserLabelArray


@pytest.mark.parametrize(
    "dtype, supported",
    [
        (numpy.float32, False),
        (numpy.complex64, False),
        (numpy.bool_, False),
        (numpy.int16, False),
        (numpy.uint8, True),
        (numpy.uint16, True),
    ],
)
def test_import_label_image_dtype(dtype, supported, graph, tmp_path, monkeypatch):
    root = Operator(graph=graph)
    labels = OpCompressedUserLabelArray(parent=root)
    shape = (2, 2, 1)
    labels.blockShape.setValue(shape)
    labels.eraser.setValue(100)
    labels.Input.setValue(vigra.taggedView(numpy.zeros(shape, dtype=numpy.uint8), "yxc"))
    data = numpy.array([[0, 1], [1, 0]], dtype=dtype)
    path = tmp_path / "labels.npy"
    numpy.save(path, data)

    monkeypatch.setattr(labelingImport.ImageFileDialog, "getSelectedPaths", lambda _: [path])
    warnings = []
    monkeypatch.setattr(labelingImport.QMessageBox, "warning", lambda *args: warnings.append(args[2]))
    monkeypatch.setattr(labelingImport.LabelImportOptionsDlg, "exec_", lambda dialog: dialog.Accepted)

    slots = SimpleNamespace(labelInput=labels.Input, labelNames=SimpleNamespace(value=["Feature"]))
    try:
        labelingImport.import_labeling_layer(slots)
        if supported:
            assert not warnings
            numpy.testing.assert_array_equal(labels.Output[:].wait()[..., 0], data)
        else:
            assert len(warnings) == 1
            assert "unsigned integer" in warnings[0]
            assert not labels.Output[:].wait().any()
    finally:
        root.cleanUp()
