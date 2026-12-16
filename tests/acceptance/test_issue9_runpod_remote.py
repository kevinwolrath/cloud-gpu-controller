"""Frozen acceptance tests for issue #9 (REQ-37..REQ-44): RunPod remote execution and
artifact transfer, plus the configuration prepared for #7. Do not weaken.

Everything runs offline against ``tests/fixtures/runpod_cloud.py``, a stateful fake of
RunPod's REST API and HTTP proxy. The adapter, the pod agent (started as a real local
process from the pod's entrypoint), the uploader and downloader, the scheduler, the
watchdog and the budget code under test are the real implementations.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import time
from decimal import Decimal
from pathlib import Path

import pytest

from tests.fixtures.runpod_cloud import FakeRunPodCloud

ROOT = Path(__file__).resolve().parents[2]
WORKLOADS = ROOT / "tests" / "fixtures" / "workloads"
INSTALL = "rptest09"
PREFIX = f"cgc-{INSTALL}-"
KEY = "rpa_CONTROLLERKEY0000000000000000000000000000"
SUP_KEY = "rpa_SUPERVISORKEY000000000000000000000000000"
RO_KEY = "rpa_READONLYKEY00000000000000000000000000000"
OTHER_ACCT_KEY = "rpa_OTHERACCOUNTKEY000000000000000000000000"
WATCHDOG_TOKEN = "wd-" + "5" * 61
SEED = b"cloud-gpu-controller deterministic seed\n" * 50
PY = sys.executable


class Clock:
    def __init__(self, start: int) -> None:
        self.t = start

    def __call__(self) -> int:
        return self.t

    def advance(self, seconds: int) -> int:
        self.t += seconds
        return self.t


def keys() -> dict[str, tuple[str, str]]:
    return {KEY: ("acct-main", "all"), SUP_KEY: ("acct-main", "all"), RO_KEY: ("acct-main", "read_only"),
            OTHER_ACCT_KEY: ("acct-other", "all")}


@pytest.fixture
def clock() -> Clock:
    return Clock(int(time.time()))  # aligned with real time: the agent's own backstops use real time


@pytest.fixture
def cloud(tmp_path: Path, clock: Clock):
    c = FakeRunPodCloud(tmp_path / "cloud", clock, keys=keys(), boot_seconds=60)
    yield c
    c.close()


def secret_file(path: Path, value: str) -> None:
    path.write_text(value, encoding="utf-8")
    if os.name == "posix":
        path.chmod(0o600)


def write_host(base: Path, *, database: str = "controller.db", key: str = KEY, sup_key: str = SUP_KEY,
               policy: dict | None = None, scheduler: dict | None = None, watchdog: dict | None = None,
               channel_secret: str = "c" * 64, transfer: dict | None = None,
               supervisor: dict | None = None) -> Path:
    """An administrator directory (one host) configured for RunPod with every live gate open."""
    base.mkdir(parents=True, exist_ok=True)
    pol = json.loads((ROOT / "examples" / "policy.example.json").read_text(encoding="utf-8"))
    pol["live_mode_enabled"] = True
    for dotted, value in (policy or {}).items():
        target = pol
        parts = dotted.split("__")
        for p in parts[:-1]:
            target = target[p]
        target[parts[-1]] = value
    secret_file(base / "policy.json", json.dumps(pol))
    secret_file(base / "controller.key", key)
    secret_file(base / "supervisor.key", sup_key)
    secret_file(base / "channel.secret", channel_secret)
    secret_file(base / "watchdog.token", WATCHDOG_TOKEN)
    shutil.copy(ROOT / "examples" / "runpod-storage-rates.example.json", base / "rates.json")
    config = {
        "schema_version": 1, "install_id": INSTALL, "database": database, "policy": "policy.json",
        "artifacts_dir": "artifacts",
        "provider": {"kind": "runpod", "runpod": {
            "api_key_file": "controller.key", "supervisor_api_key_file": "supervisor.key", "live_enabled": True,
            "storage_rates_file": "rates.json", "data_center_id": "EU-RO-1", "billing_settle_seconds": 60,
            "channel_secret_file": "channel.secret", "agent_python": PY}},
        "scheduler": {"poll_seconds": 1, **(scheduler or {})},
        "supervisor": {"orphan_grace_seconds": 300, "termination_retry_limit": 2, **(supervisor or {})},
        "transfer": {"chunk_bytes": 4096, **(transfer or {})},
        "alerts": {"file": "alerts.jsonl"},
    }
    if watchdog is not None:
        config["watchdog"] = {"token_file": "watchdog.token", **watchdog}
    path = base / "admin-config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


def controller(config: Path, cloud: FakeRunPodCloud, clock: Clock, monkeypatch):
    from cloud_gpu_controller.app import ControllerApp
    from cloud_gpu_controller.providers.factory import build_provider

    monkeypatch.setenv("CGC_ALLOW_LIVE", "1")
    app = ControllerApp.from_config_file(config)
    app.use_provider(build_provider(app.config, app.base_dir, app.policy_store, transport=cloud.api,
                                    channel_transport=cloud.proxy, clock=clock, sleep=lambda s: None))
    return app


def watchdog_app(config: Path, cloud: FakeRunPodCloud, clock: Clock, monkeypatch, holder: str = "wd-1"):
    from cloud_gpu_controller.providers.factory import build_provider
    from cloud_gpu_controller.watchdog import WatchdogApp

    monkeypatch.setenv("CGC_ALLOW_LIVE", "1")
    wd = WatchdogApp.from_config_file(config, holder=holder)
    wd.use_provider(build_provider(wd.config, wd.base_dir, wd.policy_store, role="supervisor", transport=cloud.api,
                                   clock=clock, sleep=lambda s: None))
    return wd


def job_spec(name: str = "remote-job", *, steps: int = 6, pause: float = 0.05, checkpoints: bool = True,
             resume: bytes | None = None, **limits: object) -> dict:
    spec = json.loads((ROOT / "examples" / "job.example.json").read_text(encoding="utf-8"))
    spec["name"] = name
    spec["command"] = [PY, "../inputs/run/iterate.py", str(steps), str(pause)]
    script = (WORKLOADS / "iterate.py").read_bytes()
    spec["inputs"] = [
        {"path": "run/iterate.py", "sha256": hashlib.sha256(script).hexdigest(), "size_bytes": len(script)},
        {"path": "data/seed.txt", "sha256": hashlib.sha256(SEED).hexdigest(), "size_bytes": len(SEED)},
    ]
    if resume is not None:
        spec["inputs"].append({"path": "resume/ckpt.json", "sha256": hashlib.sha256(resume).hexdigest(),
                               "size_bytes": len(resume)})
    spec["outputs"] = [{"path": "result/result.json", "required": True},
                       {"path": "result/seed-echo.txt", "required": True}]
    spec["checkpoints"] = {"path": "ckpt", "interval_minutes": 1} if checkpoints else None
    spec["env"] = {}
    spec["limits"].update(limits)
    return spec


def stage(app, job_id: str, resume: bytes | None = None) -> None:
    app.jobs.stage_input(job_id, "run/iterate.py", (WORKLOADS / "iterate.py").read_bytes())
    app.jobs.stage_input(job_id, "data/seed.txt", SEED)
    if resume is not None:
        app.jobs.stage_input(job_id, "resume/ckpt.json", resume)


def expected_state(steps: int, start_state: str | None = None, start: int = 0) -> str:
    state = start_state or hashlib.sha256(SEED).hexdigest()
    for step in range(start, steps):
        state = hashlib.sha256(bytes.fromhex(state) + step.to_bytes(4, "big")).hexdigest()
    return state


def drive(app, cloud, clock, job_id: str, *, until: tuple[str, ...] = ("RECONCILED",), advance: int = 20,
          max_iter: int = 2000, pause: float = 0.02) -> dict:
    for _ in range(max_iter):
        app.scheduler.run_once()
        job = app.jobs.get(job_id)
        if job.state in until:
            return job.as_dict()
        clock.advance(advance)
        cloud.tick()
        time.sleep(pause)
    raise AssertionError(f"job did not reach {until}: {app.jobs.get(job_id).as_dict()}")


def pod_of(cloud, job_id: str):
    return next(p for p in cloud.pods.values() if p.name.startswith(f"{PREFIX}{job_id}-"))


def wait_workload(app, cloud, clock, job_id: str, predicate, timeout: float = 30.0) -> None:
    stop = time.monotonic() + timeout
    while time.monotonic() < stop:
        if predicate():
            return
        app.scheduler.run_once()
        clock.advance(5)
        time.sleep(0.05)
    raise AssertionError("workload condition not reached in time")


# ================================================================ REQ-37 / REQ-38 round trip
@pytest.mark.req("REQ-37")
@pytest.mark.req("REQ-38")
def test_req37_remote_execution_with_checksum_verified_round_trip(tmp_path: Path, cloud, clock, monkeypatch) -> None:
    from cloud_gpu_controller.ledger import Ledger

    unrelated = cloud.seed_pod("my-own-notebook")
    app = controller(write_host(tmp_path / "host"), cloud, clock, monkeypatch)
    job = app.jobs.submit(job_spec(), idempotency_key="round-trip")
    stage(app, job.job_id)
    reserved = Ledger(app.db).reservation(job.job_id).total_micros
    final = drive(app, cloud, clock, job.job_id)

    assert final["outcome"] == "succeeded", final
    out = app.jobs.job_dir(job.job_id) / "outputs" / "result"
    assert json.loads((out / "result.json").read_text()) == {"steps": 6, "state": expected_state(6)}
    assert (out / "seed-echo.txt").read_bytes() == SEED  # byte-exact input -> remote -> output round trip
    manifest = app.jobs.manifest(job.job_id)
    for item in manifest["outputs"]:
        assert hashlib.sha256((app.jobs.job_dir(job.job_id) / "outputs" / item["path"]).read_bytes()).hexdigest() \
            == item["sha256"]
    assert {c["path"] for c in manifest["checkpoints"]} >= {"ckpt/step-0005.json"}

    # The pod ran our agent, reached only through the HTTPS proxy, with a provider-side backstop.
    create = next(c for c in cloud.calls if c["method"] == "POST" and c["path"] == "/v2/pods")["body"]
    assert create["restarts"] == {"policy": "NEVER", "terminateOnExit": True}
    assert "8000/http" in create["ports"] and create["stopAt"]
    assert create["entrypoint"][0] == PY
    assert "persistent" not in json.dumps(create.get("mounts", {}))
    assert "CGC_AGENT_TOKEN" in create["env"] and "c" * 64 not in json.dumps(create)  # token, never the secret
    assert all(c["path"].startswith("/v1/") for c in cloud.proxy_calls)

    # REQ-39: nothing job-owned is left, the unrelated pod is untouched, charges fit the reservation.
    assert cloud.live_pods(PREFIX) == [] and cloud.live_volumes(PREFIX) == []
    assert cloud.pods[unrelated].status == "RUNNING"
    assert cloud.running_processes() == [] or all(p.id == unrelated for p in cloud.running_processes())
    assert 0 < final["charged_micros"] <= reserved
    assert Ledger(app.db).reservation(job.job_id).status == "settled"


@pytest.mark.req("REQ-38")
def test_req38_corrupted_upload_is_rejected_by_checksum_and_retried(tmp_path: Path, cloud, clock,
                                                                    monkeypatch) -> None:
    app = controller(write_host(tmp_path / "host", transfer={"max_attempts": 3}), cloud, clock, monkeypatch)
    cloud.add_fault("proxy", "PUT", r"path=data%2Fseed\.txt", "corrupt", times=1)
    job = app.jobs.submit(job_spec(), idempotency_key="corrupt-up")
    stage(app, job.job_id)
    final = drive(app, cloud, clock, job.job_id)
    assert final["outcome"] == "succeeded"
    commits = [c for c in cloud.proxy_calls if c["path"] == "/v1/inputs/commit" and "seed.txt" in c["query"]]
    assert len(commits) >= 2, "the corrupted copy must fail its sha256 commit and be uploaded again"
    out = app.jobs.job_dir(job.job_id) / "outputs" / "result"
    assert (out / "seed-echo.txt").read_bytes() == SEED


@pytest.mark.req("REQ-38")
def test_req38_input_that_never_verifies_fails_the_job_without_running_it(tmp_path: Path, cloud, clock,
                                                                         monkeypatch) -> None:
    app = controller(write_host(tmp_path / "host", transfer={"max_attempts": 2}), cloud, clock, monkeypatch)
    cloud.add_fault("proxy", "PUT", r"path=data%2Fseed\.txt", "corrupt", times=100)
    job = app.jobs.submit(job_spec(), idempotency_key="corrupt-always")
    stage(app, job.job_id)
    final = drive(app, cloud, clock, job.job_id)
    assert final["outcome"] == "failed"
    assert not [c for c in cloud.proxy_calls if c["path"] == "/v1/start"], "workload must not start"
    assert cloud.live_pods(PREFIX) == []


# ================================================================ interrupted transfers, checkpoints
@pytest.mark.req("REQ-38")
def test_req38_interrupted_transfers_resume_without_rereading(tmp_path: Path, cloud, clock, monkeypatch) -> None:
    app = controller(write_host(tmp_path / "host", transfer={"chunk_bytes": 512}), cloud, clock, monkeypatch)
    for kind in ("drop", "524", "502"):
        cloud.add_fault("proxy", "GET", r"/v1/outputs\?.*seed-echo", kind, times=2)
    cloud.add_fault("proxy", "PUT", r"/v1/inputs\?", "drop", times=2)
    job = app.jobs.submit(job_spec(checkpoints=False), idempotency_key="flaky")
    stage(app, job.job_id)
    final = drive(app, cloud, clock, job.job_id)
    assert final["outcome"] == "succeeded"
    assert (app.jobs.job_dir(job.job_id) / "outputs" / "result" / "seed-echo.txt").read_bytes() == SEED
    # Resumed at the committed offset: the file's bytes were served once, not from the start again.
    assert cloud.output_bytes_served["result/seed-echo.txt"] == len(SEED)
    assert not list((app.jobs.job_dir(job.job_id) / "outputs").rglob("*.part"))


@pytest.mark.req("REQ-38")
def test_req38_checkpoints_survive_a_deadline_and_resume_a_new_job(tmp_path: Path, cloud, clock,
                                                                   monkeypatch) -> None:
    app = controller(write_host(tmp_path / "host"), cloud, clock, monkeypatch)
    cloud.add_fault("proxy", "GET", r"/v1/outputs\?.*ckpt", "truncate", times=1)
    first = app.jobs.submit(job_spec("long", steps=100_000, pause=0.05), idempotency_key="long")
    stage(app, first.job_id)
    drive(app, cloud, clock, first.job_id, until=("RUNNING",))
    wait_workload(app, cloud, clock, first.job_id,
                  lambda: len(app.jobs.manifest(first.job_id)["checkpoints"]) >= 3, timeout=60)
    clock.t = app.jobs.get(first.job_id).deadline_at  # the job runs out of time mid-computation
    stopped = drive(app, cloud, clock, first.job_id)
    assert stopped["outcome"] == "deadline"
    assert set(stopped["missing_outputs"]) == {"result/result.json", "result/seed-echo.txt"}
    ckpts = sorted(app.jobs.manifest(first.job_id)["checkpoints"], key=lambda c: c["path"])
    last = ckpts[-1]
    data = (app.jobs.job_dir(first.job_id) / "outputs" / last["path"]).read_bytes()
    assert hashlib.sha256(data).hexdigest() == last["sha256"]  # the truncated copy was never published
    ckpt = json.loads(data)
    assert ckpt["state"] == expected_state(ckpt["step"] + 1)
    assert cloud.live_pods(PREFIX) == []

    total = ckpt["step"] + 4
    second = app.jobs.submit(job_spec("resume", steps=total, pause=0.01, resume=data), idempotency_key="resume")
    stage(app, second.job_id, resume=data)
    final = drive(app, cloud, clock, second.job_id)
    assert final["outcome"] == "succeeded"
    result = json.loads((app.jobs.job_dir(second.job_id) / "outputs" / "result" / "result.json").read_text())
    assert result == {"steps": total, "state": expected_state(total)}


# ================================================================ REQ-39 temporary storage, cleanup
@pytest.mark.req("REQ-39")
def test_req39_failed_workload_still_removes_every_billable_resource(tmp_path: Path, cloud, clock,
                                                                    monkeypatch) -> None:
    keep_pod = cloud.seed_pod("cgc-otherinst1-jx-i")
    keep_vol = cloud.seed_volume("team-datasets")
    app = controller(write_host(tmp_path / "host"), cloud, clock, monkeypatch)
    spec = job_spec()
    spec["command"] = [PY, "-c", "import sys; sys.exit(3)"]
    job = app.jobs.submit(spec, idempotency_key="fails")
    stage(app, job.job_id)
    final = drive(app, cloud, clock, job.job_id)
    assert final["outcome"] == "failed" and final["exit_code"] == 3
    assert cloud.live_pods(PREFIX) == [] and cloud.live_volumes(PREFIX) == []
    assert cloud.pods[keep_pod].status == "RUNNING" and cloud.volumes[keep_vol].deleted_at is None
    assert not [c for c in cloud.calls if c["method"] == "POST" and c["path"] == "/v2/network-volumes"]


@pytest.mark.req("REQ-39")
def test_req39_pod_terminates_itself_when_never_started(tmp_path: Path, cloud, clock) -> None:
    from cloud_gpu_controller.config import load_config
    from cloud_gpu_controller.providers.base import InstanceRequest
    from cloud_gpu_controller.providers.runpod import build_runpod_provider

    cloud.boot_seconds = 0
    config, base = load_config(write_host(tmp_path / "host"))
    rp = build_runpod_provider(config, base, transport=cloud.api, channel_transport=cloud.proxy, clock=clock,
                               sleep=lambda s: None)
    res = rp.create_instance(InstanceRequest(
        name=f"{PREFIX}jselfstop-i", gpu_type="NVIDIA RTX A4000", gpu_count=1, image="img@sha256:" + "1" * 64,
        command=(PY, "-c", "pass"), container_disk_gb=10, stop_at=clock() + 3600, start_by=int(time.time()) + 2))
    cloud.tick()
    assert cloud.pods[res.provider_id].status == "RUNNING"
    # No controller, no supervisor: the agent exits and RunPod's terminateOnExit removes the pod.
    assert cloud.wait_for(lambda: cloud.pods[res.provider_id].status == "TERMINATED", timeout=30)


@pytest.mark.req("REQ-39")
def test_req39_agent_enforces_the_deadline_without_the_controller(tmp_path: Path, cloud, clock) -> None:
    from cloud_gpu_controller.config import load_config
    from cloud_gpu_controller.providers.base import InstanceRequest, WorkloadSpec
    from cloud_gpu_controller.providers.runpod import build_runpod_provider

    cloud.boot_seconds = 0
    config, base = load_config(write_host(tmp_path / "host"))
    rp = build_runpod_provider(config, base, transport=cloud.api, channel_transport=cloud.proxy, clock=clock,
                               sleep=lambda s: None)
    res = rp.create_instance(InstanceRequest(
        name=f"{PREFIX}jdeadline-i", gpu_type="NVIDIA RTX A4000", gpu_count=1, image="img@sha256:" + "1" * 64,
        command=(PY,), container_disk_gb=10, stop_at=int(time.time()) + 4))
    cloud.tick()
    assert cloud.wait_for(lambda: _agent_up(rp, res.provider_id), timeout=20)
    rp.start_workload(res.provider_id, WorkloadSpec(command=(PY, "-c", "import time; time.sleep(600)"), env=(),
                                                    outputs=("out.txt",)))
    assert rp.workload_status(res.provider_id).state == "running"
    assert cloud.wait_for(lambda: cloud.pods[res.provider_id].status == "TERMINATED", timeout=30)
    assert cloud.running_processes() == []


def _agent_up(rp, provider_id: str) -> bool:
    from cloud_gpu_controller.providers.base import ProviderError

    try:
        rp.workload_status(provider_id)
    except ProviderError:
        return False
    return True


# ================================================================ REQ-40 credentials
@pytest.mark.req("REQ-40")
def test_req40_invalid_controller_key_is_refused_without_leaking_it(tmp_path: Path, cloud, clock,
                                                                   monkeypatch) -> None:
    from cloud_gpu_controller.providers.base import AuthorizationError

    bad = "rpa_" + "9" * 40
    app = controller(write_host(tmp_path / "host", key=bad), cloud, clock, monkeypatch)
    with pytest.raises(AuthorizationError) as err:
        app.jobs.submit(job_spec(), idempotency_key="bad-key")
    assert bad not in str(err.value) and "401" in str(err.value)
    assert app.jobs.list() == [] and cloud.pods == {}


@pytest.mark.req("REQ-40")
def test_req40_unauthorised_create_fails_fast_with_an_alert(tmp_path: Path, cloud, clock, monkeypatch) -> None:
    app = controller(write_host(tmp_path / "host", key=RO_KEY), cloud, clock, monkeypatch)
    job = app.jobs.submit(job_spec(), idempotency_key="ro")  # read-only keys can price, not create
    stage(app, job.job_id)
    final = drive(app, cloud, clock, job.job_id)
    assert final["outcome"] == "failed"
    assert len([c for c in cloud.calls if c["method"] == "POST" and c["path"] == "/v2/pods"]) == 1
    alerts = app.alerts()
    assert any(a["severity"] == "critical" and "permission" in a["message"] for a in alerts)
    assert cloud.pods == {}


@pytest.mark.req("REQ-40")
def test_req40_supervisor_key_without_write_permission_raises_a_critical_alert(tmp_path: Path, cloud, clock,
                                                                               monkeypatch) -> None:
    wd = watchdog_app(write_host(tmp_path / "wd", database="watchdog.db", sup_key=RO_KEY,
                                 watchdog={"listen_port": 0}), cloud, clock, monkeypatch)
    pod = cloud.seed_pod(f"{PREFIX}jlost-i")
    wd.register(job_id="jlost", deadline_at=clock() - 1000)
    for _ in range(3):
        wd.run_once()
        clock.advance(30)
    assert cloud.pods[pod].status == "RUNNING"  # cannot be stopped with this key: it must be loud
    assert any(a["severity"] == "critical" and "permission" in a["message"] for a in wd.alerts())


@pytest.mark.req("REQ-40")
def test_req40_credential_check_probes_read_only_and_compares_accounts(tmp_path: Path, cloud, clock) -> None:
    from cloud_gpu_controller.config import load_config
    from cloud_gpu_controller.credcheck import check_credentials
    from cloud_gpu_controller.providers.runpod import build_runpod_provider

    def build(key_role: str, base_dir: Path):
        config, base = load_config(base_dir)
        return build_runpod_provider(config, base, role=key_role, transport=cloud.api, clock=clock,
                                     sleep=lambda s: None)

    good = check_credentials(build("controller", write_host(tmp_path / "a")),
                             build("supervisor", write_host(tmp_path / "a")))
    assert good["ok"] is True and good["problems"] == []
    assert good["write_permission_verifiable"] is False  # RunPod exposes no permission introspection
    other = check_credentials(build("controller", write_host(tmp_path / "b")),
                              build("supervisor", write_host(tmp_path / "b", sup_key=OTHER_ACCT_KEY)))
    assert other["ok"] is False and any("account" in p for p in other["problems"])
    invalid = check_credentials(build("controller", write_host(tmp_path / "c", key="rpa_" + "8" * 40)),
                                build("supervisor", write_host(tmp_path / "c")))
    assert invalid["ok"] is False and any("invalid" in p for p in invalid["problems"])
    assert not [c for c in cloud.calls if c["method"] != "GET"], "the check must never write"


@pytest.mark.req("REQ-40")
def test_req40_agent_refuses_requests_without_the_pods_token(tmp_path: Path, cloud, clock, monkeypatch) -> None:
    from cloud_gpu_controller.config import load_config
    from cloud_gpu_controller.providers.base import AuthorizationError
    from cloud_gpu_controller.providers.runpod import build_runpod_provider

    app = controller(write_host(tmp_path / "host"), cloud, clock, monkeypatch)
    job = app.jobs.submit(job_spec(steps=100_000), idempotency_key="auth")
    stage(app, job.job_id)
    drive(app, cloud, clock, job.job_id, until=("RUNNING",))
    pod = pod_of(cloud, job.job_id)
    config, base = load_config(write_host(tmp_path / "intruder", channel_secret="d" * 64))
    intruder = build_runpod_provider(config, base, transport=cloud.api, channel_transport=cloud.proxy, clock=clock,
                                     sleep=lambda s: None)
    with pytest.raises(AuthorizationError):
        intruder.upload_file(pod.id, "planted.txt", b"not yours")
    anonymous = cloud.proxy("GET", f"https://{pod.id}-8000.proxy.runpod.net/v1/status", {}, None, 5.0)
    assert anonymous.status == 401
    assert not (pod.root / "job" / "inputs" / "planted.txt").exists()


# ================================================================ REQ-41 startup timeout
@pytest.mark.req("REQ-41")
def test_req41_startup_timeout_fails_job_without_extending_reservation(tmp_path: Path, cloud, clock,
                                                                       monkeypatch) -> None:
    from cloud_gpu_controller.ledger import Ledger

    cloud.boot_seconds = None  # the pod never becomes ready
    app = controller(write_host(tmp_path / "host", scheduler={"startup_timeout_seconds": 300}), cloud, clock,
                     monkeypatch)
    job = app.jobs.submit(job_spec(), idempotency_key="slow-start")
    stage(app, job.job_id)
    reserved = Ledger(app.db).reservation(job.job_id).total_micros
    started = clock()
    final = drive(app, cloud, clock, job.job_id, until=("TERMINATED", "RECONCILED"))
    assert final["outcome"] == "failed"
    assert final["terminated_at"] - started <= 300 + 60
    assert any("startup" in e["message"] for e in app.jobs.events(job.job_id))
    assert Ledger(app.db).reservation(job.job_id).total_micros == reserved
    assert app.jobs.get(job.job_id).deadline_at == job.deadline_at
    assert cloud.live_pods(PREFIX) == []


@pytest.mark.req("REQ-41")
def test_req41_job_level_timeout_is_shorter_and_bounded_by_the_deadline(tmp_path: Path, cloud, clock,
                                                                         monkeypatch) -> None:
    from cloud_gpu_controller.budget import PolicyViolationError

    cloud.boot_seconds = None
    app = controller(write_host(tmp_path / "host", scheduler={"startup_timeout_seconds": 36_000}), cloud, clock,
                     monkeypatch)
    with pytest.raises((ValueError, PolicyViolationError)):
        app.jobs.submit(job_spec(startup_timeout_minutes=31), idempotency_key="too-long")  # max_runtime is 30

    short = app.jobs.submit(job_spec("short", startup_timeout_minutes=5), idempotency_key="short")
    stage(app, short.job_id)
    started = clock()
    final = drive(app, cloud, clock, short.job_id, until=("TERMINATED", "RECONCILED"))
    assert final["outcome"] == "failed" and final["terminated_at"] - started <= 300 + 60

    capped = app.jobs.submit(job_spec("capped"), idempotency_key="capped")  # config timeout > its window
    stage(app, capped.job_id)
    final = drive(app, cloud, clock, capped.job_id, until=("TERMINATED", "RECONCILED"), advance=60)
    assert final["outcome"] in ("deadline", "failed")
    assert final["terminated_at"] <= capped.deadline_at + 60


@pytest.mark.req("REQ-41")
def test_req41_unreachable_agent_counts_against_the_startup_timeout(tmp_path: Path, cloud, clock,
                                                                    monkeypatch) -> None:
    app = controller(write_host(tmp_path / "host", scheduler={"startup_timeout_seconds": 400}), cloud, clock,
                     monkeypatch)
    cloud.add_fault("proxy", "*", r"/v1/", "502", times=10_000)
    job = app.jobs.submit(job_spec(), idempotency_key="no-agent")
    stage(app, job.job_id)
    started = clock()
    final = drive(app, cloud, clock, job.job_id, until=("TERMINATED", "RECONCILED"))
    assert final["outcome"] == "failed" and final["terminated_at"] - started <= 400 + 60
    assert cloud.live_pods(PREFIX) == []


# ================================================================ REQ-42 independent deployment
def _hosts(tmp_path: Path, cloud, clock, monkeypatch, *, required: bool = True, serve: bool = True,
           startup: int = 600):
    wd_cfg = write_host(tmp_path / "watchdog-host", database="watchdog.db",
                        watchdog={"listen_host": "127.0.0.1", "listen_port": 0, "release_grace_seconds": 120})
    wd = watchdog_app(wd_cfg, cloud, clock, monkeypatch)
    server = wd.serve() if serve else None
    url = server.url if server is not None else "http://127.0.0.1:9"
    app = controller(write_host(tmp_path / "controller-host", scheduler={"startup_timeout_seconds": startup},
                                watchdog={"url": url, "required": required}), cloud, clock, monkeypatch)
    return app, wd, server


@pytest.mark.req("REQ-42")
def test_req42_watchdog_terminates_after_controller_host_is_lost(tmp_path: Path, cloud, clock,
                                                                 monkeypatch) -> None:
    unrelated = cloud.seed_pod("someone-elses-pod")
    app, wd, server = _hosts(tmp_path, cloud, clock, monkeypatch)
    try:
        job = app.jobs.submit(job_spec(steps=100_000), idempotency_key="lost-host")
        stage(app, job.job_id)
        drive(app, cloud, clock, job.job_id, until=("RUNNING",))
        wait_workload(app, cloud, clock, job.job_id, lambda: app.jobs.get(job.job_id).workload_started)
        deadline = app.jobs.get(job.job_id).deadline_at
        assert wd.registration(job.job_id)["deadline_at"] == deadline

        app.db.close()  # the controller host is gone, database and all
        shutil.rmtree(tmp_path / "controller-host", ignore_errors=True)

        report = wd.run_once()
        assert report is not None and cloud.live_pods(PREFIX), "nothing is removed before the deadline"
        clock.t = deadline + 300 + 1  # deadline plus the teardown grace
        wd.run_once()
        assert cloud.live_pods(PREFIX) == []
        assert cloud.pods[unrelated].status == "RUNNING"
    finally:
        server.shutdown()


@pytest.mark.req("REQ-42")
def test_req42_restored_controller_finishes_and_settles_the_job(tmp_path: Path, cloud, clock,
                                                                monkeypatch) -> None:
    from cloud_gpu_controller.db import backup_database
    from cloud_gpu_controller.ledger import Ledger

    app, wd, server = _hosts(tmp_path, cloud, clock, monkeypatch)
    try:
        job = app.jobs.submit(job_spec(steps=30, pause=0.1), idempotency_key="restore")
        stage(app, job.job_id)
        drive(app, cloud, clock, job.job_id, until=("RUNNING",))
        wait_workload(app, cloud, clock, job.job_id, lambda: app.jobs.get(job.job_id).workload_started)
        backup = tmp_path / "backup" / "controller.db"
        backup.parent.mkdir()
        backup_database(app.db, backup)
        app.db.close()

        new_host = tmp_path / "new-controller-host"
        shutil.copytree(tmp_path / "controller-host", new_host)
        (new_host / "controller.db").unlink()
        for suffix in ("-wal", "-shm"):
            (new_host / f"controller.db{suffix}").unlink(missing_ok=True)
        shutil.copy(backup, new_host / "controller.db")
        restored = controller(new_host / "admin-config.json", cloud, clock, monkeypatch)
        final = drive(restored, cloud, clock, job.job_id, advance=10)
        assert final["outcome"] == "succeeded"
        result = json.loads((new_host / "artifacts" / job.job_id / "outputs" / "result" / "result.json").read_text())
        assert result == {"steps": 30, "state": expected_state(30)}
        pod = pod_of(cloud, job.job_id)
        assert final["charged_micros"] >= int(cloud.billed_usd(pod.id) * 1_000_000)
        assert Ledger(restored.db).reservation(job.job_id).status == "settled"
        assert cloud.live_pods(PREFIX) == []
    finally:
        server.shutdown()


@pytest.mark.req("REQ-42")
def test_req42_unreachable_watchdog_blocks_provisioning(tmp_path: Path, cloud, clock, monkeypatch) -> None:
    app, _, _ = _hosts(tmp_path, cloud, clock, monkeypatch, serve=False, startup=300)
    job = app.jobs.submit(job_spec(), idempotency_key="no-watchdog")
    stage(app, job.job_id)
    final = drive(app, cloud, clock, job.job_id)
    assert final["outcome"] == "failed"
    assert not [c for c in cloud.calls if c["method"] == "POST"], "no create without a registered watchdog"
    assert final["charged_micros"] == 0


@pytest.mark.req("REQ-42")
def test_req42_watchdog_api_is_authenticated_and_never_extends_a_deadline(tmp_path: Path, cloud, clock,
                                                                          monkeypatch) -> None:
    from cloud_gpu_controller.watchdog import WatchdogClient, WatchdogError

    _, wd, server = _hosts(tmp_path, cloud, clock, monkeypatch)
    try:
        with pytest.raises(WatchdogError):
            WatchdogClient(server.url, "wrong-token" * 6).register("jx", clock() + 100)
        client = WatchdogClient(server.url, WATCHDOG_TOKEN)
        client.register("jx", clock() + 1000)
        with pytest.raises(WatchdogError):
            client.register("jx", clock() + 5000)
        client.register("jx", clock() + 500)
        assert wd.registration("jx")["deadline_at"] == clock() + 500
        with pytest.raises(WatchdogError):
            WatchdogClient("http://watchdog.example.com:8766", WATCHDOG_TOKEN)  # plain HTTP off-host refused
    finally:
        server.shutdown()


@pytest.mark.req("REQ-42")
def test_req42_watchdog_reconciles_orphans_and_preserves_unrelated(tmp_path: Path, cloud, clock,
                                                                   monkeypatch) -> None:
    wd = watchdog_app(write_host(tmp_path / "wd", database="watchdog.db", watchdog={"listen_port": 0}), cloud, clock,
                      monkeypatch)
    orphan = cloud.seed_pod(f"{PREFIX}jghost-i")
    orphan_vol = cloud.seed_volume(f"{PREFIX}jghost-v")
    other_install = cloud.seed_pod("cgc-someone1-jx-i")
    plain = cloud.seed_pod("training-run")
    other_account = cloud.seed_pod(f"{PREFIX}jelse-i", account="acct-other")
    wd.run_once()
    assert cloud.pods[orphan].status == "RUNNING", "orphans get a grace period first"
    clock.advance(301)
    report = wd.run_once()
    assert cloud.pods[orphan].status == "TERMINATED" and cloud.volumes[orphan_vol].deleted_at is not None
    assert set(report.terminated) >= {orphan, orphan_vol}
    for keep in (other_install, plain, other_account):
        assert cloud.pods[keep].status == "RUNNING"


@pytest.mark.req("REQ-42")
def test_req42_independent_deployment_is_documented() -> None:
    ops = (ROOT / "docs" / "operations.md").read_text(encoding="utf-8")
    for heading in ("Independent watchdog", "Controller host failure", "Restore"):
        assert heading in ops
    unit = (ROOT / "deploy" / "systemd" / "cgc-watchdog.service").read_text(encoding="utf-8")
    assert "cgc watchdog run" in unit
    assert "backup" in (ROOT / "deploy" / "systemd" / "cgc-backup.service").read_text(encoding="utf-8")


# ================================================================ REQ-43 budget phases
@pytest.mark.req("REQ-43")
def test_req43_estimate_covers_every_phase(tmp_path: Path, cloud, clock, monkeypatch) -> None:
    app = controller(write_host(tmp_path / "host", policy={"overhead__container_start_minutes": 4,
                                                           "overhead__transfer_mbps": 8}), cloud, clock, monkeypatch)
    spec = job_spec(max_output_mb=10)
    spec["model_cache"] = {"download_gb": "1", "persistent": False}
    est = app.budget.estimate(spec)
    phases = est.phases()
    assert set(phases) == {"provisioning", "model_download", "container_start", "input_transfer", "execution",
                           "output_transfer", "cleanup"}
    assert all(v > 0 for v in phases.values())
    assert sum(phases.values()) == est.billable_seconds
    assert phases["container_start"] == 240 and phases["output_transfer"] == 10
    assert est.total_micros >= est.hourly_rate_micros * est.billable_seconds // 3600
    job = app.jobs.submit(spec, idempotency_key="phases")
    window = sum(v for k, v in phases.items() if k != "cleanup")
    assert job.deadline_at == clock() + window  # every phase but cleanup is inside the deadline


@pytest.mark.req("REQ-43")
def test_req43_workload_exceeding_the_authorised_budget_is_rejected(tmp_path: Path, cloud, clock,
                                                                    monkeypatch) -> None:
    from cloud_gpu_controller.budget import PolicyViolationError
    from cloud_gpu_controller.ledger import BudgetExceededError

    app = controller(write_host(tmp_path / "host", policy={"overhead__transfer_mbps": 1}), cloud, clock, monkeypatch)
    big = job_spec("huge-input")
    big["inputs"][1]["size_bytes"] = 2_000_000_000  # ~4.4 h of transfer at 1 Mbit/s
    with pytest.raises((PolicyViolationError, BudgetExceededError)):
        app.jobs.submit(big, idempotency_key="huge")
    over = job_spec("over-cap")
    over["limits"]["max_total_usd"] = "0.05"
    with pytest.raises((PolicyViolationError, BudgetExceededError)):
        app.jobs.submit(over, idempotency_key="over")
    tight = controller(write_host(tmp_path / "tight", policy={"budgets__global_usd": "0.20"}), cloud, clock,
                       monkeypatch)
    with pytest.raises((PolicyViolationError, BudgetExceededError)):
        tight.jobs.submit(job_spec(), idempotency_key="global")
    assert app.jobs.list() == [] and tight.jobs.list() == []
    assert not [c for c in cloud.calls if c["method"] == "POST"]


# ================================================================ REQ-44 project-neutral workloads
@pytest.mark.req("REQ-44")
def test_req44_comfyui_workflow_runs_through_the_generic_runner(tmp_path: Path, cloud, clock, monkeypatch) -> None:
    runner = (ROOT / "examples" / "workloads" / "comfyui_run.py").read_bytes()
    fake_main = (WORKLOADS / "fake_comfyui" / "main.py").read_bytes()
    workflow = {"3": {"class_type": "KSampler", "inputs": {"seed": 42, "steps": 4}},
                "9": {"class_type": "SaveImage", "inputs": {"filename_prefix": "out", "images": ["8", 0]}}}
    wf = json.dumps(workflow).encode()
    files = {"runner/comfyui_run.py": runner, "comfyui/main.py": fake_main, "workflow.json": wf}
    spec = json.loads((ROOT / "examples" / "jobs" / "comfyui.example.json").read_text(encoding="utf-8"))
    spec["command"][0] = PY
    spec["inputs"] = [{"path": p, "sha256": hashlib.sha256(d).hexdigest(), "size_bytes": len(d)}
                      for p, d in files.items()]
    spec["env"]["COMFYUI_PYTHON"] = PY
    spec["env"]["COMFYUI_MAIN"] = "../inputs/comfyui/main.py"  # offline stand-in instead of the image's ComfyUI
    app = controller(write_host(tmp_path / "host"), cloud, clock, monkeypatch)
    job = app.jobs.submit(spec, idempotency_key="comfy")
    for path, data in files.items():
        app.jobs.stage_input(job.job_id, path, data)
    final = drive(app, cloud, clock, job.job_id)
    assert final["outcome"] == "succeeded", app.jobs.logs(job.job_id)
    image = (app.jobs.job_dir(job.job_id) / "outputs" / "images" / "out_00001_.png").read_bytes()
    expected = b"\x89PNG\r\n\x1a\n" + hashlib.sha256(json.dumps(workflow, sort_keys=True).encode()).digest() * 64
    assert image == expected
    assert cloud.live_pods(PREFIX) == []


@pytest.mark.req("REQ-44")
def test_req44_cuda_benchmark_output_is_deterministically_verifiable(tmp_path: Path, cloud, clock,
                                                                     monkeypatch) -> None:
    sys.path.insert(0, str(ROOT / "examples" / "workloads"))
    try:
        import verify_cuda_benchmark as verify
    finally:
        sys.path.pop(0)
    script = (ROOT / "examples" / "workloads" / "cuda_matmul_benchmark.py").read_bytes()
    spec = json.loads((ROOT / "examples" / "live-benchmark" / "job.json").read_text(encoding="utf-8"))
    spec["command"] = [PY, "../inputs/cuda_matmul_benchmark.py", "--n", "48"]
    spec["inputs"] = [{"path": "cuda_matmul_benchmark.py", "sha256": hashlib.sha256(script).hexdigest(),
                       "size_bytes": len(script)}]
    spec["env"]["CGC_BENCH_ALLOW_CPU"] = "1"  # offline: no GPU here; the live job must not set this
    app = controller(write_host(tmp_path / "host"), cloud, clock, monkeypatch)
    job = app.jobs.submit(spec, idempotency_key="bench")
    app.jobs.stage_input(job.job_id, "cuda_matmul_benchmark.py", script)
    final = drive(app, cloud, clock, job.job_id)
    assert final["outcome"] == "succeeded", app.jobs.logs(job.job_id)
    result = json.loads((app.jobs.job_dir(job.job_id) / "outputs" / "result.json").read_text())
    assert verify.verify(result, require_gpu=False) == []
    assert verify.verify(result, require_gpu=True) != []  # a CPU result never passes the live check
    tampered = dict(result, total=result["total"] + 1)
    assert verify.verify(tampered, require_gpu=False) != []


@pytest.mark.req("REQ-44")
def test_req44_controller_has_no_workload_specific_logic() -> None:
    hits = []
    for path in (ROOT / "src" / "cloud_gpu_controller").rglob("*.py"):
        text = path.read_text(encoding="utf-8").lower()
        for word in ("comfy", "torch", "cuda_matmul", "stable diffusion", "ksampler"):
            if word in text:
                hits.append(f"{path.name}: {word}")
    assert hits == []


# ================================================================ #7 preparation
@pytest.mark.req("REQ-39")
def test_issue7_benchmark_configuration_is_prepared_but_not_live() -> None:
    from cloud_gpu_controller.config import ControllerConfig
    from cloud_gpu_controller.policy import Policy
    from cloud_gpu_controller.schema import JobSpec

    base = ROOT / "examples" / "live-benchmark"
    policy = Policy.model_validate(json.loads((base / "policy.json").read_text(encoding="utf-8")))
    config = ControllerConfig.model_validate(json.loads((base / "admin-config.json").read_text(encoding="utf-8")))
    spec = JobSpec.model_validate(json.loads((base / "job.json").read_text(encoding="utf-8")))
    assert policy.live_mode_enabled is False and config.provider.runpod.live_enabled is False
    assert policy.budgets.global_usd == Decimal("1.00")
    assert policy.limits.max_hourly_rate_usd == Decimal("0.75")
    assert policy.limits.max_runtime_minutes <= 30 and policy.limits.max_gpus_per_job == 1
    assert policy.limits.max_concurrent_gpus == 1
    assert policy.storage.allow_persistent_storage is False and policy.storage.allow_persistent_model_cache is False
    assert config.scheduler.max_create_attempts == 1  # zero automatic retries
    assert config.watchdog.required is True
    assert spec.limits.max_total_usd <= Decimal("1.00") and spec.limits.max_hourly_rate_usd <= Decimal("0.75")
    assert spec.limits.max_runtime_minutes <= 30 and spec.resources.gpu_count == 1
    assert spec.storage.persistent is False and spec.model_cache.persistent is False
    assert spec.resources.temp_volume_gb == 0
    assert "CGC_BENCH_ALLOW_CPU" not in spec.env
    assert "@sha256:" in spec.image


@pytest.mark.req("REQ-43")
def test_issue7_benchmark_estimate_fits_the_one_dollar_ceiling(tmp_path: Path) -> None:
    from cloud_gpu_controller.estimate import estimate_job
    from cloud_gpu_controller.policy import Policy
    from cloud_gpu_controller.pricing import PriceBook
    from cloud_gpu_controller.providers.base import GpuOffer, StorageRates
    from cloud_gpu_controller.schema import JobSpec

    base = ROOT / "examples" / "live-benchmark"
    policy = Policy.model_validate(json.loads((base / "policy.json").read_text(encoding="utf-8")))
    spec = JobSpec.model_validate(json.loads((base / "job.json").read_text(encoding="utf-8")))
    now = 1_900_000_000
    book = PriceBook(offers=[GpuOffer(spec.resources.gpu_type, 1, 750_000, now, "worst-case")],
                     storage=StorageRates(137, 96, now, "admin"))
    est = estimate_job(spec, policy, book, now)
    assert est.total_micros <= 1_000_000, est.lines()


@pytest.mark.req("REQ-43")
def test_issue7_one_concurrent_gpu_is_enforced(tmp_path: Path, cloud, clock, monkeypatch) -> None:
    from cloud_gpu_controller.budget import PolicyViolationError

    app = controller(write_host(tmp_path / "host", policy={"limits__max_concurrent_gpus": 1}), cloud, clock,
                     monkeypatch)
    app.jobs.submit(job_spec("one"), idempotency_key="one")
    with pytest.raises(PolicyViolationError, match="concurrent"):
        app.jobs.submit(job_spec("two"), idempotency_key="two")
