"""Transactional integer-money ledger.

Exposure of a job is what it could still cost:

* while its reservation is ``held``: ``max(reserved total, latest provider statement)``
* once ``settled``: the final provider statement.

A reservation is only accepted if, inside one ``BEGIN IMMEDIATE`` transaction, the new
total plus the existing exposure stays within both the project and the global limit.
A reservation can only be settled after a *final* charge statement is recorded.
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from cloud_gpu_controller.db import Database


class LedgerError(RuntimeError):
    pass


class BudgetExceededError(LedgerError):
    pass


@dataclass(frozen=True)
class Reservation:
    job_id: str
    project: str
    status: str
    total_micros: int
    lines: dict[str, int]
    latest_charge_micros: int | None
    charge_final: bool


_LATEST = (
    "SELECT c.job_id, c.amount_micros, c.final FROM charge_statements c "
    "JOIN (SELECT job_id, MAX(id) AS id FROM charge_statements GROUP BY job_id) m ON m.id = c.id"
)

_EXPOSURE = (
    "SELECT COALESCE(SUM(CASE WHEN r.status = 'held' THEN MAX(r.total_micros, COALESCE(l.amount_micros, 0)) "
    "ELSE COALESCE(l.amount_micros, 0) END), 0) FROM reservations r "
    f"LEFT JOIN ({_LATEST}) l ON l.job_id = r.job_id"
)


class Ledger:
    def __init__(self, db: Database) -> None:
        self.db = db

    # ----------------------------------------------------------------- reads
    def exposure(self, project: str | None = None, conn: sqlite3.Connection | None = None) -> int:
        c = conn or self.db.conn
        if project is None:
            return int(c.execute(_EXPOSURE).fetchone()[0])
        return int(c.execute(_EXPOSURE + " WHERE r.project = ?", (project,)).fetchone()[0])

    def reservation(self, job_id: str) -> Reservation:
        found = self._get(self.db.conn, job_id)
        if found is None:
            raise LedgerError(f"no reservation for job {job_id}")
        return found

    def reservations(self) -> list[Reservation]:
        rows = self.db.conn.execute("SELECT job_id FROM reservations ORDER BY created_at, job_id").fetchall()
        return [r for r in (self._get(self.db.conn, row[0]) for row in rows) if r is not None]

    def _get(self, conn: sqlite3.Connection, job_id: str) -> Reservation | None:
        row = conn.execute("SELECT * FROM reservations WHERE job_id = ?", (job_id,)).fetchone()
        if row is None:
            return None
        lines = {r["kind"]: r["amount_micros"] for r in conn.execute(
            "SELECT kind, amount_micros FROM reservation_lines WHERE job_id = ?", (job_id,))}
        charge = conn.execute(
            "SELECT amount_micros, final FROM charge_statements WHERE job_id = ? ORDER BY id DESC LIMIT 1",
            (job_id,),
        ).fetchone()
        return Reservation(
            job_id=row["job_id"], project=row["project"], status=row["status"],
            total_micros=row["total_micros"], lines=lines,
            latest_charge_micros=None if charge is None else charge["amount_micros"],
            charge_final=bool(charge and charge["final"]),
        )

    # ----------------------------------------------------------------- writes
    def reserve(self, *, job_id: str, project: str, lines: dict[str, int], global_limit_micros: int,
                project_limit_micros: int | None) -> Reservation:
        if not lines or any(v < 0 for v in lines.values()):
            raise LedgerError("reservation lines must be non-negative")
        total = sum(lines.values())
        with self.db.transaction() as conn:
            existing = self._get(conn, job_id)
            if existing is not None:
                if existing.lines != lines or existing.project != project:
                    raise LedgerError(f"job {job_id} already holds a different reservation")
                return existing
            if project_limit_micros is None:
                raise BudgetExceededError(f"project {project!r} has no budget in the policy")
            project_now = self.exposure(project, conn)
            if project_now + total > project_limit_micros:
                raise BudgetExceededError(
                    f"project {project!r} budget exceeded: {project_now} + {total} > {project_limit_micros} micros"
                )
            global_now = self.exposure(None, conn)
            if global_now + total > global_limit_micros:
                raise BudgetExceededError(
                    f"global budget exceeded: {global_now} + {total} > {global_limit_micros} micros"
                )
            conn.execute(
                "INSERT INTO reservations(job_id, project, status, total_micros) VALUES (?, ?, 'held', ?)",
                (job_id, project, total),
            )
            conn.executemany(
                "INSERT INTO reservation_lines(job_id, kind, amount_micros) VALUES (?, ?, ?)",
                [(job_id, kind, amount) for kind, amount in sorted(lines.items())],
            )
            created = self._get(conn, job_id)
        assert created is not None
        return created

    def record_charge(self, job_id: str, amount_micros: int, *, final: bool, source: str) -> None:
        """Record the provider's current cumulative charge for the job."""
        if amount_micros < 0:
            raise LedgerError("charges cannot be negative")
        with self.db.transaction() as conn:
            res = self._get(conn, job_id)
            if res is None:
                raise LedgerError(f"no reservation for job {job_id}")
            if res.charge_final:
                if final and res.latest_charge_micros == amount_micros:
                    return  # idempotent repeat
                raise LedgerError(f"job {job_id} already has a final charge statement")
            conn.execute(
                "INSERT INTO charge_statements(job_id, amount_micros, final, source) VALUES (?, ?, ?, ?)",
                (job_id, amount_micros, int(final), source),
            )

    def settle(self, job_id: str) -> int:
        """Release the unused part of a reservation. Requires a final charge statement."""
        with self.db.transaction() as conn:
            res = self._get(conn, job_id)
            if res is None:
                raise LedgerError(f"no reservation for job {job_id}")
            if res.status == "settled":
                return res.latest_charge_micros or 0
            if not res.charge_final:
                raise LedgerError(f"job {job_id} has no final charge statement; reservation stays held")
            conn.execute(
                "UPDATE reservations SET status = 'settled', settled_at = strftime('%Y-%m-%dT%H:%M:%fZ','now') "
                "WHERE job_id = ?",
                (job_id,),
            )
            return res.latest_charge_micros or 0
