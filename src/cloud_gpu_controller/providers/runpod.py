"""RunPod adapter (REST API v2, ``https://api.runpod.io/v2``).

Built from the official OpenAPI document (``runpod/docs``: ``api-reference-v2/openapi.json``).
See ``docs/providers/runpod.md`` for the capability assessment.

Safety properties:

* **Bounded requests.** Every request has a timeout and a response-size cap. Listings
  stop after ``max_pages``. Reads and deletes retry at most ``max_retries`` times with
  capped backoff that honours ``Retry-After``.
* **Creates are never retried.** A timeout, connection error, 5xx or unparseable 201
  raises :class:`AmbiguousCreateError`, and the controller reconciles by listing. A 4xx
  (including 429) means nothing was created and raises :class:`ProviderError`.
* **Ownership.** The adapter creates, terminates or deletes only resources whose name
  carries this installation's prefix (``cgc-<install_id>-``). It checks the live name
  before every destructive call.
* **Fail closed.** Responses are validated against the fields the OpenAPI marks as
  required. A missing field, an unknown status or a zero price is an error, never a
  default.
* **Redaction.** The API key never appears in logs, exceptions or ``repr``.
* **Live gate.** :class:`UrllibTransport` refuses to send anything unless
  ``CGC_ALLOW_LIVE=1``. The factory also requires the admin config and policy flags.
"""

from __future__ import annotations

import json
import logging
import math
import os
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import ROUND_CEILING, Decimal
from pathlib import Path
from typing import Any, Literal, Protocol
from urllib.parse import quote, urlencode

from pydantic import BaseModel, ConfigDict, StrictFloat, StrictInt, StrictStr, ValidationError

from cloud_gpu_controller.credentials import ProviderCredential
from cloud_gpu_controller.providers.base import (
    AccountBalance,
    AmbiguousCreateError,
    AuthorizationError,
    BillingStatement,
    FileEntry,
    GpuOffer,
    InstanceRequest,
    LiveModeDisabledError,
    PricingError,
    Provider,
    ProviderError,
    ProviderResource,
    ProviderUnavailableError,
    RemoteInput,
    ResourceKind,
    ResourceStatus,
    StorageRates,
    UnsupportedCapabilityError,
    WorkloadSpec,
    WorkloadStatus,
    is_managed,
)
from cloud_gpu_controller.providers.runpod_channel import AGENT_PORT, BOOTSTRAP, PodChannel, agent_environment
from cloud_gpu_controller.secretscan import RULES

log = logging.getLogger(__name__)

HOURS_PER_MONTH = 730
DEFAULT_BASE_URL = "https://api.runpod.io"
LIVE_ENV = "CGC_ALLOW_LIVE"


# ----------------------------------------------------------------- transport
@dataclass(frozen=True)
class HttpResponse:
    status: int
    headers: dict[str, str]
    body: bytes = field(repr=False)


class Transport(Protocol):
    def __call__(self, method: str, url: str, headers: dict[str, str], body: bytes | None,
                 timeout: float) -> HttpResponse: ...


class UrllibTransport:
    """Real HTTPS transport. Refuses to send unless the process opted in to live mode."""

    def __init__(self, max_response_bytes: int = 2_000_000) -> None:
        self.max_response_bytes = max_response_bytes

    def __call__(self, method: str, url: str, headers: dict[str, str], body: bytes | None,
                 timeout: float) -> HttpResponse:
        if os.environ.get(LIVE_ENV) != "1":
            raise LiveModeDisabledError(f"refusing to contact RunPod: {LIVE_ENV}=1 is not set")
        if not url.startswith("https://"):
            raise ProviderError("RunPod transport requires https")
        req = urllib.request.Request(url, data=body, method=method, headers=headers)  # noqa: S310
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310
                return HttpResponse(resp.status, dict(resp.headers.items()), resp.read(self.max_response_bytes + 1))
        except urllib.error.HTTPError as exc:
            return HttpResponse(exc.code, dict(exc.headers.items()) if exc.headers else {},
                                exc.read(self.max_response_bytes + 1))
        except urllib.error.URLError as exc:
            if isinstance(exc.reason, TimeoutError):
                raise TimeoutError(str(exc.reason)) from exc
            raise ConnectionError(str(exc.reason)) from exc


# ----------------------------------------------------------------- response models (OpenAPI "required" fields)
class _Model(BaseModel):
    model_config = ConfigDict(extra="ignore", frozen=True)


