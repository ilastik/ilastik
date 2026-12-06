from types import SimpleNamespace

import h5py
import numpy as np
import pytest
import vigra

from ilastik.workflows.carving.carvingSerializer import CarvingSerializer
from ilastik.workflows.carving.opCarving import Labels, OpCarving
from ilastik.workflows.carving.watershed_segmentor import WatershedSegmentor
from lazyflow.graph import Graph


def make_carving_operator(raw, mst):
    op = OpCarving(graph=Graph())
    op.InputData.setValue(raw)
    op.FilteredInputData.setValue(raw)
    op.WriteSeeds.connect(op.InputData)
    op.UncertaintyType.setValue("none")
    op.MST.setValue(mst)
    return op


def make_serializer(op):
    wrapper = SimpleNamespace(ObjectPrefix=op.ObjectPrefix, innerOperators=[op])
    return CarvingSerializer(wrapper, "Carving")


@pytest.mark.parametrize("stale_segmentation", [False, True], ids=["new-project", "older-project"])
def test_committed_object_is_not_restored_as_current(tmp_path, stale_segmentation):
    labels = np.arange(1, 28, dtype=np.uint32).reshape(3, 3, 3)
    raw = vigra.taggedView(np.zeros((1, 3, 3, 3, 1), dtype=np.uint8), "txyzc")
    mst = WatershedSegmentor(volume_feat=labels.astype(np.float32), labels=labels)
    op = make_carving_operator(raw, mst)
    project_path = str(tmp_path / "carving.ilp")
    try:
        seeds = np.zeros(raw.shape, dtype=np.uint8)
        seeds[0, 0, 0, 0, 0] = Labels.BACKGROUND
        seeds[0, 2, 2, 2, 0] = Labels.FOREGROUND
        op.WriteSeeds[tuple(slice(0, size) for size in seeds.shape)] = seeds
        op.Trigger.setDirty()
        assert op.CanObjectBeSaved.value

        op.saveObjectAs("Object 1")
        if stale_segmentation:
            # Older versions could save a current segmentation without any current seeds.
            mst.setResulFgObj(np.array([27], dtype=np.uint32))
        else:
            assert not op.CanObjectBeSaved.value
            assert not op.Segmentation[:].wait().any()

        with h5py.File(project_path, "w") as project:
            mst.saveH5G(project.create_group("graph"))
            make_serializer(op).serializeToHdf5(project, project_path)
    finally:
        op.cleanUp()

    with h5py.File(project_path, "r") as project:
        reloaded = make_carving_operator(raw, WatershedSegmentor(h5file=project["graph"]))
        try:
            make_serializer(reloaded).deserializeFromHdf5(project, project_path)
            assert reloaded.CurrentObjectName.value == ""
            assert not reloaded.CanObjectBeSaved.value
            assert not reloaded.Segmentation[:].wait().any()
            assert reloaded.getObjectIds() == {"Object 1": 1}
            assert reloaded.DoneSegmentation[:].wait()[0, 2, 2, 2, 0] == 1
        finally:
            reloaded.cleanUp()


def test_uncommitted_seeds_are_restored(tmp_path):
    labels = np.arange(1, 28, dtype=np.uint32).reshape(3, 3, 3)
    raw = vigra.taggedView(np.zeros((1, 3, 3, 3, 1), dtype=np.uint8), "txyzc")
    mst = WatershedSegmentor(volume_feat=labels.astype(np.float32), labels=labels)
    op = make_carving_operator(raw, mst)
    project_path = str(tmp_path / "draft.ilp")
    seeds = np.zeros(raw.shape, dtype=np.uint8)
    seeds[0, 0, 0, 0, 0] = Labels.BACKGROUND
    seeds[0, 1, 0, 0, 0] = Labels.FOREGROUND
    try:
        op.WriteSeeds[tuple(slice(0, size) for size in seeds.shape)] = seeds
        with h5py.File(project_path, "w") as project:
            mst.saveH5G(project.create_group("graph"))
            make_serializer(op).serializeToHdf5(project, project_path)
    finally:
        op.cleanUp()

    with h5py.File(project_path, "r") as project:
        reloaded = make_carving_operator(raw, WatershedSegmentor(h5file=project["graph"]))
        try:
            make_serializer(reloaded).deserializeFromHdf5(project, project_path)
            assert reloaded.has_seeds
            np.testing.assert_array_equal(reloaded.opLabelArray.Output[:].wait(), seeds)
        finally:
            reloaded.cleanUp()
