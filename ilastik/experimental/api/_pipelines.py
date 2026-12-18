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
# pyright: strict
from abc import ABC, abstractmethod
from contextlib import ExitStack
from pathlib import Path
from threading import Lock
import warnings
from typing import Literal, Union

import h5py
import numpy
import vigra
import xarray

from ilastik.applets.featureSelection.opFeatureSelection import OpFeatureSelection
from ilastik.applets.objectClassification.opObjectClassification import OpObjectPredict, OpRelabelSegmentation
from ilastik.applets.objectExtraction.opObjectExtraction import (
    OpObjectExtraction,
    OpObjectExtractionBase,
    OpObjectExtractionFromLabels,
)
from ilastik.applets.pixelClassification.opPixelClassification import OpPredictionPipeline as OpPixelPredictionPipeline
from ilastik.applets.thresholdTwoLevels.opThresholdTwoLevels import OpThresholdTwoLevels
from ilastik.experimental import parser
from ilastik.experimental.parser._projects import _ObjectClassificationProjectBase
from ilastik.experimental.parser.types.applets import (
    InputData,
    ObjectClassificationClassifier,
    ThresholdTwoLevels,
    TrackingClassifier,
)
from ilastik.utility.slottools import DtypeConvertFunction
from lazyflow.graph import Graph, InputSlot, OutputSlot
from lazyflow.operators import OpReorderAxes
from lazyflow.operators.classifierOperators import OpClassifierPredict
from lazyflow.operators.generic import OpMultiArrayStacker, OpMultiChannelSelector, OpPixelOperator

from ._cross_validation import (
    configure_pixel_features,
    configure_threshold,
    cross_validate_objects,
    cross_validate_pixels,
)


class Pipeline(ABC):
    def __init__(self) -> None:
        self._graph = Graph()
        self._prediction_lock = Lock()

    @classmethod
    @abstractmethod
    def from_ilp_file(cls, path: str) -> "Pipeline": ...


class _PixelClassificationPipeline(Pipeline):
    def _setup_pixel_classifier(
        self,
        project: parser.PixelClassificationProject | parser.TrainableDomainAdaptationProject,
        *,
        axis_order: str | None = None,
        cached: bool = False,
    ) -> None:
        self._num_channels = project.input_data.num_channels
        self._num_spatial_dims = len(project.input_data.spatial_axes)
        features = OpFeatureSelection(graph=self._graph)
        configure_pixel_features(features, project.feature_matrix)

        self._pixel_input = features.InputImage
        if axis_order is not None:
            reorder = OpReorderAxes(graph=self._graph, AxisOrder=axis_order)
            features.InputImage.connect(reorder.Output)
            self._pixel_input = reorder.Input

        if cached:
            # TDA's enhancer sees forest probabilities computed on the workflow's feature cache grid.
            cached_predict = OpPixelPredictionPipeline(graph=self._graph)
            cached_predict.FreezePredictions.setValue(False)
            cached_predict.InputImage.connect(features.InputImage)
            cached_predict.FeatureImages.connect(features.OutputImage)
            cached_predict.CachedFeatureImages.connect(features.CachedOutputImage)
            classifier_slot, label_count_slot = cached_predict.Classifier, cached_predict.NumClasses
            self._pixel_probabilities = cached_predict.CachedPredictionProbabilities
        else:
            predict = OpClassifierPredict(graph=self._graph)
            predict.Image.connect(features.OutputImage)
            classifier_slot, label_count_slot = predict.Classifier, predict.LabelsCount
            self._pixel_probabilities = predict.PMaps

        classifier_slot.setValue(
            project.classifier.classifier, extra_meta={"classifier_factory": project.classifier.classifier_factory}
        )
        label_count_slot.setValue(project.classifier.label_count)

    def _set_pixel_input(self, raw: vigra.VigraArray) -> None:
        if raw.channels != self._num_channels:
            raise ValueError(
                f"Number of channels mismatch. Classifier trained for {self._num_channels} but input has {raw.channels}"
            )
        num_spatial_in_data = sum(a.isSpatial() for a in raw.axistags)
        if num_spatial_in_data != self._num_spatial_dims:
            raise ValueError(
                "Number of spatial dims doesn't match. "
                f"Classifier trained for {self._num_spatial_dims} but input has {num_spatial_in_data}"
            )
        self._pixel_input.setValue(raw, check_changed=False)


