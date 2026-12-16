"""Application smoke test (issue #10): run the controller as a real application.

Starts ``cgc serve`` and ``cgc supervisor run`` as separate processes against the
simulated provider, then drives a tiny deterministic job through the public CLI and the
HTTP API only: startup, submission, execution, status, artifact retrieval, budget
reconciliation, resource cleanup, cancellation, emergency stop and shutdown.

    python scripts/smoke_app.py                      # use the installed cgc
    python scripts/smoke_app.py --install            # pip install this checkout into a fresh venv first
    python scripts/smoke_app.py --report report.json --keep

Standard library only. It never contacts a cloud provider: the config it writes uses
``provider.kind: simulator`` and contains no credentials. Exit status 0 only if every
check passed.
"""

from __future__ import annotations

import argparse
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
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SEED = 11
INPUT = b"hello world\n"
INPUT_SHA = hashlib.sha256(INPUT).hexdigest()


class SmokeFailure(AssertionError):
    pass


def require(condition: bool, message: str) -> None:
    if not condition:
        raise SmokeFailure(message)


class Smoke:
    def __init__(self, workdir: Path, cgc: str, time_scale: int) -> None:
        self.work = workdir
        self.cgc = cgc
        self.time_scale = time_scale
        self.checks: list[dict] = []
        self.procs: dict[str, subprocess.Popen] = {}
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.port = s.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}"
        self.admin = workdir / "admin"
        self.config = self.admin / "admin-config.json"
        self.inputs = workdir / "inputs"
        self.admin_token = ""
        self.agent_token = ""

    # ------------------------------------------------------------------ plumbing
    def env(self, token: str | None = None) -> dict[str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith(("CGC_", "RUNPOD"))}
        if token is not None:
            env.update({"CGC_SERVER": self.url, "CGC_TOKEN": token})
        return env

    def cli(self, *args: str, token: str | None = None, check: bool = True) -> subprocess.CompletedProcess:
        proc = subprocess.run([self.cgc, *args], env=self.env(token), capture_output=True, text=True, timeout=120,
                              cwd=self.work)
        if check:
            require(proc.returncode == 0, f"cgc {' '.join(args)} exited {proc.returncode}: {proc.stdout}{proc.stderr}")
        return proc

    def cli_json(self, *args: str, token: str | None = None) -> dict:
        return json.loads(self.cli(*args, token=token).stdout)

    def http(self, method: str, path: str, token: str | None = None) -> tuple[int, dict]:
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        req = urllib.request.Request(self.url + path, method=method, headers=headers)  # noqa: S310 - loopback
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        try:
            with opener.open(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b"{}")

    def check(self, name: str, fn) -> None:  # type: ignore[no-untyped-def]
        started = time.time()
        try:
            detail = fn() or ""
            self.checks.append({"name": name, "ok": True, "seconds": round(time.time() - started, 2),
                                "detail": detail})
            print(f"PASS  {name}  {detail}", flush=True)
        except Exception as exc:  # noqa: BLE001 - every failure is reported, then the run stops
            self.checks.append({"name": name, "ok": False, "seconds": round(time.time() - started, 2),
                                "detail": f"{type(exc).__name__}: {exc}"})
            print(f"FAIL  {name}  {type(exc).__name__}: {exc}", flush=True)
            raise

    def start(self, name: str) -> None:
        args = {"serve": ["serve"], "supervisor": ["supervisor", "run"]}[name]
        log = open(self.work / f"{name}.log", "ab")  # noqa: SIM115 - lives as long as the process
        kwargs: dict = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {}
        self.procs[name] = subprocess.Popen([self.cgc, *args, "--config", str(self.config)], stdout=log,
                                            stderr=subprocess.STDOUT, env=self.env(), cwd=self.work, **kwargs)

    def stop(self, name: str) -> int | None:
        proc = self.procs.get(name)
        if proc is None or proc.poll() is not None:
            return None if proc is None else proc.returncode
        if os.name == "nt":
            proc.terminate()
        else:
            proc.send_signal(signal.SIGTERM)
        try:
            return proc.wait(20)
        except subprocess.TimeoutExpired:
            proc.kill()
            return proc.wait(5)

    def wait_healthy(self, timeout: float = 30) -> dict:
        end = time.time() + timeout
        while time.time() < end:
            require(self.procs["serve"].poll() is None, "cgc serve exited during startup; see serve.log")
            try:
                code, body = self.http("GET", "/v1/health")
                if code == 200:
                    return body
            except OSError:
                pass
            time.sleep(0.1)
        raise SmokeFailure("controller did not become healthy")

    def wait_for(self, job_id: str, states: tuple[str, ...], timeout: float = 120) -> dict:
        end = time.time() + timeout
        status: dict = {}
        while time.time() < end:
            status = self.cli_json("status", job_id, token=self.agent_token)
            if status["state"] in states:
                return status
            time.sleep(0.25)
        raise SmokeFailure(f"job {job_id} did not reach {states}; last state {status.get('state')}")

    def live_resources(self) -> list[str]:
        with sqlite3.connect(self.admin / "state" / "simulator.db") as conn:
            return [r[0] for r in conn.execute("SELECT name FROM sim_resources WHERE terminated_at IS NULL")]

    def job(self, name: str, **env: str) -> dict:
        return {
            "schema_version": 1, "name": name, "project": "smoke",
            "image": "busybox@sha256:73aaf090f3d85aa34ee199857f03fa3a95c8ede2ffd4cc2cdb5b94e566b11662",
            "command": ["sh", "-c", "sha256sum /job/inputs/data/input.txt > /job/outputs/result/digest.txt"],
            "resources": {"gpu_type": "NVIDIA RTX A4000", "gpu_count": 1, "container_disk_gb": 10,
                          "temp_volume_gb": 0},
            "limits": {"max_runtime_minutes": 30, "max_total_usd": "1.00", "max_hourly_rate_usd": "0.75"},
            "inputs": [{"path": "data/input.txt", "sha256": INPUT_SHA, "size_bytes": len(INPUT)}],
            "outputs": [{"path": "result/digest.txt", "required": True}],
            "checkpoints": None, "model_cache": {"download_gb": "0", "persistent": False},
            "storage": {"persistent": False}, "env": dict(env),
        }

    def submit(self, spec: dict, key: str) -> str:
        path = self.work / f"{key}.json"
        path.write_text(json.dumps(spec, indent=2), encoding="utf-8")
        return self.cli_json("submit", str(path), "--inputs", str(self.inputs), "--idempotency-key", key,
                             token=self.agent_token)["job_id"]

    # ------------------------------------------------------------------ steps
    def setup(self) -> str:
        (self.admin / "state").mkdir(parents=True)
        (self.inputs / "data").mkdir(parents=True)
        (self.inputs / "data" / "input.txt").write_bytes(INPUT)
        policy = {
            "schema_version": 1,
            "limits": {"max_hourly_rate_usd": "0.75", "max_runtime_minutes": 120, "max_gpus_per_job": 1,
                       "max_concurrent_gpus": 1},
            "budgets": {"global_usd": "5.00", "projects": {"smoke": "2.00"}},
            "pricing": {"max_price_age_seconds": 900, "max_storage_rate_age_seconds": 7776000},
            "overhead": {"provisioning_minutes": 5, "teardown_minutes": 2, "model_download_mbps": 400,
                         "safety_margin_percent": 10},
            "storage": {"allow_persistent_storage": False, "allow_persistent_model_cache": False},
            "live_mode_enabled": False,
        }
        config = {
            "schema_version": 1, "install_id": "smokeapp", "database": "state/controller.db", "policy": "policy.json",
            "artifacts_dir": "state/artifacts",
            "provider": {"kind": "simulator", "simulator": {
                "state": "state/simulator.db", "seed": SEED, "time_scale": self.time_scale, "boot_seconds": 30,
                "billing_delay_seconds": 60, "consistency_seconds": 10, "default_workload_seconds": 120}},
            "scheduler": {"poll_seconds": 0.2},
            "supervisor": {"poll_seconds": 0.5, "orphan_grace_seconds": 120},
            "service": {"host": "127.0.0.1", "port": self.port},
            "alerts": {"file": "state/alerts.jsonl"},
        }
        for name, data in (("policy.json", policy), ("admin-config.json", config)):
            (self.admin / name).write_text(json.dumps(data, indent=2), encoding="utf-8")
            os.chmod(self.admin / name, 0o600)
        self.admin_token = self.cli("admin", "init", "--config", str(self.config)).stdout.strip()
        self.agent_token = self.cli("admin", "token-create", "--config", str(self.config), "--name", "smoke-agent",
                                    "--project", "smoke").stdout.strip()
        return f"admin dir {self.admin}"

    def startup(self) -> str:
        self.start("serve")
        health = self.wait_healthy()
        self.start("supervisor")
        time.sleep(1)
        require(self.procs["supervisor"].poll() is None, "cgc supervisor run exited; see supervisor.log")
        who = self.cli_json("whoami", token=self.agent_token)
        require(who["role"] == "agent" and who["projects"] == ["smoke"], f"unexpected whoami {who}")
        require(self.http("GET", "/v1/jobs")[0] == 401, "an unauthenticated request was not refused")
        return f"version {health['version']} at {self.url}"

    def run_job(self) -> None:
        spec = self.job("smoke-job")
        self.spec = spec
        state: dict = {}

        def submission() -> str:
            estimate = self.cli_json("estimate", str(self._write("estimate.json", spec)), token=self.agent_token)
            state["estimate"] = float(estimate["total_usd"])
            state["job_id"] = self.submit(spec, "smoke-1")
            require(self.submit(spec, "smoke-1") == state["job_id"], "a retried submission created another job")
            return f"job {state['job_id']}, estimate ${estimate['total_usd']}"

        def execution() -> str:
            self.wait_for(state["job_id"], ("RUNNING", "COLLECTING", "TERMINATING", "TERMINATED", "RECONCILED"))
            final = self.wait_for(state["job_id"], ("RECONCILED",))
            require(final["outcome"] == "succeeded" and final["exit_code"] == 0, f"job ended {final}")
            state["final"] = final
            return f"outcome {final['outcome']}, exit code {final['exit_code']}"

        def status() -> str:
            code, api = self.http("GET", f"/v1/jobs/{state['job_id']}", token=self.agent_token)
            require(code == 200 and api["state"] == "RECONCILED", f"API status {code} {api}")
            listed = [j["job_id"] for j in self.cli_json("jobs", token=self.agent_token)["jobs"]]
            require(state["job_id"] in listed, "job missing from cgc jobs")
            logs = self.cli("logs", state["job_id"], token=self.agent_token).stdout
            for s in ("RESERVED", "PROVISIONING", "RUNNING", "COLLECTING", "TERMINATING", "TERMINATED", "RECONCILED"):
                require(s in logs, f"{s} missing from the job log")
            return "CLI and API agree; log has every state"

        def artifacts() -> str:
            dest = self.work / "results"
            fetched = self.cli_json("fetch", state["job_id"], "--dest", str(dest), token=self.agent_token)
            require(fetched["written"] == ["result/digest.txt"] and fetched["missing"] == [], f"fetch {fetched}")
            command = hashlib.sha256(json.dumps(spec["command"]).encode()).hexdigest()
            expected = f"simulated output\npath=result/digest.txt\nseed={SEED}\ncommand={command}\n".encode()
            data = (dest / "result" / "digest.txt").read_bytes()
            require(data == expected, "artifact content differs from the deterministic expectation")
            return f"result/digest.txt sha256 {hashlib.sha256(data).hexdigest()[:16]}…"

        def budget() -> str:
            charged = float(state["final"]["charged_usd"])
            require(0 < charged <= state["estimate"], f"charge {charged} outside (0, estimate {state['estimate']}]")
            b = self.cli_json("budget", token=self.agent_token)["projects"]["smoke"]
            require(abs(float(b["committed_usd"]) - charged) < 1e-6, f"committed {b} != charged {charged}")
            require(abs(float(b["available_usd"]) - (float(b["limit_usd"]) - charged)) < 1e-6, f"available {b}")
            return f"charged ${charged:.6f} of a ${state['estimate']:.6f} reservation; reservation released"

        def cleanup() -> str:
            require(self.live_resources() == [], f"live simulated resources remain: {self.live_resources()}")
            sup = json.loads(self.cli("supervisor", "status", "--config", str(self.config)).stdout)
            require(not sup["unresolved_orphans"] and not sup["held_reservations"] and not sup["active_jobs"],
                    f"supervisor reports leftovers: {sup}")
            return "no live resources, no orphans, no held reservations"

        self.check("submission", submission)
        self.check("execution", execution)
        self.check("status", status)
        self.check("artifact retrieval", artifacts)
        self.check("budget reconciliation", budget)
        self.check("resource cleanup", cleanup)

    def cancellation(self) -> str:
        job_id = self.submit(self.job("cancel-me", SIM_WORKLOAD_SECONDS="100000"), "cancel-1")
        self.wait_for(job_id, ("RUNNING",))
        self.cli("cancel", job_id, token=self.agent_token)
        final = self.wait_for(job_id, ("RECONCILED",))
        require(final["outcome"] == "cancelled", f"outcome {final['outcome']}")
        require(self.live_resources() == [], "resources left after cancellation")
        return f"cancelled while running; charged ${final['charged_usd']}"

    def emergency_stop(self) -> str:
        job_id = self.submit(self.job("stop-me", SIM_WORKLOAD_SECONDS="100000"), "estop-1")
        self.wait_for(job_id, ("RUNNING",))
        denied = self.cli("admin", "emergency-stop", "--reason", "agent", token=self.agent_token, check=False)
        require(denied.returncode == 1 and "403" in denied.stderr, "the agent token could set the emergency stop")
        self.cli("admin", "emergency-stop", "--reason", "smoke test drill", token=self.admin_token)
        final = self.wait_for(job_id, ("RECONCILED",))
        require(final["outcome"] == "emergency_stop", f"outcome {final['outcome']}")
        require(self.live_resources() == [], "resources left after the emergency stop")
        blocked = self.cli("submit", str(self._write("blocked.json", self.job("blocked"))), "--inputs",
                           str(self.inputs), "--idempotency-key", "estop-2", token=self.agent_token, check=False)
        require(blocked.returncode == 1 and "423" in blocked.stderr, "a submission was accepted under the stop")
        self.cli("admin", "emergency-clear", token=self.admin_token)
        after = self.submit(self.job("after-clear"), "estop-3")
        require(self.wait_for(after, ("RECONCILED",))["outcome"] == "succeeded", "job after clearing failed")
        return "running job stopped, submissions refused (423), agent refused (403), cleared by admin"

    def restart_recovery(self) -> str:
        job_id = self.submit(self.job("survivor", SIM_WORKLOAD_SECONDS="600"), "kill-1")
        self.wait_for(job_id, ("RUNNING",))
        self.procs["serve"].kill()
        self.procs["serve"].wait(10)
        self.start("serve")
        self.wait_healthy()
        final = self.wait_for(job_id, ("RECONCILED",))
        require(final["outcome"] == "succeeded", f"outcome {final['outcome']} after restart")
        require(self.live_resources() == [], "resources left after recovery")
        return "controller killed mid-job, restarted, job finished"

    def shutdown(self) -> str:
        codes = {name: self.stop(name) for name in ("serve", "supervisor")}
        if os.name != "nt":
            require(codes == {"serve": 0, "supervisor": 0}, f"exit codes {codes}")
        try:
            self.http("GET", "/v1/health")
            raise SmokeFailure("the service still answers after shutdown")
        except OSError:
            pass
        return f"exit codes {codes}"

    def _write(self, name: str, data: dict) -> Path:
        path = self.work / name
        path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return path

    def run(self) -> bool:
        try:
            self.check("setup", self.setup)
            self.check("startup", self.startup)
            self.run_job()
            self.check("cancellation", self.cancellation)
            self.check("emergency stop", self.emergency_stop)
            self.check("restart recovery", self.restart_recovery)
            self.check("shutdown", self.shutdown)
            return True
        except Exception:  # noqa: BLE001 - already recorded by check()
            return False
        finally:
            for name in list(self.procs):
                if self.procs[name].poll() is None:
                    self.procs[name].kill()


