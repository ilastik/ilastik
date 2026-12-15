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
from pathlib import Path

import numpy
import vigra
import xarray

from ilastik.applets.trackingFeatureExtraction.opTrackingFeatureExtraction import OpTrackingFeatureExtraction
from ilastik.experimental import parser
from ilastik.experimental.api._pipelines import _ObjectsPipeline, _ThresholdingPipeline, as_vigra_array
from ilastik.experimental.parser._projects import (
    _AnimalConservationTrackingProjectBase,
    _ConservationTrackingProjectBase,
    _StructuredTrackingProjectBase,
)
from ilastik.experimental.parser.types.applets import TrackingParameters
from ilastik.utility.progress import DefaultProgressVisitor


class _TrackingPipeline(_ObjectsPipeline):
    def __init__(
        self,
        project: (
            _AnimalConservationTrackingProjectBase | _ConservationTrackingProjectBase | _StructuredTrackingProjectBase
        ),
    ):
        super().__init__()
        # HyTra and the flow solver are optional for users of the other APIs.
        from ilastik.applets.tracking.conservation.opConservationTracking import OpConservationTracking

        parameters = project.tracking.parameters
        if not parameters.with_classifier_prior:
            raise NotImplementedError("The tracking solver requires the object count classifier prior")
        if project.count_classifier.classifier is None:
            raise ValueError("The object count prior requires a trained object count classifier")

        features = OpTrackingFeatureExtraction(graph=self._graph)
        self._setup_inputs(project.input_data, features.RawImage, features.BinaryImage)
        names = project.tracking_feature_extraction.model_dump(exclude_none=True)
        features.setDefaultFeatures(names["vigra_features"])
        features.FeatureNamesVigra.setValue(names["vigra_features"])

        self._tracking = OpConservationTracking(graph=self._graph)
        self._tracking.RawImage.connect(features.RawImage)
        self._tracking.LabelImage.connect(features.LabelImage)
        self._tracking.ObjectFeatures.connect(features.RegionFeaturesVigra)
        self._tracking.ComputedFeatureNames.connect(features.FeatureNamesVigra)
        self._tracking.NumLabels.setValue(project.count_classifier.label_count)
        count = self._setup_object_predictor(project.count_classifier, features.RegionFeaturesVigra)
        self._tracking.DetectionProbabilities.connect(count.Probabilities)
        if parameters.with_divisions:
            if project.division_classifier is None or project.division_classifier.classifier is None:
                raise ValueError("Tracking with divisions requires a trained division classifier")
            features.FeatureNamesDivision.setValue(names["division_features"])
            division = self._setup_object_predictor(project.division_classifier, features.RegionFeaturesAll)
            self._tracking.DivisionProbabilities.connect(division.Probabilities)
        self._parameters: TrackingParameters = parameters.model_copy(deep=True)
        # track() updates this slot in place. The merger resolver reads animal
        # mode from it to decide whether to use the full hypotheses graph.
        self._tracking.Parameters.setValue({"withAnimalTracking": parameters.with_animal_tracking}, check_changed=False)

    def _track_full_volume(self) -> None:
        """Solve over the supplied movie's extent with the project's tracking settings."""
        frames, x, y, z, _ = self._tracking.RawImage.meta.shape
        parameters = self._parameters
        x_scale, y_scale, z_scale = parameters.scales
        self._tracking.track(
            time_range=range(frames),
            x_range=(0, x),
            y_range=(0, y),
            z_range=(0, z),
            ndim=3 if z > 1 else 2,
            x_scale=x_scale,
            y_scale=y_scale,
            z_scale=z_scale,
            size_range=parameters.size_range,
            maxDist=parameters.max_distance,
            maxObj=parameters.max_objects,
            divThreshold=parameters.division_threshold,
            avgSize=parameters.average_size,
            withTracklets=parameters.with_tracklets,
            sizeDependent=parameters.size_dependent,
            detWeight=parameters.detection_weight,
            divWeight=parameters.division_weight,
            transWeight=parameters.transition_weight,
            withDivisions=parameters.with_divisions,
            withOpticalCorrection=parameters.with_optical_correction,
            withClassifierPrior=parameters.with_classifier_prior,
            withMergerResolution=parameters.with_merger_resolution,
            borderAwareWidth=parameters.border_aware_width,
            withArmaCoordinates=parameters.with_arma_coordinates,
            cplex_timeout=parameters.cplex_timeout,
            appearance_cost=parameters.appearance_cost,
            disappearance_cost=parameters.disappearance_cost,
            max_nearest_neighbors=parameters.max_nearest_neighbors,
            numFramesPerSplit=parameters.frames_per_split,
            solverName=parameters.solver,
            withBatchProcessing=True,
            progressVisitor=DefaultProgressVisitor(),
        )

    def _get_tracking_result(
        self, raw_data: vigra.VigraArray | xarray.DataArray, second_input: vigra.VigraArray | xarray.DataArray
    ) -> xarray.DataArray:
        raw = as_vigra_array(raw_data)
        if "t" not in raw.axistags.keys() or raw.shape[raw.axistags.index("t")] < 2:
            raise ValueError("Tracking requires a time axis with at least two frames")
        with self._prediction_lock:
            self._set_inputs(raw, second_input)
            self._track_full_volume()
            labels = self._tracking.Output[:].wait()
        ordered = vigra.taggedView(labels, "txyzc").withAxes(*self._output_axes)
        return xarray.DataArray(numpy.asarray(ordered), dims=tuple(self._output_axes))


