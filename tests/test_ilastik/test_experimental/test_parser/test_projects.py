from io import BytesIO
from zipfile import ZipFile

import h5py
import numpy as np
import pytest
from pydantic import ValidationError

from ilastik.experimental.parser import (
    AnimalConservationTrackingFromBinaryProject,
    AutocontextProject,
    ConservationTrackingFromBinaryProject,
    NeuralNetworkClassificationProject,
    ObjectClassificationFromSegmentationProject,
    PixelClassificationProject,
    StructuredTrackingFromBinaryProject,
    StructuredTrackingFromPredictionProject,
    TrainableDomainAdaptationProject,
)
from ilastik.experimental.parser.types.applets import InputData, ProjectBase, StructuredTracking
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
    "filename, project_type, division_weight",
    [
        ("mitocheckStructuredLearningTrackingHytraWithDivisions.ilp", StructuredTrackingFromPredictionProject, 0.13886),
        (
            "cell_tracking_challenge_15/Fluo-N2DH-SIM/01/learning-with-segmentation-gt-2017-01-17.ilp",
            StructuredTrackingFromBinaryProject,
            0.29712,
        ),
    ],
)
def test_tracking_project(data_path, filename, project_type, division_weight):
    project = project_type.from_ilp_file(data_path / "inputdata" / filename)

    assert project.tracking.parameters.division_weight == pytest.approx(division_weight)
    assert project.tracking.parameters.scales == (1, 1, 1)
    assert isinstance(project.count_classifier.classifier, ParallelVigraRfLazyflowClassifier)
    assert isinstance(project.division_classifier.classifier, ParallelVigraRfLazyflowClassifier)
    assert project.count_classifier.label_count == 2
    assert "Cell Division Features" in project.division_classifier.selected_features
    assert "Cell Division Features" in project.tracking_feature_extraction.division_features
    assert "RegionCenter" in project.tracking_feature_extraction.vigra_features["Standard Object Features"]


def test_animal_tracking_project_sets_workflow_parameters(data_path):
    path = data_path / "inputdata" / "smallVideoConservationTracking.ilp"
    with h5py.File(BytesIO(path.read_bytes()), "r+") as f:
        del f["workflowName"]
        f["workflowName"] = "Animal Conservation Tracking Workflow from Binary Image"
        del f["DivisionDetection"]
        del f["TrackingFeatureExtraction/FeatureNamesDivision"]
        # A previous run's flags must not override the workflow.
        parameters = f["ConservationTracking/Parameters"]
        parameters["withAnimalTracking"] = False
        parameters["withDivisions"][()] = True
        parameters["withMergerResolution"][()] = False
        project = AnimalConservationTrackingFromBinaryProject.model_validate(f, context={"ilp_file": path})

    assert project.tracking.parameters.with_animal_tracking
    assert not project.tracking.parameters.with_divisions
    assert not project.tracking.parameters.with_merger_resolution
    assert project.tracking.parameters.max_objects == 2
    assert project.division_classifier is None
    assert project.tracking_feature_extraction.division_features == {}
    assert isinstance(project.count_classifier.classifier, ParallelVigraRfLazyflowClassifier)


def test_animal_tracking_requires_matching_workflow(data_path):
    path = data_path / "inputdata" / "smallVideoConservationTracking.ilp"
    with pytest.raises(ValidationError, match="Expected 'Animal Conservation Tracking Workflow from Binary Image'"):
        AnimalConservationTrackingFromBinaryProject.from_ilp_file(path)


def test_conservation_tracking_requires_division_features(data_path):
    path = data_path / "inputdata" / "smallVideoConservationTracking.ilp"
    with h5py.File(BytesIO(path.read_bytes()), "r+") as f:
        del f["TrackingFeatureExtraction/FeatureNamesDivision"]
        with pytest.raises(ValidationError, match=r"TrackingFeatureExtraction\.FeatureNamesDivision"):
            ConservationTrackingFromBinaryProject.model_validate(f, context={"ilp_file": path})


@pytest.mark.parametrize("method, threshold, core_channel", [(0, 0.5, 0), (1, 0.2, 1)])
def test_tracking_project_reads_legacy_settings(data_path, method, threshold, core_channel):
    path = data_path / "inputdata" / "mitocheckStructuredLearningTracking.ilp"
    with h5py.File(BytesIO(path.read_bytes()), "r+") as f:
        f["ThresholdTwoLevels/CurOperator"][()] = method
        project = StructuredTrackingFromPredictionProject.model_validate(f, context={"ilp_file": path})

    assert project.tracking.parameters.detection_weight == pytest.approx(0.7222483426519736)
    assert project.thresholding.low_threshold == threshold
    assert project.thresholding.core_channel == core_channel


def test_tracking_parameters_use_saved_inference_settings(data_path):
    path = data_path / "inputdata" / "mitocheckStructuredLearningTrackingHytraWithDivisions.ilp"
    with h5py.File(BytesIO(path.read_bytes()), "r+") as f:
        tracking = f["StructuredTracking"]
        params = tracking["Parameters"]
        # The GUI can save weights after learning without rerunning the solver.
        params["detWeight"][()] = 5.0
        del params["divWeight"]
        del tracking["TransitionWeight"]
        params["transWeight"][()] = 0.25
        tracking["AppearanceWeight/0000"][()] = 0.125
        tracking["DisappearanceWeight/0000"][()] = 0.75
        params["max_nearest_neighbors"][()] = 4
        params["maxNearestNeighbors"][()] = 1
        params["numFramesPerSplit"][()] = 5

        model = StructuredTracking.model_validate(tracking).parameters
        assert model.detection_weight == 0.0
        assert model.division_weight == pytest.approx(0.13886)
        assert model.transition_weight == 0.25
        assert model.appearance_cost == 0.125
        assert model.disappearance_cost == 0.75
        assert model.max_nearest_neighbors == 4
        assert model.frames_per_split == 5
        assert model.solver == "Flow-based"

        del params["max_nearest_neighbors"]
        assert StructuredTracking.model_validate(tracking).parameters.max_nearest_neighbors == 1
        del params["solver"]
        params["solver"] = "unrecognized"
        with pytest.raises(ValidationError, match="solver"):
            StructuredTracking.model_validate(tracking)


def test_tracking_project_without_classifier_priors(data_path):
    path = data_path / "inputdata" / "mitocheckStructuredLearningTracking.ilp"
    with h5py.File(BytesIO(path.read_bytes()), "r+") as f:
        for applet in ("DivisionDetection", "CountClassification"):
            del f[applet]["ClassifierForests"]
            f[applet]["LabelNames"].attrs["isEmpty"] = True
        f["StructuredTracking/Parameters/withClassifierPrior"][()] = False
        f["StructuredTracking/Parameters/withDivisions"][()] = False
        del f["StructuredTracking/Parameters/cplex_timeout"]
        f["StructuredTracking/Parameters/cplex_timeout"] = 20
        project = StructuredTrackingFromPredictionProject.model_validate(f, context={"ilp_file": path})

    assert project.division_classifier.classifier is None
    assert project.count_classifier.label_names == []
    assert project.tracking.parameters.cplex_timeout == 20


def test_tracking_project_requires_matching_workflow(data_path):
    path = data_path / "inputdata" / "mitocheckStructuredLearningTrackingHytraWithDivisions.ilp"
    with pytest.raises(ValidationError, match="Expected 'Structured Learning Tracking Workflow from binary image'"):
        StructuredTrackingFromBinaryProject.from_ilp_file(path)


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
