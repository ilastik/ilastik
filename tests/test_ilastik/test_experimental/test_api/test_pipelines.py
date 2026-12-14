from zipfile import ZipFile

import h5py
import imageio.v3 as iio
import numpy as np
import pytest
import vigra
import xarray
from pydantic import ValidationError

from ilastik.experimental.api import (
    AutocontextPipeline,
    NeuralNetworkClassificationPipeline,
    PixelClassificationPipeline,
    TrainableDomainAdaptationPipeline,
    from_project_file,
)
from ilastik.experimental.api._pipelines import (
    ObjectClassificationFromLabelImagePipeline,
    ObjectClassificationFromPredictionPipeline,
    ObjectClassificationFromSegmentationPipeline,
)
from ilastik.experimental.parser import (
    ObjectClassificationFromLabelImageProject,
    ObjectClassificationFromProbabilitiesProject,
    ObjectClassificationFromSegmentationProject,
)

from ..types import ApiTestDataLookup, Dataset, TestData, TestProjects


def test_local_neural_network_probabilities(data_path, tmp_path, tiktorch_executable_path, monkeypatch):
    pytest.importorskip("tiktorch")
    pytest.importorskip("bioimageio.spec")
    from ilastik.applets.neuralNetwork.opNNclass import OpPredictionPipeline
    from ilastik.config import runtime_cfg

    command = [tiktorch_executable_path] if isinstance(tiktorch_executable_path, str) else None
    monkeypatch.setattr(runtime_cfg, "tiktorch_executable", command)
    monkeypatch.setattr(runtime_cfg, "preferred_cuda_device_id", None)

    # Copy only the project. Its original input does not have to be available for inference.
    path = tmp_path / "model.ilp"
    path.write_bytes((data_path / "inputdata" / "NNLocaBatch-141b22-biov05-2d1c.ilp").read_bytes())
    pipeline = NeuralNetworkClassificationPipeline.from_ilp_file(path)

    def reject_reconstruction(*args, **kwargs):
        pytest.fail("Inference must reuse the neural prediction operator created by the pipeline constructor")

    monkeypatch.setattr(OpPredictionPipeline, "__init__", reject_reconstruction)
    with h5py.File(data_path / "inputdata" / "2d.h5", "r") as f:
        # Larger than the model's 200 by 400 tile, so inference must stitch multiple tiles.
        pixels = f["data"][:205, :405]

    frames = np.stack((pixels.T, np.flipud(pixels.T)))
    # Reuse the same graph with a different axis order and an extra time axis.
    for raw, dims, expected in (
        (xarray.DataArray(pixels, dims=("y", "x")), ("y", "x", "c"), pixels[..., None]),
        (vigra.taggedView(frames[None, ...], "ctxy"), ("t", "x", "y", "c"), frames[..., None]),
    ):
        probabilities = pipeline.get_probabilities(raw)
        assert probabilities.dims == dims
        assert probabilities.dtype == np.float32
        np.testing.assert_allclose(probabilities, 1 - expected / 256)


def assert_predictions_equal_ilastik_cross(a, b):
    """Compares ilastik prediction results

    Accuracies are tuned to allow passing tests across architectures.
    Applicable for pixel classification and autocontext results.

    This function requires that 99.9 % of pixels have a deviation lower
    than 0.015 and all pixels deviate less than 0.15.

    Checks:
      * less than 0.1 % deviate more than 0.015 (equal to what
        `numpy.testing.assert_array_almost_equal` assumes for 2 decimals)
      * no pixels have deviation more than 0.15 (equal to what
        `numpy.testing.assert_array_almost_equal` assumes for 1 decimals)

    """
    # Hide traceback in pytest for this function
    __tracebackhide__ = True
    diff = np.abs(a - b)

    n_2dec = np.count_nonzero(diff >= 1.5 * 10 ** (-2))

    if n_2dec / diff.size > 10 ** (-3):
        np.testing.assert_array_almost_equal(a, b, decimal=2)

    n_1dec = np.count_nonzero(diff >= 1.5 * 10 ** (-1))
    if n_1dec != 0:
        np.testing.assert_array_almost_equal(a, b, decimal=1)


def _load_as_xarray(dataset: Dataset):
    loader = iio.imread
    if dataset.path.endswith(".npy"):
        loader = np.load
    data = loader(dataset.path)
    return xarray.DataArray(data, dims=tuple(dataset.axes))


