"""Local evidence for text, people and hands around the product matte."""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

ASSETS = Path(__file__).with_name("resources")


class Uncertain(ValueError):
    """Preserve the source when the available masks disagree."""


@dataclass
class PersonEvidence:
    probability: np.ndarray
    palms: list[np.ndarray]

    @property
    def present(self):
        # Reject small unsupported human-class blobs (e.g. skin-colored products).
        return bool(self.palms or np.mean(self.probability >= .78) >= .13)


@lru_cache(maxsize=3)
def evidence_network(name):
    import onnxruntime as ort

    ort.disable_telemetry_events()
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")
    return ort.InferenceSession(str(ASSETS / f"{name}.onnx"), sess_options=options,
                                providers=["CPUExecutionProvider"])


def infer(name, inputs):
    model = evidence_network(name)
    return model.run(None, {model.get_inputs()[0].name: np.ascontiguousarray(inputs)})


def text_regions(rgb):
    height, width = rgb.shape[:2]
    scale = min(1, 800 / max(width, height))
    cols = max(32, round(width * scale / 32) * 32)
    rows = max(32, round(height * scale / 32) * 32)
    sample = cv2.resize(rgb, (cols, rows)).astype(np.float32) / 255
    sample = (sample - np.array((.485, .456, .406), np.float32)) / np.array((.229, .224, .225), np.float32)
    probability = infer("text", sample.transpose(2, 0, 1)[None])[0].squeeze()
    contours, _ = cv2.findContours((probability >= .30).astype(np.uint8),
                                    cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
    regions = []
    for contour in contours:
        x, y, w, h = cv2.boundingRect(contour)
        if min(w, h) < 3 or cv2.contourArea(contour) < 10:
            continue
        local = np.zeros((h, w), dtype=np.uint8)
        cv2.drawContours(local, [contour], -1, 1, -1, offset=(-x, -y))
        if cv2.mean(probability[y:y+h, x:x+w], mask=local)[0] < .48:
            continue
        margin = max(2, round(min(w, h) * .36))
        left = max(0, int((x - margin) * width / cols))
        top = max(0, int((y - margin) * height / rows))
        right = min(width, round((x + w + margin) * width / cols))
        bottom = min(height, round((y + h + margin) * height / rows))
        regions.append((left, top, right, bottom))
    return regions


def remove_external_text(alpha, regions, protected=None):
    if not regions:
        return alpha.copy()
    height, width = alpha.shape
    cleaned = alpha.copy()
    size = max(3, round(max(width, height) / 110) | 1)
    halo = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (size, size))
    foreground = (alpha >= .37).astype(np.uint8)
    count, component_map, boxes, _ = cv2.connectedComponentsWithStats(foreground)
    ink = np.zeros_like(foreground)
    for left, top, right, bottom in regions:
        ink[top:bottom, left:right] = 1
    large = max(35, width * height // 380)
    for idx in range(1, count):
        x, y, w, h, area = boxes[idx]
        component = (component_map[y:y+h, x:x+w] == idx).astype(np.uint8)
        overlap = np.count_nonzero(component & ink[y:y+h, x:x+w])
        if overlap < .30 * area:
            continue
        if not any(boxes[other, 4] >= max(large, area * 1.4) for other in range(1, count) if other != idx):
            continue
        if protected is not None and np.count_nonzero(component & protected[y:y+h, x:x+w]) > .08 * area:
            continue
        # A text strip has almost the same width and height as its text. A logo
        # normally occupies only a small fraction of its host product component.
        band = w >= 3 * h and any((right-left) >= .62 * w and (bottom-top) >= .34 * h
                   and min(right, x+w) > max(left, x) and min(bottom, y+h) > max(top, y)
                   for left, top, right, bottom in regions)
        if area <= large or band:
            region = cv2.dilate((component_map == idx).astype(np.uint8), halo).astype(bool)
            # Keep soft outlines of adjacent, genuine foreground components.
            protected_others = (component_map != idx) & (component_map > 0)
            cleaned[region & ~protected_others] = 0
    core = cv2.dilate((cleaned >= .42).astype(np.uint8), halo).astype(bool)
    cleaned[(ink > 0) & ~core] = 0
    return cleaned


def palm_anchors():
    groups = []
    for grid, repeat in ((24, 2), (12, 6)):
        centers = (np.arange(grid, dtype=np.float32) + .5) * 192 / grid
        grid_x, grid_y = np.meshgrid(centers, centers)
        groups.append(np.repeat(np.column_stack((grid_x.ravel(), grid_y.ravel())), repeat, axis=0))
    return np.concatenate(groups)


PALM_ANCHORS = palm_anchors()


def locate_palms(rgb):
    height, width = rgb.shape[:2]
    scale = 192 / max(width, height)
    w, h = max(1, round(width * scale)), max(1, round(height * scale))
    x, y = (192-w)//2, (192-h)//2
    image = np.zeros((192, 192, 3), dtype=np.float32)
    image[y:y+h, x:x+w] = cv2.resize(rgb, (w, h)) / 255.0
    offsets, logits = infer("palm", image[None])
    probability = 1 / (1 + np.exp(-np.clip(logits[0, :, 0], -30, 30)))
    indices = np.flatnonzero(probability >= .38)
    if not indices.size:
        return []
    scores = probability[indices]
    centers = (offsets[0, indices, :2] + PALM_ANCHORS[indices] - (x, y)) / scale
    extent = offsets[0, indices, 2:4] / scale
    boxes = np.concatenate((centers - extent / 2, extent), axis=1)
    hits = cv2.dnn.NMSBoxes(boxes.tolist(), scores.tolist(), .37, .30)
    valid = []
    for i in np.asarray(hits, dtype=int).ravel()[:6]:
        points = (offsets[0, indices[i], 4:].reshape(7, 2) + PALM_ANCHORS[indices[i]] - (x, y)) / scale
        spread = np.linalg.eigvalsh(np.cov(points.T))
        if min(np.ptp(points, axis=0)) >= .025 * min(width, height) and spread[0] >= .045 * spread[1]:
            valid.append(points)
    return valid


def detect_people(rgb):
    height, width = rgb.shape[:2]
    image = cv2.resize(rgb, (192, 192)).astype(np.float32) / 127.5 - 1
    scores = infer("person", image.transpose(2, 0, 1)[None])[0][0]
    if np.min(scores) < 0 or np.max(np.abs(scores.sum(axis=0) - 1)) > .02:
        scores = np.exp(scores - scores.max(axis=0))
        scores /= scores.sum(axis=0)
    return PersonEvidence(cv2.resize(scores[1], (width, height)), locate_palms(rgb))


def keep_products(alpha, people):
    human = (people.probability >= .38).astype(np.uint8)
    if not people.present:
        return alpha
    height, width = alpha.shape
    for palm in people.palms:
        hull = cv2.convexHull(np.round(palm).astype(np.int32))
        cv2.fillConvexPoly(human, hull, 1)
    if people.palms and np.mean(people.probability >= .38) < .025:
        raise Uncertain("检测到手部，但无法安全确认完整的手部轮廓。")
    zone = cv2.dilate(human, np.ones((7, 7), np.uint8)).astype(bool)
    count, labels, stats, _ = cv2.connectedComponentsWithStats((alpha >= .39).astype(np.uint8))
    product = np.zeros_like(human)
    for idx in range(1, count):
        area = stats[idx, cv2.CC_STAT_AREA]
        if area < width * height * .0008:
            continue
        component = labels == idx
        intersection = np.count_nonzero(component & zone) / area
        if .018 < intersection < .91:
            raise Uncertain("人物与商品边缘相连，自动剔除可能损伤商品。")
        if intersection <= .018:
            product[component & ~zone] = 1
    if np.mean(product) < .006:
        raise Uncertain("去除人物后没有可靠的独立商品轮廓。")
    edge = cv2.dilate(product, np.ones((7, 7), np.uint8)).astype(bool)
    return np.where(edge & ~zone, alpha, 0)


def extend_clothing(rgb, alpha):
    height, width = alpha.shape
    band = max(2, round(min(width, height) * .025))
    rim = np.ones_like(alpha, dtype=bool)
    rim[band:-band, band:-band] = False
    backdrop = rim & (alpha < .09)
    if np.mean(backdrop[rim]) < .28:
        return alpha
    lab = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
    reference = np.median(lab[backdrop], axis=0)
    difference = np.linalg.norm(lab - reference, axis=2)
    if np.mean(difference[backdrop] < 21) < .66:
        return alpha
    # Extend an incomplete wrist/cuff only where it is visibly connected to
    # reliable person seeds. GrabCut refines the boundary against the image.
    candidate = ((difference > 27) | (alpha > .24)).astype(np.uint8)
    n, labels, stats, _ = cv2.connectedComponentsWithStats(candidate)
    connected = np.zeros_like(candidate, dtype=bool)
    for idx in range(1, n):
        if stats[idx, cv2.CC_STAT_AREA] <= width * height * .007:
            continue
        component = labels == idx
        if np.count_nonzero(component & (alpha > .88)) >= .11 * stats[idx, cv2.CC_STAT_AREA]:
            connected |= component
    if np.mean(connected & (alpha < .30)) < .008:
        return alpha
    trimap = np.full((height, width), cv2.GC_PR_BGD, dtype=np.uint8)
    trimap[(difference < 16) & (alpha < .12)] = cv2.GC_BGD
    trimap[connected] = cv2.GC_PR_FGD
    trimap[alpha > .90] = cv2.GC_FGD
    if not np.any(trimap == cv2.GC_FGD) or not np.any(trimap == cv2.GC_BGD):
        return alpha
    background = np.zeros((1, 65))
    foreground = np.zeros((1, 65))
    cv2.grabCut(rgb.copy(), trimap, None, background, foreground, 2, cv2.GC_INIT_WITH_MASK)
    sure = (trimap == cv2.GC_PR_FGD) | (trimap == cv2.GC_FGD)
    extension = cv2.GaussianBlur((sure & connected).astype(np.float32), (0, 0), sigmaX=1)
    return np.maximum(alpha, extension)


def close_person_holes(rgb, alpha):
    height, width = alpha.shape
    radius = max(3, round(min(width, height) / 86) | 1)
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (radius, radius))
    outline = cv2.morphologyEx((alpha >= .48).astype(np.uint8), cv2.MORPH_CLOSE, kernel)
    count, components, stats, _ = cv2.connectedComponentsWithStats(1 - outline)
    outside = set(np.concatenate((components[0], components[-1], components[:, 0], components[:, -1])))
    border = (components == components[0, 0]) & (alpha < .035) if components[0, 0] else alpha < .035
    colors = cv2.cvtColor(rgb, cv2.COLOR_RGB2LAB).astype(np.float32)
    backdrop = np.median(colors[border], axis=0) if np.count_nonzero(border) > 10 else None
    fill = np.zeros_like(outline)
    for idx in range(1, count):
        x, y, w, h, area = stats[idx]
        if idx in outside or area > width * height * .09:
            continue
        hole = components[y:y+h, x:x+w] == idx
        if backdrop is not None and area > 10:
            pixels = colors[y:y+h, x:x+w][hole]
            if np.mean(np.linalg.norm(pixels - backdrop, axis=1) < 14) > .70:
                continue
        fill[y:y+h, x:x+w][hole] = 1
    healed = cv2.GaussianBlur(fill.astype(np.float32), (0, 0), sigmaX=.75)
    return np.maximum(alpha, healed)


def keep_people(rgb, alpha, people):
    if not people.present:
        return alpha
    # Use a conservative union, preserving the precision of the original matte.
    human = np.clip((people.probability - .30) / .64, 0, 1)
    union = close_person_holes(rgb, extend_clothing(rgb, np.maximum(alpha, human)))
    height, width = alpha.shape
    for points in people.palms:
        # Detector keypoints provide independent evidence against fingers-only
        # cutouts. Only validate keypoints actually visible in the source.
        points = [(int(x), int(y)) for x, y in points if 0 <= x < width and 0 <= y < height]
        visible = [union[y, x] >= .56 for x, y in points]
        if len(visible) < 3 or np.mean(visible) < .86:
            raise Uncertain("无法确认手掌完整，已保留原图。")
        x, y = np.mean(points, axis=0).astype(int)
        if union[y, x] < .68:
            raise Uncertain("手掌中央缺失，已保留原图。")
    if np.mean(union >= .52) >= .96:
        raise Uncertain("人物与外围背景无法有效分离，已保留原图。")
    return union
