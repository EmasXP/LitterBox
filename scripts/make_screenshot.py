#!/usr/bin/env python3
"""Generate the HiDPI showcase screenshot (screenshot.png) from a mock folder.

Run with the system Python so Qt picks up the native Breeze style plugin when
installed (falls back to Fusion with a Breeze Light palette otherwise):

    python3 scripts/make_screenshot.py
    python3 scripts/make_screenshot.py --no-filter -o custom.png
"""
import argparse
import os
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path
from typing import Tuple

REPO_ROOT = Path(__file__).resolve().parent.parent


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Generate LitterBox showcase screenshot.")
    parser.add_argument(
        "-o", "--output",
        type=Path,
        default=REPO_ROOT / "screenshot.png",
        help="Output PNG path (default: screenshot.png in the repository root).",
    )
    parser.add_argument(
        "--scale",
        type=int,
        default=2,
        help="HiDPI scale factor (default: 2).",
    )
    parser.add_argument(
        "--no-filter",
        action="store_true",
        help="Keep the filter bar closed in the screenshot.",
    )
    return parser.parse_args()


def _set_mtime(path: Path, dt_str: str) -> None:
    ts = datetime.strptime(dt_str, "%Y-%m-%d %H:%M").timestamp()
    os.utime(path, (ts, ts))


def _write_sized(path: Path, header: bytes, total_size: int, dt_str: str,
                 executable: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "wb") as f:
        f.write(header)
        if total_size > len(header):
            f.truncate(total_size)
    if executable:
        os.chmod(path, 0o755)
    _set_mtime(path, dt_str)


def _write_breeze_kdeglobals(mock_home: Path) -> None:
    """Provide KDE Plasma 6 Breeze Light header/tools-area colors to breeze6.so."""
    cfg = mock_home / ".config" / "kdeglobals"
    cfg.parent.mkdir(parents=True, exist_ok=True)
    cfg.write_text(
        "[General]\n"
        "ColorScheme=BreezeLight\n"
        "\n"
        "[Colors:Header]\n"
        "BackgroundAlternate=239,240,241\n"
        "BackgroundNormal=222,224,226\n"
        "DecorationFocus=61,174,233\n"
        "DecorationHover=61,174,233\n"
        "ForegroundActive=61,174,233\n"
        "ForegroundInactive=112,125,138\n"
        "ForegroundLink=41,128,185\n"
        "ForegroundNegative=218,68,83\n"
        "ForegroundNeutral=246,116,0\n"
        "ForegroundNormal=35,38,41\n"
        "ForegroundPositive=39,174,96\n"
        "ForegroundVisited=155,89,182\n"
        "\n"
        "[Colors:Header][Inactive]\n"
        "BackgroundAlternate=239,240,241\n"
        "BackgroundNormal=222,224,226\n"
        "ForegroundNormal=35,38,41\n"
        "\n"
        "[Colors:Window]\n"
        "BackgroundAlternate=189,195,199\n"
        "BackgroundNormal=239,240,241\n"
        "ForegroundNormal=35,38,41\n"
        "\n"
        "[Colors:View]\n"
        "BackgroundAlternate=247,247,247\n"
        "BackgroundNormal=255,255,255\n"
        "ForegroundNormal=35,38,41\n"
        "\n"
        "[Colors:Selection]\n"
        "BackgroundNormal=61,174,233\n"
        "ForegroundNormal=255,255,255\n",
        encoding="utf-8",
    )


