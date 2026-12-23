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
import shutil
import h5py
import vigra
import numpy
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
import pytest

from ilastik.applets.dataSelection.opDataSelection import (
    OpMultiLaneDataSelectionGroup,
    DatasetInfo,
    ProjectInternalDatasetInfo,
)
from ilastik.applets.dataSelection.opDataSelection import ProjectInternalDatasetInfo, FilesystemDatasetInfo
from ilastik.applets.dataSelection.dataSelectionSerializer import DataSelectionSerializer
from qtpy.QtWidgets import QMessageBox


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


class TestMovedImages:
    """
    Images were moved after the project was saved, so they can't be found when the project is opened

    xref: https://github.com/ilastik/ilastik/issues/2686
    """

    @pytest.fixture
    def user(self):
        """Clicks "Yes" if ilastik asks to look for a missing file, and then selects the next files of `user.selects`"""
        with (
            patch("qtpy.QtWidgets.QMessageBox.question") as question,
            patch("ilastik.widgets.ImageFileDialog.ImageFileDialog") as dialog,
        ):
            question.side_effect = lambda parent, title, text, buttons: QMessageBox.Yes
            question.selects = []
            dialog.return_value.getSelectedPaths.side_effect = lambda: question.selects.pop(0)
            yield question

    @pytest.fixture
    def load_after_moving(self, serializer, empty_project_file, graph, tmp_path):
        """Saves a project with these images, moves them, and returns the value of each image that is loaded again"""

        def load(moves, very_old_project=False):
            serializer.topLevelOperator.DatasetGroup.resize(len(moves))
            for lane, (old, _) in enumerate(moves):
                path = tmp_path / old
                path.parent.mkdir(parents=True, exist_ok=True)
                vigra.impex.writeImage(numpy.full((4, 5), lane, dtype="uint8"), str(path))
                info = FilesystemDatasetInfo(filePath=path.as_posix())
                serializer.topLevelOperator.DatasetGroup[lane][0].setValue(info)
            empty_project_file.create_dataset("ilastikVersion", data=b"1.0.0")
            serializer.serializeToHdf5(empty_project_file, empty_project_file.filename)

            if very_old_project:  # There were no roles yet, so a lane was a single image
                top_group = empty_project_file[serializer.topGroupName]
                del top_group["Role Names"]
                for lane in list(top_group["infos"]):
                    top_group.move(f"infos/{lane}/Raw Data", "image")
                    del top_group["infos"][lane], top_group["image/__class__"]
                    top_group.move("image", f"infos/{lane}")

            for old, new in moves:
                (tmp_path / new).parent.mkdir(parents=True, exist_ok=True)
                shutil.move(tmp_path / old, tmp_path / new)

            op_loaded = OpMultiLaneDataSelectionGroup(graph=graph)
            op_loaded.DatasetRoles.setValue(["Raw Data"])
            op_loaded.WorkingDirectory.setValue(tmp_path)
            deserializer = DataSelectionSerializer(op_loaded, serializer.topGroupName)
            deserializer.deserializeFromHdf5(empty_project_file, empty_project_file.filename, headless=False)
            assert deserializer.isDirty(), "The new paths have to be saved"
            return [image[:].wait().max() for image in op_loaded.Image]

        return load

    @pytest.mark.parametrize(
        "moves",
        [
            [("old/a.png", "new/a.png"), ("old/b.png", "new/b.png"), ("old/c.png", "new/c.png")],
            # same names in different folders
            [("old/1/a.png", "new/1/a.png"), ("old/2/a.png", "new/2/a.png"), ("old/b.png", "new/b.png")],
            # only the last folder has another name
            [("old/1/a.png", "old/one/a.png"), ("old/1/b.png", "old/one/b.png")],
        ],
    )
    def test_asks_only_once_if_images_were_moved_together(self, user, load_after_moving, tmp_path, moves):
        user.selects = [[tmp_path / moves[0][1]]]

        assert load_after_moving(moves) == list(range(len(moves)))
        assert user.call_count == 1

    def test_asks_again_if_an_image_is_somewhere_else(self, user, load_after_moving, tmp_path):
        moves = [("a.png", "new/a.png"), ("b.png", "new/b.png"), ("c.png", "other/c.png"), ("d.png", "other/d.png")]
        user.selects = [[tmp_path / "new/a.png"], [tmp_path / "other/c.png"]]

        assert load_after_moving(moves) == [0, 1, 2, 3]
        assert user.call_count == 2

    def test_user_selects_all_moved_images_at_once(self, user, load_after_moving, tmp_path):
        moves = [("old/a.png", "new/a.png"), ("old/b.png", "new/b.png"), ("old/c.png", "new/c.png")]
        user.selects = [[tmp_path / "new" / name for name in ("c.png", "a.png", "b.png")]]

        assert load_after_moving(moves) == [0, 1, 2]
        assert user.call_count == 1

    def test_asks_only_once_in_very_old_projects(self, user, load_after_moving, tmp_path):
        moves = [("old/a.png", "new/a.png"), ("old/b.png", "new/b.png")]
        user.selects = [[tmp_path / "new/a.png"]]

        assert load_after_moving(moves, very_old_project=True) == [0, 1]
        assert user.call_count == 1
