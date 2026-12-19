# HTTP API

中文版本：[API.zh-CN.md](API.zh-CN.md)

The edge service listens on port 8080 by default. nginx proxies `/api/` to it and serves the Vue dashboard.

| Endpoint | Description |
|---|---|
| `GET /api/health` | Liveness and PLC health |
| `GET /api/status` | Lifetime counters, uptime, model version, backend names, `shadow_mode`, last decision |
| `GET /api/results?limit=20` | Newest unit decisions, including defect details |
| `GET /api/defects?limit=20` | Newest FAIL/UNKNOWN decisions with defect details |
| `GET /api/review?status=<pending/all>&limit=50` | Human review queue for shadow-mode and UNKNOWN units |
| `POST /api/review/{sequence}` | Record an e-signed human disposition (`PASS` / `FAIL`) |
| `GET /api/mes/records?since=0&limit=100` | MES/eBR export spool (`ebr.inspection.v1`) by offset |
| `GET /metrics` | Prometheus exposition: decision counters, latency histogram, failure counters, health, mode, model version |

`limit` is clamped to 1–200. API responses are `application/json; charset=utf-8`; `/metrics` is `text/plain; version=0.0.4; charset=utf-8`.

## Prometheus metrics

`GET /metrics` exposes `edge_units_total{decision="PASS|FAIL|UNKNOWN"}`, `edge_units_per_minute`, `edge_uptime_seconds`, `edge_shadow_mode`, `edge_plc_healthy`, `edge_model_version_info{version="N"}`, counters `edge_plc_errors_total`, `edge_camera_timeouts_total`, `edge_camera_qc_failures_total`, `edge_preprocessing_failures_total`, `edge_inference_failures_total`, `edge_deadline_misses_total`, `edge_journal_failures_total`, `edge_uplink_failures_total`, and the `edge_decision_latency_seconds` histogram (trigger-to-emit, 0.05–2 s buckets plus `+Inf`). The endpoint is intentionally outside `/api/` so a scrape proxy can expose it on the monitoring network.

## Result object

```json
{
  "sequence": 184,
  "camera": "SIM-CAM-01",
  "decision": "FAIL",
  "confidence": 0.81,
  "model_version": 1,
  "timestamp_ns": 1765881234567890000,
  "reason": "contamination 0.912000 > 0.550000; surface flaw 0.731000 > 0.550000",
  "defects": [
    {
      "type": "contamination",
      "score": 0.912,
      "threshold": 0.55,
      "tile_index": 5,
      "tile_rect": [448, 96, 224, 224],
      "reason": "contamination 0.912 > 0.55 at tile 5 rect=[448,96,224,224]"
    }
  ],
  "published_to_plc": true,
  "shadow": false
}
```

- `camera` is the originating frame source. The simulator reports `SIM-CAM-01`; the MVS backend reports `HIK-CAM-<device_index>`. In a multi-camera line this is the field to filter on when asking "which camera caused it".
- `reason` is the human-readable unit-level explanation. `defects` is the structured breakdown: one entry per failed class (contamination, flaw, anomaly), or a single `system` entry for UNKNOWN results caused by camera, inference, deadline or PLC faults.
- `tile_index` and `tile_rect` locate the suspicious patch in source pixels. They use the same tiling geometry as `Preprocessor`.
- `shadow` is `true` when `decision.shadow_mode=true` ran the unit: the decision was recorded for human disposition, `published_to_plc` is always `false`, and the PLC was never commanded. `/api/status` reports the active mode as `"shadow_mode": true|false`.
- PASS results have an empty `defects` array. `/api/defects` omits PASS results entirely.

The same `camera`, `defects`, `thresholds` and `shadow` fields are written to `journal.jsonl` (thresholds and the shadow flag are part of the checksum) and, with `database.backend=postgres`, to `inspection_results.camera_id`, `inspection_results.defect_details` (JSONB) and `inspection_results.shadow`.

## MES / eBR export

Every result is appended to the MES outbox (`mes.path`, `mes.line_id`) as a `record_type=inspection` record; each signed human disposition appends a linked `record_type=review` record. `GET /api/mes/records` returns a paged envelope:

```json
{"schema": "ebr.inspection.v1", "line_id": "LINE-01", "total": 2, "since": 0, "next_since": 2, "records": [ ... ]}
```

