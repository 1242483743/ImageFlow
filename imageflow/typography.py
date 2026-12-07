"""UI type roles using Windows system fonts, separate from the artwork renderer."""
from dataclasses import dataclass
from functools import lru_cache

from PySide6.QtGui import QFont, QFontDatabase
from PySide6.QtWidgets import QToolTip


@dataclass(frozen=True)
class TypeRole:
    pixels: int
    weight: QFont.Weight
    line: int
    tracking: float = 0.0


REGULAR = QFont.Weight.Normal
MEDIUM = QFont.Weight.Medium
TYPE = {
    "body": TypeRole(13, REGULAR, 20),
    "caption": TypeRole(12, REGULAR, 18),
    "section": TypeRole(13, MEDIUM, 20, .10),
    "subheading": TypeRole(12, MEDIUM, 18, .10),
    "title": TypeRole(17, MEDIUM, 24, .10),
    "brand": TypeRole(17, QFont.Weight.DemiBold, 24, .10),
    "action": TypeRole(14, MEDIUM, 21),
    "emphasis": TypeRole(13, MEDIUM, 20),
    "empty_title": TypeRole(19, MEDIUM, 29, .12),
}

# Priority is per glyph. Segoe UI supplies Latin and digits, YaHei UI supplies
# Han; the remaining Windows families cover additional scripts and symbols.
SYSTEM_FAMILIES = ("Segoe UI", "Microsoft YaHei UI", "Microsoft YaHei", "Yu Gothic UI", "Malgun Gothic",
                   "SimSun", "Segoe UI Symbol", "Nirmala UI", "Tahoma", "Arial")


@lru_cache(maxsize=1)
def system_families():
    available = set(QFontDatabase.families())
    return tuple(family for family in SYSTEM_FAMILIES if family in available)


def ui_font(role="body"):
    spec = TYPE[role]
    families = system_families()
    font = QFont()
    if families:
        font.setFamilies(list(families))
    font.setPixelSize(spec.pixels)
    font.setWeight(spec.weight)
    font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, spec.tracking)
    return font


def install_typography(application):
    application.setFont(ui_font())
    QToolTip.setFont(ui_font("caption"))


def type_css(role):
    spec = TYPE[role]
    return f"font-size:{spec.pixels}px; font-weight:{spec.weight.value};"
