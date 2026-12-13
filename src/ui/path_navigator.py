"""
Location bar: the current path as clickable breadcrumbs, or an editable
text field (Ctrl+L / F6, or click the empty part of the bar).

Behaviour follows GNOME Files and Dolphin:
- paths are logical (symlinked folders are not resolved);
- a path inside the home folder starts with a "Home" crumb;
- after going up, the deeper crumbs stay visible so you can go back down;
- when space runs out the leading crumbs collapse into a "…" menu;
- middle-click on a crumb opens it in a new tab;
- the text field accepts ~, relative paths and file:// URIs, completes
  folder names, and keeps the text with an error if the path is wrong.
"""
import os
from pathlib import Path
from typing import List, Optional, Tuple
from urllib.parse import unquote, urlparse

from PyQt6.QtCore import QDir, QEvent, QPoint, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QFileSystemModel, QIcon, QKeyEvent
from PyQt6.QtWidgets import (QCompleter, QHBoxLayout, QLineEdit, QMenu,
                             QPushButton, QSizePolicy, QToolButton, QToolTip,
                             QWidget)

_CRUMB_STYLE = """
QPushButton[pathRole] {
    border: 1px solid transparent;
    border-radius: 3px;
    padding: 3px 7px;
    margin: 0px;
}
QPushButton[pathRole]:hover {
    border: 1px solid palette(mid);
    background-color: palette(button);
}
QPushButton[pathRole="current"] {
    font-weight: bold;
}
QPushButton[pathRole="trail"] {
    color: palette(placeholder-text);
}
"""


def _normalize(path) -> str:
    return os.path.normpath(os.path.abspath(os.path.expanduser(str(path))))


class _CrumbButton(QPushButton):
    """A breadcrumb; middle-click asks for a new tab."""

    middle_clicked = pyqtSignal()

    def mouseReleaseEvent(self, e):  # type: ignore[override]
        if e is not None and e.button() == Qt.MouseButton.MiddleButton and self.rect().contains(e.pos()):
            self.middle_clicked.emit()
            return
        super().mouseReleaseEvent(e)


