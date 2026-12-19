# AI 识别系统 / Defect Inspection System — Architecture v0.1

中文版本：[ARCHITECTURE.zh-CN.md](ARCHITECTURE.zh-CN.md)

| | |
|---|---|
| Status | Implementation — Phase 2 complete; Phase 4 central control plane and GxP controls (model registry, bounded config, hash-chained audit, archive/retention, fleet monitoring, e-signed IQ/OQ/PQ) implemented and locally verified; Phase 3 backends code-complete pending on-site SDK validation; Phase 1 smoke model trained on synthetic captures; Phases 0/5 in progress |
| Version | v0.7 (implementation progress tracked in §16) |
| Date | 2026-12-18 |
| Scope | Multi-line food/pharma production inspection, central model management |
| Decision owner | Production + QA + Controls + Data Science (joint sign-off) |

> **Maintenance rule:** this document is the architecture source of truth. Whenever an implementation change alters a component, interface, contract, or deployment described here, update this document (and its Chinese counterpart) in the same change. See `AGENTS.md`.

---

## 1. Confirmed constraints

These are not assumptions; they came from requirements discovery.

| Area | Decision | Consequence for design |
|---|---|---|
| Product | Food / pharma | Hygiene, washdown, GxP controls, hard traceability |
| Defects | Contamination + surface flaws | Small, low-contrast, rare targets; open-ended contamination classes |
| Output | Unit-level PASS/FAIL | Simple external contract; internal localization retained for root cause |
| Line speed | < 100 units/min, one camera per line | ~600 ms decision budget; relaxed enough for two-stage logic |
| Camera | Hikvision GigE Vision + hardware trigger | Deterministic capture; MVS SDK; strobe synchronisation |
| Reject | Modbus TCP to PLC | Register contract, sequence IDs, watchdog, fail-closed default |
| Edge hardware | x86 server + NVIDIA GPU | Paddle Inference C++ with TensorRT; C++17 service |
| Data on hand | A few hundred labeled images | Transfer learning, augmentation, data audit gate mandatory |
| Primary metric | Zero false accepts (never ship contaminated) | Threshold biased toward reject; statistical sign-off protocol required |
| Topology | Multi-line, central model registry | Versioned rollout, fleet config, central audit and monitoring |
| Compliance | Image retention, PLC owns interlocks, GxP / 21 CFR Part 11 | Immutable audit trail, e-signatures, validation lifecycle |

---

## 2. Reality check: "zero false accepts" needs redefining

This is the most important sentence in the document: **zero false accepts cannot be demonstrated with a few hundred images.** With zero escapes observed in *n* contaminated test units, the one-sided 95% upper confidence bound on the escape rate is approximately `3/n` (the rule of three).

| Evidence | Claim you can defensibly make |
|---|---|
| 0 escapes in 300 contaminated units | Escape rate < ~1% at 95% confidence |
| 0 escapes in 3,000 contaminated units | Escape rate < ~0.1% at 95% confidence |
| 0 escapes in 30,000 contaminated units | Escape rate < ~0.01% at 95% confidence |

A few hundred *total* images almost certainly contain far fewer than 300 contaminated units. Therefore:

1. The literal claim "zero false accepts" is replaced with a **cost-weighted escape-rate target plus a confidence bound** agreed by QA (proposed default: < 0.1% at 95% confidence).
2. Until the locked test set is large enough, the system runs in **shadow mode**: it decides but does not own the reject; every unit gets human disposition. Shadow data becomes the test set.
3. In production the PLC is configured **fail-closed**: any vision fault, stale decision, or unknown result triggers reject + alarm. Safety interlocks remain entirely with the PLC.

This keeps the business intent ("never knowingly ship a contaminated unit") while making the claim auditable rather than rhetorical.

---

## 3. System topology

```mermaid
flowchart LR
    sensor[Photoelectric sensor] --> cam["Hikrobot MV-CS050-10GM"]
    cam --> edge["edge_server C++17"]
    edge --> plc["PLC over Modbus TCP"]
    plc --> reject[Reject actuator]
    edge --> pg[("PostgreSQL")]
    edge --> nginx["nginx on LAN"]
    nginx --> browser["Vue3 dashboard"]
    registry[Central model registry] -.-> edge
```

The detailed edge-node view follows.

