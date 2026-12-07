"""Local foreground masks. Only alpha changes; source RGB is kept by the renderer."""
from __future__ import annotations

import io
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

import numpy as np
from PIL import Image, ImageOps, PngImagePlugin

from .cutout_worker import CutoutResult
from .model import atomic_write
from .render import SOURCE_LIMIT
from .subject import (Uncertain, detect_people, keep_people,
                      keep_products, remove_external_text, text_regions)

MODEL = Path(__file__).with_name("resources") / "birefnet-lite.onnx"
MODEL_SIZE = 512
MASK_SIZE = 1536


@lru_cache(maxsize=1)
def session():
    import onnxruntime as ort

    ort.disable_telemetry_events()
    settings = ort.SessionOptions()
    settings.intra_op_num_threads = 3
    settings.inter_op_num_threads = 1
    settings.enable_cpu_mem_arena = False
    settings.log_severity_level = 3
    settings.add_session_config_entry("session.intra_op.allow_spinning", "0")
    return ort.InferenceSession(str(MODEL), sess_options=settings, providers=["CPUExecutionProvider"])


def box_mean(values, radius):
    length = 2 * radius + 1
    padded = np.pad(values, ((radius, radius), (radius, radius)), mode="edge")
    summed = np.pad(padded, ((1, 0), (1, 0))).cumsum(0).cumsum(1)
    return (summed[length:, length:] - summed[:-length, length:]
            - summed[length:, :-length] + summed[:-length, :-length]) / (length * length)


def refine_mask(rgb, mask):
    # Guide soft model edges with the source photo at a higher resolution.
    guide = np.asarray(rgb.convert("L"), dtype=np.float32) / 255
    matte = np.asarray(mask.resize(rgb.size, Image.Resampling.BILINEAR), dtype=np.float32) / 255
    radius = max(1, round(max(rgb.size) / 270))
    mean_guide, mean_matte = box_mean(guide, radius), box_mean(matte, radius)
    variance = box_mean(guide * guide, radius) - mean_guide * mean_guide
    covariance = box_mean(guide * matte, radius) - mean_guide * mean_matte
    coefficient = covariance / (np.maximum(0, variance) + .006)
    residual = mean_matte - coefficient * mean_guide
    result = box_mean(coefficient, radius) * guide + box_mean(residual, radius)
    result = np.clip((.65 * matte + .35 * result - .04) / .92, 0, 1)
    return Image.fromarray(np.rint(result * 255).astype(np.uint8))


def predict(image, phase=None):
    sample = np.asarray(image.resize((MODEL_SIZE, MODEL_SIZE), Image.Resampling.BILINEAR), dtype=np.float32) / 255
    sample -= np.array((.485, .456, .406), dtype=np.float32)
    sample /= np.array((.229, .224, .225), dtype=np.float32)
    tensor = np.ascontiguousarray(sample.transpose(2, 0, 1)[None])
    if phase and not session.cache_info().currsize:
        phase("加载本地模型")
    model = session()
    if phase:
        phase("识别主体")
    logits = model.run([model.get_outputs()[0].name], {model.get_inputs()[0].name: tensor})[0].squeeze()
    probability = 1 / (1 + np.exp(-np.clip(logits, -35, 35)))
    mask = Image.fromarray(np.rint(probability * 255).astype(np.uint8))
    return mask.resize(image.size, Image.Resampling.BILINEAR)