class PixelClassificationPipeline(_PixelClassificationPipeline):
    """
    Pipeline for accessing trained Pixel Classification classifiers from Python

    Example usage:

    ```Python
    import imageio.v3 as iio
    import xarray
    from ilastik.experimental.api import PixelClassificationPipeline

    img = xarray.DataArray(iio.imread("<path/to/image-file.tif>"), dims=("y", "x"))
    pipeline = PixelClassificationPipeline.from_ilp_file("<path/to/project.ilp>")

    prob_maps = pipeline.get_probabilities(img)
    ```

    Example using an OME-Zarr dataset stored remotely:
    ```Python
    import xarray
    from ilastik.experimental.api import PixelClassificationPipeline
    from lazyflow.utility.io_util.OMEZarrStore import OMEZarrStore

    store = OMEZarrStore("<https://example.com/data.zarr>")
    zarray = store.get_zarr_array("<scale name>")
    dims = tuple(store.axistags.keys())

    img = xarray.DataArray(zarray, dims=dims)  # downloads the entire image
    pipeline = PixelClassificationPipeline.from_ilp_file("<path/to/project.ilp>")

    prob_maps = pipeline.get_probabilities(img)
    ```
    """

    @classmethod
    def from_ilp_file(cls, path: str) -> "PixelClassificationPipeline":
        """
        Create a Pixel Classification Pipeline instance from a trained project.ilp file

        Args:
            path: Path to the ilp file

        Returns:
            PixelClassificationPipeline instance configured with trained classifier
        """
        return cls(parser.PixelClassificationProject.from_ilp_file(path))

    def __init__(self, project: parser.PixelClassificationProject):
        super().__init__()
        self._project = project
        self._setup_pixel_classifier(project, axis_order=ensure_channel_axis(project.input_data.axis_order))

    def cross_validate(self, n_folds: int = 5) -> numpy.ndarray:
        """Return out-of-fold counts for saved labeled pixels in stratified folds.

        Rows are true classes and columns are predicted classes, in project
        label order. Each labeled pixel is held out once, and each fold fits a
        fresh classifier using the saved feature selection and classifier factory.
        Pixels from the same image can occur in different folds.

        The saved training images must be accessible. Choose between 2 folds
        and the total number of labeled pixels.
        """
        return cross_validate_pixels(self._project, n_folds)

    def predict(self, data: Union[vigra.VigraArray, xarray.DataArray]) -> xarray.DataArray:
        warnings.warn(
            "The predict method will disappear in future versions, please use get_probabilities()",
            DeprecationWarning,
        )
        return self.get_probabilities(raw_data=data)

    def get_probabilities(self, raw_data: Union[vigra.VigraArray, xarray.DataArray]) -> xarray.DataArray:
        """
        Get pixel probability map from pipeline.

        Args:
            raw_data: image with same dimensionality as in the trained project file
        """
        with self._prediction_lock:
            self._set_pixel_input(as_vigra_array(raw_data))
            pmaps = self._pixel_probabilities
            return xarray.DataArray(pmaps[:].wait(), dims=tuple(pmaps.meta.getAxisKeys()))


