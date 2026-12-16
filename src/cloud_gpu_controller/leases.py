"""Durable leases in the controller database.

A lease names one holder until ``expires_at`` (wall-clock seconds). Only the holder
can renew it; anyone may take it over once it has expired. The supervisor takes the
``supervisor`` lease at the start of every round and re-checks it before every job, so a
supervisor that lost its lease (paused, partitioned, replaced) stops acting at once.
The controller writes a ``controller`` heartbeat so the supervisor can report when the
controller has stopped.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any

from cloud_gpu_controller.db import Database

SUPERVISOR = "supervisor"
CONTROLLER = "controller"


class LeaseStore:
    def __init__(self, db: Database, wall_clock: Callable[[], float] | None = None) -> None:
        self.db = db
        self.wall = wall_clock or time.time

    def acquire(self, name: str, holder: str, seconds: float) -> bool:
        """Take or renew the lease. Returns False if someone else holds an unexpired lease."""
        now = float(self.wall())
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM leases WHERE name = ?", (name,)).fetchone()
            if row is not None and row["holder"] != holder and row["expires_at"] > now:
                return False
            acquired = row["acquired_at"] if row is not None and row["holder"] == holder else now
            conn.execute(
                "INSERT INTO leases(name, holder, acquired_at, expires_at, heartbeat_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(name) DO UPDATE SET holder = excluded.holder, acquired_at = excluded.acquired_at, "
                "expires_at = excluded.expires_at, heartbeat_at = excluded.heartbeat_at",
                (name, holder, acquired, now + seconds, now),
            )
            if row is None or row["holder"] != holder:
                conn.execute("INSERT INTO audit_log(actor, action, detail) VALUES (?, 'lease_acquired', ?)",
                             (holder, f'{{"lease": "{name}"}}'))
        return True

    def heartbeat(self, name: str, holder: str, seconds: float) -> None:
        """Record liveness unconditionally (used for the controller, which is not fenced)."""
        now = float(self.wall())
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO leases(name, holder, acquired_at, expires_at, heartbeat_at) VALUES (?, ?, ?, ?, ?) "
                "ON CONFLICT(name) DO UPDATE SET holder = excluded.holder, expires_at = excluded.expires_at, "
                "heartbeat_at = excluded.heartbeat_at",
                (name, holder, now, now + seconds, now),
            )

    def release(self, name: str, holder: str) -> None:
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM leases WHERE name = ? AND holder = ?", (name, holder))

    def get(self, name: str) -> dict[str, Any] | None:
        row = self.db.conn.execute("SELECT * FROM leases WHERE name = ?", (name,)).fetchone()
        return None if row is None else dict(row)

    def holder(self, name: str) -> str | None:
        """The current holder, or None if nobody holds an unexpired lease."""
        row = self.get(name)
        if row is None or row["expires_at"] <= float(self.wall()):
            return None
        return str(row["holder"])
