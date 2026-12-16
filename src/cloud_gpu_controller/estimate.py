"""Worst-case cost estimate for a job. Pure: no I/O."""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import Decimal

from cloud_gpu_controller.money import ceil_div, rate_cost_micros
from cloud_gpu_controller.policy import Policy
from cloud_gpu_controller.pricing import PriceBook
from cloud_gpu_controller.schema import JobSpec


@dataclass(frozen=True)
class Estimate:
    hourly_rate_micros: int
    runtime_seconds: int
    model_download_seconds: int
    overhead_seconds: int
    billable_seconds: int
    compute_micros: int
    overhead_micros: int
    storage_micros: int
    temporary_storage_gb: int
    model_cache_micros: int = 0  # share of the total caused by the model cache (already included)
    provisioning_seconds: int = 0
    container_start_seconds: int = 0
    input_transfer_seconds: int = 0
    output_transfer_seconds: int = 0
    cleanup_seconds: int = 0
    window_seconds: int = 0  # submission to deadline: every phase except cleanup that extends it

    @property
    def total_micros(self) -> int:
        return self.compute_micros + self.overhead_micros + self.storage_micros

    def lines(self) -> dict[str, int]:
        return {"compute": self.compute_micros, "overhead": self.overhead_micros, "storage": self.storage_micros}

    def phases(self) -> dict[str, int]:
        """Billable seconds per phase. They add up to ``billable_seconds``, which every
        money line is priced on: nothing a job does is outside the reservation."""
        return {
            "provisioning": self.provisioning_seconds,
            "model_download": self.model_download_seconds,
            "container_start": self.container_start_seconds,
            "input_transfer": self.input_transfer_seconds,
            "execution": self.runtime_seconds,
            "output_transfer": self.output_transfer_seconds,
            "cleanup": self.cleanup_seconds,
        }


def model_download_seconds(download_gb: Decimal, mbps: int) -> int:
    if download_gb <= 0:
        return 0
    return math.ceil(download_gb * 8000 / mbps)


def transfer_seconds(size_bytes: int, mbps: int) -> int:
    if size_bytes <= 0:
        return 0
    return math.ceil(Decimal(size_bytes) * 8 / (Decimal(mbps) * 1_000_000))


def estimate_job(spec: JobSpec, policy: Policy, prices: PriceBook, now: int) -> Estimate:
    offer, storage = prices.quote(spec.resources.gpu_type, spec.resources.gpu_count, now, policy)
    rate = offer.hourly_rate_micros
    oh = policy.overhead
    runtime = spec.limits.max_runtime_minutes * 60
    download = model_download_seconds(spec.model_cache.download_gb, oh.model_download_mbps)
    provisioning = oh.provisioning_minutes * 60
    container_start = oh.container_start_minutes * 60
    cleanup = oh.teardown_minutes * 60
    mbps = oh.transfer_mbps or oh.model_download_mbps
    output_mb = spec.limits.max_output_mb if spec.limits.max_output_mb is not None else oh.default_output_mb
    input_transfer = transfer_seconds(sum(i.size_bytes for i in spec.inputs), mbps)
    output_transfer = transfer_seconds(output_mb * 1_000_000, mbps)
    overhead_seconds = provisioning + container_start + download + input_transfer + output_transfer + cleanup
    billable = runtime + overhead_seconds
    window = runtime + provisioning + container_start + download
    if oh.transfer_mbps is not None:
        window += input_transfer + output_transfer

    compute = rate_cost_micros(rate, runtime)
    overhead = rate_cost_micros(rate, overhead_seconds)

    res = spec.resources
    storage_cost = ceil_div(res.container_disk_gb * storage.container_disk_micros_per_gb_hour * billable, 3600)
    storage_cost += ceil_div(res.temp_volume_gb * storage.volume_micros_per_gb_hour * billable, 3600)
    if spec.storage.persistent or spec.model_cache.persistent:
        # Approved persistent storage keeps billing after the job; reserve a bounded window.
        keep_gb = res.temp_volume_gb or math.ceil(spec.model_cache.download_gb)
        keep_seconds = policy.storage.persistent_reservation_days * 86400
        storage_cost += ceil_div(keep_gb * storage.volume_micros_per_gb_hour * keep_seconds, 3600)

    # Cache accounting: GPU time spent downloading, plus the disk the cache occupies while billed.
    cache_gb = math.ceil(spec.model_cache.download_gb)
    cache_micros = rate_cost_micros(rate, download)
    cache_micros += ceil_div(cache_gb * storage.container_disk_micros_per_gb_hour * billable, 3600)

    margin = ceil_div((compute + overhead + storage_cost) * policy.overhead.safety_margin_percent, 100)
    return Estimate(
        hourly_rate_micros=rate,
        runtime_seconds=runtime,
        model_download_seconds=download,
        overhead_seconds=overhead_seconds,
        billable_seconds=billable,
        compute_micros=compute,
        overhead_micros=overhead + margin,
        storage_micros=storage_cost,
        temporary_storage_gb=res.container_disk_gb + res.temp_volume_gb,
        model_cache_micros=cache_micros if download else 0,
        provisioning_seconds=provisioning,
        container_start_seconds=container_start,
        input_transfer_seconds=input_transfer,
        output_transfer_seconds=output_transfer,
        cleanup_seconds=cleanup,
        window_seconds=window,
    )
