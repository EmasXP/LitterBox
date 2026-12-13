"""
Tests for multiple selection delete and trash functionality.
"""
import os
import tempfile
import shutil
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from PyQt6.QtWidgets import QMessageBox
from PyQt6.QtCore import Qt

from ui.main_window import FileTab
from core.file_operations import FileOperations


@pytest.fixture
def temp_test_dir():
    """Create a temporary directory with test files"""
    temp_dir = tempfile.mkdtemp()

    # Create test files and folders
    test_files = [
        'file1.txt',
        'file2.txt',
        'file3.txt',
    ]

    for filename in test_files:
        filepath = os.path.join(temp_dir, filename)
        with open(filepath, 'w') as f:
            f.write(f"Test content for {filename}")

    # Create a test folder
    test_folder = os.path.join(temp_dir, 'test_folder')
    os.makedirs(test_folder)

    yield temp_dir

    # Cleanup
    if os.path.exists(temp_dir):
        shutil.rmtree(temp_dir)


@pytest.fixture
def file_tab(qapp, temp_test_dir):
    """Create a FileTab instance for testing"""
    tab = FileTab(temp_test_dir)
    # Wait for initial directory load
    qapp.processEvents()
    return tab


class TestMultipleSelectionDelete:
    """Tests for deleting multiple selected items"""

    def test_delete_single_item(self, file_tab, temp_test_dir, qapp, monkeypatch):
        """Test deleting a single item"""
        test_file = os.path.join(temp_test_dir, 'file1.txt')
        assert os.path.exists(test_file)

        # Mock the confirmation dialog to return Yes
        def mock_exec(self):
            return QMessageBox.StandardButton.Yes

        monkeypatch.setattr(QMessageBox, 'exec', mock_exec)

        # Delete the file
        file_tab.delete_item([test_file])
        qapp.processEvents()

        # Verify file was deleted
        assert not os.path.exists(test_file)

    def test_delete_multiple_items(self, file_tab, temp_test_dir, qapp, monkeypatch):
        """Test deleting multiple items at once"""
        test_files = [
            os.path.join(temp_test_dir, 'file1.txt'),
            os.path.join(temp_test_dir, 'file2.txt'),
            os.path.join(temp_test_dir, 'file3.txt'),
        ]

        for f in test_files:
            assert os.path.exists(f)

        # Mock the confirmation dialog to return Yes
        def mock_exec(self):
            return QMessageBox.StandardButton.Yes

        monkeypatch.setattr(QMessageBox, 'exec', mock_exec)

        # Delete all files
        file_tab.delete_item(test_files)
        qapp.processEvents()

        # Verify all files were deleted
        for f in test_files:
            assert not os.path.exists(f)

    def test_delete_confirmation_cancel(self, file_tab, temp_test_dir, qapp, monkeypatch):
        """Test that canceling delete confirmation keeps files"""
        test_file = os.path.join(temp_test_dir, 'file1.txt')
        assert os.path.exists(test_file)

        # Mock the confirmation dialog to return No
        def mock_exec(self):
            return QMessageBox.StandardButton.No

        monkeypatch.setattr(QMessageBox, 'exec', mock_exec)

        # Try to delete but cancel
        file_tab.delete_item([test_file])
        qapp.processEvents()

        # Verify file still exists
        assert os.path.exists(test_file)

    def test_delete_with_string_path(self, file_tab, temp_test_dir, qapp, monkeypatch):
        """Test delete method handles string path (backwards compatibility)"""
        test_file = os.path.join(temp_test_dir, 'file1.txt')
        assert os.path.exists(test_file)

        # Mock the confirmation dialog to return Yes
        def mock_exec(self):
            return QMessageBox.StandardButton.Yes

        monkeypatch.setattr(QMessageBox, 'exec', mock_exec)

        # Delete with string path instead of list
        file_tab.delete_item(test_file)
        qapp.processEvents()

        # Verify file was deleted
        assert not os.path.exists(test_file)

    def test_delete_empty_list(self, file_tab, qapp):
        """Test that delete with empty list does nothing"""
        # Should not raise an error
        file_tab.delete_item([])
        qapp.processEvents()

    def test_delete_partial_failure(self, file_tab, temp_test_dir, qapp, monkeypatch):
        """Test delete handles partial failures gracefully"""
        test_file1 = os.path.join(temp_test_dir, 'file1.txt')
        test_file2 = os.path.join(temp_test_dir, 'nonexistent.txt')

        assert os.path.exists(test_file1)
        assert not os.path.exists(test_file2)

        # Mock the confirmation dialog to return Yes
        def mock_exec(self):
            return QMessageBox.StandardButton.Yes

        monkeypatch.setattr(QMessageBox, 'exec', mock_exec)

        # Track if warning was shown
        warning_shown = []
        def mock_warning(*args, **kwargs):
            warning_shown.append(args)
            return QMessageBox.StandardButton.Ok

        monkeypatch.setattr(QMessageBox, 'warning', mock_warning)

        # Try to delete both files
        file_tab.delete_item([test_file1, test_file2])
        qapp.processEvents()

        # Verify successful file was deleted
        assert not os.path.exists(test_file1)

        # Verify warning was shown for failed file
        assert len(warning_shown) > 0


