"""Facade wiring the central control plane modules to one SQLite database."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path

from .archive import Archive
from .audit import AuditChain
from .config_service import ConfigService
from .monitoring import Monitoring
from .registry import ModelRegistry


class CentralService:
    def __init__(self, db_path: str | Path, archive_dir: str | Path | None = None,
                 signing_key: str = "central-dev-key",
                 default_retention_days: int = 365) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(self.db_path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        schema = (Path(__file__).parent / "schema.sql").read_text(encoding="utf-8")
        self.db.executescript(schema)
        self.db.commit()
        self.signing_key = signing_key
        if archive_dir is None:
            archive_dir = self.db_path.parent / "archive"
        self.audit = AuditChain(self.db, self.lock)
        self.registry = ModelRegistry(self.db, self.lock, self.audit, signing_key)
        self.config = ConfigService(self.db, self.lock, self.audit, signing_key)
        self.archive = Archive(self.db, self.lock, Path(archive_dir), self.audit,
                               default_retention_days)
        self.monitoring = Monitoring(self.db, self.lock)

    def close(self) -> None:
        with self.lock:
            self.db.close()
