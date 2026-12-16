"""Unit and integration tests for leases, emergency stop and supervisor helpers (not frozen)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.unit.helpers import example_spec, write_config


def _spec(name: str = "unit", **env: str) -> dict:
    data = example_spec(name, **env)
    data["inputs"] = []
    data["outputs"] = [{"path": "result/out.txt", "required": True}]
    return data


def test_lease_acquire_renew_takeover_and_release(tmp_path: Path) -> None:
    from cloud_gpu_controller.db import open_database
    from cloud_gpu_controller.leases import LeaseStore

    db = open_database(tmp_path / "c.db")
    wall = [100.0]
    leases = LeaseStore(db, lambda: wall[0])
    assert leases.acquire("x", "a", 10)
    first = leases.get("x")
    assert leases.acquire("x", "a", 10)  # renew keeps acquired_at
    assert leases.get("x")["acquired_at"] == first["acquired_at"]
    assert not leases.acquire("x", "b", 10)
    wall[0] += 10.5
    assert leases.holder("x") is None
    assert leases.acquire("x", "b", 10) and leases.holder("x") == "b"
    leases.release("x", "a")  # not the holder: no effect
    assert leases.holder("x") == "b"
    leases.release("x", "b")
    assert leases.get("x") is None
    actions = [r[0] for r in db.conn.execute("SELECT action FROM audit_log")]
    assert actions.count("lease_acquired") == 2


def test_job_id_from_name() -> None:
    from cloud_gpu_controller.supervisor import job_id_from_name

    assert job_id_from_name("cgc-inst01-j123abc-i", "inst01") == "j123abc"
    assert job_id_from_name("cgc-inst01-j-with-dash-v", "inst01") == "j-with-dash"
    assert job_id_from_name("cgc-other1-j1-i", "inst01") is None
    assert job_id_from_name("cgc-inst01-", "inst01") is None
    assert job_id_from_name("someone-elses", "inst01") is None


def test_emergency_stop_requires_reason_and_is_audited(tmp_path: Path) -> None:
    from cloud_gpu_controller.db import open_database
    from cloud_gpu_controller.emergency import clear_emergency_stop, emergency_stop_reason, set_emergency_stop

    db = open_database(tmp_path / "c.db")
    with pytest.raises(ValueError):
        set_emergency_stop(db, "   ", actor="t")
    set_emergency_stop(db, " drill ", actor="t")
    assert emergency_stop_reason(db) == "drill"
    clear_emergency_stop(db, actor="t")
    assert emergency_stop_reason(db) is None
    actions = [r[0] for r in db.conn.execute("SELECT action FROM audit_log ORDER BY id")]
    assert actions == ["emergency_stop_set", "emergency_stop_cleared"]


def test_emergency_stop_route_rejects_empty_reason(tmp_path: Path) -> None:
    from cloud_gpu_controller.app import ControllerApp
    from cloud_gpu_controller.client import ServiceClient, ServiceError

    app = ControllerApp.from_config_file(write_config(tmp_path))
    server = app.serve()
    try:
        admin = ServiceClient(server.url, app.tokens.create("ops", role="admin", projects=["*"]))
        with pytest.raises(ServiceError) as err:
            admin.call("POST", "/v1/admin/emergency-stop", {"reason": ""})
        assert err.value.status == 400
        admin.call("POST", "/v1/admin/emergency-stop", {"reason": "x"})
        alerts = admin.call("GET", "/v1/admin/alerts")["alerts"]
        assert any("emergency stop set" in a["message"] for a in alerts)
    finally:
        server.shutdown()


def test_supervisor_without_lease_returns_none_and_status_reports(tmp_path: Path) -> None:
    from cloud_gpu_controller.supervisor import SupervisorApp

    config = write_config(tmp_path)
    a = SupervisorApp.from_config_file(config, holder="a")
    b = SupervisorApp.from_config_file(config, holder="b")
    assert a.run_once() is not None
    assert b.run_once() is None
    status = b.status()
    assert status["supervisor_lease"]["holder"] == "a"
    assert status["emergency_stop"] is None and status["active_jobs"] == []


def test_supervisor_alerts_once_when_controller_heartbeat_is_lost(tmp_path: Path) -> None:
    from cloud_gpu_controller.app import ControllerApp
    from cloud_gpu_controller.leases import CONTROLLER, LeaseStore
    from cloud_gpu_controller.supervisor import SupervisorApp

    config = write_config(tmp_path)
    app = ControllerApp.from_config_file(config)
    app.jobs.submit(_spec(), idempotency_key="hb")
    wall = [1_000.0]
    LeaseStore(app.db, lambda: wall[0]).heartbeat(CONTROLLER, "ctl", 30)
    sup = SupervisorApp.from_config_file(config, holder="s", wall_clock=lambda: wall[0])
    sup.run_once()
    assert not [r for r in app.db.conn.execute("SELECT message FROM alerts") if "heartbeat" in r[0]]
    wall[0] += 31
    sup.run_once()
    sup.run_once()
    messages = [r[0] for r in app.db.conn.execute("SELECT message FROM alerts")]
    assert sum("heartbeat lost" in m for m in messages) == 1


def test_controller_scheduler_thread_writes_heartbeat(tmp_path: Path) -> None:
    import time

    from cloud_gpu_controller.app import ControllerApp
    from cloud_gpu_controller.leases import CONTROLLER, LeaseStore

    app = ControllerApp.from_config_file(write_config(tmp_path))
    thread = app.start_scheduler(poll_seconds=0.02)
    try:
        deadline = time.time() + 10
        while LeaseStore(app.db).get(CONTROLLER) is None and time.time() < deadline:
            time.sleep(0.02)
    finally:
        thread.stop()
    assert LeaseStore(app.db).holder(CONTROLLER) is not None


def test_supervisor_simulator_role_is_validated(tmp_path: Path) -> None:
    from cloud_gpu_controller.providers.simulator import SimulatorProvider

    with pytest.raises(ValueError):
        SimulatorProvider(tmp_path / "s.db", role="root")
    assert "supervisor" in repr(SimulatorProvider(tmp_path / "s.db", role="supervisor"))


def test_supervisor_cli_once_reports_json(tmp_path: Path) -> None:
    from typer.testing import CliRunner

    from cloud_gpu_controller.cli import app as cli

    config = write_config(tmp_path)
    result = CliRunner().invoke(cli, ["supervisor", "run", "--config", str(config), "--once"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.output)
    assert report["emergency_stop"] is None and report["stopped"] == []
    result = CliRunner().invoke(cli, ["supervisor", "emergency-stop", "--config", str(config), "--reason", " "])
    assert result.exit_code == 2
