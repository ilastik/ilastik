from builtins import range
from builtins import object
import numpy as np
import pytest
import vigra

from lazyflow.request import RequestPool
from lazyflow.graph import Graph
from lazyflow.roi import containing_rois, roiToSlice
from lazyflow.operators.opUnblockedArrayCache import OpUnblockedArrayCache
from lazyflow.utility.testing import OpArrayPiperWithAccessCount

import logging

logger = logging.getLogger(__name__)
cacheLogger = logging.getLogger("lazyflow.operators.opUnblockedArrayCache")


class KeyMaker(object):
    def __getitem__(self, *args):
        return list(*args)


make_key = KeyMaker()


class TestOpUnblockedArrayCacheCache(object):
    def testBasic(self):
        graph = Graph()
        opDataProvider = OpArrayPiperWithAccessCount(graph=graph)
        opCache = OpUnblockedArrayCache(graph=graph)

        data = np.random.random((100, 100, 100)).astype(np.float32)
        opDataProvider.Input.setValue(vigra.taggedView(data, "zyx"))
        opCache.Input.connect(opDataProvider.Output)

        assert opCache.CleanBlocks.value == []

        roi = ((30, 30, 30), (50, 50, 50))
        cache_data = opCache.Output(*roi).wait()
        assert (cache_data == data[roiToSlice(*roi)]).all()
        assert opDataProvider.accessCount == 1
        assert opCache.CleanBlocks.value == [roiToSlice(*roi)]

        # Request the same data a second time.
        # Access count should not change.
        cache_data = opCache.Output(*roi).wait()
        assert (cache_data == data[roiToSlice(*roi)]).all()
        assert opDataProvider.accessCount == 1
        assert opCache.CleanBlocks.value == [roiToSlice(*roi)]

        # Now invalidate a part of the data
        # The cache will discard it, so the access count should increase.
        opDataProvider.Input.setDirty((30, 30, 30), (31, 31, 31))
        assert opCache.CleanBlocks.value == []
        cache_data = opCache.Output(*roi).wait()
        assert (cache_data == data[roiToSlice(*roi)]).all()
        assert opDataProvider.accessCount == 2

        # Repeat this next part just for safety
        for _ in range(10):
            # Make sure the cache is empty
            opDataProvider.Input.setDirty((30, 30, 30), (31, 31, 31))
            opDataProvider.accessCount = 0

            # Create many requests for the same data.
            # Upstream data should only be accessed ONCE.
            pool = RequestPool()
            for _ in range(10):
                pool.add(opCache.Output(*roi))
            pool.wait()
            assert opDataProvider.accessCount == 1

        # Also, make sure requests for INNER rois of stored blocks are also serviced from memory
        opDataProvider.accessCount = 0
        inner_roi = ((35, 35, 35), (45, 45, 45))
        cache_data = opCache.Output(*inner_roi).wait()
        assert (cache_data == data[roiToSlice(*inner_roi)]).all()
        assert opDataProvider.accessCount == 0
        assert opCache.CleanBlocks.value == [roiToSlice(*roi)]

    def testSetInSlot(self):
        graph = Graph()
        opDataProvider = OpArrayPiperWithAccessCount(graph=graph)
        opCache = OpUnblockedArrayCache(graph=graph)

        data = np.random.random((100, 100, 100)).astype(np.float32)
        opDataProvider.Input.setValue(vigra.taggedView(data, "zyx"))
        opCache.Input.connect(opDataProvider.Output)

        # Write two blocks
        opCache.Input[10:20, 10:20, 10:20] = 2 * np.ones((10, 10, 10), dtype=np.float32)
        opCache.Input[20:30, 20:30, 20:30] = 3 * np.ones((10, 10, 10), dtype=np.float32)

        # They should be valid now
        assert opCache.CleanBlocks.value == [tuple(make_key[10:20, 10:20, 10:20]), tuple(make_key[20:30, 20:30, 20:30])]

        assert (opCache.Output[10:20, 10:20, 10:20].wait() == 2).all()
        assert (opCache.Output[20:30, 20:30, 20:30].wait() == 3).all()

        # Mark a big dirty area
        opDataProvider.Input.setDirty((10, 10, 10), (40, 40, 40))

        # No blocks left in the cache
        assert opCache.CleanBlocks.value == []

    def testCacheApi(self):
        graph = Graph()
        opDataProvider = OpArrayPiperWithAccessCount(graph=graph)
        opCache = OpUnblockedArrayCache(graph=graph)

        data = np.random.random((100, 100, 100)).astype(np.float32)
        opDataProvider.Input.setValue(vigra.taggedView(data, "zyx"))
        opCache.Input.connect(opDataProvider.Output)

        opCache.Output[10:20, 20:40, 50:100].wait()
        opCache.Output[11:21, 22:43, 53:90].wait()

        l = opCache.getBlockAccessTimes()
        assert len(l) == 2
        for k, t in l:
            assert t > 0.0

    def testCompressed(self):
        graph = Graph()
        opDataProvider = OpArrayPiperWithAccessCount(graph=graph)
        opCache = OpUnblockedArrayCache(graph=graph)
        opCache.CompressionEnabled.setValue(True)

        data = np.random.random((100, 100, 100)).astype(np.float32)
        opDataProvider.Input.setValue(vigra.taggedView(data, "zyx"))
        opCache.Input.connect(opDataProvider.Output)

        roi = ((30, 30, 30), (50, 50, 50))
        cache_data = opCache.Output(*roi).wait()
        assert (cache_data == data[roiToSlice(*roi)]).all()
        assert opDataProvider.accessCount == 1

        # Request the same data a second time.
        # Access count should not change.
        cache_data = opCache.Output(*roi).wait()
        assert (cache_data == data[roiToSlice(*roi)]).all()
        assert opDataProvider.accessCount == 1

        # Now invalidate a part of the data
        # The cache will discard it, so the access count should increase.
        opDataProvider.Input.setDirty((30, 30, 30), (31, 31, 31))
        cache_data = opCache.Output(*roi).wait()
        assert (cache_data == data[roiToSlice(*roi)]).all()
        assert opDataProvider.accessCount == 2

        # Repeat this next part just for safety
        for _ in range(10):
            # Make sure the cache is empty
            opDataProvider.Input.setDirty((30, 30, 30), (31, 31, 31))
            opDataProvider.accessCount = 0

            # Create many requests for the same data.
            # Upstream data should only be accessed ONCE.
            pool = RequestPool()
            for _ in range(10):
                pool.add(opCache.Output(*roi))
            pool.wait()
            assert opDataProvider.accessCount == 1

        # Also, make sure requests for INNER rois of stored blocks are also serviced from memory
        opDataProvider.accessCount = 0
        inner_roi = ((35, 35, 35), (45, 45, 45))
        cache_data = opCache.Output(*inner_roi).wait()
        assert (cache_data == data[roiToSlice(*inner_roi)]).all()
        assert opDataProvider.accessCount == 0


