#!/usr/bin/env python3
"""Data audit gate required before any model training or threshold tuning.

Checks (see docs/ARCHITECTURE.md §10):
  1. Label consistency across two annotators (Cohen's kappa).
  2. Near-duplicate / exact-duplicate detection.
  3. Per-class counts and minimum dataset size.
  4. Image quality screening (resolution, exposure, clipping, blur).
  5. Lot metadata present and enough lots for a lot/time-based split.

Exit code 0 only when the gate passes; 1 otherwise. Writes a JSON report with
--report (never contains image pixels, only paths and metrics).

Example:
  training/.venv/bin/python training/data_audit.py \
      --manifest training/capture/incoming/manifest.jsonl \
      --report training/audit_report.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
from PIL import Image

VALID_LABELS = {"clean", "contamination", "flaw"}
DEFECT_LABELS = VALID_LABELS - {"clean"}


def load_records(manifest_path: Path) -> list[dict]:
    """Accept manifest.jsonl (one record per line) or manifest.json ({images:[...]})."""
    text = manifest_path.read_text(encoding="utf-8")
    if manifest_path.suffix.lower() == ".json":
        payload = json.loads(text)
        if isinstance(payload, dict):
            for key in ("images", "records", "items"):
                if isinstance(payload.get(key), list):
                    return payload[key]
        if isinstance(payload, list):
            return payload
        raise SystemExit(f"unsupported manifest structure in {manifest_path}")
    return [json.loads(line) for line in text.splitlines() if line.strip()]


def cohen_kappa(pairs: list[tuple[str, str]]) -> tuple[float, float]:
    n = len(pairs)
    if n == 0:
        return 0.0, 0.0
    agreement = sum(1 for a, b in pairs if a == b) / n
    count_a = Counter(a for a, _ in pairs)
    count_b = Counter(b for _, b in pairs)
    labels = set(count_a) | set(count_b)
    expected = sum((count_a[label] / n) * (count_b[label] / n) for label in labels)
    if expected >= 1.0:
        return agreement, 1.0
    return agreement, (agreement - expected) / (1.0 - expected)


def _bits_from_image(image: Image.Image, size: int = 8) -> int:
    small = image.convert("L").resize((size, size), Image.Resampling.BILINEAR)
    values = small.tobytes()
    mean = sum(values) / len(values)
    bits = 0
    for value in values:
        bits = (bits << 1) | (1 if value >= mean else 0)
    return bits


def _thumbnail(image: Image.Image) -> np.ndarray:
    small = image.convert("L").resize((32, 32), Image.Resampling.BILINEAR)
    return np.asarray(small, dtype=np.float32)


def quality_metrics(image: Image.Image) -> dict:
    arr = np.asarray(image.convert("L"), dtype=np.float32)
    clipped = float(((arr <= 2) | (arr >= 253)).mean())
    if arr.shape[0] >= 3 and arr.shape[1] >= 3:
        center = arr[1:-1, 1:-1]
        laplacian = (4.0 * center - arr[:-2, 1:-1] - arr[2:, 1:-1]
                     - arr[1:-1, :-2] - arr[1:-1, 2:])
        blur = float(laplacian.var())
    else:
        blur = 0.0
    return {
        "width": image.width,
        "height": image.height,
        "mean": round(float(arr.mean()), 2),
        "clipped_fraction": round(clipped, 4),
        "laplacian_variance": round(blur, 2),
    }


def audit(args: argparse.Namespace) -> dict:
    manifest_path = args.manifest
    data_dir = args.data_dir or manifest_path.parent
    records = load_records(manifest_path)

    failures: list[str] = []
    warnings: list[str] = []

    if not records:
        return {"passed": False, "failures": ["manifest is empty"], "warnings": []}

    # --- Structure / labels / lots -------------------------------------
    seen_files: Counter[str] = Counter()
    bad_labels: list[dict] = []
    missing_files: list[str] = []
    missing_lot: list[str] = []
    class_counts: Counter[str] = Counter()
    lot_counts: Counter[str] = Counter()
    lot_first_seen: dict[str, str] = {}
    kappa_pairs: list[tuple[str, str]] = []
    annotated_records = 0
    has_annotator_fields = False

    for index, raw in enumerate(records):
        record = dict(raw)
        file_name = record.get("file") or record.get("filename")
        if not file_name:
            failures.append(f"record {index} has no file field")
            continue
        seen_files[file_name] += 1
        label = record.get("label")
        if label not in VALID_LABELS:
            bad_labels.append({"file": file_name, "label": label})
        else:
            class_counts[label] += 1
        lot = record.get("lot")
        if lot in (None, ""):
            missing_lot.append(file_name)
        else:
            lot_counts[str(lot)] += 1
            stamp = str(record.get("collected_at") or record.get("captured_at") or "")
            if str(lot) not in lot_first_seen or (stamp and stamp < lot_first_seen[str(lot)]):
                lot_first_seen[str(lot)] = stamp
        path = data_dir / file_name
        if not path.exists():
            missing_files.append(file_name)

        annotator_a = record.get("annotator_a")
        annotator_b = record.get("annotator_b")
        if annotator_a is not None or annotator_b is not None:
            has_annotator_fields = True
        if annotator_a is not None and annotator_b is not None:
            annotated_records += 1
            kappa_pairs.append((str(annotator_a), str(annotator_b)))

    duplicate_files = sorted(name for name, count in seen_files.items() if count > 1)
    if duplicate_files:
        failures.append(f"duplicate manifest entries for {len(duplicate_files)} file(s)")
    if bad_labels:
        failures.append(f"{len(bad_labels)} record(s) have invalid labels")
    if missing_files:
        failures.append(f"{len(missing_files)} image file(s) missing on disk")
    if missing_lot:
        failures.append(f"{len(missing_lot)} record(s) missing lot metadata")
    if args.min_total and len(records) < args.min_total:
        failures.append(f"dataset has {len(records)} records, minimum is {args.min_total}")
    for label, minimum in (("clean", args.min_clean), ("contamination", args.min_per_class),
                           ("flaw", args.min_per_class)):
        if args.min_per_class and class_counts.get(label, 0) < minimum:
            failures.append(f"class {label} has {class_counts.get(label, 0)} images, minimum is {minimum}")
    if len(lot_counts) < args.min_lots:
        failures.append(f"only {len(lot_counts)} lot(s) present, minimum is {args.min_lots} for lot-based splits")

    # --- Label consistency (Cohen's kappa) -----------------------------
    n_records = len(records)
    double_fraction = (annotated_records / n_records) if n_records else 0.0
    kappa_info = {"double_annotated": annotated_records,
                  "double_annotated_fraction": round(double_fraction, 4),
                  "kappa": None, "agreement": None}
    if not has_annotator_fields or annotated_records == 0:
        failures.append("label consistency: no double-annotated records (need annotator_a and annotator_b)")
    else:
        agreement, kappa = cohen_kappa(kappa_pairs)
        kappa_info["agreement"] = round(agreement, 4)
        kappa_info["kappa"] = round(kappa, 4)
        if double_fraction < args.min_double_fraction:
            failures.append(
                f"label consistency: only {double_fraction:.1%} double-annotated, "
                f"minimum is {args.min_double_fraction:.0%}")
        if kappa < args.min_kappa:
            failures.append(f"label consistency: Cohen's kappa {kappa:.3f} < {args.min_kappa}")

    # --- Image loading, quality and duplicate hashes -------------------
    quality_issues: list[dict] = []
    fingerprints: list[dict] = []
    unreadable: list[str] = []
    bad_quality = 0
    for raw in records:
        record = dict(raw)
        file_name = record.get("file") or record.get("filename")
        if not file_name:
            continue
        path = data_dir / file_name
        if not path.exists():
            continue
        try:
            with Image.open(path) as image:
                image.load()
                metrics = quality_metrics(image)
                bits = _bits_from_image(image)
                thumb = _thumbnail(image)
                digest = hashlib.sha256(path.read_bytes()).hexdigest()
        except Exception as exc:  # unreadable image is a hard failure
            unreadable.append(file_name)
            quality_issues.append({"file": file_name, "issues": ["unreadable"], "error": str(exc)})
            bad_quality += 1
            continue

        issues: list[str] = []
        if metrics["width"] < args.min_width or metrics["height"] < args.min_height:
            issues.append("low_resolution")
        if metrics["mean"] < args.min_mean:
            issues.append("underexposed")
        if metrics["mean"] > args.max_mean:
            issues.append("overexposed")
        if metrics["clipped_fraction"] > args.max_clipped:
            issues.append("clipped")
        if metrics["laplacian_variance"] < args.min_blur:
            issues.append("blurry")
        if issues:
            bad_quality += 1
            quality_issues.append({"file": file_name, "issues": issues, "metrics": metrics})
        fingerprints.append({
            "file": file_name,
            "label": record.get("label"),
            "lot": record.get("lot"),
            "sha256": digest,
            "bits": bits,
            "thumb": thumb,
        })

    readable = max(1, len(fingerprints))
    bad_fraction = bad_quality / readable
    if unreadable:
        failures.append(f"{len(unreadable)} image(s) unreadable")
    if bad_fraction > args.max_bad_fraction:
        failures.append(
            f"image quality: {bad_quality}/{len(fingerprints)} ({bad_fraction:.1%}) flagged, "
            f"maximum is {args.max_bad_fraction:.0%}")

    # Exact duplicates and perceptual near-duplicates.
    duplicate_groups: list[dict] = []
    by_sha: dict[str, list[dict]] = defaultdict(list)
    for fp in fingerprints:
        by_sha[fp["sha256"]].append(fp)
    reported_pairs: set[tuple[str, str]] = set()
    for group in by_sha.values():
        if len(group) > 1:
            files = sorted(fp["file"] for fp in group)
            duplicate_groups.append({"kind": "exact", "files": files})
            for i in range(len(files)):
                for j in range(i + 1, len(files)):
                    reported_pairs.add((files[i], files[j]))

    for i in range(len(fingerprints)):
        a = fingerprints[i]
        for j in range(i + 1, len(fingerprints)):
            b = fingerprints[j]
            pair = tuple(sorted((a["file"], b["file"])))
            if pair in reported_pairs:
                continue
            distance = (a["bits"] ^ b["bits"]).bit_count()
            if distance > args.duplicate_distance:
                continue
            mae = float(np.mean(np.abs(a["thumb"] - b["thumb"])))
            if mae <= args.duplicate_mae:
                reported_pairs.add(pair)
                same_label = a["label"] == b["label"]
                duplicate_groups.append({
                    "kind": "near",
                    "files": list(pair),
                    "hamming_distance": distance,
                    "mean_abs_diff": round(mae, 3),
                    "label_conflict": not same_label,
                })
    cross_label_dups = [group for group in duplicate_groups if group.get("label_conflict")]
    if duplicate_groups:
        failures.append(
            f"duplicate/near-duplicate images detected: {len(duplicate_groups)} group(s), "
            f"{len(cross_label_dups)} with conflicting labels")
    if cross_label_dups:
        failures.append("duplicate images carry different labels; adjudicate labels before training")

    # --- Lot/time based split ------------------------------------------
    lot_order = sorted(lot_counts, key=lambda lot: (lot_first_seen.get(lot) or "", lot))
    splits: dict[str, list[str]] = {"train": [], "val": [], "test": []}
    if lot_order:
        n_lots = len(lot_order)
        if n_lots == 1:
            splits["train"] = lot_order
        elif n_lots == 2:
            splits["train"] = lot_order[:1]
            splits["test"] = lot_order[1:]
        else:
            test_count = max(1, int(round(n_lots * 0.15)))
            val_count = max(1, int(round(n_lots * 0.15)))
            if test_count + val_count >= n_lots:
                test_count, val_count = 1, 1
            splits["train"] = lot_order[:n_lots - test_count - val_count]
            splits["val"] = lot_order[n_lots - test_count - val_count:n_lots - test_count]
            splits["test"] = lot_order[n_lots - test_count:]
        warnings.append("split assignment is by production lot/time order; verify time order metadata")

    report = {
        "gate": "data_audit",
        "passed": len(failures) == 0,
        "failures": failures,
        "warnings": warnings,
        "summary": {
            "records": len(records),
            "class_counts": dict(sorted(class_counts.items())),
            "lot_counts": dict(sorted(lot_counts.items())),
            "duplicate_groups": duplicate_groups,
            "duplicate_entries": duplicate_files,
            "missing_files": missing_files,
            "missing_lot": missing_lot,
            "bad_labels": bad_labels,
            "label_consistency": kappa_info,
            "quality": {
                "flagged": bad_quality,
                "flagged_fraction": round(bad_fraction, 4),
                "issues": quality_issues,
            },
            "splits_by_lot": splits,
        },
    }
    return report


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--manifest", type=Path, required=True)
    parser.add_argument("--data-dir", type=Path, default=None,
                        help="image directory (default: manifest parent directory)")
    parser.add_argument("--report", type=Path, default=None, help="write JSON report to this path")
    parser.add_argument("--min-kappa", type=float, default=0.80)
    parser.add_argument("--min-double-fraction", type=float, default=0.10)
    parser.add_argument("--min-per-class", type=int, default=5)
    parser.add_argument("--min-clean", type=int, default=5)
    parser.add_argument("--min-total", type=int, default=20)
    parser.add_argument("--min-lots", type=int, default=2)
    parser.add_argument("--duplicate-distance", type=int, default=2)
    parser.add_argument("--duplicate-mae", type=float, default=2.0)
    parser.add_argument("--max-bad-fraction", type=float, default=0.10)
    parser.add_argument("--min-width", type=int, default=224)
    parser.add_argument("--min-height", type=int, default=224)
    parser.add_argument("--min-mean", type=float, default=15.0)
    parser.add_argument("--max-mean", type=float, default=240.0)
    parser.add_argument("--max-clipped", type=float, default=0.30)
    parser.add_argument("--min-blur", type=float, default=5.0)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = audit(args)
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n",
                               encoding="utf-8")
    summary = report.get("summary", {})
    print(f"data_audit: {'PASS' if report['passed'] else 'FAIL'} "
          f"records={summary.get('records', 0)} classes={summary.get('class_counts', {})} "
          f"lots={summary.get('lot_counts', {})}")
    for failure in report.get("failures", []):
        print(f"  FAIL {failure}")
    for warning in report.get("warnings", []):
        print(f"  WARN {warning}")
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
