"""
File list view: a detailed, sortable list of the entries in one folder.

Design notes
------------
* ``FileListModel`` owns the entries and keeps them sorted itself (folders
  first, natural "file2 < file10" order via ``QCollator``). Sorting in Python
  with precomputed keys is far cheaper than a proxy calling ``lessThan``
  across the Python/C++ boundary tens of thousands of times.
* Refreshing diffs the folder against the model: unchanged rows are kept, so
  selection, the current item and the scroll position survive a refresh
  without any save-and-restore bookkeeping.
* Icons are resolved lazily, only for rows that are actually painted.
* ``FileSortProxyModel`` only filters (plain, case-insensitive substring);
  ``sort()`` is forwarded to the source model.
"""
import functools
import json
import os
import stat
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Dict, Iterable, List, Optional, Set, Tuple

from PyQt6.QtCore import (QAbstractTableModel, QCollator, QEvent, QFileInfo,
                          QItemSelection, QItemSelectionModel, QMimeData,
                          QMimeDatabase, QModelIndex, QObject,
                          QPersistentModelIndex, QPoint, QSize,
                          QSortFilterProxyModel, QStandardPaths, Qt, QTimer,
                          QUrl, pyqtSignal)
from PyQt6.QtGui import (QColor, QCursor, QDrag, QDragEnterEvent,
                         QDragLeaveEvent, QDragMoveEvent, QDropEvent,
                         QFontMetrics, QGuiApplication, QIcon, QKeyEvent,
                         QMouseEvent, QPainter, QPalette, QPixmap)
from PyQt6.QtWidgets import (QAbstractItemView, QApplication,
                             QFileIconProvider, QHeaderView, QLabel, QMenu,
                             QMessageBox, QStyle, QStyledItemDelegate,
                             QStyleOptionViewItem, QTreeView)

from core.application_manager import ApplicationManager, get_application_manager
from core.clipboard_manager import ClipboardManager, GNOME_MIME, KDE_CUT_MIME
from core.file_operations import FileOperations

INTERNAL_MIME = "application/x-litterbox-items"

COL_NAME, COL_SIZE, COL_MODIFIED = 0, 1, 2
HEADERS = ("Name", "Size", "Modified")

# Column 0: path, column 1: size in bytes (None for folders),
# column 2: modification datetime. Kept for compatibility with callers.
ROLE_VALUE = Qt.ItemDataRole.UserRole
ROLE_IS_DIR = Qt.ItemDataRole.UserRole + 1

# Number of new rows above which inserting one by one is slower than
# appending and re-sorting once.
_BULK_INSERT_THRESHOLD = 32


def _make_collator() -> QCollator:
    collator = QCollator()
    collator.setNumericMode(True)
    collator.setCaseSensitivity(Qt.CaseSensitivity.CaseInsensitive)
    return collator


@functools.total_ordering
class _NameKey:
    """Locale-aware natural sort key with a deterministic tie-break."""
    __slots__ = ("_key", "_name")

    def __init__(self, collator: QCollator, name: str):
        self._key = collator.sortKey(name)
        self._name = name

    def __eq__(self, other):
        return self._name == other._name

    def __lt__(self, other):
        c = self._key.compare(other._key)
        if c:
            return c < 0
        return self._name < other._name


class FileEntry:
    """One row of the file list."""
    __slots__ = ("name", "path", "is_dir", "is_symlink", "is_broken_link",
                 "size", "mtime", "mode", "folded", "name_key", "icon",
                 "_signature")

    def __init__(self, info: Dict, collator: QCollator):
        self.name: str = info["name"]
        self.path: str = info["path"]
        self.folded = self.name.casefold()
        self.name_key = _NameKey(collator, self.name)
        self.icon: Optional[QIcon] = None
        self.update(info)

    def update(self, info: Dict) -> bool:
        """Copy mutable attributes from ``info``; return True if anything changed."""
        modified = info.get("modified")
        mtime = modified.timestamp() if isinstance(modified, datetime) else 0.0
        signature = (bool(info.get("is_dir")), bool(info.get("is_symlink")),
                     bool(info.get("is_broken_link")), int(info.get("size") or 0),
                     mtime, int(info.get("mode") or 0))
        if getattr(self, "_signature", None) == signature:
            return False
        self._signature = signature
        (self.is_dir, self.is_symlink, self.is_broken_link,
         self.size, self.mtime, self.mode) = signature
        self.icon = None
        return True

    @property
    def is_hidden(self) -> bool:
        return self.name.startswith(".")

    @property
    def modified(self) -> datetime:
        return datetime.fromtimestamp(self.mtime)

    @property
    def has_exec_bit(self) -> bool:
        return bool(self.mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH))


