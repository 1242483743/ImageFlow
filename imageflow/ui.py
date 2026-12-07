"""Shared chrome for action controls, popups and in-app dialogs."""
from __future__ import annotations

import re

from PySide6.QtCore import QPoint, QPointF, QRectF, QSignalBlocker, QSize, Qt
from PySide6.QtGui import QColor, QFontMetrics, QGuiApplication, QIcon, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QDialog, QFrame, QHBoxLayout, QLabel, QLineEdit, QMenu, QPushButton, QSlider,
    QStyle, QStyleOptionButton, QStylePainter, QToolButton, QVBoxLayout,
)

from .theme import DARK, LIGHT, icon
from .typography import TYPE, ui_font

CONTROL_HEIGHT = TYPE["body"].line + 14
COMPACT_HEIGHT = TYPE["body"].line + 11
ICON_GAP = 6


def glyph(painter, name, center, size, color, upside_down=False):
    target = QRectF(center.x() - size / 2, center.y() - size / 2, size, size)
    painter.save()
    if upside_down:
        painter.translate(center)
        painter.rotate(180)
        painter.translate(-center)
    icon(name, color.name()).paint(painter, target.toRect())
    painter.restore()


class AnchoredMenuButton:
    def setMenu(self, menu):
        if self.menu() is None:
            self.clicked.connect(self.showMenu)
        self.dropdown = menu

    def menu(self):
        return getattr(self, "dropdown", None)

    def showMenu(self):
        if menu := self.menu():
            menu.open_below(self)


class MenuToolButton(AnchoredMenuButton, QToolButton):
    def nextCheckState(self):
        if self.menu() is None:
            super().nextCheckState()


class CommandButton(AnchoredMenuButton, QPushButton):
    """Optically align text, a leading icon and an optional trailing chevron."""

    def content_metrics(self, option):
        metrics = QFontMetrics(self.font())
        caption = metrics.horizontalAdvance(self.text())
        picture = self.iconSize().width() + ICON_GAP if not self.icon().isNull() else 0
        chevron = 14 + ICON_GAP if self.menu() else 0
        return caption, picture, chevron, (option.rect.width() - caption - picture - chevron) / 2

    def sizeHint(self):
        size = super().sizeHint()
        content = self.fontMetrics().horizontalAdvance(self.text()) + 20
        if not self.icon().isNull():
            content += self.iconSize().width() + ICON_GAP
        if self.menu():
            content += 14 + ICON_GAP
        height = 44 if self.property("exportAction") else COMPACT_HEIGHT if self.property("compact") else CONTROL_HEIGHT
        return QSize(max(size.width(), content), height)

    def paintEvent(self, event):
        option = QStyleOptionButton()
        self.initStyleOption(option)
        option.text = ""
        option.icon = QIcon()
        option.features &= ~QStyleOptionButton.ButtonFeature.HasMenu
        with QStylePainter(self) as painter:
            painter.drawControl(QStyle.ControlElement.CE_PushButton, option)
            palette, role = option.palette, QPalette.ColorRole.ButtonText
            color = palette.color(role)
            if not self.isEnabled():
                color = palette.color(QPalette.ColorGroup.Disabled, role)
            if self.isEnabled() and (self.property("primary") or self.property("segment") and self.isChecked()):
                color = palette.color(QPalette.ColorRole.HighlightedText)
            painter.setPen(color)
            caption = self.text()
            text_width, icon_width, arrow_width, x = self.content_metrics(option)
            if icon_width:
                y = (self.height() - self.iconSize().height()) / 2
                mode = QIcon.Mode.Normal if self.isEnabled() else QIcon.Mode.Disabled
                self.icon().paint(painter, QRectF(x, y, self.iconSize().width(),
                                                  self.iconSize().height()).toRect(), mode=mode)
                x += icon_width
            painter.drawText(QRectF(x, 0, text_width + 2, self.height()), Qt.AlignmentFlag.AlignVCenter, caption)
            if arrow_width:
                glyph(painter, "chevron_down", QPointF(x + text_width + ICON_GAP + 7, self.height()/2),
                      14, color)


