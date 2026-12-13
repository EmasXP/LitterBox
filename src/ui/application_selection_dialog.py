"""
"Open With" dialog: pick an application for a file, optionally making it
the default for the file's type.

Recommended applications (those that declare the file's type) are listed
first, with the current default on top. "Show all applications" groups
every installed application by freedesktop category (like KDE's
KOpenWithDialog), typing filters the list, and "Browse…" picks any
executable binary from disk.
"""
import os
from typing import Dict, List, Optional, Tuple

from PyQt6.QtCore import QSize, Qt, pyqtSignal
from PyQt6.QtGui import QIcon, QPixmap
from PyQt6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QFileDialog,
                             QHBoxLayout, QLabel, QLineEdit, QListWidget,
                             QListWidgetItem, QPushButton, QStackedWidget,
                             QTreeWidget, QTreeWidgetItem, QVBoxLayout)

from core.application_manager import (DesktopApplication,
                                      get_application_manager)
from ui.style import ICON_SIZE_LIST, SPACING_LG, SPACING_MD, SPACING_SM

ICON_SIZE = 22

# Freedesktop main categories -> (display label, theme icon name).
_CATEGORY_META: Tuple[Tuple[str, str, str], ...] = (
    ("Development", "Development", "applications-development"),
    ("Education", "Education", "applications-education"),
    ("Game", "Games", "applications-games"),
    ("Graphics", "Graphics", "applications-graphics"),
    ("Network", "Internet", "applications-internet"),
    ("AudioVideo", "Multimedia", "applications-multimedia"),
    ("Audio", "Multimedia", "applications-multimedia"),
    ("Video", "Multimedia", "applications-multimedia"),
    ("Office", "Office", "applications-office"),
    ("Science", "Science", "applications-science"),
    ("Settings", "Settings", "preferences-system"),
    ("System", "System", "applications-system"),
    ("Utility", "Utilities", "applications-utilities"),
)
_CATEGORY_LOOKUP: Dict[str, Tuple[str, str]] = {
    key.lower(): (label, icon) for key, label, icon in _CATEGORY_META
}
_OTHER_CATEGORY = ("Other", "applications-other")


def primary_category_for_app(app: DesktopApplication) -> Tuple[str, str]:
    """Return ``(label, icon_name)`` for an application's primary category."""
    cats = getattr(app, 'categories', None) or ()
    for cat in cats:
        match = _CATEGORY_LOOKUP.get(str(cat).lower())
        if match is not None:
            return match
    return _OTHER_CATEGORY


def _app_icon(app: DesktopApplication) -> QIcon:
    name = getattr(app, 'icon', '') or ''
    if os.path.isabs(name) and os.path.exists(name):
        return QIcon(name)
    icon = QIcon.fromTheme(name) if name else QIcon()
    if icon.isNull():
        icon = QIcon.fromTheme("application-x-executable")
    if icon.isNull():
        # Reserve the icon's space so every row has the same height.
        blank = QPixmap(ICON_SIZE, ICON_SIZE)
        blank.fill(Qt.GlobalColor.transparent)
        icon = QIcon(blank)
    return icon


class ApplicationListItem(QListWidgetItem):
    """List row for one application."""

    def __init__(self, application: DesktopApplication, is_default: bool = False):
        super().__init__()
        self.application = application
        self.is_default = is_default
        self.setText(f"{application.name} (default)" if is_default else application.name)
        self.setIcon(_app_icon(application))
        tip = getattr(application, 'comment', '') or getattr(application, 'generic_name', '')
        if isinstance(tip, str) and tip:
            self.setToolTip(tip)
        self.setData(Qt.ItemDataRole.UserRole, application)
        self.setData(Qt.ItemDataRole.UserRole + 1, is_default)
        if is_default:
            font = self.font()
            font.setBold(True)
            self.setFont(font)


