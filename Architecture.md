# Shadi Seating Resolver — Backend Architecture & AI Implementation Blueprint

> **Purpose:** This document is a complete, production-grade architectural specification and implementation guide for building the **Shadi Seating Resolver** backend on **AWS**. It is structured so that an AI coding assistant or engineering team can implement every microservice, database schema, spatial pipeline, and mathematical solver deterministically.

## 1. System Philosophy & Core Design Principles

1. **Ultra-Low-Token Hybrid Vision Architecture:**
    - **Never** send raw videos, multi-frame batches, or full 360° panoramas to LLMs/VLMs.

    - Use **deterministic Computer Vision & Photogrammetry** (FFmpeg, COLMAP/OpenSfM, Depth Anything V2, OpenCV, Shapely) to reconstruct the 3D scene and project a single, clean **2D Top-Down Bird's-Eye View (BEV)** + exact structural polygons.

    - Use **Single-Shot Gemini Vision API** (e.g., `gemini-2.5-flash` with Structured JSON Output) **only once per venue** on the generated 2D Top-View BEV image (annotated with a metric coordinate grid) to mark semantically complex Points of Interest (POIs) such as `STAGE_MANDAP`, `BUFFET_COUNTER`, `DJ_SPEAKER`, `EXIT_DOOR`, `WHEELCHAIR_RAMP`, and `WASHROOM_ENTRY`. This keeps token usage under **~1,500 tokens per hall scan** while eliminating the need to train custom Indian-wedding object detectors.

    - Use **Constraint Programming (Google OR-Tools CP-SAT)** for seating assignment—yielding mathematically optimal, explainable, and deterministic layouts at **zero** token cost.

2. **Deterministic Geometry & Optimization:**
    - All spatial outputs are normalized into a local 2D Cartesian metric coordinate system (meters, `SRID=0`) and serialized as canonical **GeoJSON** + **PostGIS** polygons.

    - AI-marked POI coordinates are deterministically **snapped** to the nearest CV-extracted polygon or hall perimeter edge using **Shapely**.

    - Polygon simplification (`Douglas-Peucker`), orthogonal snapping, and CP-SAT solver runs use fixed seeds and deterministic tie-breaking so identical inputs produce identical floorplans and seating charts.

3. **AWS-Native, Event-Driven & Serverless-First:**
    - Built on AWS primitives: API Gateway, Cognito, S3, EventBridge, Step Functions, Lambda (including **Lambda Managed Instances with GPU** for CV inference), AWS Batch (Spot GPUs for heavy photogrammetry), Secrets Manager (for Gemini API credentials), Aurora PostgreSQL Serverless v2 (with **PostGIS**), DynamoDB, and CloudFront.

4. **Indian Wedding ("Shadi") Domain-First:**
    - Models multi-event venues (Sangeet, Haldi, Baraat/Reception), family units (`Party`), Bride/Groom sides, VIP/Elder hierarchies, wheelchair clearances, dietary/buffet proximity, DJ/speaker noise avoidance, and crowd-flow bottlenecks.

## 2. High-Level AWS Architecture

