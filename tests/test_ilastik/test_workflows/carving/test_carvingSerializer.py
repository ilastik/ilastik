from types import SimpleNamespace

import h5py
import numpy as np
import pytest
import vigra

from ilastik.workflows.carving.carvingSerializer import CarvingSerializer
from ilastik.workflows.carving.opCarving import OpCarving
from ilastik.workflows.carving.watershed_segmentor import WatershedSegmentor
from lazyflow.graph import Graph
from lazyflow.roi import roiFromShape, roiToSlice

SHAPE = (12, 11, 10)


def make_op_carving():
    data = np.random.default_rng(0).random(SHAPE, dtype="float32")
    # supervoxels are 2x2x2 blocks, ids start at 1
    blocks = [np.arange(s) // 2 for s in SHAPE]
    x, y, z = np.meshgrid(*blocks, indexing="ij")
    supervoxels = np.ravel_multi_index((x, y, z), [b[-1] + 1 for b in blocks]).astype("uint32") + 1

    op = OpCarving(graph=Graph())
    op.InputData.setValue(vigra.taggedView(data[None, ..., None], "txyzc"))
    op._mst = WatershedSegmentor(labels=vigra.taggedView(supervoxels, "xyz"), volume_feat=vigra.taggedView(data, "xyz"))
    return op


def make_serializer(op):
    return CarvingSerializer(SimpleNamespace(innerOperators=[op], ObjectPrefix=op.ObjectPrefix), "carving")


@pytest.mark.parametrize("label_values", [(1, 2), (1,), (2,)])
def test_current_labels_survive_save_and_load(tmp_path, label_values):
    labels = np.zeros((1, *SHAPE, 1), dtype="uint8")
    if 1 in label_values:
        labels[0, 2:4, 3, 4, 0] = 1
    if 2 in label_values:
        labels[0, 8, 5:9, 7, 0] = 2

    op = make_op_carving()
    op.WriteSeeds[roiToSlice(*roiFromShape(labels.shape))] = labels

    loaded_op = make_op_carving()
    with h5py.File(tmp_path / "project.ilp", "w") as f:
        group = f.create_group("carving")
        make_serializer(op)._serializeToHdf5(group, f, f.filename)
        make_serializer(loaded_op)._deserializeFromHdf5(group, "0.1", f, f.filename)

    np.testing.assert_array_equal(loaded_op.opLabelArray.Output[:].wait(), labels)
    np.testing.assert_array_equal(loaded_op._mst.gridSegmentor.getNodeSeeds(), op._mst.gridSegmentor.getNodeSeeds())
