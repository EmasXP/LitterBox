"""
Settings management for LitterBox.

Settings live in ``$XDG_CONFIG_HOME/litterbox/settings.json`` (normally
``~/.config/litterbox/settings.json``). Writes are atomic (temp file +
rename), so a crash mid-save can never leave a truncated file that would
silently reset every preference.
"""
import base64
import copy
import json
import os
import tempfile
from pathlib import Path

from PyQt6.QtCore import QByteArray

# Keys whose values are QByteArray blobs (stored base64-encoded in JSON).
_BINARY_KEYS = {"window_geometry", "window_state"}


def config_home() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config"))


class Settings:
    # Class-level cache to share data between instances
    _cached_settings = None
    _cache_file_mtime = None

    DEFAULTS = {
        "window_geometry": None,
        "sort_column": 0,  # Name column
        "sort_order": 0,   # Ascending
        "show_hidden": True,
        "column_widths": [200, 100, 150],  # Name, Size, Modified
    }

    def __init__(self):
        self.config_dir = config_home() / "litterbox"
        self.config_file = self.config_dir / "settings.json"
        self.settings = self.load_settings()

    def load_settings(self):
        """Load settings from the config file (cached by mtime)."""
        default_settings = copy.deepcopy(self.DEFAULTS)
        if not self.config_file.exists():
            return default_settings
        try:
            current_mtime = self.config_file.stat().st_mtime_ns
            if (Settings._cached_settings is not None
                    and Settings._cache_file_mtime == (str(self.config_file), current_mtime)):
                return copy.deepcopy(Settings._cached_settings)
            with open(self.config_file, 'r', encoding='utf-8') as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                default_settings.update(loaded)
            Settings._cached_settings = copy.deepcopy(default_settings)
            Settings._cache_file_mtime = (str(self.config_file), current_mtime)
            return default_settings
        except (json.JSONDecodeError, OSError, UnicodeDecodeError):
            return default_settings

    def save_settings(self):
        """Atomically write the current settings to disk."""
        try:
            self.config_dir.mkdir(parents=True, exist_ok=True)
            fd, tmp = tempfile.mkstemp(prefix=".settings-", suffix=".json", dir=self.config_dir)
            try:
                with os.fdopen(fd, 'w', encoding='utf-8') as f:
                    json.dump(self.settings, f, indent=2)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(tmp, self.config_file)
            except BaseException:
                try:
                    os.unlink(tmp)
                except OSError:
                    pass
                raise
        except (OSError, TypeError, ValueError):
            return  # settings are a convenience; never crash the app over them
        finally:
            Settings._cached_settings = None
            Settings._cache_file_mtime = None

    def get(self, key, default=None):
        """Get a setting value"""
        value = self.settings.get(key, default)
        is_binary = key in _BINARY_KEYS or "geometry" in key.lower() or key.lower().endswith("state")
        if is_binary and isinstance(value, str) and value:
            try:
                return QByteArray(base64.b64decode(value.encode('utf-8')))
            except Exception:
                return default
        return value

    def set(self, key, value):
        """Set a setting value and persist it."""
        if isinstance(value, QByteArray):
            value = base64.b64encode(value.data()).decode('utf-8')
        # Reload first so values written by other windows/instances survive.
        self.settings = self.load_settings()
        self.settings[key] = value
        self.save_settings()

    def get_column_widths(self, default_widths=None):
        """Get column widths with fallback to defaults, always reload from file"""
        if default_widths is None:
            default_widths = [200, 100, 150]
        self.settings = self.load_settings()
        widths = self.settings.get("column_widths", default_widths)
        if not isinstance(widths, list) or not all(isinstance(w, (int, float)) for w in widths):
            return list(default_widths)
        return [int(w) for w in widths]

    def set_column_widths(self, widths):
        """Set column widths"""
        self.set("column_widths", [int(w) for w in widths])