```
[Client App (Web/Mobile)]
   │  (1) Auth (Cognito JWT) + Presigned S3 Upload (Video / 360° Panorama)
   │  (2) REST API (API Gateway HTTP API) & Real-time Updates (API Gateway WebSocket)
   ▼
┌──────────────────────────────────────────────────────────────────────────────┐
│                         AWS CONTROL & API PLANE                              │
│  API Gateway (HTTP + WS) ──► AWS Lambda (Python 3.12 / FastAPI Web Function) │
│                                  │                                           │
│                    ┌─────────────┴─────────────┐                             │
│                    ▼                           ▼                             │
│     Amazon Aurora PostgreSQL v2         Amazon DynamoDB                      │
│     (PostGIS Spatial + RSVP Graph)      (Live Check-in, WS Connections,      │
│                                          Idempotency Keys, Job Status)       │
└──────────────────────────────────────────────────────────────────────────────┘
                     │                           │
     (S3 ObjectCreated via EventBridge)          │ (Solve Request via SQS)
                     ▼                           ▼
┌────────────────────────────────────┐   ┌─────────────────────────────────────┐
│   PIPELINE A: HALL SCANNER         │   │  PIPELINE B & C: CROWD FLOW &       │
│   (AWS Step Functions Standard)    │   │  SEATING RESOLVER (Step Functions)  │
│                                    │   │                                     │
│ 1. Keyframe & Blur Filter (Lambda) │   │ 1. Spatial Graph & Wheelchair       │
│ 2. 3D SfM / Depth + Top-Down BEV   │   │    Clearance Erosion (PostGIS +     │
│    (AWS Batch - g6.xlarge Spot)    │   │    Shapely on Lambda)               │
│ 3. Geometry Masking (SAM2 on       │   │ 2. Crowd Bottleneck Simulation      │
│    Lambda Managed Instances - GPU) │   │    (NetworkX A* / Voronoi)          │
│ 4. Single-Shot Gemini Vision POI   │   │ 3. OR-Tools CP-SAT Solver           │
│    Tagger (Lambda + Secrets Mgr)   │   │    (Lambda 10GB RAM / 30m timeout   │
│ 5. Polygon Snap & Vectorizer       │   │     or ECS Fargate for >1500 pax)   │
│    (OpenCV + Shapely -> PostGIS)   │   │ 4. Persist Plan + Notify via WS/SNS │
│ 6. HITL Calibration Pause          │   └─────────────────────────────────────┘
│    (.waitForTaskToken)             │
└────────────────────────────────────┘

```

### AWS Service Selection Matrix (2026 Best Practices)

| Layer                       | AWS Service                                           | Why This Service?                                                                                                                                 |
| --------------------------- | ----------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------- |
| **Ingress & Auth**          | API Gateway (HTTP + WebSocket) + Amazon Cognito       | Native JWT validation, low latency, WebSocket push for live seating/check-in updates.                                                             |
| **Media Storage**           | Amazon S3 + CloudFront                                | Multipart presigned uploads for 4K walkthrough videos/panoramas; lifecycle rules to Glacier/expire raw video after 30 days.                       |
| **Workflow Orchestration**  | AWS Step Functions (Standard + JSONata)               | Native retries, visual state tracking, `.waitForTaskToken` for Human-in-the-Loop (HITL) floorplan approval, TestState API for CI/CD.              |
| **GPU CV Inference**        | AWS Lambda Managed Instances (GPU `g6.xlarge`)        | Event-driven GPU execution with Seekable OCI (SOCI) lazy-loaded containers; zero idle cluster management for SAM2/Depth models.                   |
| **Heavy Photogrammetry**    | AWS Batch (EC2 Spot `g6.xlarge` / `g5.2xlarge`)       | Cost-effective (up to 70% cheaper) for multi-minute COLMAP Structure-from-Motion (SfM) jobs.                                                      |
| **Semantic POI Tagging**    | Lambda + AWS Secrets Manager -> **Gemini Vision API** | Single-shot structured JSON call on the 2D BEV image (`< 1,500 tokens`); handles culturally specific areas (Mandap, Chaat/Buffet, DJ) accurately. |
| **Spatial & Relational DB** | Amazon Aurora PostgreSQL Serverless v2 + **PostGIS**  | ACID transactions for RSVPs + native 2D polygon geometry, buffering, intersection, and spatial indexing (`GIST`).                                 |
| **Hot State & Idempotency** | Amazon DynamoDB                                       | Sub-10ms reads for wedding-day QR check-ins, WebSocket connection IDs, and API idempotency locks.                                                 |
| **Seating Solver Compute**  | AWS Lambda (10 GB RAM, 30-min Event Timeout)          | 6 vCPUs for fast CP-SAT solving (< 15s for 500 guests). Overflow to ECS Fargate (16 vCPU) for mega-weddings (1,500+ guests).                      |
| **Observability**           | CloudWatch + AWS X-Ray + OpenTelemetry                | End-to-end trace IDs from S3 upload through Step Functions to solver completion.                                                                  |

## 3. Pipeline A: Hall Scanning & Deterministic Top-View Polygon Mapping

### 3.1 Input Ingestion & Scale Calibration

A major pitfall of monocular video/panorama scanning is **scale ambiguity** (a 20m hall looks identical to a 10m hall without a reference).

