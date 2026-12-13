"""Clipboard formats must interoperate with Nautilus (GNOME) and Dolphin (KDE)."""
from PyQt6.QtCore import QMimeData, QUrl
from PyQt6.QtGui import QClipboard, QGuiApplication

from core.clipboard_manager import GNOME_MIME, KDE_CUT_MIME, ClipboardManager


def test_gnome_payload_percent_encodes_special_characters(tmp_path):
    f = tmp_path / "my notes #1 50%.txt"
    f.write_text("x")
    mime = ClipboardManager.build_mime_data([str(f)], "cut")
    lines = bytes(mime.data(GNOME_MIME)).decode().splitlines()
    assert lines[0] == "cut"
    assert " " not in lines[1] and "#" not in lines[1].split("file://", 1)[1]
    assert QUrl(lines[1]).toLocalFile() == str(f)
    assert bytes(mime.data(KDE_CUT_MIME)) == b"1"


def test_roundtrip_through_system_clipboard(tmp_path):
    f = tmp_path / "a b.txt"
    f.write_text("x")
    ClipboardManager.set_files([str(f)], "copy")
    content = ClipboardManager.get_files()
    assert content.operation == "copy" and content.paths == [str(f)]


def test_reads_dolphin_style_cut(tmp_path):
    f = tmp_path / "from dolphin.txt"
    f.write_text("x")
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(f))])
    mime.setData(KDE_CUT_MIME, b"1")
    QGuiApplication.clipboard().setMimeData(mime, QClipboard.Mode.Clipboard)
    content = ClipboardManager.get_files()
    assert content.operation == "cut" and content.paths == [str(f)]


def test_clear_if_cut_of_leaves_unrelated_clipboard_alone(tmp_path):
    moved = tmp_path / "moved.txt"
    moved.write_text("x")
    ClipboardManager.set_files([str(moved)], "cut")
    # The user copies some text before the paste finishes.
    QGuiApplication.clipboard().setText("unrelated text", QClipboard.Mode.Clipboard)
    assert ClipboardManager.clear_if_cut_of([str(moved)]) is False
    assert QGuiApplication.clipboard().text() == "unrelated text"

    ClipboardManager.set_files([str(moved)], "cut")
    moved.unlink()  # the paste moved it away
    assert ClipboardManager.clear_if_cut_of([str(moved)]) is True


def test_relative_text_is_not_treated_as_a_path(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "word").write_text("x")
    QGuiApplication.clipboard().setText("word", QClipboard.Mode.Clipboard)
    assert ClipboardManager.get_files() is None
