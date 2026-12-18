-- Shadi Seating Resolver — Aurora PostgreSQL + PostGIS DDL (Architecture.md §6.1)
CREATE EXTENSION IF NOT EXISTS postgis;
CREATE EXTENSION IF NOT EXISTS "uuid-ossp";

-- 0. Users & RBAC
CREATE TABLE users (
    user_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    email VARCHAR(255) UNIQUE NOT NULL,
    full_name VARCHAR(255) NOT NULL,
    password_hash VARCHAR(255) NOT NULL,
    role VARCHAR(32) DEFAULT 'PLANNER', -- 'HOST', 'PLANNER', 'CHECKIN_STAFF'
    is_active BOOLEAN DEFAULT TRUE,
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- 1. Venues & Events
CREATE TABLE events (
    event_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    host_user_id VARCHAR(128) NOT NULL,
    name VARCHAR(255) NOT NULL,
    event_type VARCHAR(50) NOT NULL, -- 'RECEPTION', 'SANGEET', 'HALDI', 'WEDDING'
    event_date TIMESTAMPTZ NOT NULL,
    scale_meters_per_pixel DOUBLE PRECISION,
    hall_boundary GEOMETRY(Polygon, 0), -- Local metric coordinates (meters)
    floorplan_status VARCHAR(32) DEFAULT 'PENDING_SCAN', -- 'PENDING_SCAN', 'SCANNING', 'AWAITING_HITL', 'APPROVED'
    created_at TIMESTAMPTZ DEFAULT NOW()
);

-- 2. Spatial Zones & POIs (Stage, Buffet, Exits, Ramps, Pillars, Speakers)
CREATE TABLE venue_zones (
    zone_id UUID PRIMARY KEY DEFAULT uuid_generate_v4(),
    event_id UUID REFERENCES events(event_id) ON DELETE CASCADE,
    zone_type VARCHAR(50) NOT NULL, -- 'STAGE_MANDAP', 'BUFFET_COUNTER', 'EXIT_DOOR', 'WHEELCHAIR_RAMP', 'WASHROOM_ENTRY', 'PILLAR_OBSTACLE', 'DJ_SPEAKER', 'BAR_COUNTER', 'ENTRY_ARCH'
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
    crowd_congestion_score DOUBLE PRECISION DEFAULT 0.0,
    chair_positions JSONB DEFAULT '[]'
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
