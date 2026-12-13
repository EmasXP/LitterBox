"""Settings location and crash-safe persistence."""
import json
import os
from unittest.mock import patch

from PyQt6.QtCore import QByteArray

from utils.settings import Settings


def _fresh(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    Settings._cached_settings = None
    Settings._cache_file_mtime = None
    return Settings()


def test_respects_xdg_config_home(monkeypatch, tmp_path):
    s = _fresh(monkeypatch, tmp_path)
    s.set("sort_column", 2)
    data = json.loads((tmp_path / "litterbox" / "settings.json").read_text())
    assert data["sort_column"] == 2


def test_failed_write_keeps_previous_file(monkeypatch, tmp_path):
    s = _fresh(monkeypatch, tmp_path)
    s.set("sort_column", 1)
    path = tmp_path / "litterbox" / "settings.json"
    before = path.read_text()

    with patch("utils.settings.json.dump", side_effect=OSError("disk full")):
        s.set("sort_column", 2)  # must not raise
    assert path.read_text() == before
    assert [p.name for p in path.parent.iterdir()] == ["settings.json"], "temp file left behind"


def test_corrupt_file_falls_back_to_defaults(monkeypatch, tmp_path):
    (tmp_path / "litterbox").mkdir()
    (tmp_path / "litterbox" / "settings.json").write_text("{not json")
    s = _fresh(monkeypatch, tmp_path)
    assert s.get("show_hidden") is True


def test_geometry_roundtrip(monkeypatch, tmp_path):
    s = _fresh(monkeypatch, tmp_path)
    s.set("window_geometry", QByteArray(b"\x00\x01binary"))
    assert _fresh(monkeypatch, tmp_path).get("window_geometry") == QByteArray(b"\x00\x01binary")


def test_bad_column_widths_fall_back(monkeypatch, tmp_path):
    s = _fresh(monkeypatch, tmp_path)
    s.set("column_widths", "garbage")
    assert s.get_column_widths([1, 2, 3]) == [1, 2, 3]


def test_does_not_touch_real_home():
    # conftest isolates HOME; make sure nothing points at the developer's config.
    assert "litterbox-test-home-" in os.environ["HOME"]