Number = StrictFloat | StrictInt


class _Price(_Model):
    secure: Number
    community: Number


class _MaxCount(_Model):
    secure: StrictInt
    community: StrictInt


class _GpuType(_Model):
    id: StrictStr
    price: _Price
    maxCount: _MaxCount  # noqa: N815 - API field name


class _Catalog(_Model):
    gpus: list[_GpuType]


class _Pagination(_Model):
    nextCursor: StrictStr | None  # noqa: N815
    hasNextPage: bool  # noqa: N815


PodStatus = Literal["PROVISIONING", "STARTING", "RUNNING", "EXITED", "ERROR", "TERMINATED"]


class _Pod(_Model):
    id: StrictStr
    name: StrictStr
    status: PodStatus
    cost: Number
    createdAt: StrictStr  # noqa: N815
    disk: StrictInt | None = None


class _PodList(_Model):
    pods: list[_Pod]
    pagination: _Pagination


class _Volume(_Model):
    id: StrictStr
    name: StrictStr
    size: StrictInt
    dataCenter: StrictStr  # noqa: N815


class _VolumeList(_Model):
    networkVolumes: list[_Volume]  # noqa: N815
    pagination: _Pagination


class _Balance(_Model):
    balanceAmount: Number  # noqa: N815
    billingMode: Literal["PREPAID", "POSTPAID"]  # noqa: N815


class _BillingRecord(_Model):
    startTime: StrictStr  # noqa: N815
    endTime: StrictStr  # noqa: N815
    totalAmount: Number  # noqa: N815


class _BillingList(_Model):
    records: list[_BillingRecord]


class _QueuedPod(_Model):
    id: StrictStr
    status: StrictStr


_STATUS = {
    "PROVISIONING": ResourceStatus.PENDING, "STARTING": ResourceStatus.PENDING, "RUNNING": ResourceStatus.RUNNING,
    "EXITED": ResourceStatus.EXITED, "ERROR": ResourceStatus.ERROR, "TERMINATED": ResourceStatus.TERMINATED,
}


def usd_to_micros(value: float | int) -> int:
    """Convert an API dollar figure to micros, rounding up (towards caution)."""
    return int((Decimal(repr(value)) * 1_000_000).to_integral_value(rounding=ROUND_CEILING))


def rfc3339(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_time(value: str) -> int:
    return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp())


