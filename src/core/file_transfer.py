"""Asynchronous file transfer utilities with progress, conflicts and cancellation."""
from __future__ import annotations

import errno
import os
import re
import shutil
import stat
import tempfile
import threading
import time
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional

from PyQt6.QtCore import QObject, pyqtSignal

CHUNK_SIZE = 1024 * 512  # 512KB
# Errors after which continuing with the remaining items is pointless.
_FATAL_ERRNOS = {errno.ENOSPC, errno.EDQUOT, errno.EROFS}
_ALLOWED_DOWNLOAD_SCHEMES = {'http', 'https', 'ftp'}


class TransferCancelled(Exception):
    """Raised inside a worker to unwind when the user cancels."""


# --- Linux renameat2 / RENAME_NOREPLACE support (best-effort) ---------------
_RENAME_NOREPLACE = 1
_renameat2 = None
try:  # pragma: no cover - platform dependent
    import ctypes
    import ctypes.util

    _libc = ctypes.CDLL(ctypes.util.find_library("c") or "libc.so.6", use_errno=True)
    if hasattr(_libc, "renameat2"):
        _renameat2 = _libc.renameat2
        _renameat2.argtypes = [
            ctypes.c_int, ctypes.c_char_p,
            ctypes.c_int, ctypes.c_char_p,
            ctypes.c_uint,
        ]
        _renameat2.restype = ctypes.c_int
except Exception:  # pragma: no cover
    _renameat2 = None

_AT_FDCWD = -100


def atomic_rename_noreplace_status(src: Path, dest: Path) -> str:
    """Rename ``src`` to ``dest`` only if ``dest`` does not exist.

    Returns one of:
      - ``'ok'``: renamed
      - ``'exists'``: ``dest`` exists; nothing was changed
      - ``'unsupported'``: the atomic primitive is unavailable here (other
        OS, filesystem without RENAME_NOREPLACE, cross-device)
      - ``'error'``: another failure (permissions, missing source, ...)
    """
    if _renameat2 is not None:
        try:
            res = _renameat2(_AT_FDCWD, os.fsencode(str(src)),
                             _AT_FDCWD, os.fsencode(str(dest)), _RENAME_NOREPLACE)
            if res == 0:
                return 'ok'
            err = ctypes.get_errno()
            if err == errno.EEXIST:
                return 'exists'
            if err in (errno.EINVAL, errno.ENOSYS, errno.EXDEV, errno.ENOTSUP):
                return 'unsupported'
            return 'error'
        except Exception:
            return 'unsupported'
    return 'unsupported'


def _atomic_rename_noreplace(src: Path, dest: Path) -> bool:
    """Atomically rename ``src`` to ``dest`` only if ``dest`` does not exist.

    Returns True on success, False on any error (the caller falls back to
    the copy path). Without renameat2 a best-effort exists()+rename is used.
    """
    status = atomic_rename_noreplace_status(src, dest)
    if status == 'ok':
        return True
    if status != 'unsupported':
        return False
    try:
        if os.path.lexists(dest):
            return False
        os.rename(src, dest)
        return True
    except OSError:
        return False


def _same_path(a: Path, b: Path) -> bool:
    """Return True if two paths refer to the same filesystem entry.

    Resilient to non-existent destinations: compares by ``samefile`` when
    both exist, otherwise by resolved string. Never raises.
    """
    try:
        if a.exists() and b.exists():
            return a.samefile(b)
    except OSError:
        pass
    try:
        return os.path.realpath(str(a)) == os.path.realpath(str(b))
    except OSError:
        return False


def _is_safe_sibling(candidate: Path, dest: Path) -> bool:
    """Return True if ``candidate`` lives directly inside ``dest.parent``.

    Used to defend against path-traversal in user-supplied rename targets
    (e.g. '../../etc/passwd'). Compares resolved parents so that '..',
    symlinks, and absolute paths cannot escape the destination directory.
    """
    try:
        parent_resolved = dest.parent.resolve()
        candidate_parent_resolved = candidate.parent.resolve()
    except OSError:
        return False
    if candidate_parent_resolved != parent_resolved:
        return False
    name = candidate.name
    if not name or name in ('.', '..'):
        return False
    if '/' in name or '\\' in name or '\x00' in name:
        return False
    return True


