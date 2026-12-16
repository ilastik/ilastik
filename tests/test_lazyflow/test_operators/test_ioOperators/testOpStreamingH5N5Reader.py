###############################################################################
#   lazyflow: data flow based lazy parallel computation framework
#
#       Copyright (C) 2011-2024, the ilastik developers
#                                <team@ilastik.org>
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the Lesser GNU General Public License
# as published by the Free Software Foundation; either version 2.1
# of the License, or (at your option) any later version.
#
# This program is distributed in the hope that it will be useful,
# but WITHOUT ANY WARRANTY; without even the implied warranty of
# MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU Lesser General Public License for more details.
#
# See the files LICENSE.lgpl2 and LICENSE.lgpl3 for full text of the
# GNU Lesser General Public License version 2.1 and 3 respectively.
# This information is also available on the ilastik web site at:
# 		   http://ilastik.org/license/
###############################################################################
from typing import List

import h5py
import numpy
import pytest
import vigra
import z5py

from lazyflow.operators.ioOperators import OpStreamingH5N5Reader


@pytest.fixture(params=["test.h5", "test.n5"])
def h5n5_file(request, tmp_path):
    file = OpStreamingH5N5Reader.get_h5_n5_file(str(tmp_path / request.param))
    yield file
    file.close()


@pytest.fixture
def data() -> numpy.ndarray:
    # Create a test dataset
    datashape = (1, 2, 3, 4, 5)
    return numpy.indices(datashape).sum(0).astype(numpy.float32)


def test_reader_loads_data(graph, h5n5_file, data):
    h5n5_file.create_group("volume").create_dataset("data", data=data)
    op = OpStreamingH5N5Reader(graph=graph)
    op.H5N5File.setValue(h5n5_file)
    op.InternalPath.setValue("volume/data")

    assert op.OutputImage.meta.shape == data.shape
    numpy.testing.assert_array_equal(op.OutputImage.value, data)


def test_reader_loads_data_with_axistags(graph, h5n5_file, data):
    axistags = vigra.AxisTags(
        vigra.AxisInfo("x", vigra.AxisType.Space),
        vigra.AxisInfo("y", vigra.AxisType.Space),
        vigra.AxisInfo("z", vigra.AxisType.Space),
        vigra.AxisInfo("c", vigra.AxisType.Channels),
        vigra.AxisInfo("t", vigra.AxisType.Time),
    )
    h5n5_file.create_group("volume").create_dataset("data", data=data)
    h5n5_file["volume/data"].attrs["axistags"] = axistags.toJSON()
    op = OpStreamingH5N5Reader(graph=graph)
    op.H5N5File.setValue(h5n5_file)
    op.InternalPath.setValue("volume/data")

    assert op.OutputImage.meta.shape == data.shape
    assert op.OutputImage.meta.axistags == axistags
    numpy.testing.assert_array_equal(op.OutputImage.value, data)


@pytest.mark.parametrize(
    ("raw_drange", "expected_type"),
    [
        (numpy.array([0, 1], dtype=numpy.uint8), int),
        (numpy.array([0.0, 1.0], dtype=numpy.float32), float),
    ],
)
def test_reader_drange_uses_plain_python_numbers(graph, h5n5_file, data, raw_drange, expected_type):
    h5n5_file.create_group("volume").create_dataset("data", data=data)
    attr_value = raw_drange if isinstance(h5n5_file, h5py.File) else raw_drange.tolist()
    h5n5_file["volume/data"].attrs["drange"] = attr_value
    op = OpStreamingH5N5Reader(graph=graph)
    op.H5N5File.setValue(h5n5_file)
    op.InternalPath.setValue("volume/data")

    drange = op.OutputImage.meta.drange
    assert drange == tuple(raw_drange.tolist())
    assert all(type(val) is expected_type for val in drange)
