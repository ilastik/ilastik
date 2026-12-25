from pathlib import Path

import h5py
import numpy
import pytest

from ilastik.applets.dataSelection.opDataSelection import (
    FilesystemDatasetInfo,
    ProjectInternalDatasetInfo,
    RelativeFilesystemDatasetInfo,
)
from ilastik.shell.headless.headlessShell import HeadlessShell
from ilastik.shell.projectManager import ProjectManager
from ilastik.workflows.pixelClassification import PixelClassificationWorkflow


@pytest.fixture
def image_path(tmp_path) -> Path:
    path = tmp_path / "project" / "images" / "raw.h5"
    path.parent.mkdir(parents=True)
    with h5py.File(path, "w") as f:
        f["data"] = numpy.arange(20 * 30, dtype="uint16").reshape((20, 30))
    return path


@pytest.fixture
def shell(tmp_path):
    project_path = str(tmp_path / "project" / "test.ilp")
    ProjectManager.createBlankProjectFile(project_path, PixelClassificationWorkflow, []).close()
    shell = HeadlessShell()
    shell.openProjectFile(project_path)
    yield shell
    shell.closeCurrentProject()


def add_lane(shell, info):
    op = shell.workflow.dataSelectionApplet.topLevelOperator
    lane = len(op.DatasetGroup)
    op.DatasetGroup.resize(lane + 1)
    op.DatasetGroup[lane][0].setValue(info)


def get_info(shell, lane=0):
    return shell.workflow.dataSelectionApplet.topLevelOperator.DatasetGroup[lane][0].value


def assert_readable(shell, image_path, lane=0):
    op = shell.workflow.dataSelectionApplet.topLevelOperator
    with h5py.File(image_path, "r") as f:
        numpy.testing.assert_array_equal(op.ImageGroup[lane][0][:].wait().squeeze(), f["data"][()])


@pytest.mark.parametrize("save_first", [True, False], ids=["clean", "dirty"])
@pytest.mark.parametrize(
    "new_dir, expected_class, expected_link",
    [
        ("project", RelativeFilesystemDatasetInfo, "images/raw.h5/data"),
        ("project/images", RelativeFilesystemDatasetInfo, "raw.h5/data"),
        (".", RelativeFilesystemDatasetInfo, "project/images/raw.h5/data"),
        ("project/subfolder", FilesystemDatasetInfo, None),
        ("elsewhere", FilesystemDatasetInfo, None),
    ],
)
def test_save_as_keeps_relative_links_working(
    shell, tmp_path, image_path, save_first, new_dir, expected_class, expected_link
):
    data_path = image_path / "data"
    info = RelativeFilesystemDatasetInfo(
        filePath=str(data_path), project_file=shell.projectManager.currentProjectFile, nickname="my image"
    )
    add_lane(shell, info)
    if save_first:
        shell.projectManager.saveProject()
    new_path = tmp_path / new_dir / "copy.ilp"
    new_path.parent.mkdir(exist_ok=True)

    shell.projectManager.saveProjectAs(str(new_path))

    new_info = get_info(shell)
    assert type(new_info) is expected_class
    assert Path(new_info.effective_path) == (Path(expected_link) if expected_link else data_path)
    assert new_info.nickname == "my image"
    assert_readable(shell, image_path)


def test_save_copy_as_keeps_original_project(shell, tmp_path, image_path):
    project_file = shell.projectManager.currentProjectFile
    add_lane(shell, RelativeFilesystemDatasetInfo(filePath=str(image_path / "data"), project_file=project_file))
    shell.projectManager.saveProject()
    copy_path = tmp_path / "elsewhere" / "copy.ilp"
    copy_path.parent.mkdir()

    shell.projectManager.saveProjectSnapshot(str(copy_path))

    file_path = "Input Data/infos/lane0000/Raw Data/filePath"
    assert Path(project_file[file_path][()].decode()) == Path("images/raw.h5/data")
    assert Path(get_info(shell).effective_path) == Path("images/raw.h5/data")
    with h5py.File(copy_path, "r") as f:
        assert Path(f[file_path][()].decode()) == image_path / "data"


def test_save_as_keeps_other_links(shell, tmp_path, image_path):
    """Datasets that aren't linked by relative path are not affected by the new project location."""
    project_file = shell.projectManager.currentProjectFile
    absolute = FilesystemDatasetInfo(filePath=str(image_path / "data"), project_file=project_file)
    add_lane(shell, RelativeFilesystemDatasetInfo(filePath=str(image_path / "data"), project_file=project_file))
    add_lane(shell, absolute)
    inner_path = absolute.importAsLocalDataset(project_file=project_file)
    add_lane(shell, ProjectInternalDatasetInfo(inner_path=inner_path, project_file=project_file))
    shell.projectManager.saveProject()
    new_path = tmp_path / "elsewhere" / "copy.ilp"
    new_path.parent.mkdir()

    shell.projectManager.saveProjectAs(str(new_path))

    expected_classes = [FilesystemDatasetInfo, FilesystemDatasetInfo, ProjectInternalDatasetInfo]
    assert [type(get_info(shell, lane)) for lane in range(3)] == expected_classes
    for lane in range(3):
        assert_readable(shell, image_path, lane)