# ----------------------------------------------------------------- provider
class RunPodProvider(Provider):
    name = "runpod"
    billable = True
    supports_chunked_upload = True

    def __init__(self, *, api_key: str | ProviderCredential, transport: Transport, install_id: str,
                 clock: Callable[[], int], storage_rates: StorageRates | None, data_center_id: str | None = None,
                 cloud: Literal["SECURE", "COMMUNITY"] = "SECURE", base_url: str = DEFAULT_BASE_URL,
                 request_timeout: float = 20.0, max_retries: int = 3, max_pages: int = 20, page_size: int = 100,
                 max_response_bytes: int = 2_000_000, billing_settle_seconds: int = 3600,
                 consistency_seconds: int = 60, sleep: Callable[[float], None] = time.sleep,
                 role: Literal["controller", "supervisor"] = "controller",
                 channel_secret: bytes | ProviderCredential | None = None, channel_transport: Transport | None = None,
                 agent_python: str = "python3", agent_port: int = AGENT_PORT,
                 max_input_bytes: int = 64 * 1024 ** 3) -> None:
        self._key = api_key
        self._transport = transport
        self.install_id = install_id
        self.clock = _ClockAdapter(clock)
        self._storage_rates = storage_rates
        self.data_center_id = data_center_id
        self.cloud = cloud
        self.base_url = base_url.rstrip("/")
        self.request_timeout = request_timeout
        self.max_retries = max_retries
        self.max_pages = max_pages
        self.page_size = page_size
        self.max_response_bytes = max_response_bytes
        self.billing_settle_seconds = billing_settle_seconds
        self.consistency_seconds = consistency_seconds
        self._sleep = sleep
        self.role = role
        self.agent_python = agent_python
        self.agent_port = agent_port
        self.max_input_bytes = max_input_bytes
        self._names: dict[str, str] = {}
        self._channel: PodChannel | None = None
        if channel_secret is not None:
            secret = channel_secret.reveal() if isinstance(channel_secret, ProviderCredential) else channel_secret
            raw = secret.encode() if isinstance(secret, str) else secret
            self._channel = PodChannel(secret=raw.strip(), transport=channel_transport or UrllibTransport(10_000_000),
                                       port=agent_port, redact=self._redact)

    @property
    def supports_workload_channel(self) -> bool:  # type: ignore[override]
        """True only with a channel secret: without one, RunPod jobs are refused at submission."""
        return self._channel is not None

    def __repr__(self) -> str:
        return f"RunPodProvider(install_id={self.install_id!r}, role={self.role!r}, api_key=<redacted>)"

    # ----------------------------------------------------------------- plumbing
    def _secret(self) -> str:
        return self._key.reveal() if isinstance(self._key, ProviderCredential) else self._key

    def _redact(self, text: str) -> str:
        secret = self._secret()
        if secret:
            text = text.replace(secret, "<redacted>")
        for _, pattern in RULES[:6]:
            text = pattern.sub("<redacted>", text)
        return text[:500]

    def _url(self, path: str, query: dict[str, Any] | None = None) -> str:
        url = self.base_url + path
        if query:
            url += "?" + urlencode({k: v for k, v in query.items() if v is not None})
        return url

    def _send(self, method: str, path: str, query: dict[str, Any] | None, body: Any) -> HttpResponse:
        url = self._url(path, query)
        headers = {"Authorization": f"Bearer {self._secret()}", "Accept": "application/json",
                   "User-Agent": "cloud-gpu-controller"}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        started = time.monotonic()
        try:
            resp = self._transport(method, url, headers, data, self.request_timeout)
        except LiveModeDisabledError:
            raise
        except (TimeoutError, OSError) as exc:
            log.warning("runpod %s %s failed after %.2fs: %s", method, path, time.monotonic() - started,
                        self._redact(f"{type(exc).__name__}: {exc}"))
            raise
        log.debug("runpod %s %s -> %s in %.2fs", method, path, resp.status, time.monotonic() - started)
        return resp

    def _error_detail(self, resp: HttpResponse) -> str:
        try:
            payload = json.loads(resp.body[:20_000] or b"{}")
            detail = payload.get("detail") or payload.get("title") or ""
        except (json.JSONDecodeError, AttributeError):
            detail = resp.body[:200].decode(errors="replace")
        return self._redact(str(detail))

    def _backoff(self, attempt: int, resp: HttpResponse | None) -> float:
        delay = float(min(30, 2 ** attempt))
        if resp is not None:
            retry_after = resp.headers.get("Retry-After") or resp.headers.get("retry-after")
            if retry_after and retry_after.isdigit():
                delay = float(min(30, max(1, int(retry_after))))
        return delay

    def _read(self, method: str, path: str, query: dict[str, Any] | None = None,
              *, allow_404: bool = False) -> Any:
        """Idempotent request with bounded retries. Returns parsed JSON (or None on 404/204)."""
        last: str = ""
        for attempt in range(self.max_retries + 1):
            resp: HttpResponse | None = None
            try:
                resp = self._send(method, path, query, None)
            except (TimeoutError, OSError) as exc:
                last = f"{type(exc).__name__}"
            else:
                if resp.status in (200, 201, 204):
                    if len(resp.body) > self.max_response_bytes:
                        raise ProviderError(f"response from {path} exceeds {self.max_response_bytes} bytes")
                    if resp.status == 204 or not resp.body:
                        return None
                    try:
                        return json.loads(resp.body)
                    except json.JSONDecodeError as exc:
                        raise ProviderError(f"unparseable response from {path}") from exc
                if resp.status == 404 and allow_404:
                    return None
                if resp.status in (401, 403):
                    raise self._auth_error(method, path, resp)
                if resp.status != 429 and resp.status < 500:
                    log.warning("runpod %s %s rejected: %s %s", method, path, resp.status, self._error_detail(resp))
                    raise ProviderError(f"RunPod {method} {path} failed with {resp.status}: "
                                        f"{self._error_detail(resp)}")
                last = f"HTTP {resp.status}"
            if attempt < self.max_retries:
                self._sleep(self._backoff(attempt, resp))
        raise ProviderUnavailableError(f"RunPod {method} {path} unavailable after {self.max_retries + 1} "
                                       f"attempts ({last})")

    def _auth_error(self, method: str, path: str, resp: HttpResponse) -> AuthorizationError:
        what = ("invalid API key (401)" if resp.status == 401
                else "API key lacks permission for this action (403)")
        log.error("runpod %s %s refused: %s", method, path, what)
        return AuthorizationError(f"RunPod {method} {path}: {what}; {self._error_detail(resp)}")

    @staticmethod
    def _parse(model: type[_Model], data: Any, what: str, error: type[ProviderError] = ProviderError) -> Any:
        try:
            return model.model_validate(data)
        except ValidationError as exc:
            raise error(f"RunPod {what} response is missing required fields; failing closed "
                        f"({exc.error_count()} error(s))") from None

    def _paged(self, path: str, model: type[_Model], key: str) -> list[Any]:
        items: list[Any] = []
        cursor: str | None = None
        for _ in range(self.max_pages):
            data = self._read("GET", path, {"limit": self.page_size, "cursor": cursor})
            page = self._parse(model, data, path)
            items.extend(getattr(page, key))
            if not page.pagination.hasNextPage:
                return items
            cursor = page.pagination.nextCursor
            if not cursor:
                raise ProviderError(f"{path}: hasNextPage without nextCursor")
        raise ProviderError(f"{path}: more than {self.max_pages} pages; refusing an unbounded listing")

    # ----------------------------------------------------------------- catalogue, balance
    def list_gpu_offers(self) -> list[GpuOffer]:
        data = self._read("GET", "/v2/catalog/gpus", {"product": "POD"})
        catalog = self._parse(_Catalog, data, "catalog", PricingError)
        now = self.clock.now()
        offers = []
        cloud = self.cloud.lower()
        for gpu in catalog.gpus:
            price = getattr(gpu.price, cloud)
            max_count = getattr(gpu.maxCount, cloud)
            if price <= 0 or max_count <= 0:
                continue  # unknown or unavailable: no offer, so estimates fail closed
            unit = usd_to_micros(price)
            for count in (1, 2, 4, 8):
                if count <= max_count:
                    offers.append(GpuOffer(gpu.id, count, unit * count, now, f"runpod:{self.cloud}"))
        return offers

    def storage_rates(self) -> StorageRates:
        if self._storage_rates is None:
            raise PricingError("RunPod storage rates are not published by the API and none are configured "
                               "(provider.runpod.storage_rates_file); failing closed")
        return self._storage_rates

    def account_balance(self) -> AccountBalance:
        balance = self._parse(_Balance, self._read("GET", "/v2/billing/balance"), "balance")
        return AccountBalance(usd_to_micros(balance.balanceAmount), balance.billingMode, self.clock.now())

    # ----------------------------------------------------------------- resources
    def _pod_resource(self, pod: _Pod) -> ProviderResource:
        self._names[pod.id] = pod.name
        return ProviderResource(pod.id, ResourceKind.INSTANCE, pod.name, _STATUS[pod.status], parse_time(pod.createdAt),
                                hourly_rate_micros=usd_to_micros(pod.cost), size_gb=pod.disk)

    def _volume_resource(self, vol: _Volume) -> ProviderResource:
        return ProviderResource(vol.id, ResourceKind.VOLUME, vol.name, ResourceStatus.RUNNING, 0, size_gb=vol.size,
                                extra={"dataCenter": vol.dataCenter})

    def create_instance(self, request: InstanceRequest) -> ProviderResource:
        if self.role != "controller":
            raise ProviderError("this RunPod credential role may not create resources")
        if not is_managed(request.name, self.install_id):
            raise ProviderError(f"refusing to create a resource without this installation's owner prefix: "
                                f"{request.name!r}")
        body: dict[str, Any] = {
            "name": request.name, "image": request.image, "cloud": self.cloud,
            "gpu": {"id": request.gpu_type, "count": request.gpu_count}, "disk": request.container_disk_gb,
            "cmd": list(request.command), "env": dict(request.env), "ports": [],
            "stopAt": rfc3339(request.stop_at),
        }
        if self._channel is not None:
            # The pod runs our agent as PID 1; the workload command and env go to the agent
            # at start. When the agent exits, RunPod terminates the pod (no restart, no disk).
            body.update({
                "entrypoint": [self.agent_python, "-c", BOOTSTRAP], "cmd": [],
                "env": agent_environment(token=self._channel.token(request.name), port=self.agent_port,
                                         deadline=request.stop_at, start_by=request.start_by,
                                         max_input_bytes=self.max_input_bytes),
                "ports": [f"{self.agent_port}/http"],
                "restarts": {"policy": "NEVER", "terminateOnExit": True},
            })
        if self.data_center_id:
            body["dataCenterIds"] = [self.data_center_id]
        if request.volume_id:
            body["mounts"] = {"network": [{"volumeId": request.volume_id, "path": "/job/volume"}]}
        try:
            resp = self._send("POST", "/v2/pods", None, body)
        except (TimeoutError, OSError) as exc:
            raise AmbiguousCreateError(f"create outcome unknown: {type(exc).__name__}") from None
        if resp.status >= 500:
            raise AmbiguousCreateError(f"create outcome unknown: HTTP {resp.status}")
        if resp.status in (200, 201):
            if len(resp.body) > self.max_response_bytes:
                raise AmbiguousCreateError("create response too large to verify")
            try:
                pod = _Pod.model_validate(json.loads(resp.body))
            except (json.JSONDecodeError, ValidationError):
                raise AmbiguousCreateError("create accepted but the response could not be verified") from None
            if pod.name != request.name:
                raise AmbiguousCreateError("create response names a different resource")
            self._names[pod.id] = pod.name
            return self._pod_resource(pod)
        if resp.status in (401, 403):
            raise self._auth_error("POST", "/v2/pods", resp)
        if resp.status == 202:
            self._cancel_queued(resp)
            raise ProviderError("RunPod queued the pod instead of creating it; the queued request was cancelled")
        raise ProviderError(f"RunPod refused the create ({resp.status}): {self._error_detail(resp)}")

    def _cancel_queued(self, resp: HttpResponse) -> None:
        try:
            queued = _QueuedPod.model_validate(json.loads(resp.body))
        except (json.JSONDecodeError, ValidationError):
            raise AmbiguousCreateError("pod was queued and the queue entry could not be identified") from None
        try:
            self._read("DELETE", f"/v2/queued-pods/{quote(queued.id)}", allow_404=True)
        except ProviderError as exc:
            raise AmbiguousCreateError(f"queued pod {queued.id} could not be cancelled: {exc}") from None

    def create_volume(self, name: str, size_gb: int) -> ProviderResource:
        if self.role != "controller":
            raise ProviderError("this RunPod credential role may not create resources")
        if not is_managed(name, self.install_id):
            raise ProviderError(f"refusing to create an unowned volume name {name!r}")
        if not self.data_center_id:
            raise ProviderError("provider.runpod.data_center_id is required for temporary volumes")
        body = {"name": name, "size": max(size_gb, 10), "dataCenter": self.data_center_id}
        try:
            resp = self._send("POST", "/v2/network-volumes", None, body)
        except (TimeoutError, OSError) as exc:
            raise AmbiguousCreateError(f"volume create outcome unknown: {type(exc).__name__}") from None
        if resp.status >= 500:
            raise AmbiguousCreateError(f"volume create outcome unknown: HTTP {resp.status}")
        if resp.status in (401, 403):
            raise self._auth_error("POST", "/v2/network-volumes", resp)
        if resp.status in (200, 201):
            try:
                return self._volume_resource(_Volume.model_validate(json.loads(resp.body)))
            except (json.JSONDecodeError, ValidationError):
                raise AmbiguousCreateError("volume create accepted but unverifiable") from None
        raise ProviderError(f"RunPod refused the volume create ({resp.status}): {self._error_detail(resp)}")

    def list_resources(self) -> list[ProviderResource]:
        pods = self._paged("/v2/pods", _PodList, "pods")
        volumes = self._paged("/v2/network-volumes", _VolumeList, "networkVolumes")
        return [self._pod_resource(p) for p in pods] + [self._volume_resource(v) for v in volumes]

    def _get_pod(self, provider_id: str) -> _Pod | None:
        data = self._read("GET", f"/v2/pods/{quote(provider_id)}", allow_404=True)
        return None if data is None else self._parse(_Pod, data, "pod")

    def _get_volume(self, provider_id: str) -> _Volume | None:
        data = self._read("GET", f"/v2/network-volumes/{quote(provider_id)}", allow_404=True)
        return None if data is None else self._parse(_Volume, data, "network volume")

    def get_resource(self, provider_id: str) -> ProviderResource | None:
        pod = self._get_pod(provider_id)
        if pod is not None:
            return self._pod_resource(pod)
        volume = self._get_volume(provider_id)
        return None if volume is None else self._volume_resource(volume)

    def terminate_instance(self, provider_id: str) -> None:
        pod = self._get_pod(provider_id)
        if pod is None or pod.status == "TERMINATED":
            return
        if not is_managed(pod.name, self.install_id):
            raise ProviderError(f"refusing to terminate {provider_id}: not owned by this installation")
        self._read("DELETE", f"/v2/pods/{quote(provider_id)}", allow_404=True)

    def delete_volume(self, provider_id: str) -> None:
        volume = self._get_volume(provider_id)
        if volume is None:
            return
        if not is_managed(volume.name, self.install_id):
            raise ProviderError(f"refusing to delete volume {provider_id}: not owned by this installation")
        self._read("DELETE", f"/v2/network-volumes/{quote(provider_id)}", allow_404=True)

    # ----------------------------------------------------------------- workload channel
    def _pod_name(self, provider_id: str) -> tuple[PodChannel, str]:
        if self._channel is None:
            raise UnsupportedCapabilityError(
                "runpod: no channel secret configured (provider.runpod.channel_secret_file)")
        name = self._names.get(provider_id)
        if name is None:
            pod = self._get_pod(provider_id)
            if pod is None:
                raise ProviderError(f"pod {provider_id} not found")
            name = pod.name
        if not is_managed(name, self.install_id):
            raise ProviderError(f"refusing to talk to {provider_id}: not owned by this installation")
        return self._channel, name

    def input_state(self, provider_id: str, path: str) -> RemoteInput:
        channel, name = self._pod_name(provider_id)
        return channel.input_state(provider_id, name, path)

    def upload_chunk(self, provider_id: str, path: str, offset: int, data: bytes) -> RemoteInput:
        channel, name = self._pod_name(provider_id)
        return channel.upload_chunk(provider_id, name, path, offset, data)

    def commit_input(self, provider_id: str, path: str, sha256: str, size: int) -> None:
        channel, name = self._pod_name(provider_id)
        channel.commit_input(provider_id, name, path, sha256, size)

    def upload_file(self, provider_id: str, path: str, data: bytes) -> None:
        """Whole-file upload through the same verified, resumable protocol."""
        import hashlib

        state = self.input_state(provider_id, path)
        if state.complete:
            self.commit_input(provider_id, path, hashlib.sha256(data).hexdigest(), len(data))
            return
        offset = state.size if state.size <= len(data) else 0
        step = 4 * 1024 * 1024
        while offset < len(data):
            offset = self.upload_chunk(provider_id, path, offset, data[offset:offset + step]).size
        self.commit_input(provider_id, path, hashlib.sha256(data).hexdigest(), len(data))

    def start_workload(self, provider_id: str, spec: WorkloadSpec) -> None:
        channel, name = self._pod_name(provider_id)
        channel.start(provider_id, name, spec)

    def workload_status(self, provider_id: str) -> WorkloadStatus:
        channel, name = self._pod_name(provider_id)
        return channel.status(provider_id, name)

    def read_file(self, provider_id: str, path: str, offset: int, length: int) -> bytes:
        channel, name = self._pod_name(provider_id)
        return channel.read(provider_id, name, path, offset, length)

    def output_manifest(self, provider_id: str) -> tuple[FileEntry, ...]:
        return self.workload_status(provider_id).manifest

    def shutdown_workload(self, provider_id: str) -> None:
        if self._channel is None:
            return
        channel, name = self._pod_name(provider_id)
        channel.shutdown(provider_id, name)

    # ----------------------------------------------------------------- credentials (REQ-40)
    def verify_credentials(self) -> CredentialReport:
        """Read-only probes. RunPod has no endpoint that reports a key's permissions, so
        write access cannot be verified without a billable write and is not attempted."""
        report = CredentialReport(role=self.role)
        try:
            account = self._read("GET", "/v2/account")
        except AuthorizationError as exc:
            report.problems.append(f"{self.role} key is invalid or not permitted to read the account: {exc}")
            return report
        report.valid = True
        report.account_id = str(account.get("id")) if isinstance(account, dict) else None
        for attr, method, path, query in (("can_list_pods", "GET", "/v2/pods", {"limit": 1}),
                                          ("can_list_volumes", "GET", "/v2/network-volumes", {"limit": 1}),
                                          ("can_read_billing", "GET", "/v2/billing/balance", None)):
            try:
                self._read(method, path, query)
                setattr(report, attr, True)
            except AuthorizationError:
                report.problems.append(f"{self.role} key cannot {method} {path} (403)")
        return report

    # ----------------------------------------------------------------- billing
    def _records(self, path: str, id_param: str, provider_id: str, since: int, until: int) -> list[_BillingRecord]:
        start = since - since % 3600
        end = until - until % 3600 + 7200
        data = self._read("GET", path, {id_param: provider_id, "startTime": rfc3339(start), "endTime": rfc3339(end),
                                        "bucketSize": "hour"}, allow_404=True)
        if data is None:
            return []
        return list(self._parse(_BillingList, data, "billing").records)

    def billing(self, provider_id: str, since: int, until: int) -> BillingStatement:
        records = self._records("/v2/billing/pods", "podId", provider_id, since, until)
        if not records:
            records = self._records("/v2/billing/network-volumes", "networkVolumeId", provider_id, since, until)
        amount = sum(usd_to_micros(r.totalAmount) for r in records)
        current = self.get_resource(provider_id)
        gone = current is None or current.status == ResourceStatus.TERMINATED
        now = self.clock.now()
        covered = max((parse_time(r.endTime) for r in records), default=since)
        # No records at all is treated as "not yet billed", never as "free": the reservation stays held.
        final = bool(records) and gone and now >= until + self.billing_settle_seconds
        return BillingStatement(provider_id, amount, final, min(covered, now))