class _NeuralNetworkPipeline(Pipeline):
    def _setup_nn(self, model_package: bytes) -> None:
        # These dependencies are optional for the other pipelines and project parsers.
        from bioimageio.spec.model.v0_5 import ModelDescr

        from ilastik.applets.neuralNetwork.opNNclass import OpPredictionPipeline
        from ilastik.utility.bioimageio_utils import InputValidator, get_model_descr_from_model_bytes

        model = get_model_descr_from_model_bytes(model_package)
        if not isinstance(model, ModelDescr) or len(model.inputs) != 1 or len(model.outputs) != 1:
            raise ValueError("Expected a BioImage.IO model with a single input and output tensor")
        self._model = model
        self._model_package = model_package
        self._input_validator = InputValidator(model.inputs)
        self._nn_predict = OpPredictionPipeline(graph=self._graph)
        self._nn_predict.FreezePredictions.setValue(False)

    @staticmethod
    def _as_channels_last_image(raw_data: Union[vigra.VigraArray, xarray.DataArray]) -> vigra.VigraArray:
        raw = as_vigra_array(raw_data)
        axes = raw.axistags.keys()
        if set(axes) - set("tzyxc") or min(raw.shape, default=0) == 0:
            raise ValueError(f"Expected a non-empty image with axes drawn from tzyxc, got {axes} and shape {raw.shape}")
        return raw.withAxes(*(axis for axis in axes if axis != "c"), "c")

    def _get_nn_probabilities(self) -> xarray.DataArray:
        from ilastik.applets.neuralNetwork.opNNclass import get_inference_block_shape
        from ilastik.applets.serverConfiguration.types import Device, ServerConfig
        from ilastik.config import find_tiktorch_executable, runtime_cfg
        from ilastik.workflows.neuralNetwork._localLauncher import LocalServerLauncher
        from lazyflow.cancel_token import CancellationTokenSource
        from lazyflow.operators.tiktorch import TiktorchConnectionFactory
        from lazyflow.operators.tiktorch.classifier import ModelSession

        predict = self._nn_predict
        tagged_shape = predict.RawImage.meta.getTaggedShape()
        self._input_validator.check_single_image_min_shape(self._model.inputs[0].id, tagged_shape)
        axes = tuple(tagged_shape)
        executable = runtime_cfg.tiktorch_executable or find_tiktorch_executable()
        if not executable:
            raise RuntimeError("Local TikTorch server unavailable. Set ilastik.config.runtime_cfg.tiktorch_executable.")
        device = runtime_cfg.preferred_cuda_device_id or "cpu"

        with ExitStack() as cleanup:
            launcher = LocalServerLauncher(executable)
            address = launcher.start()
            cleanup.callback(launcher.stop)
            factory = TiktorchConnectionFactory()
            cleanup.callback(factory.close)
            config = ServerConfig(id="auto", address=address, devices=[Device(id=device, name=device, enabled=True)])
            connection = factory.ensure_connection(config)
            upload_id = connection.upload(
                self._model_package, progress_cb=lambda _: None, cancel_token=CancellationTokenSource().token
            ).result()
            session = ModelSession(
                connection.create_model_session_with_id(upload_id, [device]), self._model, connection
            )
            cleanup.callback(session.close)
            # The next image may have a different axis order and needs a fresh session.
            cleanup.callback(predict.BlockShape.disconnect)
            cleanup.callback(predict.Classifier.disconnect)
            predict.NumClasses.setValue(session.num_classes)
            predict.BlockShape.setValue(get_inference_block_shape(session, axes))
            predict.Classifier.setValue(session)
            probabilities = predict.PredictionProbabilities[:].wait()
        return xarray.DataArray(probabilities, dims=axes)


class NeuralNetworkClassificationPipeline(_NeuralNetworkPipeline):
    """Run the model saved by a Neural Network Classification (Local) project.

    Prediction starts a local TikTorch server for each call and releases it when the
    call finishes. It uses the TikTorch server installed in the current Python
    environment, or the command in ``ilastik.config.runtime_cfg.tiktorch_executable``.
    Inference defaults to CPU and honors ``runtime_cfg.preferred_cuda_device_id``.

    ```Python
    import imageio.v3 as iio
    import xarray
    from ilastik.experimental.api import NeuralNetworkClassificationPipeline

    image = xarray.DataArray(iio.imread("image.tif"), dims=("y", "x"))
    pipeline = NeuralNetworkClassificationPipeline.from_ilp_file("project.ilp")
    probabilities = pipeline.get_probabilities(image)
    ```
    """

    @classmethod
    def from_ilp_file(cls, path: str | Path) -> "NeuralNetworkClassificationPipeline":
        """Load a local neural network project with an embedded BioImage.IO model."""
        return cls(parser.NeuralNetworkClassificationProject.from_ilp_file(path))

    def __init__(self, project: parser.NeuralNetworkClassificationProject):
        super().__init__()
        self._setup_nn(project.classifier.model_package)

    def get_probabilities(self, raw_data: Union[vigra.VigraArray, xarray.DataArray]) -> xarray.DataArray:
        """Predict pixel probabilities in the input's axis order with class channels last."""
        raw = self._as_channels_last_image(raw_data)
        with self._prediction_lock:
            self._nn_predict.RawImage.setValue(raw, check_changed=False)
            return self._get_nn_probabilities()


