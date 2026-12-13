"""Dialogs that ask for a file or folder name, with live validation.

Used for Rename, New Folder and New File. The OK button is disabled while
the name is invalid and the reason is shown under the field, instead of
reporting an error after the dialog has closed.

Rename pre-selects the base name only, so typing replaces the name but
keeps the extension:

  hello.txt             -> "hello"
  hello.tar.gz          -> "hello"
  Makefile              -> whole name
  .bashrc               -> whole name (hidden file without further dots)
  .config.json          -> ".config"
"""
from __future__ import annotations

import os
from typing import Optional

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QIcon
from PyQt6.QtWidgets import (QDialog, QDialogButtonBox, QHBoxLayout, QLabel,
                             QLineEdit, QVBoxLayout, QWidget)

from core.file_operations import validate_filename
from ui.style import SPACING_LG, SPACING_MD, SPACING_SM


def _selection_span(filename: str) -> tuple[int, int]:
    """(start, length) of the part of ``filename`` to pre-select."""
    if not filename:
        return 0, 0
    search_from = 1 if filename.startswith('.') else 0
    dot_index = filename.find('.', search_from)
    if dot_index == -1:
        return 0, len(filename)
    return 0, dot_index


class NameDialog(QDialog):
    """Ask for a name for an item in ``directory``."""

    def __init__(self, title: str, prompt: str, directory: str, initial: str = "",
                 accept_text: str = "OK", original_name: Optional[str] = None,
                 select_base_name: bool = False, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self._directory = directory
        self._original_name = original_name

        layout = QVBoxLayout(self)
        layout.setContentsMargins(SPACING_LG, SPACING_LG, SPACING_LG, SPACING_LG)
        layout.setSpacing(SPACING_MD)
        prompt_label = QLabel(prompt)
        prompt_label.setWordWrap(True)
        layout.addWidget(prompt_label)

        self.line_edit = QLineEdit(initial)
        self.line_edit.setAccessibleName(prompt)
        prompt_label.setBuddy(self.line_edit)
        layout.addWidget(self.line_edit)

        self._message_row = QWidget()
        msg_layout = QHBoxLayout(self._message_row)
        msg_layout.setContentsMargins(0, 0, 0, 0)
        msg_layout.setSpacing(SPACING_SM)
        self._message_icon = QLabel()
        self._message_icon.setFixedSize(16, 16)
        msg_layout.addWidget(self._message_icon, 0, Qt.AlignmentFlag.AlignTop)
        self.message_label = QLabel()
        self.message_label.setWordWrap(True)
        msg_layout.addWidget(self.message_label, 1)
        self._message_row.hide()
        layout.addWidget(self._message_row)

        self.buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        ok = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        if ok is not None:
            ok.setText(accept_text)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout.addWidget(self.buttons)

        self.line_edit.textChanged.connect(self._validate)
        self.resize(420, self.sizeHint().height())
        self.line_edit.setFocus(Qt.FocusReason.ActiveWindowFocusReason)
        if select_base_name:
            start, length = _selection_span(initial)
            if length:
                self.line_edit.setSelection(start, length)
        else:
            self.line_edit.selectAll()
        self._validate()

    @property
    def new_name(self) -> str:
        return self.line_edit.text().strip()

    def validation_error(self) -> Optional[str]:
        """Why the current name cannot be used, or None."""
        name = self.new_name
        if not name:
            return ""  # nothing to complain about yet, but not acceptable
        error = validate_filename(name)
        if error:
            reason = error.replace("Invalid filename: ", "")
            return reason[:1].upper() + reason[1:]
        if name == self._original_name:
            return None
        if os.path.lexists(os.path.join(self._directory, name)):
            # A case-only rename of the item itself is fine on
            # case-insensitive file systems.
            if not (self._original_name and name.lower() == self._original_name.lower()):
                kind = "folder" if os.path.isdir(os.path.join(self._directory, name)) else "file"
                return f"A {kind} with this name already exists."
        if name.startswith('.') and not (self._original_name or "").startswith('.'):
            return "Names starting with a dot are hidden."  # warning only
        return None

    def _validate(self):
        error = self.validation_error()
        warning_only = error == "Names starting with a dot are hidden."
        ok = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        if ok is not None:
            ok.setEnabled(error is None or warning_only)
        self.message_label.setText(error or "")
        if error:
            icon_name = "dialog-information" if warning_only else "dialog-error"
            icon = QIcon.fromTheme(icon_name)
            pm = icon.pixmap(16, 16) if not icon.isNull() else None
            if pm is not None and not pm.isNull():
                self._message_icon.setPixmap(pm)
                self._message_icon.show()
            else:
                self._message_icon.hide()
            self.message_label.setStyleSheet(
                "color: palette(placeholder-text);" if warning_only else "")
            self._message_row.show()
        else:
            self._message_row.hide()

    def accept(self):
        error = self.validation_error()
        if error is None or error == "Names starting with a dot are hidden.":
            super().accept()


class RenameDialog(NameDialog):
    def __init__(self, original_name: str, parent=None, directory: Optional[str] = None):
        super().__init__("Rename", f"Rename “{original_name}” to:", directory or os.getcwd(),
                         initial=original_name, accept_text="Rename",
                         original_name=original_name, select_base_name=True, parent=parent)


def get_rename(parent, original_name: str, directory: Optional[str] = None):
    """Show the rename dialog; return ``(new_name, ok)``."""
    dlg = RenameDialog(original_name, parent=parent, directory=directory)
    ok = dlg.exec() == QDialog.DialogCode.Accepted
    name = dlg.new_name
    dlg.deleteLater()
    return name, ok


def get_new_name(parent, title: str, prompt: str, directory: str, default: str,
                 accept_text: str = "Create"):
    """Ask for the name of a new item in ``directory``; return ``(name, ok)``.

    ``default`` is made unique ("New Folder 2") so pressing Enter just works.
    """
    candidate, n = default, 2
    while os.path.lexists(os.path.join(directory, candidate)):
        candidate = f"{default} {n}"
        n += 1
    dlg = NameDialog(title, prompt, directory, initial=candidate,
                     accept_text=accept_text, parent=parent,
                     select_base_name=True)
    ok = dlg.exec() == QDialog.DialogCode.Accepted
    name = dlg.new_name
    dlg.deleteLater()
    return name, ok
