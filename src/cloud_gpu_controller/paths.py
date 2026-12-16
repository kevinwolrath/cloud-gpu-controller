"""Safe path handling for job artifacts."""

from __future__ import annotations

import hashlib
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


def scan_tree(root: Path, *, max_files: int = 10_000) -> list[tuple[str, str, int]]:
    """List regular files under ``root`` as ``(relative posix path, sha256, size)``.

    Never follows symlinks: symlinked files and directories are skipped, as is anything
    whose real path is outside ``root`` (for example a hard-to-spot junction). Paths that
    are not valid artifact paths are skipped too. Used to build workload manifests from
    directories a workload could have written anything into.
    """
    if not root.is_dir():
        return []
    root_real = os.path.realpath(root)
    found: list[tuple[str, str, int]] = []
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if not os.path.islink(os.path.join(dirpath, d)))
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            if os.path.islink(full) or not os.path.isfile(full):
                continue
            real = os.path.realpath(full)
            if os.path.commonpath([real, root_real]) != root_real:
                continue
            rel = Path(os.path.relpath(full, root)).as_posix()
            try:
                validate_relative_path(rel)
            except ValueError:
                continue
            digest = hashlib.sha256()
            with open(full, "rb") as fh:
                for block in iter(lambda: fh.read(1 << 20), b""):
                    digest.update(block)
            found.append((rel, digest.hexdigest(), os.path.getsize(full)))
            if len(found) >= max_files:
                return found
    return found
