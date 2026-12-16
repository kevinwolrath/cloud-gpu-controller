"""Budget authorisation: policy checks, fail-closed pricing, idempotent reservation."""

from __future__ import annotations

import hashlib
import json
import secrets
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass

from cloud_gpu_controller.db import Database
from cloud_gpu_controller.estimate import Estimate, estimate_job
from cloud_gpu_controller.ledger import Ledger
from cloud_gpu_controller.money import format_usd
from cloud_gpu_controller.policy import Policy
from cloud_gpu_controller.pricing import PriceBook
from cloud_gpu_controller.schema import JobSpec

APPROVAL_KINDS = ("persistent_storage", "persistent_model_cache")


class PolicyViolationError(RuntimeError):
    pass


class IdempotencyConflictError(RuntimeError):
    pass


@dataclass(frozen=True)
class Authorization:
    job_id: str
    idempotency_key: str
    project: str
    deadline_at: int
    created_at: int
    total_micros: int
    lines: dict[str, int]
    spec: JobSpec
    created: bool  # False when an earlier authorization was returned


def new_job_id() -> str:
    return "j" + secrets.token_hex(5)


def spec_hash(spec: JobSpec) -> str:
    return hashlib.sha256(spec.canonical_json().encode()).hexdigest()


class BudgetService:
    def __init__(self, db: Database, *, policy: Callable[[], Policy], prices: Callable[[], PriceBook],
                 clock: Callable[[], int]) -> None:
        self.db = db
        self.ledger = Ledger(db)
        self._policy = policy
        self._prices = prices
        self._clock = clock

    # ----------------------------------------------------------------- policy checks (pure)
    def check_policy(self, spec: JobSpec, policy: Policy, now: int) -> None:
        if spec.resources.gpu_count > policy.limits.max_gpus_per_job:
            raise PolicyViolationError(
                f"GPU count {spec.resources.gpu_count} exceeds policy max_gpus_per_job "
                f"{policy.limits.max_gpus_per_job}"
            )
        if spec.limits.max_runtime_minutes > policy.limits.max_runtime_minutes:
            raise PolicyViolationError(
                f"runtime {spec.limits.max_runtime_minutes} min exceeds policy max_runtime_minutes "
                f"{policy.limits.max_runtime_minutes}"
            )
        if spec.storage.persistent and not (
            policy.storage.allow_persistent_storage or self._approved(spec.project, "persistent_storage", now)
        ):
            raise PolicyViolationError("persistent cloud storage is disabled; an administrator approval is required")
        if spec.model_cache.persistent and not (
            policy.storage.allow_persistent_model_cache
            or self._approved(spec.project, "persistent_model_cache", now)
        ):
            raise PolicyViolationError("persistent model caching is disabled; an administrator approval is required")
        temp_gb = spec.resources.container_disk_gb + spec.resources.temp_volume_gb
        if spec.model_cache.download_gb > temp_gb:
            raise PolicyViolationError(
                f"model download {spec.model_cache.download_gb} GB does not fit temporary storage ({temp_gb} GB)"
            )

    def check_rates(self, spec: JobSpec, policy: Policy, estimate: Estimate) -> None:
        if estimate.hourly_rate_micros > policy.max_hourly_rate_micros:
            raise PolicyViolationError(
                f"hourly rate ${format_usd(estimate.hourly_rate_micros)} exceeds policy max "
                f"${policy.limits.max_hourly_rate_usd}"
            )
        if estimate.hourly_rate_micros > spec.max_hourly_rate_micros:
            raise PolicyViolationError(
                f"hourly rate ${format_usd(estimate.hourly_rate_micros)} exceeds the job's max_hourly_rate_usd"
            )
        if estimate.total_micros > spec.max_total_micros:
            raise PolicyViolationError(
                f"estimated total ${format_usd(estimate.total_micros)} exceeds limits.max_total_usd "
                f"${spec.limits.max_total_usd}"
            )

    def estimate(self, spec: JobSpec | dict) -> Estimate:
        spec = spec if isinstance(spec, JobSpec) else JobSpec.model_validate(spec)
        policy = self._policy()
        now = self._clock()
        self.check_policy(spec, policy, now)
        est = estimate_job(spec, policy, self._prices(), now)
        self.check_rates(spec, policy, est)
        return est

    # ----------------------------------------------------------------- authorisation
    def authorize(self, spec: JobSpec | dict, idempotency_key: str,
                  on_reserved: Callable[[sqlite3.Connection, Authorization], None] | None = None) -> Authorization:
        """Check policy and prices, then atomically record the authorization and reservation.

        ``on_reserved`` runs inside the same transaction (used to create the job row), so
        a crash can never leave a reservation without its job.
        """
        spec = spec if isinstance(spec, JobSpec) else JobSpec.model_validate(spec)
        if not idempotency_key or len(idempotency_key) > 200:
            raise ValueError("idempotency key must be 1-200 characters")
        digest = spec_hash(spec)
        existing = self.get_authorization(idempotency_key)
        if existing is not None:
            return self._check_same(existing, digest)

        policy = self._policy()
        now = self._clock()
        self.check_policy(spec, policy, now)
        est = estimate_job(spec, policy, self._prices(), now)
        self.check_rates(spec, policy, est)
        # The deadline window holds every phase except cleanup, so nothing a job does before
        # its deadline is outside the reservation; cleanup after it is priced separately.
        deadline = now + est.window_seconds
        job_id = new_job_id()
        try:
            with self.db.transaction() as conn:
                again = self._load(conn, idempotency_key)
                if again is not None:
                    return self._check_same(again, digest)
                self._check_concurrency(conn, spec, policy)
                conn.execute(
                    "INSERT INTO authorizations(idempotency_key, job_id, project, spec_hash, spec_json, deadline_at,"
                    " created_at, total_micros, model_cache_micros) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (idempotency_key, job_id, spec.project, digest, spec.canonical_json(), deadline, now,
                     est.total_micros, est.model_cache_micros),
                )
                self.ledger.reserve(
                    job_id=job_id, project=spec.project, lines=est.lines(),
                    global_limit_micros=policy.global_budget_micros,
                    project_limit_micros=policy.project_budget_micros(spec.project),
                )
                conn.execute(
                    "INSERT INTO audit_log(actor, action, detail) VALUES ('budget', 'reserve', ?)",
                    (f'{{"job_id": "{job_id}", "total_micros": {est.total_micros}}}',),
                )
                if on_reserved is not None:
                    created = self._load(conn, idempotency_key)
                    assert created is not None
                    on_reserved(conn, created)
        except sqlite3.IntegrityError:
            again = self.get_authorization(idempotency_key)
            if again is None:
                raise
            return self._check_same(again, digest)
        found = self.get_authorization(idempotency_key)
        assert found is not None
        return Authorization(**{**found.__dict__, "created": True})

    @staticmethod
    def _check_concurrency(conn: sqlite3.Connection, spec: JobSpec, policy: Policy) -> None:
        """Checked inside the reservation transaction, so two submissions cannot both pass."""
        limit = policy.limits.max_concurrent_gpus
        if limit is None:
            return
        in_use = 0
        for row in conn.execute("SELECT spec_json FROM jobs WHERE state IN "
                                "('RESERVED', 'PROVISIONING', 'RUNNING', 'COLLECTING', 'TERMINATING')"):
            in_use += int(json.loads(row["spec_json"])["resources"]["gpu_count"])
        if in_use + spec.resources.gpu_count > limit:
            raise PolicyViolationError(f"policy max_concurrent_gpus {limit} reached ({in_use} GPU(s) in use); "
                                       "submit again when a job has finished")

    def _check_same(self, auth: Authorization, digest: str) -> Authorization:
        if spec_hash(auth.spec) != digest:
            raise IdempotencyConflictError("idempotency key was already used for a different job spec")
        return auth

    def get_authorization(self, idempotency_key: str) -> Authorization | None:
        return self._load(self.db.conn, idempotency_key)

    def authorization_for_job(self, job_id: str) -> Authorization | None:
        row = self.db.conn.execute("SELECT idempotency_key FROM authorizations WHERE job_id = ?", (job_id,)).fetchone()
        return None if row is None else self._load(self.db.conn, row[0])

    def _load(self, conn: sqlite3.Connection, key: str) -> Authorization | None:
        row = conn.execute("SELECT * FROM authorizations WHERE idempotency_key = ?", (key,)).fetchone()
        if row is None:
            return None
        lines = {r["kind"]: r["amount_micros"] for r in conn.execute(
            "SELECT kind, amount_micros FROM reservation_lines WHERE job_id = ?", (row["job_id"],))}
        return Authorization(
            job_id=row["job_id"], idempotency_key=key, project=row["project"], deadline_at=row["deadline_at"],
            created_at=row["created_at"], total_micros=row["total_micros"], lines=lines,
            spec=JobSpec.model_validate_json(row["spec_json"]), created=False,
        )

    # ----------------------------------------------------------------- approvals (administrator only)
    def approve_exception(self, *, project: str, kind: str, approved_by: str, expires_at: int) -> int:
        if kind not in APPROVAL_KINDS:
            raise ValueError(f"unknown approval kind {kind!r}")
        now = self._clock()
        if expires_at <= now:
            raise ValueError("approval must expire in the future")
        with self.db.transaction() as conn:
            cur = conn.execute(
                "INSERT INTO approvals(project, kind, approved_by, created_at, expires_at) VALUES (?, ?, ?, ?, ?)",
                (project, kind, approved_by, now, expires_at),
            )
            conn.execute(
                "INSERT INTO audit_log(actor, action, detail) VALUES (?, 'approve_exception', ?)",
                (approved_by, f'{{"project": "{project}", "kind": "{kind}", "expires_at": {expires_at}}}'),
            )
            return int(cur.lastrowid or 0)

    def approvals(self) -> list[dict[str, object]]:
        return [dict(r) for r in self.db.conn.execute("SELECT * FROM approvals ORDER BY id")]

    def approval_active(self, project: str, kind: str) -> bool:
        """True while an unrevoked administrator approval of ``kind`` covers ``project``."""
        return self._approved(project, kind, self._clock())

    def _approved(self, project: str, kind: str, now: int) -> bool:
        row = self.db.conn.execute(
            "SELECT 1 FROM approvals WHERE project = ? AND kind = ? AND revoked = 0 AND expires_at > ? LIMIT 1",
            (project, kind, now),
        ).fetchone()
        return row is not None
