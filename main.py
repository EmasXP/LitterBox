#!/usr/bin/env python3
"""
LitterBox - main entry point.

Usage: main.py [PATH|URI ...]

Each folder opens in its own tab; a file opens its folder with the file
selected. ``file://`` URIs are accepted so the desktop entry can pass %U.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), 'src'))

from PyQt6.QtCore import QUrl
from PyQt6.QtGui import QGuiApplication
from PyQt6.QtWidgets import QApplication

from ui.main_window import MainWindow
from utils.crash_logger import CrashLogger

VERSION = "1.1"
USAGE = f"""Usage: litterbox [PATH|URI ...]

Open each folder in a tab; a file opens its folder with the file selected.

Options:
  -h, --help     show this help and exit
  --version      show the version and exit
"""


def paths_from_arguments(args):
    """Local paths from command-line arguments (paths or file:// URIs)."""
    paths = []
    for arg in args:
        if arg.startswith("file:"):
            url = QUrl(arg)
            if url.isLocalFile():
                paths.append(url.toLocalFile())
        elif "://" in arg:
            print(f"litterbox: ignoring non-local location {arg}", file=sys.stderr)
        else:
            paths.append(os.path.abspath(os.path.expanduser(arg)))
    return paths


def main():
    args = sys.argv[1:]
    if "-h" in args or "--help" in args:
        print(USAGE)
        return 0
    if "--version" in args:
        print(f"LitterBox {VERSION}")
        return 0

    CrashLogger.install_exception_handler()
    # Must be set before the QApplication exists so Wayland compositors can
    # match windows to litterbox.desktop.
    QGuiApplication.setDesktopFileName("litterbox")
    app = QApplication(sys.argv)
    app.setApplicationName("LitterBox")
    app.setApplicationVersion(VERSION)
    app.setOrganizationName("LitterBox")

    window = MainWindow(paths_from_arguments(app.arguments()[1:]))
    window.show()
    return app.exec()


if __name__ == "__main__":
    sys.exit(main())
