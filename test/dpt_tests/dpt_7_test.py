"""Unit test for KNX 2 byte objects."""

from decimal import Decimal
from typing import Any

import pytest

from xknx.dpt import (
    DPT2ByteUnsigned,
    DPT2Ucount,
    DPTArray,
    DPTTimePeriod10Msec,
    DPTTimePeriod100Msec,
    DPTUElCurrentmA,
)
from xknx.exceptions import ConversionError, CouldNotParseTelegram


class TestDPT2byte:
    """Test class for KNX 2 byte objects."""

    #
    # DPTUElCurrentmA
    #
    def test_current_settings(self) -> None:
        """Test members of DPTUElCurrentmA."""
        assert DPTUElCurrentmA.value_min == 0
        assert DPTUElCurrentmA.value_max == 65535
        assert DPTUElCurrentmA.unit == "mA"
        assert DPTUElCurrentmA.resolution == 1

    def test_current_assert_min_exceeded(self) -> None:
        """Test initialization of DPTUElCurrentmA with wrong value (Underflow)."""
        with pytest.raises(ConversionError):
            DPTUElCurrentmA.to_knx(-1)

    def test_current_to_knx_exceed_limits(self) -> None:
        """Test initialization of DPTUElCurrentmA with wrong value (Overflow)."""
        with pytest.raises(ConversionError):
            DPTUElCurrentmA.to_knx(65536)

    def test_current_value_max_value(self) -> None:
        """Test DPTUElCurrentmA parsing and streaming."""
        assert DPTUElCurrentmA.to_knx(65535) == DPTArray((0xFF, 0xFF))
        assert DPTUElCurrentmA.from_knx(DPTArray((0xFF, 0xFF))) == 65535

    def test_current_value_min_value(self) -> None:
        """Test DPTUElCurrentmA parsing and streaming with null values."""
        assert DPTUElCurrentmA.to_knx(0) == DPTArray((0x00, 0x00))
        assert DPTUElCurrentmA.from_knx(DPTArray((0x00, 0x00))) == 0

    def test_current_value_38(self) -> None:
        """Test DPTUElCurrentmA parsing and streaming 38mA."""
        assert DPTUElCurrentmA.to_knx(38) == DPTArray((0x00, 0x26))
        assert DPTUElCurrentmA.from_knx(DPTArray((0x00, 0x26))) == 38

    def test_current_value_78(self) -> None:
        """Test DPTUElCurrentmA parsing and streaming 78mA."""
        assert DPTUElCurrentmA.to_knx(78) == DPTArray((0x00, 0x4E))
        assert DPTUElCurrentmA.from_knx(DPTArray((0x00, 0x4E))) == 78

    def test_current_value_1234(self) -> None:
        """Test DPTUElCurrentmA parsing and streaming 4660mA."""
        assert DPTUElCurrentmA.to_knx(4660) == DPTArray((0x12, 0x34))
        assert DPTUElCurrentmA.from_knx(DPTArray((0x12, 0x34))) == 4660

    def test_current_wrong_value_from_knx(self) -> None:
        """Test DPTUElCurrentmA parsing with wrong value."""
        with pytest.raises(CouldNotParseTelegram):
            DPTUElCurrentmA.from_knx(DPTArray((0xFF, 0x4E, 0x12)))


