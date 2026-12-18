"""
Object detection using YOLO11x (Ultralytics 2024; COCO: Lin et al. 2014)
combined with SAHI slicing-aided inference (Akyon et al., ICIP 2022) and interior tile-edge filtering.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np


TARGET_CLASSES: dict[int, str] = {
    0: "person",
    56: "chair",
    57: "couch",
    58: "potted plant",
    60: "dining table",
}

_YOLO_CACHE: dict[str, Any] = {}


@dataclass(frozen=True)
class Detection:
    """Single detected object in pixel space."""

    cls_name: str
    cls_id: int
    conf: float
    xyxy: tuple[float, float, float, float]


def load_yolo(weights_path: Path) -> Any:
    """Load and cache YOLO11x model weights lazily."""
    key = str(weights_path.resolve())
    if key in _YOLO_CACHE:
        return _YOLO_CACHE[key]

    from ultralytics import YOLO

    if not weights_path.exists():
        raise FileNotFoundError(
            f"YOLO weights not found at {weights_path}. Download yolo11x.pt or set SHADI_PERCEPTION_MODELS_DIR."
        )
    model = YOLO(str(weights_path))
    _YOLO_CACHE[key] = model
    return model


def _box_area(b: tuple[float, float, float, float]) -> float:
    return max(0.0, b[2] - b[0]) * max(0.0, b[3] - b[1])


def _intersection_area(
    b1: tuple[float, float, float, float],
    b2: tuple[float, float, float, float],
) -> float:
    ix1 = max(b1[0], b2[0])
    iy1 = max(b1[1], b2[1])
    ix2 = min(b1[2], b2[2])
    iy2 = min(b1[3], b2[3])
    if ix2 <= ix1 or iy2 <= iy1:
        return 0.0
    return (ix2 - ix1) * (iy2 - iy1)


def _merge_detections_nms_ios(
    candidates: list[Detection],
    iou_thresh: float = 0.50,
    default_ios_thresh: float = 0.80,
) -> list[Detection]:
    """
    Class-wise NMS (IoU >= 0.50) + per-class SAHI Intersection-Over-Smaller (IOS) suppression:
      - IOS > 0.60 for 'dining table' and 'couch'
      - IOS > 0.80 for other classes
    """
    per_class_ios = {"dining table": 0.60, "couch": 0.60}
    kept: list[Detection] = []
    by_class: dict[str, list[Detection]] = {}
    for d in candidates:
        by_class.setdefault(d.cls_name, []).append(d)

    for cls_name in sorted(by_class.keys()):
        ios_thresh = per_class_ios.get(cls_name, default_ios_thresh)
        dets = sorted(by_class[cls_name], key=lambda item: -item.conf)
        cls_kept: list[Detection] = []
        for cand in dets:
            cand_area = _box_area(cand.xyxy)
            if cand_area <= 1.0:
                continue
            suppressed = False
            for prev in cls_kept:
                inter = _intersection_area(cand.xyxy, prev.xyxy)
                if inter <= 0.0:
                    continue
                prev_area = _box_area(prev.xyxy)
                iou = inter / max(cand_area + prev_area - inter, 1e-6)
                ios = inter / max(min(cand_area, prev_area), 1e-6)
                if iou >= iou_thresh or ios > ios_thresh:
                    suppressed = True
                    break
            if not suppressed:
                cls_kept.append(cand)
        kept.extend(cls_kept)

    return kept


def detect_objects(
    bgr: np.ndarray,
    model: Any,
    conf: float = 0.25,
    tile_size: int = 640,
    overlap: float = 0.25,
    upscale: float = 1.5,
    class_conf: dict[str, float] | None = None,
) -> list[Detection]:
    """
    Dual-pass YOLO11 + SAHI detector:
      - Pass A: Full image at imgsz=1280
      - Pass B: 1.5x upscaled overlapping tiles (dropping boxes cut by interior tile edges)
    Merged with class-wise NMS (IoU 0.5) and per-class SAHI IOS suppression.
    """
    target_ids = sorted(TARGET_CLASSES.keys())
    predict_conf = min([conf] + list(class_conf.values())) if class_conf else conf
    candidates: list[Detection] = []

    full_res = model.predict(
        source=bgr,
        imgsz=1280,
        conf=predict_conf,
        classes=target_ids,
        verbose=False,
    )
    for res in full_res:
        if res.boxes is None:
            continue
        for box in res.boxes:
            cls_id = int(box.cls[0].item())
            score = float(box.conf[0].item())
            x1, y1, x2, y2 = [float(v) for v in box.xyxy[0].tolist()]
            candidates.append(
                Detection(
                    cls_name=TARGET_CLASSES.get(cls_id, str(cls_id)),
                    cls_id=cls_id,
                    conf=score,
                    xyxy=(x1, y1, x2, y2),
                )
            )

    h, w = bgr.shape[:2]
    up_w = int(round(w * upscale))
    up_h = int(round(h * upscale))
    up_img = cv2.resize(bgr, (up_w, up_h), interpolation=cv2.INTER_LINEAR)

    step = max(64, int(round(tile_size * (1.0 - overlap))))
    xs = list(range(0, max(1, up_w - tile_size + 1), step))
    ys = list(range(0, max(1, up_h - tile_size + 1), step))
    if not xs or xs[-1] + tile_size < up_w:
        xs.append(max(0, up_w - tile_size))
    if not ys or ys[-1] + tile_size < up_h:
        ys.append(max(0, up_h - tile_size))

    tiles: list[np.ndarray] = []
    offsets: list[tuple[int, int, int, int]] = []
    for ty in ys:
        for tx in xs:
            tx2 = min(up_w, tx + tile_size)
            ty2 = min(up_h, ty + tile_size)
            tile = up_img[ty:ty2, tx:tx2]
            if tile.shape[0] < 32 or tile.shape[1] < 32:
                continue
            tiles.append(tile)
            offsets.append((tx, ty, tile.shape[1], tile.shape[0]))

    if tiles:
        tile_results = model.predict(
            source=tiles,
            imgsz=tile_size,
            conf=predict_conf,
            classes=target_ids,
            verbose=False,
        )
        edge_margin = 3.0
        for (tx, ty, tw, th), res in zip(offsets, tile_results):
            if res.boxes is None:
                continue
            for box in res.boxes:
                cls_id = int(box.cls[0].item())
                score = float(box.conf[0].item())
                x1, y1, x2, y2 = [float(v) for v in box.xyxy[0].tolist()]

                touches_interior_edge = (
                    (x1 <= edge_margin and tx > 0)
                    or (x2 >= tw - edge_margin and tx + tw < up_w)
                    or (y1 <= edge_margin and ty > 0)
                    or (y2 >= th - edge_margin and ty + th < up_h)
                )
                if touches_interior_edge:
                    continue

                orig_box = (
                    max(0.0, min(float(w), (x1 + tx) / upscale)),
                    max(0.0, min(float(h), (y1 + ty) / upscale)),
                    max(0.0, min(float(w), (x2 + tx) / upscale)),
                    max(0.0, min(float(h), (y2 + ty) / upscale)),
                )
                candidates.append(
                    Detection(
                        cls_name=TARGET_CLASSES.get(cls_id, str(cls_id)),
                        cls_id=cls_id,
                        conf=score,
                        xyxy=orig_box,
                    )
                )

    merged = _merge_detections_nms_ios(candidates, iou_thresh=0.50, default_ios_thresh=0.80)
    if class_conf:
        merged = [d for d in merged if d.conf >= class_conf.get(d.cls_name, conf)]
    return merged
