import os
import shutil
import sys
import tempfile
from pathlib import Path

import pytest

# Add src directory to Python path for imports
PROJECT_ROOT = Path(__file__).parent.parent
SRC_DIR = PROJECT_ROOT / 'src'
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

# Force offscreen platform early for all tests before any Qt import to reduce GUI driver related crashes
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# Isolate the test session from the real user account: settings, crash logs,
# bookmarks, mimeapps.list and the trash all derive from HOME / XDG_*_HOME.
# Without this, tests would overwrite ~/.config/litterbox/settings.json and
# depend on (and modify) the developer's own default applications.
_TEST_HOME = tempfile.mkdtemp(prefix="litterbox-test-home-")
os.environ["HOME"] = _TEST_HOME
for _var in ("XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_CACHE_HOME", "XDG_STATE_HOME"):
    os.environ.pop(_var, None)
# A neutral desktop so desktop-specific mimeapps.list files and
# OnlyShowIn/NotShowIn filtering behave the same on every machine.
os.environ["XDG_CURRENT_DESKTOP"] = "LitterBoxTest"

from PyQt6.QtWidgets import QApplication  # noqa: E402


@pytest.fixture(scope="session", autouse=True)
def qapp():
    """Provide a single QApplication instance for the whole test session.

    Avoids creating/destroying multiple QApplication objects which can cause
    segmentation faults in some PyQt builds when tests are run collectively.
    """
    app = QApplication.instance() or QApplication([])
    yield app
    shutil.rmtree(_TEST_HOME, ignore_errors=True)
