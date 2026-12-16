"""Safe path handling for job artifacts."""

from __future__ import annotations

import os
from pathlib import Path

from cloud_gpu_controller.schema import validate_relative_path


class UnsafePathError(ValueError):
    pass


def safe_join(root: Path, rel: str) -> Path:
    """Join a validated relative path to ``root``, refusing anything that escapes it.

    Rejects traversal, absolute paths and any existing symlink along the way.
    """
    try:
        validate_relative_path(rel)
    except ValueError as exc:
        raise UnsafePathError(str(exc)) from exc
    root_resolved = root.resolve()
    candidate = root_resolved.joinpath(*rel.split("/"))
    current = root_resolved
    for part in rel.split("/"):
        current = current / part
        if current.is_symlink():
            raise UnsafePathError(f"symlink in artifact path: {rel}")
    resolved = candidate.resolve()
    if os.path.commonpath([str(resolved), str(root_resolved)]) != str(root_resolved):
        raise UnsafePathError(f"path escapes artifact root: {rel}")
    return candidate


def atomic_write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-write")
    with open(tmp, "wb") as fh:
        fh.write(data)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
