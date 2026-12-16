"""Clocks. Production uses wall time; the simulator uses a persisted virtual clock that
several processes (controller, supervisor, tests) can share."""

from __future__ import annotations

import time
from pathlib import Path

from cloud_gpu_controller.db import Database


class SystemClock:
    def now(self) -> int:
        return int(time.time())


class VirtualClock:
    """A clock stored in a SQLite file. ``advance`` is visible to every process using it."""

    def __init__(self, path: str | Path, *, start: int | None = None) -> None:
        self.db = Database(path)
        with self.db.transaction() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS virtual_clock (id INTEGER PRIMARY KEY CHECK (id = 1), "
                         "now INTEGER NOT NULL)")
            conn.execute("INSERT OR IGNORE INTO virtual_clock(id, now) VALUES (1, ?)",
                         (int(start if start is not None else time.time()),))

    def now(self) -> int:
        return int(self.db.conn.execute("SELECT now FROM virtual_clock WHERE id = 1").fetchone()[0])

    def advance(self, seconds: int) -> int:
        if seconds < 0:
            raise ValueError("virtual time cannot go backwards")
        with self.db.transaction() as conn:
            conn.execute("UPDATE virtual_clock SET now = now + ? WHERE id = 1", (int(seconds),))
        return self.now()

    def set(self, value: int) -> None:
        with self.db.transaction() as conn:
            current = conn.execute("SELECT now FROM virtual_clock WHERE id = 1").fetchone()[0]
            if value < current:
                raise ValueError("virtual time cannot go backwards")
            conn.execute("UPDATE virtual_clock SET now = ? WHERE id = 1", (int(value),))
