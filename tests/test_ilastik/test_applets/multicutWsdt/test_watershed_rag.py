import numpy as np
import pytest
import vigra

from ilastik.applets.edgeTraining.opEdgeTraining import OpCreateRag
from ilastik.applets.wsdt.opWsdt import OpWsdt
from lazyflow.graph import Graph
from lazyflow.operators import OpArrayPiper
from lazyflow.request import RequestError
from lazyflow.utility.exception_helpers import root_cause


@pytest.mark.parametrize("blockwise", [False, True])
def test_all_boundary_channels_explain_missing_superpixels(blockwise):
    graph = Graph()
    input_data = OpArrayPiper(graph=graph)
    watershed = OpWsdt(graph=graph)
    rag = OpCreateRag(graph=graph)
    try:
        probabilities = vigra.taggedView(np.full((20, 21, 22, 2), 0.5, dtype=np.float32), "zyxc")
        watershed.ChannelSelections.setValue([0, 1])
        watershed.BlockwiseWatershed.setValue(blockwise)
        input_data.Input.setValue(probabilities)
        watershed.Input.connect(input_data.Output)
        rag.Superpixels.connect(watershed.Superpixels)

        with pytest.raises(RequestError) as error:
            rag.Rag[:].wait()
        cause = root_cause(error.value)
        assert isinstance(cause, ValueError)
        assert "no superpixels" in str(cause).lower()
        assert "boundary channels" in str(cause).lower()
    finally:
        rag.cleanUp()
        watershed.cleanUp()
        input_data.cleanUp()


def test_distinct_superpixels_still_produce_a_rag():
    labels = np.ones((4, 6, 1), dtype=np.uint32)
    labels[:, 3:] = 2
    rag = OpCreateRag(graph=Graph())
    try:
        rag.Superpixels.setValue(vigra.taggedView(labels, "yxc"))
        np.testing.assert_array_equal(rag.Rag.value.edge_ids, [[1, 2]])
    finally:
        rag.cleanUp()
