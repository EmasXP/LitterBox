"""Core FileOperations behaviour: creation, listing, trash, executables."""
import os
import shutil
import stat
import sys

import pytest

from core.file_operations import FileOperations, read_elf_needed, validate_filename


# --- validate_filename ------------------------------------------------------

@pytest.mark.parametrize("name", ["", "   ", "a/b", "../x", "a\\b", ".", "..", "nul\x00byte", "x" * 256])
def test_invalid_names(name):
    assert validate_filename(name) is not None


@pytest.mark.parametrize("name", ["a", ".hidden", "with space", "ünïcødé", "x" * 255, "-rf"])
def test_valid_names(name):
    assert validate_filename(name) is None


# --- create_folder / create_file ---------------------------------------------

def test_create_folder_cannot_escape_parent(tmp_path):
    sub = tmp_path / "sub"
    sub.mkdir()
    ok, msg = FileOperations.create_folder(str(sub), "../escaped")
    assert not ok and "Invalid filename" in msg
    assert not (tmp_path / "escaped").exists()


def test_create_folder_existing_reports_clearly(tmp_path):
    (tmp_path / "x").mkdir()
    ok, msg = FileOperations.create_folder(str(tmp_path), "x")
    assert not ok and "already exists" in msg


def test_create_file_never_touches_existing_file(tmp_path):
    f = tmp_path / "notes.txt"
    f.write_text("important")
    before = f.stat().st_mtime_ns
    ok, msg = FileOperations.create_file(str(tmp_path), "notes.txt")
    assert not ok and "already exists" in msg
    assert f.read_text() == "important"
    assert f.stat().st_mtime_ns == before


def test_create_file_success(tmp_path):
    ok, path = FileOperations.create_file(str(tmp_path), "new.txt")
    assert ok and os.path.isfile(path) and os.path.getsize(path) == 0


# --- listing -----------------------------------------------------------------

def test_broken_symlinks_are_listed(tmp_path):
    (tmp_path / "broken").symlink_to(tmp_path / "missing")
    entries = {e['name']: e for e in FileOperations.list_directory(str(tmp_path))}
    assert "broken" in entries
    assert entries["broken"]["is_symlink"] and entries["broken"]["is_broken_link"]
    assert not entries["broken"]["is_dir"]


def test_symlink_to_directory_is_listed_as_directory(tmp_path):
    (tmp_path / "real").mkdir()
    (tmp_path / "link").symlink_to(tmp_path / "real")
    entries = {e['name']: e for e in FileOperations.list_directory(str(tmp_path))}
    assert entries["link"]["is_dir"] and entries["link"]["is_symlink"]


def test_get_file_info_broken_link(tmp_path):
    link = tmp_path / "dangling"
    link.symlink_to(tmp_path / "gone")
    info = FileOperations.get_file_info(str(link))
    assert info is not None and info["is_broken_link"]


def test_hidden_filter(tmp_path):
    (tmp_path / ".secret").write_text("x")
    (tmp_path / "visible").write_text("x")
    names = [e['name'] for e in FileOperations.list_directory(str(tmp_path), show_hidden=False)]
    assert names == ["visible"]


def test_read_directory_reports_errors(tmp_path):
    entries, error = FileOperations.read_directory(str(tmp_path / "missing"))
    assert entries == [] and "no longer exists" in error
    if os.geteuid() != 0:
        locked = tmp_path / "locked"
        locked.mkdir()
        locked.chmod(0)
        try:
            entries, error = FileOperations.read_directory(str(locked))
            assert entries == [] and "permission" in error.lower()
        finally:
            locked.chmod(0o755)


def test_folders_sorted_first(tmp_path):
    (tmp_path / "b_file").write_text("x")
    (tmp_path / "a_dir").mkdir()
    (tmp_path / "Z_dir").mkdir()
    names = [e['name'] for e in FileOperations.list_directory(str(tmp_path))]
    assert names == ["a_dir", "Z_dir", "b_file"]


