"""Tests for GxP validation lifecycle, e-signature verification and retention."""

from __future__ import annotations

import hashlib
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from central import validation, verification
from central.errors import ConflictError
from central.server import make_server
from central.service import CentralService

SIGNING_KEY = "central-validation-test-key-01"


class ValidationSuiteTests(unittest.TestCase):
    def test_all_protocols_pass_and_report_is_signed(self) -> None:
        report = validation.run_validation("ALL", SIGNING_KEY, "qa1")
        self.assertEqual(report["schema"], "validation.report.v1")
        self.assertEqual(report["protocol"], "ALL")
        self.assertEqual(report["summary"]["failed"], 0, report["checks"])
        self.assertEqual(report["summary"]["status"], "PASS")
        protocols = {item["protocol"] for item in report["checks"]}
        self.assertEqual(protocols, {"IQ", "OQ", "PQ"})
        self.assertGreaterEqual(len(report["checks"]), 15)
        for check in report["checks"]:
            self.assertEqual(check["status"], "PASS", f"{check['id']}: {check['detail']}")
        verified = verification.verify_report(report, SIGNING_KEY)
        self.assertTrue(verified["valid"])
        self.assertTrue(verified["signature_valid"])
        self.assertIsNone(verified["review_signature_valid"])

    def test_report_review_tamper_and_placeholder_key(self) -> None:
        report = validation.run_validation("PQ", SIGNING_KEY, "qa1")
        self.assertEqual(report["summary"]["status"], "PASS")
        reviewed = validation.review_validation(
            report, "qa2", "QA review and approval of PQ report", SIGNING_KEY)
        verified = verification.verify_report(reviewed, SIGNING_KEY)
        self.assertTrue(verified["valid"])
        self.assertTrue(verified["signature_valid"])
        self.assertTrue(verified["review_signature_valid"])
        self.assertEqual(verified["reviewer"], "qa2")

        with self.assertRaises(ConflictError):
            validation.review_validation(
                reviewed, "qa3", "second review", SIGNING_KEY)
        with self.assertRaises(ConflictError):
            validation.review_validation(
                report, "qa1", "self review", SIGNING_KEY)

        tampered = json.loads(json.dumps(reviewed))
        tampered["summary"]["status"] = "FAIL"
        self.assertFalse(verification.verify_report(tampered, SIGNING_KEY)["valid"])
        tampered = json.loads(json.dumps(reviewed))
        tampered["checks"][0]["detail"] = "altered"
        self.assertFalse(verification.verify_report(tampered, SIGNING_KEY)["valid"])

        placeholder = validation.run_validation("IQ", "central-dev-key", "qa1")
        self.assertEqual(placeholder["summary"]["status"], "FAIL")
        self.assertEqual(placeholder["summary"]["failed"], 1)
        failed_ids = [item["id"] for item in placeholder["checks"]
                      if item["status"] == "FAIL"]
        self.assertEqual(failed_ids, ["iq.signing_key"])

    def test_validation_report_storage_and_esignature_scan(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            service = CentralService(
                Path(tmp) / "central.db", Path(tmp) / "archive", SIGNING_KEY)
            try:
                service.registry.register(
                    1, hashlib.sha256(b"v1").hexdigest(), "admin1", "administrator")
                service.registry.transition(1, "VALIDATED", "qa1", "validated", "qa1", "qa")
                service.config.set_bounds("LINE-01", validation._oq_bounds(),
                                          "qa1", "bounds", "qa1", "qa")
                service.config.update_config("LINE-01", {
                    "thresholds": {"contamination": 0.6, "flaw": 0.65, "anomaly": 0.55},
                    "roi": {"x": 0, "y": 0, "w": 640, "h": 480},
                }, "qa1", "config", "qa1", "qa")
                report = validation.run_validation("IQ", SIGNING_KEY, "qa1")
                stored = validation.save_report(service, report, "qa1", "qa")
                self.assertTrue(stored["valid"])
                self.assertEqual(len(validation.list_reports(service, "IQ")), 1)

                reviewed = validation.apply_review(
                    service, report["report_id"], "qa2", "QA approval", "qa")
                self.assertEqual(reviewed["reviewer"], "qa2")
                self.assertTrue(reviewed["review_signature_valid"])

                scan = verification.verify_esignatures(service)
                self.assertTrue(scan["valid"], scan["failures"])
                self.assertEqual(scan["checked"], 5)
                self.assertEqual(scan["by_kind"]["model_transition"]["checked"], 1)
                self.assertEqual(scan["by_kind"]["line_config"]["checked"], 1)
                self.assertEqual(scan["by_kind"]["config_bounds"]["checked"], 1)
                self.assertEqual(scan["by_kind"]["validation_report"]["checked"], 1)
                self.assertEqual(scan["by_kind"]["validation_review"]["checked"], 1)

                # Tamper a stored model transition record and confirm detection.
                row = service.db.execute(
                    "SELECT id, record_json FROM model_transitions").fetchone()
                record = json.loads(row["record_json"])
                record["to_state"] = "ACTIVE"
                service.db.execute(
                    "UPDATE model_transitions SET record_json = ? WHERE id = ?",
                    (json.dumps(record, sort_keys=True), row["id"]))
                service.db.commit()
                tampered = verification.verify_esignatures(service)
                self.assertFalse(tampered["valid"])
                self.assertIn("model_transition",
                              {item["kind"] for item in tampered["failures"]})

                service.db.execute(
                    "UPDATE model_transitions SET record_json = ? WHERE id = ?",
                    (row["record_json"], row["id"]))
                report_row = service.db.execute(
                    "SELECT report_json FROM validation_reports").fetchone()
                stored_report = json.loads(report_row["report_json"])
                stored_report["summary"]["status"] = "FAIL"
                service.db.execute(
                    "UPDATE validation_reports SET report_json = ?",
                    (json.dumps(stored_report, sort_keys=True),))
                service.db.commit()
                tampered = verification.verify_esignatures(service)
                self.assertFalse(tampered["valid"])
                kinds = {item["kind"] for item in tampered["failures"]}
                self.assertIn("validation_report", kinds)
                self.assertIn("validation_review", kinds)
            finally:
                service.close()

    def test_validation_cli_run_verify_and_persistence(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "report.json"
            db_path = root / "central.db"
            code = validation.main([
                "run", "--protocol", "IQ", "--operator", "qa1",
                "--key", SIGNING_KEY, "--reviewer", "qa2",
                "--output", str(output), "--db", str(db_path),
                "--archive-dir", str(root / "archive"),
            ])
            self.assertEqual(code, 0)
            report = json.loads(output.read_text(encoding="utf-8"))
            self.assertEqual(report["summary"]["status"], "PASS")
            self.assertIn("review_signature", report)

            service = CentralService(db_path, root / "archive", SIGNING_KEY)
            try:
                stored = validation.get_report(service, report["report_id"])
                self.assertTrue(stored["valid"])
                self.assertEqual(stored["reviewer"], "qa2")
            finally:
                service.close()

            self.assertEqual(
                validation.main(["verify", str(output), "--key", SIGNING_KEY]), 0)
            self.assertEqual(
                validation.main(["verify", str(output), "--key", "wrong-key-000000"]), 2)

            tampered = json.loads(json.dumps(report))
            tampered["checks"][0]["status"] = "FAIL"
            output.write_text(json.dumps(tampered), encoding="utf-8")
            self.assertEqual(
                validation.main(["verify", str(output), "--key", SIGNING_KEY]), 2)


class ValidationApiTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.service = CentralService(root / "central.db", root / "archive",
                                      signing_key=SIGNING_KEY)
        self.server = make_server(self.service, "127.0.0.1", 0)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self.service.close()
        self.tmp.cleanup()

    def call(self, method: str, path: str, body=None, user: str | None = None,
             role: str | None = None):
        headers = {}
        if user:
            headers["X-User"] = user
        if role:
            headers["X-Role"] = role
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                status = response.status
                text = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            status = exc.code
            text = exc.read().decode("utf-8")
        if text.startswith(("{", "[")):
            return status, json.loads(text)
        return status, text

    def test_validation_run_review_and_verification_endpoints(self) -> None:
        status, _ = self.call("POST", "/api/v1/validation/runs",
                              {"protocol": "IQ", "meaning": "IQ execution"},
                              user="qa1", role="operator")
        self.assertEqual(status, 403)

        status, payload = self.call("POST", "/api/v1/validation/runs",
                                    {"protocol": "IQ"},
                                    user="qa1", role="qa")
        self.assertEqual(status, 400)
        self.assertIn("meaning", payload["error"])

        status, payload = self.call("POST", "/api/v1/validation/runs",
                                    {"protocol": "IQ", "signer": "someone-else",
                                     "meaning": "IQ execution"},
                                    user="qa1", role="qa")
        self.assertEqual(status, 403)

        status, payload = self.call("POST", "/api/v1/validation/runs",
                                    {"protocol": "IQ", "meaning": "IQ execution"},
                                    user="qa1", role="qa")
        self.assertEqual(status, 201)
        self.assertEqual(payload["status"], "PASS")
        self.assertTrue(payload["signature_valid"])
        report_id = payload["report_id"]

        status, payload = self.call(
            "POST", f"/api/v1/validation/reports/{report_id}/review",
            {"signer": "qa2", "meaning": "QA review and approval"},
            user="qa2", role="qa")
        self.assertEqual(status, 200)
        self.assertEqual(payload["reviewer"], "qa2")
        self.assertTrue(payload["review_signature_valid"])

        status, _ = self.call(
            "POST", f"/api/v1/validation/reports/{report_id}/review",
            {"signer": "qa3", "meaning": "second review"}, user="qa3", role="qa")
        self.assertEqual(status, 409)

        status, payload = self.call(
            "GET", "/api/v1/validation/reports?protocol=IQ", user="op1", role="operator")
        self.assertEqual(status, 200)
        self.assertEqual(payload["count"], 1)
        self.assertTrue(payload["reports"][0]["valid"])

        status, payload = self.call("GET", "/api/v1/validation/reports/missing",
                                    user="op1", role="operator")
        self.assertEqual(status, 404)

        status, payload = self.call(
            "GET", "/api/v1/verification/esignatures", user="rev1", role="reviewer")
        self.assertEqual(status, 200)
        self.assertTrue(payload["valid"])
        self.assertEqual(payload["by_kind"]["validation_report"]["checked"], 1)
        self.assertEqual(payload["by_kind"]["validation_review"]["checked"], 1)

        status, _ = self.call(
            "GET", "/api/v1/verification/esignatures", user="op1", role="operator")
        self.assertEqual(status, 403)

        status, payload = self.call("GET", "/api/v1/audit/verify", user="rev1", role="reviewer")
        self.assertEqual(status, 200)
        self.assertTrue(payload["valid"])

        status, payload = self.call("POST", "/api/v1/validation/runs",
                                    {"protocol": "XX", "meaning": "invalid protocol"},
                                    user="qa1", role="qa")
        self.assertEqual(status, 400)

    def test_archive_purge_dry_run_preview(self) -> None:
        status, record = self.call("POST", "/api/v1/archive/records", {
            "line_id": "LINE-01", "kind": "inspection", "metadata": {"seq": 1},
            "content_base64": "aGVsbG8=", "retention_days": 1,
        }, user="op1", role="operator")
        self.assertEqual(status, 201)
        future = (datetime.now(timezone.utc) + timedelta(days=2)).isoformat()

        status, preview = self.call("POST", "/api/v1/archive/purge",
                                    {"now": future, "dry_run": True},
                                    user="admin1", role="administrator")
        self.assertEqual(status, 200)
        self.assertTrue(preview["dry_run"])
        self.assertEqual(preview["would_purge"], 1)
        self.assertEqual(preview["purged"], 0)
        self.assertEqual(preview["shas"], [record["sha256"]])

        status, blob = self.call("GET", f"/api/v1/archive/blobs/{record['sha256']}",
                                 user="op1", role="operator")
        self.assertEqual(status, 200)
        self.assertIsNone(blob["purged_at"])
        self.assertTrue(blob["verified"])

        status, result = self.call("POST", "/api/v1/archive/purge", {"now": future},
                                   user="admin1", role="administrator")
        self.assertEqual(status, 200)
        self.assertFalse(result["dry_run"])
        self.assertEqual(result["purged"], 1)


if __name__ == "__main__":
    unittest.main()