class TrainableDomainAdaptationPipeline(_PixelClassificationPipeline, _NeuralNetworkPipeline):
    """Run the forest and enhancer saved by a Trainable Domain Adaptation (Local) project.

    Each call starts a local TikTorch server for the enhancer, using the same
    runtime configuration as :class:`NeuralNetworkClassificationPipeline`.

    ```Python
    import imageio.v3 as iio
    import xarray
    from ilastik.experimental.api import TrainableDomainAdaptationPipeline

    image = xarray.DataArray(iio.imread("volume.tif"), dims=("z", "y", "x"))
    pipeline = TrainableDomainAdaptationPipeline.from_ilp_file("project.ilp")
    probabilities = pipeline.get_nn_probabilities(image)
    ```
    """

    @classmethod
    def from_ilp_file(cls, path: str | Path) -> "TrainableDomainAdaptationPipeline":
        """Load a trained local domain adaptation project with an embedded model."""
        return cls(parser.TrainableDomainAdaptationProject.from_ilp_file(path))

    def __init__(self, project: parser.TrainableDomainAdaptationProject):
        super().__init__()
        self._setup_pixel_classifier(project, cached=True)
        self._setup_nn(project.classifier.model_package)
        self._channels = tuple(project.classifier.selected_channels)
        self._label_count = project.classifier.label_count
        select = OpMultiChannelSelector(graph=self._graph)
        select.SelectedChannels.setValue(self._channels)
        select.Input.connect(self._pixel_probabilities)
        self._nn_predict.RawImage.connect(select.Output)

    def get_nn_probabilities(self, raw_data: Union[vigra.VigraArray, xarray.DataArray]) -> xarray.DataArray:
        """Return enhanced probabilities in the input's axis order with class channels last."""
        raw = self._as_channels_last_image(raw_data)
        if not self._channels or any(not 0 <= channel < self._label_count for channel in self._channels):
            raise ValueError(f"Expected a non-empty selection of pixel classifier channels, got {self._channels}")

        with self._prediction_lock:
            self._set_pixel_input(raw)
            return self._get_nn_probabilities()


