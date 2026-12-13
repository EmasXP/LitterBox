"""Tests for KDE HIG & Dolphin-inspired improvements across LitterBox."""
import os
import textwrap
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from PyQt6.QtCore import QCoreApplication, QEvent, QPoint, Qt
from PyQt6.QtGui import QKeyEvent
from PyQt6.QtTest import QTest
from PyQt6.QtWidgets import QDialog, QLabel, QMenu

from core.application_manager import DesktopApplication
from core.clipboard_manager import ClipboardManager
from core.file_transfer import ConflictDecision, FileTransferTask
from core.places_manager import PlacesManager, path_to_uri
from ui.conflict_dialog import ConflictDialog
from ui.main_window import FileTab, FilterBar, MainWindow
from ui.path_navigator import PathNavigator
from ui.places_button import ManagePlacesDialog, PlacesButton
from ui.properties_dialog import PropertiesDialog
from ui.rename_dialog import NameDialog


@pytest.fixture
def window(qapp, tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    (tmp_path / "c").mkdir()
    (tmp_path / "one.txt").write_text("1")
    (tmp_path / "two.txt").write_text("22")
    win = MainWindow([str(tmp_path)])
    yield win
    ClipboardManager.clear()
    win._undo_stack.clear()
    for tab in win.tabs():
        tab.shutdown()
    win.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete.value)


# ------------------------------------------------------- cut dimming & status

def test_cut_items_are_marked_dimmed_until_clipboard_changes(window, tmp_path, qapp):
    tab = window.get_current_tab()
    assert tab is not None
    f1 = str(tmp_path / "one.txt")
    f2 = str(tmp_path / "two.txt")

    ClipboardManager.set_files([f1], operation="cut")
    qapp.processEvents()
    assert tab.file_list.is_path_cut(f1)
    assert not tab.file_list.is_path_cut(f2)

    ClipboardManager.set_files([f1], operation="copy")
    qapp.processEvents()
    assert not tab.file_list.is_path_cut(f1)

    ClipboardManager.set_files([f2], operation="cut")
    qapp.processEvents()
    assert tab.file_list.is_path_cut(f2)
    ClipboardManager.clear()
    qapp.processEvents()
    assert not tab.file_list.is_path_cut(f2)


def test_clipboard_and_rename_status_feedback(window, tmp_path, monkeypatch):
    tab = window.get_current_tab()
    assert tab is not None
    f1 = str(tmp_path / "one.txt")

    window.copy_selection(cut=True, paths=[f1])
    assert "Cut" in window.statusBar().currentMessage()
    assert "one.txt" in window.statusBar().currentMessage()

    window.copy_selection(cut=False, paths=[f1, str(tmp_path / "two.txt")])
    assert "Copied 2 items" in window.statusBar().currentMessage()

    tab._copy_location([f1])
    assert "Copied location" in window.statusBar().currentMessage()

    monkeypatch.setattr("ui.main_window.get_rename", lambda *a, **k: ("renamed.txt", True))
    tab.rename_item(f1)
    assert "Renamed" in window.statusBar().currentMessage()
    assert not window._undo_button.isHidden()


# ----------------------------------------- invert selection & keyboard menu

def test_invert_selection_toggles_rows(window, tmp_path):
    tab = window.get_current_tab()
    assert tab is not None
    fl = tab.file_list
    assert fl.select_item_by_name("one.txt")
    assert fl.get_selected_items() == [str(tmp_path / "one.txt")]

    window.actions_by_name["invert_selection"].trigger()
    selected = set(fl.get_selected_items())
    assert str(tmp_path / "one.txt") not in selected
    assert str(tmp_path / "two.txt") in selected
    assert str(tmp_path / "a") in selected


