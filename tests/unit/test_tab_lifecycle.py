"""FileTab change detection and MainWindow tab lifecycle."""
import os
import shutil

from PyQt6 import sip

from ui.main_window import FileTab, MainWindow


def test_deleted_folder_falls_back_to_existing_parent(qapp, tmp_path):
    deep = tmp_path / "a" / "b" / "c"
    deep.mkdir(parents=True)
    tab = FileTab(str(deep))
    shutil.rmtree(tmp_path / "a" / "b")
    tab.refresh()
    assert tab.current_path == str(tmp_path / "a")
    assert tab.file_list.current_path == str(tmp_path / "a")


def test_poll_detects_change_without_inotify(qapp, tmp_path):
    tab = FileTab(str(tmp_path))
    tab._dir_watcher.directoryChanged.disconnect()  # simulate a network mount
    (tmp_path / "late.txt").write_text("x")
    tab._poll_refresh_if_needed()
    assert "late.txt" in tab.file_list.visible_names()


def test_poll_is_cheap_when_nothing_changed(qapp, tmp_path, monkeypatch):
    tab = FileTab(str(tmp_path))
    from core.file_operations import FileOperations
    calls = []
    monkeypatch.setattr(FileOperations, "read_directory",
                        staticmethod(lambda *a, **k: calls.append(a) or ([], None)))
    for _ in range(5):
        tab._poll_refresh_if_needed()
    assert calls == []


def test_polling_runs_only_while_visible(qapp, tmp_path):
    tab = FileTab(str(tmp_path))
    assert not tab._poll_timer.isActive()
    tab.show()
    assert tab._poll_timer.isActive()
    tab.hide()
    assert not tab._poll_timer.isActive()


def test_closed_tab_is_destroyed(qapp, tmp_path):
    from PyQt6.QtCore import QCoreApplication, QEvent
    win = MainWindow()
    win.add_new_tab(str(tmp_path))
    assert win.tab_widget.count() == 2
    tab = win.tab_widget.widget(1)
    win.close_tab(1)
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)
    assert sip.isdeleted(tab)
    assert win.tab_widget.count() == 1
    win.close_tab(0)  # the last tab is never closed
    assert win.tab_widget.count() == 1
    win.deleteLater()
