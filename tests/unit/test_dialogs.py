"""Properties, conflict and Open With dialogs."""
import os
import stat
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from PyQt6.QtWidgets import QDialog

from ui.conflict_dialog import ConflictDialog
from ui.properties_dialog import PropertiesDialog


# ---------------------------------------------------------------- properties

def test_properties_for_missing_path_does_not_crash(qapp, tmp_path):
    dlg = PropertiesDialog(str(tmp_path / "gone"))
    assert dlg.windowTitle() == "Properties"
    dlg.deleteLater()


def test_chmod_preserves_special_bits(qapp, tmp_path):
    d = tmp_path / "shared"
    d.mkdir()
    os.chmod(d, 0o2775 | stat.S_ISVTX)
    dlg = PropertiesDialog(str(d))
    assert not dlg.apply_perm_btn.isEnabled(), "nothing changed yet"
    dlg.other_read_cb.setChecked(False)
    assert dlg.apply_perm_btn.isEnabled()
    dlg.apply_permissions()
    mode = stat.S_IMODE(os.stat(d).st_mode)
    assert mode == 0o3771, oct(mode)
    assert not dlg.apply_perm_btn.isEnabled()
    dlg.done(0)
    dlg.deleteLater()


def test_symlink_shows_target(qapp, tmp_path):
    target = tmp_path / "real.txt"
    target.write_text("x")
    os.symlink(target, tmp_path / "link.txt")
    dlg = PropertiesDialog(str(tmp_path / "link.txt"))
    from PyQt6.QtWidgets import QLabel
    texts = [l.text() for l in dlg.findChildren(QLabel)]
    assert str(target) in texts
    dlg.deleteLater()


def test_folder_size_stops_when_dialog_closes(qapp, tmp_path):
    dlg = PropertiesDialog(str(tmp_path))
    dlg.done(0)
    assert dlg.folder_size_worker is not None and dlg.folder_size_worker._stop
    dlg.deleteLater()


def test_folder_size_worker_handles_large_totals(qtbot, tmp_path):
    from ui.properties_dialog import FolderSizeWorker
    big = tmp_path / "sparse.bin"
    with open(big, "wb") as f:
        f.truncate(5 * 1024 ** 3)  # sparse: no disk use
    worker = FolderSizeWorker(str(tmp_path))
    got = []
    worker.done.connect(got.append)
    worker.run()
    assert got == [5 * 1024 ** 3]


# ------------------------------------------------------------------ conflict

def test_esc_cancels_transfer(qapp, tmp_path):
    existing = tmp_path / "a.txt"
    existing.write_text("")
    dlg = ConflictDialog("a.txt", existing_path=str(existing))
    dlg.reject()
    assert dlg.decision == "cancel"


def test_merge_wording_for_folders(qapp, tmp_path):
    (tmp_path / "src" / "d").mkdir(parents=True)
    (tmp_path / "dst" / "d").mkdir(parents=True)
    dlg = ConflictDialog("d", source_path=str(tmp_path / "src" / "d"),
                         existing_path=str(tmp_path / "dst" / "d"))
    assert dlg.tabs.tabText(1) == "Merge"
    dlg.tabs.setCurrentIndex(1)
    assert dlg.ok_btn.text() == "Merge"


def test_type_mismatch_disables_overwrite(qapp, tmp_path):
    (tmp_path / "src" / "x").mkdir(parents=True)
    (tmp_path / "dst").mkdir()
    (tmp_path / "dst" / "x").write_text("")
    dlg = ConflictDialog("x", source_path=str(tmp_path / "src" / "x"),
                         existing_path=str(tmp_path / "dst" / "x"))
    assert not dlg.tabs.isTabEnabled(1)


def test_skip_all(qapp, tmp_path):
    existing = tmp_path / "a.txt"
    existing.write_text("")
    dlg = ConflictDialog("a.txt", existing_path=str(existing))
    dlg.apply_all_cb.setChecked(True)
    dlg._skip()
    assert dlg.decision == "skip" and dlg.apply_all


def test_invalid_name_message_keeps_case(qapp, tmp_path):
    existing = tmp_path / "a.txt"
    existing.write_text("")
    dlg = ConflictDialog("a.txt", existing_path=str(existing))
    dlg.rename_edit.setText("bad\x00name")
    assert "NUL" in dlg.name_conflict_warning.text()


# ----------------------------------------------------------------- open with

def _app(name, path, desktop_id=None, categories=()):
    app = MagicMock()
    app.name = name
    app.path = path
    app.desktop_id = desktop_id or os.path.basename(path)
    app.icon = ""
    app.comment = ""
    app.generic_name = ""
    app.categories = list(categories)
    return app


def test_open_with_filter_show_all_and_set_default(qapp, tmp_path):
    from ui import application_selection_dialog as mod
    f = tmp_path / "a.txt"
    f.write_text("x")
    kate = _app("Kate", "/apps/kde/kate.desktop", "kde-kate.desktop", ["Utility", "TextEditor"])
    gedit = _app("Gedit", "/apps/gedit.desktop", categories=["Utility"])
    gimp = _app("GIMP", "/apps/gimp.desktop", categories=["Graphics"])
    mgr = MagicMock()
    mgr.get_mime_type.return_value = "text/plain"
    mgr.mime_comment.return_value = "plain text document"
    mgr.get_default_application.return_value = kate
    mgr.get_ranked_applications_for_file.return_value = [kate, gedit]
    mgr.get_all_visible_applications.return_value = [gedit, gimp, kate]
    mgr.set_default_application_for_file.return_value = True
    with patch.object(mod, "get_application_manager", return_value=mgr):
        dlg = mod.ApplicationSelectionDialog(str(f))
        names = [dlg.app_list.item(i).text() for i in range(dlg.app_list.count())]
        assert names == ["Kate (default)", "Gedit"], "no fake separator rows"
        assert not dlg.set_default_btn.isEnabled()
        dlg.show_all_cb.setChecked(True)
        assert dlg.view_stack.currentWidget() is dlg.category_tree
        top_labels = [dlg.category_tree.topLevelItem(i).text(0)
                      for i in range(dlg.category_tree.topLevelItemCount())]
        assert top_labels == ["Recommended (2)", "Graphics (1)"]
        dlg.search_edit.setText("gi")
        assert dlg.get_selected_application() is gimp
        assert dlg.set_default_btn.isEnabled()
        dlg.set_as_default()
        mgr.set_default_application_for_file.assert_called_with(str(f), "gimp.desktop")
        dlg.search_edit.setText("kat")
        assert dlg.get_selected_application() is kate
        got = []
        dlg.application_selected.connect(got.append)
        dlg.open_with_selected()
        assert got == [kate] and dlg.result() == QDialog.DialogCode.Accepted
