"""Virtual, scrollable grid with direct artboard editing."""
from __future__ import annotations

import math
from bisect import bisect_left, bisect_right
from copy import deepcopy
from dataclasses import dataclass, replace
from time import monotonic

from PySide6.QtCore import QPoint, QPointF, QRect, QRectF, QRegularExpression, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF, QRegularExpressionValidator, QTransform
from PySide6.QtWidgets import QAbstractScrollArea, QFrame, QGridLayout, QLineEdit, QWidget

from .controls import combo, label
from .mask_edit import BRUSH_RADIUS, REPAIR_TOOLS, MaskEdit
from .model import (AMOUNT_PATTERN, CAPTION_VALUE, DEFAULT_ENDING, Board, Mark, Measurement, STATUSES, UNITS,
                    measurement_caption)
from .render import (label_rotation, line_label_offset, mark_transform, padded_label, paint_board, paint_mark, photo_geometry,
                     placed_label_anchor, placed_label_geometry, placed_points, points)
from .theme import icon
from .typography import TYPE, ui_font
from .ui import CommandButton, PopupMenu

MOD = Qt.KeyboardModifier
KEY = Qt.Key
LEFT = Qt.MouseButton.LeftButton
MID = Qt.MouseButton.MiddleButton
GRIPS = ((-1, -1), (1, -1), (1, 1), (-1, 1))
GRIP_CURSORS = {(-1, -1): Qt.CursorShape.SizeFDiagCursor, (1, 1): Qt.CursorShape.SizeFDiagCursor,
                (1, -1): Qt.CursorShape.SizeBDiagCursor, (-1, 1): Qt.CursorShape.SizeBDiagCursor}


@dataclass
class Cell:
    board: Board
    rect: QRectF

    @property
    def hit(self):
        return self.rect.adjusted(0, -24, 0, 0)


@dataclass
class Gesture:
    kind: str
    start: QPointF
    board: Board | None = None
    mark: Mark | None = None
    initial: object = None
    moved: bool = False
    grip: tuple[int, int] | None = None
    anchor: QPointF | None = None


class InlineEdit(QLineEdit):
    def __init__(self, parent, cancel):
        super().__init__(parent)
        self.cancel = cancel

    def keyPressEvent(self, event):
        if event.key() == KEY.Key_Escape:
            self.cancel()
            event.accept()
            return
        super().keyPressEvent(event)


