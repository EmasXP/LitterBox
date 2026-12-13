"""
Places dropdown widget for quick navigation to standard directories and
user bookmarks, plus a KDE-HIG dialog to rename, reorder and remove bookmarks.
"""
from typing import Optional

from PyQt6.QtCore import QEvent, Qt, pyqtSignal
from PyQt6.QtGui import QIcon, QMouseEvent
from PyQt6.QtWidgets import (QDialog, QDialogButtonBox, QHBoxLayout,
                             QInputDialog, QLabel, QListWidget,
                             QListWidgetItem, QMenu, QPushButton, QToolButton,
                             QVBoxLayout)

from core.places_manager import PlacesManager
from ui.style import SPACING_LG, SPACING_MD, SPACING_SM


def _escape_mnemonic(text: str) -> str:
    return text.replace("&", "&&")


class ManagePlacesDialog(QDialog):
    """Rename, reorder or remove user bookmarks in Places."""

    def __init__(self, places_manager: PlacesManager, parent=None):
        super().__init__(parent)
        self.places_manager = places_manager
        self.setWindowTitle("Manage Places")
        self.setMinimumSize(420, 320)
        self.setModal(True)
        self._build_ui()
        self._reload()

    def _build_ui(self):
        layout = QVBoxLayout(self)
        layout.setContentsMargins(SPACING_LG, SPACING_LG, SPACING_LG, SPACING_LG)
        layout.setSpacing(SPACING_MD)

        intro = QLabel("Rename, reorder, or remove your bookmarked folders:")
        intro.setWordWrap(True)
        layout.addWidget(intro)

        body = QHBoxLayout()
        body.setSpacing(SPACING_MD)

        self.list_widget = QListWidget()
        self.list_widget.setAccessibleName("Bookmarked folders")
        self.list_widget.currentRowChanged.connect(self._update_buttons)
        self.list_widget.itemDoubleClicked.connect(lambda _item: self.rename_selected())
        body.addWidget(self.list_widget, 1)

        btn_col = QVBoxLayout()
        btn_col.setSpacing(SPACING_SM)
        self.rename_btn = QPushButton("&Rename…")
        self.rename_btn.setIcon(QIcon.fromTheme("edit-rename"))
        self.rename_btn.clicked.connect(self.rename_selected)
        btn_col.addWidget(self.rename_btn)

        self.up_btn = QPushButton("Move &Up")
        self.up_btn.setIcon(QIcon.fromTheme("go-up"))
        self.up_btn.clicked.connect(lambda: self.move_selected(-1))
        btn_col.addWidget(self.up_btn)

        self.down_btn = QPushButton("Move &Down")
        self.down_btn.setIcon(QIcon.fromTheme("go-down"))
        self.down_btn.clicked.connect(lambda: self.move_selected(1))
        btn_col.addWidget(self.down_btn)

        self.remove_btn = QPushButton("Re&move")
        self.remove_btn.setIcon(QIcon.fromTheme("bookmark-remove", QIcon.fromTheme("list-remove")))
        self.remove_btn.clicked.connect(self.remove_selected)
        btn_col.addWidget(self.remove_btn)

        btn_col.addStretch(1)
        body.addLayout(btn_col)
        layout.addLayout(body, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _reload(self, select_path: Optional[str] = None):
        self.list_widget.clear()
        bookmarks = self.places_manager.get_bookmarks(force_refresh=True)
        selected_row = 0
        for idx, bm in enumerate(bookmarks):
            item = QListWidgetItem(bm.name)
            icon = QIcon.fromTheme(bm.icon or "folder")
            if not icon.isNull():
                item.setIcon(icon)
            item.setToolTip(bm.path)
            item.setData(Qt.ItemDataRole.UserRole, bm.path)
            self.list_widget.addItem(item)
            if select_path and bm.path == select_path:
                selected_row = idx
        if self.list_widget.count() > 0:
            self.list_widget.setCurrentRow(selected_row)
        self._update_buttons()

    def _update_buttons(self, *_):
        row = self.list_widget.currentRow()
        count = self.list_widget.count()
        has_sel = 0 <= row < count
        self.rename_btn.setEnabled(has_sel)
        self.remove_btn.setEnabled(has_sel)
        self.up_btn.setEnabled(has_sel and row > 0)
        self.down_btn.setEnabled(has_sel and row < count - 1)

    def _current_path(self) -> Optional[str]:
        item = self.list_widget.currentItem()
        if item is None:
            return None
        return item.data(Qt.ItemDataRole.UserRole)

    def rename_selected(self):
        item = self.list_widget.currentItem()
        if item is None:
            return
        path = item.data(Qt.ItemDataRole.UserRole)
        new_name, ok = QInputDialog.getText(
            self, "Rename Place", f"New label for “{item.text()}”:", text=item.text()
        )
        if ok and new_name.strip() and new_name.strip() != item.text():
            if self.places_manager.rename_bookmark(path, new_name.strip()):
                self._reload(select_path=path)

    def move_selected(self, delta: int):
        row = self.list_widget.currentRow()
        target = row + delta
        count = self.list_widget.count()
        if not (0 <= row < count and 0 <= target < count):
            return
        paths = [self.list_widget.item(i).data(Qt.ItemDataRole.UserRole) for i in range(count)]
        moved_path = paths.pop(row)
        paths.insert(target, moved_path)
        self.places_manager.reorder_bookmarks(paths)
        self._reload(select_path=moved_path)

    def remove_selected(self):
        path = self._current_path()
        if not path:
            return
        if self.places_manager.remove_bookmark(path):
            self._reload()


class PlacesButton(QToolButton):
    """Button that shows a dropdown with standard places using XDG standards."""

    place_selected = pyqtSignal(str)
    place_open_in_new_tab = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)

        # Try different icon options - prefer sidebar/navigation icons
        icon = QIcon.fromTheme("view-sidetree")  # Sidebar icon (common in KDE/Plasma)
        if icon.isNull():
            icon = QIcon.fromTheme("folder-home")  # Home folder icon
        if icon.isNull():
            icon = QIcon.fromTheme("go-home")  # Navigation home icon
        if icon.isNull():
            icon = QIcon.fromTheme("user-home")  # User home icon
        if icon.isNull():
            icon = QIcon.fromTheme("folder")  # Generic folder fallback

        self.setIcon(icon)
        self.setToolTip("Places")
        # Use InstantPopup so clicking anywhere opens the menu
        self.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.places_manager = PlacesManager()
        self._menu = QMenu(self)
        # Rebuild on every opening so bookmarks added here or in another
        # file manager (GTK bookmarks, KDE places) show up immediately.
        self._menu.aboutToShow.connect(self.refresh_places)
        self._menu.installEventFilter(self)
        self.setMenu(self._menu)
        self.setup_menu()

    def eventFilter(self, obj, event):  # type: ignore[override]
        # Middle-click on a Places menu entry opens it in a new tab (like Dolphin).
        if (obj is self._menu and isinstance(event, QMouseEvent)
                and event.type() == QEvent.Type.MouseButtonRelease
                and event.button() == Qt.MouseButton.MiddleButton):
            action = self._menu.actionAt(event.position().toPoint())
            if action is not None:
                path = action.data()
                if isinstance(path, str) and path:
                    self._menu.close()
                    self.place_open_in_new_tab.emit(path)
                    return True
        return super().eventFilter(obj, event)

    def setup_menu(self):
        """(Re)fill the places menu with XDG directories and bookmarks."""
        menu = self._menu
        menu.clear()

        places = self.places_manager.get_all_places()

        # Track when we transition from builtin to bookmarks for separator
        added_separator = False
        has_bookmarks = False

        for place in places:
            if not place.builtin:
                has_bookmarks = True
                if not added_separator:
                    menu.addSeparator()
                    added_separator = True

            action = menu.addAction(_escape_mnemonic(place.name))
            if action is None:
                continue

            if place.icon:
                icon = QIcon.fromTheme(place.icon)
                if not icon.isNull():
                    action.setIcon(icon)

            action.setData(place.path)
            action.setToolTip(f"{place.path}\nMiddle-click to open in a new tab")
            action.triggered.connect(lambda _checked=False, p=place.path: self.place_selected.emit(p))

        if has_bookmarks:
            menu.addSeparator()
            manage = menu.addAction(
                QIcon.fromTheme("bookmarks-organize", QIcon.fromTheme("configure")),
                "Manage &Places…",
            )
            if manage is not None:
                manage.triggered.connect(self.open_manage_places)

    def open_manage_places(self):
        dlg = ManagePlacesDialog(self.places_manager, self.window())
        dlg.exec()
        dlg.deleteLater()
        self.refresh_places()

    def refresh_places(self):
        """Refresh the places menu (useful after adding/removing bookmarks)."""
        self.places_manager.clear_cache()
        self.setup_menu()
