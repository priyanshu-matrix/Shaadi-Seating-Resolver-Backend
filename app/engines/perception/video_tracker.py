"""Multi-frame video object tracking with ByteTrack (Zhang et al., ECCV 2022)."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

import cv2
import numpy as np

from app.engines.perception.detector import TARGET_CLASSES


@dataclass
class VideoTrackSummary:
    """Unique tracked object counts and best sharp keyframe from a walkthrough video."""

    unique_counts: dict[str, int]
    frames_sampled: int
    sharp_frames: int
    selected_laplacian_var: float
    keyframe_bgr: np.ndarray


def track_video(
    video_path: Path,
    model: Any,
    conf: float = 0.25,
    min_track_frames: int = 3,
    target_sample_fps: float = 5.0,
) -> VideoTrackSummary:
    """Track unique objects across sampled video frames with ByteTrack and select best keyframe."""
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise RuntimeError(f"Could not open video: {video_path}")

    fps = cap.get(cv2.CAP_PROP_FPS) or 30.0
    step = max(1, int(round(fps / target_sample_fps)))

    track_frames_seen: dict[tuple[str, int], int] = {}
    frames_sampled = 0
    sharp_frames = 0
    best_sharp_frame: np.ndarray | None = None
    best_sharp_dets = -1
    best_sharp_var = -1.0

    fallback_frame: np.ndarray | None = None
    fallback_dets = -1
    fallback_var = -1.0

    frame_idx = 0
    while True:
        ok, frame = cap.read()
        if not ok:
            break
        if frame_idx % step == 0:
            frames_sampled += 1
            gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
            lap_var = float(cv2.Laplacian(gray, cv2.CV_64F).var())

            results = model.track(
                source=frame,
                persist=True,
                tracker="bytetrack.yaml",
                classes=[56, 57, 60],
                conf=conf,
                imgsz=1280,
                verbose=False,
            )

            det_count = 0
            for res in results:
                if res.boxes is None:
                    continue
                det_count += len(res.boxes)
                ids = res.boxes.id
                if ids is None:
                    continue
                for cls_t, tid_t in zip(res.boxes.cls, ids):
                    cls_id = int(cls_t.item())
                    tid = int(tid_t.item())
                    cls_name = TARGET_CLASSES.get(cls_id, str(cls_id))
                    key = (cls_name, tid)
                    track_frames_seen[key] = track_frames_seen.get(key, 0) + 1

            if lap_var >= 100.0:
                sharp_frames += 1
                if det_count > best_sharp_dets or (
                    det_count == best_sharp_dets and lap_var > best_sharp_var
                ):
                    best_sharp_dets = det_count
                    best_sharp_var = lap_var
                    best_sharp_frame = frame.copy()

            if det_count > fallback_dets or (
                det_count == fallback_dets and lap_var > fallback_var
            ):
                fallback_dets = det_count
                fallback_var = lap_var
                fallback_frame = frame.copy()

        frame_idx += 1

    cap.release()
    chosen_frame = best_sharp_frame if best_sharp_frame is not None else fallback_frame
    chosen_var = best_sharp_var if best_sharp_frame is not None else fallback_var
    if chosen_frame is None:
        raise RuntimeError(f"No readable frames found in video: {video_path}")

    effective_min = min_track_frames if frames_sampled >= min_track_frames else 1
    unique_counts = {"chair": 0, "dining table": 0, "couch": 0}
    for (cls_name, _tid), seen_n in track_frames_seen.items():
        if seen_n >= effective_min:
            unique_counts[cls_name] = unique_counts.get(cls_name, 0) + 1

    return VideoTrackSummary(
        unique_counts=unique_counts,
        frames_sampled=frames_sampled,
        sharp_frames=sharp_frames,
        selected_laplacian_var=round(chosen_var, 2),
        keyframe_bgr=chosen_frame,
    )
