###############################################################################
#   ilastik: interactive learning and segmentation toolkit
#
#       Copyright (C) 2011-2024, the ilastik developers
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
from ._pipelines import AutocontextPipeline as AutocontextPipeline
from ._pipelines import NeuralNetworkClassificationPipeline as NeuralNetworkClassificationPipeline
from ._pipelines import PixelClassificationPipeline as PixelClassificationPipeline
from ._pipelines import TrainableDomainAdaptationPipeline as TrainableDomainAdaptationPipeline
from ._pipelines import from_project_file as from_project_file
from ._pipelines import ObjectClassificationFromSegmentationPipeline as ObjectClassificationFromSegmentationPipeline
from ._pipelines import ObjectClassificationFromLabelImagePipeline as ObjectClassificationFromLabelImagePipeline
from ._pipelines import ObjectClassificationFromPredictionPipeline as ObjectClassificationFromPredictionPipeline
from ._pipelines import ObjectClassificationPipeline as ObjectClassificationPipeline
from ._project_packaging import ProjectPackageCancelled as ProjectPackageCancelled
from ._project_packaging import ProjectPackageError as ProjectPackageError
from ._project_packaging import ProjectPackagePlan as ProjectPackagePlan
from ._project_packaging import ProjectPackageSource as ProjectPackageSource
from ._project_packaging import export_project_package as export_project_package
from ._project_packaging import inspect_project_for_packaging as inspect_project_for_packaging
from ._tracking import AnimalConservationTrackingFromBinaryPipeline as AnimalConservationTrackingFromBinaryPipeline
from ._tracking import (
    AnimalConservationTrackingFromPredictionPipeline as AnimalConservationTrackingFromPredictionPipeline,
)
from ._tracking import ConservationTrackingFromBinaryPipeline as ConservationTrackingFromBinaryPipeline
from ._tracking import ConservationTrackingFromPredictionPipeline as ConservationTrackingFromPredictionPipeline
from ._tracking import StructuredTrackingFromBinaryPipeline as StructuredTrackingFromBinaryPipeline
from ._tracking import StructuredTrackingFromPredictionPipeline as StructuredTrackingFromPredictionPipeline
