from shutil import copyfile
from unittest.mock import Mock

import h5py
import numpy as np
import pytest
import vigra
import xarray as xr

from ilastik.experimental import api

pytest.importorskip("hytra")
pytest.importorskip("dpct")


def read_image(path, key="exported_data"):
    with h5py.File(path) as f:
        dataset = f[key]
        axes = vigra.AxisTags.fromJSON(dataset.attrs["axistags"]).keys()
        return xr.DataArray(dataset[()], dims=axes)


def project_for_reference_export(source, tmp_path):
    """Reproduce the historical flow solver settings used for the reference landmarks."""
    project = tmp_path / source.name
    copyfile(source, project)
    with h5py.File(project, "r+") as f:
        tracking = f["StructuredTracking"]
        params = tracking["Parameters"]
        del params["solver"]
        params["solver"] = "Flow-based"
        params["max_nearest_neighbors"][()] = 3
        tracking["DetectionWeight/0000"][()] = 10.0
    return project


def test_tracking_from_binary_image(data_path, tmp_path):
    root = data_path / "inputdata/cell_tracking_challenge_15/Fluo-N2DH-SIM"
    project = project_for_reference_export(root / "01/learning-with-segmentation-gt-2017-01-17.ilp", tmp_path)
    raw = read_image(root / "01/learningRaw-2017-01-17.h5")
    mask = read_image(root / "01_GT/SEG/learningSeg-2017-01-17.h5") != 0
    pipeline = api.StructuredTrackingFromBinaryPipeline.from_ilp_file(project)

    result = pipeline.get_tracking_result(raw.transpose("c", "y", "x", "t"), mask.isel(c=0))
    assert result.dims == raw.dims
    assert result.dtype == np.uint32
    np.testing.assert_array_equal(result != 0, mask)
    # In the workflow export these two daughters belong to the same parent.
    parent = result[0, 234, 235, 0].item()
    assert parent > 1
    assert result[-1, 199, 206, 0].item() == result[-1, 233, 243, 0].item() == parent
    assert result[-1, 287, 266, 0].item() != parent


@pytest.fixture
def prediction_inputs(data_path):
    root = data_path / "inputdata"
    project = root / "mitocheckStructuredLearningTrackingHytraWithMergers.ilp"
    raw = read_image(root / "mitocheck_2d+t/mitocheck_small_2D+t_mergers.h5", "crop_data")
    maps = read_image(root / "mitocheck_2d+t/mitocheck_small_2D+t_mergers_export.h5")
    return project, raw, maps


@pytest.fixture
def prediction_movie(prediction_inputs, tmp_path):
    source, raw, maps = prediction_inputs
    project = project_for_reference_export(source, tmp_path)
    with h5py.File(project) as f:
        frames = f["TrackingFeatureExtraction/LabelImage_v2/labelimage000"].values()
        foreground = np.stack([frame[0, :, :, 0, :] != 0 for frame in frames])
    pipeline = api.StructuredTrackingFromPredictionPipeline.from_ilp_file(project)
    return pipeline, raw, maps, foreground


def test_tracking_from_prediction_maps(prediction_movie, monkeypatch):
    from ilastik.applets.objectClassification.opObjectClassification import OpObjectPredict
    from ilastik.applets.thresholdTwoLevels.opThresholdTwoLevels import OpThresholdTwoLevels
    from ilastik.applets.tracking.conservation.opConservationTracking import OpConservationTracking
    from ilastik.applets.trackingFeatureExtraction.opTrackingFeatureExtraction import OpTrackingFeatureExtraction

    pipeline, raw, maps, foreground = prediction_movie

    def reject_reconstruction(operator, *args, **kwargs):
        pytest.fail(f"{type(operator).__name__} was constructed during inference")

    for operator in (OpTrackingFeatureExtraction, OpObjectPredict, OpThresholdTwoLevels, OpConservationTracking):
        monkeypatch.setattr(operator, "__init__", reject_reconstruction)

    result = pipeline.get_tracking_result(raw, vigra.taggedView(maps.values, maps.dims))
    assert result.dims == raw.dims
    assert result.dtype == np.uint32
    np.testing.assert_array_equal(result != 0, foreground)
    # The workflow export keeps these cells distinct when their masks merge.
    first, second = result[0, 26, 13, 0].item(), result[0, 42, 43, 0].item()
    assert first > 1 and second > 1 and first != second
    assert result[-1, 26, 0, 0].item() == first
    assert result[-1, 32, 21, 0].item() == second

    with pytest.raises(ValueError, match="sizes must match"):
        pipeline.get_tracking_result(raw, maps.isel(x=slice(1, None)))
    # Reflect the objects and shorten the movie so the previous solution cannot be reused.
    raw = raw.isel(t=slice(0, 3), x=slice(None, None, -1))
    maps = maps.isel(t=slice(0, 3), x=slice(None, None, -1))
    scaled = (maps * 100).assign_attrs(drange=(0, 100))
    result = pipeline.get_tracking_result(raw, scaled.transpose("c", "t", "x", "y"))
    np.testing.assert_array_equal(result != 0, foreground[:3, ::-1])


