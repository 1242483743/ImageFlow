"""Compact inspector and input controls for ImageFlow."""
from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFontDatabase, QPainter, QPalette, QPen
from PySide6.QtWidgets import (
    QButtonGroup, QCheckBox, QComboBox, QFileDialog,
    QFormLayout, QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QProgressBar, QScrollArea,
    QSizePolicy, QSpinBox, QToolButton, QVBoxLayout, QWidget,
)

from .jobs import ExportOptions
from .model import DEFAULT_RATIO, PRESETS, SIZE_LIMIT
from .render import shaft_pen
from .typography import ui_font
from .ui import CONTROL_HEIGHT, CommandButton, Dialog, PopupMenu, QuietSlider, choose_color, glyph

MARK_COLORS = {"黑色": "#171717", "白色": "#ffffff", "灰色": "#818894", "红色": "#d74747",
               "橙色": "#e67b35", "黄色": "#e9bd35", "绿色": "#208052", "青色": "#149ca0",
               "蓝色": "#306ed9", "紫色": "#875dd9", "粉色": "#d95899", "棕色": "#825739"}
BACKGROUNDS = {"透明": "transparent", "白色": "#ffffff", "黑色": "#000000"}


class ExplicitValue:
    def wheelEvent(self, event):
        event.ignore()


class Combo(ExplicitValue, QComboBox):
    def __init__(self):
        super().__init__()
        self.choice_menu = PopupMenu(self, minimum=0)
        self.choice_menu.aboutToHide.connect(super().hidePopup)

    def showPopup(self):
        if not self.count() or not self.isEnabled() or self.choice_menu.isVisible():
            return
        self.choice_menu.clear()
        self.choice_menu.setMinimumWidth(self.width())
        for row in range(self.count()):
            action = self.choice_menu.addAction(self.itemText(row), lambda _=False, index=row: self.choose(index))
            action.setEnabled(bool(self.model().flags(self.model().index(row, self.modelColumn(), self.rootModelIndex()))
                                   & Qt.ItemFlag.ItemIsEnabled))
            action.setCheckable(True)
            action.setChecked(row == self.currentIndex())
        self.choice_menu.open_below(self)
        if self.currentIndex() >= 0:
            self.choice_menu.setActiveAction(self.choice_menu.actions()[self.currentIndex()])

    def hidePopup(self):
        self.choice_menu.hide()
        super().hidePopup()

    def choose(self, index):
        self.setCurrentIndex(index)
        self.activated.emit(index)
        self.textActivated.emit(self.itemText(index))

    def paintEvent(self, event):
        super().paintEvent(event)
        with QPainter(self) as painter:
            glyph(painter, "chevron_down", QPointF(self.width() - 14, self.height() / 2), 14,
                  self.palette().color(QPalette.ColorRole.WindowText))


class Spinner(ExplicitValue, QSpinBox):
    def paintEvent(self, event):
        super().paintEvent(event)
        color = self.palette().color(QPalette.ColorRole.WindowText)
        with QPainter(self) as painter:
            glyph(painter, "chevron_down", QPointF(self.width() - 12, self.height() / 4), 11, color, True)
            glyph(painter, "chevron_down", QPointF(self.width() - 12, self.height() * 3 / 4), 11, color)


ZoomSlider = QuietSlider


class Swatch(QToolButton):
    def __init__(self, title, value, size=31):
        super().__init__()
        self.value = value
        self.setToolTip(title)
        self.setAccessibleName(title)
        self.setCheckable(True)
        self.setFixedSize(size, size)
        self.setProperty("swatch", True)

    def paintEvent(self, event):
        super().paintEvent(event)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            ink = self.palette().color(QPalette.ColorRole.WindowText)
            diameter = min(24, self.width() - 2)
            outer = QRectF((self.width() - diameter) / 2, (self.height() - diameter) / 2, diameter, diameter)
            if self.isChecked():
                painter.setPen(QPen(ink, 1.25))
                painter.setBrush(Qt.BrushStyle.NoBrush)
                painter.drawEllipse(outer)
            inner = outer.adjusted(4, 4, -4, -4)
            outline = QColor(ink)
            outline.setAlpha(75)
            if self.value == "transparent":
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(QColor("#ededed"))
                painter.drawEllipse(inner)
                painter.setPen(QPen(QColor("#8e9399"), 1.2))
                painter.drawLine(inner.bottomLeft() + QPointF(3, -3), inner.topRight() + QPointF(-3, 3))
                painter.setPen(QPen(outline, 1))
                painter.setBrush(Qt.BrushStyle.NoBrush)
            else:
                painter.setPen(QPen(outline, 1))
                painter.setBrush(QColor(self.value))
            painter.drawEllipse(inner)


