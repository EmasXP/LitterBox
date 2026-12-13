"""
Desktop applications, MIME types and default-application resolution.

Implements the relevant freedesktop.org specifications directly instead of
spawning helper processes for every lookup:

- Desktop Entry Specification: parsing, localized names, ``Exec`` field
  codes, ``Terminal``, ``TryExec``, ``OnlyShowIn``/``NotShowIn``, ``Path``
- Desktop file IDs and XDG data-dir precedence (user entries override
  system entries with the same ID)
- MIME Applications Associations (``mimeapps.list``, including
  desktop-specific ``$desktop-mimeapps.list`` files)
- MIME detection through ``QMimeDatabase`` (the shared-mime-info database,
  which is also what ``xdg-mime``/``kmimetypefinder`` consult)

Use :func:`get_application_manager` to share one cached instance.
"""
from __future__ import annotations

import glob
import mimetypes
import os
import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Tuple

from core import terminal

try:  # QtCore is always available in the app; keep the module importable without it.
    from PyQt6.QtCore import QMimeDatabase
except Exception:  # pragma: no cover
    QMimeDatabase = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# XDG base directories
# ---------------------------------------------------------------------------
def _env_dirs(var: str, default: str) -> List[str]:
    value = os.environ.get(var) or default
    return [d for d in value.split(':') if d]


def xdg_config_home() -> str:
    return os.environ.get('XDG_CONFIG_HOME') or os.path.join(os.path.expanduser('~'), '.config')


def xdg_data_home() -> str:
    return os.environ.get('XDG_DATA_HOME') or os.path.join(os.path.expanduser('~'), '.local', 'share')


def xdg_config_dirs() -> List[str]:
    return _env_dirs('XDG_CONFIG_DIRS', '/etc/xdg')


def xdg_data_dirs() -> List[str]:
    return _env_dirs('XDG_DATA_DIRS', '/usr/local/share:/usr/share')


def current_desktops() -> List[str]:
    return [d for d in os.environ.get('XDG_CURRENT_DESKTOP', '').split(':') if d]


def _locale_candidates() -> List[str]:
    """Locale keys to try for ``Name[...]``, most specific first."""
    langs: List[str] = []
    language = os.environ.get('LANGUAGE', '')
    for var in ('LC_ALL', 'LC_MESSAGES', 'LANG'):
        if os.environ.get(var):
            langs.append(os.environ[var])
            break
    if language:
        langs = language.split(':') + langs
    result: List[str] = []
    for lang in langs:
        lang = lang.split('.')[0].split('@')[0]
        if not lang or lang in ('C', 'POSIX'):
            continue
        for candidate in (lang, lang.split('_')[0]):
            if candidate not in result:
                result.append(candidate)
    return result


def _unescape(value: str) -> str:
    """Undo Desktop Entry string escapes (\\s, \\n, \\t, \\r, \\\\)."""
    if '\\' not in value:
        return value
    out = []
    i = 0
    mapping = {'s': ' ', 'n': '\n', 't': '\t', 'r': '\r', '\\': '\\'}
    while i < len(value):
        c = value[i]
        if c == '\\' and i + 1 < len(value) and value[i + 1] in mapping:
            out.append(mapping[value[i + 1]])
            i += 2
            continue
        out.append(c)
        i += 1
    return ''.join(out)


def _split_list(value: str) -> List[str]:
    return [item.strip() for item in value.split(';') if item.strip()]


def _parse_bool(value: str) -> bool:
    return value.strip().lower() in ('true', '1', 'yes')


def parse_ini_groups(path: str) -> Dict[str, Dict[str, str]]:
    """Parse a freedesktop-style ini file into ``{group: {key: value}}``.

    Tolerant: duplicate keys keep the first value, malformed lines are
    ignored and keys keep their case (``configparser`` would lowercase them).
    """
    groups: Dict[str, Dict[str, str]] = {}
    current: Optional[Dict[str, str]] = None
    try:
        with open(path, 'r', encoding='utf-8', errors='replace') as f:
            for raw in f:
                line = raw.strip()
                if not line or line.startswith('#'):
                    continue
                if line.startswith('[') and line.endswith(']'):
                    current = groups.setdefault(line[1:-1], {})
                    continue
                if current is None or '=' not in line:
                    continue
                key, value = line.split('=', 1)
                key = key.strip()
                if key not in current:
                    current[key] = value.strip()
    except OSError:
        pass
    return groups


