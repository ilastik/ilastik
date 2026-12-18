from pathlib import Path

import h5py
import numpy
import pytest

from ilastik.experimental.api import ObjectClassificationPipeline, PixelClassificationPipeline
from ilastik.experimental.api._cross_validation import _cross_validate

NOTEBOOKS = Path(__file__).resolve().parents[4] / "notebooks"


@pytest.mark.parametrize(
    "pipeline_type, project_file, n_folds, expected_counts",
    [
        (PixelClassificationPipeline, "pixel_classification_api/pc.ilp", 5, [294, 838]),
        (ObjectClassificationPipeline, "object_classification_api/oc_labels.ilp", 5, [4, 5]),
        (ObjectClassificationPipeline, "object_classification_api/oc_segmentation.ilp", 2, [2, 2]),
        (ObjectClassificationPipeline, "object_classification_api/oc_probabilities.ilp", 2, [2, 2]),
    ],
)
def test_validate_notebook_training_projects(pipeline_type, project_file, n_folds, expected_counts):
    path = NOTEBOOKS / project_file
    before = path.read_bytes()
    # HDF5 refuses a writable open while this file is already open for reading.
    with h5py.File(path, "r"):
        pipeline = pipeline_type.from_ilp_file(str(path))
        classifier = pipeline._project.classifier.classifier
        counts = pipeline.cross_validate() if n_folds == 5 else pipeline.cross_validate(n_folds)

    assert counts.shape == (2, 2)
    assert numpy.issubdtype(counts.dtype, numpy.integer)
    numpy.testing.assert_array_equal(counts.sum(axis=1), expected_counts)
    assert path.read_bytes() == before
    assert pipeline._project.classifier.classifier is classifier


def test_folds_hold_out_each_training_sample_once_and_use_project_class_order():
    validated = []

    class Factory:
        def create_and_train(self, features, labels, feature_names):
            train_ids = features[:, 0].tolist()
            assert set(labels) == {1, 3}

            class Classifier:
                known_classes = [3, 1]

                def predict_probabilities(self, features):
                    ids = features[:, 0].tolist()
                    assert not set(train_ids).intersection(ids)
                    validated.extend(ids)
                    # The first column means class 3, which is predicted for all samples.
                    return numpy.tile([1, 0], (len(ids), 1))

            return Classifier()

    samples = numpy.arange(7).reshape(-1, 1)
    labels = numpy.array([1, 1, 3, 3, 3, 3, 3])
    counts = _cross_validate([samples], [labels], Factory(), n_classes=3, n_folds=4)

    assert sorted(validated) == list(range(7))
    numpy.testing.assert_array_equal(counts, [[0, 0, 2], [0, 0, 0], [0, 0, 5]])