# --- trash -------------------------------------------------------------------

def test_trash_and_restore_roundtrip(tmp_path):
    f = tmp_path / "trash me.txt"
    f.write_text("bye")
    ok, msg, location = FileOperations.trash_item(str(f))
    assert ok, msg
    assert not f.exists()
    assert location and os.path.exists(location)
    info = os.path.join(os.path.dirname(os.path.dirname(location)), "info",
                        os.path.basename(location) + ".trashinfo")
    assert os.path.exists(info)

    ok, msg = FileOperations.restore_from_trash(str(f), location)
    assert ok, msg
    assert f.read_text() == "bye"
    assert not os.path.exists(location) and not os.path.exists(info)


def test_restore_refuses_to_overwrite(tmp_path):
    f = tmp_path / "doc.txt"
    f.write_text("old")
    ok, _msg, location = FileOperations.trash_item(str(f))
    assert ok
    f.write_text("new file with same name")
    ok, msg = FileOperations.restore_from_trash(str(f), location)
    assert not ok and "already exists" in msg
    assert f.read_text() == "new file with same name"
    os.unlink(location)


def test_trash_missing_file_fails(tmp_path, monkeypatch):
    monkeypatch.setattr(FileOperations, "_trash_with_cli", staticmethod(lambda p: (False, "nope")))
    ok, msg = FileOperations.move_to_trash(str(tmp_path / "missing"))
    assert not ok and msg


# --- executables ---------------------------------------------------------------

def test_text_file_with_exec_bit_is_not_executable(tmp_path):
    # Typical on FAT/NTFS/SMB mounts: everything has the x bit.
    f = tmp_path / "notes.txt"
    f.write_text("just text")
    f.chmod(0o755)
    assert not FileOperations.is_executable(str(f))


def test_script_with_shebang_is_executable(tmp_path):
    f = tmp_path / "run"
    f.write_text("#!/bin/sh\necho hi\n")
    f.chmod(0o755)
    assert FileOperations.is_executable(str(f))
    f.chmod(0o644)
    assert not FileOperations.is_executable(str(f))


def test_elf_binary_is_executable_and_needed_libs_parsed():
    exe = os.path.realpath(sys.executable)
    assert FileOperations.is_executable(exe)
    ls_path = shutil.which("ls")
    needed = read_elf_needed(os.path.realpath(ls_path)) if ls_path else []
    assert any(n.startswith("libc.so") for n in needed), needed


def test_elf_parser_rejects_garbage(tmp_path):
    f = tmp_path / "fake"
    f.write_bytes(b"\x7fELF" + b"\x02\x01" + b"\xff" * 200)
    assert read_elf_needed(str(f)) == []
    assert read_elf_needed(str(tmp_path / "missing")) == []


def test_gui_detection_never_runs_external_tools(tmp_path, monkeypatch):
    import subprocess

    def boom(*a, **k):
        raise AssertionError("must not execute helpers on untrusted binaries")

    monkeypatch.setattr(subprocess, "run", boom)
    monkeypatch.setattr(subprocess, "Popen", boom)
    exe = os.path.realpath(sys.executable)
    assert FileOperations.get_executable_type(exe) in ("console", "gui")


# --- permissions ------------------------------------------------------------------

def test_info_includes_full_mode(tmp_path):
    d = tmp_path / "shared"
    d.mkdir()
    d.chmod(0o2775)
    info = FileOperations.get_file_info(str(d))
    assert info["mode"] & stat.S_ISGID


def test_trash_creates_missing_home_trash(tmp_path, monkeypatch):
    """A fresh account has no ~/.local/share; trashing must still report
    where the item went (needed for undo)."""
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    f = tmp_path / "doomed.txt"
    f.write_text("x")
    ok, _msg, location = FileOperations.trash_item(str(f))
    assert ok and location and os.path.exists(location)
    ok, _msg = FileOperations.restore_from_trash(str(f), location)
    assert ok and f.read_text() == "x"
