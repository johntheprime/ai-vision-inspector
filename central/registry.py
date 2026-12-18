"""Immutable model registry with e-signed staged promotion and rollback."""

from __future__ import annotations

import json
import re
import sqlite3
import threading

from . import esign
from .audit import AuditChain
from .errors import ConflictError, NotFoundError
from .esign import utc_now

STATES = ("DEVELOPED", "VALIDATED", "SHADOW", "CANARY", "ACTIVE", "DEPRECATED")
TRANSITIONS = {
    "DEVELOPED": {"VALIDATED"},
    "VALIDATED": {"SHADOW", "DEPRECATED"},
    "SHADOW": {"CANARY", "DEPRECATED"},
    "CANARY": {"ACTIVE", "DEPRECATED"},
    "ACTIVE": {"DEPRECATED"},
    "DEPRECATED": set(),  # rollback is a dedicated e-signed operation
}
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


class ModelRegistry:
    def __init__(self, db: sqlite3.Connection, lock: threading.RLock,
                 audit: AuditChain, signing_key: str) -> None:
        self.db = db
        self.lock = lock
        self.audit = audit
        self.signing_key = signing_key

    def _row_to_model(self, row: sqlite3.Row) -> dict:
        model = dict(row)
        model["metrics"] = json.loads(model.get("metrics") or "{}")
        return model

    def register(self, version: int, artifact_sha256: str, actor: str, role: str,
                 artifact_size: int = 0, storage_uri: str = "",
                 training_data_sha256: str = "", metrics: dict | None = None) -> dict:
        if not isinstance(version, int) or version <= 0:
            raise ValueError("version must be a positive integer")
        if not isinstance(artifact_sha256, str) or not SHA256_RE.match(artifact_sha256):
            raise ValueError("artifact_sha256 must be 64 lowercase hex characters")
        if training_data_sha256 and not SHA256_RE.match(training_data_sha256):
            raise ValueError("training_data_sha256 must be 64 lowercase hex characters")
        with self.lock:
            existing = self.db.execute(
                "SELECT version FROM models WHERE version = ?", (version,)).fetchone()
            if existing:
                raise ConflictError(f"model version {version} already exists")
            duplicate = self.db.execute(
                "SELECT version FROM models WHERE artifact_sha256 = ?", (artifact_sha256,)).fetchone()
            if duplicate:
                raise ConflictError(
                    f"artifact already registered as version {duplicate['version']}")
            now = utc_now()
            self.db.execute(
                "INSERT INTO models (version, artifact_sha256, artifact_size, storage_uri, "
                "training_data_sha256, metrics, state, created_at, created_by, updated_at, updated_by) "
                "VALUES (?, ?, ?, ?, ?, ?, 'DEVELOPED', ?, ?, ?, ?)",
                (version, artifact_sha256, int(artifact_size), storage_uri,
                 training_data_sha256, json.dumps(metrics or {}, sort_keys=True),
                 now, actor, now, actor))
            self.db.commit()
            payload = {"version": version, "artifact_sha256": artifact_sha256,
                       "training_data_sha256": training_data_sha256,
                       "state": "DEVELOPED"}
            self.audit.append(actor, role, "model.register", payload)
            return self._row_to_model(self.db.execute(
                "SELECT * FROM models WHERE version = ?", (version,)).fetchone())

    def _insert_transition(self, version: int, from_state: str, to_state: str,
                           actor: str, signer: str, meaning: str, extra: dict | None = None) -> dict:
        now = utc_now()
        record = {
            "version": version,
            "from_state": from_state,
            "to_state": to_state,
            "signed_at": now,
        }
        if extra:
            record.update(extra)
        signature = esign.sign(record, signer, meaning, self.signing_key, now)
        cursor = self.db.execute(
            "INSERT INTO model_transitions (version, from_state, to_state, actor, record_json, "
            "esign_json, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (version, from_state, to_state, actor, json.dumps(record, sort_keys=True),
             json.dumps(signature, sort_keys=True), now))
        transition = {
            "id": cursor.lastrowid,
            "version": version,
            "from_state": from_state,
            "to_state": to_state,
            "actor": actor,
            "record": record,
            "esign": signature,
            "created_at": now,
        }
        return transition

    def transition(self, version: int, new_state: str, signer: str, meaning: str,
                   actor: str, role: str) -> dict:
        if new_state not in STATES:
            raise ValueError(f"unknown model state: {new_state}")
        if not signer or not meaning:
            raise ValueError("signer and meaning are required for a model promotion")
        with self.lock:
            row = self.db.execute("SELECT * FROM models WHERE version = ?", (version,)).fetchone()
            if not row:
                raise NotFoundError(f"model version {version} not found")
            current = row["state"]
            if new_state not in TRANSITIONS.get(current, set()):
                raise ConflictError(f"transition {current} -> {new_state} is not allowed")
            if new_state == "ACTIVE":
                for other in self.db.execute(
                        "SELECT version, state FROM models WHERE state = 'ACTIVE'").fetchall():
                    if other["version"] == version:
                        continue
                    supersede = self._insert_transition(
                        other["version"], "ACTIVE", "DEPRECATED", actor, signer,
                        f"superseded by model version {version}",
                        {"superseded_by": version})
                    self.db.execute(
                        "UPDATE models SET state = 'DEPRECATED', updated_at = ?, updated_by = ? "
                        "WHERE version = ?", (now := utc_now(), actor, other["version"]))
                    self.audit.append(actor, role, "model.auto_deprecated", {
                        "version": other["version"],
                        "superseded_by": version,
                        "transition_id": supersede["id"],
                    })
            now = utc_now()
            transition = self._insert_transition(
                version, current, new_state, actor, signer, meaning,
                {"artifact_sha256": row["artifact_sha256"]})
            if new_state == "ACTIVE":
                self.db.execute(
                    "UPDATE models SET state = ?, updated_at = ?, updated_by = ?, "
                    "times_active = times_active + 1, last_active_at = ? WHERE version = ?",
                    (new_state, now, actor, now, version))
            else:
                self.db.execute(
                    "UPDATE models SET state = ?, updated_at = ?, updated_by = ? WHERE version = ?",
                    (new_state, now, actor, version))
            self.db.commit()
            self.audit.append(actor, role, "model.transition", {
                "version": version,
                "from_state": current,
                "to_state": new_state,
                "signer": signer,
                "meaning": meaning,
                "signature": transition["esign"]["signature"],
            })
            model = self._row_to_model(self.db.execute(
                "SELECT * FROM models WHERE version = ?", (version,)).fetchone())
            return {"model": model, "transition": transition}

    def rollback(self, version: int, signer: str, meaning: str,
                 actor: str, role: str) -> dict:
        if not signer or not meaning:
            raise ValueError("signer and meaning are required for rollback")
        with self.lock:
            target = self.db.execute("SELECT * FROM models WHERE version = ?", (version,)).fetchone()
            if not target:
                raise NotFoundError(f"model version {version} not found")
            if target["state"] != "DEPRECATED" or not target["times_active"]:
                raise ConflictError(
                    f"model version {version} is not a previously active model available for rollback")
            current = self.db.execute("SELECT * FROM models WHERE state = 'ACTIVE'").fetchone()
            if not current:
                raise ConflictError("no ACTIVE model to roll back from")
            if current["version"] == version:
                raise ConflictError("model is already ACTIVE")
            now = utc_now()
            down = self._insert_transition(
                current["version"], "ACTIVE", "DEPRECATED", actor, signer,
                f"rollback to model version {version}", {"rollback_to": version})
            up = self._insert_transition(
                version, "DEPRECATED", "ACTIVE", actor, signer,
                meaning, {"rollback_from": current["version"]})
            self.db.execute(
                "UPDATE models SET state = 'DEPRECATED', updated_at = ?, updated_by = ? WHERE version = ?",
                (now, actor, current["version"]))
            self.db.execute(
                "UPDATE models SET state = 'ACTIVE', updated_at = ?, updated_by = ?, "
                "times_active = times_active + 1, last_active_at = ? WHERE version = ?",
                (now, actor, now, version))
            self.db.commit()
            self.audit.append(actor, role, "model.rollback", {
                "from_version": current["version"],
                "to_version": version,
                "signer": signer,
                "meaning": meaning,
                "transitions": [down["id"], up["id"]],
            })
            return {
                "model": self._row_to_model(self.db.execute(
                    "SELECT * FROM models WHERE version = ?", (version,)).fetchone()),
                "rolled_back_from": current["version"],
                "transitions": [down, up],
            }

    def get(self, version: int) -> dict:
        with self.lock:
            row = self.db.execute("SELECT * FROM models WHERE version = ?", (version,)).fetchone()
            if not row:
                raise NotFoundError(f"model version {version} not found")
            model = self._row_to_model(row)
            transitions = []
            for trow in self.db.execute(
                    "SELECT * FROM model_transitions WHERE version = ? ORDER BY id ASC",
                    (version,)).fetchall():
                transitions.append({
                    "id": trow["id"],
                    "from_state": trow["from_state"],
                    "to_state": trow["to_state"],
                    "actor": trow["actor"],
                    "record": json.loads(trow["record_json"]),
                    "esign": json.loads(trow["esign_json"]),
                    "created_at": trow["created_at"],
                })
            model["transitions"] = transitions
            return model

    def list_models(self) -> dict:
        with self.lock:
            models = [self._row_to_model(row) for row in self.db.execute(
                "SELECT * FROM models ORDER BY version ASC").fetchall()]
            active = next((m["version"] for m in models if m["state"] == "ACTIVE"), None)
            return {
                "models": models,
                "active_version": active,
                "rollback_candidates": self.rollback_candidates(),
            }

    def active_model(self) -> dict | None:
        with self.lock:
            row = self.db.execute("SELECT * FROM models WHERE state = 'ACTIVE'").fetchone()
            return self._row_to_model(row) if row else None

    def rollback_candidates(self) -> list[int]:
        with self.lock:
            rows = self.db.execute(
                "SELECT version FROM models WHERE state != 'ACTIVE' AND times_active > 0 "
                "ORDER BY last_active_at DESC, version DESC LIMIT 2").fetchall()
            return [row["version"] for row in rows]

    def verify_transition(self, transition: dict) -> bool:
        return esign.verify(transition["record"], transition.get("esign"), self.signing_key)
