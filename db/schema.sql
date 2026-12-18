-- PostgreSQL schema for the edge inspection system.
-- Applied automatically by the docker-compose postgres init mount,
-- or manually: psql -h 127.0.0.1 -U edge -d edge_ai -f db/schema.sql

CREATE TABLE IF NOT EXISTS inspection_results (
    sequence          BIGINT PRIMARY KEY,
    camera_id         TEXT,
    decision          TEXT NOT NULL CHECK (decision IN ('PASS', 'FAIL', 'UNKNOWN')),
    confidence        REAL NOT NULL,
    model_version     INTEGER NOT NULL,
    timestamp_ns      BIGINT NOT NULL,
    reason            TEXT NOT NULL,
    defect_details    JSONB NOT NULL DEFAULT '[]'::jsonb,
    published_to_plc  BOOLEAN NOT NULL,
    shadow            BOOLEAN NOT NULL DEFAULT false,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Upgrade an existing installation without losing rows.
ALTER TABLE inspection_results ADD COLUMN IF NOT EXISTS camera_id TEXT;
ALTER TABLE inspection_results ADD COLUMN IF NOT EXISTS defect_details JSONB NOT NULL DEFAULT '[]'::jsonb;
ALTER TABLE inspection_results ADD COLUMN IF NOT EXISTS shadow BOOLEAN NOT NULL DEFAULT false;

CREATE INDEX IF NOT EXISTS idx_inspection_results_decision ON inspection_results (decision);
CREATE INDEX IF NOT EXISTS idx_inspection_results_created_at ON inspection_results (created_at DESC);

CREATE TABLE IF NOT EXISTS model_registry (
    version        INTEGER PRIMARY KEY,
    artifact_hash  TEXT NOT NULL,
    metrics        JSONB NOT NULL DEFAULT '{}'::jsonb,
    approved       BOOLEAN NOT NULL DEFAULT false,
    approved_by    TEXT,
    approved_at    TIMESTAMPTZ
);
