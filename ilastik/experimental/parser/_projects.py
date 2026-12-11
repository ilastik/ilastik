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
# pyright: strict

from pydantic import Field

from . import types


class PixelClassificationProject(types.applets.ProjectBase):
    input_data: types.applets.InputData = Field(alias="Input Data")
    feature_matrix: types.applets.FeatureSelection = Field(alias="FeatureSelections")
    classifier: types.applets.PixelClassification = Field(alias="PixelClassification")


class AutocontextProject(types.applets.ProjectBase):
    input_data: types.applets.InputData = Field(alias="Input Data")
    feature_matrix_stage1: types.applets.FeatureSelection = Field(alias="FeatureSelections")
    classifier_stage1: types.applets.PixelClassification = Field(alias="PixelClassification")
    feature_matrix_stage2: types.applets.FeatureSelection = Field(alias="FeatureSelections01")
    classifier_stage2: types.applets.PixelClassification = Field(alias="PixelClassification01")


class _ObjectClassificationProjectBase(types.applets.ProjectBase):
    input_data: types.applets.InputData = Field(alias="Input Data")
    object_extraction: types.applets.ObjectExtraction = Field(alias="ObjectExtraction")
    classifier: types.applets.ObjectClassificationClassifier = Field(alias="ObjectClassification")


class ObjectClassificationFromSegmentationProject(_ObjectClassificationProjectBase):
    pass


class ObjectClassificationFromLabelImageProject(_ObjectClassificationProjectBase):
    pass


class ObjectClassificationFromProbabilitiesProject(_ObjectClassificationProjectBase):
    threshdolding: types.applets.ThresholdTwoLevels = Field(alias="ThresholdTwoLevels")
