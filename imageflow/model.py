"""Project data and undo history. Geometry is relative to the artboard."""
from __future__ import annotations

import json
import os
import re
import tempfile
from copy import deepcopy
from dataclasses import asdict, dataclass, field, fields
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path
from uuid import uuid4

DEFAULT_SIZE = (1340, 1785)
DEFAULT_RATIO = "shein"
SIZE_LIMIT = 12_000
PIXEL_LIMIT = 40_000_000
FORMATS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
PRESETS = {
    DEFAULT_RATIO: DEFAULT_SIZE,
    "1:1": (1600, 1600),
    "3:4": (1350, 1800),
    "2:3": (1200, 1800),
    "4:3": (1600, 1200),
    "16:9": (1920, 1080),
    "9:16": (1080, 1920),
}
UNITS = {"mm": Decimal(1), "cm": Decimal(10), "in": Decimal("25.4")}
UNIT_NAMES = {"mm": "毫米", "cm": "厘米", "in": "英寸"}
AMOUNT_PATTERN = r"(?:[0-9]{1,9}(?:[.,][0-9]{0,6})?|[.,][0-9]{1,6})"
CAPTION_VALUE = re.compile(
    rf"(?<![\w.])(?P<amount>{AMOUNT_PATTERN})(?P<space>[ \t]*)(?P<unit>毫米|厘米|英寸|(?:mm|cm|in)\b)"
    r"(?P<alias>[ \t]*[（(](?:mm|cm|in)[）)])?", re.IGNORECASE | re.ASCII)
FITS = {"填充裁剪": "fill", "完整显示": "contain", "自由调整": "free"}
STATUSES = {"未检查": "new", "已检查": "checked", "待调整": "adjust"}
ENDINGS = {"双向箭头": "both", "单向箭头": "end", "端部短线": "ticks"}
DEFAULT_ENDING = "both"


def uid() -> str:
    return uuid4().hex


def dimensions(width: int, height: int) -> tuple[int, int]:
    if not (1 <= width <= SIZE_LIMIT and 1 <= height <= SIZE_LIMIT
            and width * height <= PIXEL_LIMIT):
        raise ValueError("宽高应为 1～12000 px，且总像素不得超过 4000 万。")
    return width, height


@dataclass
class Layout:
    width: int = DEFAULT_SIZE[0]
    height: int = DEFAULT_SIZE[1]
    fit: str = "fill"
    background: str = "#ffffff"

    @property
    def size(self) -> tuple[int, int]:
        return self.width, self.height


@dataclass
class Pose:
    x: float = 0.5
    y: float = 0.5
    zoom: float = 1.0
    angle: float = 0.0
    flip_x: bool = False
    flip_y: bool = False

    def manual(self) -> bool:
        return self != Pose()


@dataclass
class Style:
    font: str = "Microsoft YaHei UI"
    size: int = 46
    color: str = "#ffffff"
    stroke: str = "#222222"
    outline: int = 3
    plate: str = "transparent"
    bold: bool = False
    line: int = 5
    arrow: int = 21
    ending: str = DEFAULT_ENDING
    line_color: str | None = None
    line_stroke: str | None = None
    pattern: str = "solid"

    def __post_init__(self):
        if self.line_color is None:
            self.line_color = self.color
        if self.line_stroke is None:
            self.line_stroke = self.stroke


