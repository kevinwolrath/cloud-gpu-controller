from __future__ import annotations

import pytest

from cloud_gpu_controller.money import MoneyError, format_usd, parse_usd, rate_cost_micros


def test_parse_exact() -> None:
    assert parse_usd("0.75") == 750_000
    assert parse_usd("1") == 1_000_000
    assert parse_usd(2) == 2_000_000
    assert parse_usd("0.000001") == 1


@pytest.mark.parametrize("bad", [0.75, True, "abc", "NaN", "Infinity", "0.0000001"])
def test_parse_rejects(bad: object) -> None:
    with pytest.raises(MoneyError):
        parse_usd(bad)


def test_format_round_trip() -> None:
    for value in ("0.75", "10.00", "1.50", "0.000137"):
        assert parse_usd(format_usd(parse_usd(value))) == parse_usd(value)
    assert format_usd(750_000) == "0.75"
    assert format_usd(-1_500_000) == "-1.50"


def test_rate_cost_rounds_up() -> None:
    assert rate_cost_micros(750_000, 3600) == 750_000
    assert rate_cost_micros(750_000, 1) == 209  # 208.33 -> 209
    assert rate_cost_micros(750_000, 0) == 0
