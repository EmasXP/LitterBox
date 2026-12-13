"""Desktop Entry ``Exec`` expansion and launching (freedesktop.org spec)."""
import textwrap
from unittest.mock import patch

from core.application_manager import ApplicationManager, DesktopApplication


def _app(exec_line, **attrs):
    app = object.__new__(DesktopApplication)
    app.path = "/usr/share/applications/test.desktop"
    app.name = "Test App"
    app.exec_command = exec_line
    app.icon = attrs.pop("icon", "")
    app.mime_types = []
    app.categories = []
    app.no_display = False
    app.hidden = False
    for k, v in attrs.items():
        setattr(app, k, v)
    return app


def test_quoted_field_code_is_not_mangled_by_shell_quoting():
    # Regression: "%f" used to be replaced by a shell-quoted string *inside*
    # double quotes, passing literal quote characters to the program.
    cmd = _app('myapp "%f"').get_command_for_file("/tmp/it's here.txt")
    assert cmd == ["myapp", "/tmp/it's here.txt"]


def test_inline_field_code_inside_argument():
    assert _app("myapp --file=%f").get_command_for_file("/tmp/a b.txt") == ["myapp", "--file=/tmp/a b.txt"]


def test_percent_escape_becomes_literal_percent():
    assert _app("myapp --rate=50%% %f").get_command_for_file("/x") == ["myapp", "--rate=50%", "/x"]


def test_multiple_files_with_capital_codes():
    assert _app("viewer %F").get_command(["/a", "/b c"]) == ["viewer", "/a", "/b c"]
    assert _app("viewer %U").get_command(["/a", "/b"]) == ["viewer", "/a", "/b"]


def test_name_icon_and_location_codes():
    app = _app("tool %i %c %k %f", icon="tool-icon")
    assert app.get_command_for_file("/f") == [
        "tool", "--icon", "tool-icon", "Test App", "/usr/share/applications/test.desktop", "/f"]


def test_icon_code_dropped_without_icon_and_deprecated_codes_removed():
    assert _app("tool %i %d %D %n %N %v %m %f").get_command_for_file("/f") == ["tool", "/f"]


def test_desktop_file_string_escapes(tmp_path):
    p = tmp_path / "e.desktop"
    p.write_text(textwrap.dedent("""\
        [Desktop Entry]
        Type=Application
        Name=Escaped
        Exec=my\\sapp %f
        """))
    assert DesktopApplication(str(p)).get_command_for_file("/f") == ["my", "app", "/f"]


def test_terminal_application_runs_in_terminal(tmp_path):
    app = _app("vim %f", terminal=True)
    with patch("core.application_manager.terminal.run_in_terminal", return_value=(True, "")) as run, \
            patch("core.application_manager.terminal.launch_detached") as detached:
        ok, _ = ApplicationManager().open_with_application(str(tmp_path / "x.txt"), app)
    assert ok
    run.assert_called_once()
    assert run.call_args[0][0] == ["vim", str(tmp_path / "x.txt")]
    detached.assert_not_called()


def test_single_file_app_launched_once_per_file(tmp_path):
    app = _app("viewer %f")
    with patch("core.application_manager.terminal.launch_detached", return_value=(True, "")) as launch:
        ok, _ = ApplicationManager().open_files_with_application(["/a", "/b"], app)
    assert ok
    assert [c[0][0] for c in launch.call_args_list] == [["viewer", "/a"], ["viewer", "/b"]]


def test_launch_uses_file_directory_or_path_key(tmp_path):
    f = tmp_path / "doc.txt"
    f.write_text("x")
    with patch("core.application_manager.terminal.launch_detached", return_value=(True, "")) as launch:
        ApplicationManager().open_with_application(str(f), _app("ed %f"))
        assert launch.call_args.kwargs["cwd"] == str(tmp_path)
        ApplicationManager().open_with_application(str(f), _app("ed %f", working_dir="/"))
        assert launch.call_args.kwargs["cwd"] == "/"


def test_missing_program_reports_error(tmp_path):
    f = tmp_path / "doc.txt"
    f.write_text("x")
    ok, error = ApplicationManager().open_with_application(str(f), _app("no-such-program-litterbox %f"))
    assert not ok
    assert "no-such-program-litterbox" in error