class AutocontextPipeline(Pipeline):
    """
    Pipeline for accessing trained Autocontext classifiers from Python

    Example usage:

    ```Python
    from ilastik.experimental.api import AutocontextPipeline
    import imageio.v3 as iio
    import xarray

    img = xarray.DataArray(iio.imread("<path/to/image-file.tif>"), dims=("y", "x"))
    pipeline = AutocontextPipeline.from_ilp_file("<path/to/project.ilp>")

    prob_maps = pipeline.get_probabilities_stage_2(img)
    ```

    """

    @classmethod
    def from_ilp_file(cls, path: str) -> "AutocontextPipeline":
        """
        Create an Autocontext Pipeline instance from a trained project.ilp file

        Args:
            path: Path to the ilp file

        Returns:
            AutocontextPipeline instance configured with trained classifier
        """
        return cls(parser.AutocontextProject.from_ilp_file(path))

    def __init__(self, project: parser.AutocontextProject):
        super().__init__()
        self._num_spatial_dims = len(project.input_data.spatial_axes)
        self._num_channels = project.input_data.num_channels

        graph = self._graph
        self._reorder_op = OpReorderAxes(graph=graph, AxisOrder=ensure_channel_axis(project.input_data.axis_order))

        self._feature_sel_op_stage1 = OpFeatureSelection(graph=graph)
        self._feature_sel_op_stage1.InputImage.connect(self._reorder_op.Output)
        self._feature_sel_op_stage1.FeatureIds.setValue(project.feature_matrix_stage1.feature_ids)
        self._feature_sel_op_stage1.Scales.setValue(project.feature_matrix_stage1.scales)
        self._feature_sel_op_stage1.SelectionMatrix.setValue(project.feature_matrix_stage1.selections)
        self._feature_sel_op_stage1.ComputeIn2d.setValue(project.feature_matrix_stage1.compute_in_2d.tolist())

        self._predict_op_stage1 = OpClassifierPredict(graph=graph)
        self._predict_op_stage1.Classifier.setValue(project.classifier_stage1.classifier)
        self._predict_op_stage1.Classifier.meta.classifier_factory = project.classifier_stage1.classifier_factory
        self._predict_op_stage1.Image.connect(self._feature_sel_op_stage1.OutputImage)
        self._predict_op_stage1.LabelsCount.setValue(project.classifier_stage1.label_count)

        # add stacking
        self._opConvertPMapsToInputPixelType = OpPixelOperator(graph=graph)
        self._opConvertPMapsToInputPixelType.Input.connect(self._predict_op_stage1.PMaps)
        self._opConvertPMapsToInputPixelType.Function.setValue(lambda x: x)

        self._opStacker = OpMultiArrayStacker(graph=graph)
        self._opStacker.Images.resize(2)
        self._opStacker.Images[0].connect(self._reorder_op.Output)
        self._opStacker.Images[1].connect(self._opConvertPMapsToInputPixelType.Output)
        self._opStacker.AxisFlag.setValue("c")

        self._feature_sel_op_stage2 = OpFeatureSelection(graph=graph)
        self._feature_sel_op_stage2.InputImage.connect(self._opStacker.Output)
        self._feature_sel_op_stage2.FeatureIds.setValue(project.feature_matrix_stage2.feature_ids)
        self._feature_sel_op_stage2.Scales.setValue(project.feature_matrix_stage2.scales)
        self._feature_sel_op_stage2.SelectionMatrix.setValue(project.feature_matrix_stage2.selections)
        self._feature_sel_op_stage2.ComputeIn2d.setValue(project.feature_matrix_stage2.compute_in_2d.tolist())

        self._predict_op_stage2 = OpClassifierPredict(graph=graph)
        self._predict_op_stage2.Classifier.setValue(project.classifier_stage2.classifier)
        self._predict_op_stage2.Classifier.meta.classifier_factory = project.classifier_stage2.classifier_factory
        self._predict_op_stage2.Image.connect(self._feature_sel_op_stage2.OutputImage)
        self._predict_op_stage2.LabelsCount.setValue(project.classifier_stage2.label_count)

    def _get_probabilities(self, raw_data: Union[vigra.VigraArray, xarray.DataArray], stage: Literal[1, 2]):
        raw_data = as_vigra_array(raw_data)
        num_channels_in_data = raw_data.channels

        fun_convert = DtypeConvertFunction(raw_data.dtype)

        if self._opConvertPMapsToInputPixelType.Function.value != fun_convert:
            self._opConvertPMapsToInputPixelType.Function.setValue(fun_convert)

        if num_channels_in_data != self._num_channels:
            raise ValueError(
                f"Number of channels mismatch. Classifier trained for {self._num_channels} but input has {num_channels_in_data}"
            )

        num_spatial_in_data = sum(a.isSpatial() for a in raw_data.axistags)
        if num_spatial_in_data != self._num_spatial_dims:
            raise ValueError(
                "Number of spatial dims doesn't match. "
                f"Classifier trained for {self._num_spatial_dims} but input has {num_spatial_in_data}"
            )

        self._reorder_op.Input.setValue(raw_data, check_changed=False)

        if stage == 1:
            predict_op = self._predict_op_stage1
        elif stage == 2:
            predict_op = self._predict_op_stage2
        else:
            raise ValueError(f"Invalid argument {stage=}. There are only stage 1 and 2.")

        probabilities = predict_op.PMaps.value[...]
        return xarray.DataArray(probabilities, dims=tuple(predict_op.PMaps.meta.axistags.keys()))

    def get_probabilities_stage_1(self, raw_data: Union[vigra.VigraArray, xarray.DataArray]) -> xarray.DataArray:
        """
        Get pixel probability map from pipeline.

        Args:
            raw_data: image with same dimensionality as in the trained project file
        """
        with self._prediction_lock:
            return self._get_probabilities(raw_data, stage=1)

    def get_probabilities_stage_2(self, raw_data: Union[vigra.VigraArray, xarray.DataArray]) -> xarray.DataArray:
        """
        Get pixel probability map from pipeline.

        Args:
            raw_data: image with same dimensionality as in the trained project file
        """
        with self._prediction_lock:
            return self._get_probabilities(raw_data, stage=2)


