"""
File operations and utilities.

Everything here is synchronous and UI-free; callers decide which thread to
run it on. Functions that can fail return ``(success, message)`` tuples so the
UI can show a human-readable reason.
"""
from __future__ import annotations

import os
import shutil
import stat
import struct
import subprocess
import uuid
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from core import terminal

# Longest single path component most Linux filesystems accept (bytes).
NAME_MAX = 255


def validate_filename(name: str) -> Optional[str]:
    """Return a human-readable reason why ``name`` is not a valid file name.

    Returns ``None`` when the name is acceptable. A valid name is a single
    path component: it cannot be empty, contain a path separator or NUL, be
    ``.``/``..``, or exceed the filesystem's component length limit.
    """
    if not name or not name.strip():
        return "Invalid filename: the name cannot be empty."
    if '/' in name or '\\' in name:
        return "Invalid filename: the name cannot contain '/' or '\\'."
    if '\x00' in name:
        return "Invalid filename: the name cannot contain a NUL character."
    if name in ('.', '..'):
        return "Invalid filename: '.' and '..' are reserved names."
    if len(os.fsencode(name)) > NAME_MAX:
        return "Invalid filename: the name is too long."
    return None


def _exists_message(name: str) -> str:
    return f"A file or folder named '{name}' already exists in this location."


