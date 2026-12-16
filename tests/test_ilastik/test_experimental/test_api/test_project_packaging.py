import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import h5py
import numpy
import pytest
import vigra
import z5py
import zarr

from ilastik import __version__
from ilastik.applets.dataSelection.opDataSelection import (
    FilesystemDatasetInfo,
    MultiscaleUrlDatasetInfo,
    RelativeFilesystemDatasetInfo,
)
from ilastik.experimental.api import (
    ProjectPackageCancelled,
    ProjectPackageError,
    export_project_package,
    inspect_project_for_packaging,
)
from ilastik.experimental.api import _project_packaging as packaging

from ..types import TestData, TestProjects


@pytest.fixture
def saved_project(tmp_path):
    """Write the API's local neural-network project layout without a trained model."""
    project = tmp_path / "source" / "Training.ilp"
    project.parent.mkdir()
    with h5py.File(project, "w") as file:
        file["workflowName"] = "Neural Network Classification (Local)"
        file["ilastikVersion"] = __version__
        file["NNClassApplet/BIOModel"] = numpy.void(b"model")
        file["Input Data/Role Names"] = [b"Raw Data", b"raw data", b"Masks"]
        file.require_group("Input Data/infos")
        file.require_group("Input Data/local_data")
        file["Other Applet/Prediction Settings"] = [1, 2, 3]
    return project


def _record(file, lane, role, link, *, klass="FilesystemDatasetInfo", axis=None):
    group = file.create_group(f"Input Data/infos/lane{lane:04d}/{role}")
    group["filePath"] = link
    group["__class__"] = klass
    group["location"] = "ProjectInternal" if klass == "ProjectInternalDatasetInfo" else "FileSystem"
    group["axistags"] = vigra.defaultAxistags(f"{axis or ''}yx").toJSON()
    group["shape"] = (2, 3, 5) if axis else (3, 5)
    group["allowLabels"] = True
    group["nickname"] = b"Original name"
    if axis:
        group["sequence_axis"] = axis
    return group


def test_moves_all_local_inputs_and_leaves_other_records_unchanged(saved_project, tmp_path):
    source_dir = saved_project.parent
    (source_dir / "A").mkdir()
    (source_dir / "b").mkdir()
    first = source_dir / "A" / "z_last_name.h5"
    second = source_dir / "b" / "a_first_name.h5"
    for path, value in ((first, 1), (second, 2)):
        with h5py.File(path, "w") as container:
            container["images/raw"] = numpy.full((3, 5), value, dtype="uint8")
            container["extra"] = b"whole container"
    numpy.save(source_dir / "Mask.npy", numpy.zeros((3, 5), dtype="uint8"))
    numpy.save(source_dir / "b" / "mask.npy", numpy.ones((3, 5), dtype="uint8"))
    remote = "https://example.invalid:8000/a%20space.zarr?Token=ABC"
    embed = "/Input Data/local_data/image"
    with h5py.File(saved_project, "r+") as file:
        _record(file, 0, "Raw Data", os.path.pathsep.join(("b/*.h5/images/raw", "A/*.h5/images/raw")), axis="z")
        _record(file, 0, "raw data", "Mask.npy")
        file.create_group("Input Data/infos/lane0000/Masks")
        _record(file, 1, "raw data", "b/mask.npy")
        _record(file, 1, "Masks", embed, klass="ProjectInternalDatasetInfo")["inner_path"] = embed
        file[embed] = numpy.full((3, 5), 7, dtype="uint8")
        _record(file, 2, "Raw Data", remote, klass="MultiscaleUrlDatasetInfo")["url"] = remote
    original = saved_project.read_bytes()
    plan = inspect_project_for_packaging(saved_project).plan(tmp_path, "Package")
    assert plan.source.remote_urls == (remote,)
    assert plan.preview[0] == Path("Package/Training.ilp")
    assert len(plan.preview) == 5
    assert len({str(path).casefold() for path in plan.preview}) == len(plan.preview)

    package = export_project_package(plan)
    assert saved_project.read_bytes() == original
    assert sorted(package / path.relative_to("Package") for path in plan.preview) == sorted(
        path for path in package.rglob("*") if path.is_file()
    )
    shutil.rmtree(source_dir)
    moved = package.rename(tmp_path / "Moved [test]")

    with h5py.File(moved / saved_project.name, "r") as file:
        raw = file["Input Data/infos/lane0000/Raw Data"]
        assert raw["sequence_axis"][()] == b"z"
        assert raw["nickname"][()] == b"Original name"
        info = RelativeFilesystemDatasetInfo.from_h5_group(raw)
        assert info.sequence_axis == "z"
        assert info.laneShape == (2, 3, 5)
        for value, path, selector in zip((1, 2), info.external_paths, info.internal_paths):
            assert Path(path).is_relative_to(moved / "input_data")
            assert selector == "/images/raw"
            with h5py.File(path, "r") as container:
                numpy.testing.assert_array_equal(container[selector][()], value)
                assert container["extra"][()] == b"whole container"
        assert file["Input Data/infos/lane0002/Raw Data/filePath"].asstr()[()] == remote
        assert file["Input Data/infos/lane0002/Raw Data/url"].asstr()[()] == remote
        assert len(file["Input Data/infos/lane0000/Masks"]) == 0
        numpy.testing.assert_array_equal(file[embed][()], 7)
        numpy.testing.assert_array_equal(file["Other Applet/Prediction Settings"][()], [1, 2, 3])


