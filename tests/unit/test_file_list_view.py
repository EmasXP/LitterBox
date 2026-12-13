"""Behaviour of the file list widget: refresh, selection, keys, overlays."""
import os

import pytest
from PyQt6.QtCore import QItemSelectionModel, Qt
from PyQt6.QtTest import QTest

from ui.file_list_view import FileListView


@pytest.fixture
def folder(tmp_path):
    for i in range(10):
        (tmp_path / f"file_{i:02d}.txt").write_text(str(i))
    (tmp_path / "sub").mkdir()
    return tmp_path


@pytest.fixture
def view(qapp, folder):
    v = FileListView()
    v.resize(400, 600)
    v.set_path(str(folder))
    yield v
    v.deleteLater()


def selected_names(view):
    return [os.path.basename(p) for p in view.get_selected_items()]


def test_entering_folder_selects_first_item(view):
    assert view.current_item_path().endswith("sub")


def test_refresh_does_not_reset_model_and_keeps_selection(view, folder):
    resets = []
    view.source_model.modelReset.connect(lambda: resets.append(1))
    view.select_item_by_name("file_05.txt")
    sel = view.selectionModel()
    sel.select(view.index_for_name("file_06.txt"),
               QItemSelectionModel.SelectionFlag.Select | QItemSelectionModel.SelectionFlag.Rows)
    (folder / "file_03.txt").unlink()
    (folder / "new.txt").write_text("x")
    view.refresh()
    assert resets == []
    assert selected_names(view) == ["file_05.txt", "file_06.txt"]
    assert view.current_item_path().endswith("file_05.txt")
    assert "new.txt" in view.visible_names() and "file_03.txt" not in view.visible_names()


def test_unchanged_refresh_emits_no_row_changes(view):
    events = []
    m = view.source_model
    for sig in (m.rowsInserted, m.rowsRemoved, m.dataChanged, m.layoutChanged):
        sig.connect(lambda *a: events.append(1))
    view.refresh()
    assert events == []


def test_modified_file_updates_size(view, folder):
    (folder / "file_00.txt").write_text("much longer content")
    view.refresh()
    m = view.source_model
    row = m.row_of_name("file_00.txt")
    assert m.data(m.index(row, 1), Qt.ItemDataRole.UserRole) == len("much longer content")


def test_shift_down_extends_selection_natively(view):
    view.setFocus()
    view.select_item_by_name("file_02.txt")
    QTest.keyClick(view, Qt.Key.Key_Down, Qt.KeyboardModifier.ShiftModifier)
    QTest.keyClick(view, Qt.Key.Key_Down, Qt.KeyboardModifier.ShiftModifier)
    assert selected_names(view) == ["file_02.txt", "file_03.txt", "file_04.txt"]
    QTest.keyClick(view, Qt.Key.Key_Up, Qt.KeyboardModifier.ShiftModifier)
    assert selected_names(view) == ["file_02.txt", "file_03.txt"]
    QTest.keyClick(view, Qt.Key.Key_Home, Qt.KeyboardModifier.ShiftModifier)
    assert selected_names(view) == ["sub", "file_00.txt", "file_01.txt", "file_02.txt"]
    QTest.keyClick(view, Qt.Key.Key_Down)
    assert len(selected_names(view)) == 1


def test_end_and_home_keys(view):
    QTest.keyClick(view, Qt.Key.Key_End)
    assert view.current_item_path().endswith("file_09.txt")
    QTest.keyClick(view, Qt.Key.Key_Home)
    assert view.current_item_path().endswith("sub")


def test_shift_delete_requests_permanent_delete(view):
    got = []
    view.delete_requested.connect(got.append)
    view.select_item_by_name("file_01.txt")
    QTest.keyClick(view, Qt.Key.Key_Delete, Qt.KeyboardModifier.ShiftModifier)
    assert [os.path.basename(p) for p in got[0]] == ["file_01.txt"]


def test_backspace_and_alt_up_request_parent(view, folder):
    got = []
    view.parent_navigation_requested.connect(lambda p, n: got.append((p, n)))
    QTest.keyClick(view, Qt.Key.Key_Backspace)
    QTest.keyClick(view, Qt.Key.Key_Up, Qt.KeyboardModifier.AltModifier)
    assert got == [(str(folder.parent), folder.name)] * 2


