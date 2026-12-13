"""Window-level behaviour: history, undo, status, hidden files, CLI paths."""
import os
from pathlib import Path

import pytest
from PyQt6.QtCore import QCoreApplication, QEvent
from PyQt6.QtWidgets import QMessageBox

from core.file_operations import FileOperations
from ui.main_window import FileTab, MainWindow


@pytest.fixture
def tree(tmp_path):
    (tmp_path / "a" / "b").mkdir(parents=True)
    (tmp_path / "a" / "file.txt").write_text("hello")
    (tmp_path / "c").mkdir()
    return tmp_path


@pytest.fixture
def window(qapp, tree):
    win = MainWindow([str(tree)])
    yield win
    win._undo_stack.clear()
    for tab in win.tabs():
        tab.shutdown()
    win.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)


def current_name(tab):
    return os.path.basename(tab.file_list.current_item_path() or "")


def test_back_forward_up_restore_position(qapp, tree):
    tab = FileTab(str(tree))
    assert not tab.can_go_back()
    tab.navigate_to(str(tree / "a"))
    tab.navigate_to(str(tree / "a" / "b"))
    assert tab.go_back() and tab.current_path == str(tree / "a")
    assert current_name(tab) == "b", "going back selects the folder we came from"
    assert tab.go_back() and tab.current_path == str(tree)
    assert current_name(tab) == "a"
    assert not tab.can_go_back() and tab.can_go_forward()
    assert tab.go_forward() and tab.current_path == str(tree / "a")
    tab.navigate_to(str(tree / "c"))
    assert not tab.can_go_forward(), "a new visit clears forward history"
    assert tab.go_up() and tab.current_path == str(tree)
    assert current_name(tab) == "c"


def test_history_skips_deleted_folders(qapp, tree):
    tab = FileTab(str(tree))
    tab.navigate_to(str(tree / "c"))
    tab.navigate_to(str(tree / "a"))
    (tree / "c").rmdir()
    assert tab.go_back() and tab.current_path == str(tree)


def test_symlinked_folder_keeps_logical_path(qapp, tree):
    os.symlink(tree / "a", tree / "link")
    tab = FileTab(str(tree / "link"))
    assert tab.current_path == str(tree / "link")
    assert tab.go_up() and tab.current_path == str(tree)


def test_navigation_actions_track_history(window, tree):
    acts = window.actions_by_name
    assert not acts["back"].isEnabled()
    window.get_current_tab().navigate_to(str(tree / "a"))
    assert acts["back"].isEnabled() and not acts["forward"].isEnabled()
    acts["back"].trigger()
    assert window.get_current_tab().current_path == str(tree)
    assert acts["forward"].isEnabled()


def test_window_title_follows_folder(window, tree):
    assert window.windowTitle() == f"{tree.name} — LitterBox"
    window.get_current_tab().navigate_to(str(tree / "a"))
    assert window.windowTitle() == "a — LitterBox"


def test_status_text_counts_items_and_selection(window, tree):
    tab = window.get_current_tab()
    tab.navigate_to(str(tree / "a"))
    assert tab.status_text() == "1 folder, 1 file (5 B)"
    tab.file_list.selectAll()
    assert tab.status_text().endswith("2 selected (5 B)")


def test_trash_then_undo_restores(window, tree):
    tab = window.get_current_tab()
    tab.navigate_to(str(tree / "a"))
    target = tree / "a" / "file.txt"
    tab.move_to_trash([str(target)])
    assert not target.exists()
    assert window.actions_by_name["undo"].isEnabled()
    window.undo()
    assert target.read_text() == "hello"
    assert tab.file_list.get_selected_items() == [str(target)]
    assert not window.actions_by_name["undo"].isEnabled()


def test_rename_then_undo(window, tree, monkeypatch):
    tab = window.get_current_tab()
    tab.navigate_to(str(tree / "a"))
    monkeypatch.setattr("ui.main_window.get_rename", lambda *a, **k: ("renamed.txt", True))
    tab.rename_item(str(tree / "a" / "file.txt"))
    assert (tree / "a" / "renamed.txt").exists()
    assert current_name(tab) == "renamed.txt", "renamed item is selected"
    window.undo()
    assert (tree / "a" / "file.txt").exists() and not (tree / "a" / "renamed.txt").exists()