@pytest.fixture
def op_data(graph):
    op = OpArrayPiperWithAccessCount(graph=graph)
    op.Input.setValue(vigra.taggedView(np.arange(50 * 60).reshape(50, 60), "yx"))
    return op


@pytest.fixture
def op_cache(graph, op_data):
    op = OpUnblockedArrayCache(graph=graph)
    op.Input.connect(op_data.Output)
    return op


@pytest.mark.parametrize(
    "request_roi, expected_block",
    [
        (((10, 10), (20, 20)), ((10, 10), (20, 20))),  # the block itself
        (((12, 13), (20, 14)), ((10, 10), (20, 20))),  # inside of a block, up to its end
        (((29, 19), (30, 20)), ((20, 10), (30, 20))),  # the last pixel of its neighbor
        (((4, 28), (8, 30)), ((3, 7), (8, 30))),  # inside of a block with another shape
        (((15, 10), (25, 20)), None),  # in two blocks, but not completely in one of them
        (((2, 7), (8, 30)), None),  # starts outside
        (((12, 13), (14, 21)), None),  # ends outside
        (((40, 40), (45, 45)), None),  # no block there
    ],
)
def test_containing_block(op_cache, request_roi, expected_block):
    for block in [((10, 10), (20, 20)), ((20, 10), (30, 20)), ((3, 7), (8, 30))]:
        op_cache.Output(*block).wait()

    assert op_cache._get_containing_block_roi(request_roi) == expected_block


def test_containing_block_same_result_as_comparing_with_all_blocks(op_cache):
    rng = np.random.default_rng(0)

    def random_roi(max_size):
        start = rng.integers(0, (50 - max_size, 60 - max_size))
        stop = start + rng.integers(1, max_size + 1, size=2)
        return tuple(start.tolist()), tuple(stop.tolist())

    # Blocks of all shapes, at all positions. Many of them overlap.
    blocks = {random_roi(max_size=15) for _ in range(200)}
    for block in blocks:
        op_cache.Input[roiToSlice(*block)] = np.zeros(np.subtract(*block[::-1]))
    # Some blocks are removed again
    for block in sorted(blocks)[::3]:
        op_cache.freeBlock(block)
        blocks.remove(block)

    num_found = 0
    for _ in range(1000):
        request_roi = random_roi(max_size=8)
        expected_blocks = containing_rois(sorted(blocks), request_roi).tolist()
        found_block = op_cache._get_containing_block_roi(request_roi)
        if found_block is None:
            assert not expected_blocks
        else:
            assert np.array(found_block).tolist() in expected_blocks
            num_found += 1

    assert 100 < num_found < 900, "This test needs both kinds of requests"


def test_empty_request(op_cache):
    assert op_cache.Output((10, 10), (10, 20)).wait().shape == (0, 10)
    assert op_cache.Output((10, 10), (10, 20)).wait().shape == (0, 10)
    assert op_cache.Output((10, 10), (20, 20)).wait().shape == (10, 10)