class FileListModel(QAbstractTableModel):
    """Table model holding the entries of one folder, kept in sorted order."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._entries: List[FileEntry] = []
        self._by_name: Dict[str, FileEntry] = {}
        self._collator = _make_collator()
        self._sort_column = COL_NAME
        self._sort_order = Qt.SortOrder.AscendingOrder
        self.icon_provider: Optional[Callable[[FileEntry], QIcon]] = None

    # ---- Qt model API ----
    def rowCount(self, parent=QModelIndex()):  # type: ignore[override]
        return 0 if parent.isValid() else len(self._entries)

    def columnCount(self, parent=QModelIndex()):  # type: ignore[override]
        return 0 if parent.isValid() else len(HEADERS)

    def headerData(self, section, orientation, role=Qt.ItemDataRole.DisplayRole):  # type: ignore[override]
        if orientation != Qt.Orientation.Horizontal or not 0 <= section < len(HEADERS):
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return HEADERS[section]
        if role == Qt.ItemDataRole.TextAlignmentRole and section == COL_SIZE:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        return None

    def flags(self, index):  # type: ignore[override]
        if not index.isValid():
            return Qt.ItemFlag.ItemIsDropEnabled
        flags = (Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                 | Qt.ItemFlag.ItemIsDragEnabled)
        if self._entries[index.row()].is_dir:
            flags |= Qt.ItemFlag.ItemIsDropEnabled
        return flags

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):  # type: ignore[override]
        if not index.isValid():
            return None
        entry = self._entries[index.row()]
        col = index.column()
        if role == Qt.ItemDataRole.DisplayRole:
            if col == COL_NAME:
                return entry.name
            if col == COL_SIZE:
                return "" if entry.is_dir else FileOperations.format_size(entry.size)
            if col == COL_MODIFIED:
                return entry.modified.strftime("%Y-%m-%d %H:%M") if entry.mtime else ""
            return None
        if role == Qt.ItemDataRole.DecorationRole and col == COL_NAME:
            if entry.icon is None and self.icon_provider is not None:
                try:
                    entry.icon = self.icon_provider(entry)
                except Exception:
                    entry.icon = QIcon()
            return entry.icon
        if role == Qt.ItemDataRole.TextAlignmentRole and col == COL_SIZE:
            return int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        if role == Qt.ItemDataRole.ToolTipRole and col == COL_NAME:
            return self._tooltip(entry)
        if role == Qt.ItemDataRole.ForegroundRole and entry.is_hidden:
            return QApplication.palette().brush(QPalette.ColorRole.PlaceholderText)
        if role == ROLE_VALUE:
            if col == COL_NAME:
                return entry.path
            if col == COL_SIZE:
                return None if entry.is_dir else entry.size
            if col == COL_MODIFIED:
                return entry.modified
        if role == ROLE_IS_DIR:
            return entry.is_dir
        return None

    @staticmethod
    def _tooltip(entry: FileEntry) -> Optional[str]:
        if not entry.is_symlink:
            return None
        try:
            target = os.readlink(entry.path)
        except OSError:
            target = "?"
        if entry.is_broken_link:
            return f"Broken link to {target}"
        return f"Link to {target}"

    # ---- Access helpers ----
    def entry(self, row: int) -> Optional[FileEntry]:
        if 0 <= row < len(self._entries):
            return self._entries[row]
        return None

    def entries(self) -> List[FileEntry]:
        return list(self._entries)

    def row_of_name(self, name: str) -> int:
        entry = self._by_name.get(name)
        if entry is None:
            return -1
        try:
            return self._entries.index(entry)
        except ValueError:  # pragma: no cover - defensive
            return -1

    # ---- Sorting ----
    def _key(self, entry: FileEntry):
        if self._sort_column == COL_SIZE:
            return (0 if entry.is_dir else entry.size, entry.name_key)
        if self._sort_column == COL_MODIFIED:
            return (entry.mtime, entry.name_key)
        return entry.name_key

    def _sorted(self, entries: Iterable[FileEntry]) -> List[FileEntry]:
        reverse = self._sort_order == Qt.SortOrder.DescendingOrder
        entries = list(entries)
        dirs = sorted((e for e in entries if e.is_dir), key=self._key, reverse=reverse)
        files = sorted((e for e in entries if not e.is_dir), key=self._key, reverse=reverse)
        return dirs + files  # folders first in both directions, like Dolphin/Nautilus

    def _goes_before(self, a: FileEntry, b: FileEntry) -> bool:
        if a.is_dir != b.is_dir:
            return a.is_dir
        ka, kb = self._key(a), self._key(b)
        return kb < ka if self._sort_order == Qt.SortOrder.DescendingOrder else ka < kb

    def _insert_position(self, entry: FileEntry) -> int:
        lo, hi = 0, len(self._entries)
        while lo < hi:
            mid = (lo + hi) // 2
            if self._goes_before(self._entries[mid], entry):
                lo = mid + 1
            else:
                hi = mid
        return lo

    def sort_column(self) -> int:
        return self._sort_column

    def sort_order(self) -> Qt.SortOrder:
        return self._sort_order

    def sort(self, column, order=Qt.SortOrder.AscendingOrder):  # type: ignore[override]
        if not 0 <= column < len(HEADERS):
            return
        self._sort_column = column
        self._sort_order = order
        self._resort()

    def _resort(self):
        new_order = self._sorted(self._entries)
        if new_order == self._entries:
            return
        self.layoutAboutToBeChanged.emit([], QAbstractTableModel.LayoutChangeHint.VerticalSortHint)
        old_persistent = self.persistentIndexList()
        tracked = [(idx, self._entries[idx.row()], idx.column()) for idx in old_persistent]
        self._entries = new_order
        positions = {id(e): row for row, e in enumerate(self._entries)}
        self.changePersistentIndexList(
            old_persistent,
            [self.index(positions[id(entry)], col) for _idx, entry, col in tracked])
        self.layoutChanged.emit([], QAbstractTableModel.LayoutChangeHint.VerticalSortHint)

    # ---- Population ----
    def set_entries(self, infos: Iterable[Dict]):
        """Replace everything (used when entering a folder)."""
        self.beginResetModel()
        entries = [FileEntry(info, self._collator) for info in infos]
        self._entries = self._sorted(entries)
        self._by_name = {e.name: e for e in self._entries}
        self.endResetModel()

    def update_entries(self, infos: Iterable[Dict]) -> bool:
        """Bring the model in line with ``infos`` with minimal row changes.

        Returns True if anything changed.
        """
        infos = list(infos)
        incoming = {info["name"]: info for info in infos}
        changed = False

        # Removals, in contiguous runs from the bottom so rows stay valid.
        doomed = sorted((row for row, e in enumerate(self._entries) if e.name not in incoming),
                        reverse=True)
        while doomed:
            last = first = doomed.pop(0)
            while doomed and doomed[0] == first - 1:
                first = doomed.pop(0)
            self.beginRemoveRows(QModelIndex(), first, last)
            for entry in self._entries[first:last + 1]:
                self._by_name.pop(entry.name, None)
            del self._entries[first:last + 1]
            self.endRemoveRows()
            changed = True

        # Updates in place.
        needs_resort = False
        for row, entry in enumerate(self._entries):
            info = incoming[entry.name]
            was_dir = entry.is_dir
            if entry.update(info):
                changed = True
                self.dataChanged.emit(self.index(row, 0), self.index(row, len(HEADERS) - 1))
                if was_dir != entry.is_dir or self._sort_column != COL_NAME:
                    needs_resort = True

        # Insertions.
        new_entries = [FileEntry(info, self._collator)
                       for name, info in incoming.items() if name not in self._by_name]
        if new_entries:
            changed = True
            if len(new_entries) > _BULK_INSERT_THRESHOLD:
                start = len(self._entries)
                self.beginInsertRows(QModelIndex(), start, start + len(new_entries) - 1)
                self._entries.extend(new_entries)
                for e in new_entries:
                    self._by_name[e.name] = e
                self.endInsertRows()
                needs_resort = True
            else:
                for entry in new_entries:
                    pos = self._insert_position(entry)
                    self.beginInsertRows(QModelIndex(), pos, pos)
                    self._entries.insert(pos, entry)
                    self._by_name[entry.name] = entry
                    self.endInsertRows()
        if needs_resort:
            self._resort()
        return changed

    def clear_icons(self):
        for entry in self._entries:
            entry.icon = None
        if self._entries:
            self.dataChanged.emit(self.index(0, 0), self.index(len(self._entries) - 1, 0),
                                  [Qt.ItemDataRole.DecorationRole])


class FileSortProxyModel(QSortFilterProxyModel):
    """Filters by a literal, case-insensitive substring of the name.

    Sorting is delegated to the source model, which keeps itself sorted.
    """

    def __init__(self, parent=None):
        super().__init__(parent)
        self._needle = ""

    def set_filter_text(self, text: str):
        needle = (text or "").casefold()
        if needle != self._needle:
            self._needle = needle
            self.invalidateFilter()

    def filter_text(self) -> str:
        return self._needle

    def filterAcceptsRow(self, source_row, source_parent):  # type: ignore[override]
        if not self._needle:
            return True
        source = self.sourceModel()
        entry = source.entry(source_row) if isinstance(source, FileListModel) else None
        if entry is None:
            return True
        return self._needle in entry.folded

    def sort(self, column, order=Qt.SortOrder.AscendingOrder):  # type: ignore[override]
        source = self.sourceModel()
        if source is not None:
            source.sort(column, order)


@dataclass
class DropPayload:
    local_paths: List[str]
    remote_urls: List[str]
    internal: bool
    source_dir: Optional[str]
    operation: str


class DropIndicatorDelegate(QStyledItemDelegate):
    """Delegate that highlights drop targets and dims items marked for Cut."""

    def __init__(self, view):
        super().__init__(view)
        self._view = view

    def paint(self, painter, option, index):  # type: ignore[override]
        opt = QStyleOptionViewItem(option)
        target = getattr(self._view, "_drop_target_index", None)
        if target is not None and target.isValid() and index.row() == target.row():
            opt.state |= QStyle.StateFlag.State_Selected
            opt.state |= QStyle.StateFlag.State_Active
        entry = self._view.entry_for_index(index)
        is_cut = bool(entry is not None and self._view.is_path_cut(entry.path))
        if is_cut and painter is not None:
            painter.save()
            painter.setOpacity(0.5)
            super().paint(painter, opt, index)
            painter.restore()
            return
        super().paint(painter, opt, index)


def _special_folder_icons() -> Dict[str, str]:
    """Theme icon names for the user's well-known folders."""
    mapping = {
        QStandardPaths.StandardLocation.DesktopLocation: "user-desktop",
        QStandardPaths.StandardLocation.DocumentsLocation: "folder-documents",
        QStandardPaths.StandardLocation.DownloadLocation: "folder-download",
        QStandardPaths.StandardLocation.MusicLocation: "folder-music",
        QStandardPaths.StandardLocation.PicturesLocation: "folder-pictures",
        QStandardPaths.StandardLocation.MoviesLocation: "folder-videos",
    }
    home = os.path.expanduser("~")
    icons = {home: "user-home"}
    for location, icon in mapping.items():
        path = QStandardPaths.writableLocation(location)
        if path and os.path.normpath(path) != home:
            icons[os.path.normpath(path)] = icon
    return icons


