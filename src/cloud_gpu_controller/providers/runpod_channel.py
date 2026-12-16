"""Workload channel to a RunPod pod: the pod agent, its bootstrap, and the client side.

The pod API has no file transfer, so each job's pod runs ``agent/pod_agent.py`` as its
entrypoint (PID 1). The controller talks to it through RunPod's HTTP proxy,
``https://<pod_id>-<port>.proxy.runpod.net``, which the official docs describe as HTTPS
only, public, and limited to 100 seconds per request. Hence:

* **Authentication.** Every request carries ``Bearer <token>``, where the token is
  HMAC-SHA256(installation channel secret, pod name). The secret stays on the
  administrator hosts; a pod only ever learns its own token.
* **Short requests.** One bounded chunk per request, well under the proxy limit.
* **Shipping the agent.** The agent's source travels zlib-compressed in the pod's
  environment, with its sha256. The bootstrap in ``entrypoint`` refuses to run a copy
  that does not match.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
import zlib
from collections.abc import Callable
from functools import lru_cache
from importlib import resources
from typing import Any
from urllib.parse import urlencode

from cloud_gpu_controller.providers.base import (
    AuthorizationError,
    ChecksumMismatchError,
    FileEntry,
    LiveModeDisabledError,
    ProviderError,
    ProviderUnavailableError,
    RemoteInput,
    WorkloadSpec,
    WorkloadStatus,
)

AGENT_PORT = 8000
BOOTSTRAP = (
    "import base64,hashlib,os,zlib;"
    "c=zlib.decompress(base64.b64decode(os.environ['CGC_AGENT_CODE']));"
    "assert hashlib.sha256(c).hexdigest()==os.environ['CGC_AGENT_SHA256'],'agent checksum mismatch';"
    "exec(compile(c,'cgc_pod_agent','exec'),{'__name__':'__main__'})"
)
TRANSIENT_STATUSES = (404, 408, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524)


@lru_cache(maxsize=1)
def agent_source() -> bytes:
    return resources.files("cloud_gpu_controller.agent").joinpath("pod_agent.py").read_bytes()


def agent_sha256() -> str:
    return hashlib.sha256(agent_source()).hexdigest()


def channel_token(secret: bytes, pod_name: str) -> str:
    return hmac.new(secret, pod_name.encode(), hashlib.sha256).hexdigest()


def agent_environment(*, token: str, port: int, deadline: int, start_by: int | None,
                      max_input_bytes: int) -> dict[str, str]:
    return {
        "CGC_AGENT_TOKEN": token,
        "CGC_AGENT_PORT": str(port),
        "CGC_AGENT_ROOT": "/job",
        "CGC_AGENT_DEADLINE": str(int(deadline)),
        "CGC_AGENT_START_BY": str(int(start_by)) if start_by else "0",
        "CGC_AGENT_MAX_INPUT_BYTES": str(int(max_input_bytes)),
        "CGC_AGENT_CODE": base64.b64encode(zlib.compress(agent_source(), 9)).decode(),
        "CGC_AGENT_SHA256": agent_sha256(),
    }


class PodChannel:
    """Client for one installation's pod agents. Knows nothing about jobs."""

    def __init__(self, *, secret: bytes, transport: Callable[..., Any], port: int = AGENT_PORT,
                 proxy_domain: str = "proxy.runpod.net", timeout: float = 60.0,
                 redact: Callable[[str], str] = lambda s: s, ready_wait_seconds: float = 3.0,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        if len(secret) < 32:
            raise ProviderError("the channel secret must be at least 32 bytes")
        self._secret = secret
        self._transport = transport
        self.port = port
        self.proxy_domain = proxy_domain
        self.timeout = min(timeout, 90.0)  # stay under the proxy's 100-second limit
        self._redact = redact
        # A pod reported RUNNING may not be serving yet (RunPod's proxy answers 502 until the
        # agent listens). Read requests wait briefly for it, within a per-pod budget, so the
        # wait is paid once per pod and never on every scheduler round.
        self.ready_wait_seconds = ready_wait_seconds
        self._sleep = sleep
        self._wait_left: dict[str, float] = {}

    def __repr__(self) -> str:
        return f"PodChannel(port={self.port}, secret=<redacted>)"

    def token(self, pod_name: str) -> str:
        return channel_token(self._secret, pod_name)

    def _url(self, pod_id: str, path: str, query: dict[str, Any] | None = None) -> str:
        url = f"https://{pod_id}-{self.port}.{self.proxy_domain}{path}"
        return url + ("?" + urlencode(query) if query else "")

    def _call(self, pod_id: str, pod_name: str, method: str, path: str, query: dict[str, Any] | None = None,
              body: bytes | None = None, content_type: str = "application/octet-stream",
              accept: tuple[int, ...] = (200,)) -> tuple[int, bytes]:
        headers = {"Authorization": f"Bearer {self.token(pod_name)}", "User-Agent": "cloud-gpu-controller"}
        if body is not None:
            headers["Content-Type"] = content_type
        delay = 0.1
        while True:
            try:
                resp = self._transport(method, self._url(pod_id, path, query), headers, body, self.timeout)
            except LiveModeDisabledError:
                raise
            except (TimeoutError, OSError) as exc:
                raise ProviderUnavailableError(f"pod agent unreachable ({type(exc).__name__})") from None
            left = self._wait_left.setdefault(pod_id, self.ready_wait_seconds)
            if method != "GET" or resp.status not in (502, 503) or left <= 0:
                break
            pause = min(delay, left)
            self._wait_left[pod_id] = left - pause
            self._sleep(pause)
            delay *= 2
        if resp.status in accept:
            return resp.status, resp.body
        detail = self._detail(resp.body)
        if resp.status in (401, 403):
            raise AuthorizationError(f"pod agent refused the request ({resp.status}): channel token not accepted")
        if resp.status in TRANSIENT_STATUSES:
            raise ProviderUnavailableError(f"pod agent not reachable yet ({resp.status})")
        raise ProviderError(f"pod agent {method} {path} failed with {resp.status}: {detail}")

    def _detail(self, body: bytes) -> str:
        try:
            return self._redact(str(json.loads(body[:4000]).get("error", "")))[:200]
        except (ValueError, AttributeError):
            return ""

    @staticmethod
    def _json(body: bytes) -> dict[str, Any]:
        try:
            data = json.loads(body)
        except ValueError:
            raise ProviderUnavailableError("pod agent sent an unparseable reply") from None
        if not isinstance(data, dict):
            raise ProviderUnavailableError("pod agent sent an unexpected reply")
        return data

    # ----------------------------------------------------------------- inputs
    def input_state(self, pod_id: str, name: str, path: str) -> RemoteInput:
        _, body = self._call(pod_id, name, "GET", "/v1/inputs", {"path": path})
        data = self._json(body)
        return RemoteInput(int(data["size"]), bool(data["complete"]))

    def upload_chunk(self, pod_id: str, name: str, path: str, offset: int, data: bytes) -> RemoteInput:
        status, body = self._call(pod_id, name, "PUT", "/v1/inputs", {"path": path, "offset": offset}, body=data,
                                  accept=(200, 409))
        reply = self._json(body)
        if status == 409 and "size" not in reply:
            raise ProviderError(f"pod agent refused the upload of {path}: {reply.get('error', '')}")
        return RemoteInput(int(reply["size"]), bool(reply.get("complete", False)))

    def commit_input(self, pod_id: str, name: str, path: str, sha256: str, size: int) -> None:
        status, body = self._call(pod_id, name, "POST", "/v1/inputs/commit",
                                  {"path": path, "sha256": sha256, "size": size}, body=b"", accept=(200, 422))
        if status == 422:
            raise ChecksumMismatchError(f"{path}: size or sha256 mismatch on the pod; partial copy discarded")

    # ----------------------------------------------------------------- workload
    def start(self, pod_id: str, name: str, spec: WorkloadSpec) -> None:
        payload = {"command": list(spec.command), "env": dict(spec.env), "outputs": list(spec.outputs),
                   "checkpoint_dir": spec.checkpoint_dir}
        self._call(pod_id, name, "POST", "/v1/start", body=json.dumps(payload).encode(),
                   content_type="application/json")

    def status(self, pod_id: str, name: str) -> WorkloadStatus:
        _, body = self._call(pod_id, name, "GET", "/v1/status")
        data = self._json(body)
        try:
            manifest = tuple(FileEntry(str(e["path"]), str(e["sha256"]), int(e["size"]))
                             for e in data.get("manifest") or [])
            state = str(data["state"])
            code = data.get("exit_code")
            if state not in ("not_started", "running", "exited"):
                raise ValueError(state)
        except (KeyError, TypeError, ValueError):
            raise ProviderUnavailableError("pod agent status is malformed") from None
        return WorkloadStatus(state, int(code) if code is not None else None, manifest,
                              self._redact(str(data.get("log_tail", "")))[-4096:])

    def read(self, pod_id: str, name: str, path: str, offset: int, length: int) -> bytes:
        _, body = self._call(pod_id, name, "GET", "/v1/outputs", {"path": path, "offset": offset, "length": length})
        return body[:length]

    def shutdown(self, pod_id: str, name: str) -> None:
        self._call(pod_id, name, "POST", "/v1/shutdown", body=b"")
