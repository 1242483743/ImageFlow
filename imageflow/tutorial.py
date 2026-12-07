"""Contextual, non-modal tours with persisted per-topic progress."""
from __future__ import annotations

from collections import deque

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen
from PySide6.QtWidgets import (
    QCheckBox, QFrame, QHBoxLayout, QLabel, QListWidget, QVBoxLayout,
)

from .theme import icon
from .ui import CommandButton, Dialog, glyph


# Each topic has an action and a follow-up tip. Keys match real application entry points.
LESSONS = {
    "import": ("导入图片", "点击顶部导入，或把图片和文件夹拖到工作区。", "导入后每张图片都有自己的画板。可以继续向当前项目添加图片。"),
    "paste": ("剪贴板粘贴", "复制图片后，在工作区按 Ctrl+V。", "粘贴的图片会保存为本地素材，项目再次打开时会从这个素材读取。"),
    "ratio": ("修改画板比例", "打开右侧比例下拉框。选择自定义即可输入宽高。", "比例变化会更新所有画板，已调整的图片构图仍然保留。"),
    "photo_drag": ("拖动构图", "用左侧选择工具，直接按住画板里的图片拖动。", "靠近中心时会出现参考线。松开鼠标后可用 Ctrl+Z 撤销。"),
    "photo_scale": ("缩放图片与工作区", "选中一张图片，指针移到图片上后滚动滚轮。也可拖动白色角点。", "底部滑块调整工作区预览，图片调整旁显示当前图片缩放。"),
    "photo_rotate": ("旋转图片", "选择一张或多张图片，然后点击左转或右转。", "每次旋转 90°，画板的输出尺寸保持当前比例。"),
    "photo_flip": ("翻转图片", "横向翻转左右镜像，纵向翻转上下镜像。", "多选后点击翻转会处理选中的图片。"),
    "photo_center": ("居中图片", "使用水平居中或垂直居中对齐选中的图片。", "需要一并清除偏移、旋转和缩放时，点击恢复原始构图。"),
    "multi": ("选择多张图片", "按住 Ctrl 点击画板可逐张多选，Shift 可选取连续范围。", "从画板外的空白处拖出选区，或按 Ctrl+A 选择当前可见画板。"),
    "batch": ("批量操作", "多选后可同时旋转、翻转、居中、替换背景或抠图。", "批量导出时可以选择所有、选中或当前画板。"),
    "cut_smart": ("智能抠图", "选择智能抠图并运行。它先尝试保留商品，必要时保留完整人物。", "判断不可靠时会保留原图并标记待调整。眼睛图标可对比前后。"),
    "cut_product": ("仅保留商品", "适用于需要去掉人或手的图片。选择该模式后运行抠图。", "人物遮挡处无法确认商品轮廓时，会保留原图并标记待调整。"),
    "cut_people": ("保留人物", "保留原图可见的人体、头发、手部和衣物，以及佩戴或拿着的商品。", "可以对比原图检查边缘，必要时使用恢复工具。"),
    "background": ("画布背景", "在右侧选择透明、白、黑或自定义画布颜色。", "PNG 或 WebP 可导出透明区域。JPG 会把透明区域合成到白底。"),
    "erase_mask": ("擦除蒙版", "选取擦除后，在画板上刷掉残留的背景。", "可以用底部缩放滑块放大细节，也可以用 Ctrl+Z 撤销刚才这一笔。"),
    "restore_mask": ("恢复蒙版", "选取恢复后，在画板上涂回误擦的商品或人物细节。", "旁边的回转图标可以撤销整张图的抠图。"),
    "measure": ("尺寸标注", "按 D，再从画板上的一个点拖到另一个点。", "选中标注后，圆点控制线端，方形角点控制文字大小。"),
    "units": ("双单位换算", "填写原始尺寸，再独立选择源单位、目标单位和小数位。", "自动生成的文案可以编辑。模板菜单可保存和复用文案。"),
    "line_style": ("标注线设置", "选中尺寸标注，右侧会显示线条和文字。在线条区域设置颜色、粗细、线型和端点。", "拖线段可移动整条标注，拖两端圆点可改范围。文字会随线移动。"),
    "text_scale": ("缩放标注文字", "向外拖文字框角点放大文字，向内拖则缩小。", "这一操作不会移动任何一个线段端点，也不会改变图片构图。"),
    "text_rotate": ("旋转标注文字", "拖文字框上方的旋转点。按住 Shift 可按 15° 对齐。", "尺寸标注默认沿线阅读。手动旋转后，可点平行居中恢复。"),
    "text": ("普通文字标注", "按 T 后点击画板，再输入文字。", "可以双击改字、拖动文字、调整色彩或从模板菜单复用文案。"),
    "project_save": ("保存项目", "按 Ctrl+S，或从顶部项目菜单中选择保存。", "项目会记录画板、构图和标注，并引用原图及本地蒙版素材。"),
    "export": ("批量导出", "点击右下角批量导出，再选择范围、格式和文件夹。", "软件会记住使用的输出文件夹。导出会按画板尺寸重绘构图、背景和标注。"),
}
CUTOUT_LESSONS = {"cut_smart", "cut_product", "cut_people", "erase_mask", "restore_mask"}
MOTIONS = {"photo_drag": "drag", "photo_scale": "scale", "measure": "drag",
           "erase_mask": "drag", "restore_mask": "drag", "text_scale": "scale", "text_rotate": "rotate"}


