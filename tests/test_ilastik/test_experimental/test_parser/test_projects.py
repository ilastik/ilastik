from io import BytesIO
from zipfile import ZipFile

import h5py
import numpy as np
import pytest
from pydantic import ValidationError

from ilastik.experimental.parser import (
    AutocontextProject,
    NeuralNetworkClassificationProject,
    ObjectClassificationFromSegmentationProject,
    PixelClassificationProject,
    TrainableDomainAdaptationProject,
)
from ilastik.experimental.parser.types.applets import InputData, ProjectBase
from lazyflow.classifiers.parallelVigraRfLazyflowClassifier import (
    ParallelVigraRfLazyflowClassifier,
    ParallelVigraRfLazyflowClassifierFactory,
)

from ..types import ApiTestDataLookup, TestProjects


def test_neural_network_project_loads_embedded_model(data_path):
    path = data_path / "inputdata" / "NNLocaBatch-141b22-biov05-2d1c.ilp"
    project = NeuralNetworkClassificationProject.from_ilp_file(path)

    assert project.input_data.axis_order == "yx"
    assert project.classifier.label_names == ["Label 1"]
    with ZipFile(BytesIO(project.classifier.model_package)) as package:
        assert {"rdf.yaml", "weights.pt"}.issubset(package.namelist())


@pytest.mark.parametrize("missing_model", [True, False])
def test_neural_network_project_requires_local_workflow_and_model(data_path, missing_model):
    path = data_path / "inputdata" / "NNLocaBatch-141b22-biov05-2d1c.ilp"
    with h5py.File(BytesIO(path.read_bytes()), "r+") as f:
        if missing_model:
            del f["NNClassApplet/BIOModel"]
            error = r"NNClassApplet\.BIOModel"
        else:
            f["workflowName"][()] = "Neural Network Classification (Remote)"
            error = r"Neural Network Classification \(Local\)"
        with pytest.raises(ValidationError, match=error):
            NeuralNetworkClassificationProject.model_validate(f, context={"ilp_file": path})


def test_tda_project_loads_both_classifiers(tda_project_path):
    project = TrainableDomainAdaptationProject.from_ilp_file(tda_project_path)

    assert project.input_data.spatial_axes == "zyx"
    assert isinstance(project.classifier.classifier, ParallelVigraRfLazyflowClassifier)
    assert project.classifier.selected_channels == [1]
    with ZipFile(BytesIO(project.classifier.model_package)) as package:
        assert {"rdf.yaml", "weights.pt"}.issubset(package.namelist())


def test_tda_project_loads_beta_workflow_and_empty_selection(tda_project_path):
    with h5py.File(tda_project_path, "r+") as f:
        f["workflowName"][()] = "Trainable Domain Adaptation (Local) (beta)"
        f["TrainableDomainAdaptation/SelectedChannels"].attrs["isEmpty"] = True

    project = TrainableDomainAdaptationProject.from_ilp_file(tda_project_path)
    assert project.classifier.selected_channels == []


def test_object_classifier_feature_subset(data_path):
    with ZipFile(data_path / "test_projects.zip") as archive:
        contents = archive.read("ObjectClassification2d3c_wSeg.ilp")
    with h5py.File(BytesIO(contents), "r+") as f:
        del f["ObjectClassification/SelectedFeatures/2D Skeleton Features"]
        project = ObjectClassificationFromSegmentationProject.model_validate(f, context={"ilp_file": "binary.ilp"})

    extracted = project.object_extraction.feature_plugins
    selected = project.classifier.selected_features
    assert extracted.keys() - selected.keys() == {"2D Skeleton Features"}
    assert selected["Standard Object Features"] == extracted["Standard Object Features"]
    assert any(feature.margin is not None for feature in selected["Standard Object Features"].values())


@pytest.mark.parametrize(
    "proj, expected_workflow_name",
    [
        (TestProjects.PIXEL_CLASS_1_CHANNEL_XYC, "Pixel Classification"),
        (TestProjects.PIXEL_CLASS_3_CHANNEL, "Pixel Classification"),
        (TestProjects.AUTOCONTEXT_2D, "AutocontextTwoStage"),
        (TestProjects.AUTOCONTEXT_3D, "AutocontextTwoStage"),
    ],
)
def test_project_workflow_name(test_data_lookup: ApiTestDataLookup, proj, expected_workflow_name):
    project_path = test_data_lookup.find_project(proj)
    with h5py.File(project_path, "r") as f:
        project = ProjectBase.model_validate(f, context={"ilp_file": project_path})

    assert project.workflow_name == expected_workflow_name


