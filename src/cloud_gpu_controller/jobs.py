"""Durable job records: submit, status, logs, cancel and input staging."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from cloud_gpu_controller.budget import Authorization, BudgetService
from cloud_gpu_controller.db import Database
from cloud_gpu_controller.lifecycle import FINAL_STATES, JobState
from cloud_gpu_controller.paths import atomic_write, safe_join
from cloud_gpu_controller.schema import JobSpec


class JobError(RuntimeError):
    pass


class JobNotFoundError(JobError):
    pass


@dataclass(frozen=True)
class JobRecord:
    job_id: str
    idempotency_key: str
    project: str
    name: str
    state: str
    outcome: str
    deadline_at: int
    created_at: int
    updated_at: int
    provider_id: str | None
    resource_name: str | None
    exit_code: int | None
    cancel_requested: bool
    terminate_failures: int
    terminated_at: int | None
    charged_micros: int | None
    missing_outputs: list[str]
    collected_outputs: list[str]
    error: str | None
    create_requested_at: int | None = None
    create_attempts: int = 0
    workload_started: bool = False

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @staticmethod
    def from_row(row: sqlite3.Row) -> JobRecord:
        return JobRecord(
            job_id=row["job_id"], idempotency_key=row["idempotency_key"], project=row["project"],
            name=row["name"], state=row["state"], outcome=row["outcome"], deadline_at=row["deadline_at"],
            created_at=row["created_at"], updated_at=row["updated_at"], provider_id=row["provider_id"],
            resource_name=row["resource_name"], exit_code=row["exit_code"],
            cancel_requested=bool(row["cancel_requested"]), terminate_failures=row["terminate_failures"],
            terminated_at=row["terminated_at"], charged_micros=row["charged_micros"],
            missing_outputs=json.loads(row["missing_outputs"]), collected_outputs=json.loads(row["collected_outputs"]),
            error=row["error"], create_requested_at=row["create_requested_at"],
            create_attempts=row["create_attempts"], workload_started=bool(row["workload_started"]),
        )


def add_event(conn: sqlite3.Connection, job_id: str, at: int, kind: str, message: str = "",
              state: str | None = None) -> None:
    conn.execute("INSERT INTO job_events(job_id, at, kind, state, message) VALUES (?, ?, ?, ?, ?)",
                 (job_id, at, kind, state, message))


class JobService:
    def __init__(self, db: Database, budget: BudgetService, artifacts_root: Path, clock: Callable[[], int],
                 workload_channel: Callable[[], bool] | None = None) -> None:
        self.workload_channel = workload_channel or (lambda: True)
        self.db = db
        self.budget = budget
        self.artifacts_root = artifacts_root
        self.clock = clock

    # ----------------------------------------------------------------- submit
    def submit(self, spec: JobSpec | dict, idempotency_key: str) -> JobRecord:
        spec = spec if isinstance(spec, JobSpec) else JobSpec.model_validate(spec)
        from cloud_gpu_controller.emergency import EmergencyStopError, emergency_stop_reason

        stopped = emergency_stop_reason(self.db)
        if stopped is not None:
            raise EmergencyStopError(f"emergency stop is active ({stopped}); no new jobs are accepted")
        if not self.workload_channel():
            from cloud_gpu_controller.budget import PolicyViolationError

            raise PolicyViolationError("the configured provider cannot transfer job files (no workload channel); "
                                       "refusing before anything is reserved or provisioned")

        def create_job(conn: sqlite3.Connection, auth: Authorization) -> None:
            self._insert(conn, auth)

        auth = self.budget.authorize(spec, idempotency_key, on_reserved=create_job)
        if self._row(auth.job_id) is None:  # authorization from before the job existed
            with self.db.transaction() as conn:
                self._insert(conn, auth)
        return self.get(auth.job_id)

    def _insert(self, conn: sqlite3.Connection, auth: Authorization) -> None:
        cur = conn.execute(
            "INSERT OR IGNORE INTO jobs(job_id, idempotency_key, project, name, spec_json, state, deadline_at,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (auth.job_id, auth.idempotency_key, auth.project, auth.spec.name, auth.spec.canonical_json(),
             JobState.RESERVED.value, auth.deadline_at, auth.created_at, auth.created_at),
        )
        if cur.rowcount:
            add_event(conn, auth.job_id, auth.created_at, "transition",
                      f"reserved ${auth.total_micros / 1e6:.6f}; deadline {auth.deadline_at}", JobState.RESERVED)

    # ----------------------------------------------------------------- reads
    def _row(self, job_id: str) -> sqlite3.Row | None:
        return self.db.conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()

    def get(self, job_id: str) -> JobRecord:
        row = self._row(job_id)
        if row is None:
            raise JobNotFoundError(job_id)
        return JobRecord.from_row(row)

    def spec(self, job_id: str) -> JobSpec:
        row = self._row(job_id)
        if row is None:
            raise JobNotFoundError(job_id)
        return JobSpec.model_validate_json(row["spec_json"])

    def list(self, projects: list[str] | None = None, active_only: bool = False) -> list[JobRecord]:
        rows = self.db.conn.execute("SELECT * FROM jobs ORDER BY created_at, job_id").fetchall()
        records = [JobRecord.from_row(r) for r in rows]
        if projects is not None and "*" not in projects:
            records = [r for r in records if r.project in projects]
        if active_only:
            records = [r for r in records if r.state not in FINAL_STATES]
        return records

    def logs(self, job_id: str) -> list[dict[str, Any]]:
        """State transitions, one per durable transition."""
        return [dict(r) for r in self.db.conn.execute(
            "SELECT at, state, message FROM job_events WHERE job_id = ? AND kind = 'transition' ORDER BY id",
            (job_id,))]

    def events(self, job_id: str) -> list[dict[str, Any]]:
        """Every event: transitions plus informational, warning and error messages."""
        return [dict(r) for r in self.db.conn.execute(
            "SELECT at, kind, state, message FROM job_events WHERE job_id = ? ORDER BY id", (job_id,))]

    # ----------------------------------------------------------------- control
    def cancel(self, job_id: str) -> JobRecord:
        with self.db.transaction() as conn:
            row = conn.execute("SELECT state, cancel_requested FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            if row is None:
                raise JobNotFoundError(job_id)
            if row["state"] not in FINAL_STATES and not row["cancel_requested"]:
                conn.execute("UPDATE jobs SET cancel_requested = 1 WHERE job_id = ?", (job_id,))
                add_event(conn, job_id, self.clock(), "info", "cancellation requested")
        return self.get(job_id)

    # ----------------------------------------------------------------- artifacts
    def manifest(self, job_id: str) -> dict[str, Any]:
        """Inputs (declared, hash-checked), verified outputs and checkpoints, and cache accounting."""
        job = self.get(job_id)
        spec = self.spec(job_id)

        def done(kind: str) -> list[dict[str, Any]]:
            return [dict(r) for r in self.db.conn.execute(
                "SELECT path, expected_sha256 AS sha256, size FROM transfers WHERE job_id = ? AND kind = ? "
                "AND status = 'complete' ORDER BY path", (job_id, kind))]

        auth = self.db.conn.execute("SELECT model_cache_micros FROM authorizations WHERE job_id = ?",
                                    (job_id,)).fetchone()
        return {
            "job_id": job_id, "state": job.state, "outcome": job.outcome, "image": spec.image,
            "inputs": [{"path": i.path, "sha256": i.sha256, "size": i.size_bytes} for i in spec.inputs],
            "outputs": done("output"),
            "checkpoints": done("checkpoint"),
            "missing": job.missing_outputs,
            "model_cache": {"download_gb": str(spec.model_cache.download_gb),
                            "persistent": spec.model_cache.persistent,
                            "estimated_micros": int(auth["model_cache_micros"]) if auth is not None else 0},
        }

    def write_manifest(self, job_id: str) -> dict[str, Any]:
        data = self.manifest(job_id)
        atomic_write(self.job_dir(job_id) / "manifest.json",
                     (json.dumps(data, indent=2, sort_keys=True) + "\n").encode())
        return data

    def job_dir(self, job_id: str) -> Path:
        return self.artifacts_root / job_id

    def input_path(self, job_id: str, rel: str) -> Path:
        return safe_join(self.job_dir(job_id) / "inputs", rel)

    def output_path(self, job_id: str, rel: str) -> Path:
        return safe_join(self.job_dir(job_id) / "outputs", rel)

    def stage_input(self, job_id: str, rel: str, data: bytes) -> None:
        spec = self.spec(job_id)
        declared = {i.path: i for i in spec.inputs}
        if rel not in declared:
            raise JobError(f"{rel!r} is not a declared input of job {job_id}")
        item = declared[rel]
        if len(data) != item.size_bytes or hashlib.sha256(data).hexdigest() != item.sha256:
            raise JobError(f"input {rel!r} does not match its declared size and sha256")
        if self.get(job_id).state != JobState.RESERVED:
            staged = self.db.conn.execute("SELECT sha256 FROM job_inputs WHERE job_id = ? AND path = ?",
                                          (job_id, rel)).fetchone()
            if staged is not None and staged["sha256"] == item.sha256:
                return  # a retried upload of the file already staged: nothing to do
            raise JobError("inputs can only be staged before provisioning")
        atomic_write(self.input_path(job_id, rel), data)
        with self.db.transaction() as conn:
            conn.execute("INSERT OR REPLACE INTO job_inputs(job_id, path, sha256, size, staged_at) VALUES (?,?,?,?,?)",
                         (job_id, rel, item.sha256, item.size_bytes, self.clock()))

    def missing_inputs(self, job_id: str) -> list[str]:
        spec = self.spec(job_id)
        staged = {r["path"]: r["sha256"] for r in self.db.conn.execute(
            "SELECT path, sha256 FROM job_inputs WHERE job_id = ?", (job_id,))}
        missing = []
        for item in spec.inputs:
            path = self.input_path(job_id, item.path)
            if staged.get(item.path) != item.sha256 or not path.is_file() or \
                    hashlib.sha256(path.read_bytes()).hexdigest() != item.sha256:
                missing.append(item.path)
        return missing
