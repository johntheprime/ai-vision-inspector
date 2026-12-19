# Central control plane

Chinese version: [CENTRAL.zh-CN.md](CENTRAL.zh-CN.md)

The central control plane is a self-contained Python 3.10+ service (standard library only, SQLite) under `central/`. It implements the GxP controls described in `ARCHITECTURE.md` §8 and §9:

- e-signed model registry with staged promotion and rollback;
- per-line configuration bounded by an e-signed approved range;
- append-only, hash-chained audit trail;
- content-addressed archive with retention enforcement and legal hold;
- fleet monitoring from edge Prometheus metrics;
- IQ / OQ / PQ validation lifecycle with dual-signed reports;
- cross-record e-signature verification.

The edge node stays advisory: the central plane never writes PLC registers or owns safety interlocks.

## Quick start

```bash
export CENTRAL_SIGNING_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"

python3 -m central.server --db central/central.db --archive-dir central/archive --port 8090
curl http://127.0.0.1:8090/health
curl -H 'X-User: admin1' -H 'X-Role: administrator' http://127.0.0.1:8090/api/v1/models

python3 -m central.validation run --protocol ALL --operator qa1 \
  --key "$CENTRAL_SIGNING_KEY" --reviewer qa2 --output central_validation.json
python3 -m central.validation verify central_validation.json --key "$CENTRAL_SIGNING_KEY"

python3 -m unittest central.test_central central.test_validation -v
```

The execution key must be at least 16 characters and must not be a documented placeholder (`central-dev-key`, `CHANGE_ME...`) for IQ to pass. Generate it with `secrets.token_hex(32)`, store it outside the repository, and back it up: without it, stored signatures cannot be verified. `--signing-key` overrides `CENTRAL_SIGNING_KEY`.

## Modules

| File | Responsibility |
|---|---|
| `schema.sql` | SQLite tables; the same logical tables map to the PostgreSQL deployment |
| `esign.py` | Canonical JSON and HMAC-SHA256 signatures binding algorithm, record, signer, meaning and timestamp |
| `audit.py` | Append-only, hash-chained audit events and chain verification |
| `registry.py` | Versioned model artifacts, staged state machine, e-signed transitions and rollback |
| `config_service.py` | E-signed bounds and per-line configs validated inside those bounds |
| `archive.py` | Content-addressed blob store, retention expiry, legal hold, dry-run purge |
| `monitoring.py` | Edge Prometheus parsing, derived latency quantiles, alert rules, fleet exposition |
| `validation.py` | IQ/OQ/PQ protocol runner, signed reports, reviewer counter-signature, storage |
| `verification.py` | Scans every stored signature and reports failures by artifact kind |
| `server.py` | HTTP API over `ThreadingHTTPServer`, RBAC headers, JSON error contract |
| `service.py` | Wires all modules to one SQLite database and signing key |

## Authentication and RBAC

Every `/api/v1/*` request requires two headers: `X-User` (identity) and `X-Role` (`operator`, `reviewer`, `qa`, or `administrator`). Missing or unknown values return `401`; insufficient permissions return `403`. The headers are a LAN-scope contract, not authentication — terminate TLS and authenticate users at a reverse proxy or site identity provider in front of the service.

| Role | Permissions |
|---|---|
| `operator` | `read` |
| `reviewer` | `read`, `audit_read` |
| `qa` | `read`, `audit_read`, `esign` |
| `administrator` | `read`, `audit_read`, `esign`, `admin` |

E-signed mutations require a non-empty `meaning` and a `signer` that matches `X-User` (the signer defaults to the requesting user). Errors use `{"error": "..."}` with status `400`, `401`, `403`, `404`, `409`, or `500`.

## HTTP API summary

| Endpoint | Permission | Description |
|---|---|---|
| `GET /health` | public | Liveness |
| `GET /metrics` | public | Fleet metrics in Prometheus exposition format |
| `GET /api/v1/models` | read | List models, active version, rollback candidates |
| `POST /api/v1/models` | admin | Register an artifact (`version`, 64-hex `artifact_sha256`, optional metadata/metrics) |
| `GET /api/v1/models/{version}` | read | Model detail with signed transitions |
| `POST /api/v1/models/{version}/transition` | esign | E-signed state transition (`state`, `meaning`) |
| `POST /api/v1/models/{version}/rollback` | esign | Roll back to a previously active model |
| `GET /api/v1/lines/{line_id}/config` | read | Active config, config and bounds signature validity |
| `GET /api/v1/lines/{line_id}/config/history` | read | Config versions including superseded |
| `PUT /api/v1/lines/{line_id}/bounds` | esign | Set e-signed approved bounds |
| `PUT /api/v1/lines/{line_id}/config` | esign | Update config inside the approved bounds |
| `GET /api/v1/archive/records?line_id=&limit=` | read | List archive records and stats |
| `POST /api/v1/archive/records` | read | Store content-addressed record (optional `content_base64`, `retention_days`) |
| `GET /api/v1/archive/blobs/{sha256}` | read | Blob metadata with `verified` content hash |
| `POST /api/v1/archive/blobs/{sha256}/legal-hold` | admin | Set/release legal hold (`hold: true|false`) |
| `POST /api/v1/archive/blobs/{sha256}/purge` | admin | Purge one expired, non-held blob |
| `POST /api/v1/archive/purge` | admin | Purge all expired blobs; `dry_run: true` previews |
| `POST /api/v1/monitoring/ingest` | read | Ingest edge Prometheus text for `line_id` |
| `GET /api/v1/monitoring/summary?line_id=` | read | Latest per-line metrics and alerts |
| `POST /api/v1/validation/runs` | esign | Run `IQ`, `OQ`, `PQ`, or `ALL`; stores signed report |
| `GET /api/v1/validation/reports?protocol=&limit=` | read | List stored reports with signature validity |
| `POST /api/v1/validation/reports/{report_id}/review` | esign | Counter-sign a report as independent reviewer |
| `GET /api/v1/verification/esignatures` | audit_read | Verify all stored signatures |
| `GET /api/v1/audit?limit=` | audit_read | Recent audit events |
| `GET /api/v1/audit/verify` | audit_read | Verify the hash chain and report `first_bad_id` |