```
                         OT network (isolated VLAN)
 ┌──────────────────────────────────────────────────────────────────┐
 │ Line N edge node (x86 + NVIDIA GPU)                              │
 │                                                                  │
 │  Hikvision GigE cam  ──trigger/strobe──▶  Acquisition service    │
 │        ▲                                      │                  │
 │   photoelectric /                             ▼                  │
 │   encoder sensor                        Preprocess + tiling      │
 │                                               │                  │
 │                                               ▼                  │
 │                                   Paddle Inference + TensorRT    │
 │                                               │                  │
 │                                               ▼                  │
 │                                  Patch aggregation + anomaly gate│
 │                                               │                  │
 │                                               ▼                  │
 │                                     Unit decision (PASS/FAIL)    │
 │                                      │              │            │
 │                          Modbus TCP  │              │ journal    │
 │                                      ▼              ▼            │
 │                             PLC (safety owner)  Local archive    │
 │                                      │                           │
 │                                      ▼                           │
 │                              Reject actuator                     │
 └──────────────────────────────────────────────────────────────────┘
                    │ gRPC + object storage (firewalled)
                    ▼
 ┌──────────────────────────────────────────────────────────────────┐
 │ Central control plane                                            │
 │  Model registry │ Config + e-sign │ Audit trail │ Fleet monitor  │
 │  Image / decision archive │ Prometheus + Grafana                 │
 └──────────────────────────────────────────────────────────────────┘
```

Boundary rule: the edge node can propose a decision; only the PLC can actuate. The edge node never writes to safety interlocks.

---

## 4. Unit lifecycle — one trip through the system

1. Photoelectric sensor detects a unit and issues a hardware trigger to camera and strobe. Camera captures one frame; PLC increments `sequence_id`.
2. Acquisition service reads the frame via Hikvision MVS SDK, tags it with `sequence_id` and monotonic timestamp, pushes it into a bounded ring buffer. Basic image-quality checks (blur, clipping, exposure) run here.
3. Preprocessor applies ROI crop, illumination normalisation, and overlapping tiling (e.g. 2448×2048 frame → 4×4 tiles with 15% overlap).
4. Inference service runs the patch classifier on all tiles as one batch, and computes an anomaly score per tile from patch embeddings.
5. Aggregator reduces tile scores to a unit decision: PASS only if max contamination probability, max surface-flaw probability, and max anomaly score are all below their frozen thresholds. Top-K suspicious tiles are retained with the record.
6. Decision publisher writes `sequence_id`, decision, confidence, model version, and timestamp into the PLC Modbus register block, then waits for an acknowledgement.
7. PLC maps `sequence_id` to its reject shift register and actuates at the reject station after a fixed distance delay. Vision is not in the actuation path.
8. Image, tiles, scores, decision, structured defect details (class, score, threshold, tile index/rect, reason), originating `camera_id`, model version, thresholds, PLC ack, and any operator override are appended to the local journal and uploaded asynchronously to the central archive. The LAN dashboard reads the same details from `/api/results` and `/api/defects`.
9. Central services record an audit event, update fleet metrics, and retain the record under the configured SOP.

If step 6 misses `T_decision` (proposed 500 ms) or the heartbeat goes stale (proposed 2 s), the PLC treats the unit as UNKNOWN → reject + alarm. No silent pass on failure.

**Shadow mode (`decision.shadow_mode=true`):** steps 1–5 and 8–9 run unchanged, but step 6 is skipped — the edge node never writes the PLC decision block and never commands a reject. Each result is journaled and exposed with `shadow=true` and `published_to_plc=false`; the operator reviews every unit (human disposition) and the records become candidate test-set data. Vision faults (camera timeout, quality check, inference failure, deadline) still produce UNKNOWN. Shadow mode is mandatory before any production authority (§11).

---

## 5. Vision pipeline design

### 5.1 Acquisition and lighting

- Camera: Hikvision GigE Vision industrial camera, monochrome, global shutter. Exact model, lens, and working distance are open decisions (see §13).
- Trigger: hardware trigger from photoelectric sensor or encoder; camera exposure and LED strobe driven from the same edge. Software triggering is explicitly out of scope — it is not deterministic enough.
- Lighting: strobe LED dome/ring, diffuse. Lighting control is part of the measurement system, not an accessory; lighting drift is the number-one source of field failures.
- Acquisition wrapper responsibilities: SDK lifecycle, retry on transient GigE errors, frame buffering, `sequence_id` tagging, exposure/blur QC, and a simulator mode for development without hardware.

### 5.2 Why tiling, given a unit-level output

