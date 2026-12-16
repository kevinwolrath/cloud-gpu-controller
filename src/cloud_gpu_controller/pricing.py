"""Price book with fail-closed lookups."""

from __future__ import annotations

from dataclasses import dataclass

from cloud_gpu_controller.policy import Policy
from cloud_gpu_controller.providers.base import GpuOffer, PricingError, StorageRates


@dataclass(frozen=True)
class PriceBook:
    offers: list[GpuOffer]
    storage: StorageRates | None

    def quote(self, gpu_type: str, gpu_count: int, now: int, policy: Policy) -> tuple[GpuOffer, StorageRates]:
        skew = policy.pricing.max_clock_skew_seconds
        matches = [o for o in self.offers if o.gpu_type == gpu_type and o.gpu_count == gpu_count]
        if not matches:
            raise PricingError(f"no price known for {gpu_count} x {gpu_type!r}; refusing to estimate")
        offer = max(matches, key=lambda o: o.hourly_rate_micros)  # most expensive matching quote
        if offer.hourly_rate_micros <= 0:
            raise PricingError(f"price for {gpu_type!r} is missing or zero; refusing to estimate")
        if offer.quoted_at > now + skew:
            raise PricingError("GPU price quote is dated in the future; clock or data is wrong")
        if now - offer.quoted_at > policy.pricing.max_price_age_seconds:
            raise PricingError(f"GPU price for {gpu_type!r} is stale ({now - offer.quoted_at}s old)")
        storage = self.storage
        if storage is None:
            raise PricingError("storage rates unknown; refusing to estimate")
        if storage.container_disk_micros_per_gb_hour <= 0 or storage.volume_micros_per_gb_hour <= 0:
            raise PricingError("storage rates missing or zero; refusing to estimate")
        if storage.quoted_at > now + skew:
            raise PricingError("storage rate quote is dated in the future")
        if now - storage.quoted_at > policy.pricing.max_storage_rate_age_seconds:
            raise PricingError("storage rates are stale")
        return offer, storage
