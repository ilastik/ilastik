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
from collections import OrderedDict
from pathlib import Path
from typing import Annotated, Any, Dict, List, Literal, Optional

import h5py
import numpy
from pydantic import AliasChoices, BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints, model_validator
from typing_extensions import Self

from .base import (
    ABSOLUTE_CLASS,
    RELATIVE_CLASS,
    DatasetInfo,
    H5Array,
    H5Bool,
    H5Classifier,
    H5ClassifierFactory,
    H5Float,
    H5Int,
    H5LabelBlock,
    H5List,
    H5Literal,
    H5OCMargin,
    H5String,
    ILPBase,
    ILPLocationAware,
    LaneName,
    ObjectFeature,
    SmootherSigma,
    deserialize_arraylike_from_h5,
)

BlockName = Annotated[str, StringConstraints(pattern=r"block\d{4}")]
LaneNameLabel = Annotated[str, StringConstraints(pattern=r"labels\d{3}")]
LaneNameNoPrefix = Annotated[str, StringConstraints(pattern=r"\d{4}")]

WorkflowName = Literal[
    "Animal Conservation Tracking Workflow from Binary Image",
    "Animal Conservation Tracking Workflow from Prediction Image",
    "AutocontextTwoStage",
    "Automatic Tracking Workflow (Conservation Tracking) from binary image",
    "Automatic Tracking Workflow (Conservation Tracking) from prediction image",
    "Carving",
    "Cell Density Counting",
    "Data Conversion",
    "Edge Training With Multicut",
    "Manual Tracking Workflow",
    "Neural Network Classification (Local)",
    "Neural Network Classification (Remote)",
    "Object Classification (from binary image)",
    "Object Classification (from label image)",
    "Object Classification (from pixel classification)",
    "Object Classification (from prediction image)",
    "Pixel Classification",
    "Structured Learning Tracking Workflow from binary image",
    "Structured Learning Tracking Workflow from prediction image",
    "Trainable Domain Adaptation (Local) (beta)",
    "Trainable Domain Adaptation (Local)",
]


class ProjectBase(ILPBase, ILPLocationAware):
    workflow_name: H5Literal[WorkflowName] = Field(alias="workflowName")

    @classmethod
    def from_ilp_file(cls, path: str | Path) -> Self:
        """Load a project and retain its path for resolving relative links."""
        with h5py.File(path, "r") as f:
            return cls.model_validate(f, context={"ilp_file": path})


class InputData(ILPBase):
    role_names: List[str] = Field(alias="Role Names")
    infos: OrderedDict[
        LaneName, Dict[str, Annotated[Optional[DatasetInfo], BeforeValidator(lambda x: None if len(x) == 0 else x)]]
    ]

    @property
    def _last_lane(self):
        last_lane_name = next(reversed(self.infos))
        return self.infos[last_lane_name]

    @property
    def axis_order(self) -> str:
        """Returns the axis keys of the last lane as a string"""
        last_lane = self._last_lane
        base_role_name = self.role_names[0]  # should usually be 'Raw Data'
        base_info = last_lane[base_role_name]
        assert base_info
        return "".join(ax.key for ax in base_info.axistags)

    @property
    def num_channels(self) -> int:
        """Returns the number for channels in the last lane"""
        last_lane = self._last_lane
        base_role_name = self.role_names[0]  # should usually be 'Raw Data'
        base_info = last_lane[base_role_name]
        assert base_info
        n_channels = 1
        for ind, at in enumerate(base_info.axistags):
            if at.key == "c":
                n_channels = base_info.shape[ind]
                break
        return n_channels

    @property
    def spatial_axes(self):
        return "".join(ax for ax in self.axis_order if ax in "xyz")


class FeatureSelection(BaseModel):
    model_config = ConfigDict(
        arbitrary_types_allowed=True,
    )
    compute_in_2d: H5Array[numpy.bool_] = Field(alias="ComputeIn2d")
    feature_ids: H5List[str] = Field(alias="FeatureIds")
    scales: H5List[float] = Field(alias="Scales")
    selections: H5Array[numpy.bool_] = Field(alias="SelectionMatrix")
    storage_version: H5String = Field(alias="StorageVersion")

    @property
    def features_per_scale(self) -> Dict[float, List[str]]:
        sigmas: Dict[float, List[str]] = {}
        feature_matrix = self.selections
        sigma_values = self.scales
        feature_names = self.feature_ids

        for i, sigma in enumerate(sigma_values):
            sigmas[sigma] = [feature_names[ind] for ind, x in enumerate(feature_matrix[:, i]) if x]

        return sigmas


