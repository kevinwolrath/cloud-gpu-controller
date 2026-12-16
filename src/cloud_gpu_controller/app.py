"""Controller application: wires configuration, storage, policy, budget and service."""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
import traceback
from pathlib import Path
from typing import Any

from cloud_gpu_controller.budget import BudgetService
from cloud_gpu_controller.config import ControllerConfig, load_config, resolve
from cloud_gpu_controller.credentials import ProviderCredential
from cloud_gpu_controller.db import Database, open_database
from cloud_gpu_controller.jobs import JobService
from cloud_gpu_controller.policy import PolicyStore
from cloud_gpu_controller.pricing import PriceBook
from cloud_gpu_controller.scheduler import Scheduler, SchedulerThread
from cloud_gpu_controller.service import RunningServer
from cloud_gpu_controller.tokens import Principal, TokenStore
from cloud_gpu_controller.transfer import TransferLimits


class ControllerApp:
    def __init__(self, config: ControllerConfig, base_dir: Path) -> None:
        self.config = config
        self.base_dir = base_dir
        self.db: Database = open_database(resolve(base_dir, config.database))
        self.policy_store = PolicyStore(resolve(base_dir, config.policy))
        self.tokens = TokenStore(self.db)
        rp = config.provider.runpod
        self.runpod_credential = ProviderCredential(resolve(base_dir, rp.api_key_file or "runpod-api-key.missing"))
        self.budget = BudgetService(self.db, policy=self.policy_store.load, prices=self.price_book, clock=self.now)
        self._provider: Any = None
        self.jobs = JobService(self.db, self.budget, resolve(base_dir, config.artifacts_dir), self.now,
                               workload_channel=lambda: bool(getattr(self.provider, "supports_workload_channel", True)))
        self._scheduler: Scheduler | None = None

    @classmethod
    def from_config_file(cls, path: str | Path) -> ControllerApp:
        config, base = load_config(path)
        return cls(config, base)

    def __repr__(self) -> str:
        return f"ControllerApp(install_id={self.config.install_id!r}, provider={self.config.provider.kind!r})"

    # ----------------------------------------------------------------- time and prices
    def now(self) -> int:
        clock = getattr(self.provider, "clock", None)
        return int(clock.now()) if clock is not None else int(time.time())

    @property
    def scheduler(self) -> Scheduler:
        if self._scheduler is None:
            sc = self.config.scheduler
            self._scheduler = Scheduler(
                db=self.db, provider=self.provider, jobs=self.jobs, ledger=self.budget.ledger,
                install_id=self.config.install_id, clock=self.now, max_create_attempts=sc.max_create_attempts,
                teardown_grace_seconds=sc.teardown_grace_seconds, alert=self.alert,
                provisioning_blocked=self.provisioning_blocked, termination_alert_after=sc.termination_alert_after,
                retention_allowed=lambda project: self.budget.approval_active(project, "persistent_storage"),
                transfer_limits=self.transfer_limits(), workload_start_timeout_seconds=sc.startup_timeout_seconds,
                register_job=self._register_with_watchdog, release_job=self._release_from_watchdog,
            )
        return self._scheduler

    # ----------------------------------------------------------------- independent watchdog
    @property
    def watchdog_client(self) -> Any:
        """Client for the independent watchdog, or None when none is configured."""
        wd = self.config.watchdog
        if wd.url is None:
            return None
        if getattr(self, "_watchdog_client", None) is None:
            from cloud_gpu_controller.watchdog import WatchdogClient

            token = ProviderCredential(resolve(self.base_dir, wd.token_file or "watchdog.token.missing")).reveal()
            self._watchdog_client = WatchdogClient(wd.url, token, timeout=wd.timeout_seconds)
        return self._watchdog_client

    def _register_with_watchdog(self, job: Any) -> None:
        client = self.watchdog_client
        if client is None:
            if self.config.watchdog.required:
                raise RuntimeError("watchdog.required is set but no watchdog.url is configured")
            return
        spec = self.jobs.spec(job.job_id)
        retain = spec.storage.persistent and self.budget.approval_active(spec.project, "persistent_storage")
        client.register(job.job_id, job.deadline_at, retain_volumes=retain)

    def _release_from_watchdog(self, job_id: str) -> None:
        client = self.watchdog_client
        if client is not None:
            client.release(job_id)

    def use_provider(self, provider: Any) -> None:
        """Use an already-built provider (tests, or a provider built with custom transports)."""
        self._provider = provider
        self._scheduler = None

    def alerts(self, unacknowledged_only: bool = False) -> list[dict[str, Any]]:
        from cloud_gpu_controller.alerts import AlertSink

        return AlertSink(self.db, resolve(self.base_dir, self.config.alerts.file)).list(
            unacknowledged_only=unacknowledged_only)

    def transfer_limits(self) -> TransferLimits:
        t = self.config.transfer
        return TransferLimits(chunk_bytes=t.chunk_bytes, max_file_bytes=t.max_output_bytes,
                              max_total_bytes=t.max_total_output_bytes, max_files=t.max_files,
                              max_attempts=t.max_attempts)

    def start_scheduler(self, poll_seconds: float | None = None) -> SchedulerThread:
        from cloud_gpu_controller.leases import CONTROLLER, LeaseStore

        poll = poll_seconds or self.config.scheduler.poll_seconds
        leases = LeaseStore(self.db)
        holder = f"{socket.gethostname()}:{os.getpid()}"
        heartbeat_seconds = max(30.0, poll * 6)

        def on_round() -> None:
            leases.heartbeat(CONTROLLER, holder, heartbeat_seconds)
            client = self.watchdog_client
            if client is not None:
                try:
                    client.heartbeat(holder)
                except Exception as exc:  # noqa: BLE001 - the watchdog alerts on a missing heartbeat itself
                    self.log_exception(exc)

        return SchedulerThread(self.scheduler, poll, on_error=self.log_exception, on_round=on_round).start()

    def provisioning_blocked(self) -> str | None:
        """Reason new provisioning is blocked (emergency stop), or None."""
        from cloud_gpu_controller.emergency import emergency_stop_reason

        return emergency_stop_reason(self.db)

    def alert(self, severity: str, message: str, detail: dict[str, Any]) -> None:
        from cloud_gpu_controller.alerts import AlertSink

        AlertSink(self.db, resolve(self.base_dir, self.config.alerts.file)).emit(severity, message, detail,
                                                                                at=self.now())

    @property
    def provider(self) -> Any:
        if self._provider is None:
            from cloud_gpu_controller.providers.factory import build_provider

            self._provider = build_provider(self.config, self.base_dir, self.policy_store, role="controller")
        return self._provider

    def price_book(self) -> PriceBook:
        provider = self.provider
        return PriceBook(offers=provider.list_gpu_offers(), storage=provider.storage_rates())

    # ----------------------------------------------------------------- service
    def serve(self, host: str | None = None, port: int | None = None) -> RunningServer:
        import cloud_gpu_controller.routes  # noqa: F401  (registers routes)

        return RunningServer(self, host or self.config.service.host,
                             self.config.service.port if port is None else port).start()

    def run_forever(self, stop: threading.Event | None = None) -> None:
        """Run the scheduler until ``stop`` is set (the HTTP server runs in its own thread)."""
        stop = stop or threading.Event()
        thread = self.start_scheduler()
        try:
            while not stop.wait(3600):
                pass
        finally:
            thread.stop()

    def redacted_config(self) -> dict[str, Any]:
        data = self.config.model_dump(mode="json")
        data["provider"]["runpod"]["api_key_configured"] = self.runpod_credential.configured
        return data

    def audit(self, principal: Principal | None, action: str, detail: dict[str, Any]) -> None:
        with self.db.transaction() as conn:
            conn.execute("INSERT INTO audit_log(actor, action, detail) VALUES (?, ?, ?)",
                         (principal.name if principal else "system", action, json.dumps(detail)))

    def log_exception(self, exc: BaseException) -> None:
        traceback.print_exception(type(exc), exc, exc.__traceback__, file=sys.stderr)

