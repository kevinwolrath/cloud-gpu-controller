"""Durable job scheduler: advances each job one transition at a time.

Rules that make crash recovery and ambiguity safe:

* Every transition is committed before the next provider call, with a conditional
  ``UPDATE ... WHERE state = ?`` so two processes can never both apply one transition.
* A create is preceded by a committed intent (``create_requested_at``). An unknown
  outcome is resolved only by *listing* owned resources by name. A new create happens
  only after the provider's consistency window has passed with the resource confirmed
  absent, and never more than ``max_create_attempts`` times.
* All resources whose name carries the job's ownership prefix are tracked. Duplicates
  are terminated, and every tracked resource is billed to the job.
* The reservation is settled only once every tracked resource is gone *and* its final
  charge is known.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from cloud_gpu_controller.db import Database
from cloud_gpu_controller.faults import CrashPlan
from cloud_gpu_controller.jobs import JobRecord, JobService, add_event
from cloud_gpu_controller.ledger import Ledger
from cloud_gpu_controller.lifecycle import FINAL_STATES, JobState, Outcome, check_transition
from cloud_gpu_controller.paths import atomic_write
from cloud_gpu_controller.providers.base import (
    AmbiguousCreateError,
    FileEntry,
    InstanceRequest,
    Provider,
    ProviderError,
    ProviderResource,
    ProviderUnavailableError,
    ResourceKind,
    ResourceStatus,
    WorkloadSpec,
    owned_name,
)
from cloud_gpu_controller.schema import JobSpec

READ_CHUNK = 1 << 20
TERMINAL_STATUSES = (ResourceStatus.TERMINATED,)


@dataclass
class Collection:
    collected: list[str]
    missing: list[str]
    complete: bool  # False when a transient error interrupted collection


class Scheduler:
    def __init__(self, *, db: Database, provider: Provider, jobs: JobService, ledger: Ledger, install_id: str,
                 clock: Callable[[], int], max_create_attempts: int = 2, teardown_grace_seconds: int = 300,
                 alert: Callable[[str, str, dict[str, Any]], None] | None = None,
                 provisioning_blocked: Callable[[], str | None] | None = None,
                 termination_alert_after: int = 3,
                 retention_allowed: Callable[[str], bool] | None = None, actor: str = "controller") -> None:
        self.db = db
        self.provider = provider
        self.jobs = jobs
        self.ledger = ledger
        self.install_id = install_id
        self.clock = clock
        self.max_create_attempts = max_create_attempts
        self.teardown_grace_seconds = teardown_grace_seconds
        self.alert = alert or (lambda severity, message, detail: None)
        self.provisioning_blocked = provisioning_blocked or (lambda: None)
        self.termination_alert_after = termination_alert_after
        self.retention_allowed = retention_allowed or (lambda project: True)
        self.actor = actor
        self.crash_plan = CrashPlan()

    # ----------------------------------------------------------------- loop
    def run_once(self) -> int:
        active = self.jobs.list(active_only=True)
        if not active:
            return 0
        listing: list[ProviderResource] | None = None
        if any(j.state in (JobState.PROVISIONING, JobState.RUNNING, JobState.COLLECTING, JobState.TERMINATING,
                           JobState.TERMINATED) for j in active):
            try:
                listing = self.provider.list_resources()
            except ProviderError as exc:
                for job in active:
                    self._note(job.job_id, "warning", f"provider listing unavailable: {exc}")
        progressed = 0
        for job in active:
            try:
                if self.step(job.job_id, listing):
                    progressed += 1
            except ProviderError as exc:
                self._note(job.job_id, "warning", f"{type(exc).__name__}: {exc}")
        return progressed

    def step(self, job_id: str, listing: list[ProviderResource] | None) -> bool:
        job = self.jobs.get(job_id)
        handler = {
            JobState.RESERVED: self._reserved,
            JobState.PROVISIONING: self._provisioning,
            JobState.RUNNING: self._running,
            JobState.COLLECTING: self._collecting,
            JobState.TERMINATING: self._terminating,
            JobState.TERMINATED: self._terminated,
        }.get(JobState(job.state))
        if handler is None:
            return False
        return handler(job, listing)

    # ----------------------------------------------------------------- helpers
    def _prefix(self, job_id: str) -> str:
        return f"cgc-{self.install_id}-{job_id}-"

    def _transition(self, conn: sqlite3.Connection, job: JobRecord, target: JobState, message: str,
                    **fields: Any) -> None:
        check_transition(JobState(job.state), target)
        now = self.clock()
        assignments = ", ".join(f"{k} = ?" for k in fields)
        sql = "UPDATE jobs SET state = ?, updated_at = ?" + (", " + assignments if assignments else "")
        cur = conn.execute(sql + " WHERE job_id = ? AND state = ?",
                           (target.value, now, *fields.values(), job.job_id, job.state))
        if cur.rowcount != 1:
            raise ProviderError(f"job {job.job_id} changed state concurrently; retrying next round")
        add_event(conn, job.job_id, now, "transition", message, target.value)

    def _note(self, job_id: str, kind: str, message: str) -> None:
        """Record an informational event, skipping exact repeats of the previous one."""
        with self.db.transaction() as conn:
            last = conn.execute("SELECT kind, message FROM job_events WHERE job_id = ? ORDER BY id DESC LIMIT 1",
                                (job_id,)).fetchone()
            if last is not None and last["kind"] == kind and last["message"] == message:
                return
            add_event(conn, job_id, self.clock(), kind, message)

    def _set(self, job_id: str, **fields: Any) -> None:
        with self.db.transaction() as conn:
            conn.execute("UPDATE jobs SET " + ", ".join(f"{k} = ?" for k in fields) + " WHERE job_id = ?",
                         (*fields.values(), job_id))

    def _track(self, job_id: str, resources: list[ProviderResource]) -> None:
        if not resources:
            return
        with self.db.transaction() as conn:
            for r in resources:
                conn.execute(
                    "INSERT OR IGNORE INTO job_resources(provider_id, job_id, kind, name, first_seen_at) "
                    "VALUES (?, ?, ?, ?, ?)", (r.provider_id, job_id, r.kind.value, r.name, self.clock()))

    def _owned(self, job: JobRecord, listing: list[ProviderResource]) -> list[ProviderResource]:
        prefix = self._prefix(job.job_id)
        owned = [r for r in listing if r.name.startswith(prefix) and r.status not in TERMINAL_STATUSES]
        self._track(job.job_id, owned)
        return owned

    def _stop_reason(self, job: JobRecord, now: int) -> Outcome | None:
        if job.cancel_requested:
            return Outcome.CANCELLED
        if self.provisioning_blocked() is not None:
            return Outcome.EMERGENCY_STOP
        if now >= job.deadline_at:
            return Outcome.DEADLINE
        return None

    def _required_missing(self, spec: JobSpec, collected: list[str]) -> list[str]:
        return [o.path for o in spec.outputs if o.required and o.path not in collected]

    def _to_terminating(self, job: JobRecord, outcome: Outcome | str, message: str,
                        missing: list[str] | None = None) -> bool:
        with self.db.transaction() as conn:
            self._transition(conn, job, JobState.TERMINATING, message, outcome=str(outcome),
                             missing_outputs=json.dumps(missing or []))
        return True

    def _single_instance(self, job: JobRecord, owned: list[ProviderResource]) -> ProviderResource | None:
        """Keep one instance per job; terminate any duplicates (they stay tracked and billed)."""
        instances = [r for r in owned if r.kind == ResourceKind.INSTANCE]
        if not instances:
            return None
        primary = next((r for r in instances if r.provider_id == job.provider_id), None)
        primary = primary or min(instances, key=lambda r: (r.created_at, r.provider_id))
        for extra in instances:
            if extra.provider_id != primary.provider_id:
                self._note(job.job_id, "warning", f"duplicate instance {extra.provider_id}; terminating it")
                try:
                    self.provider.terminate_instance(extra.provider_id)
                except ProviderError as exc:
                    self._note(job.job_id, "warning", f"could not terminate duplicate: {exc}")
        return primary

    # ----------------------------------------------------------------- stop enforcement
    def enforce_stop(self, job: JobRecord) -> bool:
        """Apply a cancel, emergency stop or deadline without any provider call.

        Used by the controller's own handlers and by the supervisor, which enforces
        deadlines even when the controller and the client are gone. A cancelled job that
        is already collecting may finish collecting (still bounded by its deadline)."""
        now = self.clock()
        reason = self._stop_reason(job, now)
        if reason is None:
            return False
        state = JobState(job.state)
        spec = self.jobs.spec(job.job_id)
        if state == JobState.RESERVED:
            with self.db.transaction() as conn:
                self._transition(conn, job, JobState.TERMINATED, f"{self.actor}: stopped before provisioning: "
                                 f"{reason}", outcome=str(reason), terminated_at=now,
                                 missing_outputs=json.dumps(self._required_missing(spec, [])))
            return True
        if state == JobState.COLLECTING and reason == Outcome.CANCELLED:
            return False
        if state in (JobState.PROVISIONING, JobState.RUNNING, JobState.COLLECTING):
            return self._to_terminating(job, reason, f"{self.actor}: stopping during {state.value.lower()}: {reason}",
                                        self._required_missing(spec, job.collected_outputs))
        return False

    # ----------------------------------------------------------------- RESERVED
    def _reserved(self, job: JobRecord, listing: list[ProviderResource] | None) -> bool:
        if self.enforce_stop(job):
            return True
        missing = self.jobs.missing_inputs(job.job_id)
        if missing:
            self._note(job.job_id, "info", f"waiting for inputs: {', '.join(missing)}")
            return False
        spec = self.jobs.spec(job.job_id)
        with self.db.transaction() as conn:
            self.crash_plan.check("RESERVED:before_commit")
            self._transition(
                conn, job, JobState.PROVISIONING, "provisioning intent recorded",
                resource_name=owned_name(self.install_id, job.job_id, "i"),
                volume_name=owned_name(self.install_id, job.job_id, "v") if spec.resources.temp_volume_gb else None,
            )
        return True

    # ----------------------------------------------------------------- PROVISIONING
    def _provisioning(self, job: JobRecord, listing: list[ProviderResource] | None) -> bool:
        if listing is None:
            return False
        now = self.clock()
        spec = self.jobs.spec(job.job_id)
        owned = self._owned(job, listing)
        reason = self._stop_reason(job, now)
        if reason is not None:
            return self._to_terminating(job, reason, f"stopping during provisioning: {reason}",
                                        self._required_missing(spec, []))
        row = self.db.conn.execute("SELECT volume_name, volume_id FROM jobs WHERE job_id = ?",
                                   (job.job_id,)).fetchone()
        if spec.resources.temp_volume_gb and row["volume_id"] is None:
            volumes = [r for r in owned if r.kind == ResourceKind.VOLUME]
            if volumes:
                self._set(job.job_id, volume_id=volumes[0].provider_id)
                return True
            try:
                volume = self.provider.create_volume(row["volume_name"], spec.resources.temp_volume_gb)
            except AmbiguousCreateError:
                self._note(job.job_id, "warning", "volume create outcome unknown; reconciling by listing")
                return True
            self._track(job.job_id, [volume])
            self._set(job.job_id, volume_id=volume.provider_id)
            return True

        primary = self._single_instance(job, owned)
        if primary is not None:
            if job.provider_id != primary.provider_id:
                self._set(job.job_id, provider_id=primary.provider_id)
                job = self.jobs.get(job.job_id)
            if primary.status == ResourceStatus.RUNNING:
                with self.db.transaction() as conn:
                    self.crash_plan.check("PROVISIONING:before_commit")
                    self._transition(conn, job, JobState.RUNNING, f"instance {primary.provider_id} running")
                return True
            if primary.status in (ResourceStatus.ERROR, ResourceStatus.EXITED):
                return self._to_terminating(job, Outcome.FAILED, f"instance failed to start ({primary.status})",
                                            self._required_missing(spec, []))
            return False

        if job.create_requested_at is None:
            return self._create(job, spec)
        waited = now - job.create_requested_at
        if waited < self.provider.consistency_seconds:
            self._note(job.job_id, "info", "create outcome not yet visible; waiting for provider consistency")
            return False
        attempts = int(self.db.conn.execute("SELECT create_attempts FROM jobs WHERE job_id = ?",
                                            (job.job_id,)).fetchone()[0])
        if attempts < self.max_create_attempts:
            self._note(job.job_id, "warning",
                       f"no instance visible {waited}s after create request; confirmed absent, requesting again")
            return self._create(job, spec)
        return self._to_terminating(job, Outcome.FAILED, "instance creation could not be confirmed; not retrying",
                                    self._required_missing(spec, []))

    def _create(self, job: JobRecord, spec: JobSpec) -> bool:
        now = self.clock()
        with self.db.transaction() as conn:
            conn.execute("UPDATE jobs SET create_attempts = create_attempts + 1, create_requested_at = ? "
                         "WHERE job_id = ? AND state = ?", (now, job.job_id, JobState.PROVISIONING.value))
        self.crash_plan.check("PROVISIONING:before_provider_call")
        if self.provisioning_blocked() is not None:  # last check before money can be spent
            with self.db.transaction() as conn:
                conn.execute("UPDATE jobs SET create_attempts = create_attempts - 1, create_requested_at = NULL "
                             "WHERE job_id = ? AND state = ?", (job.job_id, JobState.PROVISIONING.value))
            return self._to_terminating(self.jobs.get(job.job_id), Outcome.EMERGENCY_STOP,
                                        "emergency stop: create not sent", self._required_missing(spec, []))
        row = self.db.conn.execute("SELECT resource_name, volume_id, create_attempts FROM jobs WHERE job_id = ?",
                                   (job.job_id,)).fetchone()
        request = InstanceRequest(
            name=row["resource_name"], gpu_type=spec.resources.gpu_type, gpu_count=spec.resources.gpu_count,
            image=spec.image, command=tuple(spec.command), container_disk_gb=spec.resources.container_disk_gb,
            stop_at=job.deadline_at + self.teardown_grace_seconds, env=tuple(sorted(spec.env.items())),
            volume_id=row["volume_id"], max_hourly_rate_micros=spec.max_hourly_rate_micros,
        )
        try:
            resource = self.provider.create_instance(request)
        except AmbiguousCreateError as exc:
            self._note(job.job_id, "warning", f"create outcome unknown ({exc}); reconciling by listing, no retry")
            return True
        except ProviderUnavailableError:
            raise
        except ProviderError as exc:
            if row["create_attempts"] < self.max_create_attempts:
                self._note(job.job_id, "warning", f"create refused ({exc}); nothing was created")
                self._set(job.job_id, create_requested_at=None)
                return True
            return self._to_terminating(job, Outcome.FAILED, f"create refused: {exc}",
                                        self._required_missing(spec, []))
        self.crash_plan.check("PROVISIONING:after_provider_call")
        self._track(job.job_id, [resource])
        self._set(job.job_id, provider_id=resource.provider_id)
        return True

    # ----------------------------------------------------------------- RUNNING
    def _instance(self, job: JobRecord, listing: list[ProviderResource]) -> ProviderResource | None:
        owned = self._owned(job, listing)
        primary = self._single_instance(job, owned)
        if primary is None or primary.provider_id != job.provider_id:
            return None
        return primary

    def _running(self, job: JobRecord, listing: list[ProviderResource] | None) -> bool:
        if listing is None:
            return False
        spec = self.jobs.spec(job.job_id)
        instance = self._instance(job, listing)
        reason = self._stop_reason(job, self.clock())
        if reason is not None:
            return self._to_terminating(job, reason, f"stopping while running: {reason}",
                                        self._required_missing(spec, []))
        if instance is None or instance.status != ResourceStatus.RUNNING:
            return self._to_terminating(job, Outcome.FAILED, "instance lost or stopped while running",
                                        self._required_missing(spec, []))
        assert job.provider_id is not None
        started = bool(self.db.conn.execute("SELECT workload_started FROM jobs WHERE job_id = ?",
                                            (job.job_id,)).fetchone()[0])
        if not started:
            for item in spec.inputs:
                self.provider.upload_file(job.provider_id, item.path,
                                          self.jobs.input_path(job.job_id, item.path).read_bytes())
            self.provider.start_workload(job.provider_id, WorkloadSpec(
                command=tuple(spec.command), env=tuple(sorted(spec.env.items())),
                outputs=tuple(o.path for o in spec.outputs),
                checkpoint_dir=spec.checkpoints.path if spec.checkpoints else None,
            ))
            self.crash_plan.check("RUNNING:after_provider_call")
            self._set(job.job_id, workload_started=1)
            self._note(job.job_id, "info", f"uploaded {len(spec.inputs)} input(s) and started workload")
            return True
        status = self.provider.workload_status(job.provider_id)
        if status.state != "exited":
            return False
        with self.db.transaction() as conn:
            self.crash_plan.check("RUNNING:before_commit")
            self._transition(conn, job, JobState.COLLECTING, f"workload exited with code {status.exit_code}",
                             exit_code=status.exit_code)
        return True

    # ----------------------------------------------------------------- COLLECTING
    def _collecting(self, job: JobRecord, listing: list[ProviderResource] | None) -> bool:
        if listing is None:
            return False
        spec = self.jobs.spec(job.job_id)
        reason = self._stop_reason(job, self.clock())
        if reason is not None and reason != Outcome.CANCELLED:
            return self._to_terminating(job, reason, f"stopping during collection: {reason}",
                                        self._required_missing(spec, job.collected_outputs))
        instance = self._instance(job, listing)
        if instance is None or instance.status != ResourceStatus.RUNNING:
            return self._to_terminating(job, Outcome.FAILED, "instance lost during collection",
                                        self._required_missing(spec, job.collected_outputs))
        assert job.provider_id is not None
        status = self.provider.workload_status(job.provider_id)
        result = self.collect(job, spec, status.manifest)
        self.crash_plan.check("COLLECTING:after_provider_call")
        self._set(job.job_id, collected_outputs=json.dumps(result.collected))
        if not result.complete:
            return True
        missing = self._required_missing(spec, result.collected)
        if job.cancel_requested:
            outcome = Outcome.CANCELLED
        elif job.exit_code == 0 and not missing:
            outcome = Outcome.SUCCEEDED
        else:
            outcome = Outcome.FAILED
        fresh = self.jobs.get(job.job_id)
        with self.db.transaction() as conn:
            self.crash_plan.check("COLLECTING:before_commit")
            self._transition(conn, fresh, JobState.TERMINATING,
                             f"collected {len(result.collected)} output(s); missing {missing}",
                             outcome=str(outcome), missing_outputs=json.dumps(missing))
        return True

    def collect(self, job: JobRecord, spec: JobSpec, manifest: tuple[FileEntry, ...]) -> Collection:
        """Download declared outputs listed in the workload manifest and verify their hashes."""
        assert job.provider_id is not None
        by_path = {f.path: f for f in manifest}
        collected = list(job.collected_outputs)
        for output in spec.outputs:
            if output.path in collected or output.path not in by_path:
                continue
            entry = by_path[output.path]
            try:
                data = self._download(job.provider_id, entry)
            except ProviderUnavailableError as exc:
                self._note(job.job_id, "warning", f"transfer interrupted for {entry.path}: {exc}")
                return Collection(collected, self._required_missing(spec, collected), complete=False)
            if hashlib.sha256(data).hexdigest() != entry.sha256 or len(data) != entry.size:
                self._note(job.job_id, "error", f"hash mismatch for {entry.path}; output rejected")
                continue
            atomic_write(self.jobs.output_path(job.job_id, entry.path), data)
            collected.append(entry.path)
        return Collection(collected, self._required_missing(spec, collected), complete=True)

    def _download(self, provider_id: str, entry: FileEntry) -> bytes:
        chunks: list[bytes] = []
        offset = 0
        while offset < entry.size:
            chunk = self.provider.read_file(provider_id, entry.path, offset, min(READ_CHUNK, entry.size - offset))
            if not chunk:
                break
            chunks.append(chunk)
            offset += len(chunk)
        return b"".join(chunks)

    # ----------------------------------------------------------------- TERMINATING
    def _retained(self, job: JobRecord, resource_kind: str) -> bool:
        if resource_kind != ResourceKind.VOLUME.value:
            return False
        spec = self.jobs.spec(job.job_id)
        # Approved persistent storage is kept while its approval lasts; everything else is temporary.
        return spec.storage.persistent and self.retention_allowed(spec.project)

    def _terminating(self, job: JobRecord, listing: list[ProviderResource] | None) -> bool:
        if listing is not None:
            self._owned(job, listing)
        rows = self.db.conn.execute("SELECT * FROM job_resources WHERE job_id = ? AND gone_at IS NULL",
                                    (job.job_id,)).fetchall()
        targets = []
        for row in rows:
            if self._retained(job, row["kind"]):
                with self.db.transaction() as conn:
                    conn.execute("UPDATE job_resources SET retained = 1 WHERE provider_id = ?", (row["provider_id"],))
                continue
            targets.append(row)
        self.crash_plan.check("TERMINATING:before_provider_call")
        failures = 0
        for row in targets:
            try:
                if row["kind"] == ResourceKind.INSTANCE.value:
                    self.provider.terminate_instance(row["provider_id"])
                else:
                    self.provider.delete_volume(row["provider_id"])
            except ProviderError as exc:
                failures += 1
                self._note(job.job_id, "warning", f"termination of {row['provider_id']} failed: {exc}")
        self.crash_plan.check("TERMINATING:after_provider_call")
        remaining = 0
        for row in targets:
            try:
                current = self.provider.get_resource(row["provider_id"])
            except ProviderError:
                remaining += 1
                continue
            if current is None or current.status == ResourceStatus.TERMINATED:
                with self.db.transaction() as conn:
                    conn.execute("UPDATE job_resources SET gone_at = ? WHERE provider_id = ?",
                                 (self.clock(), row["provider_id"]))
            else:
                remaining += 1
        if failures or remaining:
            with self.db.transaction() as conn:
                conn.execute("UPDATE jobs SET terminate_failures = terminate_failures + 1 WHERE job_id = ?",
                             (job.job_id,))
            count = job.terminate_failures + 1
            if count >= self.termination_alert_after:
                self.alert("critical", f"job {job.job_id}: termination not confirmed after {count} attempts",
                           {"job_id": job.job_id, "remaining": remaining})
            return True
        fresh = self.jobs.get(job.job_id)
        with self.db.transaction() as conn:
            self.crash_plan.check("TERMINATING:before_commit")
            self._transition(conn, fresh, JobState.TERMINATED, "termination confirmed by provider",
                             terminated_at=self.clock())
        return True

    def teardown(self, job: JobRecord, listing: list[ProviderResource] | None) -> bool:
        """Terminate every tracked, non-retained resource of a TERMINATING job."""
        return self._terminating(job, listing)

    def reconcile(self, job: JobRecord, listing: list[ProviderResource] | None = None) -> bool:
        """Settle a TERMINATED job once every resource is gone and its billing is final."""
        return self._terminated(job, listing)

    def _stragglers(self, job: JobRecord, listing: list[ProviderResource] | None) -> int:
        """Track and remove owned resources that became visible after termination (for
        example a create whose outcome was hidden for longer than the consistency window).
        Returns how many are still present; settlement waits until that is zero."""
        if listing is not None:
            self._owned(job, listing)
        rows = self.db.conn.execute("SELECT * FROM job_resources WHERE job_id = ? AND gone_at IS NULL AND retained = 0",
                                    (job.job_id,)).fetchall()
        remaining = 0
        for row in rows:
            if self._retained(job, row["kind"]):
                with self.db.transaction() as conn:
                    conn.execute("UPDATE job_resources SET retained = 1 WHERE provider_id = ?", (row["provider_id"],))
                continue
            self._note(job.job_id, "warning", f"resource {row['provider_id']} still present after termination; "
                                              "removing it before settlement")
            try:
                if row["kind"] == ResourceKind.INSTANCE.value:
                    self.provider.terminate_instance(row["provider_id"])
                else:
                    self.provider.delete_volume(row["provider_id"])
                current = self.provider.get_resource(row["provider_id"])
            except ProviderError:
                remaining += 1
                continue
            if current is None or current.status == ResourceStatus.TERMINATED:
                with self.db.transaction() as conn:
                    conn.execute("UPDATE job_resources SET gone_at = ? WHERE provider_id = ?",
                                 (self.clock(), row["provider_id"]))
            else:
                remaining += 1
        return remaining

    # ----------------------------------------------------------------- TERMINATED
    def _terminated(self, job: JobRecord, listing: list[ProviderResource] | None) -> bool:
        if self._stragglers(job, listing):
            self._note(job.job_id, "warning", "resources still present after termination; reservation held")
            return False
        rows = self.db.conn.execute("SELECT * FROM job_resources WHERE job_id = ?", (job.job_id,)).fetchall()
        total = 0
        final = True
        now = self.clock()
        for row in rows:
            try:
                until = max(job.terminated_at or now, row["gone_at"] or 0)  # retained storage bills until deleted
                statement = self.provider.billing(row["provider_id"], job.created_at, until)
            except ProviderError as exc:
                self._note(job.job_id, "warning", f"billing unavailable: {exc}")
                return False
            total += statement.amount_micros
            is_final = statement.final and row["gone_at"] is not None
            final = final and is_final
            with self.db.transaction() as conn:
                conn.execute("UPDATE job_resources SET billed_micros = ?, billing_final = ? WHERE provider_id = ?",
                             (statement.amount_micros, int(is_final), row["provider_id"]))
        self.crash_plan.check("TERMINATED:after_provider_call")
        with self.db.transaction() as conn:
            if final:
                self.ledger.record_charge(job.job_id, total, final=True, source="provider-billing")
                self.ledger.settle(job.job_id)
                self.crash_plan.check("TERMINATED:before_commit")
                self._transition(conn, job, JobState.RECONCILED,
                                 f"final charges ${total / 1e6:.6f}; reservation settled", charged_micros=total)
                return True
            if job.charged_micros != total:
                self.ledger.record_charge(job.job_id, total, final=False, source="provider-billing")
                conn.execute("UPDATE jobs SET charged_micros = ? WHERE job_id = ?", (total, job.job_id))
        self._note(job.job_id, "info", "waiting for final billing; reservation held")
        return False


class SchedulerThread:
    """Runs ``Scheduler.run_once`` in a background thread until stopped."""

    def __init__(self, scheduler: Scheduler, poll_seconds: float,
                 on_error: Callable[[BaseException], None] | None = None,
                 on_round: Callable[[], None] | None = None) -> None:
        self.scheduler = scheduler
        self.poll_seconds = poll_seconds
        self.on_error = on_error
        self.on_round = on_round
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._loop, name="cgc-scheduler", daemon=True)

    def start(self) -> SchedulerThread:
        self._thread.start()
        return self

    def _loop(self) -> None:
        while not self._stop.is_set():
            try:
                if self.on_round is not None:
                    self.on_round()
                self.scheduler.run_once()
            except Exception as exc:  # noqa: BLE001 - keep the loop alive; errors are reported
                if self.on_error:
                    self.on_error(exc)
            self._stop.wait(self.poll_seconds)

    def stop(self) -> None:
        self._stop.set()
        self._thread.join(30)


__all__ = ["Scheduler", "SchedulerThread", "FINAL_STATES"]
