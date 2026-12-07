"""Shared, pixel-coordinate renderer for the workspace and exported pictures."""
from __future__ import annotations

import math
import warnings
from dataclasses import dataclass
from functools import lru_cache
from threading import Lock

from PIL import Image, ImageChops, ImageOps
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QImage, QPainter, QPainterPath, QPen, QPolygonF, QTransform

from .model import Board, Mark, Pose

SOURCE_LIMIT = 48_000_000
Image.MAX_IMAGE_PIXELS = SOURCE_LIMIT
_decode_lock = Lock()
ORIENT_SWAP = (5, 6, 7, 8)


@dataclass
class Picture:
    image: QImage
    size: tuple[int, int]


def oriented_size(image):
    width, height = image.size
    return (height, width) if image.getexif().get(274, 1) in ORIENT_SWAP else (width, height)


def picture_size(path):
    """Read the dimensions used by the renderer without decoding the pixels."""
    try:
        with Image.open(path) as image:
            return oriented_size(image)
    except (OSError, ValueError, Image.DecompressionBombError, Image.DecompressionBombWarning):
        return None


def read_picture(path: str, preview: int = 0, mask: str = "") -> Picture:
    with _decode_lock:
        with warnings.catch_warnings():
            warnings.simplefilter("error", Image.DecompressionBombWarning)
            try:
                source = Image.open(path)
            except (Image.DecompressionBombError, Image.DecompressionBombWarning) as error:
                raise ValueError("原图超过 4800 万像素的安全上限。") from error
        with source:
            width, height = source.size
            size = oriented_size(source)
            if preview and source.format == "JPEG":
                ratio = min(1.0, preview / max(source.size))
                source.draft("RGB", (max(1, int(width * ratio)), max(1, int(height * ratio))))
            if preview:
                source.thumbnail((preview, preview), Image.Resampling.LANCZOS, reducing_gap=2.0)
            ImageOps.exif_transpose(source, in_place=True)
            rgba = source.convert("RGBA")
            if mask:
                with Image.open(mask) as matte:
                    alpha = matte.convert("L").resize(rgba.size, Image.Resampling.LANCZOS)
                rgba.putalpha(ImageChops.multiply(rgba.getchannel("A"), alpha))
            raw = rgba.tobytes()
            return Picture(QImage(raw, rgba.width, rgba.height, rgba.width * 4,
                                  QImage.Format.Format_RGBA8888).copy(), size)


def photo_geometry(board: Board, source_size: tuple[int, int], original=False):
    width, height = board.layout.size
    source_width, source_height = source_size
    pose = Pose() if original else board.pose
    fit = "contain" if original else board.layout.fit
    radians = math.radians(pose.angle)
    cosine, sine = abs(math.cos(radians)), abs(math.sin(radians))
    if fit == "fill":
        scale = max((width * cosine + height * sine) / source_width,
                    (width * sine + height * cosine) / source_height)
    else:
        scale = min(width / (source_width * cosine + source_height * sine),
                    height / (source_width * sine + source_height * cosine))
    image_width, image_height = source_width * scale * pose.zoom, source_height * scale * pose.zoom
    transform = QTransform()
    transform.translate(width * pose.x, height * pose.y)
    transform.rotate(pose.angle)
    transform.scale(-1 if pose.flip_x else 1, -1 if pose.flip_y else 1)
    rect = QRectF(-image_width / 2, -image_height / 2, image_width, image_height)
    return transform, rect


def points(board: Board, mark: Mark) -> tuple[QPointF, QPointF]:
    width, height = board.layout.size
    return QPointF(mark.x * width, mark.y * height), QPointF(mark.x2 * width, mark.y2 * height)


def label_anchor(board: Board, mark: Mark) -> QPointF:
    a, b = points(board, mark)
    if mark.kind == "text":
        return a
    dx, dy = b.x() - a.x(), b.y() - a.y()
    length = math.hypot(dx, dy) or 1
    if dx < 0 or (dx == 0 and dy < 0):
        dx, dy = -dx, -dy
    offset = mark.style.size * 0.72 + mark.style.line
    return ((a + b) / 2 + QPointF(dy * offset / length, -dx * offset / length)
            + QPointF(mark.label_x * board.layout.width, mark.label_y * board.layout.height))


@lru_cache(maxsize=768)
def text_shape(text: str, family: str, size: int, bold: bool) -> QPainterPath:
    font = QFont(family)
    font.setPixelSize(size)
    font.setBold(bold)
    metrics = QFontMetricsF(font)
    path = QPainterPath()
    for row, line in enumerate(text.split("\n")):
        path.addText(QPointF(-metrics.horizontalAdvance(line) / 2, row * metrics.lineSpacing()),
                     font, line)
    bounds = path.boundingRect()
    return path.translated(0, -bounds.center().y())