class FileOperations:
    @staticmethod
    def get_file_info(path) -> Optional[Dict]:
        """Return information about ``path`` or ``None`` if it does not exist.

        Symbolic links are reported with information about their target.
        Broken links (whose target is missing) are still reported, using the
        link itself, so they can be seen and removed.
        """
        path_obj = Path(path)
        try:
            lst = os.lstat(path_obj)
        except OSError:
            return None
        is_symlink = stat.S_ISLNK(lst.st_mode)
        is_broken_link = False
        st = lst
        if is_symlink:
            try:
                st = os.stat(path_obj)
            except OSError:
                is_broken_link = True
        return FileOperations._info_from_stat(path_obj.name, str(path_obj), st,
                                              is_symlink, is_broken_link)

    @staticmethod
    def _info_from_stat(name: str, path: str, st: os.stat_result,
                        is_symlink: bool, is_broken_link: bool) -> Dict:
        mode = st.st_mode
        is_dir = stat.S_ISDIR(mode) and not is_broken_link
        return {
            'name': name,
            'path': path,
            'is_dir': is_dir,
            'is_file': stat.S_ISREG(mode) and not is_broken_link,
            'is_symlink': is_symlink,
            'is_broken_link': is_broken_link,
            'size': st.st_size,
            'modified': datetime.fromtimestamp(st.st_mtime),
            # Linux has no portable creation time; st_ctime is the inode
            # change time. Prefer st_birthtime when the platform has it.
            'created': datetime.fromtimestamp(getattr(st, 'st_birthtime', st.st_ctime)),
            'mode': mode,
            'permissions': stat.filemode(mode),
            'owner_read': bool(mode & stat.S_IRUSR),
            'owner_write': bool(mode & stat.S_IWUSR),
            'owner_execute': bool(mode & stat.S_IXUSR),
            'group_read': bool(mode & stat.S_IRGRP),
            'group_write': bool(mode & stat.S_IWGRP),
            'group_execute': bool(mode & stat.S_IXGRP),
            'other_read': bool(mode & stat.S_IROTH),
            'other_write': bool(mode & stat.S_IWOTH),
            'other_execute': bool(mode & stat.S_IXOTH),
        }

    @staticmethod
    def read_directory(path, show_hidden: bool = True) -> Tuple[List[Dict], Optional[str]]:
        """List a directory, returning ``(entries, error_message)``.

        ``error_message`` is ``None`` on success. Entries are sorted folders
        first, then by case-insensitive name. Uses ``os.scandir`` so one
        ``stat`` per entry is enough; broken symlinks are included.
        """
        entries: List[Dict] = []
        try:
            with os.scandir(path) as it:
                for de in it:
                    if not show_hidden and de.name.startswith('.'):
                        continue
                    try:
                        is_symlink = de.is_symlink()
                    except OSError:
                        is_symlink = False
                    is_broken = False
                    try:
                        st = de.stat()  # follows symlinks
                    except OSError:
                        try:
                            st = de.stat(follow_symlinks=False)
                        except OSError:
                            continue  # vanished between readdir and stat
                        is_broken = is_symlink
                    entries.append(FileOperations._info_from_stat(
                        de.name, de.path, st, is_symlink, is_broken))
        except PermissionError:
            return [], "You do not have permission to view the contents of this folder."
        except FileNotFoundError:
            return [], "This folder no longer exists."
        except NotADirectoryError:
            return [], "This location is not a folder."
        except OSError as e:
            return [], f"This folder could not be read: {e.strerror or e}"
        entries.sort(key=lambda x: (not x['is_dir'], x['name'].lower()))
        return entries, None

    @staticmethod
    def list_directory(path, show_hidden=True) -> List[Dict]:
        """List directory contents (empty list on any error)."""
        entries, _error = FileOperations.read_directory(path, show_hidden)
        return entries

    @staticmethod
    def create_folder(parent_path, name):
        """Create a new folder named ``name`` inside ``parent_path``.

        Never overwrites and never creates anything outside ``parent_path``.
        """
        error = validate_filename(name)
        if error:
            return False, error
        new_path = Path(parent_path) / name
        try:
            new_path.mkdir()
            return True, str(new_path)
        except FileExistsError:
            return False, _exists_message(name)
        except OSError as e:
            return False, e.strerror or str(e)

    @staticmethod
    def create_file(parent_path, name):
        """Create a new empty file named ``name`` inside ``parent_path``.

        Uses ``O_EXCL`` so an existing file is never truncated or touched.
        """
        error = validate_filename(name)
        if error:
            return False, error
        new_path = Path(parent_path) / name
        try:
            fd = os.open(new_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o666)
            os.close(fd)
            return True, str(new_path)
        except FileExistsError:
            return False, _exists_message(name)
        except OSError as e:
            return False, e.strerror or str(e)

    @staticmethod
    def rename_item(old_path, new_name):
        """Rename a file or folder within its current directory.

        Safe against:
        - path traversal (the new name must be a single path component)
        - silently overwriting an existing entry: ``renameat2(RENAME_NOREPLACE)``
          where available, otherwise ``link``+``unlink`` for files and an
          exists-check for everything else
        - case-only renames on case-insensitive filesystems (routed through
          a temporary name, since a direct rename is a no-op there)
        """
        error = validate_filename(new_name)
        if error:
            return False, error
        try:
            old_path_obj = Path(old_path)
            if not os.path.lexists(old_path_obj):
                return False, "The item no longer exists."

            new_path = old_path_obj.parent / new_name
            if new_path == old_path_obj:
                return True, str(old_path_obj)

            case_only = False
            if os.path.lexists(new_path):
                try:
                    case_only = (os.path.samestat(os.lstat(new_path), os.lstat(old_path_obj))
                                 and new_path.name != old_path_obj.name)
                except OSError:
                    case_only = False
                if not case_only:
                    return False, _exists_message(new_name)

            if case_only:
                temp_path = old_path_obj.parent / f".litterbox-rename-{uuid.uuid4().hex}"
                old_path_obj.rename(temp_path)
                try:
                    temp_path.rename(new_path)
                except OSError:
                    try:
                        temp_path.rename(old_path_obj)
                    except OSError:
                        pass
                    raise
                return True, str(new_path)

            from core.file_transfer import atomic_rename_noreplace_status
            status = atomic_rename_noreplace_status(old_path_obj, new_path)
            if status == 'ok':
                return True, str(new_path)
            if status == 'exists':
                return False, _exists_message(new_name)

            # renameat2 unavailable/unsupported here. For regular files,
            # link+unlink fails atomically if the target appeared meanwhile.
            try:
                if old_path_obj.is_file() and not old_path_obj.is_symlink():
                    os.link(old_path_obj, new_path)
                    try:
                        old_path_obj.unlink()
                    except OSError:
                        try:
                            new_path.unlink()
                        except OSError:
                            pass
                        raise
                    return True, str(new_path)
            except FileExistsError:
                return False, _exists_message(new_name)
            except OSError:
                pass  # hard links unsupported (FAT, some FUSE): plain rename

            if os.path.lexists(new_path):
                return False, _exists_message(new_name)
            old_path_obj.rename(new_path)
            return True, str(new_path)
        except OSError as e:
            return False, e.strerror or str(e)

    @staticmethod
    def delete_item(path):
        """Permanently delete a file, symlink or folder tree."""
        try:
            path_obj = Path(path)
            # Check is_symlink BEFORE is_dir: is_dir() follows symlinks, and
            # rmtree on a link-to-directory must never touch the target.
            if path_obj.is_symlink():
                path_obj.unlink()
            elif path_obj.is_dir():
                shutil.rmtree(path_obj)
            else:
                path_obj.unlink()
            return True, ""
        except OSError as e:
            return False, e.strerror or str(e)

    @staticmethod
    def move_to_trash(path):
        """Move ``path`` to the trash. Returns ``(success, message)``."""
        ok, message, _location = FileOperations.trash_item(path)
        return ok, message

    @staticmethod
    def trash_item(path) -> Tuple[bool, str, Optional[str]]:
        """Move ``path`` to the trash following the freedesktop.org spec.

        Returns ``(success, message, path_in_trash)``. ``path_in_trash`` is
        known when Qt performed the operation and allows undo.
        """
        location = FileOperations._trash_with_qt(path)
        if location:
            return True, "", location
        return FileOperations._trash_with_cli(path) + (None,)

    @staticmethod
    def _trash_with_qt(path) -> Optional[str]:
        if not os.path.isabs(str(path)) or not os.path.lexists(path):
            return None
        try:
            from PyQt6.QtCore import QFile
            ok, location = QFile.moveToTrash(str(path))
            if not ok and FileOperations._ensure_home_trash():
                # Qt does not create a missing $XDG_DATA_HOME (fresh
                # accounts); the spec says the trash must then be created.
                ok, location = QFile.moveToTrash(str(path))
        except Exception:
            return None
        return location if ok and location else None

    @staticmethod
    def _ensure_home_trash() -> bool:
        """Create $XDG_DATA_HOME/Trash/{files,info}; True if anything was created."""
        data_home = os.environ.get('XDG_DATA_HOME') or os.path.join(os.path.expanduser('~'), '.local', 'share')
        trash = os.path.join(data_home, 'Trash')
        created = False
        for sub in ('files', 'info'):
            target = os.path.join(trash, sub)
            if not os.path.isdir(target):
                try:
                    os.makedirs(target, mode=0o700, exist_ok=True)
                    created = True
                except OSError:
                    return False
        return created

    @staticmethod
    def _trash_with_cli(path) -> Tuple[bool, str]:
        # '--' keeps names such as '-rf' from being parsed as options.
        last_error = "No trash implementation is available."
        for cmd in (['gio', 'trash', '--', str(path)], ['trash', '--', str(path)]):
            try:
                subprocess.run(cmd, check=True, capture_output=True)
                return True, ""
            except FileNotFoundError:
                continue
            except subprocess.CalledProcessError as e:
                stderr = e.stderr.decode('utf-8', 'replace').strip() if isinstance(e.stderr, bytes) else ''
                last_error = stderr or f"'{cmd[0]}' failed."
        return False, last_error

    @staticmethod
    def restore_from_trash(original_path: str, trashed_path: str) -> Tuple[bool, str]:
        """Undo a trash operation performed by :meth:`trash_item`.

        Moves ``trashed_path`` back to ``original_path`` (refusing to overwrite)
        and removes the matching ``.trashinfo`` record.
        """
        if os.path.lexists(original_path):
            return False, _exists_message(os.path.basename(original_path))
        if not os.path.lexists(trashed_path):
            return False, "The item is no longer in the trash."
        try:
            os.makedirs(os.path.dirname(original_path), exist_ok=True)
            from core.file_transfer import atomic_rename_noreplace_status
            status = atomic_rename_noreplace_status(Path(trashed_path), Path(original_path))
            if status == 'exists':
                return False, _exists_message(os.path.basename(original_path))
            if status != 'ok':
                shutil.move(trashed_path, original_path)
        except OSError as e:
            return False, e.strerror or str(e)
        files_dir = os.path.dirname(trashed_path)
        info = os.path.join(os.path.dirname(files_dir), 'info',
                            os.path.basename(trashed_path) + '.trashinfo')
        try:
            os.unlink(info)
        except OSError:
            pass
        return True, ""

    # ------------------------------------------------------------------
    # Executables
    # ------------------------------------------------------------------
    @staticmethod
    def is_executable(path):
        """True if ``path`` is something that can sensibly be *run*.

        Requires an execute permission bit AND either an ELF header or a
        ``#!`` shebang. Files that merely carry an execute bit, which is
        common for everything on FAT/NTFS/SMB mounts, are opened like any
        other document instead of offering to run them.
        """
        try:
            st = os.stat(path)
        except OSError:
            return False
        if not stat.S_ISREG(st.st_mode):
            return False
        if not st.st_mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH):
            return False
        try:
            with open(path, 'rb') as f:
                magic = f.read(4)
        except OSError:
            return False
        return magic == b'\x7fELF' or magic[:2] == b'#!'

    @staticmethod
    def get_executable_type(path):
        """Determine the type of executable: 'gui', 'console', or 'script'"""
        try:
            path_obj = Path(path)
            if not path_obj.exists() or path_obj.is_dir():
                return None
            if FileOperations._is_script(path_obj):
                return 'script'
            if FileOperations._is_gui_executable(path_obj):
                return 'gui'
            return 'console'
        except OSError:
            return None

    @staticmethod
    def _is_script(path_obj):
        """Check if file is a script based on extension or shebang"""
        script_extensions = {'.sh', '.bash', '.zsh', '.fish', '.py', '.pl', '.rb', '.js', '.lua'}
        if path_obj.suffix.lower() in script_extensions:
            return True
        try:
            with open(path_obj, 'rb') as f:
                if f.read(2) == b'#!':
                    return True
        except OSError:
            pass
        return False

    _GUI_LIBRARY_PREFIXES = (
        'libgtk', 'libgdk', 'libqt5gui', 'libqt6gui', 'libqt5widgets', 'libqt6widgets',
        'libqtgui', 'libx11', 'libxcb', 'libwayland-client', 'libsdl', 'libglfw',
        'libegl', 'libgl.so', 'libvulkan', 'libadwaita', 'libelementary', 'libwx_gtk',
        'libfltk', 'libtk',
    )

    @staticmethod
    def _is_gui_executable(path_obj):
        """Guess whether an ELF executable is a graphical application.

        Reads the ELF dynamic section directly instead of running ``ldd``:
        ``ldd`` may execute the inspected program, which is unsafe for files
        of unknown origin.
        """
        needed = read_elf_needed(str(path_obj))
        if needed:
            lowered = [n.lower() for n in needed]
            if any(n.startswith(FileOperations._GUI_LIBRARY_PREFIXES) for n in lowered):
                return True
        known_gui_apps = {
            'firefox', 'chrome', 'chromium', 'gedit', 'kate', 'code', 'vscode',
            'nautilus', 'dolphin', 'thunar', 'pcmanfm', 'gimp', 'inkscape',
            'vlc', 'mpv', 'smplayer', 'rhythmbox', 'totem', 'evince',
            'libreoffice', 'thunderbird', 'evolution', 'kmail', 'discord',
            'steam', 'lutris', 'blender', 'krita', 'darktable',
        }
        return path_obj.name.lower() in known_gui_apps or path_obj.suffix.lower() == '.appimage'

    @staticmethod
    def run_executable(path, force_terminal=False):
        """Run an executable, in a terminal unless it looks graphical."""
        if force_terminal or FileOperations.get_executable_type(path) != 'gui':
            return FileOperations._run_in_terminal(path)
        return FileOperations.run_executable_direct(path)

    @staticmethod
    def run_executable_direct(path):
        """Run an executable detached, without a terminal."""
        return terminal.launch_detached([str(path)], cwd=str(Path(path).parent))

    @staticmethod
    def _run_in_terminal(path, cwd=None):
        """Run ``path`` in a terminal window that stays open afterwards."""
        cwd = cwd or str(Path(path).parent)
        return terminal.run_in_terminal([str(path)], cwd=cwd, hold=True)

    @staticmethod
    def is_text_file(path):
        """Check if a file is likely a text file that can be edited"""
        try:
            path_obj = Path(path)
            if not path_obj.is_file():
                return False
            text_extensions = {
                '.txt', '.py', '.sh', '.bash', '.zsh', '.fish', '.pl', '.rb', '.js', '.ts',
                '.html', '.htm', '.css', '.xml', '.json', '.yaml', '.yml', '.toml',
                '.ini', '.cfg', '.conf', '.md', '.rst', '.c', '.cpp', '.h', '.hpp',
                '.java', '.cs', '.go', '.rs', '.php', '.sql', '.log', '.desktop'
            }
            if path_obj.suffix.lower() in text_extensions:
                return True
            with open(path_obj, 'rb') as f:
                sample = f.read(1024)
            if b'\x00' in sample:
                return False
            try:
                sample.decode('utf-8')
                return True
            except UnicodeDecodeError:
                return False
        except OSError:
            return False

    @staticmethod
    def open_with_editor(path):
        """Open file with a text editor honoring the user's desktop defaults."""
        last_error = ""
        try:
            from core.application_manager import get_application_manager
            app_mgr = get_application_manager()

            default_app = app_mgr.get_default_application(path)
            if default_app and app_mgr.is_probable_editor(default_app):
                success, error = app_mgr.open_with_application(path, default_app)
                if success:
                    return True, ""
                last_error = error or last_error

            for app in app_mgr.get_ranked_applications_for_file(path):
                if default_app and app.path == default_app.path:
                    continue
                if not app_mgr.is_probable_editor(app):
                    continue
                success, error = app_mgr.open_with_application(path, app)
                if success:
                    return True, ""
                last_error = error or last_error
        except Exception as e:
            last_error = str(e) or last_error

        ok, error = terminal.launch_detached(['xdg-open', str(path)], cwd=str(Path(path).parent))
        if ok:
            return True, ""
        return False, last_error or error or "No suitable editor found."

    @staticmethod
    def open_with_default(path):
        """Open ``path`` with the user's default application for its type."""
        try:
            from core.application_manager import get_application_manager
            app_mgr = get_application_manager()
            app = app_mgr.get_default_application(path)
            if app:
                return app_mgr.open_with_application(path, app)
        except Exception as e:
            app_error = str(e)
        else:
            app_error = ""
        # No default resolved: let the desktop decide.
        ok, error = terminal.launch_detached(['xdg-open', str(path)], cwd=str(Path(path).parent))
        if ok:
            return True, ""
        return False, app_error or error or "No application is available to open this file."

    @staticmethod
    def format_size(size):
        """Format file size in human readable format.

        Bytes are shown without a decimal (e.g. ``512 B``, not ``512.0 B``)
        since fractional bytes are meaningless. Larger units keep one decimal.
        """
        if size < 1024:
            return f"{int(size)} B"
        size = float(size) / 1024.0
        for unit in ['KB', 'MB', 'GB', 'TB']:
            if size < 1024.0:
                return f"{size:.1f} {unit}"
            size /= 1024.0
        return f"{size:.1f} PB"


