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
    (
        3,
        "jobs",
        [
            """CREATE TABLE jobs (
                job_id TEXT PRIMARY KEY,
                idempotency_key TEXT NOT NULL UNIQUE,
                project TEXT NOT NULL,
                name TEXT NOT NULL,
                spec_json TEXT NOT NULL,
                state TEXT NOT NULL,
                outcome TEXT NOT NULL DEFAULT 'pending',
                deadline_at INTEGER NOT NULL,
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                create_attempts INTEGER NOT NULL DEFAULT 0,
                create_requested_at INTEGER,
                resource_name TEXT,
                provider_id TEXT,
                volume_name TEXT,
                volume_id TEXT,
                workload_started INTEGER NOT NULL DEFAULT 0,
                exit_code INTEGER,
                cancel_requested INTEGER NOT NULL DEFAULT 0,
                terminate_failures INTEGER NOT NULL DEFAULT 0,
                terminated_at INTEGER,
                charged_micros INTEGER,
                missing_outputs TEXT NOT NULL DEFAULT '[]',
                collected_outputs TEXT NOT NULL DEFAULT '[]',
                error TEXT
            )""",
            "CREATE INDEX jobs_state ON jobs(state)",
            """CREATE TABLE job_events (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                job_id TEXT NOT NULL REFERENCES jobs(job_id),
                at INTEGER NOT NULL,
                kind TEXT NOT NULL CHECK (kind IN ('transition', 'info', 'warning', 'error')),
                state TEXT,
                message TEXT NOT NULL DEFAULT ''
            )""",
            "CREATE INDEX job_events_job ON job_events(job_id, id)",
            """CREATE TABLE job_resources (
                provider_id TEXT PRIMARY KEY,
                job_id TEXT NOT NULL REFERENCES jobs(job_id),
                kind TEXT NOT NULL,
                name TEXT NOT NULL,
                first_seen_at INTEGER NOT NULL,
                gone_at INTEGER,
                retained INTEGER NOT NULL DEFAULT 0,
                billed_micros INTEGER NOT NULL DEFAULT 0,
                billing_final INTEGER NOT NULL DEFAULT 0
            )""",
            "CREATE INDEX job_resources_job ON job_resources(job_id)",
            """CREATE TABLE job_inputs (
                job_id TEXT NOT NULL REFERENCES jobs(job_id),
                path TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                size INTEGER NOT NULL,
                staged_at INTEGER NOT NULL,
                PRIMARY KEY (job_id, path)
            )""",
        ],
    ),
    (
        4,
        "alerts",
        [
            """CREATE TABLE alerts (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                at INTEGER NOT NULL,
                severity TEXT NOT NULL,
                message TEXT NOT NULL,
                detail TEXT NOT NULL DEFAULT '{}',
                acknowledged INTEGER NOT NULL DEFAULT 0
            )""",
        ],
    ),
    (
        5,
        "supervisor_leases_and_orphans",
        [
            """CREATE TABLE leases (
                name TEXT PRIMARY KEY,
                holder TEXT NOT NULL,
                acquired_at REAL NOT NULL,
                expires_at REAL NOT NULL,
                heartbeat_at REAL NOT NULL
            )""",
            """CREATE TABLE orphans (
                provider_id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                name TEXT NOT NULL,
                job_id TEXT,
                reason TEXT NOT NULL,
                first_seen_at INTEGER NOT NULL,
                attempts INTEGER NOT NULL DEFAULT 0,
                alerted INTEGER NOT NULL DEFAULT 0,
                terminated_at INTEGER,
                gone_at INTEGER
            )""",
        ],
    ),
    (
        6,
        "artifact_transfers",
        [
            """CREATE TABLE transfers (
                job_id TEXT NOT NULL REFERENCES jobs(job_id),
                path TEXT NOT NULL,
                kind TEXT NOT NULL,
                expected_sha256 TEXT NOT NULL,
                size INTEGER NOT NULL,
                offset INTEGER NOT NULL DEFAULT 0,
                attempts INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'pending',
                reason TEXT,
                updated_at INTEGER NOT NULL,
                PRIMARY KEY (job_id, path)
            )""",
            "ALTER TABLE jobs ADD COLUMN last_checkpoint_at INTEGER",
            "ALTER TABLE authorizations ADD COLUMN model_cache_micros INTEGER NOT NULL DEFAULT 0",
        ],
    ),
    (
        7,
        "remote_execution",
        [
            # When the job entered PROVISIONING: the startup timeout counts from here.
            "ALTER TABLE jobs ADD COLUMN provisioning_started_at INTEGER",
            # Resumable, verified input uploads to the instance (one row per input file).
            """CREATE TABLE uploads (
                job_id TEXT NOT NULL REFERENCES jobs(job_id),
                path TEXT NOT NULL,
                sha256 TEXT NOT NULL,
                size INTEGER NOT NULL,
                offset INTEGER NOT NULL DEFAULT 0,
                attempts INTEGER NOT NULL DEFAULT 0,
                status TEXT NOT NULL DEFAULT 'pending',
                reason TEXT,
                updated_at INTEGER NOT NULL,
                PRIMARY KEY (job_id, path)
            )""",
            # Independent watchdog (its own database): jobs registered by the controller.
            """CREATE TABLE watchdog_jobs (
                job_id TEXT PRIMARY KEY,
                deadline_at INTEGER NOT NULL,
                registered_at INTEGER NOT NULL,
                released_at INTEGER,
                retain_volumes INTEGER NOT NULL DEFAULT 0
            )""",
        ],
    ),
]