A single downscaled full-frame image can erase a 10-pixel contaminant. Tiling keeps the target visible to the network while the external contract stays PASS/FAIL. It also gives the anomaly branch clean product patches to learn from and gives QA annotated locations for root-cause work without promising a pixel-mask product feature.

### 5.3 Model strategy

Hybrid, deliberately conservative:

| Branch | Role | Technology |
|---|---|---|
| Supervised patch classifier | Known contamination + surface flaws | PaddleClas, ImageNet-pretrained PP-LCNetV2 / MobileNetV3-small backbone, fine-tuned on tiles |
| Anomaly gate | Previously unseen contamination types | kNN in penultimate-layer embedding space, fitted on defect-free product tiles only |
| Aggregator | Unit decision from tile scores | Max-pooling + frozen thresholds; top-K tiles retained |

- Two heads or two fine-tunes: one for contamination, one for surface flaws, so thresholds can be tuned independently.
- Thresholds are calibrated on validation data, frozen before the locked test set is opened, and changeable only through an e-signed promotion.
- Inference: Paddle Inference C++ API, TensorRT FP16, engine built at startup and cached, warmup before the line starts, batch = tile count.
- Deployment path: training is Python/Paddle (PaddleClas PP-LCNetV2 topology reimplemented in `training/pplcnet_v2.py`); production inference uses the native C++ API (`paddle::AnalysisConfig` → `CreatePredictor` → `GetInput`/`Run`/`GetOutput`). `src/edge/PaddleInferenceBackend.cpp` implements this behind `IInference`. Enable with `-DEDGE_WITH_PADDLE=ON -DPADDLE_ROOT=<paddle_inference root>`. With the option off, a stub throws a clear error so the simulator build stays self-contained.
- Model contract: exported directory contains `model.pdmodel` + `model.pdiparams`; one float input shape `[batch, 1, H, W]` normalised to 0..1; one output `[batch, 3]` ordered contamination, flaw, anomaly. Any different output layout requires adapting the backend. Training and C++ `[preprocess] stride` must use the same tile grid (currently 224 tile / 112 stride) so every tile seen at runtime was labelled in training.
- Anomaly branch is advisory at first: it can only downgrade PASS→FAIL, never FAIL→PASS.

Rationale: supervised classification alone will miss contamination types absent from the training set. The anomaly gate closes that gap without requiring labels for every possible contaminant.

### 5.4 Latency budget (design point: 60 units/min)

| Stage | Budget |
|---|---|
| Trigger → exposure → readout → GigE transfer | ~110 ms |
| ROI, normalisation, tiling | ~40 ms |
| Patch inference, 16 tiles, TensorRT FP16 | ~120 ms |
| Aggregation and thresholding | ~5 ms |
| Modbus write + ack | ~20 ms |
| **Total** | **~295 ms** |
| **Allowed** | **~1000 ms** |

Approximately 3× headroom absorbs GPU contention, network upload, and future model growth. Queue backpressure policy: if the decision queue cannot keep up, the oldest undecided unit is marked UNKNOWN and rejected — never silently passed.

---

## 6. PLC / reject contract

**Ownership:** Controls team owns safety interlocks, reject timing, and ejector actuation. Vision provides a tagged recommendation and health state. This is non-negotiable in the architecture.

**Register block (implemented by `ModbusPlc`; confirm the base address with the PLC make/model):**

| Field | Type | 16-bit holding registers, offset from `plc.register_base` |
|---|---|---|
| `sequence_id` | uint32 | 0–1 (high word first) |
| Decision | uint16 | 2 — 0 PASS, 1 FAIL, 2 UNKNOWN/FAULT |
| Confidence | uint16 | 3 — scaled 0–10000 |
| Model version | uint16 | 4 — low 16 bits |
| Vision timestamp | uint32 | 5–6 — epoch milliseconds, high word first |
| Heartbeat toggle | uint16 | 7 |
| Decision checksum | uint16 | 8 — FNV-1a over sequence, decision, confidence, version, timestamp, heartbeat; non-zero |
| Acknowledge | uint16 | 9 — cleared to 0 by the edge node, set non-zero by the PLC |

A 32-bit field spans two holding registers, so the block occupies offsets 0–9 (40001–40010 in conventional notation). `plc.register_base` is the Modbus protocol address of the first register; leave it at 0 when the PLC maps 40001 to address 0.

