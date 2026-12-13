"""
Main window for the LitterBox file manager
"""
from PyQt6.QtWidgets import (QMainWindow, QWidget, QVBoxLayout, QHBoxLayout,
                             QToolBar, QPushButton, QTabWidget, QLineEdit,
                             QMessageBox, QInputDialog, QSplitter, QFrame,
                             QMenu, QDialog, QTabBar, QAbstractItemView)
from PyQt6.QtCore import Qt, pyqtSignal, QTimer, QFileSystemWatcher, QObject, QEventLoop
from PyQt6.QtGui import QKeySequence, QShortcut, QAction, QIcon, QKeyEvent, QPalette, QColor
from pathlib import Path
import os
import threading

from ui.path_navigator import PathNavigator
from ui.places_button import PlacesButton
from ui.file_list_view import FileListView
from core.file_operations import FileOperations
from utils.settings import Settings
from core.clipboard_manager import ClipboardManager
from core.file_transfer import FileTransferManager, ConflictDecision, suggest_rename
from ui.rename_dialog import get_rename
from ui.style import (
    SPACING_XS, SPACING_SM, SPACING_MD,
)
from typing import Optional, Any, List, Dict

class FilterBar(QFrame):
    """Filter bar that appears at the bottom when typing"""

    filter_changed = pyqtSignal(str)
    filter_cleared = pyqtSignal()
    navigate_list = pyqtSignal(str)  # 'up', 'down', 'left', 'right'
    item_activated = pyqtSignal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setup_ui()
        self.setVisible(False)

    def setup_ui(self):
        """Setup the filter bar UI"""
        # Use the platform-styled panel frame; no hardcoded colors so the bar
        # follows the active palette (works in both light and dark themes).
        self.setFrameStyle(QFrame.Shape.StyledPanel)
        self.setAutoFillBackground(True)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(SPACING_MD, SPACING_SM, SPACING_MD, SPACING_SM)
        layout.setSpacing(SPACING_SM)

        self.filter_edit = QLineEdit()
        self.filter_edit.setPlaceholderText("Filter files (Esc to clear)")
        self.filter_edit.setClearButtonEnabled(True)
        self.filter_edit.setAccessibleName("Filter files")
        self.filter_edit.setToolTip("Type to filter the file list. Press Esc to clear.")
        self.filter_edit.textChanged.connect(self.filter_changed)
        layout.addWidget(self.filter_edit)

        # Set focus policy
        self.filter_edit.setFocus()

    def show_filter(self, initial_text=""):
        """Show the filter bar with optional initial text"""
        self.filter_edit.setText(initial_text)
        self.setVisible(True)
        self.filter_edit.setFocus()

    def hide_filter(self):
        """Hide the filter bar and clear text"""
        self.filter_edit.clear()
        self.setVisible(False)
        self.filter_cleared.emit()

    def keyPressEvent(self, a0: QKeyEvent | None):
        """Handle key events in filter bar"""
        if a0 is None:
            super().keyPressEvent(a0)
            return
        if a0.key() == Qt.Key.Key_Escape:
            self.hide_filter()
        elif a0.key() == Qt.Key.Key_Up:
            self.navigate_list.emit('up')
        elif a0.key() == Qt.Key.Key_Down:
            self.navigate_list.emit('down')
        elif a0.key() == Qt.Key.Key_Left:
            self.navigate_list.emit('left')
        elif a0.key() == Qt.Key.Key_Right:
            self.navigate_list.emit('right')
        elif a0.key() == Qt.Key.Key_Return or a0.key() == Qt.Key.Key_Enter:
            self.item_activated.emit()
        else:
            super().keyPressEvent(a0)