class LineSample(QToolButton):
    def __init__(self, title, value):
        super().__init__()
        self.value = value
        self.setAccessibleName(title)
        self.setToolTip(title)
        self.setCheckable(True)
        self.setFixedHeight(31)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setProperty("lineSample", True)

    def paintEvent(self, event):
        super().paintEvent(event)
        x1, x2 = self.width() * .20, self.width() * .80
        y = self.height() / 2
        color = self.palette().color(QPalette.ColorRole.WindowText)
        width = {2: 1.2, 5: 2.2, 9: 3.6}[self.value]
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(shaft_pen(color, width, "solid", width))
            painter.drawLine(QPointF(x1, y), QPointF(x2, y))


def combo(choices, selected=None):
    widget = Combo()
    widget.setFixedHeight(CONTROL_HEIGHT)
    for title, value in choices.items():
        widget.addItem(title, value)
    if selected is not None:
        select(widget, selected)
    return widget


def select(widget, value):
    index = next((index for index in range(widget.count()) if widget.itemData(index) == value), -1)
    if index >= 0:
        widget.setCurrentIndex(index)


def spin(minimum, maximum, value=None, suffix=""):
    widget = Spinner()
    widget.setRange(minimum, maximum)
    widget.setKeyboardTracking(False)
    widget.setSuffix(suffix)
    widget.setMinimumWidth(64)
    widget.setFixedHeight(CONTROL_HEIGHT)
    if value is not None:
        widget.setValue(value)
    return widget


def row(*widgets):
    box = QWidget()
    layout = QHBoxLayout(box)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.setSpacing(7)
    for widget in widgets:
        layout.addWidget(widget)
    return box


def button(title, action, **properties):
    widget = CommandButton(title)
    widget.clicked.connect(action)
    for key, value in properties.items():
        widget.setProperty(key, value)
    return widget


def label(text, muted=False):
    widget = QLabel(text)
    widget.setProperty("muted", muted)
    return widget