@dataclass
class CredentialReport:
    role: str
    valid: bool = False
    account_id: str | None = field(default=None, repr=False)
    can_list_pods: bool = False
    can_list_volumes: bool = False
    can_read_billing: bool = False
    problems: list[str] = field(default_factory=list)


class _ClockAdapter:
    def __init__(self, fn: Callable[[], int]) -> None:
        self._fn = fn

    def now(self) -> int:
        return int(self._fn())


# ----------------------------------------------------------------- construction from admin config
def load_storage_rates(path: Path) -> StorageRates:
    data = json.loads(path.read_text(encoding="utf-8"))
    try:
        container = Decimal(str(data["container_disk_usd_per_gb_month"]))
        volume = Decimal(str(data["volume_usd_per_gb_month"]))
        as_of = int(data["as_of"])
        source = str(data["source"])
    except (KeyError, ValueError, TypeError) as exc:
        raise PricingError(f"invalid storage rates file {path.name}: {exc}") from None
    if container <= 0 or volume <= 0:
        raise PricingError("storage rates must be positive")

    def per_gb_hour(usd_month: Decimal) -> int:
        return math.ceil(usd_month * 1_000_000 / HOURS_PER_MONTH)

    return StorageRates(per_gb_hour(container), per_gb_hour(volume), as_of, source)


