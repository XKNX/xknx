"""
RF medium information of cEMI L_Data frames - KNX v01.04.02 - External Message Interface 03.06.03 - §4.1.4.3.2.

It is mandatory for KNX RF frames and arrives with them over every cEMI interface
(KNX USB, KNXnet/IP tunnelling from an RF interface). A frame sent with this
information left void gets the Domain Address (or, for a system broadcast, the KNX
Serial Number) and the frame number of the interface.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import IntEnum

# cEMI additional information type "RF medium information" and its length
RF_MEDIUM_INFO_TYPE = 0x02
RF_MEDIUM_INFO_LENGTH = 8
# KNX Serial Number / Domain Address: void, the interface inserts its own
VOID_SERIAL_NUMBER_OR_DOMAIN_ADDRESS = bytes(6)
# Data Link Layer frame number: void, the interface inserts its own
VOID_FRAME_NUMBER = 0xFF
# valid frame numbers besides the void one; 8…254 are reserved
_MAX_FRAME_NUMBER = 7


class RFSignalStrength(IntEnum):
    """Received signal strength of an RF frame."""

    VOID = 0b00
    WEAK = 0b01
    MEDIUM = 0b10
    STRONG = 0b11


@dataclass(frozen=True, slots=True)
class RFMediumInfo:
    """
    RF medium information of a cEMI L_Data frame - KNX v01.04.02 - External Message Interface 03.06.03 - §4.1.4.3.2.

    `serial_number_or_domain_address` is the sender's KNX Serial Number when the
    frame is a system broadcast (the cEMI "system broadcast" flag is 0) and the
    Domain Address otherwise. `signal_strength` is measured by the interface on
    reception, `retransmitter_signal_strength` the lowest one a retransmitter saw.
    `frame_number` is 0…7, or 255 (void) for the interface's own one.
    """

    serial_number_or_domain_address: bytes = VOID_SERIAL_NUMBER_OR_DOMAIN_ADDRESS
    frame_number: int = VOID_FRAME_NUMBER
    route_last: bool = False
    signal_strength: RFSignalStrength = RFSignalStrength.VOID
    retransmitter_signal_strength: RFSignalStrength = RFSignalStrength.VOID
    battery_ok: bool = True
    unidirectional: bool = False

    @classmethod
    def from_knx(cls, data: bytes) -> RFMediumInfo:
        """
        Parse the 8 octets of the information (without type and length).

        The RF-Info octet: bit 7 Route Last, bit 6 unused in cEMI (always 0), bits 5…4
        the signal strength at the interface, bits 3…2 the lowest one of a
        retransmitter, bit 1 battery ok, bit 0 unidirectional sender - KNX v01.04.02 -
        External Message Interface 03.06.03 - §4.1.4.3.2.
        """
        if len(data) != RF_MEDIUM_INFO_LENGTH:
            raise ValueError(f"RF medium information has 8 octets, not {len(data)}")
        info = data[0]
        return cls(
            serial_number_or_domain_address=bytes(data[1:7]),
            frame_number=data[7],
            route_last=bool(info & 0x80),
            signal_strength=RFSignalStrength((info >> 4) & 0x03),
            retransmitter_signal_strength=RFSignalStrength((info >> 2) & 0x03),
            battery_ok=bool(info & 0x02),
            unidirectional=bool(info & 0x01),
        )

    def to_knx(self) -> bytes:
        """
        Serialize with type and length, as additional information of a cEMI frame.

        Raise ValueError for a frame number of 8…254, with which an interface
        discards the L_Data.req, and for a KNX Serial Number / Domain Address that
        is not 6 octets.
        """
        if len(self.serial_number_or_domain_address) != 6:
            raise ValueError(
                "A KNX Serial Number or Domain Address has 6 octets, not "
                f"{len(self.serial_number_or_domain_address)}"
            )
        if (
            not 0 <= self.frame_number <= _MAX_FRAME_NUMBER
            and self.frame_number != VOID_FRAME_NUMBER
        ):
            raise ValueError(
                f"RF frame number {self.frame_number} is reserved: 0…7 or 255 (void)"
            )
        info = (
            (0x80 if self.route_last else 0)
            | self.signal_strength << 4
            | self.retransmitter_signal_strength << 2
            | (0x02 if self.battery_ok else 0)
            | (0x01 if self.unidirectional else 0)
        )
        return (
            bytes((RF_MEDIUM_INFO_TYPE, RF_MEDIUM_INFO_LENGTH, info))
            + self.serial_number_or_domain_address
            + bytes((self.frame_number,))
        )


def check_rf_domain_address(rf_domain_address: bytes) -> bytes:
    """
    Return a Domain Address to set; raise ValueError when it is none.

    A Domain Address has 6 octets (PDT_GENERIC_06 - KNX v01.10.01 - Resources
    03.05.01 - §4.3.32), and 000000000000h is the void one ("no valid DoA" -
    KNX v01.04.02 - External Message Interface 03.06.03 - §4.1.4.3.2).
    """
    if len(rf_domain_address) != 6:
        raise ValueError(
            f"An RF Domain Address has 6 octets, not {len(rf_domain_address)}"
        )
    if rf_domain_address == VOID_SERIAL_NUMBER_OR_DOMAIN_ADDRESS:
        raise ValueError("The RF Domain Address 000000000000 is the void one")
    return bytes(rf_domain_address)
