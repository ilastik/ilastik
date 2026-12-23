###############################################################################
#   ilastik: interactive learning and segmentation toolkit
#
#       Copyright (C) 2011-2026, the ilastik developers
#                                <team@ilastik.org>
#
# This program is free software; you can redistribute it and/or
# modify it under the terms of the GNU General Public License
# as published by the Free Software Foundation; either version 2
# of the License, or (at your option) any later version.
#
# In addition, as a special exception, the copyright holders of
# ilastik give you permission to combine ilastik with applets,
# workflows and plugins which are not covered under the GNU
# General Public License.
#
# See the LICENSE file for details. License information is also available
# on the ilastik web site at:
#          http://ilastik.org/license.html
###############################################################################
import numpy
import pytest
import vigra

from ilastik.applets.pixelClassification.opPixelClassification import OpPredictionPipeline
from lazyflow.classifiers import ParallelVigraRfLazyflowClassifierFactory
from lazyflow.graph import Operator, OutputSlot


class OpUntrainedClassifier(Operator):
    Classifier = OutputSlot()

    def setupOutputs(self):
        self.Classifier.meta.shape = (1,)
        self.Classifier.meta.dtype = object
        self.Classifier.meta.classifier_factory = ParallelVigraRfLazyflowClassifierFactory(10)

    def execute(self, slot, subindex, roi, result):
        result[0] = None

    def propagateDirty(self, slot, subindex, roi):
        pass


@pytest.mark.parametrize(
    "axes, shape, expected_block_shape",
    [
        ("yxc", (30, 40, 3), (512, 512, 2)),
        ("tyxc", (5, 30, 40, 3), (1, 512, 512, 2)),
        ("tzyxc", (5, 1, 30, 40, 3), (1, 512, 512, 512, 2)),
        ("zyxc", (20, 30, 40, 3), (64, 64, 64, 2)),
        ("tzyxc", (5, 20, 30, 40, 3), (1, 64, 64, 64, 2)),
    ],
)
def test_block_shape_for_2d_and_3d_images(graph, axes, shape, expected_block_shape):
    """2D images should get big blocks, no matter if they have a z axis with a single slice or none at all"""
    image = vigra.taggedView(numpy.zeros(shape, numpy.float32), axes)
    op_classifier = OpUntrainedClassifier(graph=graph)
    op = OpPredictionPipeline(graph=graph)
    op.FreezePredictions.setValue(False)
    op.NumClasses.setValue(2)
    op.Classifier.connect(op_classifier.Classifier)
    op.InputImage.setValue(image)
    op.FeatureImages.setValue(image)
    op.CachedFeatureImages.setValue(image)

    assert op.prediction_cache_blocked.BlockShape.value == expected_block_shape