- **Required Input:**
    1. Walkthrough video (MP4/MOV, 1080p, 30fps, 30–120s) OR 360° Equirectangular Panorama (JPG/PNG).

    2. **Scale Anchor (Pick 1):**
        - Standard object reference (e.g., user confirms standard 6ft / 1.83m round banquet table or 2.1m exit door).

        - Printable ArUco marker (`DICT_4X4_50`, 20cm x 20cm) placed on the floor during scan (highest accuracy: $\pm 2\text{cm}$).

        - Manual 1-line distance calibration during HITL review (e.g., "This wall is 25 meters").

### 3.2 Deterministic + Single-Shot AI Processing Stages (Step Functions)

1. **Stage 1: Frame Extraction & Quality Gate (`Lambda - CPU`)**
    - Extract frames at `2 fps` via `FFmpeg`.

    - Reject blurry frames using Laplacian variance ($\sigma^2 < 100$).

    - Deduplicate stationary frames using structural similarity (`SSIM > 0.92`) to cap keyframes at **40–80 frames**.

    - _Fail-fast:_ If `< 15` sharp frames remain (e.g., pitch-black hall or extreme motion blur), fail gracefully and return actionable feedback to the user.

2. **Stage 2: 3D Reconstruction & Top-Down Orthographic Projection (`AWS Batch - GPU Spot`)**
    - **If Video:** Run **COLMAP** (deterministic feature extraction + exhaustive/sequential matching + sparse/dense reconstruction) -> Fit floor plane via **RANSAC** ($ax + by + cz + d = 0$) -> Align floor normal to $+Z$ axis -> Project point cloud onto $XY$ plane to generate a **Top-Down Orthographic Height Map & RGB Bird's-Eye View (BEV)** at `2 cm/pixel` resolution.

    - **If 360° Panorama:** Convert equirectangular image to 6 cubemap faces -> Run **Depth Anything V2 (Metric)** -> Unproject pixels into 3D point cloud -> RANSAC floor plane alignment -> Project to 2D Top-Down Occupancy Grid & RGB BEV.

3. **Stage 3: Geometry Masking (`Lambda Managed Instances - GPU`)**
    - Run **SAM2** / **OpenCV morphological segmentation** on the 2D Height Map & RGB BEV to extract exact, unlabeled geometric footprints:
        - Outer walkable perimeter (`HALL_BOUNDARY`).

        - All discrete raised furniture/fixture blobs (tables, stage platforms, counters, pillars).

    - Assign each extracted polygon a deterministic ID (`POLY_01`, `POLY_02`, ...) and render these IDs + a subtle `0..1000` normalized coordinate grid onto a temporary copy of the 2D BEV image.

4. **Stage 4: Single-Shot Gemini Vision POI Marking (`Lambda - CPU` + `Secrets Manager`)**
    - Send the single annotated 2D BEV image (max `1024x1024` JPEG) to the **Gemini Vision API** (`temperature=0.0`, strict JSON Schema `response_schema`).

    - **Prompt Objective:** Ask Gemini to:
        1. Classify the numbered polygons (`POLY_01` -> `TABLE_ROUND`, `POLY_02` -> `STAGE_MANDAP`, `POLY_03` -> `BUFFET_COUNTER`, `POLY_04` -> `PILLAR_OBSTACLE`).
        2. Mark normalized `[y, x]` (0–1000) point coordinates & confidence scores for key POIs that may not be raised blobs: `EXIT_DOOR`, `WHEELCHAIR_RAMP`, `WASHROOM_ENTRY`, `DJ_SPEAKER`, `BAR_COUNTER`, `ENTRY_ARCH`.

    - **Determinism & Safety Guardrails:**
        - `temperature = 0.0` for repeatable classifications.
        - Strict Pydantic validation on the returned JSON.
        - Any POI with `confidence < 0.70` is flagged as `NEEDS_REVIEW` for the HITL UI.
        - **Cost Control:** Only 1 image call per venue (~1,000–1,500 tokens total, `< $0.001` per scan).