def test_tda_neural_network_uses_selected_pixel_probabilities(
    tda_project_path, test_data_lookup, tiktorch_executable_path, monkeypatch
):
    pytest.importorskip("tiktorch")
    pytest.importorskip("bioimageio.spec")
    from ilastik.config import runtime_cfg
    from ilastik.experimental.api import _pipelines

    command = [tiktorch_executable_path] if isinstance(tiktorch_executable_path, str) else tiktorch_executable_path
    monkeypatch.setattr(runtime_cfg, "tiktorch_executable", command)
    monkeypatch.setattr(runtime_cfg, "preferred_cuda_device_id", None)

    raw = _load_as_xarray(test_data_lookup.find_dataset(TestData.DATA_1_CHANNEL_3D))
    raw = raw.isel(z=slice(0, 20)).transpose("c", "x", "y", "z")
    pixel_project = test_data_lookup.find_project(TestProjects.PIXEL_CLASS_3D)
    pixel_pipeline = PixelClassificationPipeline.from_ilp_file(pixel_project)
    pipeline = TrainableDomainAdaptationPipeline.from_ilp_file(tda_project_path)

    def forbid_construction(*args, **kwargs):
        pytest.fail("Inference rebuilt a pipeline operator")

    for name in ("Graph", "OpClassifierPredict", "OpFeatureSelection", "OpMultiChannelSelector"):
        monkeypatch.setattr(_pipelines, name, forbid_construction)
    for image in (raw, raw.isel(x=slice(1, None)).transpose("z", "c", "y", "x")):
        dims = tuple(axis for axis in image.dims if axis != "c") + ("c",)
        pmaps = pixel_pipeline.get_probabilities(image).transpose(*dims)
        assert not np.allclose(pmaps[..., :1], pmaps[..., 1:2])
        probabilities = pipeline.get_nn_probabilities(image)
        assert probabilities.dims == dims
        assert probabilities.dtype == np.float32
        # The test network applies 1 - input / 256 to each slice of the selected channel.
        np.testing.assert_allclose(probabilities, 1 - pmaps[..., 1:2] / 256)


@pytest.mark.parametrize("channels", [[], [-1], [99]])
def test_tda_requires_valid_selected_channels(tda_project_path, channels):
    pytest.importorskip("tiktorch")
    pytest.importorskip("bioimageio.spec")
    with h5py.File(tda_project_path, "r+") as f:
        group = f["TrainableDomainAdaptation"]
        del group["SelectedChannels"]
        group.create_dataset("SelectedChannels", data=channels, dtype="int64")

    pipeline = TrainableDomainAdaptationPipeline.from_ilp_file(tda_project_path)
    raw = xarray.DataArray(np.zeros((2, 2, 2), dtype=np.uint8), dims=("z", "y", "x"))
    with pytest.raises(ValueError, match="selection of pixel classifier channels"):
        pipeline.get_nn_probabilities(raw)


@pytest.mark.parametrize(
    "filename, pipeline_type, project_type",
    [
        (
            "ObjectClassification2d3c_wLabels.ilp",
            ObjectClassificationFromLabelImagePipeline,
            ObjectClassificationFromLabelImageProject,
        ),
        (
            "ObjectClassification2d3c_wSeg.ilp",
            ObjectClassificationFromSegmentationPipeline,
            ObjectClassificationFromSegmentationProject,
        ),
        (
            "ObjectClassification2d3c_wPred.ilp",
            ObjectClassificationFromPredictionPipeline,
            ObjectClassificationFromProbabilitiesProject,
        ),
    ],
)
def test_load_object_classification_pipeline(data_path, tmp_path, filename, pipeline_type, project_type):
    with ZipFile(data_path / "test_projects.zip") as archive:
        archive.extract(filename, tmp_path)
    project_path = tmp_path / filename

    # TODO: WTF old project files don't have shape?
    # Older project files omitted dataset shapes. Read them from the linked test data.
    with h5py.File(project_path, "r+") as f:
        for info in f["Input Data/infos/lane0000"].values():
            if "filePath" in info and "shape" not in info:
                source_path, key = info["filePath"].asstr()[()].rsplit("/", 1)
                with h5py.File(data_path / source_path, "r") as source:
                    info["shape"] = source[key].shape

    pipeline = pipeline_type.from_ilp_file(str(project_path))
    project = pipeline._project
    assert isinstance(project, project_type)
    assert project.ilp == project_path
    raw_data = project.input_data.infos["lane0000"]["Raw Data"]
    assert raw_data.ilp == project_path
    assert raw_data.resolved_file_path == tmp_path / "inputdata/2d3c.h5/data"


