"""
Main window for the LitterBox file manager.

``FileTab`` is one browsing location (file list, filter bar, history,
change detection). ``MainWindow`` owns the tabs, toolbar, status bar,
window-wide actions and keyboard shortcuts, clipboard/transfer handling and
the undo stack.
"""
import os
import shutil
import threading
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PyQt6.QtCore import (QEvent, QFileSystemWatcher, QObject, Qt, QTimer,
                          pyqtSignal)
from PyQt6.QtGui import QAction, QGuiApplication, QIcon, QKeyEvent, QKeySequence
from PyQt6.QtWidgets import (QApplication, QFrame, QHBoxLayout, QLabel,
                             QLineEdit, QMainWindow, QMenu, QMessageBox,
                             QPushButton, QTabBar, QTabWidget, QToolBar,
                             QToolButton, QVBoxLayout, QWidget)

from core import terminal
from core.application_manager import get_application_manager
from core.clipboard_manager import ClipboardManager
from core.file_operations import FileOperations
from core.file_transfer import (ConflictDecision, FileTransferManager,
                                suggest_rename)
from core.places_manager import PlacesManager
from ui.file_list_view import FileListView
from ui.path_navigator import PathNavigator
from ui.places_button import PlacesButton
from ui.rename_dialog import get_new_name, get_rename
from ui.style import SPACING_MD, SPACING_SM
from ui.transfer_panel import TransferPanel
from utils.settings import Settings

APP_NAME = "LitterBox"


def themed_icon(*names: str) -> QIcon:
    """First available theme icon from ``names`` (empty icon if none)."""
    for name in names:
        icon = QIcon.fromTheme(name)
        if not icon.isNull():
            return icon
    return QIcon()


def display_name(path: str) -> str:
    """Short, human name for a folder ("/" for the root)."""
    path = path.rstrip(os.sep) or os.sep
    return os.path.basename(path) or path


def _escape_mnemonic(text: str) -> str:
    """Escape literal '&' so Qt does not treat it as an accelerator key."""
    return text.replace("&", "&&")


def _quoted_list(paths: List[str], limit: int = 5) -> str:
    lines = [f"• {os.path.basename(p)}" for p in paths[:limit]]
    if len(paths) > limit:
        lines.append(f"• … and {len(paths) - limit} more")
    return "\n".join(lines)


def _add_menu_action(menu: QMenu, text: str, slot=None, shortcut=None,
                     icon: Optional[QIcon] = None, enabled: bool = True) -> QAction:
    """Add an action to a context menu; ``shortcut`` is shown as a hint only
    (the real shortcuts live on the window or the file list)."""
    action = QAction(icon or QIcon(), text, menu)
    if shortcut is not None:
        action.setShortcut(QKeySequence(shortcut))
        action.setShortcutVisibleInContextMenu(True)
    action.setEnabled(enabled)
    if slot is not None:
        action.triggered.connect(lambda _checked=False: slot())
    menu.addAction(action)
    return action


class FilterBar(QFrame):
    """Type-ahead filter shown at the bottom of a tab."""

    filter_changed = pyqtSignal(str)
    filter_cleared = pyqtSignal()
    navigate_list = pyqtSignal(str)  # 'up', 'down', 'page_up', 'page_down'
    item_activated = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setup_ui()
        self.setVisible(False)

    def setup_ui(self):
        # Top divider using the theme palette (no hard-coded colours so dark
        # themes work cleanly).
        self.setObjectName("filterBar")
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setStyleSheet("#filterBar { border-top: 1px solid palette(mid); }")
        self.setAutoFillBackground(True)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(SPACING_MD, SPACING_SM, SPACING_MD, SPACING_SM)
        layout.setSpacing(SPACING_SM)
        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter files (Esc to clear)")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.setAccessibleName("Filter files")
        self.filter_edit.setToolTip("Type to filter the file list. Press Esc to clear.")
        filter_icon = themed_icon("view-filter", "edit-find")
        if not filter_icon.isNull():
            self.filter_edit.addAction(filter_icon, QLineEdit.ActionPosition.LeadingPosition)
        self.filter_edit.textChanged.connect(self.filter_changed)
        layout.addWidget(self.filter_edit, 1)

        self.match_label = QLabel()
        self.match_label.setStyleSheet("color: palette(placeholder-text);")
        self.match_label.setTextFormat(Qt.TextFormat.PlainText)
        self.match_label.hide()
        layout.addWidget(self.match_label)

        self.close_button = QToolButton()
        self.close_button.setIcon(themed_icon("window-close", "dialog-close"))
        self.close_button.setText("×")
        self.close_button.setAutoRaise(True)
        self.close_button.setToolTip("Close filter bar (Esc)")
        self.close_button.setAccessibleName("Close filter bar")
        self.close_button.clicked.connect(self.hide_filter)
        layout.addWidget(self.close_button)

    def set_match_count(self, shown: int, total: int, active: bool):
        """Show how many items match the active filter."""
        if not active:
            self.match_label.hide()
            return
        if shown == 0:
            self.match_label.setText("No matches")
        else:
            self.match_label.setText(f"{shown} of {total}")
        self.match_label.show()

    def show_filter(self, initial_text=""):
        self.filter_edit.setText(initial_text)
        self.setVisible(True)
        self.filter_edit.setFocus()

    def hide_filter(self):
        self.filter_edit.clear()
        self.match_label.hide()
        self.setVisible(False)
        self.filter_cleared.emit()

    def keyPressEvent(self, a0: QKeyEvent | None):
        if a0 is None:
            return
        key = a0.key()
        if key == Qt.Key.Key_Escape:
            self.hide_filter()
        elif key == Qt.Key.Key_Up:
            self.navigate_list.emit('up')
        elif key == Qt.Key.Key_Down:
            self.navigate_list.emit('down')
        elif key == Qt.Key.Key_PageUp:
            self.navigate_list.emit('page_up')
        elif key == Qt.Key.Key_PageDown:
            self.navigate_list.emit('page_down')
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.item_activated.emit()
        else:
            super().keyPressEvent(a0)