class FileTab(QWidget):
    """Individual LitterBox tab"""

    path_changed = pyqtSignal(str)  # Emitted when current path changes

    def __init__(self, initial_path=None, parent=None):
        super().__init__(parent)
        self.current_path = initial_path or str(Path.home())
        # Unique watch id (use object id to avoid collisions) for FileWatcherManager
        self._watch_id = f"tab-{id(self)}"
        # Qt native watcher (more reliable on some systems than watchdog alone)
        self._dir_watcher = QFileSystemWatcher(self)
        self._dir_watcher.directoryChanged.connect(self._on_directory_changed)
        # Debounce timer for refresh
        self._watch_refresh_timer = QTimer(self)
        self._watch_refresh_timer.setSingleShot(True)
        self._watch_refresh_timer.setInterval(250)
        self._watch_refresh_timer.timeout.connect(self._on_debounced_refresh)
        # Periodic polling fallback (in case native events miss something)
        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(2000)  # 2s lightweight polling
        self._poll_timer.timeout.connect(self._poll_refresh_if_needed)
        self._poll_timer.start()
        self._last_snapshot = set()
        # Cache for default application names (cleared on directory change)
        self._default_app_cache: Dict[str, Optional[str]] = {}

        self.setup_ui()
        self.setup_connections()

        # Navigate to initial path
        self.navigate_to(self.current_path)

    def setup_ui(self):
        """Setup the tab UI"""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # File list view (path navigator moved to main toolbar)
        self.file_list = FileListView()
        layout.addWidget(self.file_list)

        # Filter bar (hidden by default)
        self.filter_bar = FilterBar()
        layout.addWidget(self.filter_bar)

    def setup_connections(self):
        """Setup signal connections"""
        self.file_list.item_double_clicked.connect(self.on_item_activated)
        self.file_list.context_menu_requested.connect(self.show_context_menu)

        # Filter connections
        self.filter_bar.filter_changed.connect(self.apply_filter)
        self.filter_bar.filter_cleared.connect(self.clear_filter)
        self.filter_bar.navigate_list.connect(self.handle_filter_navigation)
        self.filter_bar.item_activated.connect(self.activate_current_item)

        # Connect filter request from file list
        self.file_list.filter_requested.connect(self.on_filter_requested)

        # Connect parent navigation request
        self.file_list.parent_navigation_requested.connect(self.navigate_to_parent_and_select)
        # Esc key in file list: hide filter bar (if visible) and ensure toolbar path navigator exits edit mode
        self.file_list.escape_pressed.connect(self._on_file_list_escape)
        # Connect rename request from F2 key
        self.file_list.rename_requested.connect(self.rename_item)
        self.file_list.drop_operation_requested.connect(self._handle_drop_operation)
        self.file_list.drop_download_requested.connect(self._handle_drop_download)
        # Delete / Trash shortcuts from FileListView (keyboard shortcuts)
        self.file_list.trash_requested.connect(self._handle_trash_shortcut)
        self.file_list.delete_requested.connect(self.delete_item)

    def navigate_to(self, path, select_entries: Optional[List[str]] = None, ensure_visible: bool = True):
        """Navigate to the specified path and optionally select entries afterward."""
        path_obj = Path(path)
        if path_obj.exists() and path_obj.is_dir():
            self.current_path = str(path_obj.resolve())
            # Clear the default app cache when changing directories
            self._default_app_cache.clear()
            # Clear and hide filter before loading the new directory so the proxy
            # model has no active filter when refresh() selects the first item.
            if self.filter_bar.isVisible():
                self.filter_bar.hide_filter()
            if select_entries:
                self.file_list.prepare_selection(select_entries, ensure_visible=ensure_visible)
            else:
                # Reset pending state to avoid stale selections when navigating normally
                self.file_list.prepare_selection([], ensure_visible=True)
            self.file_list.set_path(self.current_path)
            # Update QFileSystemWatcher path list (single path per tab)
            try:
                existing_paths = self._dir_watcher.directories()
                if existing_paths:
                    self._dir_watcher.removePaths(existing_paths)
                self._dir_watcher.addPath(self.current_path)
            except Exception:
                pass
            # Emit signal for tab title update and toolbar path update
            self.path_changed.emit(self.current_path)
            # Ensure file list has focus for keyboard navigation
            self.file_list.setFocus()
            # Record snapshot after navigation
            self._update_snapshot()

    def _on_debounced_refresh(self):
        """Execute a refresh after debounce interval and update snapshot."""
        self.file_list.refresh()
        self._update_snapshot()

    def _on_directory_changed(self, changed_path):
        """Handle directory change events (debounced)."""
        # Restart debounce timer unconditionally for reliability
        self._watch_refresh_timer.start()
        # Snapshot will be updated inside the debounced refresh handler

    def _poll_refresh_if_needed(self):
        """Periodic fallback to detect missed changes by comparing snapshots."""
        if not self.current_path:
            return
        try:
            from core.file_operations import FileOperations
            entries = FileOperations.list_directory(self.current_path)
            names = {e['name'] for e in entries}
            if names != self._last_snapshot:
                # Something changed that we didn't catch; refresh immediately
                self.file_list.refresh()
                self._last_snapshot = names
        except Exception:
            pass

    def _update_snapshot(self):
        try:
            from core.file_operations import FileOperations
            if self.current_path:
                entries = FileOperations.list_directory(self.current_path)
                self._last_snapshot = {e['name'] for e in entries}
        except Exception:
            pass

    def on_item_activated(self, path, is_directory):
        """Handle item activation (double-click or enter)"""
        if is_directory:
            self.navigate_to(path)
        else:
            # Check if file is executable
            if FileOperations.is_executable(path):
                self.handle_executable_activation(path)
            else:
                # Open file with default application
                FileOperations.open_with_default(path)

    def get_default_app_name(self, path: str) -> Optional[str]:
        """Get the default application name for a file path.

        Uses caching to improve performance when showing context menus.
        Returns None if no default app is found or if this is a folder/executable.
        """
        # Don't show app name for folders or executables
        if os.path.isdir(path) or FileOperations.is_executable(path):
            return None

        # Check cache first
        if path in self._default_app_cache:
            return self._default_app_cache[path]

        # Compute and cache the result
        app_name = None
        try:
            from core.application_manager import ApplicationManager
            app_manager = ApplicationManager()
            default_app = app_manager.get_default_application(path)
            if default_app:
                app_name = default_app.name
        except Exception:
            # Silently fail - we'll just not show the app name
            pass

        self._default_app_cache[path] = app_name
        return app_name

    def handle_executable_activation(self, path):
        """Handle activation of executable files with smart detection"""
        filename = os.path.basename(path)
        executable_type = FileOperations.get_executable_type(path)

        if executable_type == 'gui':
            # GUI applications - run directly without asking
            success, error = FileOperations.run_executable(path)
            if not success:
                QMessageBox.warning(self, "Run Failed", f"Could not run executable:\n{error}")
            return

        # For console applications and scripts, show dialog with options
        type_description = {
            'console': 'console application',
            'script': 'script',
            None: 'executable file'
        }.get(executable_type, 'executable file')

        dialog = QMessageBox(self)
        dialog.setWindowTitle("Executable File")
        dialog.setText(f"'{filename}' is a {type_description}.")
        dialog.setInformativeText("How would you like to run it?")

        # Add buttons based on executable type
        run_terminal_button = dialog.addButton("Run in Terminal", QMessageBox.ButtonRole.ActionRole)
        run_direct_button = dialog.addButton("Run Directly", QMessageBox.ButtonRole.ActionRole)

        # Only add edit button if the file appears to be a text file
        edit_button = None
        if FileOperations.is_text_file(path):
            edit_button = dialog.addButton("Edit", QMessageBox.ButtonRole.ActionRole)

        open_with_button = dialog.addButton("Open with...", QMessageBox.ButtonRole.ActionRole)

        cancel_button = dialog.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)

        # Set default button based on type
        if executable_type == 'script':
            dialog.setDefaultButton(run_terminal_button)
        else:
            dialog.setDefaultButton(run_direct_button)

        # Show dialog and handle response
        dialog.exec()
        clicked_button = dialog.clickedButton()

        if clicked_button == run_terminal_button:
            success, error = FileOperations.run_executable(path, force_terminal=True)
            if not success:
                QMessageBox.warning(self, "Run Failed", f"Could not run executable:\n{error}")
        elif clicked_button == run_direct_button:
            success, error = FileOperations.run_executable_direct(path)
            if not success:
                QMessageBox.warning(self, "Run Failed", f"Could not run executable:\n{error}")
        elif clicked_button == edit_button:
            success, error = FileOperations.open_with_editor(path)
            if not success:
                QMessageBox.warning(self, "Edit Failed", f"Could not open editor:\n{error}")
        elif clicked_button == open_with_button:
            main_window: Any = self.window()
            if main_window and hasattr(main_window, 'show_open_with_dialog'):
                try:
                    main_window.show_open_with_dialog(path)  # type: ignore[attr-defined]
                except Exception as e:  # pragma: no cover
                    QMessageBox.warning(self, "Open With Failed", f"Could not open dialog:\n{e}")

    def show_context_menu(self, path, position):
        """Show context menu for file/folder"""
        menu = QMenu(self)

        # Resolve main window once (QTabWidget is the direct parent, so self.parent() was wrong)
        main_window: Any = self.window()

        # Get all selected items
        selected_items = self.file_list.get_selected_items()
        # If the right-clicked item is not in selection, use only that item
        if path not in selected_items:
            selected_items = [path]

        multiple_selection = len(selected_items) > 1

        # Open - show default app name if available
        open_text = "Open"
        if not multiple_selection:
            default_app_name = self.get_default_app_name(path)
            if default_app_name:
                open_text = f"Open ({default_app_name})"

        open_action: QAction = menu.addAction(open_text)  # type: ignore[assignment]
        if multiple_selection:
            if open_action:
                open_action.setEnabled(False)  # type: ignore[attr-defined]
        elif FileOperations.is_executable(path):
            if open_action:
                open_action.triggered.connect(lambda: self.handle_executable_activation(path))  # type: ignore[attr-defined]
        else:
            if open_action:
                open_action.triggered.connect(lambda: FileOperations.open_with_default(path))  # type: ignore[attr-defined]
        if open_action:
            try:
                open_action.setShortcut(QKeySequence(Qt.Key.Key_Return))  # Enter
                open_action.setShortcutVisibleInContextMenu(True)
            except Exception:
                pass

        # Open with...
        open_with_action: QAction = menu.addAction("Open with...")  # type: ignore[assignment]
        if open_with_action:
            if multiple_selection:
                open_with_action.setEnabled(False)  # type: ignore[attr-defined]
            else:
                is_file = os.path.isfile(path)
                if not is_file:
                    open_with_action.setEnabled(False)  # type: ignore[attr-defined]
                # Use explicit helper to avoid silent lambda failures & accept checked arg
                open_with_action.triggered.connect(lambda _checked=False, p=path: self._open_with(p))  # type: ignore[attr-defined]
            try:
                open_with_action.setShortcut(QKeySequence("Ctrl+Return"))
                open_with_action.setShortcutVisibleInContextMenu(True)
            except Exception:
                pass

        menu.addSeparator()

        # Rename
        rename_action: QAction = menu.addAction("Rename")  # type: ignore[assignment]
        if rename_action:
            if multiple_selection:
                rename_action.setEnabled(False)  # type: ignore[attr-defined]
            else:
                rename_action.triggered.connect(lambda: self.rename_item(path))  # type: ignore[attr-defined]
            try:
                rename_action.setShortcut(QKeySequence(Qt.Key.Key_F2))
                rename_action.setShortcutVisibleInContextMenu(True)
            except Exception:
                pass

        menu.addSeparator()

        # Move to trash (Delete shortcut displayed by style in its own column)
        trash_text = (
            f"Move to Trash ({len(selected_items)} items)" if multiple_selection else "Move to Trash"
        )
        trash_action: QAction = menu.addAction(trash_text)  # type: ignore[assignment]
        if trash_action:
            trash_action.setShortcut(QKeySequence(Qt.Key.Key_Delete))  # type: ignore[attr-defined]
            try:
                trash_action.setShortcutVisibleInContextMenu(True)  # Qt 6 API
            except Exception:
                pass
            trash_action.triggered.connect(lambda: self.move_to_trash(selected_items))  # type: ignore[attr-defined]

        # Delete (Ctrl+Delete shortcut)
        delete_text = (
            f"Delete ({len(selected_items)} items)" if multiple_selection else "Delete"
        )
        delete_action: QAction = menu.addAction(delete_text)  # type: ignore[assignment]
        if delete_action:
            delete_action.setShortcut(QKeySequence("Ctrl+Del"))  # type: ignore[attr-defined]
            try:
                delete_action.setShortcutVisibleInContextMenu(True)
            except Exception:
                pass
            delete_action.triggered.connect(lambda: self.delete_item(selected_items))  # type: ignore[attr-defined]

        # Clipboard actions
        menu.addSeparator()

        def _do_copy():
            if main_window and hasattr(main_window, 'copy_selection'):
                main_window.copy_selection(False)

        def _do_cut():
            if main_window and hasattr(main_window, 'copy_selection'):
                main_window.copy_selection(True)

        def _do_paste():
            if main_window and hasattr(main_window, 'paste_into_current'):
                main_window.paste_into_current()

        def _show_properties():
            if main_window and hasattr(main_window, 'show_properties'):
                main_window.show_properties(path)

        copy_action: QAction = menu.addAction("Copy")  # type: ignore[assignment]
        if copy_action:
            copy_action.triggered.connect(_do_copy)  # type: ignore[attr-defined]
            try:
                copy_action.setShortcut(QKeySequence.StandardKey.Copy)
                copy_action.setShortcutVisibleInContextMenu(True)
            except Exception:
                pass
        cut_action: QAction = menu.addAction("Cut")  # type: ignore[assignment]
        if cut_action:
            cut_action.triggered.connect(_do_cut)  # type: ignore[attr-defined]
            try:
                cut_action.setShortcut(QKeySequence.StandardKey.Cut)
                cut_action.setShortcutVisibleInContextMenu(True)
            except Exception:
                pass
        paste_action: QAction = menu.addAction("Paste")  # type: ignore[assignment]
        if paste_action:
            paste_action.triggered.connect(_do_paste)  # type: ignore[attr-defined]
            try:
                paste_action.setShortcut(QKeySequence.StandardKey.Paste)
                paste_action.setShortcutVisibleInContextMenu(True)
            except Exception:
                pass

        # Properties (placed at the end)
        menu.addSeparator()
        properties_action: QAction = menu.addAction("Properties")  # type: ignore[assignment]
        if properties_action:
            properties_action.triggered.connect(_show_properties)  # type: ignore[attr-defined]
            try:
                properties_action.setShortcut(QKeySequence("Alt+Return"))
                properties_action.setShortcutVisibleInContextMenu(True)
            except Exception:
                pass

        menu.exec(position)

    def _open_with(self, path: str):
        """Invoke the main window's Open With dialog with safety checks."""
        if not os.path.isfile(path):
            QMessageBox.information(self, "Open With", "Cannot use 'Open with...' on a directory.")
            return
        mw = self.window()
        if mw and hasattr(mw, 'show_open_with_dialog'):
            try:
                mw.show_open_with_dialog(path)  # type: ignore[call-arg]
            except Exception as e:  # pragma: no cover
                QMessageBox.warning(self, "Open With Failed", f"Could not open dialog:\n{e}")
        else:  # pragma: no cover
            QMessageBox.warning(self, "Open With", "Main window does not provide Open With dialog.")

    def _handle_drop_operation(self, paths: List[str], destination_dir: str, move: bool):
        main_window: Any = self.window()
        if main_window and hasattr(main_window, 'handle_drop_operation'):
            try:
                main_window.handle_drop_operation(paths, destination_dir, move)
            except Exception:
                pass

    def _handle_drop_download(self, urls: List[str], destination_dir: str):
        main_window: Any = self.window()
        if main_window and hasattr(main_window, 'handle_drop_download'):
            try:
                main_window.handle_drop_download(urls, destination_dir)
            except Exception:
                pass

    def rename_item(self, path):
        """Rename file or folder.

        Enhanced: pre-select only the base portion of the filename (excluding its first
        extension segment) to reduce accidental extension editing. Multi-extension files
        like ``archive.tar.gz`` select only ``archive``. Hidden files like ``.bashrc``
        (no further dots) select the full name.
        """
        current_name = os.path.basename(path)
        new_name, ok = get_rename(self, current_name)
        if ok and new_name and new_name != current_name:
            success, result = FileOperations.rename_item(path, new_name)
            if not success:
                QMessageBox.warning(self, "Rename Failed", f"Could not rename item:\n{result}")
            else:
                self.file_list.refresh()
                self._update_snapshot()

    def move_to_trash(self, paths):
        """Move item(s) to trash"""
        # Ensure paths is a list
        if isinstance(paths, str):
            paths = [paths]

        if not paths:
            return

        failed_items = []
        for path in paths:
            success, result = FileOperations.move_to_trash(path)
            if not success:
                failed_items.append((os.path.basename(path), result))

        if failed_items:
            error_msg = "Failed to move the following items to trash:\n\n"
            for name, error in failed_items:
                error_msg += f"• {name}: {error}\n"
            QMessageBox.warning(self, "Trash Failed", error_msg)

        # Always refresh, even if some items failed
        self.file_list.refresh()
        self._update_snapshot()

    def _handle_trash_shortcut(self, paths):
        """Wrapper for Delete key shortcut that asks for confirmation before trashing.

        Context menu trash action calls move_to_trash directly with NO confirmation.
        """
        if isinstance(paths, str):
            paths = [paths]
        if not paths:
            return

        # Build confirmation dialog
        dialog = QMessageBox(self)
        dialog.setIcon(QMessageBox.Icon.Question)
        dialog.setWindowTitle("Move to Trash")

        if len(paths) == 1:
            name = os.path.basename(paths[0])
            msg = f"Move this item to the Trash?\n\n{name}"
        else:
            msg = f"Move {len(paths)} items to the Trash?\n\n"
            preview_count = min(5, len(paths))
            for i in range(preview_count):
                msg += f"• {os.path.basename(paths[i])}\n"
            if len(paths) > preview_count:
                msg += f"• … and {len(paths) - preview_count} more"
        msg += "\n\nYou can restore items from the Trash later."
        dialog.setText(msg)
        dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        dialog.setDefaultButton(QMessageBox.StandardButton.No)
        yes_btn = dialog.button(QMessageBox.StandardButton.Yes)
        if yes_btn:
            yes_btn.setText("Move to Trash")

        reply = dialog.exec()
        if reply == QMessageBox.StandardButton.Yes:
            self.move_to_trash(paths)

    def delete_item(self, paths):
        """Delete item(s) permanently"""
        # Ensure paths is a list
        if isinstance(paths, str):
            paths = [paths]

        if not paths:
            return

        # Create confirmation dialog
        dialog = QMessageBox(self)
        dialog.setIcon(QMessageBox.Icon.Warning)
        dialog.setWindowTitle("Delete Permanently")

        # Build message based on selection
        if len(paths) == 1:
            name = os.path.basename(paths[0])
            message = f"Are you sure you want to permanently delete this item?\n\n{name}"
        else:
            message = f"Are you sure you want to permanently delete {len(paths)} items?\n\n"
            # Show first few items
            preview_count = min(5, len(paths))
            for i in range(preview_count):
                message += f"• {os.path.basename(paths[i])}\n"
            if len(paths) > preview_count:
                message += f"• ... and {len(paths) - preview_count} more"

        message += "\n\nThis action cannot be undone."
        dialog.setText(message)
        dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        dialog.setDefaultButton(QMessageBox.StandardButton.No)

        yes_button = dialog.button(QMessageBox.StandardButton.Yes)
        if yes_button:
            yes_button.setText("Permanently Delete")
            palette = yes_button.palette()
            for group in (QPalette.ColorGroup.Active, QPalette.ColorGroup.Inactive):
                palette.setColor(group, QPalette.ColorRole.Button, QColor("#c0392b"))
                palette.setColor(group, QPalette.ColorRole.ButtonText, QColor("white"))
            yes_button.setPalette(palette)
        no_button = dialog.button(QMessageBox.StandardButton.No)
        if no_button:
            no_button.setDefault(True)

        reply = dialog.exec()

        if reply == QMessageBox.StandardButton.Yes:
            failed_items = []
            for path in paths:
                success, result = FileOperations.delete_item(path)
                if not success:
                    failed_items.append((os.path.basename(path), result))

            if failed_items:
                error_msg = "Failed to delete the following items:\n\n"
                for name, error in failed_items:
                    error_msg += f"• {name}: {error}\n"
                QMessageBox.warning(self, "Delete Failed", error_msg)

            # Always refresh, even if some items failed
            self.file_list.refresh()
            self._update_snapshot()

    # Removed show_properties & show_open_with_dialog from FileTab; these live on MainWindow

    # open_with_application and on_default_application_changed now live on MainWindow

    def apply_filter(self, filter_text):
        """Apply filter to file list"""
        if not filter_text:
            self.clear_filter()
            return

        # Store current selection before applying filter
        current_selection = self.file_list.get_selected_items()
        current_index_path = None
        if self.file_list.currentIndex().isValid():
            src_idx = self.file_list.proxy_model.mapToSource(self.file_list.currentIndex())
            if src_idx.isValid():
                item = self.file_list.source_model.item(src_idx.row(), 0)
                if item:
                    current_index_path = item.data(Qt.ItemDataRole.UserRole)

        # Apply filter through the proxy model using regex for partial matching
        from PyQt6.QtCore import QRegularExpression
        regex = QRegularExpression(filter_text, QRegularExpression.PatternOption.CaseInsensitiveOption)
        self.file_list.proxy_model.setFilterRegularExpression(regex)

        # Try to restore selection, preserving current selection if possible
        selection_restored = False
        if self.file_list.proxy_model.rowCount() > 0:
            # Try to restore current index first
            if current_index_path:
                for row in range(self.file_list.proxy_model.rowCount()):
                    proxy_index = self.file_list.proxy_model.index(row, 0)
                    if proxy_index.isValid():
                        src_index = self.file_list.proxy_model.mapToSource(proxy_index)
                        if src_index.isValid():
                            item = self.file_list.source_model.item(src_index.row(), 0)
                            if item and item.data(Qt.ItemDataRole.UserRole) == current_index_path:
                                self.file_list.setCurrentIndex(proxy_index)
                                self.file_list.scrollTo(proxy_index, QAbstractItemView.ScrollHint.EnsureVisible)
                                selection_restored = True
                                break

            # If current index wasn't found, try to restore any previous selection
            if not selection_restored and current_selection:
                for row in range(self.file_list.proxy_model.rowCount()):
                    proxy_index = self.file_list.proxy_model.index(row, 0)
                    if proxy_index.isValid():
                        src_index = self.file_list.proxy_model.mapToSource(proxy_index)
                        if src_index.isValid():
                            item = self.file_list.source_model.item(src_index.row(), 0)
                            if item and item.data(Qt.ItemDataRole.UserRole) in current_selection:
                                self.file_list.setCurrentIndex(proxy_index)
                                self.file_list.scrollTo(proxy_index, QAbstractItemView.ScrollHint.EnsureVisible)
                                selection_restored = True
                                break

            # If no previous selection could be restored, select first visible item
            if not selection_restored:
                first_index = self.file_list.proxy_model.index(0, 0)
                if first_index.isValid():
                    self.file_list.setCurrentIndex(first_index)

    def clear_filter(self):
        """Clear the filter"""
        # Clear filter on the proxy model
        from PyQt6.QtCore import QRegularExpression
        self.file_list.proxy_model.setFilterRegularExpression(QRegularExpression(""))

        # Select first item if none selected, or ensure current selection is visible
        current_index = self.file_list.currentIndex()
        if current_index.isValid():
            # Ensure the current selection is visible after filter is cleared
            self.file_list.ensure_current_selection_visible()
        else:
            # No selection, so select first item
            self.file_list.select_first_item_if_none_selected()

        # Return focus to file list for keyboard navigation
        self.file_list.setFocus()

    def handle_filter_navigation(self, direction):
        """Handle navigation while filter is active"""
        current_index = self.file_list.currentIndex()
        if not current_index.isValid():
            return

        if direction == 'up':
            # Move to previous item
            if current_index.row() > 0:
                new_index = self.file_list.proxy_model.index(current_index.row() - 1, 0)
                if new_index.isValid():
                    self.file_list.setCurrentIndex(new_index)
        elif direction == 'down':
            # Move to next item
            if current_index.row() < self.file_list.proxy_model.rowCount() - 1:
                new_index = self.file_list.proxy_model.index(current_index.row() + 1, 0)
                if new_index.isValid():
                    self.file_list.setCurrentIndex(new_index)

    def activate_current_item(self):
        """Activate the currently selected item from filter"""
        current_index = self.file_list.currentIndex()
        if current_index.isValid():
            # Map to source model to get data
            source_index = self.file_list.proxy_model.mapToSource(current_index)
            if source_index.isValid():
                name_item = self.file_list.source_model.item(source_index.row(), 0)
                if name_item:
                    is_directory = name_item.data(Qt.ItemDataRole.UserRole + 1)
                    self.file_list.on_item_double_clicked(current_index)
                    # Only hide filter if navigating to a directory
                    if is_directory:
                        self.filter_bar.hide_filter()

    def _on_file_list_escape(self):
        """Handle Esc pressed while file list has focus.

        Behavior: hide filter bar if visible and revert toolbar path navigator to button mode.
        """
        # Hide filter bar if it's visible
        if self.filter_bar.isVisible():
            self.filter_bar.hide_filter()
        # Exit toolbar path edit mode if currently in edit
        main_win = self.window()
        # In context of FileTab, window() returns MainWindow; guard for tests.
        if main_win and hasattr(main_win, 'toolbar_path_navigator'):
            nav = getattr(main_win, 'toolbar_path_navigator')
            if getattr(nav, 'edit_mode', False) and hasattr(nav, 'exit_edit_mode'):
                nav.exit_edit_mode()

    def on_filter_requested(self, character):
        """Handle filter request from file list"""
        self.filter_bar.show_filter(character)

    def navigate_to_parent_and_select(self, parent_path, folder_to_select):
        """Navigate to parent directory and select the specified folder"""
        self.navigate_to(parent_path, select_entries=[folder_to_select])

    def create_new_folder(self):
        """Create a new folder in current directory"""
        name, ok = QInputDialog.getText(self, "New Folder", "Folder name:")
        if ok and name:
            success, result = FileOperations.create_folder(self.current_path, name)
            if not success:
                QMessageBox.warning(self, "Create Folder Failed", f"Could not create folder:\n{result}")
            else:
                self.file_list.refresh()
                self._update_snapshot()
                self.file_list.select_item_by_name(name)

    def create_new_file(self):
        """Create a new file in current directory"""
        name, ok = QInputDialog.getText(self, "New File", "File name:")
        if ok and name:
            success, result = FileOperations.create_file(self.current_path, name)
            if not success:
                QMessageBox.warning(self, "Create File Failed", f"Could not create file:\n{result}")
            else:
                self.file_list.refresh()
                self._update_snapshot()
                self.file_list.select_item_by_name(name)

