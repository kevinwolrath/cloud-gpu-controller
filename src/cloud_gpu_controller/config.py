"""Administrator configuration (`admin-config.json`). Never committed; see .gitignore."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, StrictBool, StrictInt

from cloud_gpu_controller.schema import StrictModel


class SimulatorConfig(StrictModel):
    state: str = "simulator.db"
    seed: StrictInt = 0
    start_time: StrictInt | None = None
    boot_seconds: Annotated[StrictInt, Field(ge=0)] = 60
    billing_delay_seconds: Annotated[StrictInt, Field(ge=0)] = 300
    consistency_seconds: Annotated[StrictInt, Field(ge=0)] = 60
    default_workload_seconds: Annotated[StrictInt, Field(gt=0)] = 120
    runtime: Literal["synthetic", "docker"] = "synthetic"
    transfer_bytes_per_second: Annotated[StrictInt, Field(ge=0)] = 0  # 0: transfers take no virtual time
    # Virtual seconds per real second. 0: virtual time moves only when advanced (tests).
    # Any running application (cgc serve) needs a positive value, or jobs never progress.
    time_scale: Annotated[StrictInt, Field(ge=0, le=86400)] = 0
    docker_memory: Annotated[str, Field(pattern=r"^[0-9]+[kmg]$")] = "1g"
    docker_cpus: Annotated[str, Field(pattern=r"^[0-9]+(\.[0-9]+)?$")] = "1"
    docker_pids_limit: Annotated[StrictInt, Field(gt=0, le=65536)] = 256
    docker_timeout_seconds: Annotated[StrictInt, Field(gt=0)] = 3600


class RunPodConfig(StrictModel):
    api_key_file: str | None = None
    supervisor_api_key_file: str | None = None
    live_enabled: StrictBool = False
    base_url: str = "https://api.runpod.io"
    storage_rates_file: str | None = None
    cloud: Literal["SECURE", "COMMUNITY"] = "SECURE"
    data_center_id: str | None = None
    billing_settle_seconds: Annotated[StrictInt, Field(ge=0)] = 3600
    # Workload channel (pod agent behind RunPod's HTTP proxy). Without a channel secret,
    # RunPod jobs are refused at submission. The secret file is administrator-only.
    channel_secret_file: str | None = None
    agent_python: Annotated[str, Field(min_length=1, max_length=4096)] = "python3"
    agent_port: Annotated[StrictInt, Field(ge=1024, le=65535)] = 8000


class ProviderConfig(StrictModel):
    kind: Literal["simulator", "runpod"] = "simulator"
    simulator: SimulatorConfig = SimulatorConfig()
    runpod: RunPodConfig = RunPodConfig()


class ServiceConfig(StrictModel):
    host: str = "127.0.0.1"
    port: Annotated[StrictInt, Field(ge=0, le=65535)] = 8765


class SupervisorConfig(StrictModel):
    poll_seconds: Annotated[float, Field(gt=0, le=300)] = 5.0
    lease_seconds: Annotated[StrictInt, Field(gt=0, le=3600)] = 30
    termination_retry_limit: Annotated[StrictInt, Field(gt=0)] = 5
    orphan_grace_seconds: Annotated[StrictInt, Field(ge=0)] = 300


class SchedulerConfig(StrictModel):
    poll_seconds: Annotated[float, Field(gt=0, le=300)] = 5.0
    max_create_attempts: Annotated[StrictInt, Field(ge=1, le=5)] = 2
    teardown_grace_seconds: Annotated[StrictInt, Field(ge=0)] = 300
    termination_alert_after: Annotated[StrictInt, Field(ge=1)] = 3
    # From the provisioning request until the workload has started (instance boot, image
    # pull, agent start, input upload). Always capped by the job's own deadline.
    startup_timeout_seconds: Annotated[StrictInt, Field(gt=0, le=86400)] = 600


class TransferConfig(StrictModel):
    chunk_bytes: Annotated[StrictInt, Field(gt=0, le=64 * 1024 * 1024)] = 1024 * 1024
    max_output_bytes: Annotated[StrictInt, Field(gt=0)] = 1024 ** 3
    max_total_output_bytes: Annotated[StrictInt, Field(gt=0)] = 8 * 1024 ** 3
    max_files: Annotated[StrictInt, Field(gt=0, le=100_000)] = 1000
    max_attempts: Annotated[StrictInt, Field(ge=1, le=10)] = 2


class WatchdogConfig(StrictModel):
    """Independent watchdog (see docs/operations.md).

    On the controller host: ``url`` and ``token_file`` of the watchdog; with ``required``,
    nothing is provisioned unless the watchdog has durably registered the job's deadline.
    On the watchdog host: ``listen_host``/``listen_port`` and the same ``token_file``."""

    url: str | None = None
    token_file: str | None = None
    required: StrictBool = False
    timeout_seconds: Annotated[float, Field(gt=0, le=60)] = 10.0
    listen_host: str = "127.0.0.1"
    listen_port: Annotated[StrictInt, Field(ge=0, le=65535)] = 8766
    release_grace_seconds: Annotated[StrictInt, Field(ge=0)] = 600


class AlertConfig(StrictModel):
    file: str = "alerts.jsonl"


class ControllerConfig(StrictModel):
    schema_version: Literal[1]
    install_id: Annotated[str, Field(pattern=r"^[a-z0-9]{6,16}$")]
    database: str
    policy: str
    artifacts_dir: str = "artifacts"
    provider: ProviderConfig = ProviderConfig()
    scheduler: SchedulerConfig = SchedulerConfig()
    service: ServiceConfig = ServiceConfig()
    supervisor: SupervisorConfig = SupervisorConfig()
    transfer: TransferConfig = TransferConfig()
    alerts: AlertConfig = AlertConfig()
    watchdog: WatchdogConfig = WatchdogConfig()


def resolve(base: Path, value: str) -> Path:
    path = Path(value)
    return path if path.is_absolute() else (base / path)


def load_config(path: str | Path) -> tuple[ControllerConfig, Path]:
    path = Path(path).resolve()
    config = ControllerConfig.model_validate(json.loads(path.read_text(encoding="utf-8")))
    return config, path.parent
