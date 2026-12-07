"""ImageFlow design tokens and pixel-aligned line icons."""
from __future__ import annotations

import ctypes
import sys
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QByteArray, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer

from .typography import TYPE, type_css

LIGHT = dict(window="#fafafa", panel="#fcfcfd", workspace="#eef0f2", ink="#222427",
             muted="#61666d", hairline="#dce0e4", hover="#edf0f3", press="#e3e7eb",
             accent="#25282c", accent_ink="#ffffff", tile="#dbe0e5", field="#f7f8f9",
             inactive="#9298a1", surface="#ffffff", hintRing="#65748e")
DARK = dict(window="#181a1d", panel="#1e2125", workspace="#141619", ink="#eeeff1",
            muted="#adb3ba", hairline="#353a40", hover="#2c3036", press="#383e45",
            accent="#edeff2", accent_ink="#202327", tile="#444a51", field="#262a2f",
            inactive="#757d86", surface="#262a2f", hintRing="#aebfd9")

RESOURCES = Path(__file__).with_name("resources")
GLYPHS = {
    "folder": "folder-open", "import": "download", "export": "upload",
    "grid": "panels-top-left", "cutout": "scan-line", "undo": "undo-2",
    "redo": "redo-2", "pointer": "mouse-pointer-2", "ruler": "ruler",
    "text": "type", "eye": "eye", "minus": "minus", "plus": "plus",
    "settings": "settings-2", "rotate_left": "rotate-ccw", "rotate_right": "rotate-cw",
    "flip_x": "flip-horizontal-2", "flip_y": "flip-vertical-2",
    "center_x": "align-center-horizontal", "center_y": "align-center-vertical",
    "restore": "history", "edit": "pencil", "trash": "trash-2",
    "filter": "list-filter", "check": "check", "eraser": "eraser", "brush": "paintbrush",
    "chevron_down": "chevron-down", "help": "circle-help", "review": "circle-alert",
    "circle": "circle", "close": "x", "mouse": "mouse", "book": "book-open",
    "previous": "chevron-left", "next": "chevron-right", "empty": "image-off", "busy": "loader-circle",
    "maximize": "window-maximize", "restore_window": "window-restore",
}


def app_icon():
    return QIcon(str(RESOURCES / "app.ico"))


def icon(name, color):
    return QIcon(cached_icon(name, color))


@lru_cache(maxsize=200)
def cached_icon(name, color):
    if name == "brand":
        return app_icon()
    file = RESOURCES / "icons" / f"{GLYPHS[name]}.svg"
    svg = file.read_bytes().replace(b"currentColor", color.encode("ascii"))
    svg = svg.replace(b'stroke-width="2"', b'stroke-width="1.7"')
    target = QPixmap(40, 40)
    target.fill(Qt.GlobalColor.transparent)
    renderer = QSvgRenderer(QByteArray(svg))
    with QPainter(target) as painter:
        renderer.render(painter)
    target.setDevicePixelRatio(2)
    return QIcon(target)


def checker(colors):
    tile = QPixmap(16, 16)
    tile.fill(QColor(colors["hover"]))
    with QPainter(tile) as painter:
        painter.fillRect(0, 0, 8, 8, QColor(colors["tile"]))
        painter.fillRect(8, 8, 8, 8, QColor(colors["tile"]))
    return tile


def titlebar(window, dark):
    if sys.platform == "win32":
        value = ctypes.c_int(int(dark))
        ctypes.windll.dwmapi.DwmSetWindowAttribute(ctypes.c_void_p(int(window.winId())),
                                                  20, ctypes.byref(value), ctypes.sizeof(value))


