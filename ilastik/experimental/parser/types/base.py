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
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, List, Literal, LiteralString, OrderedDict, TypeVar, Tuple, cast

import annotated_types
import h5py
import numpy
import numpy.typing as npt
from pydantic import (
    BaseModel,
    BeforeValidator,
    Field,
    FieldSerializationInfo,
    PrivateAttr,
    SerializationInfo,
    SerializerFunctionWrapHandler,
    StringConstraints,
    field_serializer,
    model_serializer,
)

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
        elif isinstance(value, (bytes, list, tuple, numbers.Number, numpy.ndarray)):
            group.create_dataset(name, data=value)
        else:
            raise ValueError(f"Cannot serialize {name!r} of type {type(value).__name__} to HDF5")


def _deep_zip_h5(original: h5py.Group, new: h5py.Group) -> Iterator[tuple[h5py.Group, str, h5py.Group | h5py.Dataset]]:
    """Recursively iterate over (original_group, key, new_value) tuples. For deep compare/replace.
    Enforces `new` never contains a Group where `original` has a Dataset or vice-versa."""
    for key in cast(Iterator[str], iter(new)):
        new_value = cast("h5py.Group | h5py.Dataset", new[key])
        existing = original.get(key)
        if isinstance(existing, h5py.Group) and isinstance(new_value, h5py.Group):
            yield from _deep_zip_h5(existing, new_value)
        elif existing is None or (isinstance(existing, h5py.Dataset) and isinstance(new_value, h5py.Dataset)):
            yield original, key, new_value
        else:
            raise ValueError(f"Cannot replace {key!r} in {original.name!r} with a different HDF5 object type")


class ILPLocationAware(BaseModel):
    _ilp_file: Path = PrivateAttr()

    def model_post_init(self, context: Any) -> None:
        super().model_post_init(context)
        if not isinstance(context, Mapping) or (ilp_file := context.get("ilp_file")) is None:
            raise ValueError("Pass the source project path in validation context as 'ilp_file'")
        self._ilp_file = Path(ilp_file).absolute()

    @property
    def ilp(self) -> Path:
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
        """Write the selected model fields into an HDF5 group, retaining other entries."""
        values = self.model_dump(
            mode=mode,
            include=include,
            exclude=exclude,
            by_alias=True,
            exclude_unset=exclude_unset,
            exclude_defaults=exclude_defaults,
            exclude_none=exclude_none,
            round_trip=round_trip,
            warnings=warnings,
        )

        # Check before messing with the real data:
        # Write into an anonymous group first in case this errors
        # (in case of an error, h5 might free up the anonymous space when the handle closes)
        staged = h5group.create_group(None)
        write_level(staged, values)
        # Enforce every to-be-written value matches the value type (Group vs Dataset) at the corresponding original key
        updates = list(_deep_zip_h5(h5group, staged))
        for sub_group, key, value in updates:
            if key in sub_group:
                del sub_group[key]
            sub_group[key] = value  # This should simply repoint the internal link; data only written once
        return h5group


LaneName = Annotated[str, StringConstraints(pattern=r"lane\d{4}")]
NDShape = Annotated[Tuple[int, ...], annotated_types.Len(2, 6)]
OCMargin = Annotated[Tuple[int, ...], annotated_types.Len(2, 3)]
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
H5Float = Annotated[float, BeforeValidator(deserialize_arraylike_from_h5)]
H5Int = Annotated[int, BeforeValidator(deserialize_arraylike_from_h5)]
H5LabelBlock = Annotated[LabelBlock, BeforeValidator(deserialize_label_block_from_h5)]
H5List = Annotated[list[T], BeforeValidator(deserialize_arraylike_from_h5)]
H5Literal = Annotated[Ts, BeforeValidator(deserialize_string_from_h5)]
H5NDShape = Annotated[
    NDShape, BeforeValidator(lambda x: tuple(x.tolist())), BeforeValidator(deserialize_arraylike_from_h5)
]
H5OCMargin = Annotated[
    OCMargin, BeforeValidator(lambda x: tuple(x.tolist())), BeforeValidator(deserialize_arraylike_from_h5)
]
H5String = Annotated[str, BeforeValidator(deserialize_string_from_h5)]
H5VigraAxisTags = Annotated[VigraAxisTags, BeforeValidator(deserialize_string_from_h5)]