def placed_label_anchor(board: Board, mark: Mark) -> QPointF:
    if mark.kind == "measure" and mark.line_text_offset is not None:
        center, tangent, normal = line_coordinates(board, mark)
        along, across = mark.line_text_offset
        scale = min(board.layout.size)
        return center + tangent * (along * scale) + normal * (across * scale)
    if mark.text_position is not None:
        x, y = mark.text_position
        return QPointF(x * board.layout.width, y * board.layout.height)
    if mark.kind != "measure" or mark.label_x or mark.label_y:
        return mark_transform(board, mark).map(label_anchor(board, mark))
    start, end = placed_points(board, mark)
    angle = math.radians(reading_angle(start, end))
    offset = mark.style.size * mark.font_scale * .66 + mark.style.line / 2 + 7
    return (start + end) / 2 + QPointF(math.sin(angle) * offset, -math.cos(angle) * offset)


def mark_transform(board: Board, mark: Mark) -> QTransform:
    return QTransform(mark.scale_x, 0, 0, mark.scale_y,
                      mark.offset_x * board.layout.width, mark.offset_y * board.layout.height)


def placed_points(board: Board, mark: Mark):
    transform = mark_transform(board, mark)
    return tuple(transform.map(point) for point in points(board, mark))


def line_coordinates(board, mark):
    start, end = placed_points(board, mark)
    vector = end - start
    length = math.hypot(vector.x(), vector.y())
    tangent = vector / length if length else QPointF(1, 0)
    return (start + end) / 2, tangent, QPointF(-tangent.y(), tangent.x())


def line_label_offset(board, mark, anchor):
    center, tangent, normal = line_coordinates(board, mark)
    offset = (anchor - center) / min(board.layout.size)
    return QPointF.dotProduct(offset, tangent), QPointF.dotProduct(offset, normal)


def rotate_photo(board: Board, angle: float, source_size: tuple[int, int] | None):
    previous_angle = board.pose.angle
    if (angle - previous_angle) % 360 == 0:
        board.pose.angle = angle
        return
    old_width = photo_geometry(board, source_size)[1].width() if board.marks and source_size else 0
    board.pose.angle = angle
    if not board.marks:
        return
    scale = photo_geometry(board, source_size)[1].width() / old_width if old_width else 1
    width, height = board.layout.size
    pivot = QPointF(width * board.pose.x, height * board.pose.y)
    delta = angle - previous_angle
    # A quarter turn can change the fitted image scale on a rectangular artboard.
    change = QTransform()
    change.translate(pivot.x(), pivot.y())
    change.rotate(delta)
    change.scale(scale, scale)
    change.translate(-pivot.x(), -pivot.y())

    for mark in board.marks:
        anchor = change.map(placed_label_anchor(board, mark))
        if mark.kind == "measure":
            start, end = (change.map(point) for point in placed_points(board, mark))
            if delta % 180 == 90:
                mark.scale_x, mark.scale_y = mark.scale_y, mark.scale_x
            inverse, _ = mark_transform(board, mark).inverted()
            start, end = inverse.map(start), inverse.map(end)
            mark.x, mark.y = start.x() / width, start.y() / height
            mark.x2, mark.y2 = end.x() / width, end.y() / height
            following_line = mark.line_text_offset is not None or mark.text_position is not None
            mark.text_position = mark.line_text_offset = None
            if following_line or (placed_label_anchor(board, mark) - anchor).manhattanLength() > 1e-6:
                mark.line_text_offset = line_label_offset(board, mark, anchor)
        else:
            mark.text_position = (anchor.x() / width, anchor.y() / height)
        if mark.kind == "text" or mark.rotation is not None:
            mark.rotation = ((mark.rotation or 0) + delta + 180) % 360 - 180


def label_bounds(board: Board, mark: Mark) -> QRectF:
    transform, path = placed_label_geometry(board, mark)
    return transform.mapRect(padded_label(mark, path))


def reading_angle(start: QPointF, end: QPointF) -> float:
    delta = end - start
    angle = math.degrees(math.atan2(delta.y(), delta.x()))
    return (angle + 90) % 180 - 90


def label_rotation(board: Board, mark: Mark) -> float:
    if mark.rotation is not None:
        return mark.rotation
    return reading_angle(*placed_points(board, mark)) if mark.kind == "measure" else 0.0


def placed_label_geometry(board: Board, mark: Mark):
    path = text_shape(mark.display_text(), mark.style.font, mark.style.size, mark.style.bold)
    point = placed_label_anchor(board, mark)
    transform = QTransform()
    transform.translate(point.x(), point.y())
    transform.rotate(label_rotation(board, mark))
    scale = mark.font_scale
    transform.scale(scale, scale)
    return transform, path


