"""Unified media-to-layout perception pipeline for photos and walkthrough videos."""

from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Any

import cv2

from app.config import get_settings
from app.engines.perception.depth_bev import BEVObject, estimate_depth, focal_px, project_to_bev
from app.engines.perception.detector import Detection, detect_objects, load_yolo
from app.engines.perception.layout_builder import BuiltLayout, build_layout
from app.engines.perception.video_tracker import track_video
from app.engines.perception.view_geometry import (
    classify_view,
    overhead_scale_m_per_px,
    project_overhead,
)


IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".webm"}


@dataclass
class MediaAnalysisResult:
    """Complete perception output consumed by FloorplanController.analyze_media."""

    media_kind: str
    view_mode: str
    view_ratio: float | None
    scale_m_per_px: float | None
    yolo_counts: dict[str, int]
    bytetrack_unique_counts: dict[str, int] | None
    chairs_detected: int
    tables_detected: int
    layout: BuiltLayout


def _configure_model_cache_env() -> Path:
    settings = get_settings()
    models_dir = Path(settings.perception_models_dir)
    if not models_dir.is_absolute():
        models_dir = Path(__file__).resolve().parents[3] / models_dir
    os.environ.setdefault("YOLO_CONFIG_DIR", str(models_dir / "ultralytics_cfg"))
    os.environ.setdefault("HF_HOME", str(models_dir / "hf"))
    return models_dir


def analyze_media_file(
    media_path: Path,
    view_flag: str = "auto",
    conf: float = 0.25,
    hfov_override: float | None = None,
    gemini_api_key: str | None = None,  # reserved for optional semantic cross-check
) -> MediaAnalysisResult:
    """Run YOLO11x+SAHI, Depth Anything V2, Overhead/Perspective BEV, and ByteTrack on media."""
    _ = gemini_api_key
    ext = media_path.suffix.lower()
    if ext not in (IMAGE_EXTS | VIDEO_EXTS):
        raise ValueError(f"Unsupported media file extension '{ext}'.")

    models_dir = _configure_model_cache_env()
    weights_path = models_dir / "yolo11x.pt"
    model = load_yolo(weights_path)

    is_video = ext in VIDEO_EXTS
    bytetrack_counts: dict[str, int] | None = None

    if is_video:
        track_summary = track_video(media_path, model=model, conf=conf)
        frame_bgr = track_summary.keyframe_bgr
        bytetrack_counts = track_summary.unique_counts
        media_kind = "WALKTHROUGH_VIDEO"
    else:
        frame_bgr = cv2.imread(str(media_path))
        if frame_bgr is None:
            raise ValueError(f"Unable to decode image file '{media_path.name}'.")
        media_kind = "PHOTO"

    dets: list[Detection] = detect_objects(frame_bgr, model=model, conf=conf)
    depth_map = estimate_depth(frame_bgr)
    h_px, w_px = frame_bgr.shape[:2]

    detected_view, view_ratio = classify_view(depth_map, dets)
    effective_view = detected_view if view_flag == "auto" else view_flag

    scale_m: float | None = None
    hall_override: dict[str, Any] | None = None

    if effective_view == "overhead":
        dets = detect_objects(
            frame_bgr,
            model=model,
            conf=conf,
            tile_size=512,
            overlap=0.30,
            class_conf={"chair": 0.10, "dining table": 0.30},
        )
        scale_m = overhead_scale_m_per_px(dets, w_px)
        bev_objects: list[BEVObject] = [project_overhead(d, scale_m, h_px) for d in dets]
        hall_w_m = round(w_px * scale_m, 2)
        hall_h_m = round(h_px * scale_m, 2)
        hall_override = {
            "type": "Polygon",
            "coordinates": [[[0.0, 0.0], [hall_w_m, 0.0], [hall_w_m, hall_h_m], [0.0, hall_h_m], [0.0, 0.0]]],
        }
    else:
        fx, _hfov = focal_px(None if is_video else media_path, w_px, hfov_override_deg=hfov_override)
        cx = w_px / 2.0
        bev_objects = [project_to_bev(d, depth_map, fx=fx, cx=cx) for d in dets]

    yolo_counts: dict[str, int] = {}
    for d in dets:
        yolo_counts[d.cls_name] = yolo_counts.get(d.cls_name, 0) + 1

    layout = build_layout(bev_objects, hall_override=hall_override)
    chairs_detected = (
        bytetrack_counts.get("chair", 0)
        if bytetrack_counts is not None
        else yolo_counts.get("chair", 0)
    )

    return MediaAnalysisResult(
        media_kind=media_kind,
        view_mode=effective_view,
        view_ratio=view_ratio,
        scale_m_per_px=round(scale_m, 5) if scale_m is not None else None,
        yolo_counts=yolo_counts,
        bytetrack_unique_counts=bytetrack_counts,
        chairs_detected=chairs_detected,
        tables_detected=len(layout.table_records),
        layout=layout,
    )