5. **Stage 5: Deterministic Polygon Snapping & Vectorization (`Lambda - CPU`)**
    - Convert binary masks to vector polygons using `cv2.findContours`.

    - Simplify vertices deterministically via Douglas-Peucker (`cv2.approxPolyDP`, $\epsilon = 0.05\text{m}$).

    - Enforce topological validity using **Shapely** (`shapely.make_valid`, snap walls within $5^\circ$ to orthogonal $90^\circ$ axes).

    - **Snap AI POIs to Geometry:** Convert Gemini's `[y, x]` coordinates into metric $(X, Y)$ space; snap `EXIT_DOOR` and `WHEELCHAIR_RAMP` points to the nearest boundary edge of `HALL_BOUNDARY` using `shapely.ops.nearest_points`.

    - Store canonical **GeoJSON** in S3 (`s3://shadi-venues/{venue_id}/floorplan_v{n}.geojson`) and upsert geometries into **Aurora PostGIS**.

6. **Stage 6: Human-in-the-Loop (HITL) Verification (`.waitForTaskToken`)**
    - Step Functions pauses and emits an event to the frontend.

    - The wedding planner/host sees the interactive 2D polygon map with Gemini's pre-marked POIs, can drag vertices, confirm any `NEEDS_REVIEW` markers, verify scale, and click **Approve Floorplan**.

    - Frontend calls `POST /venues/{id}/floorplan/approve` -> Lambda invokes `SendTaskSuccess` with the task token.

## 4. Pipeline B: Spatial Graph, Accessibility & Crowd-Flow Engine

Before seating a single guest, the backend computes deterministic spatial metrics using **PostGIS + Shapely + NetworkX**.

### 4.1 Wheelchair & Accessibility Clearance Validation

- **Navigable Free Space ($F$):**

    $$
    F = P_{\text{hall}} \setminus \left(\bigcup P_{\text{obstacles}} \cup \bigcup P_{\text{tables}} \cup \bigcup P_{\text{stage}}\right)
    $$

- **Wheelchair Erosion Test:**
    - Erode $F$ by a buffer of $r = 0.60\text{m}$ (ensuring a minimum $1.20\text{m}$ **clear aisle width**; $1.50\text{m}$ turning radius at junctions):

        $$
        F_{\text{wc}} = \text{buffer}(F, -0.60)
        $$

    - A table $T_i$ is marked `wheelchair_accessible = TRUE` **if and only if**:
        1. A valid continuous path exists in $F_{\text{wc}}$ from at least one `WHEELCHAIR_RAMP` / accessible `EXIT_DOOR` to $T_i$'s perimeter.

        2. A $1.5\text{m} \times 1.5\text{m}$ clearance zone exists adjacent to $T_i$ without overlapping neighboring tables.

### 4.2 Crowd-Flow & Bottleneck Analysis

- Discretize $F$ into a `0.25m` navigation grid (or Visibility Graph / Voronoi Medial Axis).

- Run **Multi-Source Shortest Path (Dijkstra / A\*)** from every table $T_i$ to:
    - `STAGE_MANDAP` ($d_{\text{stage}}(T_i)$) + **Line-of-Sight Check** (raycast from table centroid to stage centroid; penalize if intersecting `PILLAR_OBSTACLE`).

    - `BUFFET_COUNTER` ($d_{\text{buffet}}(T_i)$)

    - `EXIT_DOOR` & `WASHROOM_ENTRY` ($d_{\text{exit}}(T_i), d_{\text{washroom}}(T_i)$)

    - `DJ_SPEAKER` ($d_{\text{speaker}}(T_i)$)

- **Congestion / Bottleneck Score:**
    - Simulate peak movement (e.g., 60% of guests moving from tables to `BUFFET_COUNTER` simultaneously).

    - Accumulate edge-betweenness centrality on the navigation grid. Any corridor with width $< 1.8\text{m}$ and high flow centrality is flagged as a `BOTTLENECK_WARNING` on the floorplan.

## 5. Pipeline C: Deterministic Seating Resolver (OR-Tools CP-SAT)

### 5.1 Mathematical Formulation

Let:

- $G$: Set of all confirmed guests (or atomic `SubParty` units).

- $P$: Set of family units (`Party`), where each $p \in P$ contains guests $g \in p$.

- $T$: Set of tables, each with seat capacity $C_t$, accessibility flag $W_t \in \{0, 1\}$, and precomputed spatial scores.

**Decision Variables:**

- $x_{g, t} \in \{0, 1\}$: $1$ if guest $g$ is assigned to table $t$, else $0$.

