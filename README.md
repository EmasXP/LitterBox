# LitterBox

An opinionated Linux file manager built with Python3 and PyQt6.

_The entire codebase is written by AI._ This project is an experiment to see how far one can go with [vibe coding](https://en.wikipedia.org/wiki/Vibe_coding), and also a way for me to improve my prompt engineering skills. Many of the commit messages will be AI-generated as well. To be clear, this is primarily a personal testing ground, but I do intend to use the application in the end.

I have an ambivalent relationship with vibe coding, but I realize I can’t stay set in my ways or cling to the past. If this is the future, I’d better adapt to it.

![Screenshot](screenshot.png)

## Key features

* Follows the freedesktop standards your desktop already uses: XDG user folders, GTK and KDE bookmarks, the Trash spec (with undo), `mimeapps.list` default applications, `.desktop` files and the system clipboard (cut/copy/paste works with Dolphin and GNOME Files)
* "Places" drop down menu for quick access, including your bookmarks (synced with GTK and KDE places; middle-click to open in a new tab; "Manage Places…" to rename, reorder or remove)
* Path bar with buttons
  * `Ctrl+L` (or `F6`, or clicking the empty part of the bar) switches to text input with folder completion; `Esc` returns to buttons
  * Accepts `~`, relative paths and `file://` URIs; typing a file path opens its folder with the file selected
  * Going up keeps the deeper folders as buttons, so you can go back down
  * Clickable `›` separators between crumbs jump straight to sibling subfolders
  * Long paths collapse into a "…" menu instead of widening the window
  * Middle-click a button to open that folder in a new tab; right-click for tab/copy/edit actions
* Back/forward history per tab, also with the mouse's back/forward buttons (right-click Back/Forward for a history menu)
* Detailed list view
  * Natural sorting ("file2" before "file10"), folders first, case-insensitive
  * Persistent column sort: The sort stays the same when navigating between folders, and between application sessions.
  * Hidden files are shown by default; `Ctrl+H` toggles them
  * Cut items are visually dimmed until pasted or replaced on the clipboard
  * Type-to-filter files and folders with automatic filter bar appearance (with match count and close button)
    * `Esc` to clear and hide the filter
    * Arrow up/down and Page Up/Down navigation to focus entries in the filtered list
  * Right-click (or `Menu` / `Shift+F10`) context menu with the usual file operations, each showing its keyboard shortcut, an "Open With" submenu for files, and "Paste Into Folder" for folders
  * `Enter` to open a file or a folder
    * Executable files will ask for permission to run before being run
    * Asks if to run in a terminal window if the executable might be a non-GUI application
  * `Backspace` to navigate to parent folder
  * Drag and drop asks whether to copy or move (like Dolphin); hold `Ctrl` to copy or `Shift` to move right away
* Multiple tabs
  * `Ctrl+T` to open a new tab, or double-click the empty part of the tab bar
  * `Ctrl+W`, the close button or a middle-click closes a tab
  * Tabs can be reordered by dragging or with `Ctrl+Shift+PageUp` / `Ctrl+Shift+PageDown`; right-click for Duplicate / Close Other / Close to Left / Close to Right
  * `Alt+1`–`Alt+9` jump directly to a tab (`Alt+9` jumps to the last tab)
  * Tab row is hidden when only one tab is open
* Status bar with item count, selection size and free space
* Undo (`Ctrl+Z`) for Move to Trash and Rename
* Copy / Cut / Paste with a progress panel (speed, time left, cancel) and conflict handling: rename (with "Suggest New Name"), overwrite, merge folders or skip, optionally for all remaining conflicts, with newer/larger comparison
* Rename and New Folder/File dialogs check the name while you type
* Properties dialog
  * File icon header, file information, folder size and file count (calculated in the background)
  * Permissions editing with octal display (keeps setuid/setgid/sticky bits; read-only guard when not owner)
  * Default application selection (plus "Other…" to pick from all applications)
* "Open With" dialog with search, category-grouped "Show all applications", and "Browse…" to choose a custom executable
* Window and column sizes are saved between sessions
* Live auto-refresh: Open tabs refresh when files are created, removed, renamed or modified by another application, keeping the selection and scroll position

### Keyboard Shortcuts

| Shortcut | Action |
|---|---|
| `Enter` | Open selected item |
| `Ctrl+Enter` | "Open with" dialog for selected item |
| `Alt+Enter` | Properties of selected item |
| `Backspace`, `Alt+Up` | Parent folder |
| `Alt+Left` / `Alt+Right` | Back / forward |
| `Alt+Home` | Home folder |
| `F5`, `Ctrl+R` | Reload |
| `Ctrl+L`, `F6` | Edit location |
| `Ctrl+F`, `Ctrl+I` | Filter |
| `Ctrl+H`, `Alt+.` | Show/hide hidden files |
| `Ctrl+A` | Select all |
| `Ctrl+Shift+A` | Invert selection |
| `Menu`, `Shift+F10` | Open context menu for focused item |
| `Alt+<` / `Alt+>` | Jump to first / last item (Emacs-style) |
| `Esc` | Clear filter (when active) and exit path edit mode (if active) |
| `Ctrl+T` / `Ctrl+W` | New tab / close tab |
| `Ctrl+PageUp` / `Ctrl+PageDown` | Tab to the left / right |
| `Ctrl+Shift+PageUp` / `Ctrl+Shift+PageDown` | Move current tab left / right |
| `Alt+1`–`Alt+9` | Switch to tab 1–8 / last tab |
| `Ctrl+Tab` | Previously used tab |
| `Ctrl+X` / `Ctrl+C` / `Ctrl+V` | Cut / copy / paste |
| `Ctrl+Alt+C` | Copy the location (path) of the selected items |
| `Ctrl+Z` | Undo the last move to trash or rename |
| `Alt+Shift+N` | New folder |
| `Ctrl+Shift+N` | New empty file |
| `F2` | Rename |
| `Delete` | Move selected items to Trash |
| `Shift+Delete`, `Ctrl+Delete` | Delete permanently (asks first) |
| `Shift+F4` | Open a terminal in the current folder |
| `Ctrl+Q` | Quit (asks if transfers are still running) |

Note: Depending on keyboard layout these Emacs-style shortcuts may require holding Shift together with Alt to produce the < and > characters (e.g. on US keyboards Alt+Shift+, and Alt+Shift+.). On Swedish keyboards they map directly to Alt+< and Alt+Shift+<.

### Command line

```bash
./run.sh [FOLDER | FILE | file:// URI]...
```

Each folder opens in its own tab; a file opens its folder with the file selected. `--help` and `--version` are supported.

## Installation

### Quick Start

This will automatically create a Python Virtual Environment on the first run. (I'm not sure I like this approach, I might remove it in the future)

```bash
./run.sh
```

### Manual Installation using venv
```bash
# Create virtual environment
python3 -m venv .venv
source .venv/bin/activate

# Install dependencies
pip install -r requirements.txt

# Run application
python main.py
```

This code block above is suggested by AI (Claude), but this is just easier:

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python main.py
```
### Manual installation using system PIP

One can also run without a virtual environment. I recommend this because it makes the window looks nicer:

```bash
python3 main.py
```

## System Requirements

- Linux (tested on modern distributions)
- Python 3.10+
- PyQt6 6.5+
- Optional: `gio` or `trash-cli`, only used if Qt cannot move an item to the trash

## Installing the .desktop file

```bash
cp litterbox.desktop ~/.local/share/applications/
nano ~/.local/share/applications/litterbox.desktop
```

The example use `nano`, but use whatever you enjoy.

Edit the `Exec` line to contain the absolute path to `run.sh`, for example `Exec=/absolute/path/to/LitterBox/run.sh %U`. The `%U` lets other applications open folders in LitterBox.

## Testing

LitterBox uses pytest for automated testing. Tests are organized in a structured hierarchy:

```
tests/
├── unit/          # Unit tests for individual components
├── integration/   # Integration tests for workflows
└── manual/        # Manual test scripts (not run automatically)
```

### Running Tests

```bash
# Run all tests
pytest

# Run only unit tests
pytest tests/unit/

# Run only integration tests
pytest tests/integration/

# Run with coverage
pytest --cov=src --cov-report=html
```

For detailed information about the testing structure and how to write new tests, see [TESTING.md](TESTING.md).

## Troubleshooting

### Crash Logging
If LitterBox crashes due to an unhandled exception, detailed error information is automatically logged to help with debugging:

**Log Location**: `~/.local/share/litterbox/crash.log`

The log file includes:
- Timestamp of when the crash occurred
- Exception type and error message
- Full stack trace showing where the error originated

The log file is automatically rotated when it exceeds 5 MB (the old log is saved as `crash.log.old`).

To view the crash log:
```bash
cat ~/.local/share/litterbox/crash.log
```

### Missing Dependencies
If you get import errors, ensure PyQt6 is installed:
```bash
pip install PyQt6
```

### Trash Functionality
Items are moved to the trash with Qt, following the freedesktop Trash specification, so they show up in the trash of KDE, GNOME and other desktops and can be restored there (or with `Ctrl+Z` right away). If Qt cannot do it, `gio trash` and then `trash-cli` are tried:
```bash
# Most desktop environments include gio
sudo apt install glib2-bin

# Or install trash-cli as alternative
sudo apt install trash-cli
```

### File Associations
Files are opened with the default application from your desktop's `mimeapps.list`, the same setting KDE System Settings and GNOME Settings change. "Set as Default" in LitterBox writes to that file too.
