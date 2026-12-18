"""
Metric monocular depth estimation & pinhole Bird's-Eye View (BEV) floor projection
using Depth Anything V2 Metric Indoor (Yang et al., NeurIPS 2024).
"""

from __future__ import annotations

from dataclasses import dataclass
import math
from pathlib import Path
from typing import Any

import cv2
import numpy as np
from PIL import ExifTags, Image

from app.engines.perception.detector import Detection


DEPTH_MODEL_ID = "depth-anything/Depth-Anything-V2-Metric-Indoor-Small-hf"
_DEPTH_PIPE: Any = None


@dataclass(frozen=True)
class BEVObject:
    """Detected object projected onto the 2D floor plane in metric coordinates (meters)."""

    det: Detection
    x_m: float
    z_m: float
    w_m: float
    h_m: float | None = None


def _get_depth_pipeline() -> Any:
    global _DEPTH_PIPE
    if _DEPTH_PIPE is None:
        from transformers import pipeline

        try:
            _DEPTH_PIPE = pipeline("depth-estimation", model=DEPTH_MODEL_ID, local_files_only=True)
        except Exception:
            _DEPTH_PIPE = pipeline("depth-estimation", model=DEPTH_MODEL_ID)
    return _DEPTH_PIPE


def estimate_depth(bgr: np.ndarray) -> np.ndarray:
    """Estimate per-pixel metric depth (meters) resized to (H, W) matching `bgr`."""
    h, w = bgr.shape[:2]
    rgb = cv2.cvtColor(bgr, cv2.COLOR_BGR2RGB)
    pil_img = Image.fromarray(rgb)
    pipe = _get_depth_pipeline()
    out = pipe(pil_img)
    pred = out["predicted_depth"]
    if hasattr(pred, "detach"):
        depth_arr = pred.detach().cpu().numpy().astype(np.float32)
    else:
        depth_arr = np.asarray(pred, dtype=np.float32)

    depth_arr = np.squeeze(depth_arr)
    if depth_arr.shape != (h, w):
        depth_arr = cv2.resize(depth_arr, (w, h), interpolation=cv2.INTER_LINEAR)
    return depth_arr


def focal_px(
    image_path: Path | None,
    width_px: int,
    hfov_override_deg: float | None = None,
) -> tuple[float, float]:
    """Compute horizontal focal length `fx` (pixels) and HFOV (degrees) from EXIF or 70 deg default."""
    if hfov_override_deg is not None:
        hfov_rad = math.radians(hfov_override_deg)
        return width_px / (2.0 * math.tan(hfov_rad / 2.0)), hfov_override_deg

    hfov_deg = 70.0
    if image_path is not None and image_path.exists():
        try:
            with Image.open(image_path) as im:
                exif = im.getexif()
                if exif:
                    tag_map = {ExifTags.TAGS.get(k, k): v for k, v in exif.items()}
                    f35 = tag_map.get("FocalLengthIn35mmFilm")
                    if not f35:
                        exif_ifd = exif.get_ifd(0x8769)
                        if exif_ifd:
                            ifd_map = {ExifTags.TAGS.get(k, k): v for k, v in exif_ifd.items()}
                            f35 = ifd_map.get("FocalLengthIn35mmFilm")
                    if f35 and float(f35) > 0:
                        hfov_rad = 2.0 * math.atan(36.0 / (2.0 * float(f35)))
                        hfov_deg = math.degrees(hfov_rad)
        except Exception:
            pass

    hfov_rad = math.radians(hfov_deg)
    return width_px / (2.0 * math.tan(hfov_rad / 2.0)), hfov_deg


def project_box_to_bev(
    xyxy: tuple[float, float, float, float],
    depth_map: np.ndarray,
    fx: float,
    cx: float,
) -> tuple[float, float, float]:
    """Back-project bounding box bottom 15% floor-contact strip into metric (X, Z, w_m)."""
    h, w = depth_map.shape[:2]
    x1, y1, x2, y2 = xyxy
    ix1 = max(0, min(w - 1, int(round(x1))))
    ix2 = max(ix1 + 1, min(w, int(round(x2))))
    iy1 = max(0, min(h - 1, int(round(y1))))
    iy2 = max(iy1 + 1, min(h, int(round(y2))))

    bw = ix2 - ix1
    bh = iy2 - iy1
    strip_y1 = max(iy1, iy2 - max(1, int(round(0.15 * bh))))
    strip_x1 = ix1 + int(round(0.25 * bw))
    strip_x2 = max(strip_x1 + 1, ix2 - int(round(0.25 * bw)))

    patch = depth_map[strip_y1:iy2, strip_x1:strip_x2]
    z_val = float(np.median(patch)) if patch.size > 0 else float(depth_map[iy2 - 1, (ix1 + ix2) // 2])
    z_val = max(0.5, z_val)

    u_center = 0.5 * (x1 + x2)
    x_m = ((u_center - cx) * z_val) / fx
    w_m = ((x2 - x1) * z_val) / fx
    return round(x_m, 3), round(z_val, 3), round(max(0.25, w_m), 3)


def project_to_bev(
    det: Detection,
    depth_map: np.ndarray,
    fx: float,
    cx: float,
) -> BEVObject:
    """Project a Detection into metric BEV floor coordinates."""
    x_m, z_m, w_m = project_box_to_bev(det.xyxy, depth_map, fx, cx)
    return BEVObject(det=det, x_m=x_m, z_m=z_m, w_m=w_m)