def check_infinite_recursion(sources: List[str], destination_dir: str) -> Optional[str]:
    """Check if copying/moving would cause infinite recursion.

    Returns None if safe, or an error message string if recursion would occur.
    """
    dest_path = Path(os.path.abspath(destination_dir))

    for source in sources:
        src_path = Path(os.path.abspath(source))
        if src_path.is_symlink() or not src_path.is_dir():
            continue
        try:
            resolved_dest = dest_path.resolve()
            resolved_src = src_path.resolve()
        except (OSError, RuntimeError):
            continue
        if resolved_dest == resolved_src:
            return f"Cannot copy '{src_path.name}' into itself."
        try:
            resolved_dest.relative_to(resolved_src)
        except ValueError:
            continue
        return (f"Cannot copy '{src_path.name}' into its own subfolder '{dest_path.name}'.\n\n"
                "This would create an infinite loop.")
    return None


_COMPOUND_EXTENSIONS = ('.tar.gz', '.tar.bz2', '.tar.xz', '.tar.zst', '.tar.lz', '.tar.lzma', '.tar.Z')


def split_extension(name: str):
    """Split ``name`` into ``(stem, extension)`` the way users think of it.

    ``archive.tar.gz`` -> (``archive``, ``.tar.gz``); ``.bashrc`` -> (``.bashrc``, ``''``);
    ``photo.final.jpg`` -> (``photo.final``, ``.jpg``).
    """
    lowered = name.lower()
    for ext in _COMPOUND_EXTENSIONS:
        if lowered.endswith(ext.lower()) and len(name) > len(ext):
            return name[:-len(ext)], name[-len(ext):]
    dot = name.rfind('.')
    if dot <= 0:  # no extension, or a hidden file without one
        return name, ''
    return name[:dot], name[dot:]


def suggest_rename(dest_path: Path, start: int = 1) -> Path:
    """Return the first free ``name (N).ext`` sibling of ``dest_path``."""
    parent = dest_path.parent
    stem, suffix = split_extension(dest_path.name)
    n = start
    while True:
        candidate = parent / f"{stem} ({n}){suffix}"
        if not os.path.lexists(candidate):
            return candidate
        n += 1


def _describe(error: OSError) -> str:
    return error.strerror or str(error)


@dataclass
class ConflictDecision:
    action: str  # overwrite, rename, skip, cancel
    apply_all: bool = False
    new_path: Optional[Path] = None


class _TaskBase(QObject):
    # ``object`` instead of ``int``: PyQt maps ``int`` to a 32-bit C++ int,
    # which silently wraps for transfers larger than 2 GiB.
    progress_changed = pyqtSignal(object, object)  # done bytes, total bytes
    finished = pyqtSignal(bool, str)
    file_progress = pyqtSignal(str)

    _emit_interval = 0.1  # seconds between progress signals

    def __init__(self):
        super().__init__()
        self._cancel = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._total = 0
        self._done = 0
        self._last_progress_emit = 0.0
        self._last_emit_monotonic = 0.0
        self.errors: List[str] = []
        self.created_paths: List[str] = []
        self.description = ""

    def start(self):
        self._thread = threading.Thread(target=self._run_guarded, daemon=True)
        self._thread.start()

    def cancel(self):
        self._cancel.set()

    def is_cancelled(self) -> bool:
        return self._cancel.is_set()

    def _check_cancel(self):
        if self._cancel.is_set():
            raise TransferCancelled()

    def _emit_progress(self, force: bool = False):
        now = time.monotonic()
        if force or (now - self._last_progress_emit) >= self._emit_interval:
            self._last_progress_emit = now
            self.progress_changed.emit(self._done, self._total)

    def _run_guarded(self):
        try:
            self._run()
        except TransferCancelled:
            self.finished.emit(False, 'Cancelled')
            return
        except Exception as e:  # unexpected: report instead of dying silently
            self.errors.append(str(e))
        self._emit_progress(force=True)
        if self._cancel.is_set():
            self.finished.emit(False, 'Cancelled')
        elif self.errors:
            self.finished.emit(False, self.error_summary())
        else:
            self.finished.emit(True, '')

    def error_summary(self) -> str:
        if not self.errors:
            return ''
        if len(self.errors) == 1:
            return self.errors[0]
        shown = self.errors[:5]
        more = len(self.errors) - len(shown)
        text = f"{len(self.errors)} items failed:\n" + "\n".join(f"• {e}" for e in shown)
        if more:
            text += f"\n• … and {more} more"
        return text

    def _run(self):  # pragma: no cover - abstract
        raise NotImplementedError


