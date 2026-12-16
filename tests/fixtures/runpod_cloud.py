"""Offline RunPod fixture: a stateful fake of the REST API v2 and of the HTTP proxy.

It plays the part of RunPod, not of our code. The adapter under test talks to it through
its normal ``Transport`` interface, and the proxy forwards real HTTP requests to the real
pod agent, which this fixture starts as a local process from the ``entrypoint`` and
``env`` of the create request, exactly as a container would. The only things it supplies
itself are what a container runtime supplies: a free local port in place of the
container's port 8000 and a scratch directory in place of the container's ``/job``.

Behaviour modelled on the official OpenAPI document and docs:

* ``Authorization: Bearer`` keys belong to an account and have a permission level:
  ``all`` (read/write), ``read_only`` or ``none``. Unknown keys get ``401``; a key without
  the needed permission gets ``403``. Each account sees only its own resources.
* Pods go PROVISIONING -> RUNNING after ``boot_seconds`` of fake time (``None``: never).
  Terminated pods leave the listing and ``GET`` answers ``404``.
* ``restarts: {policy: NEVER, terminateOnExit: true}`` terminates the pod when its main
  process exits; ``policy: NEVER`` alone stops it (EXITED).
* Billing records are hourly buckets of ``cost`` x seconds alive.
* The proxy serves ``https://<pod>-<port>.proxy.runpod.net``; a pod that is not running,
  or whose service is not listening yet, answers ``502``.

Fault injection (``add_fault``) can drop connections, answer ``524``, or corrupt or
truncate bodies in either direction.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from cloud_gpu_controller.providers.runpod import HttpResponse

FIXTURES = Path(__file__).resolve().parent / "runpod"
CREATE_FIELDS = {"name", "image", "cloud", "gpu", "cpu", "disk", "cmd", "entrypoint", "args", "env", "ports",
                 "stopAt", "dataCenterIds", "mounts", "restarts", "registry", "templateId", "queue",
                 "globalNetworking", "startJupyter", "startSsh"}


def rfc3339(epoch: float) -> str:
    return datetime.fromtimestamp(int(epoch), UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(value: str) -> int:
    return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@dataclass
class Pod:
    id: str
    account: str
    name: str
    body: dict[str, Any]
    created_at: int
    cost: float
    status: str = "PROVISIONING"
    terminated_at: int | None = None
    port: int | None = None
    proc: subprocess.Popen | None = field(default=None, repr=False)
    root: Path | None = None

    def json(self) -> dict[str, Any]:
        b = self.body
        return {"id": self.id, "name": self.name, "status": self.status, "cost": self.cost,
                "createdAt": rfc3339(self.created_at), "image": b.get("image", ""), "disk": b.get("disk", 0),
                "env": b.get("env", {}), "ports": b.get("ports", []), "stopAt": b.get("stopAt"),
                "gpu": {"id": b.get("gpu", {}).get("id"), "count": b.get("gpu", {}).get("count", 1)},
                "restarts": b.get("restarts", {"policy": "ALWAYS", "terminateOnExit": False}),
                "mounts": b.get("mounts", {}), "cloud": b.get("cloud", "SECURE")}


@dataclass
class Volume:
    id: str
    account: str
    name: str
    size: int
    data_center: str
    created_at: int
    deleted_at: int | None = None


@dataclass
class Fault:
    target: str          # "api" or "proxy"
    method: str
    pattern: re.Pattern[str]
    kind: str            # drop | 502 | 524 | corrupt | truncate | timeout
    remaining: int


class FakeRunPodCloud:
    def __init__(self, root: Path, clock: Callable[[], int], *, keys: dict[str, tuple[str, str]],
                 boot_seconds: int | None = 60, volume_usd_per_gb_month: float = 0.07) -> None:
        self.root = root
        self.clock = clock
        self.keys = keys                      # key -> (account, permission)
        self.boot_seconds = boot_seconds
        self.volume_rate = volume_usd_per_gb_month
        self.catalog = json.loads((FIXTURES / "catalog_gpus.json").read_text(encoding="utf-8"))
        self.pods: dict[str, Pod] = {}
        self.volumes: dict[str, Volume] = {}
        self.faults: list[Fault] = []
        self.calls: list[dict[str, Any]] = []
        self.proxy_calls: list[dict[str, Any]] = []
        self.output_bytes_served: dict[str, int] = {}
        self._counter = 0
        self._lock = threading.RLock()

    # ----------------------------------------------------------------- helpers for tests
    def add_fault(self, target: str, method: str, pattern: str, kind: str, times: int = 1) -> None:
        self.faults.append(Fault(target, method, re.compile(pattern), kind, times))

    def seed_pod(self, name: str, *, account: str = "acct-main", status: str = "RUNNING", cost: float = 0.27) -> str:
        with self._lock:
            pid = self._next("pod")
            self.pods[pid] = Pod(pid, account, name, {"image": "seeded@sha256:" + "0" * 64, "disk": 10,
                                                      "gpu": {"id": "NVIDIA RTX A4000", "count": 1}},
                                 self.clock() - 3600, cost, status)
            return pid

    def seed_volume(self, name: str, *, account: str = "acct-main", size: int = 10) -> str:
        with self._lock:
            vid = self._next("vol")
            self.volumes[vid] = Volume(vid, account, name, size, "EU-RO-1", self.clock() - 3600)
            return vid

    def live_pods(self, prefix: str = "") -> list[Pod]:
        self.tick()
        return [p for p in self.pods.values() if p.status != "TERMINATED" and p.name.startswith(prefix)]

    def live_volumes(self, prefix: str = "") -> list[Volume]:
        return [v for v in self.volumes.values() if v.deleted_at is None and v.name.startswith(prefix)]

    def running_processes(self) -> list[Pod]:
        return [p for p in self.pods.values() if p.proc is not None and p.proc.poll() is None]

    def billed_usd(self, pod_id: str) -> float:
        pod = self.pods[pod_id]
        end = pod.terminated_at if pod.terminated_at is not None else self.clock()
        return pod.cost * max(0, end - pod.created_at) / 3600

    def wait_for(self, predicate: Callable[[], bool], timeout: float = 20.0) -> bool:
        stop = time.monotonic() + timeout
        while time.monotonic() < stop:
            self.tick()
            if predicate():
                return True
            time.sleep(0.05)
        self.tick()
        return predicate()

    def close(self) -> None:
        for pod in self.pods.values():
            self._kill(pod)

    # ----------------------------------------------------------------- internals
    def _next(self, kind: str) -> str:
        self._counter += 1
        return f"{kind}_{self._counter:03d}"

    def _kill(self, pod: Pod) -> None:
        if pod.proc is not None and pod.proc.poll() is None:
            pod.proc.kill()
            try:
                pod.proc.wait(10)
            except subprocess.TimeoutExpired:
                pass
        if pod.root is not None:
            shutil.rmtree(pod.root, ignore_errors=True)  # container disk is erased with the pod

    def _start_container(self, pod: Pod) -> None:
        entrypoint = pod.body.get("entrypoint") or []
        if not entrypoint:
            return  # legacy pods run their own command; nothing to emulate
        pod.port = free_port()
        pod.root = self.root / "pods" / pod.id
        pod.root.mkdir(parents=True, exist_ok=True)
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "SYSTEMROOT", "PATHEXT", "TEMP", "TMP", "HOME")}
        env.update(pod.body.get("env") or {})
        env.update({"CGC_AGENT_PORT": str(pod.port), "CGC_AGENT_ROOT": str(pod.root / "job"),
                    "RUNPOD_POD_ID": pod.id, "RUNPOD_API_KEY": "pod-scoped-key-for-tests"})
        log = open(pod.root / "container.log", "ab")  # noqa: SIM115
        pod.proc = subprocess.Popen(list(entrypoint) + list(pod.body.get("cmd") or []), env=env,  # noqa: S603
                                    stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT)
        log.close()

    def tick(self) -> None:
        with self._lock:
            now = self.clock()
            for pod in self.pods.values():
                if pod.status == "PROVISIONING" and self.boot_seconds is not None \
                        and now >= pod.created_at + self.boot_seconds:
                    pod.status = "RUNNING"
                    self._start_container(pod)
                if pod.status == "RUNNING" and pod.proc is not None and pod.proc.poll() is not None:
                    restarts = pod.body.get("restarts") or {}
                    if restarts.get("policy") == "NEVER" and restarts.get("terminateOnExit"):
                        pod.status, pod.terminated_at = "TERMINATED", now
                        self._kill(pod)
                    else:
                        pod.status = "EXITED"

    def _fault(self, target: str, method: str, path: str) -> str | None:
        for f in self.faults:
            if f.remaining > 0 and f.target == target and f.method in (method, "*") and f.pattern.search(path):
                f.remaining -= 1
                return f.kind
        return None

    @staticmethod
    def _json(status: int, payload: Any) -> HttpResponse:
        return HttpResponse(status, {"Content-Type": "application/json"}, json.dumps(payload).encode())

    def _error(self, status: int, title: str) -> HttpResponse:
        return self._json(status, {"title": title, "status": status})

    # ----------------------------------------------------------------- REST API
    def api(self, method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> HttpResponse:
        parts = urlsplit(url)
        path, query = parts.path, {k: v[0] for k, v in parse_qs(parts.query).items()}
        self.calls.append({"method": method, "path": path, "query": query,
                           "body": json.loads(body) if body else None})
        self.tick()
        kind = self._fault("api", method, path)
        if kind == "drop":
            raise ConnectionError("connection reset by fake RunPod")
        if kind == "timeout":
            raise TimeoutError("fake RunPod timed out")
        if kind in ("502", "524"):
            return self._error(int(kind), "fault")
        auth = headers.get("Authorization", "")
        key = auth[7:] if auth.startswith("Bearer ") else ""
        if key not in self.keys:
            return self._error(401, "Unauthorized: invalid API key")
        account, permission = self.keys[key]
        if permission == "none" or (permission == "read_only" and method != "GET"):
            return self._error(403, "Forbidden: this API key does not have permission for this action")
        with self._lock:
            return self._route(method, path, query, json.loads(body) if body else None, account)

    def _route(self, method: str, path: str, q: dict[str, str], body: Any, account: str) -> HttpResponse:
        if method == "GET" and path == "/v2/account":
            return self._json(200, {"id": account, "email": None})
        if method == "GET" and path == "/v2/catalog/gpus":
            return self._json(200, self.catalog)
        if method == "GET" and path == "/v2/billing/balance":
            return self._json(200, {"balanceAmount": 12.34, "billingMode": "PREPAID"})
        if path == "/v2/pods" and method == "POST":
            return self._create_pod(body, account)
        if path == "/v2/pods" and method == "GET":
            pods = [p.json() for p in self.pods.values() if p.account == account and p.status != "TERMINATED"]
            return self._page(pods, "pods", q)
        m = re.fullmatch(r"/v2/pods/([^/]+)", path)
        if m:
            pod = self.pods.get(m.group(1))
            if pod is None or pod.account != account or pod.status == "TERMINATED":
                return self._error(404, "Not Found")
            if method == "GET":
                return self._json(200, pod.json())
            if method == "DELETE":
                pod.status, pod.terminated_at = "TERMINATED", self.clock()
                self._kill(pod)
                return HttpResponse(204, {}, b"")
        if path == "/v2/network-volumes" and method == "POST":
            vid = self._next("vol")
            self.volumes[vid] = Volume(vid, account, body["name"], int(body["size"]), body["dataCenter"], self.clock())
            return self._json(201, self._volume_json(self.volumes[vid]))
        if path == "/v2/network-volumes" and method == "GET":
            vols = [self._volume_json(v) for v in self.volumes.values()
                    if v.account == account and v.deleted_at is None]
            return self._page(vols, "networkVolumes", q)
        m = re.fullmatch(r"/v2/network-volumes/([^/]+)", path)
        if m:
            vol = self.volumes.get(m.group(1))
            if vol is None or vol.account != account or vol.deleted_at is not None:
                return self._error(404, "Not Found")
            if method == "GET":
                return self._json(200, self._volume_json(vol))
            if method == "DELETE":
                vol.deleted_at = self.clock()
                return HttpResponse(204, {}, b"")
        if method == "GET" and path == "/v2/billing/pods":
            pod = self.pods.get(q.get("podId", ""))
            if pod is None or pod.account != account:
                return self._json(200, {"records": []})
            end = pod.terminated_at if pod.terminated_at is not None else self.clock()
            return self._json(200, {"records": self._buckets(pod.created_at, end, pod.cost)})
        if method == "GET" and path == "/v2/billing/network-volumes":
            vol = self.volumes.get(q.get("networkVolumeId", ""))
            if vol is None or vol.account != account:
                return self._json(200, {"records": []})
            end = vol.deleted_at if vol.deleted_at is not None else self.clock()
            return self._json(200, {"records": self._buckets(vol.created_at, end,
                                                             vol.size * self.volume_rate / 730)})
        return self._error(404, "Not Found")

    def _page(self, items: list[dict[str, Any]], key: str, q: dict[str, str]) -> HttpResponse:
        limit = int(q.get("limit", "100"))
        start = int(q.get("cursor", "0") or 0)
        page = items[start:start + limit]
        more = start + limit < len(items)
        return self._json(200, {key: page, "pagination": {"nextCursor": str(start + limit) if more else None,
                                                          "hasNextPage": more}})

    @staticmethod
    def _volume_json(v: Volume) -> dict[str, Any]:
        return {"id": v.id, "name": v.name, "size": v.size, "dataCenter": v.data_center}

    @staticmethod
    def _buckets(start: int, end: int, usd_per_hour: float) -> list[dict[str, Any]]:
        records = []
        t = start - start % 3600
        while t < end:
            lo, hi = max(t, start), min(t + 3600, end)
            if hi > lo:
                records.append({"startTime": rfc3339(t), "endTime": rfc3339(t + 3600),
                                "totalAmount": round(usd_per_hour * (hi - lo) / 3600, 9)})
            t += 3600
        return records

    def _create_pod(self, body: Any, account: str) -> HttpResponse:
        if not isinstance(body, dict) or not body.get("name") or not body.get("image"):
            return self._error(400, "name and image are required")
        unknown = set(body) - CREATE_FIELDS
        if unknown:
            return self._error(400, f"unknown fields: {sorted(unknown)}")
        if "queue" in body:
            return self._error(400, "this fixture does not queue")
        gpu = body.get("gpu") or {}
        price = next((g["price"][body.get("cloud", "SECURE").lower()] for g in self.catalog["gpus"]
                      if g["id"] == gpu.get("id")), None)
        if not price:
            return self._error(400, "unknown or unavailable GPU type")
        restarts = body.get("restarts")
        if restarts is not None and (restarts.get("policy") not in ("ALWAYS", "ON_FAILURE", "NEVER")):
            return self._error(400, "invalid restart policy")
        if len(json.dumps(body)) > 102_400:
            return self._error(413, "request body exceeds 102400 bytes")
        pid = self._next("pod")
        pod = Pod(pid, account, body["name"], body, self.clock(), price * int(gpu.get("count", 1)))
        self.pods[pid] = pod
        return self._json(201, pod.json())

    # ----------------------------------------------------------------- HTTP proxy
    def proxy(self, method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float) -> HttpResponse:
        parts = urlsplit(url)
        m = re.fullmatch(r"([a-z0-9_]+)-(\d+)\.proxy\.runpod\.net", parts.hostname or "")
        target = parts.path + ("?" + parts.query if parts.query else "")
        self.proxy_calls.append({"method": method, "path": parts.path, "query": parts.query,
                                 "bytes_in": len(body or b"")})
        if parts.scheme != "https" or m is None:
            return self._error(404, "no such proxy route")
        self.tick()
        pod = self.pods.get(m.group(1))
        if pod is None or pod.status == "TERMINATED":
            return self._error(404, "pod not found")
        if pod.status != "RUNNING" or pod.port is None or str(pod.body.get("ports")).find(f"{m.group(2)}/http") < 0:
            return self._error(502, "bad gateway")
        kind = self._fault("proxy", method, target)
        if kind == "drop":
            raise ConnectionError("connection reset by fake proxy")
        if kind == "timeout":
            raise TimeoutError("fake proxy timed out")
        if kind in ("502", "524"):
            return self._error(int(kind), "fault")
        if kind == "corrupt" and body:
            body = bytes([body[0] ^ 0xFF]) + body[1:]
        conn = http.client.HTTPConnection("127.0.0.1", pod.port, timeout=min(timeout, 100))
        try:
            conn.request(method, target, body=body, headers={k: v for k, v in headers.items()
                                                              if k.lower() in ("authorization", "content-type")})
            resp = conn.getresponse()
            data = resp.read()
            status, rheaders = resp.status, dict(resp.getheaders())
        except (ConnectionError, OSError):
            return self._error(502, "bad gateway")
        finally:
            conn.close()
        if kind == "corrupt" and method == "GET" and data:
            data = bytes([data[0] ^ 0xFF]) + data[1:]
        if kind == "truncate":
            data = data[: len(data) // 2]
        if parts.path == "/v1/outputs" and status == 200:
            p = parse_qs(parts.query).get("path", [""])[0]
            self.output_bytes_served[p] = self.output_bytes_served.get(p, 0) + len(data)
        return HttpResponse(status, rheaders, data)


def python_executable() -> str:
    return sys.executable