class _ObjectsPipeline(Pipeline):
    def _setup_object_predictor(
        self, classifier: ObjectClassificationClassifier | TrackingClassifier, features: OutputSlot
    ) -> OpObjectPredict:
        predict = OpObjectPredict(graph=self._graph)
        predict.Features.connect(features)
        predict.SelectedFeatures.setValue(classifier.selected_features)
        predict.Classifier.setValue(classifier.classifier)
        predict.LabelsCount.setValue(classifier.label_count)
        return predict

    def _setup_inputs(self, input_data: InputData, raw_slot: InputSlot, segmentation_slot: InputSlot) -> None:
        self._input_data = input_data
        self._raw_channels = self._saved_channels(input_data.role_names[0])
        self._raw_slot = raw_slot
        self._segmentation_slot = segmentation_slot
        self._output_axes = ensure_channel_axis(input_data.axis_order)

    def _saved_channels(self, role: str) -> int | None:
        info = self._input_data._last_lane.get(role)
        if info is None:
            raise ValueError(f"The training project is missing its {role} input")
        if info.shape is None:
            # Older projects saved axis tags without the corresponding extents.
            return None if any(axis.key == "c" for axis in info.axistags) else 1
        return info.tagged_shape.get("c", 1)

    def _set_segmentation_input(self, second_input: Union[vigra.VigraArray, xarray.DataArray]) -> None:
        image = as_vigra_array(second_input).withAxes(*"txyzc")
        if image.channels != 1:
            raise ValueError(f"Expected a single-channel segmentation image, got {image.channels} channels")
        if image.dtype == numpy.bool_:
            image = image.astype(numpy.uint8)
        self._segmentation_slot.setValue(image, check_changed=False)

    def _set_inputs(
        self,
        raw_data: Union[vigra.VigraArray, xarray.DataArray],
        second_input: Union[vigra.VigraArray, xarray.DataArray],
    ) -> None:
        raw = as_vigra_array(raw_data)
        training_data = self._input_data
        if self._raw_channels is not None and raw.channels != self._raw_channels:
            raise ValueError(f"Expected {self._raw_channels} raw channels, got {raw.channels}")
        if {axis.key for axis in raw.axistags if axis.isSpatial()} != set(training_data.spatial_axes):
            raise ValueError(f"Expected raw spatial axes {training_data.spatial_axes}, got {raw.axistags.keys()}")

        raw = raw.withAxes(*"txyzc")
        if "t" not in self._output_axes and raw.shape[0] != 1:
            raise ValueError("This project has no time axis for multi-frame predictions")

        # Extraction checks the pair of shapes as soon as both inputs are ready.
        self._raw_slot.disconnect()
        self._set_segmentation_input(second_input)
        image_shape = self._segmentation_slot.meta.shape
        if raw.shape[:-1] != image_shape[:-1]:
            raise ValueError(f"Time and spatial sizes must match, got {raw.shape[:-1]} and {image_shape[:-1]}")
        self._raw_slot.setValue(raw)


class _ThresholdingPipeline(_ObjectsPipeline):
    def _setup_threshold(self, settings: ThresholdTwoLevels) -> None:
        self._prediction_channels = self._saved_channels("Prediction Maps")
        self._min_prediction_channels = max(settings.channel, settings.core_channel) + 1
        if min(settings.channel, settings.core_channel) < 0 or (
            self._prediction_channels is not None and self._prediction_channels < self._min_prediction_channels
        ):
            raise ValueError("A thresholding channel saved in the project is outside the input channel range")

        self._threshold = OpThresholdTwoLevels(graph=self._graph)
        configure_threshold(self._threshold, settings)
        self._segmentation_slot.connect(self._threshold.Output)

    def _set_segmentation_input(self, second_input: Union[vigra.VigraArray, xarray.DataArray]) -> None:
        image = as_vigra_array(second_input).withAxes(*"txyzc")
        drange = second_input.attrs.get("drange") if isinstance(second_input, xarray.DataArray) else None
        if self._prediction_channels is not None and image.channels != self._prediction_channels:
            raise ValueError(f"Expected {self._prediction_channels} probability-map channels, got {image.channels}")
        if image.channels < self._min_prediction_channels:
            raise ValueError(
                f"The saved threshold requires at least {self._min_prediction_channels} probability-map channels"
            )

        if drange is None and image.dtype == numpy.uint8:
            drange = (0, 255)
        if drange is not None:
            limits = numpy.asarray(drange, dtype=float)
            if limits.shape != (2,) or not numpy.isfinite(limits).all() or limits[0] >= limits[1]:
                raise ValueError("drange must contain two finite, increasing values")
            drange = tuple(limits)
        self._threshold.InputImage.setValue(image, check_changed=False, extra_meta={"drange": drange})


