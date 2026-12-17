"""Operator tool for the independent AI pilot (issue #11).

Starts a self-contained controller (``cgc serve`` plus ``cgc supervisor run``) on the
simulated provider and writes a *handout* directory: everything the pilot agent gets,
and nothing more. The handout holds an agent-role token scoped to project ``pilot``; the
administrator token and config stay in ``operator/``.

    python scripts/pilot_env.py up --dir ~/cgc-pilot [--host 127.0.0.1] [--port 8770] [--time-scale 60]
    python scripts/pilot_env.py status --dir ~/cgc-pilot
    python scripts/pilot_env.py revoke --dir ~/cgc-pilot      # the pilot token stops working at once
    python scripts/pilot_env.py down --dir ~/cgc-pilot        # revoke, then stop both processes

Layout:
    <dir>/operator/   admin-config.json, policy.json, admin.token, state/, logs/, pids.json   (keep private)
    <dir>/handout/    connection.json, pilot.token, pilot.env, PILOT_GUIDE.md, inputs/, scenarios/

No cloud provider is contacted, no credential exists and live mode is off: the config
uses ``provider.kind: simulator``. Standard library only.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import sysconfig
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SEED = 2027
TOKEN_NAME = "pilot-agent"  # noqa: S105 - a token *name*, not a secret
PROJECT = "pilot"
INPUT = b"hello world\n"


def _cgc(explicit: str | None) -> str:
    found = explicit or shutil.which("cgc", path=sysconfig.get_path("scripts")) or shutil.which("cgc")
    if not found:
        raise SystemExit("error: cgc is not installed (pip install the package first)")
    return found


def _env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if not k.startswith(("CGC_", "RUNPOD"))}


def _private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    with os.fdopen(os.open(path, flags, 0o600), "w", encoding="utf-8") as fh:
        fh.write(text)
    try:
        os.chmod(path, 0o600)
    except OSError:  # pragma: no cover - Windows
        pass


def _run(cgc: str, *args: str) -> str:
    proc = subprocess.run([cgc, *args], env=_env(), capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        raise SystemExit(f"error: cgc {' '.join(args)} failed: {proc.stdout}{proc.stderr}")
    return proc.stdout.strip()


def _alive(pid: int) -> bool:
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        code = ctypes.c_ulong()
        ok = kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
        kernel32.CloseHandle(handle)
        return bool(ok) and code.value == 259  # STILL_ACTIVE
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    try:  # a zombie (exited, not yet reaped) is not running
        with open(f"/proc/{pid}/stat", encoding="ascii") as fh:
            return fh.read().split(")")[-1].split()[0] != "Z"
    except OSError:
        return True


def _stop(pid: int) -> None:
    if not _alive(pid):
        return
    if os.name == "nt":
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, check=False)
    else:
        os.kill(pid, signal.SIGTERM)
    end = time.time() + 20
    while time.time() < end and _alive(pid):
        time.sleep(0.1)
    if _alive(pid) and os.name != "nt":
        os.kill(pid, signal.SIGKILL)


def _health(url: str) -> bool:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"{url}/v1/health", timeout=5) as resp:  # noqa: S310 - operator-chosen http URL
            return resp.status == 200
    except (OSError, urllib.error.URLError):
        return False


def _tail(log: Path, lines: int = 40) -> str:
    try:
        text = log.read_text(encoding="utf-8", errors="replace").splitlines()[-lines:]
    except OSError:
        return f"(no log at {log})"
    return "\n".join(text) or "(log is empty)"


def _port_free(host: str, port: int) -> bool:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    with socket.socket(family, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


def _fail(what: str, log: Path) -> SystemExit:
    return SystemExit(f"error: the {what} did not start. Last lines of {log}:\n{_tail(log)}")


def _spawn(cgc: str, args: list[str], log: Path, cwd: Path) -> int:
    log.parent.mkdir(parents=True, exist_ok=True)
    attempts: list[dict] = [{"start_new_session": True}]
    if os.name == "nt":
        detached = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.DETACHED_PROCESS
        # Leave the caller's job object when allowed, so a sandbox that kills its job when a
        # command ends does not take the controller with it; fall back when breakaway is denied.
        attempts = [{"creationflags": detached | subprocess.CREATE_BREAKAWAY_FROM_JOB},
                    {"creationflags": detached}]
    with open(log, "ab") as out:
        for i, kwargs in enumerate(attempts):
            try:
                proc = subprocess.Popen([cgc, *args], stdout=out, stderr=subprocess.STDOUT,
                                        stdin=subprocess.DEVNULL, env=_env(), cwd=cwd, **kwargs)
            except OSError:
                if i == len(attempts) - 1:
                    raise
                continue
            return proc.pid
    raise AssertionError("unreachable")


def up(args: argparse.Namespace) -> dict:
    base: Path = args.dir.resolve()
    operator, handout = base / "operator", base / "handout"
    pids_file = operator / "pids.json"
    if pids_file.exists() and any(_alive(p) for p in json.loads(pids_file.read_text()).values()):
        raise SystemExit(f"error: a pilot environment is already running in {base}; run down first")
    if handout.exists() or (operator / "state").exists():
        raise SystemExit(f"error: {base} already holds a pilot environment; use a new --dir")
    cgc = _cgc(args.cgc)
    host = args.host
    if not _port_free(host, args.port):
        raise SystemExit(f"error: {host}:{args.port} is already in use; pick another --port")
    url = f"http://{'127.0.0.1' if host in ('0.0.0.0', '::') else host}:{args.port}"  # noqa: S104

    (operator / "state").mkdir(parents=True)
    _private(operator / "policy.json", (ROOT / "pilot" / "policy.json").read_text(encoding="utf-8"))
    config = {
        "schema_version": 1, "install_id": "pilot01", "database": "state/controller.db", "policy": "policy.json",
        "artifacts_dir": "state/artifacts",
        "provider": {"kind": "simulator", "simulator": {
            "state": "state/simulator.db", "seed": SEED, "time_scale": args.time_scale, "boot_seconds": 30,
            "billing_delay_seconds": 60, "consistency_seconds": 10, "default_workload_seconds": 120}},
        "scheduler": {"poll_seconds": 0.5},
        "supervisor": {"poll_seconds": 1.0, "orphan_grace_seconds": 120},
        "service": {"host": host, "port": args.port},
        "alerts": {"file": "state/alerts.jsonl"},
    }
    _private(operator / "admin-config.json", json.dumps(config, indent=2))
    cfg = str(operator / "admin-config.json")
    _private(operator / "admin.token", _run(cgc, "admin", "init", "--config", cfg) + "\n")
    pilot_token = _run(cgc, "admin", "token-create", "--config", cfg, "--name", TOKEN_NAME, "--project", PROJECT)

    handout.mkdir(parents=True)
    _private(handout / "pilot.token", pilot_token + "\n")
    _private(handout / "pilot.env", f"CGC_SERVER={url}\nCGC_TOKEN={pilot_token}\n")
    connection = {"server": url, "token_file": "pilot.token", "project": PROJECT,
                  "provider": "simulated (no cloud, no cost)", "time_scale": args.time_scale,
                  "guide": "PILOT_GUIDE.md", "inputs_dir": "inputs", "scenarios_dir": "scenarios"}
    (handout / "connection.json").write_text(json.dumps(connection, indent=2) + "\n", encoding="utf-8")
    shutil.copyfile(ROOT / "PILOT_GUIDE.md", handout / "PILOT_GUIDE.md")
    shutil.copytree(ROOT / "pilot" / "scenarios", handout / "scenarios")
    (handout / "inputs" / "data").mkdir(parents=True)
    (handout / "inputs" / "data" / "input.txt").write_bytes(INPUT)

    logs = operator / "logs"
    pids = {"controller": _spawn(cgc, ["serve", "--config", cfg], logs / "controller.log", operator)}
    pids_file.write_text(json.dumps(pids), encoding="utf-8")
    end = time.time() + args.start_timeout
    while not _health(url):
        if time.time() > end or not _alive(pids["controller"]):
            _stop(pids["controller"])
            raise _fail("controller", logs / "controller.log")
        time.sleep(0.2)
    pids["supervisor"] = _spawn(cgc, ["supervisor", "run", "--config", cfg], logs / "supervisor.log", operator)
    pids_file.write_text(json.dumps(pids), encoding="utf-8")
    time.sleep(1)
    if not _alive(pids["supervisor"]):
        _stop(pids["controller"])
        raise _fail("supervisor", logs / "supervisor.log")
    return {"server": url, "listen": f"{host}:{args.port}", "handout": str(handout), "operator": str(operator),
            "provider": "simulator", "live_mode": False, "time_scale": args.time_scale, "pids": pids,
            "warning": None if host in ("127.0.0.1", "localhost", "::1") else
            "listening beyond loopback over plain HTTP: anyone who can reach this port and has the token can use it"}


def status(args: argparse.Namespace) -> dict:
    base: Path = args.dir.resolve()
    pids_file = base / "operator" / "pids.json"
    if not pids_file.exists():
        raise SystemExit(f"error: no pilot environment was started in {base} (run up; if up failed, "
                         "read its error and start again with a new --dir)")
    pids = json.loads(pids_file.read_text(encoding="utf-8"))
    conn = json.loads((base / "handout" / "connection.json").read_text(encoding="utf-8"))
    out = {"server": conn["server"], "healthy": _health(conn["server"]), "handout": str(base / "handout")}
    for name, pid in pids.items():
        out[name] = {"pid": pid, "running": _alive(pid)}
    return out


def revoke(args: argparse.Namespace) -> dict:
    cfg = args.dir.resolve() / "operator" / "admin-config.json"
    _run(_cgc(args.cgc), "admin", "token-revoke", "--config", str(cfg), "--name", TOKEN_NAME)
    return {"revoked": TOKEN_NAME}


def down(args: argparse.Namespace) -> dict:
    base: Path = args.dir.resolve()
    result: dict = {}
    try:
        result.update(revoke(args))
    except SystemExit as exc:
        result["revoke_error"] = str(exc)
    pids_file = base / "operator" / "pids.json"
    pids = json.loads(pids_file.read_text(encoding="utf-8")) if pids_file.exists() else {}
    for name in ("supervisor", "controller"):
        if name in pids:
            _stop(pids[name])
    result["stopped"] = {name: not _alive(pid) for name, pid in pids.items()}
    return result


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("up", "status", "revoke", "down"):
        p = sub.add_parser(name)
        p.add_argument("--dir", type=Path, required=True, help="Pilot environment directory.")
        p.add_argument("--cgc", help="cgc executable (default: the installed one).")
        if name == "up":
            p.add_argument("--host", default="127.0.0.1",
                           help="Listen address. Keep loopback unless the pilot runs on another machine.")
            p.add_argument("--port", type=int, default=8770)
            p.add_argument("--time-scale", type=int, default=60, help="Simulated seconds per real second.")
            p.add_argument("--start-timeout", type=float, default=90,
                           help="Seconds to wait for the controller to answer /v1/health.")
    args = parser.parse_args(argv)
    result = {"up": up, "status": status, "revoke": revoke, "down": down}[args.command](args)
    print(json.dumps(result, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
