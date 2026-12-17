# Agent instructions

These rules apply to Claude Code and any other agent working in this repository.

中文版本：[AGENTS.zh-CN.md](AGENTS.zh-CN.md)

## Repository safety

- Never delete, move, or rewrite `.git/`. The history is the project's memory.
- Never commit generated artifacts: `build*/`, `frontend/dist/`, `frontend/node_modules/`, `*.o`, `*.a`, journals, test fixtures. Keep `.gitignore` authoritative.
- Never commit trained or inference models, checkpoints, Python virtualenvs, or captured/generated images (`models/`, `training/.venv/`, `training/capture/`, `*.pdmodel`, `*.pdiparams`, `*.pdparams`, `*.onnx`). They are reproducible build outputs and bloat history; commit only the scripts and docs that produce them.
- Commit each logical feature, edit, or fix separately with a descriptive message. Do not batch unrelated changes.
- Every commit message MUST start with a conventional prefix: `feat:`, `fix:`, `docs:`, `chore:`, `refactor:`, `test:`, `build:`, or `perf:`. This is a permanent project rule.
- Keep local agent memory append-only; never overwrite it.
- Documentation is bilingual: every root-level or `docs/` document has a `*.zh-CN.md` counterpart. Keep both versions in sync in the same change.
- **Architecture doc is the source of truth and must always track the implementation.** Whenever a change adds, removes, or alters a component, interface, backend, contract, endpoint, data field, config key, or deployment path, update `docs/ARCHITECTURE.md` and `docs/ARCHITECTURE.zh-CN.md` in the same change — including the status table at the top and the progress ledger in §16. Never let the status section claim "not implemented" for something that now exists.

## Architecture invariants

- Production inference is native C++ via Paddle Inference. Python is for training only.
- `IInference`, `ICamera`, `IPlc`, `IJournal`, `IUplink` are the seams. Real SDK backends are compile-gated and selected by config; never call SDK headers directly from the pipeline.
- Vision never actuates. The PLC owns safety interlocks and reject timing. Faults must produce `UNKNOWN`, never `PASS`.
- The dashboard talks only to the HTTP API. nginx serves static assets and proxies `/api/`.
- PostgreSQL is the persistent decision store when `database.backend=postgres`; the file journal remains the hardware-free fallback.

## Change checklist

1. Read `docs/ARCHITECTURE.md` before changing interfaces.
2. Keep the default (no SDK) build green: `cmake -S . -B build && cmake --build build -j4`.
3. Run `ctest --test-dir build --output-on-failure`.
4. Update docs when behavior or contracts change, in both English and Chinese; if the architecture changed, update its status table and §16 ledger in the same change.
5. Commit only source, config, and docs; verify with `git status` that no artifacts are staged.