def test_typing_starts_filter_but_space_does_not(view):
    got = []
    view.filter_requested.connect(got.append)
    QTest.keyClicks(view, "fF")
    QTest.keyClick(view, Qt.Key.Key_Space)
    assert got == ["f", "F"]


def test_hidden_files_toggle(qapp, tmp_path):
    (tmp_path / ".hidden").write_text("")
    (tmp_path / "shown").write_text("")
    v = FileListView()
    v.set_show_hidden(True, persist=False)
    v.set_path(str(tmp_path))
    assert v.visible_names() == [".hidden", "shown"]
    v.set_show_hidden(False, persist=False)
    assert v.visible_names() == ["shown"]


def test_broken_symlink_is_listed_with_tooltip(qapp, tmp_path):
    os.symlink(tmp_path / "missing", tmp_path / "dangling")
    v = FileListView()
    v.set_path(str(tmp_path))
    index = v.index_for_name("dangling")
    assert index.isValid()
    assert "Broken link" in index.data(Qt.ItemDataRole.ToolTipRole)
    assert not index.data(Qt.ItemDataRole.DecorationRole).isNull()


def test_unreadable_folder_shows_message(qapp, tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root can read everything")
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0)
    try:
        v = FileListView()
        v.show()
        v.set_path(str(locked))
        assert v.load_error and "permission" in v.load_error.lower()
        assert v._empty_filter_label.isVisible()
    finally:
        locked.chmod(0o755)


def test_icons_are_resolved_lazily(qapp, tmp_path):
    for i in range(50):
        (tmp_path / f"f{i}.txt").write_text("")
    v = FileListView()
    calls = []
    real = v._icon_for_entry
    v.source_model.icon_provider = lambda e: calls.append(e.name) or real(e)
    v.set_path(str(tmp_path))
    assert calls == []
    v.source_model.index(0, 0).data(Qt.ItemDataRole.DecorationRole)
    v.source_model.index(0, 0).data(Qt.ItemDataRole.DecorationRole)
    assert len(calls) == 1


def test_select_paths_selects_pasted_items(view, folder):
    count = view.select_paths([str(folder / "file_07.txt"), str(folder / "file_08.txt"),
                               "/elsewhere/file_01.txt"])
    assert count == 2
    assert selected_names(view) == ["file_07.txt", "file_08.txt"]


def test_sort_preference_is_persisted(view):
    view.sortByColumn(1, Qt.SortOrder.DescendingOrder)
    assert view.settings.get("sort_column") == 1
    assert view.settings.get("sort_order") == 1
    fresh = FileListView()
    assert fresh.source_model.sort_column() == 1
    assert fresh.source_model.sort_order() == Qt.SortOrder.DescendingOrder
    view.sortByColumn(0, Qt.SortOrder.AscendingOrder)


def test_drop_into_same_folder_is_ignored(view, folder, monkeypatch):
    from ui.file_list_view import DropPayload
    prompted = []
    monkeypatch.setattr(view, "_prompt_local_drop", lambda *a: prompted.append(a) or "copy")
    emitted = []
    view.drop_operation_requested.connect(lambda *a: emitted.append(a))

    class FakeEvent:
        def __init__(self):
            self.ignored = False
        def mimeData(self): return None
        def position(self):
            from PyQt6.QtCore import QPointF
            return QPointF(5, 590)  # below the last row: empty area
        def modifiers(self): return Qt.KeyboardModifier.NoModifier
        def ignore(self): self.ignored = True
        def accept(self): pass
        def setDropAction(self, a): pass

    view._drag_payload = DropPayload([str(folder / "file_01.txt")], [], True, str(folder), "copy")
    ev = FakeEvent()
    view.dropEvent(ev)
    assert ev.ignored and not prompted and not emitted


def test_emacs_jump_to_beginning_and_end(view):
    from PyQt6.QtCore import Qt
    from PyQt6.QtTest import QTest
    names = view.visible_names()
    QTest.keyClick(view, ">", Qt.KeyboardModifier.AltModifier)
    assert view.current_item_path().endswith(names[-1])
    QTest.keyClick(view, "<", Qt.KeyboardModifier.AltModifier)
    assert view.current_item_path().endswith(names[0])
