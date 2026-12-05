"""Unit test for KNX 2 byte signed objects."""

from decimal import Decimal
import struct
from typing import Any
from unittest.mock import patch

import pytest

from xknx.dpt import (
    DPT2ByteSigned,
    DPTArray,
    DPTDeltaTime10Msec,
    DPTDeltaTime100Msec,
    DPTPercentV16,
    DPTValue2Count,
)
from xknx.exceptions import ConversionError, CouldNotParseTelegram


class TestDPT2ByteSigned:
    """Test class for KNX 2 byte signed objects."""

    def test_signed_settings(self) -> None:
        """Test members of DPT2ByteSigned."""
        assert DPT2ByteSigned.value_min == -32768
        assert DPT2ByteSigned.value_max == 32767

    def test_signed_assert_min_exceeded(self) -> None:
        """Test initialization of DPT2ByteSigned with wrong value (Underflow)."""
        with pytest.raises(ConversionError):
            DPT2ByteSigned.to_knx(-32769)

    def test_signed_to_knx_exceed_limits(self) -> None:
        """Test initialization of DPT2ByteSigned with wrong value (Overflow)."""
        with pytest.raises(ConversionError):
            DPT2ByteSigned.to_knx(32768)

    def test_signed_value_max_value(self) -> None:
        """Test DPT2ByteSigned parsing and streaming."""
        assert DPT2ByteSigned.to_knx(32767) == DPTArray((0x7F, 0xFF))
        assert DPT2ByteSigned.from_knx(DPTArray((0x7F, 0xFF))) == 32767

    def test_signed_value_min_value(self) -> None:
        """Test DPT2ByteSigned parsing and streaming with null values."""
        assert DPT2ByteSigned.to_knx(-20480) == DPTArray((0xB0, 0x00))
        assert DPT2ByteSigned.from_knx(DPTArray((0xB0, 0x00))) == -20480

    def test_signed_value_0123(self) -> None:
        """Test DPT2ByteSigned parsing and streaming."""
        assert DPT2ByteSigned.to_knx(291) == DPTArray((0x01, 0x23))
        assert DPT2ByteSigned.from_knx(DPTArray((0x01, 0x23))) == 291

    def test_signed_wrong_value_from_knx(self) -> None:
        """Test DPT2ByteSigned parsing with wrong value."""
        with pytest.raises(CouldNotParseTelegram):
            DPT2ByteSigned.from_knx(DPTArray((0xFF, 0x4E, 0x12)))

    def test_from_knx_unpack_error(self) -> None:
        """Test DPT2ByteSigned parsing with unpack error."""
        with patch("struct.unpack") as unpack_mock:
            unpack_mock.side_effect = struct.error()
            with pytest.raises(ConversionError):
                DPT2ByteSigned.from_knx(DPTArray((0x01, 0x23)))

    def test_to_knx_pack_error(self) -> None:
        """Test serializing DPT2ByteSigned with pack error."""
        with patch("struct.pack") as pack_mock:
            pack_mock.side_effect = struct.error()
            with pytest.raises(ConversionError):
                DPT2ByteSigned.to_knx(1234)


def _payload(raw: int) -> DPTArray:
    """Return the payload of a signed raw value."""
    return DPTArray(struct.pack(">h", raw))


