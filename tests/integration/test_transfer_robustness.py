"""Transfer robustness: large sizes, special files, error reporting, moves."""
import errno
import os
import threading
from pathlib import Path
from unittest.mock import patch

import pytest
from PyQt6.QtCore import QCoreApplication

from core.file_transfer import ConflictDecision, DownloadTask, FileTransferTask


def run_task(task, timeout=10.0):
    done = threading.Event()
    result = {}

    def on_finished(ok, msg):
        result["ok"], result["msg"] = ok, msg
        done.set()

    task.finished.connect(on_finished)
    task.start()
    task._thread.join(timeout)
    assert not task._thread.is_alive(), "transfer worker hung"
    # finished is emitted from the worker thread: deliver the queued signal.
    QCoreApplication.processEvents()
    assert done.is_set(), "finished signal not delivered"
    return result.get("ok"), result.get("msg")


def test_progress_signal_carries_sizes_above_2gib(qapp):
    task = FileTransferTask([], "/tmp", move=False)
    received = []
    task.progress_changed.connect(lambda d, t: received.append((d, t)))
    big = 5 * 1024 ** 3
    task.progress_changed.emit(big, big * 2)
    assert received == [(big, big * 2)]


def test_fifo_inside_tree_does_not_hang(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "file.txt").write_text("data")
    os.mkfifo(src / "pipe")
    dst = tmp_path / "dst"
    dst.mkdir()
    ok, msg = run_task(FileTransferTask([str(src)], str(dst), move=False))
    assert ok, msg
    assert (dst / "src" / "file.txt").read_text() == "data"
    assert (dst / "src" / "pipe").is_fifo()


def test_unreadable_file_is_reported_and_others_still_copied(tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root can read everything")
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.txt").write_text("a")
    locked = src / "b.txt"
    locked.write_text("b")
    locked.chmod(0)
    (src / "c.txt").write_text("c")
    dst = tmp_path / "dst"
    dst.mkdir()
    task = FileTransferTask([str(src / n) for n in ("a.txt", "b.txt", "c.txt")], str(dst), move=False)
    ok, msg = run_task(task)
    locked.chmod(0o644)
    assert ok is False
    assert "b.txt" in msg
    assert (dst / "a.txt").read_text() == "a"
    assert (dst / "c.txt").read_text() == "c"
    assert not (dst / "b.txt").exists()
    # No temporary files left behind.
    assert sorted(p.name for p in dst.iterdir()) == ["a.txt", "c.txt"]


def test_failed_move_keeps_source(tmp_path):
    """A file that failed to copy must never be deleted from the source."""
    src = tmp_path / "src"
    src.mkdir()
    f = src / "keep.txt"
    f.write_text("precious")
    dst = tmp_path / "dst"
    dst.mkdir()
    task = FileTransferTask([str(f)], str(dst), move=True)

    def fail(*_a, **_k):
        raise OSError(errno.EIO, "Input/output error")

    # Force the copy path (no rename) and make writing fail.
    with patch("core.file_transfer._atomic_rename_noreplace", return_value=False), \
            patch.object(FileTransferTask, "_try_rename_into_place", return_value=False), \
            patch("core.file_transfer.os.replace", side_effect=fail):
        ok, msg = run_task(task)
    assert not ok and "Input/output error" in msg
    assert f.read_text() == "precious"


def test_disk_full_aborts_remaining_items(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    for n in "abc":
        (src / f"{n}.txt").write_text(n)
    dst = tmp_path / "dst"
    dst.mkdir()
    task = FileTransferTask([str(src / f"{n}.txt") for n in "abc"], str(dst), move=False)
    calls = []

    def full(*a, **k):
        calls.append(a)
        raise OSError(errno.ENOSPC, "No space left on device")

    with patch("core.file_transfer.os.replace", side_effect=full):
        ok, msg = run_task(task)
    assert not ok
    assert len(calls) == 1, "should stop after the first ENOSPC"
    assert len(task.errors) == 1


def test_long_file_names_copy(tmp_path):
    name = "n" * 250 + ".txt"  # 254 bytes: temp names must not exceed NAME_MAX
    src = tmp_path / "src"
    src.mkdir()
    (src / name).write_text("long")
    dst = tmp_path / "dst"
    dst.mkdir()
    ok, msg = run_task(FileTransferTask([str(src / name)], str(dst), move=False))
    assert ok, msg
    assert (dst / name).read_text() == "long"


def test_created_paths_reports_final_names(tmp_path):
    src = tmp_path / "src"
    src.mkdir()
    (src / "a.txt").write_text("new")
    (src / "folder").mkdir()
    dst = tmp_path / "dst"
    dst.mkdir()
    (dst / "a.txt").write_text("old")
    task = FileTransferTask([str(src / "a.txt"), str(src / "folder")], str(dst), move=False,
                            conflict_callback=lambda e, s: ConflictDecision("rename"))
    ok, msg = run_task(task)
    assert ok, msg
    assert sorted(os.path.basename(p) for p in task.created_paths) == ["a (1).txt", "folder"]


def test_merge_move_on_same_filesystem_renames_instead_of_copying(tmp_path):
    src = tmp_path / "src" / "dir"
    src.mkdir(parents=True)
    (src / "big.bin").write_bytes(b"x" * 1024)
    dst = tmp_path / "dst"
    (dst / "dir").mkdir(parents=True)
    inode = (src / "big.bin").stat().st_ino
    task = FileTransferTask([str(src)], str(dst), move=True,
                            conflict_callback=lambda e, s: ConflictDecision("overwrite"))
    ok, msg = run_task(task)
    assert ok, msg
    moved = dst / "dir" / "big.bin"
    assert moved.stat().st_ino == inode, "file should have been renamed, not copied"
    assert not src.exists()


def test_cancel_reports_cancelled(tmp_path):
    src = tmp_path / "f"
    src.write_text("x")
    task = FileTransferTask([str(src)], str(tmp_path / "missing-dest"), move=False)
    task.cancel()
    ok, msg = run_task(task)
    assert ok is False and msg == "Cancelled"


def test_description_is_human_readable(tmp_path):
    t = FileTransferTask([str(tmp_path / "a.txt")], str(tmp_path / "Documents"), move=True)
    assert t.description == "Moving “a.txt” to “Documents”"
    t = FileTransferTask([str(tmp_path / "a"), str(tmp_path / "b")], str(tmp_path / "X"), move=False)
    assert t.description == "Copying 2 items to “X”"


class _FakeResponse:
    def __init__(self, headers):
        self.headers = headers


@pytest.mark.parametrize("disposition,url,expected", [
    ('attachment; filename="../../etc/passwd"', "http://x/y", "passwd"),
    ('attachment; filename=".bashrc"', "http://x/y", "bashrc"),
    ("", "http://example.com/dir/report%20final.pdf", "report final.pdf"),
    ("", "http://example.com/", "downloaded-file-1"),
    ('attachment; filename=".."', "http://x/", "downloaded-file-1"),
])
def test_download_filename_is_sanitized(tmp_path, disposition, url, expected):
    task = DownloadTask([url], str(tmp_path))
    headers = {"Content-Disposition": disposition} if disposition else {}
    assert task._derive_filename(0, url, _FakeResponse(headers)) == expected


def test_download_rejects_non_network_schemes(tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("s")
    dest = tmp_path / "dest"
    dest.mkdir()
    task = DownloadTask([Path(secret).as_uri()], str(dest))
    ok, msg = run_task(task)
    assert not ok and "http" in msg
    assert list(dest.iterdir()) == []
