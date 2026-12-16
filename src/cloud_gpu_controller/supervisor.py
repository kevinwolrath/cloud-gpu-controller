"""Supervisor: enforces deadlines and cleans up, independently of the agent and the controller.

The supervisor is a separate process (``cgc supervisor run``) meant for an always-on
host. It needs no service token and never calls the controller's HTTP API. It reads the
controller database and talks to the provider with its own *restricted* credential,
which can list, terminate, delete and read billing but cannot create anything. So
nothing the supervisor does can ever duplicate a resource.

Each round, while it holds the ``supervisor`` lease, the supervisor:

1. moves every overdue, cancelled or emergency-stopped job to TERMINATING (or straight
   to TERMINATED if nothing was provisioned yet), without any provider call;
2. tears down TERMINATING jobs and reconciles TERMINATED ones with the same code the
   controller uses (transitions are conditional, so the two never double-apply a step);
3. deletes approved persistent volumes whose approval has expired;
4. sweeps for orphans: resources carrying this installation's ownership prefix whose job
   is unknown (after ``orphan_grace_seconds``) or already reconciled. Under an
   emergency stop there is no grace. Resources without the prefix, or with another
   installation's prefix, are never touched.

Termination that the provider does not confirm is retried every round. After
``termination_retry_limit`` failed rounds a critical alert is raised, and the job's
reservation stays held until the provider confirms.
"""

from __future__ import annotations

import json
import os
import socket
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cloud_gpu_controller.alerts import AlertSink
from cloud_gpu_controller.budget import BudgetService
from cloud_gpu_controller.config import ControllerConfig, load_config, resolve
from cloud_gpu_controller.db import Database, open_database
from cloud_gpu_controller.emergency import emergency_stop_reason
from cloud_gpu_controller.jobs import JobRecord, JobService, add_event
from cloud_gpu_controller.leases import CONTROLLER, SUPERVISOR, LeaseStore
from cloud_gpu_controller.lifecycle import JobState
from cloud_gpu_controller.policy import PolicyStore
from cloud_gpu_controller.pricing import PriceBook
from cloud_gpu_controller.providers.base import (
    PricingError,
    Provider,
    ProviderError,
    ProviderResource,
    ResourceKind,
    ResourceStatus,
)
from cloud_gpu_controller.scheduler import Scheduler

ENFORCEABLE = (JobState.RESERVED, JobState.PROVISIONING, JobState.RUNNING, JobState.COLLECTING)
SETTLED = (JobState.RECONCILED, JobState.REJECTED)  # TERMINATED jobs still remove their own stragglers


@dataclass
class SweepReport:
    holder: str
    at: int
    emergency_stop: str | None
    stopped: list[str] = field(default_factory=list)
    torn_down: list[str] = field(default_factory=list)
    reconciled: list[str] = field(default_factory=list)
    orphans_terminated: list[str] = field(default_factory=list)
    retained_deleted: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return dict(self.__dict__)


def job_id_from_name(name: str, install_id: str) -> str | None:
    """``cgc-<install>-<job>-<suffix>`` -> ``<job>`` for this installation, else None."""
    prefix = f"cgc-{install_id}-"
    if not name.startswith(prefix):
        return None
    rest = name[len(prefix):]
    job_id, sep, suffix = rest.rpartition("-")
    return job_id if sep and job_id and suffix else None


