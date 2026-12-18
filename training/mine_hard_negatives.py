#!/usr/bin/env python3
"""Mine hard negatives: clean units the model scores as suspicious.

False rejects are dominated by clean units that look defective (residue,
shadows, reflections, wrinkled film). This script reads a decisions JSONL
(from training/infer_capture_dir.py), selects ground-truth-clean units with
the highest threshold-normalised score, and emits a ranked candidate list for
human confirmation before adding them to the training set as clean tiles.

Example:
  training/.venv/bin/python training/mine_hard_negatives.py \
      --decisions training/capture/decisions.jsonl \
      --manifest training/capture/incoming/manifest.jsonl \
      --out training/capture/hard_negatives.json --top 20 --min-risk 0.5
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path


def load_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


def load_labels(manifest: Path | None) -> dict[str, str]:
    if not manifest or not manifest.exists():
        return {}
    text = manifest.read_text(encoding="utf-8")
    if manifest.suffix.lower() == ".json":
        payload = json.loads(text)
        records = payload.get("images", payload) if isinstance(payload, dict) else payload
    else:
        records = [json.loads(line) for line in text.splitlines() if line.strip()]
    return {record.get("file"): record.get("label", "clean") for record in records
            if record.get("file")}


def mine(decisions_path: Path, manifest: Path | None, thresholds: dict[str, float],
         min_risk: float, top: int) -> dict:
    labels = load_labels(manifest)
    candidates: list[dict] = []
    skipped_unknown_label = 0
    clean_rows = 0

    for row in load_jsonl(decisions_path):
        file_name = row.get("file")
        scores = row.get("scores")
        if not file_name or not isinstance(scores, dict):
            continue
        label = row.get("ground_truth") or labels.get(file_name)
        if label is None:
            skipped_unknown_label += 1
            continue
        if label != "clean":
            continue
        clean_rows += 1
        ratios = {name: float(scores.get(name, 0.0)) / max(threshold, 1e-6)
                  for name, threshold in thresholds.items()}
        worst_class = max(ratios, key=ratios.get)
        risk = ratios[worst_class]
        if risk < min_risk:
            continue
        reasons = []
        if row.get("decision") == "FAIL":
            reasons.append("clean unit falsely rejected")
        if risk >= 1.0:
            reasons.append("clean unit would be rejected at frozen thresholds")
        elif risk >= 0.8:
            reasons.append("clean unit close to threshold")
        else:
            reasons.append("elevated score on clean unit")
        candidates.append({
            "file": file_name,
            "label": "clean",
            "model_decision": row.get("decision"),
            "scores": scores,
            "risk": round(risk, 4),
            "worst_class": worst_class,
            "reason": "; ".join(reasons),
        })

    candidates.sort(key=lambda item: (-item["risk"], item["file"]))
    if top and top > 0:
        candidates = candidates[:top]
    return {
        "schema": "hard_negatives.v1",
        "thresholds": thresholds,
        "min_risk": min_risk,
        "clean_rows_considered": clean_rows,
        "skipped_unknown_label": skipped_unknown_label,
        "candidate_count": len(candidates),
        "candidates": candidates,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--decisions", type=Path, required=True)
    parser.add_argument("--manifest", type=Path, default=None)
    parser.add_argument("--out", type=Path, default=None)
    parser.add_argument("--threshold-contamination", type=float, default=0.55)
    parser.add_argument("--threshold-flaw", type=float, default=0.55)
    parser.add_argument("--threshold-anomaly", type=float, default=0.65)
    parser.add_argument("--min-risk", type=float, default=0.5)
    parser.add_argument("--top", type=int, default=20,
                        help="maximum candidates (0 = all)")
    args = parser.parse_args(argv)

    thresholds = {
        "contamination": args.threshold_contamination,
        "flaw": args.threshold_flaw,
        "anomaly": args.threshold_anomaly,
    }
    report = mine(args.decisions, args.manifest, thresholds, args.min_risk, args.top)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                            encoding="utf-8")
    print(f"hard_negatives: clean_rows={report['clean_rows_considered']} "
          f"candidates={report['candidate_count']} out={args.out or '-'}")
    for candidate in report["candidates"][:5]:
        print(f"  {candidate['file']} risk={candidate['risk']} {candidate['reason']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