def test_empty_frames_and_pipeline_reuse(prediction_movie):
    pipeline, raw, maps, foreground = prediction_movie
    with pytest.raises(ValueError, match="at least two frames"):
        pipeline.get_tracking_result(raw[:1], maps[:1])

    # Separate two sets of detections with an interior gap and leave the first
    # frame empty as well. A lineage must end before the gap.
    gapped = maps.copy()
    gapped[[0, 3]] = 0
    result = pipeline.get_tracking_result(raw, gapped)
    expected_foreground = foreground.copy()
    expected_foreground[[0, 3]] = False
    np.testing.assert_array_equal(result != 0, expected_foreground)
    before = np.unique(result[2])
    after = np.unique(result[4])
    assert set(before[before > 1]).isdisjoint(after[after > 1])

    assert not pipeline.get_tracking_result(raw, xr.zeros_like(maps)).any()
    isolated = xr.zeros_like(maps)
    isolated[2] = maps[2]
    result = pipeline.get_tracking_result(raw, isolated)
    np.testing.assert_array_equal(result[2] != 0, foreground[2])
    assert not result[[0, 1, 3, 4, 5]].any()
    restored = pipeline.get_tracking_result(raw, maps)
    np.testing.assert_array_equal(restored != 0, foreground)


def test_saved_ilp_solver_receives_zero_detection_weight(prediction_inputs, monkeypatch):
    from ilastik.applets.tracking.conservation import opConservationTracking

    project, raw, maps = prediction_inputs
    pipeline = api.StructuredTrackingFromPredictionPipeline.from_ilp_file(project)
    # This project selects ILP. Capture the model at the solver boundary even
    # on installations without a licensed solver.
    solver = Mock()
    solver.track.side_effect = InterruptedError("reached ILP solver")
    monkeypatch.setattr(opConservationTracking, "mht", solver)
    with pytest.raises(InterruptedError, match="reached ILP solver"):
        pipeline.get_tracking_result(raw, maps)
    model, weights = solver.track.call_args.args
    assert model["linkingHypotheses"]
    assert weights["weights"][1] == 0.0
    assert pipeline._tracking.Parameters.value["max_nearest_neighbors"] == 2


def conservation_project(data_path, tmp_path, *, animal, prediction_shape=None):
    """Keep the trained count classifier while varying the workflow and input role."""
    from ilastik.applets.thresholdTwoLevels.opThresholdTwoLevels import ThresholdMethod

    source = data_path / "inputdata/smallVideoConservationTracking.ilp"
    if not animal and prediction_shape is None:
        return source
    project = tmp_path / "tracking.ilp"
    copyfile(source, project)
    with h5py.File(project, "r+") as f:
        del f["workflowName"]
        if animal:
            del f["DivisionDetection"]
            del f["TrackingFeatureExtraction/FeatureNamesDivision/Cell Division Features"]
            f["workflowName"] = (
                "Animal Conservation Tracking Workflow from Prediction Image"
                if prediction_shape is not None
                else "Animal Conservation Tracking Workflow from Binary Image"
            )
        else:
            f["workflowName"] = "Automatic Tracking Workflow (Conservation Tracking) from prediction image"

        if prediction_shape is not None:
            f["Input Data/Role Names"][1] = "Prediction Maps"
            lane = f["Input Data/infos/lane0000"]
            lane.move("Segmentation Image", "Prediction Maps")
            lane["Prediction Maps/shape"] = prediction_shape
            settings = f.create_group("ThresholdTwoLevels")
            settings["CurOperator"] = ThresholdMethod.SIMPLE
            settings["Channel"] = 1
            settings["LowThreshold"] = 0.5
            settings["HighThreshold"] = 0.8
            settings["MinSize"] = 0
            settings["MaxSize"] = 1_000_000
            for axis in "xyz":
                settings[f"SmootherSigma/{axis}"] = 0.0
    return project