class Supervisor:
    def __init__(self, *, db: Database, provider: Provider, jobs: JobService, scheduler: Scheduler,
                 leases: LeaseStore, holder: str, install_id: str, clock: Callable[[], int],
                 alert: Callable[[str, str, dict[str, Any]], None], lease_seconds: float,
                 termination_retry_limit: int, orphan_grace_seconds: int,
                 retention_allowed: Callable[[str], bool]) -> None:
        self.db = db
        self.provider = provider
        self.jobs = jobs
        self.scheduler = scheduler
        self.leases = leases
        self.holder = holder
        self.install_id = install_id
        self.clock = clock
        self.alert = alert
        self.lease_seconds = lease_seconds
        self.retry_limit = termination_retry_limit
        self.orphan_grace = orphan_grace_seconds
        self.retention_allowed = retention_allowed
        self._listing_failures = 0

    # ----------------------------------------------------------------- lease
    def _leader(self) -> bool:
        return self.leases.acquire(SUPERVISOR, self.holder, self.lease_seconds)

    # ----------------------------------------------------------------- round
    def run_once(self) -> SweepReport | None:
        """One supervision round. Returns None (and does nothing) without the lease."""
        if not self._leader():
            return None
        report = SweepReport(self.holder, self.clock(), emergency_stop_reason(self.db))
        listing = self._listing(report)
        for job in self.jobs.list(active_only=True):
            if not self._leader():
                return report  # fenced mid-round: another supervisor took over
            try:
                self._supervise_job(job, listing, report)
            except ProviderError as exc:
                report.errors.append(f"{job.job_id}: {type(exc).__name__}: {exc}")
        if not self._leader():
            return report
        self._expired_retention(report)
        if listing is not None:
            self._sweep_orphans(listing, report)
        self._check_controller(report)
        return report

    def _listing(self, report: SweepReport) -> list[ProviderResource] | None:
        try:
            listing = self.provider.list_resources()
        except ProviderError as exc:
            self._listing_failures += 1
            report.errors.append(f"listing: {type(exc).__name__}: {exc}")
            if self._listing_failures == self.retry_limit:
                self.alert("critical", "supervisor cannot list provider resources; enforcement is degraded",
                           {"failures": self._listing_failures, "error": str(exc)})
            return None
        self._listing_failures = 0
        return listing

    def _supervise_job(self, job: JobRecord, listing: list[ProviderResource] | None, report: SweepReport) -> None:
        if JobState(job.state) in ENFORCEABLE and self.scheduler.enforce_stop(job):
            report.stopped.append(job.job_id)
            job = self.jobs.get(job.job_id)
        if job.state == JobState.TERMINATING:
            self.scheduler.teardown(job, listing)
            job = self.jobs.get(job.job_id)
            if job.state == JobState.TERMINATED:
                report.torn_down.append(job.job_id)
        if job.state == JobState.TERMINATED and self.scheduler.reconcile(job, listing):
            report.reconciled.append(job.job_id)

    # ----------------------------------------------------------------- persistent storage
    def _expired_retention(self, report: SweepReport) -> None:
        rows = self.db.conn.execute(
            "SELECT r.provider_id, r.job_id, j.project FROM job_resources r JOIN jobs j ON j.job_id = r.job_id "
            "WHERE r.retained = 1 AND r.gone_at IS NULL AND r.kind = 'volume'").fetchall()
        for row in rows:
            if self.retention_allowed(row["project"]):
                continue
            try:
                self.provider.delete_volume(row["provider_id"])
                current = self.provider.get_resource(row["provider_id"])
            except ProviderError as exc:
                report.errors.append(f"retained volume {row['provider_id']}: {exc}")
                continue
            if current is None or current.status == ResourceStatus.TERMINATED:
                now = self.clock()
                with self.db.transaction() as conn:
                    conn.execute("UPDATE job_resources SET gone_at = ? WHERE provider_id = ?",
                                 (now, row["provider_id"]))
                    add_event(conn, row["job_id"], now, "info",
                              f"supervisor: deleted persistent volume {row['provider_id']} (approval expired)")
                report.retained_deleted.append(row["provider_id"])

    # ----------------------------------------------------------------- orphans
    def _sweep_orphans(self, listing: list[ProviderResource], report: SweepReport) -> None:
        now = self.clock()
        stopped = report.emergency_stop is not None
        for res in listing:
            if res.status == ResourceStatus.TERMINATED:
                continue
            job_id = job_id_from_name(res.name, self.install_id)
            if job_id is None:
                continue  # not ours: never touched
            row = self.db.conn.execute("SELECT state FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            state = None if row is None else JobState(row["state"])
            if state is not None and state not in SETTLED:
                continue  # an active job's own lifecycle owns (and may adopt) this resource
            tracked = self.db.conn.execute("SELECT retained, gone_at FROM job_resources WHERE provider_id = ?",
                                           (res.provider_id,)).fetchone()
            if tracked is not None and tracked["retained"] and tracked["gone_at"] is None:
                continue  # approved persistent storage; handled by _expired_retention
            reason = "unknown job" if state is None else f"job already {state.value}"
            first_seen = self._record_orphan(res, job_id if state is not None else None, reason, now)
            if state is None and not stopped and now - first_seen < self.orphan_grace:
                continue
            self._terminate_orphan(res, job_id, state, reason, report)

    def _record_orphan(self, res: ProviderResource, job_id: str | None, reason: str, now: int) -> int:
        with self.db.transaction() as conn:
            conn.execute("INSERT OR IGNORE INTO orphans(provider_id, kind, name, job_id, reason, first_seen_at) "
                         "VALUES (?, ?, ?, ?, ?, ?)", (res.provider_id, res.kind.value, res.name, job_id, reason, now))
            return int(conn.execute("SELECT first_seen_at FROM orphans WHERE provider_id = ?",
                                    (res.provider_id,)).fetchone()[0])

    def _terminate_orphan(self, res: ProviderResource, job_id: str, state: JobState | None, reason: str,
                          report: SweepReport) -> None:
        detail = {"provider_id": res.provider_id, "name": res.name, "kind": res.kind.value, "job_id": job_id,
                  "reason": reason}
        alerted = self.db.conn.execute("SELECT alerted FROM orphans WHERE provider_id = ?",
                                       (res.provider_id,)).fetchone()[0]
        if not alerted:
            if state == JobState.RECONCILED:
                self.alert("critical", f"resource {res.provider_id} of job {job_id} appeared after its reservation "
                           "was settled; terminating it, its charges are not covered by a reservation", detail)
            else:
                self.alert("warning", f"orphaned managed resource {res.provider_id} ({reason}); terminating it",
                           detail)
            with self.db.transaction() as conn:
                conn.execute("UPDATE orphans SET alerted = 1 WHERE provider_id = ?", (res.provider_id,))
        try:
            if res.kind == ResourceKind.INSTANCE:
                self.provider.terminate_instance(res.provider_id)
            else:
                self.provider.delete_volume(res.provider_id)
            current = self.provider.get_resource(res.provider_id)
        except ProviderError as exc:
            current, error = res, str(exc)
        else:
            error = "provider did not confirm removal"
        now = self.clock()
        if current is None or current.status == ResourceStatus.TERMINATED:
            with self.db.transaction() as conn:
                conn.execute("UPDATE orphans SET terminated_at = ?, gone_at = ? WHERE provider_id = ?",
                             (now, now, res.provider_id))
                conn.execute("UPDATE job_resources SET gone_at = ? WHERE provider_id = ? AND gone_at IS NULL",
                             (now, res.provider_id))
            report.orphans_terminated.append(res.provider_id)
            return
        with self.db.transaction() as conn:
            conn.execute("UPDATE orphans SET attempts = attempts + 1 WHERE provider_id = ?", (res.provider_id,))
            attempts = int(conn.execute("SELECT attempts FROM orphans WHERE provider_id = ?",
                                        (res.provider_id,)).fetchone()[0])
        report.errors.append(f"orphan {res.provider_id}: {error}")
        if attempts == self.retry_limit:
            self.alert("critical", f"orphan {res.provider_id} still not removed after {attempts} attempts",
                       {**detail, "error": error})

    # ----------------------------------------------------------------- controller liveness
    def _check_controller(self, report: SweepReport) -> None:
        beat = self.leases.get(CONTROLLER)
        if beat is None or beat["expires_at"] > float(self.leases.wall()):
            return
        active = [j for j in self.jobs.list(active_only=True) if JobState(j.state) in ENFORCEABLE]
        if not active:
            return
        key = f"controller_down:{beat['heartbeat_at']}"
        with self.db.transaction() as conn:
            seen = conn.execute("SELECT 1 FROM settings WHERE key = 'controller_down_alerted' AND value = ?",
                                (key,)).fetchone()
            if seen is not None:
                return
            conn.execute("INSERT INTO settings(key, value) VALUES ('controller_down_alerted', ?) "
                         "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key,))
        self.alert("warning", "controller heartbeat lost; the supervisor keeps enforcing deadlines",
                   {"last_heartbeat": beat["heartbeat_at"], "holder": beat["holder"], "active_jobs": len(active)})


class SupervisorApp:
    """Wires a supervisor from the administrator config. Builds the provider lazily."""

    def __init__(self, config: ControllerConfig, base_dir: Path, *, holder: str | None = None,
                 wall_clock: Callable[[], float] | None = None) -> None:
        self.config = config
        self.base_dir = base_dir
        self.db = open_database(resolve(base_dir, config.database))
        self.policy_store = PolicyStore(resolve(base_dir, config.policy))
        self.budget = BudgetService(self.db, policy=self.policy_store.load, prices=self._no_prices, clock=self.now)
        self.jobs = JobService(self.db, self.budget, resolve(base_dir, config.artifacts_dir), self.now)
        self.leases = LeaseStore(self.db, wall_clock)
        self.holder = holder or f"{socket.gethostname()}:{os.getpid()}:{uuid.uuid4().hex[:8]}"
        self._provider: Provider | None = None
        self._supervisor: Supervisor | None = None

    @classmethod
    def from_config_file(cls, path: str | Path, **kw: Any) -> SupervisorApp:
        config, base = load_config(path)
        return cls(config, base, **kw)

    def __repr__(self) -> str:
        return f"SupervisorApp(install_id={self.config.install_id!r}, holder={self.holder!r})"

    @staticmethod
    def _no_prices() -> PriceBook:
        raise PricingError("the supervisor does not price or admit jobs")

    @property
    def provider(self) -> Provider:
        if self._provider is None:
            from cloud_gpu_controller.providers.factory import build_provider

            self._provider = build_provider(self.config, self.base_dir, self.policy_store, role="supervisor")
        return self._provider

    def now(self) -> int:
        clock = getattr(self.provider, "clock", None)
        return int(clock.now()) if clock is not None else int(time.time())

    def alert(self, severity: str, message: str, detail: dict[str, Any]) -> None:
        AlertSink(self.db, resolve(self.base_dir, self.config.alerts.file)).emit(
            severity, message, {**detail, "source": "supervisor"}, at=self.now())

    def retention_allowed(self, project: str) -> bool:
        return self.budget.approval_active(project, "persistent_storage")

    @property
    def supervisor(self) -> Supervisor:
        if self._supervisor is None:
            sc = self.config.supervisor
            scheduler = Scheduler(
                db=self.db, provider=self.provider, jobs=self.jobs, ledger=self.budget.ledger,
                install_id=self.config.install_id, clock=self.now, max_create_attempts=1,
                teardown_grace_seconds=self.config.scheduler.teardown_grace_seconds, alert=self.alert,
                provisioning_blocked=lambda: emergency_stop_reason(self.db),
                termination_alert_after=sc.termination_retry_limit, retention_allowed=self.retention_allowed,
                actor="supervisor", transfer_limits=None,  # the supervisor never transfers artifacts
            )
            self._supervisor = Supervisor(
                db=self.db, provider=self.provider, jobs=self.jobs, scheduler=scheduler, leases=self.leases,
                holder=self.holder, install_id=self.config.install_id, clock=self.now, alert=self.alert,
                lease_seconds=sc.lease_seconds, termination_retry_limit=sc.termination_retry_limit,
                orphan_grace_seconds=sc.orphan_grace_seconds, retention_allowed=self.retention_allowed,
            )
        return self._supervisor

    def run_once(self) -> SweepReport | None:
        return self.supervisor.run_once()

    def lease_holder(self) -> str | None:
        return self.leases.holder(SUPERVISOR)

    def run_forever(self, stop: threading.Event | None = None,
                    on_error: Callable[[BaseException], None] | None = None) -> None:
        stop = stop or threading.Event()
        try:
            while not stop.is_set():
                try:
                    self.run_once()
                except Exception as exc:  # noqa: BLE001 - the supervisor must keep running
                    if on_error is not None:
                        on_error(exc)
                stop.wait(self.config.supervisor.poll_seconds)
        finally:
            self.leases.release(SUPERVISOR, self.holder)

    def status(self) -> dict[str, Any]:
        lease = self.leases.get(SUPERVISOR)
        controller = self.leases.get(CONTROLLER)
        orphans = [dict(r) for r in self.db.conn.execute("SELECT * FROM orphans WHERE gone_at IS NULL")]
        active = [j.as_dict() for j in self.jobs.list(active_only=True)]
        held = [r.job_id for r in self.budget.ledger.reservations() if r.status == "held"]
        alerts = AlertSink(self.db, resolve(self.base_dir, self.config.alerts.file)).list(unacknowledged_only=True)
        return {
            "emergency_stop": emergency_stop_reason(self.db),
            "supervisor_lease": lease and {k: lease[k] for k in ("holder", "expires_at", "heartbeat_at")},
            "supervisor_lease_active": self.lease_holder() is not None,
            "controller_heartbeat": controller and {k: controller[k] for k in ("holder", "heartbeat_at")},
            "active_jobs": [{"job_id": j["job_id"], "state": j["state"], "deadline_at": j["deadline_at"]}
                            for j in active],
            "held_reservations": held,
            "unresolved_orphans": orphans,
            "unacknowledged_alerts": len(alerts),
        }


def dumps(data: Any) -> str:
    return json.dumps(data, indent=2, sort_keys=True, default=str)
