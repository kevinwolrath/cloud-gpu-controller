"""Emergency stop: one durable switch in the controller database.

While it is set, new submissions are refused, no job is provisioned, and the controller
and the supervisor terminate every *managed* resource (by ownership prefix). Resources
this installation does not own are never touched. It can be set by an administrator
through the service, or locally on the supervisor host when the service is down.
"""

from __future__ import annotations

import json

from cloud_gpu_controller.db import Database

KEY = "emergency_stop"


class EmergencyStopError(RuntimeError):
    """Raised for requests that would provision while the emergency stop is active."""


def emergency_stop_reason(db: Database) -> str | None:
    row = db.conn.execute("SELECT value FROM settings WHERE key = ?", (KEY,)).fetchone()
    return None if row is None or row[0] == "" else str(row[0])


def set_emergency_stop(db: Database, reason: str, *, actor: str) -> None:
    reason = reason.strip()
    if not reason:
        raise ValueError("an emergency stop needs a reason")
    with db.transaction() as conn:
        conn.execute("INSERT INTO settings(key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = "
                     "excluded.value", (KEY, reason))
        conn.execute("INSERT INTO audit_log(actor, action, detail) VALUES (?, 'emergency_stop_set', ?)",
                     (actor, json.dumps({"reason": reason})))


def clear_emergency_stop(db: Database, *, actor: str) -> None:
    with db.transaction() as conn:
        conn.execute("DELETE FROM settings WHERE key = ?", (KEY,))
        conn.execute("INSERT INTO audit_log(actor, action, detail) VALUES (?, 'emergency_stop_cleared', '{}')",
                     (actor,))
