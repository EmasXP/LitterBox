"""Dialog shown when a copied or moved item already exists at the destination.

Decisions exposed (attributes after ``exec()``):
    decision  -- 'rename' | 'overwrite' | 'skip' | 'cancel'
    apply_all -- apply 'overwrite'/'skip' to all remaining conflicts
    new_name  -- the chosen name when decision == 'rename'

For folders "overwrite" means *merge*: the contents are combined and the
user is asked again about conflicting files inside.
"""
import os
from datetime import datetime
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (QCheckBox, QDialog, QFormLayout, QHBoxLayout,
                             QLabel, QLineEdit, QPushButton, QStyle,
                             QTabWidget, QVBoxLayout, QWidget)

from core.file_operations import FileOperations, validate_filename
from core.file_transfer import split_extension, suggest_rename


def _describe(path: Optional[Path]) -> str:
    """'12.3 KB, modified 2026-01-02 10:00' / '5 items, modified …'."""
    if path is None:
        return ""
    try:
        st = os.lstat(path)
    except OSError:
        return ""
    if os.path.isdir(path):
        try:
            with os.scandir(path) as it:
                count = sum(1 for _ in it)
            size = f"{count} item" + ("" if count == 1 else "s")
        except OSError:
            size = "folder"
    else:
        size = FileOperations.format_size(st.st_size)
    modified = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")
    return f"{size}, modified {modified}"