def _build_mock_filesystem(mock_home: Path) -> Tuple[Path, Path, Path]:
    _write_breeze_kdeglobals(mock_home)
    project = mock_home / "Projects" / "Starlight"
    downloads = mock_home / "Downloads"
    docs_sub = project / "docs"

    folders = [
        ("assets", "2026-12-08 14:22"),
        ("docs", "2026-12-12 16:45"),
        ("scripts", "2026-12-10 09:15"),
        ("src", "2026-12-13 11:50"),
        ("tests", "2026-12-13 11:58"),
    ]
    for name, dt in folders:
        d = project / name
        d.mkdir(parents=True, exist_ok=True)
        _set_mtime(d, dt)

    _write_sized(docs_sub / "design-notes.md", b"# Design Notes\n", 4200, "2026-12-12 16:40")
    _set_mtime(docs_sub, "2026-12-12 16:45")
    downloads.mkdir(parents=True, exist_ok=True)
    _write_sized(downloads / "openSUSE-Tumbleweed.iso", b"\x00", 12000, "2026-12-11 20:10")

    # Minimal valid magic bytes so QMimeDatabase resolves authentic MIME icons.
    png_hdr = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"
    jpg_hdr = b"\xff\xd8\xff\xe0\x00\x10JFIF"
    pdf_hdr = b"%PDF-1.7\n%\xe2\xe3\xcf\xd3\n"
    gz_hdr = b"\x1f\x8b\x08\x00\x00\x00\x00\x00"

    files = [
        (".gitignore", b"__pycache__/\n.venv/\n", 412, "2026-11-24 09:52", False),
        ("Architecture.pdf", pdf_hdr, 1_840_000, "2026-12-09 15:30", False),
        ("banner-mockup.png", png_hdr, 2_620_000, "2026-12-11 13:18", False),
        ("CHANGELOG.md", b"# Changelog\n", 12_700, "2026-12-13 10:05", False),
        ("deploy.sh", b"#!/bin/bash\nset -euo pipefail\n", 1_430, "2026-12-10 08:44", True),
        ("notes-2.txt", b"Sprint 2 notes\n", 842, "2026-12-06 19:12", False),
        ("notes-10.txt", b"Sprint 10 notes\n", 3_180, "2026-12-12 21:03", False),
        ("photo-desk.jpg", jpg_hdr, 3_490_000, "2026-12-07 17:25", False),
        ("pyproject.toml", b'[project]\nname = "starlight"\n', 640, "2026-12-04 11:10", False),
        ("README.md", b"# Starlight\n", 6_960, "2026-12-13 11:52", False),
        ("release-v2.0.tar.gz", gz_hdr, 14_890_000, "2026-12-12 22:40", False),
        ("theme-palette.json", b'{\n  "name": "Breeze"\n}\n', 1_940, "2026-12-11 10:28", False),
        ("TODO.md", b"# TODO\n", 920, "2026-12-13 12:19", False),
    ]
    for name, hdr, size, dt, exe in files:
        _write_sized(project / name, hdr, size, dt, executable=exe)

    return project, docs_sub, downloads


