"""Unit tests for the scaled simulator clock and idempotent input staging (issue #10)."""

from __future__ import annotations

import pytest

from cloud_gpu_controller.clock import VirtualClock


class Wall:
    def __init__(self) -> None:
        self.t = 1000.0

    def __call__(self) -> float:
        return self.t


def test_manual_clock_is_unchanged_by_default(tmp_path) -> None:
    clock = VirtualClock(tmp_path / "c.db", start=100)
    assert clock.now() == 100 and clock.time_scale == 0
    assert clock.advance(5) == 105


def test_scaled_clock_runs_and_is_shared_between_instances(tmp_path) -> None:
    wall = Wall()
    a = VirtualClock(tmp_path / "c.db", start=100, time_scale=60, wall=wall)
    b = VirtualClock(tmp_path / "c.db", wall=wall)  # another process: no scale given, reads the stored one
    wall.t += 2.5
    assert a.now() == b.now() == 250
    assert a.advance(10) == 260
    wall.t += 1
    assert b.now() == 320


def test_reopening_with_the_same_scale_does_not_jump(tmp_path) -> None:
    wall = Wall()
    VirtualClock(tmp_path / "c.db", start=0, time_scale=10, wall=wall)
    wall.t += 3
    again = VirtualClock(tmp_path / "c.db", start=999, time_scale=10, wall=wall)
    assert again.now() == 30


def test_switching_to_manual_freezes_time_where_it_was(tmp_path) -> None:
    wall = Wall()
    VirtualClock(tmp_path / "c.db", start=0, time_scale=10, wall=wall)
    wall.t += 4
    manual = VirtualClock(tmp_path / "c.db", time_scale=0, wall=wall)
    wall.t += 100
    assert manual.now() == 40 and manual.time_scale == 0


def test_scaled_clock_never_goes_backwards(tmp_path) -> None:
    wall = Wall()
    clock = VirtualClock(tmp_path / "c.db", start=0, time_scale=10, wall=wall)
    wall.t += 1
    with pytest.raises(ValueError):
        clock.set(5)
    with pytest.raises(ValueError):
        VirtualClock(tmp_path / "other.db", time_scale=-1)


def test_restaging_an_identical_input_after_provisioning_is_accepted(tmp_path) -> None:
    from cloud_gpu_controller.app import ControllerApp
    from cloud_gpu_controller.jobs import JobError
    from tests.unit.helpers import example_spec, write_config

    app = ControllerApp.from_config_file(write_config(tmp_path / "admin"))
    job = app.jobs.submit(example_spec(), idempotency_key="k")
    app.jobs.stage_input(job.job_id, "data/input.txt", b"hello world\n")
    with app.db.transaction() as conn:
        conn.execute("UPDATE jobs SET state = 'PROVISIONING' WHERE job_id = ?", (job.job_id,))
    app.jobs.stage_input(job.job_id, "data/input.txt", b"hello world\n")  # a retried upload: no error
    with app.db.transaction() as conn:
        conn.execute("DELETE FROM job_inputs WHERE job_id = ?", (job.job_id,))
    with pytest.raises(JobError, match="before provisioning"):
        app.jobs.stage_input(job.job_id, "data/input.txt", b"hello world\n")