class Inspector(QScrollArea):
    def __init__(self, window):
        super().__init__()
        self.window = window
        self.populate = False
        self.setObjectName("inspector")
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setFixedWidth(290)
        body = QWidget()
        body.setObjectName("inspectorBody")
        self.setWidget(body)
        self.sections = QVBoxLayout(body)
        self.sections.setContentsMargins(0, 0, 0, 0)
        self.sections.setSpacing(0)
        self.setup_ratio()
        self.setup_photo()
        self.setup_annotations()
        self.sections.addStretch()
        self.setup_background()
        body.installEventFilter(self)
        self.keep_section_spacing()

    def eventFilter(self, widget, event):
        if widget is self.widget() and event.type() in (QEvent.Type.LayoutRequest, QEvent.Type.StyleChange,
                                                       QEvent.Type.FontChange):
            self.keep_section_spacing()
        return super().eventFilter(widget, event)

    def keep_section_spacing(self):
        body = self.widget()
        preferred = self.sections.sizeHint().height()
        if body.minimumHeight() != preferred:
            body.setMinimumHeight(preferred)

    def section(self, title, detail=None):
        frame = QFrame()
        frame.setProperty("panelSection", True)
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(15, 8, 15, 8)
        layout.setSpacing(4)
        heading = QHBoxLayout()
        name = label(title)
        name.setFont(ui_font("section"))
        name.setProperty("section", True)
        heading.addWidget(name)
        heading.addStretch()
        if detail:
            heading.addWidget(detail)
        layout.addLayout(heading)
        self.sections.addWidget(frame)
        return layout

    def setup_ratio(self):
        sizes = {"SHEIN  1340 × 1785": DEFAULT_RATIO, "自定义": "custom"}
        sizes.update({name: name for name in PRESETS if name != DEFAULT_RATIO})
        self.ratio = combo(sizes, DEFAULT_RATIO)
        self.ratio.setAccessibleName("全部画板的比例")
        self.ratio.setToolTip("同步修改全部画板的比例")
        self.ratio.setMinimumWidth(170)
        self.ratio.activated.connect(self.choose_ratio)
        section = self.section("比例", self.ratio)
        self.width = spin(1, SIZE_LIMIT, suffix=" px")
        self.height = spin(1, SIZE_LIMIT, suffix=" px")
        for field, name in ((self.width, "宽度"), (self.height, "高度")):
            field.setAccessibleName(name)
            field.setToolTip(name)
            field.valueChanged.connect(self.apply_size)
            field.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            field.setProperty("compactField", True)
            field.setFixedHeight(30)
        self.custom_size = row(self.width, label("×", muted=True), self.height)
        section.addWidget(self.custom_size)

    def choose_ratio(self, index):
        value = self.ratio.itemData(index)
        self.window.set_ratio(value, focus=value == "custom")

    def setup_background(self):
        self.scope = label("", muted=True)
        swatches = QHBoxLayout()
        swatches.setSpacing(3)
        if self.window.cutout_enabled:
            section = self.setup_cutout(swatches)
        else:
            section = self.section("画布背景", self.scope)
            swatches.addStretch()
        self.background_group = QButtonGroup(self)
        self.backgrounds = {}
        for name, value in BACKGROUNDS.items():
            swatch = Swatch(name + "背景", value, size=22)
            swatch.setProperty("smallSwatch", True)
            self.background_group.addButton(swatch)
            swatch.clicked.connect(lambda _=False, color=value: self.window.set_background(color))
            self.backgrounds[value] = swatch
            swatches.addWidget(swatch)
        self.custom = self.window.toolbar_button("plus", "", "自定义纯色背景", self.choose_background)
        self.custom.setFixedSize(24, 25)
        swatches.addWidget(self.custom)
        section.addLayout(swatches)

    def setup_cutout(self, swatches):
        self.compare = self.window.toolbar_button("eye", "", "对比抠图前后的效果",
                                                  self.window.toggle_original, toggle=True)
        self.restore = self.window.toolbar_button("restore", "", "移除所选图片的抠图结果",
                                                  self.window.restore_cutout)
        for item in (self.compare, self.restore):
            item.setFixedSize(27, 29)
        section = self.section("抠图及背景", row(self.scope, self.compare, self.restore))
        self.cut_mode = combo(self.window.cutout_modes, self.window.cutout_mode)
        self.cut_mode.setAccessibleName("抠图模式")
        self.cut_mode.activated.connect(lambda: self.window.set_cutout_mode(self.cut_mode.currentData()))
        self.cut_mode.setMinimumWidth(120)
        self.cut_mode.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        actions = QHBoxLayout()
        actions.setSpacing(6)
        self.cut = self.window.toolbar_button("cutout", "抠图", "去除所选图片的背景",
                                              self.window.start_cutout, compact=True)
        actions.addWidget(self.cut_mode, 1)
        actions.addWidget(self.cut)
        section.addLayout(actions)
        self.cut_progress_label = label("", muted=True)
        self.cut_progress = QProgressBar()
        self.cut_progress.setProperty("compactProgress", True)
        self.cut_progress.setAccessibleName("抠图进度")
        self.cut_progress.setTextVisible(False)
        self.cut_progress.setFixedHeight(7)
        self.cut_progress_row = row(self.cut_progress_label, self.cut_progress)
        section.addWidget(self.cut_progress_row)
        self.cut_progress_row.hide()
        self.repairs = {}
        for key, glyph, text in (("erase_mask", "eraser", "擦除"), ("restore_mask", "brush", "恢复")):
            tool = self.window.toolbar_button(glyph, text, text + "局部遮罩",
                                              lambda _=False, mode=key: self.window.set_tool(mode),
                                              toggle=True, compact=True)
            self.window.tools[key] = tool
            self.window.tool_group.addButton(tool)
            self.repairs[key] = tool
            swatches.addWidget(tool)
        swatches.addStretch()
        swatches.addWidget(label("背景", muted=True))
        return section

    def show_cut_progress(self, completed=None, total=None, *, stage="", cancelled=False):
        if total is not None:
            if completed == 0:
                self.cut_progress.setRange(0, 0)
            else:
                self.cut_progress.setRange(0, total)
                self.cut_progress.setValue(completed)
            caption = f"正在{stage}" if stage else "正在抠图"
            self.cut_progress_label.setText(caption if total == 1 else f"{caption} · {completed}/{total}")
        if cancelled:
            self.cut_progress_label.setText("正在停止…")
        self.cut_progress_row.show()

    def setup_photo(self):
        restore = self.window.toolbar_button("restore", "恢复构图", "恢复选中图片的原始构图",
                                             self.window.reset_pose, compact=True)
        self.photo_zoom = label("", muted=True)
        self.photo_zoom.setToolTip("图片相对于适配尺寸的缩放比例")
        section = self.section("图片调整", row(self.photo_zoom, restore))
        grid = QGridLayout()
        grid.setSpacing(4)
        options = (("rotate_left", "左转", "向左旋转 90°", lambda: self.window.rotate(-90)),
                   ("rotate_right", "右转", "向右旋转 90°", lambda: self.window.rotate(90)),
                   ("flip_x", "横向翻转", "沿画板水平方向翻转", lambda: self.window.flip("flip_x")),
                   ("flip_y", "纵向翻转", "沿画板垂直方向翻转", lambda: self.window.flip("flip_y")),
                   ("center_x", "水平居中", "水平居中选中的图片", lambda: self.window.center("x")),
                   ("center_y", "垂直居中", "垂直居中选中的图片", lambda: self.window.center("y")))
        self.photo_actions = []
        for index, (glyph_name, text, tooltip, action) in enumerate(options):
            item = self.window.toolbar_button(glyph_name, text, tooltip, action, compact=True)
            self.photo_actions.append(item)
            grid.addWidget(item, index // 2, index % 2)
        section.addLayout(grid)
        self.photo_actions.append(restore)

    def setup_annotations(self):
        self.add = self.window.toolbar_button("ruler", "添加", "添加尺寸标注或普通文字", compact=True)
        add_menu = PopupMenu(self.add)
        add_menu.addAction("尺寸标注\tD", lambda: self.window.set_tool("measure"))
        add_menu.addAction("文字标注\tT", lambda: self.window.set_tool("text"))
        self.add.setMenu(add_menu)
        self.edit = self.window.toolbar_button("edit", "", "编辑选中标注的文字",
                                               self.window.edit_annotation)
        self.delete = self.window.toolbar_button("trash", "", "删除选中标注  Delete",
                                                 self.window.delete_annotation)
        for item in (self.edit, self.delete):
            item.setFixedSize(27, 29)
        section = self.section("标注", row(self.add, self.edit, self.delete))
        self.custom_colors = {}
        self.line_controls, self.text_controls = QWidget(), QWidget()
        line, text = QVBoxLayout(self.line_controls), QVBoxLayout(self.text_controls)
        for widget, layout, title in ((self.line_controls, line, "线条"), (self.text_controls, text, "文字")):
            section.addWidget(widget)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(4)
            heading = label(title)
            heading.setFont(ui_font("subheading"))
            heading.setProperty("subheading", True)
            layout.addWidget(heading)
        self.line_group, self.line_colors = self.mark_palette(line, "线条")
        self.mark_group, self.mark_colors = self.mark_palette(text, "文字")
        self.thickness_row = QHBoxLayout()
        self.thickness_row.setSpacing(5)
        self.thickness_row.addWidget(label("粗细", muted=True))
        self.line_thickness = {}
        for title, width in (("细", 2), ("中", 5), ("粗", 9)):
            item = LineSample(title, width)
            item.clicked.connect(lambda _=False, value=width: self.change_line("line", value))
            self.thickness_row.addWidget(item, 1)
            self.line_thickness[width] = item
        line.addLayout(self.thickness_row)
        self.line_width = spin(1, 100, suffix=" px")
        self.line_width.setAccessibleName("线条粗细")
        self.line_width.setProperty("compactField", True)
        self.line_width.setFixedHeight(30)
        self.line_width.valueChanged.connect(lambda value: self.change_line("line", value))
        self.thickness_row.addWidget(self.line_width)
        self.line_pattern = combo({"实线": "solid", "虚线": "dash", "点划线": "dashdot"})
        self.line_ending = combo({"无标记": "plain", "单向箭头": "end", "双向箭头": "both", "两端短线": "ticks"})
        styles = QGridLayout()
        styles.setHorizontalSpacing(8)
        styles.setVerticalSpacing(3)
        for column, (title, field, name) in enumerate((("线型", self.line_pattern, "pattern"),
                                                       ("端点样式", self.line_ending, "ending"))):
            field.setAccessibleName(title)
            field.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            field.activated.connect(lambda index, key=name, widget=field: self.change_line(key, widget.itemData(index)))
            styles.addWidget(label(title, muted=True), 0, column)
            styles.addWidget(field, 1, column)
            styles.setColumnStretch(column, 1)
        line.addLayout(styles)
        self.align_label = self.window.toolbar_button("center_x", "平行居中", "恢复文字平行居中",
                                                       self.window.reset_label_alignment, compact=True)
        installed = set(QFontDatabase.families())
        families = {title: family for title, family in (
            ("微软雅黑界面", "Microsoft YaHei UI"), ("Segoe UI", "Segoe UI"), ("微软雅黑", "Microsoft YaHei"),
            ("等线", "DengXian"), ("宋体", "SimSun"), ("Arial", "Arial"), ("Consolas", "Consolas"),
            ("Times New Roman", "Times New Roman")) if family in installed}
        self.mark_font = combo(families)
        self.mark_font.setAccessibleName("画板标注字体")
        self.mark_font.setToolTip("设置画板文字字体，适用于预览和导出")
        self.mark_font.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.mark_font.setMinimumContentsLength(7)
        self.mark_font.activated.connect(lambda index: self.window.change_mark_style(font=self.mark_font.itemData(index)))
        font_row = QHBoxLayout()
        font_row.setSpacing(7)
        font_row.addWidget(label("字体", muted=True))
        font_row.addWidget(self.mark_font, 1)
        font_row.addWidget(self.align_label)
        text.addLayout(font_row)

    def change_line(self, key, value):
        if not self.populate:
            self.window.change_mark_style(**{key: value})
            self.window.guide("line_style", self.line_controls)

    def mark_palette(self, parent_layout, target):
        palette = QGridLayout()
        palette.setHorizontalSpacing(2)
        palette.setVerticalSpacing(3)
        group = QButtonGroup(self)
        colors = {}
        for index, (name, value) in enumerate(MARK_COLORS.items()):
            item = Swatch(name + target, value, size=24)
            item.setProperty("paletteSwatch", True)
            group.addButton(item)
            item.clicked.connect(lambda _=False, color=value, part=target: self.set_annotation_color(part, color))
            colors[value] = item
            palette.addWidget(item, index // 7, index % 7)
        custom = self.window.toolbar_button("plus", "", f"自定义{target}颜色",
                                            lambda: self.choose_annotation_color(target), toggle=True)
        custom.setFixedSize(24, 24)
        palette.addWidget(custom, 1, 5)
        self.custom_colors[target] = custom
        parent_layout.addLayout(palette)
        return group, colors

    def set_annotation_color(self, target, color):
        self.window.set_mark_color(color, line=(target == "线条"))

    def choose_annotation_color(self, target):
        mark = self.window.current_mark()
        style = mark.style if mark else self.window.styles["measure"]
        value = style.line_color if target == "线条" else style.color
        picked = choose_color(self, f"自定义{target}颜色", value)
        if picked:
            self.set_annotation_color(target, picked)
        self.refresh()

    def choose_background(self):
        value = self.window.active_background()
        picked = choose_color(self, "画布背景色", value)
        if picked:
            self.window.set_background(picked)

    def apply_size(self):
        if not self.populate:
            self.window.set_dimensions(self.width.value(), self.height.value(), "custom")

    @staticmethod
    def choose_swatch(group, widgets, value):
        group.setExclusive(False)
        for color, button_ in widgets.items():
            button_.setChecked(value == color)
        group.setExclusive(True)

    def refresh_cutout(self, total):
        window = self.window
        masked = window.has_cutout()
        busy = window.cutout_busy
        self.cut.setText("停止抠图" if busy else ("重新抠图" if masked else "自动抠图"))
        self.cut.setToolTip("停止当前抠图，保留已完成的结果" if busy else "去除选中图片的背景，未选择时处理全部")
        self.cut.setEnabled(busy or (bool(total) and window.cancel_export is None))
        self.cut_progress_row.setVisible(busy)
        select(self.cut_mode, window.cutout_mode)
        self.cut_mode.setEnabled(not busy)
        self.compare.setEnabled(any(board.mask for board in window.project.boards))
        self.compare.setChecked(window.canvas.original)
        self.restore.setEnabled(masked and not busy)
        board = window.current_board()
        editable = bool(board and board.mask and not busy and not window.canvas.original)
        for tool in self.repairs.values():
            tool.setEnabled(editable)

    def refresh(self):
        window = self.window
        layout = window.project.layout
        mark = window.current_mark()
        active = window.current_board() is not None
        total = len(window.project.boards)
        self.populate = True
        try:
            self.width.setValue(layout.width)
            self.height.setValue(layout.height)
            select(self.ratio, window.project.ratio)
            self.scope.setText(f"已选 {len(window.selection)} 张" if window.selection else "全部图片")
            if window.cutout_enabled:
                self.refresh_cutout(total)
            self.custom_size.setVisible(window.project.ratio == "custom")
            self.choose_swatch(self.background_group, self.backgrounds, window.active_background())
            for item in self.photo_actions:
                item.setEnabled(active and not window.canvas.original)
            self.photo_zoom.setText(f"{round(window.current_board().pose.zoom * 100)}%" if active else "")
            self.add.setEnabled(bool(total))
            self.edit.setEnabled(mark is not None and not window.canvas.original)
            self.delete.setEnabled(mark is not None and not window.canvas.original)
            color = mark.style.color if mark else window.styles["measure"].color
            self.choose_swatch(self.mark_group, self.mark_colors, color)
            measures = bool(mark and mark.kind == "measure")
            self.line_controls.setVisible(measures)
            self.text_controls.setVisible(mark is not None)
            self.align_label.setVisible(measures)
            self.custom_colors["文字"].setChecked(color not in self.mark_colors)
            if mark:
                family = mark.style.font
                if self.mark_font.findData(family) < 0:
                    self.mark_font.addItem(family, family)
                select(self.mark_font, family)
            if measures:
                style = mark.style
                self.choose_swatch(self.line_group, self.line_colors, style.line_color)
                self.custom_colors["线条"].setChecked(style.line_color not in self.line_colors)
                self.line_width.setValue(style.line)
                for width, item in self.line_thickness.items():
                    item.setChecked(width == style.line)
                select(self.line_pattern, style.pattern)
                select(self.line_ending, style.ending)
        finally:
            self.populate = False


class ExportDialog(Dialog):
    def __init__(self, parent, options, selected, has_current, total, *, remembered="", browse_root=None):
        super().__init__(parent, "批量导出", glyph_name="export")
        self.setMinimumWidth(450)
        self.remembered = Path(remembered) if remembered else None
        self.browse_root = browse_root or Path.home()
        form = QFormLayout()
        form.setVerticalSpacing(8)
        form.setLabelAlignment(Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft)
        self.body.addLayout(form)
        self.scope = combo({f"全部图片（{total}）": "all"})
        if selected:
            self.scope.addItem(f"选中图片（{selected}）", "selected")
        if has_current:
            self.scope.addItem("当前图片", "current")
        select(self.scope, "selected" if selected > 1 else "all")
        self.format = combo({"JPG": "JPG", "PNG": "PNG", "WebP": "WebP"}, options.format)
        self.quality = spin(1, 100, options.quality, " %")
        self.format.currentIndexChanged.connect(self.update_format)
        self.limit = QCheckBox("单张不超过 3 MB")
        self.limit.setChecked(options.limit)
        self.naming = combo({"保留原文件名": "original", "自动编号": "number"}, options.naming)
        self.prefix = QLineEdit(options.prefix, maxLength=50, placeholderText="前缀")
        self.suffix = QLineEdit(options.suffix, maxLength=50, placeholderText="后缀")
        self.folder = QLineEdit(options.folder, placeholderText="选择或输入输出文件夹")
        self.folder.setMinimumWidth(230)
        self.collision = combo({"自动加编号": "rename", "跳过": "skip", "替换已有导出文件": "replace"},
                               options.collision)
        form.addRow("范围", self.scope)
        form.addRow("格式 / 质量", row(self.format, self.quality))
        self.format_note = label("", muted=True)
        form.addRow(self.format_note)
        form.addRow("文件大小", self.limit)
        form.addRow("输出尺寸", label("各画板当前像素尺寸", muted=True))
        form.addRow("命名方式", self.naming)
        form.addRow("前后缀", row(self.prefix, self.suffix))
        form.addRow("重名时", self.collision)
        form.addRow("输出文件夹", row(self.folder, button("浏览…", self.choose_folder)))
        self.folder_note = label("", muted=True)
        self.folder_note.setWordWrap(True)
        form.addRow(self.folder_note)
        _, self.apply_button = self.footer((("取消", self.reject, False), ("开始导出", self.accept, True)))
        self.folder.textChanged.connect(self.update_folder)
        self.update_folder()
        self.update_format()

    def update_folder(self):
        text = self.folder.text().strip()
        problem = self.folder_problem(Path(text)) if text else ""
        self.folder_note.setText(problem)
        self.folder_note.setVisible(bool(problem))
        self.apply_button.setEnabled(bool(text and not problem))

    def folder_problem(self, folder):
        try:
            if folder.is_dir():
                return ""
            if folder == self.remembered:
                return "上次使用的输出文件夹已失效，请重新选择。"
            if folder.is_absolute() and not folder.exists():
                parent = next((path for path in folder.parents if path.exists()), None)
                if parent is not None and parent.is_dir():
                    return ""
        except (OSError, ValueError):
            pass
        return "输出路径不可用，请重新选择文件夹。"

    def accept(self):
        self.update_folder()
        if self.apply_button.isEnabled():
            super().accept()

    def update_format(self):
        value = self.format.currentData()
        self.quality.setEnabled(value != "PNG")
        self.format_note.setText("JPG 将透明区域合成为白色。" if value == "JPG" else "保留画板的透明区域。")

    def choose_folder(self):
        current = Path(self.folder.text())
        start = current if self.folder.text().strip() and current.is_dir() else self.browse_root
        folder = QFileDialog.getExistingDirectory(self, "选择输出文件夹", str(start))
        if folder:
            self.folder.setText(folder)

    def options(self):
        return ExportOptions(self.folder.text().strip(), self.format.currentData(), self.quality.value(),
                             self.limit.isChecked(), self.naming.currentData(), self.prefix.text(),
                             self.suffix.text(), self.collision.currentData())
