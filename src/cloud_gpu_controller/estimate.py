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

    @property
    def total_micros(self) -> int:
        return self.compute_micros + self.overhead_micros + self.storage_micros

    def lines(self) -> dict[str, int]:
        return {"compute": self.compute_micros, "overhead": self.overhead_micros, "storage": self.storage_micros}


def model_download_seconds(download_gb: Decimal, mbps: int) -> int:
    if download_gb <= 0:
        return 0
    return math.ceil(download_gb * 8000 / mbps)


def estimate_job(spec: JobSpec, policy: Policy, prices: PriceBook, now: int) -> Estimate:
    offer, storage = prices.quote(spec.resources.gpu_type, spec.resources.gpu_count, now, policy)
    rate = offer.hourly_rate_micros
    runtime = spec.limits.max_runtime_minutes * 60
    download = model_download_seconds(spec.model_cache.download_gb, policy.overhead.model_download_mbps)
    fixed_overhead = (policy.overhead.provisioning_minutes + policy.overhead.teardown_minutes) * 60
    overhead_seconds = fixed_overhead + download
    billable = runtime + overhead_seconds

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
    )
