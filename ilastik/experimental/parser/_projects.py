###############################################################################
#   ilastik: interactive learning and segmentation toolkit
#
#       Copyright (C) 2011-2026, the ilastik developers
#                                <team@ilastik.org>
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.
#
# In addition, as a special exception, the copyright holders of
# ilastik give you permission to combine ilastik with applets,
# workflows and plugins which are not covered under the GNU
# General Public License.
#
# See the LICENSE file for details. License information is also available
# on the ilastik web site at:
#          http://ilastik.org/license.html
###############################################################################
# pyright: strict

from collections.abc import Mapping
from typing import Any, ClassVar

from pydantic import Field, field_validator, model_validator

from . import types


class _PixelClassificationProjectBase(types.applets.ProjectBase):
    input_data: types.applets.InputData = Field(alias="Input Data")
    feature_matrix: types.applets.FeatureSelection = Field(alias="FeatureSelections")


class PixelClassificationProject(_PixelClassificationProjectBase):
    classifier: types.applets.PixelClassification = Field(alias="PixelClassification")


class TrainableDomainAdaptationProject(_PixelClassificationProjectBase):
    classifier: types.applets.TrainableDomainAdaptation = Field(alias="TrainableDomainAdaptation")

    @field_validator("workflow_name")
    @classmethod
    def _check_workflow(cls, name: types.applets.WorkflowName) -> types.applets.WorkflowName:
        if name not in ("Trainable Domain Adaptation (Local)", "Trainable Domain Adaptation (Local) (beta)"):
            raise ValueError(f"Expected a Trainable Domain Adaptation (Local) workflow, got {name!r}")
        return name


class AutocontextProject(types.applets.ProjectBase):
    input_data: types.applets.InputData = Field(alias="Input Data")
    feature_matrix_stage1: types.applets.FeatureSelection = Field(alias="FeatureSelections")
    classifier_stage1: types.applets.PixelClassification = Field(alias="PixelClassification")
    feature_matrix_stage2: types.applets.FeatureSelection = Field(alias="FeatureSelections01")
    classifier_stage2: types.applets.PixelClassification = Field(alias="PixelClassification01")


class NeuralNetworkClassificationProject(types.applets.ProjectBase):
    input_data: types.applets.InputData = Field(alias="Input Data")
    classifier: types.applets.NeuralNetworkClassification = Field(alias="NNClassApplet")

    @field_validator("workflow_name")
    @classmethod
    def _check_workflow(cls, name: types.applets.WorkflowName) -> types.applets.WorkflowName:
        expected = "Neural Network Classification (Local)"
        if name != expected:
            raise ValueError(f"Expected {expected!r}, got {name!r}")
        return name


class _WorkflowProjectBase(types.applets.ProjectBase):
    expected_workflow: ClassVar[types.applets.WorkflowName]

    input_data: types.applets.InputData = Field(alias="Input Data")

    @field_validator("workflow_name")
    @classmethod
    def _check_workflow(cls, name: types.applets.WorkflowName) -> types.applets.WorkflowName:
        if name != cls.expected_workflow:
            raise ValueError(f"Expected {cls.expected_workflow!r}, got {name!r}")
        return name


class _ObjectClassificationProjectBase(_WorkflowProjectBase):
    object_extraction: types.applets.ObjectExtraction = Field(alias="ObjectExtraction")
    classifier: types.applets.ObjectClassificationClassifier = Field(alias="ObjectClassification")

    @model_validator(mode="before")
    @classmethod
    def _check_preprocessing(cls, data: Any) -> Any:
        # fillmissing is an undocumented CLI arg
        if isinstance(data, Mapping) and "FillMissingSlices" in data:
            raise ValueError("This project requires Fill Missing Slices preprocessing of the raw input")
        return data


class ObjectClassificationFromSegmentationProject(_ObjectClassificationProjectBase):
    expected_workflow = "Object Classification (from binary image)"


class ObjectClassificationFromLabelImageProject(_ObjectClassificationProjectBase):
    expected_workflow = "Object Classification (from label image)"


class ObjectClassificationFromProbabilitiesProject(_ObjectClassificationProjectBase):
    expected_workflow = "Object Classification (from prediction image)"
    threshdolding: types.applets.ThresholdTwoLevels = Field(alias="ThresholdTwoLevels")


class _TrackingProjectBase(_WorkflowProjectBase):
    count_classifier: types.applets.TrackingClassifier = Field(alias="CountClassification")


class _AnimalConservationTrackingProjectBase(_TrackingProjectBase):
    tracking_feature_extraction: types.applets.AnimalTrackingFeatureExtraction = Field(
        alias="TrackingFeatureExtraction"
    )
    tracking: types.applets.AnimalConservationTracking = Field(alias="ConservationTracking")
    division_classifier: ClassVar[None] = None


class AnimalConservationTrackingFromBinaryProject(_AnimalConservationTrackingProjectBase):
    expected_workflow = "Animal Conservation Tracking Workflow from Binary Image"


class AnimalConservationTrackingFromPredictionProject(_AnimalConservationTrackingProjectBase):
    expected_workflow = "Animal Conservation Tracking Workflow from Prediction Image"
    thresholding: types.applets.ThresholdTwoLevels = Field(alias="ThresholdTwoLevels")


class _TrackingProjectWithDivisions(_TrackingProjectBase):
    tracking_feature_extraction: types.applets.TrackingFeatureExtraction = Field(alias="TrackingFeatureExtraction")
    division_classifier: types.applets.TrackingClassifier = Field(alias="DivisionDetection")


class _ConservationTrackingProjectBase(_TrackingProjectWithDivisions):
    tracking: types.applets.ConservationTracking = Field(alias="ConservationTracking")


class ConservationTrackingFromBinaryProject(_ConservationTrackingProjectBase):
    expected_workflow = "Automatic Tracking Workflow (Conservation Tracking) from binary image"


class ConservationTrackingFromPredictionProject(_ConservationTrackingProjectBase):
    expected_workflow = "Automatic Tracking Workflow (Conservation Tracking) from prediction image"
    thresholding: types.applets.ThresholdTwoLevels = Field(alias="ThresholdTwoLevels")


class _StructuredTrackingProjectBase(_TrackingProjectWithDivisions):
    tracking: types.applets.StructuredTracking = Field(alias="StructuredTracking")


class StructuredTrackingFromBinaryProject(_StructuredTrackingProjectBase):
    expected_workflow = "Structured Learning Tracking Workflow from binary image"


class StructuredTrackingFromPredictionProject(_StructuredTrackingProjectBase):
    expected_workflow = "Structured Learning Tracking Workflow from prediction image"
    thresholding: types.applets.ThresholdTwoLevels = Field(alias="ThresholdTwoLevels")