def _make_tree_app_item(application: DesktopApplication, is_default: bool = False) -> QTreeWidgetItem:
    label = f"{application.name} (default)" if is_default else application.name
    item = QTreeWidgetItem([label])
    item.setIcon(0, _app_icon(application))
    tip = getattr(application, 'comment', '') or getattr(application, 'generic_name', '')
    if isinstance(tip, str) and tip:
        item.setToolTip(0, tip)
    item.setData(0, Qt.ItemDataRole.UserRole, application)
    item.setData(0, Qt.ItemDataRole.UserRole + 1, is_default)
    if is_default:
        font = item.font(0)
        font.setBold(True)
        item.setFont(0, font)
    return item


class ApplicationSelectionDialog(QDialog):
    """Choose an application to open a file with."""

    application_selected = pyqtSignal(object)  # DesktopApplication
    default_changed = pyqtSignal(object)  # DesktopApplication

    def __init__(self, file_path: str, parent=None):
        super().__init__(parent)
        self.file_path = file_path
        self.app_manager = get_application_manager()
        self.applications: List[DesktopApplication] = []
        self.default_application: Optional[DesktopApplication] = None
        self._custom_applications: List[DesktopApplication] = []
        self.setup_ui()
        self.load_applications()

    def setup_ui(self):
        filename = os.path.basename(self.file_path)
        self.setWindowTitle(f"Open With — {filename}")
        self.setMinimumSize(440, 460)
        self.setModal(True)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(SPACING_LG, SPACING_LG, SPACING_LG, SPACING_LG)
        layout.setSpacing(SPACING_MD)

        mime = self.app_manager.get_mime_type(self.file_path)
        kind = self.app_manager.mime_comment(mime) if mime else ""
        header = QLabel(f"Choose an application to open “{filename}”"
                        + (f" ({kind})" if isinstance(kind, str) and kind else "") + ":")
        header.setWordWrap(True)
        header.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(header)

        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search applications")
        self.search_edit.setClearButtonEnabled(True)
        self.search_edit.setAccessibleName("Search applications")
        search_icon = QIcon.fromTheme("edit-find")
        if not search_icon.isNull():
            self.search_edit.addAction(search_icon, QLineEdit.ActionPosition.LeadingPosition)
        self.search_edit.textChanged.connect(self._apply_search)
        layout.addWidget(self.search_edit)

        self.view_stack = QStackedWidget()

        self.app_list = QListWidget()
        self.app_list.setAccessibleName("Recommended applications")
        self.app_list.setIconSize(QSize(ICON_SIZE, ICON_SIZE))
        self.app_list.itemDoubleClicked.connect(self.on_item_double_clicked)
        self.app_list.itemSelectionChanged.connect(self.on_selection_changed)
        self.view_stack.addWidget(self.app_list)

        self.category_tree = QTreeWidget()
        self.category_tree.setAccessibleName("All applications by category")
        self.category_tree.setHeaderHidden(True)
        self.category_tree.setAnimated(True)
        self.category_tree.setIconSize(QSize(ICON_SIZE, ICON_SIZE))
        self.category_tree.itemDoubleClicked.connect(self._on_tree_double_clicked)
        self.category_tree.itemSelectionChanged.connect(self.on_selection_changed)
        self.view_stack.addWidget(self.category_tree)

        layout.addWidget(self.view_stack, 1)
        header.setBuddy(self.app_list)

        options_row = QHBoxLayout()
        options_row.setSpacing(SPACING_SM)
        self.show_all_cb = QCheckBox("Show &all applications")
        self.show_all_cb.toggled.connect(lambda *_: self.load_applications())
        options_row.addWidget(self.show_all_cb)
        options_row.addStretch(1)
        self.browse_btn = QPushButton("&Browse…")
        browse_icon = QIcon.fromTheme("document-open")
        if not browse_icon.isNull():
            self.browse_btn.setIcon(browse_icon)
        self.browse_btn.setToolTip("Choose an executable program from disk")
        self.browse_btn.clicked.connect(self.browse_for_executable)
        options_row.addWidget(self.browse_btn)
        layout.addLayout(options_row)

        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        self.status_label.setStyleSheet("color: palette(placeholder-text);")
        self.status_label.hide()
        layout.addWidget(self.status_label)

        buttons = QDialogButtonBox()
        self.set_default_btn = QPushButton("Set as &Default")
        self.set_default_btn.setToolTip("Always open files of this type with the selected application")
        self.set_default_btn.setEnabled(False)
        self.set_default_btn.clicked.connect(self.set_as_default)
        buttons.addButton(self.set_default_btn, QDialogButtonBox.ButtonRole.ResetRole)
        self.open_btn = buttons.addButton("&Open", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        if self.open_btn is not None:
            self.open_btn.setDefault(True)
            self.open_btn.clicked.connect(self.open_with_selected)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self.search_edit.setFocus()

    def _showing_categories(self) -> bool:
        return self.show_all_cb.isChecked()

    def load_applications(self):
        """Fill the flat recommended list or the categorized all-apps tree."""
        self.default_application = self.app_manager.get_default_application(self.file_path)
        recommended = list(self.app_manager.get_ranked_applications_for_file(self.file_path))
        default_path = self.default_application.path if self.default_application else None

        if self._showing_categories():
            seen = {a.path for a in recommended}
            others = [a for a in self.app_manager.get_all_visible_applications() if a.path not in seen]
            self.applications = list(self._custom_applications) + recommended + others
            self._populate_category_tree(recommended, others, default_path)
            self.view_stack.setCurrentWidget(self.category_tree)
        else:
            self.applications = list(self._custom_applications) + recommended
            self._populate_flat_list(recommended, default_path)
            self.view_stack.setCurrentWidget(self.app_list)

        self._apply_search(self.search_edit.text())

    def _populate_flat_list(self, recommended: List[DesktopApplication], default_path: Optional[str]):
        self.app_list.clear()
        for app in self._custom_applications:
            self.app_list.addItem(ApplicationListItem(app))
        if self.default_application:
            self.app_list.addItem(ApplicationListItem(self.default_application, is_default=True))
        for app in recommended:
            if app.path != default_path:
                self.app_list.addItem(ApplicationListItem(app))
        if self.app_list.count() == 0:
            placeholder = QListWidgetItem("No applications found for this type. Try “Show all applications”.")
            placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
            self.app_list.addItem(placeholder)

    def _populate_category_tree(self, recommended: List[DesktopApplication],
                                others: List[DesktopApplication], default_path: Optional[str]):
        self.category_tree.clear()

        def add_group(title: str, icon_name: str, apps: List[Tuple[DesktopApplication, bool]],
                      expanded: bool = False) -> QTreeWidgetItem:
            group = QTreeWidgetItem([f"{title} ({len(apps)})"])
            group.setFlags(Qt.ItemFlag.ItemIsEnabled)
            icon = QIcon.fromTheme(icon_name)
            if not icon.isNull():
                group.setIcon(0, icon)
            font = group.font(0)
            font.setBold(True)
            group.setFont(0, font)
            for app, is_def in apps:
                group.addChild(_make_tree_app_item(app, is_default=is_def))
            self.category_tree.addTopLevelItem(group)
            group.setExpanded(expanded)
            return group

        if self._custom_applications:
            add_group("Custom", "application-x-executable",
                      [(a, False) for a in self._custom_applications], expanded=True)

        rec_entries: List[Tuple[DesktopApplication, bool]] = []
        if self.default_application:
            rec_entries.append((self.default_application, True))
        for app in recommended:
            if app.path != default_path:
                rec_entries.append((app, False))
        if rec_entries:
            add_group("Recommended", "favorites", rec_entries, expanded=True)

        grouped: Dict[str, Tuple[str, List[DesktopApplication]]] = {}
        for app in others:
            label, icon_name = primary_category_for_app(app)
            if label not in grouped:
                grouped[label] = (icon_name, [])
            grouped[label][1].append(app)

        ordered_labels = sorted(
            grouped.keys(),
            key=lambda lbl: (lbl == _OTHER_CATEGORY[0], lbl.lower()),
        )
        for label in ordered_labels:
            icon_name, apps = grouped[label]
            apps.sort(key=lambda a: a.name.lower())
            add_group(label, icon_name, [(a, False) for a in apps], expanded=False)

    def browse_for_executable(self):
        """Pick an arbitrary executable binary via a file dialog."""
        start_dir = "/usr/bin" if os.path.isdir("/usr/bin") else os.path.expanduser("~")
        chosen, _ = QFileDialog.getOpenFileName(self, "Choose Application", start_dir)
        if not chosen:
            return
        self.select_custom_executable(chosen)

    def select_custom_executable(self, executable_path: str) -> bool:
        """Add ``executable_path`` as an ad-hoc application and select it."""
        if not executable_path or not os.path.isfile(executable_path):
            self.status_label.setText(f"“{executable_path}” could not be found.")
            self.status_label.show()
            return False
        if not os.access(executable_path, os.X_OK):
            self.status_label.setText(f"“{os.path.basename(executable_path)}” is not executable.")
            self.status_label.show()
            return False

        app = DesktopApplication.from_executable(executable_path)
        self._custom_applications = [a for a in self._custom_applications if a.path != app.path]
        self._custom_applications.insert(0, app)
        self.status_label.setText(f"Selected custom executable: {executable_path}")
        self.status_label.show()
        self.search_edit.clear()
        self.load_applications()
        self._select_application_by_path(app.path)
        return True

    def _select_application_by_path(self, path: str):
        if self._showing_categories():
            for item in self._visible_tree_app_items():
                app = item.data(0, Qt.ItemDataRole.UserRole)
                if app is not None and app.path == path:
                    parent = item.parent()
                    if parent is not None:
                        parent.setExpanded(True)
                    self.category_tree.setCurrentItem(item)
                    return
        else:
            for row in range(self.app_list.count()):
                item = self.app_list.item(row)
                if item is None:
                    continue
                app = item.data(Qt.ItemDataRole.UserRole)
                if app is not None and app.path == path:
                    self.app_list.setCurrentRow(row)
                    return

    def _matches(self, text: str, app: Optional[DesktopApplication], needle: str) -> bool:
        if not needle:
            return True
        haystack = text.casefold()
        if app is not None:
            haystack += " " + str(getattr(app, 'generic_name', '') or '').casefold()
            haystack += " " + str(getattr(app, 'comment', '') or '').casefold()
        return needle in haystack

    def _apply_search(self, text: str):
        needle = text.strip().casefold()
        if self._showing_categories():
            self._apply_tree_search(needle)
        else:
            self._apply_list_search(needle)
        self.on_selection_changed()

    def _apply_list_search(self, needle: str):
        first_visible = None
        for row in range(self.app_list.count()):
            item = self.app_list.item(row)
            if item is None:
                continue
            app = item.data(Qt.ItemDataRole.UserRole)
            hidden = bool(needle) and not self._matches(item.text(), app, needle)
            item.setHidden(hidden)
            if not hidden and first_visible is None and item.flags() & Qt.ItemFlag.ItemIsSelectable:
                first_visible = row
        current = self.app_list.currentItem()
        if current is None or current.isHidden():
            if first_visible is not None:
                self.app_list.setCurrentRow(first_visible)
            else:
                self.app_list.setCurrentRow(-1)

    def _apply_tree_search(self, needle: str):
        first_visible: Optional[QTreeWidgetItem] = None
        for i in range(self.category_tree.topLevelItemCount()):
            group = self.category_tree.topLevelItem(i)
            if group is None:
                continue
            visible_children = 0
            for j in range(group.childCount()):
                child = group.child(j)
                if child is None:
                    continue
                app = child.data(0, Qt.ItemDataRole.UserRole)
                hidden = bool(needle) and not self._matches(child.text(0), app, needle)
                child.setHidden(hidden)
                if not hidden:
                    visible_children += 1
                    if first_visible is None:
                        first_visible = child
            group.setHidden(visible_children == 0)
            if needle and visible_children > 0:
                group.setExpanded(True)
        current = self.category_tree.currentItem()
        if (current is None or current.isHidden()
                or current.data(0, Qt.ItemDataRole.UserRole) is None
                or (current.parent() is not None and current.parent().isHidden())):
            if first_visible is not None:
                parent = first_visible.parent()
                if parent is not None:
                    parent.setExpanded(True)
                self.category_tree.setCurrentItem(first_visible)
            else:
                self.category_tree.setCurrentItem(None)

    def _visible_tree_app_items(self) -> List[QTreeWidgetItem]:
        items: List[QTreeWidgetItem] = []
        for i in range(self.category_tree.topLevelItemCount()):
            group = self.category_tree.topLevelItem(i)
            if group is None or group.isHidden():
                continue
            for j in range(group.childCount()):
                child = group.child(j)
                if child is not None and not child.isHidden():
                    items.append(child)
        return items

    def on_selection_changed(self):
        app = self.get_selected_application()
        is_default = bool(app and self.default_application and app.path == self.default_application.path)
        has_desktop_id = bool(app and (getattr(app, 'desktop_id', '') or str(getattr(app, 'path', '')).endswith('.desktop')))
        self.set_default_btn.setEnabled(app is not None and not is_default and has_desktop_id)
        if self.open_btn is not None:
            self.open_btn.setEnabled(app is not None)

    def on_item_double_clicked(self, item: QListWidgetItem):
        if item.flags() & Qt.ItemFlag.ItemIsSelectable:
            self.open_with_selected()

    def _on_tree_double_clicked(self, item: QTreeWidgetItem, _column: int):
        if item.data(0, Qt.ItemDataRole.UserRole) is not None:
            self.open_with_selected()

    def get_selected_application(self) -> Optional[DesktopApplication]:
        if self._showing_categories():
            item = self.category_tree.currentItem()
            if (item is not None and not item.isHidden()
                    and (item.parent() is None or not item.parent().isHidden())):
                return item.data(0, Qt.ItemDataRole.UserRole)
            return None
        item = self.app_list.currentItem()
        if item is not None and not item.isHidden() and item.flags() & Qt.ItemFlag.ItemIsSelectable:
            return item.data(Qt.ItemDataRole.UserRole)
        return None

    def keyPressEvent(self, a0):  # type: ignore[override]
        # Up/Down in the search field move through visible applications.
        if a0 is not None and self.search_edit.hasFocus() and a0.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            if self._showing_categories():
                items = self._visible_tree_app_items()
                if items:
                    cur = self.category_tree.currentItem()
                    idx = items.index(cur) if cur in items else -1
                    step = -1 if a0.key() == Qt.Key.Key_Up else 1
                    target = items[max(0, min(len(items) - 1, idx + step))]
                    parent = target.parent()
                    if parent is not None:
                        parent.setExpanded(True)
                    self.category_tree.setCurrentItem(target)
                return
            self.app_list.setFocus()
            self.app_list.keyPressEvent(a0)
            self.search_edit.setFocus()
            return
        super().keyPressEvent(a0)

    def open_with_selected(self):
        application = self.get_selected_application()
        if application:
            self.application_selected.emit(application)
            self.accept()

    def set_as_default(self):
        """Make the selected application the default for this file type."""
        application = self.get_selected_application()
        if not application:
            return
        desktop_id = getattr(application, 'desktop_id', '')
        if not desktop_id and str(getattr(application, 'path', '')).endswith('.desktop'):
            desktop_id = os.path.basename(application.path)
        if not desktop_id:
            return
        if self.app_manager.set_default_application_for_file(self.file_path, desktop_id):
            self.default_changed.emit(application)
            self.load_applications()
            self.status_label.setText(f"{application.name} is now the default for files of this type.")
        else:
            self.status_label.setText(f"{application.name} could not be set as the default application.")
        self.status_label.show()
