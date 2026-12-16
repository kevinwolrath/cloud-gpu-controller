"""Frozen acceptance tests for issue #4 (REQ-14..REQ-16). Do not weaken.

The RunPod adapter is exercised against recorded response fixtures shaped by the
official REST API v2 OpenAPI document, through an injected transport. No request ever
leaves the process.
"""

from __future__ import annotations

import json
import logging
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "runpod"
NOW = int(datetime(2027, 1, 15, 10, 30, tzinfo=UTC).timestamp())
KEY = "rpa_" + "FIXTUREONLY7K2M9Q4W8E1R6T3Y5U0I2O7P4A9S"
INSTALL = "test01ab"


def fixture(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class Transport:
    """Replays fixture responses by (method, path regex); records every request."""

    def __init__(self) -> None:
        self.routes: list[tuple[str, re.Pattern[str], list[Any]]] = []
        self.calls: list[dict[str, Any]] = []

    def on(self, method: str, path: str, *responses: Any) -> Transport:
        self.routes.append((method, re.compile(path), list(responses)))
        return self

    def __call__(self, method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float):
        from cloud_gpu_controller.providers.runpod import HttpResponse

        self.calls.append({"method": method, "url": url, "headers": dict(headers), "body": body,
                           "timeout": timeout})
        path = url.split("://", 1)[1].split("/", 1)[1]
        path = "/" + path
        for m, pattern, responses in self.routes:
            if m == method and pattern.search(path):
                item = responses.pop(0) if len(responses) > 1 else responses[0]
                if isinstance(item, BaseException):
                    raise item
                if callable(item):
                    item = item(method, path, body)
                status, payload = item
                raw = payload if isinstance(payload, bytes) else (b"" if payload is None else
                                                                   json.dumps(payload).encode())
                return HttpResponse(status=status, headers={"Content-Type": "application/json"}, body=raw)
        return HttpResponse(status=404, headers={}, body=b'{"title":"Not Found","status":404}')

    def count(self, method: str, path: str = "") -> int:
        return sum(1 for c in self.calls if c["method"] == method and path in c["url"])


def storage_rates():
    from cloud_gpu_controller.providers.base import StorageRates

    return StorageRates(container_disk_micros_per_gb_hour=137, volume_micros_per_gb_hour=96,
                        quoted_at=NOW - 86400, source="admin")


def provider(transport: Transport, **kwargs: Any):
    from cloud_gpu_controller.providers.runpod import RunPodProvider

    sleeps: list[float] = []
    p = RunPodProvider(api_key=KEY, transport=transport, install_id=INSTALL, clock=lambda: NOW,
                       storage_rates=storage_rates(), data_center_id="EU-RO-1", sleep=sleeps.append, **kwargs)
    p.recorded_sleeps = sleeps  # type: ignore[attr-defined]
    return p


def request(name: str = "cgc-test01ab-jabc-i"):
    from cloud_gpu_controller.providers.base import InstanceRequest

    return InstanceRequest(name=name, gpu_type="NVIDIA RTX A4000", gpu_count=1,
                           image="busybox@sha256:" + "7" * 64, command=("sh", "-c", "true"), container_disk_gb=10,
                           stop_at=NOW + 3600, env=(("DEMO_MODE", "1"),), max_hourly_rate_micros=750_000)


# ---------------------------------------------------------------- REQ-14 discovery and pricing
@pytest.mark.req("REQ-14")
def test_req14_discovery_and_pricing_from_catalog() -> None:
    t = Transport().on("GET", r"^/v2/catalog/gpus", (200, fixture("catalog_gpus.json")))
    offers = provider(t).list_gpu_offers()
    a4000 = {o.gpu_count: o.hourly_rate_micros for o in offers if o.gpu_type == "NVIDIA RTX A4000"}
    assert a4000 == {1: 270_000, 2: 540_000, 4: 1_080_000}
    assert all(o.quoted_at == NOW for o in offers)
    assert not [o for o in offers if o.gpu_type == "NVIDIA H200"], "zero price must be treated as unknown"
    assert t.calls[0]["headers"]["Authorization"] == f"Bearer {KEY}"
    community = provider(Transport().on("GET", r"^/v2/catalog/gpus", (200, fixture("catalog_gpus.json"))),
                         cloud="COMMUNITY").list_gpu_offers()
    assert {o.gpu_count: o.hourly_rate_micros for o in community if o.gpu_type == "NVIDIA RTX A4000"} == \
        {1: 170_000, 2: 340_000}


@pytest.mark.req("REQ-14")
def test_req14_pricing_flows_into_fail_closed_price_book() -> None:
    from cloud_gpu_controller.policy import Policy
    from cloud_gpu_controller.pricing import PriceBook
    from cloud_gpu_controller.providers.base import PricingError

    p = provider(Transport().on("GET", r"^/v2/catalog/gpus", (200, fixture("catalog_gpus.json"))))
    book = PriceBook(offers=p.list_gpu_offers(), storage=p.storage_rates())
    policy = Policy.model_validate(json.loads((ROOT / "examples" / "policy.example.json").read_text()))
    offer, _ = book.quote("NVIDIA RTX A4000", 1, NOW, policy)
    assert offer.hourly_rate_micros == 270_000
    with pytest.raises(PricingError):
        book.quote("NVIDIA H200", 1, NOW, policy)
    from cloud_gpu_controller.providers.runpod import RunPodProvider

    no_rates = RunPodProvider(api_key=KEY, transport=Transport(), install_id=INSTALL, clock=lambda: NOW,
                              storage_rates=None)
    with pytest.raises(PricingError):
        no_rates.storage_rates()


@pytest.mark.req("REQ-14")
def test_req14_balance_and_billing_mode() -> None:
    t = Transport().on("GET", r"^/v2/billing/balance", (200, fixture("balance.json")))
    balance = provider(t).account_balance()
    assert balance.balance_micros == 12_340_000 and balance.billing_mode == "PREPAID"


# ---------------------------------------------------------------- REQ-14 creation
@pytest.mark.req("REQ-14")
def test_req14_creation_sends_bounded_owned_request() -> None:
    t = Transport().on("POST", r"^/v2/pods$", (201, fixture("pod_created.json")))
    resource = provider(t, request_timeout=12.5).create_instance(request())
    assert resource.provider_id == "pod_new001" and resource.status == "pending"
    assert resource.hourly_rate_micros == 270_000
    call = t.calls[0]
    assert call["timeout"] == 12.5
    body = json.loads(call["body"])
    assert body["name"] == "cgc-test01ab-jabc-i"
    assert body["image"] == "busybox@sha256:" + "7" * 64
    assert body["gpu"] == {"id": "NVIDIA RTX A4000", "count": 1}
    assert body["disk"] == 10 and body["cloud"] == "SECURE"
    assert body["cmd"] == ["sh", "-c", "true"] and body["env"] == {"DEMO_MODE": "1"}
    assert datetime.fromisoformat(body["stopAt"].replace("Z", "+00:00")).timestamp() == NOW + 3600
    assert "persistent" not in json.dumps(body.get("mounts", {})), "no persistent volume disk by default"


@pytest.mark.req("REQ-14")
def test_req14_creation_refuses_unowned_name() -> None:
    from cloud_gpu_controller.providers.base import ProviderError

    t = Transport().on("POST", r"^/v2/pods$", (201, fixture("pod_created.json")))
    with pytest.raises(ProviderError):
        provider(t).create_instance(request("my-own-pod"))
    assert t.count("POST") == 0


# ---------------------------------------------------------------- REQ-14 listing
@pytest.mark.req("REQ-14")
def test_req14_listing_paginates_and_maps_status() -> None:
    t = (Transport()
         .on("GET", r"^/v2/pods\?.*cursor=c2", (200, fixture("pods_page2.json")))
         .on("GET", r"^/v2/pods", (200, fixture("pods_page1.json")))
         .on("GET", r"^/v2/network-volumes", (200, fixture("volumes.json"))))
    resources = {r.provider_id: r for r in provider(t).list_resources()}
    assert set(resources) == {"pod_new001", "pod_other01", "pod_old002", "vol_cgc001", "vol_keep01"}
    assert resources["pod_new001"].status == "running"
    assert resources["pod_old002"].status == "exited"
    assert resources["vol_cgc001"].kind == "volume" and resources["vol_cgc001"].size_gb == 20
    assert resources["pod_other01"].hourly_rate_micros == 690_000


@pytest.mark.req("REQ-14")
def test_req14_listing_is_bounded() -> None:
    from cloud_gpu_controller.providers.base import ProviderError

    endless = dict(fixture("pods_page1.json"))
    t = Transport().on("GET", r"^/v2/pods", (200, endless))
    with pytest.raises(ProviderError):
        provider(t, max_pages=3).list_resources()
    assert t.count("GET", "/v2/pods") == 3


# ---------------------------------------------------------------- REQ-14 termination
@pytest.mark.req("REQ-14")
def test_req14_termination_is_idempotent_and_owner_checked() -> None:
    from cloud_gpu_controller.providers.base import ProviderError

    t = (Transport()
         .on("GET", r"^/v2/pods/pod_new001$", (200, fixture("pod_running.json")))
         .on("DELETE", r"^/v2/pods/pod_new001$", (204, None), (404, {"title": "Not Found", "status": 404})))
    p = provider(t)
    p.terminate_instance("pod_new001")
    p.terminate_instance("pod_new001")  # already gone counts as success
    assert t.count("DELETE") == 2

    other = dict(fixture("pod_running.json"), id="pod_other01", name="someone-elses-notebook")
    t2 = Transport().on("GET", r"^/v2/pods/pod_other01$", (200, other)).on("DELETE", r".*", (204, None))
    with pytest.raises(ProviderError):
        provider(t2).terminate_instance("pod_other01")
    assert t2.count("DELETE") == 0

    vols = Transport().on("GET", r"^/v2/network-volumes/vol_keep01$",
                          (200, fixture("volumes.json")["networkVolumes"][1])).on("DELETE", r".*", (204, None))
    with pytest.raises(ProviderError):
        provider(vols).delete_volume("vol_keep01")
    assert vols.count("DELETE") == 0


# ---------------------------------------------------------------- REQ-14 reconciliation
@pytest.mark.req("REQ-14")
def test_req14_reconciliation_sums_billing_and_waits_until_final() -> None:
    t = (Transport()
         .on("GET", r"^/v2/billing/pods\?", (200, fixture("billing_pod.json")))
         .on("GET", r"^/v2/pods/pod_new001$", (200, fixture("pod_running.json")), (404, None)))
    p = provider(t, billing_settle_seconds=3600)
    terminated_at = NOW - 600
    running = p.billing("pod_new001", NOW - 7200, terminated_at)
    assert running.amount_micros == 316_000 and running.final is False
    settling = p.billing("pod_new001", NOW - 7200, terminated_at)
    assert settling.final is False, "pod is gone but the settle window has not passed"
    later = provider(t, billing_settle_seconds=300).billing("pod_new001", NOW - 7200, terminated_at)
    assert later.amount_micros == 316_000 and later.final is True
    query = [c["url"] for c in t.calls if "/v2/billing/pods" in c["url"]][0]
    assert "podId=pod_new001" in query and "bucketSize=hour" in query


@pytest.mark.req("REQ-14")
def test_req14_volume_billing() -> None:
    t = (Transport()
         .on("GET", r"^/v2/pods/vol_cgc001$", (404, None))
         .on("GET", r"^/v2/network-volumes/vol_cgc001$", (404, None))
         .on("GET", r"^/v2/billing/network-volumes\?", (200, fixture("billing_volume.json"))))
    statement = provider(t, billing_settle_seconds=0).billing("vol_cgc001", NOW - 7200, NOW - 60)
    assert statement.amount_micros == 1_900 and statement.final is True


# ---------------------------------------------------------------- REQ-14 missing fields fail closed
def _drop(data: Any, path: list[Any]) -> Any:
    data = json.loads(json.dumps(data))
    target = data
    for key in path[:-1]:
        target = target[key]
    del target[path[-1]]
    return data


@pytest.mark.req("REQ-14")
@pytest.mark.parametrize(
    ("method", "route", "name", "drop", "call"),
    [
        ("GET", r"^/v2/catalog/gpus", "catalog_gpus.json", ["gpus", 0, "price"], "list_gpu_offers"),
        ("GET", r"^/v2/catalog/gpus", "catalog_gpus.json", ["gpus", 0, "price", "secure"], "list_gpu_offers"),
        ("GET", r"^/v2/catalog/gpus", "catalog_gpus.json", ["gpus"], "list_gpu_offers"),
        ("GET", r"^/v2/billing/balance", "balance.json", ["billingMode"], "account_balance"),
        ("GET", r"^/v2/billing/balance", "balance.json", ["balanceAmount"], "account_balance"),
        ("GET", r"^/v2/pods", "pods_page2.json", ["pods", 0, "status"], "list_resources"),
        ("GET", r"^/v2/pods", "pods_page2.json", ["pods", 0, "name"], "list_resources"),
        ("GET", r"^/v2/pods", "pods_page2.json", ["pagination"], "list_resources"),
        ("GET", r"^/v2/pods/pod_new001", "pod_running.json", ["cost"], "get_resource"),
        ("GET", r"^/v2/billing/pods", "billing_pod.json", ["records", 1, "totalAmount"], "billing"),
        ("GET", r"^/v2/billing/pods", "billing_pod.json", ["records"], "billing"),
    ],
)
def test_req14_missing_fields_fail_closed(method: str, route: str, name: str, drop: list[Any], call: str) -> None:
    from cloud_gpu_controller.providers.base import ProviderError

    t = (Transport().on(method, route, (200, _drop(fixture(name), drop)))
         .on("GET", r"^/v2/network-volumes", (200, fixture("volumes.json")))
         .on("GET", r"^/v2/pods/pod_new001$", (404, None)))
    p = provider(t)
    with pytest.raises(ProviderError):
        if call == "get_resource":
            p.get_resource("pod_new001")
        elif call == "billing":
            p.billing("pod_new001", NOW - 7200, NOW - 7000)
        else:
            getattr(p, call)()


@pytest.mark.req("REQ-14")
def test_req14_unknown_status_fails_closed() -> None:
    from cloud_gpu_controller.providers.base import ProviderError

    page = fixture("pods_page2.json")
    page["pods"][0]["status"] = "HIBERNATING"
    t = Transport().on("GET", r"^/v2/pods", (200, page)).on("GET", r"^/v2/network-volumes",
                                                             (200, fixture("volumes.json")))
    with pytest.raises(ProviderError):
        provider(t).list_resources()


@pytest.mark.req("REQ-14")
def test_req14_logs_and_errors_are_redacted(caplog: pytest.LogCaptureFixture) -> None:
    from cloud_gpu_controller.providers.base import ProviderError

    echo = {"title": "Unauthorized", "status": 401, "detail": f"invalid api key {KEY}"}
    t = Transport().on("GET", r"^/v2/billing/balance", (401, echo))
    caplog.set_level(logging.DEBUG)
    with pytest.raises(ProviderError) as info:
        provider(t).account_balance()
    assert KEY not in caplog.text and KEY not in str(info.value)
    assert KEY[:12] not in caplog.text
    assert "/v2/billing/balance" in caplog.text
    assert KEY not in repr(provider(Transport()))


# ---------------------------------------------------------------- REQ-15
@pytest.mark.req("REQ-15")
@pytest.mark.parametrize(
    "failure",
    [TimeoutError("timed out"), ConnectionResetError("reset"), (500, {"title": "x", "status": 500}),
     (502, None), (503, None), (504, None), (201, b"{not json"), (201, {"id": "pod_x"}),
     (201, b"x" * 3_000_000)],
    ids=["timeout", "reset", "500", "502", "503", "504", "malformed", "missing-fields", "oversized"],
)
def test_req15_ambiguous_create_is_never_retried(failure: Any) -> None:
    from cloud_gpu_controller.providers.base import AmbiguousCreateError

    t = Transport().on("POST", r"^/v2/pods$", failure, (201, fixture("pod_created.json")))
    with pytest.raises(AmbiguousCreateError):
        provider(t).create_instance(request())
    assert t.count("POST") == 1


@pytest.mark.req("REQ-15")
@pytest.mark.parametrize("status", [400, 401, 403, 409, 422, 429])
def test_req15_known_create_rejections_are_not_ambiguous_and_not_retried(status: int) -> None:
    from cloud_gpu_controller.providers.base import AmbiguousCreateError, ProviderError

    t = Transport().on("POST", r"^/v2/pods$", (status, fixture("error_400.json")))
    with pytest.raises(ProviderError) as info:
        provider(t).create_instance(request())
    assert not isinstance(info.value, AmbiguousCreateError)
    assert t.count("POST") == 1


@pytest.mark.req("REQ-15")
def test_req15_queued_create_is_cancelled_not_left_pending() -> None:
    from cloud_gpu_controller.providers.base import ProviderError

    t = (Transport().on("POST", r"^/v2/pods$", (202, fixture("queued_pod.json")))
         .on("DELETE", r"^/v2/queued-pods/qp_001$", (204, None)))
    with pytest.raises(ProviderError):
        provider(t).create_instance(request())
    assert t.count("POST") == 1 and t.count("DELETE", "/v2/queued-pods/qp_001") == 1


@pytest.mark.req("REQ-15")
def test_req15_reads_retry_with_bounded_backoff() -> None:
    from cloud_gpu_controller.providers.base import ProviderUnavailableError

    t = Transport().on("GET", r"^/v2/billing/balance", (429, None), (503, None), (200, fixture("balance.json")))
    p = provider(t, max_retries=3)
    assert p.account_balance().billing_mode == "PREPAID"
    assert t.count("GET") == 3
    assert all(0 < s <= 30 for s in p.recorded_sleeps)
    down = Transport().on("GET", r"^/v2/billing/balance", (503, None))
    with pytest.raises(ProviderUnavailableError):
        provider(down, max_retries=3).account_balance()
    assert down.count("GET") == 4


class FakeRunPod:
    """Stateful stand-in for the RunPod API, used to check controller reconciliation."""

    def __init__(self) -> None:
        self.pods: dict[str, dict[str, Any]] = {}
        self.posts = 0
        self.timeout_next_create = True

    def __call__(self, method: str, url: str, headers: dict[str, str], body: bytes | None, timeout: float):
        from cloud_gpu_controller.providers.runpod import HttpResponse

        path = "/" + url.split("://", 1)[1].split("/", 1)[1]
        if method == "GET" and path.startswith("/v2/catalog/gpus"):
            return HttpResponse(200, {}, json.dumps(fixture("catalog_gpus.json")).encode())
        if method == "POST" and path == "/v2/pods":
            self.posts += 1
            req = json.loads(body or b"{}")
            pid = f"pod_{self.posts:03d}"
            self.pods[pid] = dict(fixture("pod_running.json"), id=pid, name=req["name"])
            if self.timeout_next_create:
                self.timeout_next_create = False
                raise TimeoutError("read timed out after the request was sent")
            return HttpResponse(201, {}, json.dumps(self.pods[pid]).encode())
        if method == "GET" and path.startswith("/v2/pods?") or path == "/v2/pods":
            page = {"pods": list(self.pods.values()), "pagination": {"nextCursor": None, "hasNextPage": False}}
            return HttpResponse(200, {}, json.dumps(page).encode())
        if method == "GET" and path.startswith("/v2/network-volumes"):
            return HttpResponse(200, {}, json.dumps({"networkVolumes": [], "pagination": {
                "nextCursor": None, "hasNextPage": False}}).encode())
        if method == "GET" and path.startswith("/v2/pods/"):
            pod = self.pods.get(path.rsplit("/", 1)[1])
            return HttpResponse(200 if pod else 404, {}, json.dumps(pod or {}).encode())
        return HttpResponse(404, {}, b"{}")


@pytest.mark.req("REQ-15")
def test_req15_controller_reconciles_ambiguous_runpod_create_by_listing(tmp_path: Path) -> None:
    from cloud_gpu_controller.budget import BudgetService
    from cloud_gpu_controller.db import open_database
    from cloud_gpu_controller.jobs import JobService
    from cloud_gpu_controller.policy import Policy
    from cloud_gpu_controller.pricing import PriceBook
    from cloud_gpu_controller.scheduler import Scheduler

    fake = FakeRunPod()
    clock = [NOW]
    from cloud_gpu_controller.providers.runpod import RunPodProvider

    rp = RunPodProvider(api_key=KEY, transport=fake, install_id=INSTALL, clock=lambda: clock[0],
                        storage_rates=storage_rates(), data_center_id="EU-RO-1", sleep=lambda s: None)
    db = open_database(tmp_path / "c.db")
    policy = Policy.model_validate(json.loads((ROOT / "examples" / "policy.example.json").read_text()))
    budget = BudgetService(db, policy=lambda: policy, clock=lambda: clock[0],
                           prices=lambda: PriceBook(rp.list_gpu_offers(), rp.storage_rates()))
    jobs = JobService(db, budget, tmp_path / "artifacts", lambda: clock[0])
    spec = json.loads((ROOT / "examples" / "job.example.json").read_text())
    spec["inputs"] = []
    job = jobs.submit(spec, idempotency_key="rp")
    sched = Scheduler(db=db, provider=rp, jobs=jobs, ledger=budget.ledger, install_id=INSTALL,
                      clock=lambda: clock[0])
    for _ in range(6):
        sched.run_once()
        clock[0] += 20
    record = jobs.get(job.job_id)
    assert fake.posts == 1
    assert record.state == "RUNNING"
    assert record.provider_id == "pod_001"


# ---------------------------------------------------------------- REQ-16
def _admin_dir(tmp_path: Path, *, live_config: bool, live_policy: bool) -> Path:
    base = tmp_path / "admin"
    base.mkdir()
    config = json.loads((ROOT / "examples" / "admin-config.example.json").read_text())
    config["provider"]["kind"] = "runpod"
    config["provider"]["runpod"]["live_enabled"] = live_config
    config["provider"]["runpod"]["storage_rates_file"] = str(ROOT / "examples" / "runpod-storage-rates.example.json")
    policy = json.loads((ROOT / "examples" / "policy.example.json").read_text())
    policy["live_mode_enabled"] = live_policy
    (base / "policy.json").write_text(json.dumps(policy))
    (base / "secrets").mkdir()
    (base / "secrets" / "runpod-controller.key").write_text(KEY)
    if os.name == "posix":
        (base / "policy.json").chmod(0o600)
        (base / "secrets" / "runpod-controller.key").chmod(0o600)
    (base / "admin-config.json").write_text(json.dumps(config))
    return base / "admin-config.json"


@pytest.mark.req("REQ-16")
def test_req16_examples_ship_with_live_mode_disabled() -> None:
    config = json.loads((ROOT / "examples" / "admin-config.example.json").read_text())
    policy = json.loads((ROOT / "examples" / "policy.example.json").read_text())
    assert config["provider"]["kind"] == "simulator"
    assert config["provider"]["runpod"]["live_enabled"] is False
    assert policy["live_mode_enabled"] is False
    from cloud_gpu_controller.config import RunPodConfig
    from cloud_gpu_controller.policy import Policy

    assert RunPodConfig().live_enabled is False
    assert Policy.model_validate({k: v for k, v in policy.items() if k != "live_mode_enabled"}).live_mode_enabled \
        is False


@pytest.mark.req("REQ-16")
@pytest.mark.parametrize(("live_config", "live_policy", "env"), [
    (False, False, False), (True, False, False), (False, True, False), (False, False, True),
    (True, True, False), (True, False, True), (False, True, True),
])
def test_req16_live_provisioning_refused_unless_every_gate_is_open(
        tmp_path: Path, monkeypatch: pytest.MonkeyPatch, live_config: bool, live_policy: bool, env: bool) -> None:
    from cloud_gpu_controller.app import ControllerApp
    from cloud_gpu_controller.providers.base import LiveModeDisabledError
    from cloud_gpu_controller.providers.factory import build_provider

    if env:
        monkeypatch.setenv("CGC_ALLOW_LIVE", "1")
    else:
        monkeypatch.delenv("CGC_ALLOW_LIVE", raising=False)
    app = ControllerApp.from_config_file(_admin_dir(tmp_path, live_config=live_config, live_policy=live_policy))
    t = Transport()
    with pytest.raises(LiveModeDisabledError):
        build_provider(app.config, app.base_dir, app.policy_store, transport=t)
    with pytest.raises(LiveModeDisabledError):
        app.jobs.submit(json.loads((ROOT / "examples" / "job.example.json").read_text()), idempotency_key="x")
    assert t.calls == []


@pytest.mark.req("REQ-16")
def test_req16_all_gates_open_builds_without_any_request(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from cloud_gpu_controller.app import ControllerApp
    from cloud_gpu_controller.providers.factory import build_provider
    from cloud_gpu_controller.providers.runpod import RunPodProvider

    monkeypatch.setenv("CGC_ALLOW_LIVE", "1")
    app = ControllerApp.from_config_file(_admin_dir(tmp_path, live_config=True, live_policy=True))
    t = Transport()
    built = build_provider(app.config, app.base_dir, app.policy_store, transport=t)
    assert isinstance(built, RunPodProvider)
    assert t.calls == []


@pytest.mark.req("REQ-16")
def test_req16_real_transport_refuses_without_live_opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    from cloud_gpu_controller.providers.base import LiveModeDisabledError
    from cloud_gpu_controller.providers.runpod import UrllibTransport

    monkeypatch.delenv("CGC_ALLOW_LIVE", raising=False)
    with pytest.raises(LiveModeDisabledError):
        UrllibTransport()("GET", "https://api.runpod.io/v2/billing/balance", {}, None, 5.0)
