"""Provider contract.

A provider adapter turns a small set of operations into calls on one cloud. The
controller relies on these guarantees:

* Ownership is visible in the resource *name*: every resource the controller creates is
  named ``cgc-<install_id>-...`` (see :func:`owned_name`). Listing by that prefix finds
  everything the controller may have created, including resources whose create call
  returned an ambiguous result. Nothing without that prefix is ever modified.
* ``create_instance`` is never retried by the adapter. If the outcome is unknown (timeout,
  connection drop, 5xx after the request was sent) it raises :class:`AmbiguousCreateError`
  and the caller must reconcile by listing.
* ``terminate_instance`` and ``delete_volume`` are idempotent: a resource that is already
  gone counts as success.
* Prices and balances fail closed: missing or stale data raises :class:`PricingError`.
"""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import StrEnum


class ProviderError(RuntimeError):
    """A provider call failed with a known, non-ambiguous outcome."""


class ProviderUnavailableError(ProviderError):
    """The provider could not be reached; the call had no effect or was read-only."""


class AmbiguousCreateError(ProviderError):
    """A create call may or may not have created a resource. Never retry blindly."""


class PricingError(ProviderError):
    """Prices are missing, unknown or stale. Callers must fail closed."""


class LiveModeDisabledError(ProviderError):
    """A live (billable) provider was requested while live mode is disabled."""


class UnsupportedCapabilityError(ProviderError):
    """The adapter cannot perform this operation for this provider."""


class AuthorizationError(ProviderError):
    """The credential is invalid (401) or lacks permission for the operation (403).

    Never retried: a permission does not appear by asking again."""


class ChecksumMismatchError(ProviderError):
    """An uploaded file did not match its declared size and sha256; the partial copy was discarded."""


class ResourceKind(StrEnum):
    INSTANCE = "instance"
    VOLUME = "volume"


class ResourceStatus(StrEnum):
    PENDING = "pending"        # being allocated / starting
    RUNNING = "running"
    EXITED = "exited"          # container stopped; may still bill for disk
    ERROR = "error"
    TERMINATED = "terminated"  # permanently deleted; no further charges accrue


@dataclass(frozen=True)
class GpuOffer:
    gpu_type: str
    gpu_count: int
    hourly_rate_micros: int    # for the whole instance (all GPUs), compute only
    quoted_at: int             # epoch seconds when the provider reported this price
    source: str


@dataclass(frozen=True)
class StorageRates:
    container_disk_micros_per_gb_hour: int
    volume_micros_per_gb_hour: int
    quoted_at: int
    source: str


@dataclass(frozen=True)
class AccountBalance:
    balance_micros: int
    billing_mode: str          # "PREPAID" | "POSTPAID" | "UNKNOWN"
    quoted_at: int


@dataclass(frozen=True)
class InstanceRequest:
    name: str
    gpu_type: str
    gpu_count: int
    image: str
    command: tuple[str, ...]
    container_disk_gb: int
    stop_at: int               # epoch seconds; provider-side safety stop where supported
    env: tuple[tuple[str, str], ...] = ()
    volume_id: str | None = None
    max_hourly_rate_micros: int = 0
    start_by: int | None = None  # epoch seconds; the instance stops itself if no workload has started


@dataclass(frozen=True)
class ProviderResource:
    provider_id: str
    kind: ResourceKind
    name: str
    status: ResourceStatus
    created_at: int
    hourly_rate_micros: int | None = None
    size_gb: int | None = None
    extra: dict[str, str] = field(default_factory=dict, compare=False)


@dataclass(frozen=True)
class BillingStatement:
    resource_id: str
    amount_micros: int
    final: bool                # True once the provider will add no further charges
    covered_until: int


@dataclass(frozen=True)
class FileEntry:
    path: str
    sha256: str
    size: int


@dataclass(frozen=True)
class RemoteInput:
    size: int                  # bytes held for this input (committed or partial)
    complete: bool             # committed and verified on the instance


@dataclass(frozen=True)
class WorkloadSpec:
    command: tuple[str, ...]
    env: tuple[tuple[str, str], ...]
    outputs: tuple[str, ...]
    checkpoint_dir: str | None = None


