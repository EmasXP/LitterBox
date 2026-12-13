# AGENTS.md

Guidance for AI coding agents working on LitterBox. Read this before
changing anything; [TESTING.md](TESTING.md) has more detail on tests.

## What this is

LitterBox is a Linux file manager written in Python 3.10+ and PyQt6 6.5+.
It aims to feel native on KDE and GNOME: it follows the freedesktop
standards those desktops use and the spirit of their human interface
guidelines. It is keyboard-friendly, tabbed, and a single detailed list
view (no icon view).

## Commands

```bash
./run.sh [FOLDER | FILE | file:// URI]...   # creates .venv on first run
.venv/bin/python main.py --help

# Full test suite (about 5 seconds). pytest.ini adds -v -s -l; override
# addopts for compact output:
.venv/bin/python -m pytest -q -o addopts=""
.venv/bin/python -m pytest tests/unit/test_path_navigator.py -q -o addopts=""
```

Always use the virtual environment in `.venv/`. The only runtime
dependency is PyQt6. Do not add dependencies without a strong reason.

## Layout

```
main.py                  argument parsing, QApplication, MainWindow
run.sh                   launcher used by litterbox.desktop (Exec=.../run.sh %U)
src/core/                no widgets; Qt core/gui classes are fine
  file_operations.py     FileOperations: info, listing, create, rename, delete,
                         trash/restore, executables; validate_filename()
  file_transfer.py       copy/move/download tasks on worker threads,
                         conflicts, suggest_rename(), split_extension()
  application_manager.py .desktop parsing, mimeapps.list defaults, MIME
                         types, launching; get_application_manager()
  places_manager.py      XDG user dirs, GTK bookmarks, KDE user-places.xbel
  clipboard_manager.py   file clipboard compatible with Dolphin and GNOME Files
  terminal.py            find a terminal, launch detached processes
src/ui/
  main_window.py         MainWindow, FileTab (one per tab), FilterBar
  file_list_view.py      FileListModel / FileSortProxyModel / FileListView
  path_navigator.py      breadcrumb + text location bar
  places_button.py       Places menu
  transfer_panel.py      progress rows for running transfers
  rename_dialog.py       NameDialog: rename / new folder / new file
  conflict_dialog.py     "already exists" dialog for transfers
  properties_dialog.py   properties and permissions
  application_selection_dialog.py   "Open With"
  style.py               spacing and icon size constants
src/utils/
  settings.py            JSON settings in $XDG_CONFIG_HOME/litterbox/
  crash_logger.py        unhandled exceptions → $XDG_DATA_HOME/litterbox/crash.log
tests/unit/, tests/integration/   pytest suites
tests/manual/            demo/investigation scripts, never collected by pytest
```

## How the pieces fit

- **Navigation.** `FileTab` owns the folder shown in a tab: a logical,
  normalized path (`os.path.abspath`, never `resolve()`; symlinked folders
  keep the path the user followed), back/forward history of
  (path, current item), and the undoable operations it starts.
  `MainWindow` owns the actions (`actions_by_name`), toolbar, path bar,
  status bar, undo stack and transfers.
- **The file list.** `FileListModel` is a `QAbstractTableModel` that sorts
  in Python with `QCollator` keys (natural, case-insensitive, folders first
  in both orders). `FileSortProxyModel` only filters and forwards `sort()`
  to the source model. `refresh()` diffs the folder against the model
  (insert/remove/dataChanged, no reset) so selection and scroll survive.
  Icons are loaded lazily per row and cached by MIME type.
- **Change detection.** A `QFileSystemWatcher` (debounced) plus a cheap
  directory-signature poll while the tab is visible. There is no watchdog.
- **Transfers.** `FileTransferManager.start_transfer(...)` creates a task
  that runs on a worker thread and reports progress with signals. Create it
  with `autostart=False`, connect signals, then `task.start()`. On a name
  conflict the worker blocks while `MainWindow` shows `ConflictDialog` via
  `_ConflictBridge`; the completion callback must be called on every path
  (it is in a `finally`), or the worker hangs.
- **Trash.** `FileOperations.trash_item()` returns
  `(ok, message, location_in_trash)`; the location makes Undo possible.
  It uses `QFile.moveToTrash`, creating the home trash if missing, and
  falls back to `gio trash` / `trash-cli`.
- **Default applications.** Use `get_application_manager()` (shared,
  cached instance), not `ApplicationManager()`. Defaults are read from and
  written to `mimeapps.list`, so they match the desktop's own settings.

## Conventions

