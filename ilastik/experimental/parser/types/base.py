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
import json
import numbers
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, List, Literal, LiteralString, OrderedDict, TypeVar, Tuple, cast

import annotated_types
import h5py
import numpy
import numpy.typing as npt
from pydantic import BaseModel, BeforeValidator, Field, StringConstraints

from ilastik.applets.base.appletSerializer.legacyClassifiers import (
    deserialize_classifier,
    deserialize_classifier_factory,
)
from ilastik.applets.base.appletSerializer.serializerUtils import deserialize_string_from_h5
from lazyflow.classifiers.lazyflowClassifier import (
    LazyflowVectorwiseClassifierABC,
    LazyflowVectorwiseClassifierFactoryABC,
)


@dataclass
class _VigraAxisTags:
    key: str
    typeFlags: int
    resolution: int
    description: str


@dataclass
class LabelBlock:
    axistags: List[_VigraAxisTags]
    block_slice: str
    label_data: npt.NDArray[numpy.integer[Any]]


def deserialize_arraylike_from_h5(ds: h5py.Dataset) -> Any:
    return ds[()]


def deserialize_axistags(at_str: str) -> List[_VigraAxisTags]:
    return [_VigraAxisTags(**at) for at in json.loads(at_str)["axes"]]


def deserialize_label_block_from_h5(ds: h5py.Dataset) -> LabelBlock:
    return LabelBlock(
        axistags=deserialize_axistags(cast(str, ds.attrs["axistags"])),
        block_slice=cast(str, ds.attrs["blockSlice"]),
        label_data=ds[()],
    )


def deserialize_str_list_from_h5(str_list: h5py.Dataset) -> List[str]:
    return [x.decode() for x in str_list]


def write_level(group: h5py.Group, values: dict[str, Any]) -> None:
    for name, value in values.items():
        if isinstance(value, dict):
            write_level(group.create_group(name), value)
        elif value is None:
            group.create_group(name)
        elif isinstance(value, str):
            group.create_dataset(name, data=value.encode("utf-8"))
        elif isinstance(value, (bytes, list, tuple, numbers.Number)):
            group.create_dataset(name, data=value)
        else:
            raise ValueError(f"Cannot serialize {name!r} of type {type(value).__name__} to HDF5")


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


LaneName = Annotated[str, StringConstraints(pattern=r"lane\d{4}")]
NDShape = Annotated[Tuple[int, ...], annotated_types.Len(2, 6)]
VigraAxisTags = Annotated[List[_VigraAxisTags], BeforeValidator(deserialize_axistags)]

Tnpdt = TypeVar("Tnpdt", numpy.bool_, numpy.int64, numpy.float64)
Ts = TypeVar("Ts", bound=LiteralString)

T = TypeVar("T")

H5Array = Annotated[npt.NDArray[Tnpdt], BeforeValidator(deserialize_arraylike_from_h5)]
H5Bool = Annotated[bool, BeforeValidator(deserialize_arraylike_from_h5)]
H5Classifier = Annotated[
    LazyflowVectorwiseClassifierABC,
    BeforeValidator(deserialize_classifier),
]
H5ClassifierFactory = Annotated[LazyflowVectorwiseClassifierFactoryABC, BeforeValidator(deserialize_classifier_factory)]
H5LabelBlock = Annotated[LabelBlock, BeforeValidator(deserialize_label_block_from_h5)]
H5List = Annotated[list[T], BeforeValidator(deserialize_arraylike_from_h5)]
H5Literal = Annotated[Ts, BeforeValidator(deserialize_string_from_h5)]
H5NDShape = Annotated[
    NDShape, BeforeValidator(lambda x: tuple(x.tolist())), BeforeValidator(deserialize_arraylike_from_h5)
]
H5String = Annotated[str, BeforeValidator(deserialize_string_from_h5)]
H5VigraAxisTags = Annotated[VigraAxisTags, BeforeValidator(deserialize_string_from_h5)]


RELATIVE_CLASS = "RelativeFilesystemDatasetInfo"
ABSOLUTE_CLASS = "FilesystemDatasetInfo"


class DatasetInfo(BaseModel):
    axistags: H5VigraAxisTags
    shape: H5NDShape
    allow_labels: H5Bool | None = Field(default=None, alias="allowLabels")
    classname: H5String | None = Field(default=None, alias="__class__")
    dataset_id: H5String | None = Field(default=None, alias="datasetId")
    display_mode: H5String | None = None
    file_path: Annotated[Path, BeforeValidator(deserialize_string_from_h5)] | None = Field(
        default=None, alias="filePath"
    )
    location: H5String | None = None
    nickname: H5String | None = None
    normalize_display: H5Bool | None = Field(default=None, alias="normalizeDisplay")
    scale_locked: H5Bool = False
    working_scale: Annotated[str | int, BeforeValidator(deserialize_arraylike_from_h5)] = ""

    @property
    def tagged_shape(self) -> OrderedDict[str, int]:
        return OrderedDict((tag.key, size) for tag, size in zip(self.axistags, self.shape))
