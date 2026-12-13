"""
Properties dialog for files and folders.

General tab: type, location, size (computed in the background for
folders), dates, owner, link target and the default application.
Permissions tab: read/write/execute for owner, group and others. Special
bits (setuid, setgid, sticky) are preserved when permissions are changed.
"""
import grp
import os
import pwd
import stat
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from PyQt6.QtCore import QMimeDatabase, QObject, Qt, pyqtSignal
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (QCheckBox, QComboBox, QDialog, QDialogButtonBox,
                             QFileIconProvider, QFormLayout, QGridLayout,
                             QGroupBox, QHBoxLayout, QLabel, QMessageBox,
                             QPushButton, QSizePolicy, QSpacerItem, QTabWidget,
                             QVBoxLayout, QWidget)

from core.application_manager import (DesktopApplication,
                                      get_application_manager)
from core.file_operations import FileOperations
from ui.style import SPACING_LG, SPACING_MD, SPACING_SM


def _plural(n: int, word: str) -> str:
    return f"{n:,} {word}" + ("" if n == 1 else "s")


class FolderSizeWorker(QObject):
    """Computes a folder's total size and file count with progress updates.

    Signals carry Python ints (``object``): sizes above 2 GiB overflow a
    C++ int. Stays on the folder's file system (like ``du -x``) so that
    e.g. "/" does not wander into /proc or network mounts.
    """
    progress = pyqtSignal(object)  # cumulative bytes
    done = pyqtSignal(object)  # final bytes
    file_count_progress = pyqtSignal(int)
    file_count_done = pyqtSignal(int)
    folder_count_done = pyqtSignal(int)

    def __init__(self, path: str):
        super().__init__()
        self.path = path
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        total = files = folders = 0
        last_emit = 0.0
        try:
            root_dev = os.lstat(self.path).st_dev
        except OSError:
            root_dev = None
        stack = [self.path]
        while stack and not self._stop:
            current = stack.pop()
            try:
                with os.scandir(current) as it:
                    for entry in it:
                        if self._stop:
                            break
                        try:
                            st = entry.stat(follow_symlinks=False)
                        except OSError:
                            continue
                        if stat.S_ISDIR(st.st_mode):
                            folders += 1
                            if root_dev is None or st.st_dev == root_dev:
                                stack.append(entry.path)
                        elif not stat.S_ISLNK(st.st_mode):
                            total += st.st_size
                            files += 1
                        now = time.monotonic()
                        if now - last_emit >= 0.05:
                            last_emit = now
                            self.progress.emit(total)
                            self.file_count_progress.emit(files)
            except OSError:
                continue
        self.done.emit(total)
        self.folder_count_done.emit(folders)  # before file_count_done, which finalises the label
        self.file_count_done.emit(files)


