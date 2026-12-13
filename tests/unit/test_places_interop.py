"""Bookmark interoperability with GTK (Nautilus) and KDE (Dolphin)."""
import textwrap

from core.places_manager import PlacesManager, path_to_uri, uri_to_path


def test_uri_roundtrip_with_special_characters():
    path = "/home/u/My Projects/50% #1"
    uri = path_to_uri(path)
    assert " " not in uri and "#" not in uri
    assert uri_to_path(uri) == path


def test_remote_uris_are_ignored():
    assert uri_to_path("sftp://host/dir") is None
    assert uri_to_path("file://otherhost/dir") is None


def test_bookmark_with_spaces_roundtrip(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    target = tmp_path / "My Folder"
    target.mkdir()
    mgr = PlacesManager()
    assert mgr.add_bookmark(str(target), "Work Stuff")
    line = (tmp_path / "cfg" / "gtk-3.0" / "bookmarks").read_text().strip()
    # GTK format: '<uri> <label>' — the URI itself must not contain spaces.
    assert line == f"{path_to_uri(str(target))} Work Stuff"
    marks = mgr.get_bookmarks(force_refresh=True)
    assert [(m.name, m.path) for m in marks] == [("Work Stuff", str(target))]
    assert not mgr.add_bookmark(str(target)), "duplicate must be refused"
    assert mgr.remove_bookmark(str(target))
    assert mgr.get_bookmarks(force_refresh=True) == []


def test_add_bookmark_does_not_insert_blank_lines(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    mgr = PlacesManager()
    mgr.add_bookmark(str(a))
    mgr.add_bookmark(str(b))
    text = (tmp_path / "cfg" / "gtk-3.0" / "bookmarks").read_text()
    assert "\n\n" not in text and text.count("\n") == 2


def test_kde_user_places_are_read(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    proj = tmp_path / "proj dir"
    proj.mkdir()
    (tmp_path / "data").mkdir()
    (tmp_path / "data" / "user-places.xbel").write_text(textwrap.dedent(f"""\
        <?xml version="1.0" encoding="UTF-8"?>
        <xbel xmlns:bookmark="http://www.freedesktop.org/standards/desktop-bookmarks">
         <bookmark href="file://{tmp_path}">
          <title>Home</title>
          <info><metadata owner="http://www.kde.org"><isSystemItem>true</isSystemItem></metadata></info>
         </bookmark>
         <bookmark href="{path_to_uri(str(proj))}">
          <title>Project</title>
         </bookmark>
         <bookmark href="trash:/"><title>Trash</title></bookmark>
        </xbel>
        """))
    marks = PlacesManager().get_bookmarks()
    assert [(m.name, m.path) for m in marks] == [("Project", str(proj))]


def test_user_dirs_file_is_parsed_without_subprocess(tmp_path, monkeypatch):
    import subprocess
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "cfg").mkdir()
    (tmp_path / "Skrivbord").mkdir()
    (tmp_path / "cfg" / "user-dirs.dirs").write_text('XDG_DESKTOP_DIR="$HOME/Skrivbord"\n')
    calls = []
    real_run = subprocess.run
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: calls.append(a) or real_run(*a, **k))
    places = PlacesManager().get_xdg_directories()
    assert any(p.name == "Skrivbord" for p in places)
    assert not any("DESKTOP" in str(c) for c in calls)
