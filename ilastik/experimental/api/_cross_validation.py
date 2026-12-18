"""Extract saved training samples and score them with fresh classifiers."""

from contextlib import ExitStack
from copy import deepcopy
from operator import index
from pathlib import Path

import h5py
import numpy
import vigra

from ilastik.applets.base.appletSerializer.serializerUtils import stringToSlicing
from ilastik.applets.dataSelection.dataSelectionSerializer import DataSelectionSerializer
from ilastik.applets.dataSelection.opDataSelection import OpDataSelection
from ilastik.applets.featureSelection.opFeatureSelection import OpFeatureSelection
from ilastik.applets.objectClassification.opObjectClassification import (
    make_feature_array,
    object_classifier_factory,
    replace_missing,
)
from ilastik.applets.objectExtraction.opObjectExtraction import (
    OpObjectExtraction,
    OpObjectExtractionBase,
    OpObjectExtractionFromLabels,
)
from ilastik.applets.thresholdTwoLevels.opThresholdTwoLevels import OpThresholdTwoLevels
from ilastik.experimental.parser._projects import (
    ObjectClassificationFromLabelImageProject,
    ObjectClassificationFromProbabilitiesProject,
    PixelClassificationProject,
    _ObjectClassificationProjectBase,
)
from ilastik.experimental.parser.types.applets import FeatureSelection, ThresholdTwoLevels
from lazyflow.classifiers import ParallelVigraRfLazyflowClassifierFactory
from lazyflow.classifiers.lazyflowClassifier import LazyflowVectorwiseClassifierFactoryABC
from lazyflow.graph import Graph, OutputSlot


def configure_pixel_features(operator: OpFeatureSelection, settings: FeatureSelection) -> None:
    operator.FeatureIds.setValue(settings.feature_ids)
    operator.Scales.setValue(settings.scales)
    operator.SelectionMatrix.setValue(settings.selections)
    operator.ComputeIn2d.setValue(settings.compute_in_2d.tolist())


def configure_threshold(operator: OpThresholdTwoLevels, settings: ThresholdTwoLevels) -> None:
    operator.MinSize.setValue(settings.min_size)
    operator.MaxSize.setValue(settings.max_size)
    operator.LowThreshold.setValue(settings.low_threshold)
    operator.HighThreshold.setValue(settings.high_threshold)
    operator.SmootherSigma.setValue(settings.sigmas.model_dump())
    operator.Channel.setValue(settings.channel)
    operator.CoreChannel.setValue(settings.core_channel)
    operator.CurOperator.setValue(settings.threshold_operator)


def _validate_folds(n_folds: int) -> int:
    if isinstance(n_folds, (bool, numpy.bool_)):
        raise ValueError("n_folds must be an integer of at least 2")
    try:
        n_folds = index(n_folds)
    except TypeError as exc:
        raise ValueError("n_folds must be an integer of at least 2") from exc
    if n_folds < 2:
        raise ValueError("n_folds must be an integer of at least 2")
    return n_folds


def _cross_validate(
    samples: list[numpy.ndarray],
    labels: list[numpy.ndarray],
    factory: LazyflowVectorwiseClassifierFactoryABC,
    n_classes: int,
    n_folds: int,
    *,
    feature_names: list[str] | None = None,
    object_classifier: bool = False,
) -> numpy.ndarray:
    if not labels:
        raise ValueError("The project has no labeled training samples")
    targets = numpy.concatenate(labels)
    if n_folds > targets.size:
        raise ValueError(f"n_folds ({n_folds}) exceeds the number of labeled training samples ({targets.size})")
    class_ids, counts = numpy.unique(targets, return_counts=True)
    if not numpy.all(numpy.isin(class_ids, numpy.arange(1, n_classes + 1))):
        raise ValueError("Training labels do not match the project's class IDs")
    features = numpy.concatenate(samples).astype(numpy.float32, copy=False)
    targets = targets.astype(numpy.uint32, copy=False)

    # Shuffle within each class and continue cycling through folds across classes.
    # This balances total fold sizes even when a class has fewer samples than folds.
    random = numpy.random.default_rng(0)
    fold_ids = numpy.empty(targets.size, dtype=numpy.intp)
    offset = 0
    for class_id, count in zip(class_ids, counts):
        rows = random.permutation(numpy.flatnonzero(targets == class_id))
        fold_ids[rows] = (offset + numpy.arange(count)) % n_folds
        offset += count

    matrix = numpy.zeros((n_classes, n_classes), dtype=numpy.int64)
    for fold in range(n_folds):
        held_out = fold_ids == fold
        classifier = deepcopy(factory).create_and_train(features[~held_out], targets[~held_out], feature_names)
        probabilities = classifier.predict_probabilities(features[held_out])
        winners = probabilities.argmax(axis=1)
        # Object forests are built with explicit project-wide classes. Pixel
        # classifiers return columns for their known classes.
        predicted = winners + 1 if object_classifier else numpy.asarray(classifier.known_classes)[winners]
        numpy.add.at(matrix, (targets[held_out] - 1, predicted - 1), 1)
    return matrix


