"""Shared helpers for unit and integration tests (not frozen; acceptance tests do not use them)."""

from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
START = 1_800_000_000


def example_spec(name: str = "unit-job", **env: str) -> dict:
    data = json.loads((ROOT / "examples" / "job.example.json").read_text(encoding="utf-8"))
    data["name"] = name
    data["env"] = {"SIM_WORKLOAD_SECONDS": "300", **env}
    return data


def write_config(base: Path, *, seed: int = 7, policy_changes: dict | None = None, **sim: object) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    policy = json.loads((ROOT / "examples" / "policy.example.json").read_text(encoding="utf-8"))
    policy.update(policy_changes or {})
    (base / "policy.json").write_text(json.dumps(policy), encoding="utf-8")
    if os.name == "posix":
        (base / "policy.json").chmod(0o600)
    config = {
        "schema_version": 1, "install_id": "unit0001", "database": "controller.db", "policy": "policy.json",
        "artifacts_dir": "artifacts",
        "provider": {"kind": "simulator", "simulator": {"state": "sim.db", "seed": seed, "start_time": START, **sim}},
        "service": {"host": "127.0.0.1", "port": 0},
        "supervisor": {"poll_seconds": 0.05, "lease_seconds": 5},
    }
    path = base / "admin-config.json"
    path.write_text(json.dumps(config), encoding="utf-8")
    return path


def drive(app, job_id: str, *, advance: int = 30, max_iter: int = 400) -> dict:  # type: ignore[no-untyped-def]
    from cloud_gpu_controller.lifecycle import FINAL_STATES

    for _ in range(max_iter):
        app.scheduler.run_once()
        job = app.jobs.get(job_id)
        if job.state in FINAL_STATES:
            return job.as_dict()
        app.provider.clock.advance(advance)
    raise AssertionError(f"job did not finish: {app.jobs.get(job_id).as_dict()}")
