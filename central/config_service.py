"""Per-line configuration bounded by an e-signed approved range."""

from __future__ import annotations

import json
import sqlite3
import threading

from . import esign
from .audit import AuditChain
from .errors import ConflictError, NotFoundError
from .esign import utc_now

THRESHOLD_KEYS = ("contamination", "flaw", "anomaly")
ROI_KEYS = ("x", "y", "w", "h")
CONFIG_KEYS = {"thresholds", "roi", "preprocess"}


def _finite_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


class ConfigService:
    def __init__(self, db: sqlite3.Connection, lock: threading.RLock,
                 audit: AuditChain, signing_key: str) -> None:
        self.db = db
        self.lock = lock
        self.audit = audit
        self.signing_key = signing_key

    # -- bounds ---------------------------------------------------------
    @staticmethod
    def _validate_bounds(bounds: dict) -> None:
        if not isinstance(bounds, dict):
            raise ValueError("bounds must be an object")
        thresholds = bounds.get("thresholds")
        if not isinstance(thresholds, dict):
            raise ValueError("bounds.thresholds is required")
        for key in THRESHOLD_KEYS:
            item = thresholds.get(key)
            if not isinstance(item, dict):
                raise ValueError(f"bounds.thresholds.{key} is required")
            low, high = item.get("min"), item.get("max")
            if not (_finite_number(low) and _finite_number(high)):
                raise ValueError(f"bounds.thresholds.{key} min/max must be numbers")
            if not (0.0 <= float(low) < float(high) <= 1.0):
                raise ValueError(f"bounds.thresholds.{key} must satisfy 0 <= min < max <= 1")
        unknown = set(thresholds) - set(THRESHOLD_KEYS)
        if unknown:
            raise ValueError(f"unknown threshold bounds: {sorted(unknown)}")
        roi = bounds.get("roi")
        if roi is not None:
            if not isinstance(roi, dict):
                raise ValueError("bounds.roi must be an object")
            for key, item in roi.items():
                if key not in ROI_KEYS:
                    raise ValueError(f"unknown ROI bound key: {key}")
                if not isinstance(item, dict) or not (
                        _finite_number(item.get("min")) and _finite_number(item.get("max"))):
                    raise ValueError(f"bounds.roi.{key} min/max must be numbers")
                if float(item["min"]) > float(item["max"]):
                    raise ValueError(f"bounds.roi.{key} min must be <= max")

    def set_bounds(self, line_id: str, bounds: dict, signer: str, meaning: str,
                   actor: str, role: str) -> dict:
        if not line_id:
            raise ValueError("line_id is required")
        if not signer or not meaning:
            raise ValueError("signer and meaning are required")
        self._validate_bounds(bounds)
        with self.lock:
            now = utc_now()
            signature = esign.sign(
                {"line_id": line_id, "bounds": bounds}, signer, meaning,
                self.signing_key, now)
            self.db.execute(
                "INSERT INTO config_bounds (line_id, bounds_json, signer, meaning, "
                "signature_json, updated_by, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(line_id) DO UPDATE SET bounds_json=excluded.bounds_json, "
                "signer=excluded.signer, meaning=excluded.meaning, "
                "signature_json=excluded.signature_json, updated_by=excluded.updated_by, "
                "updated_at=excluded.updated_at",
                (line_id, json.dumps(bounds, sort_keys=True), signer, meaning,
                 json.dumps(signature, sort_keys=True), actor, now))
            self.db.commit()
            self.audit.append(actor, role, "config.bounds", {
                "line_id": line_id,
                "bounds": bounds,
                "signer": signer,
                "meaning": meaning,
                "signature": signature["signature"],
            })
            return self.get_bounds(line_id)

    def get_bounds(self, line_id: str) -> dict | None:
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM config_bounds WHERE line_id = ?", (line_id,)).fetchone()
            if not row:
                return None
            result = dict(row)
            result["bounds"] = json.loads(result.pop("bounds_json"))
            result["signature"] = json.loads(result.pop("signature_json"))
            return result

    def verify_bounds(self, bounds_row: dict) -> bool:
        return esign.verify(
            {"line_id": bounds_row["line_id"], "bounds": bounds_row["bounds"]},
            bounds_row.get("signature"), self.signing_key)

    # -- configuration --------------------------------------------------
    @staticmethod
    def _validate_config(config: dict, bounds: dict) -> None:
        if not isinstance(config, dict):
            raise ValueError("config must be an object")
        unknown = set(config) - CONFIG_KEYS
        if unknown:
            raise ValueError(f"unknown config keys: {sorted(unknown)}")
        thresholds = config.get("thresholds")
        if not isinstance(thresholds, dict):
            raise ValueError("config.thresholds is required")
        for key in THRESHOLD_KEYS:
            if key not in thresholds:
                raise ValueError(f"config.thresholds.{key} is required")
            value = thresholds[key]
            if not _finite_number(value):
                raise ValueError(f"config.thresholds.{key} must be a number")
            bound = bounds["thresholds"][key]
            if not (float(bound["min"]) <= float(value) <= float(bound["max"])):
                raise ValueError(
                    f"config.thresholds.{key}={value} outside approved range "
                    f"[{bound['min']}, {bound['max']}]")
        if set(thresholds) - set(THRESHOLD_KEYS):
            raise ValueError(f"unknown threshold keys: {sorted(set(thresholds) - set(THRESHOLD_KEYS))}")

        roi_bounds = bounds.get("roi")
        roi = config.get("roi")
        if roi is not None:
            if not isinstance(roi, dict) or set(roi) != set(ROI_KEYS):
                raise ValueError("config.roi must contain x, y, w, h")
            for key in ROI_KEYS:
                value = roi[key]
                if not _finite_number(value):
                    raise ValueError(f"config.roi.{key} must be a number")
                if key in ("w", "h") and float(value) <= 0:
                    raise ValueError(f"config.roi.{key} must be positive")
                if roi_bounds and key in roi_bounds:
                    bound = roi_bounds[key]
                    if not (float(bound["min"]) <= float(value) <= float(bound["max"])):
                        raise ValueError(
                            f"config.roi.{key}={value} outside approved range "
                            f"[{bound['min']}, {bound['max']}]")
        if roi_bounds and roi is None:
            raise ValueError("config.roi is required because ROI bounds are approved")

        preprocess = config.get("preprocess")
        if preprocess is not None:
            if not isinstance(preprocess, dict):
                raise ValueError("config.preprocess must be an object")
            for key, value in preprocess.items():
                if key not in ("tile_size", "stride"):
                    raise ValueError(f"unknown preprocess key: {key}")
                if not isinstance(value, int) or isinstance(value, bool) or value <= 0:
                    raise ValueError(f"config.preprocess.{key} must be a positive integer")

    def _active_row(self, line_id: str) -> sqlite3.Row | None:
        return self.db.execute(
            "SELECT * FROM line_configs WHERE line_id = ? AND status = 'ACTIVE'",
            (line_id,)).fetchone()

    def update_config(self, line_id: str, config: dict, signer: str, meaning: str,
                      actor: str, role: str) -> dict:
        if not line_id:
            raise ValueError("line_id is required")
        if not signer or not meaning:
            raise ValueError("signer and meaning are required")
        with self.lock:
            bounds_row = self.get_bounds(line_id)
            if not bounds_row:
                raise ConflictError(f"line {line_id} has no approved threshold bounds")
            if not self.verify_bounds(bounds_row):
                raise ConflictError("approved bounds signature is invalid")
            self._validate_config(config, bounds_row["bounds"])

            current = self._active_row(line_id)
            next_version = 1 if not current else int(current["config_version"]) + 1
            now = utc_now()
            signature = esign.sign(
                {"line_id": line_id, "config_version": next_version, "config": config},
                signer, meaning, self.signing_key, now)
            if current:
                self.db.execute(
                    "UPDATE line_configs SET status = 'SUPERSEDED' "
                    "WHERE line_id = ? AND config_version = ?",
                    (line_id, current["config_version"]))
            self.db.execute(
                "INSERT INTO line_configs (line_id, config_version, config_json, status, "
                "signer, meaning, signature_json, created_by, created_at) "
                "VALUES (?, ?, ?, 'ACTIVE', ?, ?, ?, ?, ?)",
                (line_id, next_version, json.dumps(config, sort_keys=True), signer, meaning,
                 json.dumps(signature, sort_keys=True), actor, now))
            self.db.commit()
            self.audit.append(actor, role, "config.update", {
                "line_id": line_id,
                "config_version": next_version,
                "thresholds": config.get("thresholds"),
                "signer": signer,
                "meaning": meaning,
                "signature": signature["signature"],
            })
            return self.get_active(line_id)

    def _row_to_config(self, row: sqlite3.Row) -> dict:
        result = dict(row)
        result["config"] = json.loads(result.pop("config_json"))
        result["signature"] = json.loads(result.pop("signature_json"))
        return result

    def get_active(self, line_id: str) -> dict:
        with self.lock:
            row = self._active_row(line_id)
            if not row:
                raise NotFoundError(f"no active config for line {line_id}")
            return self._row_to_config(row)

    def verify_active(self, config_row: dict) -> bool:
        return esign.verify({
            "line_id": config_row["line_id"],
            "config_version": config_row["config_version"],
            "config": config_row["config"],
        }, config_row.get("signature"), self.signing_key)

    def history(self, line_id: str) -> list[dict]:
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM line_configs WHERE line_id = ? "
                "ORDER BY config_version DESC", (line_id,)).fetchall()
            return [self._row_to_config(row) for row in rows]