class TestMultipleSelectionTrash:
    """Tests for moving multiple selected items to trash"""

    def test_trash_single_item(self, file_tab, temp_test_dir, qapp):
        """Test moving a single item to trash"""
        test_file = os.path.join(temp_test_dir, 'file1.txt')
        assert os.path.exists(test_file)

        # Mock the trash operation to succeed
        with patch.object(FileOperations, 'trash_item', return_value=(True, "", None)):
            file_tab.move_to_trash([test_file])
            qapp.processEvents()

    def test_trash_multiple_items(self, file_tab, temp_test_dir, qapp):
        """Test moving multiple items to trash at once"""
        test_files = [
            os.path.join(temp_test_dir, 'file1.txt'),
            os.path.join(temp_test_dir, 'file2.txt'),
            os.path.join(temp_test_dir, 'file3.txt'),
        ]

        for f in test_files:
            assert os.path.exists(f)

        # Mock the trash operation to succeed
        with patch.object(FileOperations, 'trash_item', return_value=(True, "", None)):
            file_tab.move_to_trash(test_files)
            qapp.processEvents()

    def test_trash_with_string_path(self, file_tab, temp_test_dir, qapp):
        """Test trash method handles string path (backwards compatibility)"""
        test_file = os.path.join(temp_test_dir, 'file1.txt')
        assert os.path.exists(test_file)

        # Mock the trash operation to succeed
        with patch.object(FileOperations, 'trash_item', return_value=(True, "", None)):
            file_tab.move_to_trash(test_file)
            qapp.processEvents()

    def test_trash_empty_list(self, file_tab, qapp):
        """Test that trash with empty list does nothing"""
        # Should not raise an error
        file_tab.move_to_trash([])
        qapp.processEvents()

    def test_trash_partial_failure(self, file_tab, temp_test_dir, qapp, monkeypatch):
        """Test trash handles partial failures gracefully"""
        test_files = [
            os.path.join(temp_test_dir, 'file1.txt'),
            os.path.join(temp_test_dir, 'file2.txt'),
        ]

        # Track if warning was shown
        warning_shown = []
        def mock_warning(*args, **kwargs):
            warning_shown.append(args)
            return QMessageBox.StandardButton.Ok

        monkeypatch.setattr(QMessageBox, 'warning', mock_warning)

        # Mock trash to fail for second file
        call_count = [0]
        def mock_trash(path):
            call_count[0] += 1
            if call_count[0] == 2:
                return (False, "Trash command not available", None)
            return (True, "", None)

        with patch.object(FileOperations, 'trash_item', side_effect=mock_trash):
            file_tab.move_to_trash(test_files)
            qapp.processEvents()

        # Verify warning was shown for failed file
        assert len(warning_shown) > 0
        assert "Could Not Move to Trash" in str(warning_shown[0])
        assert "Trash command not available" in str(warning_shown[0])


class TestContextMenuWithMultipleSelection:
    """Tests for context menu behavior with multiple selections"""

    def test_context_menu_uses_selection(self, file_tab, temp_test_dir, qapp, monkeypatch):
        """Test that context menu uses all selected items"""
        test_files = [
            os.path.join(temp_test_dir, 'file1.txt'),
            os.path.join(temp_test_dir, 'file2.txt'),
        ]

        # Mock get_selected_items to return multiple items
        with patch.object(file_tab.file_list, 'get_selected_items', return_value=test_files):
            # Simulate right-clicking on one of the selected items
            # The menu should use all selected items
            from PyQt6.QtCore import QPoint
            from PyQt6.QtWidgets import QMenu

            # Mock menu.exec to prevent blocking
            original_exec = QMenu.exec
            menu_created = []
            def mock_exec(self, *args, **kwargs):
                menu_created.append(self)
                return None  # Don't actually show the menu

            monkeypatch.setattr(QMenu, 'exec', mock_exec)

            # Show context menu
            file_tab.show_context_menu(test_files[0], QPoint(0, 0))

            # Verify menu was created
            assert len(menu_created) > 0

    def _menu_texts(self, file_tab, path, monkeypatch):
        from PyQt6.QtCore import QPoint
        from PyQt6.QtWidgets import QMenu
        shown = []
        monkeypatch.setattr(QMenu, 'exec', lambda self, *a, **k: shown.append(
            [(act.text().replace("&", ""), act.isEnabled()) for act in self.actions()]))
        file_tab.show_context_menu(path, QPoint(0, 0))
        assert shown, "menu was not shown"
        return shown[-1]

    def test_context_menu_shows_count_for_multiple_items(self, file_tab, temp_test_dir, qapp, monkeypatch):
        """Trash and Delete say how many items they act on."""
        test_files = [os.path.join(temp_test_dir, f'file{i}.txt') for i in (1, 2, 3)]
        with patch.object(file_tab.file_list, 'get_selected_items', return_value=test_files):
            texts = [t for t, _ in self._menu_texts(file_tab, test_files[0], monkeypatch)]
        assert "Move to Trash (3 items)" in texts
        assert "Delete (3 items)" in texts

    def test_context_menu_disables_rename_for_multiple(self, file_tab, temp_test_dir, qapp, monkeypatch):
        """Rename and Open With are disabled for multiple selections."""
        test_files = [os.path.join(temp_test_dir, f'file{i}.txt') for i in (1, 2)]
        with patch.object(file_tab.file_list, 'get_selected_items', return_value=test_files):
            entries = dict(self._menu_texts(file_tab, test_files[0], monkeypatch))
        assert entries["Rename…"] is False
        assert entries["Open With…"] is False
        assert entries["Copy"] is True
