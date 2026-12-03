from types import SimpleNamespace

import pytest

pytest.importorskip("tiktorch", reason="These tests require tiktorch")

from bioimageio.spec.model.v0_5 import ChannelAxis, SpaceOutputAxis

from ilastik.applets.neuralNetwork.modelStateControl import ModelStateControl


def image_output(*spatial_axes, channel_axis=True):
    axes = [SpaceOutputAxis(type="space", id=axis, size=32) for axis in spatial_axes]
    if channel_axis:
        axes.append(ChannelAxis(type="channel", channel_names=["prediction"]))
    return SimpleNamespace(axes=axes)


@pytest.mark.parametrize("axes", ["yx", "zyx"])
def test_compatible_image_model(axes):
    model = SimpleNamespace(inputs=[object()], outputs=[image_output(*axes)])
    assert ModelStateControl._check_model_compatible(model) == []


def test_model_with_multiple_tensors():
    output = image_output(*"yx")
    model = SimpleNamespace(inputs=[object()] * 3, outputs=[output] * 2)
    problems = ModelStateControl._check_model_compatible(model)
    assert len(problems) == 2
    assert problems[0]["reason"].endswith("Model expects 3")
    assert problems[1]["reason"].endswith("Model expects 2")


def test_model_with_missing_axes():
    model = SimpleNamespace(inputs=[object()], outputs=[image_output("x", channel_axis=False)])
    problems = ModelStateControl._check_model_compatible(model)
    assert len(problems) == 2
    assert "No channel axis found" in problems[0]["reason"]
    assert "at least two" in problems[1]["reason"]