class DesktopApplication:
    """Represents a desktop application (one ``.desktop`` file)."""

    # Class-level defaults so instances built without parsing (tests,
    # object.__new__) still have every attribute.
    desktop_id = ''
    comment = ''
    generic_name = ''
    terminal = False
    try_exec = ''
    working_dir = ''
    only_show_in: List[str] = []
    not_show_in: List[str] = []
    app_type = 'Application'

    def __init__(self, desktop_file_path: str, desktop_id: str = ''):
        self.path = desktop_file_path
        self.desktop_id = desktop_id or os.path.basename(desktop_file_path)
        self.name = ""
        self.exec_command = ""
        self.icon = ""
        self.mime_types: List[str] = []
        self.categories: List[str] = []
        self.no_display = False
        self.hidden = False
        self._parse_desktop_file()

    @classmethod
    def from_executable(cls, executable_path: str) -> 'DesktopApplication':
        """Create an ad-hoc application entry for an arbitrary binary."""
        app = cls.__new__(cls)
        app.path = executable_path
        app.desktop_id = ''
        app.name = os.path.basename(executable_path) or executable_path
        app.generic_name = executable_path
        app.comment = executable_path
        app.exec_command = f"{shlex.quote(executable_path)} %f"
        app.icon = 'application-x-executable'
        app.mime_types = []
        app.categories = []
        app.no_display = False
        app.hidden = False
        app.terminal = False
        app.try_exec = ''
        app.working_dir = ''
        app.only_show_in = []
        app.not_show_in = []
        app.app_type = 'Application'
        return app

    def _parse_desktop_file(self):
        entry = parse_ini_groups(self.path).get('Desktop Entry')
        if not entry:
            return

        def localized(key: str) -> str:
            for loc in _locale_candidates():
                value = entry.get(f'{key}[{loc}]')
                if value:
                    return _unescape(value)
            return _unescape(entry.get(key, ''))

        self.app_type = entry.get('Type', 'Application')
        self.name = localized('Name')
        self.generic_name = localized('GenericName')
        self.comment = localized('Comment')
        self.exec_command = _unescape(entry.get('Exec', ''))
        self.icon = _unescape(entry.get('Icon', ''))
        self.try_exec = _unescape(entry.get('TryExec', ''))
        self.working_dir = _unescape(entry.get('Path', ''))
        self.terminal = _parse_bool(entry.get('Terminal', 'false'))
        self.no_display = _parse_bool(entry.get('NoDisplay', 'false'))
        self.hidden = _parse_bool(entry.get('Hidden', 'false'))
        self.mime_types = _split_list(entry.get('MimeType', ''))
        self.categories = _split_list(entry.get('Categories', ''))
        self.only_show_in = _split_list(entry.get('OnlyShowIn', ''))
        self.not_show_in = _split_list(entry.get('NotShowIn', ''))

    # Kept for backward compatibility with older callers.
    def _parse_desktop_file_manual(self):  # pragma: no cover
        self._parse_desktop_file()

    def can_handle_mime_type(self, mime_type: str) -> bool:
        """Check if this application can handle the given MIME type"""
        return mime_type in self.mime_types

    def is_installed(self) -> bool:
        """False when ``TryExec`` names a program that is not installed."""
        if not self.try_exec:
            return True
        if os.path.isabs(self.try_exec):
            return os.access(self.try_exec, os.X_OK)
        return shutil.which(self.try_exec) is not None

    def shown_in_current_desktop(self) -> bool:
        desktops = current_desktops()
        if self.only_show_in and desktops and not set(self.only_show_in) & set(desktops):
            return False
        if self.not_show_in and set(self.not_show_in) & set(desktops):
            return False
        return True

    def should_be_visible(self) -> bool:
        """Check if this application should be offered to the user."""
        return bool(
            not self.hidden
            and self.name
            and self.exec_command
            and self.app_type == 'Application'
            and self.shown_in_current_desktop()
            and self.is_installed()
        )

    def get_command(self, files: List[str]) -> List[str]:
        """Expand the ``Exec`` line for ``files`` into an argv list.

        The Exec line is tokenized first and field codes are substituted
        afterwards, so file names are never subject to quote parsing.
        Files are appended when the Exec line has no file field code.
        """
        if not self.exec_command:
            return []
        try:
            tokens = shlex.split(self.exec_command)
        except ValueError:
            tokens = self.exec_command.split()

        used_files = False
        argv: List[str] = []
        first = files[0] if files else ''

        def inline(match: 're.Match[str]') -> str:
            nonlocal used_files
            code = match.group(1)
            if code in 'fFuU':
                used_files = True
                return first
            if code == 'c':
                return self.name
            if code == 'k':
                return self.path
            if code == '%':
                return '%'
            return ''  # %i inline, deprecated %d %D %n %N %v %m and unknown

        for tok in tokens:
            if tok in ('%f', '%u'):
                used_files = True
                if first:
                    argv.append(first)
                continue
            if tok in ('%F', '%U'):
                used_files = True
                argv.extend(files)
                continue
            if tok == '%i':
                if self.icon:
                    argv.extend(['--icon', self.icon])
                continue
            expanded = re.sub(r'%(.)', inline, tok)
            if expanded or not re.fullmatch(r'(%.)+', tok):
                argv.append(expanded)
        if not used_files:
            argv.extend(files)
        return argv

    def get_command_for_file(self, file_path: str) -> List[str]:
        """Get the command to run this application with the given file"""
        return self.get_command([file_path])

    def __repr__(self):
        return f"DesktopApplication({self.desktop_id!r}, name={self.name!r})"


