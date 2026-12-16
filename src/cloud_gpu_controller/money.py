"""Exact money handling.

All amounts are integers in micro-US-dollars (1 USD = 1_000_000 micros). Floats are never
accepted as input; decimal strings are parsed exactly and rejected if they carry more
precision than a micro-dollar.
"""

from __future__ import annotations

from decimal import ROUND_CEILING, Decimal, InvalidOperation

MICROS_PER_USD = 1_000_000


class MoneyError(ValueError):
    pass


def parse_usd(value: object) -> int:
    """Parse a decimal string (or int/Decimal) of US dollars into micros, exactly."""
    if isinstance(value, bool) or isinstance(value, float):
        raise MoneyError("money must be a decimal string, not a float or bool")
    if isinstance(value, int):
        return value * MICROS_PER_USD
    try:
        dec = Decimal(str(value).strip())
    except (InvalidOperation, ValueError) as exc:
        raise MoneyError(f"invalid money amount: {value!r}") from exc
    if not dec.is_finite():
        raise MoneyError(f"invalid money amount: {value!r}")
    micros = dec * MICROS_PER_USD
    if micros != micros.to_integral_value():
        raise MoneyError(f"more precision than one micro-dollar: {value!r}")
    return int(micros)


def format_usd(micros: int) -> str:
    sign = "-" if micros < 0 else ""
    micros = abs(micros)
    whole, frac = divmod(micros, MICROS_PER_USD)
    text = f"{whole}.{frac:06d}".rstrip("0")
    if text.endswith("."):
        text += "00"
    elif len(text.split(".")[1]) == 1:
        text += "0"
    return sign + text


def rate_cost_micros(hourly_rate_micros: int, seconds: int) -> int:
    """Cost of running at an hourly rate for whole seconds, rounded up (fail towards caution)."""
    if seconds <= 0:
        return 0
    return int((Decimal(hourly_rate_micros) * seconds / 3600).to_integral_value(rounding=ROUND_CEILING))


def ceil_div(a: int, b: int) -> int:
    return -(-a // b)
