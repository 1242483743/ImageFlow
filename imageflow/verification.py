"""Exercise the real Windows widget and export pipeline with local fixtures."""
from __future__ import annotations

import ctypes
import json
import math
import os
import shutil
import struct
import sys
import tempfile
import time
import traceback
from ctypes import wintypes
from pathlib import Path
from threading import Event

from PIL import Image, ImageDraw, ImageGrab, ImageStat
from PySide6.QtCore import QEvent, QMimeData, QPoint, QPointF, Qt, QTimer, QUrl
from PySide6.QtGui import (QColor, QDragEnterEvent, QDropEvent, QFont, QFontDatabase, QImage, QMouseEvent, QPainter,
                           QRawFont, QWheelEvent)
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMenu

from .jobs import BYTE_LIMIT, ExportOptions, encode, export_batch
from .model import DEFAULT_RATIO, DEFAULT_SIZE, Board, Layout, Mark, Pose, Project, Style, measure_text
from .render import (label_bounds, label_rotation, paint_mark, photo_geometry, placed_label_anchor, placed_points, read_picture,
                     render_full, text_shape)
from .theme import RESOURCES
from .typography import install_typography
from .window import Window
from .window_frame import WM_NCACTIVATE

LEFT = Qt.MouseButton.LeftButton
KEY = Qt.Key
CTRL = Qt.KeyboardModifier.ControlModifier
ALT = Qt.KeyboardModifier.AltModifier
SHIFT = Qt.KeyboardModifier.ShiftModifier


def memory_peak_mb():
    class Counters(ctypes.Structure):
        _fields_ = [("cb", wintypes.DWORD), ("page_faults", wintypes.DWORD)] + [
            (field, ctypes.c_size_t) for field in
            ("peak_working_set", "working_set", "peak_paged", "paged", "peak_nonpaged",
             "nonpaged", "pagefile", "peak_pagefile")
        ]

    memory = Counters()
    memory.cb = ctypes.sizeof(memory)
    get_process = ctypes.windll.kernel32.GetCurrentProcess
    get_process.restype = wintypes.HANDLE
    get_info = ctypes.windll.psapi.GetProcessMemoryInfo
    get_info.argtypes = (wintypes.HANDLE, ctypes.POINTER(Counters), wintypes.DWORD)
    get_info.restype = wintypes.BOOL
    success = get_info(get_process(), ctypes.byref(memory), memory.cb)
    return round(memory.peak_working_set / 1024 ** 2, 1) if success else None


def wait_until(app, test, message, limit=15):
    end = time.perf_counter() + limit
    while not test():
        app.processEvents()
        QTest.qWait(6)
        if time.perf_counter() > end:
            raise AssertionError(message)
    app.processEvents()


def verification_desktop():
    expected = os.environ.get("IMAGEFLOW_QA_DESKTOP")
    if not expected:
        return "interactive"
    user = ctypes.WinDLL("user32")
    kernel = ctypes.WinDLL("kernel32")
    user.GetThreadDesktop.argtypes = (wintypes.DWORD,)
    user.GetThreadDesktop.restype = wintypes.HANDLE
    user.GetUserObjectInformationW.argtypes = (wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID,
                                              wintypes.DWORD, ctypes.POINTER(wintypes.DWORD))
    name = ctypes.create_unicode_buffer(256)
    handle = user.GetThreadDesktop(kernel.GetCurrentThreadId())
    assert user.GetUserObjectInformationW(handle, 2, name, ctypes.sizeof(name), None)
    assert name.value == expected, (name.value, expected)
    return "background"


def packaged_features(lite, result):
    if not result["frozen"]:
        return
    bundled = Path(sys._MEIPASS)
    assert not any("ffmpeg" in path.name.lower() for path in bundled.rglob("*.dll"))
    models = {path.name for path in RESOURCES.glob("*.onnx")}
    if lite:
        assert not models
        assert all(not (bundled / name).exists() for name in ("cv2", "numpy", "numpy.libs", "onnxruntime"))
        result["checks"].append("无抠图版未打包抠图模型、OpenCV、NumPy、ONNX Runtime 或 FFmpeg 视频 DLL")
    else:
        assert models == {"birefnet-lite.onnx", "palm.onnx", "person.onnx", "text.onnx"}
        result["checks"].append("有抠图版保留四个离线模型，且未打包 FFmpeg 视频 DLL")