**Ack handshake:** the edge node writes all ten registers with offset 9 cleared, then polls offset 9 until the PLC writes a non-zero value or `decision_timeout_ms` expires. A write without acknowledgement is treated exactly like a rejected write: fail-closed UNKNOWN plus a retry. There is no silent pass on a missing ack.

**Timing rules**

- Vision must publish within `T_decision` = 500 ms of the trigger; late decisions are discarded as UNKNOWN.
- Heartbeat toggles every 500 ms; stale > 2 s raises a line alarm.
- PLC maintains a shift register indexed by sensor counts and fires the reject at a fixed distance delay. Vision does not control the actuator directly.
- Modbus TCP has no authentication. The network is an isolated OT VLAN with firewall rules; no internet route. This is a compensating control, not a security claim.

---

## 7. Edge software architecture

Language/runtime: C++17 for all edge services (matches repository intent and the Paddle Inference C++ API); Python 3.10+ for training. Threads, not processes, for the hot path; process boundaries only where crash isolation is worth it.

| Module | Responsibility |
|---|---|
| `camera/` | Hikvision MVS SDK wrapper, trigger/strobe, frame QC, simulator |
| `preprocess/` | ROI, normalisation, tiling, batch assembly |
| `inference/` | Paddle Inference session, TensorRT engine, warmup, patch scoring |
| `aggregation/` | Anomaly gate, thresholding, top-K retention, unit decision |
| `decision/` | Ordered queue keyed by `sequence_id`, deadline enforcement |
| `plc/` | libmodbus TCP client, ten-register decision block, ack polling, heartbeat, watchdog, fail-closed |
| `journal/` | Append-only decision log with camera id and structured defect details, local image ring buffer, retention |
| `uplink/` | gRPC client, async upload with backpressure and retry |
| `hmi/` | Local operator view, review queue, e-signed overrides |
| `common/` | Config, structured logging, metrics, NTP time sync, health |

Implemented operator path: `ReviewQueue` persists shadow/UNKNOWN units and their reviewed dispositions to `review.jsonl`; the HTTP API exposes `GET /api/review` and `POST /api/review/{sequence}`; each disposition carries an HMAC-SHA256 e-signature (`Sha256.cpp`) binding sequence, disposition, operator, reason, meaning and timestamp. The Vue dashboard includes a review panel; `/api/status` and `/metrics` report pending/reviewed counts.

Failure modes are explicit: camera disconnect → line alarm + fail-closed; GPU OOM → fall back to smaller batch, then UNKNOWN; uplink outage → local journal absorbs, upload resumes; PLC unreachable → UNKNOWN and alarm, never PASS.

---

## 8. Central control plane

- **Implementation:** `central/` is a self-contained Python 3.10+ service (standard library + SQLite) exposed over HTTP with LAN-scope RBAC headers (`X-User`, `X-Role`: `operator`, `reviewer`, `qa`, `administrator`); see `docs/CENTRAL.md`. `central/server.py` serves the API and `central/service.py` wires the modules to one database and signing key.
- **Model registry:** immutable artifacts with version, 64-hex artifact SHA-256, training data hash, metrics report, and approval metadata. Promotion states `DEVELOPED → VALIDATED (e-signed) → SHADOW → CANARY → ACTIVE → DEPRECATED`; activating a model auto-deprecates the previous ACTIVE version, and e-signed rollback returns to a previously active model (last two kept as candidates).
- **Config service:** per-line thresholds and ROI bounded by the e-signed approved range (`PUT /api/v1/lines/{line_id}/bounds`); out-of-range configs are rejected, each update increments `config_version` and supersedes the prior config, and updates require a valid bounds signature.
- **Audit service:** append-only, hash-chained records (`central/audit.py`) of every model registration/promotion/rollback, bounds/config change, archive hold/purge and validation report/review; no update or delete path; `GET /api/v1/audit/verify` detects the first tampered event.
- **Archive:** content-addressed blob store (`central/archive.py`) with per-record retention (default 365 days), legal hold that blocks purge, dry-run purge preview (`dry_run`), and expiry purge; manual purge is refused while retention is active or a hold is set.
- **Monitoring:** Prometheus metrics — units/min, decision latency p50/p99, PASS/FAIL/UNKNOWN mix, anomaly-score distribution, Modbus errors, camera QC failures, active model version. Edge exposition is implemented at `GET /metrics` (`HttpServer::metricsResponse`). Central ingest (`POST /api/v1/monitoring/ingest`) parses edge Prometheus text, derives p50/p99 from histogram buckets, evaluates alert rules (`plc_unhealthy` critical, `latency_p99_high` warning > 0.5 s, `camera_qc_failures` warning, `shadow_mode_active` info) and re-exposes fleet metrics at `GET /metrics` (`central_*` series); Grafana dashboards sit on top.
- **Validation lifecycle:** `central/validation.py` executes IQ/OQ/PQ protocols (15 checks) against isolated temporary workspaces and emits dual-signable `validation.report.v1` reports stored in the central database and exposed via `POST /api/v1/validation/runs` and `.../reports/{id}/review`.
- **E-signatures:** HMAC-SHA256 signatures binding canonical record, signer, meaning and timestamp for edge review dispositions (`Sha256.cpp`), central transitions/bounds/configs/validation reports (`central/esign.py`); `GET /api/v1/verification/esignatures` scans all stored signatures.
- **Transport:** the current integration contract is HTTP/JSON between edge and central; the target deployment replaces the local SQLite/archive directory with PostgreSQL and S3-compatible object storage and may wrap the API in gRPC/protobuf. MQTT is not required. Automated edge-to-central push is not wired yet: edges expose `/metrics` and the MES spool; a push agent or integration service relays them.
- **MES / eBR linkage (implemented at the edge):** `MesOutbox` appends every decision and every signed disposition to an append-only `ebr.inspection.v1` spool; `GET /api/mes/records?since=&limit=` pages records by offset with `next_since` for resumable export. Inspection records carry thresholds, PLC ack and shadow flags; review records link back by `sequence` with operator, meaning and signature.