class ObjectClassificationPipeline(_ObjectsPipeline):
    """Load an Object Classification pipeline for the project's saved input type."""

    _extraction_type: type[OpObjectExtractionBase] = OpObjectExtraction

    @classmethod
    def from_ilp_file(cls, path: str | Path) -> "ObjectClassificationPipeline":
        """Load a trained binary-image, label-image, or probability-map project."""
        segmentation = parser.ObjectClassificationFromSegmentationProject.expected_workflow
        label_image = parser.ObjectClassificationFromLabelImageProject.expected_workflow
        probabilities = parser.ObjectClassificationFromProbabilitiesProject.expected_workflow
        variants = {
            segmentation: ObjectClassificationFromSegmentationPipeline,
            label_image: ObjectClassificationFromLabelImagePipeline,
            probabilities: ObjectClassificationFromPredictionPipeline,
        }
        with h5py.File(path, "r") as file:
            workflow = file["workflowName"].asstr()[()]
        if workflow not in variants:
            raise ValueError(f"Unsupported Object Classification workflow: {workflow!r}")
        return variants[workflow].from_ilp_file(str(path))

    def __init__(self, project: _ObjectClassificationProjectBase):
        super().__init__()
        self._project = project
        self._extraction = self._extraction_type(graph=self._graph)
        self._setup_inputs(project.input_data, self._extraction.RawImage, self._extraction.SegmentationImage)
        self._extraction.Features.setValue(project.object_extraction.model_dump(exclude_none=True)["feature_plugins"])

        predict = self._setup_object_predictor(project.classifier, self._extraction.RegionFeatures)

        self._relabel = OpRelabelSegmentation(graph=self._graph)
        self._relabel.Image.connect(self._extraction.LabelImage)
        self._relabel.Features.connect(self._extraction.RegionFeatures)
        self._relabel.ObjectMap.connect(predict.Predictions)

    def cross_validate(self, n_folds: int = 5) -> numpy.ndarray:
        """Return out-of-fold counts for saved labeled objects in stratified folds.

        Rows are true classes and columns are predicted classes, in project
        label order. Each labeled object is held out once, and each fold fits a
        fresh classifier on the remaining objects. Objects from the same image
        can occur in different folds.

        The saved training inputs must be accessible. Choose between 2 folds
        and the total number of labeled objects.
        """
        return cross_validate_objects(self._project, n_folds)

    def _get_object_predictions(
        self,
        raw_data: Union[vigra.VigraArray, xarray.DataArray],
        second_input: Union[vigra.VigraArray, xarray.DataArray],
    ) -> xarray.DataArray:
        with self._prediction_lock:
            self._set_inputs(raw_data, second_input)
            labels = numpy.empty(self._relabel.Output.meta.shape, dtype=numpy.uint8)
            # An empty frame completes its relabel request before later frames are painted.
            for t in range(labels.shape[0]):
                labels[t : t + 1] = self._relabel.Output[t : t + 1].wait()

        ordered = vigra.taggedView(labels, "txyzc").withAxes(*self._output_axes)
        return xarray.DataArray(ordered, dims=tuple(self._output_axes))


class ObjectClassificationFromSegmentationPipeline(ObjectClassificationPipeline):
    """
    Classify objects in a semantic segmentation using a trained ilastik project.

    Example usage:

    ```Python
    import imageio.v3 as iio
    import xarray
    from ilastik.experimental.api import ObjectClassificationFromSegmentationPipeline

    raw = xarray.DataArray(iio.imread("<path/to/raw.tif>"), dims=("y", "x"))
    seg = xarray.DataArray(iio.imread("<path/to/segmentation.tif>") != 0, dims=("y", "x"))
    pipeline = ObjectClassificationFromSegmentationPipeline.from_ilp_file("<path/to/project.ilp>")

    object_predictions = pipeline.get_object_predictions(raw_data=raw, segmentation_image=seg)
    ```
    """

    def __init__(self, project: parser.ObjectClassificationFromSegmentationProject):
        super().__init__(project)

    @classmethod
    def from_ilp_file(cls, path: str) -> "ObjectClassificationFromSegmentationPipeline":
        """
        Create an Object Classification [Inputs: Raw Data, Segmentation] Pipeline instance
        from a trained project.ilp file

        Args:
            path: Path to the ilp file

        Returns:
            ObjectClassificationFromSegmentationPipeline instance configured with trained
            classifier
        """
        return cls(parser.ObjectClassificationFromSegmentationProject.from_ilp_file(path))

    def get_object_predictions(
        self,
        raw_data: Union[vigra.VigraArray, xarray.DataArray],
        segmentation_image: Union[vigra.VigraArray, xarray.DataArray],
    ) -> xarray.DataArray:
        """Classify connected objects in a binary mask and return a class-label image."""
        return self._get_object_predictions(raw_data, segmentation_image)