def _training_input(lane: h5py.Group, role: str, axes: str, graph: Graph, cleanup: ExitStack) -> OutputSlot:
    info = lane.get(role)
    if info is None or not len(info):
        raise ValueError(f"Training lane {lane.name} is missing its {role} input")
    info_class = DataSelectionSerializer.dataset_info_class_from_h5(info)
    project_dir = Path(lane.file.filename).parent
    selection = OpDataSelection(graph=graph, forceAxisOrder=[axes], WorkingDirectory=str(project_dir))
    cleanup.callback(selection.cleanUp)
    selection.RoleName.setValue(role)
    selection.Dataset.setValue(info_class.from_h5_group(info))
    return selection.Image


def cross_validate_pixels(project: PixelClassificationProject, n_folds: int) -> numpy.ndarray:
    n_folds = _validate_folds(n_folds)
    samples, labels = [], []
    feature_names = None
    role = project.input_data.role_names[0]
    with h5py.File(project.ilp, "r") as file:
        for lane_name in project.input_data.infos:
            lane_index = int(lane_name.removeprefix("lane"))
            blocks = project.classifier.label_sets.get(f"labels{lane_index:03d}", {})
            if not any(numpy.any(block.label_data) for block in blocks.values()):
                continue
            lane = file[f"Input Data/infos/{lane_name}"]
            axes = "".join(tag.key for tag in next(iter(blocks.values())).axistags if tag.key != "c") + "c"
            graph = Graph()
            with ExitStack() as cleanup:
                raw = _training_input(lane, role, axes, graph, cleanup)
                features = OpFeatureSelection(graph=graph)
                cleanup.callback(features.cleanUp)
                configure_pixel_features(features, project.feature_matrix)
                features.InputImage.connect(raw)
                output = features.OutputImage
                feature_names = output.meta.channel_names
                for block in blocks.values():
                    saved_axes = "".join(tag.key for tag in block.axistags)
                    block_slices = dict(zip(saved_axes, stringToSlicing(block.block_slice), strict=True))
                    target = vigra.taggedView(block.label_data, saved_axes).withAxes(*axes)[..., 0]
                    labeled = numpy.asarray(target) != 0
                    if not labeled.any():
                        continue
                    roi = tuple(block_slices.get(axis, slice(0, 1)) for axis in axes[:-1]) + (slice(None),)
                    samples.append(numpy.asarray(output[roi].wait())[labeled])
                    labels.append(numpy.asarray(target)[labeled])

    factory = deepcopy(project.classifier.classifier_factory)
    if isinstance(factory, ParallelVigraRfLazyflowClassifierFactory):
        factory.set_variable_importance_path(None)
    return _cross_validate(
        samples, labels, factory, project.classifier.label_count, n_folds, feature_names=feature_names
    )


def _read_label_volume(block: h5py.Dataset | h5py.Group) -> numpy.ndarray:
    if isinstance(block, h5py.Group):
        return numpy.ma.masked_array(block["data"][()], mask=block["mask"][()], fill_value=block["fill_value"][()])
    return block[()]