class TestDPT2ByteUnsignedToKnx:
    """Test value to raw conversion of DPT 7.xxx."""

    @pytest.mark.parametrize(
        ("value", "raw"),
        [
            (0, 0),
            (4, 0),
            (5, 1),  # halfway is rounded away from zero - not to even
            (14, 1),
            (15, 2),
            (19, 2),
            (20, 2),
            (24.99, 2),
            (25, 3),
            (25.0, 3),
            ("25", 3),
            ("24.9", 2),
            (Decimal("14.999"), 1),
            (655_344, 0xFFFE),
            (655_345, 0xFFFF),
            (655_350, 0xFFFF),
            (655_350.0, 0xFFFF),
        ],
    )
    def test_resolution_10(self, value: Any, raw: int) -> None:
        """Test DPT 7.003 encodes the nearest multiple of 10 ms."""
        assert DPTTimePeriod10Msec.to_knx(value) == DPTArray((raw >> 8, raw & 0xFF))

    @pytest.mark.parametrize(
        ("value", "raw"),
        [
            (49, 0),
            (50, 1),
            (149.9, 1),
            (150, 2),
            (6_553_450, 0xFFFF),
            (6_553_500, 0xFFFF),
        ],
    )
    def test_resolution_100(self, value: Any, raw: int) -> None:
        """Test DPT 7.004 encodes the nearest multiple of 100 ms."""
        assert DPTTimePeriod100Msec.to_knx(value) == DPTArray((raw >> 8, raw & 0xFF))

    @pytest.mark.parametrize(
        ("value", "raw"),
        [
            (0, 0),
            (0.4, 0),
            (0.5, 1),
            (1.4, 1),
            (1.5, 2),
            (2.5, 3),
            ("1.5", 2),
            ("38", 38),
            (True, 1),
            (65_534.5, 0xFFFF),
            (65_535, 0xFFFF),
            (65_535.0, 0xFFFF),
        ],
    )
    def test_resolution_1(self, value: Any, raw: int) -> None:
        """Test a float is rounded to the nearest integer for DPTs of resolution 1."""
        assert DPT2Ucount.to_knx(value) == DPTArray((raw >> 8, raw & 0xFF))

    @pytest.mark.parametrize(
        ("transcoder", "value"),
        [
            # the range applies to the value, not to the rounded raw value
            (DPTTimePeriod10Msec, -1),
            (DPTTimePeriod10Msec, -5),
            (DPTTimePeriod10Msec, -0.001),
            (DPTTimePeriod10Msec, 655_350.001),
            (DPTTimePeriod10Msec, 655_351),
            (DPTTimePeriod10Msec, 655_354),
            (DPTTimePeriod10Msec, 655_360),
            (DPTTimePeriod100Msec, -50),
            (DPTTimePeriod100Msec, 6_553_501),
            (DPT2Ucount, -0.4),
            (DPT2Ucount, "-0.4"),
            (DPT2Ucount, 65_535.4),
            (DPT2Ucount, 65_536),
            (DPT2Ucount, float("inf")),
            (DPT2Ucount, float("-inf")),
            (DPT2Ucount, float("nan")),
            (DPT2Ucount, "inf"),
            (DPT2Ucount, "nan"),
            (DPT2Ucount, Decimal("NaN")),
            (DPT2Ucount, Decimal("sNaN")),
            (DPT2Ucount, 1e400),
            (DPT2Ucount, ""),
            (DPT2Ucount, "a"),
            (DPT2Ucount, "1/2"),
            (DPT2Ucount, None),
            (DPT2Ucount, [1]),
            (DPT2Ucount, 1 + 0j),
        ],
    )
    def test_invalid(self, transcoder: type[DPT2ByteUnsigned], value: Any) -> None:
        """Test every invalid value raises ConversionError."""
        with pytest.raises(ConversionError):
            transcoder.to_knx(value)

    @pytest.mark.parametrize(
        "transcoder", [DPT2Ucount, DPTTimePeriod10Msec, DPTTimePeriod100Msec]
    )
    @pytest.mark.parametrize("raw", [0, 1, 2, 3, 29, 0x7FFF, 0xFFFE, 0xFFFF])
    def test_round_trip(self, transcoder: type[DPT2ByteUnsigned], raw: int) -> None:
        """Test from_knx is exact and to_knx returns the raw value it came from."""
        payload = DPTArray((raw >> 8, raw & 0xFF))
        value = transcoder.from_knx(payload)
        assert value == raw * transcoder.resolution
        assert isinstance(value, int)
        assert transcoder.to_knx(value) == payload
