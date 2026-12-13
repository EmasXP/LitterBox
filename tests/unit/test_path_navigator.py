"""Breadcrumb/location bar behaviour."""
import os
from pathlib import Path

import pytest

from ui.path_navigator import PathNavigator


@pytest.fixture
def nav(qapp, qtbot):
    widget = PathNavigator()
    qtbot.addWidget(widget)
    widget.resize(2000, 30)
    return widget


def test_symlinked_folder_is_not_resolved(nav, tmp_path):
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)
    nav.set_path(link)
    assert str(nav.current_path) == str(link)
    assert nav.crumb_paths()[-1] == str(link)


def test_home_crumb(nav):
    home = str(Path.home())
    os.makedirs(os.path.join(home, "Docs", "x"), exist_ok=True)
    nav.set_path(os.path.join(home, "Docs", "x"))
    labels = [b.text() for _p, b in nav._crumbs]
    assert labels == ["Home", "Docs", "x"]
    assert nav.crumb_paths()[0] == home


def test_trail_kept_when_going_up(nav, tmp_path):
    deep = tmp_path / "a" / "b" / "c"
    deep.mkdir(parents=True)
    nav.set_path(deep)
    nav.set_path(tmp_path / "a")
    assert nav.crumb_paths()[-1] == str(deep), "deeper crumbs stay to go back down"
    roles = {p: b.property("pathRole") for p, b in nav._crumbs}
    assert roles[str(tmp_path / "a")] == "current"
    assert roles[str(deep)] == "trail"
    nav.set_path(tmp_path / "other")
    assert nav.crumb_paths()[-1] == str(tmp_path / "other"), "sideways move starts a new trail"


def test_clicking_ancestor_selects_child_we_came_from(nav, tmp_path):
    deep = tmp_path / "a" / "b"
    deep.mkdir(parents=True)
    nav.set_path(deep)
    emitted = []
    nav.path_changed.connect(emitted.append)
    nav.navigate_to_path(str(tmp_path))
    assert emitted == [str(tmp_path)]
    assert nav.take_selection_hints() == ["a"]


def test_overflow_hides_leading_crumbs_but_keeps_current(nav, tmp_path):
    deep = tmp_path.joinpath(*[f"folder-with-a-long-name-{i}" for i in range(12)])
    deep.mkdir(parents=True)
    nav.set_path(deep)
    nav.resize(300, 30)
    visible = nav.crumb_paths(visible_only=True)
    assert str(deep) in visible
    assert len(visible) < len(nav.crumb_paths())
    menu = nav.overflow_button.menu()
    assert menu is not None and menu.actions()
    assert menu.actions()[0].text() == os.path.dirname(visible[0])
    assert nav.minimumSizeHint().width() < 400, "deep paths must not widen the window"


def test_typed_paths(nav, tmp_path):
    nav.set_path(tmp_path)
    assert nav.resolve_typed_path("sub") == str(tmp_path / "sub")
    assert nav.resolve_typed_path("~") == str(Path.home())
    assert nav.resolve_typed_path("file:///tmp/a%20b") == "/tmp/a b"
    assert nav.resolve_typed_path("sftp://host/x") is None


def test_invalid_path_keeps_editing(nav, tmp_path):
    nav.set_path(tmp_path)
    nav.show()
    nav.enter_edit_mode()
    assert nav.path_edit.text() == str(tmp_path) + os.sep
    emitted = []
    nav.path_changed.connect(emitted.append)
    nav.path_edit.setText(str(tmp_path / "nope"))
    nav.confirm_path_edit()
    assert nav.edit_mode and nav.error_text and not emitted
    assert nav.path_edit.text() == str(tmp_path / "nope"), "typed text is not lost"
    (tmp_path / "yes").mkdir()
    nav.path_edit.setText("yes")
    nav.confirm_path_edit()
    assert not nav.edit_mode and emitted == [str(tmp_path / "yes")]


def test_typed_file_is_emitted_for_selection(nav, tmp_path):
    f = tmp_path / "doc.txt"
    f.write_text("")
    nav.set_path(tmp_path)
    nav.enter_edit_mode()
    emitted = []
    nav.path_changed.connect(emitted.append)
    nav.path_edit.setText(str(f))
    nav.confirm_path_edit()
    assert emitted == [str(f)]


def test_middle_click_requests_new_tab(nav, tmp_path, qtbot):
    from PyQt6.QtCore import Qt
    (tmp_path / "a").mkdir()
    nav.set_path(tmp_path / "a")
    nav.show()
    requested = []
    nav.open_in_new_tab_requested.connect(requested.append)
    path, button = nav._crumbs[-2]
    qtbot.mouseClick(button, Qt.MouseButton.MiddleButton)
    assert requested == [path]


def test_main_window_typed_file_selects_it(qapp, qtbot, tmp_path):
    from ui.main_window import MainWindow
    (tmp_path / "doc.txt").write_text("")
    (tmp_path / "other").mkdir()
    window = MainWindow([str(tmp_path / "other")])
    qtbot.addWidget(window)
    window.navigate_current_tab_to_path(str(tmp_path / "doc.txt"))
    tab = window.get_current_tab()
    assert tab.current_path == str(tmp_path)
    assert tab.file_list.current_item_path() == str(tmp_path / "doc.txt")


def test_deep_path_never_pushes_bar_out_of_toolbar(qapp, qtbot, tmp_path):
    """Regression: a long path made the toolbar move the whole bar into its
    hidden overflow area, so the breadcrumbs disappeared."""
    from ui.main_window import MainWindow
    deep = tmp_path.joinpath(*[f"long-folder-name-{i}" for i in range(15)])
    deep.mkdir(parents=True)
    window = MainWindow([str(deep)])
    qtbot.addWidget(window)
    window.resize(640, 400)
    window.show()
    qtbot.waitExposed(window)
    nav = window.toolbar_path_navigator
    assert nav.sizeHint().width() < 200
    assert nav.isVisible() and nav.width() > 100
    assert str(deep) in nav.crumb_paths(visible_only=True)


def test_separator_uses_chevron_icon_when_available_and_falls_back_to_text(nav, tmp_path, monkeypatch):
    from PyQt6.QtGui import QIcon, QPixmap
    from ui.style import ICON_SIZE_CHEVRON, SPACING_SM

    deep = tmp_path / "a" / "b"
    deep.mkdir(parents=True)

    # Fallback: no theme icon available -> uses text chevron
    monkeypatch.setattr(PathNavigator, "_chevron_icon", staticmethod(lambda: QIcon()))
    nav.set_path(deep)
    sep = nav._separators[-2]
    assert sep is not None
    assert sep.icon().isNull()
    assert sep.text() == "›"

    # With a themed icon -> icon-only, compact fixed width
    pm = QPixmap(16, 16)
    pm.fill()
    monkeypatch.setattr(PathNavigator, "_chevron_icon", staticmethod(lambda: QIcon(pm)))
    nav.set_path(deep)
    sep = nav._separators[-2]
    assert sep is not None
    assert not sep.icon().isNull()
    assert sep.width() == ICON_SIZE_CHEVRON + SPACING_SM
    assert sep.iconSize().width() == ICON_SIZE_CHEVRON
