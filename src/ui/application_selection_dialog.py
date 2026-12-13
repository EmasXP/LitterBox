"""
"Open With" dialog: pick an application for a file, optionally making it
the default for the file's type.

Recommended applications (those that declare the file's type) are listed
first, with the current default on top. "Show all applications" lists
every installed application, and typing filters the list.
"""
import os
from typing import List, Optional

from PyQt6.QtCore import QSize, Qt, pyqtSignal
from PyQt6.QtGui import QIcon, QPixmap
from PyQt6.QtWidgets import (QCheckBox, QDialog, QDialogButtonBox, QLabel,
                             QLineEdit, QListWidget, QListWidgetItem,
                             QPushButton, QVBoxLayout)

from core.application_manager import (DesktopApplication,
                                      get_application_manager)

ICON_SIZE = 22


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
        self.setup_ui()
        self.load_applications()

    def setup_ui(self):
        filename = os.path.basename(self.file_path)
        self.setWindowTitle(f"Open With — {filename}")
        self.setMinimumSize(420, 420)
        self.setModal(True)
        layout = QVBoxLayout(self)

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
        self.search_edit.textChanged.connect(self._apply_search)
        layout.addWidget(self.search_edit)

        self.app_list = QListWidget()
        self.app_list.setAccessibleName("Applications")
        self.app_list.setIconSize(QSize(ICON_SIZE, ICON_SIZE))
        self.app_list.itemDoubleClicked.connect(self.on_item_double_clicked)
        self.app_list.itemSelectionChanged.connect(self.on_selection_changed)
        layout.addWidget(self.app_list)
        header.setBuddy(self.app_list)

        self.show_all_cb = QCheckBox("Show &all applications")
        self.show_all_cb.toggled.connect(lambda *_: self.load_applications())
        layout.addWidget(self.show_all_cb)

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

    def load_applications(self):
        """Fill the list (recommended or all applications)."""
        self.default_application = self.app_manager.get_default_application(self.file_path)
        recommended = list(self.app_manager.get_ranked_applications_for_file(self.file_path))
        if self.show_all_cb.isChecked():
            seen = {a.path for a in recommended}
            others = [a for a in self.app_manager.get_all_visible_applications() if a.path not in seen]
            self.applications = recommended + others
        else:
            self.applications = recommended

        self.app_list.clear()
        default_path = self.default_application.path if self.default_application else None
        if self.default_application:
            self.app_list.addItem(ApplicationListItem(self.default_application, is_default=True))
        for app in self.applications:
            if app.path != default_path:
                self.app_list.addItem(ApplicationListItem(app))
        if self.app_list.count() == 0:
            placeholder = QListWidgetItem("No applications found for this type. Try “Show all applications”.")
            placeholder.setFlags(Qt.ItemFlag.NoItemFlags)
            self.app_list.addItem(placeholder)
        self._apply_search(self.search_edit.text())

    def _apply_search(self, text: str):
        needle = text.strip().casefold()
        first_visible = None
        for row in range(self.app_list.count()):
            item = self.app_list.item(row)
            if item is None:
                continue
            app = item.data(Qt.ItemDataRole.UserRole)
            haystack = item.text().casefold()
            if app is not None:
                haystack += " " + str(getattr(app, 'generic_name', '') or '').casefold()
            hidden = bool(needle) and needle not in haystack
            item.setHidden(hidden)
            if not hidden and first_visible is None and item.flags() & Qt.ItemFlag.ItemIsSelectable:
                first_visible = row
        current = self.app_list.currentItem()
        if current is None or current.isHidden():
            if first_visible is not None:
                self.app_list.setCurrentRow(first_visible)
            else:
                self.app_list.setCurrentRow(-1)
        self.on_selection_changed()

    def on_selection_changed(self):
        app = self.get_selected_application()
        is_default = bool(app and self.default_application and app.path == self.default_application.path)
        self.set_default_btn.setEnabled(app is not None and not is_default)
        if self.open_btn is not None:
            self.open_btn.setEnabled(app is not None)

    def on_item_double_clicked(self, item: QListWidgetItem):
        if item.flags() & Qt.ItemFlag.ItemIsSelectable:
            self.open_with_selected()

    def get_selected_application(self) -> Optional[DesktopApplication]:
        item = self.app_list.currentItem()
        if item is not None and not item.isHidden() and item.flags() & Qt.ItemFlag.ItemIsSelectable:
            return item.data(Qt.ItemDataRole.UserRole)
        return None

    def keyPressEvent(self, a0):  # type: ignore[override]
        # Up/Down in the search field move through the list.
        if a0 is not None and self.search_edit.hasFocus() and a0.key() in (Qt.Key.Key_Up, Qt.Key.Key_Down):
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
        desktop_id = getattr(application, 'desktop_id', '') or os.path.basename(application.path)
        if self.app_manager.set_default_application_for_file(self.file_path, desktop_id):
            self.default_changed.emit(application)
            self.load_applications()
            self.status_label.setText(f"{application.name} is now the default for files of this type.")
        else:
            self.status_label.setText(f"{application.name} could not be set as the default application.")
        self.status_label.show()