class ConflictDialog(QDialog):
    """Ask whether to rename, overwrite/merge, skip or cancel."""

    def __init__(self, filename: str, parent=None, source_path=None, existing_path=None):
        super().__init__(parent)
        self.decision: Optional[str] = None
        self.apply_all = False
        self.new_name: Optional[str] = None
        self._original_name = filename
        self._source_path = Path(source_path) if source_path else None
        self._existing_path = Path(existing_path) if existing_path else None

        self._src_is_dir = bool(self._source_path and self._source_path.is_dir())
        self._dst_is_dir = bool(self._existing_path and self._existing_path.is_dir())
        self._type_mismatch = bool(self._source_path and self._existing_path
                                   and self._src_is_dir != self._dst_is_dir)
        if self._type_mismatch:
            title = "Already Exists as a Folder" if self._dst_is_dir else "Already Exists as a File"
        elif self._dst_is_dir:
            title = "Folder Already Exists"
        else:
            title = "File Already Exists"
        self.setWindowTitle(title)
        self._build_ui(filename)

    # ----------------------------------------------------------------- UI
    def _build_ui(self, filename: str):
        layout = QVBoxLayout(self)
        kind = "folder" if self._dst_is_dir else "file"
        header = QLabel(f"A {kind} named “{filename}” already exists here.")
        header.setWordWrap(True)
        header.setTextFormat(Qt.TextFormat.PlainText)
        layout.addWidget(header)

        if self._type_mismatch:
            row = QHBoxLayout()
            icon = QLabel()
            style = self.style()
            if style is not None:
                warn = QIcon.fromTheme("dialog-warning",
                                       style.standardIcon(QStyle.StandardPixmap.SP_MessageBoxWarning))
                icon.setPixmap(warn.pixmap(16, 16))
            row.addWidget(icon, 0, Qt.AlignmentFlag.AlignTop)
            text = ("You are copying a folder, but a file with this name exists."
                    if self._src_is_dir else
                    "You are copying a file, but a folder with this name exists.")
            mismatch_label = QLabel(text + " It can only be renamed or skipped.")
            mismatch_label.setWordWrap(True)
            row.addWidget(mismatch_label, 1)
            layout.addLayout(row)

        if self._source_path and self._existing_path:
            details = QFormLayout()
            details.addRow("Existing:", self._muted(_describe(self._existing_path)))
            details.addRow("Replacement:", self._muted(_describe(self._source_path)))
            layout.addLayout(details)

        self.tabs = QTabWidget()
        layout.addWidget(self.tabs)

        # Rename tab
        rename_page = QWidget()
        r_layout = QVBoxLayout(rename_page)
        form_layout = QFormLayout()
        form_layout.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.ExpandingFieldsGrow)
        self.rename_edit = QLineEdit(self._suggest_initial_rename(filename))
        self.rename_edit.setAccessibleName("New name")
        form_layout.addRow("New name:", self.rename_edit)
        r_layout.addLayout(form_layout)
        self.name_conflict_warning = QLabel()
        self.name_conflict_warning.setWordWrap(True)
        self.name_conflict_warning.setStyleSheet(
            "QLabel { background-color: palette(alternate-base); color: palette(text);"
            " border: 1px solid palette(mid); border-radius: 4px; padding: 6px 8px; }")
        self.name_conflict_warning.setVisible(False)
        r_layout.addWidget(self.name_conflict_warning)
        r_layout.addStretch(1)
        self.tabs.addTab(rename_page, "Rename")

        # Overwrite / merge tab
        over_page = QWidget()
        o_layout = QVBoxLayout(over_page)
        if self._dst_is_dir and not self._type_mismatch:
            tab_label = "Merge"
            action_desc = ("Combine the contents of both folders. You will be asked "
                           "about files that exist in both.")
        else:
            tab_label = "Overwrite"
            action_desc = "Replace the existing file. Its current contents will be lost."
        desc = QLabel(action_desc)
        desc.setWordWrap(True)
        o_layout.addWidget(desc)
        o_layout.addStretch(1)
        self._overwrite_tab_index = self.tabs.addTab(over_page, tab_label)
        self._overwrite_tab_label = tab_label
        if self._type_mismatch:
            self.tabs.setTabEnabled(self._overwrite_tab_index, False)
            self.tabs.setTabToolTip(self._overwrite_tab_index,
                                    "A file and a folder cannot be merged.")

        self.apply_all_cb = QCheckBox("Do this for all remaining conflicts")
        self.apply_all_cb.setToolTip("Applies to Skip and to Overwrite/Merge.")
        layout.addWidget(self.apply_all_cb)

        btn_row = QHBoxLayout()
        self.cancel_btn = QPushButton("Cancel")
        self.cancel_btn.setToolTip("Stop the whole transfer")
        btn_row.addWidget(self.cancel_btn)
        btn_row.addStretch(1)
        self.skip_btn = QPushButton("Skip")
        self.ok_btn = QPushButton("Rename")
        self.ok_btn.setDefault(True)
        btn_row.addWidget(self.skip_btn)
        btn_row.addWidget(self.ok_btn)
        layout.addLayout(btn_row)

        self.tabs.setCurrentIndex(0)
        self._update_ok_state()
        self.ok_btn.clicked.connect(self._accept)
        self.skip_btn.clicked.connect(self._skip)
        self.cancel_btn.clicked.connect(self._cancel)
        self.tabs.currentChanged.connect(self._on_tab_changed)
        self.rename_edit.textChanged.connect(self._update_ok_state)

        self.resize(460, self.sizeHint().height())
        self.rename_edit.setFocus()
        stem, _ext = split_extension(self.rename_edit.text())
        if stem:
            self.rename_edit.setSelection(0, len(stem))

    @staticmethod
    def _muted(text: str) -> QLabel:
        label = QLabel(text)
        label.setStyleSheet("color: palette(placeholder-text);")
        return label

    def _suggest_initial_rename(self, filename: str) -> str:
        """First free "name (n).ext" in the destination folder."""
        if self._existing_path is not None:
            return suggest_rename(self._existing_path.parent / filename).name
        stem, ext = split_extension(filename)
        return f"{stem} (1){ext}" if stem else filename

    def _format_size(self, n: int) -> str:  # kept for API compatibility
        return FileOperations.format_size(n)

    # -------------------------------------------------------------- state
    def _current_mode(self) -> str:
        return 'rename' if self.tabs.currentIndex() == 0 else 'overwrite'

    def _show_warning(self, text: Optional[str]):
        self.name_conflict_warning.setText(text or "")
        self.name_conflict_warning.setVisible(bool(text))

    def _update_ok_state(self):
        if self._current_mode() != 'rename':
            self._show_warning(None)
            self.ok_btn.setEnabled(True)
            return
        txt = self.rename_edit.text().strip()
        enable = False
        if not txt or txt == self._original_name:
            self._show_warning(None)
        elif not self._is_valid_filename(txt):
            # SECURITY: never allow names that could escape the destination
            # (e.g. '../../etc/passwd').
            error = validate_filename(txt) or "Invalid filename: names cannot start with '~'."
            reason = error.replace("Invalid filename: ", "")
            self._show_warning(reason[:1].upper() + reason[1:])
        elif self._existing_path and (self._existing_path.parent / txt).exists():
            self._show_warning("This name already exists.")
        else:
            self._show_warning(None)
            enable = True
        self.ok_btn.setEnabled(enable)

    @staticmethod
    def _is_valid_filename(name: str) -> bool:
        """Reject names that could escape the destination directory."""
        return validate_filename(name) is None and not name.startswith('~')

    def _on_tab_changed(self, _index: int):
        self.ok_btn.setText("Rename" if self._current_mode() == 'rename' else self._overwrite_tab_label)
        self._update_ok_state()

    # ------------------------------------------------------------ results
    def _accept(self):
        if self._current_mode() == 'rename':
            name = self.rename_edit.text().strip()
            if not self._is_valid_filename(name):
                return  # defence in depth
            self.decision = 'rename'
            self.new_name = name
        else:
            self.decision = 'overwrite'
            self.apply_all = self.apply_all_cb.isChecked()
        self.accept()

    def _cancel(self):
        self.decision = 'cancel'
        super().reject()

    def _skip(self):
        self.decision = 'skip'
        self.apply_all = self.apply_all_cb.isChecked()
        self.accept()

    def reject(self):
        """Esc or closing the window cancels the transfer, like Cancel."""
        if self.decision is None:
            self.decision = 'cancel'
        super().reject()