@dataclass(frozen=True)
class WorkloadStatus:
    state: str                 # "not_started" | "running" | "exited"
    exit_code: int | None
    manifest: tuple[FileEntry, ...] = ()
    log_tail: str = ""


_NAME = re.compile(r"^cgc-([a-z0-9]{6,16})-")


def owned_name(install_id: str, job_id: str, suffix: str) -> str:
    return f"cgc-{install_id}-{job_id}-{suffix}"


def owner_of(name: str) -> str | None:
    match = _NAME.match(name)
    return match.group(1) if match else None


def is_managed(name: str, install_id: str) -> bool:
    return owner_of(name) == install_id


class Provider(ABC):
    """Abstract provider adapter; see module docstring for the guarantees."""

    name: str = "abstract"
    billable: bool = True

    @abstractmethod
    def list_gpu_offers(self) -> list[GpuOffer]: ...

    @abstractmethod
    def storage_rates(self) -> StorageRates: ...

    @abstractmethod
    def account_balance(self) -> AccountBalance: ...

    @abstractmethod
    def create_instance(self, request: InstanceRequest) -> ProviderResource: ...

    @abstractmethod
    def create_volume(self, name: str, size_gb: int) -> ProviderResource: ...

    @abstractmethod
    def list_resources(self) -> list[ProviderResource]: ...

    @abstractmethod
    def get_resource(self, provider_id: str) -> ProviderResource | None: ...

    @abstractmethod
    def terminate_instance(self, provider_id: str) -> None: ...

    @abstractmethod
    def delete_volume(self, provider_id: str) -> None: ...

    @abstractmethod
    def billing(self, provider_id: str, since: int, until: int) -> BillingStatement: ...

    # Seconds after an ambiguous create during which listings may not yet show the resource.
    consistency_seconds: int = 60
    # Whether the adapter can move files to and from a running instance (see below). Jobs are
    # refused at submission when it cannot, so no money is spent on a job that cannot run.
    supports_workload_channel: bool = True
    # Whether inputs can be uploaded in resumable, server-verified chunks (see input_state).
    supports_chunked_upload: bool = False

    # ----------------------------------------------------------------- workload channel
    # Moving files to and from a running instance and starting its workload. Adapters that
    # cannot do this raise UnsupportedCapabilityError; the controller then fails the job
    # safely (terminate, report missing outputs) instead of pretending to succeed.
    def upload_file(self, provider_id: str, path: str, data: bytes) -> None:
        raise UnsupportedCapabilityError(f"{self.name}: file upload is not supported")

    def start_workload(self, provider_id: str, spec: WorkloadSpec) -> None:
        raise UnsupportedCapabilityError(f"{self.name}: workload start is not supported")

    def workload_status(self, provider_id: str) -> WorkloadStatus:
        raise UnsupportedCapabilityError(f"{self.name}: workload status is not supported")

    def read_file(self, provider_id: str, path: str, offset: int, length: int) -> bytes:
        raise UnsupportedCapabilityError(f"{self.name}: file download is not supported")

    def output_manifest(self, provider_id: str) -> tuple[FileEntry, ...]:
        """Files currently in the running workload's output directory (for checkpoints)."""
        raise UnsupportedCapabilityError(f"{self.name}: listing workload outputs is not supported")

    # Resumable uploads (only when supports_chunked_upload is True).
    def input_state(self, provider_id: str, path: str) -> RemoteInput:
        raise UnsupportedCapabilityError(f"{self.name}: chunked upload is not supported")

    def upload_chunk(self, provider_id: str, path: str, offset: int, data: bytes) -> RemoteInput:
        raise UnsupportedCapabilityError(f"{self.name}: chunked upload is not supported")

    def commit_input(self, provider_id: str, path: str, sha256: str, size: int) -> None:
        """Ask the instance to verify size and sha256 and publish the input. Raises
        :class:`ChecksumMismatchError` (and discards the partial copy) on a mismatch."""
        raise UnsupportedCapabilityError(f"{self.name}: chunked upload is not supported")

    def shutdown_workload(self, provider_id: str) -> None:
        """Best effort: stop the workload so the instance can end itself. Termination
        through the provider API is still required and confirmed separately."""
        return None