def test_binary_loader_checks_workflow_and_preprocessing(data_path, tmp_path):
    with ZipFile(data_path / "test_projects.zip") as archive:
        project_path = archive.extract("ObjectClassification2d3c_wSeg.ilp", tmp_path)

    with pytest.raises(ValidationError, match="from label image"):
        ObjectClassificationFromLabelImagePipeline.from_ilp_file(project_path)

    with h5py.File(project_path, "r+") as project:
        project.create_group("FillMissingSlices")
    with pytest.raises(ValidationError, match="Fill Missing Slices preprocessing"):
        ObjectClassificationFromSegmentationPipeline.from_ilp_file(project_path)


class TestIlastikApiPixelClassification:

    @pytest.mark.parametrize(
        "input_, proj",
        [
            (TestData.DATA_1_CHANNEL, TestProjects.PIXEL_CLASS_1_CHANNEL_XY),
            (TestData.DATA_1_CHANNEL, TestProjects.PIXEL_CLASS_1_CHANNEL_XYC),
            (TestData.DATA_3_CHANNEL, TestProjects.PIXEL_CLASS_3_CHANNEL),
            (TestData.DATA_1_CHANNEL_3D, TestProjects.PIXEL_CLASS_3D),
            (TestData.DATA_1_CHANNEL_3D, TestProjects.PIXEL_CLASS_3D_2D_3D_FEATURE_MIX),
        ],
    )
    def test_predict_pretrained(self, test_data_lookup: ApiTestDataLookup, input_, proj):
        project_path = test_data_lookup.find_project(proj)
        input_dataset = test_data_lookup.find_dataset(input_)

        expected_prediction = _load_as_xarray(test_data_lookup.find_test_result(proj, input_, "Probabilities"))
        pipeline = PixelClassificationPipeline.from_ilp_file(project_path)

        prediction = pipeline.get_probabilities(_load_as_xarray(input_dataset))
        assert prediction.shape == expected_prediction.shape
        assert_predictions_equal_ilastik_cross(prediction, expected_prediction)

    @pytest.mark.parametrize(
        "input_, proj",
        [
            (TestData.DATA_1_CHANNEL, TestProjects.PIXEL_CLASS_1_CHANNEL_XYC),
        ],
    )
    def test_predict_pretrained_with_axes_reordering(
        self,
        test_data_lookup: ApiTestDataLookup,
        input_,
        proj,
    ):
        project_path = test_data_lookup.find_project(proj)
        input_dataset = test_data_lookup.find_dataset(input_)

        pipeline = PixelClassificationPipeline.from_ilp_file(project_path)
        expected_prediction = _load_as_xarray(test_data_lookup.find_test_result(proj, input_, "Probabilities"))

        input_data = _load_as_xarray(input_dataset)
        input_numpy = input_data.data

        reshaped_numpy = input_numpy.reshape(1, *input_numpy.shape)
        prediction = pipeline.get_probabilities(xarray.DataArray(reshaped_numpy, dims=(("c",) + input_data.dims)))
        assert prediction.shape == expected_prediction.shape
        np.testing.assert_array_almost_equal(prediction, expected_prediction, decimal=1)

    @pytest.mark.parametrize(
        "input_, proj",
        [
            (TestData.DATA_3_CHANNEL, TestProjects.PIXEL_CLASS_1_CHANNEL_XYC),
            (TestData.DATA_1_CHANNEL, TestProjects.PIXEL_CLASS_3_CHANNEL),
        ],
    )
    def test_project_wrong_num_channels(self, test_data_lookup, input_, proj):
        project_path = test_data_lookup.find_project(proj)
        input_dataset = test_data_lookup.find_dataset(input_)

        pipeline = PixelClassificationPipeline.from_ilp_file(project_path)

        with pytest.raises(ValueError):
            pipeline.get_probabilities(_load_as_xarray(input_dataset))

    @pytest.mark.parametrize(
        "input_, proj",
        [
            (TestData.DATA_1_CHANNEL_3D, TestProjects.PIXEL_CLASS_1_CHANNEL_XYC),
            (TestData.DATA_1_CHANNEL, TestProjects.PIXEL_CLASS_3D),
        ],
    )
    def test_project_wrong_dimensionality(self, test_data_lookup, input_, proj):
        project_path = test_data_lookup.find_project(proj)
        input_dataset = test_data_lookup.find_dataset(input_)

        pipeline = PixelClassificationPipeline.from_ilp_file(project_path)

        with pytest.raises(ValueError):
            pipeline.get_probabilities(_load_as_xarray(input_dataset))

    @pytest.mark.parametrize(
        "proj",
        [
            TestProjects.PIXEL_CLASS_NO_CLASSIFIER,
            TestProjects.PIXEL_CLASS_NO_DATA,
        ],
    )
    def test_project_insufficient_data(self, test_data_lookup, proj):
        project_path = test_data_lookup.find_project(proj)
        with pytest.raises(ValidationError):
            PixelClassificationPipeline.from_ilp_file(project_path)

    @pytest.mark.parametrize(
        "input_, proj",
        [
            (TestData.DATA_1_CHANNEL, TestProjects.PIXEL_CLASS_1_CHANNEL_XY),
            (TestData.DATA_3_CHANNEL, TestProjects.PIXEL_CLASS_3_CHANNEL),
        ],
    )
    def test_legacy_operation(self, test_data_lookup: ApiTestDataLookup, input_, proj):
        project_path = test_data_lookup.find_project(proj)
        input_dataset = test_data_lookup.find_dataset(input_)

        expected_prediction = _load_as_xarray(test_data_lookup.find_test_result(proj, input_, "Probabilities"))
        with pytest.deprecated_call():
            pipeline = from_project_file(project_path)

        with pytest.deprecated_call():
            prediction = pipeline.predict(_load_as_xarray(input_dataset))

        assert prediction.shape == expected_prediction.shape
        assert_predictions_equal_ilastik_cross(prediction, expected_prediction)


