# Shadi Seating Resolver — Complete Testing & Seat-Placement Analysis Guide

This guide covers how to test **every single endpoint** (auth, RBAC, floorplan scanning, Gemini Vision tagging, spatial geometry, CP-SAT seating solver, QR check-ins, walk-ins, WebSockets, and error cases) and how to **inspect and visually map where every table, POI, bottleneck, and individual seat (`seat_index`) is placed**.

---

## 1. Master Endpoint Directory (All 17 Endpoints)

| # | Method | Path | Allowed Roles | Purpose |
| :-: | :--- | :--- | :--- | :--- |
| 1 | `GET` | `/health` | Public | Liveness health check |
| 2 | `POST` | `/v1/auth/register` | Public | Register `HOST`, `PLANNER`, or `CHECKIN_STAFF` user & get JWT |
| 3 | `POST` | `/v1/auth/login` | Public | Authenticate with email + password & get JWT |
| 4 | `GET` | `/v1/auth/me` | Any authenticated | Get current user profile from JWT |
| 5 | `POST` | `/v1/events` | `HOST`, `PLANNER` | Create a wedding event |
| 6 | `GET` | `/v1/events/{event_id}` | `HOST`, `PLANNER`, `CHECKIN_STAFF` | Fetch event metadata & `floorplan_status` |
| 7 | `POST` | `/v1/events/{event_id}/scan/upload-url` | `HOST`, `PLANNER` | Generate S3 presigned URL + `scan_job_id` |
| 8 | `POST` | `/v1/events/{event_id}/scan/tag-bev` | `HOST`, `PLANNER` | Pipeline A: BEV grid overlay + Gemini Vision POI tagging + Shapely snapping |
| 9 | `GET` | `/v1/events/{event_id}/floorplan` | `HOST`, `PLANNER`, `CHECKIN_STAFF` | Canonical GeoJSON `FeatureCollection` (hall, zones, tables, bottlenecks) |
| 10 | `POST` | `/v1/events/{event_id}/floorplan/approve` | `HOST`, `PLANNER` | HITL approve + Pipeline B wheelchair erosion, LOS raycast & Dijkstra |
| 11 | `POST` | `/v1/events/{event_id}/rsvps/bulk` | `HOST`, `PLANNER` | Idempotent bulk import (`Idempotency-Key` header) of families, guests & rules |
| 12 | `GET` | `/v1/events/{event_id}/guests` | `HOST`, `PLANNER`, `CHECKIN_STAFF` | List all guests for an event |
| 13 | `POST` | `/v1/events/{event_id}/check-in` | `HOST`, `PLANNER`, `CHECKIN_STAFF` | Wedding-day QR check-in (locks guest's table in `ShadiLiveState`) |
| 14 | `POST` | `/v1/events/{event_id}/solve` | `HOST`, `PLANNER` | Pipeline C OR-Tools CP-SAT solver (`FULL` or `INCREMENTAL_DELTA`) |
| 15 | `GET` | `/v1/events/{event_id}/seating-plans/active` | `HOST`, `PLANNER`, `CHECKIN_STAFF` | Get active seating chart, per-seat indices & explainability KPIs |
| 16 | `POST` | `/v1/events/{event_id}/walk-in` | `HOST`, `PLANNER`, `CHECKIN_STAFF` | Fast-path (`< 2s`) delta seating for walk-ins without moving seated guests |
| 17 | `WS` | `/v1/ws/events/{event_id}?token=<jwt>` | Any authenticated | Real-time push stream (`FLOORPLAN_APPROVED`, `SEATING_PLAN_SOLVED`, etc.) |

> **Service-to-Service Auth:** If `SHADI_SERVICE_API_KEY` is set in `.env`, internal services can pass `X-API-Key: <key>` instead of `Authorization: Bearer <jwt>`.

---

## 2. Local Setup, `.env` Check & Swagger UI

### 2.1 Start the API Server

```bash
cd "/Users/priyanshupandey/Desktop/untitled folder"
".venv/bin/uvicorn" app.main:app --reload
```

- Server runs at `http://127.0.0.1:8000`
- Interactive Swagger UI: **http://127.0.0.1:8000/docs**
- Database file created automatically on startup: `shadi_resolver.db`

### 2.2 Notes on `.env`

Your `.env` file is loaded automatically by [app/config.py](file:///Users/priyanshupandey/Desktop/untitled%20folder/app/config.py). For local testing:
- Keep `SHADI_DATABASE_URL=sqlite:///./shadi_resolver.db` and `SHADI_USE_AWS_*=false`.
- **Gemini Vision Key:** Google AI Studio keys start with `AIza...`. If `SHADI_REQUIRE_GEMINI_KEY=true` (or `"require_live_gemini": true` in `/scan/tag-bev`) and Google's API rejects a key, `/scan/tag-bev` returns **HTTP `502`**. With `SHADI_REQUIRE_GEMINI_KEY=false`, it gracefully degrades (`degraded_fallback_used: true`, `tagging_source: "FALLBACK_RAW"`).

### 2.3 Testing via Swagger UI (`/docs`)

1. Open **http://127.0.0.1:8000/docs**.
2. Expand **`POST /v1/auth/register`** -> **Try it out** -> create a `PLANNER` user -> copy `access_token` from the response.
3. Click the green **Authorize** button at the top-right of `/docs` -> paste ONLY the token into the `HTTPBearer` box -> click **Authorize**.
4. Now every protected endpoint in Swagger automatically includes `Authorization: Bearer <token>`.

---

## 3. Complete End-to-End `curl` Walkthrough (Every Endpoint)

Run these commands sequentially in one terminal session so shell variables (`$JWT`, `$EVENT_ID`, `$G1_ID`, etc.) carry forward.

### 3.1 Auth, Middleware & RBAC Security Checks

```bash
export BASE="http://127.0.0.1:8000"

# 1. Public health check
curl -sf "$BASE/health" | jq .

# 2. Verify AuthenticationMiddleware blocks unauthenticated requests (expect 401)
curl -s -o /dev/null -w "Unauthenticated GET /v1/events -> HTTP %{http_code}\n" "$BASE/v1/events/fake-id"
curl -s -o /dev/null -w "Tampered JWT GET /v1/auth/me -> HTTP %{http_code}\n" \
  -H "Authorization: Bearer bad.jwt.token" "$BASE/v1/auth/me"

# 3. Register a PLANNER user & capture JWT
export JWT=$(curl -sf -X POST "$BASE/v1/auth/register" \
  -H "Content-Type: application/json" \
  -d '{
    "email": "planner@shadi.local",
    "password": "StrongPassword#2026",
    "full_name": "Priya Planner",
    "role": "PLANNER"
  }' | jq -r '.access_token')
echo "PLANNER JWT: ${JWT:0:24}..."

# 4. Verify duplicate email registration returns 409 Conflict
curl -s -o /dev/null -w "Duplicate email -> HTTP %{http_code}\n" -X POST "$BASE/v1/auth/register" \
  -H "Content-Type: application/json" \
  -d '{"email":"planner@shadi.local","password":"StrongPassword#2026","full_name":"Dup","role":"PLANNER"}'

# 5. Test Login & wrong-password 401
curl -s -o /dev/null -w "Wrong password login -> HTTP %{http_code}\n" -X POST "$BASE/v1/auth/login" \
  -H "Content-Type: application/json" \
  -d '{"email":"planner@shadi.local","password":"wrong"}'

export JWT=$(curl -sf -X POST "$BASE/v1/auth/login" \
  -H "Content-Type: application/json" \
  -d '{"email":"planner@shadi.local","password":"StrongPassword#2026"}' | jq -r '.access_token')

# 6. Verify /v1/auth/me
curl -sf "$BASE/v1/auth/me" -H "Authorization: Bearer $JWT" | jq .

# 7. Register CHECKIN_STAFF user to test RBAC boundaries later
export STAFF_JWT=$(curl -sf -X POST "$BASE/v1/auth/register" \
  -H "Content-Type: application/json" \
  -d '{
    "email": "gate@shadi.local",
    "password": "StaffPassword#2026",
    "full_name": "Gate Staff",
    "role": "CHECKIN_STAFF"
  }' | jq -r '.access_token')
```

---

### 3.2 Create Event & Request S3 Presigned Upload URL

```bash
# 8. Create Event
export EVENT_ID=$(curl -sf -X POST "$BASE/v1/events" \
  -H "Authorization: Bearer $JWT" \
  -H "Content-Type: application/json" \
  -d '{
    "name": "Meera & Aarav Grand Reception",
    "event_type": "RECEPTION",
    "event_date": "2026-12-28T19:00:00Z"
  }' | jq -r '.event_id')
echo "EVENT_ID=$EVENT_ID"

# 9. Fetch Event details
curl -sf "$BASE/v1/events/$EVENT_ID" -H "Authorization: Bearer $JWT" | jq .

# 10. Request Presigned S3 Upload URL (transitions status PENDING_SCAN -> SCANNING)
curl -sf -X POST "$BASE/v1/events/$EVENT_ID/scan/upload-url" \
  -H "Authorization: Bearer $JWT" \
  -H "Content-Type: application/json" \
  -d '{
    "filename": "ballroom_walkthrough.mp4",
    "content_type": "video/mp4",
    "media_kind": "WALKTHROUGH_VIDEO",
    "scale_anchor": {"anchor_type": "ARUCO_MARKER", "reference_meters": 0.20, "reference_pixels": 10.0}
  }' | jq .
```

---

### 3.3 Pipeline A: BEV Tagging (`scan/tag-bev`) — Live Gemini vs Mock Mode

Here we test a **`20m × 16m` hall** with 4 tables, a Mandap stage, Buffet, a Pillar blocking `T02`, a `1.1m` pinch wall creating a crowd bottleneck around `T04`, plus POIs (`WHEELCHAIR_RAMP`, `EXIT_DOOR`, `WASHROOM_ENTRY`, and a low-confidence `0.55` `DJ_SPEAKER` to test `needs_review: true`).

#### Option 1: Test with Your Live Gemini API Key (Strict Mode)
```bash
# Replace AIza... with your Google AI Studio key (or omit X-Gemini-Api-Key to use SHADI_GEMINI_API_KEY from .env)
curl -i -X POST "$BASE/v1/events/$EVENT_ID/scan/tag-bev" \
  -H "Authorization: Bearer $JWT" \
  -H "X-Gemini-Api-Key: AIzaYOUR_GOOGLE_AI_STUDIO_KEY" \
  -H "Content-Type: application/json" \
  -d '{
    "hall_boundary": {"type": "Polygon", "coordinates": [[[0,0],[20,0],[20,16],[0,16],[0,0]]]},
    "detected_polygons": [
      {"poly_id": "POLY_01", "coordinates_m": [[7.0,13.0],[13.0,13.0],[13.0,15.5],[7.0,15.5]], "capacity": 8},
      {"poly_id": "POLY_02", "coordinates_m": [[17.5,4.0],[19.5,4.0],[19.5,11.0],[17.5,11.0]], "capacity": 8},
      {"poly_id": "POLY_03", "coordinates_m": [[3.0,9.5],[4.8,9.5],[4.8,11.3],[3.0,11.3]], "capacity": 8}
    ],
    "require_live_gemini": true
  }'
```
*(If no key is provided while `require_live_gemini: true`, expect **HTTP `400`**; if the key is invalid, expect **HTTP `502`**.)*

#### Option 2: Deterministic Test Payload (`mock_gemini_response`) — Recommended for Geometry & Solver Analysis
Run this so the exact hall layout below is saved into your DB for analyzing seats:

```bash
curl -sf -X POST "$BASE/v1/events/$EVENT_ID/scan/tag-bev" \
  -H "Authorization: Bearer $JWT" \
  -H "Content-Type: application/json" \
  -d '{
    "hall_boundary": {"type": "Polygon", "coordinates": [[[0,0],[20,0],[20,16],[0,16],[0,0]]]},
    "detected_polygons": [
      {"poly_id": "POLY_01", "coordinates_m": [[7.0,13.0],[13.0,13.0],[13.0,15.5],[7.0,15.5]], "capacity": 8},
      {"poly_id": "POLY_02", "coordinates_m": [[17.5,4.0],[19.5,4.0],[19.5,11.0],[17.5,11.0]], "capacity": 8},
      {"poly_id": "POLY_03", "coordinates_m": [[9.5,10.0],[10.5,10.0],[10.5,11.0],[9.5,11.0]], "capacity": 8},
      {"poly_id": "POLY_04", "coordinates_m": [[14.5,0.0],[15.5,0.0],[15.5,14.9],[14.5,14.9]], "capacity": 8},
      {"poly_id": "POLY_05", "coordinates_m": [[3.0,9.5],[4.8,9.5],[4.8,11.3],[3.0,11.3]], "capacity": 8},
      {"poly_id": "POLY_06", "coordinates_m": [[9.1,5.5],[10.9,5.5],[10.9,7.3],[9.1,7.3]], "capacity": 8},
      {"poly_id": "POLY_07", "coordinates_m": [[2.0,2.0],[3.8,2.0],[3.8,3.8],[2.0,3.8]], "capacity": 8},
      {"poly_id": "POLY_08", "coordinates_m": [[15.6,1.5],[17.4,1.5],[17.4,3.3],[15.6,3.3]], "capacity": 8}
    ],
    "mock_gemini_response": {
      "polygons": [
        {"poly_id": "POLY_01", "semantic_type": "STAGE_MANDAP", "confidence": 0.98, "label": "Main Mandap"},
        {"poly_id": "POLY_02", "semantic_type": "BUFFET_COUNTER", "confidence": 0.96, "label": "Chaat & Buffet"},
        {"poly_id": "POLY_03", "semantic_type": "PILLAR_OBSTACLE", "confidence": 0.94, "label": "Center Pillar"},
        {"poly_id": "POLY_04", "semantic_type": "PILLAR_OBSTACLE", "confidence": 0.92, "label": "Partition Pinch Wall"},
        {"poly_id": "POLY_05", "semantic_type": "TABLE_ROUND", "confidence": 0.97, "label": "VIP-1"},
        {"poly_id": "POLY_06", "semantic_type": "TABLE_ROUND", "confidence": 0.95, "label": "T02-BLOCKED"},
        {"poly_id": "POLY_07", "semantic_type": "TABLE_ROUND", "confidence": 0.95, "label": "T03-QUIET"},
        {"poly_id": "POLY_08", "semantic_type": "TABLE_ROUND", "confidence": 0.93, "label": "T04-PINCHED"}
      ],
      "point_pois": [
        {"poi_type": "WHEELCHAIR_RAMP", "y": 500.0, "x": 15.0, "confidence": 0.92, "label": "West Ramp"},
        {"poi_type": "EXIT_DOOR", "y": 985.0, "x": 100.0, "confidence": 0.91, "label": "South Exit"},
        {"poi_type": "WASHROOM_ENTRY", "y": 970.0, "x": 280.0, "confidence": 0.89, "label": "Washrooms"},
        {"poi_type": "DJ_SPEAKER", "y": 80.0, "x": 680.0, "confidence": 0.55, "label": "DJ Console (Low Conf)"}
      ]
    }
  }' | jq '{floorplan_status, tagging_source, degraded_fallback_used, needs_review_zones: [.features[] | select(.properties.needs_review == true) | .properties.zone_type]}'
```

Expected output: `floorplan_status: "AWAITING_HITL"`, `needs_review_zones: ["DJ_SPEAKER"]` (because confidence `0.55 < 0.70`), and `EXIT_DOOR` / `WHEELCHAIR_RAMP` snapped onto the hall outer wall (`x=0` or `y=0`).

---

### 3.4 Pipeline B: Inspect Floorplan & HITL Approve (Spatial Graph + Bottlenecks)

```bash
# 11. Fetch GeoJSON before approval
curl -sf "$BASE/v1/events/$EVENT_ID/floorplan" -H "Authorization: Bearer $JWT" \
  | jq '{floorplan_status, feature_count: (.features | length)}'

# 12. Approve Floorplan -> triggers Pipeline B (-0.60m wheelchair erosion, LOS raycast, 0.25m Dijkstra, 60% buffet flow)
curl -sf -X POST "$BASE/v1/events/$EVENT_ID/floorplan/approve" \
  -H "Authorization: Bearer $JWT" \
  -H "Content-Type: application/json" \
  -d '{"step_functions_task_token": "demo-hitl-token-001"}' | jq .
```

Look closely at the response:
- `tables_evaluated: 4`
- `wheelchair_accessible_tables: 3` (`VIP-1`, `T02-BLOCKED`, `T03-QUIET` are accessible; `T04-PINCHED` behind the `1.10m` `< 1.20m` pinch wall is **not** wheelchair accessible!)
- `pillar_blocked_tables: 2` (`T02-BLOCKED` behind `Center Pillar`, and `T04-PINCHED` behind `Partition Pinch Wall`)
- `bottleneck_warnings`: Flags the `1.10m` corridor at the top of `Partition Pinch Wall` (`y ≈ 15.0..15.75`) carrying buffet traffic (`corridor_width_m < 1.8`).

---

### 3.5 Bulk RSVPs (Idempotency Check) & Guest Listing

```bash
# 13. Import families, wheelchair guest, elderly guests, VIPs, and a DO_NOT_SIT_WITH conflict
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
      {"guest_key": "g_vip1", "party_key": "fam_kapoor", "full_name": "Meera Kapoor", "is_wheelchair": false},
      {"guest_key": "g_vip2", "party_key": "fam_kapoor", "full_name": "Aarav Kapoor", "is_wheelchair": false},
      {"guest_key": "g_eld1", "party_key": "fam_sharma", "full_name": "Nani Sharma",  "is_elderly": true},
      {"guest_key": "g_eld2", "party_key": "fam_sharma", "full_name": "Nana Sharma",  "is_elderly": true},
      {"guest_key": "g_mehta","party_key": "fam_rival",  "full_name": "Vikram Mehta", "is_wheelchair": false}
    ],
    "constraints": [
      {"guest_a_key": "g_vip1", "guest_b_key": "g_mehta", "constraint_type": "DO_NOT_SIT_WITH", "weight": 100}
    ]
  }')
echo "$RSVP_RES" | jq .

export G1_ID=$(echo "$RSVP_RES" | jq -r '.guest_id_map.g_wc')

# 14. Replay same Idempotency-Key -> idempotent_replay MUST be true & 0 duplicates added
curl -sf -X POST "$BASE/v1/events/$EVENT_ID/rsvps/bulk" \
  -H "Authorization: Bearer $JWT" \
  -H "Idempotency-Key: rsvp-batch-001" \
  -H "Content-Type: application/json" \
  -d '{"parties":[],"guests":[{"guest_key":"x","full_name":"Ignored"}],"constraints":[]}' | jq '{idempotent_replay, guests_created}'

# 15. List guests (also verifies CHECKIN_STAFF CAN read guests, while CANNOT solve)
curl -sf "$BASE/v1/events/$EVENT_ID/guests" -H "Authorization: Bearer $STAFF_JWT" | jq 'length'
curl -s -o /dev/null -w "CHECKIN_STAFF POST /solve -> HTTP %{http_code}\n" -X POST \
  -H "Authorization: Bearer $STAFF_JWT" "$BASE/v1/events/$EVENT_ID/solve"
```

---

### 3.6 Pipeline C: Solve Seating, Active Plan, QR Check-In, Walk-In & `422` Diagnostic

```bash
# 16. Solve seating (FULL)
curl -sf -X POST "$BASE/v1/events/$EVENT_ID/solve" \
  -H "Authorization: Bearer $JWT" \
  -H "Content-Type: application/json" \
  -d '{"mode": "FULL"}' | jq '{version, status, solver_time_ms, explainability}'

# 17. Fetch active seating plan
curl -sf "$BASE/v1/events/$EVENT_ID/seating-plans/active" \
  -H "Authorization: Bearer $JWT" | jq .

# 18. QR Check-in Dada Kapoor using CHECKIN_STAFF JWT (locks Dada Kapoor to his table)
curl -sf -X POST "$BASE/v1/events/$EVENT_ID/check-in" \
  -H "Authorization: Bearer $STAFF_JWT" \
  -H "Content-Type: application/json" \
  -d "{\"guest_id\": \"$G1_ID\"}" | jq .

# 19. Fast-path Walk-In (< 2s) -> assigns Uncle Sharma without displacing Dada Kapoor
curl -sf -X POST "$BASE/v1/events/$EVENT_ID/walk-in" \
  -H "Authorization: Bearer $STAFF_JWT" \
  -H "Content-Type: application/json" \
  -d '{
    "full_name": "Uncle Sharma Walk-In",
    "family_name": "Sharma Walk-In",
    "side": "MUTUAL",
    "is_wheelchair": false
  }' | jq .
```

#### Testing HTTP `422` Infeasibility Diagnostics
To see the solver's automated **IIS Infeasibility Diagnostic**, create a tiny test event with a 4-seat table and try to seat 6 guests:
```bash
# Expect HTTP 422 with {"reason": "TOTAL_CAPACITY_EXCEEDED", "required": 6, "available": 4, ...}
export TINY_ID=$(curl -sf -X POST "$BASE/v1/events" -H "Authorization: Bearer $JWT" -H "Content-Type: application/json" \
  -d '{"name":"Tiny 422 Test","event_type":"HALDI","event_date":"2026-12-29T11:00:00Z"}' | jq -r '.event_id')

curl -sf -X POST "$BASE/v1/events/$TINY_ID/floorplan/approve" -H "Authorization: Bearer $JWT" -H "Content-Type: application/json" \
  -d '{"hall_boundary":{"type":"Polygon","coordinates":[[[0,0],[10,0],[10,10],[0,10],[0,0]]]},"zones":[{"zone_type":"EXIT_DOOR","geom":{"type":"Point","coordinates":[0,5]}}],"tables":[{"table_code":"T01","capacity":4,"geom":{"type":"Polygon","coordinates":[[[4,4],[5.5,4],[5.5,5.5],[4,5.5],[4,4]]]}}]}' > /dev/null

curl -sf -X POST "$BASE/v1/events/$TINY_ID/rsvps/bulk" -H "Authorization: Bearer $JWT" -H "Content-Type: application/json" \
  -d '{"guests":[{"guest_key":"1","full_name":"G1"},{"guest_key":"2","full_name":"G2"},{"guest_key":"3","full_name":"G3"},{"guest_key":"4","full_name":"G4"},{"guest_key":"5","full_name":"G5"},{"guest_key":"6","full_name":"G6"}]}' > /dev/null

curl -i -X POST "$BASE/v1/events/$TINY_ID/solve" -H "Authorization: Bearer $JWT" -H "Content-Type: application/json" -d '{"mode":"FULL"}'
```

---

### 3.7 Testing WebSockets (`/v1/ws/events/{event_id}`)

Open a second terminal and subscribe to live updates (using `wscat` or Python):

```bash
# With wscat (pass ?token=$JWT)
wscat -c "ws://127.0.0.1:8000/v1/ws/events/${EVENT_ID}?token=${JWT}"
```
Now trigger `/solve`, `/check-in`, or `/walk-in` in your first terminal — `wscat` immediately prints JSON events like:
```json
{"type":"WALK_IN_ASSIGNED","event_id":"...","payload":{"assigned_table_code":"T03-QUIET","seat_index":3,...}}
```
*(Connecting without `?token=` immediately closes with WebSocket code `1008`.)*

---

## 4. How to Analyze & Visualize Where Seats, Tables & Bottlenecks Are

### Method 1: Analyze Table Spatial Scores & Exact Seat Assignments with `jq`

1. **Inspect every table's physical coordinates, accessibility, line-of-sight & distances:**
```bash
curl -sf "$BASE/v1/events/$EVENT_ID/floorplan" -H "Authorization: Bearer $JWT" \
  | jq -r '
    ["TABLE", "ACCESSIBLE", "BLOCKED", "DIST_STAGE", "DIST_DJ", "DIST_EXIT", "DIST_BUFFET", "CONGESTION", "BOUNDS(x1,y1..x2,y2)"],
    (.features[] | select(.properties.feature_kind == "TABLE") | [
      .properties.table_code,
      .properties.wheelchair_accessible,
      .properties.pillar_blocked_stage,
      .properties.dist_stage_m,
      .properties.dist_speaker_m,
      .properties.dist_exit_m,
      .properties.dist_buffet_m,
      .properties.crowd_congestion_score,
      "(\(.geometry.coordinates[0][0][0]),\(.geometry.coordinates[0][0][1]))..(\(.geometry.coordinates[0][2][0]),\(.geometry.coordinates[0][2][1]))"
    ]) | @tsv' | column -t
```

2. **Inspect which guest got which table & perimeter `seat_index` (plus why):**
```bash
curl -sf "$BASE/v1/events/$EVENT_ID/seating-plans/active" -H "Authorization: Bearer $JWT" \
  | jq -r '
    "--- EXPLAINABILITY ---",
    (.explainability | to_entries[] | "\(.key): \(.value)"),
    "",
    "--- TABLE BY TABLE SEATS ---",
    (.tables[] | "[\(.table_code)] cap=\(.used_seat_weight)/\(.capacity) wc_ok=\(.wheelchair_accessible) blocked=\(.pillar_blocked_stage)",
      (.guests[] | "  seat #\(.seat_index) (w=\(.seat_weight)) | \(.full_name) | family=\(.family_name) (\(.side), \(.vip_tier)) | wc=\(.is_wheelchair) elderly=\(.is_elderly)")
    )'
```

**How `seat_index` & `seat_weight` map physically:**
- Each table has perimeter slots `1 .. capacity` arranged counter-clockwise around the table polygon.
- A standard guest has `seat_weight = 1` (occupies 1 slot, e.g. `seat_index: 3`).
- A wheelchair guest has `seat_weight = 2` (occupies **2 consecutive slots**, e.g. `seat_index: 1` reserves slots `1` and `2` for wheelchair clearance, so the next guest starts at `seat_index: 3`).
- In our example dataset above, verify that:
  - **Kapoor Family (`V_VIP` + wheelchair)** lands on **`VIP-1`** (`wheelchair_accessible: true`, closest to stage, unobstructed).
  - **Sharma Elders (`is_elderly: true`)** land on **`T03-QUIET`** (closest to `EXIT_DOOR` / `WASHROOM_ENTRY` and farthest from `DJ_SPEAKER`).
  - **Vikram Mehta** (`DO_NOT_SIT_WITH` Meera Kapoor) is never placed at the same table as the Kapoors.

---

### Method 2: Render a Visual Top-Down Seating Map (`seating_chart.png`)

Run this self-contained Python script (uses `Pillow` & `httpx`, already installed in `.venv`) to draw the entire hall, Mandap, buffet, pillars, ramps, bottleneck warnings, tables, and **exact per-seat `(x, y)` coordinates around each table's perimeter** into an image you can open on your Mac:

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

# 1. Hall boundary
draw.polygon([to_px(x, y) for x, y in hall["geometry"]["coordinates"][0]], outline=(30, 30, 30), fill=(255, 255, 255))

# 2. Zones & POIs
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

# 3. Bottleneck warnings
for bn in fp.get("bottleneck_warnings", []):
    px, py = to_px(*bn["location"]["coordinates"])
    draw.ellipse((px - 14, py - 14, px + 14, py + 14), outline=(220, 20, 20), width=3)
    draw.text((px - 45, py + 16), f"BOTTLENECK ({bn['corridor_width_m']}m)", fill=(200, 0, 0))

# 4. Tables + Individual Seat Markers around Perimeter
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
    draw.text((cx - 28, cy - 10), f"{tbl['table_code']}", fill=(10, 10, 10))
    draw.text((cx - 22, cy + 4), f"{tbl['used_seat_weight']}/{tbl['capacity']}", fill=(60, 60, 60))

    # Plot each guest at their perimeter seat_index angle
    for g in tbl["guests"]:
        angle = 2 * math.pi * ((g["seat_index"] - 1) / tbl["capacity"])
        sx_m = tx + (radius_m + 0.55) * math.cos(angle)
        sy_m = ty + (radius_m + 0.55) * math.sin(angle)
        sx, sy = to_px(sx_m, sy_m)
        s_col = (30, 110, 220) if g["is_wheelchair"] else ((210, 120, 20) if g["is_elderly"] else (40, 40, 40))
        draw.ellipse((sx - 6, sy - 6, sx + 6, sy + 6), fill=s_col)
        tag = "[WC]" if g["is_wheelchair"] else ("[ELD]" if g["is_elderly"] else "")
        draw.text((sx + 8, sy - 6), f"#{g['seat_index']} {g['full_name']} {tag}", fill=(20, 20, 20))

draw.text((PAD, 15), f"Shadi Seating Chart | {plan['status']} | Families Together: {plan['explainability']['families_kept_together_pct']}% | WC: {plan['explainability']['wheelchair_compliance_pct']}%", fill=(15, 15, 15))
img.save("seating_chart.png")
print("Saved seating_chart.png")
PYEOF

".venv/bin/python" /tmp/render_seating_map.py && open seating_chart.png
```

This opens a visual map (`seating_chart.png`) showing green wheelchair-accessible tables vs red blocked/pinched tables, red bottleneck rings, stage/buffet/ramp locations, and each guest's exact perimeter seat `#1..#8`.

---

### Method 3: Inspect Raw GeoJSON Visually in `geojson.io`

Export the floorplan `features` directly as a standard GeoJSON file and drop it onto **[geojson.io](https://geojson.io)** (or view with a VS Code GeoJSON extension):

```bash
curl -sf "$BASE/v1/events/$EVENT_ID/floorplan" -H "Authorization: Bearer $JWT" \
  | jq '{type: "FeatureCollection", features: .features}' > floorplan_export.geojson
```

---

### Method 4: Query SQLite Directly (`shadi_resolver.db`)

To audit the persisted rows directly inside your local SQLite database:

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
  g.is_elderly,
  ROUND(t.dist_stage_m, 2) AS stage_m,
  ROUND(t.dist_speaker_m, 2) AS speaker_m,
  t.wheelchair_accessible,
  t.pillar_blocked_stage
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

## 5. Automated Test Suite (`pytest`)

Run all automated unit + integration + security tests (isolated from `.env` and `shadi_resolver.db`):

```bash
# Run everything
".venv/bin/pytest" -v

# Run individual test suites
".venv/bin/pytest" -v tests/test_spatial_and_poi.py       # Geometry, Gemini POI & Pipeline B spatial tests
".venv/bin/pytest" -v tests/test_seating_solver.py        # CP-SAT determinism, joint-family splits & 422 IIS tests
".venv/bin/pytest" -v tests/test_auth_and_gemini_key.py   # JWT auth, ASGI middleware, RBAC & live Gemini key tests
".venv/bin/pytest" -v tests/test_api_mvc_e2e.py           # Full 17-endpoint & WebSocket E2E lifecycle
```

### Checklist of Critical Behaviors Verified
- [x] `401 Unauthorized` without JWT/API key; `1008` WebSocket close without `?token=`.
- [x] `403 Forbidden` when `CHECKIN_STAFF` attempts planner-only routes (`/events`, `/solve`).
- [x] Live Gemini API key support (`SHADI_GEMINI_API_KEY` or `X-Gemini-Api-Key`), `400`/`502` on `require_live_gemini: true`, and `needs_review: true` when `confidence < 0.70`.
- [x] `EXIT_DOOR` & `WHEELCHAIR_RAMP` snapped onto `HALL_BOUNDARY` exterior.
- [x] `-0.60m` wheelchair erosion (`wheelchair_accessible: false` behind `< 1.20m` corridors) & `< 1.80m` crowd bottleneck warnings.
- [x] Deterministic CP-SAT (`seed=42`): identical outputs on re-run, `seat_weight = 2` for wheelchairs, `DO_NOT_SIT_WITH` never violated, oversized joint families split across adjacent tables (`< 3.5m`), elderly away from `DJ_SPEAKER`, and `422` IIS diagnostics on impossible constraints.
- [x] QR check-in + `< 2s` walk-in placement never displaces already-seated guests.
