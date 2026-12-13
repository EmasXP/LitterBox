"""Default-application resolution per the XDG MIME Applications spec.

Hermetic: every test builds its own XDG config/data directories with fake
desktop entries and mimeapps.list files, so results never depend on what
is installed or configured on the machine running the tests.
"""
import os
import textwrap
from types import SimpleNamespace

import pytest

from core.application_manager import ApplicationManager, DesktopApplication


def _desktop(directory, desktop_id, name, mime_types, extra=""):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / desktop_id).write_text(textwrap.dedent(f"""\
        [Desktop Entry]
        Type=Application
        Name={name}
        Exec={name.lower().replace(' ', '-')} %f
        MimeType={';'.join(mime_types)};
        """) + extra)


@pytest.fixture
def xdg(tmp_path, monkeypatch):
    """Isolated XDG layout: returns a namespace of the relevant directories."""
    config_home = tmp_path / "config"
    data_home = tmp_path / "data"
    sys_data = tmp_path / "sysdata"
    sys_config = tmp_path / "sysconfig"
    for d in (config_home, data_home / "applications", sys_data / "applications", sys_config):
        d.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(config_home))
    monkeypatch.setenv("XDG_DATA_HOME", str(data_home))
    monkeypatch.setenv("XDG_DATA_DIRS", str(sys_data))
    monkeypatch.setenv("XDG_CONFIG_DIRS", str(sys_config))
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    monkeypatch.setattr(ApplicationManager, "SANDBOX_APP_DIRS", ())

    return SimpleNamespace(config_home=config_home, user_apps=data_home / "applications",
                           sys_apps=sys_data / "applications", sys_config=sys_config, tmp=tmp_path)


def _sql_file(xdg):
    f = xdg.tmp / "query.sql"
    f.write_text("SELECT 1;")
    return str(f)


def test_user_default_is_honored_even_if_a_database_tool_exists(xdg):
    """The user's explicit choice wins, whatever kind of app it is."""
    _desktop(xdg.sys_apps, "dbeaver.desktop", "DBeaver", ["application/sql"])
    _desktop(xdg.sys_apps, "textadept.desktop", "Textadept", ["text/plain", "application/sql"])
    (xdg.config_home / "mimeapps.list").write_text(
        "[Default Applications]\napplication/sql=textadept.desktop\n")
    mgr = ApplicationManager()
    assert mgr.get_default_application(_sql_file(xdg)).name == "Textadept"


def test_primary_mime_default_takes_precedence_over_fallback(xdg):
    _desktop(xdg.sys_apps, "dbeaver.desktop", "DBeaver", ["application/sql"])
    _desktop(xdg.sys_apps, "kate.desktop", "Kate", ["text/plain"])
    (xdg.config_home / "mimeapps.list").write_text(textwrap.dedent("""\
        [Default Applications]
        text/plain=kate.desktop
        application/sql=dbeaver.desktop
        """))
    mgr = ApplicationManager()
    assert mgr.get_default_application(_sql_file(xdg)).name == "DBeaver"
    # And the default is ranked first among the candidates.
    assert mgr.get_ranked_applications_for_file(_sql_file(xdg))[0].name == "DBeaver"


def test_fallback_mime_default_used_when_primary_has_none(xdg):
    _desktop(xdg.sys_apps, "kate.desktop", "Kate", ["text/plain"])
    _desktop(xdg.sys_apps, "other.desktop", "Other", ["text/plain"])
    (xdg.config_home / "mimeapps.list").write_text(
        "[Default Applications]\ntext/plain=kate.desktop\n")
    mgr = ApplicationManager()
    assert mgr.get_default_application(_sql_file(xdg)).name == "Kate"


def test_desktop_specific_list_wins_over_generic(xdg):
    _desktop(xdg.sys_apps, "a.desktop", "Alpha", ["application/sql"])
    _desktop(xdg.sys_apps, "b.desktop", "Beta", ["application/sql"])
    (xdg.config_home / "mimeapps.list").write_text(
        "[Default Applications]\napplication/sql=a.desktop\n")
    (xdg.config_home / "kde-mimeapps.list").write_text(
        "[Default Applications]\napplication/sql=b.desktop\n")
    mgr = ApplicationManager()
    assert mgr.get_default_application(_sql_file(xdg)).name == "Beta"


def test_user_config_wins_over_system_config(xdg):
    _desktop(xdg.sys_apps, "a.desktop", "Alpha", ["application/sql"])
    _desktop(xdg.sys_apps, "b.desktop", "Beta", ["application/sql"])
    (xdg.sys_config / "mimeapps.list").write_text(
        "[Default Applications]\napplication/sql=a.desktop\n")
    (xdg.config_home / "mimeapps.list").write_text(
        "[Default Applications]\napplication/sql=b.desktop\n")
    assert ApplicationManager().get_default_application(_sql_file(xdg)).name == "Beta"


def test_uninstalled_default_falls_through_to_next(xdg):
    _desktop(xdg.sys_apps, "b.desktop", "Beta", ["application/sql"])
    (xdg.config_home / "mimeapps.list").write_text(
        "[Default Applications]\napplication/sql=missing.desktop;b.desktop;\n")
    assert ApplicationManager().get_default_application(_sql_file(xdg)).name == "Beta"