### Code
- Core code reports failures as return values (`(ok, message, ...)`),
  with messages written for the user; UI code shows them. Don't raise
  through the UI and don't swallow errors silently.
- Validate every user-typed name with `validate_filename()` (rejects `/`,
  NUL, `.`/`..`, over-long names). This is a security boundary: a name
  must never escape its folder.
- Never use `shell=True`. Start programs with `core.terminal.launch_detached`
  or `ApplicationManager` launch helpers.
- Use freedesktop standards and Qt facilities instead of ad-hoc paths:
  `$XDG_*_HOME` with fallbacks, `QMimeDatabase`, `QStandardPaths`.
- Long work (folder sizes, transfers) never runs on the GUI thread.
- Colours come from the palette (`palette(mid)`, `palette(placeholder-text)`
  in style sheets, or `QPalette` roles), never hard-coded hex values, so
  light and dark themes both work. Spacing comes from `ui/style.py`.
- Themed icons via `QIcon.fromTheme` with sensible fallbacks
  (`themed_icon(...)` in main_window.py).
- Type hints on new code; PEP 8; comments explain *why*, not what.

### User experience (GNOME HIG / KDE HIG)
- Prefer Undo over confirmation. Exceptions: permanent delete (asks, with
  Cancel as the default button) and Delete-to-trash (asks; owner's choice).
- Dropping files asks copy or move (like Dolphin); Ctrl copies, Shift moves.
- Text: title case for menu items, buttons and window titles; sentence case
  for messages. Curly quotes around names (“name”). Labels of actions that
  open a dialog end with "…". Buttons say what they do ("Move to Trash",
  not "OK"). Errors say what happened and, if possible, what to do.
- Every action has its shortcut shown in menus. Keep shortcuts consistent
  with Dolphin and GNOME Files; the full list is in README.md.
- Validate input while the user types (disable OK, explain why) instead of
  rejecting it after submission. Never throw away what the user typed.
- Keep the window usable when narrow: widgets must not grow with content
  (see the path bar's overflow menu).

## Testing

- Every change comes with tests: a bug fix gets a test that fails without
  the fix. Cover edge cases and error conditions, not just the happy
  path. Unit tests in `tests/unit/`, multi-component workflows in
  `tests/integration/`, both named `test_<feature>.py`. Manual scripts go
  in `tests/manual/` without a `test_` prefix.
- Tests import from `src/` directly (`from core.file_operations import
  FileOperations`); `tests/conftest.py` sets up the path.
- The suite is hermetic: conftest points `HOME` at a temporary directory,
  clears `XDG_*_HOME`, sets `XDG_CURRENT_DESKTOP=LitterBoxTest` and uses
  `QT_QPA_PLATFORM=offscreen`. Never write to the real home, real trash or
  real `mimeapps.list` from a test; use `tmp_path`.
- A session-wide `qapp` fixture provides the QApplication; pytest-qt's
  `qtbot` is available.
- Patch at the point of use: `ui.main_window.get_application_manager`,
  `ui.properties_dialog.get_application_manager`, etc. Set
  `ApplicationManager.SANDBOX_APP_DIRS = ()` to keep Flatpak/Snap apps out.
- Modal dialogs and menus block: patch `QMessageBox.question`/`warning`,
  `QMenu.exec` or the dialog's `exec` in tests.
- Signals from worker threads are queued: call
  `QCoreApplication.processEvents()` (or `qtbot.waitUntil`) before
  asserting on their effects.
- `QTest.keyClick(widget, "F", ShiftModifier)` sends lowercase text; use
  `QTest.keyClicks(widget, "F")` when the text matters.
- Run the full suite before committing; it must pass with no skips caused
  by your change.

## Gotchas

- Pyright reports `Argument missing for parameter "arguments"` on every
  `pyqtSignal(...)` and some Optional-member warnings on Qt return values.
  These are stub false positives; ignore them.
- `QFile.moveToTrash` fails if `$XDG_DATA_HOME` does not exist; this is
  handled in `FileOperations._trash_with_qt`.
- Sorting happens in `FileListModel.sort()`, not in the proxy's
  `lessThan()`. Change both the sort keys and the tests in
  `tests/unit/test_file_list_sorting.py` together.
- `/tmp` may be tmpfs with its own `.Trash-<uid>`; trashing files from a
  test outside `tmp_path` can leave them there.

## Repository etiquette

- Small, self-contained commits, each with passing tests.
- Do not commit editor swap/backup files (e.g. `.main.py.kate-swp`).
- `TODO.md` is the owner's working list; don't edit it unless asked.
- Keep README.md (features, shortcuts) in step with user-visible changes.