def install_fresh(target: Path) -> str:
    """Create a virtual environment and pip-install this checkout into it (needs PyPI access)."""
    subprocess.run([sys.executable, "-m", "venv", str(target)], check=True)
    python = target / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
    subprocess.run([str(python), "-m", "pip", "install", "--quiet", str(ROOT)], check=True)
    return str(target / ("Scripts/cgc.exe" if os.name == "nt" else "bin/cgc"))


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--workdir", type=Path, help="Working directory (default: a new temporary directory).")
    parser.add_argument("--report", type=Path, help="Write the JSON report here.")
    parser.add_argument("--install", action="store_true", help="Install this checkout into a fresh venv first.")
    parser.add_argument("--cgc", help="Path of the cgc executable to test (default: the installed one).")
    parser.add_argument("--time-scale", type=int, default=60, help="Simulated seconds per real second.")
    parser.add_argument("--keep", action="store_true", help="Keep the working directory.")
    args = parser.parse_args(argv)

    workdir = args.workdir or Path(tempfile.mkdtemp(prefix="cgc-smoke-"))
    workdir.mkdir(parents=True, exist_ok=True)
    installed_from = "existing installation"
    if args.install:
        cgc = install_fresh(workdir / "venv")
        installed_from = f"fresh venv {workdir / 'venv'}"
    else:
        cgc = args.cgc or shutil.which("cgc", path=sysconfig.get_path("scripts")) or shutil.which("cgc")
    if not cgc:
        print("error: cgc is not installed; run with --install or pip install the package", file=sys.stderr)
        return 2

    smoke = Smoke(workdir, cgc, args.time_scale)
    started = time.time()
    ok = smoke.run()
    report = {
        "ok": ok, "provider": "simulator", "live_mode": False, "cgc": cgc, "installed_from": installed_from,
        "python": sys.version.split()[0], "platform": sys.platform, "time_scale": args.time_scale,
        "seconds": round(time.time() - started, 1), "checks": smoke.checks, "workdir": str(workdir),
    }
    if args.report:
        args.report.parent.mkdir(parents=True, exist_ok=True)
        args.report.write_text(json.dumps(report, indent=2), encoding="utf-8")
    print(("SMOKE TEST PASSED" if ok else "SMOKE TEST FAILED") + f" in {report['seconds']}s", flush=True)
    if ok and not args.keep and not args.workdir:
        shutil.rmtree(workdir, ignore_errors=True)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