---

## 9. GxP / 21 CFR Part 11 controls

| Requirement | Implementation |
|---|---|
| Audit trail | Append-only, hash-chained, tamper-evident (`central/audit.py`); no edit/delete API; verification endpoint reports the first bad event |
| Time sync | NTP/PTP to a validated time source across all edge nodes and central services; IQ checks UTC clock drift |
| Electronic signatures | Required for model promotion/rollback, bounds/config change, validation execution/review and record disposition; HMAC-SHA256 over canonical record + signer + meaning + timestamp (`central/esign.py`, edge `Sha256.cpp`) |
| Access control | Role-based on the central API: operator, reviewer, QA, administrator with scoped permissions; signer must match the requesting user; least privilege |
| Data integrity | ALCOA+ — attributable, legible, contemporaneous, original, accurate, complete, consistent, enduring, available |
| Record linkage | Image ↔ `sequence_id` ↔ model version ↔ thresholds ↔ PLC ack ↔ operator action |
| Validation lifecycle | IQ (installation), OQ (operational), PQ (performance) protocols implemented in `central/validation.py` (15 checks, isolated workspaces); executed per site and dual-signed before production use |
| Backup/restore | Tested restore procedure; archive immutability enforced at storage layer; central SQLite DB + archive directory + signing key backed up together and checked by signature scan and audit verify |

The system is advisory to the PLC, which keeps its own validated safety logic. Partitioning the validation boundary this way keeps the vision release cycle tractable.

---

## 10. Data strategy with a few hundred images

