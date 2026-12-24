import pytest

from ilastik.widgets.exportObjectInfoDialog import ExportObjectInfoDialog


@pytest.fixture
def export_dialog(qtbot):
    dialog = ExportObjectInfoDialog(dimensions=(1, 10, 10, 1), feature_table={})
    qtbot.addWidget(dialog)
    return dialog


def test_default_feature_table_name_stays_distinct_when_switching_format(export_dialog):
    assert export_dialog.settings()["file path"] == "{dataset_dir}/{nickname}_features.csv"

    export_dialog.ui.fileFormat.setCurrentIndex(1)
    assert export_dialog.settings()["file path"] == "{dataset_dir}/{nickname}_features.h5"

    export_dialog.ui.fileFormat.setCurrentIndex(0)
    assert export_dialog.settings()["file path"] == "{dataset_dir}/{nickname}_features.csv"


def test_custom_feature_table_name_is_preserved(export_dialog):
    export_dialog.ui.exportPath.setText("{dataset_dir}/custom.csv")
    export_dialog.ui.fileFormat.setCurrentIndex(1)
    assert export_dialog.settings()["file path"] == "{dataset_dir}/custom.h5"