class Canvas(QAbstractScrollArea):
    def __init__(self, controller, parent=None):
        super().__init__(parent)
        self.controller = controller
        self.setFrameShape(QAbstractScrollArea.Shape.NoFrame)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMouseTracking(True)
        self.viewport().setMouseTracking(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.verticalScrollBar().setSingleStep(40)
        self.verticalScrollBar().valueChanged.connect(self.scroll_changed)
        self.zoom = 100
        self.original = False
        self.filter = "all"
        self.focus_id = None
        self.previous_scroll = 0
        self.tool = "select"
        self.space = False
        self.cells = {}
        self.rows = []
        self.row_starts = []
        self.row_ends = []
        self.gesture = None
        self.draft = None
        self.rubber = None
        self.reorder_target = None
        self.guides = (False, False)
        self.brush_point = None
        self.editor = None
        self.editor_box = None
        self.editor_state = None
        self.measure_fields = None
        self.generated_caption = ""
        self.caption_template = None
        self.reflowing = False
        self.wheel_zoom = None
        self.visible_timer = QTimer(self, interval=18, singleShot=True)
        self.visible_timer.timeout.connect(self.request_previews)

    def scroll_changed(self):
        self.reposition_editor()
        self.visible_timer.start()
        self.viewport().update()

    def scrollContentsBy(self, dx, dy):
        self.viewport().update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.reflow()

    def visible_cells(self, extra=0):
        top = self.verticalScrollBar().value()
        count = bisect_right(self.row_ends, top - extra)
        end = bisect_left(self.row_starts, top + self.viewport().height() + extra)
        for row in self.rows[count:end]:
            yield from row

    def preview_level(self, cell):
        return 1100 if self.focus_id or self.zoom >= 160 else 480

    def request_previews(self):
        visible = list(self.visible_cells())
        wanted = [(cell.board.source, self.preview_level(cell), self.mask_for(cell)) for cell in visible]
        if self.tool in REPAIR_TOOLS and not self.original:
            wanted[:0] = [(cell.board.source, self.preview_level(cell), "") for cell in visible if cell.board.mask]
        self.controller.request_previews(wanted)

    def mask_for(self, cell):
        return "" if self.original else cell.board.mask

    def cell_picture(self, cell):
        if self.gesture and self.gesture.kind == "mask" and self.gesture.board is cell.board:
            return self.gesture.initial.preview
        return self.controller.picture(cell.board.source, self.preview_level(cell), self.mask_for(cell))

    def reflow(self):
        if self.reflowing:
            return
        self.reflowing = True
        self.cells, self.rows, self.row_starts, self.row_ends = {}, [], [], []
        area_width = self.viewport().width()
        spacing, margin = 18, 24
        usable = max(20, area_width - margin * 2)
        boards = [item for item in self.controller.project.boards
                  if (item.id == self.focus_id if self.focus_id
                      else self.filter == "all" or self.filter == item.status)]
        if self.focus_id and not boards:
            self.reflowing = False
            self.set_focus()
            return
        if self.focus_id:
            columns = 1
            cell_width = min(usable, max(240, min(920, usable - 60)))
        else:
            reference = max(112, (usable - spacing * 4) / 5)
            target = max(75, reference * self.zoom / 100)
            columns = max(1, int((usable + spacing + 0.1) / (target + spacing)))
            cell_width = (usable - spacing * (columns - 1)) / columns
            cell_width = min(cell_width, target * 1.22)
        y = 45
        for start in range(0, len(boards), columns):
            row = []
            height = 0
            row_boards = boards[start:start + columns]
            total_width = columns * cell_width + (columns - 1) * spacing
            left = (area_width - total_width) / 2
            for index, board in enumerate(row_boards):
                width = cell_width
                shape = board.layout.height / board.layout.width
                max_height = max(180, self.viewport().height() - 72) if self.focus_id else cell_width * 2.4
                if width * shape > max_height:
                    width = max_height / shape
                rect = QRectF(left + index * (cell_width + spacing) + (cell_width - width) / 2,
                              y, width, width * shape)
                item = Cell(board, rect)
                row.append(item)
                self.cells[board.id] = item
                height = max(height, rect.height())
            self.rows.append(row)
            self.row_starts.append(y - 24)
            self.row_ends.append(y + height)
            y += height + 46
        bar = self.verticalScrollBar()
        bar.setPageStep(self.viewport().height())
        bar.setRange(0, max(0, math.ceil(y - 20 - self.viewport().height())))
        self.reflowing = False
        self.scroll_changed()

    def select_tool(self, tool):
        self.cancel_gesture()
        self.brush_point = None
        self.cancel_inline()
        self.tool = tool
        self.request_previews()
        self.update_cursor()

    def update_cursor(self):
        shape = Qt.CursorShape.ArrowCursor
        if self.space:
            shape = Qt.CursorShape.OpenHandCursor
        if self.gesture and self.gesture.kind == "pan":
            shape = Qt.CursorShape.ClosedHandCursor
        if (self.tool in ("measure", "text", *REPAIR_TOOLS) and not self.space
                or self.gesture and self.gesture.kind in ("start", "end")):
            shape = Qt.CursorShape.CrossCursor
        if self.gesture and self.gesture.kind == "resize_mark":
            shape = GRIP_CURSORS[self.gesture.grip]
        self.viewport().setCursor(shape)

    def set_zoom(self, value, anchor=None):
        value = min(240, max(48, int(value)))
        if self.zoom == value:
            return
        reference = self.board_at(self.scene(anchor)) if anchor is not None else None
        proportion = ((self.scene(anchor).y() - reference.rect.top()) / reference.rect.height()
                      if reference else 0)
        self.zoom = value
        self.reflow()
        if reference and not self.focus_id:
            rect = self.cells[reference.board.id].rect
            self.verticalScrollBar().setValue(int(rect.top() + proportion * rect.height() - anchor.y()))
        self.controller.zoom_changed(value)

    def wheelEvent(self, event):
        cursor = self.scene(event.position())
        cell = self.board_at(cursor)
        delta = event.angleDelta().y() / 120 or event.pixelDelta().y() / 50
        if (not delta or event.modifiers() != MOD.NoModifier or self.tool != "select" or self.original
                or self.editor or self.gesture or self.controller.mark_id or not cell or not cell.rect.contains(cursor)
                or self.controller.selection != {cell.board.id}):
            super().wheelEvent(event)
            return
        event.accept()
        pose = cell.board.pose
        new_zoom = min(20, max(.03, pose.zoom * 1.1 ** max(-20, min(20, delta))))
        if new_zoom == pose.zoom:
            return
        pin = self.fraction(cell, cursor)
        factor = new_zoom / pose.zoom
        pose.x = pin.x() + (pose.x - pin.x()) * factor
        pose.y = pin.y() + (pose.y - pin.y()) * factor
        pose.zoom = new_zoom
        history = self.controller.history
        now = monotonic()
        previous = self.wheel_zoom
        merge = (previous is not None and previous[0] == cell.board.id and previous[1] is history.entries[history.index]
                 and now - previous[2] < .35)
        self.controller.commit(merge=merge)
        self.wheel_zoom = cell.board.id, history.entries[history.index], now

    def set_focus(self, board_id=None):
        self.cancel_inline()
        if board_id and not self.focus_id:
            self.previous_scroll = self.verticalScrollBar().value()
        self.focus_id = board_id
        self.controller.update_status()
        self.reflow()
        self.verticalScrollBar().setValue(0 if board_id else self.previous_scroll)

    def scroll_to_board(self, board_id):
        if board_id in self.cells:
            rect = self.cells[board_id].rect
            scroll = self.verticalScrollBar()
            if rect.top() - 24 < scroll.value() or rect.bottom() > scroll.value() + self.viewport().height():
                scroll.setValue(int(rect.top() - 32))

    def scene(self, point):
        return point + QPointF(0, self.verticalScrollBar().value())

    def board_at(self, point):
        index = bisect_right(self.row_starts, point.y()) - 1
        if index >= 0 and point.y() <= self.row_ends[index]:
            for cell in self.rows[index]:
                if cell.hit.contains(point):
                    return cell
        return None

    @staticmethod
    def to_image(cell, point):
        rect = cell.rect
        width, height = cell.board.layout.size
        return QPointF((point.x() - rect.x()) * width / rect.width(),
                       (point.y() - rect.y()) * height / rect.height())

    @staticmethod
    def from_image(cell, point):
        width, height = cell.board.layout.size
        return cell.rect.topLeft() + QPointF(point.x() * cell.rect.width() / width,
                                              point.y() * cell.rect.height() / height)

    @staticmethod
    def fraction(cell, point):
        rect = cell.rect
        return QPointF((point.x() - rect.x()) / rect.width(), (point.y() - rect.y()) / rect.height())

    def center_guides(self, cell, point):
        fraction = self.fraction(cell, point)
        sx = abs(point.x() - cell.rect.center().x()) <= 7
        sy = abs(point.y() - cell.rect.center().y()) <= 7
        self.guides = (sx, sy)
        return (0.5 if sx else fraction.x(), 0.5 if sy else fraction.y())

    def photo_handles(self, cell, picture):
        if picture is None:
            return []
        transform, rect = photo_geometry(cell.board, picture.size)
        inside = cell.rect.adjusted(5, 5, -5, -5)
        handles = []
        for corner in (rect.topLeft(), rect.topRight(), rect.bottomLeft(), rect.bottomRight()):
            point = self.from_image(cell, transform.map(corner))
            handles.append(QPointF(max(inside.left(), min(inside.right(), point.x())),
                                   max(inside.top(), min(inside.bottom(), point.y()))))
        return handles

    @staticmethod
    def distance(left, right):
        delta = left - right
        return math.hypot(delta.x(), delta.y())

    def scene_rect(self, cell, box):
        return QRectF(self.from_image(cell, box.topLeft()), self.from_image(cell, box.bottomRight()))

    def mark_frame(self, cell, mark, margin=7):
        transform, path = placed_label_geometry(cell.board, mark)
        factor = cell.rect.width() / cell.board.layout.width * mark.font_scale
        box = padded_label(mark, path)
        frame = QTransform()
        origin = self.from_image(cell, transform.map(QPointF()))
        frame.translate(origin.x(), origin.y())
        frame.rotate(label_rotation(cell.board, mark))
        scaled = QRectF(box.x() * factor, box.y() * factor, box.width() * factor, box.height() * factor)
        return frame, scaled.adjusted(-margin, -margin, margin, margin)

    @staticmethod
    def inside_control(cell, point, margin):
        bounds = cell.rect.adjusted(margin, margin, -margin, -margin)
        return QPointF(max(bounds.left(), min(bounds.right(), point.x())),
                       max(bounds.top(), min(bounds.bottom(), point.y())))

    def mark_grips(self, cell, mark):
        frame, box = self.mark_frame(cell, mark)
        corners = (box.topLeft(), box.topRight(), box.bottomRight(), box.bottomLeft())
        return [(axes, self.inside_control(cell, frame.map(corner), 9)) for axes, corner in zip(GRIPS, corners)]

    def rotation_grip(self, cell, mark):
        frame, box = self.mark_frame(cell, mark)
        return self.inside_control(cell, frame.map(QPointF(box.center().x(), box.top() - 17)), 6)

    def active_grip(self, point):
        mark = self.controller.current_mark()
        cell = self.cells.get(self.controller.current_id)
        if (self.tool != "select" or self.original or self.space or not cell or not mark
                or not cell.rect.adjusted(-16, -16, 16, 16).contains(point)):
            return None
        for grip, handle in self.mark_grips(cell, mark):
            if self.distance(point, handle) <= 6.5:
                return cell, mark, grip
        if self.distance(point, self.rotation_grip(cell, mark)) <= 7:
            return cell, mark, "rotate"
        return None

    def label_hit(self, cell, mark, point):
        frame, box = self.mark_frame(cell, mark, margin=4)
        return box.contains(frame.inverted()[0].map(point))

    def mark_hit(self, cell, point):
        board = cell.board
        active = self.controller.current_mark() if board.id == self.controller.current_id else None
        if active and active.kind == "measure":
            a, b = (self.from_image(cell, end) for end in placed_points(board, active))
            if self.distance(point, a) < 7:
                return active, "start"
            if self.distance(point, b) < 7:
                return active, "end"
        for mark in reversed(board.marks):
            if self.label_hit(cell, mark, point):
                return mark, "move_text"
            if mark.kind == "measure":
                a, b = (self.from_image(cell, end) for end in placed_points(board, mark))
                vector = b - a
                length = QPointF.dotProduct(vector, vector)
                if length > 0:
                    along = max(0, min(1, QPointF.dotProduct(point - a, vector) / length))
                    if self.distance(point, a + vector * along) < 6:
                        return mark, "move_line"
        if active:
            frame, box = self.mark_frame(cell, active)
            if box.contains(frame.inverted()[0].map(point)):
                return active, "move_text"
        return None, ""

    @staticmethod
    def resize_text(gesture, point):
        vector = gesture.start - gesture.anchor
        ratio = QPointF.dotProduct(point - gesture.anchor, vector) / max(1, QPointF.dotProduct(vector, vector))
        gesture.mark.text_scale = max(.2, min(20, gesture.initial.font_scale * ratio))

    def text_position(self, cell, mark, scene_offset=QPointF()):
        anchor = self.from_image(cell, placed_label_anchor(cell.board, mark))
        return self.fraction(cell, anchor + scene_offset).toTuple()

    def paintEvent(self, event):
        colors = self.controller.colors
        painter = QPainter(self.viewport())
        painter.fillRect(event.rect(), QColor(colors["workspace"]))
        try:
            if not self.cells:
                self.paint_empty(painter, colors)
                return
            painter.translate(0, -self.verticalScrollBar().value())
            for cell in self.visible_cells():
                self.paint_cell(painter, cell, colors)
            if self.rubber:
                painter.setPen(QPen(QColor(colors["accent"]), 1, Qt.PenStyle.DashLine))
                shade = QColor(colors["accent"])
                shade.setAlpha(28)
                painter.setBrush(shade)
                painter.drawRect(self.rubber)
        finally:
            painter.end()

    def paint_empty(self, painter, colors):
        center = self.viewport().rect().center()
        top = center.y() - 62
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(QColor(colors["hairline"]), 1))
        for y in range(2):
            for x in range(2):
                painter.drawRoundedRect(QRectF(center.x() - 24 + x * 26, top + y * 25, 22, 20), 4, 4)
        painter.setFont(ui_font("empty_title"))
        painter.setPen(QColor(colors["ink"]))
        title = "拖入商品图片或文件夹" if not self.controller.project.boards else "没有符合筛选条件的图片"
        painter.drawText(QRectF(8, top + 64, self.viewport().width() - 16, TYPE["empty_title"].line),
                         Qt.AlignmentFlag.AlignCenter, title)
        painter.setFont(ui_font("body"))
        painter.setPen(QColor(colors["muted"]))
        message = ("Ctrl+O 导入文件  ·  Ctrl+V 粘贴图片" if not self.controller.project.boards
                   else "在底部切换检查状态筛选")
        painter.drawText(QRectF(8, top + 105, self.viewport().width() - 16, 23),
                         Qt.AlignmentFlag.AlignCenter, message)

    def paint_cell(self, painter, cell, colors):
        board, rect = cell.board, cell.rect
        active = board.id == self.controller.current_id
        selected = board.id in self.controller.selection
        picture = self.cell_picture(cell)
        painter.setFont(self.font())
        painter.setPen(QColor(colors["ink"] if selected else colors["muted"]))
        header = rect.adjusted(0, -25, 0, -rect.height() - 3)
        caption = painter.fontMetrics().elidedText(board.name, Qt.TextElideMode.ElideMiddle,
                                                   max(0, int(rect.width() - 21)))
        painter.drawText(header, Qt.AlignmentFlag.AlignVCenter, caption)
        if glyph := self.controller.status_glyphs.get(board.status):
            glyph.paint(painter, QRect(round(header.right()) - 17, round(header.center().y()) - 8, 16, 16))
        if board.layout.background == "transparent":
            painter.fillRect(rect, self.controller.checker)
        paint_board(painter, board, picture, rect)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(QColor(colors["accent"] if selected else colors["hairline"]), 2 if active else 1))
        painter.drawRect(rect.adjusted(-1, -1, 1, 1))
        if picture is None:
            error = self.controller.preview_error(board)
            light = board.layout.background in ("transparent", "#ffffff")
            color = "#525252" if light else "#b2b2b2"
            center = rect.center().toPoint()
            icon("empty" if error else "busy", color).paint(painter, QRect(center - QPoint(9, 21), center + QPoint(8, -4)))
            painter.setPen(QColor(color))
            painter.drawText(rect.translated(0, 12), Qt.AlignmentFlag.AlignCenter, "无法读取图片" if error else "正在读取")
        if self.reorder_target == board.id:
            painter.setPen(QPen(QColor(colors["accent"]), 3))
            painter.drawLine(rect.topLeft() - QPointF(7, 0), rect.bottomLeft() - QPointF(7, 0))
        if not self.original:
            self.paint_controls(painter, cell, picture, active)
        if (self.tool in REPAIR_TOOLS and not self.original and board.mask and self.brush_point is not None
                and rect.contains(self.brush_point)):
            painter.save()
            painter.setClipRect(rect)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            for color, width in ((QColor("#131416"), 3), (QColor("#ffffff"), 1)):
                painter.setPen(QPen(color, width))
                painter.drawEllipse(self.brush_point, BRUSH_RADIUS, BRUSH_RADIUS)
            painter.restore()

    def paint_controls(self, painter, cell, picture, active):
        board, rect = cell.board, cell.rect
        mark = self.controller.current_mark() if active else None
        if mark and self.tool == "select":
            self.paint_mark_controls(painter, cell, mark)
        painter.save()
        painter.setClipRect(rect, Qt.ClipOperation.IntersectClip)
        painter.setPen(QPen(QColor("#252625"), 1))
        painter.setBrush(QColor("#fafafa"))
        if not mark and active and self.tool == "select":
            for point in self.photo_handles(cell, picture):
                painter.drawRoundedRect(QRectF(point.x() - 4, point.y() - 4, 8, 8), 1, 1)
        if self.gesture and self.gesture.board is board:
            x, y = self.guides
            lines = []
            if x:
                lines.append((QPointF(rect.center().x(), rect.top()), QPointF(rect.center().x(), rect.bottom())))
            if y:
                lines.append((QPointF(rect.left(), rect.center().y()), QPointF(rect.right(), rect.center().y())))
            for color, width in (("#252625", 2), ("#ffffff", 1)):
                painter.setPen(QPen(QColor(color), width, Qt.PenStyle.DashLine))
                for start, end in lines:
                    painter.drawLine(start, end)
        if self.draft and self.draft[0] == board.id:
            painter.translate(rect.topLeft())
            painter.scale(rect.width() / board.layout.width, rect.height() / board.layout.height)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            paint_mark(painter, board, self.draft[1])
        painter.restore()

    def paint_mark_controls(self, painter, cell, mark):
        painter.save()
        painter.setClipRect(cell.rect.adjusted(-15, -15, 15, 15), Qt.ClipOperation.IntersectClip)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        black, white = QColor("#242523"), QColor("#fafafa")
        frame, box = self.mark_frame(cell, mark)
        outline = frame.map(QPolygonF([box.topLeft(), box.topRight(), box.bottomRight(), box.bottomLeft()]))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(white, 3))
        painter.drawPolygon(outline)
        painter.setPen(QPen(black, 1))
        painter.drawPolygon(outline)
        painter.setBrush(white)
        for _, point in self.mark_grips(cell, mark):
            painter.drawRoundedRect(QRectF(point.x() - 3.25, point.y() - 3.25, 6.5, 6.5), 1, 1)
        rotate = self.rotation_grip(cell, mark)
        top = frame.map(QPointF(box.center().x(), box.top()))
        if self.distance(rotate, top) > 7:
            painter.drawLine(top, rotate)
        painter.drawEllipse(rotate, 6, 6)
        painter.drawArc(QRectF(rotate.x() - 3, rotate.y() - 3, 6, 6), 30 * 16, 265 * 16)
        if mark.kind == "measure":
            painter.setBrush(black)
            painter.setPen(QPen(white, 1.5))
            for point in placed_points(cell.board, mark):
                painter.drawEllipse(self.from_image(cell, point), 4.75, 4.75)
        painter.restore()

    def mousePressEvent(self, event):
        self.wheel_zoom = None
        if self.editor:
            self.cancel_inline()
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        point = self.scene(event.position())
        flags = event.modifiers()
        if event.button() == MID or event.button() == LEFT and self.space:
            self.gesture = Gesture("pan", event.position(), initial=self.verticalScrollBar().value())
            self.update_cursor()
            return
        if event.button() != LEFT:
            return
        if not flags & MOD.ControlModifier and (hit := self.active_grip(point)):
            cell, mark, grip = hit
            anchor = self.from_image(cell, placed_label_anchor(cell.board, mark))
            if grip == "rotate":
                self.gesture = Gesture("rotate_text", point, cell.board, mark, deepcopy(mark), anchor=anchor)
            else:
                self.gesture = Gesture("resize_mark", point, cell.board, mark, deepcopy(mark),
                                       grip=grip, anchor=anchor)
            self.update_cursor()
            return
        cell = self.board_at(point)
        if not cell:
            existing = set(self.controller.selection) if flags & (MOD.ControlModifier | MOD.ShiftModifier) else set()
            self.controller.set_selection(existing)
            self.gesture = Gesture("rubber", point, initial=existing)
            return
        board = cell.board
        if flags & (MOD.ControlModifier | MOD.ShiftModifier) and self.tool == "select":
            self.controller.toggle_board(board.id, bool(flags & MOD.ShiftModifier))
            return
        self.controller.pick_board(board.id)
        if point.y() < cell.rect.top():
            if not self.focus_id and self.filter == "all":
                self.gesture = Gesture("reorder", point, board)
            return
        if self.original:
            return
        if self.tool in REPAIR_TOOLS:
            self.start_mask_stroke(cell, point)
            return
        dx, dy = self.fraction(cell, point).toTuple()
        if self.tool == "measure":
            mark = Mark(x=dx, y=dy, x2=dx, y2=dy, literal=True,
                        style=replace(self.controller.styles["measure"], ending=DEFAULT_ENDING))
            self.draft = (board.id, mark)
            self.gesture = Gesture("measure", point, board, mark)
            return
        if self.tool == "text":
            mark = Mark(kind="text", x=dx, y=dy, literal=True, style=deepcopy(self.controller.styles["text"]))
            self.open_inline(cell, mark)
            return
        mark, part = self.mark_hit(cell, point)
        if mark:
            self.controller.pick_mark(mark.id)
            self.gesture = Gesture(part, point, board, mark, deepcopy(mark))
            return
        self.controller.pick_mark(None)
        picture = self.cell_picture(cell)
        handles = self.photo_handles(cell, picture)
        if any(self.distance(point, handle) <= 10 for handle in handles):
            self.gesture = Gesture("zoom", point, board, initial=deepcopy(board.pose))
        elif picture:
            self.gesture = Gesture("photo", point, board, initial=deepcopy(board.pose))

    def measurement_endpoint(self, cell, mark, start, candidate, shift):
        if shift:
            delta = candidate - start
            step = math.pi / 4
            angle = round(math.atan2(delta.y(), delta.x()) / step) * step
            length = math.hypot(delta.x(), delta.y())
            candidate = start + QPointF(length * math.cos(angle), length * math.sin(angle))
        inverse, _ = mark_transform(cell.board, mark).inverted()
        point = inverse.map(candidate)
        width, height = cell.board.layout.size
        return point.x() / width, point.y() / height

    def start_mask_stroke(self, cell, point):
        if not cell.board.mask or self.controller.cutout_busy:
            return
        original = self.controller.picture(cell.board.source, self.preview_level(cell))
        if original is None:
            self.request_previews()
            self.controller.notify("正在读取原图，稍后即可修复遮罩")
            return
        try:
            edit = MaskEdit(cell.board, original, cell.rect.width(), self.tool == "erase_mask")
        except ValueError as error:
            self.controller.notify(str(error))
            return
        self.controller.pick_mark(None)
        self.gesture = Gesture("mask", point, cell.board, initial=edit, moved=True)
        self.brush_point = point
        edit.stroke(self.to_image(cell, point))
        self.viewport().update()

    def leaveEvent(self, event):
        self.brush_point = None
        self.viewport().update()
        super().leaveEvent(event)

    def mouseMoveEvent(self, event):
        point = self.scene(event.position())
        if self.tool in REPAIR_TOOLS:
            self.brush_point = point
            self.viewport().update()
        if not self.gesture:
            hit = self.active_grip(point)
            if hit:
                self.viewport().setCursor(GRIP_CURSORS.get(hit[2], Qt.CursorShape.CrossCursor))
            else:
                self.update_cursor()
            cell = self.board_at(point)
            if cell:
                self.viewport().setToolTip(self.controller.preview_error(cell.board) or cell.board.name)
            else:
                self.viewport().setToolTip("")
            return
        g = self.gesture
        if g.kind == "pan":
            self.verticalScrollBar().setValue(round(g.initial + g.start.y() - event.position().y()))
            return
        if not g.moved and self.distance(point, g.start) < 3:
            return
        g.moved = True
        if g.kind == "rubber":
            self.rubber = QRectF(g.start, point).normalized()
            selected = {item.board.id for item in self.cells.values() if item.rect.intersects(self.rubber)}
            self.controller.set_selection(g.initial | selected, update_panel=False)
        elif g.kind == "reorder":
            destination = self.board_at(point)
            self.reorder_target = destination.board.id if destination and destination.board is not g.board else None
        elif g.board and (cell := self.cells.get(g.board.id)):
            fx = (point.x() - g.start.x()) / cell.rect.width()
            fy = (point.y() - g.start.y()) / cell.rect.height()
            if g.kind == "mask":
                g.initial.stroke(self.to_image(cell, point))
            elif g.kind == "photo":
                before = g.initial
                center = cell.rect.topLeft() + QPointF((before.x + fx) * cell.rect.width(),
                                                       (before.y + fy) * cell.rect.height())
                g.board.pose.x, g.board.pose.y = self.center_guides(cell, center)
            elif g.kind == "zoom":
                center = cell.rect.topLeft() + QPointF(g.initial.x * cell.rect.width(),
                                                       g.initial.y * cell.rect.height())
                ratio = self.distance(center, point) / max(8, self.distance(center, g.start))
                g.board.pose.zoom = min(20, max(.03, g.initial.zoom * ratio))
            elif g.kind == "resize_mark":
                self.resize_text(g, point)
            elif g.kind == "rotate_text":
                initial, current = g.start - g.anchor, point - g.anchor
                change = math.degrees(math.atan2(current.y(), current.x()) - math.atan2(initial.y(), initial.x()))
                angle = label_rotation(g.board, g.initial) + change
                if event.modifiers() & MOD.ShiftModifier:
                    angle = round(angle / 15) * 15
                g.mark.rotation = (angle + 180) % 360 - 180
            elif g.kind == "measure":
                a, _ = points(g.board, g.mark)
                g.mark.x2, g.mark.y2 = self.measurement_endpoint(cell, g.mark, a, self.to_image(cell, point),
                                                                 event.modifiers() & MOD.ShiftModifier)
            elif g.kind in ("start", "end"):
                a, b = placed_points(g.board, g.initial)
                origin, moving = (b, a) if g.kind == "start" else (a, b)
                intended = moving + QPointF(fx * g.board.layout.width, fy * g.board.layout.height)
                x, y = self.measurement_endpoint(cell, g.mark, origin, intended,
                                                 event.modifiers() & MOD.ShiftModifier)
                if g.kind == "start":
                    g.mark.x, g.mark.y = x, y
                else:
                    g.mark.x2, g.mark.y2 = x, y
                self.rebind_legacy_position(g)
            elif g.kind == "move_line":
                g.mark.offset_x = g.initial.offset_x + fx
                g.mark.offset_y = g.initial.offset_y + fy
                self.rebind_legacy_position(g)
            elif g.kind == "move_text":
                if g.mark.kind == "measure":
                    anchor = placed_label_anchor(g.board, g.initial)
                    delta = self.to_image(cell, point) - self.to_image(cell, g.start)
                    g.mark.line_text_offset = line_label_offset(g.board, g.initial, anchor + delta)
                    g.mark.text_position = None
                else:
                    g.mark.text_position = self.text_position(cell, g.initial, point - g.start)
        self.viewport().update()

    @staticmethod
    def rebind_legacy_position(gesture):
        if gesture.initial.text_position is not None:
            anchor = placed_label_anchor(gesture.board, gesture.initial)
            gesture.mark.line_text_offset = line_label_offset(gesture.board, gesture.initial, anchor)
            gesture.mark.text_position = None

    def mouseReleaseEvent(self, event):
        if not self.gesture:
            return
        g, self.gesture = self.gesture, None
        if g.kind == "measure":
            if g.moved and (g.mark.x, g.mark.y) != (g.mark.x2, g.mark.y2):
                self.open_inline(self.cells[g.board.id], g.mark)
            else:
                self.draft = None
        elif g.kind == "mask":
            self.controller.finish_mask_stroke(g.board, g.initial)
        elif g.kind == "reorder" and self.reorder_target:
            self.controller.reorder(g.board.id, self.reorder_target)
        elif g.kind == "rubber":
            self.controller.selection_changed()
            if len(self.controller.selection) > 1:
                self.controller.guide("multi")
        elif g.moved and g.kind not in ("pan", "reorder"):
            if g.kind == "resize_mark":
                self.controller.remember_font(g.mark)
            self.controller.commit()
            topic = {"rotate_text": "text_rotate", "resize_mark": "text_scale", "zoom": "photo_scale",
                     "photo": "photo_drag", "start": "line_style", "end": "line_style"}.get(g.kind)
            if topic:
                self.controller.guide(topic, self.viewport(), event.position())
        self.rubber = None
        self.reorder_target = None
        self.guides = (False, False)
        self.update_cursor()
        self.viewport().update()

    def mouseDoubleClickEvent(self, event):
        if event.button() != LEFT or self.tool != "select":
            return
        self.gesture = None
        point = self.scene(event.position())
        cell = self.board_at(point)
        if cell:
            mark, _ = self.mark_hit(cell, point) if not self.original else (None, "")
            if mark and self.label_hit(cell, mark, point):
                self.controller.pick_board(cell.board.id)
                self.edit_mark(cell.board.id, mark)
            elif not mark:
                self.set_focus(None if self.focus_id else cell.board.id)

    def contextMenuEvent(self, event):
        cell = self.board_at(self.scene(QPointF(event.pos())))
        if not cell:
            return
        self.controller.pick_board(cell.board.id)
        menu = PopupMenu(self)
        for title, status in STATUSES.items():
            action = menu.addAction(title, lambda _=False, chosen=status: self.controller.set_board_status(chosen))
            action.setCheckable(True)
            action.setChecked(cell.board.status == status)
        menu.exec(event.globalPos())
        menu.deleteLater()

    def edit_mark(self, board_id, mark):
        if board_id not in self.cells:
            self.controller.change_filter("all")
        cell = self.cells.get(board_id)
        if cell:
            self.scroll_to_board(board_id)
            self.controller.pick_mark(mark.id)
            self.open_inline(cell, mark)

    def open_inline(self, cell, mark):
        self.cancel_inline()
        self.editor_state = (cell.board, mark)
        if mark not in cell.board.marks and mark.kind == "measure":
            self.draft = (cell.board.id, mark)
        box = QFrame(self.viewport())
        box.setObjectName("inlineMark")
        self.editor_box = box
        form = QGridLayout(box)
        form.setContentsMargins(10, 8, 10, 8)
        form.setHorizontalSpacing(6)
        form.setVerticalSpacing(6)
        form.setColumnStretch(1, 1)
        self.editor = InlineEdit(box, self.cancel_inline)
        self.editor.setPlaceholderText("标注文案，可修改" if mark.kind == "measure" else "输入文字")
        self.editor.setAccessibleName("标注文案")
        self.editor.setToolTip("回车保存，Esc 取消")
        self.editor.setText(mark.display_text())
        self.editor.textEdited.connect(self.clear_caption_template)
        self.editor.setMaxLength(500)
        self.editor.returnPressed.connect(self.accept_inline)
        row = 0
        if mark.kind == "measure":
            values = mark.measurement or Measurement.from_caption(mark.display_text())
            self.setup_measure_fields(box, form, values)
            if converted := values.converted():
                text = mark.display_text()
                if CAPTION_VALUE.search(text) and measurement_caption(text, values, converted) == text:
                    self.caption_template = text
            form.addWidget(label("标注文案", muted=True), 2, 0)
            row = 2
        editor_column = 1 if row else 0
        form.addWidget(self.editor, row, editor_column, 1, 3 if row else 4)
        templates = CommandButton("模板", box)
        menu = PopupMenu(templates)
        menu.build_actions = lambda: self.fill_templates(menu)
        templates.setMenu(menu)
        form.addWidget(templates, row, 4)
        save = CommandButton("保存", box)
        save.setProperty("primary", True)
        save.clicked.connect(self.accept_inline)
        form.addWidget(save, row, 5)
        QWidget.setTabOrder(self.editor, templates)
        QWidget.setTabOrder(templates, save)
        self.reposition_editor()
        box.show()
        focus = self.measure_fields[0] if self.measure_fields and not mark.text else self.editor
        focus.setFocus()
        focus.selectAll()
        if mark.kind == "measure":
            self.controller.guide("units", box)

    def setup_measure_fields(self, box, form, values):
        units = {unit: unit for unit in UNITS}
        amount = InlineEdit(box, self.cancel_inline)
        amount.setAccessibleName("原始尺寸数值")
        amount.setPlaceholderText("例如 5")
        amount.setValidator(QRegularExpressionValidator(QRegularExpression(AMOUNT_PATTERN), amount))
        amount.setText(values.amount)
        amount.returnPressed.connect(self.accept_inline)
        source = combo(units, values.source)
        source.setAccessibleName("原始单位")
        result = QLineEdit(box)
        result.setReadOnly(True)
        result.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        result.setProperty("measureResult", True)
        result.setAccessibleName("换算结果数值")
        target = combo(units, values.target)
        target.setAccessibleName("目标单位")
        precision = combo({str(n): n for n in range(7)}, values.precision)
        precision.setAccessibleName("换算小数位")
        precision.setToolTip("换算结果的小数位数")
        precision.setFixedWidth(59)
        form.addWidget(label("原始尺寸", muted=True), 0, 0)
        form.addWidget(amount, 0, 1)
        form.addWidget(source, 0, 2)
        form.addWidget(label("换算结果", muted=True), 1, 0)
        form.addWidget(result, 1, 1)
        form.addWidget(target, 1, 2)
        form.addWidget(label("小数位", muted=True), 1, 3)
        form.addWidget(precision, 1, 4, 1, 2)
        self.measure_fields = (amount, source, target, precision, result)
        QWidget.setTabOrder(amount, source)
        QWidget.setTabOrder(source, target)
        QWidget.setTabOrder(target, precision)
        QWidget.setTabOrder(precision, self.editor)
        converted = values.converted()
        result.setText(converted)
        self.generated_caption = values.caption(converted) if converted else ""
        amount.textChanged.connect(self.update_measurement)
        source.currentIndexChanged.connect(self.update_measurement)
        target.currentIndexChanged.connect(self.update_measurement)
        precision.currentIndexChanged.connect(self.update_measurement)

    def measurement(self):
        amount, source, target, precision, _ = self.measure_fields
        return Measurement(amount.text(), source.currentData(), target.currentData(), precision.currentData())

    def update_measurement(self):
        values = self.measurement()
        output = values.converted()
        result = self.measure_fields[-1]
        result.setText(output)
        if self.caption_template is not None:
            self.editor.setText(measurement_caption(self.caption_template, values, output))
        elif output:
            self.generated_caption = values.caption(output)
            self.editor.setText(self.generated_caption)
        elif self.editor.text() == self.generated_caption:
            self.editor.clear()
            self.generated_caption = ""

    def fill_templates(self, menu):
        menu.clear()
        save = menu.addAction("将当前文案存为模板",
                              lambda: self.controller.save_template(self.editor.text().strip()))
        save.setEnabled(bool(self.editor.text().strip()))
        if self.controller.templates:
            menu.addSeparator()
        for value in self.controller.templates:
            caption = value if len(value) <= 32 else value[:31] + "…"
            item = menu.addAction(caption, lambda _=False, chosen=value: self.choose_template(chosen))
            item.setCheckable(True)
            item.setChecked((self.caption_template or self.editor.text()) == value)

    def choose_template(self, value):
        self.caption_template = value if self.measure_fields else None
        if self.caption_template is not None:
            self.update_measurement()
        else:
            self.editor.setText(value)
        self.editor.setFocus()

    def clear_caption_template(self, *_):
        self.caption_template = None

    def reposition_editor(self):
        if not self.editor_state or not self.editor_box:
            return
        board, mark = self.editor_state
        if self.caption_template and CAPTION_VALUE.search(self.caption_template) and not self.measurement().converted():
            self.measure_fields[0].setFocus()
            self.controller.notify("请先输入原始尺寸")
            return
        cell = self.cells.get(board.id)
        if not cell:
            return
        anchor = placed_label_anchor(board, mark)
        pos = self.from_image(cell, anchor)
        width = min(520 if self.measure_fields else 390, self.viewport().width())
        height = self.editor_box.sizeHint().height()
        x = min(self.viewport().width() - width, max(0, int(pos.x() - width / 2)))
        y = min(self.viewport().height() - height, max(0, int(pos.y() - self.verticalScrollBar().value() - height - 10)))
        self.editor_box.setGeometry(x, max(0, y), width, height)

    def accept_inline(self):
        if not self.editor_state:
            return
        board, mark = self.editor_state
        value = self.editor.text().strip()
        if not value:
            self.cancel_inline()
            return
        if mark.display_text() != value:
            mark.text, mark.literal = value, True
        if self.measure_fields:
            mark.measurement = self.measurement()
        if mark not in board.marks:
            board.marks.append(mark)
        self.cancel_inline()
        self.controller.set_tool("select")
        self.controller.pick_mark(mark.id)
        self.controller.commit()

    def cancel_inline(self):
        if self.editor_box:
            self.editor_box.hide()
            self.editor_box.deleteLater()
            self.editor_box = self.editor = None
            self.setFocus()
        self.editor_state = None
        self.measure_fields = None
        self.caption_template = None
        self.draft = None
        self.viewport().update()

    def cancel_gesture(self):
        if not self.gesture:
            return False
        g, self.gesture = self.gesture, None
        if g.kind in ("photo", "zoom"):
            g.board.pose = g.initial
        elif g.kind in ("move_text", "move_line", "resize_mark", "rotate_text", "start", "end"):
            index = g.board.marks.index(g.mark)
            g.board.marks[index] = g.initial
        elif g.kind == "rubber":
            self.controller.set_selection(g.initial)
        self.rubber = self.draft = self.reorder_target = None
        self.guides = (False, False)
        self.viewport().update()
        self.update_cursor()
        return True