1. **Audit gate before modeling.** Label-consistency check (two annotators, Cohen's kappa), duplicate/near-duplicate detection, per-lot metadata, class counts, and image-quality screening. No training until this passes. Implemented in `training/data_audit.py` (report + gate exit code; assigns lot-ordered train/val/test splits).
2. **Split by production lot and time, never randomly.** Random splits leak near-identical frames from the same run and produce fantasy metrics. Locked test set comes from independent production days.
3. **Augmentation:** photometric (brightness, contrast, gamma, colour jitter to simulate lighting drift), geometric (flip, rotation, scale), random erasing, and copy-paste contamination synthesis using a small curated defect-patch bank. A reproducible synthetic smoke-test set is generated by `training/generate_defects.py` (see `docs/DATASET.md`); it is not a substitute for production lots.
4. **Hard negatives:** clean units that look defective — residue, shadows, wrinkles, reflections. These dominate real false rejects. `training/mine_hard_negatives.py` ranks ground-truth-clean units by threshold-normalised risk.
5. **Anomaly baseline:** fit on defect-free tiles only; never include defects in the normal model.
6. **Active learning:** uncertainty sampling and reviewer queue. Shadow-mode dispositions are the highest-value new labels. `training/active_learning.py` merges decision uncertainty with pending `review.jsonl` items and excludes already-reviewed labels.
7. **Retraining cadence:** scheduled, triggered by drift alerts or by accumulation of reviewed edge cases; every release repeats §11.

---

## 11. Acceptance and validation protocol

- **Primary metric:** escape rate (false accept), reported with a one-sided 95% confidence bound.
- **Secondary metric:** false reject rate, with an agreed economic ceiling (open decision — proposed default ≤ 2%).
- **Internal diagnostics:** patch-level accuracy and localization agreement, tracked but not part of the external contract.
- **Test set:** independent lots, production-representative lighting and products, includes adversarial cases (lighting drift, lens contamination, residue).
- **Sign-off:** QA + Controls + Data Science, e-signed. Thresholds frozen before the test set is opened. `training/freeze_evaluate.py` implements the signed `thresholds.freeze.v1` record, locked-set evaluation with exact one-sided 95% Clopper-Pearson upper bounds, and false-reject ceiling enforcement.
- **Shadow gate:** mandatory before any production authority. Duration set by the time needed to accumulate the agreed number of contaminated test units.

---

## 12. Proposed repository layout

```
edge-ai/
├── CMakeLists.txt                  # C++17 build; EDGE_BUILD_TESTS option
├── configs/edge_node.example.ini   # simulator configuration
├── include/edge/                   # public headers: types, interfaces, modules, backends
├── src/edge/                       # implementations + simulator backends
├── apps/edge_inspector/main.cpp    # runnable edge node entrypoint
├── tests/                          # CTest suite (preprocessor, aggregator, pipeline, config, journal, HTTP, metrics, review, MES)
├── frontend/                       # Vue3 + Vite dashboard, built into dist and served by nginx
├── db/                             # PostgreSQL schema
├── docs/                           # architecture, deployment, API, central control plane, data governance, request templates
├── training/                       # dataset audit gate, capture/training/export, hard negatives, active learning, freeze/evaluate
├── central/                        # central control plane service (SQLite): registry, bounded config, audit, archive, monitoring, e-signatures, IQ/OQ/PQ
└── deploy/                         # nginx config, docker-compose, systemd units for edge_server and central
```

As implemented, the camera, inference, PLC, and journal backends are interfaces with `sim`/file implementations selected by configuration; real Hikvision MVS, Paddle Inference C++, libmodbus, and PostgreSQL backends plug in behind the same interfaces. The simulated camera generates deterministic contamination and surface-flaw frames, so the full PASS/FAIL path is testable without hardware. Current status by component is in §16. `training/` contains the dataset generator, a juice-packaging capture simulator, a self-contained PP-LCNetV2 implementation, the train/export script, a directory inference scorer and the data-governance tools (`data_audit.py`, `mine_hard_negatives.py`, `active_learning.py`, `freeze_evaluate.py`); a real exported smoke model exists locally (git-ignored, never committed). `central/` is a standard-library Python service (SQLite) with RBAC HTTP API, HMAC-SHA256 e-signatures, hash-chained audit, content-addressed archive, fleet monitoring and the IQ/OQ/PQ validator; see `docs/CENTRAL.md`.

---

## 13. Architecture decisions and open questions

**Decisions made here**

| ID | Decision | Reason |
|---|---|---|
| ADR-001 | Unit PASS/FAIL externally, tiled patch inference internally | Keeps the PLC contract simple, retains root-cause data |
| ADR-002 | Supervised classifier + anomaly gate | Covers contamination classes with no training examples |
| ADR-003 | Fail-closed on any vision fault; PLC owns interlocks | Matches "never ship contaminated" and compliance boundary |
| ADR-004 | C++17 edge, Paddle Inference C++ + TensorRT; Python training | Performance plus repository intent |
| ADR-005 | E-signed, staged model promotion with rollback | GxP and multi-line safety |
| ADR-006 | Lot/time-based splits, locked test set | Prevents leakage-driven false confidence |

**Open decisions blocking implementation**

| # | Question | Owner | Proposed default |
|---|---|---|---|
| 1 | Exact camera model, lens, working distance, resolution | Vision engineer | 5 MP mono global shutter, GigE, to be sized by field of view |
| 2 | Belt speed, reject-station distance, `T_decision` | Controls | 500 ms, confirmed by physical layout |
| 3 | PLC make/model and register base address | Controls | Register block §6 as starting point |
| 4 | Concrete escape-rate target and false-reject ceiling | QA + Production | < 0.1% @ 95% confidence; ≤ 2% false reject |
| 5 | Image retention period and archive medium | QA / IT | Per SOP, propose 12 months, immutable object storage |
| 6 | MES/eBR integration scope and interface | IT | Out of current scope; keep record schema exportable |
| 7 | Nominal lighting wavelength and strobe geometry | Vision engineer | Diffuse white LED strobe, confirmed by lab trial |
| 8 | Is unlabeled production imagery available for pretraining? | Data Science | Assume yes; collect during shadow mode |

---

## 14. Risks

| Risk | Mitigation |
|---|---|
| Severe class imbalance, few defects | Copy-paste synthesis, hard-negative mining, anomaly gate, confidence-bound reporting |
| Lighting drift across shifts/lines | Strobe control, photometric augmentation, drift alerts on anomaly-score distribution |
| Label subjectivity on surface flaws | Two-annotator agreement gate, explicit labeling guide, adjudication |
| Domain shift between lines | Per-line shadow validation before activation; central registry tracks lineage |
| GxP validation burden | Advisory boundary, hash-chained audit, IQ/OQ/PQ protocols from day one |
| Modbus exposure | Isolated OT VLAN, no authentication assumed, firewall rules |
| Reject timing drift | PLC-owned shift register, `sequence_id` continuity checks, distance-based commissioning test |
| False rejects eroding yield | False-reject ceiling as a sign-off criterion, not an afterthought |

---

## 15. Phased roadmap

| Phase | Gate to exit |
|---|---|
| 0 — Data audit and measurement setup | Label consistency passes; collection rig and lighting fixed; data audit report approved |
| 1 — Offline model baseline | Locked test set defined; metrics with confidence bounds; thresholds frozen; model card drafted |
| 2 — Edge scaffold with simulators | Camera simulator + Modbus simulator; unit/integration/HIL tests green; shadow mode running on one line |
| 3 — Real camera and PLC integration | Latency budget met; fail-closed behavior proven by fault injection; local HMI and journal verified |
| 4 — GxP and central control plane | Audit trail, e-sign, retention, monitoring, staged rollout, IQ/OQ/PQ executed |
| 5 — Multi-line scale and MES linkage | Second line activated via registry; active learning loop running; MES interface if in scope |

**Current position:** Phase 2 is complete (simulator-driven edge skeleton, HTTP service, Vue3 dashboard, journal). Phase 3 backends are code-complete but await on-site SDK/PLC validation. Phase 4's central control plane and GxP controls are implemented and locally verified (`central/`, 13 Python tests plus 9 CTest suites); site IQ/OQ/PQ execution and QA dual signatures are still required before production authority. A synthetic dataset generator and juice-packaging capture simulator cover the smoke-test part of Phase 0, and a PP-LCNetV2 smoke model was trained and exported locally. The real data audit gate and a production-representative Phase 1 offline baseline are not started; synthetic results are not acceptance evidence.

---

## 16. Implementation status (2026-12-18)

This section is the live progress ledger. Update it whenever implementation changes the architecture; keep §16 of `ARCHITECTURE.zh-CN.md` in sync.

| Component / area | Design reference | Status | Evidence / note |
|---|---|---|---|
| Domain types, backend interfaces, config, logger | §5, §7 | Implemented, verified | `include/edge/`; C++17, no external SDK |
| Tiled preprocessor + hybrid aggregator | §5.2, §5.3 | Implemented, verified | Unit tests cover clean / contaminated / conflict cases |
| Ordered decision pipeline, fail-closed, heartbeat | §4, §6, §7 | Implemented, verified | UNKNOWN on any fault; no silent PASS |
| Shadow mode (`decision.shadow_mode`) | §4, §11 | Implemented, verified | Decides and journals with `shadow=true`, never writes the PLC; `/api/status` reports `shadow_mode`; vision faults still UNKNOWN |
| Sim camera / inference / PLC backends | §5, §6, §7 | Implemented, verified | Deterministic frames; 9/9 CTest green |
| Continuous `edge_server` + HTTP API + Vue3 dashboard | §3, §7 | Implemented, verified | `/api/health`, `/api/status`, `/api/results`, `/api/defects`, `/api/review`, `/api/mes/records`, `/metrics`; served via nginx config |
| Per-defect details + camera attribution | §4 step 8, §7 | Implemented, verified | Structured defect records flow through API, file journal, PostgreSQL schema |
| File journal (hash-chained JSONL) | §7, §9 | Implemented, verified | Append-only; checksum per record |
| PostgreSQL journal (`database.backend=postgres`) | §7, §9 | Implemented, compile-verified | libpq adapter behind `IJournal`; schema in `db/schema.sql` |
| Hikvision MVS camera (`MV-CS050-10GM`) | §5.1 | Code-complete, not SDK-compiled | `MV_CC_*` sequence; needs `MVS_ROOT` on target |
| Paddle Inference C++ backend | §5.3 | Code-complete, not SDK-compiled | `AnalysisConfig`/`CreatePredictor`; needs `PADDLE_ROOT` and exported model |
| Modbus TCP PLC + ack handshake | §6 | Code-complete, not SDK-compiled | Ten-register block, ack polling; needs `MODBUS_ROOT` and PLC register confirmation |
| Synthetic defect dataset generator | §10 | Implemented, verified | `training/generate_defects.py`; 100 defect + 20 clean images, bbox manifest |
| Juice-packaging capture simulator | §5.1, §10 | Implemented, verified | `training/make_base_image.py`, `training/capture_simulator.py`; size/angle/position/deformation/distortion/colour/blur/JPEG variation, 120 captures + bbox manifest |
| PP-LCNetV2 model + train/export | §5.3, §10 | Implemented, verified locally | `training/pplcnet_v2.py`, `training/train_inspection_model.py`; scale 0.5, exported `[1,1,224,224]`→`[1,3]`; model/checkpoint git-ignored |
| Directory inference scorer + metrics | §5.3, §11 | Implemented, verified | `training/infer_capture_dir.py`; grid tiling, manifest filtering, false-accept/false-reject counts |
| Trained smoke model on synthetic captures | §2, §5.3, §11 | Verified, not acceptance | 120 units: 33 true fails, 3 false accepts, 84 true passes, 0 false rejects; tiny flaws overlap clean scores |
| Locked test evaluation / signed threshold freeze | §2, §11 | Implemented, verified (fixture dry run) | `training/freeze_evaluate.py` (`thresholds.freeze.v1`, `locked_evaluation.v1`), exact Clopper-Pearson upper bound, signed report; production sign-off still requires real locked lots |
| Data audit gate, hard-negative mining, active learning | §10 | Implemented, verified | `training/data_audit.py`, `training/mine_hard_negatives.py`, `training/active_learning.py`; `training/test_governance.py`; synthetic captures intentionally fail the audit gate |
| Central registry, bounded config, audit, archive, monitoring | §8 | Implemented, verified | `central/`: `registry.py` (staged promotion/rollback), `config_service.py` (signed bounds), `audit.py` (hash chain), `archive.py` (retention/legal hold/dry-run), `monitoring.py`, `server.py` (RBAC HTTP API); `central/test_central.py` (7 tests) |
| GxP e-signatures, IQ/OQ/PQ, retention enforcement | §9 | Implemented, verified | `central/esign.py` HMAC-SHA256; `central/validation.py` 15 IQ/OQ/PQ checks with dual-signed `validation.report.v1`; `central/verification.py` cross-record signature scan; `central/test_validation.py` (6 tests); docs/CENTRAL.md |
| Edge Prometheus metrics (`GET /metrics`) | §8 | Implemented, verified | Counters, latency histogram, `units/min`, health/mode/model info; `tests/test_metrics` |
| HMI review queue / e-signed dispositions | §8, §9 | Implemented, verified | `ReviewQueue` + `review.jsonl`; `GET/POST /api/review`; HMAC-SHA256 signature; Vue review panel; `tests/test_review` |
| MES link (eBR record export) | §8 | Implemented, verified | `MesOutbox` + `GET /api/mes/records`; `ebr.inspection.v1` inspection/review records with thresholds and signatures; `tests/test_mes` |

**Legend:** "verified" = built and tested locally with no external SDK; "code-complete, not SDK-compiled" = written against documented SDK APIs but requires the real SDK on the target machine; "not started" = no implementation.

**Next actions, in order:** (1) resolve open decisions 1–5 in §13; (2) compile the three SDK backends on the target box, point `models/inspection` at the exported smoke model, and run fault-injection tests for the Modbus ack path; (3) run the synthetic model with `shadow_mode=true` on one line while performing human disposition and collecting a production-representative locked test set, then freeze thresholds; (4) execute site IQ/OQ/PQ on the target with a site-specific signing key (`python3 -m central.validation run --protocol ALL ...`) and obtain independent QA review signatures; (5) wire automated edge-to-central metric/archive relay and off-host backup before production authority.
