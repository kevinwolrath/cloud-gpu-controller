"""Unit tests for issue #9 details not pinned by the frozen acceptance tests."""

from __future__ import annotations

import hashlib
import json
import os
import sys

import pytest
from typer.testing import CliRunner

from tests.unit.helpers import ROOT, example_spec, write_config


def test_scanner_ignores_low_entropy_fixture_keys_but_flags_random_ones() -> None:
    from cloud_gpu_controller.secretscan import scan_text

    filler = "rpa_" + "FIXTURE" + "0" * 33
    random_like = "rpa_" + "Zq8Lr2Vt6Xn1Bw5Hc9Jm3Kp7Fd4Gs0Ty2Ue6Ia8"
    assert scan_text(f"KEY = '{filler}'") == []
    assert [f.rule for f in scan_text(f"KEY = '{random_like}'")] == ["runpod-api-key"]


@pytest.mark.parametrize("name", ["CGC_INPUTS", "CGC_OUTPUTS", "CGC_WORK", "CGC_ALLOW_LIVE", "CGC_AGENT_TOKEN",
                                  "RUNPOD_API_KEY"])
def test_controller_owned_environment_names_are_reserved(name: str) -> None:
    from pydantic import ValidationError

    from cloud_gpu_controller.schema import JobSpec

    with pytest.raises(ValidationError, match="reserved"):
        JobSpec.model_validate(example_spec(**{name: "1"}))


def test_workload_may_define_its_own_cgc_variables() -> None:
    from cloud_gpu_controller.schema import JobSpec

    assert JobSpec.model_validate(example_spec(CGC_BENCH_N="48")).env["CGC_BENCH_N"] == "48"


def test_comfyui_example_inputs_match_the_shipped_files() -> None:
    spec = json.loads((ROOT / "examples" / "jobs" / "comfyui.example.json").read_text(encoding="utf-8"))
    files = {"runner/comfyui_run.py": "examples/workloads/comfyui_run.py",
             "workflow.json": "examples/jobs/comfyui-workflow.example.json"}
    for item in spec["inputs"]:
        data = (ROOT / files[item["path"]]).read_bytes()
        assert item["sha256"] == hashlib.sha256(data).hexdigest(), item["path"]
        assert item["size_bytes"] == len(data)


def test_live_benchmark_input_matches_the_shipped_script() -> None:
    spec = json.loads((ROOT / "examples" / "live-benchmark" / "job.json").read_text(encoding="utf-8"))
    data = (ROOT / "examples" / "workloads" / "cuda_matmul_benchmark.py").read_bytes()
    assert spec["inputs"] == [{"path": "cuda_matmul_benchmark.py", "sha256": hashlib.sha256(data).hexdigest(),
                               "size_bytes": len(data)}]


def test_cuda_benchmark_refuses_cpu_unless_allowed(tmp_path) -> None:
    import subprocess

    script = ROOT / "examples" / "workloads" / "cuda_matmul_benchmark.py"
    env = {k: v for k, v in os.environ.items() if k != "CGC_BENCH_ALLOW_CPU"}
    env["CGC_OUTPUTS"] = str(tmp_path)
    proc = subprocess.run([sys.executable, str(script), "--n", "8"], env=env, capture_output=True, timeout=60)
    assert proc.returncode == 3
    assert not (tmp_path / "result.json").exists()


def test_cli_gen_secret_and_backup(tmp_path) -> None:
    from cloud_gpu_controller.cli import app

    runner = CliRunner()
    secret = tmp_path / "s" / "watchdog.token"
    assert runner.invoke(app, ["admin", "gen-secret", str(secret)]).exit_code == 0
    value = secret.read_text()
    assert len(value) == 64
    if os.name == "posix":
        assert secret.stat().st_mode & 0o077 == 0
    assert runner.invoke(app, ["admin", "gen-secret", str(secret)]).exit_code == 2
    assert secret.read_text() == value

    config = write_config(tmp_path / "host")
    backup = tmp_path / "backup.db"
    result = runner.invoke(app, ["admin", "backup", "--config", str(config), str(backup)])
    assert result.exit_code == 0, result.output
    import sqlite3

    with sqlite3.connect(backup) as conn:
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
        assert conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0


def test_cli_watchdog_status_and_emergency_stop(tmp_path) -> None:
    from cloud_gpu_controller.cli import app

    runner = CliRunner()
    config = write_config(tmp_path / "wd")
    status = runner.invoke(app, ["watchdog", "status", "--config", str(config)])
    assert status.exit_code == 0 and json.loads(status.output)["emergency_stop"] is None
    stop = runner.invoke(app, ["watchdog", "emergency-stop", "--config", str(config), "--reason", "drill"])
    assert stop.exit_code == 0
    assert json.loads(runner.invoke(app, ["watchdog", "status", "--config", str(config)]).output)["emergency_stop"]
    assert runner.invoke(app, ["watchdog", "emergency-clear", "--config", str(config)]).exit_code == 0


def test_pod_agent_and_bootstrap_are_python38_syntax() -> None:
    import ast

    from cloud_gpu_controller.providers.runpod_channel import BOOTSTRAP, agent_source

    ast.parse(agent_source(), feature_version=(3, 8))
    ast.parse(BOOTSTRAP, feature_version=(3, 8))