class FileTransferTask(_TaskBase):
    def __init__(self, sources: List[str], destination_dir: str, move: bool,
                 conflict_callback: Optional[Callable[[Path, Path], ConflictDecision]] = None):
        super().__init__()
        self.sources = [os.path.abspath(s) for s in sources]
        self.destination_dir = os.path.abspath(destination_dir)
        self.move = move
        self.conflict_callback = conflict_callback
        self._apply_all_overwrite = False
        self._apply_all_skip = False
        self._apply_all_rename = False
        verb = "Moving" if move else "Copying"
        count = len(self.sources)
        what = f"“{os.path.basename(self.sources[0])}”" if count == 1 else f"{count} items"
        target = os.path.basename(self.destination_dir.rstrip('/')) or self.destination_dir
        self.description = f"{verb} {what} to “{target}”"

    # Internal helpers
    def _enumerate(self):
        pairs = []
        for s in self.sources:
            p = Path(s)
            if os.path.lexists(p):
                is_dir = p.is_dir() and not p.is_symlink()
                pairs.append((p, Path(self.destination_dir) / p.name, is_dir))
        return pairs

    def _compute_total(self, pairs):
        total = 0
        for src, _dest, _is_dir in pairs:
            total += self._path_size(src)
            if self._cancel.is_set():
                break
        self._total = max(1, total)

    def _path_size(self, path: Path) -> int:
        """Return total byte size of a file or directory tree (best effort)."""
        try:
            if path.is_symlink():
                return 0
            if path.is_dir():
                total = 0
                for root, _dirs, files in os.walk(path):
                    for f in files:
                        try:
                            total += os.lstat(os.path.join(root, f)).st_size
                        except OSError:
                            pass
                return total
            return path.stat().st_size
        except OSError:
            return 0

    def _record_error(self, path: Path, error) -> None:
        reason = _describe(error) if isinstance(error, OSError) else str(error)
        self.errors.append(f"{path.name}: {reason}")
        if isinstance(error, OSError) and error.errno in _FATAL_ERRNOS:
            # Disk full / read-only: every remaining item would fail too.
            self._cancel.set()
            raise _FatalTransferError(reason)

    def _run(self):
        try:
            self._run_items()
        except _FatalTransferError:
            pass

    def _run_items(self):
        pairs = self._enumerate()
        self._compute_total(pairs)
        self._emit_progress(force=True)
        for src, dest, is_dir in pairs:
            self._check_cancel()

            # Same-path no-op detection: cut+paste in same dir, or drag
            # to current dir. Without this, the move post-copy unlink
            # would delete the file we just "moved" onto itself.
            if _same_path(src, dest):
                if self.move:
                    self._done += self._path_size(src)
                    self._emit_progress()
                    self.file_progress.emit(str(dest))
                    continue
                # Copy in place: auto-rename so we don't clobber the source.
                dest = suggest_rename(dest)

            # Fast path: an atomic rename for moves without a conflict.
            # Falls back to copy + per-file delete on EXDEV or any error.
            if self.move and not os.path.lexists(dest):
                size = self._path_size(src)
                if _atomic_rename_noreplace(src, dest):
                    self._done += size
                    self._emit_progress()
                    self.created_paths.append(str(dest))
                    self.file_progress.emit(str(dest))
                    continue

            # Conflict resolution happens inside the copier (exactly once per
            # item). Per-file move semantics: each successfully copied source
            # file is removed individually, so skipped files are never deleted.
            if is_dir:
                self._copy_dir_with_conflicts(src, dest)
            else:
                self._copy_file(src, dest)
            final = getattr(self, '_last_resolved_dest', None)
            if final is not None:
                self.created_paths.append(str(final))

    def _resolve_conflict(self, src: Path, dest: Path) -> Optional[Path]:
        """Resolve a destination conflict, prompting the user if needed.

        Returns the destination Path to use (possibly renamed), or None to skip.
        Sets the cancel flag if the user picks 'cancel'.
        Honors the 'apply to all' flags for overwrite and skip.
        """
        if not os.path.lexists(dest):
            return dest

        # Type-mismatch protection: never honor an earlier 'overwrite all'
        # when file vs. directory differ; replacing a directory tree with a
        # single file is a data-loss footgun. Always re-prompt instead.
        try:
            src_is_dir = src.is_dir() and not src.is_symlink()
            dst_is_dir = dest.is_dir() and not dest.is_symlink()
            type_mismatch = src_is_dir != dst_is_dir
        except OSError:
            type_mismatch = False

        if self._apply_all_rename:
            return suggest_rename(dest)

        if not type_mismatch:
            if self._apply_all_overwrite:
                return dest
            if self._apply_all_skip:
                return None

        decision = None
        if self.conflict_callback:
            decision = self.conflict_callback(dest, src)
        if not decision:
            decision = ConflictDecision('rename')

        if decision.action == 'overwrite':
            if decision.apply_all and not type_mismatch:
                self._apply_all_overwrite = True
            return dest
        if decision.action == 'rename':
            if decision.apply_all:
                self._apply_all_rename = True
            new_path = decision.new_path or suggest_rename(dest)
            # SECURITY: confine the renamed target to dest.parent to prevent
            # path traversal via a crafted name (e.g. '../../etc/passwd').
            if not _is_safe_sibling(new_path, dest):
                new_path = suggest_rename(dest)
            if os.path.lexists(new_path):
                new_path = suggest_rename(dest)
            return new_path
        if decision.action == 'skip':
            if decision.apply_all and not type_mismatch:
                self._apply_all_skip = True
            return None
        if decision.action == 'cancel':
            self._cancel.set()
            return None
        return dest

    # Backward-compatibility alias (older callers / tests may still reference _handle_conflict).
    def _handle_conflict(self, src: Path, dest: Path):  # pragma: no cover
        return self._resolve_conflict(src, dest)

    def _copy_dir_with_conflicts(self, src: Path, dest: Path) -> bool:
        """Recursively copy a directory tree, prompting per-conflict.

        Conflict resolution for ``dest`` happens exactly once at the start.
        Returns True if the directory was copied (or no-oped) cleanly with
        every child accounted for; False if any child was skipped, failed,
        or if the user skipped this directory entirely. The return value is
        used to decide whether the source can be removed for moves.
        """
        self._last_resolved_dest = None
        if src.is_symlink():
            return self._copy_symlink(src, dest)

        resolved = self._resolve_conflict(src, dest)
        if resolved is None:
            self._check_cancel()
            return False  # skipped
        dest = resolved

        # Type mismatch: the user explicitly chose to replace a file with
        # this directory.
        if os.path.lexists(dest) and (dest.is_symlink() or not dest.is_dir()):
            try:
                dest.unlink()
            except OSError as e:
                self._record_error(dest, e)
                return False

        try:
            dest.mkdir(parents=True, exist_ok=True)
        except OSError as e:
            self._record_error(dest, e)
            return False
        top_dest = dest

        try:
            entries = sorted(src.iterdir(), key=lambda p: p.name)
        except OSError as e:
            self._record_error(src, e)
            return False
        all_copied = True
        for entry in entries:
            self._check_cancel()
            target = dest / entry.name
            # Recreate symlinks rather than following them (no cycles, no
            # copying of unrelated trees).
            if entry.is_symlink():
                ok = self._copy_symlink(entry, target)
            elif entry.is_dir():
                ok = self._copy_dir_with_conflicts(entry, target)
            else:
                ok = self._copy_file(entry, target)
            if not ok:
                all_copied = False

        try:
            shutil.copystat(src, dest)
        except OSError:
            pass

        # For moves: remove the now-empty source dir. rmdir only succeeds
        # if every child was moved; skipped children keep it alive.
        if self.move and all_copied:
            try:
                src.rmdir()
            except OSError:
                all_copied = False
        self._last_resolved_dest = top_dest
        return all_copied

    def _copy_file(self, src: Path, dest: Path) -> bool:
        """Copy a single file. Returns True on success, False if skipped/failed.

        For moves, the source file is removed after a successful copy of
        *this* file (per-file move semantics). This guarantees that files
        the user chose to skip are never deleted from the source.
        """
        self._last_resolved_dest = None
        if src.is_symlink():
            return self._copy_symlink(src, dest)

        resolved = self._resolve_conflict(src, dest)
        if resolved is None:
            self._check_cancel()
            return False
        dest = resolved

        # Same-file no-op (e.g. 'overwrite' resolving onto the source).
        if _same_path(src, dest):
            try:
                self._done += src.stat().st_size
            except OSError:
                pass
            self._emit_progress()
            self.file_progress.emit(str(dest))
            self._last_resolved_dest = dest
            return True

        try:
            src_stat = os.lstat(src)
        except OSError as e:
            self._record_error(src, e)
            return False

        # Type-mismatch guard: never silently rmtree a non-empty directory to
        # drop a file in its place. The conflict dialog disallows this case;
        # reaching it means a programmatic caller forced an overwrite.
        if os.path.lexists(dest) and dest.is_dir() and not dest.is_symlink():
            try:
                has_content = any(dest.iterdir())
            except OSError:
                has_content = True
            if has_content:
                return False
            try:
                dest.rmdir()
            except OSError as e:
                self._record_error(dest, e)
                return False

        if not stat.S_ISREG(src_stat.st_mode):
            return self._copy_special(src, dest, src_stat)

        # Same filesystem move: rename instead of copying the data.
        if self.move and self._try_rename_into_place(src, dest, src_stat.st_size):
            self._last_resolved_dest = dest
            return True

        # Short, unique temp name: appending to long names could exceed
        # NAME_MAX (255 bytes) and make the copy fail.
        temp = dest.parent / f".litterbox-{uuid.uuid4().hex[:16]}.part"
        try:
            with open(src, 'rb') as rf, open(temp, 'xb') as wf:
                while True:
                    self._check_cancel()
                    chunk = rf.read(CHUNK_SIZE)
                    if not chunk:
                        break
                    wf.write(chunk)
                    self._done += len(chunk)
                    self._emit_progress()
                    now = time.monotonic()
                    if (now - self._last_emit_monotonic) >= 0.2:
                        self._last_emit_monotonic = now
                        self.file_progress.emit(str(dest))
            try:
                shutil.copystat(src, temp)
            except OSError:
                pass
            os.replace(temp, dest)  # atomic; replaces the destination on POSIX
        except TransferCancelled:
            self._remove_quietly(temp)
            raise
        except OSError as e:
            self._remove_quietly(temp)
            self._record_error(src, e)
            return False

        if self.move and not _same_path(src, dest):
            try:
                src.unlink()
            except OSError as e:
                self._record_error(src, e)
                return False
        self.file_progress.emit(str(dest))
        self._last_resolved_dest = dest
        return True

    def _try_rename_into_place(self, src: Path, dest: Path, size: int) -> bool:
        """Move ``src`` onto ``dest`` with rename(2) when on the same filesystem."""
        try:
            if os.lstat(src).st_dev != os.stat(dest.parent).st_dev:
                return False
        except OSError:
            return False
        try:
            if os.path.lexists(dest):
                os.replace(src, dest)  # user chose to overwrite
            elif not _atomic_rename_noreplace(src, dest):
                return False
        except OSError:
            return False
        self._done += size
        self._emit_progress()
        self.file_progress.emit(str(dest))
        return True

    def _copy_special(self, src: Path, dest: Path, src_stat: os.stat_result) -> bool:
        """Handle FIFOs and other non-regular files without blocking on them."""
        if stat.S_ISFIFO(src_stat.st_mode):
            try:
                if os.path.lexists(dest):
                    dest.unlink()
                os.mkfifo(dest, stat.S_IMODE(src_stat.st_mode))
            except OSError as e:
                self._record_error(src, e)
                return False
            if self.move:
                try:
                    src.unlink()
                except OSError as e:
                    self._record_error(src, e)
                    return False
            self._last_resolved_dest = dest
            return True
        self.errors.append(f"{src.name}: special files (sockets, devices) cannot be copied")
        return False

    @staticmethod
    def _remove_quietly(path: Path):
        try:
            if os.path.lexists(path):
                path.unlink()
        except OSError:
            pass

    def _copy_symlink(self, src: Path, dest: Path) -> bool:
        """Recreate a symlink at ``dest`` pointing to the same target as ``src``.

        Never follows the link. Returns True on success, False if the item
        was skipped or could not be created.
        """
        self._last_resolved_dest = None
        try:
            link_target = os.readlink(src)
        except OSError as e:
            self._record_error(src, e)
            return False

        if os.path.lexists(dest):
            resolved = self._resolve_conflict(src, dest)
            if resolved is None:
                self._check_cancel()
                return False
            dest = resolved
            if os.path.lexists(dest):
                try:
                    if dest.is_symlink() or not dest.is_dir():
                        dest.unlink()
                    else:
                        # Replacing a real directory with a link: only when empty.
                        dest.rmdir()
                except OSError as e:
                    self._record_error(dest, e)
                    return False

        try:
            os.symlink(link_target, dest)
        except OSError as e:
            self._record_error(src, e)
            return False

        if self.move and not _same_path(src, dest):
            try:
                src.unlink()
            except OSError as e:
                self._record_error(src, e)
                return False
        self.file_progress.emit(str(dest))
        self._last_resolved_dest = dest
        return True


