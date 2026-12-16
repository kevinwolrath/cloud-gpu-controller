"""Administrator-owned policy.

The policy is loaded only from an administrator path by the controller and supervisor.
Agents have no write path to it: the service exposes policy changes on admin endpoints
only, and :class:`PolicyStore` refuses a file that other users could modify.
"""

from __future__ import annotations

import json
import os
import stat
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, StrictBool, ValidationError, field_validator

from cloud_gpu_controller.money import parse_usd
from cloud_gpu_controller.schema import (
    NonNegativeInt,
    PositiveInt,
    PositiveUsd,
    Slug,
    StrictModel,
    _money_positive,
)


class PolicyError(RuntimeError):
    pass


class PolicyLimits(StrictModel):
    max_hourly_rate_usd: PositiveUsd
    max_runtime_minutes: PositiveInt
    max_gpus_per_job: PositiveInt
    max_concurrent_gpus: PositiveInt | None = None  # across all active jobs; None: no limit

    @field_validator("max_hourly_rate_usd", mode="before")
    @classmethod
    def _money(cls, value: object) -> Decimal:
        return _money_positive(value)


class Budgets(StrictModel):
    global_usd: PositiveUsd
    projects: dict[Slug, PositiveUsd] = {}

    @field_validator("global_usd", mode="before")
    @classmethod
    def _global(cls, value: object) -> Decimal:
        return _money_positive(value)

    @field_validator("projects", mode="before")
    @classmethod
    def _projects(cls, value: object) -> object:
        if isinstance(value, dict):
            return {k: _money_positive(v) for k, v in value.items()}
        return value


class PricingPolicy(StrictModel):
    max_price_age_seconds: PositiveInt
    max_storage_rate_age_seconds: PositiveInt
    max_clock_skew_seconds: PositiveInt = 60


class OverheadPolicy(StrictModel):
    provisioning_minutes: NonNegativeInt
    teardown_minutes: NonNegativeInt
    model_download_mbps: PositiveInt
    safety_margin_percent: Annotated[NonNegativeInt, Field(le=100)]
    # Image pull and container start after the instance is allocated.
    container_start_minutes: NonNegativeInt = 0
    # Input upload and output download rate. When set, transfer time also extends the job's
    # deadline window; when unset, transfers are priced at model_download_mbps but must fit
    # inside the runtime window.
    transfer_mbps: PositiveInt | None = None
    # Output size priced for jobs that do not declare limits.max_output_mb.
    default_output_mb: NonNegativeInt = 0


class StoragePolicy(StrictModel):
    allow_persistent_storage: StrictBool = False
    allow_persistent_model_cache: StrictBool = False
    persistent_reservation_days: PositiveInt = 30


class Policy(StrictModel):
    schema_version: Literal[1]
    limits: PolicyLimits
    budgets: Budgets
    pricing: PricingPolicy
    overhead: OverheadPolicy
    storage: StoragePolicy = StoragePolicy()
    live_mode_enabled: StrictBool = False

    @property
    def max_hourly_rate_micros(self) -> int:
        return parse_usd(str(self.limits.max_hourly_rate_usd))

    @property
    def global_budget_micros(self) -> int:
        return parse_usd(str(self.budgets.global_usd))

    def project_budget_micros(self, project: str) -> int | None:
        value = self.budgets.projects.get(project)
        return None if value is None else parse_usd(str(value))

    def to_json(self) -> str:
        return json.dumps(self.model_dump(mode="json"), indent=2, sort_keys=True) + "\n"


def check_admin_only_file(path: Path, what: str) -> None:
    """Refuse files that users other than the owner can modify (POSIX)."""
    if os.name != "posix":
        return
    mode = path.stat().st_mode
    if mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise PolicyError(f"{what} {path} is writable by group or others; chmod 600 it")


class PolicyStore:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)

    def load(self) -> Policy:
        if not self.path.is_file():
            raise PolicyError(f"policy file not found: {self.path}")
        check_admin_only_file(self.path, "policy file")
        try:
            return Policy.model_validate_json(self.path.read_text(encoding="utf-8"))
        except ValidationError as exc:
            raise PolicyError(f"invalid policy: {exc}") from exc

    def save(self, policy: Policy) -> None:
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(policy.to_json(), encoding="utf-8")
        if os.name == "posix":
            tmp.chmod(0o600)
        os.replace(tmp, self.path)
