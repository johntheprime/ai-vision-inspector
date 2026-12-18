#!/usr/bin/env python3
"""Freeze thresholds with an e-signature and evaluate a locked test set.

Two subcommands enforce the §11 acceptance protocol:

  freeze    Binds thresholds, model artifact hash and validation-manifest hash
            into a signed `thresholds.freeze.v1` record. Run this BEFORE the
            locked test set is opened; thresholds can then only change through
            a new signed record.

  evaluate  Verifies the frozen signature, scores the locked test set using
            ONLY the frozen thresholds, and reports escape rate (false accepts)
            with an exact one-sided 95% Clopper-Pearson upper bound, plus false
            reject rate. Exit 0 only when both acceptance criteria pass.

Example:
  training/.venv/bin/python training/freeze_evaluate.py freeze \
      --model models/inspection --validation-manifest training/val/manifest.jsonl \
      --out models/inspection/thresholds_frozen.json --signer qa.lead --key "$EDGE_SIGNING_KEY"
  training/.venv/bin/python training/freeze_evaluate.py evaluate \
      --frozen models/inspection/thresholds_frozen.json \
      --locked-manifest locked/manifest.jsonl --decisions locked/decisions.jsonl \
      --report locked/evaluation_report.json --key "$EDGE_SIGNING_KEY"
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

CLASS_NAMES = ("contamination", "flaw", "anomaly")


def _canonical(payload: dict) -> str:
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _sign(key: str, payload: dict) -> str:
    return hmac.new(key.encode("utf-8"), _canonical(payload).encode("utf-8"),
                    hashlib.sha256).hexdigest()


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def model_artifact_sha256(model_dir: Path) -> str:
    digest = hashlib.sha256()
    for name in ("model.pdmodel", "model.pdiparams"):
        path = model_dir / name
        if not path.exists():
            raise SystemExit(f"model artifact missing: {path}")
        digest.update(name.encode("utf-8"))
        digest.update(b"\0")
        digest.update(path.read_bytes())
    return digest.hexdigest()


def normalize_thresholds(thresholds: dict) -> dict[str, float]:
    return {name: float(thresholds[name]) for name in CLASS_NAMES}


def freeze_thresholds(thresholds: dict, model_sha256: str,
                      validation_manifest_sha256: str, signer: str,
                      meaning: str, key: str,
                      frozen_at: str | None = None) -> dict:
    if not signer:
        raise ValueError("signer is required for an e-signed threshold freeze")
    if not key:
        raise ValueError("signing key is required")
    if not model_sha256 or not validation_manifest_sha256:
        raise ValueError("model and validation manifest hashes are required")
    payload = {
        "schema": "thresholds.freeze.v1",
        "thresholds": normalize_thresholds(thresholds),
        "model_sha256": model_sha256,
        "validation_manifest_sha256": validation_manifest_sha256,
        "frozen_at": frozen_at or datetime.now(timezone.utc).isoformat(),
        "signer": signer,
        "meaning": meaning or "threshold freeze",
    }
    payload["signature"] = _sign(key, payload)
    return payload


def verify_freeze(frozen: dict, key: str) -> bool:
    if frozen.get("schema") != "thresholds.freeze.v1":
        return False
    signature = frozen.get("signature", "")
    if not signature:
        return False
    payload = {k: v for k, v in frozen.items() if k != "signature"}
    expected = _sign(key, payload)
    return hmac.compare_digest(signature, expected)


def binomial_cdf(k: int, n: int, p: float) -> float:
    """P(X <= k) for X ~ Binomial(n, p), computed in log space."""
    if p <= 0.0:
        return 1.0
    if p >= 1.0:
        return 1.0 if k >= n else 0.0
    if k < 0:
        return 0.0
    if k >= n:
        return 1.0
    log_p = math.log(p)
    log_q = math.log1p(-p)
    total = 0.0
    for i in range(k + 1):
        log_term = (math.lgamma(n + 1) - math.lgamma(i + 1) - math.lgamma(n - i + 1)
                    + i * log_p + (n - i) * log_q)
        total += math.exp(log_term)
    return min(1.0, total)


def clopper_pearson_upper(escapes: int, contaminated: int, confidence: float = 0.95) -> float:
    """Exact one-sided upper confidence bound for a binomial proportion."""
    if contaminated <= 0:
        return 1.0
    if escapes >= contaminated:
        return 1.0
    alpha = 1.0 - confidence
    low, high = 0.0, 1.0
    for _ in range(100):
        mid = (low + high) / 2.0
        if binomial_cdf(escapes, contaminated, mid) > alpha:
            low = mid
        else:
            high = mid
    return high


def load_manifest_records(path: Path) -> list[dict]:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        payload = json.loads(text)
        if isinstance(payload, dict):
            for key in ("images", "records", "items"):
                if isinstance(payload.get(key), list):
                    return payload[key]
        if isinstance(payload, list):
            return payload
        raise ValueError(f"unsupported manifest structure: {path}")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


def decide_from_scores(scores: dict, thresholds: dict[str, float]) -> str:
    for name in CLASS_NAMES:
        if float(scores.get(name, 0.0)) >= float(thresholds[name]):
            return "FAIL"
    return "PASS"


def evaluate_locked(frozen: dict, locked_records: list[dict], decision_rows: list[dict],
                    key: str, target_escape_upper: float = 0.001,
                    max_false_reject: float = 0.02,
                    signer: str | None = None,
                    meaning: str = "locked test set evaluation") -> dict:
    signature_valid = verify_freeze(frozen, key) if key else False
    errors: list[str] = []
    if not signature_valid:
        errors.append("threshold freeze signature is missing or invalid")

    thresholds = normalize_thresholds(frozen.get("thresholds", {}))
    predictions: dict[str, dict] = {}
    for row in decision_rows:
        if row.get("file"):
            predictions[row["file"]] = row

    true_fail = false_accept = true_pass = false_reject = 0
    missing_predictions: list[str] = []
    invalid_labels: list[str] = []
    for record in locked_records:
        file_name = record.get("file")
        label = record.get("label")
        if file_name not in predictions or not isinstance(predictions[file_name].get("scores"), dict):
            missing_predictions.append(str(file_name))
            continue
        if label == "clean":
            dirty = False
        elif label in ("contamination", "flaw"):
            dirty = True
        else:
            invalid_labels.append(str(file_name))
            continue
        decision = decide_from_scores(predictions[file_name]["scores"], thresholds)
        failed = decision == "FAIL"
        if dirty and failed:
            true_fail += 1
        elif dirty and not failed:
            false_accept += 1
        elif not dirty and failed:
            false_reject += 1
        else:
            true_pass += 1

    if missing_predictions:
        errors.append(f"{len(missing_predictions)} locked unit(s) have no prediction scores")
    if invalid_labels:
        errors.append(f"{len(invalid_labels)} locked unit(s) have invalid labels")

    contaminated = true_fail + false_accept
    clean = true_pass + false_reject
    escape_rate = (false_accept / contaminated) if contaminated else None
    false_reject_rate = (false_reject / clean) if clean else None
    escape_upper = clopper_pearson_upper(false_accept, contaminated, 0.95)

    accepted = (not errors and contaminated > 0 and clean > 0
                and escape_upper <= target_escape_upper
                and false_reject_rate is not None
                and false_reject_rate <= max_false_reject)
    if contaminated == 0:
        errors.append("locked test set has no contaminated units")
    if clean == 0:
        errors.append("locked test set has no clean units")
    if escape_upper > target_escape_upper:
        errors.append(
            f"escape upper bound {escape_upper:.5f} exceeds target {target_escape_upper:.5f}")
    if false_reject_rate is not None and false_reject_rate > max_false_reject:
        errors.append(
            f"false reject rate {false_reject_rate:.4f} exceeds ceiling {max_false_reject:.4f}")

    report = {
        "schema": "locked_evaluation.v1",
        "accepted": accepted,
        "errors": errors,
        "threshold_freeze_signature_valid": signature_valid,
        "thresholds": thresholds,
        "model_sha256": frozen.get("model_sha256"),
        "validation_manifest_sha256": frozen.get("validation_manifest_sha256"),
        "metrics": {
            "locked_units": len(locked_records),
            "contaminated_units": contaminated,
            "clean_units": clean,
            "true_fail": true_fail,
            "false_accepts": false_accept,
            "true_pass": true_pass,
            "false_rejects": false_reject,
            "escape_rate": escape_rate,
            "escape_upper_95": round(escape_upper, 6),
            "escape_target_upper_95": target_escape_upper,
            "false_reject_rate": false_reject_rate,
            "false_reject_ceiling": max_false_reject,
            "missing_predictions": missing_predictions,
            "invalid_labels": invalid_labels,
        },
        "signed_at": datetime.now(timezone.utc).isoformat(),
    }
    if signer:
        report["signer"] = signer
        report["meaning"] = meaning
        report["signature"] = _sign(key, report)
    return report


def verify_report(report: dict, key: str) -> bool:
    signature = report.get("signature", "")
    if not signature:
        return False
    payload = {k: v for k, v in report.items() if k != "signature"}
    return hmac.compare_digest(signature, _sign(key, payload))


def _resolve_key(args: argparse.Namespace) -> str:
    import os
    return args.key or os.environ.get("EDGE_SIGNING_KEY", "")


def cmd_freeze(args: argparse.Namespace) -> int:
    key = _resolve_key(args)
    model_sha = args.model_sha256 or model_artifact_sha256(args.model)
    manifest_sha = sha256_file(args.validation_manifest)
    frozen = freeze_thresholds(
        {
            "contamination": args.threshold_contamination,
            "flaw": args.threshold_flaw,
            "anomaly": args.threshold_anomaly,
        },
        model_sha, manifest_sha, args.signer, args.meaning, key)
    if args.out.exists() and not args.force:
        print(f"refusing to overwrite existing freeze {args.out}; pass --force to re-sign",
              file=sys.stderr)
        return 1
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(frozen, indent=2, ensure_ascii=False) + "\n",
                        encoding="utf-8")
    print(f"frozen thresholds -> {args.out} signer={args.signer} "
          f"model_sha256={model_sha[:12]}… manifest_sha256={manifest_sha[:12]}…")
    return 0


def cmd_evaluate(args: argparse.Namespace) -> int:
    key = _resolve_key(args)
    if not args.frozen.exists():
        print(f"frozen thresholds not found: {args.frozen}", file=sys.stderr)
        return 2
    if not args.locked_manifest.exists():
        print(f"locked manifest not found: {args.locked_manifest}", file=sys.stderr)
        return 2
    if not args.decisions.exists():
        print(f"decision file not found: {args.decisions}", file=sys.stderr)
        return 2
    frozen = json.loads(args.frozen.read_text(encoding="utf-8"))
    locked_records = load_manifest_records(args.locked_manifest)
    decision_rows = load_jsonl(args.decisions)
    report = evaluate_locked(
        frozen, locked_records, decision_rows, key,
        target_escape_upper=args.target_escape_upper,
        max_false_reject=args.max_false_reject,
        signer=args.signer, meaning=args.meaning)
    report["locked_manifest_sha256"] = sha256_file(args.locked_manifest)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                               encoding="utf-8")
    metrics = report["metrics"]
    print(f"locked_evaluation: {'ACCEPTED' if report['accepted'] else 'NOT ACCEPTED'} "
          f"escape_upper_95={metrics['escape_upper_95']} "
          f"target={metrics['escape_target_upper_95']} "
          f"false_reject_rate={metrics['false_reject_rate']} "
          f"contaminated={metrics['contaminated_units']} clean={metrics['clean_units']}")
    for error in report["errors"]:
        print(f"  FAIL {error}")
    return 0 if report["accepted"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)

    freeze = sub.add_parser("freeze", help="create a signed threshold freeze")
    freeze.add_argument("--threshold-contamination", type=float, default=0.55)
    freeze.add_argument("--threshold-flaw", type=float, default=0.55)
    freeze.add_argument("--threshold-anomaly", type=float, default=0.65)
    freeze.add_argument("--model", type=Path, default=None)
    freeze.add_argument("--model-sha256", default="")
    freeze.add_argument("--validation-manifest", type=Path, required=True)
    freeze.add_argument("--out", type=Path, required=True)
    freeze.add_argument("--signer", required=True)
    freeze.add_argument("--meaning", default="threshold freeze for locked evaluation")
    freeze.add_argument("--key", default="")
    freeze.add_argument("--force", action="store_true")
    freeze.set_defaults(func=cmd_freeze)

    evaluate = sub.add_parser("evaluate", help="evaluate a locked test set")
    evaluate.add_argument("--frozen", type=Path, required=True)
    evaluate.add_argument("--locked-manifest", type=Path, required=True)
    evaluate.add_argument("--decisions", type=Path, required=True)
    evaluate.add_argument("--report", type=Path, default=None)
    evaluate.add_argument("--target-escape-upper", type=float, default=0.001)
    evaluate.add_argument("--max-false-reject", type=float, default=0.02)
    evaluate.add_argument("--signer", default=None)
    evaluate.add_argument("--meaning", default="locked test set evaluation")
    evaluate.add_argument("--key", default="")
    evaluate.set_defaults(func=cmd_evaluate)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "freeze" and not _resolve_key(args):
        print("signing key required (--key or EDGE_SIGNING_KEY)", file=sys.stderr)
        return 2
    if args.command == "freeze" and not args.model_sha256 and args.model is None:
        print("provide --model <dir> or --model-sha256", file=sys.stderr)
        return 2
    if args.command == "evaluate" and not _resolve_key(args):
        print("signing key required (--key or EDGE_SIGNING_KEY)", file=sys.stderr)
        return 2
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
