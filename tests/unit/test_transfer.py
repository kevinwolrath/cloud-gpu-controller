"""Unit tests for the transfer engine and output scanning (not frozen)."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest

from cloud_gpu_controller.db import open_database
from cloud_gpu_controller.paths import scan_tree
from cloud_gpu_controller.providers.base import FileEntry, Provider, ProviderUnavailableError
from cloud_gpu_controller.transfer import Downloader, Status, TransferLimits, discard_partials, part_path


class FileProvider(Provider):
    """A tiny provider over a local directory, used to exercise the downloader's edge cases."""

    name = "files"

    def __init__(self, root: Path) -> None:
        self.root = root
        self.fail_at: set[int] = set()
        self.reads: list[tuple[str, int, int]] = []

    def read_file(self, provider_id: str, path: str, offset: int, length: int) -> bytes:
        if offset in self.fail_at:
            self.fail_at.discard(offset)
            raise ProviderUnavailableError("cut")
        data = (self.root / path).read_bytes()[offset:offset + length]
        self.reads.append((path, offset, len(data)))
        return data

    def list_gpu_offers(self): raise NotImplementedError  # noqa: E704
    def storage_rates(self): raise NotImplementedError  # noqa: E704
    def account_balance(self): raise NotImplementedError  # noqa: E704
    def create_instance(self, request): raise NotImplementedError  # noqa: E704
    def create_volume(self, name, size_gb): raise NotImplementedError  # noqa: E704
    def list_resources(self): raise NotImplementedError  # noqa: E704
    def get_resource(self, provider_id): raise NotImplementedError  # noqa: E704
    def terminate_instance(self, provider_id): raise NotImplementedError  # noqa: E704
    def delete_volume(self, provider_id): raise NotImplementedError  # noqa: E704
    def billing(self, provider_id, since, until): raise NotImplementedError  # noqa: E704


def _setup(tmp_path: Path, **limits: int):  # type: ignore[no-untyped-def]
    db = open_database(tmp_path / "c.db")
    with db.transaction() as conn:
        conn.execute("INSERT INTO jobs(job_id, idempotency_key, project, name, spec_json, state, deadline_at, "
                     "created_at, updated_at) VALUES ('j1', 'k', 'p', 'n', '{}', 'COLLECTING', 1000, 0, 0)")
    remote = tmp_path / "remote"
    remote.mkdir()
    provider = FileProvider(remote)
    clock = [0]
    dl = Downloader(db, provider, lambda: clock[0], TransferLimits(chunk_bytes=4, **limits))
    return db, remote, provider, clock, dl


def _entry(remote: Path, rel: str, data: bytes) -> FileEntry:
    (remote / rel).parent.mkdir(parents=True, exist_ok=True)
    (remote / rel).write_bytes(data)
    return FileEntry(rel, hashlib.sha256(data).hexdigest(), len(data))


def test_rewritten_checkpoint_is_fetched_again(tmp_path: Path) -> None:
    _, remote, provider, _, dl = _setup(tmp_path)
    dest = tmp_path / "out"
    first = _entry(remote, "ckpt/latest.bin", b"version-1")
    assert dl.fetch(job_id="j1", provider_id="p", entry=first, dest_root=dest, kind="checkpoint",
                    deadline_at=1000).status == Status.COMPLETE
    again = dl.fetch(job_id="j1", provider_id="p", entry=first, dest_root=dest, kind="checkpoint", deadline_at=1000)
    assert again.status == Status.COMPLETE and sum(n for _, _, n in provider.reads) == 9  # not re-read
    second = _entry(remote, "ckpt/latest.bin", b"version-two")
    assert dl.fetch(job_id="j1", provider_id="p", entry=second, dest_root=dest, kind="checkpoint",
                    deadline_at=1000).status == Status.COMPLETE
    assert (dest / "ckpt/latest.bin").read_bytes() == b"version-two"


