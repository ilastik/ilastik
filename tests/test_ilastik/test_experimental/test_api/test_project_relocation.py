from dataclasses import replace
from pathlib import Path
from shutil import copyfile

import h5py
import pytest
from ilastik.applets.dataSelection.opDataSelection import FilesystemDatasetInfo, RelativeFilesystemDatasetInfo
from ilastik.experimental.api import PixelClassificationPipeline
from ilastik.experimental.parser import PixelClassificationProject

from .test_pipelines import _load_as_xarray, assert_predictions_equal_ilastik_cross
from ..types import ApiTestDataLookup, TestData, TestProjects


def test_manually_publish_pixel_classification_project(test_data_lookup: ApiTestDataLookup, tmp_path: Path):
    proj = TestProjects.PIXEL_CLASS_1_CHANNEL_XYC  # contains DATA_1_CHANNEL as input data *via absolute link*
    input_ = TestData.DATA_1_CHANNEL
    project_path = Path(test_data_lookup.find_project(proj))
    input_dataset = test_data_lookup.find_dataset(input_)
    input_path = Path(input_dataset.path)

    with h5py.File(project_path, "r") as f:
        project = PixelClassificationProject.model_validate(f)

    (lane_name,) = project.input_data.infos
    raw_role = project.input_data.role_names[0]
    raw_data = project.input_data.infos[lane_name][raw_role]
    assert raw_data is not None
    assert raw_data.classname == "FilesystemDatasetInfo", "expected raw data to be linked absolute, not relative"
    assert raw_data.file_path is not None
    assert raw_data.file_path.root
    assert raw_data.file_path.name == input_path.name

    # copy project file (still functional, the input data file is still at the stored absolute path)
    publish_dir = tmp_path / "published"
    publish_dir.mkdir(parents=True, exist_ok=True)
    published_project_path = publish_dir / project_path.name
    copyfile(project_path, published_project_path)

    # rewrite DatasetInfo in project copy from absolute to relative
    raw_data_group = f"Input Data/infos/{lane_name}/{raw_role}"
    relative_input_path = Path("training_data") / input_path.name
    with h5py.File(published_project_path, "r+") as f:
        raw_group = f[raw_data_group]
        del raw_group["filePath"]
        raw_group["filePath"] = relative_input_path.as_posix().encode("utf-8")
        del raw_group["__class__"]
        raw_group["__class__"] = b"RelativeFilesystemDatasetInfo"

    # there is no file at the relative path right now, so loading the project inside ilastik would break
    with h5py.File(published_project_path, "r") as f:
        with pytest.raises(FileNotFoundError) as error:
            FilesystemDatasetInfo.from_h5_group(f[raw_data_group])  # mock ilastik GUI loading
    assert Path(error.value.filename) == relative_input_path

    # copy input data file
    (publish_dir / relative_input_path.parent).mkdir(parents=True)
    copyfile(input_path, publish_dir / relative_input_path)

    with h5py.File(published_project_path, "r") as f:
        FilesystemDatasetInfo.from_h5_group(f[raw_data_group])  # works now that the file exists

    # at this point we should just be able to relocate the whole folder without breaking anything
    moved_dir = publish_dir.rename(tmp_path / "moved")
    moved_project_path = moved_dir / project_path.name
    with h5py.File(moved_project_path, "r") as f:
        moved_project = PixelClassificationProject.model_validate(f)
        moved_raw_data = moved_project.input_data.infos[lane_name][raw_role]
        assert moved_raw_data is not None
        assert moved_raw_data.classname == "RelativeFilesystemDatasetInfo"
        assert moved_raw_data.file_path == relative_input_path

        resolved_input_path = RelativeFilesystemDatasetInfo.from_h5_group(f[raw_data_group]).filePath

    assert Path(resolved_input_path) == moved_dir / relative_input_path
    moved_dataset = replace(input_dataset, path=resolved_input_path)
    expected_prediction = _load_as_xarray(test_data_lookup.find_test_result(proj, input_, "Probabilities"))
    pipeline = PixelClassificationPipeline.from_ilp_file(str(moved_project_path))

    prediction = pipeline.get_probabilities(_load_as_xarray(moved_dataset))
    assert prediction.shape == expected_prediction.shape
    assert_predictions_equal_ilastik_cross(prediction, expected_prediction)
