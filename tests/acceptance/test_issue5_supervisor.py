"""Frozen acceptance tests for issue #5 (REQ-17..REQ-20, plus the cleanup side of the
storage requirements REQ-33..REQ-36). Do not weaken.

Everything runs offline against the simulator. The supervisor is exercised both
in-process (deterministic, with an injected wall clock for leases) and as a separate
operating-system process that survives the death of the client and the controller.
"""

from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
START = 1_800_000_000
INSTALL = "suptest01"
IMAGE = "busybox@sha256:73aaf090f3d85aa34ee199857f03fa3a95c8ede2ffd4cc2cdb5b94e566b11662"
TERMINAL = "terminated"


# ---------------------------------------------------------------- helpers
def spec(name: str = "sup-job", *, volume_gb: int = 0, persistent: bool = False, **env: str) -> dict:
    data = json.loads((ROOT / "examples" / "job.example.json").read_text(encoding="utf-8"))
    data["name"] = name
    data["inputs"] = []
    data["outputs"] = [{"path": "result/out.txt", "required": True}]
    data["resources"]["temp_volume_gb"] = volume_gb
    data["storage"] = {"persistent": persistent}
    data["env"] = {"SIM_WORKLOAD_SECONDS": "300", **env}
    return data


def long_spec(name: str = "long-job", **kw: object) -> dict:
    return spec(name, SIM_WORKLOAD_SECONDS="100000", **kw)  # never finishes before its deadline


def write_config(base: Path, *, seed: int = 5, port: int = 0, supervisor: dict | None = None,
                 policy_changes: dict | None = None, provider: dict | None = None) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    policy = json.loads((ROOT / "examples" / "policy.example.json").read_text(encoding="utf-8"))
    policy.update(policy_changes or {})
    (base / "policy.json").write_text(json.dumps(policy), encoding="utf-8")
    if os.name == "posix":
        (base / "policy.json").chmod(0o600)
    config = {
        "schema_version": 1,
        "install_id": INSTALL,
        "database": "controller.db",
        "policy": "policy.json",
        "artifacts_dir": "artifacts",
        "provider": provider or {"kind": "simulator",
                                 "simulator": {"state": "sim.db", "seed": seed, "start_time": START}},
        "service": {"host": "127.0.0.1", "port": port},
        "scheduler": {"poll_seconds": 0.05, "termination_alert_after": 3},
        "supervisor": {"poll_seconds": 0.05, "lease_seconds": 2, "termination_retry_limit": 3,
                       "orphan_grace_seconds": 120, **(supervisor or {})},
        "alerts": {"file": "alerts.jsonl"},
    }
    path = base / "admin-config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


def load_app(config: Path):
    from cloud_gpu_controller.app import ControllerApp

    return ControllerApp.from_config_file(config)


def load_supervisor(config: Path, **kw: object):
    from cloud_gpu_controller.supervisor import SupervisorApp

    return SupervisorApp.from_config_file(config, **kw)


def run_to(app, job_id: str, state: str, *, advance: int = 30, max_iter: int = 200) -> None:
    for _ in range(max_iter):
        if app.jobs.get(job_id).state == state:
            return
        app.scheduler.run_once()
        if app.jobs.get(job_id).state == state:
            return
        app.provider.clock.advance(advance)
    raise AssertionError(f"job never reached {state}: {app.jobs.get(job_id).as_dict()}")


def sweep_until(sup, app, predicate, *, advance: int = 30, max_iter: int = 300, controller: bool = False) -> None:
    for _ in range(max_iter):
        if controller:
            app.scheduler.run_once()
        sup.run_once()
        if predicate():
            return
        app.provider.clock.advance(advance)
    raise AssertionError("condition never reached")


def resources_named(app, fragment: str) -> list:
    return [r for r in app.provider.all_resources_ever() if fragment in r.name]


def live(app, fragment: str) -> list:
    return [r for r in resources_named(app, fragment) if r.status != TERMINAL]


def orphan_request(job_fragment: str, install: str = INSTALL):
    from cloud_gpu_controller.providers.base import InstanceRequest, owned_name

    return InstanceRequest(name=owned_name(install, job_fragment, "i"), gpu_type="NVIDIA RTX A4000", gpu_count=1,
                           image=IMAGE, command=("true",), container_disk_gb=10, stop_at=START + 10_000_000)


