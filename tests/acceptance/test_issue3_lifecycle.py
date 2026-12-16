"""Frozen acceptance tests for issue #3 (REQ-10..REQ-13). Do not weaken."""

from __future__ import annotations

import ast
import hashlib
import json
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
START = 1_800_000_000


def spec(name: str = "sim-job", **env: str) -> dict:
    data = json.loads((ROOT / "examples" / "job.example.json").read_text(encoding="utf-8"))
    data["name"] = name
    data["inputs"] = []
    data["outputs"] = [{"path": "result/out.txt", "required": True}]
    data["env"] = {"SIM_WORKLOAD_SECONDS": "300", **env}
    return data


def write_config(base: Path, seed: int = 7, **sim: object) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    policy = json.loads((ROOT / "examples" / "policy.example.json").read_text(encoding="utf-8"))
    (base / "policy.json").write_text(json.dumps(policy), encoding="utf-8")
    if os.name == "posix":
        (base / "policy.json").chmod(0o600)
    config = {
        "schema_version": 1,
        "install_id": "simtest01",
        "database": "controller.db",
        "policy": "policy.json",
        "artifacts_dir": "artifacts",
        "provider": {"kind": "simulator",
                     "simulator": {"state": "sim.db", "seed": seed, "start_time": START, **sim}},
        "service": {"host": "127.0.0.1", "port": 0},
    }
    path = base / "admin-config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


def load_app(config: Path):
    from cloud_gpu_controller.app import ControllerApp

    return ControllerApp.from_config_file(config)


def drive(app, job_id: str, *, advance: int = 30, max_iter: int = 400) -> dict:
    from cloud_gpu_controller.lifecycle import FINAL_STATES

    for _ in range(max_iter):
        app.scheduler.run_once()
        job = app.jobs.get(job_id)
        if job.state in FINAL_STATES:
            return job.as_dict()
        app.provider.clock.advance(advance)
    raise AssertionError(f"job did not finish: {app.jobs.get(job_id).as_dict()}")


def instances_for(app, job_id: str) -> list:
    return [r for r in app.provider.all_resources_ever() if job_id in r.name and r.kind == "instance"]


# ---------------------------------------------------------------- REQ-10
@pytest.mark.req("REQ-10")
def test_req10_deterministic_simulated_job_reaches_reconciled(tmp_path: Path) -> None:
    runs = []
    for i in range(2):
        app = load_app(write_config(tmp_path / f"run{i}", seed=11))
        job = app.jobs.submit(spec(), idempotency_key="det")
        final = drive(app, job.job_id)
        events = [e["state"] for e in app.jobs.logs(job.job_id)]
        out = app.jobs.output_path(job.job_id, "result/out.txt")
        runs.append((final["state"], final["outcome"], events, final["charged_micros"],
                     hashlib.sha256(out.read_bytes()).hexdigest()))
        assert final["state"] == "RECONCILED" and final["outcome"] == "succeeded"
        assert final["missing_outputs"] == []
        assert app.budget.ledger.reservation(job.job_id).status == "settled"
        assert app.budget.ledger.exposure() == final["charged_micros"] > 0
        assert [r for r in app.provider.list_resources() if r.status != "terminated"] == []
    assert runs[0] == runs[1]
    assert runs[0][2] == ["RESERVED", "PROVISIONING", "RUNNING", "COLLECTING", "TERMINATING", "TERMINATED",
                          "RECONCILED"]


