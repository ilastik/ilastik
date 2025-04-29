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
from typing import Annotated, Dict, List, Literal, Optional, Tuple

import annotated_types
import h5py
import numpy
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints
from typing_extensions import Self

from ilastik.applets.base.appletSerializer.serializerUtils import deserialize_string_from_h5

from .base import (
    ABSOLUTE_CLASS,
    RELATIVE_CLASS,
    DatasetInfo,
    H5Array,
    H5Classifier,
    H5ClassifierFactory,
    H5LabelBlock,
    H5List,
    H5Literal,
    H5String,
    ILPBase,
    ILPLocationAware,
    LaneName,
    deserialize_arraylike_from_h5,
)

OCMargin = Annotated[Tuple[int, ...], annotated_types.Len(2, 3)]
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


class ObjectClassificationClassifier(ClassifierBase):
    pass


class SmootherSigma(BaseModel):
    x: Annotated[float, BeforeValidator(deserialize_arraylike_from_h5)]
    y: Annotated[float, BeforeValidator(deserialize_arraylike_from_h5)]
    z: Annotated[float, BeforeValidator(deserialize_arraylike_from_h5)]


class ThresholdTwoLevels(BaseModel):
    model_config = ConfigDict(
        arbitrary_types_allowed=True,
    )
    min_size: Annotated[int, BeforeValidator(deserialize_arraylike_from_h5)] = Field(alias="MinSize")
    max_size: Annotated[int, BeforeValidator(deserialize_arraylike_from_h5)] = Field(alias="MaxSize")
    sigmas: SmootherSigma = Field(alias="SmootherSigma")
    low_threshold: Annotated[float, BeforeValidator(deserialize_arraylike_from_h5)] = Field(alias="LowThreshold")
    high_threshold: Annotated[float, BeforeValidator(deserialize_arraylike_from_h5)] = Field(alias="HighThreshold")
    threshold_operator: Annotated[int, BeforeValidator(deserialize_arraylike_from_h5)] = Field(alias="CurOperator")
    channel: Annotated[int, BeforeValidator(deserialize_arraylike_from_h5)] = Field(alias="Channel")
    core_channel: Annotated[int, BeforeValidator(deserialize_arraylike_from_h5)] = Field(alias="CoreChannel")


class ObjectFeature(BaseModel):
    # TODO:
    # pydantic.errors.PydanticSchemaGenerationError:
    #    Unable to generate pydantic-core schema for numpy.ndarray[typing.Any, numpy.dtype[numpy.bool_]].
    # Set `arbitrary_types_allowed=True` in the model_config to ignore this error or implement
    # `__get_pydantic_core_schema__` on your type to fully support it.
    model_config = ConfigDict(
        arbitrary_types_allowed=True,
    )
    advanced: Annotated[numpy.bool_, BeforeValidator(deserialize_arraylike_from_h5)]
    detailtext: Annotated[str, BeforeValidator(deserialize_string_from_h5)]
    displaytext: Annotated[str, BeforeValidator(deserialize_string_from_h5)]
    tooltip: Annotated[str, BeforeValidator(deserialize_string_from_h5)]
    group: Optional[Annotated[str, BeforeValidator(deserialize_string_from_h5)]] = None
    margin: Optional[
        Annotated[
            OCMargin, BeforeValidator(lambda x: tuple(x.tolist())), BeforeValidator(deserialize_arraylike_from_h5)
        ]
    ] = None


class ObjectExtraction(BaseModel):
    model_config = ConfigDict(
        arbitrary_types_allowed=True,
    )

    feature_plugins: Dict[str, Dict[str, ObjectFeature]] = Field(alias="Features")
