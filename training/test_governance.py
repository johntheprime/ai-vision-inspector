"""Tests for data governance tools (run with training/.venv/bin/python)."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path

import numpy as np
from PIL import Image

import active_learning
import data_audit
import freeze_evaluate
import mine_hard_negatives


def write_noise_image(path: Path, seed: int, size: int = 300) -> None:
    rng = np.random.default_rng(seed)
    arr = rng.integers(60, 190, size=(size, size), dtype=np.uint8)
    Image.fromarray(arr, mode="L").save(path)


class DataAuditTests(unittest.TestCase):
    def make_dataset(self, root: Path, bad_annotator: bool = False,
                     duplicate: bool = False, black: bool = False) -> Path:
        images = root / "images"
        images.mkdir()
        labels = ["clean"] * 4 + ["contamination"] * 4 + ["flaw"] * 4
        lots = ["LOT-A", "LOT-A", "LOT-A", "LOT-A",
                "LOT-B", "LOT-B", "LOT-B", "LOT-B",
                "LOT-C", "LOT-C", "LOT-D", "LOT-D"]
        records = []
        for index, label in enumerate(labels):
            name = f"unit_{index:03d}_{label}.png"
            if duplicate and index == 11:
                # Identical file under a conflicting label.
                Image.open(images / "unit_000_clean.png").save(images / name)
            elif black and index == 0:
                Image.fromarray(np.zeros((300, 300), dtype=np.uint8), mode="L").save(images / name)
            else:
                write_noise_image(images / name, seed=index + 1)
            record = {
                "file": name,
                "label": label,
                "lot": lots[index],
                "collected_at": f"2026-12-{10 + int(lots[index][-1] == 'D'):02d}T08:00:00Z",
                "annotator_a": label,
                "annotator_b": label,
            }
            if bad_annotator:
                record.pop("annotator_b")
            records.append(record)
        manifest = images / "manifest.jsonl"
        manifest.write_text("\n".join(json.dumps(r) for r in records) + "\n", encoding="utf-8")
        return manifest

    def test_gate_passes_clean_dataset(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = self.make_dataset(root)
            args = data_audit.build_parser().parse_args([
                "--manifest", str(manifest), "--min-total", "10",
                "--min-per-class", "3", "--min-clean", "3", "--min-lots", "2",
                "--min-double-fraction", "0.5",
            ])
            report = data_audit.audit(args)
            self.assertTrue(report["passed"], report["failures"])
            summary = report["summary"]
            self.assertEqual(summary["class_counts"],
                             {"clean": 4, "contamination": 4, "flaw": 4})
            self.assertEqual(summary["label_consistency"]["kappa"], 1.0)
            splits = summary["splits_by_lot"]
            overlap = (set(splits["train"]) & set(splits["val"])) | (
                set(splits["train"]) & set(splits["test"])) | (
                set(splits["val"]) & set(splits["test"]))
            self.assertFalse(overlap)
            self.assertEqual(set(splits["train"] + splits["val"] + splits["test"]),
                             {"LOT-A", "LOT-B", "LOT-C", "LOT-D"})

    def test_gate_fails_without_double_annotation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = self.make_dataset(root, bad_annotator=True)
            args = data_audit.build_parser().parse_args([
                "--manifest", str(manifest), "--min-total", "10",
                "--min-per-class", "3", "--min-clean", "3",
            ])
            report = data_audit.audit(args)
            self.assertFalse(report["passed"])
            self.assertTrue(any("label consistency" in f for f in report["failures"]))

    def test_gate_fails_on_duplicate_label_conflict(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = self.make_dataset(root, duplicate=True)
            args = data_audit.build_parser().parse_args([
                "--manifest", str(manifest), "--min-total", "10",
                "--min-per-class", "3", "--min-clean", "3",
            ])
            report = data_audit.audit(args)
            self.assertFalse(report["passed"])
            self.assertTrue(any("duplicate" in f for f in report["failures"]))
            groups = report["summary"]["duplicate_groups"]
            self.assertTrue(groups)
            self.assertTrue(any(group.get("label_conflict") for group in groups)
                            or any(group.get("kind") == "exact" for group in groups))

    def test_gate_fails_on_bad_quality(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = self.make_dataset(root, black=True)
            args = data_audit.build_parser().parse_args([
                "--manifest", str(manifest), "--min-total", "10",
                "--min-per-class", "3", "--min-clean", "3", "--max-bad-fraction", "0.0",
            ])
            report = data_audit.audit(args)
            self.assertFalse(report["passed"])
            self.assertTrue(any("quality" in f for f in report["failures"]))
            issues = report["summary"]["quality"]["issues"]
            self.assertTrue(any("underexposed" in item["issues"] for item in issues))


class HardNegativeTests(unittest.TestCase):
    def test_ranks_clean_suspicious_units(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            manifest = root / "manifest.jsonl"
            manifest.write_text("\n".join(json.dumps(r) for r in [
                {"file": "c1.jpg", "label": "clean"},
                {"file": "c2.jpg", "label": "clean"},
                {"file": "c3.jpg", "label": "clean"},
            ]) + "\n", encoding="utf-8")
            decisions = root / "decisions.jsonl"
            rows = [
                {"file": "c1.jpg", "decision": "PASS", "scores": {"anomaly": 0.60}},
                {"file": "c2.jpg", "decision": "PASS", "scores": {"anomaly": 0.10}},
                {"file": "c3.jpg", "decision": "FAIL", "scores": {"flaw": 0.58}},
                {"file": "d1.jpg", "decision": "FAIL", "ground_truth": "contamination",
                 "scores": {"contamination": 0.99}},
            ]
            decisions.write_text("\n".join(json.dumps(r) for r in rows) + "\n", encoding="utf-8")
            report = mine_hard_negatives.mine(
                decisions, manifest,
                {"contamination": 0.55, "flaw": 0.55, "anomaly": 0.65},
                min_risk=0.5, top=2)
            self.assertEqual(report["clean_rows_considered"], 3)
            self.assertEqual(report["candidate_count"], 2)
            self.assertEqual([c["file"] for c in report["candidates"]], ["c3.jpg", "c1.jpg"])
            self.assertIn("falsely rejected", report["candidates"][0]["reason"])
            self.assertGreater(report["candidates"][1]["risk"], 0.9)


class ActiveLearningTests(unittest.TestCase):
    def test_uncertainty_and_review_priority(self) -> None:
        decisions = [
            {"file": "near.jpg", "decision": "PASS", "scores": {"contamination": 0.54}},
            {"file": "far.jpg", "decision": "PASS", "scores": {"contamination": 0.10}},
            {"file": "unknown.jpg", "decision": "UNKNOWN", "scores": {}},
        ]
        review = [
            {"event": "queued", "sequence": 1, "decision": "FAIL", "shadow": True,
             "reason": "surface flaw"},
            {"event": "queued", "sequence": 2, "decision": "FAIL", "shadow": True},
            {"event": "reviewed", "sequence": 2, "disposition": "PASS", "operator": "alice"},
            {"event": "queued", "sequence": 3, "decision": "UNKNOWN", "shadow": True},
        ]
        report = active_learning.build_batch(
            decisions, review,
            {"contamination": 0.55, "flaw": 0.55, "anomaly": 0.65}, limit=10)
        self.assertEqual(report["reviewed_available_for_retraining"], 1)
        by_key = {(c["source"], c.get("file") or c.get("sequence")): c
                  for c in report["candidates"]}
        self.assertNotIn(("review", 2), by_key)
        self.assertIn(("review", 1), by_key)
        self.assertIn(("review", 3), by_key)
        self.assertGreater(by_key[("review", 1)]["priority"], by_key[("decisions", "unknown.jpg")]["priority"])
        self.assertGreater(by_key[("decisions", "unknown.jpg")]["uncertainty"],
                           by_key[("decisions", "near.jpg")]["uncertainty"])
        self.assertGreater(by_key[("decisions", "near.jpg")]["uncertainty"],
                           by_key[("decisions", "far.jpg")]["uncertainty"])
        self.assertGreater(by_key[("decisions", "near.jpg")]["priority"],
                           by_key[("decisions", "far.jpg")]["priority"])

        limited = active_learning.build_batch(
            decisions, review,
            {"contamination": 0.55, "flaw": 0.55, "anomaly": 0.65}, limit=2)
        self.assertEqual(limited["selected_count"], 2)
        self.assertTrue(all(c["source"] == "review" for c in limited["candidates"]))


class FreezeEvaluateTests(unittest.TestCase):
    def test_confidence_bounds_match_rule_of_three(self) -> None:
        self.assertAlmostEqual(freeze_evaluate.clopper_pearson_upper(0, 300), 0.00993, places=4)
        self.assertAlmostEqual(freeze_evaluate.clopper_pearson_upper(0, 3000), 0.000998, places=5)
        self.assertAlmostEqual(freeze_evaluate.clopper_pearson_upper(0, 30), 0.0950, places=3)
        self.assertEqual(freeze_evaluate.clopper_pearson_upper(0, 0), 1.0)
        self.assertEqual(freeze_evaluate.clopper_pearson_upper(5, 5), 1.0)

    def test_freeze_signature_and_tamper(self) -> None:
        frozen = freeze_evaluate.freeze_thresholds(
            {"contamination": 0.55, "flaw": 0.55, "anomaly": 0.65},
            "a" * 64, "b" * 64, "qa.lead", "freeze before opening locked set", "secret-key")
        self.assertTrue(freeze_evaluate.verify_freeze(frozen, "secret-key"))
        self.assertFalse(freeze_evaluate.verify_freeze(frozen, "wrong-key"))
        tampered = dict(frozen)
        tampered["thresholds"] = dict(frozen["thresholds"], contamination=0.99)
        self.assertFalse(freeze_evaluate.verify_freeze(tampered, "secret-key"))

    def test_locked_evaluation_accepts_clean_zero_escape(self) -> None:
        frozen = freeze_evaluate.freeze_thresholds(
            {"contamination": 0.55, "flaw": 0.55, "anomaly": 0.65},
            "a" * 64, "b" * 64, "qa.lead", "freeze", "secret-key")
        records = [{"file": f"d{i}.jpg", "label": "contamination"} for i in range(3000)]
        records += [{"file": f"c{i}.jpg", "label": "clean"} for i in range(100)]
        decisions = [{"file": f"d{i}.jpg", "scores": {"contamination": 0.9}}
                     for i in range(3000)]
        # One clean false reject (1% <= 2% ceiling).
        decisions += [{"file": f"c{i}.jpg",
                       "scores": {"contamination": 0.56 if i == 0 else 0.10}}
                      for i in range(100)]
        report = freeze_evaluate.evaluate_locked(
            frozen, records, decisions, "secret-key",
            target_escape_upper=0.001, max_false_reject=0.02)
        self.assertTrue(report["accepted"], report["errors"])
        self.assertEqual(report["metrics"]["escape_upper_95"], 0.000998)
        self.assertEqual(report["metrics"]["false_rejects"], 1)
        self.assertEqual(report["metrics"]["false_reject_rate"], 0.01)

    def test_locked_evaluation_rejects_escapes_and_bad_signature(self) -> None:
        frozen = freeze_evaluate.freeze_thresholds(
            {"contamination": 0.55, "flaw": 0.55, "anomaly": 0.65},
            "a" * 64, "b" * 64, "qa.lead", "freeze", "secret-key")
        records = [{"file": f"d{i}.jpg", "label": "flaw"} for i in range(300)]
        records += [{"file": f"c{i}.jpg", "label": "clean"} for i in range(100)]
        decisions = [{"file": f"d{i}.jpg",
                      "scores": {"flaw": 0.1 if i < 3 else 0.9}} for i in range(300)]
        decisions += [{"file": f"c{i}.jpg", "scores": {"flaw": 0.1}} for i in range(100)]
        report = freeze_evaluate.evaluate_locked(
            frozen, records, decisions, "secret-key",
            target_escape_upper=0.001, max_false_reject=0.02, signer="qa.lead")
        self.assertFalse(report["accepted"])
        self.assertEqual(report["metrics"]["false_accepts"], 3)
        self.assertTrue(any("escape upper bound" in e for e in report["errors"]))
        self.assertTrue(freeze_evaluate.verify_report(report, "secret-key"))
        bad_signature = freeze_evaluate.evaluate_locked(
            frozen, records, decisions, "wrong-key")
        self.assertFalse(bad_signature["accepted"])
        self.assertTrue(any("signature" in e for e in bad_signature["errors"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