class _FatalTransferError(Exception):
    pass


def _user_agent() -> str:
    try:
        from PyQt6.QtCore import QCoreApplication
        version = QCoreApplication.applicationVersion()
    except Exception:
        version = ""
    return f"LitterBox/{version or '1.0'}"


class DownloadTask(_TaskBase):
    """Task for downloading files from remote URLs."""

    def __init__(self, urls: List[str], destination_dir: str,
                 conflict_callback: Optional[Callable[[Path, Path], ConflictDecision]] = None):
        super().__init__()
        self.sources = list(urls)
        self.destination_dir = os.path.abspath(destination_dir)
        self.conflict_callback = conflict_callback
        self._total = 1
        self._apply_all_overwrite = False
        target = os.path.basename(self.destination_dir.rstrip('/')) or self.destination_dir
        count = len(self.sources)
        self.description = (f"Downloading {count} item{'s' if count != 1 else ''} to “{target}”")

    def _compute_total_estimate(self):
        total = 0
        for url in self.sources:
            if not self._is_allowed(url):
                continue
            try:
                request = urllib.request.Request(url, method='HEAD', headers={'User-Agent': _user_agent()})
                with urllib.request.urlopen(request, timeout=10) as response:
                    length = response.headers.get('Content-Length')
                    if length and length.isdigit():
                        total += int(length)
            except Exception:
                continue
        self._total = max(total, 1)

    @staticmethod
    def _is_allowed(url: str) -> bool:
        return urllib.parse.urlparse(url).scheme.lower() in _ALLOWED_DOWNLOAD_SCHEMES

    def _run(self):
        self._compute_total_estimate()
        self._emit_progress(force=True)
        for index, url in enumerate(self.sources):
            self._check_cancel()
            if not self._is_allowed(url):
                self.errors.append(f"{url}: only http, https and ftp addresses can be downloaded")
                continue
            try:
                self._download_single(index, url)
            except TransferCancelled:
                raise
            except Exception as e:
                self.errors.append(f"{url}: {e}")

    def _download_single(self, index: int, url: str):
        request = urllib.request.Request(url, headers={'User-Agent': _user_agent()})
        with urllib.request.urlopen(request, timeout=30) as response:
            filename = self._derive_filename(index, url, response)
            final_dest = Path(self.destination_dir) / filename
            temp_file = tempfile.NamedTemporaryFile(delete=False, dir=self.destination_dir,
                                                    prefix='.litterbox-', suffix='.download')
            temp_path = Path(temp_file.name)
            try:
                with temp_file:
                    while True:
                        self._check_cancel()
                        chunk = response.read(CHUNK_SIZE)
                        if not chunk:
                            break
                        temp_file.write(chunk)
                        self._done += len(chunk)
                        self._total = max(self._total, self._done)
                        self._emit_progress()
                        self.file_progress.emit(str(final_dest))
            except BaseException:
                FileTransferTask._remove_quietly(temp_path)
                raise
        self._finalize_download(temp_path, final_dest)

    def _derive_filename(self, index: int, url: str, response):
        from core.file_operations import validate_filename
        candidates = []
        disposition = response.headers.get('Content-Disposition', '')
        if disposition:
            match = re.search(r'filename\*?=([^;]+)', disposition, flags=re.IGNORECASE)
            if match:
                name = match.group(1).strip().strip('"')
                if name.lower().startswith("utf-8''"):
                    name = name[7:]
                candidates.append(urllib.parse.unquote(name))
        parsed = urllib.parse.urlparse(url)
        if parsed.path:
            candidates.append(urllib.parse.unquote(parsed.path.rstrip('/')))
        for raw in candidates:
            candidate = os.path.basename(raw.replace('\\', '/')).strip()
            if candidate.startswith('.'):
                candidate = candidate.lstrip('.')  # never create hidden files from a URL
            if candidate and validate_filename(candidate) is None:
                return candidate
        return f'downloaded-file-{index + 1}'

    def _finalize_download(self, temp_path: Path, final_dest: Path):
        dest = final_dest
        if os.path.lexists(dest):
            if self._apply_all_overwrite:
                self._overwrite_existing(dest)
            else:
                decision = self._request_conflict(dest, temp_path)
                if decision.action == 'overwrite':
                    if decision.apply_all:
                        self._apply_all_overwrite = True
                    self._overwrite_existing(dest)
                elif decision.action == 'rename':
                    new_path = decision.new_path or suggest_rename(dest)
                    if not _is_safe_sibling(new_path, dest) or os.path.lexists(new_path):
                        new_path = suggest_rename(dest)
                    dest = new_path
                elif decision.action == 'cancel':
                    temp_path.unlink(missing_ok=True)
                    self._cancel.set()
                    raise TransferCancelled()
                else:  # skip / unknown
                    temp_path.unlink(missing_ok=True)
                    return
        try:
            temp_path.replace(dest)
        except Exception:
            FileTransferTask._remove_quietly(temp_path)
            raise
        self.created_paths.append(str(dest))
        self.file_progress.emit(str(dest))

    def _overwrite_existing(self, dest: Path):
        try:
            if dest.is_dir() and not dest.is_symlink():
                shutil.rmtree(dest)
            else:
                dest.unlink()
        except OSError:
            pass

    def _request_conflict(self, existing: Path, temp_source: Path) -> ConflictDecision:
        decision = None
        if self.conflict_callback:
            decision = self.conflict_callback(existing, temp_source)
        if not decision:
            decision = ConflictDecision('rename')
        if decision.action == 'rename' and not decision.new_path:
            decision = ConflictDecision('rename', new_path=suggest_rename(existing))
        return decision


