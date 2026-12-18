"""Pipeline A Stage 3-4: 2D BEV metric grid overlay and Single-Shot Gemini Vision POI Tagger."""

import base64
import io
import json
from typing import Any

import httpx
from PIL import Image, ImageDraw
from shapely.geometry import Polygon

from app.config import get_settings
from app.views.floorplan_views import GeminiPOITaggingSchema


CONFIDENCE_REVIEW_THRESHOLD = 0.70

GEMINI_POI_PROMPT = (
    "You are analyzing a single 2D Top-Down Bird's-Eye View (BEV) floorplan of an Indian wedding banquet hall. "
    "A subtle 0..1000 normalized coordinate grid (origin top-left: y=0..1000 vertical, x=0..1000 horizontal) "
    "and numbered polygon labels (POLY_01, POLY_02, ...) are drawn on the image.\n"
    "1. Classify every numbered polygon into one of: TABLE_ROUND, TABLE_RECT, STAGE_MANDAP, "
    "BUFFET_COUNTER, PILLAR_OBSTACLE, BAR_COUNTER, UNKNOWN.\n"
    "2. Identify point POIs with normalized [y, x] (0..1000) coordinates and confidence scores (0.0..1.0) "
    "for: EXIT_DOOR, WHEELCHAIR_RAMP, WASHROOM_ENTRY, DJ_SPEAKER, BAR_COUNTER, ENTRY_ARCH.\n"
    "Return strictly valid JSON matching the requested schema."
)


def render_synthetic_bev_image(
    hall_polygon: Polygon,
    polygons_m: dict[str, list[list[float]]],
    size: int = 1024,
) -> bytes:
    """Render a clean 2D BEV RGB image from metric hall boundary & detected polygons."""
    img = Image.new("RGB", (size, size), color=(248, 246, 240))
    draw = ImageDraw.Draw(img)
    minx, miny, maxx, maxy = hall_polygon.bounds
    span_x = max(maxx - minx, 1e-6)
    span_y = max(maxy - miny, 1e-6)

    def to_px(x_m: float, y_m: float) -> tuple[float, float]:
        px = ((x_m - minx) / span_x) * (size - 1)
        py = (1.0 - ((y_m - miny) / span_y)) * (size - 1)
        return (px, py)

    hall_pts = [to_px(x, y) for x, y in hall_polygon.exterior.coords]
    draw.polygon(hall_pts, outline=(40, 40, 40), fill=(255, 255, 255))

    for poly_coords in polygons_m.values():
        pts = [to_px(x, y) for x, y in poly_coords]
        if len(pts) >= 3:
            draw.polygon(pts, outline=(70, 90, 140), fill=(215, 225, 245))

    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return buf.getvalue()


def annotate_bev_with_grid(
    image_bytes: bytes,
    hall_polygon: Polygon,
    polygons_m: dict[str, list[list[float]]],
    max_dim: int = 1024,
) -> bytes:
    """
    Resize BEV image to max 1024x1024 JPEG and overlay a subtle 0..1000 coordinate grid
    plus deterministic polygon IDs (POLY_01, POLY_02, ...).
    """
    with Image.open(io.BytesIO(image_bytes)) as img:
        rgb = img.convert("RGB")
        rgb.thumbnail((max_dim, max_dim))
        w, h = rgb.size
        draw = ImageDraw.Draw(rgb)

        # Draw 0..1000 grid lines every 100 normalized units
        for step in range(100, 1000, 100):
            gx = int((step / 1000.0) * w)
            gy = int((step / 1000.0) * h)
            draw.line([(gx, 0), (gx, h)], fill=(205, 205, 205), width=1)
            draw.line([(0, gy), (w, gy)], fill=(205, 205, 205), width=1)
            draw.text((gx + 2, 2), str(step), fill=(120, 120, 120))
            draw.text((2, gy + 2), str(step), fill=(120, 120, 120))

        # Overlay polygon IDs at centroids
        minx, miny, maxx, maxy = hall_polygon.bounds
        span_x = max(maxx - minx, 1e-6)
        span_y = max(maxy - miny, 1e-6)
        for poly_id in sorted(polygons_m.keys()):
            coords = polygons_m[poly_id]
            if not coords:
                continue
            cx_m = sum(c[0] for c in coords) / len(coords)
            cy_m = sum(c[1] for c in coords) / len(coords)
            cx_px = int(((cx_m - minx) / span_x) * (w - 1))
            cy_px = int((1.0 - ((cy_m - miny) / span_y)) * (h - 1))
            draw.text((max(0, cx_px - 20), max(0, cy_px - 6)), poly_id, fill=(180, 30, 30))

        out = io.BytesIO()
        rgb.save(out, format="JPEG", quality=88)
        return out.getvalue()