def main() -> int:
    args = _parse_args()

    with tempfile.TemporaryDirectory(prefix="litterbox-screenshot-") as tmp_dir:
        mock_home = Path(tmp_dir)
        # Isolate HOME and XDG paths before importing Qt or LitterBox so real
        # settings, bookmarks and trash are never touched.
        os.environ["HOME"] = str(mock_home)
        os.environ["XDG_CONFIG_HOME"] = str(mock_home / ".config")
        os.environ["XDG_DATA_HOME"] = str(mock_home / ".local" / "share")
        os.environ["XDG_CACHE_HOME"] = str(mock_home / ".cache")
        os.environ["QT_QPA_PLATFORM"] = "offscreen"
        os.environ["QT_SCALE_FACTOR"] = str(args.scale)

        project, docs_sub, downloads = _build_mock_filesystem(mock_home)

        sys.path.insert(0, str(REPO_ROOT / "src"))

        from PyQt6.QtCore import QCoreApplication, QPoint, QRectF, QSize, Qt
        from PyQt6.QtGui import (QColor, QFont, QIcon, QImage, QPainter,
                                 QPainterPath, QPalette, QPen, QPixmap)
        from PyQt6.QtWidgets import (QApplication, QGraphicsBlurEffect,
                                     QGraphicsPixmapItem, QGraphicsScene,
                                     QStyleFactory)

        from ui.main_window import MainWindow

        app = QApplication(["litterbox"])
        if "Breeze" in QStyleFactory.keys():
            app.setStyle("Breeze")
        QIcon.setThemeSearchPaths(["/usr/share/icons"])
        QIcon.setThemeName("breeze")
        app.setFont(QFont("Noto Sans", 10))

        # Authentic KDE Breeze Light palette.
        pal = QPalette()
        pal.setColor(QPalette.ColorRole.Window, QColor("#eff0f1"))
        pal.setColor(QPalette.ColorRole.WindowText, QColor("#232629"))
        pal.setColor(QPalette.ColorRole.Base, QColor("#ffffff"))
        pal.setColor(QPalette.ColorRole.AlternateBase, QColor("#f7f7f7"))
        pal.setColor(QPalette.ColorRole.ToolTipBase, QColor("#eff0f1"))
        pal.setColor(QPalette.ColorRole.ToolTipText, QColor("#232629"))
        pal.setColor(QPalette.ColorRole.PlaceholderText, QColor("#7f8c8d"))
        pal.setColor(QPalette.ColorRole.Text, QColor("#232629"))
        pal.setColor(QPalette.ColorRole.Button, QColor("#eff0f1"))
        pal.setColor(QPalette.ColorRole.ButtonText, QColor("#232629"))
        pal.setColor(QPalette.ColorRole.BrightText, QColor("#ffffff"))
        pal.setColor(QPalette.ColorRole.Light, QColor("#ffffff"))
        pal.setColor(QPalette.ColorRole.Midlight, QColor("#f5f6f7"))
        pal.setColor(QPalette.ColorRole.Mid, QColor("#c6c8c9"))
        pal.setColor(QPalette.ColorRole.Dark, QColor("#bdc3c7"))
        pal.setColor(QPalette.ColorRole.Shadow, QColor("#76797c"))
        pal.setColor(QPalette.ColorRole.Highlight, QColor("#3daee9"))
        pal.setColor(QPalette.ColorRole.HighlightedText, QColor("#ffffff"))
        pal.setColor(QPalette.ColorRole.Link, QColor("#2980b9"))
        disabled = QColor("#a0a6ab")
        pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, disabled)
        pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.WindowText, disabled)
        pal.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, disabled)
        app.setPalette(pal)

        # Open docs first and go up so Back is enabled and `docs` stays as a
        # dimmed trail crumb; open Downloads in a second tab to show tabs.
        win = MainWindow([str(docs_sub), str(downloads)])
        win.tab_widget.setCurrentIndex(0)
        tab = win.get_current_tab()
        assert tab is not None
        tab.go_up()
        tab.file_list.select_paths([str(project / "notes-2.txt"), str(project / "notes-10.txt")])
        tab.file_list.setFocus()

        win.resize(860, 675 if not args.no_filter else 640)
        win.show()
        for _ in range(10):
            QCoreApplication.processEvents()
            time.sleep(0.02)
        if not args.no_filter:
            tab.filter_bar.show_filter("")
            tab.file_list.setFocus()
            for _ in range(5):
                QCoreApplication.processEvents()
        tab.file_list.scrollToTop()
        win.statusBar().clearMessage()
        for _ in range(5):
            QCoreApplication.processEvents()

        content = win.grab()

        # Frame the window in a KDE Plasma 6 Breeze Light unified titlebar + shadow.
        dpr = content.devicePixelRatio()
        scale = int(round(dpr))
        cw = int(round(content.width() / dpr))
        ch = int(round(content.height() / dpr))
        title_h = 30
        radius = 6
        pad_x, pad_top, pad_bottom = 56, 42, 66
        win_w, win_h = cw, ch + title_h
        total_w = win_w + pad_x * 2
        total_h = win_h + pad_top + pad_bottom

        canvas = QImage(total_w * scale, total_h * scale, QImage.Format.Format_ARGB32_Premultiplied)
        canvas.setDevicePixelRatio(dpr)
        canvas.fill(Qt.GlobalColor.transparent)

        shadow_src = QPixmap(total_w * scale, total_h * scale)
        shadow_src.fill(Qt.GlobalColor.transparent)
        sp = QPainter(shadow_src)
        sp.setRenderHint(QPainter.RenderHint.Antialiasing)
        shadow_path = QPainterPath()
        shadow_path.addRoundedRect(
            QRectF(pad_x * scale, (pad_top + 6) * scale, win_w * scale, win_h * scale),
            radius * scale,
            radius * scale,
        )
        sp.fillPath(shadow_path, QColor(0, 0, 0, 105))
        sp.end()

        scene = QGraphicsScene()
        item = QGraphicsPixmapItem(shadow_src)
        blur = QGraphicsBlurEffect()
        blur.setBlurRadius(34 * scale)
        blur.setBlurHints(QGraphicsBlurEffect.BlurHint.QualityHint)
        item.setGraphicsEffect(blur)
        scene.addItem(item)
        scene.setSceneRect(0, 0, total_w * scale, total_h * scale)

        p = QPainter(canvas)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.save()
        p.scale(1.0 / scale, 1.0 / scale)
        scene.render(
            p,
            QRectF(0, 0, total_w * scale, total_h * scale),
            QRectF(0, 0, total_w * scale, total_h * scale),
        )
        p.restore()

        win_rect = QRectF(pad_x, pad_top, win_w, win_h)
        clip_path = QPainterPath()
        clip_path.addRoundedRect(win_rect, radius, radius)
        p.save()
        p.setClipPath(clip_path)

        tb_rect = QRectF(pad_x, pad_top, win_w, title_h)
        p.fillRect(tb_rect, QColor("#dee0e2"))

        app_icon = win.windowIcon()
        if not app_icon.isNull():
            p.drawPixmap(pad_x + 8, pad_top + (title_h - 18) // 2, app_icon.pixmap(QSize(18, 18)))

        p.setFont(QFont("Noto Sans", 10))
        p.setPen(QColor("#232629"))
        p.drawText(tb_rect, Qt.AlignmentFlag.AlignCenter, win.windowTitle())

        btn_pen = QPen(
            QColor("#232629"), 1.25, Qt.PenStyle.SolidLine,
            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin,
        )
        p.setPen(btn_pen)
        cy = pad_top + title_h / 2.0
        mx, ux, cx = pad_x + win_w - 64, pad_x + win_w - 40, pad_x + win_w - 17
        p.drawLine(QPoint(int(mx - 4), int(cy - 2)), QPoint(int(mx), int(cy + 2)))
        p.drawLine(QPoint(int(mx), int(cy + 2)), QPoint(int(mx + 4), int(cy - 2)))
        p.drawLine(QPoint(int(ux - 4), int(cy + 2)), QPoint(int(ux), int(cy - 2)))
        p.drawLine(QPoint(int(ux), int(cy - 2)), QPoint(int(ux + 4), int(cy + 2)))
        p.drawLine(QPoint(int(cx - 4), int(cy - 4)), QPoint(int(cx + 4), int(cy + 4)))
        p.drawLine(QPoint(int(cx + 4), int(cy - 4)), QPoint(int(cx - 4), int(cy + 4)))

        p.drawPixmap(pad_x, pad_top + title_h, content)
        p.restore()

        p.setPen(QPen(QColor(0, 0, 0, 55), 1.0))
        p.drawRoundedRect(win_rect.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius)
        p.end()

        args.output.parent.mkdir(parents=True, exist_ok=True)
        canvas.save(str(args.output))
        print(f"Saved {args.output} ({canvas.width()}x{canvas.height()}, style={app.style().objectName()})")

        for t in win.tabs():
            t.shutdown()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
