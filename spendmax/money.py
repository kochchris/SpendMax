"""Convert between decimal amounts (as Plaid sends them) and integer cents."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation


def to_cents(amount: Decimal | str | int | float) -> int:
    """Exact conversion to cents; raises ValueError on sub-cent precision.

    Floats go through str() so 12.3 becomes 1230, not 1229.
    """
    if isinstance(amount, bool):
        raise ValueError("bool is not an amount")
    try:
        value = Decimal(str(amount)) if isinstance(amount, float) else Decimal(amount)
    except InvalidOperation:
        raise ValueError(f"not a number: {amount!r}") from None
    if not value.is_finite():
        raise ValueError(f"not a finite amount: {amount!r}")
    cents = value * 100
    if cents != cents.to_integral_value():
        raise ValueError(f"more precision than cents: {amount!r}")
    return int(cents)


def format_cents(cents: int) -> str:
    """1234 -> '12.34', -5 -> '-0.05'."""
    sign = "-" if cents < 0 else ""
    whole, frac = divmod(abs(cents), 100)
    return f"{sign}{whole:,}.{frac:02d}"