class GeminiPOITagger:
    """
    Single-shot Gemini Vision client (temperature=0.0, strict JSON Schema)
    with deterministic out-of-bounds filtering and graceful degradation.
    """

    def __init__(self, api_key: str | None = None, model: str | None = None) -> None:
        settings = get_settings()
        self.api_key = api_key if api_key is not None else settings.gemini_api_key
        self.model = model or settings.gemini_model
        self.timeout_seconds = settings.gemini_timeout_seconds

    def tag_bev(
        self,
        annotated_jpeg_bytes: bytes,
        mock_response: GeminiPOITaggingSchema | None = None,
        require_live: bool = False,
        api_key_override: str | None = None,
    ) -> tuple[GeminiPOITaggingSchema, bool, str]:
        """
        Execute single-shot Gemini Vision tagging.
        Returns (validated_schema, degraded_fallback_used, tagging_source).
        tagging_source is one of: 'MOCK_OVERRIDE', 'GEMINI_LIVE', 'FALLBACK_RAW'.
        """
        if mock_response is not None:
            return self._sanitize_schema(mock_response), False, "MOCK_OVERRIDE"

        settings = get_settings()
        effective_key = api_key_override or self.api_key
        strict_live = require_live or settings.require_gemini_key

        if not effective_key:
            if strict_live:
                raise ValueError(
                    "Missing Gemini API key. Provide X-Gemini-Api-Key header or set SHADI_GEMINI_API_KEY."
                )
            # Graceful degradation: proceed to HITL with raw polygons
            return GeminiPOITaggingSchema(), True, "FALLBACK_RAW"

        b64_img = base64.b64encode(annotated_jpeg_bytes).decode("ascii")
        url = (
            f"https://generativelanguage.googleapis.com/v1beta/models/"
            f"{self.model}:generateContent?key={effective_key}"
        )
        payload: dict[str, Any] = {
            "contents": [
                {
                    "parts": [
                        {"text": GEMINI_POI_PROMPT},
                        {"inline_data": {"mime_type": "image/jpeg", "data": b64_img}},
                    ]
                }
            ],
            "generationConfig": {
                "temperature": 0.0,
                "responseMimeType": "application/json",
                "responseSchema": GeminiPOITaggingSchema.model_json_schema(),
            },
        }

        try:
            with httpx.Client(timeout=self.timeout_seconds) as client:
                resp = client.post(url, json=payload)
                resp.raise_for_status()
                body = resp.json()
            text = body["candidates"][0]["content"]["parts"][0]["text"]
            parsed = GeminiPOITaggingSchema.model_validate(json.loads(text))
            return self._sanitize_schema(parsed), False, "GEMINI_LIVE"
        except Exception as exc:
            if strict_live:
                raise RuntimeError(f"Gemini Vision API call failed: {exc}") from exc
            # Architecture.md §8.2: discard failures and proceed to HITL with raw polygons
            return GeminiPOITaggingSchema(), True, "FALLBACK_RAW"

    @staticmethod
    def _sanitize_schema(raw: GeminiPOITaggingSchema) -> GeminiPOITaggingSchema:
        """Discard hallucinated out-of-bounds coordinates outside [0, 1000]."""
        valid_points = [
            pt
            for pt in raw.point_pois
            if 0.0 <= pt.x <= 1000.0 and 0.0 <= pt.y <= 1000.0
        ]
        return GeminiPOITaggingSchema(polygons=raw.polygons, point_pois=valid_points)