class MainWindow(QMainWindow):
    """Main application window"""

    def __init__(self):
        super().__init__()
        self.settings = Settings()
        self.transfer_manager = FileTransferManager()
        # Signal-based conflict dialog marshaling
        # We'll create a lightweight helper QObject living in the GUI thread to show the dialog.
        class _ConflictBridge(QObject):
            request = pyqtSignal(object, object, object)  # existing Path, source Path, completion callback
        self._conflict_bridge = _ConflictBridge()
        self._conflict_bridge.request.connect(self._show_conflict_dialog)
        # Debounced refresh timer for file copy progress (avoids rapid repaint churn)
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.setInterval(250)  # ms
        self._refresh_timer.timeout.connect(self._refresh_visible_tab)

        # Track recently used tab order (most recent first) for Ctrl+Tab switching
        self.recent_tab_order = []

        self.setup_ui()
        self.setup_shortcuts()
        self.restore_settings()

    def setup_ui(self):
        """Setup the main window UI"""
        self.setWindowTitle("LitterBox")
        self.setMinimumSize(800, 600)

        # Central widget
        central_widget = QWidget()
        self.setCentralWidget(central_widget)

        layout = QVBoxLayout(central_widget)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # Toolbar
        self.create_toolbar()

        # Tab widget
        self.tab_widget = QTabWidget()
        self.tab_widget.setTabsClosable(True)
        self.tab_widget.tabCloseRequested.connect(self.close_tab)
        self.tab_widget.currentChanged.connect(self.on_tab_changed)
        # Make tabs reorderable via drag & drop
        bar = self.tab_widget.tabBar()
        # Guard for static analysis: ensure bar is a QTabBar instance
        if isinstance(bar, QTabBar):  # pragma: no branch
            try:
                bar.setMovable(True)  # type: ignore[attr-defined]
                # Update recent tab order bookkeeping when tabs are moved
                bar.tabMoved.connect(self.on_tab_moved)  # type: ignore[attr-defined]
            except Exception:
                # Fail silently if platform/Qt version does not support movable tabs
                pass
        layout.addWidget(self.tab_widget)

        # Transfer panel
        from ui.transfer_panel import TransferPanel
        self.transfer_panel = TransferPanel()
        self.transfer_panel.setVisible(False)
        layout.addWidget(self.transfer_panel)
        self.transfer_manager.task_added.connect(self._on_task_added)

        # Create initial tab
        self.add_new_tab()

    def create_toolbar(self):
        """Create the main toolbar"""
        toolbar = QToolBar()
        toolbar.setMovable(False)
        self.addToolBar(toolbar)

        # Places button
        self.places_button = PlacesButton()
        self.places_button.setAccessibleName("Places")
        self.places_button.place_selected.connect(self.navigate_to_place)
        toolbar.addWidget(self.places_button)

        toolbar.addSeparator()

        # Path navigator in toolbar (wrap in a container to add padding away from separators)
        from PyQt6.QtWidgets import QHBoxLayout as _QHBoxLayout, QWidget as _QWidget
        nav_container = _QWidget()
        nav_layout = _QHBoxLayout(nav_container)
        # Left/right margins create visual breathing room from the separators
        nav_layout.setContentsMargins(5, 0, 5, 0)
        nav_layout.setSpacing(0)
        self.toolbar_path_navigator = PathNavigator()
        self.toolbar_path_navigator.path_changed.connect(self.navigate_current_tab_to_path)
        self.toolbar_path_navigator.edit_mode_exited.connect(self._focus_current_file_list)
        nav_layout.addWidget(self.toolbar_path_navigator)
        toolbar.addWidget(nav_container)

        toolbar.addSeparator()

        # New folder action (icon based)
        # Try common theme names first, fallback to empty icon (text via tooltip only)
        folder_icon = QIcon.fromTheme("folder-new")
        if folder_icon.isNull():
            folder_icon = QIcon.fromTheme("folder-create")
        new_folder_action = QAction(folder_icon, "New Folder", self)
        new_folder_action.setToolTip("New Folder (Alt+Shift+N)")
        new_folder_action.setStatusTip("Create a new folder in the current directory")
        new_folder_action.triggered.connect(self.create_new_folder)
        toolbar.addAction(new_folder_action)

        # New file action (icon based)
        file_icon = QIcon.fromTheme("document-new")
        if file_icon.isNull():
            file_icon = QIcon.fromTheme("text-x-generic")
        new_file_action = QAction(file_icon, "New File", self)
        new_file_action.setToolTip("New File (Ctrl+Shift+N)")
        new_file_action.setStatusTip("Create a new empty file in the current directory")
        new_file_action.triggered.connect(self.create_new_file)
        toolbar.addAction(new_file_action)

        # Optional: add shortcuts for actions (keeping existing method-based shortcuts elsewhere if desired)
        new_folder_action.setShortcut(QKeySequence("Alt+Shift+N"))
        new_file_action.setShortcut(QKeySequence("Ctrl+Shift+N"))

    def setup_shortcuts(self):
        """Setup keyboard shortcuts"""
        # Ctrl+L: Toggle path edit mode
        ctrl_l = QShortcut(QKeySequence("Ctrl+L"), self)
        ctrl_l.activated.connect(self.toggle_path_edit)

        # Ctrl+W: Close current tab
        ctrl_w = QShortcut(QKeySequence("Ctrl+W"), self)
        ctrl_w.activated.connect(lambda: self.close_tab(self.tab_widget.currentIndex()))

        # Ctrl+T: New tab
        ctrl_t = QShortcut(QKeySequence("Ctrl+T"), self)
        ctrl_t.activated.connect(self.add_new_tab)

        # Alt+Enter: Properties (standard in many file managers)
        alt_enter = QShortcut(QKeySequence("Alt+Return"), self)
        alt_enter.activated.connect(self.show_current_properties)

        # Ctrl+Enter: Open with dialog
        ctrl_enter = QShortcut(QKeySequence("Ctrl+Return"), self)
        ctrl_enter.activated.connect(self.show_current_open_with)

        # Ctrl+PageUp: Switch to left tab
        ctrl_page_up = QShortcut(QKeySequence("Ctrl+PgUp"), self)
        ctrl_page_up.activated.connect(self.switch_to_left_tab)

        # Ctrl+PageDown: Switch to right tab
        ctrl_page_down = QShortcut(QKeySequence("Ctrl+PgDown"), self)
        ctrl_page_down.activated.connect(self.switch_to_right_tab)

        # Ctrl+Tab: Switch tabs by recently used order
        ctrl_tab = QShortcut(QKeySequence("Ctrl+Tab"), self)
        ctrl_tab.activated.connect(self.switch_to_recent_tab)

        # Copy/Cut/Paste
        sc_copy = QShortcut(QKeySequence.StandardKey.Copy, self)
        sc_copy.activated.connect(self.copy_selection)
        sc_cut = QShortcut(QKeySequence.StandardKey.Cut, self)
        sc_cut.activated.connect(lambda: self.copy_selection(cut=True))
        sc_paste = QShortcut(QKeySequence.StandardKey.Paste, self)
        sc_paste.activated.connect(self.paste_into_current)

    def add_new_tab(self, path=None):
        """Add a new tab"""
        # If no path provided, use current tab's path
        if path is None:
            current_tab = self.get_current_tab()
            if current_tab:
                path = current_tab.current_path

        tab = FileTab(path)

        # Tab title based on path
        if path:
            title = os.path.basename(path) or path
        else:
            title = "Home"

        index = self.tab_widget.addTab(tab, title)
        self.tab_widget.setCurrentIndex(index)

        # Connect path change signal to update tab title and toolbar path
        tab.path_changed.connect(lambda new_path, t=tab: self.update_tab_title_for_tab(t, new_path))
        tab.path_changed.connect(lambda new_path, t=tab: self.update_toolbar_path_if_current(t, new_path))

        # Update tab visibility
        self.update_tab_visibility()

        # Update toolbar path navigator to show the new tab's path
        self.toolbar_path_navigator.set_path(tab.current_path)

        return tab

    def close_tab(self, index):
        """Close a tab"""
        if self.tab_widget.count() > 1:
            # Update recent tab order before closing
            self.update_recent_tab_order_on_close(index)
            self.tab_widget.removeTab(index)
            self.update_tab_visibility()
        # Don't close the last tab

    def update_tab_visibility(self):
        """Show/hide tab bar based on number of tabs"""
        bar = self.tab_widget.tabBar()
        if isinstance(bar, QTabBar):  # pragma: no branch
            bar.setVisible(self.tab_widget.count() > 1)  # type: ignore[attr-defined]

    def update_tab_title_for_tab(self, tab, path):
        """Update the title for a specific tab widget"""
        tab_index = self.tab_widget.indexOf(tab)
        if tab_index >= 0:
            title = os.path.basename(path) or path
            if title == "":  # Root directory
                title = "/"
            self.tab_widget.setTabText(tab_index, title)

    def update_toolbar_path_if_current(self, tab, path):
        """Update toolbar path navigator if this is the current tab"""
        current_tab = self.get_current_tab()
        if current_tab == tab:
            self.toolbar_path_navigator.set_path(path)

    def on_tab_changed(self, index):
        """Handle tab change - update toolbar path navigator"""
        if index >= 0:
            # Update recently used tab order
            self.update_recent_tab_order(index)
            tab_widget = self.tab_widget.widget(index)
            if isinstance(tab_widget, FileTab):
                self.toolbar_path_navigator.set_path(tab_widget.current_path)
                tab_widget.file_list.setFocus()

    def navigate_current_tab_to_path(self, path):
        """Navigate current tab to specified path (from toolbar path navigator)"""
        current_tab = self.get_current_tab()
        if current_tab:
            hints = []
            navigator = getattr(self, 'toolbar_path_navigator', None)
            if navigator and hasattr(navigator, 'take_selection_hints'):
                hints = navigator.take_selection_hints()
            current_tab.navigate_to(path, select_entries=hints or None, ensure_visible=True)

    def _focus_current_file_list(self):
        tab = self.get_current_tab()
        if tab and hasattr(tab, 'file_list'):
            tab.file_list.setFocus()

    def get_current_tab(self) -> Optional['FileTab']:
        """Get the current active tab as FileTab (None if not a FileTab)"""
        widget = self.tab_widget.currentWidget()
        return widget if isinstance(widget, FileTab) else None

    def navigate_to_place(self, path):
        """Navigate current tab to a place"""
        current_tab = self.get_current_tab()
        if current_tab:
            current_tab.navigate_to(path)

    def toggle_path_edit(self):
        """Toggle path edit mode in toolbar path navigator"""
        self.toolbar_path_navigator.toggle_edit_mode()

    def create_new_folder(self):
        """Create new folder in current tab"""
        current_tab = self.get_current_tab()
        if current_tab:
            current_tab.create_new_folder()

    def create_new_file(self):
        """Create new file in current tab"""
        current_tab = self.get_current_tab()
        if current_tab:
            current_tab.create_new_file()

    def show_current_open_with(self):
        """Show Open with dialog for currently selected item"""
        current_tab = self.get_current_tab()
        if current_tab:
            selected_items = current_tab.file_list.get_selected_items()
            if selected_items:
                self.show_open_with_dialog(selected_items[0])

    def show_current_properties(self):
        """Show properties for currently selected item"""
        current_tab = self.get_current_tab()
        if current_tab:
            selected_items = current_tab.file_list.get_selected_items()
            if selected_items:
                self.show_properties(selected_items[0])

    def show_properties(self, path):
        """Show properties dialog"""
        from ui.properties_dialog import PropertiesDialog
        dialog = PropertiesDialog(path, self)
        dialog.exec()

    def show_open_with_dialog(self, path):
        """Show Open with dialog"""
        from ui.application_selection_dialog import ApplicationSelectionDialog
        dialog = ApplicationSelectionDialog(path, self)
        dialog.application_selected.connect(lambda app: self.open_with_application(path, app))
        dialog.default_changed.connect(lambda app: self.on_default_application_changed(path, app))
        dialog.exec()

    def open_with_application(self, path, application):
        """Open file with the specified application"""
        from core.application_manager import ApplicationManager
        app_manager = ApplicationManager()
        success, error = app_manager.open_with_application(path, application)
        if not success:
            QMessageBox.warning(self, "Open Failed", f"Could not open with {application.name}:\n{error}")

    def on_default_application_changed(self, path, application):
        """Handle default application change (placeholder)"""
        # Change already applied system-wide; nothing extra needed.
        pass

    def switch_to_left_tab(self):
        """Switch to the tab on the left (previous tab)"""
        current_index = self.tab_widget.currentIndex()
        if current_index > 0:
            self.tab_widget.setCurrentIndex(current_index - 1)
        elif self.tab_widget.count() > 1:
            # Wrap around to the last tab
            self.tab_widget.setCurrentIndex(self.tab_widget.count() - 1)

    def switch_to_right_tab(self):
        """Switch to the tab on the right (next tab)"""
        current_index = self.tab_widget.currentIndex()
        if current_index < self.tab_widget.count() - 1:
            self.tab_widget.setCurrentIndex(current_index + 1)
        elif self.tab_widget.count() > 1:
            # Wrap around to the first tab
            self.tab_widget.setCurrentIndex(0)

    def switch_to_recent_tab(self):
        """Switch to the most recently used tab (Ctrl+Tab behavior)"""
        if len(self.recent_tab_order) < 2:
            return  # Need at least 2 tabs to switch

        # Get the most recent tab that isn't the current one
        current_index = self.tab_widget.currentIndex()
        for tab_index in self.recent_tab_order:
            if tab_index != current_index and tab_index < self.tab_widget.count():
                self.tab_widget.setCurrentIndex(tab_index)
                return

    def update_recent_tab_order(self, index):
        """Update the recently used tab order"""
        # Remove the index if it's already in the list
        if index in self.recent_tab_order:
            self.recent_tab_order.remove(index)

        # Add the index at the beginning (most recent)
        self.recent_tab_order.insert(0, index)

        # Keep only the last few tabs in history (prevent unlimited growth)
        max_history = 10
        self.recent_tab_order = self.recent_tab_order[:max_history]

    def update_recent_tab_order_on_close(self, closed_index):
        """Update recent tab order when a tab is closed"""
        # Remove the closed tab from the order
        if closed_index in self.recent_tab_order:
            self.recent_tab_order.remove(closed_index)

        # Adjust indices for tabs that come after the closed tab
        # (their indices will shift down by 1)
        for i in range(len(self.recent_tab_order)):
            if self.recent_tab_order[i] > closed_index:
                self.recent_tab_order[i] -= 1

    def keyPressEvent(self, a0):  # type: ignore[override]
        """Handle global key events (delegate to base)."""
        super().keyPressEvent(a0)

    def on_tab_moved(self, from_index: int, to_index: int):
        """Adjust internal recent_tab_order indices after a drag reorder.

        When a tab is moved, intermediate tabs shift left/right. We adjust
        stored indices so Ctrl+Tab recent switching keeps working correctly.
        """
        if from_index == to_index:
            return

        updated = []
        for idx in self.recent_tab_order:
            if idx == from_index:
                updated.append(to_index)
            elif from_index < to_index:
                # Moved right: tabs between (from_index, to_index] shift left by 1
                if from_index < idx <= to_index:
                    updated.append(idx - 1)
                else:
                    updated.append(idx)
            else:  # from_index > to_index
                # Moved left: tabs between [to_index, from_index) shift right by 1
                if to_index <= idx < from_index:
                    updated.append(idx + 1)
                else:
                    updated.append(idx)

        # Deduplicate while preserving order (in rare pathological cases)
        seen = set()
        deduped = []
        for val in updated:
            if val not in seen:
                seen.add(val)
                deduped.append(val)
        self.recent_tab_order = deduped

    # ---- Copy/Cut/Paste ----
    def copy_selection(self, cut: bool = False):
        current_tab = self.get_current_tab()
        if not current_tab:
            return
        selected = current_tab.file_list.get_selected_items()
        if not selected:
            return
        ClipboardManager.set_files(selected, operation='cut' if cut else 'copy')

    def paste_into_current(self):
        current_tab = self.get_current_tab()
        if not current_tab:
            return
        clip = ClipboardManager.get_files()
        if not clip or not clip.paths:
            return
        dest_dir = current_tab.current_path

        # Check for infinite recursion before starting transfer
        error_msg = self.transfer_manager.validate_transfer(clip.paths, dest_dir)
        if error_msg:
            QMessageBox.warning(self, "Cannot Complete Operation", error_msg)
            return

        move = (clip.operation == 'cut')
        task = self.transfer_manager.start_transfer(
            clip.paths,
            dest_dir,
            move=move,
            conflict_callback=self._conflict_handler
        )
        # Debounced refresh trigger on progress + on finish (final state)
        task.file_progress.connect(self._schedule_refresh)
        task.finished.connect(lambda *_: self._schedule_refresh(""))
        # After a successful cut+paste, clear the clipboard so the moved
        # files are not accidentally moved again on a subsequent paste.
        if move:
            task.finished.connect(self._clear_clipboard_if_successful)
        self.transfer_panel.setVisible(True)

    def _clear_clipboard_if_successful(self, success: bool, _msg: str):
        """Clear the system clipboard after a successful move (cut+paste)."""
        if success:
            ClipboardManager.clear()

    def handle_drop_operation(self, paths: List[str], destination_dir: str, move: bool):
        if not paths:
            return
        destination_dir = os.path.abspath(destination_dir)
        normalized = []
        for p in paths:
            if not p:
                continue
            abs_path = os.path.abspath(p)
            if abs_path not in normalized and os.path.exists(abs_path):
                normalized.append(abs_path)
        if not normalized:
            return

        # Check for infinite recursion before starting transfer
        error_msg = self.transfer_manager.validate_transfer(normalized, destination_dir)
        if error_msg:
            QMessageBox.warning(self, "Cannot Complete Operation", error_msg)
            return

        task = self.transfer_manager.start_transfer(
            normalized,
            destination_dir,
            move=move,
            conflict_callback=self._conflict_handler
        )
        task.file_progress.connect(self._schedule_refresh)
        task.finished.connect(lambda *_: self._schedule_refresh(""))
        self.transfer_panel.setVisible(True)

    def handle_drop_download(self, urls: List[str], destination_dir: str):
        if not urls:
            return
        destination_dir = os.path.abspath(destination_dir)
        task = self.transfer_manager.start_download(
            urls,
            destination_dir,
            conflict_callback=self._conflict_handler
        )
        task.file_progress.connect(self._schedule_refresh)
        task.finished.connect(lambda *_: self._schedule_refresh(""))
        self.transfer_panel.setVisible(True)

    def _conflict_handler(self, existing, source):
        """Called from a worker thread: synchronously obtain a ConflictDecision via the GUI thread."""
        result_holder = {}
        done = threading.Event()

        def complete(decision: ConflictDecision):
            result_holder['d'] = decision
            done.set()

        # Emit to GUI thread; the dialog will run there and call complete() with the decision.
        self._conflict_bridge.request.emit(existing, source, complete)

        # Block this worker until a decision is made.
        done.wait()
        return result_holder.get('d', ConflictDecision('skip'))

    def _show_conflict_dialog(self, existing, source, complete_cb):
        from ui.conflict_dialog import ConflictDialog
        dlg = ConflictDialog(existing.name, self, source_path=source, existing_path=existing)
        dlg.exec()
        if dlg.decision == 'overwrite':
            complete_cb(ConflictDecision('overwrite', apply_all=dlg.apply_all))
            return
        if dlg.decision == 'rename':
            # Use user-entered new name if provided, else fallback to internal suggestion
            if dlg.new_name:
                from pathlib import Path
                complete_cb(ConflictDecision('rename', new_path=existing.parent / dlg.new_name))
            else:
                complete_cb(ConflictDecision('rename', new_path=suggest_rename(existing)))
            return
        if dlg.decision == 'skip':
            complete_cb(ConflictDecision('skip', apply_all=dlg.apply_all))
            return
        if dlg.decision == 'cancel':
            complete_cb(ConflictDecision('cancel'))
            return
        complete_cb(ConflictDecision('skip'))

    def _on_task_added(self, task):
        self.transfer_panel.setVisible(True)
        self.transfer_panel.add_task(task)
        task.finished.connect(lambda *_: self._maybe_hide_panel())

    def _maybe_hide_panel(self):
        if not self.transfer_manager.active_tasks():
            from PyQt6.QtCore import QTimer
            QTimer.singleShot(500, lambda: self.transfer_panel.setVisible(False) if not self.transfer_manager.active_tasks() else None)

    # ---- Debounced UI refresh helpers ----
    def _schedule_refresh(self, _path: str):
        # Only schedule once per interval
        if not self._refresh_timer.isActive():
            self._refresh_timer.start()

    def _refresh_visible_tab(self):
        tab = self.get_current_tab()
        if tab and hasattr(tab, 'file_list'):
            tab.file_list.refresh()

    def restore_settings(self):
        """Restore window settings"""
        geometry = self.settings.get("window_geometry")
        if geometry:
            self.restoreGeometry(geometry)

    def save_settings(self):
        """Save window settings"""
        self.settings.set("window_geometry", self.saveGeometry())

    def closeEvent(self, a0):  # type: ignore[override]
        """Handle window close event and persist settings."""
        self.save_settings()
        super().closeEvent(a0)