def assert_single_caption(window):
    QTest.qWait(90)
    api = ctypes.WinDLL("user32")
    api.SendMessageW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    api.SendMessageW.restype = ctypes.c_ssize_t
    handle = int(window.winId())
    toolbar = QColor(window.colors["window"]).getRgb()[:3]
    rows = [round(y * window.devicePixelRatioF()) for y in (10, 18, 24)]
    for active in (0, 1):
        api.SendMessageW(handle, WM_NCACTIVATE, active, 0)
        QTest.qWait(35)
        frame = ImageGrab.grab(window=handle)
        for row in rows:
            painted = frame.getpixel((frame.width // 2, row))[:3]
            assert painted == toolbar, f"原生标题栏覆盖工具栏（激活 {active}，像素 {painted}，工具栏 {toolbar}）"


def restored_caption_test(root, result):
    folder = root / "window-frame"
    initial = Window(folder)
    try:
        initial.show()
        initial.activateWindow()
        initial.showMaximized()
        QTest.qWait(75)
        assert initial.isMaximized()
        assert_single_caption(initial)
    finally:
        initial.close()
    restored = Window(folder)
    try:
        restored.show()
        restored.activateWindow()
        QTest.qWait(75)
        assert restored.isMaximized(), "首次显示未恢复上一次的最大化状态"
        assert_single_caption(restored)
    finally:
        restored.close()
    result["checks"].append("系统合成后的最大化窗口和启动恢复只显示一层工具栏，激活及失焦重绘均通过")


def photo_rotation_test(root, result):
    source = root / "旋转验证.png"
    source_size = (480, 260)
    Image.new("RGB", source_size, "#d6dbe4").save(source)
    board = Board(str(source), Layout(360, 480), pose=Pose(.43, .56, 1.15, flip_x=True))
    board.marks = [
        Mark(text="5 cm", literal=True, x=.32, y=.54, x2=.64, y2=.54,
             style=Style(line_color="#cc3599", outline=0)),
        Mark(text="12 mm", literal=True, x=.40, y=.68, x2=.65, y2=.72,
             line_text_offset=(.02, -.07), rotation=15),
        Mark(kind="text", text="商品", x=.38, y=.28, text_position=(.39, .30)),
    ]
    other = Board(str(source), Layout(360, 480), marks=[Mark(text="尺寸", literal=True)])
    window = Window(root / "photo-rotation")
    window.tours.set_automatic(False)
    window.show()
    window.project.boards.extend([board, other])
    window.commit(True)
    window.set_selection({board.id})

    def landmarks(item):
        pose, photo = photo_geometry(item, source_size)
        inverse, invertible = pose.inverted()
        assert invertible
        points = [point for mark in item.marks if mark.kind == "measure" for point in placed_points(item, mark)]
        points.extend(placed_label_anchor(item, mark) for mark in item.marks)
        return [inverse.map(point) / photo.width() for point in points]

    before = window.project.snapshot()
    original_points = landmarks(board)
    try:
        window.inspector.photo_actions[1].click()
        assert board.pose.angle == 90 and window.project.boards[1] == other and other.pose.angle == 0
        assert board.marks[0].rotation is None and abs(label_rotation(board, board.marks[0])) == 90
        assert board.marks[1].rotation == 105 and board.marks[2].rotation == 90
        for placed, original in zip(landmarks(board), original_points):
            assert (placed - original).manhattanLength() < 1e-6, (placed, original)
        a, b = placed_points(board, board.marks[0])
        center = ((a + b) / 2).toPoint()
        assert render_full(board).pixelColor(center) == QColor("#cc3599")
        rotated = window.project.snapshot()
        window.undo(-1)
        assert window.project.snapshot() == before
        window.undo(1)
        assert window.project.snapshot() == rotated
        window.inspector.photo_actions[0].click()
        restored = window.project.boards[0]
        assert restored.pose.angle == 0 and restored.marks[2].rotation == 0
        for placed, original in zip(landmarks(restored), original_points):
            assert (placed - original).manhattanLength() < 1e-6
    finally:
        window.dirty = False
        window.close()
    result["checks"].append("非方形画板左右旋转、保留图片定位，测量端点和文字随图移动，高清渲染及撤销重做一致")


def point(window, board, x, y):
    rect = window.canvas.cells[board.id].rect
    return QPoint(round(rect.x() + x * rect.width()),
                  round(rect.y() + y * rect.height() - window.canvas.verticalScrollBar().value()))


def drag(widget, start, end, modifier=Qt.KeyboardModifier.NoModifier):
    QTest.mousePress(widget, LEFT, modifier, start)
    move = QMouseEvent(QEvent.Type.MouseMove, QPointF(end), QPointF(widget.mapToGlobal(end)),
                       Qt.MouseButton.NoButton, LEFT, modifier)
    QApplication.sendEvent(widget, move)
    QTest.mouseRelease(widget, LEFT, modifier, end)


def wheel(app, widget, pos, delta, modifier):
    event = QWheelEvent(QPointF(pos), QPointF(widget.mapToGlobal(pos)), QPoint(), QPoint(0, delta),
                        Qt.MouseButton.NoButton, modifier, Qt.ScrollPhase.NoScrollPhase, False)
    app.sendEvent(widget, event)


def choose_combo(widget, value):
    index = widget.findData(value)
    assert index >= 0
    widget.setCurrentIndex(index)
    widget.activated.emit(index)


def create_sources(folder):
    folder.mkdir()
    portrait = Image.new("RGB", (1800, 2400), "#e0ded9")
    pen = ImageDraw.Draw(portrait)
    pen.rectangle((130, 210, 760, 2180), fill="#9caeaa")
    pen.ellipse((475, 300, 1580, 1980), fill="#52696e")
    pen.rectangle((960, 1230, 1580, 1980), fill="#c1a290")
    landscape = portrait.transpose(Image.Transpose.ROTATE_90)
    for index in range(8):
        (portrait if index % 3 else landscape).save(folder / f"商品-{index:03d}.jpg", quality=92)
    for index in range(8, 128):
        shutil.copyfile(folder / f"商品-{index % 8:03d}.jpg", folder / f"商品-{index:03d}.jpg")
    bottle = Image.new("RGB", (900, 1200), "#ded7ca")
    pen = ImageDraw.Draw(bottle)
    pen.ellipse((196, 1008, 730, 1076), fill="#b9ad9a")
    pen.rounded_rectangle((352, 154, 548, 380), radius=26, fill="#243434")
    pen.rounded_rectangle((254, 300, 646, 1040), radius=119, fill="#15585b")
    pen.rounded_rectangle((286, 486, 614, 748), radius=14, fill="#e8d9bb")
    pen.rectangle((328, 558, 572, 581), fill="#44504a")
    pen.rectangle((350, 610, 550, 627), fill="#6f7468")
    bottle.save(folder / "商品-002.jpg", quality=94)
    other = folder.parent / "other"
    other.mkdir()
    image = Image.new("RGBA", (80, 48), (240, 20, 30, 160))
    ImageDraw.Draw(image).rectangle((30, 10, 50, 40), fill=(20, 150, 40, 255))
    for extension in ("png", "webp", "bmp", "jpeg"):
        (image.convert("RGB") if extension == "jpeg" else image).save(other / f"样品.{extension}")
    source = Image.new("RGB", (120, 80), "#8e8e8e")
    exif = source.getexif()
    exif[274] = 6
    source.save(other / "方向.jpg", exif=exif)
    return other


class TestClipboard:
    def __init__(self):
        self.data = QMimeData()

    def mimeData(self):
        return self.data

    def setMimeData(self, data):
        self.data = data

    def setImage(self, image):
        data = QMimeData()
        data.setImageData(image)
        self.setMimeData(data)

    def image(self):
        return self.data.imageData()


def viewport_point(canvas, scene):
    return (scene - QPointF(0, canvas.verticalScrollBar().value())).toPoint()


def annotation_test(window, first, second, result, screenshot):
    canvas = window.canvas
    viewport = canvas.viewport()
    canvas.setFocus()
    QTest.keyClick(canvas, KEY.Key_D)
    assert canvas.tool == "measure"
    drag(viewport, point(window, first, .19, .47), point(window, first, .69, .49), SHIFT)
    assert canvas.editor is not None
    amount, source, target, precision, conversion = canvas.measure_fields
    QTest.keyClicks(amount, "5")
    assert source.currentData() == "cm" and target.currentData() == "in"
    assert conversion.text() == "1.97" and canvas.editor.text() == "5 cm，约为1.97英寸（in）"
    wheel(QApplication.instance(), source, source.rect().center(), -120, Qt.KeyboardModifier.NoModifier)
    wheel(QApplication.instance(), precision, precision.rect().center(), -120, Qt.KeyboardModifier.NoModifier)
    assert source.currentData() == "cm" and precision.currentData() == 2
    assert window.grab().save(str(screenshot))
    target.setCurrentIndex(target.findData("mm"))
    assert conversion.text() == "50.00" and source.currentData() == "cm"
    source.setCurrentIndex(source.findData("in"))
    assert conversion.text() == "127.00" and target.currentData() == "mm"
    target.setCurrentIndex(target.findData("cm"))
    precision.setCurrentIndex(precision.findData(3))
    assert conversion.text() == "12.700"
    source.setCurrentIndex(source.findData("cm"))
    target.setCurrentIndex(target.findData("in"))
    precision.setCurrentIndex(precision.findData(2))
    QTest.keyClick(canvas.editor, KEY.Key_Return)
    mark = first.marks[0]
    assert mark.text == "5 cm，约为1.97英寸（in）" and mark.measurement.amount == "5"
    assert canvas.tool == "select" and window.current_mark() is mark
    assert len(canvas.mark_grips(canvas.cells[first.id], mark)) == 4

    endpoints = placed_points(first, mark)
    original_anchor = placed_label_anchor(first, mark)
    photo = (first.pose.x, first.pose.y, first.pose.zoom, first.layout.size)
    for grip in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
        cell = canvas.cells[first.id]
        before = label_bounds(first, mark)
        old_scale = mark.font_scale
        start = viewport_point(canvas, dict(canvas.mark_grips(cell, mark))[grip])
        drag(viewport, start, start + QPoint(grip[0] * 7, grip[1] * 6))
        after = label_bounds(first, mark)
        assert mark.font_scale > old_scale and after.height() > before.height(), grip
        assert abs(after.width() / after.height() - before.width() / before.height()) < .01, grip
        assert placed_points(first, mark) == endpoints and mark.text_position is None, grip
        moved = placed_label_anchor(first, mark) - original_anchor
        line = endpoints[1] - endpoints[0]
        assert abs(QPointF.dotProduct(moved, line)) < .1, grip
        assert (first.pose.x, first.pose.y, first.pose.zoom, first.layout.size) == photo
    start = viewport_point(canvas, dict(canvas.mark_grips(cell, mark))[(1, 1)])
    large = mark.font_scale
    drag(viewport, start, start + QPoint(-6, -5))
    size = mark.font_scale
    assert size < large and placed_points(first, mark) == endpoints
    key = mark.id
    QTest.keyClick(canvas, KEY.Key_Z, CTRL)
    assert window.project.boards[0].marks[0].font_scale == large
    QTest.keyClick(canvas, KEY.Key_Y, CTRL)
    first, second = window.project.boards[:2]
    mark = first.marks[0]
    assert mark.font_scale == size and placed_points(first, mark) == endpoints
    window.pick_board(first.id)
    window.pick_mark(key)
    cell = canvas.cells[first.id]
    endpoint = viewport_point(canvas, canvas.from_image(cell, placed_points(first, mark)[1]))
    drag(viewport, endpoint, endpoint + QPoint(0, 12))
    endpoints = placed_points(first, mark)
    a, b = endpoints
    dx, dy = (b - a).toTuple()
    assert abs(label_rotation(first, mark) - math.degrees(math.atan2(dy, dx))) < .01
    center = (a + b) / 2
    off = placed_label_anchor(first, mark) - center
    assert abs(QPointF.dotProduct(off, b - a)) < .1 and off.y() < 0
    reversed_mark = Mark(x=mark.x2, y=mark.y2, x2=mark.x, y2=mark.y)
    assert abs(label_rotation(first, reversed_mark) - label_rotation(first, mark)) < .01
    label_point = viewport_point(canvas, canvas.from_image(cell, label_bounds(first, mark).center()))
    drag(viewport, label_point, label_point + QPoint(5, -20))
    moved_text = placed_label_anchor(first, mark)
    assert mark.line_text_offset is not None and moved_text.y() < original_anchor.y()
    assert placed_points(first, mark) == endpoints
    pivot = viewport_point(canvas, canvas.rotation_grip(cell, mark))
    drag(viewport, pivot, pivot + QPoint(29, 12), SHIFT)
    assert mark.rotation is not None and mark.rotation % 15 == 0
    assert placed_points(first, mark) == endpoints and placed_label_anchor(first, mark) == moved_text
    angle = mark.rotation
    line_relative_position = mark.line_text_offset
    for axis, delta in ((0, QPoint(-8, 9)), (1, QPoint(8, 11))):
        before = placed_points(first, mark)
        previous_label = placed_label_anchor(first, mark)
        endpoint = viewport_point(canvas, canvas.from_image(cell, before[axis]))
        drag(viewport, endpoint, endpoint + delta)
        after = placed_points(first, mark)
        assert after[axis] != before[axis] and after[1-axis] == before[1-axis]
        assert placed_label_anchor(first, mark) != previous_label and mark.line_text_offset == line_relative_position
        assert mark.font_scale == size and mark.rotation == angle
    # A saved absolute position from an older project stays in place until the line is dragged.
    previous_label = placed_label_anchor(first, mark)
    mark.line_text_offset = None
    mark.text_position = (previous_label.x() / first.layout.width, previous_label.y() / first.layout.height)
    base = placed_points(first, mark)
    mid = viewport_point(canvas, canvas.from_image(cell, (base[0] + base[1]) / 2))
    assert canvas.mark_hit(cell, canvas.scene(QPointF(mid)))[1] == "move_line"
    drag(viewport, mid, mid + QPoint(14, 9))
    after = placed_points(first, mark)
    displacement = after[0] - base[0]
    assert (after[1] - base[1] - displacement).manhattanLength() < .01
    assert (placed_label_anchor(first, mark) - previous_label - displacement).manhattanLength() < .01
    assert mark.text_position is None and mark.line_text_offset is not None
    window.inspector.align_label.click()
    assert mark.rotation is None and mark.text_position is None and placed_points(first, mark) == after

    label_point = viewport_point(canvas, canvas.from_image(cell, label_bounds(first, mark).center()))
    QTest.mouseDClick(viewport, LEFT, pos=label_point)
    assert canvas.editor is not None and canvas.measure_fields[0].text() == "5"
    custom = "Length: 5cm / 1.97in（约）"
    canvas.editor.setText(custom)
    menu = QMenu()
    canvas.fill_templates(menu)
    menu.actions()[0].trigger()
    assert custom in window.templates
    QTest.keyClick(canvas.editor, KEY.Key_Return)
    assert mark.display_text() == custom
    window.inspector.edit.click()
    canvas.editor.setText("5cm")
    QTest.keyClick(canvas.editor, KEY.Key_Return)
    assert mark.display_text() == "5cm"
    window.inspector.edit.click()
    amount = canvas.measure_fields[0]
    amount.setText("2")
    canvas.fill_templates(menu)
    next(action for action in menu.actions() if action.text() == custom).trigger()
    assert canvas.editor.text() == "Length: 2cm / 0.79in（约）"
    amount.setText("3")
    assert canvas.editor.text() == "Length: 3cm / 1.18in（约）"
    amount.setText("5")
    QTest.keyClick(canvas.editor, KEY.Key_Return)
    assert mark.display_text() == custom
    window.inspector.mark_colors["#306ed9"].click()
    assert mark.style.color == "#306ed9"
    panel = window.inspector
    assert panel.line_controls.isVisible() and panel.text_controls.isVisible()
    panel.line_colors["#d74747"].click()
    panel.line_thickness[9].click()
    assert mark.style.line == 9
    panel.line_width.setValue(11)
    wheel(QApplication.instance(), panel.line_width, panel.line_width.rect().center(), 120, Qt.KeyboardModifier.NoModifier)
    assert mark.style.line == 11
    choose_combo(panel.line_pattern, "dash")
    assert mark.style.pattern == "dash"
    choose_combo(panel.line_pattern, "dashdot")
    for ending in ("plain", "end", "both", "ticks"):
        choose_combo(panel.line_ending, ending)
        assert mark.style.ending == ending
    assert (mark.style.color, mark.style.line_color, mark.style.line, mark.style.pattern) == ("#306ed9", "#d74747", 11, "dashdot")
    assert window.styles["measure"].size == round(mark.style.size * mark.font_scale)
    QTest.keyClick(canvas, KEY.Key_D)
    drag(viewport, point(window, second, .14, .49), point(window, second, .68, .51))
    draft = canvas.editor_state[1]
    assert (draft.style.color, draft.style.line_color, draft.style.line, draft.style.pattern, draft.style.ending) == (
        "#306ed9", "#d74747", 11, "dashdot", "both")
    assert mark.style.ending == "ticks"
    canvas.cancel_inline()

    QTest.keyClick(canvas, KEY.Key_T)
    QTest.mouseClick(viewport, LEFT, pos=point(window, first, .50, .78))
    QTest.keyClicks(canvas.editor, "Size Guide d t v")
    assert canvas.tool == "text"
    canvas.editor.setText("商品尺寸 · Size Guide")
    QTest.keyClick(canvas.editor, KEY.Key_Return)
    assert len(first.marks) == 2 and first.marks[1].text.startswith("商品尺寸")
    assert panel.text_controls.isVisible() and panel.mark_font.isVisible()
    assert panel.line_controls.isHidden() and panel.align_label.isHidden()
    choose_combo(panel.mark_font, "Segoe UI")
    assert first.marks[1].style.font == "Segoe UI" and mark.style.font == "Microsoft YaHei UI"
    QTest.keyClick(canvas, KEY.Key_C, CTRL)
    window.pick_board(second.id)
    QTest.keyClick(canvas, KEY.Key_V, CTRL)
    assert len(second.marks) == 1 and second.marks[0].id != first.marks[1].id
    QTest.keyClick(canvas, KEY.Key_Delete)
    assert not second.marks
    QTest.keyClick(canvas, KEY.Key_Z, CTRL)
    assert len(window.project.boards[1].marks) == 1
    QTest.keyClick(canvas, KEY.Key_Y, CTRL)
    assert not window.project.boards[1].marks
    result["checks"].append("逐一拖动四角及缩小，字号独立变化，端点与图片像素位置固定，文字和两个端点分别可拖动")
    result["checks"].append("双击改字、5 cm 自动换算 1.97 in、独立选择源/目标单位、小数位、文案及模板")
    result["checks"].append("标注复制粘贴、删除、撤销重做及输入时快捷键隔离")
    result["checks"].append("文字随线平行居中与手动编辑；新尺寸用双箭头，旧端点样式留存；两种标注共用文字与字体设置")
    return window.project.boards[:3]


def cutout_test(app, window, board, result):
    window.set_selection({board.id})
    window.pick_board(board.id)
    original = Path(board.source).read_bytes()
    window.inspector.backgrounds["transparent"].click()
    start = time.perf_counter()
    window.inspector.cut.click()
    assert window.cutouts.active and not window.export_button.isEnabled()
    progress = window.inspector.cut_progress
    assert progress.isVisible() and progress.maximum() == 0 and progress.minimum() == 0
    wait_until(app, lambda: not window.cutouts.active, "离线抠图未完成", limit=75)
    assert window.inspector.cut_progress_row.isHidden()
    assert board.mask and Path(board.mask).is_file(), window.hint.toolTip()
    result["ms"]["cutout_first_image"] = round((time.perf_counter() - start) * 1000, 1)
    wait_until(app, lambda: bool(window.picture(board.source, 480, board.mask)), "遮罩预览未加载")
    image = window.picture(board.source, 480, board.mask).image
    source = read_picture(board.source, 480).image
    assert image.pixelColor(9, 9).alpha() < 5
    mid = (image.width() // 2, image.height() // 2)
    assert image.pixelColor(*mid) == source.pixelColor(*mid)
    window.inspector.compare.click()
    assert window.canvas.original and window.canvas.mask_for(window.canvas.cells[board.id]) == ""
    window.inspector.compare.click()
    assert not window.canvas.original and window.canvas.mask_for(window.canvas.cells[board.id]) == board.mask
    mask = board.mask
    canvas = window.canvas
    window.inspector.repairs["erase_mask"].click()
    wait_until(app, lambda: bool(window.picture(board.source, 480)), "修补用的原图预览未加载")
    center = point(window, board, .5, .5)
    QTest.mouseClick(canvas.viewport(), LEFT, pos=center)
    assert board.mask != mask and render_full(board).pixelColor(670, 892).alpha() < 5
    erased = board.mask
    window.inspector.repairs["restore_mask"].click()
    QTest.mouseClick(canvas.viewport(), LEFT, pos=center)
    assert board.mask != erased and render_full(board).pixelColor(670, 892).alpha() >= 250
    window.undo(-1)
    board = window.current_board()
    assert board.mask == erased
    window.undo(-1)
    board = window.current_board()
    assert board.mask == mask
    result["checks"].append("画板上的遮罩擦除、恢复、撤销及高清重新渲染")
    window.inspector.restore.click()
    assert not board.mask
    window.undo(-1)
    board = window.current_board()
    assert board.mask == mask and Path(board.source).read_bytes() == original
    window.inspector.backgrounds["#000000"].click()
    assert render_full(board).pixelColor(10, 10).getRgb() == (0, 0, 0, 255)
    window.inspector.backgrounds["#ffffff"].click()
    assert render_full(board).pixelColor(10, 10).getRgb() == (255, 255, 255, 255)
    window.set_background("#adbaca")
    assert render_full(board).pixelColor(10, 10).name() == "#adbaca"
    window.inspector.backgrounds["transparent"].click()
    assert render_full(board).pixelColor(10, 10).alpha() == 0
    result["checks"].append("本地模型推理、主体颜色保持、透明遮罩、黑白背景、前后对比及撤销抠图")
    return board


def existing_mask_test(window, board, root, result):
    assert window.cutouts is None and not hasattr(window.inspector, "cut_mode")
    assert not any("抠图" in text for lesson in window.tours.lessons.values() for text in lesson)
    window.set_selection({board.id})
    with Image.open(board.source) as photo:
        width, height = photo.size
    alpha = Image.new("L", (width, height))
    ImageDraw.Draw(alpha).rectangle((width // 4, height // 4, width * 3 // 4, height * 3 // 4), fill=255)
    mask = root / "既有项目蒙版.png"
    alpha.save(mask)
    board.mask = str(mask)
    window.inspector.backgrounds["#000000"].click()
    assert render_full(board).pixelColor(10, 10).getRgb() == (0, 0, 0, 255)
    window.inspector.backgrounds["transparent"].click()
    assert render_full(board).pixelColor(10, 10).alpha() == 0
    result["checks"].append("无抠图版隐藏抠图工具和教程，保留画布背景及既有项目蒙版")
    return board


def gui_test(app, root, result, screenshot):
    original_folder = root / "inputs"
    mixed = create_sources(original_folder)
    window = Window(root / "data")
    window.tours.set_automatic(False)
    window.clipboard = TestClipboard()
    font = QFont("Microsoft YaHei UI")
    font.setPixelSize(15)
    assert QRawFont.fromFont(font).supportsCharacter("图"), "系统简体中文字体不可用"
    window.set_theme("light")
    window.resize(1440, 900)
    window.show()
    window.activateWindow()
    canvas = window.canvas
    viewport = canvas.viewport()
    canvas.setFocus()
    QTest.qWait(70)
    assert window.project.layout.size == DEFAULT_SIZE
    assert window.project.layout.fit == "fill"
    assert all(button.height() >= 22 for button in window.inspector.mark_colors.values())
    mime = QMimeData()
    mime.setUrls([QUrl.fromLocalFile(str(original_folder))])
    drag_in = QDragEnterEvent(QPoint(250, 200), Qt.DropAction.CopyAction, mime, LEFT,
                              Qt.KeyboardModifier.NoModifier)
    app.sendEvent(window, drag_in)
    assert drag_in.isAccepted()
    dropped = QDropEvent(QPointF(250, 200), Qt.DropAction.CopyAction, mime, LEFT,
                         Qt.KeyboardModifier.NoModifier)
    start = time.perf_counter()
    app.sendEvent(window, dropped)
    wait_until(app, lambda: len(window.project.boards) == 128, "拖入文件夹后未得到 128 个画板")
    result["ms"]["folder_import_128"] = round((time.perf_counter() - start) * 1000, 1)
    assert all(board.layout.size == DEFAULT_SIZE for board in window.project.boards)
    assert window.project.ratio == DEFAULT_RATIO and window.inspector.ratio.currentData() == DEFAULT_RATIO
    assert window.inspector.custom_size.isHidden() and 4 <= len(canvas.rows[0]) <= 5
    first, second, third = window.project.boards[:3]
    wait_until(app, lambda: bool(window.picture(first.source, 480)) and not window.preview_running,
               "初次显示未解码完毕")
    result["ms"]["initial_visible_previews"] = round((time.perf_counter() - start) * 1000, 1)
    result["initial_decoded"] = len(window.preview_cache.items)
    assert 0 < result["initial_decoded"] < 128

    drag(viewport, point(window, first, .45, .46), point(window, first, .68, .6))
    assert first.pose.x > .64 and first.pose.y > .56 and second.pose.x == .5
    before = first.pose.x, first.pose.y, first.pose.zoom
    start = time.perf_counter()
    choose_combo(window.inspector.ratio, "1:1")
    app.processEvents()
    result["ms"]["batch_resize_128"] = round((time.perf_counter() - start) * 1000, 1)
    assert all(board.layout.size == (1600, 1600) for board in window.project.boards)
    choose_combo(window.inspector.ratio, "3:4")
    assert window.project.ratio == "3:4" and window.inspector.custom_size.isHidden()
    choose_combo(window.inspector.ratio, "custom")
    assert not window.inspector.custom_size.isHidden()
    window.inspector.width.setValue(DEFAULT_SIZE[0])
    window.inspector.height.setValue(DEFAULT_SIZE[1])
    assert all(board.layout.size == DEFAULT_SIZE for board in window.project.boards)
    assert window.project.ratio == "custom"
    assert (first.pose.x, first.pose.y, first.pose.zoom) == before
    result["checks"].append("128 张文件夹拖入、可见区解码、自定义尺寸与比例批量实时更新，保留拖动构图")

    zoom = canvas.zoom
    for target in (window.inspector.width, window.zoom_slider):
        wheel(app, target, target.rect().center(), -120, Qt.KeyboardModifier.NoModifier)
    assert canvas.zoom == zoom and window.project.ratio == "custom"
    assert window.inspector.width.value() == DEFAULT_SIZE[0]
    for modifier in (ALT, CTRL):
        wheel(app, viewport, point(window, first, .5, .5), -120, modifier)
        assert (first.pose.x, first.pose.y, first.pose.zoom) == before and canvas.zoom == zoom
    assert canvas.verticalScrollBar().value() > 0
    canvas.verticalScrollBar().setValue(0)
    window.pick_board(first.id)
    origin = window.history.index
    for _ in range(2):
        wheel(app, viewport, point(window, first, .5, .5), 120, Qt.KeyboardModifier.NoModifier)
    assert abs(first.pose.zoom - before[2] * 1.21) < .001 and canvas.zoom == zoom and second.pose.zoom == 1
    assert window.inspector.photo_zoom.text() == "121%" and window.history.index == origin + 1
    window.undo(-1)
    first, second, third = window.project.boards[:3]
    assert (first.pose.x, first.pose.y, first.pose.zoom) == before
    wheel(app, viewport, QPoint(5, 22), -120, Qt.KeyboardModifier.NoModifier)
    assert canvas.verticalScrollBar().value() > 0
    canvas.verticalScrollBar().setValue(0)
    window.zoom_slider.setValue(125)
    assert canvas.zoom == 125
    window.zoom_label.click()
    assert canvas.zoom == 100

    window.inspector.photo_actions[0].click()
    assert first.pose.angle == 270
    left = render_full(first)
    window.inspector.photo_actions[2].click()
    mirror = render_full(first)
    assert first.pose.flip_y and left != mirror
    window.inspector.photo_actions[3].click()
    assert first.pose.flip_x
    window.inspector.photo_actions[1].click()
    assert first.pose.angle == 0
    window.inspector.photo_actions[4].click()
    window.inspector.photo_actions[5].click()
    assert first.pose.x == first.pose.y == .5 and second.pose.angle == 0
    window.inspector.photo_actions[6].click()
    assert not first.pose.manual()
    result["checks"].append("选中图内滚轮仅改变该图缩放，连续两次可一起撤销，画板尺寸和工作区缩放保持")
    result["checks"].append("左右 90° 旋转、水平垂直翻转、有像素变化的翻转、高宽分别居中及恢复构图")

    first, second, third = annotation_test(window, first, second, result, screenshot.with_stem(screenshot.stem + "-units"))
    QTest.keyClick(canvas, KEY.Key_V)
    scroll = canvas.verticalScrollBar()
    scroll.setValue(14)
    assert window.focus_toolbar.isHidden()
    QTest.mouseDClick(viewport, LEFT, pos=point(window, first, .88, .21))
    assert canvas.focus_id == first.id and len(canvas.cells) == 1
    assert window.focus_button.isVisible()
    assert window.focus_toolbar.mapToGlobal(QPoint()).y() < canvas.mapToGlobal(QPoint()).y()
    QTest.mouseClick(window.focus_button, LEFT)
    assert window.focus_toolbar.isHidden() and len(canvas.cells) == 128 and scroll.value() == 14
    QTest.mouseDClick(viewport, LEFT, pos=point(window, first, .88, .21))
    assert canvas.focus_id == first.id
    QTest.keyClick(canvas, KEY.Key_Escape)
    assert canvas.focus_id is None and len(canvas.cells) == 128 and scroll.value() == 14
    scroll.setValue(0)
    window.pick_board(third.id)
    window.set_board_status("adjust")
    window.status_filters["adjust"].trigger()
    assert list(canvas.cells) == [third.id]
    window.status_filters["all"].trigger()
    drag(viewport, point(window, first, .55, -.04), point(window, second, .5, -.04))
    assert window.project.boards[1].id == first.id
    QTest.keyClick(canvas, KEY.Key_A, CTRL)
    assert len(window.selection) == 128
    first_id = first.id
    third = (cutout_test(app, window, third, result) if window.cutout_enabled
             else existing_mask_test(window, third, root, result))
    first = next(board for board in window.project.boards if board.id == first_id)
    window.set_selection({first.id})
    window.pick_mark(first.marks[0].id)
    result["checks"].append("双击放大、顶部按钮与 Esc 返回总览并恢复滚动位置、状态筛选、拖标题排序及全选")

    for path in mixed.iterdir():
        picture = read_picture(str(path))
        assert not picture.image.isNull()
    assert read_picture(str(mixed / "方向.jpg")).size == (80, 120)
    pasted = QImage(115, 81, QImage.Format.Format_ARGB32)
    pasted.fill(Qt.GlobalColor.green)
    window.clipboard.setImage(pasted)
    QTest.keyClick(canvas, KEY.Key_V, CTRL)
    wait_until(app, lambda: len(window.project.boards) == 129, "剪贴板图片未生成画板")
    result["checks"].append("JPG/JPEG、PNG、WebP、BMP 和 EXIF 方向，Ctrl+V 原生剪贴板图片")

    app.processEvents()
    assert window.grab().save(str(screenshot))
    window.set_theme("dark")
    QTest.qWait(50)
    assert window.grab().save(str(screenshot.with_stem(screenshot.stem + "-dark")))
    window.set_theme("light")
    canvas.viewport().setFocus()
    scroll = canvas.verticalScrollBar()
    start = time.perf_counter()
    for ratio in (0.25, .5, .75, 1, .5, 0):
        scroll.setValue(int(scroll.maximum() * ratio))
        app.processEvents()
        QTest.qWait(10)
    result["ms"]["scroll_6_positions"] = round((time.perf_counter() - start) * 1000, 1)

    saved = root / "样例.imageflow"
    assert window.save_to(saved)
    assert Project.restore(saved.read_bytes()).snapshot() == window.project.snapshot()
    window.set_background("#f4f4f4")
    wait_until(app, window.recovery.exists, "自动保存未写入")
    recovered = Window(window.data_root)
    assert recovered.dirty and recovered.project.snapshot() == window.project.snapshot()
    assert recovered.styles["measure"].color == "#306ed9"
    assert any(template.startswith("Length:") for template in recovered.templates)
    assert any(item.mask == third.mask for item in recovered.project.boards)
    recovered.dirty = False
    recovered.close()
    assert window.save_to(saved)
    result["checks"].append("项目保存与重新解析、自动恢复、标注样式和浅深主题")

    heartbeat = []
    pulse = QTimer(interval=16)
    pulse.timeout.connect(lambda: heartbeat.append(time.perf_counter()))
    pulse.start()
    out = root / "商品输出"
    start = time.perf_counter()
    window.start_export("all", ExportOptions(str(out), naming="number", prefix="shein-"), interactive=False)
    wait_until(app, lambda: window.last_export is not None, "后台批量导出超时", limit=160)
    pulse.stop()
    report, error = window.last_export
    result["ms"]["background_export_129_jpg"] = round((time.perf_counter() - start) * 1000, 1)
    result["ms"]["max_export_ui_heartbeat_gap"] = round(
        max((b - a for a, b in zip(heartbeat, heartbeat[1:])), default=0) * 1000, 1)
    assert not error and not report.errors and len(report.completed) == 129, (error, report)
    assert len(heartbeat) > 20
    for path, size, _ in report.completed:
        with Image.open(path) as image:
            assert image.format == "JPEG" and image.size == DEFAULT_SIZE
        assert 0 < size <= BYTE_LIMIT and Path(path).stat().st_size == size
    result["checks"].append("后台导出 129 张高清 JPG，逐张校验格式、精确像素尺寸、3 MB 和文件大小")

    def export_single(format_name, scope):
        destination = root / format_name
        window.start_export(scope, ExportOptions(str(destination), format=format_name), interactive=False)
        wait_until(app, lambda: window.last_export is not None, "单张导出超时")
        report, error = window.last_export
        assert not error and not report.errors and len(report.completed) == 1
        return Path(report.completed[0][0])

    window.set_selection({first.id})
    preview = window.picture(first.source, 480)
    assert max(preview.image.width(), preview.image.height()) <= 480
    png = export_single("PNG", "selected")
    webp = export_single("WebP", "current")
    with Image.open(png) as lossless, Image.open(webp) as compressed:
        assert lossless.size == compressed.size == DEFAULT_SIZE
        start, end = placed_points(first, first.marks[0])
        x, y = ((start + end) / 2).toTuple()
        region = lossless.crop((int(x - 50), int(y - 30), int(x + 51), int(y + 31)))
        assert any(color[:3] == (215, 71, 71) for color in region.getdata())
    window.set_selection({third.id})
    transparent = export_single("PNG", "selected")
    with Image.open(transparent) as image:
        assert image.getpixel((10, 10))[3] == 0 and image.getpixel((670, 880))[3] == 255
    result["checks"].append("按选中或当前画板导出 PNG/WebP，验证遮罩透明度与独立颜色的标注线")
    window.close()
    app.processEvents()
    result["preview_cache_mib"] = round(window.preview_cache.bytes / 1024 ** 2, 1)


def encoder_test(root, result):
    legacy = Project(boards=[Board("example.jpg", Layout(), marks=[Mark(text="5cm")])])
    # v1 data has no literal, transform, ratio or mask fields.
    payload = json.loads(legacy.snapshot())
    payload["version"] = 1
    del payload["ratio"]
    del payload["boards"][0]["mask"]
    marker = payload["boards"][0]["marks"][0]
    for name in ("literal", "scale_x", "scale_y", "offset_x", "offset_y", "text_position", "text_scale", "measurement"):
        del marker[name]
    loaded = Project.restore(json.dumps(payload).encode()).boards[0]
    assert loaded.marks[0].display_text() == "5 cm / 1.97 in" and not loaded.mask
    result["checks"].append("兼容旧项目的尺寸、标注文案和构图")
    options = ExportOptions(quality=100)
    noise = Image.effect_noise((2200, 2200), 90).convert("RGBA")
    data, quality = encode(noise, options)
    assert 0 < len(data) <= BYTE_LIMIT and quality < 100
    del noise
    noisy_png = Image.frombytes("RGB", (1200, 1200), __import__("os").urandom(1200 * 1200 * 3))
    try:
        encode(noisy_png, ExportOptions(format="PNG"))
    except ValueError as exc:
        assert "3 MB" in str(exc)
    else:
        raise AssertionError("PNG 超限时未报错")
    source = root / "原图.jpg"
    Image.new("RGB", (122, 122), "#334455").save(source)
    original = source.read_bytes()
    board = Board(str(source), Layout(250, 300))
    report = export_batch([board], [str(source)], ExportOptions(str(root), collision="replace"),
                          Event(), lambda *args: None)
    assert len(report.completed) == 1 and Path(report.completed[0][0]) != source
    assert source.read_bytes() == original
    result["checks"].append("高噪声 JPEG 自适应质量、PNG 超限明确失败、原图路径碰撞保护")


def oven_scene_test(root, result):
    filename = os.environ.get("IMAGEFLOW_QA_OVEN")
    if not filename:
        return
    from .cutout import create_mask, session
    from .subject import evidence_network

    started = time.perf_counter()
    mask_file = create_mask(filename, root / "oven-masks")
    try:
        with Image.open(mask_file) as mask:
            mask = mask.resize((268, 335), Image.Resampling.BILINEAR)
            products = ((82, 116), (131, 122), (72, 142), (107, 150), (153, 176), (206, 144))
            background = ((23, 55), (243, 68), (226, 215), (128, 250), (235, 162), (40, 150))
            def sample(probes):
                return [round(ImageStat.Stat(mask.crop((x-2, y-2, x+3, y+3))).mean[0] / 255, 3)
                        for x, y in probes]
            retained, removed = sample(products), sample(background)
            assert min(retained) > .90 and max(removed) < .10, (retained, removed)
            result["oven_screenshot"] = {"product_alpha": retained, "background_alpha": removed}
    finally:
        session.cache_clear()
        evidence_network.cache_clear()
    result["ms"]["oven_cutout"] = round((time.perf_counter() - started) * 1000, 1)
    result["checks"].append("第三张截图中的烤箱实拍区域：六处产品采样保留，六处炉壁与金属架采样去除")


def supplied_images_test(app, root, result):
    catalog = os.environ.get("IMAGEFLOW_QA_CATALOG")
    hand = os.environ.get("IMAGEFLOW_QA_HAND")
    if not catalog or not hand:
        return
    from .cutout import process_mask, session
    from .subject import evidence_network

    start = time.perf_counter()
    folder = root / "actual-masks"

    def measure(source, mode, outcome, retained, removed):
        decision = process_mask(source, folder, mode)
        assert decision.outcome == outcome
        with Image.open(source) as image, Image.open(decision.mask) as matte:
            matte = matte.resize(image.size, Image.Resampling.BILINEAR)
            keep = [matte.getpixel(pos) for pos in retained]
            drop = [matte.getpixel(pos) for pos in removed]
        assert min(keep) >= 230 and max(drop) <= 15, (mode, keep, drop)
        return {"mode": mode, "outcome": outcome, "retained_alpha": keep, "removed_alpha": drop}

    photos = {}
    try:
        photos["catalog"] = measure(catalog, "product", "product", [(404, 394), (287, 357), (363, 543)],
                                    [(415, 84), (405, 821), (300, 875)])
        retained = [(555, 61), (691, 141), (710, 231), (55, 686), (215, 430),
                    (442, 177), (494, 400), (350, 465), (273, 639)]
        removed = [(716, 713), (30, 30), (637, 659)]
        photos["hand_smart"] = measure(hand, "smart", "people", retained, removed)
        photos["hand_people"] = measure(hand, "people", "people", retained, removed)
        window = Window(root / "actual-ui")
        window.tours.set_automatic(False)
        board = Board(hand, Layout(background="transparent"))
        mark = Mark(kind="text", text="Size Guide", x=.5, y=.7, literal=True)
        board.marks.append(mark)
        window.add_boards([board])
        window.set_cutout_mode("product")
        window.start_cutout()
        wait_until(app, lambda: not window.cutouts.active, "手持实图的严格模式未完成", limit=75)
        assert not board.mask and board.status == "adjust" and board.marks == [mark]
        assert "保留原图并待调整" in window.hint.text() and "损伤商品" in window.hint.toolTip()
        window.undo(-1)
        assert window.project.boards[0].status == "new"
        window.dirty = False
        window.close()
        photos["hand_product"] = {"mode": "product", "outcome": "review", "source_preserved": True}
    finally:
        session.cache_clear()
        evidence_network.cache_clear()
    result["supplied_photos"] = photos
    result["ms"]["supplied_photos"] = round((time.perf_counter() - start) * 1000, 1)
    result["checks"].append("用户原图：发夹内嵌 peach 与花纹保留，图外标题与页脚去除；手持图完整保留手与商品，严格模式待调整保护")


def icon_test(result):
    content = (RESOURCES / "app.ico").read_bytes()
    _, kind, count = struct.unpack_from("<HHH", content)
    assert kind == 1 and count > 0
    frames = set()
    for entry in range(count):
        size, offset = struct.unpack_from("<II", content, 6 + entry * 16 + 8)
        frames.add(content[offset:offset + size])
    with Image.open(RESOURCES / "app.ico") as icon:
        assert len(icon.ico.sizes()) == count
        assert {(16, 16), (32, 32), (48, 48), (256, 256)} <= icon.ico.sizes()
        for width, height in icon.ico.sizes():
            alpha = icon.ico.getimage((width, height)).convert("RGBA").getchannel("A")
            corners = ((0, 0), (width-1, 0), (0, height-1), (width-1, height-1))
            assert max(alpha.getpixel(point) for point in corners) <= 3
            assert alpha.getpixel((width//2, height//2)) >= 254
    if result["frozen"]:
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetModuleHandleW.restype = wintypes.HMODULE
        module = kernel.GetModuleHandleW(None)
        callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMODULE, ctypes.c_void_p,
                                           ctypes.c_void_p, ctypes.c_ssize_t)
        kernel.EnumResourceNamesW.argtypes = (wintypes.HMODULE, ctypes.c_void_p, callback_type, ctypes.c_ssize_t)
        kernel.FindResourceW.argtypes = (wintypes.HMODULE, ctypes.c_void_p, ctypes.c_void_p)
        kernel.FindResourceW.restype = wintypes.HRSRC
        kernel.SizeofResource.argtypes = (wintypes.HMODULE, wintypes.HRSRC)
        kernel.LoadResource.argtypes = (wintypes.HMODULE, wintypes.HRSRC)
        kernel.LoadResource.restype = wintypes.HGLOBAL
        kernel.LockResource.argtypes = (wintypes.HGLOBAL,)
        kernel.LockResource.restype = ctypes.c_void_p
        embedded = set()

        @callback_type
        def read_icon(instance, kind, name, _parameter):
            resource = kernel.FindResourceW(instance, name, kind)
            embedded.add(ctypes.string_at(kernel.LockResource(kernel.LoadResource(instance, resource)),
                                          kernel.SizeofResource(instance, resource)))
            return True

        assert kernel.EnumResourceNamesW(module, 3, read_icon, 0)
        assert frames <= embedded, "EXE 内嵌图标与 Qt 窗口图标的 ICO 内容不一致"
    result["checks"].append(f"原始 ICO 的 {count} 档尺寸均保留透明外角与不透明主体" +
                            ("，逐档核对 EXE 内嵌资源" if result["frozen"] else ""))


def arrow_style_test(result):
    board = Board("", Layout())
    mark = Mark(x=.2, y=.4, x2=.8, y2=.4)
    mark.style.outline = 0
    mark.style.ending = "end"
    start, end = placed_points(board, mark)
    left, right, center = round(start.x()), round(end.x()), round(end.y())

    def render():
        image = QImage(*board.layout.size, QImage.Format.Format_ARGB32_Premultiplied)
        image.fill(Qt.GlobalColor.transparent)
        with QPainter(image) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            paint_mark(painter, board, mark)
        return image

    widths = (2, 5, 9, 17)
    spans = []
    for width in widths:
        mark.style.line = width
        image = render()
        extent = [y for y in range(center - 65, center + 66)
                  if any(image.pixelColor(x, y).alpha() > 128 for x in range(right - 90, right + 1))]
        spans.append(max(extent) - min(extent) + 1)
        if width == 5:
            assert image.pixelColor(right - 23, center - 7).alpha() == 0, "箭头应为开放线条"
            assert image.pixelColor(right, center).alpha() > 200
    assert all(a < b for a, b in zip(spans, spans[1:])) and spans[1] >= 30
    mark.style.ending = "both"
    mark.style.pattern = "dash"
    image = render()
    assert image.pixelColor(left, center).alpha() > 200 and image.pixelColor(right, center).alpha() > 200
    result["arrow_height_px"] = dict(zip(widths, spans))
    result["checks"].append("开放式箭头默认大于线条，随 2/5/9/17 px 线宽逐级增大，双向虚线的箭头尖端连续")


def cutout_process_test(app, root, result):
    supplied = os.environ.get("IMAGEFLOW_QA_CUTOUT_REPRO")
    source = Path(supplied) if supplied else root / "inputs" / "商品-002.jpg"
    original = source.read_bytes()
    board = Board(str(source), Layout())
    window = Window(root / "responsive-cutout")
    job = window.cutouts
    window.tours.set_automatic(False)
    window.show()
    window.project.boards.append(board)
    window.sync(True)
    window.set_selection({board.id})
    frames, updates = [], []
    heartbeat = QTimer(interval=100)
    heartbeat.timeout.connect(lambda: frames.append(time.perf_counter()))
    job.progress.connect(lambda completed, total, stage: updates.append((completed, total, stage)))
    try:
        window.inspector.cut.click()
        wait_until(app, lambda: (0, 1, "加载本地模型") in updates,
                   "未进入未缓存模型的加载阶段", limit=35)
        clock = time.perf_counter()
        window.inspector.cut.click()
        wait_until(app, lambda: not job.active, "停止抠图后进程未退出", limit=3)
        result["ms"]["stop_during_model_load"] = round((time.perf_counter() - clock) * 1000, 1)
        assert not board.mask and window.export_button.isEnabled()
        assert window.inspector.cut_progress_row.isHidden() and "已停止" in window.hint.text()

        updates.clear()
        start = time.perf_counter()
        frames.append(start)
        heartbeat.start()
        window.inspector.cut.click()
        wait_until(app, lambda: (0, 1, "加载本地模型") in updates,
                   "停止后无法重新加载模型", limit=35)
        window.inspector.photo_actions[0].click()
        assert board.pose.angle == 270 and job.active
        wait_until(app, lambda: not job.active, "重新抠图未完成", limit=75)
        frames.append(time.perf_counter())
        heartbeat.stop()
        longest_gap = max(b - a for a, b in zip(frames, frames[1:]))
        assert longest_gap < 1.5, f"抠图期间界面心跳最大间隔 {longest_gap:.2f} 秒"
        assert board.mask and Path(board.mask).is_file(), window.hint.toolTip()
        assert (1, 1, "") in updates and source.read_bytes() == original
        result["ms"]["cutout_ui_longest_gap"] = round(longest_gap * 1000, 1)
        result["ms"]["cutout_after_stop"] = round((frames[-1] - start) * 1000, 1)
        result["cutout_responsiveness_input"] = "reported_jpg" if supplied else "local_fixture"

        cold_path = root / f"待抠图实测{source.suffix}"
        shutil.copyfile(source, cold_path)
        cached, cold = Board(str(source), Layout()), Board(str(cold_path), Layout())
        window.project.boards.extend([cached, cold])
        window.sync(True)
        window.set_selection({cached.id, cold.id})
        updates.clear()
        window.inspector.cut.click()
        wait_until(app, lambda: (1, 2, "加载本地模型") in updates,
                   "未按实际完成的张数更新批量抠图进度", limit=35)
        assert (1, 2, "") in updates and window.inspector.cut_progress.value() == 1
        job.watchdog.setInterval(100)
        wait_until(app, lambda: not job.active, "抠图超时未释放界面", limit=3)
        assert cached.mask == board.mask and not cold.mask and cold.status == "adjust"
        assert window.export_button.isEnabled() and "长时间没有进展" in window.hint.text()
        assert source.read_bytes() == original == cold_path.read_bytes()
        result["checks"].append("本地模型加载期间界面可旋转图片，停止立即退出，重新抠图成功，原图内容一致")
        result["checks"].append("批量抠图按完成张数更新，超时保留已完成遮罩，当前图片标记待调整")
    finally:
        heartbeat.stop()
        window.dirty = False
        window.close()


def artwork_typography_test(app, result):
    def shapes():
        text_shape.cache_clear()
        return [tuple((point.x(), point.y()) for point in text_shape(
            "尺码 Size 128 / 5英寸", family, 46, False).toFillPolygon())
                for family in ("Microsoft YaHei UI", "Segoe UI", "Arial")]

    app.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.GeneralFont))
    original = shapes()
    install_typography(app)
    assert original == shapes()
    result["checks"].append("界面字体优化前后，既有中英混排画板文字的字形路径一致")


def run(app, filename):
    report_path = Path(filename).resolve()
    lite = app.property("cutoutEnabled") is False
    result = {"os": sys.getwindowsversion().build, "frozen": bool(getattr(sys, "frozen", False)),
              "edition": "no-cutout" if lite else "full",
              "qt_platform": app.platformName(), "checks": [], "ms": {}}
    try:
        result["desktop"] = verification_desktop()
        packaged_features(lite, result)
        icon_test(result)
        arrow_style_test(result)
        artwork_typography_test(app, result)
        with tempfile.TemporaryDirectory(prefix="ImageFlow-test-") as directory:
            root = Path(directory)
            restored_caption_test(root, result)
            photo_rotation_test(root, result)
            gui_test(app, root, result, report_path.with_name(report_path.stem + "-workspace.png"))
            encoder_test(root, result)
            if not lite:
                cutout_process_test(app, root, result)
                oven_scene_test(root, result)
                supplied_images_test(app, root, result)
        result["ok"] = True
    except Exception:
        result["ok"] = False
        result["error"] = traceback.format_exc()
    result["process_peak_working_set_mib"] = memory_peak_mb()
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0 if result["ok"] else 1
