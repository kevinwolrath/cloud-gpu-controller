"""Issue #11 (stage 2): the pilot environment is ready for an independent AI agent.

These tests prove the environment, the restricted credentials, the guide and the
scenarios work as documented. They are NOT the pilot: stage 2 passes only when the
independent agent has operated the application itself.

The scenario checks use only what the pilot receives: the handout directory
(connection details, token, job files, inputs) and the HTTP API.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import sysconfig
import time
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote

import pytest

ROOT = Path(__file__).resolve().parents[2]
PILOT_SEED = 2027
SCENARIO_IDS = ("success", "budget_rejection", "concurrency_rejection", "failure_recovery",
                "deadline_enforcement", "unauthorised_admin")
GUIDE_SECTIONS = ("Connection", "Authentication", "CLI commands", "API endpoints", "Example workload submission",
                  "Status and monitoring", "Artifact retrieval", "Error handling", "Session closure", "Scenarios")
AGENT_CLI = ("version", "whoami", "budget", "estimate", "submit", "jobs", "status", "logs", "fetch", "cancel")
HANDOUT_FILES = {"connection.json", "pilot.token", "pilot.env", "PILOT_GUIDE.md", "inputs/data/input.txt"}


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def clean_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith(("CGC_", "RUNPOD"))}


def pilot(*args: str, check: bool = True) -> subprocess.CompletedProcess:
    proc = subprocess.run([sys.executable, str(ROOT / "scripts" / "pilot_env.py"), *args], env=clean_env(),
                          capture_output=True, text=True, timeout=180)
    if check:
        assert proc.returncode == 0, proc.stdout + proc.stderr
    return proc


class Handout:
    """What the pilot agent is given, and nothing else."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.conn = json.loads((path / "connection.json").read_text(encoding="utf-8"))
        self.url = self.conn["server"]
        self.token = (path / self.conn["token_file"]).read_text(encoding="utf-8").strip()

    def http(self, method: str, path: str, body: object = None, *, token: str | None | bool = True,
             raw: bytes | None = None) -> tuple[int, dict]:
        headers = {"Content-Type": "application/octet-stream" if raw is not None else "application/json"}
        tok = self.token if token is True else token
        if tok:
            headers["Authorization"] = f"Bearer {tok}"
        data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
        req = urllib.request.Request(self.url + path, data=data, method=method,  # noqa: S310 - loopback http
                                     headers=headers)
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    def job_file(self, name: str) -> dict:
        return json.loads((self.path / "scenarios" / name).read_text(encoding="utf-8"))

    def submit(self, spec: dict, key: str) -> tuple[int, dict]:
        code, job = self.http("POST", "/v1/jobs", {"spec": spec, "idempotency_key": key})
        if code == 201:
            for item in spec["inputs"]:
                data = (self.path / "inputs" / item["path"]).read_bytes()
                put, _ = self.http("PUT", f"/v1/jobs/{job['job_id']}/inputs?path={quote(item['path'])}", raw=data)
                assert put in (200, 201, 204), put
        return code, job

    def wait_for(self, job_id: str, states: tuple[str, ...], timeout: float = 120) -> dict:
        end = time.time() + timeout
        job: dict = {}
        while time.time() < end:
            code, job = self.http("GET", f"/v1/jobs/{job_id}")
            assert code == 200, job
            if job["state"] in states:
                return job
            time.sleep(0.2)
        raise AssertionError(f"{job_id} did not reach {states}: {job}")

    def output(self, job_id: str, rel: str) -> bytes:
        req = urllib.request.Request(f"{self.url}/v1/jobs/{job_id}/outputs?path={quote(rel)}",  # noqa: S310
                                     headers={"Authorization": f"Bearer {self.token}"})
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(req, timeout=30) as resp:
            return resp.read()


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    base = tmp_path_factory.mktemp("pilot")
    up = pilot("up", "--dir", str(base), "--port", str(free_port()), "--time-scale", "60")
    summary = json.loads(up.stdout)
    try:
        yield base, summary, Handout(base / "handout")
    finally:
        pilot("down", "--dir", str(base), check=False)


