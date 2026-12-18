# Shadi Seating Resolver — Frontend Handover, API Contracts & Testing Guide

Complete backend API reference (**17 REST endpoints + 1 WebSocket**) for frontend integration, end-to-end testing, and spatial seat-placement analysis.

---

## 1. Master Endpoint Directory (All 18 Endpoints)

Base URL (local): `http://127.0.0.1:8000`  
Interactive OpenAPI / Swagger UI: **`http://127.0.0.1:8000/docs`**  
OpenAPI JSON Schema: **`http://127.0.0.1:8000/openapi.json`**

| # | Method | Path | Allowed Roles | Purpose |
| :-: | :--- | :--- | :--- | :--- |
| 1 | `GET` | `/health` | Public | Liveness health check |
| 2 | `POST` | `/v1/auth/register` | Public | Register `HOST`, `PLANNER`, or `CHECKIN_STAFF` user & return JWT |
| 3 | `POST` | `/v1/auth/login` | Public | Authenticate with email + password & return JWT |
| 4 | `GET` | `/v1/auth/me` | Any authenticated | Get current user profile (`user_id`, `email`, `role`) |
| 5 | `POST` | `/v1/events` | `HOST`, `PLANNER` | Create a wedding event |
| 6 | `GET` | `/v1/events/{event_id}` | `HOST`, `PLANNER`, `CHECKIN_STAFF` | Fetch event metadata & `floorplan_status` |
| 7 | `POST` | `/v1/events/{event_id}/scan/upload-url` | `HOST`, `PLANNER` | Generate S3 presigned PUT URL + `scan_job_id` |
| 8 | `POST` | `/v1/events/{event_id}/scan/analyze-media` | `HOST`, `PLANNER` | **Upload photo/video (`multipart/form-data`)** -> YOLO11x+SAHI + Depth Anything V2 + ByteTrack -> saves tables, capacities, real `chair_positions`, zones & optional `auto_approve=true` |
| 9 | `POST` | `/v1/events/{event_id}/scan/tag-bev` | `HOST`, `PLANNER` | Pipeline A: Tag pre-extracted BEV polygons via Gemini Vision + Shapely snapping |
| 10 | `GET` | `/v1/events/{event_id}/floorplan` | `HOST`, `PLANNER`, `CHECKIN_STAFF` | Canonical GeoJSON `FeatureCollection` (hall, zones, tables with `chair_positions`, bottleneck warnings) |
| 11 | `POST` | `/v1/events/{event_id}/floorplan/approve` | `HOST`, `PLANNER` | HITL approve edits + run Pipeline B (`-0.60m` wheelchair erosion, LOS raycast, `0.25m` Dijkstra) |
| 12 | `POST` | `/v1/events/{event_id}/rsvps/bulk` | `HOST`, `PLANNER` | Idempotent bulk import (`Idempotency-Key` header) of families, guests & constraints |
| 13 | `GET` | `/v1/events/{event_id}/guests` | `HOST`, `PLANNER`, `CHECKIN_STAFF` | List all guests for an event |
| 14 | `POST` | `/v1/events/{event_id}/check-in` | `HOST`, `PLANNER`, `CHECKIN_STAFF` | Wedding-day QR check-in (locks guest's table in `ShadiLiveState`) |
| 15 | `POST` | `/v1/events/{event_id}/solve` | `HOST`, `PLANNER` | Pipeline C OR-Tools CP-SAT solver (`FULL` or `INCREMENTAL_DELTA`) |
| 16 | `GET` | `/v1/events/{event_id}/seating-plans/active` | `HOST`, `PLANNER`, `CHECKIN_STAFF` | Get active seating chart, per-table `chair_positions`, per-guest `seat_xy` & explainability KPIs |
| 17 | `POST` | `/v1/events/{event_id}/walk-in` | `HOST`, `PLANNER`, `CHECKIN_STAFF` | Fast-path (`< 2s`) delta placement for walk-ins without displacing seated guests |
| 18 | `WS` | `/v1/ws/events/{event_id}?token=<jwt>` | Any authenticated | Real-time push stream (`FLOORPLAN_APPROVED`, `SEATING_PLAN_SOLVED`, `WALK_IN_ASSIGNED`, `GUEST_CHECKED_IN`) |

---

## 2. Frontend Engineer Handover Guide

### 2.1 Auth, Headers & Standard HTTP Error Codes

- **Authentication Header:** Every `/v1/*` route (except `/v1/auth/register` and `/v1/auth/login`) requires:
  ```http
  Authorization: Bearer <access_token>
  ```
- **Role-Based Access Control (RBAC):**
  - `HOST` / `PLANNER`: Full access to event setup, media upload, HITL floorplan editing, bulk RSVPs, and `/solve`.
  - `CHECKIN_STAFF`: Read-only access to event/floorplan/guests/active plan + write access to `/check-in` and `/walk-in`.
- **Error Status Codes to Handle in UI:**
  - `400 Bad Request` — Invalid geometry, unsupported media extension, or missing Gemini key when `require_live_gemini=true`.
  - `401 Unauthorized` — Missing/expired/invalid JWT (`WWW-Authenticate: Bearer`) -> redirect to login.
  - `403 Forbidden` — Role not permitted (e.g. `CHECKIN_STAFF` calling `/solve`).
  - `404 Not Found` — Unknown `event_id`, `guest_id`, or no active seating plan yet.
  - `409 Conflict` — Duplicate email on `/v1/auth/register`.
  - `422 Unprocessable Entity` — **CP-SAT Infeasibility Diagnostic**:
    ```json
    {
      "reason": "WHEELCHAIR_CAPACITY_EXCEEDED",
      "detail": "Wheelchair seating demand (6 slots for 3 guests) exceeds wheelchair-accessible capacity (4 seats).",
      "required": 6,
      "available": 4,
      "conflicting_guest_ids": ["..."],
      "suggested_tables_to_clear": ["T02", "T04"]
    }
    ```
    Render `detail` + `suggested_tables_to_clear` directly in a planner alert banner!
  - `502 Bad Gateway` — Outbound Gemini Vision API failed when `require_live_gemini=true`.

---

### 2.2 Screen-by-Screen Frontend Integration Flow

#### Screen 1: Login / Register
- Call `POST /v1/auth/login` (or `/v1/auth/register`), store `access_token` and `user.role`.
- On app reload, validate token via `GET /v1/auth/me`.

#### Screen 2: Create Event & Upload Hall Photo / Video (Auto-Detection)
Use **`POST /v1/events/{eventId}/scan/analyze-media`** with `FormData` to upload a `.jpg`, `.png`, `.webp`, `.mp4`, `.mov`, or `.mkv` directly from `<input type="file">`:

```ts
const form = new FormData();
form.append("file", selectedFile);

const res = await fetch(
  `${API_BASE}/v1/events/${eventId}/scan/analyze-media?view=auto&conf=0.25&auto_approve=true`,
  {
    method: "POST",
    headers: { Authorization: `Bearer ${token}` }, // Do NOT set Content-Type manually for FormData
    body: form,
  }
);
const data = await res.json();
// data.view_mode -> "overhead" | "perspective"
// data.chairs_detected, data.tables_detected
// data.floorplan -> ready-to-render GeoJSON FeatureCollection
```

- **Query Parameters on `/scan/analyze-media`:**
  - `view`: `"auto"` (default — detects overhead vs perspective via Depth Anything V2), `"overhead"`, or `"perspective"`.
  - `conf`: `0.25` (default YOLO confidence).
  - `hfov`: optional horizontal camera FOV in degrees (if known).
  - `auto_approve`: `false` (pauses at `AWAITING_HITL` so planner can adjust polygons) or `true` (runs Pipeline B spatial & wheelchair metrics immediately).

#### Screen 3: Interactive 2D Floorplan Editor (`GET /v1/events/{id}/floorplan` & `POST .../approve`)
- `GET /v1/events/{id}/floorplan` returns a canonical GeoJSON `FeatureCollection`:
  - `properties.feature_kind === "HALL_BOUNDARY"` -> outer room polygon in meters (`SRID=0`).
  - `properties.feature_kind === "ZONE"` -> `STAGE_MANDAP`, `BUFFET_COUNTER`, `PILLAR_OBSTACLE`, `WHEELCHAIR_RAMP`, `EXIT_DOOR`, `WASHROOM_ENTRY`, `DJ_SPEAKER`. Highlight any zone where `properties.needs_review === true` (`ai_confidence < 0.70`).
  - `properties.feature_kind === "TABLE"` -> polygon + `table_code`, `capacity`, `wheelchair_accessible`, `pillar_blocked_stage`, `dist_stage_m`, `dist_speaker_m`, `crowd_congestion_score`, and **`chair_positions: [[x, y], ...]`**.
  - Top-level `bottleneck_warnings`: render warning pins on `location` (`Point`) with `corridor_width_m` and `message`.
- When the planner finishes dragging/editing zones or tables, submit `POST /v1/events/{id}/floorplan/approve` with `{ hall_boundary, zones, tables }` (or `{}` to approve as-is).

#### Screen 4: Guest List & Bulk RSVP Import (`POST /v1/events/{id}/rsvps/bulk`)
- Always send a unique `Idempotency-Key` header (e.g. `crypto.randomUUID()`) so retries never create duplicate guests.
- Link guests in the same payload using `party_key` and constraints (`MUST_SIT_WITH`, `PREFER_NEAR`, `DO_NOT_SIT_WITH`) using `guest_key`.

#### Screen 5: Seating Chart & Explainability (`POST .../solve` & `GET .../seating-plans/active`)
- Call `POST /v1/events/{id}/solve` with `{ "mode": "FULL" }` (or `"INCREMENTAL_DELTA"` after check-ins).
- Render `tables[]` from `GET /v1/events/{id}/seating-plans/active`:
  - Draw each table's detected chairs from `table.chair_positions` (`[x, y]`).
  - Place each assigned guest at **`guest.seat_xy`** (`[x, y]`) when non-null; if `seat_xy` is `null` (e.g. a table whose capacity was estimated without individual chair detections), arrange around the table perimeter using `guest.seat_index` (`1..table.capacity`).
  - Note: Wheelchair guests (`is_wheelchair === true`) have `seat_weight === 2` and occupy slots `seat_index` and `seat_index + 1`.
  - Display `explainability` KPI pills (`families_kept_together_pct`, `wheelchair_compliance_pct`, `vip_unobstructed_stage_pct`, `elderly_away_from_speaker_pct`, `conflict_violations`).

#### Screen 6: Wedding-Day Door Check-In, Walk-In & Live WebSockets
- **QR Check-In (`POST /v1/events/{id}/check-in`):** Pass `{ guest_id }`; locks the guest's table so later solves never move them.
- **Walk-In Fast Path (`POST /v1/events/{id}/walk-in`):** Places an unannounced guest in `< 2s` (`displaced_guests: 0`).
- **Live WebSocket (`WS /v1/ws/events/{eventId}?token=${jwt}`):**
  All connected clients receive JSON envelopes:
  ```json
  {
    "type": "FLOORPLAN_APPROVED | SEATING_PLAN_SOLVED | WALK_IN_ASSIGNED | GUEST_CHECKED_IN",
    "event_id": "...",
    "payload": { ... }
  }
  ```
  Send `"ping"` to receive `{"type": "PONG", "event_id": "..."}`.

---

## 3. Local Setup & `.env` Configuration

Start the server:
```bash
cd "/Users/priyanshupandey/Desktop/untitled folder"
".venv/bin/uvicorn" app.main:app --reload
```

All configuration in [app/config.py](file:///Users/priyanshupandey/Desktop/untitled%20folder/app/config.py) reads `SHADI_`-prefixed variables from `.env` (see [.env.example](file:///Users/priyanshupandey/Desktop/untitled%20folder/.env.example)):
- `SHADI_DATABASE_URL=sqlite:///./shadi_resolver.db` (override with `postgresql+psycopg://...` for Aurora PostGIS)
- `SHADI_JWT_SECRET_KEY` / `SHADI_JWT_EXPIRE_MINUTES=480` / `SHADI_SERVICE_API_KEY`
- `SHADI_GEMINI_API_KEY` / `SHADI_GEMINI_MODEL=gemini-2.5-flash` / `SHADI_REQUIRE_GEMINI_KEY=false`
- `SHADI_PERCEPTION_MODELS_DIR=demo_visualizer/models` (location of `yolo11x.pt` & cached `Depth-Anything-V2-Metric-Indoor-Small-hf`)
- `SHADI_PERCEPTION_DEFAULT_CONF=0.25`
- `SHADI_USE_AWS_S3`, `SHADI_USE_AWS_DYNAMODB`, `SHADI_USE_AWS_STEPFUNCTIONS` (all `false` locally)

---

## 4. Complete End-to-End `curl` Walkthrough

### 4.1 Auth, Middleware & RBAC Checks

```bash
export BASE="http://127.0.0.1:8000"

# 1. Health check
curl -sf "$BASE/health" | jq .

# 2. Verify middleware blocks unauthenticated requests (expect 401)
curl -s -o /dev/null -w "Unauthenticated -> HTTP %{http_code}\n" "$BASE/v1/events/fake-id"

# 3. Register PLANNER & save JWT
export JWT=$(curl -sf -X POST "$BASE/v1/auth/register" \
  -H "Content-Type: application/json" \
  -d '{
    "email": "planner@shadi.local",
    "password": "StrongPassword#2026",
    "full_name": "Priya Planner",
    "role": "PLANNER"
  }' | jq -r '.access_token')

# 4. Login & /v1/auth/me check
export JWT=$(curl -sf -X POST "$BASE/v1/auth/login" \
  -H "Content-Type: application/json" \
  -d '{"email":"planner@shadi.local","password":"StrongPassword#2026"}' | jq -r '.access_token')
curl -sf "$BASE/v1/auth/me" -H "Authorization: Bearer $JWT" | jq .

# 5. Register CHECKIN_STAFF for RBAC & door check-in tests
export STAFF_JWT=$(curl -sf -X POST "$BASE/v1/auth/register" \
  -H "Content-Type: application/json" \
  -d '{
    "email": "gate@shadi.local",
    "password": "StaffPassword#2026",
    "full_name": "Gate Staff",
    "role": "CHECKIN_STAFF"
  }' | jq -r '.access_token')
```

### 4.2 Create Event & Analyze Real Venue Photo / Video (`analyze-media`)

```bash
# 6. Create Event
export EVENT_ID=$(curl -sf -X POST "$BASE/v1/events" \
  -H "Authorization: Bearer $JWT" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "Meera & Aarav Grand Reception",
    "event_type": "RECEPTION",
    "event_date": "2026-12-28T19:00:00Z"
  }' | jq -r '.event_id')

# 7a. Recommended: Upload photo/video directly -> YOLO11x+SAHI + Depth + Pipeline B auto-approve
curl -sf -X POST "$BASE/v1/events/$EVENT_ID/scan/analyze-media?view=auto&auto_approve=true" \
  -H "Authorization: Bearer $JWT" \
  -F "file=@demo_visualizer/input/annotated_bev_grid.jpg" \
  | jq '{floorplan_status, media_kind, view_mode, view_ratio, scale_m_per_px, yolo_counts, tables_detected, chairs_detected}'

# 7b. (Alternative manual S3 + Gemini BEV flow):
# POST /v1/events/$EVENT_ID/scan/upload-url -> POST /v1/events/$EVENT_ID/scan/tag-bev -> POST /v1/events/$EVENT_ID/floorplan/approve
```

### 4.3 Bulk RSVPs, Solve, Check-In, Walk-In & WebSockets

```bash
# 8. Bulk import RSVPs (idempotent)
export RSVP_RES=$(curl -sf -X POST "$BASE/v1/events/$EVENT_ID/rsvps/bulk" \
  -H "Authorization: Bearer $JWT" \
  -H "Idempotency-Key: rsvp-batch-001" \
  -H "Content-Type: application/json" \
  -d '{
    "parties": [
      {"party_key": "fam_kapoor", "family_name": "Kapoor Family", "side": "BRIDE", "vip_tier": "V_VIP"},
      {"party_key": "fam_sharma", "family_name": "Sharma Elders", "side": "GROOM", "vip_tier": "STANDARD"},
      {"party_key": "fam_rival",  "family_name": "Mehta Family",  "side": "GROOM", "vip_tier": "STANDARD"}
    ],
    "guests": [
      {"guest_key": "g_wc",   "party_key": "fam_kapoor", "full_name": "Dada Kapoor",  "is_wheelchair": true, "is_elderly": true},
      {"guest_key": "g_vip1", "party_key": "fam_kapoor", "full_name": "Meera Kapoor"},
      {"guest_key": "g_vip2", "party_key": "fam_kapoor", "full_name": "Aarav Kapoor"},
      {"guest_key": "g_eld1", "party_key": "fam_sharma", "full_name": "Nani Sharma",  "is_elderly": true},
      {"guest_key": "g_mehta","party_key": "fam_rival",  "full_name": "Vikram Mehta"}
    ],
    "constraints": [
      {"guest_a_key": "g_vip1", "guest_b_key": "g_mehta", "constraint_type": "DO_NOT_SIT_WITH", "weight": 100}
    ]
  }')
export G1_ID=$(echo "$RSVP_RES" | jq -r '.guest_id_map.g_wc')

# Verify Idempotency-Key replay returns idempotent_replay: true
curl -sf -X POST "$BASE/v1/events/$EVENT_ID/rsvps/bulk" \
  -H "Authorization: Bearer $JWT" \
  -H "Idempotency-Key: rsvp-batch-001" \
  -H "Content-Type: application/json" \
  -d '{"parties":[],"guests":[{"guest_key":"x","full_name":"Ignored"}],"constraints":[]}' | jq '{idempotent_replay}'

# Verify RBAC blocks CHECKIN_STAFF from /solve (expect 403)
curl -s -o /dev/null -w "CHECKIN_STAFF POST /solve -> HTTP %{http_code}\n" -X POST \
  -H "Authorization: Bearer $STAFF_JWT" "$BASE/v1/events/$EVENT_ID/solve"

# 9. Solve seating
curl -sf -X POST "$BASE/v1/events/$EVENT_ID/solve" \
  -H "Authorization: Bearer $JWT" \
  -H "Content-Type: application/json" \
  -d '{"mode": "FULL"}' | jq '{version, status, solver_time_ms, explainability}'

# 10. Fetch active plan (includes chair_positions & per-guest seat_xy)
curl -sf "$BASE/v1/events/$EVENT_ID/seating-plans/active" \
  -H "Authorization: Bearer $STAFF_JWT" | jq .

# 11. QR Check-in + Walk-in (< 2s)
curl -sf -X POST "$BASE/v1/events/$EVENT_ID/check-in" \
  -H "Authorization: Bearer $STAFF_JWT" \
  -H "Content-Type: application/json" \
  -d "{\"guest_id\": \"$G1_ID\"}" | jq .

curl -sf -X POST "$BASE/v1/events/$EVENT_ID/walk-in" \
  -H "Authorization: Bearer $STAFF_JWT" \
  -H "Content-Type: application/json" \
  -d '{"full_name": "Uncle Sharma Walk-In", "side": "MUTUAL"}' | jq .

# 12. WebSocket live listener (in another terminal)
wscat -c "ws://127.0.0.1:8000/v1/ws/events/${EVENT_ID}?token=${JWT}"
```

---

## 5. How to Analyze & Visualize Where Seats, Tables & Bottlenecks Are

### Method 1: `jq` Spatial & Seat-Placement Inspector

```bash
# Table spatial metrics + detected chair count
curl -sf "$BASE/v1/events/$EVENT_ID/floorplan" -H "Authorization: Bearer $JWT" \
  | jq -r '
    ["TABLE", "CAP", "CHAIRS_XY", "WC_OK", "BLOCKED", "STAGE_M", "EXIT_M", "CONGESTION"],
    (.features[] | select(.properties.feature_kind == "TABLE") | [
      .properties.table_code,
      .properties.capacity,
      (.properties.chair_positions | length),
      .properties.wheelchair_accessible,
      .properties.pillar_blocked_stage,
      .properties.dist_stage_m,
      .properties.dist_exit_m,
      .properties.crowd_congestion_score
    ]) | @tsv' | column -t

# Guest seat assignments with exact [x, y] coordinates
curl -sf "$BASE/v1/events/$EVENT_ID/seating-plans/active" -H "Authorization: Bearer $JWT" \
  | jq -r '
    (.tables[] | "[\(.table_code)] used=\(.used_seat_weight)/\(.capacity) wc_ok=\(.wheelchair_accessible)",
      (.guests[] | "  #\(.seat_index) \(.full_name) | xy=\(.seat_xy) | family=\(.family_name) (\(.side), \(.vip_tier)) | wc=\(.is_wheelchair) eld=\(.is_elderly)")
    )'
```

### Method 2: Render a Top-Down Visual Seating Map (`seating_chart.png`)

Plots real `chair_positions` and exact `seat_xy` coordinates when available (falling back to perimeter angles for tables without individual chair detections):

```bash
cat > /tmp/render_seating_map.py <<'PYEOF'
import math, os, httpx
from PIL import Image, ImageDraw

BASE = os.environ.get("BASE", "http://127.0.0.1:8000")
JWT = os.environ["JWT"]
EVENT_ID = os.environ["EVENT_ID"]
headers = {"Authorization": f"Bearer {JWT}"}

fp = httpx.get(f"{BASE}/v1/events/{EVENT_ID}/floorplan", headers=headers).json()
plan = httpx.get(f"{BASE}/v1/events/{EVENT_ID}/seating-plans/active", headers=headers).json()

hall = next(f for f in fp["features"] if f["properties"].get("feature_kind") == "HALL_BOUNDARY")
xs = [p[0] for p in hall["geometry"]["coordinates"][0]]
ys = [p[1] for p in hall["geometry"]["coordinates"][0]]
minx, maxx, miny, maxy = min(xs), max(xs), min(ys), max(ys)

W, H, PAD = 1200, 960, 60
scale = min((W - 2 * PAD) / max(maxx - minx, 1), (H - 2 * PAD) / max(maxy - miny, 1))

def to_px(x_m, y_m):
    return (int(PAD + (x_m - minx) * scale), int(H - PAD - (y_m - miny) * scale))

img = Image.new("RGB", (W, H), (250, 249, 245))
draw = ImageDraw.Draw(img)
draw.polygon([to_px(x, y) for x, y in hall["geometry"]["coordinates"][0]], outline=(30, 30, 30), fill=(255, 255, 255))

ZONE_COLORS = {
    "STAGE_MANDAP": (253, 224, 172),
    "BUFFET_COUNTER": (209, 242, 235),
    "PILLAR_OBSTACLE": (180, 180, 185),
    "WHEELCHAIR_RAMP": (46, 134, 193),
    "EXIT_DOOR": (39, 174, 96),
    "WASHROOM_ENTRY": (142, 68, 173),
    "DJ_SPEAKER": (231, 76, 60),
}
for f in fp["features"]:
    if f["properties"].get("feature_kind") != "ZONE":
        continue
    zt = f["properties"]["zone_type"]
    color = ZONE_COLORS.get(zt, (200, 200, 200))
    geom = f["geometry"]
    if geom["type"] == "Polygon":
        pts = [to_px(x, y) for x, y in geom["coordinates"][0]]
        draw.polygon(pts, outline=(60, 60, 60), fill=color)
        cx, cy = sum(p[0] for p in pts[:-1]) // (len(pts) - 1), sum(p[1] for p in pts[:-1]) // (len(pts) - 1)
        draw.text((cx - 35, cy - 6), f["properties"].get("label") or zt, fill=(20, 20, 20))
    elif geom["type"] == "Point":
        px, py = to_px(*geom["coordinates"])
        draw.ellipse((px - 8, py - 8, px + 8, py + 8), fill=color, outline=(20, 20, 20))
        draw.text((px + 10, py - 6), f["properties"].get("label") or zt, fill=color)

table_geom_by_id = {
    f["properties"]["table_id"]: f["geometry"]["coordinates"][0]
    for f in fp["features"] if f["properties"].get("feature_kind") == "TABLE"
}
for tbl in plan["tables"]:
    ring = table_geom_by_id[tbl["table_id"]][:-1]
    tx = sum(p[0] for p in ring) / len(ring)
    ty = sum(p[1] for p in ring) / len(ring)
    radius_m = max(math.hypot(p[0] - tx, p[1] - ty) for p in ring)
    pts = [to_px(x, y) for x, y in ring]
    fill_col = (212, 239, 223) if tbl["wheelchair_accessible"] else (245, 215, 215)
    draw.polygon(pts, outline=(30, 80, 50) if tbl["wheelchair_accessible"] else (150, 40, 40), fill=fill_col)

    cx, cy = to_px(tx, ty)
    draw.text((cx - 24, cy - 10), f"{tbl['table_code']}", fill=(10, 10, 10))
    draw.text((cx - 18, cy + 4), f"{tbl['used_seat_weight']}/{tbl['capacity']}", fill=(60, 60, 60))

    # Draw unoccupied detected chairs
    for ch_x, ch_y in tbl.get("chair_positions", []):
        px, py = to_px(ch_x, ch_y)
        draw.ellipse((px - 5, py - 5, px + 5, py + 5), fill=(225, 225, 225), outline=(120, 120, 120))

    # Plot each guest on real seat_xy (or perimeter fallback)
    for g in tbl["guests"]:
        if g.get("seat_xy"):
            sx_m, sy_m = g["seat_xy"]
        else:
            angle = 2 * math.pi * ((g["seat_index"] - 1) / tbl["capacity"])
            sx_m = tx + (radius_m + 0.55) * math.cos(angle)
            sy_m = ty + (radius_m + 0.55) * math.sin(angle)
        sx, sy = to_px(sx_m, sy_m)
        s_col = (30, 110, 220) if g["is_wheelchair"] else ((210, 120, 20) if g["is_elderly"] else (210, 40, 120))
        draw.ellipse((sx - 7, sy - 7, sx + 7, sy + 7), fill=s_col, outline=(20, 20, 20))
        tag = "[WC]" if g["is_wheelchair"] else ("[ELD]" if g["is_elderly"] else "")
        draw.text((sx + 9, sy - 6), f"#{g['seat_index']} {g['full_name']} {tag}", fill=(20, 20, 20))

img.save("seating_chart.png")
print("Saved seating_chart.png")
PYEOF

".venv/bin/python" /tmp/render_seating_map.py && open seating_chart.png
```

### Method 3: Query SQLite Directly (`shadi_resolver.db`)

```bash
sqlite3 -header -column shadi_resolver.db "
SELECT
  t.table_code,
  sa.seat_index,
  g.full_name,
  p.family_name,
  p.side,
  p.vip_tier,
  g.is_wheelchair,
  t.wheelchair_accessible,
  t.chair_positions
FROM seat_assignments sa
JOIN seating_plans sp ON sp.plan_id = sa.plan_id AND sp.is_active = 1
JOIN guests g ON g.guest_id = sa.guest_id
LEFT JOIN guest_parties p ON p.party_id = g.party_id
JOIN venue_tables t ON t.table_id = sa.table_id
WHERE sp.event_id = '${EVENT_ID}'
ORDER BY t.table_code, sa.seat_index;
"
```

---

## 6. Automated Test Suite (`pytest`)

Run all **13 automated tests** across **5 test modules**:

```bash
# Run full suite
".venv/bin/pytest" -v

# Individual modules
".venv/bin/pytest" -v tests/test_media_analysis_endpoint.py  # /scan/analyze-media, DB chair_positions & seat_xy
".venv/bin/pytest" -v tests/test_auth_and_gemini_key.py      # JWT auth, ASGI middleware, RBAC & live Gemini key
".venv/bin/pytest" -v tests/test_spatial_and_poi.py          # Geometry, Gemini POI & Pipeline B spatial tests
".venv/bin/pytest" -v tests/test_seating_solver.py           # CP-SAT determinism, joint-family splits & 422 IIS
".venv/bin/pytest" -v tests/test_api_mvc_e2e.py              # Full REST & WebSocket E2E lifecycle
```