class PropertiesDialog(QDialog):
    """Shows and edits the properties of one file or folder."""

    def __init__(self, file_path, parent=None):
        super().__init__(parent)
        self.file_path = str(file_path)
        self.file_info = FileOperations.get_file_info(self.file_path)
        self.app_manager = get_application_manager()
        self.available_applications: List[DesktopApplication] = []
        self.default_application: Optional[DesktopApplication] = None
        self.folder_size_worker: Optional[FolderSizeWorker] = None
        self._size_thread: Optional[threading.Thread] = None
        self._last_folder_size = 0
        self._last_file_count = 0
        self._folder_count: Optional[int] = None
        self.size_value_label: Optional[QLabel] = None
        self.file_count_label: Optional[QLabel] = None
        self.setModal(True)

        if not self.file_info:
            self._build_error_ui()
            return
        if self.file_info.get('is_file'):
            self.file_info['mime_type'] = self.app_manager.get_mime_type(self.file_path)
        elif self.file_info.get('is_dir'):
            self.file_info['mime_type'] = 'inode/directory'
        else:
            self.file_info['mime_type'] = ''
        self.setup_ui()
        self.load_data()

    # ------------------------------------------------------------- layout
    def _build_error_ui(self):
        self.setWindowTitle("Properties")
        layout = QVBoxLayout(self)
        label = QLabel(f"“{os.path.basename(self.file_path)}” could not be read. "
                       "It may have been moved or deleted.")
        label.setWordWrap(True)
        layout.addWidget(label)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def setup_ui(self):
        self.setWindowTitle(f"Properties — {self.file_info['name']}")
        self.setMinimumSize(440, 520)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(SPACING_LG, SPACING_LG, SPACING_LG, SPACING_LG)
        layout.setSpacing(SPACING_MD)
        self.tab_widget = QTabWidget()
        layout.addWidget(self.tab_widget)
        self.create_general_tab(self.tab_widget)
        self.create_permissions_tab(self.tab_widget)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        close_btn = buttons.button(QDialogButtonBox.StandardButton.Close)
        if close_btn is not None:
            close_btn.setDefault(True)
        layout.addWidget(buttons)

    def _style_form(self, form: QFormLayout) -> None:
        form.setLabelAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        form.setFormAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop)
        form.setHorizontalSpacing(SPACING_MD)
        form.setVerticalSpacing(SPACING_SM)
        form.setContentsMargins(SPACING_MD, SPACING_MD, SPACING_MD, SPACING_MD)

    @staticmethod
    def _value_label(text: str) -> QLabel:
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        label.setWordWrap(True)
        return label

    def _type_text(self) -> str:
        info = self.file_info
        if info.get('is_broken_link'):
            return "Broken link"
        if info['is_dir']:
            kind = "Folder"
        else:
            mime = info.get('mime_type') or ''
            kind = self.app_manager.mime_comment(mime) if mime else ""
            if not isinstance(kind, str) or not kind:
                kind = "File"
        return f"Link to {kind.lower()}" if info.get('is_symlink') else kind

    def _item_icon(self) -> QIcon:
        """Themed icon for this file or folder (48px header)."""
        info = self.file_info
        if info.get('is_dir'):
            for name in ('folder', 'inode-directory'):
                icon = QIcon.fromTheme(name)
                if not icon.isNull():
                    return icon
            return QFileIconProvider().icon(QFileIconProvider.IconType.Folder)
        mime = info.get('mime_type') or ''
        candidates = []
        if mime:
            candidates.append(mime.replace('/', '-'))
            try:
                generic = QMimeDatabase().mimeTypeForName(mime).genericIconName()
                if generic:
                    candidates.append(generic)
            except Exception:
                pass
            major = mime.split('/', 1)[0]
            candidates.append({
                'text': 'text-x-generic', 'image': 'image-x-generic',
                'audio': 'audio-x-generic', 'video': 'video-x-generic',
            }.get(major, 'application-octet-stream'))
        candidates.append('text-x-generic')
        for name in candidates:
            icon = QIcon.fromTheme(name)
            if not icon.isNull():
                return icon
        return QFileIconProvider().icon(QFileIconProvider.IconType.File)

    def create_general_tab(self, tab_widget):
        general_widget = QWidget()
        layout = QVBoxLayout(general_widget)
        layout.setContentsMargins(SPACING_MD, SPACING_MD, SPACING_MD, SPACING_MD)
        layout.setSpacing(SPACING_MD)
        info = self.file_info

        # KDE KPropertiesDialog-style header: large icon + name + type subtitle.
        header_row = QHBoxLayout()
        header_row.setSpacing(SPACING_MD)
        self.icon_label = QLabel()
        self.icon_label.setFixedSize(48, 48)
        self.icon_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        pixmap = self._item_icon().pixmap(48, 48)
        if not pixmap.isNull():
            self.icon_label.setPixmap(pixmap)
        header_row.addWidget(self.icon_label, 0, Qt.AlignmentFlag.AlignVCenter)
        title_box = QVBoxLayout()
        title_box.setSpacing(2)
        name_heading = self._value_label(info['name'])
        heading_font = name_heading.font()
        heading_font.setBold(True)
        heading_font.setPointSize(max(heading_font.pointSize() + 1, 10))
        name_heading.setFont(heading_font)
        title_box.addWidget(name_heading)
        subtitle = QLabel(self._type_text())
        subtitle.setStyleSheet("color: palette(placeholder-text);")
        subtitle.setTextFormat(Qt.TextFormat.PlainText)
        title_box.addWidget(subtitle)
        header_row.addLayout(title_box, 1)
        layout.addLayout(header_row)

        info_group = QGroupBox("Information")
        form = QFormLayout(info_group)
        self._style_form(form)
        form.addRow("Name:", self._value_label(info['name']))
        type_label = self._value_label(self._type_text())
        if info.get('mime_type'):
            type_label.setToolTip(info['mime_type'])
        form.addRow("Type:", type_label)
        if info.get('mime_type') and not info['is_dir']:
            form.addRow("MIME type:", self._value_label(info['mime_type']))
        form.addRow("Location:", self._value_label(str(Path(self.file_path).parent)))
        if info.get('is_symlink'):
            try:
                target = os.readlink(self.file_path)
            except OSError:
                target = "?"
            form.addRow("Link target:", self._value_label(target))

        if info['is_dir']:
            self.size_value_label = self._value_label("Calculating…")
            form.addRow("Size:", self.size_value_label)
            self.file_count_label = self._value_label("Calculating…")
            form.addRow("Contains:", self.file_count_label)
            self.start_folder_size_calculation()
        else:
            size = info['size']
            text = FileOperations.format_size(size)
            if size >= 1024:
                text += f" ({size:,} bytes)"
            self.size_value_label = self._value_label(text)
            form.addRow("Size:", self.size_value_label)

        form.addRow("Modified:", self._value_label(info['modified'].strftime("%Y-%m-%d %H:%M:%S")))
        try:
            st = os.lstat(self.file_path)
            birth = getattr(st, 'st_birthtime', None)
            if birth:
                form.addRow("Created:", self._value_label(
                    datetime.fromtimestamp(birth).strftime("%Y-%m-%d %H:%M:%S")))
            form.addRow("Accessed:", self._value_label(
                datetime.fromtimestamp(st.st_atime).strftime("%Y-%m-%d %H:%M:%S")))
            form.addRow("Owner:", self._value_label(f"{self._user_name(st.st_uid)}, group "
                                                    f"{self._group_name(st.st_gid)}"))
        except OSError:
            pass
        layout.addWidget(info_group)

        if info['is_file']:
            open_with_group = QGroupBox("Open With")
            outer = QVBoxLayout(open_with_group)
            outer.setContentsMargins(0, 0, 0, 0)
            outer.setSpacing(SPACING_SM)
            form_widget = QWidget()
            ow_form = QFormLayout(form_widget)
            self._style_form(ow_form)
            self.open_with_combo = QComboBox()
            self.open_with_combo.currentIndexChanged.connect(self.on_application_changed)
            ow_form.addRow("Default application:", self.open_with_combo)
            outer.addWidget(form_widget)
            row = QHBoxLayout()
            row.setContentsMargins(SPACING_MD, 0, SPACING_MD, SPACING_MD)
            row.setSpacing(SPACING_SM)
            self.other_app_btn = QPushButton("&Other…")
            self.other_app_btn.setToolTip("Choose from all installed applications")
            self.other_app_btn.clicked.connect(self._choose_other_application)
            row.addWidget(self.other_app_btn)
            row.addStretch()
            self.apply_app_btn = QPushButton("Set as Default")
            self.apply_app_btn.setEnabled(False)
            self.apply_app_btn.clicked.connect(self.apply_changes)
            row.addWidget(self.apply_app_btn)
            outer.addLayout(row)
            self.populate_open_with_applications()
            layout.addWidget(open_with_group)

        layout.addItem(QSpacerItem(20, 40, QSizePolicy.Policy.Minimum, QSizePolicy.Policy.Expanding))
        tab_widget.addTab(general_widget, "&General")

    @staticmethod
    def _user_name(uid: int) -> str:
        try:
            return pwd.getpwuid(uid).pw_name
        except KeyError:
            return str(uid)

    @staticmethod
    def _group_name(gid: int) -> str:
        try:
            return grp.getgrgid(gid).gr_name
        except KeyError:
            return str(gid)

    # --------------------------------------------------------- folder size
    def start_folder_size_calculation(self):
        if not self.file_info.get('is_dir') or self._size_thread is not None:
            return
        worker = FolderSizeWorker(self.file_path)
        worker.progress.connect(self.on_folder_size_progress)
        worker.done.connect(self.on_folder_size_done)
        worker.file_count_progress.connect(self.on_file_count_progress)
        worker.folder_count_done.connect(self._on_folder_count_done)
        worker.file_count_done.connect(self.on_file_count_done)
        self.folder_size_worker = worker
        # A daemon thread never blocks closing the dialog or quitting, even
        # if a slow network folder keeps it busy; results arriving after the
        # dialog is gone are simply dropped.
        self._size_thread = threading.Thread(target=worker.run, daemon=True,
                                             name="litterbox-folder-size")
        self._size_thread.start()

    def stop_folder_size_calculation(self):
        if self.folder_size_worker is not None:
            self.folder_size_worker.stop()

    def on_folder_size_progress(self, total_bytes):
        self._last_folder_size = total_bytes
        if self.size_value_label:
            self.size_value_label.setText(FileOperations.format_size(total_bytes) + " …")

    def on_folder_size_done(self, final_bytes):
        self._last_folder_size = final_bytes
        if self.size_value_label:
            text = FileOperations.format_size(final_bytes)
            if final_bytes >= 1024:
                text += f" ({final_bytes:,} bytes)"
            self.size_value_label.setText(text)

    def on_file_count_progress(self, count: int):
        self._last_file_count = count
        if self.file_count_label:
            self.file_count_label.setText(_plural(count, "file") + " …")

    def _on_folder_count_done(self, folders: int):
        self._folder_count = folders

    def on_file_count_done(self, final_count: int):
        self._last_file_count = final_count
        if self.file_count_label:
            text = _plural(final_count, "file")
            if self._folder_count:
                text += ", " + _plural(self._folder_count, "folder")
            self.file_count_label.setText(text)

    @staticmethod
    def _format_permissions(info: dict) -> str:
        symbolic = info.get('permissions', '')
        mode = info.get('mode')
        if isinstance(mode, int):
            return f"{symbolic} ({stat.S_IMODE(mode):04o})"
        return symbolic

    def _can_edit_permissions(self) -> tuple[bool, Optional[str]]:
        """True if the current user can chmod this path; else (False, owner_name)."""
        try:
            st = os.stat(self.file_path)
        except OSError:
            return False, None
        euid = os.geteuid()
        if euid == 0 or st.st_uid == euid:
            return True, None
        return False, self._user_name(st.st_uid)

    # --------------------------------------------------------- permissions
    def create_permissions_tab(self, tab_widget):
        widget = QWidget()
        layout = QVBoxLayout(widget)
        layout.setContentsMargins(SPACING_MD, SPACING_MD, SPACING_MD, SPACING_MD)
        layout.setSpacing(SPACING_MD)

        current = QGroupBox("Current Permissions")
        current_form = QFormLayout(current)
        self._style_form(current_form)
        self.permissions_label = self._value_label(self._format_permissions(self.file_info))
        current_form.addRow("Permissions:", self.permissions_label)
        layout.addWidget(current)

        can_edit, owner_name = self._can_edit_permissions()
        self._can_chmod = can_edit

        group = QGroupBox("Edit Permissions")
        grid = QGridLayout(group)
        for col, title in enumerate(("Read", "Write", "Execute" if not self.file_info['is_dir'] else "Enter"), 1):
            grid.addWidget(QLabel(title), 0, col)
        self._perm_boxes = {}
        for row, (who, label) in enumerate((("owner", "Owner:"), ("group", "Group:"), ("other", "Others:")), 1):
            grid.addWidget(QLabel(label), row, 0)
            for col, what in enumerate(("read", "write", "execute"), 1):
                cb = QCheckBox()
                cb.setAccessibleName(f"{label.rstrip(':')} {what}")
                cb.setEnabled(can_edit)
                grid.addWidget(cb, row, col)
                setattr(self, f"{who}_{what}_cb", cb)
                self._perm_boxes[(who, what)] = cb
                cb.toggled.connect(self._update_permission_button)
        layout.addWidget(group)

        self.apply_perm_btn = QPushButton("&Apply Permissions")
        self.apply_perm_btn.setEnabled(False)
        self.apply_perm_btn.clicked.connect(self.apply_permissions)
        row = QHBoxLayout()
        row.addStretch()
        row.addWidget(self.apply_perm_btn)
        layout.addLayout(row)

        if not can_edit and owner_name:
            owner_note = QLabel(f"Only the owner (“{owner_name}”) can change permissions.")
            owner_note.setWordWrap(True)
            owner_note.setStyleSheet("color: palette(placeholder-text);")
            layout.addWidget(owner_note)

        if self.file_info.get('is_symlink'):
            note = QLabel("Permissions of symbolic links cannot be changed; "
                          "these are the permissions of the link target.")
            note.setWordWrap(True)
            layout.addWidget(note)
        layout.addStretch()
        tab_widget.addTab(widget, "&Permissions")

    _BITS = {
        ("owner", "read"): stat.S_IRUSR, ("owner", "write"): stat.S_IWUSR, ("owner", "execute"): stat.S_IXUSR,
        ("group", "read"): stat.S_IRGRP, ("group", "write"): stat.S_IWGRP, ("group", "execute"): stat.S_IXGRP,
        ("other", "read"): stat.S_IROTH, ("other", "write"): stat.S_IWOTH, ("other", "execute"): stat.S_IXOTH,
    }

    def load_data(self):
        if not hasattr(self, '_perm_boxes'):
            return
        for (who, what), cb in self._perm_boxes.items():
            cb.blockSignals(True)
            cb.setChecked(bool(self.file_info.get(f"{who}_{what}")))
            cb.blockSignals(False)
        self._update_permission_button()

    def _selected_mode_bits(self) -> int:
        mode = 0
        for key, cb in self._perm_boxes.items():
            if cb.isChecked():
                mode |= self._BITS[key]
        return mode

    def _current_mode(self) -> Optional[int]:
        try:
            return os.stat(self.file_path).st_mode
        except OSError:
            return None

    def _update_permission_button(self, *_):
        if not getattr(self, '_can_chmod', True):
            self.apply_perm_btn.setEnabled(False)
            return
        current = self._current_mode()
        changed = current is not None and (current & 0o777) != self._selected_mode_bits()
        self.apply_perm_btn.setEnabled(changed)

    def apply_permissions(self):
        """chmod to the checked bits, keeping setuid/setgid/sticky."""
        current = self._current_mode()
        if current is None:
            QMessageBox.warning(self, "Could Not Change Permissions",
                                f"“{os.path.basename(self.file_path)}” no longer exists.")
            return
        mode = (stat.S_IMODE(current) & 0o7000) | self._selected_mode_bits()
        try:
            os.chmod(self.file_path, mode)
        except OSError as e:
            QMessageBox.warning(self, "Could Not Change Permissions",
                                f"The permissions of “{os.path.basename(self.file_path)}” "
                                f"could not be changed.\n\n{e.strerror or e}")
            return
        refreshed = FileOperations.get_file_info(self.file_path)
        if refreshed:
            refreshed['mime_type'] = self.file_info.get('mime_type')
            self.file_info = refreshed
            self.permissions_label.setText(self._format_permissions(refreshed))
        self.load_data()

    # ----------------------------------------------------- default app
    def populate_open_with_applications(self):
        if not self.file_info.get('is_file'):
            return
        self.open_with_combo.blockSignals(True)
        self.open_with_combo.clear()
        self.default_application = self.app_manager.get_default_application(self.file_path)
        self.available_applications = list(self.app_manager.get_ranked_applications_for_file(self.file_path))
        if self.default_application:
            self.open_with_combo.addItem(f"{self.default_application.name} (default)",
                                         self.default_application)
        for app in self.available_applications:
            if not self.default_application or app.path != self.default_application.path:
                self.open_with_combo.addItem(app.name, app)
        if self.open_with_combo.count() == 0:
            self.open_with_combo.addItem("No applications available")
            self.open_with_combo.setEnabled(False)
        self.open_with_combo.blockSignals(False)
        self.on_application_changed()

    def on_application_changed(self, *_):
        if not hasattr(self, 'apply_app_btn'):
            return
        selected = self.get_selected_application()
        is_default = (selected is not None and self.default_application is not None
                      and selected.path == self.default_application.path)
        self.apply_app_btn.setEnabled(selected is not None and not is_default)

    def get_selected_application(self) -> Optional[DesktopApplication]:
        if not self.file_info.get('is_file') or not hasattr(self, 'open_with_combo'):
            return None
        app = self.open_with_combo.currentData()
        return app if app is not None and not isinstance(app, str) else None

    def _choose_other_application(self):
        """Open the full ApplicationSelectionDialog to pick/set another default."""
        from ui.application_selection_dialog import ApplicationSelectionDialog
        dlg = ApplicationSelectionDialog(self.file_path, self)
        dlg.default_changed.connect(lambda _app: self.populate_open_with_applications())
        dlg.application_selected.connect(self._on_other_application_picked)
        dlg.exec()
        dlg.deleteLater()

    def _on_other_application_picked(self, app: DesktopApplication):
        desktop_id = getattr(app, 'desktop_id', '')
        if desktop_id:
            if self.app_manager.set_default_application_for_file(self.file_path, desktop_id):
                self.populate_open_with_applications()

    def apply_changes(self):
        if not self.file_info.get('is_file'):
            return
        selected_app = self.get_selected_application()
        if not selected_app:
            return
        desktop_id = getattr(selected_app, 'desktop_id', '') or os.path.basename(selected_app.path)
        if self.app_manager.set_default_application_for_file(self.file_path, desktop_id):
            self.populate_open_with_applications()
        else:
            QMessageBox.warning(self, "Could Not Change Default Application",
                                f"“{selected_app.name}” could not be set as the default application.")

    # -------------------------------------------------------- lifecycle
    def done(self, a0):  # type: ignore[override]
        # Called for accept(), reject(), Esc and the close button alike.
        self.stop_folder_size_calculation()
        super().done(a0)

    def closeEvent(self, a0):  # type: ignore[override]
        self.stop_folder_size_calculation()
        super().closeEvent(a0)