- $y_{p, t} \in \{0, 1\}$: $1$ if at least one member of family $p$ is seated at table $t$.

**Hard Constraints (MUST be satisfied):**

1. **Unique Assignment:** Every confirmed guest sits at exactly one table:

    $$
    \sum_{t \in T} x_{g, t} = 1 \quad \forall g \in G
    $$

2. **Table Capacity (Accounting for Wheelchairs):** A wheelchair guest consumes $w_g = 2$ seat slots (to guarantee physical space for the chair & transfer); standard guests consume $w_g = 1$:

    $$
    \sum_{g \in G} w_g \cdot x_{g, t} \le C_t \quad \forall t \in T
    $$

3. **Wheelchair Accessibility:** Wheelchair users can only be placed at validated accessible tables:

    $$
    x_{g, t} = 0 \quad \forall g \in G_{\text{wheelchair}}, \; \forall t \in T \text{ where } W_t = 0
    $$

4. **Do-Not-Sit-Together (Conflict Graph):** For any conflict pair $(g_1, g_2) \in E_{\text{conflict}}$:

    $$
    x_{g_1, t} + x_{g_2, t} \le 1 \quad \forall t \in T
    $$

5. **Locked Assignments (Incremental Re-solve):** For guests already notified or manually pinned by the host:
    $$
    x_{g, t^*} = 1 \quad \forall (g, t^*) \in L_{\text{pinned}}
    $$

**Soft Constraints (Weighted Objective Function to Maximize):**

$$
\max \; Z = \alpha_1 Z_{\text{family}} + \alpha_2 Z_{\text{elderly}} + \alpha_3 Z_{\text{vip}} + \alpha_4 Z_{\text{side}} + \alpha_5 Z_{\text{social}} - \alpha_6 Z_{\text{crowd}}
$$

- $Z_{\text{family}}$ **(Family Cohesion — Highest Weight):** Minimize the number of tables a family $p$ is split across ($\min \sum_{p, t} y_{p, t}$). If a family exceeds $C_t$ (e.g., 14 people, 8-seat tables), add a secondary bonus for placing split sub-families at **spatially adjacent tables** ($d(t_1, t_2) < 3.5\text{m}$).

- $Z_{\text{elderly}}$ **(Elderly Comfort):** Reward placing `ELDERLY` guests at tables with low $d_{\text{exit}}(t)$, low $d_{\text{washroom}}(t)$, low $d_{\text{buffet}}(t)$, and **high** $d_{\text{speaker}}(t)$ (away from DJ/speakers).

- $Z_{\text{vip}}$ **(VIP Stage Visibility):** Reward placing `V_VIP` / `VIP` guests at tables with low $d_{\text{stage}}(t)$ and unobstructed line-of-sight (`pillar_blocked = FALSE`).

- $Z_{\text{side}}$ **(Bride/Groom Side Clustering):** Encourage tables to be homogeneous by `BRIDE` or `GROOM` side (unless `MUTUAL` or explicitly linked).

- $Z_{\text{social}}$ **(`PREFER_NEAR`):** Bonus when linked friends/families sit at the same or adjacent tables.

- $Z_{\text{crowd}}$ **(Crowd Flow):** Penalize placing high-mobility/large-kid families in narrow dead-end corners; place high-traffic groups near wider aisles.

### 5.2 Determinism & Infeasibility Handling

- **Deterministic Solver Config:** Set `solver.parameters.random_seed = 42`, `solver.parameters.max_time_in_seconds = 25.0`, and `solver.parameters.num_search_workers = 1` (or `interleave_search = True` with deterministic portfolio) for reproducible outputs.