class PathNavigator(QWidget):
    """Breadcrumb / text location bar."""

    path_changed = pyqtSignal(str)
    edit_mode_exited = pyqtSignal()
    open_in_new_tab_requested = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.current_path = Path.home()
        self._trail = str(self.current_path)  # deepest path still shown as crumbs
        self.edit_mode = False
        self.error_text = ""
        self._pending_selection_names: List[str] = []
        self._crumbs: List[Tuple[str, QPushButton]] = []
        self.setup_ui()
        self.update_path_display()

    # ------------------------------------------------------------- set-up
    def setup_ui(self):
        self._layout = QHBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setSpacing(2)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)

        self.path_edit = QLineEdit()
        self.path_edit.setVisible(False)
        self.path_edit.setAccessibleName("Location")
        self.path_edit.setClearButtonEnabled(True)
        self.path_edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.path_edit.returnPressed.connect(self.confirm_path_edit)
        self.path_edit.textEdited.connect(self._clear_error)

        self.completer = QCompleter(self)
        self.fs_model = QFileSystemModel(self.completer)
        self.fs_model.setRootPath("")
        self.fs_model.setFilter(QDir.Filter.Dirs | QDir.Filter.NoDotAndDotDot | QDir.Filter.Hidden)
        self.completer.setModel(self.fs_model)
        self.completer.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
        self.completer.setCompletionMode(QCompleter.CompletionMode.PopupCompletion)
        self.path_edit.setCompleter(self.completer)
        self.path_edit.installEventFilter(self)
        self._updating_from_completer = False
        self.path_edit.textChanged.connect(self.update_completer)
        self._layout.addWidget(self.path_edit, 1)

        self.overflow_button = QToolButton()
        self.overflow_button.setText("…")
        self.overflow_button.setToolTip("Parent folders")
        self.overflow_button.setAutoRaise(True)
        self.overflow_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.overflow_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.overflow_button.setMenu(QMenu(self.overflow_button))
        self.overflow_button.hide()
        self._layout.addWidget(self.overflow_button)

        self.button_container = QWidget()
        self.button_container.setStyleSheet(_CRUMB_STYLE)
        self.button_layout = QHBoxLayout(self.button_container)
        self.button_layout.setContentsMargins(0, 0, 0, 0)
        self.button_layout.setSpacing(0)
        # Never let a deep path force the window wider: crumbs that do not
        # fit are moved into the overflow menu instead.
        self.button_container.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._layout.addWidget(self.button_container, 1)
        self.setMinimumWidth(120)

    # -------------------------------------------------------------- crumbs
    def set_path(self, path):
        """Show ``path`` (a logical path; symlinks are not resolved)."""
        new = _normalize(path)
        trail = self._trail
        if not (trail == new or trail.startswith(new.rstrip(os.sep) + os.sep)):
            trail = new  # moved sideways or deeper: start a fresh trail
        self._trail = trail
        self.current_path = Path(new)
        self.update_path_display()

    def _segments(self) -> List[Tuple[str, str]]:
        """(label, path) for every crumb of the trail."""
        trail = self._trail
        home = _normalize(Path.home())
        if trail == home or trail.startswith(home.rstrip(os.sep) + os.sep):
            segments = [("Home", home)]
            rest = trail[len(home):].strip(os.sep)
            base = home
        else:
            segments = [(os.sep, os.sep)]
            rest = trail.strip(os.sep)
            base = os.sep
        for part in rest.split(os.sep) if rest else []:
            base = os.path.join(base, part)
            segments.append((part, base))
        return segments

    def update_path_display(self):
        while self.button_layout.count():
            item = self.button_layout.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._crumbs = []
        current = str(self.current_path)
        reached_current = False
        for label, path in self._segments():
            button = _CrumbButton(label)
            button.setFlat(True)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.setToolTip(path)
            if path == current:
                role = "current"
                reached_current = True
            else:
                role = "trail" if reached_current else "segment"
            button.setProperty("pathRole", role)
            if label == "Home":
                icon = QIcon.fromTheme("user-home")
                if not icon.isNull():
                    button.setIcon(icon)
            button.clicked.connect(lambda _checked=False, p=path: self.navigate_to_path(p))
            button.middle_clicked.connect(lambda p=path: self.open_in_new_tab_requested.emit(p))
            self.button_layout.addWidget(button)
            self._crumbs.append((path, button))
        self.button_layout.addStretch(1)
        self._layout_crumbs()

    def crumb_paths(self, visible_only: bool = False) -> List[str]:
        return [p for p, b in self._crumbs if not visible_only or not b.isHidden()]

    def _layout_crumbs(self):
        """Hide leading crumbs that do not fit and list them under "…"."""
        if not self._crumbs:
            return
        available = self.width() - self.overflow_button.sizeHint().width() - 4
        if available <= 0:
            available = 10 ** 6  # not laid out yet: show everything
        current = str(self.current_path)
        widths = [b.sizeHint().width() for _p, b in self._crumbs]
        # Always keep the current folder; then add crumbs around it,
        # preferring the ancestors closest to it.
        index = next((i for i, (p, _b) in enumerate(self._crumbs) if p == current), len(self._crumbs) - 1)
        shown = {index}
        used = widths[index]
        lo, hi = index - 1, index + 1
        while lo >= 0 and used + widths[lo] <= available:
            used += widths[lo]
            shown.add(lo)
            lo -= 1
        while hi < len(self._crumbs) and used + widths[hi] <= available:
            used += widths[hi]
            shown.add(hi)
            hi += 1
        menu = self.overflow_button.menu()
        if menu is not None:
            menu.clear()
        hidden_ancestors = []
        for i, (path, button) in enumerate(self._crumbs):
            button.setVisible(i in shown)
            if i not in shown and i < index:
                hidden_ancestors.append(path)
        if menu is not None:
            for path in reversed(hidden_ancestors):
                action = menu.addAction(path)
                if action is not None:
                    action.triggered.connect(lambda _checked=False, p=path: self.navigate_to_path(p))
        self.overflow_button.setVisible(bool(hidden_ancestors) and not self.edit_mode)

    def resizeEvent(self, a0):  # type: ignore[override]
        super().resizeEvent(a0)
        self._layout_crumbs()

    def mousePressEvent(self, a0):  # type: ignore[override]
        # Clicking the empty part of the bar starts typing a location.
        if a0 is not None and a0.button() == Qt.MouseButton.LeftButton and not self.edit_mode:
            self.enter_edit_mode()
            return
        super().mousePressEvent(a0)

    def navigate_to_path(self, path, select_child=None):
        """Go to ``path``; when going up, select the folder we came from."""
        path = _normalize(path)
        self._pending_selection_names = []
        if select_child:
            self._pending_selection_names.append(str(select_child))
        else:
            current = str(self.current_path)
            if current.startswith(path.rstrip(os.sep) + os.sep):
                child = current[len(path.rstrip(os.sep)) + 1:].split(os.sep)[0]
                self._pending_selection_names.append(child)
        self.set_path(path)
        self.path_changed.emit(str(self.current_path))

    def take_selection_hints(self) -> List[str]:
        hints = self._pending_selection_names
        self._pending_selection_names = []
        return hints

    # ----------------------------------------------------------- editing
    def update_completer(self, text):
        if not text or self._updating_from_completer:
            return
        expanded = os.path.expanduser(text)
        if expanded.endswith(os.sep) and os.path.isdir(expanded):
            parent_dir = expanded.rstrip(os.sep) or os.sep
        else:
            parent_dir = os.path.dirname(expanded) or os.sep
        index = self.fs_model.index(parent_dir)
        if index.isValid() and self.fs_model.canFetchMore(index):
            self.fs_model.fetchMore(index)

    def toggle_edit_mode(self):
        if self.edit_mode:
            self.exit_edit_mode()
        else:
            self.enter_edit_mode()

    def enter_edit_mode(self):
        self.edit_mode = True
        self._clear_error()
        text = str(self.current_path)
        if text != os.sep:
            text += os.sep  # ready for typing a sub-folder, like GNOME/Dolphin
        self.path_edit.setText(text)
        self.button_container.setVisible(False)
        self.overflow_button.setVisible(False)
        self.path_edit.setVisible(True)
        self.path_edit.setFocus(Qt.FocusReason.ShortcutFocusReason)
        self.path_edit.selectAll()

    def exit_edit_mode(self, notify: bool = True):
        if not self.edit_mode:
            return
        self.edit_mode = False
        popup = self.completer.popup()
        if popup is not None:
            popup.hide()
        self._clear_error()
        self.path_edit.setVisible(False)
        self.button_container.setVisible(True)
        self._layout_crumbs()
        if notify:
            self.edit_mode_exited.emit()

    def resolve_typed_path(self, text: str) -> Optional[str]:
        """Turn typed text into an absolute path ('' / remote URL → None)."""
        text = text.strip()
        if not text:
            return None
        if text.startswith("file:"):
            parsed = urlparse(text)
            if parsed.netloc not in ("", "localhost"):
                return None
            text = unquote(parsed.path)
        elif "://" in text:
            return None
        text = os.path.expanduser(text)
        if not os.path.isabs(text):
            text = os.path.join(str(self.current_path), text)
        return os.path.normpath(text)

    def confirm_path_edit(self):
        typed = self.path_edit.text()
        path = self.resolve_typed_path(typed)
        if path is None:
            if typed.strip():
                self._show_error("Only local folders can be opened.")
                return
            self.exit_edit_mode()
            return
        if not os.path.lexists(path):
            self._show_error(f"“{path}” does not exist.")
            return
        if os.path.isdir(path):
            self.set_path(path)
        self.exit_edit_mode()
        # A file is opened by the window as "its folder, with it selected".
        self.path_changed.emit(path if not os.path.isdir(path) else str(self.current_path))

    def _show_error(self, text: str):
        self.error_text = text
        self.path_edit.setToolTip(text)
        self.path_edit.setStyleSheet("QLineEdit { border: 1px solid palette(highlight); }")
        if self.path_edit.isVisible():
            QToolTip.showText(self.path_edit.mapToGlobal(QPoint(0, self.path_edit.height())),
                              text, self.path_edit)

    def _clear_error(self, *_):
        if self.error_text:
            self.error_text = ""
            self.path_edit.setToolTip("")
            self.path_edit.setStyleSheet("")
            QToolTip.hideText()

    def eventFilter(self, obj, event):  # type: ignore[override]
        if obj is self.path_edit and event is not None:
            if event.type() == QEvent.Type.KeyPress and event.key() == Qt.Key.Key_Tab:
                popup = self.completer.popup()
                if popup is not None and popup.isVisible():
                    completion = self.completer.currentCompletion()
                    if completion:
                        self.path_edit.setText(completion.rstrip(os.sep) + os.sep)
                        self.completer.setCompletionPrefix(self.path_edit.text())
                        self.completer.complete()
                    return True
                return False  # no completion pending: Tab moves focus as usual
            if event.type() == QEvent.Type.FocusOut and self.edit_mode:
                # Leaving the field (not for its completion popup) cancels editing.
                QTimer.singleShot(0, self._exit_if_focus_left)
        return super().eventFilter(obj, event)

    def _exit_if_focus_left(self):
        popup = self.completer.popup()
        if self.edit_mode and not self.path_edit.hasFocus() and not (popup and popup.isVisible()):
            self.exit_edit_mode(notify=False)

    def keyPressEvent(self, a0: QKeyEvent | None):  # type: ignore[override]
        if a0 is not None and a0.key() == Qt.Key.Key_Escape and self.edit_mode:
            self.exit_edit_mode()
            return
        super().keyPressEvent(a0)
