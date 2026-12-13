"""Command-line argument handling in main.py."""
import importlib.util
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def load_main():
    spec = importlib.util.spec_from_file_location("litterbox_main", ROOT / "main.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_paths_and_uris(qapp, tmp_path, monkeypatch):
    main = load_main()
    monkeypatch.chdir(tmp_path)
    (tmp_path / "my dir").mkdir()
    uri = (tmp_path / "my dir").as_uri()
    assert main.paths_from_arguments(["my dir", uri, "https://example.com/x"]) == [
        str(tmp_path / "my dir"), str(tmp_path / "my dir")]


def test_version_and_help_do_not_start_gui():
    out = subprocess.run([sys.executable, str(ROOT / "main.py"), "--version"],
                         capture_output=True, text=True, timeout=30, env={**os.environ, "QT_QPA_PLATFORM": "offscreen"})
    assert out.returncode == 0 and out.stdout.startswith("LitterBox ")
    out = subprocess.run([sys.executable, str(ROOT / "main.py"), "--help"],
                         capture_output=True, text=True, timeout=30)
    assert out.returncode == 0 and "Usage" in out.stdout


def test_desktop_entry_accepts_locations():
    text = (ROOT / "litterbox.desktop").read_text()
    assert "%U" in text and "MimeType=inode/directory;" in text
