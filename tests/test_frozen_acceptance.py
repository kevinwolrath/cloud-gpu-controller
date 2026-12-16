"""Guard: frozen acceptance test files must not change after they are frozen."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_frozen_acceptance_files_unchanged() -> None:
    manifest = json.loads((ROOT / "tests" / "acceptance" / "FROZEN.json").read_text(encoding="utf-8"))
    assert manifest, "no acceptance tests frozen"
    for rel, expected in manifest.items():
        actual = hashlib.sha256((ROOT / rel).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
        assert actual == expected, f"{rel} changed after it was frozen"
