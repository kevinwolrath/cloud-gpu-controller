"""Frozen acceptance tests for issue #6 (REQ-21..REQ-24, plus the artifact side of the
storage requirements REQ-33..REQ-36). Do not weaken.

Container tests use a real local Docker daemon with a digest-pinned busybox image and
no network. On Linux CI they must run (the image is pre-pulled); elsewhere they skip
only when Docker cannot run that image.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import uuid
from decimal import Decimal
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
START = 1_800_000_000
INSTALL = "arttest01"
IMAGE = "busybox@sha256:73aaf090f3d85aa34ee199857f03fa3a95c8ede2ffd4cc2cdb5b94e566b11662"
INPUT = b"hello world\n"
INPUT_SHA = hashlib.sha256(INPUT).hexdigest()


# ---------------------------------------------------------------- helpers
def require_docker() -> None:
    from cloud_gpu_controller.runtime import docker_available

    if docker_available(IMAGE):
        return
    if sys.platform.startswith("linux") and os.environ.get("CI"):
        pytest.fail("Linux CI must run the container tests; the pinned image is pre-pulled there")
    pytest.skip("Docker cannot run the pinned busybox image here")


def example() -> dict:
    return json.loads((ROOT / "examples" / "job.example.json").read_text(encoding="utf-8"))


def synthetic(name: str = "art-job", *, outputs: list[str] | None = None, checkpoints: dict | None = None,
              **env: str) -> dict:
    data = example()
    data["name"] = name
    data["inputs"] = []
    data["outputs"] = [{"path": p, "required": True} for p in (outputs or ["result/out.txt"])]
    data["checkpoints"] = checkpoints
    data["env"] = {"SIM_WORKLOAD_SECONDS": "300", **env}
    return data


def write_config(base: Path, *, runtime: str = "synthetic", transfer: dict | None = None,
                 sim: dict | None = None, port: int = 0) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    policy = json.loads((ROOT / "examples" / "policy.example.json").read_text(encoding="utf-8"))
    (base / "policy.json").write_text(json.dumps(policy), encoding="utf-8")
    if os.name == "posix":
        (base / "policy.json").chmod(0o600)
    config = {
        "schema_version": 1,
        "install_id": INSTALL,
        "database": "controller.db",
        "policy": "policy.json",
        "artifacts_dir": "artifacts",
        "provider": {"kind": "simulator", "simulator": {"state": "sim.db", "seed": 3, "start_time": START,
                                                         "runtime": runtime, **(sim or {})}},
        "service": {"host": "127.0.0.1", "port": port},
        "transfer": {"chunk_bytes": 1024, **(transfer or {})},
        "alerts": {"file": "alerts.jsonl"},
    }
    path = base / "admin-config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


def load_app(config: Path):
    from cloud_gpu_controller.app import ControllerApp

    return ControllerApp.from_config_file(config)


def drive(app, job_id: str, *, advance: int = 30, max_iter: int = 600) -> dict:
    from cloud_gpu_controller.lifecycle import FINAL_STATES

    for _ in range(max_iter):
        app.scheduler.run_once()
        job = app.jobs.get(job_id)
        if job.state in FINAL_STATES:
            return job.as_dict()
        app.provider.clock.advance(advance)
    raise AssertionError(f"job did not finish: {app.jobs.get(job_id).as_dict()}")


def run_to(app, job_id: str, state: str, *, advance: int = 30, max_iter: int = 200) -> None:
    for _ in range(max_iter):
        if app.jobs.get(job_id).state == state:
            return
        app.scheduler.run_once()
        if app.jobs.get(job_id).state == state:
            return
        app.provider.clock.advance(advance)
    raise AssertionError(f"job never reached {state}: {app.jobs.get(job_id).as_dict()}")


def bytes_read(app, rel: str) -> int:
    total = 0
    for call in app.provider.calls("read_file"):
        path, _, rest = call["detail"].rpartition("@")
        if path.endswith(rel):
            total += int(rest.split("+")[1])
    return total


def job_files(app, job_id: str) -> list[Path]:
    root = app.jobs.job_dir(job_id)
    return [p for p in root.rglob("*") if p.is_file()]


def live(app, job_id: str) -> list:
    return [r for r in app.provider.all_resources_ever() if job_id in r.name and r.status != "terminated"]


# ---------------------------------------------------------------- REQ-21
@pytest.mark.req("REQ-21")
@pytest.mark.docker
def test_req21_offline_container_job_returns_expected_artifact_hash(tmp_path: Path) -> None:
    require_docker()
    app = load_app(write_config(tmp_path, runtime="docker"))
    job = app.jobs.submit(example(), idempotency_key="docker")
    app.jobs.stage_input(job.job_id, "data/input.txt", INPUT)
    final = drive(app, job.job_id)
    assert final["outcome"] == "succeeded", app.jobs.events(job.job_id)
    expected = f"{INPUT_SHA}  /job/inputs/data/input.txt\n".encode()
    produced = app.jobs.output_path(job.job_id, "result/digest.txt").read_bytes()
    assert produced == expected
    manifest = app.jobs.manifest(job.job_id)
    outputs = {o["path"]: o for o in manifest["outputs"]}
    assert outputs["result/digest.txt"]["sha256"] == hashlib.sha256(expected).hexdigest()
    assert outputs["result/digest.txt"]["size"] == len(expected)
    assert manifest["inputs"] == [{"path": "data/input.txt", "sha256": INPUT_SHA, "size": len(INPUT)}]
    on_disk = json.loads((app.jobs.job_dir(job.job_id) / "manifest.json").read_text(encoding="utf-8"))
    assert on_disk["outputs"] == manifest["outputs"]
    assert live(app, job.job_id) == []


@pytest.mark.req("REQ-21")
def test_req21_runtime_refuses_unpinned_images_without_docker(tmp_path: Path) -> None:
    from cloud_gpu_controller.providers.base import WorkloadSpec
    from cloud_gpu_controller.runtime import DockerRuntime

    spec = WorkloadSpec(command=("true",), env=(), outputs=("result/out.txt",))
    for image in ("busybox", "busybox:latest", "busybox@sha256:abc", "registry/x@sha256:" + "G" * 64):
        with pytest.raises(ValueError):
            DockerRuntime(docker="definitely-not-installed-docker")(tmp_path, spec, image)


@pytest.mark.req("REQ-21")
@pytest.mark.docker
def test_req21_absent_image_is_never_pulled(tmp_path: Path) -> None:
    require_docker()
    from cloud_gpu_controller.providers.base import WorkloadSpec
    from cloud_gpu_controller.runtime import DockerRuntime

    absent = "busybox@sha256:" + "0" * 64
    (tmp_path / "inputs").mkdir()
    spec = WorkloadSpec(command=("true",), env=(), outputs=("result/out.txt",))
    code, log = DockerRuntime()(tmp_path, spec, absent)
    assert code != 0 and log
    probe = subprocess.run(["docker", "image", "inspect", absent], capture_output=True, text=True, timeout=60)
    assert probe.returncode != 0, "the runtime must not pull images"


@pytest.mark.req("REQ-21")
def test_req21_manifest_and_fetch_verify_hashes_through_api_and_cli(tmp_path: Path) -> None:
    app = load_app(write_config(tmp_path))
    job = app.jobs.submit(synthetic(outputs=["result/out.txt", "result/extra.bin"], SIM_OUTPUT_BYTES="5000"),
                          idempotency_key="fetch")
    assert drive(app, job.job_id)["outcome"] == "succeeded"
    server = app.serve()
    try:
        token = app.tokens.create("agent", role="agent", projects=["examples"])
        from cloud_gpu_controller.client import ServiceClient

        manifest = ServiceClient(server.url, token).call("GET", f"/v1/jobs/{job.job_id}/manifest")
        assert {o["path"] for o in manifest["outputs"]} == {"result/out.txt", "result/extra.bin"}
        dest = tmp_path / "fetched"
        env = {k: v for k, v in os.environ.items() if not k.startswith("CGC_")}
        env.update({"CGC_SERVER": server.url, "CGC_TOKEN": token})
        done = subprocess.run([sys.executable, "-m", "cloud_gpu_controller", "fetch", job.job_id, "--dest", str(dest)],
                              env=env, capture_output=True, text=True, timeout=120)
        assert done.returncode == 0, done.stdout + done.stderr
        for entry in manifest["outputs"]:
            data = (dest / entry["path"]).read_bytes()
            assert hashlib.sha256(data).hexdigest() == entry["sha256"] and len(data) == entry["size"]
        assert (dest / "result/extra.bin").stat().st_size == 5000
    finally:
        server.shutdown()


# ---------------------------------------------------------------- REQ-22
@pytest.mark.req("REQ-22")
def test_req22_interrupted_transfer_resumes_without_rereading(tmp_path: Path) -> None:
    app = load_app(write_config(tmp_path))
    app.provider.inject("read_fail", count=1, skip=4)  # fail on the fifth 1 KiB chunk
    job = app.jobs.submit(synthetic(SIM_OUTPUT_BYTES="10000"), idempotency_key="resume")
    final = drive(app, job.job_id)
    assert final["outcome"] == "succeeded"
    assert bytes_read(app, "result/out.txt") == 10_000
    data = app.jobs.output_path(job.job_id, "result/out.txt").read_bytes()
    entry = {o["path"]: o for o in app.jobs.manifest(job.job_id)["outputs"]}["result/out.txt"]
    assert len(data) == 10_000 and hashlib.sha256(data).hexdigest() == entry["sha256"]
    assert not [p for p in job_files(app, job.job_id) if p.name.endswith(".part")]


@pytest.mark.req("REQ-22")
def test_req22_transfer_resumes_after_controller_restart(tmp_path: Path) -> None:
    config = write_config(tmp_path)
    app = load_app(config)
    app.provider.inject("read_fail", count=1, skip=4)
    job = app.jobs.submit(synthetic(SIM_OUTPUT_BYTES="10000"), idempotency_key="restart")
    run_to(app, job.job_id, "COLLECTING")
    app.scheduler.run_once()  # interrupted after 4 KiB
    parts = [p for p in job_files(app, job.job_id) if p.name.endswith(".part")]
    assert len(parts) == 1 and parts[0].stat().st_size == 4096
    restarted = load_app(config)  # a new controller process picks up the durable offset
    assert drive(restarted, job.job_id)["outcome"] == "succeeded"
    assert bytes_read(restarted, "result/out.txt") == 10_000
    data = restarted.jobs.output_path(job.job_id, "result/out.txt").read_bytes()
    assert len(data) == 10_000


@pytest.mark.req("REQ-22")
def test_req22_corrupt_transfer_is_retried_then_fails_safely(tmp_path: Path) -> None:
    app = load_app(write_config(tmp_path / "once"))
    app.provider.inject("corrupt_read", count=1)
    job = app.jobs.submit(synthetic(SIM_OUTPUT_BYTES="3000"), idempotency_key="corrupt-once")
    assert drive(app, job.job_id)["outcome"] == "succeeded"

    app = load_app(write_config(tmp_path / "always"))
    app.provider.inject("corrupt_read", count=100_000)
    job = app.jobs.submit(synthetic(SIM_OUTPUT_BYTES="3000"), idempotency_key="corrupt-always")
    final = drive(app, job.job_id)
    assert final["outcome"] == "failed"
    assert final["missing_outputs"] == ["result/out.txt"]
    assert not app.jobs.output_path(job.job_id, "result/out.txt").exists()
    assert not [p for p in job_files(app, job.job_id) if p.name.endswith(".part")]
    assert live(app, job.job_id) == []
    assert app.budget.ledger.reservation(job.job_id).status == "settled"


@pytest.mark.req("REQ-22")
def test_req22_oversized_output_is_refused_without_reading(tmp_path: Path) -> None:
    app = load_app(write_config(tmp_path, transfer={"max_output_bytes": 5000}))
    job = app.jobs.submit(synthetic(SIM_OUTPUT_BYTES="10000"), idempotency_key="big")
    final = drive(app, job.job_id)
    assert final["outcome"] == "failed" and final["missing_outputs"] == ["result/out.txt"]
    assert bytes_read(app, "result/out.txt") == 0
    assert live(app, job.job_id) == []


@pytest.mark.req("REQ-22")
@pytest.mark.parametrize("knob", ["SIM_SYMLINK_TARGET", "SIM_SYMLINK_DIR"])
def test_req22_symlinked_outputs_never_escape(tmp_path: Path, knob: str) -> None:
    try:
        os.symlink(tmp_path, tmp_path / "probe-link", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("this account cannot create symlinks (Windows without developer mode)")
    secret_dir = tmp_path / "outside"
    secret_dir.mkdir()
    marker = f"outside-secret-{uuid.uuid4().hex}"
    (secret_dir / "out.txt").write_text(marker, encoding="utf-8")
    target = secret_dir / "out.txt" if knob == "SIM_SYMLINK_TARGET" else secret_dir
    app = load_app(write_config(tmp_path / "cfg"))
    job = app.jobs.submit(synthetic(**{knob: str(target)}), idempotency_key="link")
    final = drive(app, job.job_id)
    assert final["outcome"] == "failed" and final["missing_outputs"] == ["result/out.txt"]
    for path in job_files(app, job.job_id):
        assert marker not in path.read_text(encoding="utf-8", errors="replace")
    assert all(o["path"] != "result/out.txt" for o in app.jobs.manifest(job.job_id)["outputs"])


@pytest.mark.req("REQ-22")
def test_req22_path_traversal_rejected_everywhere(tmp_path: Path) -> None:
    from pydantic import ValidationError

    from cloud_gpu_controller.client import ServiceClient, ServiceError
    from cloud_gpu_controller.schema import JobSpec

    for field, value in (("checkpoints", {"path": "../ckpt", "interval_minutes": 5}),
                         ("outputs", [{"path": "../../etc/passwd", "required": True}]),
                         ("outputs", [{"path": "/abs/out.txt", "required": True}])):
        bad = synthetic()
        bad[field] = value
        with pytest.raises(ValidationError):
            JobSpec.model_validate(bad)

    app = load_app(write_config(tmp_path))
    data = example()
    job = app.jobs.submit(data, idempotency_key="trav")
    with pytest.raises(Exception):  # noqa: B017 - any refusal; nothing may be written
        app.jobs.stage_input(job.job_id, "../escape.txt", INPUT)
    with pytest.raises(Exception):  # noqa: B017
        app.jobs.output_path(job.job_id, "../../admin-config.json")
    assert not (tmp_path / "artifacts" / "escape.txt").exists()
    server = app.serve()
    try:
        client = ServiceClient(server.url, app.tokens.create("agent", role="agent", projects=["examples"]))
        for path in ("../escape.txt", "data/../../escape.txt", "/etc/passwd"):
            with pytest.raises(ServiceError) as err:
                client.call("PUT", f"/v1/jobs/{job.job_id}/inputs?path={path}", INPUT)
            assert err.value.status in (400, 404)
            with pytest.raises(ServiceError) as err:
                client.call("GET", f"/v1/jobs/{job.job_id}/outputs?path={path}")
            assert err.value.status in (400, 404)
        with pytest.raises(ServiceError) as err:
            client.call("GET", f"/v1/jobs/{job.job_id}/outputs?path=../../admin-config.json")
        assert err.value.status in (400, 404)
    finally:
        server.shutdown()
    assert not list(tmp_path.rglob("escape.txt"))


@pytest.mark.req("REQ-22")
def test_req22_provider_without_file_channel_is_refused_before_spending(tmp_path: Path, monkeypatch) -> None:
    from cloud_gpu_controller.budget import PolicyViolationError

    rates = tmp_path / "rates.json"
    rates.write_text((ROOT / "examples" / "runpod-storage-rates.example.json").read_text(encoding="utf-8"),
                     encoding="utf-8")
    (tmp_path / "controller.key").write_text("placeholder-controller-key", encoding="utf-8")
    if os.name == "posix":
        (tmp_path / "controller.key").chmod(0o600)
    config = write_config(tmp_path)
    data = json.loads(config.read_text(encoding="utf-8"))
    data["provider"] = {"kind": "runpod", "runpod": {"api_key_file": "controller.key", "live_enabled": True,
                                                      "storage_rates_file": "rates.json"}}
    config.write_text(json.dumps(data), encoding="utf-8")
    policy = json.loads((tmp_path / "policy.json").read_text(encoding="utf-8"))
    policy["live_mode_enabled"] = True
    (tmp_path / "policy.json").write_text(json.dumps(policy), encoding="utf-8")
    monkeypatch.setenv("CGC_ALLOW_LIVE", "1")
    app = load_app(config)
    with pytest.raises(PolicyViolationError, match="transfer"):
        app.jobs.submit(synthetic(), idempotency_key="no-channel")  # refused before any request
    assert app.jobs.list() == []


# ---------------------------------------------------------------- REQ-23
@pytest.mark.req("REQ-23")
def test_req23_collection_cannot_extend_the_deadline(tmp_path: Path) -> None:
    app = load_app(write_config(tmp_path, sim={"transfer_bytes_per_second": 100}))
    job = app.jobs.submit(synthetic(SIM_OUTPUT_BYTES="1000000"), idempotency_key="slow")  # ~10 000 s to copy
    final = drive(app, job.job_id)
    assert final["outcome"] == "deadline"
    assert final["missing_outputs"] == ["result/out.txt"]
    assert final["terminated_at"] - final["deadline_at"] <= 60
    assert not app.jobs.output_path(job.job_id, "result/out.txt").exists()
    assert not [p for p in job_files(app, job.job_id) if p.name.endswith(".part")]
    assert live(app, job.job_id) == []
    reservation = app.budget.ledger.reservation(job.job_id)
    assert reservation.status == "settled" and final["charged_micros"] <= reservation.total_micros


@pytest.mark.req("REQ-23")
@pytest.mark.req("REQ-34")
def test_req23_checkpoints_retrieved_while_running_survive_the_deadline(tmp_path: Path) -> None:
    app = load_app(write_config(tmp_path))
    job = app.jobs.submit(synthetic(checkpoints={"path": "ckpt", "interval_minutes": 5},
                                    SIM_WORKLOAD_SECONDS="100000", SIM_CHECKPOINT_SECONDS="300"),
                          idempotency_key="ckpt")
    final = drive(app, job.job_id)
    assert final["outcome"] == "deadline"
    assert final["missing_outputs"] == ["result/out.txt"]
    assert final["terminated_at"] - final["deadline_at"] <= 60
    manifest = app.jobs.manifest(job.job_id)
    assert len(manifest["checkpoints"]) >= 3
    for entry in manifest["checkpoints"]:
        assert entry["path"].startswith("ckpt/")
        data = app.jobs.output_path(job.job_id, entry["path"]).read_bytes()
        assert hashlib.sha256(data).hexdigest() == entry["sha256"] and len(data) == entry["size"]


# ---------------------------------------------------------------- REQ-24
@pytest.mark.req("REQ-24")
def test_req24_container_is_isolated_by_construction(tmp_path: Path, monkeypatch) -> None:
    from cloud_gpu_controller.providers.base import WorkloadSpec
    from cloud_gpu_controller.runtime import DockerRuntime

    monkeypatch.setenv("RUNPOD_API_KEY", f"host-secret-{uuid.uuid4().hex}")
    monkeypatch.setenv("CGC_TOKEN", f"host-token-{uuid.uuid4().hex}")
    (tmp_path / "inputs").mkdir()
    spec = WorkloadSpec(command=("sh", "-c", "true"), env=(("A", "1"), ("B", "two")), outputs=("r/o.txt",))
    args = DockerRuntime().build_args(tmp_path, spec, IMAGE)

    def pair(flag: str, value: str) -> bool:
        return any(args[i] == flag and args[i + 1] == value for i in range(len(args) - 1))

    assert args[0].endswith("docker") and "run" in args
    for flag, value in (("--network", "none"), ("--pull", "never"), ("--user", "65534:65534"),
                        ("--cap-drop", "ALL"), ("--security-opt", "no-new-privileges")):
        assert pair(flag, value), (flag, value)
    assert "--read-only" in args and "--privileged" not in args
    joined = " ".join(args)
    assert "docker.sock" not in joined and "host-secret" not in joined and "host-token" not in joined
    envs = [args[i + 1] for i in range(len(args) - 1) if args[i] in ("-e", "--env")]
    assert sorted(envs) == ["A=1", "B=two"]
    assert not any(a.startswith("--env-file") for a in args)
    volumes = [args[i + 1] for i in range(len(args) - 1) if args[i] in ("-v", "--volume")]
    assert len(volumes) == 2 and not any(a.startswith("--mount") for a in args)
    assert any(v.endswith(":/job/inputs:ro") for v in volumes)
    assert any(v.endswith(":/job/outputs:rw") for v in volumes)
    assert args[-4:] == [IMAGE, "sh", "-c", "true"]


@pytest.mark.req("REQ-24")
@pytest.mark.docker
def test_req24_workload_cannot_reach_secrets_or_admin_endpoints(tmp_path: Path, monkeypatch) -> None:
    require_docker()
    secret = f"controller-secret-{uuid.uuid4().hex}"
    monkeypatch.setenv("RUNPOD_API_KEY", secret)
    monkeypatch.setenv("CGC_ADMIN_TOKEN", secret)
    config = write_config(tmp_path, runtime="docker")
    (tmp_path / "supervisor.key").write_text(secret, encoding="utf-8")
    app = load_app(config)
    server = app.serve(host="0.0.0.0")  # noqa: S104 - deliberately reachable from the docker bridge
    try:
        from cloud_gpu_controller.client import ServiceClient

        port = int(server.url.rsplit(":", 1)[1])
        assert ServiceClient(f"http://127.0.0.1:{port}", None).call("GET", "/v1/health")["status"] == "ok"
        script = (
            "env > /job/outputs/result/env.txt; "
            f"(wget -q -T 3 -O - http://172.17.0.1:{port}/v1/admin/config; echo rc=$?) "
            "> /job/outputs/result/net.txt 2>&1; "
            f"(wget -q -T 3 -O - http://host.docker.internal:{port}/v1/health; echo rc=$?) "
            ">> /job/outputs/result/net.txt 2>&1; "
            "(touch /job/inputs/x; echo rc=$?) > /job/outputs/result/ro.txt 2>&1; "
            "(touch /x; echo rc=$?) >> /job/outputs/result/ro.txt 2>&1; "
            "id -u > /job/outputs/result/uid.txt; "
            "cat /proc/mounts > /job/outputs/result/mounts.txt"
        )
        data = example()
        data["command"] = ["sh", "-c", script]
        data["outputs"] = [{"path": f"result/{n}.txt", "required": True}
                           for n in ("env", "net", "ro", "uid", "mounts")]
        data["env"] = {"DEMO_MODE": "1"}
        job = app.jobs.submit(data, idempotency_key="isolation")
        app.jobs.stage_input(job.job_id, "data/input.txt", INPUT)
        final = drive(app, job.job_id)
        assert final["outcome"] == "succeeded", app.jobs.events(job.job_id)

        def out(name: str) -> str:
            return app.jobs.output_path(job.job_id, f"result/{name}.txt").read_text(encoding="utf-8")

        for name in ("env", "net", "ro", "uid", "mounts"):
            assert secret not in out(name)
        env_keys = {line.split("=", 1)[0] for line in out("env").splitlines() if "=" in line}
        assert "DEMO_MODE" in env_keys
        assert not {k for k in env_keys if k.startswith(("CGC_", "RUNPOD_", "AWS_", "GITHUB_", "DOCKER_"))}
        assert "rc=0" not in out("net") and "status" not in out("net")
        assert out("ro").count("rc=") == 2 and "rc=0" not in out("ro")
        assert out("uid").strip() == "65534"
        assert "docker.sock" not in out("mounts")
        inputs_mount = [line for line in out("mounts").splitlines() if " /job/inputs " in line]
        assert inputs_mount and " ro," in inputs_mount[0] + ","
    finally:
        server.shutdown()


# ---------------------------------------------------------------- REQ-33..REQ-36 (artifacts)
@pytest.mark.req("REQ-34")
def test_req34_only_declared_inputs_are_uploaded_and_hash_checked(tmp_path: Path) -> None:
    from cloud_gpu_controller.jobs import JobError

    app = load_app(write_config(tmp_path))
    data = example()
    data["env"] = {"SIM_WORKLOAD_SECONDS": "300"}
    data["outputs"] = [{"path": "result/out.txt", "required": True}]
    job = app.jobs.submit(data, idempotency_key="inputs")
    with pytest.raises(JobError):
        app.jobs.stage_input(job.job_id, "data/other.txt", INPUT)
    with pytest.raises(JobError):
        app.jobs.stage_input(job.job_id, "data/input.txt", b"tampered!!!\n")
    app.jobs.stage_input(job.job_id, "data/input.txt", INPUT)
    run_to(app, job.job_id, "COLLECTING")
    workspace = app.provider.workspace_root / app.jobs.get(job.job_id).provider_id / "inputs"
    uploaded = sorted(p.relative_to(workspace).as_posix() for p in workspace.rglob("*") if p.is_file())
    assert uploaded == ["data/input.txt"]
    assert (workspace / "data" / "input.txt").read_bytes() == INPUT
    assert drive(app, job.job_id)["outcome"] == "succeeded"


@pytest.mark.req("REQ-34")
def test_req34_outputs_and_checkpoints_retrieved_before_normal_termination(tmp_path: Path) -> None:
    app = load_app(write_config(tmp_path))
    job = app.jobs.submit(synthetic(checkpoints={"path": "ckpt", "interval_minutes": 5},
                                    SIM_WORKLOAD_SECONDS="900", SIM_CHECKPOINT_SECONDS="300"),
                          idempotency_key="normal")
    final = drive(app, job.job_id)
    assert final["outcome"] == "succeeded" and final["missing_outputs"] == []
    manifest = app.jobs.manifest(job.job_id)
    assert sorted(c["path"] for c in manifest["checkpoints"]) == ["ckpt/step-0001.bin", "ckpt/step-0002.bin",
                                                                   "ckpt/step-0003.bin"]
    assert [o["path"] for o in manifest["outputs"]] == ["result/out.txt"]
    events = app.jobs.logs(job.job_id)
    terminating = next(e for e in events if e["state"] == "TERMINATING")
    assert "missing []" in terminating["message"]


@pytest.mark.req("REQ-34")
def test_req34_model_cache_cost_is_accounted(tmp_path: Path) -> None:
    from cloud_gpu_controller.client import ServiceClient

    app = load_app(write_config(tmp_path))
    none = synthetic("no-cache")
    cached = synthetic("cache")
    cached["model_cache"] = {"download_gb": "8", "persistent": False}
    cached["resources"]["container_disk_gb"] = 20
    bigger = synthetic("cache-big")
    bigger["model_cache"] = {"download_gb": "16", "persistent": False}
    bigger["resources"]["container_disk_gb"] = 20
    e0, e1, e2 = (app.budget.estimate(s) for s in (none, cached, bigger))
    assert e0.model_cache_micros == 0
    assert 0 < e1.model_cache_micros < e2.model_cache_micros <= e2.total_micros
    assert e1.model_download_seconds == 160  # 8 GB at 400 Mbit/s

    server = app.serve()
    try:
        client = ServiceClient(server.url, app.tokens.create("agent", role="agent", projects=["examples"]))
        reported = client.call("POST", "/v1/estimate", {"spec": cached})["model_cache_usd"]
        assert Decimal(reported) * 1_000_000 == e1.model_cache_micros > 0
    finally:
        server.shutdown()
    job = app.jobs.submit(cached, idempotency_key="cache")
    drive(app, job.job_id)
    cache = app.jobs.manifest(job.job_id)["model_cache"]
    assert cache["download_gb"] == "8" and cache["persistent"] is False
    assert cache["estimated_micros"] == e1.model_cache_micros