def focus_mask(image, initial):
    alpha = np.asarray(initial)
    confident = alpha >= 204
    strong = np.count_nonzero(confident)
    visible = np.count_nonzero(alpha >= 38)
    if not strong or strong >= .74 * visible:
        return initial
    ys, xs = np.nonzero(confident)
    left, right = np.percentile(xs, (10, 90))
    top, bottom = np.percentile(ys, (10, 90))
    span_x, span_y = right - left, bottom - top
    x0 = max(0, int(left - .19 * span_x))
    x1 = min(image.width, int(right + .26 * span_x + 1))
    y0 = max(0, int(top - .40 * span_y))
    y1 = min(image.height, int(bottom + span_y + 1))
    area = (x1 - x0) * (y1 - y0)
    kept = confident[y0:y1, x0:x1]
    if not image.width * image.height * .12 <= area <= image.width * image.height * .85:
        return initial
    if np.count_nonzero(kept) < .84 * strong:
        return initial
    # A high-resolution view of the foreground cluster can recover several dark objects
    # that compete with structural background edges in the full frame.
    candidate = predict(image.crop((x0, y0, x1, y1)))
    focused = np.asarray(candidate) >= 204
    if np.count_nonzero(focused) < 1.12 * strong or np.count_nonzero(focused & kept) < .81 * np.count_nonzero(kept):
        return initial
    # Only adopt a crop if its boundary stays clear of the recovered foreground.
    if (focused[0].mean() > .04 or focused[-1].mean() > .04
            or focused[:, 0].mean() > .04 or focused[:, -1].mean() > .04):
        return initial
    result = Image.new("L", image.size)
    result.paste(candidate, (x0, y0))
    return result


def process_mask(source: str, folder: Path, mode: str, phase=None) -> CutoutResult:
    path = Path(source)
    stat = path.stat()
    key = sha256(f"subject-guard6\0{mode}\0{path}\0{stat.st_size}\0{stat.st_mtime_ns}".encode()).hexdigest()
    destination = folder / f"{key}.png"
    if destination.is_file():
        try:
            with Image.open(destination) as cached:
                return CutoutResult(str(destination), cached.info["imageflow-outcome"])
        except (OSError, KeyError):
            pass
    with Image.open(path) as image:
        if image.width * image.height > SOURCE_LIMIT:
            raise ValueError("原图超过 4800 万像素的安全上限。")
        image.thumbnail((MASK_SIZE, MASK_SIZE), Image.Resampling.LANCZOS, reducing_gap=2.0)
        rgb = ImageOps.exif_transpose(image).convert("RGB")

    initial = predict(rgb, phase)
    low, high = initial.getextrema()
    if high < 92 or high - low < 26:
        raise Uncertain("未能可靠区分主体与背景，已保留原图。")
    image = np.asarray(rgb)
    if phase:
        phase("检查人物")
    people = detect_people(image)
    # A narrower second pass is safe for products. Use all of the original
    # frame when a person or hand needs to be preserved.
    if not people.present and phase:
        phase("细化商品轮廓")
    saliency = initial if people.present else focus_mask(rgb, initial)
    alpha = np.asarray(saliency, dtype=np.float32) / 255
    outcome = "product"
    if mode == "people":
        alpha = keep_people(image, alpha, people)
        outcome = "people"
    else:
        try:
            alpha = keep_products(alpha, people)
        except Uncertain:
            if mode == "product":
                raise
            alpha = keep_people(image, np.asarray(saliency, dtype=np.float32) / 255, people)
            outcome = "people"
    protected = (people.probability >= .70).astype(np.uint8) if outcome == "people" else None
    if phase:
        phase("检查外围文字")
    alpha = remove_external_text(alpha, text_regions(image), protected)
    if phase:
        phase("生成遮罩")
    mask = refine_mask(rgb, Image.fromarray(np.rint(alpha * 255).astype(np.uint8)))
    coverage = np.mean(np.asarray(mask) >= 128)
    if not .001 <= coverage <= .985:
        raise Uncertain("主体面积不足或与外围背景难以区分，已保留原图。")
    data = io.BytesIO()
    metadata = PngImagePlugin.PngInfo()
    metadata.add_text("imageflow-outcome", outcome)
    mask.save(data, "PNG", pnginfo=metadata)
    atomic_write(destination, data.getvalue())
    return CutoutResult(str(destination), outcome)


def create_mask(source: str, folder: Path, mode="smart") -> str:
    return process_mask(source, folder, mode).mask


def cutout_items(sources, folder, mode, stage):
    cache = {}
    for index, source in enumerate(sources, 1):
        if source not in cache:
            stage(index, "读取原图")
            try:
                cache[source] = process_mask(source, folder, mode, lambda label: stage(index, label))
            except MemoryError:
                cache[source] = CutoutResult("", "review", "内存不足，已保留原图。")
            except Exception as error:
                cache[source] = CutoutResult("", "review", str(error) or type(error).__name__)
        yield index, cache[source]
