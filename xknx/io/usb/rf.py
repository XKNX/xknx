"""
KNX RF through a KNX USB RF interface (mask 2311h).

The medium of an interface is the one of its mask version (Device Descriptor Type 0) -
KNX v02.01.01 - Configuration Procedures 03.05.03 - §3.13.2.2. On KNX RF every cEMI
L_Data.req is sent with the RF medium information left void (`xknx.cemi.RFMediumInfo`):
the interface then inserts its own Domain Address (or its own KNX Serial Number for a
system broadcast) and its own frame number - KNX v01.04.02 - External Message
Interface 03.06.03 - §4.1.4.3.2.
"""

from __future__ import annotations

from xknx.knxip.knxip_enum import KNXMedium

# the Medium Type digit of a mask version - KNX v01.10.01 - Resources 03.05.01 -
# §4.1.2.2 Table 7
_MASK_MEDIA = {
    0x0: KNXMedium.TP1,
    0x1: KNXMedium.PL110,
    0x2: KNXMedium.RF,
    0x5: KNXMedium.KNX_IP,
}


def medium_of_mask_version(mask_version: int | None) -> KNXMedium | None:
    """Return the medium of a mask version; None when it is unknown."""
    if mask_version is None:
        return None
    return _MASK_MEDIA.get((mask_version >> 12) & 0x0F)


def medium_of_medium_type(medium_type: bytes) -> KNXMedium | None:
    """
    Return the medium of a PID_MEDIUM_TYPE value; None unless it names exactly one.

    PDT_BITSET16 in DPT_Media encoding - KNX v01.10.01 - Resources 03.05.01 - §4.7.1,
    KNX v02.02.01 - Datapoint Types 03.07.02 - §8.3.1: bit 1 TP1, bit 2 PL110, bit 4
    RF, bit 5 KNX IP. A cEMI server connected to several media is not one of the
    KNX USB interface profiles.
    """
    if len(medium_type) != 2:
        return None
    value = int.from_bytes(medium_type, "big")
    media = [medium for medium in KNXMedium if value & medium.value]
    if len(media) != 1 or value & ~media[0].value:
        return None
    return media[0]