class ObjectClassificationFromLabelImagePipeline(ObjectClassificationPipeline):
    """
    Classify objects in an integer label image using a trained ilastik project.

    Example usage:

    ```Python
    import imageio.v3 as iio
    import xarray
    from ilastik.experimental.api import ObjectClassificationFromLabelImagePipeline

    raw = xarray.DataArray(iio.imread("<path/to/raw.tif>"), dims=("y", "x"))
    labels = xarray.DataArray(iio.imread("<path/to/labels.tif>").astype("uint32"), dims=("y", "x"))
    pipeline = ObjectClassificationFromLabelImagePipeline.from_ilp_file("<path/to/project.ilp>")

    object_predictions = pipeline.get_object_predictions(raw_data=raw, label_image=labels)
    ```
    """

    _extraction_type = OpObjectExtractionFromLabels

    def __init__(self, project: parser.ObjectClassificationFromLabelImageProject):
        super().__init__(project)

    @classmethod
    def from_ilp_file(cls, path: str) -> "ObjectClassificationFromLabelImagePipeline":
        """Create a pipeline from a trained raw-data and label-image project."""
        return cls(parser.ObjectClassificationFromLabelImageProject.from_ilp_file(path))

    def get_object_predictions(
        self,
        raw_data: Union[vigra.VigraArray, xarray.DataArray],
        label_image: Union[vigra.VigraArray, xarray.DataArray],
    ) -> xarray.DataArray:
        """Classify the object IDs in a label image. ID zero denotes background."""
        return self._get_object_predictions(raw_data, label_image)


class ObjectClassificationFromPredictionPipeline(_ThresholdingPipeline, ObjectClassificationPipeline):
    """
    Classify objects from pixel probability maps using a trained ilastik project.

    Example usage:

    ```Python
    import json
    import h5py
    import imageio.v3 as iio
    import xarray
    from ilastik.experimental.api import ObjectClassificationFromPredictionPipeline

    raw = xarray.DataArray(iio.imread("<path/to/raw.tif>"), dims=("y", "x"))
    with h5py.File("<path/to/raw_Probabilities.h5>", "r") as f:
        dataset = f["exported_data"]
        maps = xarray.DataArray(dataset[()], dims=("y", "x", "c"))
    pipeline = ObjectClassificationFromPredictionPipeline.from_ilp_file("<path/to/project.ilp>")

    object_predictions = pipeline.get_object_predictions(raw_data=raw, prediction_maps=maps)
    ```
    """

    def __init__(self, project: parser.ObjectClassificationFromProbabilitiesProject):
        super().__init__(project)
        self._setup_threshold(project.threshdolding)

    @classmethod
    def from_ilp_file(cls, path: str) -> "ObjectClassificationFromPredictionPipeline":
        """
        Create an Object Classification [Inputs: Raw Data, Pixel Prediction Map] Pipeline
        instance from a trained project.ilp file

        Args:
            path: Path to the ilp file

        Returns:
            ObjectClassificationFromPredictionPipeline instance configured with trained
            classifier
        """
        return cls(parser.ObjectClassificationFromProbabilitiesProject.from_ilp_file(path))

    def get_object_predictions(
        self,
        raw_data: Union[vigra.VigraArray, xarray.DataArray],
        prediction_maps: Union[vigra.VigraArray, xarray.DataArray],
    ) -> xarray.DataArray:
        """Classify objects after applying the project's threshold and size filter.

        Float probability maps normally use [0, 1] and uint8 maps [0, 255].
        A DataArray's drange attribute can supply the input's intensity range.
        """
        return self._get_object_predictions(raw_data, prediction_maps)


def ensure_channel_axis(axis_order):
    if "c" not in axis_order:
        return axis_order + "c"
    return axis_order


def from_project_file(path) -> PixelClassificationPipeline:
    """
    create a PixelClassificationPipeline

    deprecated: please use `experimental.api.PixelClassificationPipeline.from_ilp_file`
    """
    warnings.warn(
        "The `from_project_file` function will disappear in future versions. Please use `PixelClassificationPipeline.from_ilp_file(path)`",
        DeprecationWarning,
    )

    return PixelClassificationPipeline.from_ilp_file(path)


def as_vigra_array(data: Union[vigra.VigraArray, xarray.DataArray]) -> vigra.VigraArray:
    if isinstance(data, vigra.VigraArray):
        return data

    if isinstance(data, xarray.DataArray):
        return vigra.taggedView(data.values, data.dims)

    raise NotImplementedError(f"Data type '{type(data)}' not supported, use `vigra.VigraArray` or `xarray.DataArray`.")
