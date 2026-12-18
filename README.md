# Edge AI defect inspection system

中文版本：[README.zh-CN.md](README.zh-CN.md)

Industrial-grade production-line inspection for food/pharma: triggered industrial cameras capture frames, a C++ edge service runs PaddlePaddle inference locally, and a PLC owns the physical reject. A Vue3 dashboard is served on the LAN through nginx, and decisions are persisted to PostgreSQL.

> Status: Phase 2 scaffold. Simulator backends run end-to-end without hardware; real Hikvision MVS, Paddle Inference C++, and libpq backends are compile-gated until their SDKs are present on the target.

## What ships

| Artifact | Purpose |
|---|---|
| `build/edge_server` | Long-running production service: camera → inference → PLC, REST API, graceful shutdown |
| `frontend/dist/` | Vue3 LAN dashboard, served by nginx |
| `deploy/docker-compose.yml` | nginx + PostgreSQL deployment |
| `db/schema.sql` | Decision and model-registry tables |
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
deploy/        nginx config and docker-compose
db/            PostgreSQL schema
docs/          architecture, deployment, request templates
```

## Safety model

Vision proposes a decision; the PLC owns all safety interlocks and reject timing. Any heartbeat loss, deadline miss, inference fault, or PLC write rejection becomes `UNKNOWN` → reject + alarm. There is no silent pass on failure.

## Documentation and contributing

See `docs/ARCHITECTURE.md`, `docs/DEPLOYMENT.md`, `docs/API.md`, `docs/DATASET.md`, `docs/DATA_GOVERNANCE.md`, `docs/FEATURE_REQUEST.md`, `docs/BUG_REPORT.md`, and `AGENTS.md`. Each has a Simplified Chinese counterpart with a `.zh-CN.md` suffix.

MIT licensed — see `LICENSE`.
