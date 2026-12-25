###############################################################################
#   ilastik: interactive learning and segmentation toolkit
#
#       Copyright (C) 2011-2014, the ilastik developers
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
# 		   http://ilastik.org/license.html
###############################################################################
import os
import h5py
import vigra
import numpy
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
import pytest
from qtpy.QtWidgets import QMessageBox

from ilastik.applets.dataSelection.opDataSelection import (
    OpMultiLaneDataSelectionGroup,
    DatasetInfo,
    ProjectInternalDatasetInfo,
    RelativeFilesystemDatasetInfo,
    UnsuitedAxistagsException,
)
from ilastik.applets.dataSelection.opDataSelection import ProjectInternalDatasetInfo, FilesystemDatasetInfo
from ilastik.applets.dataSelection.dataSelectionSerializer import DataSelectionSerializer


import logging

logger = logging.getLogger(__name__)

TOP_GROUP_NAME = "some_group"


@pytest.fixture
def serializer(empty_project_file, graph):
    opDataSelectionGroup = OpMultiLaneDataSelectionGroup(graph=graph)
    opDataSelectionGroup.ProjectFile.setValue(empty_project_file)
    opDataSelectionGroup.WorkingDirectory.setValue(Path(empty_project_file.filename).parent)
    opDataSelectionGroup.DatasetRoles.setValue(["Raw Data"])
    opDataSelectionGroup.DatasetGroup.resize(1)

    serializer = DataSelectionSerializer(opDataSelectionGroup, TOP_GROUP_NAME)
    return serializer


@pytest.fixture
def internal_datasetinfo(serializer, png_image) -> ProjectInternalDatasetInfo:
    project_file = serializer.topLevelOperator.ProjectFile.value
    filesystem_info = FilesystemDatasetInfo(filePath=png_image.as_posix())
    inner_path = filesystem_info.importAsLocalDataset(project_file=project_file)
    info = ProjectInternalDatasetInfo(inner_path=inner_path, project_file=project_file)
    return info


def test06(serializer, internal_datasetinfo, empty_project_file, graph):
    """
    Test the basic functionality of the v0.6 project format serializer.
    """
    serializer.topLevelOperator.DatasetGroup[0][0].setValue(internal_datasetinfo)
    empty_project_file.create_dataset("ilastikVersion", data=b"1.0.0")
    serializer.serializeToHdf5(empty_project_file, empty_project_file.filename)

    # Check for dataset existence
    dataset = empty_project_file[internal_datasetinfo.inner_path]

    # Check axistags attribute
    assert "axistags" in dataset.attrs
    axistags_json = empty_project_file[internal_datasetinfo.inner_path].attrs["axistags"]
    axistags = vigra.AxisTags.fromJSON(axistags_json)

    originalShape = serializer.topLevelOperator.Image[0].meta.shape
    originalAxisTags = serializer.topLevelOperator.Image[0].meta.axistags

    # Now we can directly compare the shape and axis ordering
    assert dataset.shape == originalShape
    assert axistags == originalAxisTags

    # Create an empty operator
    operatorToLoad = OpMultiLaneDataSelectionGroup(graph=graph)
    operatorToLoad.DatasetRoles.setValue(["Raw Data"])

    deserializer = DataSelectionSerializer(
        operatorToLoad, serializer.topGroupName
    )  # Copy the group name from the serializer we used.
    assert deserializer.base_initialized
    deserializer.deserializeFromHdf5(empty_project_file, empty_project_file.filename)

    assert len(operatorToLoad.DatasetGroup) == len(serializer.topLevelOperator.DatasetGroup)
    assert len(operatorToLoad.Image) == len(serializer.topLevelOperator.Image)

    assert operatorToLoad.Image[0].meta.shape == serializer.topLevelOperator.Image[0].meta.shape
    assert operatorToLoad.Image[0].meta.axistags == serializer.topLevelOperator.Image[0].meta.axistags


