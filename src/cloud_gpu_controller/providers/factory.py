"""Build the configured provider. Live (billable) providers are refused unless every
administrator safeguard is switched on (see :func:`live_mode_allowed`)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from cloud_gpu_controller.config import ControllerConfig, resolve
from cloud_gpu_controller.policy import PolicyStore
from cloud_gpu_controller.providers.base import LiveModeDisabledError, Provider

LIVE_ENV = "CGC_ALLOW_LIVE"


def live_mode_allowed(config: ControllerConfig, policy_store: PolicyStore) -> tuple[bool, str]:
    """Live mode needs all three: admin config, admin policy and a process-level opt-in."""
    if not config.provider.runpod.live_enabled:
        return False, "provider.runpod.live_enabled is false in the administrator config"
    if not policy_store.load().live_mode_enabled:
        return False, "live_mode_enabled is false in the policy"
    if os.environ.get(LIVE_ENV) != "1":
        return False, f"environment variable {LIVE_ENV}=1 is not set for this process"
    return True, "live mode enabled"


def build_provider(config: ControllerConfig, base_dir: Path, policy_store: PolicyStore, *,
                   role: str = "controller", **overrides: Any) -> Provider:
    kind = config.provider.kind
    if kind == "simulator":
        from cloud_gpu_controller.providers.simulator import SimulatorProvider

        sim = config.provider.simulator
        runtime = overrides.pop("runtime", None)
        if runtime is None and sim.runtime == "docker":
            from cloud_gpu_controller.runtime import DockerRuntime

            runtime = DockerRuntime(memory=sim.docker_memory, cpus=sim.docker_cpus, pids_limit=sim.docker_pids_limit,
                                    timeout_seconds=sim.docker_timeout_seconds)
        return SimulatorProvider(
            resolve(base_dir, sim.state), seed=sim.seed, start_time=sim.start_time, boot_seconds=sim.boot_seconds,
            billing_delay_seconds=sim.billing_delay_seconds, consistency_seconds=sim.consistency_seconds,
            default_workload_seconds=sim.default_workload_seconds, runtime=runtime,
            transfer_bytes_per_second=sim.transfer_bytes_per_second, time_scale=sim.time_scale,
            role="supervisor" if role == "supervisor" else "controller", **overrides,
        )
    if kind == "runpod":
        allowed, reason = live_mode_allowed(config, policy_store)
        if not allowed:
            raise LiveModeDisabledError(f"RunPod provider refused: {reason}")
        from cloud_gpu_controller.providers.runpod import build_runpod_provider

        return build_runpod_provider(config, base_dir, role=role, **overrides)
    raise ValueError(f"unknown provider kind {kind!r}")