def read_elf_needed(path: str, max_bytes: int = 64 * 1024 * 1024) -> List[str]:
    """Return the DT_NEEDED shared-library names of an ELF file.

    Pure-Python, read-only parsing: nothing is executed. Returns an empty
    list for non-ELF files, static binaries or anything malformed.
    """
    try:
        with open(path, 'rb') as f:
            ident = f.read(16)
            if len(ident) < 16 or ident[:4] != b'\x7fELF':
                return []
            is64 = ident[4] == 2
            endian = '<' if ident[5] == 1 else '>'
            if is64:
                hdr = f.read(48)
                if len(hdr) < 48:
                    return []
                (_t, _m, _v, _entry, _phoff, shoff, _flags, _ehsz, _phentsz, _phnum,
                 shentsize, shnum, _shstrndx) = struct.unpack(endian + 'HHIQQQIHHHHHH', hdr)
                sh_fmt, dyn_fmt = endian + 'IIQQQQIIQQ', endian + 'qQ'
            else:
                hdr = f.read(36)
                if len(hdr) < 36:
                    return []
                (_t, _m, _v, _entry, _phoff, shoff, _flags, _ehsz, _phentsz, _phnum,
                 shentsize, shnum, _shstrndx) = struct.unpack(endian + 'HHIIIIIHHHHHH', hdr)
                sh_fmt, dyn_fmt = endian + 'IIIIIIIIII', endian + 'iI'
            sh_size = struct.calcsize(sh_fmt)
            if not shoff or not shnum or shentsize < sh_size or shnum > 4096:
                return []
            f.seek(shoff)
            raw = f.read(shentsize * shnum)
            sections = []
            for i in range(shnum):
                chunk = raw[i * shentsize:i * shentsize + sh_size]
                if len(chunk) < sh_size:
                    return []
                fields = struct.unpack(sh_fmt, chunk)
                # name, type, flags, addr, offset, size, link, info, align, entsize
                sections.append((fields[1], fields[4], fields[5], fields[6]))
            SHT_DYNAMIC = 6
            DT_NEEDED = 1
            names: List[str] = []
            for sh_type, offset, size, link in sections:
                if sh_type != SHT_DYNAMIC or link >= len(sections):
                    continue
                if size > max_bytes:
                    return []
                _st, str_off, str_size, _l = sections[link]
                if str_size > max_bytes:
                    return []
                f.seek(offset)
                dyn = f.read(size)
                f.seek(str_off)
                strtab = f.read(str_size)
                entsize = struct.calcsize(dyn_fmt)
                for j in range(0, len(dyn) - entsize + 1, entsize):
                    tag, val = struct.unpack(dyn_fmt, dyn[j:j + entsize])
                    if tag == 0:
                        break
                    if tag == DT_NEEDED and val < len(strtab):
                        end = strtab.find(b'\x00', val)
                        names.append(strtab[val:end if end != -1 else None].decode('utf-8', 'replace'))
            return names
    except (OSError, struct.error):
        return []