class FileTransferManager(QObject):
    task_added = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        self._tasks: List[QObject] = []

    def validate_transfer(self, sources: List[str], destination_dir: str) -> Optional[str]:
        """Validate that a transfer operation is safe to perform.

        Returns None if valid, or an error message string if invalid.
        """
        return check_infinite_recursion(sources, destination_dir)

    def _register(self, task, autostart: bool = True):
        self._tasks.append(task)
        task.finished.connect(lambda *_: self._tasks.remove(task) if task in self._tasks else None)
        self.task_added.emit(task)
        if autostart:
            task.start()
        return task

    def start_transfer(self, sources: List[str], destination_dir: str, move: bool,
                       conflict_callback=None, autostart: bool = True) -> FileTransferTask:
        """Create and (by default) start a copy/move.

        Pass ``autostart=False`` to connect to the task's signals first and
        then call ``task.start()``; otherwise a quick transfer can finish
        before the caller has connected to ``finished``.
        """
        return self._register(FileTransferTask(sources, destination_dir, move, conflict_callback),
                              autostart)

    def start_download(self, urls: List[str], destination_dir: str,
                       conflict_callback=None, autostart: bool = True) -> DownloadTask:
        return self._register(DownloadTask(urls, destination_dir, conflict_callback), autostart)

    def active_tasks(self):
        return list(self._tasks)

    def cancel_all(self):
        for task in list(self._tasks):
            try:
                task.cancel()
            except RuntimeError:
                pass