def add_unrelated(app) -> list[str]:
    """Resources this install must never touch: foreign names and another install's prefix."""
    ids = [app.provider.add_unmanaged_resource("someone-elses-pod"),
           app.provider.add_unmanaged_resource("someone-elses-volume", kind="volume")]
    ids.append(app.provider.create_instance(orphan_request("jforeign0001", install="otherinst1")).provider_id)
    ids.append(app.provider.create_volume("cgc-otherinst1-jforeign0001-v", 5).provider_id)
    return ids


def assert_untouched(app, ids: list[str]) -> None:
    by_id = {r.provider_id: r for r in app.provider.all_resources_ever()}
    for pid in ids:
        assert by_id[pid].status != TERMINAL, f"unrelated resource {pid} was touched"
    touched = {c["detail"] for c in app.provider.calls() if c["op"].startswith("terminate_")}
    assert not touched & set(ids), "a terminate/delete call was sent for an unrelated resource"


def alerts(base: Path) -> list[dict]:
    path = base / "alerts.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def critical_for(base: Path, needle: str) -> list[dict]:
    return [a for a in alerts(base) if a["severity"] == "critical" and needle in json.dumps(a)]


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def child_env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith(("CGC_", "RUNPOD_"))}
    env["PYTHONUNBUFFERED"] = "1"
    return env


def cgc(*args: str) -> list[str]:
    return [sys.executable, "-m", "cloud_gpu_controller", *args]


def wait_for(predicate, timeout: float = 60.0, tick=None) -> None:
    end = time.time() + timeout
    while time.time() < end:
        if predicate():
            return
        if tick is not None:
            tick()
        time.sleep(0.1)
    raise AssertionError("timed out waiting for condition")


def kill(proc: subprocess.Popen) -> None:
    if proc.poll() is None:
        proc.kill()
    proc.wait(30)