class GestureDemo(QFrame):
    def __init__(self, parent):
        super().__init__(parent)
        self.setFixedHeight(38)
        self.phase = 0
        self.motion = ""
        self.clock = QTimer(self, interval=45)
        self.clock.timeout.connect(self.tick)

    def tick(self):
        self.phase = (self.phase + 1) % 57
        self.update()

    def paintEvent(self, event):
        super().paintEvent(event)
        colors = self.window().colors
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor(colors["hairline"]), 1.3, Qt.PenStyle.DashLine))
            x, y = self.width() / 2, self.height() / 2
            at = min(1, self.phase / 43)
            if self.motion == "rotate":
                import math
                painter.drawArc(QRectF(x-13, y-13, 26, 26), 40*16, 260*16)
                angle = (40 + at * 240) * math.pi / 180
                point = QPointF(x + math.cos(angle)*13, y - math.sin(angle)*13)
            else:
                dy = 10 if self.motion == "scale" else 0
                painter.drawLine(QPointF(x-40, y+dy), QPointF(x+40, y-dy))
                point = QPointF(x-40+80*at, y+dy-2*dy*at)
            glyph(painter, "pointer", point, 18, QColor(colors["ink"]))


class Spotlight(QFrame):
    def __init__(self, parent, owner):
        super().__init__(parent)
        self.owner = owner
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)

    def paintEvent(self, _event):
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(QPen(QColor(self.owner.colors["hintRing"]), 2))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(2, 2, -2, -2), 8, 8)


class TutorialCenter(Dialog):
    def __init__(self, tours):
        super().__init__(tours.owner, "教程中心", glyph_name="book")
        self.setMinimumWidth(440)
        self.setModal(False)
        self.tours = tours
        self.list = QListWidget()
        self.list.setAccessibleName("功能教程")
        self.body.addWidget(self.list, 1)
        self.list.itemDoubleClicked.connect(lambda _: self.play_one())
        self.auto = QCheckBox("首次使用功能时自动显示教程")
        self.auto.setChecked(tours.automatic)
        self.auto.toggled.connect(tours.set_automatic)
        self.body.addWidget(self.auto)
        self.footer((("重置进度", self.reset, False), ("播放全部", self.play_all, False),
                     ("查看所选教程", self.play_one, True)))
        self.refresh()

    def refresh(self):
        row = max(0, self.list.currentRow())
        self.list.clear()
        for key, (title, *_steps) in self.tours.lessons.items():
            self.list.addItem(title)
            if key in self.tours.completed:
                self.list.item(self.list.count()-1).setIcon(icon("check", self.tours.owner.colors["muted"]))
        self.list.setCurrentRow(min(row, self.list.count()-1))

    def reset(self):
        self.tours.reset()
        self.refresh()

    def play_one(self):
        if self.list.currentRow() >= 0:
            self.hide()
            self.tours.replay([list(self.tours.lessons)[self.list.currentRow()]])

    def play_all(self):
        self.hide()
        self.tours.replay(self.tours.lessons)


