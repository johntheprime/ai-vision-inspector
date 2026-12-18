"""Fleet monitoring: ingest edge Prometheus exposition and expose fleet metrics."""

from __future__ import annotations

import json
import math
import re
import sqlite3
import threading

from .esign import utc_now

SAMPLE_RE = re.compile(
    r"^\s*([a-zA-Z_:][a-zA-Z0-9_:]*)(?:\{(.*)\})?\s+"
    r"([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?|[-+]?Inf|NaN)(?:\s+\d+)?\s*$")
LABEL_RE = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)="((?:\\.|[^"\\])*)"')


def parse_prometheus(text: str) -> list[tuple[str, dict[str, str], float]]:
    samples: list[tuple[str, dict[str, str], float]] = []
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        match = SAMPLE_RE.match(stripped)
        if not match:
            continue
        name, labels_text, value_text = match.groups()
        labels = {key: value for key, value in LABEL_RE.findall(labels_text or "")}
        try:
            value = float(value_text)
        except ValueError:
            continue
        samples.append((name, labels, value))
    return samples


def _sample(samples: list[tuple[str, dict[str, str], float]], name: str,
            **labels: str) -> float | None:
    for sample_name, sample_labels, value in samples:
        if sample_name != name:
            continue
        if all(sample_labels.get(key) == expected for key, expected in labels.items()):
            return value
    return None


def _quantile_from_buckets(buckets: list[tuple[float, float]], quantile: float) -> float | None:
    if not buckets:
        return None
    buckets = sorted(buckets, key=lambda item: item[0])
    total = buckets[-1][1]
    if total <= 0:
        return 0.0
    target = quantile * total
    previous_bound = 0.0
    previous_count = 0.0
    for bound, count in buckets:
        if count >= target:
            if not math.isfinite(bound):
                return previous_bound
            if count <= previous_count:
                return bound
            fraction = (target - previous_count) / (count - previous_count)
            return previous_bound + (bound - previous_bound) * fraction
        previous_bound, previous_count = bound, count
    return previous_bound


def derive_metrics(text: str) -> dict:
    samples = parse_prometheus(text)
    if not samples:
        raise ValueError("no Prometheus samples found")

    units = {
        "PASS": int(_sample(samples, "edge_units_total", decision="PASS") or 0),
        "FAIL": int(_sample(samples, "edge_units_total", decision="FAIL") or 0),
        "UNKNOWN": int(_sample(samples, "edge_units_total", decision="UNKNOWN") or 0),
    }
    buckets: list[tuple[float, float]] = []
    for name, labels, value in samples:
        if name == "edge_decision_latency_seconds_bucket" and "le" in labels:
            try:
                bound = float("inf") if labels["le"] == "+Inf" else float(labels["le"])
            except ValueError:
                continue
            buckets.append((bound, value))

    model_version = None
    for name, labels, value in samples:
        if name == "edge_model_version_info" and "version" in labels:
            try:
                model_version = int(labels["version"])
            except ValueError:
                model_version = None
            break

    shadow_value = _sample(samples, "edge_shadow_mode")
    healthy_value = _sample(samples, "edge_plc_healthy")
    return {
        "units": units,
        "units_total": sum(units.values()),
        "units_per_minute": float(_sample(samples, "edge_units_per_minute") or 0.0),
        "latency_p50_seconds": _quantile_from_buckets(buckets, 0.50),
        "latency_p99_seconds": _quantile_from_buckets(buckets, 0.99),
        "latency_count": float(_sample(samples, "edge_decision_latency_seconds_count") or 0.0),
        "latency_sum_seconds": float(_sample(samples, "edge_decision_latency_seconds_sum") or 0.0),
        "plc_errors": int(_sample(samples, "edge_plc_errors_total") or 0),
        "camera_timeouts": int(_sample(samples, "edge_camera_timeouts_total") or 0),
        "camera_qc_failures": int(_sample(samples, "edge_camera_qc_failures_total") or 0),
        "inference_failures": int(_sample(samples, "edge_inference_failures_total") or 0),
        "deadline_misses": int(_sample(samples, "edge_deadline_misses_total") or 0),
        "model_version": model_version,
        "shadow_mode": bool(shadow_value) if shadow_value is not None else False,
        "plc_healthy": bool(healthy_value) if healthy_value is not None else True,
        "samples": len(samples),
    }


