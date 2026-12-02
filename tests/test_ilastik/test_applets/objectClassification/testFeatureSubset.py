from types import SimpleNamespace
from unittest import mock

from qtpy.QtWidgets import QDialog

from ilastik.applets.objectClassification import objectClassificationGui


def test_subset_ignores_legacy_plugins_missing_from_computed_features(monkeypatch):
    computed = {"Computed": {"Count": {}}}

    def value_slot(value):
        slot = mock.Mock()
        slot.return_value.wait.return_value = value
        slot.ready.return_value = True
        return slot

    operator = SimpleNamespace(
        ComputedFeatureNames=value_slot(computed),
        SelectedFeatures=value_slot({}),
        RawImages=SimpleNamespace(meta=SimpleNamespace(getTaggedShape=lambda: {"x": 3, "y": 4})),
    )
    applet = SimpleNamespace(_selectedFeatures={"Computed": {"Count": {}}, "2D Skeleton Features": {"Length": {}}})
    gui = SimpleNamespace(topLevelOperatorView=operator, applet=applet)
    plugins = [
        SimpleNamespace(
            plugin_info=SimpleNamespace(name="2D Skeleton Features"),
            availableFeatures=lambda *_: {"Length": {}},
        ),
        SimpleNamespace(
            plugin_info=SimpleNamespace(name="Computed"),
            availableFeatures=lambda *_: {"Count": {}},
        ),
    ]
    monkeypatch.setattr(objectClassificationGui.plugin_manager, "get_object_feature_plugins", lambda: plugins)
    dialog = mock.Mock()
    dialog.return_value.result.return_value = QDialog.Rejected
    monkeypatch.setattr(objectClassificationGui, "FeatureSubSelectionDialog", dialog)

    objectClassificationGui.ObjectClassificationGui.handleSubsetFeaturesClicked(gui)

    dialog.assert_called_once_with(computed, selectedFeatures=computed, ndim=2)
    operator.SelectedFeatures.setValue.assert_not_called()