# ---------------------------------------------------------------- REQ-17
@pytest.mark.req("REQ-17")
def test_req17_deadline_enforced_after_client_controller_and_one_supervisor_are_killed(tmp_path: Path) -> None:
    port = free_port()
    config = write_config(tmp_path, port=port)
    app = load_app(config)
    token = app.tokens.create("agent", role="agent", projects=["examples"])
    url = f"http://127.0.0.1:{port}"
    procs: list[subprocess.Popen] = []
    try:
        controller = subprocess.Popen(cgc("serve", "--config", str(config)), env=child_env(),
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        procs.append(controller)

        def healthy() -> bool:
            from cloud_gpu_controller.client import ServiceClient

            try:
                return ServiceClient(url, None, timeout=2).call("GET", "/v1/health")["status"] == "ok"
            except Exception:  # noqa: BLE001 - not up yet
                return False

        wait_for(healthy)
        client_code = textwrap.dedent("""
            import json, sys, time
            from cloud_gpu_controller.client import ServiceClient
            c = ServiceClient(sys.argv[1], sys.argv[2])
            job = c.call("POST", "/v1/jobs", {"spec": json.loads(sys.argv[3]), "idempotency_key": "req17"})
            print(job["job_id"], flush=True)
            time.sleep(600)
        """)
        client = subprocess.Popen([sys.executable, "-c", client_code, url, token, json.dumps(long_spec())],
                                  env=child_env(), stdout=subprocess.PIPE, text=True)
        procs.append(client)
        job_id = client.stdout.readline().strip()
        assert job_id, "client did not submit"
        kill(client)  # the agent's process dies

        wait_for(lambda: app.jobs.get(job_id).state == "RUNNING", tick=lambda: app.provider.clock.advance(30))
        kill(controller)  # the controller dies too
        job = app.jobs.get(job_id)
        assert job.state == "RUNNING"

        first = subprocess.Popen(cgc("supervisor", "run", "--config", str(config)), env=child_env(),
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        procs.append(first)
        wait_for(lambda: load_supervisor(config).lease_holder() is not None)
        kill(first)  # the first supervisor host dies while holding the lease

        second = subprocess.Popen(cgc("supervisor", "run", "--config", str(config)), env=child_env(),
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        procs.append(second)
        app.provider.clock.set(job.deadline_at + 1)
        wait_for(lambda: app.jobs.get(job_id).state == "RECONCILED", timeout=90,
                 tick=lambda: app.provider.clock.advance(30))
    finally:
        for p in procs:
            kill(p)
    final = app.jobs.get(job_id)
    assert final.outcome == "deadline"
    assert live(app, job_id) == []
    assert app.budget.ledger.reservation(job_id).status == "settled"
    assert len(resources_named(app, job_id)) == 1  # nothing was ever recreated


@pytest.mark.req("REQ-17")
def test_req17_lease_admits_one_supervisor_and_fences_a_stale_one(tmp_path: Path) -> None:
    config = write_config(tmp_path)
    app = load_app(config)
    job = app.jobs.submit(long_spec(), idempotency_key="lease")
    run_to(app, job.job_id, "RUNNING")
    wall = [10_000.0]
    a = load_supervisor(config, holder="sup-a", wall_clock=lambda: wall[0])
    b = load_supervisor(config, holder="sup-b", wall_clock=lambda: wall[0])
    assert a.run_once() is not None
    assert b.run_once() is None
    assert a.lease_holder() == "sup-a" and b.lease_holder() == "sup-a"

    wall[0] += 3  # sup-a stopped renewing; its 2 s lease has expired
    app.provider.clock.set(job.deadline_at + 1)
    assert b.run_once() is not None
    assert b.lease_holder() == "sup-b"
    calls_before = len(app.provider.calls())
    state_before = app.jobs.get(job.job_id).state
    assert a.run_once() is None  # fenced: does nothing at all
    assert len(app.provider.calls()) == calls_before
    assert app.jobs.get(job.job_id).state == state_before

    sweep_until(b, app, lambda: app.jobs.get(job.job_id).state == "RECONCILED")
    assert app.jobs.get(job.job_id).outcome == "deadline"


@pytest.mark.req("REQ-17")
def test_req17_supervisor_needs_no_tokens_and_cannot_create(tmp_path: Path) -> None:
    from cloud_gpu_controller.providers.base import ProviderError

    config = write_config(tmp_path)
    sup = load_supervisor(config)
    with pytest.raises(ProviderError):
        sup.provider.create_instance(orphan_request("jmanual00001"))
    with pytest.raises(ProviderError):
        sup.provider.create_volume(f"cgc-{INSTALL}-jmanual00001-v", 10)
    app = load_app(config)
    assert app.provider.all_resources_ever() == []
    assert app.db.conn.execute("SELECT COUNT(*) FROM principals").fetchone()[0] == 0
    done = subprocess.run(cgc("supervisor", "run", "--config", str(config), "--once"), env=child_env(),
                          capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.req("REQ-17")
def test_req17_supervisor_uses_its_own_restricted_runpod_credential(tmp_path: Path, monkeypatch) -> None:
    from cloud_gpu_controller.providers.base import LiveModeDisabledError, ProviderError

    rates = tmp_path / "rates.json"
    rates.write_text((ROOT / "examples" / "runpod-storage-rates.example.json").read_text(encoding="utf-8"),
                     encoding="utf-8")
    for name in ("controller.key", "supervisor.key"):
        (tmp_path / name).write_text(f"placeholder-{name}", encoding="utf-8")
        if os.name == "posix":
            (tmp_path / name).chmod(0o600)
    runpod = {"api_key_file": "controller.key", "supervisor_api_key_file": "supervisor.key",
              "live_enabled": True, "storage_rates_file": "rates.json"}
    provider = {"kind": "runpod", "runpod": runpod}

    config = write_config(tmp_path, provider=provider)
    with pytest.raises(LiveModeDisabledError):
        load_supervisor(config).provider  # noqa: B018 - live gates closed (policy and environment)

    config = write_config(tmp_path, provider=provider, policy_changes={"live_mode_enabled": True})
    monkeypatch.setenv("CGC_ALLOW_LIVE", "1")
    restricted = load_supervisor(config).provider
    assert restricted.role == "supervisor"
    assert "placeholder" not in repr(restricted)
    with pytest.raises(ProviderError):
        restricted.create_instance(orphan_request("jmanual00002"))  # refused before any request

    no_key = dict(runpod)
    no_key.pop("supervisor_api_key_file")
    config = write_config(tmp_path, provider={"kind": "runpod", "runpod": no_key},
                          policy_changes={"live_mode_enabled": True})
    with pytest.raises(ProviderError):
        load_supervisor(config).provider  # noqa: B018 - never falls back to the controller key


@pytest.mark.req("REQ-17")
def test_req17_operations_docs_cover_supervisor_and_outage_risks() -> None:
    text = (ROOT / "docs" / "operations.md").read_text(encoding="utf-8").lower()
    for needle in ("supervisor", "lease", "emergency stop", "provider outage", "systemd", "restricted"):
        assert needle in text, needle


# ---------------------------------------------------------------- REQ-18
@pytest.mark.req("REQ-18")
def test_req18_controller_crash_and_supervisor_sweeps_create_exactly_once(tmp_path: Path) -> None:
    from cloud_gpu_controller.faults import CrashPlan, InjectedCrash

    config = write_config(tmp_path, supervisor={"orphan_grace_seconds": 0})
    app = load_app(config)
    job = app.jobs.submit(spec(), idempotency_key="crash")
    app.scheduler.crash_plan = CrashPlan({"PROVISIONING:after_provider_call"})
    with pytest.raises(InjectedCrash):
        run_to(app, job.job_id, "RUNNING")
    assert app.provider.create_calls() == 1

    sup = load_supervisor(config)
    for _ in range(10):  # controller is down; the supervisor sweeps aggressively (no grace)
        sup.run_once()
        app.provider.clock.advance(30)
    assert len(live(app, job.job_id)) == 1, "supervisor must not kill an active job's resource"

    restarted = load_app(config)
    sweep_until(sup, restarted, lambda: restarted.jobs.get(job.job_id).state == "RECONCILED", controller=True)
    final = restarted.jobs.get(job.job_id)
    assert final.outcome == "succeeded"
    assert restarted.provider.create_calls() == 1
    assert len(resources_named(restarted, job.job_id)) == 1
    assert live(restarted, job.job_id) == []


@pytest.mark.req("REQ-18")
@pytest.mark.req("REQ-36")
def test_req18_orphan_of_unknown_job_terminated_once_after_grace(tmp_path: Path) -> None:
    config = write_config(tmp_path)
    app = load_app(config)
    orphan = app.provider.create_instance(orphan_request("jghost000001")).provider_id
    unrelated = add_unrelated(app)
    creates = app.provider.create_calls()
    sup = load_supervisor(config)

    sup.run_once()
    app.provider.clock.advance(60)
    sup.run_once()
    assert live(app, "jghost000001"), "orphan terminated before its grace period"
    app.provider.clock.advance(120)
    sup.run_once()
    assert live(app, "jghost000001") == []
    for _ in range(5):  # repeated cleanup is idempotent
        app.provider.clock.advance(30)
        sup.run_once()
    assert [c["detail"] for c in app.provider.calls("terminate_instance")].count(orphan) == 1
    assert app.provider.create_calls() == creates
    assert_untouched(app, unrelated)
    assert any(orphan in json.dumps(a) for a in alerts(tmp_path))


@pytest.mark.req("REQ-18")
def test_req18_resource_appearing_after_reconcile_is_terminated_not_recreated(tmp_path: Path) -> None:
    config = write_config(tmp_path)
    app = load_app(config)
    app.provider.inject("ambiguous_create_hidden", count=1, hidden_seconds=50_000)
    job = app.jobs.submit(spec(), idempotency_key="late")
    sup = load_supervisor(config)
    sweep_until(sup, app, lambda: app.jobs.get(job.job_id).state == "RECONCILED", controller=True)
    assert app.jobs.get(job.job_id).outcome == "succeeded"
    assert app.provider.create_calls() == 2

    app.provider.clock.advance(50_000)  # the lost first instance finally becomes visible
    assert len(live(app, job.job_id)) == 1
    for _ in range(5):
        sup.run_once()
        app.scheduler.run_once()
        app.provider.clock.advance(30)
    assert live(app, job.job_id) == []
    assert app.provider.create_calls() == 2
    assert critical_for(tmp_path, job.job_id), "a resource found after settlement must raise a critical alert"


# ---------------------------------------------------------------- REQ-19
@pytest.mark.req("REQ-19")
def test_req19_admin_emergency_stop_blocks_provisioning_and_terminates_only_managed(tmp_path: Path) -> None:
    from cloud_gpu_controller.client import ServiceClient, ServiceError

    config = write_config(tmp_path)
    app = load_app(config)
    server = app.serve()
    try:
        admin = ServiceClient(server.url, app.tokens.create("ops", role="admin", projects=["*"]))
        agent = ServiceClient(server.url, app.tokens.create("agent", role="agent", projects=["examples"]))
        running = app.jobs.submit(long_spec("running"), idempotency_key="r").job_id
        run_to(app, running, "RUNNING")
        waiting = app.jobs.submit(long_spec("waiting"), idempotency_key="w").job_id  # RESERVED, not provisioned
        orphan = app.provider.create_instance(orphan_request("jghost000002")).provider_id
        unrelated = add_unrelated(app)
        creates = app.provider.create_calls()

        with pytest.raises(ServiceError) as denied:
            agent.call("POST", "/v1/admin/emergency-stop", {"reason": "agent tries"})
        assert denied.value.status == 403
        assert admin.call("GET", "/v1/admin/emergency-stop")["active"] is False
        admin.call("POST", "/v1/admin/emergency-stop", {"reason": "cost drill"})
        state = admin.call("GET", "/v1/admin/emergency-stop")
        assert state["active"] is True and state["reason"] == "cost drill"

        with pytest.raises(ServiceError) as blocked:
            agent.call("POST", "/v1/jobs", {"spec": spec("new"), "idempotency_key": "n"})
        assert blocked.value.status == 423

        sup = load_supervisor(config)
        sup.run_once()
        assert live(app, "jghost000002") == [], "emergency stop terminates managed orphans without grace"
        assert live(app, running) == []
        app.scheduler.run_once()  # a controller that is still alive must not provision either
        sweep_until(sup, app, lambda: all(app.jobs.get(j).state == "RECONCILED" for j in (running, waiting)),
                    controller=True)
        for job_id in (running, waiting):
            assert app.jobs.get(job_id).outcome == "emergency_stop"
        assert resources_named(app, waiting) == []
        assert app.provider.create_calls() == creates
        assert [c["detail"] for c in app.provider.calls("terminate_instance")].count(orphan) == 1
        assert_untouched(app, unrelated)

        with pytest.raises(ServiceError) as denied:
            agent.call("DELETE", "/v1/admin/emergency-stop")
        assert denied.value.status == 403
        admin.call("DELETE", "/v1/admin/emergency-stop")
        assert admin.call("GET", "/v1/admin/emergency-stop")["active"] is False
        resumed = agent.call("POST", "/v1/jobs", {"spec": spec("after"), "idempotency_key": "a"})
        assert resumed["state"] == "RESERVED"
    finally:
        server.shutdown()


@pytest.mark.req("REQ-19")
def test_req19_local_emergency_stop_works_without_the_controller(tmp_path: Path) -> None:
    config = write_config(tmp_path)
    app = load_app(config)
    running = app.jobs.submit(long_spec("running"), idempotency_key="r").job_id
    run_to(app, running, "RUNNING")
    orphan = app.provider.create_instance(orphan_request("jghost000003")).provider_id
    unrelated = add_unrelated(app)

    def run(*args: str) -> subprocess.CompletedProcess:
        return subprocess.run(cgc("supervisor", *args, "--config", str(config)), env=child_env(),
                              capture_output=True, text=True, timeout=120)

    done = run("emergency-stop", "--reason", "laptop lost")
    assert done.returncode == 0, done.stdout + done.stderr
    assert app.provisioning_blocked() == "laptop lost"
    done = run("run", "--once")
    assert done.returncode == 0, done.stdout + done.stderr
    assert live(app, running) == []
    assert live(app, "jghost000003") == []
    assert orphan in [c["detail"] for c in app.provider.calls("terminate_instance")]
    assert_untouched(app, unrelated)
    done = run("status")
    assert done.returncode == 0 and "laptop lost" in done.stdout

    from cloud_gpu_controller.emergency import EmergencyStopError

    with pytest.raises(EmergencyStopError):
        app.jobs.submit(spec("blocked"), idempotency_key="b")
    done = run("emergency-clear")
    assert done.returncode == 0, done.stdout + done.stderr
    assert app.provisioning_blocked() is None
    assert app.jobs.submit(spec("allowed"), idempotency_key="ok").state == "RESERVED"


@pytest.mark.req("REQ-19")
def test_req19_emergency_stop_prevents_a_pending_create(tmp_path: Path) -> None:
    from cloud_gpu_controller.emergency import set_emergency_stop

    config = write_config(tmp_path)
    app = load_app(config)
    job = app.jobs.submit(spec(), idempotency_key="pending")
    app.scheduler.run_once()
    assert app.jobs.get(job.job_id).state == "PROVISIONING" and app.provider.create_calls() == 0
    set_emergency_stop(app.db, "stop now", actor="admin")
    for _ in range(20):
        app.scheduler.run_once()
        app.provider.clock.advance(30)
    assert app.provider.create_calls() == 0
    final = app.jobs.get(job.job_id)
    assert final.state == "RECONCILED" and final.outcome == "emergency_stop"


# ---------------------------------------------------------------- REQ-20
@pytest.mark.req("REQ-20")
@pytest.mark.parametrize("fault", ["terminate_fail", "outage"])
def test_req20_unconfirmed_termination_alerts_and_holds_reservation(tmp_path: Path, fault: str) -> None:
    config = write_config(tmp_path)
    app = load_app(config)
    job = app.jobs.submit(long_spec(), idempotency_key="tf")
    run_to(app, job.job_id, "RUNNING")
    held = app.budget.ledger.reservation(job.job_id).total_micros
    app.provider.inject(fault, count=100_000)
    app.provider.clock.set(app.jobs.get(job.job_id).deadline_at + 1)
    sup = load_supervisor(config)
    for _ in range(8):
        sup.run_once()
        app.provider.clock.advance(30)
    assert app.jobs.get(job.job_id).state == "TERMINATING"
    assert critical_for(tmp_path, job.job_id), "termination failure must raise a critical alert"
    assert app.db.conn.execute("SELECT COUNT(*) FROM alerts WHERE severity = 'critical'").fetchone()[0] >= 1
    reservation = app.budget.ledger.reservation(job.job_id)
    assert reservation.status == "held"
    assert app.budget.ledger.exposure("examples") >= held

    app.provider.clear_faults()
    sweep_until(sup, app, lambda: app.jobs.get(job.job_id).state == "RECONCILED")
    assert app.budget.ledger.reservation(job.job_id).status == "settled"
    assert live(app, job.job_id) == []
    assert app.jobs.get(job.job_id).outcome == "deadline"


@pytest.mark.req("REQ-20")
@pytest.mark.req("REQ-35")
def test_req20_volume_left_behind_by_provider_alerts_and_holds_reservation(tmp_path: Path) -> None:
    config = write_config(tmp_path)
    app = load_app(config)
    app.provider.inject("leave_volume", count=100_000)  # delete reports success, volume stays
    job = app.jobs.submit(spec(volume_gb=5), idempotency_key="lv")
    sup = load_supervisor(config)
    sweep_until(sup, app, lambda: bool(critical_for(tmp_path, job.job_id)), controller=True)
    volumes = [r for r in live(app, job.job_id) if r.kind == "volume"]
    assert len(volumes) == 1
    assert app.jobs.get(job.job_id).state == "TERMINATING"
    assert app.budget.ledger.reservation(job.job_id).status == "held"

    app.provider.clear_faults()
    sweep_until(sup, app, lambda: app.jobs.get(job.job_id).state == "RECONCILED", controller=True)
    assert live(app, job.job_id) == []
    assert app.budget.ledger.reservation(job.job_id).status == "settled"


# ---------------------------------------------------------------- REQ-33..REQ-36 (cleanup)
@pytest.mark.req("REQ-35")
@pytest.mark.req("REQ-36")
def test_req35_successful_cleanup_deletes_temporary_volume_bills_it_and_repeats_safely(tmp_path: Path) -> None:
    config = write_config(tmp_path)
    app = load_app(config)
    unrelated = add_unrelated(app)
    job = app.jobs.submit(spec(volume_gb=5), idempotency_key="clean")
    sup = load_supervisor(config)
    sweep_until(sup, app, lambda: app.jobs.get(job.job_id).state == "RECONCILED", controller=True)
    assert app.jobs.get(job.job_id).outcome == "succeeded"
    kinds = sorted(r.kind for r in resources_named(app, job.job_id))
    assert kinds == ["instance", "volume"]
    assert live(app, job.job_id) == []
    billed = app.db.conn.execute("SELECT kind, billed_micros, billing_final FROM job_resources WHERE job_id = ?",
                                 (job.job_id,)).fetchall()
    assert {r["kind"] for r in billed} == {"instance", "volume"}
    assert all(r["billed_micros"] > 0 and r["billing_final"] for r in billed)

    calls = len(app.provider.calls())
    charged = app.jobs.get(job.job_id).charged_micros
    for _ in range(5):  # repeated cleanup: no further provider mutations, no ledger change
        sup.run_once()
        app.scheduler.run_once()
        app.provider.clock.advance(60)
    mutating = [c for c in app.provider.calls()[calls:] if c["op"].startswith(("create", "terminate"))]
    assert mutating == []
    assert app.jobs.get(job.job_id).charged_micros == charged
    assert app.budget.ledger.reservation(job.job_id).status == "settled"
    assert_untouched(app, unrelated)


@pytest.mark.req("REQ-34")
@pytest.mark.req("REQ-36")
def test_req34_transfer_failure_at_deadline_terminates_and_reports_missing_outputs(tmp_path: Path) -> None:
    config = write_config(tmp_path)
    app = load_app(config)
    job = app.jobs.submit(spec(volume_gb=5), idempotency_key="xfer")
    run_to(app, job.job_id, "COLLECTING")
    app.provider.inject("read_fail", count=100_000)
    sup = load_supervisor(config)
    for _ in range(3):
        app.scheduler.run_once()
        sup.run_once()
    assert app.jobs.get(job.job_id).state == "COLLECTING"
    app.provider.clock.set(app.jobs.get(job.job_id).deadline_at + 1)
    sweep_until(sup, app, lambda: app.jobs.get(job.job_id).state == "RECONCILED")
    final = app.jobs.get(job.job_id)
    assert final.outcome == "deadline"
    assert final.missing_outputs == ["result/out.txt"]
    assert live(app, job.job_id) == []
    assert app.budget.ledger.reservation(job.job_id).status == "settled"


@pytest.mark.req("REQ-35")
@pytest.mark.req("REQ-36")
def test_req35_orphan_volume_is_deleted_and_unrelated_volumes_are_kept(tmp_path: Path) -> None:
    config = write_config(tmp_path)
    app = load_app(config)
    unrelated = add_unrelated(app)
    job = app.jobs.submit(spec(), idempotency_key="ov")
    sup = load_supervisor(config)
    sweep_until(sup, app, lambda: app.jobs.get(job.job_id).state == "RECONCILED", controller=True)
    stray = app.provider.create_volume(f"cgc-{INSTALL}-{job.job_id}-v", 5).provider_id  # left behind
    ghost = app.provider.create_volume(f"cgc-{INSTALL}-jghost000004-v", 5).provider_id
    for _ in range(10):
        sup.run_once()
        app.provider.clock.advance(30)
    assert live(app, job.job_id) == []
    assert live(app, "jghost000004") == []
    deletes = [c["detail"] for c in app.provider.calls("terminate_volume")]
    assert deletes.count(stray) == 1 and deletes.count(ghost) == 1
    assert_untouched(app, unrelated)
    assert any(stray in json.dumps(a) for a in alerts(tmp_path))


@pytest.mark.req("REQ-33")
@pytest.mark.req("REQ-35")
def test_req33_approved_persistent_volume_is_deleted_when_approval_expires(tmp_path: Path) -> None:
    config = write_config(tmp_path)
    app = load_app(config)
    now = app.provider.clock.now()
    app.budget.approve_exception(project="examples", kind="persistent_storage", approved_by="admin",
                                 expires_at=now + 3600)
    job = app.jobs.submit(spec(volume_gb=5, persistent=True), idempotency_key="pv")
    sup = load_supervisor(config)
    sweep_until(sup, app, lambda: app.jobs.get(job.job_id).state == "TERMINATED", controller=True)
    volumes = [r for r in live(app, job.job_id) if r.kind == "volume"]
    assert len(volumes) == 1, "an approved persistent volume is kept while the approval holds"
    assert app.budget.ledger.reservation(job.job_id).status == "held"

    app.provider.clock.set(now + 3601)
    sweep_until(sup, app, lambda: app.jobs.get(job.job_id).state == "RECONCILED", controller=True)
    assert live(app, job.job_id) == [], "no idle persistent storage once the approval has expired"
    volume_row = app.db.conn.execute("SELECT billed_micros FROM job_resources WHERE job_id = ? AND kind = 'volume'",
                                      (job.job_id,)).fetchone()
    hours_kept = (now + 3601 - START) / 3600
    assert volume_row["billed_micros"] >= int(5 * 96 * hours_kept * 0.9), "retained storage must be billed"
