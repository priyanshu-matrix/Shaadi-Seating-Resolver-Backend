# Shadi Seating Resolver (FastAPI + MVC)

Python 3.12 + FastAPI backend implementing `Architecture.md` using a clean **Model–View–Controller (MVC)** layout.

## Architecture Mapping

- **Models (`app/models/`)**:
  - `entities.py`: SQLAlchemy 2.0 ORM models matching §6.1 (`Event`, `VenueZone`, `VenueTable`, `GuestParty`, `Guest`, `GuestConstraint`, `SeatingPlan`, `SeatAssignment`), paired with `sql/postgis_schema.sql` for Aurora PostgreSQL + PostGIS.
  - `spatial_types.py`: Dialect-aware `SpatialGeometry` (`GeoJSON` / `Shapely` interoperability).
  - `live_state.py`: `ShadiLiveStateRepository` modeling §6.2 DynamoDB keys (`EVENT# / CHECKIN#`, `WS# / CONN#`, `IDEMPOTENCY# / META`).
- **Views (`app/views/`)**:
  - Pydantic v2 request/response contracts, canonical GeoJSON `FeatureCollection` presenter, Gemini `responseSchema`, explainability KPIs, and `422` IIS diagnostics.
- **Controllers (`app/controllers/`)**:
  - `EventController`, `FloorplanController`, `RSVPController`, and `SeatingController` orchestrating persistence, engines, and AWS gateways.
- **Routers (`app/routers/`)**:
  - FastAPI REST endpoints under `/v1` and WebSocket `/v1/ws/events/{event_id}`.
- **Engines (`app/engines/`)**:
  - `geometry_ops.py`: Douglas-Peucker (`0.05m`) simplification, `5°` orthogonal wall snapping, `shapely.ops.nearest_points` POI boundary snapping.
  - `poi_tagger.py`: `0..1000` metric grid BEV overlay + Single-Shot Gemini Vision (`temperature=0.0`, `< 0.70` `needs_review` flagging, graceful degradation).
  - `spatial_engine.py`: Pipeline B — Navigable free space $F$, `-0.60m` wheelchair erosion + $1.5\text{m}\times 1.5\text{m}$ clearance check, stage line-of-sight raycast, `0.25m` 8-connected NetworkX Dijkstra distances, and 60% buffet crowd bottleneck detector.
  - `seating_solver.py`: Pipeline C — Deterministic Google OR-Tools CP-SAT (`random_seed=42`, `num_search_workers=1`) + slack-based IIS infeasibility diagnostic.

## Quickstart

```bash
# Run API server
.venv/bin/uvicorn app.main:app --reload

# Run tests
.venv/bin/pytest -v
```
