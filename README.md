# Edge AI defect inspection system

中文版本：[README.zh-CN.md](README.zh-CN.md)

Industrial-grade production-line inspection for food/pharma: triggered industrial cameras capture frames, a C++ edge service runs PaddlePaddle inference locally, and a PLC owns the physical reject. A Vue3 dashboard is served on the LAN through nginx, and decisions are persisted to PostgreSQL.

> Status: Phase 2 scaffold complete. Simulator backends run end-to-end without hardware; real Hikvision MVS, Paddle Inference C++, and libpq backends are compile-gated until their SDKs are present on the target. The central control plane (`central/`) implements the e-signed model registry, bounded line config, hash-chained audit, content-addressed archive with retention, fleet monitoring, and IQ/OQ/PQ validation lifecycle with dual-signed reports.

## What ships

| Artifact | Purpose |
|---|---|
| `build/edge_server` | Long-running production service: camera → inference → PLC, REST API, graceful shutdown |
| `frontend/dist/` | Vue3 LAN dashboard, served by nginx |
| `deploy/docker-compose.yml` | nginx + PostgreSQL deployment |
| `db/schema.sql` | Decision and model-registry tables |
| `central/` | Central control plane: registry, config bounds, audit, archive, monitoring, e-signatures, IQ/OQ/PQ validator (Python 3.10+, stdlib + SQLite) |
| `build/edge_inspector` | One-shot/bounded CLI used for development and commissioning |

## Quick start (simulators)

```bash
cmake -S . -B build -DCMAKE_BUILD_TYPE=Release
cmake --build build -j4
ctest --test-dir build --output-on-failure

npm install --prefix frontend
npm run build --prefix frontend

./build/edge_server --config configs/edge_node.example.ini
# open http://<host>/ and http://<host>/api/status
```

The simulator injects deterministic contamination and surface-flaw frames, so PASS/FAIL and fail-closed PLC behavior are testable without cameras.

## Shadow mode

Set `decision.shadow_mode=true` (the default in `edge_node.paddle.ini` and `edge_node.production.ini`) to run the full vision pipeline without commanding the PLC: every unit is decided, journaled and shown in the dashboard with `shadow: true` and `published_to_plc: false`, and the operator owns the disposition. Vision faults still become `UNKNOWN`. Shadow mode is mandatory before any production authority.

## Central control plane

```bash
export CENTRAL_SIGNING_KEY="$(python3 -c 'import secrets; print(secrets.token_hex(32))')"

python3 -m central.server --db central/central.db --archive-dir central/archive --port 8090
curl -H 'X-User: admin1' -H 'X-Role: administrator' http://127.0.0.1:8090/api/v1/models

python3 -m central.validation run --protocol ALL --operator qa1 \
  --key "$CENTRAL_SIGNING_KEY" --reviewer qa2 --output central_validation.json
python3 -m central.validation verify central_validation.json --key "$CENTRAL_SIGNING_KEY"

python3 -m unittest central.test_central central.test_validation -v
```

`central/` implements staged, e-signed model promotion with rollback, per-line configuration bounded by e-signed ranges, a hash-chained audit trail, content-addressed archive records with retention and legal hold, fleet metrics ingest and alerts from edge `/metrics`, and 15 IQ/OQ/PQ checks executed in isolated workspaces with dual signatures. See `docs/CENTRAL.md`.

## Enabling real hardware

```bash
cmake -S . -B build \
  -DEDGE_WITH_HIK=ON -DHIK_ROOT=/path/to/MVS \
  -DEDGE_WITH_PADDLE=ON -DPADDLE_ROOT=/path/to/paddle_inference \
  -DEDGE_WITH_MODBUS=ON -DMODBUS_ROOT=/path/to/libmodbus \
  -DEDGE_WITH_PG=ON
```

Set `camera.backend=hik`, `inference.backend=paddle`, `plc.backend=modbus`, `database.backend=postgres` in the config. `configs/edge_node.production.ini` is the all-real-backend example. Each backend is selected by configuration and throws a clear error if it was not compiled in.

The Modbus PLC contract is a ten-register decision block at `plc.register_base`: sequence, decision, confidence, model version, timestamp, heartbeat, checksum and an acknowledge register that the edge node clears before publishing and polls until the PLC sets it. A write without acknowledgement becomes UNKNOWN → reject, never a silent PASS.

Model contract: `model.pdmodel` + `model.pdiparams`, input `[batch,1,H,W]` normalised to 0–1, output `[batch,3]` = contamination / flaw / anomaly.

## API

| Endpoint | Description |
|---|---|
| `GET /api/health` | Liveness and PLC health |
| `GET /api/status` | Counters, uptime, model version, last decision |
| `GET /api/results?limit=20` | Most recent unit decisions, including per-defect details and source camera |
| `GET /api/defects?limit=20` | Recent FAIL/UNKNOWN decisions with defect details |
| `GET /api/review` | Human review queue (shadow/UNKNOWN units) |
| `POST /api/review/{sequence}` | E-signed human disposition (`PASS` / `FAIL`) |
| `GET /metrics` | Prometheus metrics for monitoring |

nginx proxies `/api/` to `edge_server` on port 8080 and serves the built frontend.

## Repository layout

```
apps/          edge_server, edge_inspector entrypoints
include/edge/  public headers
src/edge/      implementations and backend adapters
tests/         CTest suite
configs/       example configurations
frontend/      Vue3 + Vite dashboard
deploy/        nginx config, docker-compose, systemd units (edge_server, central)
db/            PostgreSQL schema
central/       central control plane service (Python 3.10+, SQLite)
training/      dataset generator, capture simulator, training/export, governance tools
docs/          architecture, deployment, API, central control plane, data governance, templates
```

## Safety model

Vision proposes a decision; the PLC owns all safety interlocks and reject timing. Any heartbeat loss, deadline miss, inference fault, or PLC write rejection becomes `UNKNOWN` → reject + alarm. There is no silent pass on failure.

## Documentation and contributing

See `docs/ARCHITECTURE.md`, `docs/DEPLOYMENT.md`, `docs/API.md`, `docs/CENTRAL.md`, `docs/DATASET.md`, `docs/DATA_GOVERNANCE.md`, `docs/FEATURE_REQUEST.md`, `docs/BUG_REPORT.md`, and `AGENTS.md`. Each has a Simplified Chinese counterpart with a `.zh-CN.md` suffix.

MIT licensed — see `LICENSE`.