class _TrackingFromBinaryPipeline(_TrackingPipeline):
    def get_tracking_result(
        self, raw_data: vigra.VigraArray | xarray.DataArray, binary_image: vigra.VigraArray | xarray.DataArray
    ) -> xarray.DataArray:
        """Return the lineage-ID image for a raw movie and its single-channel segmentation.

        The result uses the project's raw axis order with a singleton channel axis.
        Zero denotes background, one denotes a false detection, and higher IDs identify lineages.
        """
        return self._get_tracking_result(raw_data, binary_image)


class _TrackingFromPredictionPipeline(_ThresholdingPipeline, _TrackingPipeline):
    def __init__(
        self,
        project: (
            parser.AnimalConservationTrackingFromPredictionProject
            | parser.ConservationTrackingFromPredictionProject
            | parser.StructuredTrackingFromPredictionProject
        ),
    ):
        super().__init__(project)
        self._setup_threshold(project.thresholding)

    def get_tracking_result(
        self, raw_data: vigra.VigraArray | xarray.DataArray, prediction_maps: vigra.VigraArray | xarray.DataArray
    ) -> xarray.DataArray:
        """Return the lineage-ID image for a raw movie and its pixel probability maps.

        Float probability maps normally use [0, 1] and uint8 maps [0, 255].
        A DataArray's drange attribute can supply the input's intensity range.
        The result uses the project's raw axis order with a singleton channel axis.
        """
        return self._get_tracking_result(raw_data, prediction_maps)


class AnimalConservationTrackingFromBinaryPipeline(_TrackingFromBinaryPipeline):
    """Track animals in a raw movie and its single-channel segmentation.

    The project must have a trained object count classifier. Animal tracking
    disables divisions and uses the full graph when resolving mergers.

    >>> pipeline = AnimalConservationTrackingFromBinaryPipeline.from_ilp_file("animals.ilp")
    >>> lineages = pipeline.get_tracking_result(raw_data=raw, binary_image=mask)
    """

    @classmethod
    def from_ilp_file(cls, path: str | Path) -> "AnimalConservationTrackingFromBinaryPipeline":
        """Load an animal tracking project configured to accept binary images."""
        return cls(parser.AnimalConservationTrackingFromBinaryProject.from_ilp_file(path))


