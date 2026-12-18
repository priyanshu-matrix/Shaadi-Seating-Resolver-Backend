"""Floorplan Controller: Pipeline A (Gemini POI Tagging + Snapping) & Pipeline B (Spatial Engine + HITL)."""

import base64
from typing import Any

from fastapi import HTTPException, status
from shapely.geometry import Point, Polygon
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.engines.geometry_ops import (
    polygon_to_geojson,
    simplify_and_orthogonalize_polygon,
    snap_poi_to_hall_geometry,
)
from app.engines.poi_tagger import (
    CONFIDENCE_REVIEW_THRESHOLD,
    GeminiPOITagger,
    annotate_bev_with_grid,
    render_synthetic_bev_image,
)
from app.engines.spatial_engine import (
    SpatialTableInput,
    SpatialZoneInput,
    compute_spatial_metrics,
)
from app.integrations.aws_gateways import StepFunctionsGateway
from app.models.entities import Event, VenueTable, VenueZone
from app.models.live_state import ShadiLiveStateRepository
from app.models.spatial_types import to_shapely
from app.views.floorplan_views import (
    BEVTaggingRequest,
    BottleneckWarningView,
    FloorplanApproveResponseView,
    FloorplanGeoJSONView,
    HITLApproveRequest,
)


class FloorplanController:
    """Orchestrates BEV polygon vectorization, Gemini POI tagging, HITL approval, and Pipeline B."""

    def __init__(
        self,
        db: Session,
        live_state: ShadiLiveStateRepository,
        sfn_gateway: StepFunctionsGateway | None = None,
        poi_tagger: GeminiPOITagger | None = None,
    ) -> None:
        self.db = db
        self.live_state = live_state
        self.sfn_gateway = sfn_gateway or StepFunctionsGateway()
        self.poi_tagger = poi_tagger or GeminiPOITagger()

    def _get_event_or_404(self, event_id: str) -> Event:
        event = self.db.get(Event, event_id)
        if event is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Event '{event_id}' not found.",
            )
        return event

    def tag_and_vectorize_bev(
        self,
        event_id: str,
        payload: BEVTaggingRequest,
        gemini_api_key: str | None = None,
    ) -> FloorplanGeoJSONView:
        """
        Execute Pipeline A Stages 4-5:
          - Simplify & orthogonalize hall boundary and detected polygons.
          - Render 0..1000 grid + POLY_NN labels on 2D BEV image.
          - Invoke single-shot Gemini Vision POI Tagger (temp=0.0, strict JSON).
          - Snap AI-marked POIs to hall perimeter/geometry and flag confidence < 0.70 as needs_review.
          - Transition event to AWAITING_HITL.
        """
        event = self._get_event_or_404(event_id)
        raw_hall = to_shapely(payload.hall_boundary)
        if not isinstance(raw_hall, Polygon):
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="hall_boundary must be a GeoJSON Polygon.",
            )
        hall_poly = simplify_and_orthogonalize_polygon(raw_hall)
        event.hall_boundary = polygon_to_geojson(hall_poly)

        # Clear prior uncommitted floorplan objects
        self.db.execute(delete(VenueZone).where(VenueZone.event_id == event_id))
        self.db.execute(delete(VenueTable).where(VenueTable.event_id == event_id))

        poly_map_m = {p.poly_id: p.coordinates_m for p in payload.detected_polygons}
        if payload.bev_image_base64:
            raw_bev = base64.b64decode(payload.bev_image_base64)
        else:
            raw_bev = render_synthetic_bev_image(hall_poly, poly_map_m)

        annotated_jpeg = annotate_bev_with_grid(raw_bev, hall_poly, poly_map_m)
        try:
            ai_result, degraded, tagging_source = self.poi_tagger.tag_bev(
                annotated_jpeg,
                mock_response=payload.mock_gemini_response,
                require_live=payload.require_live_gemini,
                api_key_override=gemini_api_key,
            )
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc
        except RuntimeError as exc:
            raise HTTPException(
                status_code=status.HTTP_502_BAD_GATEWAY,
                detail=str(exc),
            ) from exc

        class_by_poly = {p.poly_id: p for p in ai_result.polygons}
        table_counter = 1
        for raw_poly in payload.detected_polygons:
            geom = simplify_and_orthogonalize_polygon(Polygon(raw_poly.coordinates_m))
            poly_cls = class_by_poly.get(raw_poly.poly_id)
            sem_type = poly_cls.semantic_type if poly_cls else "UNKNOWN"
            conf = poly_cls.confidence if poly_cls else 0.0
            needs_rev = conf < CONFIDENCE_REVIEW_THRESHOLD

            if sem_type in ("TABLE_ROUND", "TABLE_RECT"):
                code = (poly_cls.label if poly_cls and poly_cls.label else f"T{table_counter:02d}")
                table_counter += 1
                self.db.add(
                    VenueTable(
                        event_id=event_id,
                        table_code=code,
                        capacity=raw_poly.capacity,
                        geom=polygon_to_geojson(geom),
                    )
                )
            else:
                zone_type = sem_type if sem_type != "UNKNOWN" else "PILLAR_OBSTACLE"
                self.db.add(
                    VenueZone(
                        event_id=event_id,
                        zone_type=zone_type,
                        label=poly_cls.label if poly_cls else raw_poly.poly_id,
                        geom=polygon_to_geojson(geom),
                        ai_confidence=conf,
                        needs_review=needs_rev,
                        metadata_json={"poly_id": raw_poly.poly_id, "source": "GEMINI_BEV"},
                    )
                )

        # Snap point POIs to metric space & hall boundary
        for pt_poi in ai_result.point_pois:
            snapped_pt = snap_poi_to_hall_geometry(
                (pt_poi.y, pt_poi.x), hall_poly, pt_poi.poi_type
            )
            self.db.add(
                VenueZone(
                    event_id=event_id,
                    zone_type=pt_poi.poi_type,
                    label=pt_poi.label or pt_poi.poi_type,
                    geom=polygon_to_geojson(snapped_pt),
                    ai_confidence=pt_poi.confidence,
                    needs_review=pt_poi.confidence < CONFIDENCE_REVIEW_THRESHOLD,
                    metadata_json={"norm_yx": [pt_poi.y, pt_poi.x], "source": "GEMINI_BEV"},
                )
            )

        event.floorplan_status = "AWAITING_HITL"
        self.db.commit()
        view = self.get_floorplan(event_id)
        view.tagging_source = tagging_source
        view.degraded_fallback_used = degraded
        return view

    def get_floorplan(self, event_id: str) -> FloorplanGeoJSONView:
        """Build canonical GeoJSON FeatureCollection of hall, zones, tables, and bottleneck warnings."""
        event = self._get_event_or_404(event_id)
        zones = list(
            self.db.scalars(select(VenueZone).where(VenueZone.event_id == event_id)).all()
        )
        tables = list(
            self.db.scalars(
                select(VenueTable).where(VenueTable.event_id == event_id).order_by(VenueTable.table_code)
            ).all()
        )

        features: list[dict[str, Any]] = []
        if event.hall_boundary:
            features.append(
                {
                    "type": "Feature",
                    "id": f"hall-{event.event_id}",
                    "geometry": event.hall_boundary,
                    "properties": {"feature_kind": "HALL_BOUNDARY", "event_id": event.event_id},
                }
            )

        for z in zones:
            features.append(
                {
                    "type": "Feature",
                    "id": z.zone_id,
                    "geometry": z.geom,
                    "properties": {
                        "feature_kind": "ZONE",
                        "zone_id": z.zone_id,
                        "zone_type": z.zone_type,
                        "label": z.label,
                        "ai_confidence": z.ai_confidence,
                        "needs_review": z.needs_review,
                        "metadata": z.metadata_json,
                    },
                }
            )

        for t in tables:
            features.append(
                {
                    "type": "Feature",
                    "id": t.table_id,
                    "geometry": t.geom,
                    "properties": {
                        "feature_kind": "TABLE",
                        "table_id": t.table_id,
                        "table_code": t.table_code,
                        "capacity": t.capacity,
                        "wheelchair_accessible": t.wheelchair_accessible,
                        "pillar_blocked_stage": t.pillar_blocked_stage,
                        "dist_stage_m": t.dist_stage_m,
                        "dist_buffet_m": t.dist_buffet_m,
                        "dist_exit_m": t.dist_exit_m,
                        "dist_washroom_m": t.dist_washroom_m,
                        "dist_speaker_m": t.dist_speaker_m,
                        "crowd_congestion_score": t.crowd_congestion_score,
                    },
                }
            )

        cached_bn = self.live_state.check_idempotency(f"BOTTLENECKS#{event_id}")
        warnings = [BottleneckWarningView.model_validate(w) for w in cached_bn] if cached_bn else []

        return FloorplanGeoJSONView(
            event_id=event_id,
            floorplan_status=event.floorplan_status,
            features=features,
            bottleneck_warnings=warnings,
        )

    def approve_floorplan(
        self, event_id: str, payload: HITLApproveRequest
    ) -> FloorplanApproveResponseView:
        """
        Accept HITL polygon/POI/table edits, resume Step Functions task token if provided,
        and execute Pipeline B SpatialEngine to compute wheelchair accessibility & distances.
        """
        event = self._get_event_or_404(event_id)

        if payload.hall_boundary is not None:
            raw_hall = to_shapely(payload.hall_boundary)
            if not isinstance(raw_hall, Polygon):
                raise HTTPException(
                    status_code=status.HTTP_400_BAD_REQUEST,
                    detail="hall_boundary must be a GeoJSON Polygon.",
                )
            event.hall_boundary = polygon_to_geojson(simplify_and_orthogonalize_polygon(raw_hall))

        if payload.scale_meters_per_pixel is not None:
            event.scale_meters_per_pixel = payload.scale_meters_per_pixel

        if event.hall_boundary is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot approve floorplan without a hall_boundary polygon.",
            )

        if payload.zones is not None:
            self.db.execute(delete(VenueZone).where(VenueZone.event_id == event_id))
            for z_in in payload.zones:
                geom_obj = to_shapely(z_in.geom)
                if isinstance(geom_obj, Polygon):
                    geom_obj = simplify_and_orthogonalize_polygon(geom_obj)
                self.db.add(
                    VenueZone(
                        event_id=event_id,
                        zone_type=z_in.zone_type,
                        label=z_in.label,
                        geom=polygon_to_geojson(geom_obj),
                        ai_confidence=z_in.ai_confidence,
                        needs_review=z_in.needs_review,
                        metadata_json=z_in.metadata,
                    )
                )

        if payload.tables is not None:
            self.db.execute(delete(VenueTable).where(VenueTable.event_id == event_id))
            for t_in in payload.tables:
                geom_obj = to_shapely(t_in.geom)
                if not isinstance(geom_obj, Polygon):
                    raise HTTPException(
                        status_code=status.HTTP_400_BAD_REQUEST,
                        detail=f"Table '{t_in.table_code}' geometry must be a Polygon.",
                    )
                self.db.add(
                    VenueTable(
                        event_id=event_id,
                        table_code=t_in.table_code,
                        capacity=t_in.capacity,
                        geom=polygon_to_geojson(geom_obj),
                    )
                )

        self.db.flush()

        # Execute Pipeline B Spatial Engine
        hall_poly = to_shapely(event.hall_boundary)
        assert isinstance(hall_poly, Polygon)
        zones = list(
            self.db.scalars(select(VenueZone).where(VenueZone.event_id == event_id)).all()
        )
        tables = list(
            self.db.scalars(select(VenueTable).where(VenueTable.event_id == event_id)).all()
        )

        zone_inputs = [
            SpatialZoneInput(
                zone_id=z.zone_id,
                zone_type=z.zone_type,
                geom=to_shapely(z.geom),  # type: ignore[arg-type]
                metadata=z.metadata_json,
            )
            for z in zones
        ]
        table_inputs = [
            SpatialTableInput(
                table_id=t.table_id,
                table_code=t.table_code,
                capacity=t.capacity,
                geom=to_shapely(t.geom),  # type: ignore[arg-type]
            )
            for t in tables
        ]

        settings = get_settings()
        spatial_result = compute_spatial_metrics(
            hall_boundary=hall_poly,
            zones=zone_inputs,
            tables=table_inputs,
            grid_res=settings.grid_resolution_m,
            wheelchair_erosion_m=settings.wheelchair_erosion_m,
        )

        wc_count = 0
        blocked_count = 0
        for t in tables:
            m = spatial_result.table_metrics[t.table_id]
            t.wheelchair_accessible = m.wheelchair_accessible
            t.pillar_blocked_stage = m.pillar_blocked_stage
            t.dist_stage_m = m.dist_stage_m
            t.dist_buffet_m = m.dist_buffet_m
            t.dist_exit_m = m.dist_exit_m
            t.dist_washroom_m = m.dist_washroom_m
            t.dist_speaker_m = m.dist_speaker_m
            t.crowd_congestion_score = m.crowd_congestion_score
            if m.wheelchair_accessible:
                wc_count += 1
            if m.pillar_blocked_stage:
                blocked_count += 1

        event.floorplan_status = "APPROVED"
        self.db.commit()

        warnings_view = [
            BottleneckWarningView(
                warning_id=w.warning_id,
                severity=w.severity,  # type: ignore[arg-type]
                corridor_width_m=w.corridor_width_m,
                flow_share_pct=w.flow_share_pct,
                location=w.location,
                message=w.message,
            )
            for w in spatial_result.bottleneck_warnings
        ]
        self.live_state.save_idempotency(
            f"BOTTLENECKS#{event_id}",
            [w.model_dump() for w in warnings_view],  # type: ignore[arg-type]
        )

        sfn_resumed = False
        if payload.step_functions_task_token:
            sfn_resumed = self.sfn_gateway.send_task_success(
                payload.step_functions_task_token,
                {"event_id": event_id, "floorplan_status": "APPROVED"},
            )

        return FloorplanApproveResponseView(
            event_id=event_id,
            floorplan_status=event.floorplan_status,
            tables_evaluated=len(tables),
            wheelchair_accessible_tables=wc_count,
            pillar_blocked_tables=blocked_count,
            bottleneck_warnings=warnings_view,
            step_functions_resumed=sfn_resumed,
        )