class TestDPT2ByteSignedToKnx:
    """Test value to raw conversion of DPT 8.xxx."""

    @pytest.mark.parametrize(
        ("value", "raw"),
        [
            (0, 0),
            (0.004, 0),
            (-0.004, 0),
            (0.005, 1),  # halfway is rounded away from zero - not to even
            (-0.005, -1),
            (0.015, 2),
            (-0.015, -2),
            (0.025, 3),
            (-0.025, -3),
            (0.28, 28),
            (0.284, 28),
            (0.285, 29),
            (0.29, 29),  # 0.29 / 0.01 == 28.999999999999996
            (-0.29, -29),
            (-0.285, -29),
            (-0.284, -28),
            (0.57, 57),  # 0.57 / 0.01 == 56.99999999999999
            (1.15, 115),  # 1.15 / 0.01 == 114.99999999999999
            ("0.29", 29),
            ("-0.285", -29),
            (Decimal("0.2849"), 28),
            (100, 10_000),
            (-301.61, -30_161),
            (327.67, 32_767),
            (327.665, 32_767),
            (-327.68, -32_768),
            (-327.675, -32_768),
        ],
    )
    def test_percent_v16(self, value: Any, raw: int) -> None:
        """Test DPT 8.010 encodes the nearest multiple of 0.01 %."""
        assert DPTPercentV16.to_knx(value) == _payload(raw)

    @pytest.mark.parametrize(
        ("value", "raw"),
        [
            (4, 0),
            (-4, 0),
            (5, 1),
            (-5, -1),
            (15, 2),
            (-15, -2),
            (19, 2),
            (-19, -2),
            (25, 3),
            (-25, -3),
            (327_665, 32_767),
            (327_670, 32_767),
            (-327_675, -32_768),
            (-327_680, -32_768),
        ],
    )
    def test_resolution_10(self, value: Any, raw: int) -> None:
        """Test DPT 8.003 encodes the nearest multiple of 10 ms."""
        assert DPTDeltaTime10Msec.to_knx(value) == _payload(raw)

    @pytest.mark.parametrize(
        ("value", "raw"),
        [
            (49, 0),
            (-49, 0),
            (50, 1),
            (-50, -1),
            (150, 2),
            (-150, -2),
            (3_276_700, 32_767),
            (-3_276_800, -32_768),
        ],
    )
    def test_resolution_100(self, value: Any, raw: int) -> None:
        """Test DPT 8.004 encodes the nearest multiple of 100 ms."""
        assert DPTDeltaTime100Msec.to_knx(value) == _payload(raw)

    @pytest.mark.parametrize(
        ("value", "raw"),
        [
            (0.4, 0),
            (-0.4, 0),
            (0.5, 1),
            (-0.5, -1),
            (1.5, 2),
            (-1.5, -2),
            (2.5, 3),
            (-2.5, -3),
            ("1.5", 2),
            ("-38", -38),
            (True, 1),
            (32_766.5, 32_767),
            (32_767.0, 32_767),
            (-32_767.5, -32_768),
            (-32_768.0, -32_768),
        ],
    )
    def test_resolution_1(self, value: Any, raw: int) -> None:
        """Test a float is rounded to the nearest integer for DPTs of resolution 1."""
        assert DPTValue2Count.to_knx(value) == _payload(raw)

    @pytest.mark.parametrize(
        ("transcoder", "value"),
        [
            # the range applies to the value, not to the rounded raw value
            (DPTPercentV16, 327.671),
            (DPTPercentV16, 327.674),
            (DPTPercentV16, 327.68),
            (DPTPercentV16, -327.681),
            (DPTPercentV16, -327.684),
            (DPTPercentV16, -327.69),
            (DPTDeltaTime10Msec, 327_671),
            (DPTDeltaTime10Msec, 327_674),
            (DPTDeltaTime10Msec, -327_681),
            (DPTDeltaTime10Msec, -327_684),
            (DPTDeltaTime100Msec, 3_276_701),
            (DPTDeltaTime100Msec, -3_276_801),
            (DPTValue2Count, 32_767.4),
            (DPTValue2Count, 32_768),
            (DPTValue2Count, -32_768.4),
            (DPTValue2Count, -32_769),
            (DPTValue2Count, float("inf")),
            (DPTValue2Count, float("-inf")),
            (DPTValue2Count, float("nan")),
            (DPTValue2Count, "inf"),
            (DPTValue2Count, "nan"),
            (DPTValue2Count, Decimal("NaN")),
            (DPTValue2Count, Decimal("sNaN")),
            (DPTValue2Count, 1e400),
            (DPTValue2Count, ""),
            (DPTValue2Count, "a"),
            (DPTValue2Count, "1/2"),
            (DPTValue2Count, None),
            (DPTValue2Count, [1]),
            (DPTValue2Count, 1 + 0j),
        ],
    )
    def test_invalid(self, transcoder: type[DPT2ByteSigned], value: Any) -> None:
        """Test every invalid value raises ConversionError."""
        with pytest.raises(ConversionError):
            transcoder.to_knx(value)

    @pytest.mark.parametrize(
        "transcoder",
        [DPTValue2Count, DPTDeltaTime10Msec, DPTDeltaTime100Msec, DPTPercentV16],
    )
    @pytest.mark.parametrize(
        "raw", [-32_768, -32_767, -29, -1, 0, 1, 2, 3, 29, 57, 115, 32_766, 32_767]
    )
    def test_round_trip(self, transcoder: type[DPT2ByteSigned], raw: int) -> None:
        """Test from_knx is unchanged and to_knx returns the raw value it came from."""
        value = transcoder.from_knx(_payload(raw))
        assert value == raw * transcoder.resolution
        assert transcoder.to_knx(value) == _payload(raw)

    def test_percent_v16_from_knx(self) -> None:
        """Test DPT 8.010 parsing."""
        assert DPTPercentV16.from_knx(DPTArray((0x00, 0x1D))) == 0.29
        assert DPTPercentV16.from_knx(DPTArray((0xFF, 0xE3))) == -0.29
        assert DPTPercentV16.from_knx(DPTArray((0x7F, 0xFF))) == 327.67
        assert DPTPercentV16.from_knx(DPTArray((0x80, 0x00))) == -327.68

    def test_percent_v16_every_raw_value_round_trips(self) -> None:
        """Test every value DPT 8.010 parses is serialized to where it came from."""
        for raw in range(-32_768, 32_768):
            payload = _payload(raw)
            assert DPTPercentV16.to_knx(DPTPercentV16.from_knx(payload)) == payload
