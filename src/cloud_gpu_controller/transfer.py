"""Bounded, resumable, hash-verified artifact transfers from a workload to the controller.

A file is fetched in chunks of at most ``chunk_bytes`` into ``<dest>.part``. The byte
offset is committed to the ``transfers`` table after every chunk, so an interrupted
transfer (provider error, controller crash) resumes where it stopped and never reads a
byte twice. The file is published with an atomic rename only after its size and sha256
match the workload's manifest; on a mismatch the partial file is discarded and the
transfer is retried at most ``max_attempts`` times in total.

Every chunk first checks the job's deadline: collection can never extend it. Limits on
file size, total bytes per job and file count are enforced *before* any byte is read.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from cloud_gpu_controller.db import Database
from cloud_gpu_controller.paths import UnsafePathError, safe_join
from cloud_gpu_controller.providers.base import (
    ChecksumMismatchError,
    FileEntry,
    Provider,
    ProviderUnavailableError,
)
from cloud_gpu_controller.schema import validate_relative_path


@dataclass(frozen=True)
class TransferLimits:
    chunk_bytes: int = 1024 * 1024
    max_file_bytes: int = 1024 ** 3
    max_total_bytes: int = 8 * 1024 ** 3
    max_files: int = 1000
    max_attempts: int = 2


class Status(StrEnum):
    COMPLETE = "complete"          # published and verified
    INTERRUPTED = "interrupted"    # try again next round (offset kept, or attempt left after a bad hash)
    DEADLINE = "deadline"          # stopped because the job's deadline was reached
    REJECTED = "rejected"          # will never be transferred (unsafe path, too large, hash failures)


@dataclass(frozen=True)
class Result:
    status: Status
    path: str
    reason: str = ""


def part_path(dest: Path) -> Path:
    return dest.with_name(dest.name + ".part")


class Downloader:
    def __init__(self, db: Database, provider: Provider, clock: Callable[[], int], limits: TransferLimits) -> None:
        self.db = db
        self.provider = provider
        self.clock = clock
        self.limits = limits

    # ----------------------------------------------------------------- bookkeeping
    def _row(self, job_id: str, path: str):  # type: ignore[no-untyped-def]
        return self.db.conn.execute("SELECT * FROM transfers WHERE job_id = ? AND path = ?", (job_id, path)).fetchone()

    def _save(self, job_id: str, path: str, **fields: object) -> None:
        fields["updated_at"] = self.clock()
        with self.db.transaction() as conn:
            conn.execute("UPDATE transfers SET " + ", ".join(f"{k} = ?" for k in fields)
                         + " WHERE job_id = ? AND path = ?", (*fields.values(), job_id, path))

    def _reject(self, job_id: str, entry: FileEntry, kind: str, reason: str) -> Result:
        with self.db.transaction() as conn:
            conn.execute(
                "INSERT INTO transfers(job_id, path, kind, expected_sha256, size, status, reason, updated_at) "
                "VALUES (?, ?, ?, ?, ?, 'failed', ?, ?) ON CONFLICT(job_id, path) DO UPDATE SET status = 'failed', "
                "reason = excluded.reason, updated_at = excluded.updated_at",
                (job_id, entry.path, kind, entry.sha256, max(entry.size, 0), reason, self.clock()))
        return Result(Status.REJECTED, entry.path, reason)

    def committed_bytes(self, job_id: str) -> int:
        return int(self.db.conn.execute(
            "SELECT COALESCE(SUM(size), 0) FROM transfers WHERE job_id = ? AND status != 'failed'",
            (job_id,)).fetchone()[0])

    def file_count(self, job_id: str) -> int:
        return int(self.db.conn.execute("SELECT COUNT(*) FROM transfers WHERE job_id = ? AND status != 'failed'",
                                        (job_id,)).fetchone()[0])

    def completed(self, job_id: str, kind: str | None = None) -> list[dict[str, object]]:
        sql = "SELECT path, expected_sha256 AS sha256, size FROM transfers WHERE job_id = ? AND status = 'complete'"
        args: tuple[object, ...] = (job_id,)
        if kind is not None:
            sql += " AND kind = ?"
            args += (kind,)
        return [dict(r) for r in self.db.conn.execute(sql + " ORDER BY path", args)]

    # ----------------------------------------------------------------- transfer
    def fetch(self, *, job_id: str, provider_id: str, entry: FileEntry, dest_root: Path, kind: str,
              deadline_at: int, max_total_bytes: int | None = None) -> Result:
        try:
            validate_relative_path(entry.path)
            dest = safe_join(dest_root, entry.path)
        except (ValueError, UnsafePathError) as exc:
            return self._reject(job_id, entry, kind, f"unsafe path: {exc}")
        row = self._row(job_id, entry.path)
        if row is not None and row["expected_sha256"] == entry.sha256 and row["size"] == entry.size:
            if row["status"] == "complete" and dest.is_file():
                return Result(Status.COMPLETE, entry.path)
            if row["status"] == "failed":
                return Result(Status.REJECTED, entry.path, row["reason"] or "failed")
        if entry.size < 0 or entry.size > self.limits.max_file_bytes:
            return self._reject(job_id, entry, kind, f"size {entry.size} exceeds the {self.limits.max_file_bytes}"
                                                     "-byte limit per file")
        stale = row is not None and row["status"] == "complete"  # published file vanished: fetch it again
        if row is None or stale or row["expected_sha256"] != entry.sha256 or row["size"] != entry.size:
            others = self.committed_bytes(job_id) - (row["size"] if row is not None and row["status"] != "failed"
                                                     else 0)
            total_limit = min(self.limits.max_total_bytes, max_total_bytes or self.limits.max_total_bytes)
            if others + entry.size > total_limit:
                return self._reject(job_id, entry, kind, "job output exceeds the total transfer limit")
            if row is None and self.file_count(job_id) >= self.limits.max_files:
                return self._reject(job_id, entry, kind, "job output exceeds the file count limit")
            with self.db.transaction() as conn:  # new file, or the workload rewrote it (e.g. a checkpoint)
                conn.execute(
                    "INSERT INTO transfers(job_id, path, kind, expected_sha256, size, offset, attempts, status, "
                    "updated_at) VALUES (?, ?, ?, ?, ?, 0, 0, 'pending', ?) ON CONFLICT(job_id, path) DO UPDATE SET "
                    "expected_sha256 = excluded.expected_sha256, size = excluded.size, offset = 0, attempts = 0, "
                    "status = 'pending', reason = NULL, updated_at = excluded.updated_at",
                    (job_id, entry.path, kind, entry.sha256, entry.size, self.clock()))
            part_path(dest).unlink(missing_ok=True)
            row = self._row(job_id, entry.path)
        return self._copy(job_id, provider_id, entry, dest, int(row["offset"]), int(row["attempts"]), deadline_at)

    def _copy(self, job_id: str, provider_id: str, entry: FileEntry, dest: Path, offset: int, attempts: int,
              deadline_at: int) -> Result:
        part = part_path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        have = part.stat().st_size if part.exists() else 0
        if have != offset:  # the durable offset is the truth; trim or restart to match it
            offset = min(have, offset)
            with open(part, "ab") as fh:
                fh.truncate(offset)
            self._save(job_id, entry.path, offset=offset)
        with open(part, "ab") as fh:
            while offset < entry.size:
                if self.clock() >= deadline_at:
                    return Result(Status.DEADLINE, entry.path, "deadline reached during transfer")
                length = min(self.limits.chunk_bytes, entry.size - offset)
                try:
                    chunk = self.provider.read_file(provider_id, entry.path, offset, length)
                except ProviderUnavailableError as exc:
                    return Result(Status.INTERRUPTED, entry.path, f"interrupted at byte {offset}: {exc}")
                if not chunk:
                    break  # shorter than the manifest says; the hash check below rejects it
                chunk = chunk[:length]
                fh.write(chunk)
                fh.flush()
                os.fsync(fh.fileno())
                offset += len(chunk)
                self._save(job_id, entry.path, offset=offset)
        digest = hashlib.sha256()
        with open(part, "rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                digest.update(block)
        if offset != entry.size or digest.hexdigest() != entry.sha256:
            part.unlink(missing_ok=True)
            attempts += 1
            if attempts >= self.limits.max_attempts:
                self._save(job_id, entry.path, offset=0, attempts=attempts, status="failed",
                           reason="size or sha256 mismatch")
                return Result(Status.REJECTED, entry.path, f"size or sha256 mismatch after {attempts} attempt(s)")
            self._save(job_id, entry.path, offset=0, attempts=attempts)
            return Result(Status.INTERRUPTED, entry.path, "size or sha256 mismatch; retrying")
        os.replace(part, dest)
        self._save(job_id, entry.path, status="complete", reason=None)
        return Result(Status.COMPLETE, entry.path)


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


class Uploader:
    """Bounded, resumable, verified input uploads from the controller to an instance.

    The instance holds the truth about how many bytes it has (``input_state``), so a
    retry after an interruption or a controller restart sends only the rest. The instance
    publishes a file only after it has checked size and sha256 itself (``commit_input``);
    a mismatch discards the partial copy and counts an attempt. The local file is checked
    against the declared hash before the first byte leaves, and the deadline before every
    chunk. Providers without chunked uploads get the whole file in one call.
    """

    def __init__(self, db: Database, provider: Provider, clock: Callable[[], int], limits: TransferLimits) -> None:
        self.db = db
        self.provider = provider
        self.clock = clock
        self.limits = limits

    def _row(self, job_id: str, path: str):  # type: ignore[no-untyped-def]
        return self.db.conn.execute("SELECT * FROM uploads WHERE job_id = ? AND path = ?", (job_id, path)).fetchone()

    def _save(self, job_id: str, path: str, **fields: object) -> None:
        fields["updated_at"] = self.clock()
        with self.db.transaction() as conn:
            conn.execute("UPDATE uploads SET " + ", ".join(f"{k} = ?" for k in fields)
                         + " WHERE job_id = ? AND path = ?", (*fields.values(), job_id, path))

    def upload(self, *, job_id: str, provider_id: str, path: str, source: Path, sha256: str, size: int,
               deadline_at: int) -> Result:
        row = self._row(job_id, path)
        if row is not None and row["status"] == "complete":
            return Result(Status.COMPLETE, path)
        if row is not None and row["status"] == "failed":
            return Result(Status.REJECTED, path, row["reason"] or "failed")
        if row is None:
            if not source.is_file() or source.stat().st_size != size or file_sha256(source) != sha256:
                return Result(Status.REJECTED, path, "local input does not match its declared size and sha256")
            with self.db.transaction() as conn:
                conn.execute("INSERT OR IGNORE INTO uploads(job_id, path, sha256, size, updated_at) "
                             "VALUES (?, ?, ?, ?, ?)", (job_id, path, sha256, size, self.clock()))
            row = self._row(job_id, path)
        if self.clock() >= deadline_at:
            return Result(Status.DEADLINE, path, "deadline reached before upload")
        if not getattr(self.provider, "supports_chunked_upload", False):
            try:
                self.provider.upload_file(provider_id, path, source.read_bytes())
            except ProviderUnavailableError as exc:
                return Result(Status.INTERRUPTED, path, str(exc))
            self._save(job_id, path, offset=size, status="complete")
            return Result(Status.COMPLETE, path)
        try:
            remote = self.provider.input_state(provider_id, path)
            offset = remote.size
            if not remote.complete:
                if offset > size:
                    offset = size  # more than declared: the commit below rejects and discards it
                with open(source, "rb") as fh:
                    while offset < size:
                        if self.clock() >= deadline_at:
                            self._save(job_id, path, offset=offset)
                            return Result(Status.DEADLINE, path, "deadline reached during upload")
                        fh.seek(offset)
                        chunk = fh.read(min(self.limits.chunk_bytes, size - offset))
                        remote = self.provider.upload_chunk(provider_id, path, offset, chunk)
                        if remote.size == offset and not remote.complete:
                            return Result(Status.INTERRUPTED, path, f"upload made no progress at byte {offset}")
                        offset = remote.size  # the instance's count is the truth (409 resyncs it)
                        self._save(job_id, path, offset=offset)
                        if remote.complete:
                            break
            self.provider.commit_input(provider_id, path, sha256, size)
        except ProviderUnavailableError as exc:
            return Result(Status.INTERRUPTED, path, f"upload interrupted: {exc}")
        except ChecksumMismatchError as exc:
            attempts = int(row["attempts"]) + 1
            if attempts >= self.limits.max_attempts:
                self._save(job_id, path, offset=0, attempts=attempts, status="failed", reason=str(exc))
                return Result(Status.REJECTED, path, f"{exc} after {attempts} attempt(s)")
            self._save(job_id, path, offset=0, attempts=attempts)
            return Result(Status.INTERRUPTED, path, f"{exc}; uploading again")
        self._save(job_id, path, offset=size, status="complete", reason=None)
        return Result(Status.COMPLETE, path)


def discard_partials(root: Path) -> int:
    """Remove ``*.part`` files under ``root``: partial data is never published."""
    removed = 0
    if not root.is_dir():
        return 0
    for path in root.rglob("*.part"):
        if path.is_file() and not path.is_symlink():
            path.unlink()
            removed += 1
    return removed