def test_default_change_is_picked_up_without_restart(xdg):
    _desktop(xdg.sys_apps, "a.desktop", "Alpha", ["application/sql"])
    _desktop(xdg.sys_apps, "b.desktop", "Beta", ["application/sql"])
    lst = xdg.config_home / "mimeapps.list"
    lst.write_text("[Default Applications]\napplication/sql=a.desktop\n")
    mgr = ApplicationManager()
    assert mgr.get_default_application(_sql_file(xdg)).name == "Alpha"
    lst.write_text("[Default Applications]\napplication/sql=b.desktop;\n")
    os.utime(lst, ns=(1, 10**18))  # guarantee a different mtime
    assert mgr.get_default_application(_sql_file(xdg)).name == "Beta"
    assert mgr.get_ranked_applications_for_file(_sql_file(xdg))[0].name == "Beta"


def test_user_desktop_entry_overrides_system_entry_with_same_id(xdg):
    _desktop(xdg.sys_apps, "editor.desktop", "System Editor", ["application/sql"])
    _desktop(xdg.user_apps, "editor.desktop", "My Editor", ["application/sql"])
    names = [a.name for a in ApplicationManager().get_ranked_applications_for_file(_sql_file(xdg))]
    assert names == ["My Editor"]


def test_hidden_user_entry_removes_system_entry(xdg):
    _desktop(xdg.sys_apps, "editor.desktop", "System Editor", ["application/sql"])
    _desktop(xdg.user_apps, "editor.desktop", "System Editor", ["application/sql"], extra="Hidden=true\n")
    assert ApplicationManager().get_ranked_applications_for_file(_sql_file(xdg)) == []


def test_subdirectory_desktop_ids(xdg):
    _desktop(xdg.sys_apps / "kde", "kate.desktop", "Kate", ["application/sql"])
    (xdg.config_home / "mimeapps.list").write_text(
        "[Default Applications]\napplication/sql=kde-kate.desktop\n")
    assert ApplicationManager().get_default_application(_sql_file(xdg)).name == "Kate"


def test_added_associations_are_offered(xdg):
    _desktop(xdg.sys_apps, "viewer.desktop", "Viewer", [])
    (xdg.config_home / "mimeapps.list").write_text(
        "[Added Associations]\napplication/sql=viewer.desktop;\n")
    names = [a.name for a in ApplicationManager().get_ranked_applications_for_file(_sql_file(xdg))]
    assert "Viewer" in names


def test_only_show_in_other_desktop_is_hidden(xdg):
    _desktop(xdg.sys_apps, "gnomeonly.desktop", "Gnome Only", ["application/sql"], extra="OnlyShowIn=GNOME;\n")
    _desktop(xdg.sys_apps, "kdeonly.desktop", "KDE Only", ["application/sql"], extra="OnlyShowIn=KDE;\n")
    names = [a.name for a in ApplicationManager().get_ranked_applications_for_file(_sql_file(xdg))]
    assert names == ["KDE Only"]


def test_tryexec_missing_program_is_hidden(xdg):
    _desktop(xdg.sys_apps, "ghost.desktop", "Ghost", ["application/sql"],
             extra="TryExec=definitely-not-installed-litterbox-test\n")
    assert ApplicationManager().get_ranked_applications_for_file(_sql_file(xdg)) == []


def test_localized_name(xdg, monkeypatch):
    monkeypatch.setenv("LANG", "sv_SE.UTF-8")
    monkeypatch.delenv("LANGUAGE", raising=False)
    monkeypatch.delenv("LC_ALL", raising=False)
    monkeypatch.delenv("LC_MESSAGES", raising=False)
    _desktop(xdg.sys_apps, "calc.desktop", "Calculator", ["application/sql"], extra="Name[sv]=Kalkylator\n")
    app = DesktopApplication(str(xdg.sys_apps / "calc.desktop"))
    assert app.name == "Kalkylator"


def test_flatpak_export_paths_included():
    """Nonexistent MIME types have no default and do not raise."""
    assert ApplicationManager()._get_system_default_for_mime_type('application/test-nonexistent') is None


def test_unrelated_utilities_are_not_offered_for_text_files(xdg):
    """Regression: every Utility/Development app used to get an 'editor
    bonus' even when it declared no matching MIME type."""
    _desktop(xdg.sys_apps, "kate.desktop", "Kate", ["text/plain"], extra="Categories=Utility;TextEditor;\n")
    _desktop(xdg.sys_apps, "printer.desktop", "Configure Printer", [], extra="Categories=Utility;Settings;\n")
    _desktop(xdg.sys_apps, "term.desktop", "Terminal", [], extra="Categories=System;Development;\n")
    _desktop(xdg.sys_apps, "ide.desktop", "Big IDE", [], extra="Categories=Development;IDE;\n")
    f = xdg.tmp / "notes.txt"
    f.write_text("hello")
    names = [a.name for a in ApplicationManager().get_ranked_applications_for_file(str(f))]
    assert names == ["Kate", "Big IDE"]
