# Data governance and acceptance tooling

中文版本：[DATA_GOVERNANCE.zh-CN.md](DATA_GOVERNANCE.zh-CN.md)

This document describes the tooling that enforces `docs/ARCHITECTURE.md` §10 (data strategy) and §11 (acceptance protocol). The scripts are run from the repository root with the training virtualenv (`training/.venv`), which provides Pillow and NumPy.

## 1. Data audit gate

`training/data_audit.py` must pass before any training or threshold tuning. It accepts `manifest.jsonl` (one JSON record per line) or `manifest.json` with an `images` / `records` array. Required record fields:

| Field | Purpose |
|---|---|
| `file` | image path relative to the manifest directory or `--data-dir` |
| `label` | `clean`, `contamination`, or `flaw` |
| `lot` | production lot / shift identifier; splits are assigned by lot order, never randomly |
| `annotator_a`, `annotator_b` | independent labels for double-annotated records (Cohen's kappa) |
| `collected_at` | optional ISO timestamp used to order lots |

Checks and default thresholds (all adjustable via CLI flags):

| Check | Rule | Failure condition |
|---|---|---|
| Label consistency | Cohen's kappa over double-annotated records, ≥ `--min-double-fraction` (0.10) double-annotated | kappa < `--min-kappa` (0.80) or no double annotation |
| Duplicates | exact SHA-256 plus perceptual hash (8×8 average hash, Hamming ≤ 2) with downscaled MAE ≤ 2.0 | any duplicate group; conflicting labels also reported |
| Class counts | `clean` ≥ `--min-clean` (5), contamination/flaw ≥ `--min-per-class` (5), total ≥ `--min-total` (20) | below minimum |
| Image quality | resolution ≥ 224×224, mean 15–240, clipped fraction ≤ 0.30, Laplacian variance ≥ 5.0 | unreadable image or flagged fraction > `--max-bad-fraction` (0.10) |
| Lot metadata | ≥ `--min-lots` (2) lots | missing lot or too few lots |

```bash
training/.venv/bin/python training/data_audit.py \
    --manifest path/to/manifest.jsonl --report path/to/audit_report.json
```

Exit code 0 means the gate passed, 1 means it failed. The report lists `failures`, `class_counts`, `quality`, `duplicate_groups`, `label_consistency` and a `splits_by_lot` assignment (`train` / `val` / `test`) that never puts the same lot in two splits.

**Synthetic captures do not pass this gate.** The generated capture manifest has no lots or double annotations and its augmented images are near-duplicates with conflicting labels (verified by running the audit on `training/capture/incoming/manifest.jsonl`). It remains a smoke-test fixture, not sign-off evidence.

## 2. Hard-negative mining

`training/mine_hard_negatives.py` reads `infer_capture_dir.py` decisions (and optionally the manifest) and ranks ground-truth-clean units by threshold-normalised risk (`max(score / threshold)`). Clean units falsely rejected or close to a threshold are the highest-value hard negatives.

```bash
training/.venv/bin/python training/mine_hard_negatives.py \
    --decisions training/capture/decisions.jsonl \
    --manifest training/capture/incoming/manifest.jsonl \
    --out training/capture/hard_negatives.json --top 20 --min-risk 0.5
```

Output schema `hard_negatives.v1` contains `candidates[]` with `file`, `scores`, `risk`, `worst_class` and `reason` (`clean unit falsely rejected`, `close to threshold`, …). A human confirms each candidate before its tiles are added to training as `clean`.

## 3. Active learning

`training/active_learning.py` builds the next review batch from two sources:

- **Decisions** (`infer_capture_dir.py` output): uncertainty = `1 / (1 + |max(score/threshold) − 1|)`, so units nearest the decision boundary or marked `UNKNOWN` rank first.
- **Human review logs** (`review.jsonl` from the edge `ReviewQueue`, or MES review records): pending units get priority 1.5; already-reviewed units are excluded and counted as `reviewed_available_for_retraining` for the retraining cadence.

```bash
training/.venv/bin/python training/active_learning.py \
    --decisions training/capture/decisions.jsonl \
    --review /var/lib/edge-ai/review.jsonl \
    --limit 50 --out training/capture/active_learning.json
```

Output schema `active_learning.v1` lists `candidates[]` with `priority`, `uncertainty`, `source`, `model_decision`, `scores` and `reason`. The selected pending review items feed the HMI queue; confirmed labels flow back into the next audit gate and training run.

## 4. Threshold freeze and locked evaluation

The acceptance flow is ordered so the test set cannot influence threshold choice:

1. Train and validate on lots split from the audited dataset.
2. **Freeze** thresholds: binds thresholds, model artifact hash (`model.pdmodel` + `model.pdiparams`), validation-manifest hash, signer and timestamp into a signed `thresholds.freeze.v1` record.
3. **Open** the independent locked test set and run inference once with the frozen thresholds.
4. **Evaluate**: exact one-sided 95% Clopper-Pearson upper bound on the escape rate, plus false-reject rate.

```bash
export EDGE_SIGNING_KEY='provisioned-secret'
training/.venv/bin/python training/freeze_evaluate.py freeze \
    --model models/inspection --validation-manifest training/val/manifest.jsonl \
    --out models/inspection/thresholds_frozen.json --signer qa.lead

training/.venv/bin/python training/freeze_evaluate.py evaluate \
    --frozen models/inspection/thresholds_frozen.json \
    --locked-manifest locked/manifest.jsonl --decisions locked/decisions.jsonl \
    --report locked/evaluation_report.json --signer qa.lead
```

- Freeze signatures are HMAC-SHA256 over canonical JSON of the freeze record (excluding `signature`); `freeze` refuses to overwrite an existing record without `--force`, which re-signs under the current signer.
- `evaluate` rejects a missing/invalid signature before scoring. Predictions are recomputed from raw class scores with the frozen thresholds only.
- Acceptance: escape upper bound ≤ `--target-escape-upper` (default 0.001, i.e. <0.1% at 95% confidence) **and** false reject rate ≤ `--max-false-reject` (default 0.02), with both clean and contaminated units present.
- Exit code 0 = accepted, 1 = not accepted, 2 = missing input/key.
- Confidence bound examples (zero escapes): 300 contaminated units → 0.00993 upper bound (≈1%); 3,000 → 0.000998 (<0.1%); 30 → 0.095.

The report (`locked_evaluation.v1`) records the metrics, frozen thresholds, model/validation hashes, locked-manifest SHA-256 and optional signer signature (`verify_report` verifies it). Formal multi-party QA/Controls/Data Science sign-off is managed by the central e-signature service (`central/esign.py`).

## Tests

```bash
cd training
.venv/bin/python -m unittest test_governance -v
```

The suite covers the audit gate (pass, missing double annotation, duplicate label conflict, bad quality), hard-negative ranking, active-learning priority/exclusion, the confidence-bound math, freeze signature tampering, and locked evaluation acceptance/rejection.
