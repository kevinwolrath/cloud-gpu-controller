"""Per-job transfer agent that runs as PID 1 inside a RunPod pod.

Shipped by the controller in the pod's create request and started by a bootstrap that
checks its sha256. Standard library only, Python 3.8 or newer, so it runs in any image
that has ``python3``.

It serves a small authenticated HTTP API on ``CGC_AGENT_PORT``. The controller reaches
it through RunPod's HTTPS proxy (``https://<pod>-<port>.proxy.runpod.net``), which is
public and closes requests after 100 seconds, so:

* every request must carry ``Authorization: Bearer <CGC_AGENT_TOKEN>``. The token is
  HMAC(installation secret, pod name), unique to this pod;
* every request is short: uploads and downloads move one bounded chunk per request.

Safety backstops that need no controller:

* if no workload is started by ``CGC_AGENT_START_BY`` (epoch seconds), the agent exits;
* at ``CGC_AGENT_DEADLINE`` it kills the workload and exits;
* ``POST /v1/shutdown`` kills the workload and exits.

The pod is created with ``restarts: {policy: NEVER, terminateOnExit: true}``, so when
this process exits RunPod terminates the pod and its container disk stops billing.

API (all paths are relative POSIX paths, passed in the ``path`` query parameter):

=========================================  ==============================================
``GET  /v1/health``                        state and limits
``GET  /v1/inputs?path=``                  ``{size, complete}`` of an input being uploaded
``PUT  /v1/inputs?path=&offset=``          append one chunk; ``offset`` must equal the size
                                           already held, else ``409 {size}``
``POST /v1/inputs/commit?path=&sha256=&size=``  verify and publish; mismatch deletes the
                                           partial file and answers ``422``
``POST /v1/start``                         ``{command, env, outputs, checkpoint_dir}``
``GET  /v1/status``                        ``{state, exit_code, log_tail, manifest}``
``GET  /v1/outputs?path=&offset=&length=`` raw bytes of a file under ``outputs/``
``POST /v1/shutdown``                      stop the workload and exit
=========================================  ==============================================
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

VERSION = "1"
MAX_CHUNK = 8 * 1024 * 1024
LOG_TAIL = 4096
# Variables that must never reach the workload: the agent's own secrets and RunPod's
# pod-scoped API key, whose permissions are not documented.
SCRUB_PREFIXES = ("CGC_AGENT_",)
SCRUB_NAMES = ("RUNPOD_API_KEY", "PUBLIC_KEY", "JUPYTER_PASSWORD")


class Refused(Exception):
    def __init__(self, status: int, message: str, extra: dict | None = None) -> None:
        super().__init__(message)
        self.status = status
        self.extra = extra or {}


def safe_relative(value: str) -> str:
    if not value or len(value) > 512 or "\\" in value or "\x00" in value or value.startswith("/"):
        raise Refused(400, "unsafe path")
    parts = value.split("/")
    for part in parts:
        if part in ("", ".", "..") or part.startswith("~") or ":" in part:
            raise Refused(400, "unsafe path")
    return "/".join(parts)


def contained(root: str, rel: str) -> str:
    """Join ``rel`` under ``root`` and refuse any symlink on the way."""
    path = root
    for part in rel.split("/"):
        path = os.path.join(path, part)
        if os.path.islink(path):
            raise Refused(400, "symlinks are not followed")
    real_root = os.path.realpath(root)
    real = os.path.realpath(path)
    if real != real_root and not real.startswith(real_root + os.sep):
        raise Refused(400, "path escapes its directory")
    return path


def file_sha256(path: str) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


class Agent:
    def __init__(self, env: dict) -> None:
        self.token = env["CGC_AGENT_TOKEN"]
        if len(self.token) < 32:
            raise SystemExit("CGC_AGENT_TOKEN is too short")
        self.port = int(env.get("CGC_AGENT_PORT", "8000"))
        self.root = os.path.abspath(env.get("CGC_AGENT_ROOT", "/job"))
        self.deadline = float(env.get("CGC_AGENT_DEADLINE", "0")) or None
        self.start_by = float(env.get("CGC_AGENT_START_BY", "0")) or None
        self.max_input_bytes = int(env.get("CGC_AGENT_MAX_INPUT_BYTES", str(64 * 1024 ** 3)))
        self.inputs = os.path.join(self.root, "inputs")
        self.outputs = os.path.join(self.root, "outputs")
        self.work = os.path.join(self.root, "work")
        self.partial = os.path.join(self.root, ".partial")
        for d in (self.inputs, self.outputs, self.work, self.partial):
            os.makedirs(d, exist_ok=True)
        self.lock = threading.RLock()
        self.proc: subprocess.Popen | None = None
        self.log_path = os.path.join(self.root, "workload.log")
        self.exit_code: int | None = None
        self.stop_reason: str | None = None
        self._hash_cache: dict = {}
        self.server: ThreadingHTTPServer | None = None
        self.base_env = {k: v for k, v in env.items()
                         if not k.startswith(SCRUB_PREFIXES) and k not in SCRUB_NAMES}

    # ----------------------------------------------------------------- state
    def state(self) -> str:
        with self.lock:
            if self.proc is None:
                return "not_started"
            code = self.proc.poll()
            if code is None:
                return "running"
            if self.exit_code is None:
                self.exit_code = code
            return "exited"

    def input_bytes(self) -> int:
        total = 0
        for base in (self.inputs, self.partial):
            for dirpath, _dirs, files in os.walk(base):
                for name in files:
                    total += os.lstat(os.path.join(dirpath, name)).st_size
        return total

    # ----------------------------------------------------------------- inputs
    def _part(self, rel: str) -> str:
        return os.path.join(self.partial, hashlib.sha256(rel.encode()).hexdigest() + ".part")

    def input_state(self, rel: str) -> dict:
        final = contained(self.inputs, rel)
        if os.path.isfile(final):
            return {"size": os.path.getsize(final), "complete": True}
        part = self._part(rel)
        return {"size": os.path.getsize(part) if os.path.exists(part) else 0, "complete": False}

    def put_input(self, rel: str, offset: int, data: bytes) -> dict:
        with self.lock:
            if self.proc is not None:
                raise Refused(409, "inputs are read-only once the workload has started")
            final = contained(self.inputs, rel)
            if os.path.exists(final):
                raise Refused(409, "input already committed", {"size": os.path.getsize(final), "complete": True})
            part = self._part(rel)
            have = os.path.getsize(part) if os.path.exists(part) else 0
            if offset != have:
                raise Refused(409, "offset does not match the bytes held", {"size": have, "complete": False})
            if self.input_bytes() + len(data) > self.max_input_bytes:
                raise Refused(413, "input limit exceeded")
            with open(part, "ab") as fh:
                fh.write(data)
                fh.flush()
                os.fsync(fh.fileno())
            return {"size": have + len(data), "complete": False}

    def commit_input(self, rel: str, sha256: str, size: int) -> dict:
        with self.lock:
            final = contained(self.inputs, rel)
            if os.path.isfile(final):
                if os.path.getsize(final) == size and file_sha256(final) == sha256:
                    return {"size": size, "complete": True}
                raise Refused(409, "a different input is already committed at this path")
            part = self._part(rel)
            if not os.path.exists(part):
                raise Refused(404, "nothing uploaded for this path")
            if os.path.getsize(part) != size or file_sha256(part) != sha256:
                os.remove(part)
                raise Refused(422, "size or sha256 mismatch; partial upload discarded", {"size": 0})
            os.makedirs(os.path.dirname(final), exist_ok=True)
            contained(self.inputs, rel)  # re-check after creating parents
            os.replace(part, final)
            os.chmod(final, stat.S_IRUSR | stat.S_IRGRP | stat.S_IROTH)
            return {"size": size, "complete": True}

    # ----------------------------------------------------------------- workload
    def start(self, body: dict) -> dict:
        command = body.get("command")
        env = body.get("env") or {}
        if not isinstance(command, list) or not command or not all(isinstance(c, str) for c in command):
            raise Refused(400, "command must be a non-empty list of strings")
        if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()):
            raise Refused(400, "env must map strings to strings")
        with self.lock:
            if self.proc is not None:
                return {"state": self.state(), "started": False}
            if self.stop_reason is not None:
                raise Refused(409, f"agent is stopping: {self.stop_reason}")
            for d in (body.get("outputs") or []):
                parent = os.path.dirname(safe_relative(str(d)))
                if parent:
                    os.makedirs(contained(self.outputs, parent), exist_ok=True)
            ckpt = body.get("checkpoint_dir")
            if ckpt:
                os.makedirs(contained(self.outputs, safe_relative(str(ckpt))), exist_ok=True)
            run_env = dict(self.base_env)
            run_env.update({"CGC_INPUTS": self.inputs, "CGC_OUTPUTS": self.outputs, "CGC_WORK": self.work})
            run_env.update(env)
            log = open(self.log_path, "ab")  # noqa: SIM115 - handed to the child process
            kwargs: dict = {}
            if os.name == "posix":
                kwargs["start_new_session"] = True
            else:
                kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            try:
                self.proc = subprocess.Popen(command, cwd=self.work, env=run_env, stdin=subprocess.DEVNULL,  # noqa: S603
                                             stdout=log, stderr=subprocess.STDOUT, **kwargs)
            except OSError as exc:
                log.close()
                raise Refused(422, f"workload could not be started: {type(exc).__name__}") from None
            log.close()
            return {"state": "running", "started": True}

    def kill_workload(self) -> None:
        with self.lock:
            proc = self.proc
        if proc is None or proc.poll() is not None:
            return
        try:
            if os.name == "posix":
                os.killpg(proc.pid, signal.SIGKILL)
            else:
                proc.kill()
        except (ProcessLookupError, PermissionError, OSError):
            proc.kill()
        try:
            proc.wait(10)
        except subprocess.TimeoutExpired:
            pass

    def log_tail(self) -> str:
        try:
            with open(self.log_path, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                fh.seek(max(0, fh.tell() - LOG_TAIL))
                return fh.read().decode("utf-8", "replace")
        except OSError:
            return ""

    def manifest(self) -> list:
        entries = []
        root = self.outputs
        for dirpath, dirs, files in os.walk(root, followlinks=False):
            dirs[:] = sorted(d for d in dirs if not os.path.islink(os.path.join(dirpath, d)))
            for name in sorted(files):
                full = os.path.join(dirpath, name)
                try:
                    st = os.lstat(full)
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue  # symlinks and special files are never listed
                rel = os.path.relpath(full, root).replace(os.sep, "/")
                key = (rel, st.st_size, st.st_mtime_ns)
                digest = self._hash_cache.get(key)
                if digest is None:
                    try:
                        digest = file_sha256(full)
                    except OSError:
                        continue
                    self._hash_cache[key] = digest
                entries.append({"path": rel, "sha256": digest, "size": st.st_size})
        return entries

    def status(self) -> dict:
        state = self.state()
        return {"state": state, "exit_code": self.exit_code if state == "exited" else None,
                "log_tail": self.log_tail(), "manifest": self.manifest() if state != "not_started" else []}

    def read_output(self, rel: str, offset: int, length: int) -> bytes:
        path = contained(self.outputs, rel)
        flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
        try:
            fd = os.open(path, flags)
        except FileNotFoundError:
            raise Refused(404, "no such output") from None
        except OSError:
            raise Refused(400, "output cannot be opened safely") from None
        with os.fdopen(fd, "rb") as fh:
            if not stat.S_ISREG(os.fstat(fh.fileno()).st_mode):
                raise Refused(400, "not a regular file")
            fh.seek(offset)
            return fh.read(length)

    # ----------------------------------------------------------------- lifecycle
    def stop(self, reason: str) -> None:
        with self.lock:
            if self.stop_reason is None:
                self.stop_reason = reason
        self.kill_workload()
        shutil.rmtree(self.partial, ignore_errors=True)
        server = self.server
        if server is not None:
            threading.Thread(target=server.shutdown, daemon=True).start()

    def watchdog(self) -> None:
        while self.stop_reason is None:
            now = time.time()
            if self.deadline is not None and now >= self.deadline:
                self.stop("deadline reached")
                return
            if self.start_by is not None and self.proc is None and now >= self.start_by:
                self.stop("workload not started in time")
                return
            time.sleep(0.5)

    def serve(self) -> None:
        agent = self

        class Handler(BaseHTTPRequestHandler):
            server_version = "cgc-pod-agent/" + VERSION
            sys_version = ""

            def log_message(self, fmt: str, *args: object) -> None:  # no request logging: paths only, never tokens
                return

            def _reply(self, status: int, payload: object, raw: bool = False) -> None:
                body = payload if raw else json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/octet-stream" if raw else "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _authorised(self) -> bool:
                header = self.headers.get("Authorization", "")
                given = header[7:] if header.startswith("Bearer ") else ""
                return hmac.compare_digest(given.encode(), agent.token.encode())

            def _body(self) -> bytes:
                length = int(self.headers.get("Content-Length") or 0)
                if length < 0 or length > MAX_CHUNK:
                    raise Refused(413, "request body too large")
                return self.rfile.read(length) if length else b""

            def _handle(self, method: str) -> None:
                try:
                    if not self._authorised():
                        raise Refused(401, "unauthorised")
                    url = urlsplit(self.path)
                    q = {k: v[0] for k, v in parse_qs(url.query).items()}
                    route = (method, url.path)
                    if route == ("GET", "/v1/health"):
                        self._reply(200, {"version": VERSION, "state": agent.state(),
                                          "deadline": agent.deadline, "start_by": agent.start_by,
                                          "max_chunk": MAX_CHUNK})
                    elif route == ("GET", "/v1/inputs"):
                        self._reply(200, agent.input_state(safe_relative(q.get("path", ""))))
                    elif route == ("PUT", "/v1/inputs"):
                        offset = int(q.get("offset", "-1"))
                        self._reply(200, agent.put_input(safe_relative(q.get("path", "")), offset, self._body()))
                    elif route == ("POST", "/v1/inputs/commit"):
                        sha = q.get("sha256", "")
                        if len(sha) != 64:
                            raise Refused(400, "sha256 required")
                        self._reply(200, agent.commit_input(safe_relative(q.get("path", "")), sha,
                                                            int(q.get("size", "-1"))))
                    elif route == ("POST", "/v1/start"):
                        self._reply(200, agent.start(json.loads(self._body() or b"{}")))
                    elif route == ("GET", "/v1/status"):
                        self._reply(200, agent.status())
                    elif route == ("GET", "/v1/outputs"):
                        offset, length = int(q.get("offset", "0")), int(q.get("length", "0"))
                        if offset < 0 or length <= 0 or length > MAX_CHUNK:
                            raise Refused(400, "invalid range")
                        self._reply(200, agent.read_output(safe_relative(q.get("path", "")), offset, length), raw=True)
                    elif route == ("POST", "/v1/shutdown"):
                        self._reply(200, {"state": "stopping"})
                        agent.stop("shutdown requested")
                    else:
                        raise Refused(404, "not found")
                except Refused as exc:
                    self._reply(exc.status, {"error": str(exc), **exc.extra})
                except (ValueError, json.JSONDecodeError):
                    self._reply(400, {"error": "bad request"})

            def do_GET(self) -> None:  # noqa: N802
                self._handle("GET")

            def do_PUT(self) -> None:  # noqa: N802
                self._handle("PUT")

            def do_POST(self) -> None:  # noqa: N802
                self._handle("POST")

        self.server = ThreadingHTTPServer(("0.0.0.0", self.port), Handler)  # noqa: S104 - reached via RunPod's proxy
        self.server.daemon_threads = True
        threading.Thread(target=self.watchdog, name="cgc-agent-watchdog", daemon=True).start()
        try:
            self.server.serve_forever(poll_interval=0.2)
        finally:
            self.kill_workload()
            self.server.server_close()


def main() -> None:
    agent = Agent(dict(os.environ))
    agent.serve()
    sys.stdout.flush()
    os._exit(0)  # the container exits; RunPod terminates the pod (terminateOnExit)


if __name__ == "__main__":
    main()