class ClassifierBase(BaseModel):
    model_config = ConfigDict(
        arbitrary_types_allowed=True,
    )
    classifier: H5Classifier = Field(alias="ClassifierForests")
    label_names: List[str] = Field(alias="LabelNames")

    @property
    def label_count(self) -> int:
        return len(self.label_names)


class PixelClassification(ClassifierBase):
    model_config = ConfigDict(
        arbitrary_types_allowed=True,
    )

    classifier_factory: H5ClassifierFactory = Field(alias="ClassifierFactory")
    bookmarks: OrderedDict[LaneNameNoPrefix, Annotated[bytes, BeforeValidator(lambda x: x[()].tobytes())]] = Field(
        default_factory=OrderedDict, alias="Bookmarks"
    )
    label_colors: H5Array[numpy.int64] | None = Field(default=None, alias="LabelColors")
    label_sets: OrderedDict[LaneNameLabel, OrderedDict[BlockName, H5LabelBlock]] = Field(
        default_factory=OrderedDict, alias="LabelSets"
    )
    pmap_colors: H5Array[numpy.int64] | None = Field(default=None, alias="PmapColors")
    storage_version: H5String | None = Field(default=None, alias="StorageVersion")


class _BioImageIOModel(BaseModel):
    model_package: Annotated[bytes, BeforeValidator(lambda dataset: dataset[()].tobytes())] = Field(alias="BIOModel")


class NeuralNetworkClassification(_BioImageIOModel):
    label_names: List[str] = Field(default_factory=list, alias="LabelNames")


def _read_serial_list(dataset: h5py.Dataset) -> list[Any]:
    # SerialListSlot writes a placeholder element for an empty list.
    return [] if dataset.attrs.get("isEmpty", False) else dataset[()].tolist()


class TrainableDomainAdaptation(PixelClassification, _BioImageIOModel):
    selected_channels: Annotated[list[int], BeforeValidator(_read_serial_list)] = Field(
        default_factory=list, alias="SelectedChannels"
    )


class ObjectClassificationClassifier(ClassifierBase):
    selected_features: Dict[str, Dict[str, ObjectFeature]] = Field(alias="SelectedFeatures")


class ThresholdTwoLevels(BaseModel):
    model_config = ConfigDict(
        arbitrary_types_allowed=True,
    )
    min_size: H5Int = Field(alias="MinSize")
    max_size: H5Int = Field(alias="MaxSize")
    sigmas: SmootherSigma = Field(alias="SmootherSigma")
    low_threshold: H5Float = Field(alias="LowThreshold")
    high_threshold: H5Float = Field(alias="HighThreshold")
    threshold_operator: H5Int = Field(alias="CurOperator")
    channel: H5Int = Field(alias="Channel")
    core_channel: H5Int = Field(default=0, alias="CoreChannel")

    @model_validator(mode="before")
    @classmethod
    def _read_legacy_threshold(cls, data: Any) -> Any:
        if not isinstance(data, h5py.Group) or "CurOperator" not in data:
            return data
        # Match ThresholdTwoLevelsSerializer for projects saved before separate core channels.
        from ilastik.applets.thresholdTwoLevels.opThresholdTwoLevels import ThresholdMethod

        method = data["CurOperator"][()]
        if method == ThresholdMethod.SIMPLE and "SingleThreshold" in data:
            return {**data, "LowThreshold": data["SingleThreshold"]}
        if (
            method in (ThresholdMethod.HYSTERESIS, ThresholdMethod.IPHT)
            and "CoreChannel" not in data
            and "Channel" in data
        ):
            return {**data, "CoreChannel": data["Channel"]}
        return data


class ObjectExtraction(BaseModel):
    model_config = ConfigDict(
        arbitrary_types_allowed=True,
    )

    feature_plugins: Dict[str, Dict[str, ObjectFeature]] = Field(alias="Features")


class TrackingFeature(BaseModel):
    # Tracking's preconfigured features omit the GUI descriptions used by object classification.
    margin: H5OCMargin | None = None


