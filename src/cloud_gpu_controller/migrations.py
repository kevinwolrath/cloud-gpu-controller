"""Numbered, additive schema migrations. Append only; never edit a released entry."""

from __future__ import annotations

MIGRATIONS: list[tuple[int, str, list[str]]] = [
    (
        1,
        "initial",
        [
            """CREATE TABLE settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )""",
            """CREATE TABLE audit_log (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                actor TEXT NOT NULL,
                action TEXT NOT NULL,
                detail TEXT NOT NULL DEFAULT '{}'
            )""",
        ],
    ),
    (
        2,
        "budget_ledger_and_auth",
        [
            """CREATE TABLE reservations (
                job_id TEXT PRIMARY KEY,
                project TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('held', 'settled')),
                total_micros INTEGER NOT NULL CHECK (total_micros >= 0),
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                settled_at TEXT
            )""",
            """CREATE TABLE reservation_lines (
                job_id TEXT NOT NULL REFERENCES reservations(job_id),
                kind TEXT NOT NULL,
                amount_micros INTEGER NOT NULL CHECK (amount_micros >= 0),
                PRIMARY KEY (job_id, kind)
            )""",
            """CREATE TABLE charge_statements (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT NOT NULL REFERENCES reservations(job_id),
                amount_micros INTEGER NOT NULL CHECK (amount_micros >= 0),
                final INTEGER NOT NULL CHECK (final IN (0, 1)),
                source TEXT NOT NULL,
                at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now'))
            )""",
            "CREATE INDEX charge_statements_job ON charge_statements(job_id, id)",
            """CREATE TABLE authorizations (
                idempotency_key TEXT PRIMARY KEY,
                job_id TEXT NOT NULL UNIQUE,
                project TEXT NOT NULL,
                spec_hash TEXT NOT NULL,
                spec_json TEXT NOT NULL,
                deadline_at INTEGER NOT NULL,
                created_at INTEGER NOT NULL,
                total_micros INTEGER NOT NULL
            )""",
            """CREATE TABLE approvals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                project TEXT NOT NULL,
                kind TEXT NOT NULL CHECK (kind IN ('persistent_storage', 'persistent_model_cache')),
                approved_by TEXT NOT NULL,
                created_at INTEGER NOT NULL,
                expires_at INTEGER NOT NULL,
                revoked INTEGER NOT NULL DEFAULT 0
            )""",
            """CREATE TABLE principals (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                role TEXT NOT NULL CHECK (role IN ('admin', 'agent')),
                projects TEXT NOT NULL,
                token_hash TEXT NOT NULL UNIQUE,
                created_at TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%fZ','now')),
                revoked INTEGER NOT NULL DEFAULT 0
            )""",
        ],
    ),
]