def build_runpod_provider(config: Any, base_dir: Path, *, role: str = "controller", **overrides: Any) -> RunPodProvider:
    from cloud_gpu_controller.config import resolve

    rp = config.provider.runpod
    key_file = rp.supervisor_api_key_file if role == "supervisor" else rp.api_key_file
    if not key_file:
        raise ProviderError(f"no RunPod API key file configured for role {role!r}")
    rates = None
    if rp.storage_rates_file:
        rates = load_storage_rates(resolve(base_dir, rp.storage_rates_file))
    api_key = ProviderCredential(resolve(base_dir, key_file))
    api_key.reveal()  # read and check the key file now: a missing or unsafe file fails at startup
    params: dict[str, Any] = {
        "api_key": api_key,
        "transport": UrllibTransport(),
        "install_id": config.install_id,
        "clock": lambda: int(time.time()),
        "storage_rates": rates,
        "data_center_id": rp.data_center_id,
        "cloud": rp.cloud,
        "base_url": rp.base_url,
        "role": "supervisor" if role == "supervisor" else "controller",
        "agent_python": rp.agent_python,
        "agent_port": rp.agent_port,
        "billing_settle_seconds": rp.billing_settle_seconds,
    }
    if rp.channel_secret_file and role != "supervisor":  # the supervisor never talks to pods
        secret = ProviderCredential(resolve(base_dir, rp.channel_secret_file))
        secret.reveal()
        params["channel_secret"] = secret
    params.update(overrides)
    return RunPodProvider(**params)