def test_keyboard_context_menu_targets_current_row_or_background(qapp, tmp_path, monkeypatch):
    monkeypatch.setattr(QMenu, "exec", lambda self, *a, **k: None)
    (tmp_path / "alpha.txt").write_text("a")
    tab = FileTab(str(tmp_path))
    tab.show()
    fl = tab.file_list
    item_calls = []
    bg_calls = []
    fl.context_menu_requested.connect(lambda p, pos: item_calls.append((p, pos)))
    fl.background_context_menu_requested.connect(bg_calls.append)

    fl.select_item_by_name("alpha.txt")
    QTest.keyClick(fl, Qt.Key.Key_Menu)
    assert len(item_calls) == 1 and item_calls[0][0] == str(tmp_path / "alpha.txt")

    QTest.keyClick(fl, Qt.Key.Key_F10, Qt.KeyboardModifier.ShiftModifier)
    assert len(item_calls) == 2

    empty = tmp_path / "empty"
    empty.mkdir()
    tab.navigate_to(str(empty))
    QTest.keyClick(fl, Qt.Key.Key_Menu)
    assert len(bg_calls) == 1
    tab.shutdown()


def test_context_menu_paste_into_folder_and_open_with_submenu(window, tmp_path, monkeypatch):
    tab = window.get_current_tab()
    assert tab is not None
    captured = []
    monkeypatch.setattr(QMenu, "exec", lambda self, *a, **k: captured.append(self) or None)

    # Single folder -> "Paste Into Folder"
    ClipboardManager.set_files([str(tmp_path / "one.txt")], "copy")
    tab.show_context_menu(str(tmp_path / "a"), QPoint(0, 0))
    folder_menu = captured[-1]
    paste_action = next(
        (a for a in folder_menu.actions() if a.text().replace("&", "") == "Paste Into Folder"),
        None,
    )
    assert paste_action is not None and paste_action.isEnabled()

    # Single file with ranked apps -> Open With submenu
    app1 = MagicMock(name="Kate")
    app1.name = "Kate"
    app1.icon = ""
    app2 = MagicMock(name="Gedit")
    app2.name = "Gedit"
    app2.icon = ""
    mgr = MagicMock()
    mgr.get_default_application.return_value = app1
    mgr.get_ranked_applications_for_file.return_value = [app1, app2]
    with patch("ui.main_window.get_application_manager", return_value=mgr):
        tab.show_context_menu(str(tmp_path / "one.txt"), QPoint(0, 0))
    file_menu = captured[-1]
    ow_action = next(
        (a for a in file_menu.actions() if a.text().replace("&", "") == "Open With"),
        None,
    )
    assert ow_action is not None and ow_action.menu() is not None
    sub_labels = [a.text().replace("&", "") for a in ow_action.menu().actions() if not a.isSeparator()]
    assert sub_labels == ["Kate", "Gedit", "Other Application…"]


# ------------------------------------------------------------ tab management

def test_close_tabs_left_and_right(window, tmp_path):
    t0 = window.tab_widget.widget(0)
    t1 = window.add_new_tab(str(tmp_path / "a"))
    t2 = window.add_new_tab(str(tmp_path / "b"))
    t3 = window.add_new_tab(str(tmp_path / "c"))

    window.close_tabs_to_right(2)
    assert [window.tab_widget.widget(i) for i in range(window.tab_widget.count())] == [t0, t1, t2]

    window.close_tabs_to_left(1)
    assert [window.tab_widget.widget(i) for i in range(window.tab_widget.count())] == [t1, t2]


def test_move_tab_left_right_and_alt_number_shortcuts(window, tmp_path):
    t0 = window.tab_widget.widget(0)
    t1 = window.add_new_tab(str(tmp_path / "a"))
    t2 = window.add_new_tab(str(tmp_path / "b"))
    assert window.tab_widget.currentWidget() is t2

    window.move_tab_left()
    assert [window.tab_widget.widget(i) for i in range(window.tab_widget.count())] == [t0, t2, t1]
    assert window.tab_widget.currentIndex() == 1

    window.move_tab_right()
    assert [window.tab_widget.widget(i) for i in range(window.tab_widget.count())] == [t0, t1, t2]

    window.switch_to_tab_number(1)
    assert window.tab_widget.currentWidget() is t0
    window.switch_to_tab_number(9)
    assert window.tab_widget.currentWidget() is t2


def test_tab_title_escapes_ampersand(window, tmp_path):
    rd = tmp_path / "R&D"
    rd.mkdir()
    window.add_new_tab(str(rd))
    assert window.tab_widget.tabText(window.tab_widget.count() - 1) == "R&&D"


# --------------------------------------------------- multi-step history

