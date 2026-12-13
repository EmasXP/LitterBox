#!/usr/bin/env python3
"""Lightweight selection persistence test using FileTab directly (no MainWindow)."""

import os
import sys
import tempfile

sys.path.insert(0, 'src')

from PyQt6.QtWidgets import QApplication
from ui.main_window import FileTab  # Reuse FileTab logic only


def test_filter_selection():
    app = QApplication.instance() or QApplication([])

    with tempfile.TemporaryDirectory() as tmp:
        # Create some files with predictable names
        names = ["alpha.txt", "alpine.txt", "beta.txt", "gamma.txt"]
        for n in names:
            open(os.path.join(tmp, n), 'w').close()

        tab = FileTab(tmp)
        tab.navigate_to(tmp)

        fl = tab.file_list
        assert fl.source_model.rowCount() == len(names)

        def current_name():
            path = fl.current_item_path()
            assert path, "No current item"
            return os.path.basename(path)

        target_name = 'alpine.txt'
        assert fl.select_item_by_name(target_name)

        # A filter that keeps the current item keeps it current.
        tab.apply_filter('al')
        assert current_name() == target_name
        assert fl.visible_names() == ['alpha.txt', 'alpine.txt']

        # Clearing the filter keeps it too.
        tab.clear_filter()
        assert current_name() == target_name

        # A filter that hides it moves to the first match.
        tab.apply_filter('gamma')
        assert current_name() == 'gamma.txt'


def test_filter_is_literal_text(qapp, tmp_path):
    """Regex metacharacters are matched literally and never error out."""
    for n in ["a.b.txt", "aXb.txt", "notes (1).txt", "c++.md"]:
        (tmp_path / n).write_text("")
    tab = FileTab(str(tmp_path))
    fl = tab.file_list
    tab.apply_filter('a.b')
    assert fl.visible_names() == ['a.b.txt']
    tab.apply_filter('(1')
    assert fl.visible_names() == ['notes (1).txt']
    tab.apply_filter('C++')
    assert fl.visible_names() == ['c++.md']
