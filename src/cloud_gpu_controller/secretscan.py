"""Secret scanner for the repository and arbitrary files.

Findings never include the secret itself, only its rule, location and length.
"""

from __future__ import annotations

import math
import re
import subprocess
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

RULES: list[tuple[str, re.Pattern[str]]] = [
    ("aws-access-key-id", re.compile(r"\b((?:AKIA|ASIA)[0-9A-Z]{16})\b")),
    ("github-token", re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{36,})\b")),
    ("github-fine-grained-token", re.compile(r"\b(github_pat_[A-Za-z0-9_]{50,})\b")),
    ("runpod-api-key", re.compile(r"\b(rpa_[A-Za-z0-9]{20,})\b")),
    ("slack-token", re.compile(r"\b(xox[abprs]-[A-Za-z0-9-]{10,})\b")),
    ("private-key", re.compile(r"(-----BEGIN (?:[A-Z]+ )*PRIVATE KEY-----)")),
    ("generic-credential", re.compile(
        r"(?i)\b[a-z0-9_]*(?:api[_-]?key|secret|token|passwd|password)[a-z0-9_]*\b\s*[:=]\s*[\"']?"
        r"([A-Za-z0-9_\-+/=.]{16,})"
    )),
]

_PLACEHOLDER = re.compile(r"(?i)(example|placeholder|redacted|changeme|dummy|xxxx|\$\{|<|test-only)")
SKIP_SUFFIXES = {".png", ".jpg", ".jpeg", ".gif", ".ico", ".pdf", ".zip", ".gz", ".whl", ".db", ".sqlite"}
MAX_FILE_BYTES = 2_000_000


@dataclass(frozen=True)
class Finding:
    source: str
    line: int
    rule: str
    length: int

    def __str__(self) -> str:
        return f"{self.source}:{self.line}: {self.rule} (redacted, {self.length} chars)"


def _entropy(value: str) -> float:
    counts = Counter(value)
    return -sum((c / len(value)) * math.log2(c / len(value)) for c in counts.values())


def scan_text(text: str, *, source: str = "<text>") -> list[Finding]:
    findings: list[Finding] = []
    for lineno, line in enumerate(text.splitlines(), start=1):
        for rule, pattern in RULES:
            for match in pattern.finditer(line):
                secret = match.group(1)
                if rule == "generic-credential":
                    if _PLACEHOLDER.search(secret) or _entropy(secret) < 3.5:
                        continue
                    if re.fullmatch(r"[0-9a-f]{40,64}", secret):  # hashes are not credentials
                        continue
                    if not (re.search(r"[A-Za-z]", secret) and re.search(r"[0-9]", secret)):
                        continue
                elif rule != "private-key" and _entropy(secret) < 3.0:
                    # Provider-prefixed but mostly one repeated filler character (test
                    # fixtures such as "rpa_NAME000..."): real keys are random, ~5 bits/char.
                    continue
                findings.append(Finding(source, lineno, rule, len(secret)))
    return findings


def scan_path(path: Path, *, display: str | None = None) -> list[Finding]:
    if path.suffix.lower() in SKIP_SUFFIXES or not path.is_file():
        return []
    data = path.read_bytes()[:MAX_FILE_BYTES]
    if b"\x00" in data[:8192]:
        return []
    return scan_text(data.decode("utf-8", errors="replace"), source=display or str(path))


def _tracked_files(root: Path) -> list[Path]:
    try:
        out = subprocess.run(
            ["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            capture_output=True, check=True, timeout=60,
        ).stdout
        return [root / p for p in out.decode().split("\x00") if p]
    except (OSError, subprocess.SubprocessError):
        skip = {".git", ".venv", "__pycache__", ".pytest_cache", ".ruff_cache"}
        return [p for p in root.rglob("*") if p.is_file() and not (set(p.relative_to(root).parts) & skip)]


def scan_repository(root: Path) -> list[Finding]:
    findings: list[Finding] = []
    for path in _tracked_files(root):
        if path.exists():
            findings.extend(scan_path(path, display=path.relative_to(root).as_posix()))
    return findings
