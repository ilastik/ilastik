from shutil import copyfile
from zipfile import ZipFile

import h5py
import pytest

from . import types


@pytest.fixture(scope="session")
def test_data_lookup(data_path, tmpdir_factory) -> types.ApiTestDataLookup:
    unpacking_dir = tmpdir_factory.mktemp("api_projects")

    projects_zip = data_path / "api_projects.zip"
    with ZipFile(projects_zip) as zip:
        zip.extractall(unpacking_dir)

        known_filenames = set(data.value for data in types.TestData)
        for prj in types.TestProjects:
            known_filenames.add(prj.value)

        for result in types.ResultData:
            known_filenames.add(result.value)

        path_by_name = {}
        unknown_names = set()
        for name in zip.namelist():
            if name not in known_filenames:
                unknown_names.add(name)

            known_filenames.discard(name)
            path_by_name[name] = str(unpacking_dir / name)

        if known_filenames or unknown_names:
            unused_names_str = "\n".join(f"\t* {name}" for name in known_filenames)
            unknown_names_str = "\n".join(f"\t* {name}" for name in unknown_names)

            fail_msg = f" enum doesn't match contents of api_projects.zip."
            if unknown_names_str:
                fail_msg += f"\napi_project.zip has extra files:\n{unknown_names_str}"

            if unused_names_str:
                fail_msg += f"\nTestData & TestProjects enum have extra entries:\n{unused_names_str}"

            pytest.fail(fail_msg)

        return types.ApiTestDataLookup(path_by_name)


@pytest.fixture
def tda_project_path(data_path, test_data_lookup, tmp_path):
    # TDA stores both classifiers in one applet group. Assemble that layout from
    # the existing trained pixel classifier and the small test network.
    pixel_project = test_data_lookup.find_project(types.TestProjects.PIXEL_CLASS_3D)
    path = tmp_path / "tda.ilp"
    copyfile(pixel_project, path)
    model_path = data_path / "inputdata" / "NNLocaBatch-141b22-biov05-2d1c.ilp"
    with h5py.File(path, "r+") as project, h5py.File(model_path, "r") as neural_network:
        del project["workflowName"]
        project["workflowName"] = "Trainable Domain Adaptation (Local)"
        project.move("PixelClassification", "TrainableDomainAdaptation")
        classifier = project["TrainableDomainAdaptation"]
        neural_network.copy("NNClassApplet/BIOModel", classifier)
        classifier.create_dataset("SelectedChannels", data=[1], dtype="int64")
    return path
