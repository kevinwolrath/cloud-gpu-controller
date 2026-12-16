"""Write requirement-mapped evidence for an issue to evidence/issue-<N>/.

Runs the full test suite with -rA, then extracts per-requirement results from the
`req` markers. Usage: python scripts/evidence.py <issue-number> [<base-commit>]
"""

from __future__ import annotations

import json
import platform
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main(argv: list[str]) -> int:
    issue = int(argv[0])
    base = argv[1] if len(argv) > 1 else None
    out = ROOT / "evidence" / f"issue-{issue}"
    out.mkdir(parents=True, exist_ok=True)
    report = out / "junit.xml"
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-rA", "-p", "no:cacheprovider", f"--junitxml={report}"],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )
    (out / "pytest.log").write_text(proc.stdout + proc.stderr, encoding="utf-8")

    collect = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider",
         "-m", "req", "tests/acceptance"],
        cwd=ROOT, capture_output=True, text=True, check=False,
    )
    del collect
    results: dict[str, str] = {}
    for line in proc.stdout.splitlines():
        m = re.match(r"^(PASSED|FAILED|SKIPPED|ERROR|XFAIL|XPASS)\s+(\S+)", line)
        if m:
            results[m.group(2)] = m.group(1)
    reqs: dict[str, list[dict[str, str]]] = {}
    marker = re.compile(r"@pytest\.mark\.req\(\"(REQ-\d+)\"\)")
    for test_file in sorted((ROOT / "tests" / "acceptance").glob("test_*.py")):
        current: list[str] = []
        for line in test_file.read_text(encoding="utf-8").splitlines():
            m = marker.search(line)
            if m:
                current.append(m.group(1))
                continue
            d = re.match(r"^(?:async )?def (test_\w+)", line)
            if d and current:
                name = d.group(1)
                rel = test_file.relative_to(ROOT).as_posix()
                outcomes = {k: v for k, v in results.items() if k.split("[")[0] == f"{rel}::{name}"}
                status = ("PASSED" if outcomes and all(v == "PASSED" for v in outcomes.values())
                          else ",".join(sorted(set(outcomes.values()))) or "NOT RUN")
                for req in current:
                    reqs.setdefault(req, []).append({"test": f"{rel}::{name}", "status": status,
                                                     "cases": str(len(outcomes))})
                current = []
            elif line.strip() and not line.startswith(("@", " ", "#")):
                current = []
    summary = proc.stdout.strip().splitlines()[-1] if proc.stdout.strip() else ""
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    data = {
        "issue": issue,
        "generated_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "commit_tested": head,
        "python": platform.python_version(),
        "platform": platform.platform(),
        "pytest_exit_code": proc.returncode,
        "pytest_summary": summary,
        "requirements": dict(sorted(reqs.items(), key=lambda kv: int(kv[0].split("-")[1]))),
    }
    (out / "requirements.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    lines = [f"# Evidence for issue #{issue}", "", f"- Commit tested: `{head}`",
             f"- Python {data['python']} on {data['platform']}", f"- pytest: `{summary}` (exit {proc.returncode})", "",
             "| Requirement | Test | Cases | Result |", "|---|---|---|---|"]
    for req, tests in data["requirements"].items():
        for t in tests:
            lines.append(f"| {req} | `{t['test']}` | {t['cases']} | {t['status']} |")
    if base:
        diff = subprocess.run(["git", "diff", "--stat", f"{base}..HEAD"], cwd=ROOT,
                              capture_output=True, text=True).stdout
        (out / "diffstat.txt").write_text(diff, encoding="utf-8")
        lines += ["", f"Diffstat from `{base}`: see [diffstat.txt](diffstat.txt)."]
    (out / "README.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print("\n".join(lines))
    return proc.returncode


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