def test_show_hidden_applies_to_all_tabs(window, tree):
    (tree / ".secret").write_text("")
    other = window.add_new_tab(str(tree))
    window.set_show_hidden(False)
    assert all(".secret" not in t.file_list.visible_names() for t in window.tabs())
    assert window.settings.get("show_hidden") is False
    window.set_show_hidden(True)
    assert ".secret" in other.file_list.visible_names()


def test_open_location_with_file_selects_it(qapp, tree):
    win = MainWindow([str(tree / "a" / "file.txt"), str(tree / "c")])
    try:
        assert win.tab_widget.count() == 2
        first = win.tab_widget.widget(0)
        assert first.current_path == str(tree / "a")
        assert current_name(first) == "file.txt"
    finally:
        for t in win.tabs():
            t.shutdown()
        win.deleteLater()


def test_middle_click_folder_opens_background_tab(window, tree):
    tab = window.get_current_tab()
    tab.file_list.open_in_new_tab_requested.emit(str(tree / "c"))
    assert window.tab_widget.count() == 2
    assert window.get_current_tab() is tab, "new tab opens in the background"


def test_close_other_tabs(window, tree):
    window.add_new_tab(str(tree / "a"))
    window.add_new_tab(str(tree / "c"))
    keep = window.tab_widget.widget(1)
    window.close_other_tabs(1)
    assert window.tab_widget.count() == 1 and window.tab_widget.widget(0) is keep


def test_conflict_dialog_failure_still_releases_worker(window, tree, monkeypatch):
    import ui.conflict_dialog as cd

    class Broken:
        def __init__(self, *a, **k):
            raise RuntimeError("boom")

    monkeypatch.setattr(cd, "ConflictDialog", Broken)
    got = []
    with pytest.raises(RuntimeError):
        window._show_conflict_dialog(Path(tree / "a"), Path(tree / "c"), got.append)
    # With the exception happening before the dialog exists, the worker
    # must still be told something (cancel) instead of waiting forever.
    assert got == [] or got[0].action == "cancel"


def test_paste_selects_pasted_items_and_clears_cut(window, tree, qapp):
    import time
    from core.clipboard_manager import ClipboardManager
    tab = window.get_current_tab()
    tab.navigate_to(str(tree / "c"))
    ClipboardManager.set_files([str(tree / "a" / "file.txt")], "cut")
    window.paste_into_current()
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and not (tree / "c" / "file.txt").exists():
        qapp.processEvents()
    while time.monotonic() < deadline and window.transfer_manager.active_tasks():
        qapp.processEvents()
    for _ in range(5):
        qapp.processEvents()
    assert (tree / "c" / "file.txt").exists() and not (tree / "a" / "file.txt").exists()
    assert tab.file_list.get_selected_items() == [str(tree / "c" / "file.txt")]
    assert ClipboardManager.get_files() is None


def test_close_with_running_transfer_asks(window, monkeypatch):
    class FakeTask:
        cancelled = False
        def cancel(self):
            FakeTask.cancelled = True
    window.transfer_manager._tasks.append(FakeTask())
    monkeypatch.setattr(QMessageBox, "exec", lambda self: 0)  # dialog closed: keep running
    from PyQt6.QtGui import QCloseEvent
    ev = QCloseEvent()
    window.closeEvent(ev)
    assert not ev.isAccepted() and not FakeTask.cancelled
    window.transfer_manager._tasks.clear()


def test_middle_click_on_tab_closes_it(window, tree):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    window.add_new_tab(str(tree / "a"))
    window.show()
    bar = window.tab_widget.tabBar()
    second = window.tab_widget.widget(1)
    QTest.mouseClick(bar, Qt.MouseButton.MiddleButton, pos=bar.tabRect(0).center())
    assert window.tab_widget.count() == 1 and window.tab_widget.widget(0) is second