def test_serialize_and_deserialize_drange_uses_plain_numbers(serializer, png_image, empty_project_file, graph):
    info = FilesystemDatasetInfo(filePath=png_image.as_posix(), drange=(numpy.uint8(0), numpy.uint8(1)))
    assert info.drange == (0, 1)
    assert all(type(val) is int for val in info.drange)

    serializer.topLevelOperator.DatasetGroup[0][0].setValue(info)
    empty_project_file.create_dataset("ilastikVersion", data=b"1.0.0")
    serializer.serializeToHdf5(empty_project_file, empty_project_file.filename)

    operator_to_load = OpMultiLaneDataSelectionGroup(graph=graph)
    operator_to_load.DatasetRoles.setValue(["Raw Data"])
    deserializer = DataSelectionSerializer(operator_to_load, serializer.topGroupName)
    deserializer.deserializeFromHdf5(empty_project_file, empty_project_file.filename, headless=True)

    loaded_info = operator_to_load.DatasetGroup[0][0].value
    assert loaded_info.drange == (0, 1)
    assert all(type(val) is int for val in loaded_info.drange)


def write_h5_image(path: Path, shape) -> Path:
    with h5py.File(path, "w") as f:
        f.create_dataset("data", data=numpy.zeros(shape, dtype="uint8"))
    return path / "data"


def stored_path(project_file) -> Path:
    return Path(project_file[f"{TOP_GROUP_NAME}/infos/lane0000/Raw Data/filePath"][()].decode("utf-8"))


def save_project_and_delete_image(serializer, project_file, directory, info_class):
    image = write_h5_image(directory / "image.h5", (20, 30))
    info = info_class(filePath=str(image), project_file=project_file)
    serializer.topLevelOperator.DatasetGroup[0][0].setValue(info)
    project_file.create_dataset("ilastikVersion", data=b"1.0.0")
    serializer.serializeToHdf5(project_file, project_file.filename)
    serializer.topLevelOperator.DatasetGroup.resize(0)  # Release the image, so it can be deleted
    image.parent.unlink()


def load_and_select(project_file, graph, selected_image: Path):
    """Load the project, answering "Yes" to the "Missing file" dialog and then selecting `selected_image`"""
    operator = OpMultiLaneDataSelectionGroup(graph=graph)
    operator.DatasetRoles.setValue(["Raw Data"])
    deserializer = DataSelectionSerializer(operator, TOP_GROUP_NAME)
    with (
        patch("qtpy.QtWidgets.QMessageBox.question", return_value=QMessageBox.Yes),
        patch("ilastik.widgets.ImageFileDialog.ImageFileDialog") as dialog,
    ):
        dialog.return_value.getSelectedPaths.return_value = [selected_image]
        deserializer.deserializeFromHdf5(project_file, project_file.filename, headless=False)
    return deserializer, operator


@pytest.mark.parametrize("info_class", [FilesystemDatasetInfo, RelativeFilesystemDatasetInfo])
def test_failed_path_repair_does_not_change_project(serializer, empty_project_file, graph, tmp_path, info_class):
    save_project_and_delete_image(serializer, empty_project_file, tmp_path, info_class)
    path_before = stored_path(empty_project_file)
    image_3d = write_h5_image(tmp_path / "image_3d.h5", (5, 20, 30))

    with pytest.raises(UnsuitedAxistagsException):
        load_and_select(empty_project_file, graph, image_3d)

    assert stored_path(empty_project_file) == path_before


@pytest.mark.parametrize("info_class", [FilesystemDatasetInfo, RelativeFilesystemDatasetInfo])
def test_repaired_path_is_stored_only_on_save(serializer, empty_project_file, graph, tmp_path, info_class):
    save_project_and_delete_image(serializer, empty_project_file, tmp_path, info_class)
    path_before = stored_path(empty_project_file)
    new_image = write_h5_image(tmp_path / "new_image.h5", (20, 30))

    deserializer, operator = load_and_select(empty_project_file, graph, new_image)

    assert Path(operator.DatasetGroup[0][0].value.filePath) == new_image
    assert deserializer.isDirty()
    assert stored_path(empty_project_file) == path_before

    deserializer.serializeToHdf5(empty_project_file, empty_project_file.filename)

    assert stored_path(empty_project_file) == new_image


def test_path_repair_in_read_only_project(serializer, empty_project_file, graph, tmp_path):
    save_project_and_delete_image(serializer, empty_project_file, tmp_path, FilesystemDatasetInfo)
    project_path = empty_project_file.filename
    empty_project_file.close()
    new_image = write_h5_image(tmp_path / "new_image.h5", (20, 30))

    with h5py.File(project_path, "r") as read_only_project:
        _, operator = load_and_select(read_only_project, graph, new_image)

        assert Path(operator.DatasetGroup[0][0].value.filePath) == new_image