@dataclass
class Measurement:
    amount: str = ""
    source: str = "cm"
    target: str = "in"
    precision: int = 2

    def converted(self) -> str:
        if not re.fullmatch(AMOUNT_PATTERN, self.amount):
            return ""
        amount = Decimal(self.amount.replace(",", "."))
        if amount <= 0:
            return ""
        result = amount * UNITS[self.source] / UNITS[self.target]
        return str(result.quantize(Decimal(1).scaleb(-self.precision), rounding=ROUND_HALF_UP))

    def caption(self, result: str) -> str:
        return f"{self.original()} {self.source}，约为{result}{UNIT_NAMES[self.target]}（{self.target}）"

    def original(self):
        return format(Decimal(self.amount.replace(",", ".")).normalize(), "f")

    @classmethod
    def from_caption(cls, caption: str) -> Measurement:
        matches = list(CAPTION_VALUE.finditer(caption))
        if not matches:
            return cls()
        names = {name: unit for unit, name in UNIT_NAMES.items()}
        source = names.get(matches[0]["unit"], matches[0]["unit"].lower())
        target = "cm" if source == "in" else "in"
        if len(matches) > 1:
            target = names.get(matches[1]["unit"], matches[1]["unit"].lower())
        return cls(matches[0]["amount"], source, target)


def measurement_caption(template, measurement, converted):
    """Rebind the source and converted values while retaining the user's wording."""
    replacements = []
    original = measurement.original() if converted else "—"
    for match, (number, unit) in zip(CAPTION_VALUE.finditer(template),
                                     ((original, measurement.source), (converted or "—", measurement.target))):
        spelling = match["unit"]
        written_unit = unit if spelling.lower() in UNITS else UNIT_NAMES[unit]
        if spelling.isupper():
            written_unit = written_unit.upper()
        alias = match["alias"] or ""
        if alias:
            alias = re.sub(r"mm|cm|in", unit, alias, flags=re.IGNORECASE)
        replacements.append((match.start(), match.end(), f'{number}{match["space"]}{written_unit}{alias}'))
    for start, end, text in reversed(replacements):
        template = template[:start] + text + template[end:]
    return template


@dataclass
class Mark:
    kind: str = "measure"
    id: str = field(default_factory=uid)
    x: float = 0.3
    y: float = 0.4
    x2: float = 0.7
    y2: float = 0.4
    label_x: float = 0.0
    label_y: float = 0.0
    text: str = ""
    rotation: float | None = None
    style: Style = field(default_factory=Style)
    literal: bool = False
    scale_x: float = 1.0
    scale_y: float = 1.0
    offset_x: float = 0.0
    offset_y: float = 0.0
    text_position: tuple[float, float] | None = None
    line_text_offset: tuple[float, float] | None = None
    text_scale: float | None = None
    measurement: Measurement | None = None

    @property
    def font_scale(self) -> float:
        return self.text_scale if self.text_scale is not None else (self.scale_x * self.scale_y) ** .5

    def display_text(self) -> str:
        if self.kind == "measure" and self.text and not self.literal:
            try:
                return measure_text(self.text)
            except ValueError:
                pass
        return self.text

    def clone(self) -> Mark:
        mark = deepcopy(self)
        mark.id = uid()
        return mark


def measure_text(value: str) -> str:
    match = re.fullmatch(r"\s*(\d{1,9}(?:[.,]\d{1,6})?|[.,]\d{1,6})\s*(cm|mm|in|厘米|毫米|英寸|[\"″])?\s*",
                         value, re.IGNORECASE)
    if not match:
        raise ValueError("请输入正数和单位，例如 5 cm、25 mm 或 2 in。")
    amount = Decimal(match[1].replace(",", "."))
    if amount <= 0:
        raise ValueError("尺寸必须大于 0。")
    unit = {"厘米": "cm", "毫米": "mm", "英寸": "in", '"': "in", "″": "in"}.get(
        (match[2] or "cm").lower(), (match[2] or "cm").lower()
    )
    rounded = lambda number: number.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if unit == "in":
        return f"{rounded(amount * Decimal('2.54')):.2f} cm / {rounded(amount):.2f} in"
    divisor = Decimal("2.54") if unit == "cm" else Decimal("25.4")
    return f"{format(amount.normalize(), 'f')} {unit} / {rounded(amount / divisor):.2f} in"


