"""Frozen acceptance tests for issue #1 (REQ-01..REQ-04). Do not weaken."""

from __future__ import annotations

import json
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------- REQ-01
@pytest.mark.req("REQ-01")
def test_req01_cli_help_runs_as_module() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "cloud_gpu_controller", "--help"],
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert result.returncode == 0, result.stderr
    for command in ("validate", "secrets"):
        assert command in result.stdout


@pytest.mark.req("REQ-01")
def test_req01_console_script_installed_and_runs() -> None:
    exe = shutil.which("cgc", path=str(Path(sys.executable).parent))
    assert exe is not None, "console script 'cgc' is not installed next to the interpreter"
    result = subprocess.run([exe, "--help"], capture_output=True, text=True, timeout=60, check=False)
    assert result.returncode == 0, result.stderr


@pytest.mark.req("REQ-01")
def test_req01_ci_covers_windows_and_linux_clean_install() -> None:
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "windows-latest" in workflow and "ubuntu-latest" in workflow
    assert "pip install" in workflow and "cgc --help" in workflow
    assert '"3.12"' in workflow or "'3.12'" in workflow


# ---------------------------------------------------------------- REQ-02
def _example() -> dict:
    return json.loads((ROOT / "examples" / "job.example.json").read_text(encoding="utf-8"))


@pytest.mark.req("REQ-02")
def test_req02_valid_example_round_trips() -> None:
    from cloud_gpu_controller.schema import JobSpec

    raw = _example()
    spec = JobSpec.model_validate(raw)
    again = JobSpec.model_validate_json(spec.model_dump_json())
    assert again == spec
    assert json.loads(spec.canonical_json()) == json.loads(again.canonical_json())
    assert spec.canonical_json() == again.canonical_json()


@pytest.mark.req("REQ-02")
@pytest.mark.parametrize(
    "mutate",
    [
        lambda d: d.update({"surprise": 1}),
        lambda d: d["resources"].update({"gpu_flavour": "x"}),
        lambda d: d["limits"].update({"unbounded": True}),
        lambda d: d["outputs"][0].update({"mode": "0777"}),
    ],
    ids=["top", "resources", "limits", "outputs"],
)
def test_req02_unknown_fields_rejected(mutate) -> None:  # type: ignore[no-untyped-def]
    from pydantic import ValidationError

    from cloud_gpu_controller.schema import JobSpec

    data = _example()
    mutate(data)
    with pytest.raises(ValidationError):
        JobSpec.model_validate(data)


@pytest.mark.req("REQ-02")
@pytest.mark.parametrize(
    "bad_path",
    ["../escape", "a/../../b", "/etc/passwd", "C:\\Windows\\x", "C:/x", "a\\b", "", ".", "a/./b",
     "a\x00b", "~/.ssh/id_rsa", "a//b", "trailing/", "..", "//server/share"],
)
def test_req02_invalid_paths_rejected(bad_path: str) -> None:
    from pydantic import ValidationError

    from cloud_gpu_controller.schema import JobSpec

    data = _example()
    data["outputs"][0]["path"] = bad_path
    with pytest.raises(ValidationError):
        JobSpec.model_validate(data)
    data = _example()
    data["inputs"][0]["path"] = bad_path
    with pytest.raises(ValidationError):
        JobSpec.model_validate(data)


@pytest.mark.req("REQ-02")
@pytest.mark.parametrize(
    ("section", "key", "value"),
    [
        ("limits", "max_runtime_minutes", 0),
        ("limits", "max_runtime_minutes", -5),
        ("limits", "max_total_usd", "0"),
        ("limits", "max_total_usd", "-1.00"),
        ("limits", "max_hourly_rate_usd", "0.00"),
        ("resources", "gpu_count", 0),
        ("resources", "container_disk_gb", 0),
        ("resources", "container_disk_gb", -1),
    ],
)
def test_req02_nonpositive_limits_rejected(section: str, key: str, value: object) -> None:
    from pydantic import ValidationError

    from cloud_gpu_controller.schema import JobSpec

    data = _example()
    data[section][key] = value
    with pytest.raises(ValidationError):
        JobSpec.model_validate(data)


@pytest.mark.req("REQ-02")
@pytest.mark.parametrize("version", [0, 2, 99, "1", 1.5, None])
def test_req02_unsupported_versions_rejected(version: object) -> None:
    from pydantic import ValidationError

    from cloud_gpu_controller.schema import JobSpec

    data = _example()
    data["schema_version"] = version
    with pytest.raises(ValidationError):
        JobSpec.model_validate(data)