def _restore_object_labels(
    extraction: OpObjectExtractionBase, lane: h5py.Group, lane_index: int, frames: list[int]
) -> None:
    # Saved annotations are indexed by the workflow's consecutive object IDs.
    # Restore any saved label volumes so the IDs remain aligned during extraction.
    if isinstance(extraction, OpObjectExtractionFromLabels):
        blocks = lane.file.get(f"ObjectExtraction/RelabelData/ImageLane{lane_index:03d}", {})
        for block in blocks.values():
            slicing = stringToSlicing(block.attrs["serialization_key"])
            if slicing[0].start in frames:
                array = block["array"] if "array" in block else block["masked_array"]
                extraction.RelabelCacheInput[slicing] = (_read_label_volume(array), dict(block["dict"][()]))
    else:
        blocks = lane.file.get(f"ObjectExtraction/LabelImage_v2/labelimage{lane_index:03d}", {})
        for block in blocks.values():
            slicing = stringToSlicing(block.attrs["blockSlice"])
            if slicing[0].start in frames:
                extraction.LabelImageCacheInput[slicing] = _read_label_volume(block)


def _object_features(project: _ObjectClassificationProjectBase, lane: h5py.Group, lane_index: int, frames: list[int]):
    axes = "txyzc"
    graph = Graph()
    with ExitStack() as cleanup:
        raw_role, segmentation_role = project.input_data.role_names[:2]
        raw = _training_input(lane, raw_role, axes, graph, cleanup)
        segmentation = _training_input(lane, segmentation_role, axes, graph, cleanup)
        atlas = None
        if len(lane.get("Atlas", {})):
            atlas = _training_input(lane, "Atlas", axes, graph, cleanup)

        if isinstance(project, ObjectClassificationFromProbabilitiesProject):
            threshold = OpThresholdTwoLevels(graph=graph)
            cleanup.callback(threshold.cleanUp)
            configure_threshold(threshold, project.threshdolding)
            threshold.RawInput.connect(raw)
            threshold.InputImage.connect(segmentation)
            segmentation = threshold.CachedOutput

        extraction_type = (
            OpObjectExtractionFromLabels
            if isinstance(project, ObjectClassificationFromLabelImageProject)
            else OpObjectExtraction
        )
        extraction = extraction_type(graph=graph)
        cleanup.callback(extraction.cleanUp)
        extraction.Features.setValue(project.object_extraction.model_dump(exclude_none=True)["feature_plugins"])
        extraction.RawImage.connect(raw)
        extraction.SegmentationImage.connect(segmentation)
        if atlas is not None:
            extraction.Atlas.connect(atlas)
        _restore_object_labels(extraction, lane, lane_index, frames)
        return extraction.RegionFeatures(frames).wait()


def cross_validate_objects(project: _ObjectClassificationProjectBase, n_folds: int) -> numpy.ndarray:
    n_folds = _validate_folds(n_folds)
    samples, labels = [], []
    feature_columns = None
    selected_features = project.classifier.selected_features
    with h5py.File(project.ilp, "r") as file:
        for lane_name in project.input_data.infos:
            lane_index = int(lane_name.removeprefix("lane"))
            saved_frames = file.get(f"ObjectClassification/LabelInputs/{lane_index:04d}")
            if saved_frames is None:
                continue
            frame_labels = {}
            for frame, dataset in saved_frames.items():
                target = dataset[()]
                if target.size > 1 and numpy.any(target[1:]):
                    target[0] = 0  # The first object ID is background.
                    frame_labels[int(frame)] = target
            if not frame_labels:
                continue
            lane = file[f"Input Data/infos/{lane_name}"]
            features = _object_features(project, lane, lane_index, sorted(frame_labels))
            matrix, _, columns, targets = make_feature_array(features, selected_features, frame_labels)
            if feature_columns is not None and columns != feature_columns:
                raise ValueError("Training lanes have different selected object features")
            feature_columns = columns
            replace_missing(matrix)
            samples.append(matrix)
            labels.append(targets.ravel())

    n_classes = project.classifier.label_count
    factory = object_classifier_factory(n_classes)
    return _cross_validate(samples, labels, factory, n_classes, n_folds, object_classifier=True)