@dataclass
class Board:
    source: str
    layout: Layout
    id: str = field(default_factory=uid)
    pose: Pose = field(default_factory=Pose)
    marks: list[Mark] = field(default_factory=list)
    status: str = "new"
    mask: str = ""

    @property
    def name(self) -> str:
        return Path(self.source).name

    def clone(self) -> Board:
        result = deepcopy(self)
        result.id = uid()
        result.marks = [mark.clone() for mark in result.marks]
        return result


def from_fields(cls, values):
    return cls(**{item.name: values[item.name] for item in fields(cls) if item.name in values})


def read_mark(spec):
    mark = from_fields(Mark, spec)
    mark.style = from_fields(Style, spec["style"])
    if mark.text_position is not None:
        mark.text_position = tuple(mark.text_position)
    if mark.line_text_offset is not None:
        mark.line_text_offset = tuple(mark.line_text_offset)
    if isinstance(mark.measurement, dict):
        mark.measurement = from_fields(Measurement, mark.measurement)
    if mark.kind not in ("measure", "text"):
        raise ValueError("项目包含未知的标注对象。")
    return mark


def read_layout(data):
    layout = from_fields(Layout, data)
    dimensions(*layout.size)
    if layout.fit not in FITS.values():
        raise ValueError("项目包含未知的适配方式。")
    return layout


@dataclass
class Project:
    layout: Layout = field(default_factory=Layout)
    boards: list[Board] = field(default_factory=list)
    ratio: str = DEFAULT_RATIO

    def snapshot(self) -> bytes:
        return json.dumps({"version": 5, **asdict(self)}, ensure_ascii=False,
                          separators=(",", ":"), allow_nan=False).encode("utf-8")

    @classmethod
    def restore(cls, payload: bytes) -> Project:
        data = json.loads(payload)
        if data["version"] not in (1, 2, 3, 4, 5):
            raise ValueError("当前版本无法打开此项目。")
        layout = read_layout(data["layout"])
        project = cls(layout, ratio=data.get("ratio", DEFAULT_RATIO if layout.size == DEFAULT_SIZE else "custom"))
        for item in data["boards"]:
            board = Board(str(item["source"]), read_layout(item["layout"]), str(item["id"]),
                          from_fields(Pose, item["pose"]), status=item["status"], mask=item.get("mask", ""))
            board.marks = [read_mark(spec) for spec in item["marks"]]
            project.boards.append(board)
        return project


class History:
    def __init__(self, project: Project):
        self.entries = [project.snapshot()]
        self.index = 0

    @property
    def can_undo(self):
        return self.index > 0

    @property
    def can_redo(self):
        return self.index + 1 < len(self.entries)

    def commit(self, project: Project, merge=False) -> bool:
        entry = project.snapshot()
        if entry == self.entries[self.index]:
            return False
        del self.entries[self.index + 1:]
        if merge and self.index > 0:
            self.entries[self.index] = entry
            return True
        self.entries.append(entry)
        while len(self.entries) > 2 and (
            len(self.entries) > 81 or sum(map(len, self.entries)) > 25_000_000
        ):
            self.entries.pop(0)
        self.index = len(self.entries) - 1
        return True

    def step(self, delta: int) -> Project | None:
        target = self.index + delta
        if 0 <= target < len(self.entries):
            self.index = target
            return Project.restore(self.entries[target])
        return None


def atomic_write(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(dir=path.parent, prefix=".imageflow-")
    try:
        with os.fdopen(descriptor, "wb") as output:
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)


def scan_paths(paths: list[str]) -> list[str]:
    result = []
    for name in paths:
        path = Path(os.path.abspath(name))
        if path.is_dir():
            for root, folders, filenames in os.walk(path, followlinks=False):
                folders.sort(key=str.casefold)
                for filename in sorted(filenames, key=str.casefold):
                    item = Path(root, filename)
                    if item.suffix.lower() in FORMATS:
                        result.append(str(item))
        elif path.is_file() and path.suffix.lower() in FORMATS:
            result.append(str(path))
    return result
