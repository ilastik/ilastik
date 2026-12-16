import logging
from pathlib import Path
from threading import Event

from qtpy.QtCore import QStringListModel, Qt, QThread, Signal, Slot
from qtpy.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QProgressBar,
    QPushButton,
    QVBoxLayout,
)

from ilastik.config import cfg
from ilastik.experimental.api import (
    ProjectPackageCancelled,
    ProjectPackageError,
    export_project_package,
    inspect_project_for_packaging,
)

logger = logging.getLogger(__name__)


class _PackageWorker(QThread):
    progress = Signal(str, int)

    def __init__(self, operation, parent):
        super().__init__(parent)
        self.operation = operation
        self.cancelled = Event()
        self.result = None
        self.error = None

    def run(self):
        try:
            self.result = self.operation(self.cancelled.is_set, self.progress.emit)
        except ProjectPackageCancelled:
            pass
        except Exception as exc:
            self.error = str(exc)
            logger.debug("Project packaging failed", exc_info=True)


class PackageProjectDialog(QDialog):
    def __init__(self, initial_directory, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Package Project")
        self.resize(680, 460)
        self._initial_directory = initial_directory
        self._source = None
        self._plan = None
        self._worker = None
        self._previous_export_error = ""

        layout = QVBoxLayout(self)
        description = QLabel("Create a new folder containing a copy of an existing project and its local input data.")
        description.setWordWrap(True)
        layout.addWidget(description)

        form = QFormLayout()
        self.sourceProjectPath, self.sourceBrowseButton = self._add_picker(
            form, "Source project file", self._browse_source
        )
        self.folderName = QLineEdit()
        form.addRow("&Project folder name", self.folderName)
        self.exportLocation, self.locationBrowseButton = self._add_picker(
            form, "Export location", self._browse_location
        )
        layout.addLayout(form)

        self.preview = QListView()
        self.preview.setAccessibleName("Export preview")
        self.preview.setUniformItemSizes(True)
        self.preview.setLayoutMode(QListView.Batched)
        self._preview_model = QStringListModel(self.preview)
        self.preview.setModel(self._preview_model)
        layout.addWidget(QLabel("Export preview"))
        layout.addWidget(self.preview, stretch=1)

        self.info = QLabel()
        self.info.setTextFormat(Qt.PlainText)
        self.info.setWordWrap(True)
        self.info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        layout.addWidget(self.info)
        self.progress = QProgressBar()
        self.progress.hide()
        layout.addWidget(self.progress)

        buttons = QDialogButtonBox(QDialogButtonBox.Cancel)
        self.cancelButton = buttons.button(QDialogButtonBox.Cancel)
        self.exportButton = buttons.addButton("Export", QDialogButtonBox.ActionRole)
        self.exportButton.setAutoDefault(False)
        self.exportButton.clicked.connect(self._export)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

        self.folderName.textChanged.connect(self._refresh_plan)
        self.info.setText("Choose a saved ilastik project to see what can be packaged.")
        self._set_inputs_enabled()
        self.sourceBrowseButton.setFocus()

    @staticmethod
    def _add_picker(form, label, browse):
        row = QHBoxLayout()
        path = QLineEdit()
        path.setReadOnly(True)
        path.setAccessibleName(label)
        button = QPushButton("Browse...")
        button.setAccessibleName(f"Browse for {label.lower()}")
        button.clicked.connect(browse)
        row.addWidget(path)
        row.addWidget(button)
        form.addRow(label, row)
        return path, button

    def _browse_source(self):
        default_directory = self._initial_directory
        if self.sourceProjectPath.text():
            default_directory = str(Path(self.sourceProjectPath.text()).parent)
        options = QFileDialog.Options()
        if cfg.getboolean("ilastik", "debug"):
            options |= QFileDialog.DontUseNativeDialog
        name, _ = QFileDialog.getOpenFileName(
            self, "Select Source Project", default_directory, "Ilastik project files (*.ilp)", options=options
        )
        if name:
            path = Path(name)
            self._source = None
            self.sourceProjectPath.setText(str(path))
            self.folderName.setText(f"{path.stem}_packaged")
            self.exportLocation.setText(str(path.parent))
            self._inspect(path)

    def _browse_location(self):
        location = QFileDialog.getExistingDirectory(self, "Select Export Location", self.exportLocation.text())
        if location:
            self.exportLocation.setText(str(Path(location)))
            self._refresh_plan()

    def _set_inputs_enabled(self):
        idle = self._worker is None
        eligible = idle and self._source is not None
        self.sourceBrowseButton.setEnabled(idle)
        self.folderName.setEnabled(eligible)
        self.exportLocation.setEnabled(eligible)
        self.locationBrowseButton.setEnabled(eligible)
        self.exportButton.setEnabled(eligible and self._plan is not None)

    def _refresh_plan(self):
        self._plan = None
        if self._source is not None:
            try:
                self._plan = self._source.plan(Path(self.exportLocation.text()), self.folderName.text())
            except ProjectPackageError as exc:
                self.info.setText("\n".join(filter(None, (str(exc), self._remote_notice()))))
            else:
                self.info.setText(self._remote_notice())
        self._preview_model.setStringList([str(path) for path in self._plan.preview] if self._plan else [])
        self._set_inputs_enabled()

    def _remote_notice(self):
        if self._source.remote_urls:
            return "This project uses remote data. Opening the package will still require access to the original URLs."
        return ""

    def _inspect(self, path, previous_error=""):
        self._previous_export_error = previous_error
        self._source = None
        self._refresh_plan()
        self.info.setText("Checking the source project and its inputs...")
        self.progress.setRange(0, 0)
        self._start_worker(
            lambda cancelled, _progress: inspect_project_for_packaging(path, cancelled=cancelled),
            self._inspection_finished,
        )

    @Slot()
    def _inspection_finished(self):
        worker = self._finish_worker()
        self._source = worker.result
        self._refresh_plan()
        previous_error = self._previous_export_error
        if worker.error or previous_error:
            self.info.setText("\n".join(filter(None, (previous_error, worker.error or self.info.text()))))
        elif self._source is None:
            self.info.setText("Project check cancelled. Choose a source project to check again.")

    def _export(self):
        plan = self._plan
        if plan is None or self._worker is not None:
            return
        self.info.setText("Checking the project and destination...")
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self._start_worker(
            lambda cancelled, progress: export_project_package(plan, cancelled=cancelled, progress=progress),
            self._export_finished,
        )

    @Slot()
    def _export_finished(self):
        worker = self._finish_worker()
        if worker.error:
            self._inspect(Path(self.sourceProjectPath.text()), previous_error=worker.error)
        elif worker.result is None:
            self._refresh_plan()
            self.info.setText("\n".join(filter(None, ("Export cancelled.", self.info.text()))))
        else:
            self._plan = None
            self._set_inputs_enabled()
            self.progress.setValue(100)
            self.progress.show()
            self.info.setText("\n".join(filter(None, (f"Package exported to {worker.result}", self._remote_notice()))))

    def _start_worker(self, operation, finished):
        self._worker = _PackageWorker(operation, self)
        self._worker.progress.connect(self._show_progress)
        self._worker.finished.connect(finished)
        self._set_inputs_enabled()
        self.progress.show()
        self._worker.start()

    def _finish_worker(self):
        worker, self._worker = self._worker, None
        worker.deleteLater()
        self.cancelButton.setEnabled(True)
        self.progress.hide()
        return worker

    def _show_progress(self, message, value):
        if self._worker is not None and not self._worker.cancelled.is_set():
            self.info.setText(message)
            self.progress.setValue(value)

    def reject(self):
        if self._worker is None:
            super().reject()
        else:
            self._worker.cancelled.set()
            self.cancelButton.setEnabled(False)
            self.info.setText("Cancelling...")