def stylesheet(c):
    checked = (RESOURCES / "checkbox.svg").as_posix()
    return f"""
    QWidget {{ color:{c['ink']}; }}
    QMainWindow, QDialog, QToolTip {{ background:{c['window']}; }}
    QFrame[bar="top"], QFrame[bar="focus"] {{ background:{c['window']}; border-bottom:1px solid {c['hairline']}; }}
    QFrame[bar="bottom"] {{ background:{c['window']}; border-top:1px solid {c['hairline']}; }}
    QFrame[bar="rail"] {{ background:{c['panel']}; border-right:1px solid {c['hairline']}; }}
    QScrollArea#inspector {{ background:{c['panel']}; border:0; border-left:1px solid {c['hairline']}; }}
    QWidget#inspectorBody {{ background:{c['panel']}; }}
    QFrame#inspectorFooter {{ background:{c['panel']}; border-top:1px solid {c['hairline']};
        border-left:1px solid {c['hairline']}; }}
    QFrame[panelSection="true"] {{ border-bottom:1px solid {c['hairline']}; }}
    QLabel[muted="true"] {{ color:{c['muted']}; }}
    QLabel[section="true"] {{ {type_css('section')} }}
    QLabel[subheading="true"] {{ {type_css('subheading')} color:{c['muted']}; }}
    QLabel[dialogTitle="true"] {{ {type_css('title')} }}
    QToolButton[brand="true"] {{ {type_css('brand')} padding:3px 9px; border:none; }}
    QToolButton[brand="true"]::menu-indicator {{ image:none; width:0; }}
    QComboBox, QSpinBox, QLineEdit, QPlainTextEdit, QPushButton, QToolButton {{
        background:{c['field']}; border:1px solid {c['hairline']}; border-radius:6px;
        min-height:18px; padding:5px 8px;
        selection-background-color:{c['accent']}; selection-color:{c['accent_ink']};
    }}
    QLineEdit, QComboBox, QSpinBox {{ min-height:20px; padding-top:6px; padding-bottom:6px; }}
    QSpinBox[compactField="true"] {{ padding-top:4px; padding-bottom:4px; }}
    QToolButton[flat="true"], QPushButton[flat="true"] {{
        background:transparent; border:1px solid transparent; padding:0;
    }}
    QToolButton[railTool="true"] {{ border-radius:8px; }}
    QToolButton[captionControl="true"] {{ border-radius:5px; }}
    QToolButton[swatch="true"] {{
        background:transparent; border:1px solid transparent; padding:0; border-radius:16px;
        min-height:29px; max-height:29px;
    }}
    QToolButton[smallSwatch="true"] {{ min-height:20px; max-height:20px; border-radius:11px; }}
    QToolButton[paletteSwatch="true"] {{ min-height:22px; max-height:22px; border-radius:12px; }}
    QFrame#inlineMark, QFrame#tutorialCard {{
        background:{c['surface']}; border:1px solid {c['hairline']}; border-radius:8px;
    }}
    QFrame#inlineMark QLineEdit {{ padding-left:6px; }}
    QPushButton[compact="true"], QPushButton[segment="true"] {{
        padding:4px 7px; min-height:17px; {type_css('caption')}
    }}
    QPushButton[segment="true"] {{ background:transparent; }}
    QPushButton:hover, QToolButton:hover, QComboBox:hover {{ background:{c['hover']}; }}
    QPushButton:pressed, QToolButton:pressed, QPushButton:checked, QToolButton:checked {{
        background:{c['press']}; border:1px solid {c['hairline']};
    }}
    QPushButton[segment="true"]:checked {{
        border-color:{c['accent']}; color:{c['accent_ink']}; background:{c['accent']}; {type_css('emphasis')}
    }}
    QToolButton[lineSample="true"] {{ min-height:0; padding:0; }}
    QToolButton[lineSample="true"]:checked {{ border-color:{c['muted']}; }}
    QPushButton::menu-indicator, QToolButton::menu-indicator {{ image:none; width:0; }}
    QLineEdit[measureResult="true"] {{ {type_css('emphasis')} }}
    QCheckBox {{ spacing:7px; }}
    QCheckBox::indicator {{
        width:15px; height:15px; border:1px solid {c['hairline']};
        border-radius:4px; background:{c['field']};
    }}
    QCheckBox::indicator:hover {{ border-color:{c['muted']}; }}
    QCheckBox::indicator:checked {{ border:0; image:url("{checked}"); }}
    QToolButton[swatch="true"]:checked {{ background:transparent; border-color:transparent; }}
    QPushButton[primary="true"] {{
        color:{c['accent_ink']}; background:{c['accent']}; border-color:{c['accent']}; {type_css('emphasis')}
    }}
    QPushButton[primary="true"]:hover {{ background:{c['muted']}; border-color:{c['muted']}; }}
    QPushButton[exportAction="true"] {{ {type_css('action')} min-height:32px; }}
    QPushButton:disabled, QToolButton:disabled {{
        color:{c['inactive']}; background:transparent; border-color:transparent;
    }}
    QLineEdit:focus, QPlainTextEdit:focus, QComboBox:focus, QSpinBox:focus, QPushButton:focus {{ border-color:{c['muted']}; }}
    QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled {{ color:{c['inactive']}; }}
    QComboBox::drop-down, QComboBox::down-arrow {{ border:0; width:20px; image:none; }}
    QComboBox {{ padding-right:23px; }}
    QSpinBox {{ padding-right:23px; }}
    QSpinBox::up-button, QSpinBox::down-button {{
        subcontrol-origin:border; width:20px; background:transparent; border:0;
    }}
    QSpinBox::up-button {{ subcontrol-position:top right; margin:2px 2px 0 0; }}
    QSpinBox::down-button {{ subcontrol-position:bottom right; margin:0 2px 2px 0; }}
    QSpinBox::up-button:hover, QSpinBox::down-button:hover {{ background:{c['hover']}; }}
    QSpinBox::up-arrow, QSpinBox::down-arrow {{ image:none; }}
    QAbstractItemView {{ background:{c['surface']}; border:1px solid {c['hairline']}; border-radius:7px;
        padding:3px; selection-background-color:{c['hover']}; selection-color:{c['ink']}; }}
    QListWidget::item {{ min-height:22px; padding:4px 8px; border-radius:4px; }}
    QListWidget::item:hover {{ background:{c['hover']}; }}
    QMenu {{ padding:5px; background:transparent; border:0; }}
    QMenu::item {{ min-height:{TYPE['body'].line}px; padding:6px 23px 6px 10px; border-radius:5px; }}
    QMenu::item:selected {{ background:{c['hover']}; }}
    QMenu::item:disabled {{ color:{c['inactive']}; }}
    QMenu::separator {{ height:1px; background:{c['hairline']}; margin:4px; }}
    QScrollBar:vertical {{ width:9px; background:transparent; margin:1px; }}
    QScrollBar::handle:vertical {{ border-radius:3px; background:{c['hairline']}; min-height:28px; }}
    QScrollBar::handle:vertical:hover {{ background:{c['muted']}; }}
    QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height:0; }}
    QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background:transparent; }}
    QSlider::groove:horizontal {{ height:3px; background:{c['hairline']}; border-radius:1px; }}
    QSlider::handle:horizontal {{ width:12px; height:12px; margin:-5px 0; border-radius:6px;
        background:{c['accent']}; }}
    QToolTip {{ padding:4px; border:1px solid {c['hairline']}; }}
    QProgressBar {{ border:1px solid {c['hairline']}; border-radius:5px; text-align:center; min-height:15px; }}
    QProgressBar::chunk {{ background:{c['hairline']}; }}
    QProgressBar[compactProgress="true"] {{ background:{c['field']}; border-radius:3px; min-height:5px; }}
    QProgressBar[compactProgress="true"]::chunk {{ background:{c['muted']}; border-radius:2px; }}
    """