@pytest.mark.parametrize("animal", [False, True], ids=["conservation", "animal"])
@pytest.mark.parametrize("from_predictions", [False, True], ids=["binary", "prediction"])
def test_conservation_tracking_reuses_pipeline(data_path, tmp_path, monkeypatch, from_predictions, animal):
    from ilastik.applets.objectClassification.opObjectClassification import OpObjectPredict
    from ilastik.applets.thresholdTwoLevels.opThresholdTwoLevels import OpThresholdTwoLevels
    from ilastik.applets.tracking.conservation import opConservationTracking
    from ilastik.applets.trackingFeatureExtraction.opTrackingFeatureExtraction import OpTrackingFeatureExtraction

    root = data_path / "inputdata"
    raw = read_image(root / "smallVideo.h5", "data")
    mask = read_image(root / "smallVideoSimpleSegmentation.h5") != 0
    if from_predictions:
        pipeline_type = (
            api.AnimalConservationTrackingFromPredictionPipeline
            if animal
            else api.ConservationTrackingFromPredictionPipeline
        )
        probabilities = xr.concat([xr.ones_like(mask, dtype=np.float32), xr.where(mask, 0.9, 0.1)], dim="c")
        project = conservation_project(data_path, tmp_path, animal=animal, prediction_shape=probabilities.shape)
        args = {"prediction_maps": probabilities}
    else:
        pipeline_type = (
            api.AnimalConservationTrackingFromBinaryPipeline if animal else api.ConservationTrackingFromBinaryPipeline
        )
        project = conservation_project(data_path, tmp_path, animal=animal)
        args = {"binary_image": mask.isel(c=0)}
    pipeline = pipeline_type.from_ilp_file(project)

    # This movie can yield the same labels with either merger graph.
    resolver = Mock(wraps=opConservationTracking.IlastikMergerResolver)
    monkeypatch.setattr(opConservationTracking, "IlastikMergerResolver", resolver)

    def reject_reconstruction(operator, *args, **kwargs):
        pytest.fail(f"{type(operator).__name__} was constructed during inference")

    for operator in (
        OpTrackingFeatureExtraction,
        OpObjectPredict,
        OpThresholdTwoLevels,
        opConservationTracking.OpConservationTracking,
    ):
        monkeypatch.setattr(operator, "__init__", reject_reconstruction)

    result = pipeline.get_tracking_result(raw.transpose("c", "x", "y", "t"), **args)
    assert result.dtype == np.uint32
    assert result.dims == raw.dims
    assert resolver.call_args.kwargs["withFullGraph"] is animal
    # Only the run without divisions marks false detections in this movie.
    labels = np.unique(result)
    assert len(labels[labels > 1]) == 3
    assert (1 in labels) is animal
    np.testing.assert_array_equal(result != 0, mask)

    empty_inputs = {name: xr.zeros_like(image.isel(t=slice(0, 3))) for name, image in args.items()}
    repeated = pipeline.get_tracking_result(raw[:3], **empty_inputs)
    assert repeated.shape == raw[:3].shape
    assert not repeated.any()


def test_animal_tracking_requires_trained_count_classifier(data_path, tmp_path):
    project = conservation_project(data_path, tmp_path, animal=True)
    with h5py.File(project, "r+") as f:
        del f["CountClassification/ClassifierForests"]

    with pytest.raises(ValueError, match="trained object count classifier"):
        api.AnimalConservationTrackingFromBinaryPipeline.from_ilp_file(project)


def test_conservation_tracking_without_division_classifier(data_path, tmp_path):
    root = data_path / "inputdata"
    project = tmp_path / "without-divisions.ilp"
    copyfile(root / "smallVideoConservationTracking.ilp", project)
    with h5py.File(project, "r+") as f:
        parameters = f["ConservationTracking/Parameters"]
        parameters["withDivisions"][()] = False
        del f["DivisionDetection/ClassifierForests"]

    raw = read_image(root / "smallVideo.h5", "data")
    mask = read_image(root / "smallVideoSimpleSegmentation.h5")
    pipeline = api.ConservationTrackingFromBinaryPipeline.from_ilp_file(project)
    result = pipeline.get_tracking_result(raw, mask)
    np.testing.assert_array_equal(result != 0, mask != 0)
    assert (result > 1).any()
