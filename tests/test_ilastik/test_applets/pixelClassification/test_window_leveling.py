from types import SimpleNamespace

import numpy as np
import pytest
import vigra
from qtpy.QtCore import QPoint
from qtpy.QtWidgets import QPushButton, QWidget
from volumina.layerstack import LayerStackModel
from volumina.pixelpipeline.imagesources.grayscale import GrayscaleImageRequest
from volumina.thresholdingcontroller import ThresholdingInterpreter

from ilastik.applets.pixelClassification.pixelClassificationGui import PixelClassificationGui
from lazyflow.graph import Graph
from lazyflow.operators import OpArrayPiper


@pytest.mark.parametrize("autocontext_ready", [False, True], ids=["stage-one", "stage-two"])
def test_window_leveling_uses_raw_input(qtbot, monkeypatch, autocontext_ready):
    graph = Graph()
    raw_op = OpArrayPiper(graph=graph)
    autocontext_op = OpArrayPiper(graph=graph)
    data = np.arange(16, dtype=np.uint16).reshape(4, 4, 1) * 4096
    raw_op.Input.setValue(vigra.taggedView(data, "yxc"))
    if autocontext_ready:
        autocontext_op.Input.setValue(vigra.taggedView(np.repeat(data, 3, axis=2), "yxc"))
    for op in (raw_op, autocontext_op):
        op.Output.meta.display_mode = "grayscale"
        op.Output.meta.drange = (0, 65535)
        op.Output.meta.normalizeDisplay = True

    gui = PixelClassificationGui.__new__(PixelClassificationGui)
    QWidget.__init__(gui)
    qtbot.addWidget(gui)
    gui._rawInputSlot = raw_op.Output
    gui.layerstack = LayerStackModel()
    gui._viewerControlUi = QWidget(gui)
    gui._labelControlUi = SimpleNamespace(labelListModel=[], thresToolButton=QPushButton(gui))
    gui.topLevelOperatorView = SimpleNamespace(
        PredictionMasks=SimpleNamespace(ready=lambda: False),
        UncertaintyEstimate=SimpleNamespace(ready=lambda: False),
        SegmentationChannels=[],
        PredictionProbabilityChannels=[],
        AutocontextInput=autocontext_op.Output,
    )
    monkeypatch.setattr(gui, "createLabelLayer", lambda: (None, None))
    monkeypatch.setattr(gui, "_updateLabelList", lambda: None)

    layers = gui.setupLayers()
    # LayerViewerGui keeps Raw Input below the other layers.
    layers.sort(key=lambda layer: layer.name == "Raw Input")
    raw_layer = layers[-1]
    autocontext_layer = layers[0] if autocontext_ready else None
    interpreter = ThresholdingInterpreter(None, layers, None)
    try:
        interpreter.set_active_layer()
        assert interpreter._active_layer is raw_layer
        initial_range = raw_layer.normalize[0]
        request = SimpleNamespace(wait=lambda: data[..., 0])
        initial_image = GrayscaleImageRequest(request, initial_range).wait()
        interpreter._channel_range[0] = initial_range
        interpreter._current_position = gui.mapToGlobal(QPoint(10, 10))
        interpreter.onMouseMove_thresholding(gui, SimpleNamespace(pos=lambda: QPoint(10, 20)))
        assert raw_layer.normalize[0] != initial_range
        new_image = GrayscaleImageRequest(request, raw_layer.normalize[0]).wait()
        assert new_image.pixelColor(1, 1) != initial_image.pixelColor(1, 1)
        if autocontext_layer is not None:
            assert autocontext_layer.normalize[0] == initial_range
    finally:
        for layer in layers:
            layer.clean_up()
        raw_op.cleanUp()
        autocontext_op.cleanUp()
