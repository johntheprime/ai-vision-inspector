"""Append-only, hash-chained audit trail for GxP-relevant central actions."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading

from .esign import canonical, utc_now

GENESIS_HASH = "0" * 64


class AuditChain:
    def __init__(self, db: sqlite3.Connection, lock: threading.RLock) -> None:
        self.db = db
        self.lock = lock

    def append(self, actor: str, role: str, action: str, payload: dict) -> dict:
        with self.lock:
            row = self.db.execute(
                "SELECT hash FROM audit_events ORDER BY id DESC LIMIT 1").fetchone()
            prev_hash = row["hash"] if row else GENESIS_HASH
            timestamp = utc_now()
            body = {
                "timestamp": timestamp,
                "actor": actor,
                "role": role,
                "action": action,
                "payload": payload,
                "prev_hash": prev_hash,
            }
            event_hash = hashlib.sha256(canonical(body).encode("utf-8")).hexdigest()
            cursor = self.db.execute(
                "INSERT INTO audit_events (timestamp, actor, role, action, payload, prev_hash, hash) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (timestamp, actor, role, action, canonical(payload), prev_hash, event_hash))
            self.db.commit()
            return {
                "id": cursor.lastrowid,
                "timestamp": timestamp,
                "actor": actor,
                "role": role,
                "action": action,
                "payload": payload,
                "prev_hash": prev_hash,
                "hash": event_hash,
            }

    def list_events(self, limit: int = 100) -> list[dict]:
        with self.lock:
            limit = max(1, min(int(limit), 1000))
            rows = self.db.execute(
                "SELECT * FROM audit_events ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            events = []
            for row in rows:
                event = dict(row)
                event["payload"] = json.loads(event["payload"])
                events.append(event)
            return events

    def count(self) -> int:
        with self.lock:
            return int(self.db.execute("SELECT COUNT(*) FROM audit_events").fetchone()[0])

    def verify(self) -> dict:
        with self.lock:
            rows = self.db.execute("SELECT * FROM audit_events ORDER BY id ASC").fetchall()
            prev_hash = GENESIS_HASH
            for row in rows:
                payload = json.loads(row["payload"])
                body = {
                    "timestamp": row["timestamp"],
                    "actor": row["actor"],
                    "role": row["role"],
                    "action": row["action"],
                    "payload": payload,
                    "prev_hash": prev_hash,
                }
                expected = hashlib.sha256(canonical(body).encode("utf-8")).hexdigest()
                if row["prev_hash"] != prev_hash or row["hash"] != expected:
                    return {"valid": False, "count": len(rows), "first_bad_id": row["id"]}
                prev_hash = row["hash"]
            return {"valid": True, "count": len(rows), "first_bad_id": None}
