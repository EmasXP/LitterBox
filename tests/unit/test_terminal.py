"""Terminal detection and detached launching."""
import os
import time

from core import terminal


def test_terminal_env_var_takes_precedence(monkeypatch, tmp_path):
    fake = tmp_path / "myterm"
    fake.write_text("#!/bin/sh\n")
    fake.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.setenv("TERMINAL", "myterm")
    assert terminal.find_terminal() == (str(fake), ("-e",))


def test_desktop_preference_kde_prefers_konsole(monkeypatch, tmp_path):
    for name in ("xterm", "konsole", "gnome-terminal"):
        p = tmp_path / name
        p.write_text("#!/bin/sh\n")
        p.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.delenv("TERMINAL", raising=False)
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")
    assert os.path.basename(terminal.find_terminal()[0]) == "konsole"
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "GNOME")
    assert os.path.basename(terminal.find_terminal()[0]) == "gnome-terminal"


def test_terminal_command_quotes_everything():
    cmd = terminal.terminal_command(["/tmp/it's; rm -rf ~"], cwd="/tmp/a dir", hold=True,
                                    terminal=("/usr/bin/xterm", ("-e",)))
    assert cmd[:4] == ["/usr/bin/xterm", "-e", "sh", "-c"]
    script = cmd[4]
    assert "cd '/tmp/a dir' && '/tmp/it'\"'\"'s; rm -rf ~'" in script
    assert "read" in script


def test_no_terminal_gives_helpful_error(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))
    monkeypatch.delenv("TERMINAL", raising=False)
    ok, error = terminal.run_in_terminal(["true"], cwd="/")
    assert not ok and "terminal" in error.lower()


def test_launch_detached_runs_in_new_session(tmp_path):
    marker = tmp_path / "sid"
    ok, _ = terminal.launch_detached(
        ["sh", "-c", f'ps -o sid= -p $$ > "{marker}"'], cwd=str(tmp_path))
    assert ok
    for _ in range(100):
        if marker.exists() and marker.read_text().strip():
            break
        time.sleep(0.02)
    assert int(marker.read_text().strip()) != os.getsid(0)


def test_launch_detached_missing_program():
    ok, error = terminal.launch_detached(["no-such-program-litterbox"])
    assert not ok and "not installed" in error