`since` is a zero-based record offset (default 0), `limit` is clamped to 1–500 (default 100). Inspection records include `sequence`, `camera`, `decision`, `confidence`, `model_version`, `timestamp_ns`, `thresholds` (contamination/flaw/anomaly), `reason`, `defects`, `published_to_plc` and `shadow`; review records include `model_decision`, `disposition`, `operator`, `review_reason`, `meaning`, `signature` and `reviewed_at_ns`. The spool is append-only on disk, so consumers can resume from `next_since`. Config: `[mes] enabled`, `path`, `line_id`.

## Human review queue

Every shadow-mode and UNKNOWN result is enqueued in `ReviewQueue` and persisted to `review.jsonl` as append-only `queued` / `reviewed` events. `GET /api/review` returns items with model decision, camera, reason, defects, `status` (`pending` / `reviewed`), `disposition`, `operator`, `review_reason`, `meaning`, `signature`, `signature_valid` and timestamps.

`POST /api/review/{sequence}` records the human disposition:

```json
{"disposition": "PASS", "operator": "alice", "reason": "manual check, no visible contamination", "meaning": "human disposition"}
```

- `disposition` must be `PASS` or `FAIL`; `operator` and `reason` are required, `meaning` defaults to `human disposition`.
- The edge node computes an HMAC-SHA256 signature over `sequence|disposition|operator|reason|meaning|reviewed_at_ns` using `review.signing_key`. `signature_valid` reports verification on read.
- A reviewed disposition is immutable: a second POST returns `409`. Unknown sequence returns `404`; invalid fields return `400`.
- `GET /api/status` includes `review_pending`; `/metrics` exposes `edge_review_pending` and `edge_review_reviewed_total`.
- Config keys: `[review] enabled`, `path`, `signing_key` (replace the default key in production).

## Central control plane API

The central service (`python3 -m central.server`) listens on port 8090 by default and exposes `/health`, `/metrics`, and `/api/v1/*`. Every `/api/v1/*` request carries `X-User` and `X-Role` (`operator`, `reviewer`, `qa`, `administrator`); missing headers return `401` and insufficient permissions `403`. E-signed mutations require `meaning` and accept `signer` only when it matches `X-User`. See `docs/CENTRAL.md` for payload schemas, state machines, and the validation protocol.

| Endpoint | Minimum role / permission | Description |
|---|---|---|
| `GET /health`, `GET /metrics` | public | Liveness; fleet Prometheus metrics (`central_*`) |
| `GET /api/v1/models`, `GET /api/v1/models/{version}` | read | Model registry, active version, rollback candidates, signed transitions |
| `POST /api/v1/models` | admin | Register artifact (`version`, 64-hex `artifact_sha256`) |
| `POST /api/v1/models/{version}/transition` | esign | E-signed staged promotion (`state`, `meaning`) |
| `POST /api/v1/models/{version}/rollback` | esign | E-signed rollback to a previously active model |
| `GET /api/v1/lines/{line_id}/config`, `.../config/history` | read | Active config with signature validity; version history |
| `PUT /api/v1/lines/{line_id}/bounds`, `PUT .../config` | esign | Set signed bounds; update config within bounds |
| `GET/POST /api/v1/archive/records`, `GET /api/v1/archive/blobs/{sha256}` | read | List/store content-addressed archive records; verify blob hash |
| `POST /api/v1/archive/blobs/{sha256}/legal-hold`, `.../purge`, `POST /api/v1/archive/purge` | admin | Legal hold; single purge; bulk expiry purge with `dry_run` preview |
| `POST /api/v1/monitoring/ingest`, `GET /api/v1/monitoring/summary` | read | Ingest edge Prometheus text; latest per-line metrics and alerts |
| `POST /api/v1/validation/runs`, `GET /api/v1/validation/reports`, `POST /api/v1/validation/reports/{report_id}/review` | esign / read | Run IQ/OQ/PQ, list reports, reviewer counter-signature |
| `GET /api/v1/verification/esignatures` | audit_read | Verify all stored e-signatures by artifact kind |
| `GET /api/v1/audit`, `GET /api/v1/audit/verify` | audit_read | Audit event list; hash-chain verification |

Errors return `{"error": "..."}` with `400` validation failure, `401` unauthenticated, `403` forbidden, `404` missing resource, or `409` state conflict.