class FileTab(QWidget):
    """One browsing location: file list, filter bar and navigation history."""

    path_changed = pyqtSignal(str)
    history_changed = pyqtSignal()
    status_changed = pyqtSignal()
    open_in_new_tab_requested = pyqtSignal(str)
    message = pyqtSignal(str)  # transient status bar message
    trashed = pyqtSignal(list)  # [(original_path, path_in_trash or None)]
    renamed = pyqtSignal(str, str)  # old_path, new_path

    MAX_HISTORY = 100

    def __init__(self, initial_path=None, parent=None):
        super().__init__(parent)
        self.current_path = ""
        self._back: List[Tuple[str, Optional[str]]] = []
        self._forward: List[Tuple[str, Optional[str]]] = []
        self._default_app_cache: Dict[str, Optional[str]] = {}

        # inotify-based change notification for the shown folder.
        self._dir_watcher = QFileSystemWatcher(self)
        self._dir_watcher.directoryChanged.connect(self._on_directory_changed)
        # Coalesce bursts of change events into one refresh.
        self._watch_refresh_timer = QTimer(self)
        self._watch_refresh_timer.setSingleShot(True)
        self._watch_refresh_timer.setInterval(250)
        self._watch_refresh_timer.timeout.connect(self._on_debounced_refresh)
        # Fallback for file systems without change notification (NFS, SMB,
        # FUSE): compare the folder's own stat every few seconds. Runs only
        # while the tab is visible and costs one stat() call.
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(2000)
        self._poll_timer.timeout.connect(self._poll_refresh_if_needed)
        self._dir_signature = None

        self.setup_ui()
        self.setup_connections()

        home = str(Path.home())
        if not self.navigate_to(initial_path or home, record_history=False):
            self.navigate_to(home, record_history=False)

    def setup_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.file_list = FileListView()
        layout.addWidget(self.file_list)
        self.filter_bar = FilterBar()
        layout.addWidget(self.filter_bar)

    def setup_connections(self):
        fl = self.file_list
        fl.item_double_clicked.connect(self.on_item_activated)
        fl.context_menu_requested.connect(self.show_context_menu)
        fl.background_context_menu_requested.connect(self.show_background_menu)
        fl.filter_requested.connect(self.on_filter_requested)
        fl.parent_navigation_requested.connect(self.navigate_to_parent_and_select)
        fl.escape_pressed.connect(self._on_file_list_escape)
        fl.rename_requested.connect(self.rename_item)
        fl.drop_operation_requested.connect(self._handle_drop_operation)
        fl.drop_download_requested.connect(self._handle_drop_download)
        fl.trash_requested.connect(self._handle_trash_shortcut)
        fl.delete_requested.connect(self.delete_item)
        fl.open_in_new_tab_requested.connect(self.open_in_new_tab_requested)
        fl.history_back_requested.connect(self.go_back)
        fl.history_forward_requested.connect(self.go_forward)
        fl.contents_changed.connect(self.status_changed)
        selection = fl.selectionModel()
        if selection is not None:
            selection.selectionChanged.connect(lambda *_: self.status_changed.emit())

        self.filter_bar.filter_changed.connect(self.apply_filter)
        self.filter_bar.filter_cleared.connect(self.clear_filter)
        self.filter_bar.navigate_list.connect(self.handle_filter_navigation)
        self.filter_bar.item_activated.connect(self.activate_current_item)

    def _main_window(self) -> Optional['MainWindow']:
        window = self.window()
        return window if isinstance(window, MainWindow) else None

    # ------------------------------------------------------------ navigation
    @staticmethod
    def _normalize(path) -> str:
        # Logical path: symlinked folders keep the path the user followed.
        return os.path.normpath(os.path.abspath(os.path.expanduser(str(path))))

    def navigate_to(self, path, select_entries: Optional[List[str]] = None,
                    ensure_visible: bool = True, record_history: bool = True) -> bool:
        """Show ``path``; returns False if it is not a folder."""
        target = self._normalize(path)
        if not os.path.isdir(target):
            return False
        if record_history and self.current_path and target != self.current_path:
            self._push_history(self._back)
            self._forward.clear()
        self._enter(target, select_entries, ensure_visible)
        return True

    def _enter(self, target: str, select_entries: Optional[List[str]], ensure_visible: bool = True):
        self.current_path = target
        self._default_app_cache.clear()
        # Clear the filter before loading so the first item gets selected.
        if self.filter_bar.isVisible():
            self.filter_bar.hide_filter()
        self.file_list.prepare_selection(select_entries or [], ensure_visible=ensure_visible)
        self.file_list.set_path(target)
        self._watch_current_path()
        self.path_changed.emit(target)
        self.history_changed.emit()
        self.file_list.setFocus()

    def _current_item_name(self) -> Optional[str]:
        path = self.file_list.current_item_path()
        return os.path.basename(path) if path else None

    def _push_history(self, stack):
        stack.append((self.current_path, self._current_item_name()))
        del stack[:-self.MAX_HISTORY]

    def can_go_back(self) -> bool:
        return bool(self._back)

    def can_go_forward(self) -> bool:
        return bool(self._forward)

    def can_go_up(self) -> bool:
        return self.current_path not in ("", os.sep)

    def _go_history(self, source, other) -> bool:
        while source:
            path, name = source.pop()
            if os.path.isdir(path):
                self._push_history(other)
                self._enter(path, [name] if name else None)
                return True
        self.history_changed.emit()
        return False

    def go_back(self) -> bool:
        return self._go_history(self._back, self._forward)

    def go_forward(self) -> bool:
        return self._go_history(self._forward, self._back)

    def back_history(self) -> List[str]:
        """Visited paths behind the current folder, most recent first."""
        return [path for path, _name in reversed(self._back)]

    def forward_history(self) -> List[str]:
        """Visited paths ahead of the current folder, nearest first."""
        return [path for path, _name in reversed(self._forward)]

    def go_back_steps(self, steps: int) -> bool:
        """Jump ``steps`` entries back in history (1 == go_back)."""
        return self._go_history_steps(self._back, self._forward, steps)

    def go_forward_steps(self, steps: int) -> bool:
        """Jump ``steps`` entries forward in history (1 == go_forward)."""
        return self._go_history_steps(self._forward, self._back, steps)

    def _go_history_steps(self, source, other, steps: int) -> bool:
        if steps <= 0 or not source:
            return False
        count = min(steps, len(source))
        self._push_history(other)
        target_entry = None
        for i in range(count):
            entry = source.pop()
            if i < count - 1:
                other.append(entry)
                del other[:-self.MAX_HISTORY]
            else:
                target_entry = entry
        if target_entry is None:
            return False
        path, name = target_entry
        if os.path.isdir(path):
            self._enter(path, [name] if name else None)
            return True
        return self._go_history(source, other)

    def go_up(self) -> bool:
        if not self.can_go_up():
            return False
        parent = os.path.dirname(self.current_path) or os.sep
        return self.navigate_to(parent, select_entries=[os.path.basename(self.current_path)])

    def go_home(self) -> bool:
        return self.navigate_to(str(Path.home()))

    def navigate_to_parent_and_select(self, parent_path, folder_to_select):
        self.navigate_to(parent_path, select_entries=[folder_to_select])

    # ----------------------------------------------------- change detection
    def _watch_current_path(self):
        existing = self._dir_watcher.directories()
        if existing:
            self._dir_watcher.removePaths(existing)
        if self.current_path:
            self._dir_watcher.addPath(self.current_path)
        self._dir_signature = self._read_dir_signature()

    def _read_dir_signature(self):
        try:
            st = os.stat(self.current_path)
        except OSError:
            return None
        return (st.st_ino, st.st_mtime_ns, st.st_ctime_ns, st.st_nlink)

    def refresh(self):
        """Re-read the current folder (incremental; keeps selection)."""
        if self.current_path and not os.path.isdir(self.current_path):
            self._recover_from_missing_folder()
            return
        self.file_list.refresh()
        self._dir_signature = self._read_dir_signature()
        if self.filter_bar.isVisible() and self.file_list.filter_text():
            self.filter_bar.set_match_count(
                self.file_list.proxy_model.rowCount(),
                self.file_list.source_model.rowCount(),
                active=True,
            )

    def _recover_from_missing_folder(self):
        """The shown folder was deleted or unmounted: go to the nearest parent."""
        missing = self.current_path
        parent = os.path.dirname(missing) or os.sep
        while parent != os.sep and not os.path.isdir(parent):
            parent = os.path.dirname(parent) or os.sep
        self.navigate_to(parent, record_history=False)
        self.message.emit(f"“{display_name(missing)}” no longer exists.")

    def _on_debounced_refresh(self):
        self.refresh()

    def _on_directory_changed(self, _changed_path):
        self._watch_refresh_timer.start()

    def _poll_refresh_if_needed(self):
        if self.current_path and self._read_dir_signature() != self._dir_signature:
            self.refresh()

    def showEvent(self, a0):  # type: ignore[override]
        super().showEvent(a0)
        self._poll_timer.start()
        # Catch up on anything that happened while the tab was hidden.
        if self._read_dir_signature() != self._dir_signature:
            self._watch_refresh_timer.start()

    def hideEvent(self, a0):  # type: ignore[override]
        super().hideEvent(a0)
        self._poll_timer.stop()

    def shutdown(self):
        """Stop timers and watchers; call before the tab is destroyed."""
        self._poll_timer.stop()
        self._watch_refresh_timer.stop()
        existing = self._dir_watcher.directories()
        if existing:
            self._dir_watcher.removePaths(existing)

    # ---------------------------------------------------------------- status
    def status_text(self) -> str:
        """One-line summary for the status bar."""
        fl = self.file_list
        if fl.load_error:
            return fl.load_error
        entries = fl.source_model.entries()
        folders = sum(1 for e in entries if e.is_dir)
        files = len(entries) - folders
        total = sum(e.size for e in entries if not e.is_dir)
        parts = []
        if folders:
            parts.append(f"{folders} folder" + ("s" if folders != 1 else ""))
        if files:
            parts.append(f"{files} file" + ("s" if files != 1 else "")
                         + f" ({FileOperations.format_size(total)})")
        text = ", ".join(parts) if parts else "Empty folder"
        shown = fl.proxy_model.rowCount()
        if fl.filter_text() and shown != len(entries):
            text += f" — {shown} shown"
        selected = fl.selected_entries()
        if len(selected) > 1:
            size = sum(e.size for e in selected if not e.is_dir)
            text += f" — {len(selected)} selected ({FileOperations.format_size(size)})"
        return text

    def free_space_text(self) -> str:
        try:
            usage = shutil.disk_usage(self.current_path)
        except OSError:
            return ""
        return f"{FileOperations.format_size(usage.free)} free"

    # ------------------------------------------------------------ activation
    def on_item_activated(self, path, is_directory):
        if is_directory:
            self.navigate_to(path)
        elif FileOperations.is_executable(path):
            self.handle_executable_activation(path)
        else:
            ok, error = FileOperations.open_with_default(path)
            if not ok:
                QMessageBox.warning(self, "Could Not Open File",
                                    f"“{os.path.basename(path)}” could not be opened.\n\n{error}")

    def get_default_app_name(self, path: str) -> Optional[str]:
        """Name of the default application for ``path`` (None for folders/executables)."""
        if os.path.isdir(path) or FileOperations.is_executable(path):
            return None
        if path in self._default_app_cache:
            return self._default_app_cache[path]
        app_name = None
        try:
            default_app = get_application_manager().get_default_application(path)
            if default_app:
                app_name = default_app.name
        except Exception:
            pass  # just don't show an application name
        self._default_app_cache[path] = app_name
        return app_name

    def handle_executable_activation(self, path):
        """Ask how to run an executable (GUI programs start directly)."""
        filename = os.path.basename(path)
        executable_type = FileOperations.get_executable_type(path)
        if executable_type == 'gui':
            success, error = FileOperations.run_executable(path)
            if not success:
                QMessageBox.warning(self, "Could Not Run Program", f"“{filename}” could not be started.\n\n{error}")
            return

        description = {'console': 'a command-line program',
                       'script': 'a script'}.get(executable_type or '', 'an executable file')
        dialog = QMessageBox(self)
        dialog.setIcon(QMessageBox.Icon.Question)
        dialog.setWindowTitle("Run Executable File?")
        dialog.setText(f"“{filename}” is {description}.")
        dialog.setInformativeText("Do you want to run it, or display its contents?")
        run_terminal_button = dialog.addButton("Run in &Terminal", QMessageBox.ButtonRole.AcceptRole)
        run_direct_button = dialog.addButton("&Run", QMessageBox.ButtonRole.AcceptRole)
        edit_button = None
        if FileOperations.is_text_file(path):
            edit_button = dialog.addButton("&Open in Editor", QMessageBox.ButtonRole.ActionRole)
        open_with_button = dialog.addButton("Open &With…", QMessageBox.ButtonRole.ActionRole)
        dialog.addButton(QMessageBox.StandardButton.Cancel)
        dialog.setDefaultButton(run_terminal_button if executable_type == 'script' else run_direct_button)
        dialog.exec()
        clicked = dialog.clickedButton()
        dialog.deleteLater()

        if clicked == run_terminal_button:
            success, error = FileOperations.run_executable(path, force_terminal=True)
        elif clicked == run_direct_button:
            success, error = FileOperations.run_executable_direct(path)
        elif edit_button is not None and clicked == edit_button:
            success, error = FileOperations.open_with_editor(path)
        elif clicked == open_with_button:
            self._open_with(path)
            return
        else:
            return
        if not success:
            QMessageBox.warning(self, "Could Not Run Program", f"“{filename}” could not be started.\n\n{error}")

    def _open_with(self, path: str):
        if not os.path.isfile(path):
            return
        main_window = self._main_window()
        if main_window is not None:
            main_window.show_open_with_dialog(path)

    def open_terminal_here(self, directory: Optional[str] = None):
        directory = directory or self.current_path
        ok, error = terminal.open_terminal_here(directory)
        if not ok:
            QMessageBox.warning(self, "Could Not Open Terminal", error or "No terminal emulator was found.")

    # ---------------------------------------------------------- context menus
    def show_context_menu(self, path, position):
        """Context menu for one or more items."""
        menu = QMenu(self)
        main_window = self._main_window()
        selected_items = self.file_list.get_selected_items()
        if path not in selected_items:
            selected_items = [path]
        multiple = len(selected_items) > 1
        is_dir = os.path.isdir(path)
        is_executable = not is_dir and FileOperations.is_executable(path)

        open_text = "Open"
        if not multiple:
            app_name = self.get_default_app_name(path)
            if app_name:
                open_text = f"Open ({_escape_mnemonic(app_name)})"
        if is_executable:
            open_slot = lambda: self.handle_executable_activation(path)
        elif is_dir:
            open_slot = lambda: self.navigate_to(path)
        else:
            open_slot = lambda: self.on_item_activated(path, False)
        _add_menu_action(menu, open_text, open_slot, Qt.Key.Key_Return,
                         themed_icon("document-open"), enabled=not multiple)
        if is_dir and not multiple:
            _add_menu_action(menu, "Open in New &Tab", lambda: self.open_in_new_tab_requested.emit(path),
                             icon=themed_icon("tab-new"))
            _add_menu_action(menu, "Open Terminal &Here", lambda: self.open_terminal_here(path),
                             icon=themed_icon("utilities-terminal"))
        self._add_open_with_menu(menu, path, enabled=not multiple and os.path.isfile(path))

        menu.addSeparator()
        _add_menu_action(menu, "Cu&t", lambda: main_window and main_window.copy_selection(True, selected_items),
                         QKeySequence.StandardKey.Cut, themed_icon("edit-cut"))
        _add_menu_action(menu, "&Copy", lambda: main_window and main_window.copy_selection(False, selected_items),
                         QKeySequence.StandardKey.Copy, themed_icon("edit-copy"))
        _add_menu_action(menu, "Copy &Location", lambda: self._copy_location(selected_items),
                         "Ctrl+Alt+C", themed_icon("edit-copy-path", "edit-copy"))
        if is_dir and not multiple:
            _add_menu_action(menu, "&Paste Into Folder",
                             lambda: main_window and main_window.paste_into_current(destination=path),
                             QKeySequence.StandardKey.Paste, themed_icon("edit-paste"),
                             enabled=ClipboardManager.get_files() is not None)
        else:
            _add_menu_action(menu, "&Paste", lambda: main_window and main_window.paste_into_current(),
                             QKeySequence.StandardKey.Paste, themed_icon("edit-paste"),
                             enabled=ClipboardManager.get_files() is not None)

        menu.addSeparator()
        _add_menu_action(menu, "Rena&me…", lambda: self.rename_item(path), Qt.Key.Key_F2,
                         themed_icon("edit-rename"), enabled=not multiple)
        trash_text = f"Move to Trash ({len(selected_items)} items)" if multiple else "Move to Trash"
        _add_menu_action(menu, trash_text, lambda: self.move_to_trash(selected_items),
                         Qt.Key.Key_Delete, themed_icon("user-trash"))
        delete_text = f"Delete ({len(selected_items)} items)" if multiple else "Delete"
        _add_menu_action(menu, delete_text, lambda: self.delete_item(selected_items),
                         "Shift+Del", themed_icon("edit-delete"))

        if is_dir and not multiple:
            menu.addSeparator()
            places = PlacesManager()
            if places.is_bookmarked(path):
                _add_menu_action(menu, "Remove from &Places", lambda: self._set_bookmarked(path, False),
                                 icon=themed_icon("bookmark-remove", "bookmarks"))
            else:
                _add_menu_action(menu, "Add to &Places", lambda: self._set_bookmarked(path, True),
                                 icon=themed_icon("bookmark-new", "bookmarks"))

        menu.addSeparator()
        _add_menu_action(menu, "P&roperties",
                         lambda: main_window and main_window.show_properties(path),
                         "Alt+Return", themed_icon("document-properties"))
        menu.exec(position)
        menu.deleteLater()

    def _add_open_with_menu(self, menu: QMenu, path: str, enabled: bool):
        """Dolphin-style 'Open With' submenu listing recommended apps."""
        if not enabled:
            _add_menu_action(menu, "Open &With…", lambda: self._open_with(path), "Ctrl+Return",
                             themed_icon("document-open"), enabled=False)
            return
        ranked = []
        try:
            ranked = list(get_application_manager().get_ranked_applications_for_file(path))[:6]
        except Exception:
            ranked = []
        if not ranked:
            _add_menu_action(menu, "Open &With…", lambda: self._open_with(path), "Ctrl+Return",
                             themed_icon("document-open"), enabled=True)
            return
        submenu = menu.addMenu(themed_icon("document-open"), "Open &With")
        if submenu is None:
            return
        main_window = self._main_window()
        for app in ranked:
            icon_name = getattr(app, 'icon', '') or ''
            icon = (QIcon(icon_name) if os.path.isabs(icon_name) and os.path.exists(icon_name)
                    else themed_icon(icon_name, "application-x-executable") if icon_name
                    else themed_icon("application-x-executable"))
            label = _escape_mnemonic(getattr(app, 'name', '') or str(app))
            _add_menu_action(
                submenu, label,
                lambda a=app: main_window.open_with_application(path, a) if main_window else None,
                icon=icon,
            )
        submenu.addSeparator()
        _add_menu_action(submenu, "&Other Application…", lambda: self._open_with(path),
                         "Ctrl+Return", themed_icon("system-run", "document-open"))

    def show_background_menu(self, position):
        """Context menu for the empty area of the list (the folder itself)."""
        menu = QMenu(self)
        main_window = self._main_window()
        _add_menu_action(menu, "New &Folder…", self.create_new_folder, "Alt+Shift+N",
                         themed_icon("folder-new"))
        _add_menu_action(menu, "New F&ile…", self.create_new_file, "Ctrl+Shift+N",
                         themed_icon("document-new"))
        menu.addSeparator()
        _add_menu_action(menu, "&Paste", lambda: main_window and main_window.paste_into_current(),
                         QKeySequence.StandardKey.Paste, themed_icon("edit-paste"),
                         enabled=ClipboardManager.get_files() is not None)
        _add_menu_action(menu, "Select &All", self.file_list.selectAll,
                         QKeySequence.StandardKey.SelectAll, themed_icon("edit-select-all"))
        _add_menu_action(menu, "&Invert Selection", self.file_list.invert_selection,
                         "Ctrl+Shift+A", themed_icon("edit-select-invert"))
        menu.addSeparator()
        hidden = _add_menu_action(menu, "Show &Hidden Files",
                                  lambda: main_window and main_window.set_show_hidden(not self.file_list.show_hidden),
                                  "Ctrl+H")
        hidden.setCheckable(True)
        hidden.setChecked(self.file_list.show_hidden)
        _add_menu_action(menu, "Open Terminal &Here", self.open_terminal_here, "Shift+F4",
                         themed_icon("utilities-terminal"))
        menu.addSeparator()
        _add_menu_action(menu, "P&roperties",
                         lambda: main_window and main_window.show_properties(self.current_path),
                         icon=themed_icon("document-properties"))
        menu.exec(position)
        menu.deleteLater()

    def _copy_location(self, paths: List[str]):
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None and paths:
            clipboard.setText("\n".join(paths))
            if len(paths) == 1:
                self.message.emit("Copied location to clipboard.")
            else:
                self.message.emit(f"Copied {len(paths)} locations to clipboard.")

    def _set_bookmarked(self, path: str, bookmarked: bool):
        places = PlacesManager()
        ok = places.add_bookmark(path) if bookmarked else places.remove_bookmark(path)
        if ok:
            self.message.emit(f"{'Added' if bookmarked else 'Removed'} “{display_name(path)}” "
                              f"{'to' if bookmarked else 'from'} Places.")

    def _handle_drop_operation(self, paths: List[str], destination_dir: str, move: bool):
        main_window = self._main_window()
        if main_window is not None:
            main_window.handle_drop_operation(paths, destination_dir, move)

    def _handle_drop_download(self, urls: List[str], destination_dir: str):
        main_window = self._main_window()
        if main_window is not None:
            main_window.handle_drop_download(urls, destination_dir)

    # ------------------------------------------------------ file operations
    def rename_item(self, path):
        """Rename ``path``, pre-selecting the base name."""
        current_name = os.path.basename(path)
        directory = os.path.dirname(path)
        new_name, ok = get_rename(self, current_name, directory=directory)
        if not ok or not new_name or new_name == current_name:
            return
        success, result = FileOperations.rename_item(path, new_name)
        if not success:
            QMessageBox.warning(self, "Could Not Rename", f"“{current_name}” could not be renamed.\n\n{result}")
            return
        self.renamed.emit(path, os.path.join(directory, new_name))
        if os.path.abspath(directory) == self.current_path:
            self.file_list.prepare_selection([new_name])
        self.refresh()

    def move_to_trash(self, paths):
        """Move items to the trash (undoable from the window's Undo)."""
        if isinstance(paths, str):
            paths = [paths]
        if not paths:
            return
        failed, trashed = [], []
        for path in paths:
            ok, message, location = FileOperations.trash_item(path)
            if ok:
                trashed.append((path, location))
            else:
                failed.append((os.path.basename(path), message))
        if trashed:
            self.trashed.emit(trashed)
        if failed:
            details = "\n".join(f"• {name}: {error}" for name, error in failed)
            QMessageBox.warning(self, "Could Not Move to Trash",
                                f"The following items could not be moved to the Trash:\n\n{details}")
        self.refresh()

    def _handle_trash_shortcut(self, paths):
        """Delete key: confirm, then move to trash."""
        if isinstance(paths, str):
            paths = [paths]
        if not paths:
            return
        dialog = QMessageBox(self)
        dialog.setIcon(QMessageBox.Icon.Question)
        dialog.setWindowTitle("Move to Trash")
        if len(paths) == 1:
            msg = f"Move “{os.path.basename(paths[0])}” to the Trash?"
        else:
            msg = f"Move {len(paths)} items to the Trash?\n\n{_quoted_list(paths)}"
        dialog.setText(msg)
        dialog.setInformativeText("You can undo this with Ctrl+Z or restore the items from the Trash.")
        dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        dialog.setDefaultButton(QMessageBox.StandardButton.Yes)
        yes_btn = dialog.button(QMessageBox.StandardButton.Yes)
        if yes_btn:
            yes_btn.setText("Move to Trash")
        no_btn = dialog.button(QMessageBox.StandardButton.No)
        if no_btn:
            no_btn.setText("Cancel")
        reply = dialog.exec()
        dialog.deleteLater()
        if reply == QMessageBox.StandardButton.Yes:
            self.move_to_trash(paths)

    def delete_item(self, paths):
        """Permanently delete items after confirmation."""
        if isinstance(paths, str):
            paths = [paths]
        if not paths:
            return
        dialog = QMessageBox(self)
        dialog.setIcon(QMessageBox.Icon.Warning)
        dialog.setWindowTitle("Delete Permanently")
        if len(paths) == 1:
            message = f"Permanently delete “{os.path.basename(paths[0])}”?"
        else:
            message = f"Permanently delete {len(paths)} items?\n\n{_quoted_list(paths)}"
        dialog.setText(message)
        dialog.setInformativeText("Deleted items are not moved to the Trash and cannot be restored.")
        dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        yes_button = dialog.button(QMessageBox.StandardButton.Yes)
        if yes_button:
            yes_button.setText("Delete")
            yes_button.setIcon(themed_icon("edit-delete"))
        no_button = dialog.button(QMessageBox.StandardButton.No)
        if no_button:
            no_button.setText("Cancel")
        # The safe choice is the default for an irreversible action.
        dialog.setDefaultButton(QMessageBox.StandardButton.No)
        reply = dialog.exec()
        dialog.deleteLater()
        if reply != QMessageBox.StandardButton.Yes:
            return
        failed = []
        for path in paths:
            success, result = FileOperations.delete_item(path)
            if not success:
                failed.append((os.path.basename(path), result))
        if failed:
            details = "\n".join(f"• {name}: {error}" for name, error in failed)
            QMessageBox.warning(self, "Could Not Delete",
                                f"The following items could not be deleted:\n\n{details}")
        self.refresh()

    def create_new_folder(self):
        name, ok = get_new_name(self, "New Folder", "Folder name:", self.current_path, "New Folder")
        if ok and name:
            success, result = FileOperations.create_folder(self.current_path, name)
            if not success:
                QMessageBox.warning(self, "Could Not Create Folder", result)
            else:
                self.file_list.prepare_selection([name])
                self.refresh()

    def create_new_file(self):
        name, ok = get_new_name(self, "New File", "File name:", self.current_path, "New File")
        if ok and name:
            success, result = FileOperations.create_file(self.current_path, name)
            if not success:
                QMessageBox.warning(self, "Could Not Create File", result)
            else:
                self.file_list.prepare_selection([name])
                self.refresh()

    # ----------------------------------------------------------------- filter
    def apply_filter(self, filter_text):
        """Show only entries whose name contains ``filter_text``."""
        if not filter_text:
            self.clear_filter()
            return
        fl = self.file_list
        previous = fl.current_item_path()
        selected = fl.get_selected_items()
        fl.set_filter_text(filter_text)
        # Keep the current item if it still matches, else the first
        # still-visible selected item, else the first match.
        current = fl.current_item_path()
        if current and current == previous:
            fl.ensure_current_selection_visible()
        else:
            for path in selected:
                if fl.select_item_by_name(os.path.basename(path)):
                    break
            else:
                first = fl.proxy_model.index(0, 0)
                if first.isValid():
                    fl.setCurrentIndex(first)
        self.filter_bar.set_match_count(
            fl.proxy_model.rowCount(), fl.source_model.rowCount(), active=True)
        self.status_changed.emit()

    def clear_filter(self):
        self.file_list.set_filter_text("")
        self.filter_bar.set_match_count(0, 0, active=False)
        if self.file_list.currentIndex().isValid():
            self.file_list.ensure_current_selection_visible()
        else:
            self.file_list.select_first_item_if_none_selected()
        self.file_list.setFocus()
        self.status_changed.emit()

    def handle_filter_navigation(self, direction):
        count = self.file_list.proxy_model.rowCount()
        if count <= 0:
            return
        current = self.file_list.currentIndex()
        if not current.isValid():
            self.file_list.select_first_item_if_none_selected()
            return
        page = max(1, self.file_list.viewport().height() // max(1, self.file_list.sizeHintForRow(0)) - 1) if self.file_list.viewport() else 10
        step = {'up': -1, 'down': 1, 'page_up': -page, 'page_down': page}.get(direction)
        if step is None:
            return
        row = max(0, min(count - 1, current.row() + step))
        index = self.file_list.proxy_model.index(row, 0)
        self.file_list.setCurrentIndex(index)
        self.file_list.scrollTo(index)

    def activate_current_item(self):
        entry = self.file_list.entry_for_index(self.file_list.currentIndex())
        if entry is None:
            return
        if entry.is_dir:
            self.filter_bar.hide_filter()
        self.on_item_activated(entry.path, entry.is_dir)

    def show_filter_bar(self):
        self.filter_bar.show_filter(self.filter_bar.filter_edit.text())

    def _on_file_list_escape(self):
        """Esc in the list: close the filter and leave path editing."""
        if self.filter_bar.isVisible():
            self.filter_bar.hide_filter()
        main_window = self._main_window()
        if main_window is not None:
            nav = main_window.toolbar_path_navigator
            if getattr(nav, 'edit_mode', False):
                nav.exit_edit_mode()

    def on_filter_requested(self, character):
        self.filter_bar.show_filter(character)


class _ConflictBridge(QObject):
    """Runs the conflict dialog in the GUI thread for worker threads."""
    request = pyqtSignal(object, object, object)  # existing Path, source Path, completion callback


class MainWindow(QMainWindow):
    """Main application window."""

    def __init__(self, initial_paths: Optional[List[str]] = None):
        super().__init__()
        self.settings = Settings()
        self.transfer_manager = FileTransferManager()
        self._conflict_bridge = _ConflictBridge()
        self._conflict_bridge.request.connect(self._show_conflict_dialog)
        # Debounced refresh while transfers write into the shown folder.
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(250)
        self._refresh_timer.timeout.connect(self._refresh_visible_tab)
        self.recent_tab_order: List[int] = []
        self._undo_stack: List[Tuple[str, Any]] = []
        self.actions_by_name: Dict[str, QAction] = {}

        self.setup_actions()
        self.setup_ui()
        self.restore_settings()

        paths = [p for p in (initial_paths or []) if p]
        for path in paths or [None]:
            self.open_location(path, new_tab=self.tab_widget.count() > 0)

    # ------------------------------------------------------------- actions
    def _action(self, name: str, text: str, slot, shortcuts=(), icon: Optional[QIcon] = None,
                tip: str = "", checkable: bool = False) -> QAction:
        action = QAction(icon or QIcon(), text, self)
        if shortcuts:
            action.setShortcuts([QKeySequence(s) for s in shortcuts])
        if tip:
            action.setToolTip(tip)
            action.setStatusTip(tip)
        action.setCheckable(checkable)
        if checkable:
            action.toggled.connect(slot)
        else:
            action.triggered.connect(lambda _checked=False: slot())
        self.addAction(action)  # shortcuts work anywhere in the window
        self.actions_by_name[name] = action
        return action

    def setup_actions(self):
        A = self._action
        A("back", "&Back", self.go_back, ["Alt+Left", QKeySequence(QKeySequence.StandardKey.Back)],
          themed_icon("go-previous"), "Go back (Alt+Left)")
        A("forward", "&Forward", self.go_forward,
          ["Alt+Right", QKeySequence(QKeySequence.StandardKey.Forward)],
          themed_icon("go-next"), "Go forward (Alt+Right)")
        A("up", "&Up", self.go_up, ["Alt+Up"], themed_icon("go-up"), "Go to the parent folder (Alt+Up)")
        A("home", "&Home", self.go_home, ["Alt+Home"], themed_icon("go-home", "user-home"),
          "Go to your home folder (Alt+Home)")
        A("reload", "&Reload", self._reload, ["F5", "Ctrl+R"], themed_icon("view-refresh"),
          "Reload the current folder (F5)")
        A("new_tab", "New &Tab", lambda: self.add_new_tab(), ["Ctrl+T"], themed_icon("tab-new"),
          "Open a new tab (Ctrl+T)")
        A("close_tab", "&Close Tab", lambda: self.close_tab(self.tab_widget.currentIndex()),
          ["Ctrl+W"], themed_icon("tab-close"), "Close the current tab (Ctrl+W)")
        A("new_folder", "New &Folder…", self.create_new_folder, ["Alt+Shift+N"],
          themed_icon("folder-new", "folder-create"), "New Folder (Alt+Shift+N)")
        A("new_file", "New F&ile…", self.create_new_file, ["Ctrl+Shift+N"],
          themed_icon("document-new", "text-x-generic"), "New File (Ctrl+Shift+N)")
        A("show_hidden", "Show &Hidden Files", self.set_show_hidden, ["Ctrl+H", "Alt+."],
          tip="Show or hide hidden files (Ctrl+H)", checkable=True)
        A("undo", "&Undo", self.undo, [QKeySequence(QKeySequence.StandardKey.Undo)],
          themed_icon("edit-undo"), "Undo the last action (Ctrl+Z)")
        A("copy", "&Copy", lambda: self.copy_selection(False), [QKeySequence(QKeySequence.StandardKey.Copy)],
          themed_icon("edit-copy"), "Copy selected items (Ctrl+C)")
        A("cut", "Cu&t", lambda: self.copy_selection(True), [QKeySequence(QKeySequence.StandardKey.Cut)],
          themed_icon("edit-cut"), "Cut selected items (Ctrl+X)")
        A("paste", "&Paste", self.paste_into_current, [QKeySequence(QKeySequence.StandardKey.Paste)],
          themed_icon("edit-paste"), "Paste items into this folder (Ctrl+V)")
        A("copy_location", "Copy &Location", self.copy_location, ["Ctrl+Alt+C"],
          themed_icon("edit-copy-path", "edit-copy"), "Copy the full path of selected items (Ctrl+Alt+C)")
        A("select_all", "Select &All", self._select_all, [QKeySequence(QKeySequence.StandardKey.SelectAll)],
          themed_icon("edit-select-all"), "Select all items (Ctrl+A)")
        A("invert_selection", "&Invert Selection", self._invert_selection, ["Ctrl+Shift+A"],
          themed_icon("edit-select-invert"), "Invert the current selection (Ctrl+Shift+A)")
        A("filter", "&Filter…", self._show_filter, ["Ctrl+I", "Ctrl+F"],
          themed_icon("view-filter", "edit-find"), "Filter items in this folder (Ctrl+I)")
        A("edit_location", "Edit &Location", self.toggle_path_edit, ["Ctrl+L", "F6"],
          tip="Type or paste a folder path (Ctrl+L)")
        A("properties", "&Properties", self.show_current_properties, ["Alt+Return"],
          themed_icon("document-properties"), "Show properties of the selected item (Alt+Enter)")
        A("open_with", "Open &With…", self.show_current_open_with, ["Ctrl+Return"],
          tip="Choose an application to open the selected file (Ctrl+Enter)")
        A("terminal", "Open &Terminal Here", self.open_terminal_here, ["Shift+F4"],
          themed_icon("utilities-terminal"), "Open a terminal in this folder (Shift+F4)")
        A("prev_tab", "Previous Tab", self.switch_to_left_tab, ["Ctrl+PgUp"])
        A("next_tab", "Next Tab", self.switch_to_right_tab, ["Ctrl+PgDown"])
        A("move_tab_left", "Move Tab Left", self.move_tab_left, ["Ctrl+Shift+PgUp"])
        A("move_tab_right", "Move Tab Right", self.move_tab_right, ["Ctrl+Shift+PgDown"])
        A("recent_tab", "Recent Tab", self.switch_to_recent_tab, ["Ctrl+Tab"])
        for num in range(1, 10):
            A(f"tab_{num}", f"Switch to Tab {num}",
              lambda n=num: self.switch_to_tab_number(n), [f"Alt+{num}"])
        A("about", f"&About {APP_NAME}", self.show_about, icon=themed_icon("help-about"))
        A("quit", "&Quit", self.close, ["Ctrl+Q"], themed_icon("application-exit"),
          f"Quit {APP_NAME} (Ctrl+Q)")
        hidden = self.actions_by_name["show_hidden"]
        hidden.blockSignals(True)  # the tabs don't exist yet
        hidden.setChecked(bool(self.settings.get("show_hidden", True)))
        hidden.blockSignals(False)
        self.actions_by_name["undo"].setEnabled(False)

    # ------------------------------------------------------------------ UI
    def setup_ui(self):
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(themed_icon("system-file-manager", "folder"))
        self.setMinimumSize(640, 400)

        central_widget = QWidget()
        self.setCentralWidget(central_widget)
        layout = QVBoxLayout(central_widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self.create_toolbar()

        self.tab_widget = QTabWidget()
        self.tab_widget.setDocumentMode(True)
        self.tab_widget.setTabsClosable(True)
        self.tab_widget.setMovable(True)
        self.tab_widget.tabCloseRequested.connect(self.close_tab)
        self.tab_widget.currentChanged.connect(self.on_tab_changed)
        self.tab_widget.tabBarDoubleClicked.connect(self._on_tab_bar_double_clicked)
        bar = self.tab_widget.tabBar()
        if isinstance(bar, QTabBar):
            bar.tabMoved.connect(self.on_tab_moved)
            bar.installEventFilter(self)
            bar.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            bar.customContextMenuRequested.connect(self._show_tab_menu)
        layout.addWidget(self.tab_widget)

        self.transfer_panel = TransferPanel()
        self.transfer_panel.setVisible(False)
        layout.addWidget(self.transfer_panel)
        self.transfer_manager.task_added.connect(self._on_task_added)

        status = self.statusBar()
        assert status is not None
        status.setSizeGripEnabled(False)
        # QStatusBar's internal layout adds 2px on the left; align both sides
        # to SPACING_MD so the text lines up with the filter bar above it.
        status.setContentsMargins(SPACING_MD - 2, 0, SPACING_MD, 0)
        status.setStyleSheet(
            "QStatusBar { border-top: 1px solid palette(mid); }"
            "QStatusBar::item { border: none; }"
        )
        self._status_label = QLabel()
        self._status_label.setTextFormat(Qt.TextFormat.PlainText)
        status.addWidget(self._status_label, 1)
        # Compact flat button so QStatusBar doesn't inflate its height to fit a
        # tall default QToolButton (even while hidden) or jump when Undo shows.
        self._undo_button = QPushButton("Undo")
        self._undo_button.setFlat(True)
        self._undo_button.setToolTip("Undo (Ctrl+Z)")
        self._undo_button.setStyleSheet(
            "QPushButton { border: 1px solid transparent; border-radius: 3px;"
            " padding: 0px 6px; margin: 0px; }"
            "QPushButton:hover { border: 1px solid palette(mid);"
            " background-color: palette(button); }"
        )
        self._undo_button.clicked.connect(self.undo)
        self._undo_button.hide()
        status.addPermanentWidget(self._undo_button)
        self._free_space_label = QLabel()
        status.addPermanentWidget(self._free_space_label)
        self._message_timer = QTimer(self)
        self._message_timer.setSingleShot(True)
        self._message_timer.timeout.connect(self._undo_button.hide)

    def create_toolbar(self):
        toolbar = QToolBar("Main Toolbar")
        toolbar.setObjectName("main-toolbar")
        toolbar.setMovable(False)
        toolbar.setFloatable(False)
        toolbar.setContextMenuPolicy(Qt.ContextMenuPolicy.PreventContextMenu)
        self.addToolBar(toolbar)
        acts = self.actions_by_name

        toolbar.addAction(acts["back"])
        toolbar.addAction(acts["forward"])
        toolbar.addAction(acts["up"])
        # Right-click Back/Forward buttons for a history menu (like Dolphin).
        for action_name, is_back in (("back", True), ("forward", False)):
            btn = toolbar.widgetForAction(acts[action_name])
            if btn is not None:
                btn.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
                btn.customContextMenuRequested.connect(
                    lambda pos, b=btn, back=is_back: self._show_history_menu(b, pos, back))
        toolbar.addSeparator()

        self.places_button = PlacesButton()
        self.places_button.setAccessibleName("Places")
        self.places_button.place_selected.connect(self.navigate_to_place)
        self.places_button.place_open_in_new_tab.connect(
            lambda p: self.add_new_tab(p, activate=False))
        toolbar.addWidget(self.places_button)

        nav_container = QWidget()
        nav_layout = QHBoxLayout(nav_container)
        nav_layout.setContentsMargins(5, 0, 5, 0)
        nav_layout.setSpacing(0)
        self.toolbar_path_navigator = PathNavigator()
        self.toolbar_path_navigator.path_changed.connect(self.navigate_current_tab_to_path)
        self.toolbar_path_navigator.edit_mode_exited.connect(self._focus_current_file_list)
        self.toolbar_path_navigator.open_in_new_tab_requested.connect(
            lambda p: self.add_new_tab(p, activate=False))
        nav_layout.addWidget(self.toolbar_path_navigator)
        toolbar.addWidget(nav_container)

        toolbar.addAction(acts["new_folder"])
        toolbar.addAction(acts["new_file"])

        menu = QMenu(self)
        for name in ("new_tab", "new_folder", "new_file"):
            menu.addAction(acts[name])
        menu.addSeparator()
        menu.addAction(acts["undo"])
        menu.addAction(acts["paste"])
        menu.addAction(acts["select_all"])
        menu.addAction(acts["invert_selection"])
        menu.addSeparator()
        menu.addAction(acts["show_hidden"])
        menu.addAction(acts["filter"])
        menu.addAction(acts["reload"])
        menu.addSeparator()
        menu.addAction(acts["terminal"])
        menu.addAction(acts["home"])
        menu.addSeparator()
        menu.addAction(acts["about"])
        menu.addAction(acts["quit"])
        self.main_menu = menu
        menu_button = QToolButton()
        menu_button.setIcon(themed_icon("open-menu-symbolic", "application-menu", "open-menu"))
        menu_button.setText("Menu")
        menu_button.setToolTip("Main Menu")
        menu_button.setAccessibleName("Main menu")
        menu_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        menu_button.setMenu(menu)
        toolbar.addWidget(menu_button)

    def eventFilter(self, a0, a1):  # type: ignore[override]
        # Middle-click on a tab closes it, as in browsers and Dolphin.
        bar = self.tab_widget.tabBar() if hasattr(self, 'tab_widget') else None
        if (bar is not None and a0 is bar and a1 is not None
                and a1.type() == QEvent.Type.MouseButtonRelease
                and a1.button() == Qt.MouseButton.MiddleButton):
            index = bar.tabAt(a1.position().toPoint())
            if index >= 0:
                self.close_tab(index)
                return True
        return super().eventFilter(a0, a1)

    def _on_tab_bar_double_clicked(self, index: int):
        if index < 0:
            self.add_new_tab()

    def _show_history_menu(self, button: QWidget, pos, back: bool):
        """Show a dropdown of back/forward history entries on right-click."""
        tab = self.get_current_tab()
        if tab is None:
            return
        entries = tab.back_history() if back else tab.forward_history()
        if not entries:
            return
        menu = QMenu(self)
        folder_icon = themed_icon("folder")
        for steps, path in enumerate(entries[:15], 1):
            label = _escape_mnemonic(display_name(path))
            action = _add_menu_action(
                menu, label,
                lambda s=steps, b=back: tab.go_back_steps(s) if b else tab.go_forward_steps(s),
                icon=folder_icon,
            )
            action.setToolTip(path)
        menu.exec(button.mapToGlobal(pos))
        menu.deleteLater()

    def _show_tab_menu(self, pos):
        bar = self.tab_widget.tabBar()
        if bar is None:
            return
        index = bar.tabAt(pos)
        count = self.tab_widget.count()
        menu = QMenu(self)
        menu.addAction(self.actions_by_name["new_tab"])
        if index >= 0:
            tab = self.tab_widget.widget(index)
            if isinstance(tab, FileTab):
                _add_menu_action(menu, "&Duplicate Tab", lambda: self.add_new_tab(tab.current_path),
                                 icon=themed_icon("tab-duplicate", "tab-new"))
            menu.addSeparator()
            _add_menu_action(menu, "&Close Tab", lambda: self.close_tab(index),
                             icon=themed_icon("tab-close"), enabled=count > 1)
            _add_menu_action(menu, "Close &Other Tabs", lambda: self.close_other_tabs(index),
                             enabled=count > 1)
            _add_menu_action(menu, "Close Tabs to the &Left", lambda: self.close_tabs_to_left(index),
                             enabled=index > 0)
            _add_menu_action(menu, "Close Tabs to the &Right", lambda: self.close_tabs_to_right(index),
                             enabled=index < count - 1)
        menu.exec(bar.mapToGlobal(pos))
        menu.deleteLater()

    # ---------------------------------------------------------------- tabs
    def open_location(self, path: Optional[str], new_tab: bool = True):
        """Open a folder, or a file's folder with the file selected."""
        select = None
        if path and not os.path.isdir(path) and os.path.lexists(path):
            select = os.path.basename(path.rstrip(os.sep))
            path = os.path.dirname(os.path.abspath(path))
        if new_tab or self.get_current_tab() is None:
            tab = self.add_new_tab(path)
        else:
            tab = self.get_current_tab()
            if tab and path:
                tab.navigate_to(path)
        if tab and select:
            tab.file_list.select_item_by_name(select)
        if path and tab and tab.current_path != FileTab._normalize(path):
            self.show_status_message(f"“{path}” could not be opened.")
        return tab

    def add_new_tab(self, path=None, activate: bool = True):
        """Add a tab showing ``path`` (default: the current tab's folder)."""
        if path is None:
            current_tab = self.get_current_tab()
            if current_tab:
                path = current_tab.current_path
        tab = FileTab(path)
        tab.path_changed.connect(lambda p, t=tab: self._on_tab_path_changed(t, p))
        tab.history_changed.connect(
            lambda t=tab: self._update_navigation_actions() if t is self.get_current_tab() else None)
        tab.status_changed.connect(
            lambda t=tab: self._update_status() if t is self.get_current_tab() else None)
        tab.open_in_new_tab_requested.connect(lambda p: self.add_new_tab(p, activate=False))
        tab.message.connect(self.show_status_message)
        tab.trashed.connect(self._record_trash)
        tab.renamed.connect(self._record_rename)

        index = self.tab_widget.addTab(tab, _escape_mnemonic(display_name(tab.current_path)))
        self.tab_widget.setTabToolTip(index, tab.current_path)
        if activate:
            self.tab_widget.setCurrentIndex(index)
        self.update_tab_visibility()
        if activate:
            self.toolbar_path_navigator.set_path(tab.current_path)
        return tab

    def close_tab(self, index):
        """Close a tab (the last tab stays open)."""
        if self.tab_widget.count() <= 1 or not 0 <= index < self.tab_widget.count():
            return
        self.update_recent_tab_order_on_close(index)
        widget = self.tab_widget.widget(index)
        self.tab_widget.removeTab(index)
        if isinstance(widget, FileTab):
            # removeTab() only hides the page; without this every closed
            # tab kept its watcher and timers alive.
            widget.shutdown()
            widget.deleteLater()
        self.update_tab_visibility()

    def close_other_tabs(self, keep_index: int):
        keep = self.tab_widget.widget(keep_index)
        for i in reversed(range(self.tab_widget.count())):
            if self.tab_widget.widget(i) is not keep:
                self.close_tab(i)

    def close_tabs_to_left(self, index: int):
        """Close every tab to the left of ``index``."""
        for i in reversed(range(min(index, self.tab_widget.count()))):
            self.close_tab(i)

    def close_tabs_to_right(self, index: int):
        """Close every tab to the right of ``index``."""
        for i in reversed(range(max(0, index + 1), self.tab_widget.count())):
            self.close_tab(i)

    def update_tab_visibility(self):
        bar = self.tab_widget.tabBar()
        if isinstance(bar, QTabBar):
            bar.setVisible(self.tab_widget.count() > 1)

    def _on_tab_path_changed(self, tab, path):
        self.update_tab_title_for_tab(tab, path)
        if tab is self.get_current_tab():
            self.toolbar_path_navigator.set_path(path)
            self._update_window_title()
            self._update_navigation_actions()
            self._update_status()

    def update_tab_title_for_tab(self, tab, path):
        tab_index = self.tab_widget.indexOf(tab)
        if tab_index >= 0:
            self.tab_widget.setTabText(tab_index, _escape_mnemonic(display_name(path)))
            self.tab_widget.setTabToolTip(tab_index, path)

    def update_toolbar_path_if_current(self, tab, path):
        if self.get_current_tab() is tab:
            self.toolbar_path_navigator.set_path(path)

    def on_tab_changed(self, index):
        if index < 0:
            return
        self.update_recent_tab_order(index)
        tab = self.tab_widget.widget(index)
        if isinstance(tab, FileTab):
            self.toolbar_path_navigator.set_path(tab.current_path)
            wanted = self.actions_by_name["show_hidden"].isChecked()
            if tab.file_list.show_hidden != wanted:
                tab.file_list.set_show_hidden(wanted, persist=False)
            tab.file_list.setFocus()
        self._update_window_title()
        self._update_navigation_actions()
        self._update_status()

    def _update_window_title(self):
        tab = self.get_current_tab()
        self.setWindowTitle(f"{display_name(tab.current_path)} — {APP_NAME}" if tab else APP_NAME)

    def _update_navigation_actions(self):
        tab = self.get_current_tab()
        self.actions_by_name["back"].setEnabled(bool(tab and tab.can_go_back()))
        self.actions_by_name["forward"].setEnabled(bool(tab and tab.can_go_forward()))
        self.actions_by_name["up"].setEnabled(bool(tab and tab.can_go_up()))

    def _update_status(self):
        tab = self.get_current_tab()
        if tab is None:
            return
        self._status_label.setText(tab.status_text())
        self._free_space_label.setText(tab.free_space_text())

    def show_status_message(self, text: str, timeout_ms: int = 6000, undo: bool = False):
        status = self.statusBar()
        if status is None:
            return
        status.showMessage(text, timeout_ms)
        self._undo_button.setVisible(undo)
        if undo:
            self._message_timer.start(timeout_ms)

    def navigate_current_tab_to_path(self, path):
        current_tab = self.get_current_tab()
        if not current_tab:
            return
        hints = self.toolbar_path_navigator.take_selection_hints()
        if os.path.lexists(path) and not os.path.isdir(path):
            # A typed file name: show its folder with the file selected.
            hints = [os.path.basename(path)]
            path = os.path.dirname(path)
        if not current_tab.navigate_to(path, select_entries=hints or None, ensure_visible=True):
            self.show_status_message(f"“{path}” is not a folder that can be opened.")
            self.toolbar_path_navigator.set_path(current_tab.current_path)

    def _focus_current_file_list(self):
        tab = self.get_current_tab()
        if tab:
            tab.file_list.setFocus()

    def get_current_tab(self) -> Optional[FileTab]:
        widget = self.tab_widget.currentWidget() if hasattr(self, 'tab_widget') else None
        return widget if isinstance(widget, FileTab) else None

    def tabs(self) -> List[FileTab]:
        return [w for w in (self.tab_widget.widget(i) for i in range(self.tab_widget.count()))
                if isinstance(w, FileTab)]

    def navigate_to_place(self, path):
        tab = self.get_current_tab()
        if tab and not tab.navigate_to(path):
            self.show_status_message(f"“{path}” is not available.")

    # ------------------------------------------------- simple tab commands
    def _with_tab(self, method: str, *args):
        tab = self.get_current_tab()
        if tab is not None:
            return getattr(tab, method)(*args)
        return None

    def go_back(self):
        self._with_tab("go_back")

    def go_forward(self):
        self._with_tab("go_forward")

    def go_up(self):
        self._with_tab("go_up")

    def go_home(self):
        self._with_tab("go_home")

    def _reload(self):
        self._with_tab("refresh")

    def _select_all(self):
        tab = self.get_current_tab()
        if tab:
            tab.file_list.selectAll()
            tab.file_list.setFocus()

    def _invert_selection(self):
        tab = self.get_current_tab()
        if tab:
            tab.file_list.invert_selection()
            tab.file_list.setFocus()

    def _show_filter(self):
        self._with_tab("show_filter_bar")

    def open_terminal_here(self):
        self._with_tab("open_terminal_here")

    def copy_location(self):
        tab = self.get_current_tab()
        if tab:
            tab._copy_location(tab.file_list.get_selected_items() or [tab.current_path])

    def toggle_path_edit(self):
        self.toolbar_path_navigator.toggle_edit_mode()

    def create_new_folder(self):
        self._with_tab("create_new_folder")

    def create_new_file(self):
        self._with_tab("create_new_file")

    def set_show_hidden(self, show: bool):
        show = bool(show)
        action = self.actions_by_name["show_hidden"]
        if action.isChecked() != show:
            action.setChecked(show)  # re-enters through toggled
            return
        self.settings.set("show_hidden", show)
        for tab in self.tabs():
            tab.file_list.set_show_hidden(show, persist=False)
        self._update_status()

    def show_current_open_with(self):
        tab = self.get_current_tab()
        if tab:
            path = tab.file_list.current_item_path()
            if path and os.path.isfile(path):
                self.show_open_with_dialog(path)

    def show_current_properties(self):
        tab = self.get_current_tab()
        if tab:
            selected_items = tab.file_list.get_selected_items()
            self.show_properties(selected_items[0] if selected_items else tab.current_path)

    def show_properties(self, path):
        from ui.properties_dialog import PropertiesDialog
        dialog = PropertiesDialog(path, self)
        dialog.exec()
        dialog.deleteLater()
        self._reload()

    def show_open_with_dialog(self, path):
        from ui.application_selection_dialog import ApplicationSelectionDialog
        dialog = ApplicationSelectionDialog(path, self)
        dialog.application_selected.connect(lambda app: self.open_with_application(path, app))
        dialog.exec()
        dialog.deleteLater()

    def open_with_application(self, path, application):
        success, error = get_application_manager().open_with_application(path, application)
        if not success:
            QMessageBox.warning(self, "Could Not Open File",
                                f"“{os.path.basename(path)}” could not be opened with "
                                f"{application.name}.\n\n{error}")

    def show_about(self):
        app = QApplication.instance()
        version = app.applicationVersion() if app else ""
        QMessageBox.about(self, f"About {APP_NAME}",
                          f"<h3>{APP_NAME} {version}</h3>"
                          "<p>A keyboard-friendly file manager for Linux desktops.</p>")

    # ------------------------------------------------------- tab switching
    def switch_to_left_tab(self):
        count = self.tab_widget.count()
        if count > 1:
            self.tab_widget.setCurrentIndex((self.tab_widget.currentIndex() - 1) % count)

    def switch_to_right_tab(self):
        count = self.tab_widget.count()
        if count > 1:
            self.tab_widget.setCurrentIndex((self.tab_widget.currentIndex() + 1) % count)

    def switch_to_tab_number(self, number: int):
        """Switch to 1-based tab ``number`` (Alt+9 jumps to the last tab)."""
        count = self.tab_widget.count()
        if count <= 1 or number < 1:
            return
        if number == 9:
            self.tab_widget.setCurrentIndex(count - 1)
        elif number <= count:
            self.tab_widget.setCurrentIndex(number - 1)

    def move_tab_left(self):
        """Move the current tab one position to the left (Ctrl+Shift+PageUp)."""
        bar = self.tab_widget.tabBar()
        idx = self.tab_widget.currentIndex()
        if isinstance(bar, QTabBar) and idx > 0:
            bar.moveTab(idx, idx - 1)

    def move_tab_right(self):
        """Move the current tab one position to the right (Ctrl+Shift+PageDown)."""
        bar = self.tab_widget.tabBar()
        idx = self.tab_widget.currentIndex()
        if isinstance(bar, QTabBar) and 0 <= idx < self.tab_widget.count() - 1:
            bar.moveTab(idx, idx + 1)

    def switch_to_recent_tab(self):
        if len(self.recent_tab_order) < 2:
            return
        current_index = self.tab_widget.currentIndex()
        for tab_index in self.recent_tab_order:
            if tab_index != current_index and tab_index < self.tab_widget.count():
                self.tab_widget.setCurrentIndex(tab_index)
                return

    def update_recent_tab_order(self, index):
        if index in self.recent_tab_order:
            self.recent_tab_order.remove(index)
        self.recent_tab_order.insert(0, index)
        self.recent_tab_order = self.recent_tab_order[:10]

    def update_recent_tab_order_on_close(self, closed_index):
        if closed_index in self.recent_tab_order:
            self.recent_tab_order.remove(closed_index)
        self.recent_tab_order = [i - 1 if i > closed_index else i for i in self.recent_tab_order]

    def on_tab_moved(self, from_index: int, to_index: int):
        """Keep Ctrl+Tab history valid after a tab is dragged."""
        if from_index == to_index:
            return
        updated = []
        for idx in self.recent_tab_order:
            if idx == from_index:
                updated.append(to_index)
            elif from_index < to_index and from_index < idx <= to_index:
                updated.append(idx - 1)
            elif from_index > to_index and to_index <= idx < from_index:
                updated.append(idx + 1)
            else:
                updated.append(idx)
        self.recent_tab_order = list(dict.fromkeys(updated))

    # ------------------------------------------------------------------ undo
    def _push_undo(self, kind: str, data, label: str):
        self._undo_stack.append((kind, data))
        del self._undo_stack[:-50]
        action = self.actions_by_name["undo"]
        action.setEnabled(True)
        action.setText(f"&Undo {label}")

    def _record_trash(self, items: List[Tuple[str, Optional[str]]]):
        undoable = [(orig, loc) for orig, loc in items if loc]
        if len(items) == 1:
            text = f"Moved “{os.path.basename(items[0][0])}” to the Trash."
        else:
            text = f"Moved {len(items)} items to the Trash."
        if undoable:
            self._push_undo("trash", undoable, "Move to Trash")
        self.show_status_message(text, undo=bool(undoable))

    def _record_rename(self, old_path: str, new_path: str):
        self._push_undo("rename", (old_path, new_path), "Rename")
        self.show_status_message(
            f"Renamed “{os.path.basename(old_path)}” to “{os.path.basename(new_path)}”.",
            undo=True,
        )

    def undo(self):
        """Undo the last move to trash or rename."""
        if not self._undo_stack:
            return
        kind, data = self._undo_stack.pop()
        failures: List[str] = []
        restored: List[str] = []
        if kind == "trash":
            for original, location in data:
                ok, message = FileOperations.restore_from_trash(original, location)
                if ok:
                    restored.append(original)
                else:
                    failures.append(f"• {os.path.basename(original)}: {message}")
        elif kind == "rename":
            old_path, new_path = data
            ok, message = FileOperations.rename_item(new_path, os.path.basename(old_path))
            if ok:
                restored.append(old_path)
            else:
                failures.append(f"• {os.path.basename(new_path)}: {message}")

        action = self.actions_by_name["undo"]
        action.setEnabled(bool(self._undo_stack))
        if self._undo_stack:
            previous = self._undo_stack[-1][0]
            action.setText("&Undo Move to Trash" if previous == "trash" else "&Undo Rename")
        else:
            action.setText("&Undo")
        self._undo_button.hide()
        tab = self.get_current_tab()
        if tab:
            tab.refresh()
            tab.file_list.select_paths(restored)
        if failures:
            QMessageBox.warning(self, "Could Not Undo",
                                "Some items could not be restored:\n\n" + "\n".join(failures))
        elif restored:
            self.show_status_message(f"Restored “{os.path.basename(restored[0])}”."
                                     if len(restored) == 1 else f"Restored {len(restored)} items.")

    # ------------------------------------------------------ clipboard/transfer
    def copy_selection(self, cut: bool = False, paths: Optional[List[str]] = None):
        tab = self.get_current_tab()
        selected = paths or (tab.file_list.get_selected_items() if tab else [])
        if selected:
            ClipboardManager.set_files(selected, operation='cut' if cut else 'copy')
            verb = "Cut" if cut else "Copied"
            if len(selected) == 1:
                self.show_status_message(f"{verb} “{os.path.basename(selected[0])}”.")
            else:
                self.show_status_message(f"{verb} {len(selected)} items.")

    def paste_into_current(self, destination: Optional[str] = None):
        tab = self.get_current_tab()
        if not tab:
            return
        clip = ClipboardManager.get_files()
        if not clip or not clip.paths:
            self.show_status_message("There is nothing to paste.")
            return
        move = clip.operation == 'cut'
        self._start_transfer(clip.paths, destination or tab.current_path, move=move,
                             clear_clipboard=move)

    def handle_drop_operation(self, paths: List[str], destination_dir: str, move: bool):
        normalized: List[str] = []
        for p in paths:
            if p:
                abs_path = os.path.abspath(p)
                if abs_path not in normalized and os.path.lexists(abs_path):
                    normalized.append(abs_path)
        if normalized:
            self._start_transfer(normalized, os.path.abspath(destination_dir), move=move)

    def _start_transfer(self, paths: List[str], destination: str, move: bool,
                        clear_clipboard: bool = False):
        error_msg = self.transfer_manager.validate_transfer(paths, destination)
        if error_msg:
            QMessageBox.warning(self, "Cannot Complete Operation", error_msg)
            return None
        task = self.transfer_manager.start_transfer(paths, destination, move=move,
                                                    conflict_callback=self._conflict_handler,
                                                    autostart=False)
        task.file_progress.connect(self._schedule_refresh)
        task.finished.connect(lambda ok, _msg, t=task: self._on_transfer_finished(
            t, destination, ok, move, paths if clear_clipboard else None))
        task.start()
        return task

    def handle_drop_download(self, urls: List[str], destination_dir: str):
        if not urls:
            return
        destination = os.path.abspath(destination_dir)
        task = self.transfer_manager.start_download(urls, destination,
                                                    conflict_callback=self._conflict_handler,
                                                    autostart=False)
        task.file_progress.connect(self._schedule_refresh)
        task.finished.connect(lambda ok, _msg, t=task: self._on_transfer_finished(
            t, destination, ok, False, None))
        task.start()

    def _on_transfer_finished(self, task, destination: str, success: bool, move: bool,
                              cut_sources: Optional[List[str]]):
        if success and cut_sources:
            # Moved files are gone from their old place: don't paste them again.
            ClipboardManager.clear_if_cut_of(cut_sources)
        current = self.get_current_tab()
        for tab in self.tabs():
            if tab.current_path == os.path.abspath(destination):
                tab.refresh()
                if tab is current:
                    tab.file_list.select_paths(getattr(task, 'created_paths', []) or [])
            elif move:
                tab.refresh()  # the sources disappeared from somewhere

    def _conflict_handler(self, existing, source):
        """Called from a worker thread: get a ConflictDecision from the GUI thread."""
        result_holder = {}
        done = threading.Event()

        def complete(decision: ConflictDecision):
            result_holder['d'] = decision
            done.set()

        self._conflict_bridge.request.emit(existing, source, complete)
        done.wait()
        return result_holder.get('d', ConflictDecision('skip'))

    def _show_conflict_dialog(self, existing, source, complete_cb):
        from ui.conflict_dialog import ConflictDialog
        decision = ConflictDecision('cancel')
        dlg = ConflictDialog(existing.name, self, source_path=source, existing_path=existing)
        try:
            dlg.exec()
            if dlg.decision == 'overwrite':
                decision = ConflictDecision('overwrite', apply_all=dlg.apply_all)
            elif dlg.decision == 'rename':
                new_path = existing.parent / dlg.new_name if dlg.new_name else suggest_rename(existing)
                decision = ConflictDecision('rename', apply_all=dlg.apply_all, new_path=new_path)
            elif dlg.decision == 'skip':
                decision = ConflictDecision('skip', apply_all=dlg.apply_all)
            elif dlg.decision != 'cancel':
                decision = ConflictDecision('skip')
        finally:
            # Always release the waiting worker, even if the dialog failed.
            complete_cb(decision)
            dlg.deleteLater()

    def _on_task_added(self, task):
        self.transfer_panel.add_task(task)

    def _schedule_refresh(self, _path: str = ""):
        if not self._refresh_timer.isActive():
            self._refresh_timer.start()

    def _refresh_visible_tab(self):
        tab = self.get_current_tab()
        if tab:
            tab.refresh()

    # ------------------------------------------------------------- settings
    def restore_settings(self):
        geometry = self.settings.get("window_geometry")
        if geometry:
            self.restoreGeometry(geometry)
        else:
            self.resize(1000, 650)

    def save_settings(self):
        self.settings.set("window_geometry", self.saveGeometry())

    def closeEvent(self, a0):  # type: ignore[override]
        """Warn before quitting with transfers still running."""
        if self.transfer_manager.active_tasks():
            box = QMessageBox(self)
            box.setIcon(QMessageBox.Icon.Warning)
            box.setWindowTitle("Transfers in Progress")
            box.setText("Files are still being copied or moved.")
            box.setInformativeText("Quitting now cancels them. Partly copied files are removed.")
            quit_button = box.addButton("Cancel Transfers and &Quit", QMessageBox.ButtonRole.DestructiveRole)
            box.addButton("&Keep Running", QMessageBox.ButtonRole.RejectRole)
            box.exec()
            if box.clickedButton() is not quit_button:
                if a0 is not None:
                    a0.ignore()
                return
            self.transfer_manager.cancel_all()
        self.save_settings()
        for tab in self.tabs():
            tab.shutdown()
        super().closeEvent(a0)