class AnimalConservationTrackingFromPredictionPipeline(_TrackingFromPredictionPipeline):
    """Track animals using the project's threshold settings to segment probability maps.

    The project must have a trained object count classifier. Animal tracking
    disables divisions and uses the full graph when resolving mergers.

    >>> pipeline = AnimalConservationTrackingFromPredictionPipeline.from_ilp_file("animals.ilp")
    >>> lineages = pipeline.get_tracking_result(raw_data=raw, prediction_maps=maps)
    """

    @classmethod
    def from_ilp_file(cls, path: str | Path) -> "AnimalConservationTrackingFromPredictionPipeline":
        """Load an animal tracking project configured to accept probability maps."""
        return cls(parser.AnimalConservationTrackingFromPredictionProject.from_ilp_file(path))


class ConservationTrackingFromBinaryPipeline(_TrackingFromBinaryPipeline):
    """Track connected objects using a conservation tracking project's saved settings.

    Construct the pipeline once and pass a tagged raw movie and binary mask for
    each inference call. Both inputs must cover the same frames and spatial extent.

    >>> pipeline = ConservationTrackingFromBinaryPipeline.from_ilp_file("tracking.ilp")
    >>> lineages = pipeline.get_tracking_result(raw_data=raw, binary_image=mask)
    """

    @classmethod
    def from_ilp_file(cls, path: str | Path) -> "ConservationTrackingFromBinaryPipeline":
        """Load a conservation tracking project configured to accept binary images."""
        return cls(parser.ConservationTrackingFromBinaryProject.from_ilp_file(path))


class ConservationTrackingFromPredictionPipeline(_TrackingFromPredictionPipeline):
    """Segment probability maps and track objects using a conservation tracking project's saved settings.

    Construct the pipeline once and pass a tagged raw movie and its probability
    maps for each inference call. The project selects the foreground channel.

    >>> pipeline = ConservationTrackingFromPredictionPipeline.from_ilp_file("tracking.ilp")
    >>> lineages = pipeline.get_tracking_result(raw_data=raw, prediction_maps=maps)
    """

    @classmethod
    def from_ilp_file(cls, path: str | Path) -> "ConservationTrackingFromPredictionPipeline":
        """Load a conservation tracking project configured to accept probability maps."""
        return cls(parser.ConservationTrackingFromPredictionProject.from_ilp_file(path))


class StructuredTrackingFromBinaryPipeline(_TrackingFromBinaryPipeline):
    """Track connected objects using a structured learning project's saved tracking settings.

    Construct the pipeline once and pass a tagged raw movie and binary mask for
    each inference call. Both inputs must cover the same frames and spatial extent.

    >>> pipeline = StructuredTrackingFromBinaryPipeline.from_ilp_file("tracking.ilp")
    >>> lineages = pipeline.get_tracking_result(raw_data=raw, binary_image=mask)
    """

    @classmethod
    def from_ilp_file(cls, path: str | Path) -> "StructuredTrackingFromBinaryPipeline":
        """Load a Structured Learning Tracking Workflow from binary image project."""
        return cls(parser.StructuredTrackingFromBinaryProject.from_ilp_file(path))


class StructuredTrackingFromPredictionPipeline(_TrackingFromPredictionPipeline):
    """Segment probability maps and track objects using a structured learning project's saved settings.

    Construct the pipeline once and pass a tagged raw movie and its probability
    maps for each inference call. The project selects the foreground channel.

    >>> pipeline = StructuredTrackingFromPredictionPipeline.from_ilp_file("tracking.ilp")
    >>> lineages = pipeline.get_tracking_result(raw_data=raw, prediction_maps=maps)
    """

    @classmethod
    def from_ilp_file(cls, path: str | Path) -> "StructuredTrackingFromPredictionPipeline":
        """Load a Structured Learning Tracking Workflow from prediction image project."""
        return cls(parser.StructuredTrackingFromPredictionProject.from_ilp_file(path))
