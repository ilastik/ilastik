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
from typing import Annotated, Any, List, Literal, LiteralString, OrderedDict, TypeVar, Tuple, Union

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
    label_data: "npt.NDArray[numpy.int64]"


def deserialize_arraylike_from_h5(ds: h5py.Dataset) -> Any:
    return ds[()]


def deserialize_axistags(at_str: str) -> List[_VigraAxisTags]:
    return [_VigraAxisTags(**at) for at in json.loads(at_str)["axes"]]


def deserialize_label_block_from_h5(ds: h5py.Dataset) -> LabelBlock:
    return LabelBlock(
        axistags=deserialize_axistags(ds.attrs["axistags"]),
        block_slice=ds.attrs["blockSlice"],
        label_data=deserialize_arraylike_from_h5(ds),
    )


def deserialize_str_list_from_h5(str_list: h5py.Dataset) -> List[str]:
    return [x.decode() for x in str_list]


def ensure_encoded(val: Union[str, bytes]) -> bytes:
    if isinstance(val, str):
        val = val.encode("utf-8")

    return val


def write_level(group, dict_repr):
    for k, v in dict_repr.items():
        if isinstance(v, dict):
            new_group = group.create_group(k)

            write_level(new_group, v)
            continue
        # TODO: check optional inputs, these should be empty dicts, not None
        if v is None:
            new_group = group.create_group(k)
            continue

        if isinstance(v, (str, bytes)):
            group.create_dataset(name=k, data=ensure_encoded(v))
        elif isinstance(v, (list, tuple)):
            data = []
            for val in v:
                if isinstance(val, (str, bytes)):
                    data.append(ensure_encoded(val))
                else:
                    data.append(val)

            group.create_dataset(name=k, data=v)
        elif isinstance(v, numbers.Number):
            group.create_dataset(name=k, data=v)
        else:
            raise ValueError(f"No clue how to serialize {v} of {type(v)=} to hdf5.")

    return group


LaneName = Annotated[str, StringConstraints(pattern=r"lane\d{4}")]
NDShape = Annotated[Tuple[int, ...], annotated_types.Len(2, 6)]
VigraAxisTags = Annotated[List[_VigraAxisTags], BeforeValidator(deserialize_axistags)]

Tnpdt = TypeVar("Tnpdt", numpy.bool_, numpy.int64, numpy.float64)
Ts = TypeVar("Ts", bound=LiteralString)

T = TypeVar("T")

H5Array = Annotated[npt.NDArray[Tnpdt], BeforeValidator(deserialize_arraylike_from_h5)]
H5Classifier = Annotated[
    LazyflowVectorwiseClassifierABC,
    BeforeValidator(deserialize_classifier),
]
H5ClassifierFactory = Annotated[LazyflowVectorwiseClassifierFactoryABC, BeforeValidator(deserialize_classifier_factory)]
H5List = Annotated[list[T], BeforeValidator(deserialize_arraylike_from_h5)]
H5Literal = Annotated[Ts, BeforeValidator(deserialize_string_from_h5)]
H5NDShape = Annotated[
    NDShape, BeforeValidator(lambda x: tuple(x.tolist())), BeforeValidator(deserialize_arraylike_from_h5)
]
H5String = Annotated[str, BeforeValidator(deserialize_string_from_h5)]
H5VigraAxisTags = Annotated[VigraAxisTags, BeforeValidator(deserialize_string_from_h5)]


class DatasetInfo(BaseModel):
    axistags: H5VigraAxisTags
    allow_labels: Annotated[bool, BeforeValidator(lambda x: bool(x))] = Field(alias="allowLabels")
    classname: Annotated[
        Literal["ProjectInternalDatasetInfo", "FilesystemDatasetInfo", "RelativeFilesystemDatasetInfo"],
        BeforeValidator(deserialize_string_from_h5),
    ] = Field(alias="__class__")
    dataset_id: Annotated[str, BeforeValidator(deserialize_string_from_h5)] = Field(alias="datasetId")
    display_mode: Annotated[
        Literal["default", "grayscale", "rgba", "random-colortable", "alpha-modulated", "binary-mask"],
        BeforeValidator(deserialize_string_from_h5),
    ]
    file_path: Annotated[Path, BeforeValidator(deserialize_string_from_h5)] = Field(alias="filePath")
    location: Annotated[Literal["FileSystem", "ProjectInternal"], BeforeValidator(deserialize_string_from_h5)]
    nickname: Annotated[str, BeforeValidator(deserialize_string_from_h5)]
    normalize_display: Annotated[bool, BeforeValidator(lambda x: bool(x))] = Field(alias="normalizeDisplay")
    scale_locked: Annotated[bool, BeforeValidator(lambda x: bool(x))] = Field(default=False)
    shape: H5NDShape
    working_scale: Annotated[str, BeforeValidator(deserialize_string_from_h5)] = Field(default="")

    @property
    def tagged_shape(self) -> OrderedDict[str, int]:
        return OrderedDict((tag.key, size) for tag, size in zip(self.axistags, self.shape))
