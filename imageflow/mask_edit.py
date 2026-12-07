"""Source-coordinate mask strokes for non-destructive local cutout repair."""
from pathlib import Path

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QPointF, QRectF, Qt
from PySide6.QtGui import QImage, QPainter, QPen

from .model import atomic_write
from .render import Picture, photo_geometry

REPAIR_TOOLS = ("erase_mask", "restore_mask")
BRUSH_RADIUS = 9


class MaskEdit:
    def __init__(self, board, picture, artboard_width, erase):
        initial = QImage(board.mask).convertToFormat(QImage.Format.Format_Grayscale8)
        if initial.isNull():
            raise ValueError("无法读取抠图遮罩。")
        initial.reinterpretAsFormat(QImage.Format.Format_Alpha8)
        self.mask = initial.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
        transform, self.photo = photo_geometry(board, picture.size)
        self.inverse, _ = transform.inverted()
        self.radius = max(1, BRUSH_RADIUS * board.layout.width / artboard_width * self.mask.width() / self.photo.width())
        self.erase = erase
        self.source = picture
        self.last = None
        self.preview = picture

    def stroke(self, position):
        local = self.inverse.map(position)
        point = QPointF((local.x() - self.photo.left()) / self.photo.width() * self.mask.width(),
                        (local.y() - self.photo.top()) / self.photo.height() * self.mask.height())
        with QPainter(self.mask) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            if self.erase:
                painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationOut)
            if self.last is None:
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(Qt.GlobalColor.white)
                painter.drawEllipse(point, self.radius, self.radius)
            else:
                painter.setPen(QPen(Qt.GlobalColor.white, 2 * self.radius, Qt.PenStyle.SolidLine,
                                    Qt.PenCapStyle.RoundCap))
                painter.drawLine(self.last, point)
        self.last = point
        image = self.source.image.convertToFormat(QImage.Format.Format_ARGB32_Premultiplied)
        with QPainter(image) as painter:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_DestinationIn)
            painter.drawImage(QRectF(image.rect()), self.mask)
        self.preview = Picture(image, self.source.size)

    def save(self, destination: Path):
        channel = self.mask.convertToFormat(QImage.Format.Format_Alpha8)
        channel.reinterpretAsFormat(QImage.Format.Format_Grayscale8)
        data = QByteArray()
        buffer = QBuffer(data)
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        if not channel.save(buffer, "PNG"):
            raise OSError("无法保存遮罩。")
        atomic_write(destination, bytes(data))
