"""Versioned job contract (schema_version 1).

The schema is strict: unknown fields, unsafe paths, non-positive limits and unsupported
versions are rejected. Money is written as decimal strings and parsed exactly.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal
from typing import Annotated, Literal

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    PlainSerializer,
    StrictBool,
    StrictInt,
    field_validator,
    model_validator,
)

from cloud_gpu_controller.money import MoneyError, parse_usd

SUPPORTED_SCHEMA_VERSIONS = (1,)

_SLUG = r"^[a-z0-9][a-z0-9-]{0,62}$"
_SHA256 = r"^[0-9a-f]{64}$"
_IMAGE = re.compile(r"^[a-z0-9][a-z0-9._/:-]{0,254}@sha256:[0-9a-f]{64}$")
_ENV_KEY = re.compile(r"^[A-Z_][A-Z0-9_]{0,63}$")
_RESERVED_ENV_PREFIXES = ("CGC_AGENT_", "RUNPOD_", "AWS_", "GITHUB_", "DOCKER_")
# Names the controller, its CLI or the pod agent set. Other CGC_* names belong to workloads.
_RESERVED_ENV_NAMES = frozenset({"CGC_INPUTS", "CGC_OUTPUTS", "CGC_WORK", "CGC_ALLOW_LIVE", "CGC_TOKEN",
                                 "CGC_SERVER", "CGC_ADMIN_CONFIG"})
_PATH_SEGMENT = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")


def validate_relative_path(value: str) -> str:
    """Accept only clean, relative POSIX paths that stay inside the job root."""
    if not isinstance(value, str) or not value:
        raise ValueError("path must be a non-empty string")
    if len(value) > 512:
        raise ValueError("path too long")
    if "\\" in value or "\x00" in value or ":" in value:
        raise ValueError("path must use '/' separators and contain no drive or NUL characters")
    if value.startswith("/") or value.startswith("~"):
        raise ValueError("path must be relative")
    parts = value.split("/")
    for part in parts:
        if part in ("", ".", ".."):
            raise ValueError("path must not contain empty, '.' or '..' segments")
        if not _PATH_SEGMENT.match(part):
            raise ValueError(f"unsupported path segment: {part!r}")
    return value


RelPath = Annotated[str, AfterValidator(validate_relative_path)]
Slug = Annotated[str, Field(pattern=_SLUG)]
Sha256 = Annotated[str, Field(pattern=_SHA256)]
PositiveInt = Annotated[StrictInt, Field(gt=0)]
NonNegativeInt = Annotated[StrictInt, Field(ge=0)]


def _money_positive(value: object) -> Decimal:
    if isinstance(value, Decimal):
        value = str(value)
    if not isinstance(value, str):
        raise ValueError("money must be a decimal string such as \"1.50\"")
    try:
        micros = parse_usd(value)
    except MoneyError as exc:
        raise ValueError(str(exc)) from exc
    if micros <= 0:
        raise ValueError("amount must be greater than zero")
    return Decimal(value.strip())


def _money_non_negative(value: object) -> Decimal:
    if isinstance(value, Decimal):
        value = str(value)
    if not isinstance(value, str):
        raise ValueError("value must be a decimal string")
    try:
        micros = parse_usd(value)
    except MoneyError as exc:
        raise ValueError(str(exc)) from exc
    if micros < 0:
        raise ValueError("value must not be negative")
    return Decimal(value.strip())


_serialize_decimal = PlainSerializer(lambda d: format(d, "f"), return_type=str)
PositiveUsd = Annotated[Decimal, _serialize_decimal]
NonNegativeDecimal = Annotated[Decimal, _serialize_decimal]


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, str_strip_whitespace=False)


class Resources(StrictModel):
    gpu_type: Annotated[str, Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9][A-Za-z0-9 ._-]*$")]
    gpu_count: PositiveInt = 1
    container_disk_gb: PositiveInt
    temp_volume_gb: NonNegativeInt = 0


class Limits(StrictModel):
    max_runtime_minutes: PositiveInt
    max_total_usd: PositiveUsd
    max_hourly_rate_usd: PositiveUsd
    # Optional. Time allowed from the provisioning request until the workload has started;
    # never longer than the job's own runtime window, and capped by its deadline.
    startup_timeout_minutes: PositiveInt | None = None
    # Optional. Upper bound on the job's total output size, priced as transfer time and enforced
    # when outputs are collected.
    max_output_mb: PositiveInt | None = None

    @field_validator("max_total_usd", "max_hourly_rate_usd", mode="before")
    @classmethod
    def _money(cls, value: object) -> Decimal:
        return _money_positive(value)

    @model_validator(mode="after")
    def _startup_within_window(self) -> Limits:
        if self.startup_timeout_minutes is not None and self.startup_timeout_minutes > self.max_runtime_minutes:
            raise ValueError("startup_timeout_minutes may not exceed max_runtime_minutes: the startup timeout "
                             "never extends the authorised deadline")
        return self


class InputArtifact(StrictModel):
    path: RelPath
    sha256: Sha256
    size_bytes: NonNegativeInt


class OutputArtifact(StrictModel):
    path: RelPath
    required: StrictBool = True


class Checkpoints(StrictModel):
    path: RelPath
    interval_minutes: PositiveInt


class ModelCache(StrictModel):
    download_gb: NonNegativeDecimal = Decimal("0")
    persistent: StrictBool = False

    @field_validator("download_gb", mode="before")
    @classmethod
    def _gb(cls, value: object) -> Decimal:
        return _money_non_negative(value)


class Storage(StrictModel):
    persistent: StrictBool = False


class JobSpec(StrictModel):
    schema_version: Literal[1]
    name: Slug
    project: Slug
    image: str
    command: Annotated[list[Annotated[str, Field(max_length=4096)]], Field(min_length=1, max_length=64)]
    resources: Resources
    limits: Limits
    inputs: Annotated[list[InputArtifact], Field(max_length=256)] = []
    outputs: Annotated[list[OutputArtifact], Field(min_length=1, max_length=256)]
    checkpoints: Checkpoints | None = None
    model_cache: ModelCache = ModelCache()
    storage: Storage = Storage()
    env: Annotated[dict[str, Annotated[str, Field(max_length=4096)]], Field(max_length=64)] = {}

    @field_validator("schema_version", mode="before")
    @classmethod
    def _version(cls, value: object) -> object:
        if type(value) is not int or value not in SUPPORTED_SCHEMA_VERSIONS:
            raise ValueError(f"unsupported schema_version {value!r}; supported: {SUPPORTED_SCHEMA_VERSIONS}")
        return value

    @field_validator("image")
    @classmethod
    def _pinned_image(cls, value: str) -> str:
        if not _IMAGE.match(value):
            raise ValueError("image must be pinned by digest: name@sha256:<64 hex>")
        return value

    @field_validator("env")
    @classmethod
    def _env(cls, value: dict[str, str]) -> dict[str, str]:
        for key in value:
            if not _ENV_KEY.match(key):
                raise ValueError(f"invalid environment variable name: {key!r}")
            if key.startswith(_RESERVED_ENV_PREFIXES):
                raise ValueError(f"environment variable {key!r} uses a reserved prefix")
            if key in _RESERVED_ENV_NAMES:
                raise ValueError(f"environment variable {key!r} is reserved")
        return value

    @model_validator(mode="after")
    def _unique_paths(self) -> JobSpec:
        for label, items in (("inputs", self.inputs), ("outputs", self.outputs)):
            paths = [i.path for i in items]
            if len(paths) != len(set(paths)):
                raise ValueError(f"duplicate {label} paths")
        return self

    # ----------------------------------------------------------------- helpers
    def canonical_json(self) -> str:
        """Deterministic JSON used for hashing and idempotency comparisons."""
        return json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))

    @property
    def max_total_micros(self) -> int:
        return parse_usd(str(self.limits.max_total_usd))

    @property
    def max_hourly_rate_micros(self) -> int:
        return parse_usd(str(self.limits.max_hourly_rate_usd))


def load_job_spec(text: str) -> JobSpec:
    return JobSpec.model_validate_json(text)
