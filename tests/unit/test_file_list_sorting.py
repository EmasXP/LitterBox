"""Sorting in the file list: folders first, natural order, size and date."""
from datetime import datetime

import pytest
from PyQt6.QtCore import Qt

from ui.file_list_view import FileListModel, FileSortProxyModel

ASC, DESC = Qt.SortOrder.AscendingOrder, Qt.SortOrder.DescendingOrder


def info(name, size=0, is_dir=False, mtime=1_700_000_000):
    return {"name": name, "path": f"/t/{name}", "is_dir": is_dir, "is_symlink": False,
            "is_broken_link": False, "size": size, "mode": 0o644,
            "modified": datetime.fromtimestamp(mtime)}


def names(model):
    return [model.entry(r).name for r in range(model.rowCount())]


@pytest.fixture
def model(qapp):
    return FileListModel()


def test_natural_case_insensitive_name_order(model):
    model.set_entries([info(n) for n in ["file10.txt", "File2.txt", "file1.txt", "b", "A"]])
    assert names(model) == ["A", "b", "file1.txt", "File2.txt", "file10.txt"]


def test_folders_first_in_both_directions(model):
    model.set_entries([info("b.txt"), info("zdir", is_dir=True), info("a.txt"), info("adir", is_dir=True)])
    assert names(model) == ["adir", "zdir", "a.txt", "b.txt"]
    model.sort(0, DESC)
    assert names(model) == ["zdir", "adir", "b.txt", "a.txt"]


def test_size_sort_uses_bytes_not_text(model):
    model.set_entries([info("large.mp4", 1932735283), info("medium.zip", 164626432),
                       info("small.pdf", 512000), info("tiny.txt", 10485760),
                       info("dir", is_dir=True)])
    model.sort(1, ASC)
    assert names(model) == ["dir", "small.pdf", "tiny.txt", "medium.zip", "large.mp4"]
    model.sort(1, DESC)
    assert names(model) == ["dir", "large.mp4", "medium.zip", "tiny.txt", "small.pdf"]


def test_equal_sizes_fall_back_to_name(model):
    model.set_entries([info("b", 5), info("a", 5), info("c", 1)])
    model.sort(1, ASC)
    assert names(model) == ["c", "a", "b"]


def test_date_sort(model):
    model.set_entries([info("old", mtime=1_000_000_000), info("new", mtime=1_800_000_000),
                       info("mid", mtime=1_500_000_000)])
    model.sort(2, DESC)
    assert names(model) == ["new", "mid", "old"]


def test_incremental_insert_keeps_order(model):
    model.set_entries([info("file1"), info("file3"), info("dir", is_dir=True)])
    model.update_entries([info("file1"), info("file3"), info("dir", is_dir=True),
                          info("file2"), info("adir", is_dir=True)])
    assert names(model) == ["adir", "dir", "file1", "file2", "file3"]


def test_bulk_insert_keeps_order(model):
    model.set_entries([])
    model.update_entries([info(f"f{i}") for i in range(100, 0, -1)])
    assert names(model) == [f"f{i}" for i in range(1, 101)]


def test_size_change_resorts_when_sorted_by_size(model):
    model.sort(1, ASC)
    model.set_entries([info("a", 1), info("b", 2), info("c", 3)])
    model.update_entries([info("a", 10), info("b", 2), info("c", 3)])
    assert names(model) == ["b", "c", "a"]


def test_proxy_forwards_sort_to_source(model):
    proxy = FileSortProxyModel()
    proxy.setSourceModel(model)
    model.set_entries([info("a", 3), info("b", 1)])
    proxy.sort(1, ASC)
    assert [proxy.index(r, 0).data() for r in range(2)] == ["b", "a"]
    assert model.sort_column() == 1


def test_size_role_is_none_for_folders(model):
    model.set_entries([info("d", is_dir=True), info("f", 42)])
    assert model.data(model.index(0, 1), Qt.ItemDataRole.UserRole) is None
    assert model.data(model.index(1, 1), Qt.ItemDataRole.UserRole) == 42
    assert model.data(model.index(0, 1)) == ""