class PopupMenu(QMenu):
    def __init__(self, parent=None, minimum=155):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground)
        self.setWindowFlag(Qt.WindowType.FramelessWindowHint, True)
        self.setWindowFlag(Qt.WindowType.NoDropShadowWindowHint, True)
        self.setMinimumWidth(minimum)
        self.build_actions = None

    def open_below(self, control):
        if self.build_actions:
            self.build_actions()
        self.ensurePolished()
        self.setMinimumWidth(max(self.minimumWidth(), control.width()))
        below = control.mapToGlobal(QPoint(0, control.height() + 4))
        above = control.mapToGlobal(QPoint()).y() - 4 - self.sizeHint().height()
        center = control.mapToGlobal(control.rect().center())
        screen = QGuiApplication.screenAt(center) or control.screen()
        area = screen.availableGeometry()
        size = self.sizeHint()
        x = min(max(below.x(), area.left()), max(area.left(), area.right() + 1 - size.width()))
        y = below.y()
        if y + size.height() > area.bottom() + 1:
            y = max(area.top(), above)
        self.popup(QPoint(x, y))

    def menu_colors(self):
        parent = self.parentWidget()
        while parent:
            if hasattr(parent, "colors"):
                return parent.colors
            parent = parent.parentWidget()
        return DARK if self.palette().color(QPalette.ColorRole.Window).lightness() < 128 else LIGHT

    def paintEvent(self, event):
        theme = self.menu_colors()
        with QPainter(self) as painter:
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
            painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor(theme["hairline"]), 1))
            painter.setBrush(QColor(theme["surface"]))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(.5, .5, -.5, -.5), 8, 8)
            has_checks = any(action.isCheckable() for action in self.actions())
            for action in self.actions():
                if not action.isVisible():
                    continue
                rect = QRectF(self.actionGeometry(action))
                if action.isSeparator():
                    painter.setPen(QColor(theme["hairline"]))
                    painter.drawLine(rect.topLeft() + QPointF(4, rect.height() / 2),
                                     rect.topRight() + QPointF(-4, rect.height() / 2))
                    continue
                active = action == self.activeAction()
                if action.isEnabled() and (active or action.isChecked()):
                    painter.setPen(Qt.PenStyle.NoPen)
                    painter.setBrush(QColor(theme["hover"] if active else theme["field"]))
                    painter.drawRoundedRect(rect.adjusted(1, 0, -1, 0), 5, 5)
                ink = QColor(theme["ink"] if action.isEnabled() else theme["inactive"])
                if action.isChecked():
                    glyph(painter, "check", QPointF(rect.left() + 12, rect.center().y()), 14, ink)
                painter.setPen(ink)
                caption, _, shortcut = action.text().partition("\t")
                text = rect.adjusted(25 if has_checks else 10, 0, -10, 0)
                painter.drawText(text, Qt.AlignmentFlag.AlignVCenter, caption)
                if shortcut:
                    painter.setPen(QColor(theme["muted"]))
                    painter.drawText(text, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, shortcut)


class QuietSlider(QSlider):
    def wheelEvent(self, event):
        event.ignore()


class Dialog(QDialog):
    def __init__(self, parent, title, description="", glyph_name=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(365)
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(20, 18, 20, 17)
        self.body.setSpacing(12)
        heading = QHBoxLayout()
        heading.setSpacing(8)
        if glyph_name:
            picture = QLabel()
            tokens = getattr(parent.window(), "colors", {})
            color = tokens.get("ink", self.palette().color(QPalette.ColorRole.WindowText).name())
            picture.setPixmap(icon(glyph_name, color).pixmap(20))
            heading.addWidget(picture)
        title_label = QLabel(title)
        title_label.setFont(ui_font("title"))
        title_label.setProperty("dialogTitle", True)
        heading.addWidget(title_label, 1)
        self.body.addLayout(heading)
        if description:
            text = QLabel(description)
            text.setProperty("muted", True)
            text.setWordWrap(True)
            self.body.addWidget(text)

    def footer(self, actions):
        row = QHBoxLayout()
        row.setSpacing(7)
        row.addStretch()
        buttons = []
        for text, callback, primary in actions:
            item = CommandButton(text)
            item.setProperty("primary", primary)
            item.clicked.connect(callback)
            if primary:
                item.setDefault(True)
            row.addWidget(item)
            buttons.append(item)
        self.body.addLayout(row)
        return buttons


class ColorDialog(Dialog):
    def __init__(self, parent, title, value):
        super().__init__(parent, title)
        self.color = QColor(value)
        if not self.color.isValid() or self.color.alpha() == 0:
            self.color = QColor("#ffffff")
        preview = QHBoxLayout()
        self.chip = QFrame()
        self.chip.setFixedSize(32, 32)
        self.hex = QLineEdit(self.color.name().upper())
        self.hex.setAccessibleName("十六进制 RGB")
        self.hex.setMaxLength(7)
        self.hex.textEdited.connect(self.update_hex)
        preview.addWidget(self.chip)
        preview.addWidget(self.hex, 1)
        self.body.addLayout(preview)
        self.sliders = []
        for key, maximum in (("色相", 359), ("饱和度", 100), ("明度", 100)):
            line = QHBoxLayout()
            name = QLabel(key)
            name.setMinimumWidth(55)
            slider = QuietSlider(Qt.Orientation.Horizontal)
            slider.setRange(0, maximum)
            slider.setAccessibleName(key)
            slider.valueChanged.connect(self.update_sliders)
            self.sliders.append(slider)
            line.addWidget(name)
            line.addWidget(slider, 1)
            self.body.addLayout(line)
        _, self.apply = self.footer((("取消", self.reject, False), ("应用颜色", self.accept, True)))
        self.show_color(True)

    def update_hex(self, value):
        valid = bool(re.fullmatch("#?[a-fA-F0-9]{6}", value))
        self.apply.setEnabled(valid)
        if valid:
            self.color = QColor("#" + value.lstrip("#"))
            self.show_color(True)

    def update_sliders(self):
        hue, saturation, value = (item.value() for item in self.sliders)
        self.color = QColor.fromHsv(hue, round(saturation * 2.55), round(value * 2.55))
        self.hex.setText(self.color.name().upper())
        self.apply.setEnabled(True)
        self.show_color(False)

    def show_color(self, sliders):
        self.chip.setStyleSheet(f"background:{self.color.name()};border:1px solid #9298a1;border-radius:7px;")
        if sliders:
            hue, saturation, value, _ = self.color.getHsv()
            for slider, number in zip(self.sliders, (max(0, hue), round(saturation/2.55), round(value/2.55))):
                with QSignalBlocker(slider):
                    slider.setValue(number)


def choose_color(parent, title, value):
    dialog = ColorDialog(parent, title, value)
    return dialog.color.name() if dialog.exec() == QDialog.DialogCode.Accepted else None