- **Infeasibility Fallback (Edge Case):** If `CP-SAT` returns `INFEASIBLE` (e.g., 520 guests RSVP'd for 500 seats, or 10 wheelchair users for 4 accessible tables):
    1. Run an automated **IIS (Irreducible Inconsistent Subsystem) Diagnostic** by relaxing hard constraints with slack variables (high penalty) to pinpoint the exact cause.

    2. Return a structured `422 Unprocessable Entity` payload: e.g., `{"reason": "WHEELCHAIR_CAPACITY_EXCEEDED", "required": 10, "available": 4, "suggested_tables_to_clear": ["T12", "T14"]}`.

## 6. Database Schema (Aurora PostgreSQL + PostGIS & DynamoDB)

### 6.1 Aurora PostgreSQL (PostGIS) DDL

```sql
CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- 1. Venues & Events
CREATE TABLE events (
    event_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    host_user_id VARCHAR(128) NOT NULL,
    name VARCHAR(255) NOT NULL,
    event_type VARCHAR(50) NOT NULL, -- 'RECEPTION', 'SANGEET', 'HALDI', 'WEDDING'
    event_date TIMESTAMPTZ NOT NULL,
    scale_meters_per_pixel DOUBLE PRECISION,
    hall_boundary GEOMETRY(Polygon, 0), -- Local metric coordinates (meters)
    floorplan_status VARCHAR(32) DEFAULT 'PENDING_SCAN', -- 'SCANNING', 'AWAITING_HITL', 'APPROVED'
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- 2. Spatial Zones & POIs (Stage, Buffet, Exits, Ramps, Pillars, Speakers)
CREATE TABLE venue_zones (
    zone_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    event_id UUID REFERENCES events(event_id) ON DELETE CASCADE,
    zone_type VARCHAR(50) NOT NULL, -- 'STAGE_MANDAP', 'BUFFET', 'EXIT', 'WHEELCHAIR_RAMP', 'WASHROOM', 'PILLAR', 'DJ_SPEAKER'
    label VARCHAR(100),
    geom GEOMETRY(Geometry, 0) NOT NULL, -- Polygon for zones, Point for doors/ramps/speakers
    ai_confidence DOUBLE PRECISION, -- Populated by Gemini Vision POI Tagger
    needs_review BOOLEAN DEFAULT FALSE,
    metadata JSONB DEFAULT '{}'
);
CREATE INDEX idx_venue_zones_geom ON venue_zones USING GIST (geom);

-- 3. Tables (Precomputed Spatial Attributes)
CREATE TABLE venue_tables (
    table_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    event_id UUID REFERENCES events(event_id) ON DELETE CASCADE,
    table_code VARCHAR(32) NOT NULL, -- 'T01', 'VIP-1'
    capacity INT NOT NULL CHECK (capacity > 0),
    geom GEOMETRY(Polygon, 0) NOT NULL,
    centroid GEOMETRY(Point, 0) GENERATED ALWAYS AS (ST_Centroid(geom)) STORED,
    wheelchair_accessible BOOLEAN DEFAULT FALSE,
    pillar_blocked_stage BOOLEAN DEFAULT FALSE,
    dist_stage_m DOUBLE PRECISION,
    dist_buffet_m DOUBLE PRECISION,
    dist_exit_m DOUBLE PRECISION,
    dist_washroom_m DOUBLE PRECISION,
    dist_speaker_m DOUBLE PRECISION,
    crowd_congestion_score DOUBLE PRECISION DEFAULT 0.0
);
CREATE INDEX idx_venue_tables_geom ON venue_tables USING GIST (geom);

-- 4. Guest Families (Parties) & Guests
CREATE TABLE guest_parties (
    party_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    event_id UUID REFERENCES events(event_id) ON DELETE CASCADE,
    family_name VARCHAR(255) NOT NULL,
    side VARCHAR(20) NOT NULL, -- 'BRIDE', 'GROOM', 'MUTUAL'
    vip_tier VARCHAR(20) DEFAULT 'STANDARD' -- 'V_VIP', 'VIP', 'STANDARD'
);

CREATE TABLE guests (
    guest_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    event_id UUID REFERENCES events(event_id) ON DELETE CASCADE,
    party_id UUID REFERENCES guest_parties(party_id) ON DELETE SET NULL,
    full_name VARCHAR(255) NOT NULL,
    rsvp_status VARCHAR(20) DEFAULT 'PENDING', -- 'CONFIRMED', 'DECLINED', 'PENDING', 'WALK_IN'
    is_wheelchair BOOLEAN DEFAULT FALSE,
    is_elderly BOOLEAN DEFAULT FALSE,
    needs_highchair BOOLEAN DEFAULT FALSE,
    seat_weight INT GENERATED ALWAYS AS (CASE WHEN is_wheelchair THEN 2 ELSE 1 END) STORED,
    pinned_table_id UUID REFERENCES venue_tables(table_id) ON DELETE SET NULL
);

-- 5. Social Constraints (Must Sit With / Do Not Sit With)
CREATE TABLE guest_constraints (
    constraint_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    event_id UUID REFERENCES events(event_id) ON DELETE CASCADE,
    guest_a_id UUID REFERENCES guests(guest_id) ON DELETE CASCADE,
    guest_b_id UUID REFERENCES guests(guest_id) ON DELETE CASCADE,
    constraint_type VARCHAR(32) NOT NULL, -- 'MUST_SIT_WITH', 'PREFER_NEAR', 'DO_NOT_SIT_WITH'
    weight INT DEFAULT 100
);

-- 6. Versioned Seating Plans
CREATE TABLE seating_plans (
    plan_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    event_id UUID REFERENCES events(event_id) ON DELETE CASCADE,
    version INT NOT NULL,
    status VARCHAR(32) NOT NULL, -- 'OPTIMAL', 'FEASIBLE', 'INFEASIBLE'
    objective_score DOUBLE PRECISION,
    solver_time_ms INT,
    is_active BOOLEAN DEFAULT FALSE,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

CREATE TABLE seat_assignments (
    plan_id UUID REFERENCES seating_plans(plan_id) ON DELETE CASCADE,
    guest_id UUID REFERENCES guests(guest_id) ON DELETE CASCADE,
    table_id UUID REFERENCES venue_tables(table_id) ON DELETE CASCADE,
    seat_index INT, -- 1..capacity around perimeter
    PRIMARY KEY (plan_id, guest_id)
);
```

### 6.2 DynamoDB Table (`ShadiLiveState`)

- **Partition Key (`PK`)** | **Sort Key (`SK`)**

- `EVENT#{event_id}` | `CHECKIN#{guest_id}` -> Fast wedding-day QR scan check-ins (`checked_in_at`, `assigned_table_code`).

- `WS#{event_id}` | `CONN#{connection_id}` -> Active WebSocket clients for live floorplan/solver updates.

- `IDEMPOTENCY#{key}` | `META` -> TTL-backed (24h) idempotency guard for RSVP webhooks and solver triggers.

## 7. API Contracts (REST & WebSocket)

### REST Endpoints (API Gateway HTTP API)

- `POST /v1/events` — Create event.

- `POST /v1/events/{id}/scan/upload-url` — Returns S3 Presigned URL for video/panorama + `scan_job_id`.

- `GET /v1/events/{id}/floorplan` — Returns canonical GeoJSON of hall, zones, Gemini-marked POIs (with confidence flags), tables, wheelchair paths, and bottleneck warnings.

- `POST /v1/events/{id}/floorplan/approve` — Accepts HITL polygon/POI edits, resumes Step Functions task token, triggers Pipeline B (Spatial Graph).

- `POST /v1/events/{id}/rsvps/bulk` — Idempotent bulk import of families, guests, accessibility flags, and constraints.

- `POST /v1/events/{id}/solve` — Triggers Pipeline C (CP-SAT Solver). Supports `mode: "FULL" | "INCREMENTAL_DELTA"`.

- `GET /v1/events/{id}/seating-plans/active` — Returns active seating chart + explainability metrics (e.g., `families_kept_together_pct`, `wheelchair_compliance: 100%`).

- `POST /v1/events/{id}/walk-in` — Fast-path (< 2s) delta assignment for unannounced wedding-day guests without disturbing seated guests.

## 8. Edge Cases & SDE-III Failure Mode Mitigations

1. **Dark / Reflective Banquet Halls (Chandeliers, Mirrors):**
    - _Mitigation:_ CLAHE histogram equalization before feature extraction; reject mirror-induced outlier points outside the convex hull of the floor plane; HITL review catches any residual artifacts.

2. **Gemini API Timeout / Rate-Limit / Hallucinated Coordinates:**
    - _Mitigation:_ Step Functions exponential backoff retry policy (`MaxAttempts: 3`). If Gemini fails or returns out-of-bounds coordinates, discard invalid points and still proceed to HITL with raw polygons so the host can drop pins manually (graceful degradation).

3. **Oversized Indian Joint Families (e.g., 18 people, 8-seat tables):**
    - _Mitigation:_ Solver automatically splits families $> C_t$ into balanced sub-units and maximizes spatial adjacency between their assigned tables.

4. **Last-Minute Walk-Ins & No-Shows:**
    - _Mitigation:_ Reserve a configurable `5%` buffer capacity (or `buffer_seats` per table) during initial solve. Wedding-day walk-ins use `mode="INCREMENTAL_DELTA"` with all checked-in guests locked (`pinned_table_id`).

5. **Solver Timeout on Mega-Weddings (2,000+ Guests):**
    - _Mitigation:_ Two-phase hierarchical solve: Phase 1 assigns `Party` units to `Zone/Cluster` (seconds); Phase 2 assigns guests to exact tables within clusters in parallel. CP-SAT always returns the best `FEASIBLE` solution found before `max_time_in_seconds`.

6. **Security & Privacy:**
    - All S3 buckets encrypted with KMS (`SSE-KMS`); raw venue videos auto-expire via S3 Lifecycle Policy after 30 days; Gemini API keys stored in **AWS Secrets Manager**; VPC Endpoints (PrivateLink) for S3, DynamoDB, and Step Functions; Cognito RBAC separating `HOST`, `PLANNER`, and `CHECKIN_STAFF`.

## 9. AI Implementation Guide (Repository Structure & Build Order)

Use the following monorepo layout when generating code:

```
shadi-seating-resolver/
├── infra/                      # AWS CDK (Python or TypeScript)
│   ├── stacks/
│   │   ├── network_db_stack.py # VPC, Aurora PostGIS, DynamoDB, Secrets Manager
│   │   ├── media_cv_stack.py   # S3, Batch (GPU Spot), Lambda Managed Instances (GPU)
│   │   ├── workflow_stack.py   # Step Functions (Pipeline A & B/C)
│   │   └── api_stack.py        # API Gateway HTTP/WS, Cognito, Lambda Web Functions
├── services/
│   ├── api/                    # FastAPI app (RSVP, Floorplan CRUD, HITL, Walk-in)
│   ├── cv_pipeline/            # Dockerfiles (CUDA/PyTorch) for COLMAP, DepthAnythingV2, SAM2
│   ├── poi_tagger/             # Single-shot Gemini Vision API client + coordinate grid overlay + Shapely snapper
│   ├── spatial_engine/         # Shapely + NetworkX + PostGIS (Wheelchair erosion, A* crowd flow)
│   └── seating_solver/         # Google OR-Tools CP-SAT model + IIS infeasibility diagnostics
├── shared/
│   ├── schemas/                # Pydantic models, Gemini response_schema & GeoJSON contracts
│   └── db/                     # SQLAlchemy + GeoAlchemy2 models & Alembic migrations
└── tests/
    ├── unit/                   # Deterministic solver, POI snapper & polygonizer tests
    ├── integration/            # Step Functions TestState API & PostGIS container tests
    └── fixtures/               # Synthetic 500-guest Indian wedding datasets & GeoJSON halls
```

### Recommended Implementation Order for AI Assistants

1. **Step 1:** Implement `shared/schemas/` (Pydantic, Gemini Vision `response_schema`, GeoJSON) and `shared/db/` (PostGIS DDL + Alembic).

2. **Step 2:** Implement `services/poi_tagger/` (coordinate grid overlay on 2D BEV -> Gemini Vision Structured Output -> Shapely boundary/polygon snapping).

3. **Step 3:** Implement `services/spatial_engine/` with unit tests verifying wheelchair $0.60\text{m}$ erosion and A\* distance matrices on synthetic GeoJSON halls.

4. **Step 4:** Implement `services/seating_solver/` (OR-Tools CP-SAT) with deterministic seed tests covering family cohesion, wheelchair weight=2, elderly noise avoidance, and infeasibility diagnostics.

5. **Step 5:** Implement `services/api/` (FastAPI) and `services/cv_pipeline/` (FFmpeg -> COLMAP/Depth -> SAM2 -> OpenCV/Shapely).

6. **Step 6:** Wire everything together in `infra/` using AWS CDK, including Step Functions state machines, Secrets Manager for the Gemini API key, and least-privilege IAM roles.