@pytest.mark.req("REQ-10")
def test_req10_simulator_cannot_access_network(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import cloud_gpu_controller.providers.simulator as sim_module

    tree = ast.parse(Path(sim_module.__file__).read_text(encoding="utf-8"))
    banned = {"socket", "http", "urllib", "requests", "httpx", "ssl", "ftplib", "smtplib", "asyncio"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            assert not {a.name.split(".")[0] for a in node.names} & banned
        if isinstance(node, ast.ImportFrom) and node.module:
            assert node.module.split(".")[0] not in banned
    assert sim_module.SimulatorProvider.billable is False

    def no_network(*args: object, **kwargs: object) -> None:
        raise AssertionError("simulator attempted network access")

    monkeypatch.setattr(socket.socket, "connect", no_network)
    monkeypatch.setattr(socket.socket, "connect_ex", no_network)
    monkeypatch.setattr(socket, "create_connection", no_network)
    monkeypatch.setattr(socket, "getaddrinfo", no_network)
    app = load_app(write_config(tmp_path))
    job = app.jobs.submit(spec(), idempotency_key="offline")
    assert drive(app, job.job_id)["state"] == "RECONCILED"


def _cli(env: dict[str, str], *args: str) -> tuple[int, str]:
    out = subprocess.run([sys.executable, "-m", "cloud_gpu_controller", *args], env=env, capture_output=True,
                         text=True, timeout=120, check=False)
    return out.returncode, out.stdout + out.stderr


@pytest.mark.req("REQ-10")
def test_req10_cli_estimate_submit_status_logs_cancel(tmp_path: Path) -> None:
    config = write_config(tmp_path / "admin")
    app = load_app(config)
    server = app.serve()
    stop = threading.Event()
    scheduler = app.start_scheduler(poll_seconds=0.02)

    def tick() -> None:
        while not stop.is_set():
            app.provider.clock.advance(30)
            time.sleep(0.02)

    ticker = threading.Thread(target=tick, daemon=True)
    ticker.start()
    try:
        token = app.tokens.create("cli-agent", role="agent", projects=["examples"])
        env = {k: v for k, v in os.environ.items() if not k.startswith("CGC_")}
        env.update({"CGC_SERVER": server.url, "CGC_TOKEN": token})
        job_file = tmp_path / "job.json"
        job_file.write_text(json.dumps(spec()), encoding="utf-8")

        code, out = _cli(env, "estimate", str(job_file))
        assert code == 0, out
        assert json.loads(out)["total_usd"]

        code, out = _cli(env, "submit", str(job_file), "--idempotency-key", "cli-1")
        assert code == 0, out
        job_id = json.loads(out)["job_id"]
        code, again = _cli(env, "submit", str(job_file), "--idempotency-key", "cli-1")
        assert code == 0 and json.loads(again)["job_id"] == job_id

        deadline = time.time() + 60
        status = {}
        while time.time() < deadline:
            code, out = _cli(env, "status", job_id)
            assert code == 0, out
            status = json.loads(out)
            if status["state"] == "RECONCILED":
                break
            time.sleep(0.2)
        assert status["state"] == "RECONCILED" and status["outcome"] == "succeeded", status

        code, out = _cli(env, "logs", job_id)
        assert code == 0 and "RUNNING" in out and "RECONCILED" in out

        long_spec = tmp_path / "long.json"
        long_spec.write_text(json.dumps(spec("long-job", SIM_WORKLOAD_SECONDS="1500")), encoding="utf-8")
        code, out = _cli(env, "submit", str(long_spec), "--idempotency-key", "cli-2")
        assert code == 0, out
        second = json.loads(out)["job_id"]
        code, out = _cli(env, "cancel", second)
        assert code == 0, out
        deadline = time.time() + 60
        while time.time() < deadline:
            status = json.loads(_cli(env, "status", second)[1])
            if status["state"] == "RECONCILED":
                break
            time.sleep(0.2)
        assert status["state"] == "RECONCILED" and status["outcome"] == "cancelled", status
    finally:
        stop.set()
        scheduler.stop()
        server.shutdown()


# ---------------------------------------------------------------- REQ-11
@pytest.mark.req("REQ-11")
def test_req11_duplicate_submission_creates_one_job_and_one_instance(tmp_path: Path) -> None:
    config = write_config(tmp_path)
    app = load_app(config)
    ids: list[str] = []
    barrier = threading.Barrier(8)

    def submit() -> None:
        local = load_app(config)
        barrier.wait()
        ids.append(local.jobs.submit(spec(), idempotency_key="dup").job_id)

    threads = [threading.Thread(target=submit) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(60)
    assert len(ids) == 8 and len(set(ids)) == 1
    assert len(app.jobs.list()) == 1
    assert len(app.budget.ledger.reservations()) == 1
    assert drive(app, ids[0])["outcome"] == "succeeded"
    assert len(instances_for(app, ids[0])) == 1


@pytest.mark.req("REQ-11")
def test_req11_ambiguous_create_that_succeeded_is_adopted(tmp_path: Path) -> None:
    app = load_app(write_config(tmp_path))
    app.provider.inject("ambiguous_create", count=1)
    job = app.jobs.submit(spec(), idempotency_key="amb-created")
    final = drive(app, job.job_id)
    assert final["outcome"] == "succeeded"
    assert len(instances_for(app, job.job_id)) == 1
    assert app.provider.create_calls() == 1


@pytest.mark.req("REQ-11")
def test_req11_ambiguous_create_that_failed_is_retried_only_after_confirmed_absence(tmp_path: Path) -> None:
    app = load_app(write_config(tmp_path, consistency_seconds=120))
    app.provider.inject("ambiguous_create_lost", count=1)
    job = app.jobs.submit(spec(), idempotency_key="amb-lost")
    app.scheduler.run_once()  # RESERVED -> PROVISIONING
    app.scheduler.run_once()  # create call: ambiguous, nothing created
    for _ in range(3):  # inside the consistency window: no second create
        app.provider.clock.advance(30)
        app.scheduler.run_once()
        assert app.provider.create_calls() == 1
    final = drive(app, job.job_id)
    assert final["outcome"] == "succeeded"
    assert app.provider.create_calls() == 2
    assert len(instances_for(app, job.job_id)) == 1


@pytest.mark.req("REQ-11")
def test_req11_late_visible_resource_is_not_duplicated(tmp_path: Path) -> None:
    app = load_app(write_config(tmp_path, consistency_seconds=120))
    app.provider.inject("ambiguous_create_hidden", count=1, hidden_seconds=90)
    job = app.jobs.submit(spec(), idempotency_key="amb-hidden")
    final = drive(app, job.job_id)
    assert final["outcome"] == "succeeded"
    assert app.provider.create_calls() == 1
    assert len(instances_for(app, job.job_id)) == 1


@pytest.mark.req("REQ-11")
def test_req11_provider_side_duplicate_is_terminated_and_billed(tmp_path: Path) -> None:
    app = load_app(write_config(tmp_path))
    app.provider.inject("duplicate_create", count=1)
    job = app.jobs.submit(spec(), idempotency_key="dup-provider")
    final = drive(app, job.job_id)
    created = instances_for(app, job.job_id)
    assert len(created) == 2
    assert all(r.status == "terminated" for r in app.provider.list_resources() if job.job_id in r.name)
    assert final["charged_micros"] == sum(app.provider.billing(r.provider_id, 0, 2**40).amount_micros
                                          for r in created)


# ---------------------------------------------------------------- REQ-12
def _crash_points() -> list[str]:
    from cloud_gpu_controller.faults import CRASH_POINTS

    return list(CRASH_POINTS)


@pytest.mark.req("REQ-12")
def test_req12_crash_points_cover_every_transition() -> None:
    from cloud_gpu_controller.lifecycle import FINAL_STATES, JobState

    points = _crash_points()
    for state in JobState:
        if state in FINAL_STATES or state == JobState.SUBMITTED:
            continue
        assert any(p.startswith(f"{state.value}:") for p in points), state
    assert any(p.endswith(":after_provider_call") for p in points)
    assert any(p.endswith(":before_commit") for p in points)


@pytest.mark.req("REQ-12")
@pytest.mark.parametrize("point", _crash_points())
def test_req12_injected_crash_recovers(tmp_path: Path, point: str) -> None:
    from cloud_gpu_controller.faults import CrashPlan, InjectedCrash

    config = write_config(tmp_path)
    app = load_app(config)
    job = app.jobs.submit(spec(), idempotency_key="crash")
    app.scheduler.crash_plan = CrashPlan({point})
    crashed = False
    for _ in range(400):
        try:
            app.scheduler.run_once()
        except InjectedCrash:
            crashed = True
            break
        app.provider.clock.advance(30)
    assert crashed, f"crash point {point} never reached"
    app.db.close()
    recovered = load_app(config)  # fresh process state: new connections, new provider object
    final = drive(recovered, job.job_id)
    assert final["state"] == "RECONCILED"
    assert final["outcome"] == "succeeded", final
    assert len(instances_for(recovered, job.job_id)) == 1
    assert [r for r in recovered.provider.list_resources() if r.status != "terminated"] == []
    res = recovered.budget.ledger.reservation(job.job_id)
    assert res.status == "settled" and res.latest_charge_micros == final["charged_micros"]


# ---------------------------------------------------------------- REQ-13
@pytest.mark.req("REQ-13")
def test_req13_reservation_held_until_billing_confirmed(tmp_path: Path) -> None:
    app = load_app(write_config(tmp_path, billing_delay_seconds=1800))
    job = app.jobs.submit(spec(), idempotency_key="billing")
    reserved = app.budget.ledger.reservation(job.job_id).total_micros
    seen_terminated = False
    for _ in range(400):
        app.scheduler.run_once()
        current = app.jobs.get(job.job_id)
        if current.state == "TERMINATED":
            seen_terminated = True
            assert app.budget.ledger.reservation(job.job_id).status == "held"
            assert app.budget.ledger.exposure() == reserved
        if current.state == "RECONCILED":
            break
        app.provider.clock.advance(30)
    assert seen_terminated
    final = app.jobs.get(job.job_id).as_dict()
    assert final["state"] == "RECONCILED"
    assert app.budget.ledger.exposure() == final["charged_micros"] < reserved


@pytest.mark.req("REQ-13")
def test_req13_unconfirmed_termination_keeps_reservation(tmp_path: Path) -> None:
    app = load_app(write_config(tmp_path))
    app.provider.inject("terminate_fail", count=1000)
    job = app.jobs.submit(spec(), idempotency_key="stuck")
    reserved = app.budget.ledger.reservation(job.job_id).total_micros
    for _ in range(120):
        app.scheduler.run_once()
        app.provider.clock.advance(30)
    current = app.jobs.get(job.job_id)
    assert current.state == "TERMINATING"
    assert app.budget.ledger.reservation(job.job_id).status == "held"
    assert app.budget.ledger.exposure() >= reserved
    app.provider.clear_faults()
    assert drive(app, job.job_id)["state"] == "RECONCILED"
