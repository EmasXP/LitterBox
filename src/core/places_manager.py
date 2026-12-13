"""
Places management for LitterBox

Implements the XDG User Directories standard plus bookmark support shared
with other file managers:

- GTK bookmarks (``$XDG_CONFIG_HOME/gtk-3.0/bookmarks``), used by
  Nautilus, Nemo, Thunar, Caja and GTK file choosers (read/write)
- KDE places (``$XDG_DATA_HOME/user-places.xbel``), used by Dolphin and
  the KDE file dialog (read/write; user-added local folders)
"""
import os
import subprocess
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import List, Optional
from urllib.parse import quote, unquote, urlparse


def _config_home() -> Path:
    return Path(os.environ.get('XDG_CONFIG_HOME') or (Path.home() / '.config'))


def _data_home() -> Path:
    return Path(os.environ.get('XDG_DATA_HOME') or (Path.home() / '.local' / 'share'))


def path_to_uri(path: str) -> str:
    """Encode a local path as a ``file://`` URI (spaces etc. percent-encoded)."""
    return 'file://' + quote(path, safe="/!$&'()*+,;=:@~-._")


def uri_to_path(uri: str) -> Optional[str]:
    """Decode a ``file://`` URI to a local path, or None for other schemes."""
    if not uri.startswith('file://'):
        return None
    try:
        parsed = urlparse(uri)
    except ValueError:
        return None
    if parsed.netloc not in ('', 'localhost'):
        return None
    return unquote(parsed.path) or None


class PlaceItem:
    """Represents a place (directory) in the sidebar"""

    def __init__(self, name: str, path: str, icon: Optional[str] = None, builtin: bool = False):
        """
        Args:
            name: Display name for the place
            path: Absolute path to the directory
            icon: Optional icon name
            builtin: True if this is a standard XDG directory
        """
        self.name = name
        self.path = path
        self.icon = icon
        self.builtin = builtin

    def exists(self) -> bool:
        """Check if the place directory exists"""
        return Path(self.path).exists()

    def __repr__(self):
        return f"PlaceItem(name={self.name!r}, path={self.path!r}, builtin={self.builtin})"