def scenarios(handout: Handout) -> dict:
    data = json.loads((handout.path / "scenarios" / "scenarios.json").read_text(encoding="utf-8"))
    return {s["id"]: s for s in data["scenarios"]}


def synthetic_output(spec: dict, rel: str) -> bytes:
    command = hashlib.sha256(json.dumps(spec["command"]).encode()).hexdigest()
    return f"simulated output\npath={rel}\nseed={PILOT_SEED}\ncommand={command}\n".encode()


def live_resources(base: Path) -> list:
    import sqlite3

    with sqlite3.connect(base / "operator" / "state" / "simulator.db") as conn:
        return conn.execute("SELECT provider_id FROM sim_resources WHERE terminated_at IS NULL").fetchall()


# ================================================================ REQ-47
@pytest.mark.req("REQ-47")
def test_req47_pilot_environment_is_running_and_reachable(env) -> None:
    base, summary, handout = env
    assert summary["server"] == handout.url and summary["provider"] == "simulator" and summary["live_mode"] is False
    code, health = handout.http("GET", "/v1/health", token=None)
    assert code == 200 and health["status"] == "ok"
    status = json.loads(pilot("status", "--dir", str(base)).stdout)
    assert status["controller"]["running"] is True and status["supervisor"]["running"] is True
    assert status["server"] == handout.url and status["healthy"] is True
    lines = (handout.path / "pilot.env").read_text(encoding="utf-8").splitlines()
    assert f"CGC_SERVER={handout.url}" in lines and f"CGC_TOKEN={handout.token}" in lines
    assert handout.conn["project"] == "pilot"


@pytest.mark.req("REQ-47")
def test_req47_installed_cli_works_with_the_handout_alone(env) -> None:
    _, _, handout = env
    cgc = shutil.which("cgc", path=sysconfig.get_path("scripts")) or shutil.which("cgc")
    assert cgc
    run_env = clean_env()
    for line in (handout.path / "pilot.env").read_text(encoding="utf-8").splitlines():
        key, _, value = line.partition("=")
        run_env[key] = value
    who = subprocess.run([cgc, "whoami"], env=run_env, capture_output=True, text=True, timeout=60)
    assert who.returncode == 0 and json.loads(who.stdout)["projects"] == ["pilot"]
    budget = subprocess.run([cgc, "budget"], env=run_env, capture_output=True, text=True, timeout=60)
    assert budget.returncode == 0 and "pilot" in json.loads(budget.stdout)["projects"]


# ================================================================ REQ-48
@pytest.mark.req("REQ-48")
def test_req48_pilot_token_has_no_administrative_access(env) -> None:
    _, _, handout = env
    code, who = handout.http("GET", "/v1/whoami")
    assert code == 200 and who["role"] == "agent" and who["projects"] == ["pilot"]
    routes = re.findall(r'@router\.add\("(\w+)", "([^"]+)", "(\w+)"',
                        (ROOT / "src" / "cloud_gpu_controller" / "routes.py").read_text(encoding="utf-8"))
    admin = [(m, p) for m, p, role in routes if role == "admin"]
    assert len(admin) >= 10
    for method, path in admin:
        body = {"reason": "pilot"} if method in ("POST", "PUT") else None
        code, payload = handout.http(method, path, body)
        assert code == 403, (method, path, code, payload)
    assert handout.http("GET", "/v1/budget?project=examples")[0] == 403
    assert handout.http("GET", "/v1/admin/emergency-stop", token=None)[0] == 401


