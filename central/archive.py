"""Content-addressed archive with retention enforcement and legal hold."""

from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .audit import AuditChain
from .errors import ConflictError, NotFoundError
from .esign import canonical, utc_now


def _parse_iso(value: str) -> datetime:
    return datetime.fromisoformat(value)


class Archive:
    def __init__(self, db: sqlite3.Connection, lock: threading.RLock,
                 root_dir: Path, audit: AuditChain,
                 default_retention_days: int = 365) -> None:
        self.db = db
        self.lock = lock
        self.root = Path(root_dir)
        self.root.mkdir(parents=True, exist_ok=True)
        self.audit = audit
        self.default_retention_days = int(default_retention_days)

    def _blob_path(self, sha256: str) -> Path:
        return self.root / sha256

    def _write_blob(self, sha256: str, data: bytes) -> Path:
        path = self._blob_path(sha256)
        if not path.exists():
            tmp = self.root / f".{sha256}.tmp{os.getpid()}"
            tmp.write_bytes(data)
            os.replace(tmp, path)
        return path

    def store(self, line_id: str, kind: str, metadata: dict, actor: str, role: str,
              content: bytes | None = None, sequence: int | None = None,
              retention_days: int | None = None) -> dict:
        if not line_id or not kind:
            raise ValueError("line_id and kind are required")
        if not isinstance(metadata, dict):
            raise ValueError("metadata must be an object")
        days = self.default_retention_days if retention_days is None else int(retention_days)
        if days < 0:
            raise ValueError("retention_days must be non-negative")
        if content is None:
            content = canonical(metadata).encode("utf-8")
        if not isinstance(content, (bytes, bytearray)):
            raise ValueError("content must be bytes")
        content = bytes(content)
        sha256 = hashlib.sha256(content).hexdigest()
        now_dt = datetime.now(timezone.utc)
        now = now_dt.isoformat()
        retention_until = (now_dt + timedelta(days=days)).isoformat()

        with self.lock:
            path = self._write_blob(sha256, content)
            existing = self.db.execute(
                "SELECT * FROM archive_blobs WHERE sha256 = ?", (sha256,)).fetchone()
            if existing:
                if existing["purged_at"] is not None:
                    # Re-storing content restores the blob under the new retention window.
                    self.db.execute(
                        "UPDATE archive_blobs SET purged_at = NULL, retention_until = ?, "
                        "legal_hold = 0 WHERE sha256 = ?", (retention_until, sha256))
                elif retention_until > existing["retention_until"]:
                    self.db.execute(
                        "UPDATE archive_blobs SET retention_until = ? WHERE sha256 = ?",
                        (retention_until, sha256))
                self.db.execute(
                    "UPDATE archive_blobs SET last_accessed = ? WHERE sha256 = ?", (now, sha256))
            else:
                self.db.execute(
                    "INSERT INTO archive_blobs (sha256, size, storage_path, created_at, "
                    "retention_until, legal_hold, purged_at) VALUES (?, ?, ?, ?, ?, 0, NULL)",
                    (sha256, len(content), str(path), now, retention_until))
            cursor = self.db.execute(
                "INSERT INTO archive_records (line_id, kind, sequence_id, sha256, "
                "metadata_json, created_at, retention_until) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (line_id, kind, sequence, sha256, canonical(metadata), now,
                 self._blob_retention(sha256)))
            self.db.commit()
            record = {
                "id": cursor.lastrowid,
                "line_id": line_id,
                "kind": kind,
                "sequence": sequence,
                "sha256": sha256,
                "size": len(content),
                "metadata": metadata,
                "created_at": now,
                "retention_until": self._blob_retention(sha256),
            }
            self.audit.append(actor, role, "archive.store", {
                "record_id": record["id"],
                "line_id": line_id,
                "kind": kind,
                "sequence": sequence,
                "sha256": sha256,
                "retention_until": record["retention_until"],
            })
            return record

    def _blob_retention(self, sha256: str) -> str:
        row = self.db.execute(
            "SELECT retention_until FROM archive_blobs WHERE sha256 = ?", (sha256,)).fetchone()
        return row["retention_until"] if row else ""

    def list_records(self, line_id: str | None = None, limit: int = 100) -> list[dict]:
        with self.lock:
            limit = max(1, min(int(limit), 500))
            if line_id:
                rows = self.db.execute(
                    "SELECT * FROM archive_records WHERE line_id = ? ORDER BY id DESC LIMIT ?",
                    (line_id, limit)).fetchall()
            else:
                rows = self.db.execute(
                    "SELECT * FROM archive_records ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
            records = []
            for row in rows:
                item = dict(row)
                item["metadata"] = json.loads(item.pop("metadata_json"))
                records.append(item)
            return records

    def get_blob(self, sha256: str) -> dict:
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM archive_blobs WHERE sha256 = ?", (sha256,)).fetchone()
            if not row:
                raise NotFoundError(f"archive blob {sha256} not found")
            blob = dict(row)
            path = Path(blob["storage_path"])
            blob["exists"] = path.exists()
            verified = False
            if blob["purged_at"] is None and blob["exists"]:
                verified = hashlib.sha256(path.read_bytes()).hexdigest() == sha256
            blob["verified"] = verified
            return blob

    def set_legal_hold(self, sha256: str, hold: bool, actor: str, role: str) -> dict:
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM archive_blobs WHERE sha256 = ?", (sha256,)).fetchone()
            if not row:
                raise NotFoundError(f"archive blob {sha256} not found")
            self.db.execute(
                "UPDATE archive_blobs SET legal_hold = ? WHERE sha256 = ?",
                (1 if hold else 0, sha256))
            self.db.commit()
            self.audit.append(actor, role, "archive.legal_hold", {
                "sha256": sha256, "hold": bool(hold)})
            return {"sha256": sha256, "legal_hold": bool(hold)}

    def purge_expired(self, actor: str, role: str,
                      now: datetime | None = None, dry_run: bool = False) -> dict:
        now_dt = now or datetime.now(timezone.utc)
        with self.lock:
            rows = self.db.execute(
                "SELECT * FROM archive_blobs WHERE purged_at IS NULL AND legal_hold = 0"
            ).fetchall()
            expired = [row for row in rows if _parse_iso(row["retention_until"]) <= now_dt]
            if dry_run:
                return {
                    "purged": 0,
                    "would_purge": len(expired),
                    "shas": [row["sha256"] for row in expired],
                    "now": now_dt.isoformat(),
                    "dry_run": True,
                }
            purged = []
            for row in expired:
                path = Path(row["storage_path"])
                try:
                    path.unlink()
                except FileNotFoundError:
                    pass
                self.db.execute(
                    "UPDATE archive_blobs SET purged_at = ? WHERE sha256 = ?",
                    (now_dt.isoformat(), row["sha256"]))
                purged.append(row["sha256"])
            self.db.commit()
            if purged:
                self.audit.append(actor, role, "archive.purge", {
                    "count": len(purged), "shas": purged, "now": now_dt.isoformat()})
            return {"purged": len(purged), "shas": purged,
                    "now": now_dt.isoformat(), "dry_run": False}

    def request_purge(self, sha256: str, actor: str, role: str,
                      now: datetime | None = None) -> dict:
        now_dt = now or datetime.now(timezone.utc)
        with self.lock:
            row = self.db.execute(
                "SELECT * FROM archive_blobs WHERE sha256 = ?", (sha256,)).fetchone()
            if not row:
                raise NotFoundError(f"archive blob {sha256} not found")
            if row["purged_at"] is not None:
                return {"sha256": sha256, "purged": False, "note": "already purged"}
            if row["legal_hold"]:
                raise ConflictError("legal hold active; purge refused")
            if _parse_iso(row["retention_until"]) > now_dt:
                raise ConflictError(
                    f"retention period active until {row['retention_until']}; purge refused")
            path = Path(row["storage_path"])
            try:
                path.unlink()
            except FileNotFoundError:
                pass
            self.db.execute(
                "UPDATE archive_blobs SET purged_at = ? WHERE sha256 = ?",
                (now_dt.isoformat(), sha256))
            self.db.commit()
            self.audit.append(actor, role, "archive.purge", {
                "count": 1, "shas": [sha256], "now": now_dt.isoformat(), "manual": True})
            return {"sha256": sha256, "purged": True}

    def stats(self) -> dict:
        with self.lock:
            blobs = self.db.execute(
                "SELECT COUNT(*) AS total, "
                "SUM(CASE WHEN purged_at IS NULL THEN 1 ELSE 0 END) AS active, "
                "SUM(CASE WHEN legal_hold = 1 AND purged_at IS NULL THEN 1 ELSE 0 END) AS held, "
                "COALESCE(SUM(CASE WHEN purged_at IS NULL THEN size ELSE 0 END), 0) AS bytes "
                "FROM archive_blobs").fetchone()
            records = self.db.execute("SELECT COUNT(*) FROM archive_records").fetchone()[0]
            return {
                "blobs_total": int(blobs["total"] or 0),
                "blobs_active": int(blobs["active"] or 0),
                "blobs_held": int(blobs["held"] or 0),
                "active_bytes": int(blobs["bytes"] or 0),
                "records": int(records),
                "default_retention_days": self.default_retention_days,
            }
