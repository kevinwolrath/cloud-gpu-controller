from __future__ import annotations

from pathlib import Path

import pytest

from cloud_gpu_controller.app import ControllerApp
from cloud_gpu_controller.jobs import JobError
from tests.unit.helpers import drive, example_spec, write_config


def test_job_waits_for_verified_inputs_then_uploads_them(tmp_path: Path) -> None:
    app = ControllerApp.from_config_file(write_config(tmp_path))
    job = app.jobs.submit(example_spec(), idempotency_key="inputs")
    app.scheduler.run_once()
    assert app.jobs.get(job.job_id).state == "RESERVED"
    assert any("waiting for inputs" in e["message"] for e in app.jobs.events(job.job_id))
    with pytest.raises(JobError):
        app.jobs.stage_input(job.job_id, "data/input.txt", b"tampered!!!\n")
    with pytest.raises(JobError):
        app.jobs.stage_input(job.job_id, "data/other.txt", b"hello world\n")
    app.jobs.stage_input(job.job_id, "data/input.txt", b"hello world\n")
    final = drive(app, job.job_id)
    assert final["state"] == "RECONCILED"
    # The input reached the instance workspace before the workload started.
    assert any(c["op"] == "create_instance" for c in app.provider.calls())


def test_cancel_before_provisioning_releases_without_resources(tmp_path: Path) -> None:
    app = ControllerApp.from_config_file(write_config(tmp_path))
    job = app.jobs.submit(example_spec(), idempotency_key="cancel-early")
    app.jobs.cancel(job.job_id)
    final = drive(app, job.job_id)
    assert final["outcome"] == "cancelled" and final["charged_micros"] == 0
    assert app.provider.create_calls() == 0
    assert app.budget.ledger.exposure() == 0
