"""Clipboard integration for copy/cut of files (interoperable with other file managers).

Writes and reads the formats used by GNOME (``x-special/gnome-copied-files``)
and KDE (``text/uri-list`` + ``application/x-kde-cutselection``), so files
cut or copied here can be pasted in Nautilus/Dolphin and vice versa.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import List, Optional

from PyQt6.QtCore import QMimeData, QUrl
from PyQt6.QtGui import QClipboard, QGuiApplication

GNOME_MIME = 'x-special/gnome-copied-files'
KDE_CUT_MIME = 'application/x-kde-cutselection'  # contains '1' for cut, '0' for copy


@dataclass
class ClipboardContent:
    operation: str  # 'copy' or 'cut'
    paths: List[str]


def _encoded_uri(path: str) -> str:
    """``file://`` URI with every special character percent-encoded."""
    return bytes(QUrl.fromLocalFile(os.path.abspath(path)).toEncoded()).decode('ascii')


def _local_path(text: str) -> Optional[str]:
    url = QUrl(text.strip())
    if url.isValid() and url.isLocalFile():
        return url.toLocalFile() or None
    return None


class ClipboardManager:
    @staticmethod
    def build_mime_data(paths: List[str], operation: str = 'copy') -> QMimeData:
        if operation not in ('copy', 'cut'):
            operation = 'copy'
        mime = QMimeData()
        abs_paths = [os.path.abspath(p) for p in paths]
        payload = '\n'.join([operation] + [_encoded_uri(p) for p in abs_paths])
        mime.setData(GNOME_MIME, payload.encode('utf-8'))
        mime.setData(KDE_CUT_MIME, b'1' if operation == 'cut' else b'0')
        mime.setUrls([QUrl.fromLocalFile(p) for p in abs_paths])
        mime.setText('\n'.join(abs_paths))
        return mime

    @staticmethod
    def set_files(paths: List[str], operation: str = 'copy') -> None:
        mime = ClipboardManager.build_mime_data(paths, operation)
        QGuiApplication.clipboard().setMimeData(mime, QClipboard.Mode.Clipboard)

    @staticmethod
    def clear() -> None:
        """Clear the system clipboard."""
        try:
            QGuiApplication.clipboard().clear(QClipboard.Mode.Clipboard)
        except Exception:
            pass

    @staticmethod
    def clear_if_cut_of(paths: List[str]) -> bool:
        """Clear the clipboard only if it still holds a *cut* of ``paths``.

        Called after a successful cut+paste so the moved files are not moved
        again by a second paste, without destroying anything the user copied
        in the meantime.
        """
        content = ClipboardManager.get_files(require_existing=False)
        if content is None or content.operation != 'cut':
            return False
        wanted = {os.path.abspath(p) for p in paths}
        if {os.path.abspath(p) for p in content.paths} <= wanted:
            ClipboardManager.clear()
            return True
        return False

    @staticmethod
    def get_files(require_existing: bool = True) -> Optional[ClipboardContent]:
        cb = QGuiApplication.clipboard()
        mime = cb.mimeData(QClipboard.Mode.Clipboard)
        if not mime:
            return None

        def keep(path: Optional[str]) -> bool:
            return bool(path) and (not require_existing or os.path.lexists(path))

        if mime.hasFormat(GNOME_MIME):
            try:
                data = bytes(mime.data(GNOME_MIME)).decode('utf-8', 'ignore')
            except Exception:
                data = ''
            lines = [line for line in data.splitlines() if line.strip()]
            if lines:
                op = 'copy'
                file_lines = lines
                if lines[0].strip() in ('copy', 'cut'):
                    op = lines[0].strip()
                    file_lines = lines[1:]
                paths = [p for p in (_local_path(line) for line in file_lines) if keep(p)]
                if paths:
                    return ClipboardContent(op, paths)

        if mime.hasUrls():
            op = 'copy'
            if mime.hasFormat(KDE_CUT_MIME) and bytes(mime.data(KDE_CUT_MIME)).startswith(b'1'):
                op = 'cut'
            paths = [u.toLocalFile() for u in mime.urls() if u.isLocalFile() and keep(u.toLocalFile())]
            if paths:
                return ClipboardContent(op, paths)

        if mime.hasText():
            candidates = []
            for line in mime.text().splitlines():
                line = line.strip()
                if not line:
                    continue
                path = _local_path(line) if line.startswith('file:') else (line if line.startswith('/') else None)
                if keep(path):
                    candidates.append(path)
            if candidates:
                return ClipboardContent('copy', candidates)
        return None
