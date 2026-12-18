#!/usr/bin/env python3
"""Build an active-learning review batch from decisions and human review logs.

Combines:
  * model decisions (training/infer_capture_dir.py output) ranked by
    uncertainty — threshold-normalised score closest to 1.0 or UNKNOWN;
  * pending items from the edge review log (`review.jsonl`, ReviewQueue
    `queued`/`reviewed` events) which are the highest-value labels.

Already-reviewed items are excluded from the queue and counted for retraining
cadence. Writes a JSON batch with priority, uncertainty and reason per unit.

Example:
  training/.venv/bin/python training/active_learning.py \
      --decisions training/capture/decisions.jsonl \
      --review training/capture/review.jsonl \
      --limit 20 --out training/capture/active_learning.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def load_lines(path: Path | None) -> list[dict]:
    if not path or not path.exists():
        return []
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            rows.append(json.loads(line))
        except json.JSONDecodeError:
            continue
    return rows


def uncertainty_from_ratio(ratio: float) -> float:
    return 1.0 / (1.0 + abs(ratio - 1.0))


def build_batch(decision_rows: list[dict], review_rows: list[dict],
                thresholds: dict[str, float], limit: int) -> dict:
    candidates: list[dict] = []

    for row in decision_rows:
        scores = row.get("scores")
        if not isinstance(scores, dict):
            continue
        decision = row.get("decision", "UNKNOWN")
        if decision == "UNKNOWN":
            uncertainty = 1.0
            worst_class = "unknown"
            worst_ratio = None
            reason = "model returned UNKNOWN; review needed"
        else:
            ratios = {name: float(scores.get(name, 0.0)) / max(threshold, 1e-6)
                      for name, threshold in thresholds.items()}
            worst_class = max(ratios, key=ratios.get)
            worst_ratio = ratios[worst_class]
            uncertainty = uncertainty_from_ratio(worst_ratio)
            reason = ("score near threshold" if 0.75 <= worst_ratio <= 1.25
                      else "low-confidence decision")
        candidates.append({
            "source": "decisions",
            "file": row.get("file"),
            "sequence": row.get("sequence"),
            "label": row.get("ground_truth"),
            "model_decision": decision,
            "scores": scores,
            "worst_class": worst_class,
            "max_threshold_ratio": round(worst_ratio, 4) if worst_ratio is not None else None,
            "uncertainty": round(uncertainty, 4),
            "priority": round(uncertainty, 4),
            "reason": reason,
        })

    # ReviewQueue JSONL: queued/reviewed events. LATEST state per sequence wins.
    review_state: dict[int, dict] = {}
    reviewed_count = 0
    for row in review_rows:
        if row.get("record_type") == "inspection":
            continue
        sequence = row.get("sequence")
        if sequence is None:
            continue
        entry = review_state.setdefault(sequence, {"sequence": sequence})
        if row.get("event") == "queued" or row.get("record_type") == "review":
            entry.update({
                "camera": row.get("camera", entry.get("camera")),
                "model_decision": row.get("decision") or row.get("model_decision"),
                "reason": row.get("reason", entry.get("reason")),
                "shadow": row.get("shadow", entry.get("shadow")),
            })
        if row.get("event") == "reviewed" or row.get("record_type") == "review":
            entry["reviewed"] = True
            entry["disposition"] = row.get("disposition")
            entry["operator"] = row.get("operator")

    for sequence, entry in sorted(review_state.items()):
        if entry.get("reviewed"):
            reviewed_count += 1
            continue
        candidates.append({
            "source": "review",
            "file": None,
            "sequence": sequence,
            "camera": entry.get("camera"),
            "label": None,
            "model_decision": entry.get("model_decision") or "UNKNOWN",
            "scores": None,
            "worst_class": None,
            "max_threshold_ratio": None,
            "uncertainty": 1.0,
            "priority": 1.5,
            "shadow": bool(entry.get("shadow")),
            "reason": "pending human disposition (highest-value label)",
        })

    candidates.sort(key=lambda item: (-item["priority"], -item["uncertainty"],
                                      str(item.get("file") or item.get("sequence"))))
    if limit and limit > 0:
        selected = candidates[:limit]
    else:
        selected = candidates

    return {
        "schema": "active_learning.v1",
        "thresholds": thresholds,
        "limit": limit,
        "total_candidates": len(candidates),
        "selected_count": len(selected),
        "reviewed_available_for_retraining": reviewed_count,
        "candidates": selected,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--decisions", type=Path, default=None)
    parser.add_argument("--review", type=Path, default=None)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--limit", type=int, default=50)
    parser.add_argument("--threshold-contamination", type=float, default=0.55)
    parser.add_argument("--threshold-flaw", type=float, default=0.55)
    parser.add_argument("--threshold-anomaly", type=float, default=0.65)
    args = parser.parse_args(argv)

    thresholds = {
        "contamination": args.threshold_contamination,
        "flaw": args.threshold_flaw,
        "anomaly": args.threshold_anomaly,
    }
    report = build_batch(load_lines(args.decisions), load_lines(args.review),
                         thresholds, args.limit)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                            encoding="utf-8")
    print(f"active_learning: selected={report['selected_count']} "
          f"total={report['total_candidates']} "
          f"reviewed_labels={report['reviewed_available_for_retraining']} out={args.out or '-'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
