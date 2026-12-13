"""Panel at the bottom of the window listing running file transfers.

Each row says what is happening ("Copying 3 items to “Documents”"), shows
progress, speed and time left, and can be cancelled. Successful transfers
disappear after a moment; failed ones stay until dismissed, with a button
to see which items failed and why.
"""
import time

from PyQt6.QtCore import Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (QFrame, QHBoxLayout, QLabel, QMessageBox,
                             QProgressBar, QSizePolicy, QToolButton,
                             QVBoxLayout, QWidget)

from core.file_operations import FileOperations

_DONE_LINGER_MS = 2500
_CANCELLED_LINGER_MS = 1200


def _format_duration(seconds: float) -> str:
    seconds = int(seconds)
    if seconds >= 3600:
        return f"{seconds // 3600} h {(seconds % 3600) // 60} min"
    if seconds >= 60:
        return f"{seconds // 60} min {seconds % 60} s"
    return f"{seconds} s"


class TransferWidget(QFrame):
    dismissed = pyqtSignal(object)

    def __init__(self, task, parent=None):
        super().__init__(parent)
        self.task = task
        self._start_time = time.monotonic()
        self._speed = 0.0
        self._last_time = self._start_time
        self._last_done = 0
        self._build()
        task.progress_changed.connect(self._on_progress)
        task.finished.connect(self._on_finished)

    def _build(self):
        self.setFrameStyle(QFrame.Shape.StyledPanel | QFrame.Shadow.Sunken)
        outer = self._outer = QHBoxLayout(self)
        outer.setContentsMargins(8, 4, 4, 4)

        text_box = QVBoxLayout()
        text_box.setSpacing(0)
        self.title = QLabel(getattr(self.task, "description", "") or "Transferring files")
        self.title.setTextFormat(Qt.TextFormat.PlainText)
        self.label = QLabel("Preparing…")
        self.label.setStyleSheet("color: palette(placeholder-text);")
        text_box.addWidget(self.title)
        text_box.addWidget(self.label)
        outer.addLayout(text_box, 3)

        self.progress = QProgressBar()
        self.progress.setRange(0, 0)  # busy until the total size is known
        self.progress.setTextVisible(False)
        outer.addWidget(self.progress, 4)

        self.btn_details = QToolButton()
        self.btn_details.setText("Details")
        self.btn_details.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextOnly)
        self.btn_details.clicked.connect(self._show_details)
        self.btn_details.hide()
        outer.addWidget(self.btn_details)

        self.btn_cancel = QToolButton()
        self.btn_cancel.setIcon(QIcon.fromTheme("process-stop", QIcon.fromTheme("dialog-cancel")))
        self.btn_cancel.setText("Cancel")
        self.btn_cancel.setToolTip("Cancel")
        self.btn_cancel.setAccessibleName("Cancel transfer")
        self.btn_cancel.clicked.connect(self.task.cancel)
        outer.addWidget(self.btn_cancel)

    def _on_progress(self, done, total):
        if total:
            self.progress.setRange(0, 1000)
            self.progress.setValue(int(done * 1000 / total))
        now = time.monotonic()
        dt = now - self._last_time
        if dt >= 0.5:
            instant = (done - self._last_done) / dt
            # Smooth the speed so the time estimate does not jump around.
            self._speed = instant if not self._speed else 0.7 * self._speed + 0.3 * instant
            self._last_time, self._last_done = now, done
        parts = [f"{FileOperations.format_size(done)} of {FileOperations.format_size(total)}"]
        if self._speed > 0:
            parts.append(f"{FileOperations.format_size(int(self._speed))}/s")
            if total and done < total:
                parts.append(f"{_format_duration((total - done) / self._speed)} left")
        self.label.setText(" — ".join(parts))

    def _on_finished(self, success, message):
        self.btn_cancel.hide()
        if success:
            self.progress.setRange(0, 1)
            self.progress.setValue(1)
            self.label.setText("Done")
            QTimer.singleShot(_DONE_LINGER_MS, self._dismiss)
        elif message == "Cancelled":
            self.label.setText("Cancelled")
            QTimer.singleShot(_CANCELLED_LINGER_MS, self._dismiss)
        else:
            errors = list(getattr(self.task, "errors", []) or [])
            self.progress.hide()
            if len(errors) > 1:
                self.label.setText(f"{len(errors)} items could not be transferred")
            else:
                self.label.setText((errors[0] if errors else message) or "Failed")
            self.label.setStyleSheet("")
            self.btn_details.setVisible(len(errors) > 1)
            close = QToolButton()
            close.setIcon(QIcon.fromTheme("window-close", QIcon.fromTheme("dialog-close")))
            close.setToolTip("Dismiss")
            close.setAccessibleName("Dismiss")
            close.clicked.connect(self._dismiss)
            self._outer.addWidget(close)

    def _show_details(self):
        errors = list(getattr(self.task, "errors", []) or [])
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setWindowTitle("Transfer Problems")
        box.setText(f"{len(errors)} items could not be transferred.")
        box.setDetailedText("\n".join(errors))
        box.exec()

    def _dismiss(self):
        self.dismissed.emit(self)


class TransferPanel(QWidget):
    emptied = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        layout = self._layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(4)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Maximum)
        self._rows = []

    def add_task(self, task):
        row = TransferWidget(task, self)
        row.dismissed.connect(self._remove)
        self._rows.append(row)
        self._layout.addWidget(row)
        self.setVisible(True)
        return row

    def rows(self):
        return list(self._rows)

    def _remove(self, row):
        if row in self._rows:
            self._rows.remove(row)
            row.setParent(None)
            row.deleteLater()
        if not self._rows:
            self.setVisible(False)
            self.emptied.emit()