TrackingFeatureSelection = dict[str, dict[str, TrackingFeature]]


class TrackingFeatureExtraction(BaseModel):
    vigra_features: TrackingFeatureSelection = Field(alias="FeatureNamesVigra")
    division_features: TrackingFeatureSelection = Field(alias="FeatureNamesDivision")


class AnimalTrackingFeatureExtraction(TrackingFeatureExtraction):
    division_features: TrackingFeatureSelection = Field(default_factory=dict, alias="FeatureNamesDivision")


class TrackingClassifier(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)

    classifier: H5Classifier | None = Field(default=None, alias="ClassifierForests")
    label_names: Annotated[list[str], BeforeValidator(_read_serial_list)] = Field(
        default_factory=list, alias="LabelNames"
    )
    selected_features: TrackingFeatureSelection = Field(alias="SelectedFeatures")
    max_num_objects: H5Int = Field(alias="MaxNumObj")

    @property
    def label_count(self) -> int:
        return len(self.label_names)


class TrackingParameters(BaseModel):
    """Inference settings. The input movie supplies the spatial and temporal bounds at runtime."""

    size_range: Annotated[tuple[int, int], BeforeValidator(deserialize_arraylike_from_h5)]
    scales: Annotated[tuple[float, float, float], BeforeValidator(deserialize_arraylike_from_h5)]
    max_distance: H5Float = Field(alias="maxDist")
    max_objects: H5Int = Field(alias="maxObj")
    division_threshold: H5Float = Field(alias="divThreshold")
    average_size: H5List[float] = Field(alias="avgSize")
    with_tracklets: H5Bool = Field(alias="withTracklets")
    size_dependent: H5Bool = Field(alias="sizeDependent")
    detection_weight: H5Float = Field(alias="detWeight")
    division_weight: H5Float = Field(alias="divWeight")
    transition_weight: H5Float = Field(alias="transWeight")
    with_divisions: H5Bool = Field(alias="withDivisions")
    with_animal_tracking: H5Bool = Field(default=False, alias="withAnimalTracking")
    with_optical_correction: H5Bool = Field(alias="withOpticalCorrection")
    with_classifier_prior: H5Bool = Field(alias="withClassifierPrior")
    with_merger_resolution: H5Bool = Field(alias="withMergerResolution")
    border_aware_width: H5Float = Field(alias="borderAwareWidth")
    with_arma_coordinates: H5Bool = Field(alias="withArmaCoordinates")
    cplex_timeout: Annotated[int | str, BeforeValidator(deserialize_arraylike_from_h5)]
    appearance_cost: H5Float = Field(alias="appearanceCost")
    disappearance_cost: H5Float = Field(alias="disappearanceCost")
    max_nearest_neighbors: H5Int = Field(
        default=3, validation_alias=AliasChoices("max_nearest_neighbors", "maxNearestNeighbors")
    )
    frames_per_split: H5Int = Field(default=0, alias="numFramesPerSplit")
    solver: H5Literal[Literal["Flow-based", "ILP"]] = "Flow-based"


class ConservationTracking(BaseModel):
    parameters: TrackingParameters = Field(alias="Parameters")


class AnimalConservationTracking(ConservationTracking):
    @model_validator(mode="after")
    def _set_animal_mode(self) -> Self:
        # The animal workflow sets these when connecting a lane, independently
        # of the parameters saved by the last tracking run.
        self.parameters = self.parameters.model_copy(update={"with_animal_tracking": True, "with_divisions": False})
        return self


class StructuredTracking(ConservationTracking):
    @model_validator(mode="before")
    @classmethod
    def _read_tracking_weights(cls, data: Any) -> Any:
        if not isinstance(data, h5py.Group) or "Parameters" not in data:
            return data
        # Parameters describes the last run. Learning or editing weights in the
        # GUI updates the separate weight slots even before tracking runs again.
        parameters = dict(data["Parameters"])
        for weight, key in (
            ("DetectionWeight", "detWeight"),
            ("DivisionWeight", "divWeight"),
            ("TransitionWeight", "transWeight"),
            ("AppearanceWeight", "appearanceCost"),
            ("DisappearanceWeight", "disappearanceCost"),
        ):
            lane_weight = data.get(f"{weight}/0000")
            if lane_weight is not None:
                parameters[key] = lane_weight
        return {"Parameters": parameters}
