import contextlib
import os
import tempfile
import shutil

import numpy
import pytest
import tifffile

from lazyflow.graph import Graph
from lazyflow.operators.ioOperators import OpTiffSequenceReader
import vigra


@contextlib.contextmanager
def tempdir():
    d = tempfile.mkdtemp()
    yield d
    shutil.rmtree(d)


class TestOpTiffReader(object):
    @pytest.mark.parametrize("single_first", [True, False])
    def test_stack_mixed_channel_counts(self, tmp_path, single_first):
        single = numpy.arange(12, dtype=numpy.uint16).reshape(3, 4)
        multiple = numpy.arange(12, 36, dtype=numpy.uint16).reshape(3, 4, 2)
        single_path = tmp_path / "single.tiff"
        multiple_path = tmp_path / "multiple.tiff"
        tifffile.imwrite(single_path, single, photometric="minisblack")
        tifffile.imwrite(multiple_path, multiple, photometric="minisblack", planarconfig="contig", extrasamples=(0,))

        paths = [single_path, multiple_path]
        arrays = [single[..., None], multiple]
        if not single_first:
            paths.reverse()
            arrays.reverse()
        expected = numpy.concatenate(arrays, axis=2)

        op = OpTiffSequenceReader(graph=Graph())
        try:
            op.SequenceAxis.setValue("c")
            op.GlobString.setValue(os.pathsep.join(map(str, paths)))
            assert op.Output.meta.getAxisKeys() == list("yxc")
            assert op.Output.meta.shape == expected.shape
            numpy.testing.assert_array_equal(op.Output[:].wait(), expected)
        finally:
            op.cleanUp()

    def test_2d_along_z(self):
        data = numpy.random.randint(0, 255, (20, 100, 200, 3)).astype(numpy.uint8)
        expected_axistags = vigra.AxisTags(
            [
                vigra.AxisInfo("z", typeFlags=vigra.AxisType.Space),
                vigra.AxisInfo("y", typeFlags=vigra.AxisType.Space),
                vigra.AxisInfo("x", typeFlags=vigra.AxisType.Space),
                vigra.AxisInfo("c", typeFlags=vigra.AxisType.Channels),
            ]
        )

        with tempdir() as d:
            tiff_path = d + "/test-2d-{slice_index:02d}.tiff"
            tiff_glob_path = d + "/test-2d-*.tiff"
            for slice_index, z_slice in enumerate(data):
                vigra.impex.writeImage(
                    vigra.taggedView(z_slice, "yxc"),
                    tiff_path.format(slice_index=slice_index),
                    dtype="NATIVE",
                    mode="w",
                )

            op = OpTiffSequenceReader(graph=Graph())
            op.SequenceAxis.setValue("z")
            op.GlobString.setValue(tiff_glob_path)
            assert op.Output.ready()
            assert op.Output.meta.axistags == expected_axistags
            assert (op.Output[5:10, 50:100, 100:150].wait() == data[5:10, 50:100, 100:150]).all()

    def test_2d_along_t(self):
        data = numpy.random.randint(0, 255, (20, 100, 200, 3)).astype(numpy.uint8)
        expected_axistags = vigra.AxisTags(
            [
                vigra.AxisInfo("t", typeFlags=vigra.AxisType.Time),
                vigra.AxisInfo("y", typeFlags=vigra.AxisType.Space),
                vigra.AxisInfo("x", typeFlags=vigra.AxisType.Space),
                vigra.AxisInfo("c", typeFlags=vigra.AxisType.Channels),
            ]
        )

        with tempdir() as d:
            tiff_path = d + "/test-2d-{slice_index:02d}.tiff"
            tiff_glob_path = d + "/test-2d-*.tiff"
            for slice_index, t_slice in enumerate(data):
                vigra.impex.writeImage(
                    vigra.taggedView(t_slice, "yxc"),
                    tiff_path.format(slice_index=slice_index),
                    dtype="NATIVE",
                    mode="w",
                )

            op = OpTiffSequenceReader(graph=Graph())
            op.SequenceAxis.setValue("t")
            op.GlobString.setValue(tiff_glob_path)
            assert op.Output.ready()
            assert op.Output.meta.axistags == expected_axistags
            assert (op.Output[5:10, 50:100, 100:150].wait() == data[5:10, 50:100, 100:150]).all()