class Monitoring:
    def __init__(self, db: sqlite3.Connection, lock: threading.RLock) -> None:
        self.db = db
        self.lock = lock

    def ingest(self, line_id: str, prometheus_text: str, actor: str = "") -> dict:
        if not line_id:
            raise ValueError("line_id is required")
        metrics = derive_metrics(prometheus_text)
        with self.lock:
            self.db.execute(
                "INSERT INTO metric_samples (line_id, timestamp, payload) VALUES (?, ?, ?)",
                (line_id, utc_now(), json.dumps(metrics, sort_keys=True)))
            self.db.commit()
        return {"line_id": line_id, "metrics": metrics}

    def latest(self, line_id: str | None = None) -> list[dict]:
        with self.lock:
            if line_id:
                rows = self.db.execute(
                    "SELECT * FROM metric_samples WHERE line_id = ? ORDER BY id DESC LIMIT 1",
                    (line_id,)).fetchall()
            else:
                rows = self.db.execute(
                    "SELECT m.* FROM metric_samples m JOIN "
                    "(SELECT line_id, MAX(id) AS max_id FROM metric_samples GROUP BY line_id) latest "
                    "ON m.id = latest.max_id ORDER BY m.line_id ASC").fetchall()
            output = []
            for row in rows:
                output.append({
                    "line_id": row["line_id"],
                    "timestamp": row["timestamp"],
                    "metrics": json.loads(row["payload"]),
                })
            return output

    @staticmethod
    def _alerts_for(line_id: str, metrics: dict) -> list[dict]:
        alerts = []
        if not metrics.get("plc_healthy", True):
            alerts.append({"line_id": line_id, "severity": "critical",
                           "alert": "plc_unhealthy", "message": "PLC heartbeat lost (fail-closed)"})
        p99 = metrics.get("latency_p99_seconds")
        if p99 is not None and p99 > 0.5:
            alerts.append({"line_id": line_id, "severity": "warning",
                           "alert": "latency_p99_high",
                           "message": f"decision latency p99 {p99:.3f}s exceeds 500 ms budget"})
        if metrics.get("camera_qc_failures", 0) > 0:
            alerts.append({"line_id": line_id, "severity": "warning",
                           "alert": "camera_qc_failures",
                           "message": f"{metrics['camera_qc_failures']} frame(s) failed image QC"})
        if metrics.get("shadow_mode"):
            alerts.append({"line_id": line_id, "severity": "info",
                           "alert": "shadow_mode_active",
                           "message": "line is in shadow mode; no production authority"})
        return alerts

    def summary(self, line_id: str | None = None) -> dict:
        latest = self.latest(line_id)
        if line_id and not latest:
            return {"line_id": line_id, "found": False, "lines": [], "alerts": []}
        alerts: list[dict] = []
        for entry in latest:
            alerts.extend(self._alerts_for(entry["line_id"], entry["metrics"]))
        return {"found": bool(latest), "lines": latest, "alerts": alerts}

    def prometheus_text(self) -> str:
        latest = self.latest()
        lines = [
            "# HELP central_lines Inspected lines reporting metrics.",
            "# TYPE central_lines gauge",
            f"central_lines {len(latest)}",
            "# HELP central_units_total Units by line and decision.",
            "# TYPE central_units_total counter",
        ]
        for entry in latest:
            line = entry["line_id"]
            metrics = entry["metrics"]
            for decision in ("PASS", "FAIL", "UNKNOWN"):
                lines.append(
                    f'central_units_total{{line_id="{line}",decision="{decision}"}} '
                    f'{metrics["units"].get(decision, 0)}')
        lines += ["# HELP central_units_per_minute Units/min reported by edges.",
                  "# TYPE central_units_per_minute gauge"]
        for entry in latest:
            line = entry["line_id"]
            lines.append(f'central_units_per_minute{{line_id="{line}"}} '
                         f'{entry["metrics"].get("units_per_minute", 0.0)}')
        lines += ["# HELP central_latency_p50_seconds Decision latency p50.",
                  "# TYPE central_latency_p50_seconds gauge",
                  "# HELP central_latency_p99_seconds Decision latency p99.",
                  "# TYPE central_latency_p99_seconds gauge"]
        for entry in latest:
            line = entry["line_id"]
            metrics = entry["metrics"]
            p50 = metrics.get("latency_p50_seconds")
            p99 = metrics.get("latency_p99_seconds")
            lines.append(f'central_latency_p50_seconds{{line_id="{line}"}} '
                         f'{p50 if p50 is not None else 0.0}')
            lines.append(f'central_latency_p99_seconds{{line_id="{line}"}} '
                         f'{p99 if p99 is not None else 0.0}')
        for metric_name, source in (
                ("central_plc_errors_total", "plc_errors"),
                ("central_camera_qc_failures_total", "camera_qc_failures"),
                ("central_shadow_mode", "shadow_mode")):
            lines.append(f"# TYPE {metric_name} gauge")
            for entry in latest:
                value = entry["metrics"].get(source, 0)
                lines.append(f'{metric_name}{{line_id="{entry["line_id"]}"}} '
                             f'{int(value) if isinstance(value, bool) else value}')
        lines.append("# TYPE central_model_version_info gauge")
        for entry in latest:
            version = entry["metrics"].get("model_version")
            if version is not None:
                lines.append(f'central_model_version_info{{line_id="{entry["line_id"]}",'
                             f'version="{version}"}} 1')
        return "\n".join(lines) + "\n"