# ---------------------------------------------------------------------------
# mimeapps.list resolution
# ---------------------------------------------------------------------------
class MimeAppsList:
    """Merged view of all ``mimeapps.list`` files, per the XDG spec."""

    def __init__(self):
        self._signature: Optional[Tuple] = None
        self._files: List[Dict[str, Dict[str, str]]] = []

    @staticmethod
    def candidate_files() -> List[str]:
        """``mimeapps.list`` paths in decreasing order of precedence."""
        dirs = [xdg_config_home(), *xdg_config_dirs(),
                os.path.join(xdg_data_home(), 'applications'),
                *[os.path.join(d, 'applications') for d in xdg_data_dirs()]]
        desktops = [d.lower() for d in current_desktops()]
        files: List[str] = []
        for d in dirs:
            for desktop in desktops:
                files.append(os.path.join(d, f'{desktop}-mimeapps.list'))
            files.append(os.path.join(d, 'mimeapps.list'))
        return files

    def _refresh(self):
        candidates = self.candidate_files()
        signature = []
        for path in candidates:
            try:
                st = os.stat(path)
                signature.append((path, st.st_mtime_ns, st.st_size))
            except OSError:
                signature.append((path, None, None))
        signature_t = tuple(signature)
        if signature_t == self._signature:
            return False
        self._signature = signature_t
        self._files = [parse_ini_groups(p) for p, mtime, _s in signature if mtime is not None]
        return True

    def generation(self) -> Tuple:
        self._refresh()
        return self._signature or ()

    def defaults_for(self, mime_type: str) -> List[str]:
        """Desktop IDs listed as default for ``mime_type``, in priority order."""
        self._refresh()
        result: List[str] = []
        for groups in self._files:
            for desktop_id in _split_list(groups.get('Default Applications', {}).get(mime_type, '')):
                if desktop_id not in result:
                    result.append(desktop_id)
        return result

    def added_for(self, mime_type: str) -> List[str]:
        """Desktop IDs from [Added Associations] minus removed ones."""
        self._refresh()
        result: List[str] = []
        removed: set = set()
        for groups in self._files:
            removed.update(_split_list(groups.get('Removed Associations', {}).get(mime_type, '')))
            for desktop_id in _split_list(groups.get('Added Associations', {}).get(mime_type, '')):
                if desktop_id not in result and desktop_id not in removed:
                    result.append(desktop_id)
        return result


