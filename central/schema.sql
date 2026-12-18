-- Central control plane schema (SQLite). The same logical tables map to the
-- PostgreSQL deployment described in docs/ARCHITECTURE.md §8; SQLite keeps the
-- service self-contained for local validation and single-host installs.

CREATE TABLE IF NOT EXISTS audit_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    timestamp   TEXT NOT NULL,
    actor       TEXT NOT NULL,
    role        TEXT NOT NULL,
    action      TEXT NOT NULL,
    payload     TEXT NOT NULL,
    prev_hash   TEXT NOT NULL,
    hash        TEXT NOT NULL UNIQUE
);

CREATE TABLE IF NOT EXISTS models (
    version               INTEGER PRIMARY KEY,
    artifact_sha256       TEXT NOT NULL UNIQUE,
    artifact_size         INTEGER NOT NULL DEFAULT 0,
    storage_uri           TEXT NOT NULL DEFAULT '',
    training_data_sha256  TEXT NOT NULL DEFAULT '',
    metrics               TEXT NOT NULL DEFAULT '{}',
    state                 TEXT NOT NULL CHECK (state IN
        ('DEVELOPED','VALIDATED','SHADOW','CANARY','ACTIVE','DEPRECATED')),
    created_at            TEXT NOT NULL,
    created_by            TEXT NOT NULL,
    updated_at            TEXT NOT NULL,
    updated_by            TEXT NOT NULL,
    times_active          INTEGER NOT NULL DEFAULT 0,
    last_active_at        TEXT
);

CREATE TABLE IF NOT EXISTS model_transitions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    version        INTEGER NOT NULL REFERENCES models(version),
    from_state     TEXT NOT NULL,
    to_state       TEXT NOT NULL,
    actor          TEXT NOT NULL,
    record_json    TEXT NOT NULL,
    esign_json     TEXT NOT NULL,
    created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS config_bounds (
    line_id        TEXT PRIMARY KEY,
    bounds_json    TEXT NOT NULL,
    signer         TEXT NOT NULL,
    meaning        TEXT NOT NULL,
    signature_json TEXT NOT NULL,
    updated_by     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS line_configs (
    line_id        TEXT NOT NULL,
    config_version INTEGER NOT NULL,
    config_json    TEXT NOT NULL,
    status         TEXT NOT NULL CHECK (status IN ('ACTIVE','SUPERSEDED')),
    signer         TEXT NOT NULL,
    meaning        TEXT NOT NULL,
    signature_json TEXT NOT NULL,
    created_by     TEXT NOT NULL,
    created_at     TEXT NOT NULL,
    PRIMARY KEY (line_id, config_version)
);

CREATE TABLE IF NOT EXISTS archive_blobs (
    sha256          TEXT PRIMARY KEY,
    size            INTEGER NOT NULL,
    storage_path    TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    retention_until TEXT NOT NULL,
    legal_hold      INTEGER NOT NULL DEFAULT 0,
    purged_at       TEXT,
    last_accessed   TEXT
);

CREATE TABLE IF NOT EXISTS archive_records (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    line_id         TEXT NOT NULL,
    kind            TEXT NOT NULL,
    sequence_id     INTEGER,
    sha256          TEXT NOT NULL REFERENCES archive_blobs(sha256),
    metadata_json   TEXT NOT NULL,
    created_at      TEXT NOT NULL,
    retention_until TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS metric_samples (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    line_id     TEXT NOT NULL,
    timestamp   TEXT NOT NULL,
    payload     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS validation_reports (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id    TEXT NOT NULL UNIQUE,
    protocol     TEXT NOT NULL,
    status       TEXT NOT NULL CHECK (status IN ('PASS', 'FAIL')),
    operator     TEXT NOT NULL,
    reviewer     TEXT,
    report_json  TEXT NOT NULL,
    created_at   TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_archive_records_line ON archive_records (line_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_audit_events_id ON audit_events (id);
CREATE INDEX IF NOT EXISTS idx_metric_samples_line ON metric_samples (line_id, id DESC);
CREATE INDEX IF NOT EXISTS idx_validation_reports_protocol ON validation_reports (protocol, id DESC);
