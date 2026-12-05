"""Conversion of a numeric value to the raw value of a DPT with a fixed resolution."""

from __future__ import annotations

from decimal import Decimal
from fractions import Fraction
import math
from typing import Any


def _to_fraction(value: Any) -> Fraction:
    """
    Return `value` as an exact fraction.

    A float is taken by its shortest decimal representation - 0.29 is 29/100,
    not the binary approximation 0.28999999999999998 - so the result is what
    the number reads as. Raises ValueError for anything that is not a finite number.
    """
    try:
        if isinstance(value, (int, str, Decimal)):
            decimal = Decimal(value)
        else:
            decimal = Decimal(repr(float(value)))
    except (ArithmeticError, TypeError, ValueError) as err:
        raise ValueError(f"Not a number: {value!r}") from err
    if not decimal.is_finite():
        raise ValueError(f"Not a finite number: {value!r}")
    return Fraction(decimal)


def value_to_raw(
    value: Any,
    *,
    resolution: int | float,
    raw_min: int,
    raw_max: int,
) -> int:
    """
    Return the raw value nearest to `value` for a DPT encoding `raw * resolution`.

    `value` may be an int, a float, a `Decimal` or a numeric string.
    The range `raw_min * resolution`..`raw_max * resolution` applies to `value`
    itself, before rounding: a value outside of it is not clamped to the limit.
    A value exactly halfway between two raw values is rounded away from zero.
    The computation is exact - there is no binary floating point error.

    Raises ValueError if `value` is not a finite number or out of range.
    """
    steps = _to_fraction(value) / _to_fraction(resolution)
    if not raw_min <= steps <= raw_max:
        raise ValueError(
            f"Value out of range {raw_min * resolution}..{raw_max * resolution}"
        )
    # round half away from zero; `round()` would round half to even
    return int(math.copysign(math.floor(abs(steps) + Fraction(1, 2)), steps))