class TestIlastikApiAutocontext:

    @pytest.mark.parametrize(
        "input_, proj",
        [
            (TestData.DATA_1_CHANNEL, TestProjects.AUTOCONTEXT_2D),
            (TestData.DATA_1_CHANNEL_3D, TestProjects.AUTOCONTEXT_3D),
        ],
    )
    def test_predict_pretrained(self, test_data_lookup: ApiTestDataLookup, input_, proj):
        project_path = test_data_lookup.find_project(proj)
        input_dataset = test_data_lookup.find_dataset(input_)

        expected_prediction_stage_1 = _load_as_xarray(
            test_data_lookup.find_test_result(proj, input_, "Probabilities Stage 1")
        )
        expected_prediction_stage_2 = _load_as_xarray(
            test_data_lookup.find_test_result(proj, input_, "Probabilities Stage 2")
        )
        pipeline = AutocontextPipeline.from_ilp_file(project_path)

        prediction_stage_1 = pipeline.get_probabilities_stage_1(_load_as_xarray(input_dataset))
        assert prediction_stage_1.shape == expected_prediction_stage_1.shape
        assert_predictions_equal_ilastik_cross(prediction_stage_1, expected_prediction_stage_1)

        prediction_stage_2 = pipeline.get_probabilities_stage_2(_load_as_xarray(input_dataset))
        assert prediction_stage_2.shape == expected_prediction_stage_2.shape
        assert_predictions_equal_ilastik_cross(prediction_stage_2, expected_prediction_stage_2)

    @pytest.mark.parametrize(
        "input_, proj",
        [
            (TestData.DATA_3_CHANNEL, TestProjects.AUTOCONTEXT_2D),
        ],
    )
    def test_project_wrong_num_channels(self, test_data_lookup, input_, proj):
        project_path = test_data_lookup.find_project(proj)
        input_dataset = test_data_lookup.find_dataset(input_)

        pipeline = AutocontextPipeline.from_ilp_file(project_path)

        with pytest.raises(ValueError):
            pipeline.get_probabilities_stage_2(_load_as_xarray(input_dataset))

    @pytest.mark.parametrize(
        "input_, proj",
        [
            (TestData.DATA_1_CHANNEL_3D, TestProjects.AUTOCONTEXT_2D),
            (TestData.DATA_1_CHANNEL, TestProjects.AUTOCONTEXT_3D),
        ],
    )
    def test_project_wrong_dimensionality(self, test_data_lookup, input_, proj):
        project_path = test_data_lookup.find_project(proj)
        input_dataset = test_data_lookup.find_dataset(input_)

        pipeline = AutocontextPipeline.from_ilp_file(project_path)

        with pytest.raises(ValueError):
            pipeline.get_probabilities_stage_2(_load_as_xarray(input_dataset))
