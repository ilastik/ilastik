from pathlib import Path
from zipfile import ZipFile

import h5py
import numpy as np
import pytest
import vigra
import xarray as xr

from ilastik.experimental import api


def load_case(data_path, tmp_path, suffix, time_series=False):
    """Load the archived project's training inputs and fill shapes omitted by old ILPs."""
    with ZipFile(data_path / "test_projects.zip") as archive:
        path = Path(archive.extract(f"ObjectClassification2d3c_w{suffix}.ilp", tmp_path))

    inputs = {}
    with h5py.File(path, "r+") as project:
        for role, info in project["Input Data/infos/lane0000"].items():
            if "filePath" not in info:
                continue
            filename, key = info["filePath"].asstr()[()].replace("\\", "/").rsplit("/", 1)
            with h5py.File(data_path / filename, "r") as source:
                image = source[key][()]
            axes = vigra.AxisTags.fromJSON(info["axistags"].asstr()[()]).keys()
            inputs[role] = xr.DataArray(image, dims=axes)
            if time_series:
                # The forest classifies each frame independently. Use the same trained
                # classifier to exercise a two-frame project, including an empty frame.
                del info["axistags"]
                info["axistags"] = vigra.defaultAxistags("t" + "".join(axes)).toJSON()
                if "shape" in info:
                    del info["shape"]
                info["shape"] = (2,) + image.shape
            elif "shape" not in info:
                info["shape"] = image.shape
    return path, inputs


def binary_reference(data_path):
    with h5py.File(data_path / "outputdata/2d3c_wSeg_Object_Predictions.h5", "r") as f:
        return f["exported_data"][()]


def assert_class_image(actual, expected, axes="yxc"):
    assert isinstance(actual, xr.DataArray)
    assert actual.dims == tuple(axes)
    assert actual.dtype == np.uint8
    np.testing.assert_array_equal(actual.values, expected)


def test_binary_predictions(data_path, tmp_path):
    project, images = load_case(data_path, tmp_path, "Seg")
    raw, mask = images["Raw Data"], images["Segmentation Image"]
    expected = binary_reference(data_path)
    pipeline = api.ObjectClassificationFromSegmentationPipeline.from_ilp_file(project)

    assert_class_image(pipeline.get_object_predictions(raw, mask), expected)
    # Change shape, pixels, and axis order on a second call to the same pipeline.
    cropped = raw.isel(x=slice(0, 40)).transpose("c", "x", "y")
    empty_mask = vigra.taggedView(np.zeros((40, raw.sizes["y"]), dtype=np.uint8), "xy")
    assert_class_image(pipeline.get_object_predictions(cropped, empty_mask), np.zeros_like(expected[:, :40]))
    assert_class_image(pipeline.get_object_predictions(raw.transpose("x", "y", "c"), mask), expected)


def test_binary_predictions_time_series(data_path, tmp_path):
    project, images = load_case(data_path, tmp_path, "Seg", time_series=True)
    raw, mask = images["Raw Data"], images["Segmentation Image"]
    expected = binary_reference(data_path)
    pipeline = api.ObjectClassificationFromSegmentationPipeline.from_ilp_file(project)
    raw = xr.concat([raw, raw], dim="t")
    mask = xr.concat([xr.zeros_like(mask), mask], dim="t")
    assert_class_image(
        pipeline.get_object_predictions(raw, mask), np.stack([np.zeros_like(expected), expected]), "tyxc"
    )
    with pytest.raises(ValueError):
        pipeline.get_object_predictions(raw, mask.isel(t=slice(0, 1)))


def test_incompatible_inputs(data_path, tmp_path):
    project, images = load_case(data_path, tmp_path, "Seg")
    raw, mask = images["Raw Data"], images["Segmentation Image"]
    pipeline = api.ObjectClassificationFromSegmentationPipeline.from_ilp_file(project)

    with pytest.raises(ValueError):
        pipeline.get_object_predictions(raw.isel(c=slice(0, 2)), mask)
    with pytest.raises(ValueError):
        pipeline.get_object_predictions(raw, mask.isel(x=slice(1, None)))
    with pytest.raises(ValueError):
        pipeline.get_object_predictions(raw.expand_dims(z=2), mask.expand_dims(z=2))
    with pytest.raises(ValueError):
        pipeline.get_object_predictions(raw, xr.concat([mask, mask], dim="c"))


def cached_classes(project, object_ids, frame=0):
    """Paint the trained project's saved per-object probabilities into a class image."""
    with h5py.File(project, "r") as f:
        probabilities = f[f"ObjectClassification/CachedProbabilities/0000/{frame}"][()]
    predicted = probabilities.argmax(axis=1).astype(np.uint8) + 1
    predicted[0] = 0  # Row zero represents background.
    return predicted[object_ids]


def test_label_image_predictions(data_path, tmp_path):
    project, images = load_case(data_path, tmp_path, "Labels")
    raw, labels = images["Raw Data"], images["Label Image"]
    expected = cached_classes(project, labels.values)
    pipeline = api.ObjectClassificationFromLabelImagePipeline.from_ilp_file(project)

    assert_class_image(pipeline.get_object_predictions(raw, labels), expected)

    # Join the borders of two objects the trained forest assigns different classes.
    # Their IDs still distinguish them; treating them as one binary component loses a class.
    touching = labels.values.copy()
    touching[40:43, 130, 0] = 9
    touching[touching == 9] = 90
    touching[touching == 10] = 100
    assert touching[42, 130, 0] == 90
    assert touching[43, 130, 0] == 100
    result = pipeline.get_object_predictions(raw, xr.DataArray(touching, dims=labels.dims))
    assert np.all(result.values[touching == 90] == 1)
    assert np.all(result.values[touching == 100] == 2)

    # Disconnected regions with the same input ID form a single object.
    merged = labels.where(labels != 10, 9)
    result = pipeline.get_object_predictions(raw, merged)
    assert np.unique(result.values[merged.values == 9]).size == 1
