"""Alerts for conditions an administrator must act on (for example unconfirmed termination).

Alerts are written to the controller database *and* appended to a JSON-lines file, so a
log shipper or a cron job can forward them without database access.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from cloud_gpu_controller.db import Database


class AlertSink:
    def __init__(self, db: Database, path: Path) -> None:
        self.db = db
        self.path = path

    def emit(self, severity: str, message: str, detail: dict[str, Any], *, at: int) -> None:
        record = {"at": at, "severity": severity, "message": message, "detail": detail}
        with self.db.transaction() as conn:
            conn.execute("INSERT INTO alerts(at, severity, message, detail) VALUES (?, ?, ?, ?)",
                         (at, severity, message, json.dumps(detail, sort_keys=True)))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with open(self.path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(record, sort_keys=True) + "\n")

    def list(self, *, unacknowledged_only: bool = False) -> list[dict[str, Any]]:
        sql = "SELECT * FROM alerts" + (" WHERE acknowledged = 0" if unacknowledged_only else "") + " ORDER BY id"
        return [dict(r) for r in self.db.conn.execute(sql)]
