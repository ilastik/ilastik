from pathlib import Path
from types import SimpleNamespace

import h5py
import pytest

pytest.importorskip("tiktorch", reason="These tests require tiktorch")

from bioimageio.spec import load_description
from bioimageio.spec.model.v0_5 import ChannelAxis, ModelDescr, SpaceOutputAxis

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
    reasons = [problem["reason"] for problem in problems]
    assert any("input" in reason and "expects 3" in reason for reason in reasons)
    assert any("output" in reason and "expects 2" in reason for reason in reasons)


def test_model_with_missing_axes():
    model = SimpleNamespace(inputs=[object()], outputs=[image_output("x", channel_axis=False)])
    problems = ModelStateControl._check_model_compatible(model)
    assert len(problems) == 2
    reasons = [problem["reason"] for problem in problems]
    assert any("No channel axis found" in reason for reason in reasons)
    assert any("at least two" in reason for reason in reasons)


def test_model_stored_in_local_project(tmp_path):
    fixture = Path(__file__).parents[2] / "data" / "inputdata" / "NNLocaBatch-141b22-biov05-2d1c.ilp"
    archive = tmp_path / "model.zip"
    with h5py.File(fixture, "r") as project:
        archive.write_bytes(project["NNClassApplet/BIOModel"][()].tobytes())

    model = load_description(archive, format_version="latest")
    assert isinstance(model, ModelDescr), model.validation_summary
    assert ModelStateControl._check_model_compatible(model) == []