class Tours:
    def __init__(self, owner):
        self.owner = owner
        self.lessons = LESSONS
        if not owner.cutout_enabled:
            self.lessons = {key: lesson for key, lesson in LESSONS.items() if key not in CUTOUT_LESSONS}
            self.lessons["batch"] = ("批量操作", "多选后可同时旋转、翻转、居中或设置画布背景。",
                                     LESSONS["batch"][2])
        self.settings = owner.settings
        self.automatic = self.settings.value("tutorial/automatic", True, bool)
        self.completed = set(self.settings.value("tutorial/completed", [], list))
        self.pending = deque()
        self.current = None
        self.center = None
        parent = owner.centralWidget()
        self.ring = Spotlight(parent, owner)
        self.popup = QFrame(parent)
        self.popup.setObjectName("tutorialCard")
        content = QVBoxLayout(self.popup)
        content.setContentsMargins(15, 12, 15, 12)
        content.setSpacing(8)
        self.title = QLabel()
        self.title.setProperty("dialogTitle", True)
        self.caption = QLabel()
        self.caption.setWordWrap(True)
        self.step_label = QLabel()
        self.step_label.setProperty("muted", True)
        self.demo = GestureDemo(self.popup)
        for widget in (self.title, self.caption, self.demo):
            content.addWidget(widget)
        row = QHBoxLayout()
        row.setSpacing(4)
        row.addWidget(self.step_label)
        row.addStretch()
        self.back = self.action("上一步", lambda: self.move(-1))
        self.skip = self.action("跳过", self.finish)
        self.next = self.action("下一步", lambda: self.move(1), True)
        for widget in (self.skip, self.back, self.next):
            row.addWidget(widget)
        content.addLayout(row)
        self.popup.hide()
        self.ring.hide()

    @staticmethod
    def action(title, callback, primary=False):
        item = CommandButton(title)
        item.setProperty("compact", True)
        item.setProperty("primary", primary)
        item.clicked.connect(callback)
        return item

    def set_automatic(self, enabled):
        self.automatic = enabled
        self.settings.setValue("tutorial/automatic", enabled)
        if not enabled:
            self.pending = deque(entry for entry in self.pending if entry[3])
            if self.current and not self.current[3]:
                self.hide()
                self.show_next()

    def reset(self):
        self.completed.clear()
        self.settings.setValue("tutorial/completed", [])

    def first(self, key, widget=None, point=None):
        if (not self.automatic or key in self.completed or key not in self.lessons
                or self.current and self.current[0] == key or any(entry[0] == key for entry in self.pending)):
            return
        self.pending.append((key, widget, point, False))
        QTimer.singleShot(0, self.show_next)

    def replay(self, keys):
        self.hide()
        self.pending = deque((key, None, None, True) for key in keys)
        self.show_next()

    def open_center(self):
        if self.center is None:
            self.center = TutorialCenter(self)
        self.center.refresh()
        self.center.show()
        self.center.raise_()
        self.center.activateWindow()

    def show_next(self):
        if self.current or not self.pending or not self.owner.isVisible():
            return
        key, widget, point, manual = self.pending.popleft()
        if not manual and key in self.completed:
            self.show_next()
            return
        self.current = (key, widget, point, manual)
        self.step = 0
        self.update_card()

    def target(self):
        key, widget, point, manual = self.current
        parent = self.owner.centralWidget()
        try:
            if widget is None:
                widget = self.owner.guide_target(key)
                if widget is self.owner.canvas.viewport():
                    point = self.owner.guide_point(key)
            if not widget.isVisible():
                widget = self.owner.canvas.viewport()
            if point is not None:
                origin = widget.mapTo(parent, QPoint(round(point.x()), round(point.y())))
                return QRect(origin.x()-20, origin.y()-20, 40, 40)
            origin = widget.mapTo(parent, QPoint())
            if widget is self.owner.canvas.viewport():
                return QRect(origin.x()+22, origin.y()+35, 72, 66)
            return QRect(origin, widget.size()).adjusted(-4, -4, 4, 4)
        except RuntimeError:
            return QRect(24, 70, 70, 50)

    def update_card(self):
        key = self.current[0]
        title, *steps = self.lessons[key]
        if self.current[3]:
            target = self.owner.guide_target(key)
            if target and self.owner.inspector.isAncestorOf(target):
                self.owner.inspector.ensureWidgetVisible(target, 10, 14)
        self.title.setText(title)
        self.caption.setText(steps[self.step])
        self.step_label.setText(f"{self.step + 1} / {len(steps)}")
        self.back.setEnabled(self.step > 0)
        self.next.setText("完成" if self.step == len(steps)-1 else "下一步")
        self.demo.motion = MOTIONS.get(key, "")
        self.demo.setVisible(bool(self.demo.motion))
        self.demo.clock.start() if self.demo.motion else self.demo.clock.stop()
        self.popup.setFixedWidth(min(353, self.owner.centralWidget().width()-26))
        self.popup.adjustSize()
        self.place()
        self.ring.show()
        self.ring.raise_()
        self.popup.show()
        self.popup.raise_()

    def place(self):
        if not self.current:
            return
        area = self.owner.centralWidget().rect().adjusted(9, 9, -9, -9)
        anchor = self.target().intersected(area)
        if anchor.isEmpty():
            anchor = QRect(area.x()+10, area.y()+42, 46, 36)
        self.ring.setGeometry(anchor)
        width, height = self.popup.width(), self.popup.height()
        candidates = (
            (anchor.right()+10, anchor.top()), (anchor.left()-width-10, anchor.top()),
            (anchor.left(), anchor.bottom()+10), (anchor.left(), anchor.top()-height-10),
        )
        visible = []
        for x, y in candidates:
            x = max(area.left(), min(x, area.right()-width))
            y = max(area.top(), min(y, area.bottom()-height))
            visible.append(QRect(x, y, width, height))
        box = min(visible, key=lambda rect: rect.intersected(anchor).width() * rect.intersected(anchor).height())
        self.popup.move(box.topLeft())

    def move(self, direction):
        step = self.step + direction
        if step >= len(self.lessons[self.current[0]]) - 1:
            self.finish()
        elif step >= 0:
            self.step = step
            self.update_card()

    def hide(self):
        self.current = None
        self.demo.clock.stop()
        self.ring.hide()
        self.popup.hide()

    def finish(self):
        if self.current:
            self.completed.add(self.current[0])
            self.settings.setValue("tutorial/completed", sorted(self.completed))
            self.settings.sync()
        self.hide()
        QTimer.singleShot(130, self.show_next)
