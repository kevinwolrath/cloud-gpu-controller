"""Record the SHA-256 of frozen acceptance test files.

Append-only: a file that is already frozen can never be re-frozen with a different hash.
tests/test_frozen_acceptance.py fails if any frozen file changes, so weakening an
acceptance assertion is caught by the test suite itself.

Usage: python scripts/freeze_acceptance.py tests/acceptance/test_issueN_*.py

A frozen file may only change through an *amendment* that does not weaken any assertion
(for example, a defect in test code that makes a test impossible to run). Every
amendment is appended to tests/acceptance/AMENDMENTS.md with both hashes and the reason:

    python scripts/freeze_acceptance.py --amend "reason" tests/acceptance/test_issueN_x.py
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "tests" / "acceptance" / "FROZEN.json"
AMENDMENTS = ROOT / "tests" / "acceptance" / "AMENDMENTS.md"


def digest(path: Path) -> str:
    # Normalise line endings so a Windows checkout with autocrlf hashes the same.
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def main(argv: list[str]) -> int:
    reason = None
    if argv[:1] == ["--amend"]:
        reason, argv = argv[1], argv[2:]
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8")) if MANIFEST.exists() else {}
    for arg in argv:
        path = (ROOT / arg).resolve() if not Path(arg).is_absolute() else Path(arg)
        rel = path.relative_to(ROOT).as_posix()
        new = digest(path)
        old = manifest.get(rel)
        if old is not None and old != new:
            if reason is None:
                print(f"refusing to re-freeze {rel}: frozen assertions may not change", file=sys.stderr)
                return 1
            with open(AMENDMENTS, "a", encoding="utf-8") as fh:
                fh.write(f"| {rel} | `{old[:12]}` | `{new[:12]}` | {reason} |\n")
        manifest[rel] = new
        print(f"frozen {rel} {new}")
    MANIFEST.write_text(json.dumps(dict(sorted(manifest.items())), indent=2) + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