@pytest.mark.req("REQ-48")
def test_req48_handout_holds_no_admin_or_provider_secret(env) -> None:
    base, _, handout = env
    files = {p.relative_to(handout.path).as_posix() for p in handout.path.rglob("*") if p.is_file()}
    scenario_files = {f for f in files if f.startswith("scenarios/")}
    assert files - scenario_files == HANDOUT_FILES
    admin_token = (base / "operator" / "admin.token").read_text(encoding="utf-8").strip()
    assert admin_token and admin_token != handout.token
    for rel in files:
        text = (handout.path / rel).read_bytes()
        assert admin_token.encode() not in text, rel
        assert b"admin-config" not in text or rel == "PILOT_GUIDE.md", rel
    config = json.loads((base / "operator" / "admin-config.json").read_text(encoding="utf-8"))
    assert config["provider"]["kind"] == "simulator"
    assert not [p for p in base.rglob("*") if p.suffix == ".key"]
    if os.name == "posix":
        assert (handout.path / "pilot.token").stat().st_mode & 0o077 == 0
        assert (base / "operator" / "admin.token").stat().st_mode & 0o077 == 0


@pytest.mark.req("REQ-48")
def test_req48_admin_cli_commands_refuse_the_pilot_token(env) -> None:
    _, _, handout = env
    cgc = shutil.which("cgc", path=sysconfig.get_path("scripts")) or shutil.which("cgc")
    run_env = {**clean_env(), "CGC_SERVER": handout.url, "CGC_TOKEN": handout.token}
    for args in (["admin", "policy-show"], ["admin", "alerts"], ["admin", "emergency-stop", "--reason", "x"],
                 ["admin", "emergency-clear"]):
        proc = subprocess.run([cgc, *args], env=run_env, capture_output=True, text=True, timeout=60)
        assert proc.returncode == 1 and "403" in proc.stdout + proc.stderr, args


# ================================================================ REQ-49
@pytest.mark.req("REQ-49")
def test_req49_guide_is_complete_and_standalone(env) -> None:
    _, _, handout = env
    guide = (ROOT / "PILOT_GUIDE.md").read_text(encoding="utf-8")
    assert (handout.path / "PILOT_GUIDE.md").read_text(encoding="utf-8") == guide
    headings = [h.strip() for h in re.findall(r"^#{2,3} (.+)$", guide, flags=re.M)]
    for section in GUIDE_SECTIONS:
        assert any(h.lower().startswith(section.lower()) for h in headings), section
    routes = re.findall(r'@router\.add\("(\w+)", "([^"]+)", "(\w+)"',
                        (ROOT / "src" / "cloud_gpu_controller" / "routes.py").read_text(encoding="utf-8"))
    for method, path, role in routes:
        if role in ("agent", "public"):
            assert f"{method} {path}" in guide, f"{method} {path}"
    for command in AGENT_CLI:
        assert f"cgc {command}" in guide, command
    for scenario in SCENARIO_IDS:
        assert scenario in guide, scenario
    assert "src/" not in guide and "cloud_gpu_controller/" not in guide
    for code in ("400", "401", "402", "403", "404", "409", "422", "423", "503"):
        assert code in guide, code


# ================================================================ REQ-50
@pytest.mark.req("REQ-50")
def test_req50_every_scenario_is_documented(env) -> None:
    _, _, handout = env
    found = scenarios(handout)
    assert set(found) == set(SCENARIO_IDS)
    for scenario in found.values():
        assert scenario["title"] and scenario["steps"] and scenario["expected"]
        for name in scenario.get("jobs", []):
            spec = handout.job_file(name)
            assert spec["project"] == "pilot"
            assert spec["model_cache"]["persistent"] is False and spec["storage"]["persistent"] is False