def test_deleted_published_file_is_fetched_again(tmp_path: Path) -> None:
    _, remote, _, _, dl = _setup(tmp_path)
    dest = tmp_path / "out"
    entry = _entry(remote, "a.txt", b"abcdefgh")
    dl.fetch(job_id="j1", provider_id="p", entry=entry, dest_root=dest, kind="output", deadline_at=1000)
    (dest / "a.txt").unlink()
    assert dl.fetch(job_id="j1", provider_id="p", entry=entry, dest_root=dest, kind="output",
                    deadline_at=1000).status == Status.COMPLETE
    assert (dest / "a.txt").read_bytes() == b"abcdefgh"


def test_part_file_longer_than_durable_offset_is_trimmed(tmp_path: Path) -> None:
    _, remote, provider, _, dl = _setup(tmp_path)
    dest = tmp_path / "out"
    entry = _entry(remote, "a.txt", b"0123456789")
    provider.fail_at = {8}
    assert dl.fetch(job_id="j1", provider_id="p", entry=entry, dest_root=dest, kind="output",
                    deadline_at=1000).status == Status.INTERRUPTED
    with open(part_path(dest / "a.txt"), "ab") as fh:
        fh.write(b"garbage")  # e.g. a write that landed after the last committed offset
    assert dl.fetch(job_id="j1", provider_id="p", entry=entry, dest_root=dest, kind="output",
                    deadline_at=1000).status == Status.COMPLETE
    assert (dest / "a.txt").read_bytes() == b"0123456789"


def test_total_and_count_limits(tmp_path: Path) -> None:
    _, remote, _, _, dl = _setup(tmp_path, max_total_bytes=10, max_files=2)
    dest = tmp_path / "out"
    a = _entry(remote, "a", b"123456")
    b = _entry(remote, "b", b"123456")
    assert dl.fetch(job_id="j1", provider_id="p", entry=a, dest_root=dest, kind="output",
                    deadline_at=1000).status == Status.COMPLETE
    assert dl.fetch(job_id="j1", provider_id="p", entry=b, dest_root=dest, kind="output",
                    deadline_at=1000).status == Status.REJECTED
    _, remote, _, _, dl = _setup(tmp_path / "count", max_files=1)
    a = _entry(remote, "a", b"1")
    b = _entry(remote, "b", b"2")
    dl.fetch(job_id="j1", provider_id="p", entry=a, dest_root=dest, kind="output", deadline_at=1000)
    assert dl.fetch(job_id="j1", provider_id="p", entry=b, dest_root=dest, kind="output",
                    deadline_at=1000).status == Status.REJECTED


def test_unsafe_manifest_paths_are_rejected(tmp_path: Path) -> None:
    _, _, provider, _, dl = _setup(tmp_path)
    for path in ("../x", "/abs", "a/../../b"):
        result = dl.fetch(job_id="j1", provider_id="p", entry=FileEntry(path, "0" * 64, 1),
                          dest_root=tmp_path / "out", kind="output", deadline_at=1000)
        assert result.status == Status.REJECTED
    assert provider.reads == []


def test_deadline_stops_before_reading(tmp_path: Path) -> None:
    _, remote, provider, clock, dl = _setup(tmp_path)
    entry = _entry(remote, "a", b"12345678")
    clock[0] = 1000
    result = dl.fetch(job_id="j1", provider_id="p", entry=entry, dest_root=tmp_path / "out", kind="output",
                      deadline_at=1000)
    assert result.status == Status.DEADLINE and provider.reads == []


def test_scan_tree_skips_links_and_discard_partials(tmp_path: Path) -> None:
    root = tmp_path / "outputs"
    (root / "d").mkdir(parents=True)
    (root / "d" / "f.txt").write_bytes(b"x")
    (tmp_path / "secret").write_bytes(b"s")
    try:
        os.symlink(tmp_path / "secret", root / "link.txt")
        os.symlink(tmp_path, root / "dirlink", target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks unavailable")
    assert [rel for rel, _, _ in scan_tree(root)] == ["d/f.txt"]
    (root / "d" / "g.txt.part").write_bytes(b"partial")
    assert discard_partials(root) == 1 and not (root / "d" / "g.txt.part").exists()
