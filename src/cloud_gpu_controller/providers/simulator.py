"""Explicit offline simulator provider.

The simulator is a separate provider, never a stand-in hidden inside another adapter.
It keeps all state in one SQLite file (resources, faults, call log and a shared virtual
clock), so the controller, the supervisor and tests in other processes see the same world.
It does no network I/O, and its imports are checked by the test suite.

Behaviour is deterministic for a given seed and sequence of calls:

* an instance is ``pending`` for ``boot_seconds``, then ``running``;
* a started workload runs for ``SIM_WORKLOAD_SECONDS`` (job env) virtual seconds, then
  exits with ``SIM_EXIT_CODE`` (default 0) and writes deterministic output files;
  with a container runtime attached (issue #6) the real container runs instead;
* charges accrue per second (compute plus container disk, or volume size) and become
  final ``billing_delay_seconds`` after termination;
* ``stop_at`` stops an instance provider-side (it keeps billing disk), as RunPod does;
* virtual time moves only through ``clock.advance`` unless ``time_scale`` makes it run at
  that many virtual seconds per real second (a standalone application needs this).

Faults are injected with :meth:`SimulatorProvider.inject` and persist in the state file.
A ``role="supervisor"`` simulator models the supervisor's restricted credential: it can
list, terminate, delete and read billing, but every create is refused.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from cloud_gpu_controller.clock import VirtualClock
from cloud_gpu_controller.db import Database
from cloud_gpu_controller.money import ceil_div, rate_cost_micros
from cloud_gpu_controller.paths import atomic_write, safe_join, scan_tree
from cloud_gpu_controller.providers.base import (
    AccountBalance,
    AmbiguousCreateError,
    BillingStatement,
    FileEntry,
    GpuOffer,
    InstanceRequest,
    Provider,
    ProviderError,
    ProviderResource,
    ProviderUnavailableError,
    ResourceKind,
    ResourceStatus,
    StorageRates,
    WorkloadSpec,
    WorkloadStatus,
)

DEFAULT_CATALOG: dict[str, int] = {
    "NVIDIA RTX A4000": 250_000,
    "NVIDIA RTX A5000": 290_000,
    "NVIDIA GeForce RTX 4090": 690_000,
    "NVIDIA A100 80GB PCIe": 1_640_000,
}
CONTAINER_DISK_MICROS_PER_GB_HOUR = 137   # $0.10/GB/month
VOLUME_MICROS_PER_GB_HOUR = 96            # $0.07/GB/month
FAULTS = (
    "ambiguous_create", "ambiguous_create_lost", "ambiguous_create_hidden", "duplicate_create", "create_fail",
    "terminate_fail", "delete_volume_fail", "outage", "billing_unavailable", "read_fail", "leave_volume",
    "corrupt_read",
)

_SCHEMA = [
    """CREATE TABLE IF NOT EXISTS sim_meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS sim_resources (
        provider_id TEXT PRIMARY KEY, kind TEXT NOT NULL, name TEXT NOT NULL, status TEXT NOT NULL,
        created_at INTEGER NOT NULL, visible_at INTEGER NOT NULL, stopped_at INTEGER, terminated_at INTEGER,
        gpu_type TEXT, gpu_count INTEGER, rate_micros INTEGER, container_disk_gb INTEGER, size_gb INTEGER,
        stop_at INTEGER, image TEXT, request_json TEXT NOT NULL DEFAULT '{}',
        workload_json TEXT, workload_started_at INTEGER, workload_seconds INTEGER, exit_code INTEGER,
        manifest_json TEXT, managed_by TEXT NOT NULL DEFAULT 'controller')""",
    """CREATE TABLE IF NOT EXISTS sim_faults (name TEXT PRIMARY KEY, remaining INTEGER NOT NULL,
        params TEXT NOT NULL DEFAULT '{}')""",
    """CREATE TABLE IF NOT EXISTS sim_calls (id INTEGER PRIMARY KEY AUTOINCREMENT, op TEXT NOT NULL,
        at INTEGER NOT NULL, detail TEXT NOT NULL DEFAULT '')""",
]

WorkloadRunner = Callable[[Path, WorkloadSpec, str], tuple[int, str]]


class SimulatorProvider(Provider):
    name = "simulator"
    billable = False

    def __init__(self, state_path: str | Path, *, seed: int = 0, start_time: int | None = None,
                 boot_seconds: int = 60, billing_delay_seconds: int = 300, consistency_seconds: int = 60,
                 default_workload_seconds: int = 120, catalog: dict[str, int] | None = None,
                 balance_micros: int = 50_000_000, runtime: WorkloadRunner | None = None,
                 role: str = "controller", transfer_bytes_per_second: int = 0,
                 time_scale: int | None = None) -> None:
        if role not in ("controller", "supervisor"):
            raise ValueError(f"unknown credential role {role!r}")
        self.role = role
        self.state_path = Path(state_path)
        self.db = Database(self.state_path)
        self.clock = VirtualClock(self.state_path, start=start_time, time_scale=time_scale)
        self.seed = seed
        self.boot_seconds = boot_seconds
        self.billing_delay_seconds = billing_delay_seconds
        self.consistency_seconds = consistency_seconds
        self.default_workload_seconds = default_workload_seconds
        self.catalog = dict(catalog or DEFAULT_CATALOG)
        self.balance_micros = balance_micros
        self.runtime = runtime
        self.transfer_bytes_per_second = transfer_bytes_per_second
        self.workspace_root = self.state_path.parent / (self.state_path.stem + "-workspaces")
        with self.db.transaction() as conn:
            for stmt in _SCHEMA:
                conn.execute(stmt)
            conn.execute("INSERT OR IGNORE INTO sim_meta(key, value) VALUES ('counter', '0')")
            conn.execute("INSERT OR IGNORE INTO sim_meta(key, value) VALUES ('seed', ?)", (str(seed),))

    def __repr__(self) -> str:
        return f"SimulatorProvider(state={self.state_path.name!r}, seed={self.seed}, role={self.role!r})"

    def _require_create_scope(self) -> None:
        if self.role != "controller":
            raise ProviderError(f"credential role {self.role!r} may not create resources")

    # ----------------------------------------------------------------- faults and introspection
    def inject(self, fault: str, *, count: int = 1, **params: Any) -> None:
        if fault not in FAULTS:
            raise ValueError(f"unknown simulator fault {fault!r}")
        with self.db.transaction() as conn:
            conn.execute("INSERT OR REPLACE INTO sim_faults(name, remaining, params) VALUES (?, ?, ?)",
                         (fault, count, json.dumps(params)))

    def clear_faults(self) -> None:
        with self.db.transaction() as conn:
            conn.execute("DELETE FROM sim_faults")

    def _take_fault(self, conn: Any, fault: str) -> dict[str, Any] | None:
        row = conn.execute("SELECT remaining, params FROM sim_faults WHERE name = ?", (fault,)).fetchone()
        if row is None or row["remaining"] <= 0:
            return None
        conn.execute("UPDATE sim_faults SET remaining = remaining - 1 WHERE name = ?", (fault,))
        return json.loads(row["params"])

    def _peek_fault(self, fault: str) -> bool:
        row = self.db.conn.execute("SELECT remaining FROM sim_faults WHERE name = ?", (fault,)).fetchone()
        return row is not None and row["remaining"] > 0

    def _call(self, conn: Any, op: str, detail: str = "") -> None:
        conn.execute("INSERT INTO sim_calls(op, at, detail) VALUES (?, ?, ?)", (op, self.clock.now(), detail))

    def _check_outage(self) -> None:
        if self._peek_fault("outage"):
            with self.db.transaction() as conn:
                self._take_fault(conn, "outage")
            raise ProviderUnavailableError("simulated provider outage")

    def create_calls(self) -> int:
        return int(self.db.conn.execute("SELECT COUNT(*) FROM sim_calls WHERE op = 'create_instance'").fetchone()[0])

    def calls(self, op: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM sim_calls" + (" WHERE op = ?" if op else "") + " ORDER BY id"
        return [dict(r) for r in self.db.conn.execute(sql, (op,) if op else ())]

    def all_resources_ever(self) -> list[ProviderResource]:
        rows = self.db.conn.execute("SELECT * FROM sim_resources ORDER BY created_at, provider_id").fetchall()
        return [self._to_resource(r) for r in rows]

    def add_unmanaged_resource(self, name: str, kind: str = "instance", size_gb: int = 20) -> str:
        """Create a resource the controller does not own (someone else's pod or volume)."""
        with self.db.transaction() as conn:
            pid = self._next_id(conn, "ext")
            now = self.clock.now()
            conn.execute(
                "INSERT INTO sim_resources(provider_id, kind, name, status, created_at, visible_at, gpu_type, "
                "gpu_count, rate_micros, container_disk_gb, size_gb, managed_by) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                (pid, kind, name, "running", now, now, "NVIDIA RTX A4000" if kind == "instance" else None,
                 1 if kind == "instance" else None, 250_000 if kind == "instance" else None,
                 10 if kind == "instance" else None, size_gb if kind == "volume" else None, "someone-else"),
            )
        return pid

    # ----------------------------------------------------------------- catalogue, balance
    def list_gpu_offers(self) -> list[GpuOffer]:
        self._check_outage()
        now = self.clock.now()
        return [GpuOffer(gpu_type=g, gpu_count=n, hourly_rate_micros=rate * n, quoted_at=now, source="simulator")
                for g, rate in sorted(self.catalog.items()) for n in (1, 2, 4)]

    def storage_rates(self) -> StorageRates:
        self._check_outage()
        return StorageRates(CONTAINER_DISK_MICROS_PER_GB_HOUR, VOLUME_MICROS_PER_GB_HOUR, self.clock.now(),
                            "simulator")

    def account_balance(self) -> AccountBalance:
        self._check_outage()
        return AccountBalance(self.balance_micros, "PREPAID", self.clock.now())

    # ----------------------------------------------------------------- resources
    def _next_id(self, conn: Any, prefix: str) -> str:
        counter = int(conn.execute("SELECT value FROM sim_meta WHERE key = 'counter'").fetchone()[0]) + 1
        conn.execute("UPDATE sim_meta SET value = ? WHERE key = 'counter'", (str(counter),))
        digest = hashlib.sha256(f"{self.seed}:{counter}".encode()).hexdigest()[:10]
        return f"{prefix}-{digest}"

    def create_instance(self, request: InstanceRequest) -> ProviderResource:
        self._require_create_scope()
        self._check_outage()
        if request.gpu_type not in self.catalog:
            raise ProviderError(f"unknown GPU type {request.gpu_type!r}")
        rate = self.catalog[request.gpu_type] * request.gpu_count
        if request.max_hourly_rate_micros and rate > request.max_hourly_rate_micros:
            raise ProviderError("price above requested maximum")
        failure: ProviderError | None = None
        created: list[str] = []
        with self.db.transaction() as conn:
            self._call(conn, "create_instance", request.name)
            if self._take_fault(conn, "create_fail") is not None:
                failure = ProviderError("simulated create failure (nothing created)")
            elif self._take_fault(conn, "ambiguous_create_lost") is not None:
                failure = AmbiguousCreateError("simulated timeout; request lost before reaching provider")
            else:
                hidden = self._take_fault(conn, "ambiguous_create_hidden")
                ambiguous = self._take_fault(conn, "ambiguous_create") is not None
                copies = 2 if self._take_fault(conn, "duplicate_create") is not None else 1
                now = self.clock.now()
                visible_at = now + int(hidden.get("hidden_seconds", 60)) if hidden is not None else now
                for _ in range(copies):
                    pid = self._next_id(conn, "pod")
                    conn.execute(
                        "INSERT INTO sim_resources(provider_id, kind, name, status, created_at, visible_at,"
                        " gpu_type, gpu_count, rate_micros, container_disk_gb, stop_at, image, request_json)"
                        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (pid, "instance", request.name, "pending", now, visible_at, request.gpu_type,
                         request.gpu_count, rate, request.container_disk_gb, request.stop_at, request.image,
                         json.dumps({"command": list(request.command), "env": dict(request.env)})),
                    )
                    created.append(pid)
                if hidden is not None or ambiguous:
                    failure = AmbiguousCreateError("simulated timeout after the provider accepted the request")
        if failure is not None:
            raise failure
        resource = self.get_resource(created[0])
        assert resource is not None
        return resource

    def create_volume(self, name: str, size_gb: int) -> ProviderResource:
        self._require_create_scope()
        self._check_outage()
        with self.db.transaction() as conn:
            self._call(conn, "create_volume", name)
            pid = self._next_id(conn, "vol")
            now = self.clock.now()
            conn.execute("INSERT INTO sim_resources(provider_id, kind, name, status, created_at, visible_at,"
                         " size_gb) VALUES (?,?,?,?,?,?,?)", (pid, "volume", name, "running", now, now, size_gb))
        resource = self.get_resource(pid)
        assert resource is not None
        return resource

    def _status(self, row: Any, now: int) -> ResourceStatus:
        if row["terminated_at"] is not None:
            return ResourceStatus.TERMINATED
        if row["kind"] == "volume":
            return ResourceStatus.RUNNING
        if row["stopped_at"] is not None or (row["stop_at"] is not None and now >= row["stop_at"]):
            return ResourceStatus.EXITED
        if now < row["created_at"] + self.boot_seconds:
            return ResourceStatus.PENDING
        return ResourceStatus.RUNNING

    def _to_resource(self, row: Any) -> ProviderResource:
        now = self.clock.now()
        return ProviderResource(
            provider_id=row["provider_id"], kind=ResourceKind(row["kind"]), name=row["name"],
            status=self._status(row, now), created_at=row["created_at"], hourly_rate_micros=row["rate_micros"],
            size_gb=row["size_gb"] if row["kind"] == "volume" else row["container_disk_gb"],
        )

    def list_resources(self) -> list[ProviderResource]:
        self._check_outage()
        now = self.clock.now()
        rows = self.db.conn.execute("SELECT * FROM sim_resources WHERE visible_at <= ? ORDER BY created_at, "
                                    "provider_id", (now,)).fetchall()
        return [self._to_resource(r) for r in rows]

    def get_resource(self, provider_id: str) -> ProviderResource | None:
        self._check_outage()
        row = self.db.conn.execute("SELECT * FROM sim_resources WHERE provider_id = ? AND visible_at <= ?",
                                   (provider_id, self.clock.now())).fetchone()
        return None if row is None else self._to_resource(row)

    def _terminate(self, provider_id: str, kind: str, fault: str) -> None:
        self._check_outage()
        with self.db.transaction() as conn:
            self._call(conn, f"terminate_{kind}", provider_id)
            failed = self._take_fault(conn, fault) is not None
            # leave_volume: the provider acknowledges the delete but the volume stays (and keeps billing)
            left = kind == "volume" and not failed and self._take_fault(conn, "leave_volume") is not None
        if failed:
            raise ProviderError(f"simulated {kind} termination failure")
        if left:
            return
        with self.db.transaction() as conn:
            row = conn.execute("SELECT * FROM sim_resources WHERE provider_id = ?", (provider_id,)).fetchone()
            if row is None or row["terminated_at"] is not None:
                return  # already gone: idempotent
            if row["kind"] != kind:
                raise ProviderError(f"{provider_id} is not a {kind}")
            conn.execute("UPDATE sim_resources SET terminated_at = ?, status = 'terminated' WHERE provider_id = ?",
                         (self.clock.now(), provider_id))
        shutil.rmtree(self.workspace_root / provider_id, ignore_errors=True)

    def terminate_instance(self, provider_id: str) -> None:
        self._terminate(provider_id, "instance", "terminate_fail")

    def delete_volume(self, provider_id: str) -> None:
        self._terminate(provider_id, "volume", "delete_volume_fail")

    def billing(self, provider_id: str, since: int, until: int) -> BillingStatement:
        self._check_outage()
        if self._peek_fault("billing_unavailable"):
            with self.db.transaction() as conn:
                self._take_fault(conn, "billing_unavailable")
            raise ProviderUnavailableError("simulated billing API outage")
        now = self.clock.now()
        row = self.db.conn.execute("SELECT * FROM sim_resources WHERE provider_id = ?", (provider_id,)).fetchone()
        if row is None:
            return BillingStatement(provider_id, 0, True, now)
        end = row["terminated_at"] if row["terminated_at"] is not None else now
        seconds = max(end - row["created_at"], 0)
        if row["kind"] == "instance":
            compute_end = end
            if row["stop_at"] is not None and row["stop_at"] < end:
                compute_end = max(row["stop_at"], row["created_at"])  # stopped: disk only
            amount = rate_cost_micros(row["rate_micros"], max(compute_end - row["created_at"], 0))
            amount += ceil_div(row["container_disk_gb"] * CONTAINER_DISK_MICROS_PER_GB_HOUR * seconds, 3600)
        else:
            amount = ceil_div(row["size_gb"] * VOLUME_MICROS_PER_GB_HOUR * seconds, 3600)
        final = row["terminated_at"] is not None and now >= row["terminated_at"] + self.billing_delay_seconds
        return BillingStatement(provider_id, amount, final, min(now, end))

    # ----------------------------------------------------------------- workload channel
    def _running_row(self, provider_id: str) -> Any:
        self._check_outage()
        row = self.db.conn.execute("SELECT * FROM sim_resources WHERE provider_id = ?", (provider_id,)).fetchone()
        if row is None or row["kind"] != "instance":
            raise ProviderError(f"no such instance {provider_id}")
        if self._status(row, self.clock.now()) != ResourceStatus.RUNNING:
            raise ProviderError(f"instance {provider_id} is not running")
        return row

    def _workspace(self, provider_id: str) -> Path:
        return self.workspace_root / provider_id

    def upload_file(self, provider_id: str, path: str, data: bytes) -> None:
        self._running_row(provider_id)
        atomic_write(safe_join(self._workspace(provider_id) / "inputs", path), data)

    def start_workload(self, provider_id: str, spec: WorkloadSpec) -> None:
        row = self._running_row(provider_id)
        if row["workload_started_at"] is not None:
            return  # idempotent
        env = dict(spec.env)
        seconds = int(env.get("SIM_WORKLOAD_SECONDS", self.default_workload_seconds))
        with self.db.transaction() as conn:
            conn.execute(
                "UPDATE sim_resources SET workload_json = ?, workload_started_at = ?, workload_seconds = ? "
                "WHERE provider_id = ? AND workload_started_at IS NULL",
                (json.dumps({"command": list(spec.command), "env": env, "outputs": list(spec.outputs),
                             "checkpoint_dir": spec.checkpoint_dir}), self.clock.now(), seconds, provider_id),
            )

    def workload_status(self, provider_id: str) -> WorkloadStatus:
        row = self._running_row(provider_id)
        if row["workload_started_at"] is None:
            return WorkloadStatus("not_started", None)
        if row["exit_code"] is not None:
            return WorkloadStatus("exited", row["exit_code"], self._manifest(row), "")
        if self.clock.now() < row["workload_started_at"] + row["workload_seconds"]:
            return WorkloadStatus("running", None)
        workload = json.loads(row["workload_json"])
        spec = WorkloadSpec(tuple(workload["command"]), tuple(sorted(workload["env"].items())),
                            tuple(workload["outputs"]), workload.get("checkpoint_dir"))
        workspace = self._workspace(provider_id)
        if self.runtime is not None:
            exit_code, log = self.runtime(workspace, spec, row["image"] or "")
        else:
            exit_code, log = self._synthetic_run(workspace, spec, row)
        manifest = [{"path": rel, "sha256": sha, "size": size} for rel, sha, size in scan_tree(workspace / "outputs")]
        with self.db.transaction() as conn:
            conn.execute("UPDATE sim_resources SET exit_code = ?, manifest_json = ? WHERE provider_id = ? "
                         "AND exit_code IS NULL", (exit_code, json.dumps(manifest), provider_id))
        (workspace / "workload.log").write_text(log, encoding="utf-8")
        fresh = self.db.conn.execute("SELECT * FROM sim_resources WHERE provider_id = ?", (provider_id,)).fetchone()
        return WorkloadStatus("exited", fresh["exit_code"], self._manifest(fresh), log[-4000:])

    def _synthetic_run(self, workspace: Path, spec: WorkloadSpec, row: Any) -> tuple[int, str]:
        """Deterministic stand-in workload. Knobs (job env): SIM_EXIT_CODE, SIM_OUTPUT_BYTES (pad
        each output to exactly N bytes), SIM_CHECKPOINT_SECONDS (one checkpoint file per period),
        SIM_SYMLINK_TARGET / SIM_SYMLINK_DIR (write outputs as symlinks escaping the workspace,
        as a hostile workload could)."""
        env = dict(spec.env)
        exit_code = int(env.get("SIM_EXIT_CODE", "0"))
        self._synthetic_checkpoints(workspace, spec, row, int(row["workload_seconds"]))
        if exit_code == 0:
            outputs = workspace / "outputs"
            for rel in spec.outputs:
                if env.get("SIM_SYMLINK_DIR"):
                    first = outputs / rel.split("/")[0]
                    if not first.exists() and not first.is_symlink():
                        outputs.mkdir(parents=True, exist_ok=True)
                        os.symlink(env["SIM_SYMLINK_DIR"], first, target_is_directory=True)
                    continue
                if env.get("SIM_SYMLINK_TARGET"):
                    link = safe_join(outputs, rel)
                    link.parent.mkdir(parents=True, exist_ok=True)
                    os.symlink(env["SIM_SYMLINK_TARGET"], link)
                    continue
                content = (f"simulated output\npath={rel}\nseed={self.seed}\n"
                           f"command={hashlib.sha256(json.dumps(spec.command).encode()).hexdigest()}\n").encode()
                if env.get("SIM_OUTPUT_BYTES"):
                    size = int(env["SIM_OUTPUT_BYTES"])
                    filler = hashlib.sha256(f"{self.seed}:{rel}".encode()).hexdigest().encode()
                    content = (content + filler * (size // len(filler) + 1))[:size]
                atomic_write(safe_join(outputs, rel), content)
        return exit_code, f"simulated workload exited with {exit_code}\n"

    def _synthetic_checkpoints(self, workspace: Path, spec: WorkloadSpec, row: Any, elapsed: int) -> None:
        period = int(dict(spec.env).get("SIM_CHECKPOINT_SECONDS", "0"))
        if not spec.checkpoint_dir or period <= 0:
            return
        for step in range(1, min(elapsed, int(row["workload_seconds"])) // period + 1):
            path = safe_join(workspace / "outputs", f"{spec.checkpoint_dir}/step-{step:04d}.bin")
            if not path.exists():
                atomic_write(path, f"checkpoint {step} seed {self.seed}\n".encode() * 64)

    def output_manifest(self, provider_id: str) -> tuple[FileEntry, ...]:
        row = self._running_row(provider_id)
        workspace = self._workspace(provider_id)
        if row["workload_started_at"] is not None and row["exit_code"] is None and self.runtime is None:
            workload = json.loads(row["workload_json"])
            spec = WorkloadSpec(tuple(workload["command"]), tuple(sorted(workload["env"].items())),
                                tuple(workload["outputs"]), workload.get("checkpoint_dir"))
            self._synthetic_checkpoints(workspace, spec, row, self.clock.now() - row["workload_started_at"])
        return tuple(FileEntry(rel, sha, size) for rel, sha, size in scan_tree(workspace / "outputs"))

    @staticmethod
    def _manifest(row: Any) -> tuple[FileEntry, ...]:
        return tuple(FileEntry(m["path"], m["sha256"], m["size"]) for m in json.loads(row["manifest_json"] or "[]"))

    def read_file(self, provider_id: str, path: str, offset: int, length: int) -> bytes:
        """Read part of a workload output. ``read_fail`` (optional ``skip``: successful reads
        before it fires) interrupts the transfer; ``corrupt_read`` flips a byte. With
        ``transfer_bytes_per_second`` each read takes virtual time, like real egress."""
        self._running_row(provider_id)
        with self.db.transaction() as conn:
            row = conn.execute("SELECT remaining, params FROM sim_faults WHERE name = 'read_fail'").fetchone()
            fail = False
            if row is not None and row["remaining"] > 0:
                params = json.loads(row["params"])
                if int(params.get("skip", 0)) > 0:
                    params["skip"] = int(params["skip"]) - 1
                    conn.execute("UPDATE sim_faults SET params = ? WHERE name = 'read_fail'", (json.dumps(params),))
                else:
                    fail = self._take_fault(conn, "read_fail") is not None
        if fail:
            raise ProviderUnavailableError("simulated transfer interruption")
        target = safe_join(self._workspace(provider_id) / "outputs", path)
        with open(target, "rb") as fh:
            fh.seek(offset)
            data = fh.read(length)
        with self.db.transaction() as conn:
            if data and self._take_fault(conn, "corrupt_read") is not None:
                data = bytes([data[0] ^ 0xFF]) + data[1:]
            self._call(conn, "read_file", f"{path}@{offset}+{len(data)}")
        if self.transfer_bytes_per_second and data:
            self.clock.advance(ceil_div(len(data), self.transfer_bytes_per_second))
        return data