class ApplicationManager:
    """Manages desktop applications and MIME types.

    The system works by:
    1. Determining a primary MIME type for a file
    2. Generating logical fallback MIME types (e.g., text/plain for text-like files)
    3. Querying applications for all MIME types in priority order
    4. Ranking applications with the user's defaults getting highest priority
    5. Using heuristics for better application discovery (editor detection, etc.)
    """

    _GENERIC_MIME_TYPES = {
        'text/plain',
        'application/octet-stream',
        'application/unknown',
        'inode/x-empty',
        'application/x-empty',
    }

    _EXTENSION_MIME_OVERRIDES = {
        '.bash': 'text/x-shellscript',
        '.fish': 'text/x-shellscript',
        '.ksh': 'text/x-shellscript',
        '.ps1': 'text/x-powershell',
        '.psm1': 'text/x-powershell',
        '.py': 'text/x-python',
        '.pyi': 'text/x-python',
        '.pyw': 'text/x-python',
        '.sh': 'text/x-shellscript',
        '.zsh': 'text/x-shellscript',
    }

    @staticmethod
    def normalize_mime_type(mime: Optional[str]) -> Optional[str]:
        if not mime:
            return None
        return mime.split(';', 1)[0].strip()

    @classmethod
    def is_generic_mime(cls, mime: Optional[str]) -> bool:
        if not mime:
            return True
        return mime.lower() in cls._GENERIC_MIME_TYPES

    SANDBOX_APP_DIRS = (
        '/var/lib/flatpak/exports/share/applications',
        '~/.local/share/flatpak/exports/share/applications',
        '/var/lib/snapd/desktop/applications',
        '/snap/*/current/usr/share/applications',
    )

    def __init__(self, extra_desktop_dirs: Optional[Iterable[str]] = None):
        self._applications_cache: Optional[List[DesktopApplication]] = None
        self._applications_by_id: Dict[str, DesktopApplication] = {}
        self._applications_signature: Optional[Tuple] = None
        self._mime_cache: Dict[str, List[DesktopApplication]] = {}
        self._rank_cache: Dict[Tuple, List[DesktopApplication]] = {}
        self._rank_generation: Optional[Tuple] = None
        self._extra_desktop_dirs = list(extra_desktop_dirs) if extra_desktop_dirs else []
        self._path_mime_cache: Dict[str, Tuple[int, int, str]] = {}
        self._editor_tokens_cache: Optional[set] = None
        self._mimeapps = MimeAppsList()
        self._mime_db = QMimeDatabase() if QMimeDatabase is not None else None
        mimetypes.init()

    # ------------------------------------------------------------------
    # MIME detection
    # ------------------------------------------------------------------
    def _detect_mime(self, file_path: str, content: bool) -> Optional[str]:
        if self._mime_db is None:
            return None
        try:
            if content:
                mime = self._mime_db.mimeTypeForFile(file_path)
            else:
                mime = self._mime_db.mimeTypeForFile(file_path, QMimeDatabase.MatchMode.MatchExtension)
            if mime.isValid():
                return mime.name()
        except Exception:
            pass
        return None

    def get_mime_type(self, file_path: str, skip_system_query: bool = False) -> str:
        """Get the MIME type for a file.

        ``skip_system_query=True`` matches by file name only (no content
        sniffing), which is what icon lookups in large folders need.
        Results are cached per path and invalidated when mtime/size change.
        """
        cache_signature: Optional[Tuple[int, int]] = None
        if file_path:
            try:
                stat_info = os.stat(file_path)
                cache_signature = (stat_info.st_mtime_ns, stat_info.st_size)
                cached = self._path_mime_cache.get(file_path)
                if cached and cached[0] == cache_signature[0] and cached[1] == cache_signature[1] \
                        and not skip_system_query:
                    return cached[2]
            except (OSError, ValueError):
                cache_signature = None

        resolved = self._resolve_mime(file_path, content=not skip_system_query)
        if cache_signature is not None and not skip_system_query:
            self._path_mime_cache[file_path] = (cache_signature[0], cache_signature[1], resolved)
        return resolved

    def _resolve_mime(self, file_path: str, content: bool) -> str:
        detected = self.normalize_mime_type(self._detect_mime(file_path, content))
        if detected and not self.is_generic_mime(detected):
            return detected

        guess, _ = mimetypes.guess_type(file_path)
        normalized_guess = self.normalize_mime_type(guess)
        if normalized_guess and not self.is_generic_mime(normalized_guess):
            return normalized_guess

        override = self._EXTENSION_MIME_OVERRIDES.get(Path(file_path).suffix.lower())
        if override:
            return override
        return detected or normalized_guess or 'application/octet-stream'

    def mime_comment(self, mime_type: str) -> str:
        """Human-readable description of a MIME type (e.g. 'PNG image')."""
        if self._mime_db is not None:
            try:
                mime = self._mime_db.mimeTypeForName(mime_type)
                if mime.isValid() and mime.comment():
                    return mime.comment()
            except Exception:
                pass
        return mime_type

    def _appears_to_be_text(self, file_path: str, max_bytes: int = 8192) -> bool:
        """Heuristically decide whether a file contains plain text."""
        try:
            with open(file_path, 'rb') as f:
                sample = f.read(max_bytes)
        except OSError:
            return False
        if not sample:
            return True
        if b'\0' in sample:
            return False
        try:
            sample.decode('utf-8')
            return True
        except UnicodeDecodeError:
            pass
        text = sample.decode('latin-1')
        printable = sum(1 for c in text if c.isprintable() or c.isspace())
        return (printable / len(text)) > 0.85

    def _get_mime_types_for_file(self, file_path: str) -> List[str]:
        """Get an ordered list of MIME types for a file.

        Returns a list starting with the primary MIME type, followed by logical
        fallbacks that applications might also support.
        """
        primary_mime = self.get_mime_type(file_path)
        mime_types = [primary_mime]

        if '/' not in primary_mime:
            return mime_types
        primary_type = primary_mime.split('/', 1)[0]

        def add(*items: str):
            for item in items:
                if item not in mime_types:
                    mime_types.append(item)

        if primary_type == 'text' and primary_mime != 'text/plain':
            add('text/plain')

        text_like_apps = {
            'application/json': ['text/json', 'text/plain'],
            'application/javascript': ['text/javascript', 'text/plain'],
            'application/xml': ['text/xml', 'text/plain'],
            'application/yaml': ['text/yaml', 'text/x-yaml', 'text/plain'],
            'application/x-yaml': ['application/yaml', 'text/yaml', 'text/plain'],
            'application/x-php': ['text/php', 'text/x-php', 'application/php', 'text/plain'],
            'application/x-python': ['text/python', 'text/x-python', 'text/plain'],
            'application/x-ruby': ['text/ruby', 'text/x-ruby', 'text/plain'],
            'application/x-perl': ['text/perl', 'text/x-perl', 'text/plain'],
            'application/x-shellscript': ['text/x-shellscript', 'application/x-sh', 'text/plain'],
            'application/x-sh': ['text/x-shellscript', 'application/x-shellscript', 'text/plain'],
            'application/x-powershell': ['text/x-powershell', 'text/plain'],
            'application/sql': ['text/x-sql', 'text/plain'],
            'application/toml': ['text/x-toml', 'text/plain'],
            'application/x-toml': ['application/toml', 'text/x-toml', 'text/plain'],
            'application/x-latex': ['text/x-tex', 'text/plain'],
            'application/x-tex': ['text/x-tex', 'text/plain'],
            'application/x-wine-extension-ini': ['text/x-ini', 'text/plain'],
            'application/x-java-properties': ['text/x-java', 'text/plain'],
            'application/graphql': ['text/x-graphql', 'text/plain'],
            'application/x-httpd-php': ['text/x-php', 'application/x-php', 'text/plain'],
        }
        add(*text_like_apps.get(primary_mime, []))

        if primary_mime.startswith('application/vnd.oasis.opendocument'):
            parts = primary_mime.split('.')
            if len(parts) >= 4 and 'text' in parts[-1]:
                add(*[v for v in (
                    'application/vnd.oasis.opendocument.text',
                    'application/vnd.oasis.opendocument.text-template',
                    'application/vnd.oasis.opendocument.text-master',
                    'application/x-extension-odt',
                    'application/x-extension-ott',
                ) if v != primary_mime])

        office_mappings = {
            'application/vnd.openxmlformats-officedocument.wordprocessingml.document': [
                'application/msword', 'application/x-doc'],
            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet': [
                'application/vnd.ms-excel', 'application/x-excel'],
            'application/vnd.openxmlformats-officedocument.presentationml.presentation': [
                'application/vnd.ms-powerpoint', 'application/x-powerpoint'],
            'application/msword': [
                'application/vnd.openxmlformats-officedocument.wordprocessingml.document'],
            'application/vnd.ms-excel': [
                'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'],
            'application/vnd.ms-powerpoint': [
                'application/vnd.openxmlformats-officedocument.presentationml.presentation'],
        }
        add(*office_mappings.get(primary_mime, []))

        if primary_mime == 'application/pdf':
            add('application/x-pdf', 'application/x-bzpdf', 'application/x-gzpdf')

        if primary_type == 'image':
            add(*{
                'image/jpeg': ['image/jpg'],
                'image/webp': ['image/png'],
                'image/bmp': ['image/x-bmp'],
                'image/tiff': ['image/tif'],
                'image/svg+xml': ['image/svg'],
            }.get(primary_mime, []))

        if primary_type == 'video':
            add(*{
                'video/mp4': ['video/mpeg4'],
                'video/avi': ['video/x-avi', 'video/msvideo'],
                'video/quicktime': ['video/mov'],
                'video/x-msvideo': ['video/avi'],
                'video/mkv': ['video/x-matroska'],
                'video/x-matroska': ['video/mkv'],
            }.get(primary_mime, []))

        if primary_type == 'audio':
            add(*{
                'audio/mpeg': ['audio/mp3', 'audio/x-mp3'],
                'audio/mp3': ['audio/mpeg'],
                'audio/ogg': ['audio/x-ogg'],
                'audio/wav': ['audio/x-wav', 'audio/wave'],
                'audio/vnd.wave': ['audio/wav', 'audio/x-wav'],
                'audio/flac': ['audio/x-flac'],
                'audio/aac': ['audio/x-aac'],
                'audio/x-ms-wma': ['audio/wma'],
            }.get(primary_mime, []))

        # Plain-text fallback for text-looking files with non-text MIME types.
        if 'text/plain' not in mime_types and primary_type not in ('text', 'image', 'audio', 'video'):
            if os.path.isfile(file_path) and self._appears_to_be_text(file_path):
                mime_types.append('text/plain')

        return mime_types

    # ------------------------------------------------------------------
    # Desktop entries
    # ------------------------------------------------------------------
    def _application_dirs(self) -> List[str]:
        """Application directories in decreasing precedence."""
        dirs = [os.path.join(xdg_data_home(), 'applications')]
        dirs += [os.path.join(d, 'applications') for d in xdg_data_dirs()]
        # Flatpak/Snap export dirs are normally in XDG_DATA_DIRS already, but
        # sessions started without the distro's profile scripts miss them.
        for pattern in self.SANDBOX_APP_DIRS:
            dirs += sorted(glob.glob(os.path.expanduser(pattern)))
        dirs += self._extra_desktop_dirs
        seen = set()
        ordered = []
        for d in dirs:
            norm = os.path.normpath(d)
            if norm not in seen:
                seen.add(norm)
                ordered.append(norm)
        return ordered

    def _dirs_signature(self, dirs: List[str]) -> Tuple:
        sig = []
        for d in dirs:
            try:
                sig.append((d, os.stat(d).st_mtime_ns))
            except OSError:
                sig.append((d, None))
        return tuple(sig)

    def _get_all_applications(self) -> List[DesktopApplication]:
        """All desktop applications, one per desktop-file ID (cached).

        Entries in higher-precedence directories (the user's) override
        system entries with the same ID, as the spec requires. The cache
        is rebuilt when an application directory changes (install/remove).
        """
        dirs = self._application_dirs()
        signature = self._dirs_signature(dirs)
        if self._applications_cache is not None and signature == self._applications_signature:
            return self._applications_cache

        by_id: Dict[str, DesktopApplication] = {}
        applications: List[DesktopApplication] = []
        for base in dirs:
            if not os.path.isdir(base):
                continue
            for root, _subdirs, files in os.walk(base):
                for filename in files:
                    if not filename.endswith('.desktop'):
                        continue
                    full = os.path.join(root, filename)
                    rel = os.path.relpath(full, base)
                    desktop_id = rel.replace(os.sep, '-')
                    if desktop_id in by_id:
                        continue
                    try:
                        app = DesktopApplication(full, desktop_id)
                    except Exception:
                        continue
                    by_id[desktop_id] = app
                    applications.append(app)

        self._applications_cache = applications
        self._applications_by_id = by_id
        self._applications_signature = signature
        self._mime_cache.clear()
        self._rank_cache.clear()
        self._editor_tokens_cache = None
        return applications

    def get_application_by_desktop_file(self, desktop_file: str) -> Optional[DesktopApplication]:
        """Look up a visible application by desktop-file ID (e.g. 'org.kde.kate.desktop')."""
        self._get_all_applications()
        app = self._applications_by_id.get(desktop_file)
        if app is not None and app.should_be_visible():
            return app
        return None

    def get_all_visible_applications(self) -> List[DesktopApplication]:
        """Every application the user could pick, sorted by name."""
        apps = [a for a in self._get_all_applications() if a.should_be_visible()]
        return sorted(apps, key=lambda a: a.name.lower())

    # ------------------------------------------------------------------
    # Defaults
    # ------------------------------------------------------------------
    def _mime_and_aliases(self, mime_type: str) -> List[str]:
        names = [mime_type]
        if self._mime_db is not None:
            try:
                mime = self._mime_db.mimeTypeForName(mime_type)
                if mime.isValid():
                    for name in [mime.name(), *mime.aliases()]:
                        if name not in names:
                            names.append(name)
            except Exception:
                pass
        return names

    def _get_system_default_for_mime_type(self, mime_type: str) -> Optional[DesktopApplication]:
        """The user's configured default application for a MIME type, if any."""
        for name in self._mime_and_aliases(mime_type):
            for desktop_id in self._mimeapps.defaults_for(name):
                app = self.get_application_by_desktop_file(desktop_id)
                if app is not None:
                    return app
        return None

    def get_default_application(self, file_path: str) -> Optional[DesktopApplication]:
        """Get the default application for a file.

        Tries each MIME type from _get_mime_types_for_file() in order until a
        configured default is found, then falls back to the best ranked app.
        """
        for mime_type in self._get_mime_types_for_file(file_path):
            app = self._get_system_default_for_mime_type(mime_type)
            if app:
                return app
        ranked = self.get_ranked_applications_for_file(file_path)
        return ranked[0] if ranked else None

    def get_applications_for_mime_type(self, mime_type: str) -> List[DesktopApplication]:
        """All visible applications that declare support for a MIME type."""
        apps_all = self._get_all_applications()
        if mime_type in self._mime_cache:
            return self._mime_cache[mime_type]
        apps = [a for a in apps_all if a.should_be_visible() and a.can_handle_mime_type(mime_type)]
        for desktop_id in self._mimeapps.added_for(mime_type):
            app = self.get_application_by_desktop_file(desktop_id)
            if app is not None and app not in apps:
                apps.append(app)
        apps.sort(key=lambda a: a.name.lower())
        self._mime_cache[mime_type] = apps
        return apps

    def get_applications_for_file(self, file_path: str) -> List[DesktopApplication]:
        """Applications that support any of the file's MIME types, by name."""
        all_apps = set()
        for mime_type in self._get_mime_types_for_file(file_path):
            all_apps.update(self.get_applications_for_mime_type(mime_type))
        return sorted(all_apps, key=lambda a: a.name.lower())

    def get_ranked_applications_for_file(self, file_path: str) -> List[DesktopApplication]:
        """Return suitable applications, best first.

        Scoring:
        - +100: the user's default for any of the MIME types
        - +50: declares the primary MIME type
        - +30: declares the first fallback MIME type
        - +15: declares a later fallback MIME type
        - +10: Office category for office documents
        - +5: editor heuristic for text files
        Ties are broken by name; duplicates (same name and Exec) are merged.
        """
        mime_types = self._get_mime_types_for_file(file_path)
        if not mime_types:
            return []

        generation = self._mimeapps.generation()
        if generation != self._rank_generation:
            self._rank_cache.clear()
            self._rank_generation = generation

        primary_mime = mime_types[0]
        file_ext = os.path.splitext(file_path)[1].lower()
        cache_key = (primary_mime, file_ext, tuple(mime_types))
        all_apps = self._get_all_applications()
        if cache_key in self._rank_cache:
            return self._rank_cache[cache_key]

        candidates: Dict[Tuple[str, str], Tuple[DesktopApplication, int]] = {}

        def add_with_score(app: DesktopApplication, score: int):
            key = (app.name, app.exec_command)
            prev = candidates.get(key)
            if prev is None or score > prev[1]:
                candidates[key] = (app, score)

        default_paths = set()
        for mime_type in mime_types:
            default_app = self._get_system_default_for_mime_type(mime_type)
            if default_app is not None:
                default_paths.add(default_app.path)

        added: Dict[str, int] = {}
        for i, mime_type in enumerate(mime_types):
            for desktop_id in self._mimeapps.added_for(mime_type):
                added.setdefault(desktop_id, i)

        primary_type = primary_mime.split('/')[0] if '/' in primary_mime else ''
        is_office = primary_mime.startswith(('application/vnd.oasis.opendocument',
                                             'application/vnd.openxmlformats-officedocument',
                                             'application/msword', 'application/vnd.ms-'))
        is_textual = primary_type == 'text' or primary_mime in (
            'application/json', 'application/javascript', 'application/xml',
            'application/x-php', 'application/x-python')
        editor_tokens = self._get_editor_exec_tokens() if is_textual else set()

        def mime_score(index: int) -> int:
            return 50 if index == 0 else 30 if index == 1 else 15

        for app in all_apps:
            if not app.should_be_visible():
                continue
            score = 0
            if app.path in default_paths:
                score = 100
            mt_set = set(app.mime_types)
            for i, mime_type in enumerate(mime_types):
                if mime_type in mt_set:
                    score = max(score, mime_score(i))
            if getattr(app, 'desktop_id', '') in added:
                score = max(score, mime_score(added[app.desktop_id]))
            # Editors and IDEs that don't declare text/plain (VS Code,
            # JetBrains IDEs, ...) are still sensible choices for text files.
            if (score == 0 and is_textual and not app.no_display
                    and {'TextEditor', 'IDE'} & set(app.categories)):
                score = 5
            if score and is_office and ('Office' in app.categories or 'WordProcessor' in app.categories):
                score += 10
            if score and editor_tokens:
                exec_base = os.path.basename(app.exec_command.split()[0]).lower() if app.exec_command else ''
                if any(tok in exec_base for tok in editor_tokens):
                    score += 5
            if score > 0:
                add_with_score(app, score)

        ranked = sorted(
            (a for a, _s in candidates.values()),
            key=lambda a: (-candidates[(a.name, a.exec_command)][1], a.name.lower())
        )
        self._rank_cache[cache_key] = ranked
        return ranked

    # --- Helper discovery routines -------------------------------------------------
    def _get_editor_exec_tokens(self) -> set:
        """Executable basenames of applications that look like text editors.

        Collected from installed applications that declare a text/* MIME type
        or belong to the Development/Utility/TextEditor categories, so the
        heuristic adapts to the user's system.
        """
        if self._editor_tokens_cache is not None:
            return self._editor_tokens_cache

        candidates = set()
        probable_categories = {'development', 'utility', 'texteditor'}
        for app in self._get_all_applications():
            if not app.should_be_visible():
                continue
            exec_cmd = app.exec_command.split()[0] if app.exec_command else ''
            exec_base = os.path.basename(exec_cmd).lower()
            if not exec_base:
                continue
            cats = {c.lower() for c in app.categories}
            if any(mt.startswith('text/') for mt in app.mime_types) or (probable_categories & cats):
                candidates.add(re.sub(r'(?:-bin)$', '', exec_base))

        if not candidates:
            candidates.update({'code', 'vim', 'nvim', 'nano', 'gedit', 'kate', 'emacs'})
        self._editor_tokens_cache = candidates
        return candidates

    def is_probable_editor(self, app: DesktopApplication) -> bool:
        """Heuristic check whether an application behaves like a text editor."""
        if not isinstance(app, DesktopApplication) or not app.exec_command:
            return False
        exec_cmd = app.exec_command.split()[0]
        exec_base = os.path.basename(exec_cmd).lower() if exec_cmd else ""
        if exec_base and any(tok in exec_base for tok in self._get_editor_exec_tokens()):
            return True
        if any(mt.startswith('text/') for mt in app.mime_types):
            return True
        return any(cat.lower() in {'texteditor', 'development'} for cat in app.categories)

    # ------------------------------------------------------------------
    # Changing defaults / launching
    # ------------------------------------------------------------------
    def set_default_application(self, mime_type: str, desktop_file: str) -> bool:
        """Make ``desktop_file`` the user's default for ``mime_type``."""
        try:
            subprocess.run(['xdg-mime', 'default', desktop_file, mime_type],
                           check=True, capture_output=True, timeout=10)
        except (subprocess.CalledProcessError, FileNotFoundError, subprocess.TimeoutExpired):
            if not self._write_default(mime_type, desktop_file):
                return False
        self._mime_cache.pop(mime_type, None)
        self._rank_cache.clear()
        return True

    @staticmethod
    def _write_default(mime_type: str, desktop_file: str) -> bool:
        """Fallback writer for ~/.config/mimeapps.list when xdg-mime is missing."""
        path = os.path.join(xdg_config_home(), 'mimeapps.list')
        try:
            lines = Path(path).read_text(encoding='utf-8').splitlines() if os.path.exists(path) else []
        except OSError:
            return False
        out: List[str] = []
        section = None
        written = False
        for line in lines:
            stripped = line.strip()
            if stripped.startswith('[') and stripped.endswith(']'):
                if section == 'Default Applications' and not written:
                    out.append(f'{mime_type}={desktop_file};')
                    written = True
                section = stripped[1:-1]
            elif section == 'Default Applications' and stripped.split('=', 1)[0].strip() == mime_type:
                if not written:
                    out.append(f'{mime_type}={desktop_file};')
                    written = True
                continue
            out.append(line)
        if not written:
            # Either the section is last (append to it) or missing (create it).
            if section != 'Default Applications':
                out.append('[Default Applications]')
            out.append(f'{mime_type}={desktop_file};')
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmp = path + '.litterbox-tmp'
            Path(tmp).write_text('\n'.join(out) + '\n', encoding='utf-8')
            os.replace(tmp, path)
            return True
        except OSError:
            return False

    def set_default_application_for_file(self, file_path: str, desktop_file: str) -> bool:
        """Set the default application for a file's type"""
        return self.set_default_application(self.get_mime_type(file_path), desktop_file)

    def open_with_application(self, file_path: str, application: DesktopApplication) -> Tuple[bool, str]:
        """Open ``file_path`` with ``application``."""
        return self.open_files_with_application([file_path], application)

    def open_files_with_application(self, file_paths: List[str],
                                    application: DesktopApplication) -> Tuple[bool, str]:
        """Launch ``application`` for one or more files.

        Applications whose Exec line only takes a single file (%f/%u) are
        started once per file, as the spec requires.
        """
        if not file_paths:
            return False, "No files to open."
        exec_line = application.exec_command or ''
        multi = bool(re.search(r'%[FU]', exec_line)) or not re.search(r'%[fu]', exec_line)
        batches = [file_paths] if multi else [[p] for p in file_paths]
        for batch in batches:
            command = application.get_command(batch)
            if not command:
                return False, "The application has no command to run."
            cwd = application.working_dir or os.path.dirname(os.path.abspath(batch[0]))
            if not os.path.isdir(cwd):
                cwd = os.path.expanduser('~')
            if application.terminal:
                ok, error = terminal.run_in_terminal(command, cwd=cwd)
            else:
                ok, error = terminal.launch_detached(command, cwd=cwd)
            if not ok:
                return False, error
        return True, ""


_shared_manager: Optional[ApplicationManager] = None


def get_application_manager() -> ApplicationManager:
    """Return the process-wide :class:`ApplicationManager` (created lazily)."""
    global _shared_manager
    if _shared_manager is None:
        _shared_manager = ApplicationManager()
    return _shared_manager