## Model registry

States: `DEVELOPED → VALIDATED → SHADOW → CANARY → ACTIVE → DEPRECATED`.

- Registration requires a positive integer `version` and a 64-character lowercase hex `artifact_sha256`; duplicate versions or artifact hashes return `409`.
- Allowed transitions are staged: `DEVELOPED→VALIDATED`; `VALIDATED→SHADOW|DEPRECATED`; `SHADOW→CANARY|DEPRECATED`; `CANARY→ACTIVE|DEPRECATED`; `ACTIVE→DEPRECATED`. Any other transition returns `409`.
- Promoting a model to `ACTIVE` auto-deprecates the previous `ACTIVE` model with its own signed transition and increments `times_active`.
- Each transition is signed over `{version, from_state, to_state, signed_at, artifact_sha256, ...}`; `verify_transition` detects tampering.
- Rollback (`POST .../rollback`) targets a `DEPRECATED` model that was previously `ACTIVE`, deprecates the current model, reactivates the target, and records both transitions plus an audit event. `rollback_candidates` lists the last two previously active models.

## Bounded per-line configuration

Bounds are approved and e-signed per line:

```json
{
  "thresholds": {
    "contamination": {"min": 0.3, "max": 0.9},
    "flaw": {"min": 0.4, "max": 0.95},
    "anomaly": {"min": 0.35, "max": 0.9}
  },
  "roi": {
    "x": {"min": 0, "max": 1000},
    "y": {"min": 0, "max": 1000},
    "w": {"min": 32, "max": 1024},
    "h": {"min": 32, "max": 1024}
  }
}
```

Configs must stay inside approved bounds:

```json
{
  "thresholds": {"contamination": 0.6, "flaw": 0.65, "anomaly": 0.55},
  "roi": {"x": 10, "y": 20, "w": 640, "h": 480},
  "preprocess": {"tile_size": 224, "stride": 112}
}
```

All three thresholds are required and must lie within their bounds; unknown keys are rejected. If ROI bounds are approved, `roi` with `x`, `y`, `w`, `h` is required and range-checked (`w`, `h` positive). `preprocess` accepts positive integers `tile_size` and `stride`. Each update gets the next `config_version`, marks the previous config `SUPERSEDED`, and signs `{line_id, config_version, config}`. Config updates are refused if the stored bounds signature is invalid. Out-of-range input returns `400` with the bound in the message.

## Audit trail

Every state change appends an `audit_events` row with `timestamp`, `actor`, `role`, `action`, `payload`, `prev_hash` and `hash`, where `hash = SHA-256(canonical({timestamp, actor, role, action, payload, prev_hash}))` and the first event chains from 64 zeros. There is no update or delete API. `GET /api/v1/audit/verify` walks the chain and returns `{"valid": bool, "count": N, "first_bad_id": id|null}`.

## Archive, retention and legal hold

- `store` writes content (or the canonical metadata bytes) under its SHA-256, deduplicating identical blobs, and records `retention_days` (default configured, 365). Re-storing an active blob extends its retention; re-storing a purged digest restores it under a new window.
- `purge_expired(now, dry_run)` deletes files and marks `purged_at` for blobs whose `retention_until <= now` and whose `legal_hold` is off. `dry_run` returns `would_purge` and the candidate hashes without touching disk or the database.
- `request_purge` refuses active retention (`409`), legal-hold blobs (`409`), and is idempotent for already-purged blobs.
- `set_legal_hold` blocks expiry and manual purge until released; purges and holds are audited. `stats` reports active/held blob counts and active bytes.

## Fleet monitoring

`POST /api/v1/monitoring/ingest` accepts raw edge `GET /metrics` text, parses Prometheus samples, and stores a derived snapshot per line: units by decision, units/min, p50/p99 decision latency interpolated from histogram buckets, failure counters, model version, shadow mode, and PLC health. The summary evaluates alert rules per line:

