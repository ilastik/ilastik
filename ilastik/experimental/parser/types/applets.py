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
from typing import Annotated, Any, Dict, List, Literal, Optional

import h5py
import numpy
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, StringConstraints

from .base import (
    DatasetInfo,
    H5Array,
    H5Classifier,
    H5ClassifierFactory,
    H5LabelBlock,
    H5List,
    H5Literal,
    H5String,
    LaneName,
    write_level,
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

RELATIVE_CLASS = "RelativeFilesystemDatasetInfo"
ABSOLUTE_CLASS = "FilesystemDatasetInfo"


class ILPLocationAware(BaseModel):
    def model_post_init(self, context: Any) -> None:
        self._ilp_file = context["ilp_file"]

    @property
    def ilp(self) -> Any:
        return self._ilp_file


class ILPBase(BaseModel):
    def model_dump_hdf5(
        self,
        h5group: h5py.Group,
        *,
        mode: Literal["hdf5"] = "hdf5",
        include: Any = None,
        exclude: Any = None,
        exclude_unset: bool = False,
        exclude_defaults: bool = False,
        exclude_none: bool = False,
        round_trip: bool = False,
        warnings: bool = True,
    ) -> h5py.Group:
        python_model = super().model_dump(
            mode="python",
            include=include,
            exclude=exclude,
            by_alias=True,
            exclude_unset=exclude_unset,
            exclude_defaults=exclude_defaults,
            exclude_none=exclude_none,
            round_trip=round_trip,
            warnings=warnings,
        )

        write_level(h5group, python_model)
        return h5group


class ProjectBase(BaseModel):
    workflow_name: H5Literal[WorkflowName] = Field(alias="workflowName")


class InputData(BaseModel):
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


class PixelClassification(BaseModel):
    model_config = ConfigDict(
        arbitrary_types_allowed=True,
    )

    classifier: H5Classifier = Field(alias="ClassifierForests")
    classifier_factory: H5ClassifierFactory = Field(alias="ClassifierFactory")
    label_names: List[str] = Field(alias="LabelNames")
    bookmarks: OrderedDict[LaneNameNoPrefix, Annotated[bytes, BeforeValidator(lambda x: x[()].tobytes())]] = Field(
        default_factory=OrderedDict, alias="Bookmarks"
    )
    label_colors: H5Array[numpy.int64] | None = Field(default=None, alias="LabelColors")
    label_sets: OrderedDict[LaneNameLabel, OrderedDict[BlockName, H5LabelBlock]] = Field(
        default_factory=OrderedDict, alias="LabelSets"
    )
    pmap_colors: H5Array[numpy.int64] | None = Field(default=None, alias="PmapColors")
    storage_version: H5String | None = Field(default=None, alias="StorageVersion")

    @property
    def label_count(self) -> int:
        return len(self.label_names)