def test_project_validation_requires_ilp_path(test_data_lookup: ApiTestDataLookup):
    project_path = test_data_lookup.find_project(TestProjects.PIXEL_CLASS_1_CHANNEL_XYC)
    with h5py.File(project_path, "r") as f, pytest.raises(ValidationError, match="ilp_file"):
        ProjectBase.model_validate(f)


def test_input_data_hdf5_round_trip(test_data_lookup: ApiTestDataLookup, tmp_path):
    """(Maybe) to be extended into a full project file roundtrip once the remaining properties know how to serialize"""
    project_path = test_data_lookup.find_project(TestProjects.PIXEL_CLASS_1_CHANNEL_XYC)
    input_data = PixelClassificationProject.from_ilp_file(project_path).input_data

    path = tmp_path / "input-data.ilp"
    with h5py.File(path, "w") as f:
        input_data.model_dump_hdf5(f)

    with h5py.File(path, "r") as f:
        reloaded = InputData.model_validate(f, context={"ilp_file": path})

    assert reloaded.model_dump() == input_data.model_dump()


class TestIlastikPixelClassificationParser:
    @pytest.mark.parametrize(
        "proj, expected_num_channels",
        [
            (TestProjects.PIXEL_CLASS_1_CHANNEL_XYC, 1),
            (TestProjects.PIXEL_CLASS_3_CHANNEL, 3),
        ],
    )
    def test_parse_project_number_of_channels(self, test_data_lookup: ApiTestDataLookup, proj, expected_num_channels):
        project_path = test_data_lookup.find_project(proj)
        with h5py.File(project_path, "r") as f:
            project = PixelClassificationProject.model_validate(f, context={"ilp_file": project_path})

        assert project.input_data.num_channels == expected_num_channels

    @pytest.mark.parametrize(
        "proj, expected_factory, expected_classifier",
        [
            (
                TestProjects.PIXEL_CLASS_1_CHANNEL_XYC,
                ParallelVigraRfLazyflowClassifierFactory,
                ParallelVigraRfLazyflowClassifier,
            ),
        ],
    )
    def test_parse_project_classifier(self, test_data_lookup, proj, expected_factory, expected_classifier):
        project_path = test_data_lookup.find_project(proj)

        with h5py.File(project_path, "r") as f:
            project = PixelClassificationProject.model_validate(f, context={"ilp_file": project_path})

        assert isinstance(project.classifier.classifier_factory, expected_factory)
        assert isinstance(project.classifier.classifier, expected_classifier)

    tests = [
        (
            TestProjects.PIXEL_CLASS_1_CHANNEL_XYC,
            np.array(
                [
                    [True, False, True, False, True, False, True],
                    [False, True, False, True, False, True, False],
                    [False, True, False, True, False, True, False],
                    [False, True, False, True, False, True, False],
                    [False, False, True, False, True, False, True],
                    [False, False, True, False, True, False, True],
                ]
            ),
            np.array([True, True, True, True, True, True, True]),
        ),
        (
            TestProjects.PIXEL_CLASS_3_CHANNEL,
            np.array(
                [
                    [True, True, True, True, False, False, False],
                    [False, True, True, True, False, False, False],
                    [False, True, True, True, False, False, False],
                    [False, True, True, True, False, False, False],
                    [False, True, True, True, False, False, False],
                    [False, True, True, True, False, False, False],
                ]
            ),
            np.array([True, True, True, True, True, True, True]),
        ),
        (
            TestProjects.PIXEL_CLASS_3D_2D_3D_FEATURE_MIX,
            np.array(
                [
                    [True, False, False, False, False, True, False],
                    [False, False, False, True, False, False, False],
                    [False, False, False, True, False, False, False],
                    [False, False, False, True, False, False, False],
                    [False, False, False, False, True, False, False],
                    [False, False, False, False, True, False, False],
                ]
            ),
            np.array([False, False, False, True, False, True, False]),
        ),
    ]

    @pytest.mark.parametrize("proj, expected_sel_matrix, expected_compute_in_2d", tests)
    def test_parse_project_features(self, test_data_lookup, proj, expected_sel_matrix, expected_compute_in_2d):
        project_path = test_data_lookup.find_project(proj)

        with h5py.File(project_path, "r") as f:
            project = PixelClassificationProject.model_validate(f, context={"ilp_file": project_path})

        matrix = project.feature_matrix
        assert matrix
        np.testing.assert_array_equal(matrix.selections, expected_sel_matrix)
        np.testing.assert_array_equal(matrix.compute_in_2d, expected_compute_in_2d)


