"""Issue #10 (stage 1): the controller as a real running application.

Every check here drives the *installed* ``cgc`` entry point in separate OS processes
(``cgc serve``, ``cgc supervisor run`` and one-shot CLI commands) and talks HTTP to
loopback. Nothing imports the controller to drive a job. The simulated provider's state
file is read directly only as an independent "view of the cloud" to prove cleanup.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import signal
import socket
import sqlite3
import subprocess
import sys
import sysconfig
import time
import urllib.error
import urllib.request
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SEED = 11
INPUT = b"hello world\n"
TIME_SCALE = 60  # virtual seconds per real second


def cgc_path() -> str:
    scripts = sysconfig.get_path("scripts")
    found = shutil.which("cgc", path=scripts) or shutil.which("cgc")
    assert found, "the cgc console script is not installed"
    return found


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def clean_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith(("CGC_", "RUNPOD"))}


def admin_dir(base: Path, port: int) -> Path:
    base.mkdir(parents=True)
    policy = json.loads((ROOT / "examples" / "policy.example.json").read_text(encoding="utf-8"))
    (base / "policy.json").write_text(json.dumps(policy), encoding="utf-8")
    os.chmod(base / "policy.json", 0o600)
    config = {
        "schema_version": 1, "install_id": "smoke01", "database": "state/controller.db", "policy": "policy.json",
        "artifacts_dir": "state/artifacts",
        "provider": {"kind": "simulator", "simulator": {
            "state": "state/simulator.db", "seed": SEED, "time_scale": TIME_SCALE, "boot_seconds": 30,
            "billing_delay_seconds": 60, "consistency_seconds": 10, "default_workload_seconds": 120}},
        "scheduler": {"poll_seconds": 0.2},
        "supervisor": {"poll_seconds": 0.5, "orphan_grace_seconds": 120},
        "service": {"host": "127.0.0.1", "port": port},
        "alerts": {"file": "state/alerts.jsonl"},
    }
    (base / "admin-config.json").write_text(json.dumps(config), encoding="utf-8")
    os.chmod(base / "admin-config.json", 0o600)
    return base / "admin-config.json"


def job_spec(name: str = "smoke-job", **env: str) -> dict:
    spec = json.loads((ROOT / "examples" / "job.example.json").read_text(encoding="utf-8"))
    spec["name"] = name
    spec["env"] = dict(env)
    return spec


def expected_output(spec: dict, rel: str) -> bytes:
    command = hashlib.sha256(json.dumps(spec["command"]).encode()).hexdigest()
    return f"simulated output\npath={rel}\nseed={SEED}\ncommand={command}\n".encode()


class App:
    """One administrator host: controller and supervisor processes plus tokens."""

    def __init__(self, base: Path) -> None:
        self.base = base
        self.port = free_port()
        self.config = admin_dir(base / "admin", self.port)
        self.url = f"http://127.0.0.1:{self.port}"
        self.procs: dict[str, subprocess.Popen] = {}
        self.admin_token = self.cli("admin", "init", "--config", str(self.config), auth=False).strip()
        self.agent_token = self.cli("admin", "token-create", "--config", str(self.config), "--name", "smoke-agent",
                                    "--project", "examples", auth=False).strip()
        self.inputs = base / "inputs"
        (self.inputs / "data").mkdir(parents=True)
        (self.inputs / "data" / "input.txt").write_bytes(INPUT)

    # ---------------------------------------------------------------- processes
    def start(self, name: str) -> subprocess.Popen:
        args = {"serve": ["serve"], "supervisor": ["supervisor", "run"]}[name]
        log = open(self.base / f"{name}.log", "ab")  # noqa: SIM115 - closed with the process
        kwargs: dict = {}
        if os.name == "nt":
            kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
        proc = subprocess.Popen([cgc_path(), *args, "--config", str(self.config)], stdout=log,
                                stderr=subprocess.STDOUT, env=clean_env(), cwd=self.base, **kwargs)
        self.procs[name] = proc
        if name == "serve":
            self.wait_healthy(proc)
        return proc

    def wait_healthy(self, proc: subprocess.Popen, timeout: float = 30) -> dict:
        end = time.time() + timeout
        while time.time() < end:
            assert proc.poll() is None, (self.base / "serve.log").read_text(errors="replace")
            try:
                return self.http("GET", "/v1/health", token=None)[1]
            except OSError:
                time.sleep(0.1)
        raise AssertionError("controller did not become healthy")

    def stop_all(self) -> None:
        for proc in self.procs.values():
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(15)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(5)

    # ---------------------------------------------------------------- clients
    def cli(self, *args: str, token: str | None = None, auth: bool = True, check: bool = True) -> str:
        env = clean_env()
        if auth:
            env["CGC_SERVER"] = self.url
            env["CGC_TOKEN"] = token if token is not None else self.agent_token
        proc = subprocess.run([cgc_path(), *args], env=env, capture_output=True, text=True, timeout=120,
                              cwd=self.base)
        if check:
            assert proc.returncode == 0, f"cgc {' '.join(args)} failed: {proc.stdout}{proc.stderr}"
            return proc.stdout
        return f"exit={proc.returncode}\n{proc.stdout}{proc.stderr}"

    def http(self, method: str, path: str, body: object = None, *, token: str | None | bool = True
             ) -> tuple[int, dict]:
        headers = {"Content-Type": "application/json"}
        tok = self.agent_token if token is True else token
        if tok:
            headers["Authorization"] = f"Bearer {tok}"
        data = None if body is None else json.dumps(body).encode()
        req = urllib.request.Request(self.url + path, data=data, method=method,  # noqa: S310 - loopback http
                                     headers=headers)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    # ---------------------------------------------------------------- helpers
    def submit(self, spec: dict, key: str) -> str:
        path = self.base / f"{key}.json"
        path.write_text(json.dumps(spec), encoding="utf-8")
        out = self.cli("submit", str(path), "--inputs", str(self.inputs), "--idempotency-key", key)
        return json.loads(out)["job_id"]

    def status(self, job_id: str) -> dict:
        return json.loads(self.cli("status", job_id))

    def wait_for(self, job_id: str, states: tuple[str, ...], timeout: float = 90) -> dict:
        end = time.time() + timeout
        status: dict = {}
        while time.time() < end:
            status = self.status(job_id)
            if status["state"] in states:
                return status
            time.sleep(0.2)
        raise AssertionError(f"job {job_id} did not reach {states}: {status}")

    def cloud(self) -> list[dict]:
        with sqlite3.connect(self.base / "admin" / "state" / "simulator.db") as conn:
            conn.row_factory = sqlite3.Row
            return [dict(r) for r in conn.execute("SELECT provider_id, kind, name, terminated_at FROM sim_resources")]

    def live_resources(self) -> list[dict]:
        return [r for r in self.cloud() if r["terminated_at"] is None]


@pytest.fixture
def app(tmp_path: Path):
    application = App(tmp_path)
    application.start("serve")
    application.start("supervisor")
    try:
        yield application
    finally:
        application.stop_all()


# ================================================================ REQ-45
@pytest.mark.req("REQ-45")
def test_req45_installed_entry_point_launches_and_reports_health(app: App) -> None:
    assert Path(cgc_path()).parent.resolve() == Path(sysconfig.get_path("scripts")).resolve()
    version = app.cli("version", auth=False).strip()
    code, health = app.http("GET", "/v1/health", token=None)
    assert code == 200 and health["status"] == "ok" and health["version"] in version
    assert app.procs["serve"].poll() is None and app.procs["supervisor"].poll() is None
    code, who = app.http("GET", "/v1/whoami")
    assert code == 200 and who["role"] == "agent" and who["projects"] == ["examples"]
    assert json.loads(app.cli("whoami"))["name"] == "smoke-agent"
    code, _ = app.http("GET", "/v1/jobs", token=None)
    assert code == 401


@pytest.mark.req("REQ-45")
@pytest.mark.skipif(os.name == "nt", reason="SIGTERM is POSIX; Windows uses TerminateProcess")
def test_req45_sigterm_stops_the_service_cleanly_and_it_restarts(app: App) -> None:
    serve = app.procs["serve"]
    serve.send_signal(signal.SIGTERM)
    assert serve.wait(15) == 0
    with pytest.raises(OSError):
        app.http("GET", "/v1/health", token=None)
    app.start("serve")
    assert app.http("GET", "/v1/health", token=None)[0] == 200


# ================================================================ REQ-46
@pytest.mark.req("REQ-46")
def test_req46_deterministic_job_round_trip_through_cli_and_api(app: App) -> None:
    spec = job_spec()
    estimate = json.loads(app.cli("estimate", str(_write(app.base / "est.json", spec))))
    job_id = app.submit(spec, "smoke-1")
    assert app.submit(spec, "smoke-1") == job_id  # a retried submission is the same job

    final = app.wait_for(job_id, ("RECONCILED",))
    assert final["outcome"] == "succeeded" and final["exit_code"] == 0
    code, via_api = app.http("GET", f"/v1/jobs/{job_id}")
    assert code == 200 and via_api["state"] == "RECONCILED" and via_api["charged_usd"] == final["charged_usd"]
    assert job_id in [j["job_id"] for j in json.loads(app.cli("jobs"))["jobs"]]

    logs = app.cli("logs", job_id)
    for state in ("RESERVED", "PROVISIONING", "RUNNING", "COLLECTING", "TERMINATING", "TERMINATED", "RECONCILED"):
        assert state in logs, logs

    dest = app.base / "results"
    fetched = json.loads(app.cli("fetch", job_id, "--dest", str(dest)))
    assert fetched["written"] == ["result/digest.txt"] and fetched["missing"] == []
    assert (dest / "result" / "digest.txt").read_bytes() == expected_output(spec, "result/digest.txt")

    charged = float(final["charged_usd"])
    assert 0 < charged <= float(estimate["total_usd"])
    budget = json.loads(app.cli("budget"))["projects"]["examples"]
    assert float(budget["committed_usd"]) == pytest.approx(charged)  # reservation released to the actual charge
    assert float(budget["available_usd"]) == pytest.approx(float(budget["limit_usd"]) - charged)

    assert [r for r in app.cloud() if r["name"].startswith("cgc-smoke01-")]  # something really ran
    assert app.live_resources() == []
    sup = json.loads(app.cli("supervisor", "status", "--config", str(app.config), auth=False))
    assert sup["unresolved_orphans"] == [] and sup["held_reservations"] == [] and sup["active_jobs"] == []
    assert sup["supervisor_lease_active"] is True


@pytest.mark.req("REQ-46")
def test_req46_cancellation_stops_billing_and_cleans_up(app: App) -> None:
    job_id = app.submit(job_spec("cancel-me", SIM_WORKLOAD_SECONDS="100000"), "cancel-1")
    running = app.wait_for(job_id, ("RUNNING",))
    assert running["workload_started"] or running["state"] == "RUNNING"
    app.cli("cancel", job_id)
    final = app.wait_for(job_id, ("RECONCILED",))
    assert final["outcome"] == "cancelled"
    assert float(final["charged_usd"]) > 0
    assert app.live_resources() == []
    budget = json.loads(app.cli("budget"))["projects"]["examples"]
    assert float(budget["committed_usd"]) == pytest.approx(float(final["charged_usd"]))


@pytest.mark.req("REQ-46")
def test_req46_emergency_stop_through_the_running_service(app: App) -> None:
    job_id = app.submit(job_spec("stop-me", SIM_WORKLOAD_SECONDS="100000"), "estop-1")
    app.wait_for(job_id, ("RUNNING",))

    denied = app.cli("admin", "emergency-stop", "--reason", "agent tries", token=app.agent_token, check=False)
    assert denied.startswith("exit=1") and "403" in denied
    app.cli("admin", "emergency-stop", "--reason", "smoke drill", token=app.admin_token)
    final = app.wait_for(job_id, ("RECONCILED",))
    assert final["outcome"] == "emergency_stop"
    assert app.live_resources() == []

    path = _write(app.base / "blocked.json", job_spec("blocked"))
    blocked = app.cli("submit", str(path), "--inputs", str(app.inputs), "--idempotency-key", "estop-2", check=False)
    assert blocked.startswith("exit=1") and "423" in blocked
    cleared = app.cli("admin", "emergency-clear", token=app.agent_token, check=False)
    assert cleared.startswith("exit=1") and "403" in cleared
    app.cli("admin", "emergency-clear", token=app.admin_token)
    after = app.submit(job_spec("after-clear"), "estop-3")
    assert app.wait_for(after, ("RECONCILED",))["outcome"] == "succeeded"
    assert app.live_resources() == []


@pytest.mark.req("REQ-46")
def test_req46_killed_controller_process_recovers_the_job(app: App) -> None:
    spec = job_spec("survivor", SIM_WORKLOAD_SECONDS="600")
    job_id = app.submit(spec, "kill-1")
    app.wait_for(job_id, ("RUNNING",))
    app.procs["serve"].kill()  # no shutdown handler runs
    app.procs["serve"].wait(10)
    app.start("serve")
    final = app.wait_for(job_id, ("RECONCILED",))
    assert final["outcome"] == "succeeded"
    created = [r for r in app.cloud() if r["kind"] == "instance" and job_id in r["name"]]
    assert len(created) == 1  # recovered, not recreated
    dest = app.base / "survivor"
    app.cli("fetch", job_id, "--dest", str(dest))
    assert (dest / "result" / "digest.txt").read_bytes() == expected_output(spec, "result/digest.txt")
    assert app.live_resources() == []


@pytest.mark.req("REQ-45")
def test_req45_operator_smoke_script_passes(tmp_path: Path) -> None:
    report = tmp_path / "report.json"
    proc = subprocess.run([sys.executable, str(ROOT / "scripts" / "smoke_app.py"), "--workdir", str(tmp_path / "w"),
                           "--report", str(report)], env=clean_env(), capture_output=True, text=True, timeout=600)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    data = json.loads(report.read_text(encoding="utf-8"))
    assert data["ok"] is True
    names = {c["name"] for c in data["checks"]}
    for required in ("startup", "submission", "execution", "status", "artifact retrieval", "budget reconciliation",
                     "resource cleanup", "cancellation", "emergency stop", "shutdown"):
        assert required in names, names
    assert all(c["ok"] for c in data["checks"])
    assert data["provider"] == "simulator" and data["live_mode"] is False


def _write(path: Path, data: dict) -> Path:
    path.write_text(json.dumps(data), encoding="utf-8")
    return path