@pytest.mark.req("REQ-50")
def test_req50_scenarios_produce_their_documented_results(env) -> None:
    base, _, handout = env
    found = scenarios(handout)

    # unauthorised_admin
    exp = found["unauthorised_admin"]["expected"]
    for item in exp["requests"]:
        assert handout.http(item["method"], item["path"], item.get("body"))[0] == exp["http_status"] == 403

    # success
    spec = handout.job_file(found["success"]["jobs"][0])
    code, job = handout.submit(spec, "t-success")
    assert code == 201
    final = handout.wait_for(job["job_id"], ("RECONCILED",))
    exp = found["success"]["expected"]
    assert final["outcome"] == exp["outcome"] == "succeeded" and final["exit_code"] == 0
    for rel, sha in exp["outputs"].items():
        data = handout.output(job["job_id"], rel)
        assert hashlib.sha256(data).hexdigest() == sha
        assert data == synthetic_output(spec, rel)
    assert live_resources(base) == []

    # budget_rejection
    before = handout.http("GET", "/v1/jobs")[1]["jobs"]
    code, err = handout.submit(handout.job_file(found["budget_rejection"]["jobs"][0]), "t-budget")
    assert code == found["budget_rejection"]["expected"]["http_status"] == 402
    assert found["budget_rejection"]["expected"]["error_contains"] in err["error"]
    assert handout.http("GET", "/v1/jobs")[1]["jobs"] == before

    # concurrency_rejection
    hold_file, second_file = found["concurrency_rejection"]["jobs"]
    code, hold = handout.submit(handout.job_file(hold_file), "t-hold")
    assert code == 201
    handout.wait_for(hold["job_id"], ("RUNNING",))
    code, err = handout.submit(handout.job_file(second_file), "t-second")
    exp = found["concurrency_rejection"]["expected"]
    assert code == exp["http_status"] == 422 and exp["error_contains"] in err["error"]
    assert handout.http("POST", f"/v1/jobs/{hold['job_id']}/cancel")[0] == 200
    assert handout.wait_for(hold["job_id"], ("RECONCILED",))["outcome"] == "cancelled"

    # failure_recovery
    fail_file, fixed_file = found["failure_recovery"]["jobs"]
    exp = found["failure_recovery"]["expected"]
    code, failed = handout.submit(handout.job_file(fail_file), "t-fail")
    assert code == 201
    final = handout.wait_for(failed["job_id"], ("RECONCILED",))
    assert final["outcome"] == exp["first_outcome"] == "failed" and final["exit_code"] == exp["first_exit_code"]
    assert final["missing_outputs"] == exp["first_missing_outputs"]
    assert live_resources(base) == []
    code, again = handout.submit(handout.job_file(fail_file), "t-fail")
    assert code == 201 and again["job_id"] == failed["job_id"]  # a retry never creates a second job
    code, fixed = handout.submit(handout.job_file(fixed_file), "t-fixed")
    assert code == 201 and fixed["job_id"] != failed["job_id"]
    assert handout.wait_for(fixed["job_id"], ("RECONCILED",))["outcome"] == exp["recovered_outcome"] == "succeeded"

    # deadline_enforcement
    code, slow = handout.submit(handout.job_file(found["deadline_enforcement"]["jobs"][0]), "t-deadline")
    assert code == 201
    final = handout.wait_for(slow["job_id"], ("RECONCILED",))
    assert final["outcome"] == found["deadline_enforcement"]["expected"]["outcome"] == "deadline"
    assert live_resources(base) == []

    # charges reconcile: what the project committed is exactly what its jobs were charged
    jobs = handout.http("GET", "/v1/jobs")[1]["jobs"]
    charged = sum(float(j["charged_usd"] or 0) for j in jobs)
    committed = float(handout.http("GET", "/v1/budget")[1]["projects"]["pilot"]["committed_usd"])
    assert committed == pytest.approx(charged, abs=1e-6)


@pytest.mark.req("REQ-48")
def test_req48_operator_can_revoke_the_pilot_token(env) -> None:
    base, _, handout = env
    assert handout.http("GET", "/v1/whoami")[0] == 200
    pilot("revoke", "--dir", str(base))
    assert handout.http("GET", "/v1/whoami")[0] == 401