class FileListView(QTreeView):
    """Detailed list of the files and folders in one directory."""

    item_double_clicked = pyqtSignal(str, bool)  # path, is_directory
    context_menu_requested = pyqtSignal(str, object)  # path, global position
    background_context_menu_requested = pyqtSignal(object)  # global position
    rename_requested = pyqtSignal(str)
    filter_requested = pyqtSignal(str)  # character typed: start type-ahead filter
    parent_navigation_requested = pyqtSignal(str, str)  # parent_path, folder_to_select
    escape_pressed = pyqtSignal()
    drop_operation_requested = pyqtSignal(list, str, bool)  # paths, destination_dir, move
    drop_download_requested = pyqtSignal(list, str)  # remote_urls, destination_dir
    trash_requested = pyqtSignal(list)  # Delete
    delete_requested = pyqtSignal(list)  # Shift+Delete / Ctrl+Delete
    open_in_new_tab_requested = pyqtSignal(str)  # middle-click on a folder
    history_back_requested = pyqtSignal()  # mouse "back" button
    history_forward_requested = pyqtSignal()  # mouse "forward" button
    contents_changed = pyqtSignal()  # after every (re)load

    def __init__(self, parent=None):
        super().__init__(parent)
        self.current_path = ""
        self._navigating_new_path = False
        self._drop_target_index = QPersistentModelIndex()
        self._drag_payload: Optional[DropPayload] = None
        self._pending_selection_names: List[str] = []
        self._pending_selection_ensure_visible = True
        self._load_error: Optional[str] = None
        self._cut_paths: Set[str] = set()

        from utils.settings import Settings
        self.settings = Settings()
        self._show_hidden = bool(self.settings.get("show_hidden", True))
        sort_col = self.settings.get("sort_column", 0)
        self.sort_column = int(sort_col) if isinstance(sort_col, (int, float)) and 0 <= int(sort_col) < len(HEADERS) else 0
        sort_order = self.settings.get("sort_order", 0)
        self.sort_order = (Qt.SortOrder.DescendingOrder if sort_order == 1
                           else Qt.SortOrder.AscendingOrder)

        # Icon machinery (attribute names are relied upon by tests).
        self._icon_provider = QFileIconProvider()
        self._mime_db = QMimeDatabase()
        self._application_manager = get_application_manager()
        self._mime_icon_cache: Dict[Tuple[str, bool], QIcon] = {}
        self._overlay_cache: Dict[Tuple, QIcon] = {}
        self._special_folders = _special_folder_icons()
        self._base_icon_size = QSize(16, 16)
        self._overlay_icon_size = QSize(8, 8)

        self.source_model = FileListModel(self)
        self.source_model.icon_provider = self._icon_for_entry
        self.source_model.sort(self.sort_column, self.sort_order)
        self.proxy_model = FileSortProxyModel(self)
        self.proxy_model.setSourceModel(self.source_model)
        self.setModel(self.proxy_model)

        self._save_widths_timer = QTimer(self)
        self._save_widths_timer.setSingleShot(True)
        self._save_widths_timer.setInterval(300)
        self._save_widths_timer.timeout.connect(self.save_column_widths)
        self._restoring_columns = False

        self.setup_ui()
        self.setup_connections()
        self.setItemDelegate(DropIndicatorDelegate(self))
        self.restore_column_widths()
        self._refresh_cut_paths()
        self.installEventFilter(self)

    # ------------------------------------------------------------------ setup
    def setup_ui(self):
        self.setRootIsDecorated(False)
        self.setItemsExpandable(False)
        self.setUniformRowHeights(True)  # big speed-up for large folders
        self.setAlternatingRowColors(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.setDragEnabled(True)
        self.setAcceptDrops(True)
        self.setDropIndicatorShown(False)
        self.setDragDropMode(QAbstractItemView.DragDropMode.DragDrop)
        self.setDefaultDropAction(Qt.DropAction.CopyAction)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAccessibleName("Files")

        header = self.header()
        if header:
            header.setStretchLastSection(False)
            header.setMinimumSectionSize(50)
            header.setSectionResizeMode(COL_NAME, QHeaderView.ResizeMode.Stretch)
            header.setSectionResizeMode(COL_SIZE, QHeaderView.ResizeMode.Interactive)
            header.setSectionResizeMode(COL_MODIFIED, QHeaderView.ResizeMode.Interactive)
            header.setSortIndicatorShown(True)
            header.setSortIndicator(self.sort_column, self.sort_order)
        self.setSortingEnabled(True)

        # Placeholder text over the viewport: shown when a filter hides every
        # row, or when the folder cannot be read. Deliberately NOT shown for
        # an empty folder, where a blank pane is unambiguous.
        self._empty_filter_label = QLabel(self.viewport())
        self._empty_filter_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._empty_filter_label.setWordWrap(True)
        self._empty_filter_label.setStyleSheet(
            "color: palette(placeholder-text); padding: 16px; font-style: italic;")
        self._empty_filter_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self._empty_filter_label.hide()

    def setup_connections(self):
        self.doubleClicked.connect(self.on_item_double_clicked)
        self.customContextMenuRequested.connect(self.on_context_menu_requested)
        header = self.header()
        if header:
            header.sortIndicatorChanged.connect(self.on_sort_changed)
            header.sectionResized.connect(self._on_section_resized)
        for sig in (self.proxy_model.layoutChanged, self.proxy_model.rowsInserted,
                    self.proxy_model.rowsRemoved, self.proxy_model.modelReset):
            sig.connect(self._update_empty_filter_overlay)
        clipboard = QGuiApplication.clipboard()
        if clipboard is not None:
            clipboard.dataChanged.connect(self._refresh_cut_paths)

    def _refresh_cut_paths(self):
        """Mirror cut files on the system clipboard so they paint dimmed."""
        clip = ClipboardManager.get_files(require_existing=False)
        if clip and clip.operation == 'cut':
            new_cut = {os.path.normpath(os.path.abspath(p)) for p in clip.paths}
        else:
            new_cut = set()
        if new_cut != self._cut_paths:
            self._cut_paths = new_cut
            vp = self.viewport()
            if vp is not None:
                vp.update()

    def is_path_cut(self, path: str) -> bool:
        """True if ``path`` is currently cut on the clipboard."""
        return bool(self._cut_paths) and os.path.normpath(os.path.abspath(path)) in self._cut_paths

    # --------------------------------------------------------- column widths
    def _default_widths(self) -> List[int]:
        fm = QFontMetrics(self.font())
        pad = 24
        return [200, fm.horizontalAdvance("1023.9 MB") + pad,
                fm.horizontalAdvance("2088-08-28 28:88") + pad]

    def restore_column_widths(self):
        defaults = self._default_widths()
        stored = self.settings.get_column_widths(defaults)
        if len(stored) < 3:
            stored = defaults
        header = self.header()
        if not header:
            return
        self._restoring_columns = True
        try:
            for col in (COL_SIZE, COL_MODIFIED):
                width = stored[col] if stored[col] >= 50 else defaults[col]
                header.resizeSection(col, width)
        finally:
            self._restoring_columns = False

    def _on_section_resized(self, logical_index, _old, _new):
        if self._restoring_columns or logical_index == COL_NAME:
            return
        self._save_widths_timer.start()

    def save_column_widths(self):
        header = self.header()
        if not header or header.count() < 3:
            return
        widths = [header.sectionSize(i) for i in range(3)]
        if all(w > 4 for w in widths):
            self.settings.set_column_widths(widths)

    # ----------------------------------------------------------- navigation
    def set_path(self, path):
        """Show ``path``; a different folder starts at the top."""
        self._navigating_new_path = (path != self.current_path)
        self.current_path = path
        self.refresh()

    @property
    def load_error(self) -> Optional[str]:
        """Why the current folder could not be listed, or None."""
        return self._load_error

    def refresh(self):
        """Re-read the folder, keeping selection and scroll position."""
        is_new_path = self._navigating_new_path
        self._navigating_new_path = False
        had_focus = self.hasFocus()

        if self.current_path:
            entries, error = FileOperations.read_directory(self.current_path, self._show_hidden)
        else:
            entries, error = [], None
        self._load_error = error

        if is_new_path or error:
            self.source_model.set_entries(entries)
        else:
            self.source_model.update_entries(entries)

        if self._pending_selection_names:
            applied, need_visible = self._apply_pending_selection()
            if applied and need_visible:
                QTimer.singleShot(0, self.ensure_current_selection_visible)
            elif not applied:
                self.select_first_item_if_none_selected()
        elif is_new_path:
            self.scrollToTop()
            first = self.proxy_model.index(0, 0)
            if first.isValid():
                self.setCurrentIndex(first)
        else:
            self.select_first_item_if_none_selected()

        self._update_empty_filter_overlay()
        if had_focus:
            self.setFocus(Qt.FocusReason.OtherFocusReason)
        self.contents_changed.emit()

    @property
    def show_hidden(self) -> bool:
        return self._show_hidden

    def set_show_hidden(self, show: bool, persist: bool = True):
        show = bool(show)
        if show == self._show_hidden:
            return
        self._show_hidden = show
        if persist:
            self.settings.set("show_hidden", show)
        self.refresh()

    # --------------------------------------------------------------- filter
    def set_filter_text(self, text: str):
        self.proxy_model.set_filter_text(text)
        self._update_empty_filter_overlay()

    def filter_text(self) -> str:
        return self.proxy_model.filter_text()

    # ------------------------------------------------------------- overlays
    def resizeEvent(self, e):
        super().resizeEvent(e)
        self._reposition_empty_filter_overlay()

    def _reposition_empty_filter_overlay(self):
        vp = self.viewport()
        if vp is not None:
            self._empty_filter_label.setGeometry(0, 0, vp.width(), vp.height())

    def _update_empty_filter_overlay(self, *_args):
        label = self._empty_filter_label
        text = None
        if self._load_error:
            text = self._load_error
        elif (self.proxy_model.filter_text() and self.proxy_model.rowCount() == 0
              and self.source_model.rowCount() > 0):
            text = "No files match the filter — press Esc to clear"
        if text:
            label.setText(text)
            self._reposition_empty_filter_overlay()
            label.raise_()
            label.show()
        else:
            label.hide()

    # ---------------------------------------------------------------- sorting
    def on_sort_changed(self, logical_index, order):
        self.sort_column = logical_index
        self.sort_order = order
        self.settings.set("sort_column", logical_index)
        self.settings.set("sort_order", order.value)

    def update_sort_indicator(self):
        header = self.header()
        if header:
            header.setSortIndicator(self.sort_column, self.sort_order)

    # ------------------------------------------------------- index helpers
    def entry_for_index(self, index) -> Optional[FileEntry]:
        if index is None or not index.isValid():
            return None
        if index.model() is self.proxy_model:
            index = self.proxy_model.mapToSource(index)
        return self.source_model.entry(index.row())

    def path_for_index(self, index) -> Optional[str]:
        entry = self.entry_for_index(index)
        return entry.path if entry else None

    def current_item_path(self) -> Optional[str]:
        return self.path_for_index(self.currentIndex())

    def index_for_name(self, name: str) -> QModelIndex:
        row = self.source_model.row_of_name(name)
        if row < 0:
            return QModelIndex()
        return self.proxy_model.mapFromSource(self.source_model.index(row, 0))

    def visible_names(self) -> List[str]:
        """Names in display order (after filtering and sorting)."""
        names = []
        for row in range(self.proxy_model.rowCount()):
            entry = self.entry_for_index(self.proxy_model.index(row, 0))
            if entry:
                names.append(entry.name)
        return names

    def on_item_double_clicked(self, index):
        entry = self.entry_for_index(index)
        if entry:
            self.item_double_clicked.emit(entry.path, entry.is_dir)

    def on_context_menu_requested(self, position):
        global_pos = self.viewport().mapToGlobal(position) if self.viewport() else QCursor.pos()
        entry = self.entry_for_index(self.indexAt(position))
        if entry:
            self.context_menu_requested.emit(entry.path, global_pos)
        else:
            self.clearSelection()
            self.background_context_menu_requested.emit(global_pos)

    # -------------------------------------------------------------- selection
    def get_selected_items(self) -> List[str]:
        """Selected paths in display order."""
        sel = self.selectionModel()
        if not sel:
            return []
        rows = sorted(sel.selectedRows(), key=lambda i: i.row())
        return [p for p in (self.path_for_index(i) for i in rows) if p]

    def selected_entries(self) -> List[FileEntry]:
        sel = self.selectionModel()
        if not sel:
            return []
        rows = sorted(sel.selectedRows(), key=lambda i: i.row())
        return [e for e in (self.entry_for_index(i) for i in rows) if e]

    def select_item_by_name(self, name, ensure_visible=True) -> bool:
        index = self.index_for_name(name)
        if not index.isValid():
            return False
        self.setCurrentIndex(index)
        if ensure_visible:
            self.scrollTo(index, QAbstractItemView.ScrollHint.EnsureVisible)
        return True

    def select_paths(self, paths: Iterable[str], ensure_visible: bool = True) -> int:
        """Select the given paths (those in this folder); return how many."""
        sel = self.selectionModel()
        if not sel:
            return 0
        indexes = []
        for path in paths:
            if os.path.dirname(os.path.abspath(path)) != os.path.abspath(self.current_path):
                continue
            index = self.index_for_name(os.path.basename(path))
            if index.isValid():
                indexes.append(index)
        if not indexes:
            return 0
        sel.clearSelection()
        flags = (sel.SelectionFlag.Select | sel.SelectionFlag.Rows)
        for index in indexes:
            sel.select(index, flags)
        sel.setCurrentIndex(indexes[0], sel.SelectionFlag.NoUpdate)
        if ensure_visible:
            self.scrollTo(indexes[0], QAbstractItemView.ScrollHint.EnsureVisible)
        return len(indexes)

    def prepare_selection(self, names: List[str], ensure_visible: bool = True):
        """Select ``names`` after the next refresh."""
        self._pending_selection_names = [n for n in names if n]
        self._pending_selection_ensure_visible = ensure_visible

    def _apply_pending_selection(self) -> Tuple[bool, bool]:
        names = self._pending_selection_names
        ensure_visible = self._pending_selection_ensure_visible
        self._pending_selection_names = []
        self._pending_selection_ensure_visible = True
        for name in names:
            if self.select_item_by_name(name, ensure_visible=ensure_visible):
                return True, ensure_visible
        return False, ensure_visible

    def select_first_item_if_none_selected(self):
        if self.proxy_model.rowCount() > 0 and not self.currentIndex().isValid():
            first = self.proxy_model.index(0, 0)
            if first.isValid():
                self.setCurrentIndex(first)

    def ensure_current_selection_visible(self):
        current = self.currentIndex()
        if current.isValid():
            self.scrollTo(current, QAbstractItemView.ScrollHint.EnsureVisible)

    def invert_selection(self):
        """Toggle selection on every visible row (Ctrl+Shift+A, like Dolphin)."""
        sel = self.selectionModel()
        count = self.proxy_model.rowCount()
        if not sel or count <= 0:
            return
        top_left = self.proxy_model.index(0, 0)
        bottom_right = self.proxy_model.index(count - 1, self.proxy_model.columnCount() - 1)
        sel.select(
            QItemSelection(top_left, bottom_right),
            QItemSelectionModel.SelectionFlag.Toggle | QItemSelectionModel.SelectionFlag.Rows,
        )

    # ------------------------------------------------------------ keyboard
    def eventFilter(self, obj: Optional[QObject], event: Optional[QEvent]):
        """Start the type-ahead filter on plain printable keys."""
        if obj is self and isinstance(event, QKeyEvent) and event.type() == QEvent.Type.KeyPress:
            text = event.text()
            mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
            if (text and text.isprintable() and not text.isspace()
                    and mods in (Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ShiftModifier)):
                self.filter_requested.emit(text)
                return True
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event: Optional[QKeyEvent]):
        if event is None:
            return
        key = event.key()
        mods = event.modifiers()
        if mods & Qt.KeyboardModifier.AltModifier and event.text() in ("<", ">"):
            # Emacs-style M-< / M->
            self._jump_to_beginning() if event.text() == "<" else self._jump_to_end()
            return
        if key == Qt.Key.Key_Escape:
            self.escape_pressed.emit()
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and not mods & (
                Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.AltModifier):
            current = self.currentIndex()
            if current.isValid():
                self.on_item_double_clicked(current)
            return
        if key == Qt.Key.Key_F2:
            path = self.current_item_path()
            if path:
                self.rename_requested.emit(path)
            return
        if key == Qt.Key.Key_Backspace or (key == Qt.Key.Key_Up and mods & Qt.KeyboardModifier.AltModifier):
            self._request_parent()
            return
        if key == Qt.Key.Key_Menu or (key == Qt.Key.Key_F10 and mods & Qt.KeyboardModifier.ShiftModifier):
            self._open_keyboard_context_menu()
            return
        if key == Qt.Key.Key_Delete:
            selected = self.get_selected_items()
            if selected:
                if mods & (Qt.KeyboardModifier.ShiftModifier | Qt.KeyboardModifier.ControlModifier):
                    self.delete_requested.emit(selected)
                else:
                    self.trash_requested.emit(selected)
            return
        # Arrow keys, Page Up/Down, Home/End (with Shift/Ctrl) are handled
        # natively by QTreeView, including anchor-based range selection.
        super().keyPressEvent(event)

    def _open_keyboard_context_menu(self):
        """Open the context menu at the focused row (Menu key / Shift+F10)."""
        vp = self.viewport()
        current = self.currentIndex()
        entry = self.entry_for_index(current)
        if entry is not None and vp is not None:
            rect = self.visualRect(current)
            local = QPoint(min(rect.left() + 24, max(0, vp.width() - 1)),
                           min(rect.bottom(), max(0, vp.height() - 1)))
            self.context_menu_requested.emit(entry.path, vp.mapToGlobal(local))
        elif vp is not None:
            self.background_context_menu_requested.emit(vp.mapToGlobal(QPoint(16, 16)))

    def _request_parent(self):
        if not self.current_path:
            return
        parent = os.path.dirname(self.current_path.rstrip(os.sep)) or os.sep
        if parent != self.current_path:
            self.parent_navigation_requested.emit(parent, os.path.basename(self.current_path.rstrip(os.sep)))

    def keyboardSearch(self, search):
        """Route Qt's built-in type-ahead search to the filter bar."""
        if search and search.isprintable() and not search.isspace():
            self.filter_requested.emit(search)

    def _jump_to_beginning(self):
        first = self.proxy_model.index(0, 0)
        if first.isValid():
            self.setCurrentIndex(first)
            self.scrollTo(first, QAbstractItemView.ScrollHint.PositionAtTop)

    def _jump_to_end(self):
        count = self.proxy_model.rowCount()
        if count:
            last = self.proxy_model.index(count - 1, 0)
            self.setCurrentIndex(last)
            self.scrollTo(last, QAbstractItemView.ScrollHint.PositionAtBottom)

    # --------------------------------------------------------------- mouse
    def mousePressEvent(self, e: Optional[QMouseEvent]):
        if e is None:
            return
        button = e.button()
        if button == Qt.MouseButton.BackButton:
            self.history_back_requested.emit()
            e.accept()
            return
        if button == Qt.MouseButton.ForwardButton:
            self.history_forward_requested.emit()
            e.accept()
            return
        if button == Qt.MouseButton.MiddleButton:
            entry = self.entry_for_index(self.indexAt(e.position().toPoint()))
            if entry and entry.is_dir:
                self.open_in_new_tab_requested.emit(entry.path)
            e.accept()
            return
        super().mousePressEvent(e)

    # ---------------------------------------------------------- drag & drop
    def startDrag(self, supportedActions):  # type: ignore[override]
        paths = self.get_selected_items()
        if not paths:
            return
        drag = QDrag(self)
        drag.setMimeData(self._build_drag_mime(paths))
        pixmap = self._create_drag_pixmap(paths)
        if not pixmap.isNull():
            drag.setPixmap(pixmap)
            drag.setHotSpot(pixmap.rect().center())
        drag.exec(Qt.DropAction.CopyAction | Qt.DropAction.MoveAction, Qt.DropAction.CopyAction)

    def dragEnterEvent(self, event: QDragEnterEvent):  # type: ignore[override]
        payload = self._parse_mime_data(event.mimeData())
        if not payload:
            event.ignore()
            return
        self._drag_payload = payload
        event.acceptProposedAction()

    def dragMoveEvent(self, event: QDragMoveEvent):  # type: ignore[override]
        payload = self._drag_payload or self._parse_mime_data(event.mimeData())
        if payload is None:
            event.ignore()
            return
        self._drag_payload = payload
        index = self.indexAt(event.position().toPoint())
        entry = self.entry_for_index(index)
        if not entry or not entry.is_dir or self._is_inside_any(entry.path, payload.local_paths):
            index = QModelIndex()
        self._set_drop_target(index)
        event.acceptProposedAction()

    def dragLeaveEvent(self, event: QDragLeaveEvent):  # type: ignore[override]
        self._clear_drag_state()
        event.accept()

    def dropEvent(self, event: QDropEvent):  # type: ignore[override]
        payload = self._drag_payload or self._parse_mime_data(event.mimeData())
        self._clear_drag_state()
        if not payload:
            event.ignore()
            return
        pos = event.position().toPoint()
        entry = self.entry_for_index(self.indexAt(pos))
        dropped_on_dir = bool(entry and entry.is_dir)
        dest_dir = entry.path if dropped_on_dir and entry else self.current_path
        viewport = self.viewport()
        global_pos = viewport.mapToGlobal(pos) if viewport else QCursor.pos()

        if payload.remote_urls and not payload.local_paths:
            if self._prompt_remote_drop(global_pos) == 'download':
                self.drop_download_requested.emit(payload.remote_urls, dest_dir)
                event.setDropAction(Qt.DropAction.CopyAction)
                event.accept()
            else:
                event.ignore()
            return
        if not payload.local_paths:
            event.ignore()
            return

        # Dropping items back into the folder they came from does nothing,
        # as in Dolphin and Nautilus.
        if all(os.path.dirname(p) == os.path.abspath(dest_dir) for p in payload.local_paths):
            event.ignore()
            return
        if not self._can_copy_to_destination(payload.local_paths, dest_dir):
            QMessageBox.warning(self, "Cannot Drop Here",
                                "A folder cannot be copied or moved into itself.")
            event.ignore()
            return

        allow_move = self._can_offer_move(payload, dest_dir)
        mods = event.modifiers()
        if mods & Qt.KeyboardModifier.ShiftModifier and allow_move:
            choice = 'move'
        elif mods & Qt.KeyboardModifier.ControlModifier:
            choice = 'copy'
        else:
            choice = self._prompt_local_drop(allow_move, global_pos)
        if choice == 'cancel':
            event.ignore()
            return
        move = choice == 'move'
        self.drop_operation_requested.emit(payload.local_paths, dest_dir, move)
        event.setDropAction(Qt.DropAction.MoveAction if move else Qt.DropAction.CopyAction)
        event.accept()

    @staticmethod
    def _is_inside_any(path: str, sources: List[str]) -> bool:
        for src in sources:
            try:
                if os.path.commonpath([src, path]) == src:
                    return True
            except ValueError:
                continue
        return False

    def _build_drag_mime(self, paths):
        from core.clipboard_manager import ClipboardManager
        mime = ClipboardManager.build_mime_data(paths, 'copy')
        mime.setData(KDE_CUT_MIME, b'0')
        mime.setData(INTERNAL_MIME, json.dumps({
            "paths": [os.path.abspath(p) for p in paths if p],
            "source_dir": self.current_path,
            "operation": "copy",
        }).encode('utf-8'))
        return mime

    def _create_drag_pixmap(self, paths):
        pixmap = QPixmap(48, 48)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        entry = self.entry_for_index(self.currentIndex())
        icon = self._icon_for_entry(entry) if entry else QIcon()
        if icon.isNull():
            style = self.style()
            if style:
                icon = style.standardIcon(QStyle.StandardPixmap.SP_FileIcon)
        if not icon.isNull():
            painter.drawPixmap(8, 8, icon.pixmap(32, 32))
        if len(paths) > 1:
            palette = self.palette()
            badge = pixmap.rect().adjusted(18, 18, -4, -4)
            painter.setBrush(palette.color(QPalette.ColorRole.Highlight))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.drawRoundedRect(badge, 6, 6)
            painter.setPen(palette.color(QPalette.ColorRole.HighlightedText))
            painter.drawText(badge, Qt.AlignmentFlag.AlignCenter, str(len(paths)))
        painter.end()
        return pixmap

    def _parse_mime_data(self, mime) -> Optional[DropPayload]:
        if mime is None:
            return None
        local_paths: List[str] = []
        remote_urls: List[str] = []
        internal = False
        source_dir = None
        operation = 'copy'

        def add_url(url: QUrl):
            if url.isLocalFile():
                path = os.path.abspath(url.toLocalFile())
                if path and path not in local_paths:
                    local_paths.append(path)
            elif url.scheme():
                text = url.toString()
                if text and text not in remote_urls:
                    remote_urls.append(text)

        if mime.hasFormat(INTERNAL_MIME):
            try:
                payload = json.loads(bytes(mime.data(INTERNAL_MIME)).decode('utf-8', 'ignore'))
                for p in payload.get('paths', []):
                    if p and os.path.abspath(p) not in local_paths:
                        local_paths.append(os.path.abspath(p))
                source_dir = payload.get('source_dir')
                operation = payload.get('operation', 'copy')
                internal = True
            except (ValueError, AttributeError):
                pass
        if mime.hasFormat(GNOME_MIME):
            lines = [l.strip() for l in bytes(mime.data(GNOME_MIME)).decode('utf-8', 'ignore').splitlines() if l.strip()]
            if lines and lines[0] in ('copy', 'cut'):
                operation = lines.pop(0)
            for line in lines:
                add_url(QUrl(line))
        if mime.hasFormat(KDE_CUT_MIME) and bytes(mime.data(KDE_CUT_MIME)).startswith(b'1'):
            operation = 'cut'
        if mime.hasUrls():
            for url in mime.urls():
                add_url(url)
        if not local_paths and not remote_urls and mime.hasText():
            for line in mime.text().splitlines():
                line = line.strip()
                if line:
                    url = QUrl(line)
                    if url.scheme():
                        add_url(url)
        if not local_paths and not remote_urls:
            return None
        return DropPayload(local_paths, remote_urls, internal, source_dir, operation)

    def _target_info_from_index(self, index):
        entry = self.entry_for_index(index)
        return (entry.path, entry.is_dir) if entry else (None, False)

    def _set_drop_target(self, index):
        new = QPersistentModelIndex(index) if index.isValid() else QPersistentModelIndex()
        if new == self._drop_target_index:
            return
        self._drop_target_index = new
        viewport = self.viewport()
        if viewport:
            viewport.update()

    def _clear_drag_state(self):
        self._drag_payload = None
        self._set_drop_target(QModelIndex())

    def _can_offer_move(self, payload: DropPayload, dest_dir: str) -> bool:
        if not payload.local_paths or not dest_dir or not os.path.isdir(dest_dir):
            return False
        for path in payload.local_paths:
            if not os.path.lexists(path) or os.path.dirname(path) == dest_dir:
                return False
            if os.path.isdir(path) and not os.path.islink(path) and self._is_inside_any(dest_dir, [path]):
                return False
        return True

    def _can_copy_to_destination(self, paths: List[str], dest_dir: str) -> bool:
        if not dest_dir or not os.path.isdir(dest_dir):
            return True
        real_dest = os.path.realpath(dest_dir)
        for path in paths:
            if not path or os.path.islink(path) or not os.path.isdir(path):
                continue
            if self._is_inside_any(real_dest, [os.path.realpath(path)]):
                return False
        return True

    def _prompt_local_drop(self, allow_move: bool, global_pos):
        menu = QMenu(self)
        move_action = menu.addAction(QIcon.fromTheme("go-jump"), "&Move Here\tShift")
        if move_action:
            move_action.setEnabled(allow_move)
        copy_action = menu.addAction(QIcon.fromTheme("edit-copy"), "&Copy Here\tCtrl")
        menu.addSeparator()
        menu.addAction(QIcon.fromTheme("process-stop"), "C&ancel\tEsc")
        chosen = menu.exec(global_pos)
        if chosen is not None and chosen == move_action:
            return 'move'
        if chosen is not None and chosen == copy_action:
            return 'copy'
        return 'cancel'

    def _prompt_remote_drop(self, global_pos):
        menu = QMenu(self)
        download_action = menu.addAction(QIcon.fromTheme("download"), "&Download Here")
        menu.addSeparator()
        menu.addAction(QIcon.fromTheme("process-stop"), "C&ancel\tEsc")
        chosen = menu.exec(global_pos)
        return 'download' if chosen is not None and chosen == download_action else 'cancel'

    # ---------------------------------------------------------------- icons
    def _icon_for_entry(self, entry) -> QIcon:
        """Icon for a FileEntry (or an equivalent dict), with link/exec emblems."""
        if isinstance(entry, dict):
            path = entry['path']
            is_dir = bool(entry.get('is_dir'))
            is_symlink = bool(entry.get('is_symlink'))
            is_broken = bool(entry.get('is_broken_link'))
            has_x = any(entry.get(k) for k in ('owner_execute', 'group_execute', 'other_execute'))
        else:
            path, is_dir = entry.path, entry.is_dir
            is_symlink, is_broken = entry.is_symlink, entry.is_broken_link
            has_x = entry.has_exec_bit
        is_executable = (not is_dir and not is_broken and has_x
                         and FileOperations.is_executable(path))
        if is_dir:
            base = self._folder_icon(path)
        else:
            base = self._file_icon_from_mime(path, is_executable)
        emblems = []
        if is_broken:
            emblems.append(('emblem-unreadable', 'emblem-important', 'dialog-error'))
        elif is_symlink:
            emblems.append(('emblem-symbolic-link', 'emblem-symlink'))
        if not emblems:
            return base
        return self._apply_emblems(base, emblems)

    def _folder_icon(self, path: str) -> QIcon:
        special = self._special_folders.get(os.path.normpath(path))
        names = ([special] if special else []) + ['folder', 'inode-directory']
        for name in names:
            key = ("folder:" + name, False)
            icon = self._mime_icon_cache.get(key)
            if icon is None:
                icon = QIcon.fromTheme(name)
                self._mime_icon_cache[key] = icon
            if not icon.isNull():
                return icon
        return self._icon_provider.icon(QFileIconProvider.IconType.Folder)

    def _get_desktop_file_icon(self, path):
        """Icon named by a .desktop file's Icon key, or None."""
        if not path.endswith('.desktop'):
            return None
        try:
            import configparser
            config = configparser.ConfigParser(interpolation=None, strict=False)
            config.read(path, encoding='utf-8')
            if 'Desktop Entry' not in config:
                return None
            icon_name = config['Desktop Entry'].get('Icon', '').strip()
            if not icon_name:
                return None
            icon = QIcon.fromTheme(icon_name)
            if not icon.isNull():
                return icon
            if os.path.isabs(icon_name) and os.path.isfile(icon_name):
                icon = QIcon(icon_name)
                if not icon.isNull():
                    return icon
        except (configparser.Error, OSError, UnicodeDecodeError):
            pass
        return None

    def _file_icon_from_mime(self, path, is_executable):
        """Themed icon for a file based on its MIME type."""
        if path.endswith('.desktop'):
            desktop_icon = self._get_desktop_file_icon(path)
            if desktop_icon is not None:
                return desktop_icon

        mime_name = None
        try:
            mime = self._mime_db.mimeTypeForFile(path, QMimeDatabase.MatchMode.MatchDefault)
            if mime and mime.isValid():
                mime_name = ApplicationManager.normalize_mime_type(mime.name())
        except Exception:
            mime_name = None
        if not mime_name or ApplicationManager.is_generic_mime(mime_name):
            manager = self._application_manager
            if manager is not None:
                try:
                    better = manager.get_mime_type(path, skip_system_query=True)
                except Exception:
                    better = None
                if better:
                    mime_name = ApplicationManager.normalize_mime_type(better)

        key = (mime_name or "", bool(is_executable))
        cached = self._mime_icon_cache.get(key)
        if cached is not None:
            return cached

        icon = QIcon()
        candidates = []
        if is_executable:
            candidates.append('application-x-executable')
        if mime_name:
            candidates.append(mime_name.replace('/', '-'))
            try:
                generic = self._mime_db.mimeTypeForName(mime_name).genericIconName()
                if generic:
                    candidates.append(generic)
            except Exception:
                pass
            major = mime_name.split('/', 1)[0]
            candidates.append({
                'text': 'text-x-generic', 'image': 'image-x-generic',
                'audio': 'audio-x-generic', 'video': 'video-x-generic',
            }.get(major, 'application-octet-stream'))
        # Files without a recognised type are mostly small text files
        # (LICENSE, .gitignore, ...): a document icon reads better than '?'.
        candidates += ['text-x-generic', 'text-plain']
        for name in candidates:
            icon = QIcon.fromTheme(name)
            if not icon.isNull():
                break
        if icon.isNull():
            icon = self._icon_provider.icon(QFileIconProvider.IconType.File)
        self._mime_icon_cache[key] = icon
        return icon

    def _apply_emblems(self, base_icon: QIcon, emblems) -> QIcon:
        key = (base_icon.cacheKey(), tuple(emblems))
        cached = self._overlay_cache.get(key)
        if cached is not None:
            return cached
        pm = base_icon.pixmap(self._base_icon_size)
        if pm.isNull():
            return base_icon
        painter = QPainter(pm)
        try:
            offset = 0
            for names in emblems:
                ov = self._overlay_pixmap(names)
                painter.drawPixmap(pm.width() - ov.width() - offset, pm.height() - ov.height(), ov)
                offset += ov.width() - 2
        finally:
            painter.end()
        icon = QIcon(pm)
        self._overlay_cache[key] = icon
        return icon

    # Kept for API compatibility.
    def _apply_overlays(self, base_icon, is_symlink=False, is_executable=False):
        emblems = []
        if is_symlink:
            emblems.append(('emblem-symbolic-link', 'emblem-symlink'))
        return self._apply_emblems(base_icon, emblems) if emblems else base_icon

    def _overlay_pixmap(self, icon_names):
        for name in icon_names:
            icon = QIcon.fromTheme(name)
            if not icon.isNull():
                pm = icon.pixmap(self._overlay_icon_size)
                if not pm.isNull():
                    return pm
        pm = QPixmap(self._overlay_icon_size)
        pm.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pm)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self.palette().color(QPalette.ColorRole.Text))
        painter.drawEllipse(0, 0, pm.width(), pm.height())
        painter.end()
        return pm

    def changeEvent(self, e):
        super().changeEvent(e)
        if e is not None and e.type() in (QEvent.Type.StyleChange, QEvent.Type.PaletteChange):
            # Icon theme or colours changed: drop cached icons.
            self._mime_icon_cache.clear()
            self._overlay_cache.clear()
            self.source_model.clear_icons()
