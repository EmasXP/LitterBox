"""Launching programs: detached processes and terminal emulators.

Children are started in their own session with stdio detached from
LitterBox, so they are never killed with the file manager and never leave
zombie processes behind (Python only reaps ``Popen`` children lazily).
"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from typing import List, Optional, Sequence, Tuple

# (executable, arguments placed before the command to run)
# The prefix decides how each terminal is told "run the following argv".
_TERMINALS: Tuple[Tuple[str, Tuple[str, ...]], ...] = (
    ('konsole', ('-e',)),
    ('gnome-terminal', ('--',)),
    ('kgx', ('--',)),
    ('ptyxis', ('--',)),
    ('xfce4-terminal', ('-x',)),
    ('mate-terminal', ('-x',)),
    ('tilix', ('-e',)),
    ('alacritty', ('-e',)),
    ('kitty', ()),
    ('foot', ()),
    ('wezterm', ('start', '--')),
    ('xterm', ('-e',)),
    ('x-terminal-emulator', ('-e',)),
)

_DESKTOP_PREFERENCE = {
    'KDE': ('konsole',),
    'GNOME': ('ptyxis', 'kgx', 'gnome-terminal'),
    'XFCE': ('xfce4-terminal',),
    'MATE': ('mate-terminal',),
}


def _candidate_terminals() -> List[Tuple[str, Tuple[str, ...]]]:
    table = dict(_TERMINALS)
    ordered: List[str] = []
    env_term = os.environ.get('TERMINAL', '').strip()
    if env_term:
        ordered.append(env_term)
    desktops = os.environ.get('XDG_CURRENT_DESKTOP', '').upper().split(':')
    for desktop in desktops:
        ordered.extend(_DESKTOP_PREFERENCE.get(desktop, ()))
    ordered.extend(name for name, _ in _TERMINALS)
    seen = set()
    result = []
    for name in ordered:
        if name in seen:
            continue
        seen.add(name)
        prefix = table.get(os.path.basename(name), ('-e',))
        result.append((name, prefix))
    return result


def find_terminal() -> Optional[Tuple[str, Tuple[str, ...]]]:
    """Return ``(executable_path, exec_prefix)`` of the preferred terminal."""
    for name, prefix in _candidate_terminals():
        path = shutil.which(name)
        if path:
            return path, prefix
    return None


def launch_detached(argv: Sequence[str], cwd: Optional[str] = None,
                    env: Optional[dict] = None) -> Tuple[bool, str]:
    """Start ``argv`` fully detached from LitterBox.

    Returns ``(True, "")`` once the program has been started, or
    ``(False, reason)`` if it could not be started (e.g. not installed).
    """
    if not argv:
        return False, "No command to run."
    try:
        subprocess.Popen(
            list(argv),
            cwd=cwd or None,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            close_fds=True,
        )
        return True, ""
    except FileNotFoundError:
        return False, f"The program '{argv[0]}' is not installed."
    except PermissionError:
        return False, f"The program '{argv[0]}' is not executable."
    except OSError as e:
        return False, e.strerror or str(e)


def terminal_command(argv: Sequence[str], cwd: str, hold: bool = False,
                     terminal: Optional[Tuple[str, Tuple[str, ...]]] = None) -> Optional[List[str]]:
    """Build the argv that runs ``argv`` inside a terminal window.

    With ``hold=True`` the window waits for Enter after the program exits so
    its output can be read. Returns ``None`` if no terminal is installed.
    """
    terminal = terminal or find_terminal()
    if terminal is None:
        return None
    term_path, prefix = terminal
    script = f'cd {shlex.quote(cwd)} && {shlex.join(argv)}'
    if hold:
        script += '; echo; read -r -p "Press Enter to close this window..." _'
    return [term_path, *prefix, 'sh', '-c', script]


def run_in_terminal(argv: Sequence[str], cwd: str, hold: bool = False) -> Tuple[bool, str]:
    """Run ``argv`` in a new terminal window."""
    cmd = terminal_command(argv, cwd, hold=hold)
    if cmd is None:
        return False, "No terminal emulator was found. Install one, or set the TERMINAL environment variable."
    return launch_detached(cmd, cwd=cwd)


def open_terminal_here(directory: str) -> Tuple[bool, str]:
    """Open an interactive terminal whose working directory is ``directory``."""
    terminal = find_terminal()
    if terminal is None:
        return False, "No terminal emulator was found. Install one, or set the TERMINAL environment variable."
    term_path, _prefix = terminal
    argv = [term_path]
    name = os.path.basename(term_path)
    if name == 'konsole':
        argv += ['--workdir', directory]
    elif name in ('gnome-terminal', 'kgx', 'ptyxis', 'xfce4-terminal', 'mate-terminal', 'tilix'):
        argv += [f'--working-directory={directory}']
    return launch_detached(argv, cwd=directory)
