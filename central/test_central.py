"""HTTP and service tests for the central control plane."""

from __future__ import annotations

import json
import sqlite3
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

from central import esign
from central.monitoring import derive_metrics
from central.server import make_server
from central.service import CentralService

SIGNING_KEY = "central-test-key"


class CentralApiTests(unittest.TestCase):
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
            with urllib.request.urlopen(request, timeout=5) as response:
                status = response.status
                text = response.read().decode("utf-8")
        except urllib.error.HTTPError as exc:
            status = exc.code
            text = exc.read().decode("utf-8")
        if text.startswith(("{", "[")):
            return status, json.loads(text)
        return status, text

    # -- auth -----------------------------------------------------------
    def test_health_and_auth_contract(self) -> None:
        status, payload = self.call("GET", "/health")
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])

        status, payload = self.call("GET", "/api/v1/models")
        self.assertEqual(status, 401)
        self.assertIn("unauthorized", payload["error"])

        status, payload = self.call("GET", "/api/v1/models", user="op1", role="wizard")
        self.assertEqual(status, 401)

        status, payload = self.call("GET", "/api/v1/models", user="op1", role="operator")
        self.assertEqual(status, 200)
        self.assertEqual(payload["models"], [])
        self.assertIsNone(payload["active_version"])

    # -- registry -------------------------------------------------------
    def test_model_lifecycle_rollback_and_esign(self) -> None:
        status, payload = self.call("POST", "/api/v1/models", {
            "version": 1, "artifact_sha256": "a" * 64, "artifact_size": 1024,
            "training_data_sha256": "b" * 64, "metrics": {"escape_upper_95": 0.001},
        }, user="op1", role="operator")
        self.assertEqual(status, 403)

        status, payload = self.call("POST", "/api/v1/models", {
            "version": 1, "artifact_sha256": "a" * 64, "artifact_size": 1024,
            "training_data_sha256": "b" * 64, "metrics": {"escape_upper_95": 0.001},
        }, user="admin1", role="administrator")
        self.assertEqual(status, 201)
        self.assertEqual(payload["state"], "DEVELOPED")

        status, _ = self.call("POST", "/api/v1/models", {
            "version": 1, "artifact_sha256": "c" * 64,
        }, user="admin1", role="administrator")
        self.assertEqual(status, 409)
        status, _ = self.call("POST", "/api/v1/models", {
            "version": 2, "artifact_sha256": "a" * 64,
        }, user="admin1", role="administrator")
        self.assertEqual(status, 409)

        # Operator cannot promote; signer must match X-User; meaning required.
        status, _ = self.call("POST", "/api/v1/models/1/transition",
                              {"state": "VALIDATED", "signer": "qa1", "meaning": "validated"},
                              user="op1", role="operator")
        self.assertEqual(status, 403)
        status, _ = self.call("POST", "/api/v1/models/1/transition",
                              {"state": "VALIDATED", "signer": "other", "meaning": "validated"},
                              user="qa1", role="qa")
        self.assertEqual(status, 403)
        status, _ = self.call("POST", "/api/v1/models/1/transition",
                              {"state": "VALIDATED", "signer": "qa1", "meaning": ""},
                              user="qa1", role="qa")
        self.assertEqual(status, 400)

        status, payload = self.call("POST", "/api/v1/models/1/transition",
                                    {"state": "VALIDATED", "signer": "qa1",
                                     "meaning": "IQ/OQ executed, promotion approved"},
                                    user="qa1", role="qa")
        self.assertEqual(status, 200)
        self.assertEqual(payload["model"]["state"], "VALIDATED")
        self.assertEqual(payload["transition"]["esign"]["signer"], "qa1")
        self.assertEqual(payload["transition"]["esign"]["meaning"],
                         "IQ/OQ executed, promotion approved")

        # Signature verification and tamper detection.
        model = self.service.registry.get(1)
        transition = model["transitions"][-1]
        self.assertTrue(self.service.registry.verify_transition(transition))
        tampered = json.loads(json.dumps(transition))
        tampered["record"]["to_state"] = "ACTIVE"
        self.assertFalse(self.service.registry.verify_transition(tampered))

        # Skipping a stage is rejected.
        status, payload = self.call("POST", "/api/v1/models/1/transition",
                                    {"state": "ACTIVE", "signer": "qa1", "meaning": "skip"},
                                    user="qa1", role="qa")
        self.assertEqual(status, 409)

        for state in ("SHADOW", "CANARY", "ACTIVE"):
            status, payload = self.call("POST", "/api/v1/models/1/transition",
                                        {"state": state, "signer": "qa1",
                                         "meaning": f"promote to {state}"},
                                        user="qa1", role="qa")
            self.assertEqual(status, 200, payload)
        status, listing = self.call("GET", "/api/v1/models", user="op1", role="operator")
        self.assertEqual(listing["active_version"], 1)

        # Register and promote v2; v1 is auto-deprecated; rollback restores v1.
        self.call("POST", "/api/v1/models", {
            "version": 2, "artifact_sha256": "d" * 64,
        }, user="admin1", role="administrator")
        for state in ("VALIDATED", "SHADOW", "CANARY", "ACTIVE"):
            status, payload = self.call("POST", "/api/v1/models/2/transition",
                                        {"state": state, "signer": "qa1",
                                         "meaning": f"promote v2 to {state}"},
                                        user="qa1", role="qa")
            self.assertEqual(status, 200, payload)
        v1 = self.service.registry.get(1)
        self.assertEqual(v1["state"], "DEPRECATED")
        status, listing = self.call("GET", "/api/v1/models", user="op1", role="operator")
        self.assertEqual(listing["active_version"], 2)
        self.assertEqual(listing["rollback_candidates"], [1])

        status, payload = self.call("POST", "/api/v1/models/1/rollback",
                                    {"signer": "qa1", "meaning": "drift on line 1"},
                                    user="qa1", role="qa")
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["model"]["state"], "ACTIVE")
        self.assertEqual(payload["rolled_back_from"], 2)
        self.assertEqual(self.service.registry.get(2)["state"], "DEPRECATED")
        status, listing = self.call("GET", "/api/v1/models", user="op1", role="operator")
        self.assertEqual(listing["active_version"], 1)
        self.assertIn(2, listing["rollback_candidates"])

    # -- config ---------------------------------------------------------
    def test_bounded_line_configuration(self) -> None:
        bounds = {
            "thresholds": {
                "contamination": {"min": 0.4, "max": 0.8},
                "flaw": {"min": 0.4, "max": 0.8},
                "anomaly": {"min": 0.4, "max": 0.9},
            },
            "roi": {"x": {"min": 0, "max": 200}, "y": {"min": 0, "max": 200},
                    "w": {"min": 200, "max": 640}, "h": {"min": 200, "max": 480}},
        }
        status, payload = self.call("PUT", "/api/v1/lines/LINE-01/bounds", {
            "bounds": bounds, "signer": "qa1", "meaning": "approved range for LINE-01",
        }, user="qa1", role="qa")
        self.assertEqual(status, 200, payload)
        self.assertTrue(self.service.config.verify_bounds(payload))

        config = {
            "thresholds": {"contamination": 0.55, "flaw": 0.55, "anomaly": 0.65},
            "roi": {"x": 0, "y": 0, "w": 640, "h": 480},
            "preprocess": {"tile_size": 224, "stride": 112},
        }
        status, payload = self.call("PUT", "/api/v1/lines/LINE-01/config", {
            "config": config, "signer": "qa1", "meaning": "initial config",
        }, user="qa1", role="qa")
        self.assertEqual(status, 200, payload)
        self.assertEqual(payload["config_version"], 1)
        self.assertEqual(payload["status"], "ACTIVE")
        self.assertTrue(self.service.config.verify_active(payload))

        # Out of approved range -> 400; operator cannot change config.
        bad = json.loads(json.dumps(config))
        bad["thresholds"]["contamination"] = 0.95
        status, payload = self.call("PUT", "/api/v1/lines/LINE-01/config", {
            "config": bad, "signer": "qa1", "meaning": "too high",
        }, user="qa1", role="qa")
        self.assertEqual(status, 400)
        self.assertIn("outside approved range", payload["error"])
        status, _ = self.call("PUT", "/api/v1/lines/LINE-01/config", {
            "config": config, "signer": "op1", "meaning": "operator edit",
        }, user="op1", role="operator")
        self.assertEqual(status, 403)

        config2 = json.loads(json.dumps(config))
        config2["thresholds"]["contamination"] = 0.6
        status, payload = self.call("PUT", "/api/v1/lines/LINE-01/config", {
            "config": config2, "signer": "qa1", "meaning": "tightened contamination",
        }, user="qa1", role="qa")
        self.assertEqual(status, 200)
        self.assertEqual(payload["config_version"], 2)
        status, active = self.call("GET", "/api/v1/lines/LINE-01/config",
                                   user="op1", role="operator")
        self.assertEqual(status, 200)
        self.assertEqual(active["config"]["config_version"], 2)
        self.assertTrue(active["config_signature_valid"])
        self.assertTrue(active["bounds_signature_valid"])
        status, history = self.call("GET", "/api/v1/lines/LINE-01/config/history",
                                    user="op1", role="operator")
        self.assertEqual(len(history["history"]), 2)
        self.assertEqual(history["history"][1]["status"], "SUPERSEDED")

        # Line without approved bounds cannot receive a config.
        status, payload = self.call("PUT", "/api/v1/lines/LINE-02/config", {
            "config": config, "signer": "qa1", "meaning": "no bounds",
        }, user="qa1", role="qa")
        self.assertEqual(status, 409)

    # -- archive --------------------------------------------------------
    def test_archive_retention_and_legal_hold(self) -> None:
        status, record = self.call("POST", "/api/v1/archive/records", {
            "line_id": "LINE-01", "kind": "decision", "sequence": 5,
            "metadata": {"decision": "FAIL", "defects": [{"type": "flaw"}]},
            "retention_days": 30,
        }, user="op1", role="operator")
        self.assertEqual(status, 201, record)
        sha = record["sha256"]
        self.assertEqual(len(sha), 64)

        status, blob = self.call("GET", f"/api/v1/archive/blobs/{sha}",
                                 user="op1", role="operator")
        self.assertEqual(status, 200)
        self.assertTrue(blob["verified"])
        self.assertFalse(blob["legal_hold"])

        status, listing = self.call("GET", "/api/v1/archive/records?line_id=LINE-01",
                                    user="op1", role="operator")
        self.assertEqual(status, 200)
        self.assertEqual(len(listing["records"]), 1)
        self.assertEqual(listing["stats"]["blobs_active"], 1)

        # Operator cannot purge. Admin purge now does nothing: retention active.
        status, _ = self.call("POST", "/api/v1/archive/purge", {}, user="op1", role="operator")
        self.assertEqual(status, 403)
        status, result = self.call("POST", "/api/v1/archive/purge", {},
                                   user="admin1", role="administrator")
        self.assertEqual(status, 200)
        self.assertEqual(result["purged"], 0)
        status, payload = self.call("POST", f"/api/v1/archive/blobs/{sha}/purge", {
            "now": datetime.now(timezone.utc).isoformat()}, user="admin1",
            role="administrator")
        self.assertEqual(status, 409)
        self.assertIn("retention period active", payload["error"])

        # Legal hold blocks expiry purge.
        status, _ = self.call("POST", f"/api/v1/archive/blobs/{sha}/legal-hold",
                              {"hold": True}, user="admin1", role="administrator")
        self.assertEqual(status, 200)
        future = (datetime.now(timezone.utc) + timedelta(days=31)).isoformat()
        status, result = self.call("POST", "/api/v1/archive/purge", {"now": future},
                                   user="admin1", role="administrator")
        self.assertEqual(status, 200)
        self.assertEqual(result["purged"], 0)

        # Release hold -> expiry purge removes the blob file.
        self.call("POST", f"/api/v1/archive/blobs/{sha}/legal-hold",
                  {"hold": False}, user="admin1", role="administrator")
        status, result = self.call("POST", "/api/v1/archive/purge", {"now": future},
                                   user="admin1", role="administrator")
        self.assertEqual(status, 200)
        self.assertEqual(result["purged"], 1)
        self.assertEqual(result["shas"], [sha])
        status, blob = self.call("GET", f"/api/v1/archive/blobs/{sha}",
                                 user="op1", role="operator")
        self.assertEqual(status, 200)
        self.assertFalse(blob["exists"])
        self.assertFalse(blob["verified"])
        self.assertIsNotNone(blob["purged_at"])

    # -- monitoring -----------------------------------------------------
    def test_monitoring_ingest_summary_alerts_and_metrics(self) -> None:
        prometheus = "\n".join([
            "# HELP edge_units_total Units",
            'edge_units_total{decision="PASS"} 90',
            'edge_units_total{decision="FAIL"} 8',
            'edge_units_total{decision="UNKNOWN"} 2',
            "edge_units_per_minute 60",
            "edge_shadow_mode 1",
            "edge_plc_healthy 0",
            'edge_model_version_info{version="3"} 1',
            "edge_plc_errors_total 4",
            "edge_camera_qc_failures_total 1",
            'edge_decision_latency_seconds_bucket{le="0.05"} 0',
            'edge_decision_latency_seconds_bucket{le="0.1"} 10',
            'edge_decision_latency_seconds_bucket{le="0.2"} 60',
            'edge_decision_latency_seconds_bucket{le="0.3"} 80',
            'edge_decision_latency_seconds_bucket{le="0.5"} 90',
            'edge_decision_latency_seconds_bucket{le="0.75"} 100',
            'edge_decision_latency_seconds_bucket{le="+Inf"} 100',
            "edge_decision_latency_seconds_sum 18.5",
            "edge_decision_latency_seconds_count 100",
        ])
        metrics = derive_metrics(prometheus)
        self.assertEqual(metrics["units"], {"PASS": 90, "FAIL": 8, "UNKNOWN": 2})
        self.assertAlmostEqual(metrics["latency_p50_seconds"], 0.18, places=3)
        self.assertAlmostEqual(metrics["latency_p99_seconds"], 0.725, places=3)
        self.assertEqual(metrics["model_version"], 3)
        self.assertTrue(metrics["shadow_mode"])
        self.assertFalse(metrics["plc_healthy"])

        status, payload = self.call("POST", "/api/v1/monitoring/ingest", {
            "line_id": "LINE-01", "prometheus": prometheus,
        }, user="op1", role="operator")
        self.assertEqual(status, 200, payload)
        status, payload = self.call("POST", "/api/v1/monitoring/ingest", {
            "line_id": "LINE-01", "prometheus": "",
        }, user="op1", role="operator")
        self.assertEqual(status, 400)

        status, summary = self.call("GET", "/api/v1/monitoring/summary?line_id=LINE-01",
                                    user="op1", role="operator")
        self.assertEqual(status, 200)
        self.assertTrue(summary["found"])
        self.assertEqual(summary["lines"][0]["metrics"]["units_total"], 100)
        alert_names = {alert["alert"] for alert in summary["alerts"]}
        self.assertIn("plc_unhealthy", alert_names)
        self.assertIn("latency_p99_high", alert_names)
        self.assertIn("shadow_mode_active", alert_names)

        status, text = self.call("GET", "/metrics")
        self.assertEqual(status, 200)
        self.assertIn('central_units_total{line_id="LINE-01",decision="PASS"} 90', text)
        self.assertIn("central_latency_p99_seconds{line_id=\"LINE-01\"} 0.725", text)
        self.assertIn('central_model_version_info{line_id="LINE-01",version="3"} 1', text)

    # -- audit ----------------------------------------------------------
    def test_audit_chain_verify_and_tamper_detection(self) -> None:
        self.call("POST", "/api/v1/models", {
            "version": 1, "artifact_sha256": "e" * 64,
        }, user="admin1", role="administrator")
        status, _ = self.call("GET", "/api/v1/audit", user="op1", role="operator")
        self.assertEqual(status, 403)
        status, audit = self.call("GET", "/api/v1/audit?limit=10", user="rev1", role="reviewer")
        self.assertEqual(status, 200)
        self.assertGreaterEqual(audit["count"], 1)
        self.assertEqual(audit["events"][0]["action"], "model.register")

        status, verify = self.call("GET", "/api/v1/audit/verify", user="qa1", role="qa")
        self.assertEqual(status, 200)
        self.assertTrue(verify["valid"])
        self.assertEqual(verify["count"], audit["count"])

        # Direct tampering with the append-only store is detected.
        self.service.db.execute(
            "UPDATE audit_events SET action = 'tampered' WHERE id = 1")
        self.service.db.commit()
        status, verify = self.call("GET", "/api/v1/audit/verify", user="qa1", role="qa")
        self.assertEqual(status, 200)
        self.assertFalse(verify["valid"])
        self.assertEqual(verify["first_bad_id"], 1)

    def test_esign_primitive_binds_signature_fields(self) -> None:
        record = {"version": 1, "to_state": "ACTIVE"}
        signature = esign.sign(record, "qa1", "approved", SIGNING_KEY)
        self.assertTrue(esign.verify(record, signature, SIGNING_KEY))
        self.assertFalse(esign.verify(record, signature, "other-key"))
        changed_meaning = dict(signature, meaning="rejected")
        self.assertFalse(esign.verify(record, changed_meaning, SIGNING_KEY))
        self.assertFalse(esign.verify({"version": 2}, signature, SIGNING_KEY))


if __name__ == "__main__":
    unittest.main(verbosity=2)
