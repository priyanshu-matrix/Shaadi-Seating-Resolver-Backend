"""Overhead vs. Perspective view classifier & orthographic floor projection."""

from __future__ import annotations

import numpy as np

from app.engines.perception.depth_bev import BEVObject
from app.engines.perception.detector import Detection


def classify_view(
    depth_map: np.ndarray,
    dets: list[Detection],
    overhead_ratio_threshold: float = 0.20,
) -> tuple[str, float]:
    """Classify view as 'overhead' if per-object depth spread (p90 - p10)/median < 0.20."""
    h, w = depth_map.shape[:2]
    obj_depths: list[float] = []
    for d in dets:
        if d.cls_name not in ("chair", "dining table"):
            continue
        x1, y1, x2, y2 = d.xyxy
        ix1 = max(0, min(w - 1, int(round(x1))))
        ix2 = max(ix1 + 1, min(w, int(round(x2))))
        iy1 = max(0, min(h - 1, int(round(y1))))
        iy2 = max(iy1 + 1, min(h, int(round(y2))))
        bw, bh = ix2 - ix1, iy2 - iy1
        sy1 = max(iy1, iy2 - max(1, int(round(0.15 * bh))))
        sx1 = ix1 + int(round(0.25 * bw))
        sx2 = max(sx1 + 1, ix2 - int(round(0.25 * bw)))
        patch = depth_map[sy1:iy2, sx1:sx2]
        if patch.size > 0:
            obj_depths.append(float(np.median(patch)))

    if len(obj_depths) < 2:
        return "perspective", 1.0

    arr = np.array(obj_depths, dtype=np.float64)
    med = float(np.median(arr))
    p10 = float(np.percentile(arr, 10))
    p90 = float(np.percentile(arr, 90))
    ratio = (p90 - p10) / max(med, 1e-6)
    view = "overhead" if ratio < overhead_ratio_threshold else "perspective"
    return view, round(ratio, 4)


def overhead_scale_m_per_px(dets: list[Detection], image_width_px: int) -> float:
    """Estimate meters-per-pixel orthographic scale using a 0.50 m overhead chair-span prior."""
    chair_spans = [
        max(d.xyxy[2] - d.xyxy[0], d.xyxy[3] - d.xyxy[1])
        for d in dets
        if d.cls_name == "chair"
    ]
    if chair_spans:
        med_px = float(np.median(chair_spans))
        if med_px > 1.0:
            return 0.50 / med_px

    table_spans = [
        max(d.xyxy[2] - d.xyxy[0], d.xyxy[3] - d.xyxy[1])
        for d in dets
        if d.cls_name == "dining table"
    ]
    if table_spans:
        med_px = float(np.median(table_spans))
        if med_px > 1.0:
            return 1.80 / med_px

    return 20.0 / max(image_width_px, 1)


def project_overhead(det: Detection, scale_m_per_px: float, img_h_px: int) -> BEVObject:
    """Orthographic BEV projection using bounding-box center with Y flipped positive upward."""
    x1, y1, x2, y2 = det.xyxy
    u_center = 0.5 * (x1 + x2)
    v_center = 0.5 * (y1 + y2)

    x_m = round(u_center * scale_m_per_px, 3)
    z_m = round((img_h_px - v_center) * scale_m_per_px, 3)
    w_m = round(max(0.25, (x2 - x1) * scale_m_per_px), 3)
    h_m = round(max(0.25, (y2 - y1) * scale_m_per_px), 3)
    return BEVObject(det=det, x_m=x_m, z_m=z_m, w_m=w_m, h_m=h_m)