class TestIlastikAutocontextParser:

    @pytest.mark.parametrize(
        "proj, expected_factory, expected_classifier",
        [
            (
                TestProjects.AUTOCONTEXT_2D,
                ParallelVigraRfLazyflowClassifierFactory,
                ParallelVigraRfLazyflowClassifier,
            ),
        ],
    )
    def test_parse_project_classifier(self, test_data_lookup, proj, expected_factory, expected_classifier):
        project_path = test_data_lookup.find_project(proj)

        with h5py.File(project_path, "r") as f:
            project: AutocontextProject = AutocontextProject.model_validate(f, context={"ilp_file": project_path})

        assert isinstance(project.classifier_stage1.classifier_factory, expected_factory)
        assert isinstance(project.classifier_stage1.classifier, expected_classifier)

        assert isinstance(project.classifier_stage2.classifier_factory, expected_factory)
        assert isinstance(project.classifier_stage2.classifier, expected_classifier)

    tests = [
        (
            TestProjects.AUTOCONTEXT_2D,
            np.array(
                [
                    [True, False, True, False, True, False, False],
                    [False, False, True, False, True, False, False],
                    [False, False, True, False, True, False, False],
                    [False, False, True, False, True, False, False],
                    [False, False, True, False, True, False, False],
                    [False, False, True, False, True, False, False],
                ]
            ),
            np.array([True, True, True, True, True, True, True]),
            np.array(
                [
                    [True, False, False, True, False, False, False],
                    [False, False, True, False, False, False, False],
                    [False, False, True, False, False, False, False],
                    [False, False, True, False, False, False, False],
                    [False, True, False, False, True, False, False],
                    [False, True, False, False, True, False, False],
                ]
            ),
            np.array([True, True, True, True, True, True, True]),
        ),
        (
            TestProjects.AUTOCONTEXT_3D,
            np.array(
                [
                    [True, False, True, False, False, False, False],
                    [False, False, True, False, False, False, False],
                    [False, False, True, False, False, False, False],
                    [False, False, True, False, False, False, False],
                    [False, False, True, False, False, False, False],
                    [False, False, True, False, False, False, False],
                ]
            ),
            np.array([False, True, True, True, True, True, True]),
            np.array(
                [
                    [True, False, False, True, False, False, False],
                    [False, False, True, False, False, False, False],
                    [False, False, True, False, False, False, False],
                    [False, False, True, False, False, False, False],
                    [False, True, False, False, False, False, False],
                    [False, True, False, False, False, False, False],
                ]
            ),
            np.array([True, False, True, True, True, True, True]),
        ),
    ]

    @pytest.mark.parametrize(
        "proj, expected_sel_matrix_1, expected_compute_in_2d_1, expected_sel_matrix_2, expected_compute_in_2d_2", tests
    )
    def test_parse_project_features(
        self,
        test_data_lookup,
        proj,
        expected_sel_matrix_1,
        expected_compute_in_2d_1,
        expected_sel_matrix_2,
        expected_compute_in_2d_2,
    ):
        project_path = test_data_lookup.find_project(proj)

        with h5py.File(project_path, "r") as f:
            project: AutocontextProject = AutocontextProject.model_validate(f, context={"ilp_file": project_path})

        matrix_1 = project.feature_matrix_stage1
        assert matrix_1
        np.testing.assert_array_equal(matrix_1.selections, expected_sel_matrix_1)
        np.testing.assert_array_equal(matrix_1.compute_in_2d, expected_compute_in_2d_1)

        matrix_2 = project.feature_matrix_stage2
        assert matrix_2
        np.testing.assert_array_equal(matrix_2.selections, expected_sel_matrix_2)
        np.testing.assert_array_equal(matrix_2.compute_in_2d, expected_compute_in_2d_2)
