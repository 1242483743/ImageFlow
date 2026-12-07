"""Bounded background work and atomic file export."""
from __future__ import annotations

import io
import os
import re
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from threading import Event

from PIL import Image
from PySide6.QtCore import QObject, QRunnable, QThreadPool, Qt, Signal, Slot
from PySide6.QtGui import QImage

from .model import Board, atomic_write
from .render import Picture, render_full

BYTE_LIMIT = 3_000_000
CACHE_LIMIT = 64 * 1024 * 1024
OUTPUT_FORMATS = {"JPG": ".jpg", "PNG": ".png", "WebP": ".webp"}


class Job(QRunnable):
    def __init__(self, signals, ticket, operation, args):
        super().__init__()
        self.signals, self.ticket, self.operation, self.args = signals, ticket, operation, args

    def run(self):
        try:
            result = self.operation(*self.args)
        except Exception as error:
            self.signals.finished.emit(self.ticket, None, str(error))
        else:
            self.signals.finished.emit(self.ticket, result, "")


class Jobs(QObject):
    finished = Signal(object, object, str)
    progress = Signal(int, int, str)

    def __init__(self, threads, parent=None):
        super().__init__(parent)
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(threads)

    def submit(self, ticket, operation, *args):
        self.pool.start(Job(self, ticket, operation, args))


class PreviewCache:
    def __init__(self):
        self.items = OrderedDict()
        self.bytes = 0

    def get(self, key):
        if key in self.items:
            self.items.move_to_end(key)
            return self.items[key]
        return None

    def put(self, key, picture: Picture):
        if key in self.items:
            self.bytes -= self.items.pop(key).image.sizeInBytes()
        self.items[key] = picture
        self.bytes += picture.image.sizeInBytes()
        while self.bytes > CACHE_LIMIT and self.items:
            _, oldest = self.items.popitem(last=False)
            self.bytes -= oldest.image.sizeInBytes()

    def clear(self):
        self.items.clear()
        self.bytes = 0


@dataclass
class ExportOptions:
    folder: str = ""
    format: str = "JPG"
    quality: int = 90
    limit: bool = True
    naming: str = "original"
    prefix: str = ""
    suffix: str = ""
    collision: str = "rename"


@dataclass
class ExportReport:
    completed: list[tuple[str, int, int | None]]
    errors: list[str]
    skipped: int = 0
    cancelled: bool = False


def to_pillow(render: QImage) -> Image.Image:
    rgba = render.convertToFormat(QImage.Format.Format_RGBA8888)
    return Image.frombuffer("RGBA", (rgba.width(), rgba.height()), rgba.constBits(),
                            "raw", "RGBA", rgba.bytesPerLine(), 1).copy()


def encode(image: Image.Image, options: ExportOptions) -> tuple[bytes, int | None]:
    output_format = options.format
    if output_format == "JPG":
        white = Image.new("RGB", image.size, "white")
        white.paste(image, mask=image.getchannel("A"))
        image = white

    def compress(quality):
        buffer = io.BytesIO()
        if output_format == "PNG":
            image.save(buffer, "PNG", optimize=True)
        elif output_format == "JPG":
            image.save(buffer, "JPEG", quality=quality, optimize=True)
        else:
            image.save(buffer, "WEBP", quality=quality, method=4)
        return buffer.getvalue()

    quality = None if output_format == "PNG" else options.quality
    full = compress(quality)
    if not options.limit or len(full) <= BYTE_LIMIT:
        return full, quality
    if quality is None:
        raise ValueError("PNG 超过 3 MB，无法在当前尺寸内满足限制。")
    del full
    minimum = compress(1)
    if len(minimum) > BYTE_LIMIT:
        raise ValueError("最低压缩质量仍超过 3 MB，无法在当前尺寸内满足限制。")
    best, best_quality = minimum, 1
    low, high = 2, quality - 1
    while low <= high:
        middle = (low + high) // 2
        trial = compress(middle)
        if len(trial) <= BYTE_LIMIT:
            best, best_quality = trial, middle
            low = middle + 1
        else:
            high = middle - 1
    return best, best_quality


def safe_name(value: str) -> str:
    value = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip(" .")[:150].rstrip(" .")
    if value.split(".")[0].upper() in {"CON", "PRN", "AUX", "NUL",
                                       *("COM" + str(i) for i in range(1, 10)),
                                       *("LPT" + str(i) for i in range(1, 10))}:
        value = "_" + value
    return value or "图片"


def path_key(path: Path) -> str:
    return os.path.normcase(str(path.resolve()))


def write_export(folder, name, extension, data, collision, protected):
    number = 1
    while True:
        suffix = f" ({number})" if number > 1 else ""
        target = folder / f"{name}{suffix}{extension}"
        if path_key(target) in protected:
            if collision == "skip":
                return None
            number += 1
            continue
        if collision == "replace":
            atomic_write(target, data)
            return target
        try:
            handle = os.open(target, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if collision == "skip":
                return None
            number += 1
            continue
        os.close(handle)
        try:
            atomic_write(target, data)
        except BaseException:
            target.unlink(missing_ok=True)
            raise
        return target


def export_batch(boards: list[Board], all_sources: list[str], options: ExportOptions,
                 cancel: Event, progress) -> ExportReport:
    folder = Path(options.folder)
    folder.mkdir(parents=True, exist_ok=True)
    protected = {path_key(Path(source)) for source in all_sources}
    report = ExportReport([], [])
    for index, board in enumerate(boards, 1):
        if cancel.is_set():
            report.cancelled = True
            break
        progress(index, len(boards), board.name)
        try:
            pixels = to_pillow(render_full(board))
            data, quality = encode(pixels, options)
            del pixels
            if cancel.is_set():
                report.cancelled = True
                break
            base = Path(board.name).stem if options.naming == "original" else f"{index:03d}"
            name = safe_name(options.prefix + base + options.suffix)
            target = write_export(folder, name, OUTPUT_FORMATS[options.format], data,
                                  options.collision, protected)
            if target is None:
                report.skipped += 1
            else:
                report.completed.append((str(target), len(data), quality))
        except (OSError, ValueError, MemoryError, OverflowError) as error:
            report.errors.append(f"{board.name} · {error}")
    return report
