"""Transfer panel rows: progress text, error persistence, dismissal."""
from PyQt6.QtCore import QObject, pyqtSignal

from ui.transfer_panel import TransferPanel


class FakeTask(QObject):
    progress_changed = pyqtSignal(object, object)
    finished = pyqtSignal(bool, str)

    def __init__(self, errors=None):
        super().__init__()
        self.description = "Copying 2 items to “Documents”"
        self.errors = errors or []
        self.cancelled = False

    def cancel(self):
        self.cancelled = True


def test_row_shows_description_and_large_sizes(qapp):
    panel = TransferPanel()
    task = FakeTask()
    row = panel.add_task(task)
    assert row.title.text() == "Copying 2 items to “Documents”"
    task.progress_changed.emit(3 * 1024 ** 3, 6 * 1024 ** 3)
    assert row.progress.value() == 500
    assert "3.0 GB of 6.0 GB" in row.label.text()
    row.btn_cancel.click()
    assert task.cancelled


def test_failed_transfer_stays_until_dismissed(qapp):
    panel = TransferPanel()
    task = FakeTask(errors=["a.txt: Permission denied", "b.txt: Permission denied"])
    row = panel.add_task(task)
    task.finished.emit(False, "2 items failed")
    assert row in panel.rows()
    assert "2 items could not be transferred" in row.label.text()
    assert not row.btn_details.isHidden()
    row._dismiss()
    assert panel.rows() == [] and not panel.isVisible()


def test_success_is_dismissed_automatically(qapp, qtbot):
    panel = TransferPanel()
    task = FakeTask()
    panel.add_task(task)
    task.finished.emit(True, "")
    qtbot.waitUntil(lambda: panel.rows() == [], timeout=5000)