def test_history_steps_navigation(qapp, tmp_path):
    for name in ("d1", "d2", "d3"):
        (tmp_path / name).mkdir()
    tab = FileTab(str(tmp_path))
    tab.navigate_to(str(tmp_path / "d1"))
    tab.navigate_to(str(tmp_path / "d2"))
    tab.navigate_to(str(tmp_path / "d3"))
    assert tab.back_history() == [str(tmp_path / "d2"), str(tmp_path / "d1"), str(tmp_path)]

    assert tab.go_back_steps(2)
    assert tab.current_path == str(tmp_path / "d1")
    assert tab.forward_history() == [str(tmp_path / "d2"), str(tmp_path / "d3")]

    assert tab.go_forward_steps(2)
    assert tab.current_path == str(tmp_path / "d3")
    tab.shutdown()


# --------------------------------------------------------------- FilterBar

def test_filter_bar_match_count_close_and_page_nav(window, tmp_path):
    tab = window.get_current_tab()
    assert tab is not None
    window.show()
    tab.filter_bar.show_filter("one")
    assert tab.filter_bar.match_label.isVisible()
    assert tab.filter_bar.match_label.text() == "1 of 5"

    tab.filter_bar.filter_edit.setText("zzzz_none")
    assert tab.filter_bar.match_label.text() == "No matches"

    tab.filter_bar.close_button.click()
    assert not tab.filter_bar.isVisible()
    assert tab.file_list.filter_text() == ""

    nav_signals = []
    bar = FilterBar()
    bar.navigate_list.connect(nav_signals.append)
    bar.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_PageDown, Qt.KeyboardModifier.NoModifier))
    bar.keyPressEvent(QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_PageUp, Qt.KeyboardModifier.NoModifier))
    assert nav_signals == ["page_down", "page_up"]


# ------------------------------------------------------------- PathNavigator

def test_path_navigator_chevron_subfolders_and_error_icon(qapp, qtbot, tmp_path):
    (tmp_path / "alpha" / "child").mkdir(parents=True)
    (tmp_path / "beta").mkdir()
    (tmp_path / "R&D").mkdir()
    nav = PathNavigator()
    qtbot.addWidget(nav)
    nav.resize(1200, 32)
    nav.set_path(tmp_path / "alpha" / "child")

    # Separator right after tmp_path lists alpha, beta, R&D
    tmp_idx = nav.crumb_paths().index(str(tmp_path))
    sep = nav._separators[tmp_idx]
    assert sep is not None
    menu = sep.menu()
    assert menu is not None
    menu.aboutToShow.emit()
    labels = [a.text() for a in menu.actions()]
    assert labels == ["alpha", "beta", "R&&D"]
    assert menu.actions()[0].font().bold()

    emitted = []
    nav.path_changed.connect(emitted.append)
    menu.actions()[1].trigger()
    assert emitted == [str(tmp_path / "beta")]

    # Invalid typed path sets error state and clears cleanly
    nav.show()
    nav.enter_edit_mode()
    nav.path_edit.setText(str(tmp_path / "missing"))
    nav.confirm_path_edit()
    assert nav.error_text and nav.edit_mode
    nav.path_edit.textEdited.emit("x")
    assert not nav.error_text and nav._error_action is None


# ---------------------------------------------- Open With categories & browse

