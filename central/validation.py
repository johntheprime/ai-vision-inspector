"""GxP validation lifecycle: IQ/OQ/PQ protocol runner and signed reports.

Each check runs against an isolated temporary workspace (fresh SQLite database
and archive directory) so qualification never mutates the production database.
Reports are HMAC-SHA256 e-signed by the operator who executed the protocol and
may be counter-signed by a QA reviewer; both signatures are verified before a
report is accepted.

CLI:
    python3 -m central.validation run --protocol ALL --operator qa1 \
        --key "$CENTRAL_SIGNING_KEY" --reviewer qa2 --output validation.json \
        --db central/central.db
    python3 -m central.validation verify validation.json --key "$CENTRAL_SIGNING_KEY"
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import secrets
import sys
import tempfile
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import esign
from .archive import Archive  # noqa: F401  (re-exported context for readers)
from .errors import ConflictError, NotFoundError
from .esign import utc_now
from .service import CentralService
from .verification import strip_report_signatures, verify_report, verify_esignatures

REQUIRED_TABLES = (
    "audit_events", "models", "model_transitions", "config_bounds", "line_configs",
    "archive_blobs", "archive_records", "metric_samples", "validation_reports",
)
PLACEHOLDER_KEYS = {
    "central-dev-key", "CHANGE_ME", "CHANGE_ME_CENTRAL_KEY", "edge-review-local-key",
}
PROTOCOLS = ("IQ", "OQ", "PQ")


class ValidationWorkspace:
    """Isolated temporary central control plane used for one protocol check."""

    def __init__(self, signing_key: str, retention_days: int = 365) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="central-validation-")
        root = Path(self._tmp.name)
        self.db_path = root / "validation.db"
        self.archive_dir = root / "archive"
        self.service = CentralService(
            self.db_path, self.archive_dir, signing_key, retention_days)

    def __enter__(self) -> "ValidationWorkspace":
        return self

    def __exit__(self, *_exc) -> None:
        self.close()

    def close(self) -> None:
        self.service.close()
        self._tmp.cleanup()


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _oq_bounds() -> dict:
    return {
        "thresholds": {
            "contamination": {"min": 0.3, "max": 0.9},
            "flaw": {"min": 0.4, "max": 0.95},
            "anomaly": {"min": 0.35, "max": 0.9},
        },
        "roi": {
            "x": {"min": 0, "max": 1000},
            "y": {"min": 0, "max": 1000},
            "w": {"min": 32, "max": 1024},
            "h": {"min": 32, "max": 1024},
        },
    }


def prometheus_sample(
    version: int = 1,
    pass_count: int = 10,
    fail_count: int = 1,
    unknown_count: int = 0,
    units_per_minute: float = 55.0,
    plc_healthy: bool = True,
    shadow: bool = False,
    plc_errors: int = 0,
    camera_qc_failures: int = 0,
    latency_buckets: tuple[tuple[str, float], ...] = (
        ("0.05", 2), ("0.1", 5), ("0.2", 9), ("+Inf", 11)),
    latency_count: int = 11,
    latency_sum: float = 0.9,
) -> str:
    lines = [
        f'edge_units_total{{decision="PASS"}} {pass_count}',
        f'edge_units_total{{decision="FAIL"}} {fail_count}',
        f'edge_units_total{{decision="UNKNOWN"}} {unknown_count}',
        f"edge_units_per_minute {units_per_minute}",
        f"edge_shadow_mode {1 if shadow else 0}",
        f"edge_plc_healthy {1 if plc_healthy else 0}",
        f'edge_model_version_info{{version="{version}"}} 1',
        f"edge_plc_errors_total {plc_errors}",
        f"edge_camera_qc_failures_total {camera_qc_failures}",
    ]
    for bound, count in latency_buckets:
        lines.append(f'edge_decision_latency_seconds_bucket{{le="{bound}"}} {count}')
    lines.append(f"edge_decision_latency_seconds_count {latency_count}")
    lines.append(f"edge_decision_latency_seconds_sum {latency_sum}")
    return "\n".join(lines) + "\n"


def _promote(reg, version: int, actor: str = "qa1", role: str = "qa") -> None:
    for state in ("VALIDATED", "SHADOW", "CANARY", "ACTIVE"):
        result = reg.transition(version, state, actor, f"promote model v{version} to {state}",
                                actor, role)
        _require(result["model"]["state"] == state,
                 f"model v{version} did not reach {state}")
        _require(reg.verify_transition(result["transition"]),
                 f"model v{version} transition to {state} has invalid signature")


# -- IQ: installation qualification ------------------------------------------

def _check_iq_runtime(key: str) -> str:
    _require(sys.version_info >= (3, 10),
             f"Python 3.10+ required, found {platform.python_version()}")
    return f"Python {platform.python_version()} on {platform.system()} {platform.machine()}"


def _check_iq_signing_key(key: str) -> str:
    normalized = (key or "").strip()
    _require(bool(normalized), "signing key is empty")
    _require(len(normalized) >= 16,
             f"signing key must be at least 16 characters (got {len(normalized)})")
    _require(normalized not in PLACEHOLDER_KEYS
             and not normalized.upper().startswith("CHANGE_ME"),
             "signing key is a placeholder; configure a site-specific key")
    probe = {"probe": "IQ signing key"}
    signature = esign.sign(probe, "iq-runner", "IQ signing key probe", normalized)
    _require(esign.verify(probe, signature, normalized), "sign/verify round trip failed")
    _require(not esign.verify({"probe": "tampered"}, signature, normalized),
             "tampered record verified")
    fingerprint = hashlib.sha256(normalized.encode("utf-8")).hexdigest()[:12]
    return f"key fingerprint sha256:{fingerprint}, sign/verify round trip ok"


def _check_iq_schema(key: str) -> str:
    with ValidationWorkspace(key) as ws:
        rows = ws.service.db.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'").fetchall()
        tables = {row["name"] for row in rows}
        missing = [name for name in REQUIRED_TABLES if name not in tables]
        _require(not missing, f"missing schema tables: {missing}")
        audit = ws.service.audit.verify()
        _require(audit["valid"], "audit chain invalid on fresh schema")
        return f"{len(REQUIRED_TABLES)} required tables present in fresh database"


def _check_iq_archive(key: str) -> str:
    with ValidationWorkspace(key) as ws:
        content = b"iq archive probe\n"
        expected = _sha(content)
        record = ws.service.archive.store(
            "LINE-IQ", "probe", {"purpose": "IQ"}, "iq-runner", "qa", content=content)
        _require(record["sha256"] == expected, "content hash mismatch")
        blob = ws.service.archive.get_blob(expected)
        _require(blob["verified"] and blob["exists"], "stored blob failed content verification")
        _require(blob["size"] == len(content), "stored blob size mismatch")
        stats = ws.service.archive.stats()
        _require(stats["blobs_active"] == 1, "archive stats active blob count mismatch")
        return f"content-addressed store verified sha256:{expected[:12]} size={len(content)}"


def _check_iq_utc_clock(key: str) -> str:
    stamp = utc_now()
    parsed = datetime.fromisoformat(stamp)
    _require(parsed.tzinfo is not None and parsed.utcoffset() == timedelta(0),
             "timestamp is not timezone-aware UTC")
    drift = abs((datetime.now(timezone.utc) - parsed).total_seconds())
    _require(drift < 5.0, f"system clock drift {drift:.2f}s exceeds 5s")
    return f"UTC clock ok ({stamp})"


# -- OQ: operational qualification -------------------------------------------

def _check_oq_model_registry(key: str) -> str:
    with ValidationWorkspace(key) as ws:
        reg = ws.service.registry
        sha = _sha(b"oq-model-v1")
        model = reg.register(
            1, sha, "qa1", "qa", artifact_size=1024,
            training_data_sha256=_sha(b"oq-training-data"),
            metrics={"escape_upper_95": 0.001})
        _require(model["state"] == "DEVELOPED", "new model must start in DEVELOPED")

        try:
            reg.transition(1, "ACTIVE", "qa1", "skip gates", "qa1", "qa")
            raise AssertionError("DEVELOPED -> ACTIVE should be rejected")
        except ConflictError:
            pass
        try:
            reg.register(2, sha, "qa1", "qa")
            raise AssertionError("duplicate artifact hash should be rejected")
        except ConflictError:
            pass

        for state in ("VALIDATED", "SHADOW", "CANARY", "ACTIVE"):
            result = reg.transition(1, state, "qa1", f"approve {state}", "qa1", "qa")
            _require(result["model"]["state"] == state, f"failed to reach {state}")
            _require(reg.verify_transition(result["transition"]),
                     f"signature invalid for transition to {state}")
            tampered = dict(result["transition"]["record"],
                            to_state="SHADOW" if state != "SHADOW" else "ACTIVE")
            _require(not esign.verify(tampered, result["transition"]["esign"], key),
                     "tampered transition record verified")
        detail = reg.get(1)
        _require(len(detail["transitions"]) == 4, "expected four staged transitions")
        _require(detail["times_active"] == 1, "ACTIVE count not incremented")
        return "staged promotion DEVELOPED->VALIDATED->SHADOW->CANARY->ACTIVE verified (4 signatures)"


def _check_oq_model_rollback(key: str) -> str:
    with ValidationWorkspace(key) as ws:
        reg = ws.service.registry
        reg.register(1, _sha(b"oq-rb-1"), "qa1", "qa")
        _promote(reg, 1)
        reg.register(2, _sha(b"oq-rb-2"), "qa1", "qa")
        _promote(reg, 2)
        _require(reg.get(1)["state"] == "DEPRECATED", "prior ACTIVE must auto-deprecate")
        result = reg.rollback(1, "qa1", "rollback to validated v1", "qa1", "qa")
        _require(result["model"]["state"] == "ACTIVE", "rollback target not ACTIVE")
        _require(result["rolled_back_from"] == 2, "rollback reported wrong prior version")
        _require(reg.get(2)["state"] == "DEPRECATED", "rolled-back version not deprecated")
        for transition in result["transitions"]:
            _require(reg.verify_transition(transition), "rollback signature invalid")
        for version in (1, 2):
            for transition in reg.get(version)["transitions"]:
                _require(reg.verify_transition(transition),
                         f"transition #{transition['id']} signature invalid")
        return "v2 superseded v1; e-signed rollback restored v1 ACTIVE and deprecated v2"


def _check_oq_bounded_config(key: str) -> str:
    with ValidationWorkspace(key) as ws:
        config_service = ws.service.config
        bounds = _oq_bounds()
        stored = config_service.set_bounds(
            "LINE-01", bounds, "qa1", "approve threshold bounds", "qa1", "qa")
        _require(config_service.verify_bounds(stored), "bounds signature invalid")

        out_of_bounds = {"thresholds": {"contamination": 0.95, "flaw": 0.5, "anomaly": 0.5}}
        try:
            config_service.update_config(
                "LINE-01", out_of_bounds, "qa1", "bad config", "qa1", "qa")
            raise AssertionError("out-of-bounds config accepted")
        except ValueError:
            pass

        config = {
            "thresholds": {"contamination": 0.6, "flaw": 0.65, "anomaly": 0.55},
            "roi": {"x": 10, "y": 20, "w": 640, "h": 480},
            "preprocess": {"tile_size": 224, "stride": 112},
        }
        v1 = config_service.update_config(
            "LINE-01", config, "qa1", "approve config v1", "qa1", "qa")
        _require(v1["config_version"] == 1, "first config version must be 1")
        _require(config_service.verify_active(v1), "config v1 signature invalid")

        tightened = {**config, "thresholds": {
            "contamination": 0.62, "flaw": 0.65, "anomaly": 0.55}}
        v2 = config_service.update_config(
            "LINE-01", tightened, "qa1", "tighten contamination threshold", "qa1", "qa")
        _require(v2["config_version"] == 2, "second config version must be 2")
        history = config_service.history("LINE-01")
        _require(len(history) == 2, "expected two config versions in history")
        _require(all(config_service.verify_active(row) for row in history),
                 "config signature invalid")
        _require(history[1]["status"] == "SUPERSEDED", "previous config not superseded")
        tampered = dict(history[0], config={**config, "thresholds": {
            "contamination": 0.9, "flaw": 0.65, "anomaly": 0.55}})
        _require(not config_service.verify_active(tampered), "tampered config verified")
        return "bounded config: out-of-range rejected, v2 supersedes v1, signatures verified"


def _check_oq_audit_chain(key: str) -> str:
    with ValidationWorkspace(key) as ws:
        service = ws.service
        service.registry.register(1, _sha(b"oq-audit"), "admin1", "administrator")
        service.config.set_bounds("LINE-01", _oq_bounds(), "qa1", "bounds", "qa1", "qa")
        before = service.audit.verify()
        _require(before["valid"] and before["count"] >= 2,
                 "audit chain not valid before tamper")
        victim = service.db.execute(
            "SELECT id FROM audit_events ORDER BY id ASC LIMIT 1 OFFSET 1").fetchone()["id"]
        service.db.execute(
            "UPDATE audit_events SET payload = ? WHERE id = ?",
            (json.dumps({"tampered": True}), victim))
        service.db.commit()
        after = service.audit.verify()
        _require(after["valid"] is False, "tampered audit event not detected")
        _require(after["first_bad_id"] == victim,
                 f"expected first_bad_id={victim}, got {after['first_bad_id']}")
        return f"hash chain valid ({before['count']} events); tamper at event #{victim} detected"


def _check_oq_monitoring(key: str) -> str:
    with ValidationWorkspace(key) as ws:
        monitoring = ws.service.monitoring
        healthy = monitoring.ingest("LINE-01", prometheus_sample(), actor="qa1")
        metrics = healthy["metrics"]
        _require(metrics["units"] == {"PASS": 10, "FAIL": 1, "UNKNOWN": 0},
                 f"unexpected unit counts: {metrics['units']}")
        _require(0.1 < (metrics["latency_p50_seconds"] or 0) < 0.2,
                 f"unexpected p50: {metrics['latency_p50_seconds']}")
        _require(abs((metrics["latency_p99_seconds"] or 0) - 0.2) < 1e-9,
                 f"unexpected p99: {metrics['latency_p99_seconds']}")
        _require(metrics["plc_healthy"] and not metrics["shadow_mode"],
                 "unit counts/health flags wrong")
        summary = monitoring.summary("LINE-01")
        _require(summary["found"] and summary["alerts"] == [],
                 f"unexpected healthy alerts: {summary['alerts']}")

        monitoring.ingest("LINE-01", prometheus_sample(
            plc_healthy=False, shadow=True, camera_qc_failures=2, plc_errors=1,
            latency_buckets=(("0.5", 3), ("1.0", 9), ("+Inf", 11))), actor="qa1")
        alerts = {(item["alert"], item["severity"])
                  for item in monitoring.summary("LINE-01")["alerts"]}
        for expected in (("plc_unhealthy", "critical"), ("latency_p99_high", "warning"),
                         ("camera_qc_failures", "warning"), ("shadow_mode_active", "info")):
            _require(expected in alerts, f"missing alert {expected}; got {sorted(alerts)}")
        text = monitoring.prometheus_text()
        _require('central_units_total{line_id="LINE-01",decision="PASS"}' in text,
                 "fleet metrics exposition missing unit series")
        return "ingest, bucket quantiles, alerts and fleet metrics exposition verified"


def _check_oq_archive_retention(key: str) -> str:
    with ValidationWorkspace(key) as ws:
        archive = ws.service.archive
        first = archive.store("LINE-01", "inspection", {"seq": 1}, "op1", "operator",
                              content=b"payload-a", retention_days=10)
        held_item = archive.store("LINE-01", "inspection", {"seq": 2}, "op1", "operator",
                                  content=b"payload-b", retention_days=10)
        archive.set_legal_hold(held_item["sha256"], True, "qa1", "qa")
        future = datetime.now(timezone.utc) + timedelta(days=11)

        preview = archive.purge_expired("admin1", "administrator", now=future, dry_run=True)
        _require(preview["dry_run"] and preview["would_purge"] == 1
                 and preview["purged"] == 0, f"unexpected dry-run result: {preview}")
        _require(archive.stats()["blobs_active"] == 2, "dry-run purge modified active blobs")

        result = archive.purge_expired("admin1", "administrator", now=future)
        _require(result["purged"] == 1 and result["shas"] == [first["sha256"]],
                 f"unexpected purge result: {result}")
        held_blob = archive.get_blob(held_item["sha256"])
        _require(held_blob["purged_at"] is None and held_blob["verified"]
                 and held_blob["legal_hold"], "legal-hold blob was purged")
        try:
            archive.request_purge(held_item["sha256"], "admin1", "administrator", now=future)
            raise AssertionError("purge of legal-hold blob succeeded")
        except ConflictError:
            pass
        archive.set_legal_hold(held_item["sha256"], False, "qa1", "qa")
        released = archive.request_purge(
            held_item["sha256"], "admin1", "administrator", now=future)
        _require(released["purged"], "released blob not purged")
        _require(ws.service.audit.verify()["valid"], "audit chain invalid after retention purge")
        return "dry-run accurate; expired blob purged; legal-hold retained until released"


# -- PQ: performance qualification -------------------------------------------

def _check_pq_production_campaign(key: str) -> str:
    with ValidationWorkspace(key) as ws:
        service = ws.service
        service.registry.register(
            1, _sha(b"pq-model-v1"), "admin1", "administrator", artifact_size=4_200_000,
            training_data_sha256=_sha(b"pq-training-data"),
            metrics={"escape_upper_95": 0.0008})
        _promote(service.registry, 1)
        service.config.set_bounds(
            "LINE-01", _oq_bounds(), "qa1", "PQ threshold bounds approval", "qa1", "qa")
        service.config.update_config("LINE-01", {
            "thresholds": {"contamination": 0.6, "flaw": 0.65, "anomaly": 0.55},
            "roi": {"x": 0, "y": 0, "w": 640, "h": 480},
        }, "qa1", "PQ line configuration approval", "qa1", "qa")

        lines = ("LINE-01", "LINE-02")
        ingest_count = 0
        for day in range(7):
            for line in lines:
                for shift in range(2):
                    service.monitoring.ingest(line, prometheus_sample(
                        version=1, pass_count=100 + day, fail_count=2,
                        unknown_count=shift, units_per_minute=90.0), actor="qa1")
                    ingest_count += 1
        for index in range(10):
            service.archive.store(
                "LINE-01", "review",
                {"sequence_id": 100 + index,
                 "disposition": "PASS" if index % 3 else "FAIL"},
                "reviewer1", "reviewer", content=f"ebr-{index}".encode("utf-8"),
                sequence=100 + index, retention_days=365)

        summary = service.monitoring.summary()
        _require(len(summary["lines"]) == 2, "expected latest metrics for two lines")
        _require(not any(item["severity"] == "critical" for item in summary["alerts"]),
                 f"unexpected critical alerts: {summary['alerts']}")
        _require(service.archive.stats()["blobs_active"] == 10,
                 "expected ten archived units")
        audit = service.audit.verify()
        _require(audit["valid"] and audit["count"] >= 17,
                 f"audit chain invalid or short: {audit}")
        signatures = verify_esignatures(service)
        _require(signatures["valid"],
                 f"stored signatures invalid: {signatures['failures']}")
        _require(signatures["by_kind"].get("model_transition", {}).get("checked", 0) >= 4,
                 "model transition signatures not checked")
        _require(signatures["by_kind"].get("line_config", {}).get("checked") == 1,
                 "line config signature not checked")
        return (f"7-day campaign: 2 lines, {ingest_count} metric samples, 10 archived units, "
                f"{signatures['checked']} signatures verified, {audit['count']} audit events")


def _check_pq_ingest_throughput(key: str) -> str:
    with ValidationWorkspace(key) as ws:
        samples = 200
        payload = prometheus_sample(pass_count=120, fail_count=3, units_per_minute=110.0)
        started = time.perf_counter()
        for index in range(samples):
            line = ("LINE-01", "LINE-02", "LINE-03", "LINE-04")[index % 4]
            ws.service.monitoring.ingest(line, payload, actor="qa1")
        elapsed = time.perf_counter() - started
        _require(elapsed < 15.0, f"ingest too slow: {elapsed:.2f}s for {samples} samples")
        count = ws.service.db.execute("SELECT COUNT(*) FROM metric_samples").fetchone()[0]
        _require(count == samples, f"expected {samples} samples, found {count}")
        rate = samples / elapsed if elapsed > 0 else float("inf")
        return f"{samples} samples ingested in {elapsed:.3f}s ({rate:.0f} samples/s)"


def _check_pq_retention(key: str) -> str:
    with ValidationWorkspace(key, retention_days=30) as ws:
        service = ws.service
        stored = []
        for index in range(6):
            retention_days = 30 if index % 2 == 0 else 365
            record = service.archive.store(
                "LINE-01", "record", {"index": index}, "op1", "operator",
                content=f"pq-retention-{index}".encode("utf-8"),
                retention_days=retention_days)
            stored.append((record["sha256"], retention_days))
        held_sha = next(sha for sha, days in stored if days == 30)
        service.archive.set_legal_hold(held_sha, True, "qa1", "qa")
        future = datetime.now(timezone.utc) + timedelta(days=200)

        preview = service.archive.purge_expired(
            "admin1", "administrator", now=future, dry_run=True)
        _require(preview["would_purge"] == 2,
                 f"expected 2 expiring 30-day blobs excluding legal hold, got {preview}")
        result = service.archive.purge_expired("admin1", "administrator", now=future)
        _require(result["purged"] == 2, f"unexpected purge result: {result}")
        stats = service.archive.stats()
        _require(stats["blobs_active"] == 4 and stats["blobs_held"] == 1,
                 f"unexpected retention stats: {stats}")
        held_blob = service.archive.get_blob(held_sha)
        _require(held_blob["verified"] and held_blob["purged_at"] is None,
                 "legal-hold blob not preserved")
        for sha, days in stored:
            if days == 365:
                _require(service.archive.get_blob(sha)["verified"],
                         "365-day blob unexpectedly purged")
        audit = service.audit.verify()
        _require(audit["valid"], "audit chain broken after retention purge")
        return (f"6 records across 30/365-day policies: 2 expired purged, 3 long-retention "
                f"retained, 1 legal hold preserved ({audit['count']} audit events)")


def _check_pq_esign_roundtrip(key: str) -> str:
    sample = {
        "schema": "validation.report.v1",
        "report_id": "pq-probe",
        "protocol": "PQ",
        "operator": "qa1",
        "executed_at": utc_now(),
        "checks": [{"id": "pq.probe", "status": "PASS"}],
        "summary": {"total": 1, "passed": 1, "failed": 0, "status": "PASS"},
    }
    report = {**sample, "signature": esign.sign(
        sample, "qa1", "GxP PQ validation execution", key, sample["executed_at"])}
    first = verify_report(report, key)
    _require(first["valid"] and first["signature_valid"], "execution signature invalid")
    reviewed = review_validation(
        report, "qa-reviewer", "QA review and approval of PQ validation report", key)
    final = verify_report(reviewed, key)
    _require(final["valid"] and final["review_signature_valid"],
             "review signature invalid")
    tampered = json.loads(json.dumps(report))
    tampered["summary"]["status"] = "FAIL"
    _require(not verify_report(tampered, key)["signature_valid"],
             "tampered report verified")
    return "executor and reviewer dual e-signatures verified; tampered summary rejected"


@dataclass(frozen=True)
class Check:
    id: str
    protocol: str
    title: str
    fn: object


CHECKS: tuple[Check, ...] = (
    Check("iq.runtime", "IQ", "Supported Python runtime and platform", _check_iq_runtime),
    Check("iq.signing_key", "IQ", "Site-specific signing key configured and functional",
          _check_iq_signing_key),
    Check("iq.schema", "IQ", "Fresh database schema applies and audit originates",
          _check_iq_schema),
    Check("iq.archive", "IQ", "Archive directory writable with content-addressed storage",
          _check_iq_archive),
    Check("iq.utc_clock", "IQ", "UTC timezone-aware system clock", _check_iq_utc_clock),
    Check("oq.model_registry", "OQ",
          "Staged model promotion gates and e-signature binding", _check_oq_model_registry),
    Check("oq.model_rollback", "OQ", "Previous active model rollback with e-signatures",
          _check_oq_model_rollback),
    Check("oq.bounded_config", "OQ", "E-signed threshold bounds enforce line config range",
          _check_oq_bounded_config),
    Check("oq.audit_chain", "OQ", "Hash-chained audit trail detects tampering",
          _check_oq_audit_chain),
    Check("oq.monitoring", "OQ", "Fleet monitoring ingest, quantiles and alert rules",
          _check_oq_monitoring),
    Check("oq.archive_retention", "OQ",
          "Retention expiry, legal hold and dry-run purge preview", _check_oq_archive_retention),
    Check("pq.production_campaign", "PQ",
          "End-to-end multi-line campaign with model, config, metrics, archive and audit",
          _check_pq_production_campaign),
    Check("pq.ingest_throughput", "PQ", "Fleet metrics ingest throughput",
          _check_pq_ingest_throughput),
    Check("pq.retention", "PQ", "Retention enforcement across mixed retention policies",
          _check_pq_retention),
    Check("pq.esign_roundtrip", "PQ", "Dual e-signature report round trip and tamper rejection",
          _check_pq_esign_roundtrip),
)


def _system_info() -> dict:
    return {
        "name": "edge-ai-central-control-plane",
        "version": "0.7.0",
        "python": platform.python_version(),
        "platform": f"{platform.system()} {platform.release()} {platform.machine()}",
        "database": "sqlite",
    }


def run_validation(protocol: str = "ALL", signing_key: str = "",
                   operator: str = "", meaning: str | None = None) -> dict:
    """Run the selected qualification protocol and return a signed report."""
    protocol = (protocol or "ALL").upper()
    if protocol not in ("IQ", "OQ", "PQ", "ALL"):
        raise ValueError("protocol must be one of IQ, OQ, PQ, ALL")
    if not operator:
        raise ValueError("operator is required")
    if not signing_key:
        raise ValueError("signing_key is required")
    selected = [check for check in CHECKS
                if protocol == "ALL" or check.protocol == protocol]
    executed_at = utc_now()
    results = []
    for check in selected:
        started = time.perf_counter()
        try:
            detail = check.fn(signing_key)
            status = "PASS"
        except Exception as exc:  # each check failure is captured in the report
            detail = f"{type(exc).__name__}: {exc}"
            status = "FAIL"
        duration_ms = round((time.perf_counter() - started) * 1000.0, 2)
        results.append({
            "id": check.id,
            "protocol": check.protocol,
            "title": check.title,
            "status": status,
            "detail": detail,
            "duration_ms": duration_ms,
        })
    passed = sum(1 for item in results if item["status"] == "PASS")
    failed = len(results) - passed
    payload = {
        "schema": "validation.report.v1",
        "report_id": secrets.token_hex(8),
        "protocol": protocol,
        "system": _system_info(),
        "operator": operator,
        "executed_at": executed_at,
        "checks": results,
        "summary": {
            "total": len(results),
            "passed": passed,
            "failed": failed,
            "status": "PASS" if failed == 0 else "FAIL",
        },
    }
    signature = esign.sign(
        payload, operator, meaning or f"GxP {protocol} validation execution",
        signing_key, executed_at)
    return {**payload, "signature": signature}


def review_validation(report: dict, reviewer: str, meaning: str,
                      signing_key: str) -> dict:
    """Counter-sign a validation report as independent QA reviewer."""
    if not reviewer or not meaning:
        raise ValueError("reviewer and meaning are required")
    if report.get("operator") and reviewer == report["operator"]:
        raise ConflictError("reviewer must differ from the operator who executed the protocol")
    if report.get("review_signature") is not None:
        raise ConflictError("validation report already reviewed")
    body = strip_report_signatures(report)
    if not esign.verify(body, report.get("signature"), signing_key):
        raise ValueError("execution signature is invalid; refusing to review")
    review_signature = esign.sign(
        {**body, "signature": report.get("signature")}, reviewer, meaning, signing_key)
    return {**report, "review_signature": review_signature}


# -- persistence in the central database ------------------------------------

def save_report(service: CentralService, report: dict, actor: str, role: str) -> dict:
    verification = verify_report(report, service.signing_key)
    if not verification["signature_valid"]:
        raise ValueError("refusing to store validation report with invalid signature")
    review_signature = report.get("review_signature")
    reviewer = review_signature.get("signer") if isinstance(review_signature, dict) else None
    with service.lock:
        existing = service.db.execute(
            "SELECT report_id FROM validation_reports WHERE report_id = ?",
            (report["report_id"],)).fetchone()
        if existing:
            raise ConflictError(f"validation report {report['report_id']} already stored")
        service.db.execute(
            "INSERT INTO validation_reports (report_id, protocol, status, operator, "
            "reviewer, report_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (report["report_id"], report["protocol"], report["summary"]["status"],
             report["operator"], reviewer,
             json.dumps(report, sort_keys=True, ensure_ascii=False), report["executed_at"]))
        service.db.commit()
        service.audit.append(actor, role, "validation.report", {
            "report_id": report["report_id"],
            "protocol": report["protocol"],
            "status": report["summary"]["status"],
            "operator": report["operator"],
            "signature": report["signature"]["signature"],
        })
    return _decorate_report(report, service.signing_key, report["executed_at"])


def _decorate_report(report: dict, signing_key: str, created_at: str) -> dict:
    verification = verify_report(report, signing_key)
    return {
        "report_id": report["report_id"],
        "protocol": report["protocol"],
        "status": report.get("summary", {}).get("status"),
        "operator": report.get("operator"),
        "reviewer": verification["reviewer"],
        "created_at": created_at,
        "report": report,
        "signature_valid": verification["signature_valid"],
        "review_signature_valid": verification["review_signature_valid"],
        "valid": verification["valid"],
    }


def list_reports(service: CentralService, protocol: str | None = None,
                 limit: int = 50) -> list[dict]:
    limit = max(1, min(int(limit), 200))
    with service.lock:
        if protocol:
            rows = service.db.execute(
                "SELECT * FROM validation_reports WHERE protocol = ? "
                "ORDER BY id DESC LIMIT ?", (protocol.upper(), limit)).fetchall()
        else:
            rows = service.db.execute(
                "SELECT * FROM validation_reports ORDER BY id DESC LIMIT ?",
                (limit,)).fetchall()
    reports = []
    for row in rows:
        report = json.loads(row["report_json"])
        reports.append(_decorate_report(report, service.signing_key, row["created_at"]))
    return reports


def get_report(service: CentralService, report_id: str) -> dict:
    with service.lock:
        row = service.db.execute(
            "SELECT * FROM validation_reports WHERE report_id = ?", (report_id,)).fetchone()
    if not row:
        raise NotFoundError(f"validation report {report_id} not found")
    report = json.loads(row["report_json"])
    return _decorate_report(report, service.signing_key, row["created_at"])


def apply_review(service: CentralService, report_id: str, reviewer: str, meaning: str,
                 role: str = "qa") -> dict:
    if not reviewer or not meaning:
        raise ValueError("reviewer and meaning are required")
    with service.lock:
        row = service.db.execute(
            "SELECT * FROM validation_reports WHERE report_id = ?", (report_id,)).fetchone()
        if not row:
            raise NotFoundError(f"validation report {report_id} not found")
        report = json.loads(row["report_json"])
        updated = review_validation(report, reviewer, meaning, service.signing_key)
        service.db.execute(
            "UPDATE validation_reports SET reviewer = ?, report_json = ? WHERE report_id = ?",
            (reviewer, json.dumps(updated, sort_keys=True, ensure_ascii=False), report_id))
        service.db.commit()
        service.audit.append(reviewer, role, "validation.review", {
            "report_id": report_id,
            "protocol": report.get("protocol"),
            "reviewer": reviewer,
            "meaning": meaning,
            "signature": updated["review_signature"]["signature"],
        })
        return _decorate_report(updated, service.signing_key, row["created_at"])


# -- CLI --------------------------------------------------------------------

def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="central.validation",
        description="GxP IQ/OQ/PQ validation protocol runner for the central control plane")
    subparsers = parser.add_subparsers(dest="command", required=True)

    run_parser = subparsers.add_parser("run", help="execute a protocol and sign a report")
    run_parser.add_argument("--protocol", default="ALL", choices=("IQ", "OQ", "PQ", "ALL"))
    run_parser.add_argument("--operator", required=True)
    run_parser.add_argument("--key", default=os.environ.get("CENTRAL_SIGNING_KEY", ""))
    run_parser.add_argument("--meaning", default=None)
    run_parser.add_argument("--reviewer", default=None)
    run_parser.add_argument("--review-meaning", default=None)
    run_parser.add_argument("--output", default=None)
    run_parser.add_argument("--db", default=None,
                            help="persist the signed report into this central database")
    run_parser.add_argument("--archive-dir", default=None)
    run_parser.add_argument("--role", default="qa")

    verify_parser = subparsers.add_parser("verify", help="verify signatures on a report file")
    verify_parser.add_argument("report")
    verify_parser.add_argument("--key", default=os.environ.get("CENTRAL_SIGNING_KEY", ""))

    args = parser.parse_args(argv)
    if not args.key:
        parser.error("--key or CENTRAL_SIGNING_KEY is required")

    if args.command == "run":
        if args.reviewer and args.reviewer == args.operator:
            parser.error("--reviewer must differ from --operator")
        report = run_validation(args.protocol, args.key, args.operator, args.meaning)
        if args.reviewer:
            report = review_validation(
                report, args.reviewer,
                args.review_meaning or f"QA review of {report['protocol']} validation report",
                args.key)
        if args.db:
            service = CentralService(args.db, args.archive_dir, args.key)
            try:
                save_report(service, report, args.operator, args.role)
            finally:
                service.close()
        if args.output:
            Path(args.output).write_text(
                json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        verification = verify_report(report, args.key)
        print(json.dumps({
            "report_id": report["report_id"],
            "protocol": report["protocol"],
            "summary": report["summary"],
            "signature_valid": verification["valid"],
        }, ensure_ascii=False))
        return 0 if report["summary"]["status"] == "PASS" else 1

    try:
        report = json.loads(Path(args.report).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False))
        return 2
    result = verify_report(report, args.key)
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["valid"] else 2


if __name__ == "__main__":
    sys.exit(main())