@pytest.mark.req("REQ-02")
def test_req02_cli_validate_accepts_and_rejects(tmp_path: Path) -> None:
    good = subprocess.run(
        [sys.executable, "-m", "cloud_gpu_controller", "validate", str(ROOT / "examples" / "job.example.json")],
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert good.returncode == 0, good.stderr + good.stdout
    data = _example()
    data["outputs"][0]["path"] = "../../etc/shadow"
    bad_file = tmp_path / "bad.json"
    bad_file.write_text(json.dumps(data), encoding="utf-8")
    bad = subprocess.run(
        [sys.executable, "-m", "cloud_gpu_controller", "validate", str(bad_file)],
        capture_output=True, text=True, timeout=60, check=False,
    )
    assert bad.returncode != 0


# ---------------------------------------------------------------- REQ-03
HANDOVER = ["AGENTS.md", "CURRENT_STATE.md", "TECHNIQUE.md", "NEXT_TASK.md", "checkpoints/CURRENT.json"]
LINK = re.compile(r"\[[^\]]*\]\(([^)\s]+)\)")


@pytest.mark.req("REQ-03")
def test_req03_handover_files_exist_and_links_resolve() -> None:
    for name in HANDOVER:
        assert (ROOT / name).is_file(), name
    for name in [n for n in HANDOVER if n.endswith(".md")] + ["README.md", "SECURITY.md"]:
        text = (ROOT / name).read_text(encoding="utf-8")
        for target in LINK.findall(text):
            if re.match(r"^[a-z]+://", target) or target.startswith("#") or target.startswith("mailto:"):
                continue
            path = target.split("#", 1)[0]
            assert (ROOT / name).parent.joinpath(path).exists(), f"{name}: broken link {target}"


@pytest.mark.req("REQ-03")
def test_req03_checkpoint_is_machine_readable() -> None:
    data = json.loads((ROOT / "checkpoints" / "CURRENT.json").read_text(encoding="utf-8"))
    for key in ("schema_version", "updated_at", "completed_issues", "current_issue", "next_task",
                "test_command", "handover_files"):
        assert key in data, key
    for name in data["handover_files"]:
        assert (ROOT / name).exists(), name
    assert set(HANDOVER) <= set(data["handover_files"])


@pytest.mark.req("REQ-03")
def test_req03_tests_run_offline(network_blocked_error: type[Exception]) -> None:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        with pytest.raises(network_blocked_error):
            sock.connect(("203.0.113.10", 443))
    finally:
        sock.close()
    with pytest.raises(network_blocked_error):
        socket.getaddrinfo("example.com", 443)


@pytest.mark.req("REQ-03")
def test_req03_ci_workflow_is_offline_and_unprivileged() -> None:
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "pytest" in workflow and "ruff" in workflow
    assert "secrets." not in workflow, "CI must not consume repository secrets"
    assert "CGC_ALLOW_LIVE" not in workflow


# ---------------------------------------------------------------- REQ-04
def _fake(prefix: str, body: str) -> str:
    # Built at runtime so that this file itself holds no credential-shaped literal.
    return prefix + body


FAKE_CREDENTIALS = {
    "aws": "aws_access_key_id = " + _fake("AKIA", "Q7ZK3MB2XWN4PL5R"),
    "github": "token: " + _fake("ghp_", "8fK2mQ9xLp4Rt7Vw1Zc3Bn6Hj0Dy5Gs2Ae4U"),
    "runpod": "RUNPOD_API_KEY=" + _fake("rpa_", "K8J2M4N6Q8R1T3V5X7Z9B2D4F6H8J0L2N4P6R8T1"),
    "private_key": _fake("-----BEGIN ", "RSA PRIVATE KEY-----") + "\nMIIEow\n",
    "generic": 'api_key = "' + _fake("x9Fq2", "Lm8Rv4Tz7Wb1Nc6Yd3Hk5Js0Pg") + '"',
}


@pytest.mark.req("REQ-04")
@pytest.mark.parametrize("kind", sorted(FAKE_CREDENTIALS))
def test_req04_scanner_rejects_realistic_credentials(kind: str) -> None:
    from cloud_gpu_controller.secretscan import scan_text

    findings = scan_text(FAKE_CREDENTIALS[kind], source="sample")
    assert findings, kind
    rendered = " ".join(str(f) for f in findings)
    assert FAKE_CREDENTIALS[kind].split()[-1].strip('"') not in rendered, "findings must redact the secret"


@pytest.mark.req("REQ-04")
def test_req04_scanner_accepts_placeholders() -> None:
    from cloud_gpu_controller.secretscan import scan_text

    text = "\n".join([
        "RUNPOD_API_KEY=<set-in-admin-secret-file>",
        'api_key = "${RUNPOD_API_KEY}"',
        "token: REDACTED",
        "sha256: 9f86d081884c7d659a2feaa0c55ad015a3bf4f1b2b0b822cd15d6c15b0f00a08",
    ])
    assert scan_text(text, source="placeholders") == []


@pytest.mark.req("REQ-04")
def test_req04_cli_scan_fails_on_secret_and_passes_clean(tmp_path: Path) -> None:
    dirty = tmp_path / "dirty.env"
    dirty.write_text(FAKE_CREDENTIALS["runpod"] + "\n", encoding="utf-8")
    clean = tmp_path / "clean.txt"
    clean.write_text("nothing to see\n", encoding="utf-8")
    bad = subprocess.run([sys.executable, "-m", "cloud_gpu_controller", "secrets", "scan", str(dirty)],
                         capture_output=True, text=True, timeout=60, check=False)
    assert bad.returncode == 1, bad.stdout + bad.stderr
    assert "rpa_K8J2" not in bad.stdout + bad.stderr
    ok = subprocess.run([sys.executable, "-m", "cloud_gpu_controller", "secrets", "scan", str(clean)],
                        capture_output=True, text=True, timeout=60, check=False)
    assert ok.returncode == 0, ok.stdout + ok.stderr


@pytest.mark.req("REQ-04")
def test_req04_repository_contains_no_secrets() -> None:
    from cloud_gpu_controller.secretscan import scan_repository

    findings = scan_repository(ROOT)
    assert findings == [], [str(f) for f in findings]