def test_moves_file_uri_and_n5_stores(saved_project, tmp_path):
    multiscale = saved_project.parent / "image store.zarr"
    multiscale.mkdir()
    data = numpy.arange(15, dtype="uint8").reshape(3, 5)
    for key in ("s0", "s1"):
        zarr.save(str(multiscale / key), data)
    (multiscale / ".zattrs").write_text(
        json.dumps(
            {
                "multiscales": [
                    {
                        "version": "0.4",
                        "axes": [{"name": "y", "type": "space"}, {"name": "x", "type": "space"}],
                        "datasets": [
                            {"path": "s0", "coordinateTransformations": [{"type": "scale", "scale": [1, 1]}]},
                            {"path": "s1", "coordinateTransformations": [{"type": "scale", "scale": [2, 2]}]},
                        ],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    n5 = saved_project.parent / "container.n5"
    with z5py.N5File(n5, "a") as store:
        store.create_dataset("some/data", data=data)
    url = (multiscale / "s1").as_uri()
    with h5py.File(saved_project, "r+") as file:
        group = _record(file, 0, "Raw Data", url, klass="MultiscaleUrlDatasetInfo")
        group["url"] = url
        group["working_scale"] = "s1"
        _record(file, 0, "Masks", "container.n5/some/data")

    plan = inspect_project_for_packaging(saved_project).plan(tmp_path, "Package")
    assert Path("Package/input_data/Raw Data/image store.zarr/s0/.zarray") in plan.preview
    assert Path("Package/input_data/Masks/container.n5/some/data/attributes.json") in plan.preview
    package = export_project_package(plan)
    shutil.rmtree(saved_project.parent)
    moved = package.rename(tmp_path / "Moved")

    with h5py.File(moved / saved_project.name, "r") as file:
        group = file["Input Data/infos/lane0000/Raw Data"]
        assert group["filePath"].asstr()[()] == "file:input_data/Raw%20Data/image%20store.zarr/s1"
        assert group["url"].asstr()[()] == group["filePath"].asstr()[()]
        info = MultiscaleUrlDatasetInfo.from_h5_group(group)
        assert info.url == (moved / "input_data/Raw Data/image store.zarr/s1").as_uri()
        assert info.working_scale == "s1"
        assert info.to_json_data()["url"] == group["url"].asstr()[()]
        mask = RelativeFilesystemDatasetInfo.from_h5_group(file["Input Data/infos/lane0000/Masks"])
        with z5py.N5File(mask.external_paths[0], "r") as container:
            numpy.testing.assert_array_equal(container[mask.internal_paths[0]][:], data)


def test_saves_and_reopens_a_linked_stack_with_its_axis(saved_project):
    data = numpy.zeros((3, 5), dtype="uint8")
    for index in range(2):
        vigra.impex.writeImage(vigra.taggedView(data, "yx"), str(saved_project.parent / f"slice_{index}.png"))
    with h5py.File(saved_project, "r+") as project:
        dataset = FilesystemDatasetInfo(filePath="slice_*.png", sequence_axis="t", project_file=project)
        assert dataset.to_json_data()["sequence_axis"] == b"t"
        group = project.create_group("Input Data/infos/lane0000/Raw Data")
        for key, value in dataset.to_json_data().items():
            if value is not None:
                group[key] = value
        loaded = FilesystemDatasetInfo.from_h5_group(group)
        assert loaded.sequence_axis == "t"
        assert loaded.expanded_paths == dataset.expanded_paths


def test_recovers_a_legacy_axis_for_an_internal_glob(saved_project, tmp_path):
    source = saved_project.parent / "slices.h5"
    with h5py.File(source, "w") as file:
        file["slice_0"] = numpy.zeros((3, 5), dtype="uint8")
        file["slice_1"] = numpy.ones((3, 5), dtype="uint8")
    with h5py.File(saved_project, "r+") as file:
        group = _record(file, 0, "Raw Data", "slices.h5/slice_*", axis="t")
        del group["sequence_axis"]

    plan = inspect_project_for_packaging(saved_project).plan(tmp_path, "Package")
    assert plan.preview == (
        Path("Package/Training.ilp"),
        Path("Package/input_data/Raw Data/slices.h5"),
    )
    package = export_project_package(plan)
    with h5py.File(package / saved_project.name, "r") as file:
        info = RelativeFilesystemDatasetInfo.from_h5_group(file["Input Data/infos/lane0000/Raw Data"])
        assert info.sequence_axis == "t"
        assert info.internal_paths == ["/slice_0", "/slice_1"]
    with h5py.File(saved_project, "r") as file:
        assert "sequence_axis" not in file["Input Data/infos/lane0000/Raw Data"]


def test_copies_the_content_of_a_source_symlink(saved_project, tmp_path):
    data = numpy.arange(15, dtype="uint8").reshape(3, 5)
    original = tmp_path / "absolute.npy"
    numpy.save(original, data)
    link = saved_project.parent / "relative.npy"
    try:
        link.symlink_to(original)
    except OSError as exc:
        pytest.skip(f"Cannot create symlinks in this environment: {exc}")
    with h5py.File(saved_project, "r+") as file:
        _record(file, 0, "Raw Data", link.name)

    plan = inspect_project_for_packaging(saved_project).plan(tmp_path, "Package")
    package = export_project_package(plan)
    original.unlink()
    copied = package / "input_data/Raw Data/relative.npy"
    assert not copied.is_symlink()
    numpy.testing.assert_array_equal(numpy.load(copied), data)


@pytest.mark.parametrize(
    "klass, link, message",
    [
        ("FilesystemDatasetInfo", "missing.npy", "missing.npy"),
        ("UnknownDatasetInfo", "data.npy", "Unsupported dataset type"),
        ("MultiscaleUrlDatasetInfo", "s3://bucket/data.zarr", "Unsupported dataset URL"),
        ("RelativeFilesystemDatasetInfo", "missing.h5/some/data", "missing.h5"),
    ],
)
def test_rejects_an_unusable_input_in_any_role(saved_project, klass, link, message):
    with h5py.File(saved_project, "r+") as file:
        _record(file, 2, "Masks", link, klass=klass)

    with pytest.raises(ProjectPackageError, match=message) as error:
        inspect_project_for_packaging(saved_project)
    assert "lane0002" in str(error.value)
    assert "Masks" in str(error.value)
    assert link in str(error.value)


def test_rejects_extra_unaccounted_input_records(saved_project):
    with h5py.File(saved_project, "r+") as file:
        _record(file, 0, "Unexpected", "unknown.npy")
    with pytest.raises(ProjectPackageError, match="lane0000.*Unexpected.*unknown.npy"):
        inspect_project_for_packaging(saved_project)


def test_rejects_a_missing_internal_selector_even_when_other_stack_members_exist(saved_project):
    with h5py.File(saved_project.parent / "inputs.h5", "w") as file:
        file["present"] = numpy.zeros((3, 5), dtype="uint8")
    with h5py.File(saved_project, "r+") as file:
        link = os.path.pathsep.join(("inputs.h5/present", "inputs.h5/missing"))
        _record(file, 0, "Raw Data", link, axis="z")
    with pytest.raises(ProjectPackageError, match="lane0000.*Raw Data.*inputs.h5/missing"):
        inspect_project_for_packaging(saved_project)


@pytest.mark.parametrize("external", [False, True])
def test_virtual_dataset_must_be_contained_in_its_input_file(saved_project, tmp_path, external):
    container = saved_project.parent / "container.h5"
    backing = saved_project.parent / "backing.h5" if external else container
    data = numpy.arange(15, dtype="uint8").reshape(3, 5)
    with h5py.File(backing, "w") as file:
        file["raw"] = data
    with h5py.File(container, "a") as file:
        layout = h5py.VirtualLayout(shape=data.shape, dtype=data.dtype)
        layout[:] = h5py.VirtualSource(str(backing), "raw", shape=data.shape)
        file.create_virtual_dataset("view", layout)
    with h5py.File(saved_project, "r+") as file:
        _record(file, 0, "Raw Data", "container.h5/view")

    if external:
        with pytest.raises(ProjectPackageError, match="requires .*backing.h5"):
            inspect_project_for_packaging(saved_project)
    else:
        plan = inspect_project_for_packaging(saved_project).plan(tmp_path, "Package")
        output = export_project_package(plan)
        with h5py.File(output / "input_data/Raw Data/container.h5", "r") as file:
            numpy.testing.assert_array_equal(file["view"][()], data)


@pytest.mark.parametrize("mode", ["r", "r+"])
def test_rejects_a_locked_project(saved_project, mode):
    plan = inspect_project_for_packaging(saved_project).plan(saved_project.parent, "Package")
    command = [
        sys.executable,
        "-c",
        "import h5py,sys; f=h5py.File(sys.argv[1], sys.argv[2]); print('locked', flush=True); sys.stdin.read(); f.close()",
        str(saved_project),
        mode,
    ]
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as locker:
        try:
            assert locker.stdout.readline().strip() == "locked"
            with pytest.raises(ProjectPackageError, match="locked"):
                inspect_project_for_packaging(saved_project)
            with pytest.raises(ProjectPackageError, match="locked"):
                export_project_package(plan)
        finally:
            locker.communicate(timeout=10)


def test_rejects_an_unsupported_project(saved_project):
    with h5py.File(saved_project, "r+") as project:
        del project["workflowName"]
        project["workflowName"] = "Unsupported Workflow"
    with pytest.raises(ProjectPackageError, match="Unsupported project workflow.*Unsupported Workflow"):
        inspect_project_for_packaging(saved_project)


@pytest.mark.parametrize("name", ["", ".", "..", "foo/bar", r"foo\bar", "CON", "a?", "a[1]", "name."])
def test_requires_a_single_valid_folder_name(saved_project, tmp_path, name):
    source = inspect_project_for_packaging(saved_project)
    with pytest.raises(ProjectPackageError, match="valid name"):
        source.plan(tmp_path, name)


def test_never_publishes_over_a_late_destination(saved_project, tmp_path, monkeypatch):
    plan = inspect_project_for_packaging(saved_project).plan(tmp_path, "Package")
    publish = packaging._publish_directory

    def create_destination_then_publish(staging, destination):
        destination.mkdir()
        publish(staging, destination)

    monkeypatch.setattr(packaging, "_publish_directory", create_destination_then_publish)
    with pytest.raises(FileExistsError):
        export_project_package(plan)
    assert list(plan.destination.iterdir()) == []
    assert list(tmp_path.glob(".ilastik-package-*")) == []


def test_revalidates_inputs_and_cleans_up_on_cancel(saved_project, tmp_path):
    path = saved_project.parent / "data.npy"
    numpy.save(path, numpy.zeros((3, 5), dtype="uint8"))
    with h5py.File(saved_project, "r+") as file:
        _record(file, 0, "Raw Data", "data.npy")
    plan = inspect_project_for_packaging(saved_project).plan(tmp_path, "Package")
    numpy.save(path, numpy.ones((3, 5), dtype="uint16"))
    with pytest.raises(ProjectPackageError, match="changed since preview"):
        export_project_package(plan)
    assert not plan.destination.exists()

    plan = inspect_project_for_packaging(saved_project).plan(tmp_path, "Package")
    cancel = False

    def progress(_message, percent):
        nonlocal cancel
        if percent > 0:
            cancel = True

    with pytest.raises(ProjectPackageCancelled):
        export_project_package(plan, cancelled=lambda: cancel, progress=progress)
    assert not plan.destination.exists()
    assert list(tmp_path.glob(".ilastik-package-*")) == []


def test_reports_the_staging_path_if_cleanup_fails(saved_project, tmp_path, monkeypatch):
    plan = inspect_project_for_packaging(saved_project).plan(tmp_path, "Package")

    def fail_publish(*_args):
        raise OSError("Could not publish")

    def fail_cleanup(path):
        raise PermissionError(f"Could not remove {path}")

    with monkeypatch.context() as patch:
        patch.setattr(packaging, "_publish_directory", fail_publish)
        patch.setattr(packaging.shutil, "rmtree", fail_cleanup)
        with pytest.raises(ProjectPackageError, match="Could not publish.*staging folder") as error:
            export_project_package(plan)
    (staging,) = tmp_path.glob(".ilastik-package-*")
    assert str(staging) in str(error.value)
    assert not plan.destination.exists()
    shutil.rmtree(staging)


def test_packages_a_trained_pixel_project(test_data_lookup, tmp_path):
    from ilastik.experimental.api import PixelClassificationPipeline
    from ilastik.shell.headless.headlessShell import HeadlessShell

    from .test_pipelines import _load_as_xarray, assert_predictions_equal_ilastik_cross

    kind = TestProjects.PIXEL_CLASS_1_CHANNEL_XYC
    data = TestData.DATA_1_CHANNEL
    path = tmp_path / "Training.ilp"
    shutil.copyfile(test_data_lookup.find_project(kind), path)
    input_dataset = test_data_lookup.find_dataset(data)
    with h5py.File(path, "r+") as file:
        raw = file["Input Data/infos/lane0000/Raw Data"]
        del raw["filePath"]
        raw["filePath"] = input_dataset.path

    plan = inspect_project_for_packaging(path).plan(tmp_path, "Package.h5")
    moved = export_project_package(plan).rename(tmp_path / "Moved.h5 [test]")
    moved_project = str(moved / path.name)
    shell = HeadlessShell()
    shell.openProjectFile(moved_project, force_readonly=True)
    try:
        raw = shell.workflow.dataSelectionApplet.topLevelOperator.DatasetGroup[0][0].value
        assert isinstance(raw, RelativeFilesystemDatasetInfo)
        input_dataset.path = raw.external_paths[0]
    finally:
        shell.closeCurrentProject()
    pipeline = PixelClassificationPipeline.from_ilp_file(moved_project)
    expected = _load_as_xarray(test_data_lookup.find_test_result(kind, data, "Probabilities"))
    probabilities = pipeline.get_probabilities(_load_as_xarray(input_dataset))
    assert_predictions_equal_ilastik_cross(probabilities, expected)