| Alert | Severity | Rule |
|---|---|---|
| `plc_unhealthy` | critical | `edge_plc_healthy == 0` (fail-closed condition) |
| `latency_p99_high` | warning | decision latency p99 > 0.5 s |
| `camera_qc_failures` | warning | camera QC failures > 0 |
| `shadow_mode_active` | info | line in shadow mode (no production authority) |

`GET /metrics` exposes `central_lines`, `central_units_total{line_id,decision}`, `central_units_per_minute`, `central_latency_p50_seconds`, `central_latency_p99_seconds`, `central_plc_errors_total`, `central_camera_qc_failures_total`, `central_shadow_mode`, and `central_model_version_info{line_id,version}`.

## Validation lifecycle (IQ / OQ / PQ)

Every check runs against a fresh temporary SQLite database and archive directory, so qualification never mutates production data. Reports use schema `validation.report.v1` and contain: `report_id`, `protocol`, `system`, `operator`, `executed_at`, `checks[]` (`id`, `protocol`, `title`, `status`, `detail`, `duration_ms`), `summary` (`total`, `passed`, `failed`, `status`), and `signature`. The executing operator signs the report body; a different reviewer adds `review_signature` over the body plus execution signature. Any tampering invalidates verification.

| Protocol | Check id | What it proves |
|---|---|---|
| IQ | `iq.runtime` | Supported Python (3.10+) and platform |
| IQ | `iq.signing_key` | Site-specific key (>= 16 chars, non-placeholder) and sign/verify round trip |
| IQ | `iq.schema` | Fresh schema applies, all required tables exist, audit chain starts valid |
| IQ | `iq.archive` | Archive directory writable, content-addressed round trip verified |
| IQ | `iq.utc_clock` | Timezone-aware UTC clock, drift < 5 s |
| OQ | `oq.model_registry` | Staged promotion gates, invalid transition and duplicate artifact rejection, e-signature binding |
| OQ | `oq.model_rollback` | Supersede on activation, e-signed rollback, all transition signatures valid |
| OQ | `oq.bounded_config` | Bounds signature, out-of-range rejection, versioning/supersede, tamper detection |
| OQ | `oq.audit_chain` | Hash chain verifies and detects a modified audit payload at the exact event id |
| OQ | `oq.monitoring` | Ingest, histogram p50/p99, all alert rules, fleet exposition |
| OQ | `oq.archive_retention` | Dry-run preview accuracy, expiry purge, legal hold blocks purge, release purges |
| PQ | `pq.production_campaign` | 7-day two-line campaign: model lifecycle, bounds/config, 28 metric samples, archive records, chained audit, signature scan |
| PQ | `pq.ingest_throughput` | 200 metric samples ingested within 15 s |
| PQ | `pq.retention` | Mixed 30/365-day policies, legal hold preserved, audit chain intact |
| PQ | `pq.esign_roundtrip` | Dual-signature report round trip and tampered-summary rejection |

CLI:

```bash
# Execute ALL protocols, counter-sign as reviewer, store in central DB
python3 -m central.validation run --protocol ALL --operator qa1 --reviewer qa2 \
  --key "$CENTRAL_SIGNING_KEY" --db central/central.db --output validation.json
# Verify signatures on a report file (exit 0 valid, 2 invalid)
python3 -m central.validation verify validation.json --key "$CENTRAL_SIGNING_KEY"
```

Exit codes for `run`: `0` all checks passed, `1` at least one check failed (for example IQ with the default development key). Via HTTP, `POST /api/v1/validation/runs` runs the protocol with the service signing key and stores the report; `POST .../reports/{report_id}/review` adds the reviewer signature (must differ from the operator; a second review returns `409`). Stored reports and review signatures raise `validation.report` / `validation.review` audit events.

## E-signature verification

`GET /api/v1/verification/esignatures` (or `python3 -m central.verification --db central/central.db --archive-dir central/archive --signing-key "$CENTRAL_SIGNING_KEY"`) verifies every stored `model_transition`, `line_config`, `config_bounds`, `validation_report`, and `validation_review` signature. It returns `{"valid": bool, "checked": N, "failures": [{"kind", "ref", "signer"}], "by_kind": {...}}`; the CLI exits `1` when any signature is invalid.

## Operating notes

- Host service: copy `deploy/central.service` to `/etc/systemd/system/`, create `/etc/edge-ai/central.env` with `CENTRAL_SIGNING_KEY=<secret>` (mode `0600`), and enable the unit. Default state paths are `/var/lib/edge-ai/central.db` and `/var/lib/edge-ai/archive`.
- Back up the SQLite database, the archive directory, and the signing key together; restore is verified by running the signature scan and `GET /api/v1/audit/verify`.
- Run the service behind a TLS-terminating reverse proxy that injects trusted `X-User` and `X-Role` headers from the site identity provider; do not expose `/api/v1/` directly to untrusted networks.
- SQLite suits single-host installs and local qualification. For multi-host or HA deployments the schema maps to PostgreSQL (see `ARCHITECTURE.md` §8), with object storage replacing the local archive directory.
- Edge-to-central automation is not wired yet: edge nodes expose `/metrics` and the MES outbox, while the central plane accepts metrics and archive records through its API/CLI. A push agent or gRPC/S3 transport is a deployment integration.