class PlacesManager:
    """
    Manages the Places entries using XDG standards.

    Standard XDG directories: DESKTOP, DOCUMENTS, DOWNLOAD, MUSIC, PICTURES,
    VIDEOS, TEMPLATES (optional), PUBLICSHARE (optional).
    """

    # Standard XDG directory types in the order they should appear
    XDG_DIRS = [
        ('DESKTOP', 'Desktop', 'user-desktop'),
        ('DOCUMENTS', 'Documents', 'folder-documents'),
        ('DOWNLOAD', 'Downloads', 'folder-downloads'),
        ('MUSIC', 'Music', 'folder-music'),
        ('PICTURES', 'Pictures', 'folder-pictures'),
        ('VIDEOS', 'Videos', 'folder-videos'),
        ('TEMPLATES', 'Templates', 'folder-templates'),
        ('PUBLICSHARE', 'Public', 'folder-publicshare'),
    ]

    def __init__(self):
        self._xdg_dirs_cache: Optional[List[PlaceItem]] = None
        self._bookmarks_cache: Optional[List[PlaceItem]] = None

    @staticmethod
    def bookmarks_file() -> Path:
        return _config_home() / 'gtk-3.0' / 'bookmarks'

    @staticmethod
    def kde_places_file() -> Path:
        return _data_home() / 'user-places.xbel'

    @staticmethod
    def _should_write_kde_places() -> bool:
        xbel = PlacesManager.kde_places_file()
        if xbel.is_file():
            return True
        desktop = os.environ.get('XDG_CURRENT_DESKTOP', '').lower()
        return 'kde' in desktop or 'plasma' in desktop

    def get_xdg_user_dir(self, dir_type: str) -> Optional[str]:
        """Get an XDG user directory path using the ``xdg-user-dir`` command."""
        try:
            result = subprocess.run(
                ['xdg-user-dir', dir_type],
                capture_output=True, text=True, timeout=2, check=False
            )
            if result.returncode == 0:
                path = result.stdout.strip()
                # xdg-user-dir returns $HOME for unconfigured types.
                if path and path != str(Path.home()):
                    return path
        except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
            pass
        return None

    def _parse_user_dirs_file(self) -> dict:
        """Parse ``user-dirs.dirs`` (the file xdg-user-dir itself reads)."""
        dirs = {}
        config_file = _config_home() / 'user-dirs.dirs'
        if not config_file.exists():
            return dirs
        home = str(Path.home())
        try:
            with open(config_file, 'r', encoding='utf-8') as f:
                for line in f:
                    line = line.strip()
                    if not line or line.startswith('#') or '=' not in line:
                        continue
                    key, value = line.split('=', 1)
                    value = value.strip().strip('"\'')
                    if value == '$HOME':
                        value = home
                    elif value.startswith('$HOME/'):
                        value = str(Path(home) / value[6:])
                    elif not value.startswith('/'):
                        continue  # spec: only absolute or $HOME-relative paths
                    dirs[key.strip()] = value
        except (OSError, UnicodeDecodeError):
            pass
        return dirs

    def get_xdg_directories(self, force_refresh: bool = False) -> List[PlaceItem]:
        """Home, the XDG user directories that exist, and the filesystem root."""
        if self._xdg_dirs_cache is not None and not force_refresh:
            return self._xdg_dirs_cache

        home = str(Path.home())
        places = [PlaceItem('Home', home, 'user-home', builtin=True)]
        user_dirs_config = self._parse_user_dirs_file()

        for dir_type, default_name, icon in self.XDG_DIRS:
            # The config file is authoritative and cheap to read; only ask
            # the helper when it has no entry for this type.
            path = user_dirs_config.get(f'XDG_{dir_type}_DIR')
            if not path:
                path = self.get_xdg_user_dir(dir_type)
            if not path:
                path = str(Path.home() / default_name)
            if path and path != home and Path(path).is_dir():
                places.append(PlaceItem(Path(path).name, path, icon, builtin=True))

        places.append(PlaceItem('Root', '/', 'drive-harddisk', builtin=True))
        self._xdg_dirs_cache = places
        return places

    @staticmethod
    def _read_bookmark_lines(bookmarks_file: Path) -> List[str]:
        try:
            with open(bookmarks_file, 'r', encoding='utf-8') as f:
                return [line.rstrip('\n') for line in f if line.strip()]
        except (OSError, UnicodeDecodeError):
            return []

    def _parse_gtk_bookmarks(self) -> List[PlaceItem]:
        """Parse GTK bookmarks: one ``file:///path [optional label]`` per line."""
        bookmarks = []
        for line in self._read_bookmark_lines(self.bookmarks_file()):
            parts = line.strip().split(None, 1)
            path = uri_to_path(parts[0])
            if not path:
                continue  # remote locations (sftp://, smb://) are not supported
            label = parts[1].strip() if len(parts) > 1 else ''
            if Path(path).is_dir():
                bookmarks.append(PlaceItem(label or Path(path).name or path, path, 'folder', builtin=False))
        return bookmarks

    @staticmethod
    def _is_kde_user_bookmark(bm: ET.Element) -> bool:
        meta = {el.tag.rsplit('}', 1)[-1]: (el.text or '').strip() for el in bm.iter()}
        if meta.get('isSystemItem') == 'true' or meta.get('IsHidden') == 'true':
            return False
        if meta.get('OnlyInApp'):
            return False
        return True

    def _parse_kde_places(self) -> List[PlaceItem]:
        """User-added local folders from KDE's ``user-places.xbel``."""
        xbel = self.kde_places_file()
        if not xbel.is_file():
            return []
        try:
            root = ET.parse(xbel).getroot()
        except (ET.ParseError, OSError):
            return []
        places = []
        for bm in root.iter('bookmark'):
            path = uri_to_path(bm.get('href') or '')
            if not path or not self._is_kde_user_bookmark(bm):
                continue
            meta = {el.tag.rsplit('}', 1)[-1]: (el.text or '').strip() for el in bm.iter()}
            if Path(path).is_dir():
                title = (bm.findtext('title') or '').strip() or Path(path).name
                places.append(PlaceItem(title, path, meta.get('icon') or 'folder', builtin=False))
        return places

    @staticmethod
    def _write_lines_atomic(target_file: Path, lines: List[str]) -> bool:
        try:
            target_file.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=target_file.parent, prefix='.bookmarks-')
            with os.fdopen(fd, 'w', encoding='utf-8') as f:
                f.writelines(line + '\n' for line in lines)
            os.replace(tmp, target_file)
            return True
        except OSError:
            return False

    @staticmethod
    def _write_xbel_atomic(xbel: Path, tree: ET.ElementTree) -> bool:
        ET.register_namespace('bookmark', 'http://www.freedesktop.org/standards/desktop-bookmarks')
        ET.register_namespace('kdepriv', 'http://www.kde.org/kdepriv')
        ET.register_namespace('mime', 'http://www.freedesktop.org/standards/shared-mime-info')
        try:
            xbel.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(dir=xbel.parent, prefix='.user-places-')
            with os.fdopen(fd, 'wb') as f:
                tree.write(f, encoding='utf-8', xml_declaration=True)
            os.replace(tmp, xbel)
            return True
        except OSError:
            return False

    def _load_xbel_tree(self, create: bool = False) -> Optional[ET.ElementTree]:
        xbel = self.kde_places_file()
        if xbel.is_file():
            try:
                return ET.parse(xbel)
            except (ET.ParseError, OSError):
                return None
        if not create:
            return None
        root = ET.Element('xbel')
        return ET.ElementTree(root)

    def _add_kde_bookmark(self, path: str, label: str) -> bool:
        if not self._should_write_kde_places():
            return False
        tree = self._load_xbel_tree(create=True)
        if tree is None:
            return False
        root = tree.getroot()
        target = os.path.normpath(path)
        for bm in root.findall('bookmark'):
            existing = uri_to_path(bm.get('href') or '')
            if existing and os.path.normpath(existing) == target and self._is_kde_user_bookmark(bm):
                return False
        bm = ET.SubElement(root, 'bookmark', {'href': path_to_uri(path)})
        title_el = ET.SubElement(bm, 'title')
        title_el.text = label
        info_el = ET.SubElement(bm, 'info')
        meta_fd = ET.SubElement(info_el, 'metadata', {'owner': 'http://freedesktop.org'})
        ET.SubElement(meta_fd, '{http://www.freedesktop.org/standards/desktop-bookmarks}icon', {'name': 'folder'})
        return self._write_xbel_atomic(self.kde_places_file(), tree)

    def _remove_kde_bookmark(self, target: str) -> bool:
        tree = self._load_xbel_tree(create=False)
        if tree is None:
            return False
        root = tree.getroot()
        removed = False
        for bm in list(root.findall('bookmark')):
            existing = uri_to_path(bm.get('href') or '')
            if existing and os.path.normpath(existing) == target and self._is_kde_user_bookmark(bm):
                root.remove(bm)
                removed = True
        if not removed:
            return False
        return self._write_xbel_atomic(self.kde_places_file(), tree)

    def _rename_kde_bookmark(self, target: str, new_label: str) -> bool:
        tree = self._load_xbel_tree(create=False)
        if tree is None:
            return False
        root = tree.getroot()
        changed = False
        for bm in root.findall('bookmark'):
            existing = uri_to_path(bm.get('href') or '')
            if existing and os.path.normpath(existing) == target and self._is_kde_user_bookmark(bm):
                title_el = bm.find('title')
                if title_el is None:
                    title_el = ET.SubElement(bm, 'title')
                title_el.text = new_label
                changed = True
        if not changed:
            return False
        return self._write_xbel_atomic(self.kde_places_file(), tree)

    def _reorder_kde_bookmarks(self, ordered_targets: List[str]) -> bool:
        tree = self._load_xbel_tree(create=False)
        if tree is None:
            return False
        root = tree.getroot()
        order_index = {p: idx for idx, p in enumerate(ordered_targets)}
        user_bms = []
        for bm in list(root.findall('bookmark')):
            existing = uri_to_path(bm.get('href') or '')
            if existing and self._is_kde_user_bookmark(bm):
                norm = os.path.normpath(existing)
                if norm in order_index:
                    user_bms.append((order_index[norm], bm))
                    root.remove(bm)
        if not user_bms:
            return False
        user_bms.sort(key=lambda pair: pair[0])
        for _idx, bm in user_bms:
            root.append(bm)
        return self._write_xbel_atomic(self.kde_places_file(), tree)

    def get_bookmarks(self, force_refresh: bool = False) -> List[PlaceItem]:
        """User bookmarks (GTK first, then KDE-only ones), de-duplicated."""
        if self._bookmarks_cache is not None and not force_refresh:
            return self._bookmarks_cache
        result: List[PlaceItem] = []
        seen = set()
        for item in self._parse_gtk_bookmarks() + self._parse_kde_places():
            key = os.path.normpath(item.path)
            if key not in seen:
                seen.add(key)
                result.append(item)
        self._bookmarks_cache = result
        return result

    def get_all_places(self, force_refresh: bool = False) -> List[PlaceItem]:
        """XDG directories followed by bookmarks."""
        places = list(self.get_xdg_directories(force_refresh))
        places.extend(self.get_bookmarks(force_refresh))
        return places

    def is_bookmarked(self, path: str) -> bool:
        target = os.path.normpath(str(Path(path).resolve()))
        for line in self._read_bookmark_lines(self.bookmarks_file()):
            existing = uri_to_path(line.strip().split(None, 1)[0])
            if existing and os.path.normpath(existing) == target:
                return True
        for item in self._parse_kde_places():
            if os.path.normpath(item.path) == target:
                return True
        return False

    def add_bookmark(self, path: str, label: Optional[str] = None) -> bool:
        """Append a bookmark to GTK bookmarks (and KDE user-places.xbel when applicable).

        Returns False if the path is not a directory or is already bookmarked.
        """
        path_obj = Path(path)
        if not path_obj.is_dir():
            return False
        path = str(path_obj.resolve())
        label = (label or path_obj.name).replace('\n', ' ').strip()
        if self.is_bookmarked(path):
            return False

        bookmarks_file = self.bookmarks_file()
        try:
            bookmarks_file.parent.mkdir(parents=True, exist_ok=True)
            needs_newline = False
            if bookmarks_file.exists():
                with open(bookmarks_file, 'rb') as f:
                    data = f.read()
                needs_newline = bool(data) and not data.endswith(b'\n')
            entry = path_to_uri(path) + (f' {label}' if label else '')
            with open(bookmarks_file, 'a', encoding='utf-8') as f:
                if needs_newline:
                    f.write('\n')
                f.write(entry + '\n')
        except OSError:
            return False
        self._add_kde_bookmark(path, label or path_obj.name)
        self._bookmarks_cache = None
        return True

    def remove_bookmark(self, path: str) -> bool:
        """Remove every bookmark pointing at ``path`` from GTK and KDE files."""
        target = os.path.normpath(str(Path(path).resolve()))
        removed_gtk = False
        bookmarks_file = self.bookmarks_file()
        if bookmarks_file.exists():
            lines = self._read_bookmark_lines(bookmarks_file)
            kept = []
            for line in lines:
                existing = uri_to_path(line.strip().split(None, 1)[0])
                if existing and os.path.normpath(existing) == target:
                    continue
                kept.append(line)
            if len(kept) != len(lines):
                removed_gtk = self._write_lines_atomic(bookmarks_file, kept)
        removed_kde = self._remove_kde_bookmark(target)
        if removed_gtk or removed_kde:
            self._bookmarks_cache = None
            return True
        return False

    def rename_bookmark(self, path: str, new_label: str) -> bool:
        """Change the display label of a bookmarked folder."""
        clean = (new_label or '').replace('\n', ' ').strip()
        if not clean:
            return False
        target = os.path.normpath(str(Path(path).resolve()))
        changed_gtk = False
        bookmarks_file = self.bookmarks_file()
        if bookmarks_file.exists():
            lines = self._read_bookmark_lines(bookmarks_file)
            updated = []
            for line in lines:
                uri = line.strip().split(None, 1)[0]
                existing = uri_to_path(uri)
                if existing and os.path.normpath(existing) == target:
                    updated.append(f"{uri} {clean}")
                    changed_gtk = True
                else:
                    updated.append(line)
            if changed_gtk:
                changed_gtk = self._write_lines_atomic(bookmarks_file, updated)
        changed_kde = self._rename_kde_bookmark(target, clean)
        if changed_gtk or changed_kde:
            self._bookmarks_cache = None
            return True
        return False

    def reorder_bookmarks(self, ordered_paths: List[str]) -> bool:
        """Reorder user bookmarks to match ``ordered_paths``."""
        targets = [os.path.normpath(str(Path(p).resolve())) for p in ordered_paths]
        order_index = {p: i for i, p in enumerate(targets)}
        changed_gtk = False
        bookmarks_file = self.bookmarks_file()
        if bookmarks_file.exists():
            lines = self._read_bookmark_lines(bookmarks_file)
            matched = []
            other = []
            for line in lines:
                existing = uri_to_path(line.strip().split(None, 1)[0])
                norm = os.path.normpath(existing) if existing else None
                if norm in order_index:
                    matched.append((order_index[norm], line))
                else:
                    other.append(line)
            if matched:
                matched.sort(key=lambda pair: pair[0])
                new_lines = [line for _i, line in matched] + other
                if new_lines != lines:
                    changed_gtk = self._write_lines_atomic(bookmarks_file, new_lines)
        changed_kde = self._reorder_kde_bookmarks(targets)
        if changed_gtk or changed_kde:
            self._bookmarks_cache = None
            return True
        return False

    def clear_cache(self):
        """Clear all cached data"""
        self._xdg_dirs_cache = None
        self._bookmarks_cache = None