def padded_label(mark: Mark, path: QPainterPath) -> QRectF:
    pad = max(4, mark.style.size * .16) if mark.style.plate != "transparent" else mark.style.outline
    return path.boundingRect().adjusted(-pad, -pad, pad, pad)


def pen(color: QColor, width: float) -> QPen:
    result = QPen(color)
    result.setWidthF(width)
    result.setCapStyle(Qt.PenCapStyle.RoundCap)
    result.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    return result


LINE_PATTERNS = {"solid": Qt.PenStyle.SolidLine, "dash": Qt.PenStyle.DashLine,
                 "dashdot": Qt.PenStyle.DashDotLine}


def shaft_pen(color, width, pattern, core_width):
    result = pen(color, width)
    style = LINE_PATTERNS.get(pattern, Qt.PenStyle.SolidLine)
    if style != Qt.PenStyle.SolidLine:
        result.setStyle(style)
        # Qt dash lengths are relative to pen width. Match the outline to the shaft.
        spacing = (4, 3) if pattern == "dash" else (4, 2.9, 1, 2.9)
        result.setDashPattern([float(value * core_width / width) for value in spacing])
    return result


def paint_mark(painter: QPainter, board: Board, mark: Mark):
    style = mark.style
    color, outline = QColor(style.color), QColor(style.stroke)
    if mark.kind == "measure":
        line_color, line_outline = QColor(style.line_color), QColor(style.line_stroke)
        painter.save()
        painter.setWorldTransform(mark_transform(board, mark), True)
        a, b = points(board, mark)
        distance = math.hypot(b.x() - a.x(), b.y() - a.y())
        if distance > 0.01:
            direction = (b - a) / distance
            normal = QPointF(-direction.y(), direction.x())
            tick_length = min(style.arrow, distance / 2)
            ticks = (a, b) if style.ending == "ticks" else ()
            arrows = ((a, direction), (b, -direction)) if style.ending == "both" else ()
            if style.ending == "end":
                arrows = ((b, -direction),)
            # Keep the open head legible at preview scale, with room between
            # the two heads on short double-ended measurements.
            head_length = min(max(22, style.arrow) + 3.2 * style.line,
                              distance * (.44 if len(arrows) == 2 else .65))
            wing = normal * head_length * .55
            heads = [QPolygonF([tip + inward * head_length + wing, tip, tip + inward * head_length - wing])
                     for tip, inward in arrows]
            layers = [(line_color, style.line)]
            if style.outline:
                layers.insert(0, (line_outline, style.line + 2 * style.outline))
            for ink, width in layers:
                painter.setPen(shaft_pen(ink, width, style.pattern, style.line))
                painter.drawLine(a, b)
                painter.setPen(pen(ink, width))
                for point in ticks:
                    painter.drawLine(point - normal * tick_length / 2, point + normal * tick_length / 2)
                for head in heads:
                    painter.drawPolyline(head)
                if style.pattern != "solid":
                    for tip, inward in arrows:
                        painter.drawLine(tip, tip + inward * min(head_length / 2, 3 * style.line))
        painter.restore()
    if not mark.text:
        return
    transform, shape = placed_label_geometry(board, mark)
    painter.save()
    painter.setWorldTransform(transform, True)
    if style.plate != "transparent":
        pad = max(4, style.size * .16)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(style.plate))
        painter.drawRoundedRect(shape.boundingRect().adjusted(-pad, -pad, pad, pad), pad / 2, pad / 2)
    if style.outline:
        painter.strokePath(shape, pen(outline, style.outline * 2))
    painter.fillPath(shape, color)
    painter.restore()


def paint_board(painter: QPainter, board: Board, picture: Picture | None,
                target: QRectF, original=False):
    painter.save()
    painter.setClipRect(target, Qt.ClipOperation.IntersectClip)
    painter.translate(target.topLeft())
    width, height = board.layout.size
    painter.scale(target.width() / width, target.height() / height)
    painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
    if not original and board.layout.background != "transparent":
        painter.fillRect(QRectF(0, 0, width, height), QColor(board.layout.background))
    if picture:
        transform, photo = photo_geometry(board, picture.size, original)
        painter.save()
        painter.setWorldTransform(transform, True)
        painter.drawImage(photo, picture.image)
        painter.restore()
    if not original:
        for mark in board.marks:
            paint_mark(painter, board, mark)
    painter.restore()


def render_full(board: Board) -> QImage:
    picture = read_picture(board.source, mask=board.mask)
    result = QImage(*board.layout.size, QImage.Format.Format_ARGB32_Premultiplied)
    if result.isNull():
        raise MemoryError("无法分配此尺寸的画板。")
    result.fill(Qt.GlobalColor.transparent)
    painter = QPainter(result)
    try:
        paint_board(painter, board, picture, QRectF(result.rect()))
    finally:
        painter.end()
    return result
