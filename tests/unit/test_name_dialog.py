"""Live validation in the Rename / New Folder / New File dialogs."""
from PyQt6.QtWidgets import QDialogButtonBox

from ui.rename_dialog import NameDialog, RenameDialog, _selection_span, get_new_name


def ok_enabled(dlg):
    return dlg.buttons.button(QDialogButtonBox.StandardButton.Ok).isEnabled()


def test_selection_span_rules():
    assert _selection_span("hello.txt") == (0, 5)
    assert _selection_span("hello.tar.gz") == (0, 5)
    assert _selection_span("Makefile") == (0, 8)
    assert _selection_span(".bashrc") == (0, 7)
    assert _selection_span(".config.json") == (0, 7)


def test_invalid_names_disable_ok(qapp, tmp_path):
    (tmp_path / "taken.txt").write_text("")
    dlg = NameDialog("New File", "Name:", str(tmp_path), initial="ok.txt")
    assert ok_enabled(dlg)
    for bad, reason in [("a/b", "/"), ("..", "reserved"), ("", None), ("x" * 300, "too long"),
                        ("taken.txt", "already exists")]:
        dlg.line_edit.setText(bad)
        assert not ok_enabled(dlg), bad
        if reason:
            assert reason in dlg.message_label.text()
    dlg.line_edit.setText(".hidden")
    assert ok_enabled(dlg) and "hidden" in dlg.message_label.text()


def test_rename_allows_unchanged_and_case_change(qapp, tmp_path):
    (tmp_path / "Report.txt").write_text("")
    dlg = RenameDialog("Report.txt", directory=str(tmp_path))
    assert ok_enabled(dlg)
    assert dlg.line_edit.selectedText() == "Report"
    dlg.line_edit.setText("report.txt")
    assert ok_enabled(dlg)


def test_new_name_default_is_unique(qapp, tmp_path, monkeypatch):
    (tmp_path / "New Folder").mkdir()
    (tmp_path / "New Folder 2").mkdir()
    seen = {}
    from PyQt6.QtWidgets import QDialog
    def fake_exec(self):
        seen["text"] = self.line_edit.text()
        return QDialog.DialogCode.Accepted
    monkeypatch.setattr(NameDialog, "exec", fake_exec)
    name, ok = get_new_name(None, "New Folder", "Folder name:", str(tmp_path), "New Folder")
    assert ok and name == seen["text"] == "New Folder 3"
