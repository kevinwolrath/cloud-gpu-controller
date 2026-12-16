"""Clocks. Production uses wall time; the simulator uses a persisted virtual clock that
several processes (controller, supervisor, tests) can share."""

from __future__ import annotations

import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from cloud_gpu_controller.db import Database


class SystemClock:
    def now(self) -> int:
        return int(time.time())


class VirtualClock:
    """A clock stored in a SQLite file. ``advance`` is visible to every process using it.

    With a ``time_scale`` above zero, the clock also runs on its own at ``time_scale``
    virtual seconds per wall-clock second. The rate is anchored to wall time in the file,
    so every process (controller, supervisor, CLI) reads the same time without any of them
    having to tick it. ``time_scale=0`` keeps a manual clock; ``None`` leaves the stored
    mode unchanged."""

    def __init__(self, path: str | Path, *, start: int | None = None, time_scale: int | None = None,
                 wall: Callable[[], float] = time.time) -> None:
        self.db = Database(path)
        self._wall = wall
        with self.db.transaction() as conn:
            conn.execute("CREATE TABLE IF NOT EXISTS virtual_clock (id INTEGER PRIMARY KEY CHECK (id = 1), "
                         "now INTEGER NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS virtual_clock_rate (id INTEGER PRIMARY KEY CHECK (id = 1), "
                         "scale INTEGER NOT NULL, anchor_wall REAL NOT NULL)")
            conn.execute("INSERT OR IGNORE INTO virtual_clock(id, now) VALUES (1, ?)",
                         (int(start if start is not None else time.time()),))
            if time_scale is not None:
                if time_scale < 0:
                    raise ValueError("time_scale cannot be negative")
                rate = conn.execute("SELECT scale FROM virtual_clock_rate WHERE id = 1").fetchone()
                if (rate[0] if rate else 0) != time_scale:
                    self._fold(conn)
                    conn.execute("DELETE FROM virtual_clock_rate")
                    if time_scale > 0:
                        conn.execute("INSERT INTO virtual_clock_rate(id, scale, anchor_wall) VALUES (1, ?, ?)",
                                     (int(time_scale), self._wall()))

    def _read(self, conn: Any) -> int:
        stored = int(conn.execute("SELECT now FROM virtual_clock WHERE id = 1").fetchone()[0])
        rate = conn.execute("SELECT scale, anchor_wall FROM virtual_clock_rate WHERE id = 1").fetchone()
        if not rate:
            return stored
        return stored + max(0, int((self._wall() - rate[1]) * rate[0]))

    def _fold(self, conn: Any) -> int:
        """Store the running time and re-anchor, so later writes start from it."""
        current = self._read(conn)
        conn.execute("UPDATE virtual_clock SET now = ? WHERE id = 1", (current,))
        conn.execute("UPDATE virtual_clock_rate SET anchor_wall = ? WHERE id = 1", (self._wall(),))
        return current

    @property
    def time_scale(self) -> int:
        rate = self.db.conn.execute("SELECT scale FROM virtual_clock_rate WHERE id = 1").fetchone()
        return int(rate[0]) if rate else 0

    def now(self) -> int:
        return self._read(self.db.conn)

    def advance(self, seconds: int) -> int:
        if seconds < 0:
            raise ValueError("virtual time cannot go backwards")
        with self.db.transaction() as conn:
            current = self._fold(conn)
            conn.execute("UPDATE virtual_clock SET now = ? WHERE id = 1", (current + int(seconds),))
        return self.now()

    def set(self, value: int) -> None:
        with self.db.transaction() as conn:
            current = self._fold(conn)
            if value < current:
                raise ValueError("virtual time cannot go backwards")
            conn.execute("UPDATE virtual_clock SET now = ? WHERE id = 1", (int(value),))