def test_open_with_categories_and_custom_executable(qapp, tmp_path):
    from ui import application_selection_dialog as mod

    target = tmp_path / "doc.txt"
    target.write_text("hi")
    script = tmp_path / "my_viewer"
    script.write_text("#!/bin/sh\necho ok\n")
    os.chmod(script, 0o755)
    non_exec = tmp_path / "not_exec"
    non_exec.write_text("nope")
    os.chmod(non_exec, 0o644)

    def mk_app(name, path, cats):
        a = MagicMock()
        a.name = name
        a.path = path
        a.desktop_id = os.path.basename(path)
        a.icon = ""
        a.comment = ""
        a.generic_name = ""
        a.categories = cats
        return a

    kate = mk_app("Kate", "/apps/kate.desktop", ["Utility"])
    gimp = mk_app("GIMP", "/apps/gimp.desktop", ["Graphics"])
    mystery = mk_app("Mystery", "/apps/mystery.desktop", [])
    mgr = MagicMock()
    mgr.get_mime_type.return_value = "text/plain"
    mgr.mime_comment.return_value = "plain text"
    mgr.get_default_application.return_value = kate
    mgr.get_ranked_applications_for_file.return_value = [kate]
    mgr.get_all_visible_applications.return_value = [kate, gimp, mystery]

    with patch.object(mod, "get_application_manager", return_value=mgr):
        dlg = mod.ApplicationSelectionDialog(str(target))
        dlg.show_all_cb.setChecked(True)
        headers = [dlg.category_tree.topLevelItem(i).text(0)
                   for i in range(dlg.category_tree.topLevelItemCount())]
        assert headers == ["Recommended (1)", "Graphics (1)", "Other (1)"]

        # Reject non-executable custom binary
        assert not dlg.select_custom_executable(str(non_exec))
        assert "not executable" in dlg.status_label.text()

        # Accept executable binary: Open enabled, Set as Default disabled
        assert dlg.select_custom_executable(str(script))
        selected = dlg.get_selected_application()
        assert isinstance(selected, DesktopApplication)
        assert selected.path == str(script)
        assert selected.get_command_for_file(str(target)) == [str(script), str(target)]
        assert dlg.open_btn.isEnabled()
        assert not dlg.set_default_btn.isEnabled()


# -------------------------------------------- Places KDE sync & Manage dialog