class SmootherSigma(BaseModel):
    x: H5Float
    y: H5Float
    z: H5Float


class ObjectFeature(BaseModel):
    advanced: H5Bool
    detailtext: H5String
    displaytext: H5String
    tooltip: H5String
    group: H5String | None = None
    margin: H5OCMargin | None = None


RELATIVE_CLASS = "RelativeFilesystemDatasetInfo"
ABSOLUTE_CLASS = "FilesystemDatasetInfo"


class DatasetInfo(ILPBase, ILPLocationAware):
    axistags: H5VigraAxisTags
    shape: H5NDShape | None = None
    allow_labels: H5Bool | None = Field(default=None, alias="allowLabels")
    classname: H5String | None = Field(default=None, alias="__class__")
    dataset_id: H5String | None = Field(default=None, alias="datasetId")
    display_mode: H5String | None = None
    file_path: Annotated[Path, BeforeValidator(deserialize_string_from_h5)] | None = Field(
        default=None, alias="filePath"
    )
    # A saved link can be a URI or a path list. Keep the original text for consumers
    # that must distinguish those from a single filesystem path.
    file_path_text: H5String | None = Field(default=None, validation_alias="filePath", exclude=True)
    inner_path: H5String | None = None
    sequence_axis: H5String | None = None
    location: H5String | None = None
    nickname: H5String | None = None
    normalize_display: H5Bool | None = Field(default=None, alias="normalizeDisplay")
    scale_locked: H5Bool = False
    working_scale: Annotated[str | int, BeforeValidator(deserialize_arraylike_from_h5)] = ""

    @field_serializer("axistags", mode="wrap")
    def _serialize_axistags(
        self, value: List[_VigraAxisTags], handler: SerializerFunctionWrapHandler, info: FieldSerializationInfo
    ) -> Any:
        tags = handler(value)
        return json.dumps({"axes": tags}) if info.mode == "hdf5" else tags

    @field_serializer("file_path", mode="wrap")
    def _serialize_file_path(
        self, value: Path | None, handler: SerializerFunctionWrapHandler, info: FieldSerializationInfo
    ) -> Any:
        if info.mode == "hdf5" and value is not None:
            return value.as_posix()
        return handler(value)

    @model_serializer(mode="wrap")
    def _serialize_dataset_info(
        self, handler: SerializerFunctionWrapHandler, info: SerializationInfo
    ) -> dict[str, Any]:
        values = handler(self)
        if info.mode == "hdf5":
            return {name: value for name, value in values.items() if value is not None}
        return values

    def set_relative_path(self, path: str | Path) -> None:
        """Update a filesystem link to point inside the destination project directory."""
        if not self._is_filesystem_link:
            raise ValueError("Only filesystem dataset links can be made relative")
        relative_path = Path(path)
        if relative_path.anchor or not relative_path.parts or ".." in relative_path.parts:
            raise ValueError("The input path must be relative to and inside the project directory")
        self.file_path = relative_path
        self.classname = RELATIVE_CLASS

    @property
    def resolved_file_path(self) -> Path | None:
        """Resolve a relative filesystem link using the project this record was loaded from."""
        path = self.file_path
        if path is None or path.anchor or not self._is_filesystem_link:
            return path
        return self.ilp.parent / path

    @property
    def _is_filesystem_link(self) -> bool:
        return self.classname in (ABSOLUTE_CLASS, RELATIVE_CLASS) or (
            self.classname is None and self.location == "FileSystem"
        )

    @property
    def tagged_shape(self) -> OrderedDict[str, int]:
        return OrderedDict((tag.key, size) for tag, size in zip(self.axistags, self.shape))