def test_places_kde_xbel_sync_rename_reorder_and_middle_click(qapp, tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")

    d1 = tmp_path / "Work & Play"
    d2 = tmp_path / "Archive"
    d1.mkdir()
    d2.mkdir()
    (tmp_path / "data").mkdir()
    xbel = tmp_path / "data" / "user-places.xbel"
    xbel.write_text(textwrap.dedent(f"""\
        <?xml version="1.0" encoding="UTF-8"?>
        <xbel xmlns:bookmark="http://www.freedesktop.org/standards/desktop-bookmarks">
         <bookmark href="file://{tmp_path}">
          <title>Home</title>
          <info><metadata owner="http://www.kde.org"><isSystemItem>true</isSystemItem></metadata></info>
         </bookmark>
        </xbel>
        """))

    mgr = PlacesManager()
    assert mgr.add_bookmark(str(d1), "Work & Play")
    assert mgr.add_bookmark(str(d2), "Archive")
    assert mgr.is_bookmarked(str(d1))
    # Synced into KDE user-places.xbel while keeping Home system item
    xbel_text = xbel.read_text()
    assert "isSystemItem" in xbel_text
    kde_marks = mgr._parse_kde_places()
    assert [(m.name, m.path) for m in kde_marks] == [("Work & Play", str(d1)), ("Archive", str(d2))]

    # Rename & reorder
    assert mgr.rename_bookmark(str(d1), "Renamed")
    assert mgr.reorder_bookmarks([str(d2), str(d1)])
    marks = mgr.get_bookmarks(force_refresh=True)
    assert [(m.name, m.path) for m in marks] == [("Archive", str(d2)), ("Renamed", str(d1))]

    # ManagePlacesDialog UI works
    dlg = ManagePlacesDialog(mgr)
    assert dlg.list_widget.count() == 2
    assert not dlg.up_btn.isEnabled()
    assert dlg.down_btn.isEnabled()
    dlg.move_selected(1)
    assert [m.path for m in mgr.get_bookmarks(force_refresh=True)] == [str(d1), str(d2)]
    # Selection follows the moved item (d2), so removing deletes d2
    dlg.remove_selected()
    assert [m.path for m in mgr.get_bookmarks(force_refresh=True)] == [str(d1)]
    assert not mgr.is_bookmarked(str(d2))
    dlg.deleteLater()

    # PlacesButton shows Manage Places and escapes &
    assert mgr.add_bookmark(str(d2), "R&D")
    btn = PlacesButton()
    texts = [a.text() for a in btn.menu().actions() if not a.isSeparator()]
    assert "R&&D" in texts
    assert "Manage &Places…" in texts

    # Middle-click on Places menu emits place_open_in_new_tab
    tab_opened = []
    btn.place_open_in_new_tab.connect(tab_opened.append)
    menu = btn.menu()
    menu.show()
    target_action = next(a for a in menu.actions() if a.text() == "R&&D")
    rect = menu.actionGeometry(target_action)
    QTest.mouseClick(menu, Qt.MouseButton.MiddleButton, pos=rect.center())
    assert tab_opened == [str(d2)]


# ------------------------------------ ConflictDialog & Auto-rename all

def test_conflict_dialog_comparison_suggest_and_apply_all_rename(qapp, tmp_path):
    src = tmp_path / "src" / "report.txt"
    dst = tmp_path / "dst" / "report.txt"
    src.parent.mkdir()
    dst.parent.mkdir()
    dst.write_text("old")
    src.write_text("much newer and larger content")
    os.utime(dst, (1_700_000_000, 1_700_000_000))
    os.utime(src, (1_700_003_600, 1_700_003_600))

    dlg = ConflictDialog("report.txt", source_path=str(src), existing_path=str(dst))
    assert dlg.comparison_label is not None
    assert "newer" in dlg.comparison_label.text()
    assert "larger" in dlg.comparison_label.text()

    first = dlg.rename_edit.text()
    assert first == "report (1).txt"
    dlg.suggest_btn.click()
    assert dlg.rename_edit.text() == "report (2).txt"

    dlg.apply_all_cb.setChecked(True)
    dlg._accept()
    assert dlg.decision == "rename"
    assert dlg.apply_all is True
    assert dlg.new_name == "report (2).txt"


def test_transfer_apply_all_auto_renames_remaining_conflicts(qapp, tmp_path):
    src = tmp_path / "src"
    dst = tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    for name in ("a.txt", "b.txt", "c.txt"):
        (src / name).write_text(f"new-{name}")
        (dst / name).write_text(f"old-{name}")

    prompts = []

    def on_conflict(existing, source):
        prompts.append(existing.name)
        return ConflictDecision("rename", apply_all=True)

    task = FileTransferTask(
        [str(src / "a.txt"), str(src / "b.txt"), str(src / "c.txt")],
        str(dst),
        move=False,
        conflict_callback=on_conflict,
    )
    done = []
    task.finished.connect(lambda ok, msg: done.append((ok, msg)))
    task.start()
    deadline = time.monotonic() + 5
    while not done and time.monotonic() < deadline:
        qapp.processEvents()
        time.sleep(0.01)

    assert done == [(True, "")]
    assert prompts == ["a.txt"], "subsequent conflicts must auto-rename without prompting"
    for name in ("a (1).txt", "b (1).txt", "c (1).txt"):
        assert (dst / name).exists()


# ----------------------------------------- PropertiesDialog & NameDialog

def test_properties_dialog_header_octal_and_readonly_guard(qapp, tmp_path, monkeypatch):
    f = tmp_path / "sample.txt"
    f.write_text("hello")
    os.chmod(f, 0o640)

    dlg = PropertiesDialog(str(f))
    assert dlg.icon_label is not None
    assert "(0640)" in dlg.permissions_label.text()
    assert hasattr(dlg, "other_app_btn")
    dlg.done(0)
    dlg.deleteLater()

    # Non-owner: permissions checkboxes are disabled with an explanation
    monkeypatch.setattr(os, "geteuid", lambda: os.stat(f).st_uid + 999)
    dlg2 = PropertiesDialog(str(f))
    assert not dlg2.owner_read_cb.isEnabled()
    assert not dlg2.apply_perm_btn.isEnabled()
    texts = [lbl.text() for lbl in dlg2.findChildren(QLabel)]
    assert any("Only the owner" in t for t in texts)
    dlg2.done(0)
    dlg2.deleteLater()


def test_name_dialog_message_row_visibility_and_styling(qapp, tmp_path):
    dlg = NameDialog("New File", "Name:", str(tmp_path), initial="ok.txt")
    assert dlg._message_row.isHidden()

    dlg.line_edit.setText("bad/name")
    assert not dlg._message_row.isHidden()
    assert dlg.message_label.styleSheet() == ""

    dlg.line_edit.setText(".hidden")
    assert not dlg._message_row.isHidden()
    assert "placeholder-text" in dlg.message_label.styleSheet()
    dlg.deleteLater()
