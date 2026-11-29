"""Tests for KNX RF through KNX USB RF interfaces."""

import asyncio
from collections.abc import Callable
import logging
from typing import Any
from unittest.mock import Mock

import pytest

from xknx import XKNX
from xknx.cemi import CEMIFrame, RFMediumInfo
from xknx.core import XknxConnectionState
from xknx.dpt import DPTBinary
from xknx.exceptions import CommunicationError
from xknx.io import ConnectionConfig, ConnectionType, USBConfig
from xknx.io.usb import USBTunnel, tunnel as usb_tunnel
from xknx.io.usb.const import DeviceFeature
from xknx.io.usb.rf import medium_of_mask_version, medium_of_medium_type
from xknx.knxip.knxip_enum import KNXMedium
from xknx.telegram import GroupAddress, IndividualAddress, Telegram
from xknx.telegram.apci import GroupValueWrite

from .conftest import FakeHIDModule
from .tunnel_test import GROUP_WRITE

DOMAIN_ADDRESS = bytes.fromhex("00fa12345678")
NEW_DOMAIN_ADDRESS = bytes.fromhex("00fa00000042")
OTHER_DOMAIN_ADDRESS = bytes.fromhex("00fa00000043")
# an L_Data.ind of a group write 1/2/3 from 1.1.5 with RF medium information: strong
# signal, battery ok, Domain Address, LFN 3
RF_GROUP_WRITE_IND = bytes.fromhex("290a 0208 32 00fa12345678 03 bce011050a0301 0081")
# the same as a cEMI server is specified to map it from KNX RF: FT = 0 (extended) and
# the NPDU length 'L' void (00h) - KNX v01.04.02 - External Message Interface 03.06.03 -
# §4.1.5.4.3
SPEC_RF_GROUP_WRITE_IND = bytes.fromhex(
    "290a 0208 32 00fa12345678 03 3ce011050a0300 0081"
)
VOID_RF_INFO = bytes.fromhex("0208 02 000000000000 ff")


async def _until(condition: Callable[[], bool], timeout: float = 2.0) -> None:
    """Wait for something done by the reader thread - it can't set an asyncio.Event."""
    async with asyncio.timeout(timeout):
        while not condition():  # noqa: ASYNC110
            await asyncio.sleep(0.01)


class _KeptProperties(dict[tuple[int, int], bytes]):
    """Properties of which the interface keeps some values when they are written."""

    def __init__(self, properties: dict[tuple[int, int], bytes], *kept: Any) -> None:
        """Initialize _KeptProperties with the keys whose values are kept."""
        super().__init__(properties)
        self.kept = set(kept)

    def __setitem__(self, key: tuple[int, int], value: bytes) -> None:
        """Store a written value unless the interface keeps its own."""
        if key not in self.kept:
            super().__setitem__(key, value)


@pytest.fixture(autouse=True)
def short_timeouts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Don't wait long for answers the fake interface doesn't give."""
    monkeypatch.setattr(usb_tunnel, "DEVICE_FEATURE_GET_TIMEOUT", 0.2)
    monkeypatch.setattr(usb_tunnel, "LOCAL_MANAGEMENT_TIMEOUT", 0.2)


def rf_interface(fake_hid: FakeHIDModule) -> None:
    """Make the simulated interface an RF interface (mask 2311h)."""
    interface = fake_hid.interface
    interface.features[DeviceFeature.DEVICE_DESCRIPTOR_TYPE_0] = b"\x23\x11"
    interface.properties[(19, 56)] = DOMAIN_ADDRESS


def domain_address_writes(fake_hid: FakeHIDModule) -> list[bytes]:
    """Return the M_PropWrite.req of PID_RF_DOMAIN_ADDRESS the host sent."""
    return [
        frame
        for frame in fake_hid.interface.written_cemi()
        if frame[0] == 0xF6 and frame[4] in (56, 82)
    ]


def _tunnel(rf_domain_address: bytes | None = None) -> USBTunnel:
    """Create a tunnel."""
    return USBTunnel(
        XKNX(),
        cemi_received_callback=Mock(),
        auto_reconnect=False,
        rf_domain_address=rf_domain_address,
    )


class TestMedium:
    """Test the medium of an interface."""

    @pytest.mark.parametrize(
        ("mask_version", "medium"),
        [
            (0x2311, KNXMedium.RF),
            (0x2705, KNXMedium.RF),
            (0x07B0, KNXMedium.TP1),
            (0x0310, KNXMedium.TP1),
            (0x1310, KNXMedium.PL110),
            (0x5705, KNXMedium.KNX_IP),
            (0x9999, None),
            (None, None),
        ],
    )
    def test_medium_of_mask_version(
        self, mask_version: int | None, medium: KNXMedium | None
    ) -> None:
        """Test the medium comes from the Medium Type digit of the mask version."""
        assert medium_of_mask_version(mask_version) is medium

    @pytest.mark.parametrize(
        ("medium_type", "medium"),
        [
            ("0002", KNXMedium.TP1),
            ("0004", KNXMedium.PL110),
            ("0010", KNXMedium.RF),
            ("0020", KNXMedium.KNX_IP),
            # several media, none, reserved bits, the wrong size
            ("0012", None),
            ("0000", None),
            ("0011", None),
            ("8010", None),
            ("10", None),
        ],
    )
    def test_medium_of_medium_type(
        self, medium_type: str, medium: KNXMedium | None
    ) -> None:
        """Test the medium of a PID_MEDIUM_TYPE value names exactly one medium."""
        assert medium_of_medium_type(bytes.fromhex(medium_type)) is medium

    async def test_medium_type_without_feature(self, fake_hid: FakeHIDModule) -> None:
        """Test PID_MEDIUM_TYPE is read when Device Feature 02 is missing."""
        rf_interface(fake_hid)
        interface = fake_hid.interface
        del interface.features[DeviceFeature.DEVICE_DESCRIPTOR_TYPE_0]
        interface.properties[(8, 51)] = b"\x00\x10"
        tunnel = _tunnel()
        await tunnel.connect()
        assert bytes.fromhex("fc000801331001") in interface.written_cemi()
        assert tunnel.info is not None
        assert tunnel.info.mask_version is None
        assert tunnel.info.medium is KNXMedium.RF
        assert tunnel.info.rf_domain_address == DOMAIN_ADDRESS
        await tunnel.send_cemi(GROUP_WRITE)
        assert interface.written_cemi()[-1][2:12] == VOID_RF_INFO
        await tunnel.disconnect()

    async def test_medium_type_not_read_with_feature(
        self, fake_hid: FakeHIDModule
    ) -> None:
        """Test PID_MEDIUM_TYPE is not read when the mask version is known."""
        tunnel = _tunnel()
        await tunnel.connect()
        assert bytes.fromhex("fc000801331001") not in fake_hid.interface.written_cemi()
        await tunnel.disconnect()

    @pytest.mark.parametrize("medium_type", [None, b"\x00\x12"])
    async def test_unknown(
        self,
        fake_hid: FakeHIDModule,
        medium_type: bytes | None,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Test an interface whose medium is unknown sends frames as they are."""
        interface = fake_hid.interface
        del interface.features[DeviceFeature.DEVICE_DESCRIPTOR_TYPE_0]
        if medium_type is not None:
            interface.properties[(8, 51)] = medium_type
        tunnel = _tunnel()
        with caplog.at_level(logging.DEBUG, logger="xknx.log"):
            await tunnel.connect()
        assert "medium of KNX USB interface" in caplog.text
        assert tunnel.info is not None
        assert tunnel.info.medium is None
        await tunnel.send_cemi(GROUP_WRITE)
        assert interface.written_cemi()[-1] == GROUP_WRITE.to_knx()
        with pytest.raises(CommunicationError, match="no KNX RF interface"):
            await tunnel.set_rf_domain_address(NEW_DOMAIN_ADDRESS)
        await tunnel.disconnect()

    async def test_unknown_mask_digit(self, fake_hid: FakeHIDModule) -> None:
        """Test an unknown Medium Type digit is reported as unknown."""
        fake_hid.interface.features[DeviceFeature.DEVICE_DESCRIPTOR_TYPE_0] = (
            b"\x93\x11"
        )
        tunnel = _tunnel()
        await tunnel.connect()
        assert tunnel.info is not None
        assert tunnel.info.medium is None
        await tunnel.send_cemi(GROUP_WRITE)
        assert fake_hid.interface.written_cemi()[-1] == GROUP_WRITE.to_knx()
        await tunnel.disconnect()


class TestRFInterface:
    """Test USBTunnel with a simulated KNX USB RF interface (mask 2311h)."""

    async def test_connect_send_and_receive(self, fake_hid: FakeHIDModule) -> None:
        """Test the Domain Address is read and frames are sent with RF medium information."""
        rf_interface(fake_hid)
        cemi_received = Mock()
        xknx = XKNX()
        tunnel = USBTunnel(
            xknx, cemi_received_callback=cemi_received, auto_reconnect=False
        )
        await tunnel.connect()
        interface = fake_hid.interface
        # PID_RF_DOMAIN_ADDRESS, then PID_RF_MULTI_TYPE of the RF Medium Object, after the
        # other properties
        assert interface.written_cemi()[-2:] == [
            bytes.fromhex("fc001301381001"),
            bytes.fromhex("fc001301331001"),
        ]
        info = tunnel.info
        assert info is not None
        assert info.medium is KNXMedium.RF
        assert info.rf_domain_address == DOMAIN_ADDRESS
        # a KNX RF Ready interface has no PID_RF_MULTI_TYPE
        assert not info.rf_multi

        await tunnel.send_cemi(GROUP_WRITE)
        request = GROUP_WRITE.to_knx()
        sent = interface.written_cemi()[-1]
        assert sent == bytes((0x11, len(VOID_RF_INFO))) + VOID_RF_INFO + request[2:]
        # the frame of the caller is left as it is
        assert GROUP_WRITE.to_knx() == request
        # the confirmation, with the information, is passed on
        await _until(lambda: cemi_received.call_count == 1)
        confirmation = CEMIFrame.from_knx(cemi_received.call_args.args[0])
        assert confirmation.info.rf_medium_info() == RFMediumInfo()
        assert xknx.current_address == IndividualAddress("1.0.2")

        interface.send_cemi(RF_GROUP_WRITE_IND)
        await _until(lambda: cemi_received.call_count == 2)
        assert cemi_received.call_args.args[0] == RF_GROUP_WRITE_IND
        await tunnel.disconnect()

    async def test_rf_medium_info_kept(self, fake_hid: FakeHIDModule) -> None:
        """Test a frame that has RF medium information is sent with it."""
        rf_interface(fake_hid)
        tunnel = _tunnel()
        await tunnel.connect()
        own = RFMediumInfo(serial_number_or_domain_address=NEW_DOMAIN_ADDRESS)
        cemi = CEMIFrame.from_knx(GROUP_WRITE.to_knx())
        cemi.info = cemi.info.with_rf_medium_info(own)
        await tunnel.send_cemi(cemi)
        sent = CEMIFrame.from_knx(fake_hid.interface.written_cemi()[-1])
        assert sent.info.rf_medium_info() == own
        await tunnel.disconnect()

    async def test_domain_address_in_the_device_object(
        self, fake_hid: FakeHIDModule
    ) -> None:
        """Test the Device Object is read when the RF Medium Object gives none."""
        rf_interface(fake_hid)
        interface = fake_hid.interface
        interface.properties[(19, 56)] = bytes(5)
        interface.properties[(0, 82)] = DOMAIN_ADDRESS
        tunnel = _tunnel()
        await tunnel.connect()
        assert interface.written_cemi()[-3:-1] == [
            bytes.fromhex("fc001301381001"),
            bytes.fromhex("fc000001521001"),
        ]
        assert tunnel.info is not None
        assert tunnel.info.rf_domain_address == DOMAIN_ADDRESS
        await tunnel.disconnect()

    @pytest.mark.parametrize(("value", "rf_multi"), [(b"\x01", True), (b"\x00", False)])
    async def test_rf_multi_type(
        self, fake_hid: FakeHIDModule, value: bytes, rf_multi: bool
    ) -> None:
        """Test whether an RF interface operates as a KNX RF Multi device."""
        rf_interface(fake_hid)
        fake_hid.interface.properties[(19, 51)] = value
        tunnel = _tunnel()
        await tunnel.connect()
        assert tunnel.info is not None
        assert tunnel.info.rf_multi is rf_multi
        await tunnel.disconnect()

    async def test_domain_address_unknown(
        self, fake_hid: FakeHIDModule, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Test an RF interface whose Domain Address can't be read still connects."""
        rf_interface(fake_hid)
        del fake_hid.interface.properties[(19, 56)]
        tunnel = _tunnel()
        with caplog.at_level(logging.WARNING, logger="xknx.log"):
            await tunnel.connect()
        assert "Could not read the RF Domain Address" in caplog.text
        assert tunnel.info is not None
        assert tunnel.info.medium is KNXMedium.RF
        assert tunnel.info.rf_domain_address is None
        # frames are sent with the interface's own Domain Address
        await tunnel.send_cemi(GROUP_WRITE)
        assert fake_hid.interface.written_cemi()[-1][2:12] == VOID_RF_INFO
        await tunnel.disconnect()

    async def test_tp1_interface(self, fake_hid: FakeHIDModule) -> None:
        """Test a TP1 interface sends frames as they are and reads no Domain Address."""
        tunnel = _tunnel()
        await tunnel.connect()
        assert tunnel.info is not None
        assert tunnel.info.medium is KNXMedium.TP1
        assert tunnel.info.rf_domain_address is None
        await tunnel.send_cemi(GROUP_WRITE)
        assert fake_hid.interface.written_cemi()[-1] == GROUP_WRITE.to_knx()
        assert not any(
            frame.startswith(bytes.fromhex("fc0013"))
            for frame in fake_hid.interface.written_cemi()
        )
        await tunnel.disconnect()

    def test_domain_address_checked(self) -> None:
        """Test the Domain Address to set has 6 octets and is not the void one."""
        with pytest.raises(ValueError, match="6 octets"):
            _tunnel(b"\x01\x02")
        with pytest.raises(ValueError, match="void"):
            _tunnel(bytes(6))


class TestRFFramesAsSpecified:
    """Test frames in the form an RF cEMI server is specified to send (FT = 0, 'L' = 00h)."""

    @pytest.mark.parametrize("threaded", [False, True])
    async def test_send_and_receive(
        self, fake_hid: FakeHIDModule, threaded: bool
    ) -> None:
        """Test the L_Data.con confirms a telegram and an L_Data.ind is received."""
        rf_interface(fake_hid)
        interface = fake_hid.interface
        xknx = XKNX(
            connection_config=ConnectionConfig(
                connection_type=ConnectionType.USB,
                threaded=threaded,
                auto_reconnect=False,
            )
        )
        await xknx.connection_manager.register_loop()
        await xknx.knxip_interface.start()
        try:
            await _until(
                lambda: xknx.connection_manager.state is XknxConnectionState.CONNECTED
            )
            # from now on the L_Data.con is sent here, in the specified form
            interface.answers = False
            sent_before = len(interface.written_cemi())

            async def confirm() -> None:
                await _until(lambda: len(interface.written_cemi()) > sent_before)
                request = interface.written_cemi()[-1]
                assert request[0] == 0x11
                interface.send_cemi(
                    bytes.fromhex("2e0a 0208 02 00fa12345678 05")
                    + bytes((request[12] & 0x7F,))
                    + request[13:18]
                    + b"\x00"
                    + request[19:]
                )

            await asyncio.gather(
                xknx.cemi_handler.send_telegram(
                    Telegram(
                        destination_address=GroupAddress("1/2/3"),
                        payload=GroupValueWrite(DPTBinary(1)),
                    )
                ),
                confirm(),
            )
            assert xknx.connection_manager.cemi_count_incoming_error == 0

            interface.send_cemi(SPEC_RF_GROUP_WRITE_IND)
            await _until(lambda: xknx.telegrams.qsize() == 1)
            telegram = xknx.telegrams.get_nowait()
            assert telegram.source_address == IndividualAddress("1.1.5")
            assert telegram.destination_address == GroupAddress("1/2/3")
            assert telegram.payload == GroupValueWrite(DPTBinary(1))
        finally:
            await xknx.knxip_interface.stop()


class TestRFDomainAddressWrite:
    """Test setting the Domain Address of a KNX USB RF interface on connect."""

    async def test_set(
        self, fake_hid: FakeHIDModule, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Test another Domain Address is written to the RF Medium Object."""
        rf_interface(fake_hid)
        interface = fake_hid.interface
        tunnel = _tunnel(NEW_DOMAIN_ADDRESS)
        with caplog.at_level(logging.INFO, logger="xknx.log"):
            await tunnel.connect()
        # before the RF Multi type is read
        assert interface.written_cemi()[-2] == (
            bytes.fromhex("f6001301381001") + NEW_DOMAIN_ADDRESS
        )
        assert interface.properties[(19, 56)] == NEW_DOMAIN_ADDRESS
        assert tunnel.info is not None
        assert tunnel.info.rf_domain_address == NEW_DOMAIN_ADDRESS
        assert "from 00fa12345678 to 00fa00000042" in caplog.text
        await tunnel.disconnect()

    async def test_same_one_not_written(self, fake_hid: FakeHIDModule) -> None:
        """Test the Domain Address the interface has already is not written again."""
        rf_interface(fake_hid)
        fake_hid.interface.properties[(19, 56)] = NEW_DOMAIN_ADDRESS
        tunnel = _tunnel(NEW_DOMAIN_ADDRESS)
        await tunnel.connect()
        assert not domain_address_writes(fake_hid)
        await tunnel.disconnect()

    async def test_device_object(self, fake_hid: FakeHIDModule) -> None:
        """Test an interface with the Domain Address only in the Device Object gets it there."""
        rf_interface(fake_hid)
        interface = fake_hid.interface
        del interface.properties[(19, 56)]
        interface.properties[(0, 82)] = DOMAIN_ADDRESS
        tunnel = _tunnel(NEW_DOMAIN_ADDRESS)
        await tunnel.connect()
        assert domain_address_writes(fake_hid) == [
            bytes.fromhex("f6000001521001") + NEW_DOMAIN_ADDRESS
        ]
        assert interface.properties[(0, 82)] == NEW_DOMAIN_ADDRESS
        assert (19, 56) not in interface.properties
        # on the open connection, too
        await tunnel.set_rf_domain_address(OTHER_DOMAIN_ADDRESS)
        assert interface.properties[(0, 82)] == OTHER_DOMAIN_ADDRESS
        assert (19, 56) not in interface.properties
        await tunnel.disconnect()

    async def test_unknown_one_written(
        self, fake_hid: FakeHIDModule, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Test a Domain Address is written when the interface's own can't be read."""
        rf_interface(fake_hid)
        del fake_hid.interface.properties[(19, 56)]
        tunnel = _tunnel(NEW_DOMAIN_ADDRESS)
        with caplog.at_level(logging.INFO, logger="xknx.log"):
            await tunnel.connect()
        assert fake_hid.interface.properties[(19, 56)] == NEW_DOMAIN_ADDRESS
        assert "from unknown to 00fa00000042" in caplog.text
        assert len(domain_address_writes(fake_hid)) == 1
        await tunnel.disconnect()

    async def test_unknown_one_in_the_device_object(
        self, fake_hid: FakeHIDModule
    ) -> None:
        """Test the Device Object is written when the RF Medium Object refuses it."""
        rf_interface(fake_hid)
        interface = fake_hid.interface
        del interface.properties[(19, 56)]
        interface.refused_writes[(19, 56)] = 0x07
        tunnel = _tunnel(NEW_DOMAIN_ADDRESS)
        await tunnel.connect()
        assert domain_address_writes(fake_hid) == [
            bytes.fromhex("f6001301381001") + NEW_DOMAIN_ADDRESS,
            bytes.fromhex("f6000001521001") + NEW_DOMAIN_ADDRESS,
        ]
        assert interface.properties[(0, 82)] == NEW_DOMAIN_ADDRESS
        await tunnel.disconnect()

    async def test_refused(self, fake_hid: FakeHIDModule) -> None:
        """Test the connect fails when the interface refuses the Domain Address."""
        rf_interface(fake_hid)
        fake_hid.interface.refused_writes[(19, 56)] = 0x0B
        tunnel = _tunnel(NEW_DOMAIN_ADDRESS)
        with pytest.raises(
            CommunicationError, match="Could not set the RF Domain Address"
        ):
            await tunnel.connect()
        assert fake_hid.interface.properties[(19, 56)] == DOMAIN_ADDRESS
        # read from the RF Medium Object: the Device Object is not tried
        assert len(domain_address_writes(fake_hid)) == 1

    async def test_refused_by_both(self, fake_hid: FakeHIDModule) -> None:
        """Test both refusals are named when the Domain Address couldn't be read."""
        rf_interface(fake_hid)
        interface = fake_hid.interface
        del interface.properties[(19, 56)]
        interface.refused_writes[(19, 56)] = 0x07
        interface.refused_writes[(0, 82)] = 0x07
        tunnel = _tunnel(NEW_DOMAIN_ADDRESS)
        with pytest.raises(CommunicationError) as error:
            await tunnel.connect()
        assert str(error.value).count("Writing property PID_RF_DOMAIN_ADDRESS") == 2

    async def test_ignored_for_tp1(self, fake_hid: FakeHIDModule) -> None:
        """Test a TP1 interface gets no Domain Address."""
        tunnel = _tunnel(NEW_DOMAIN_ADDRESS)
        await tunnel.connect()
        assert (19, 56) not in fake_hid.interface.properties
        assert tunnel.info is not None
        assert tunnel.info.rf_domain_address is None
        await tunnel.disconnect()


class TestRFDomainAddressOnTheOpenConnection:
    """Test setting the Domain Address of a connected KNX USB RF interface."""

    async def test_set(self, fake_hid: FakeHIDModule) -> None:
        """Test it is written at once and kept for a reconnect."""
        rf_interface(fake_hid)
        interface = fake_hid.interface
        tunnel = _tunnel()
        await tunnel.connect()
        interface.written.clear()
        await tunnel.set_rf_domain_address(NEW_DOMAIN_ADDRESS)
        assert interface.written_cemi() == [
            bytes.fromhex("f6001301381001") + NEW_DOMAIN_ADDRESS
        ]
        assert tunnel.info is not None
        assert tunnel.info.rf_domain_address == NEW_DOMAIN_ADDRESS
        assert tunnel.rf_domain_address == NEW_DOMAIN_ADDRESS
        # the one it has: nothing is written
        interface.written.clear()
        await tunnel.set_rf_domain_address(NEW_DOMAIN_ADDRESS)
        assert not interface.written_cemi()
        # refused: the error names it, the interface keeps its own
        interface.refused_writes[(19, 56)] = 0x0B
        with pytest.raises(CommunicationError, match="Could not set the RF Domain"):
            await tunnel.set_rf_domain_address(DOMAIN_ADDRESS)
        assert tunnel.info.rf_domain_address == NEW_DOMAIN_ADDRESS
        with pytest.raises(ValueError, match="6 octets"):
            await tunnel.set_rf_domain_address(bytes(5))
        with pytest.raises(ValueError, match="void"):
            await tunnel.set_rf_domain_address(bytes(6))
        await tunnel.disconnect()
        with pytest.raises(CommunicationError, match="not connected"):
            await tunnel.set_rf_domain_address(NEW_DOMAIN_ADDRESS)

    async def test_concurrent(self, fake_hid: FakeHIDModule) -> None:
        """Test concurrent calls run one after the other, each with its own confirmation."""
        rf_interface(fake_hid)
        interface = fake_hid.interface
        tunnel = _tunnel()
        await tunnel.connect()
        interface.written.clear()
        await asyncio.gather(
            tunnel.set_rf_domain_address(NEW_DOMAIN_ADDRESS),
            tunnel.set_rf_domain_address(OTHER_DOMAIN_ADDRESS),
            tunnel.set_rf_multi_type(True),
        )
        assert domain_address_writes(fake_hid) == [
            bytes.fromhex("f6001301381001") + NEW_DOMAIN_ADDRESS,
            bytes.fromhex("f6001301381001") + OTHER_DOMAIN_ADDRESS,
        ]
        assert interface.properties[(19, 56)] == OTHER_DOMAIN_ADDRESS
        assert tunnel.info is not None
        assert tunnel.info.rf_domain_address == OTHER_DOMAIN_ADDRESS
        assert tunnel.info.rf_multi
        # a refusal is reported to the call it belongs to
        interface.refused_writes[(19, 56)] = 0x0B
        results = await asyncio.gather(
            tunnel.set_rf_domain_address(DOMAIN_ADDRESS),
            tunnel.set_rf_multi_type(False),
            return_exceptions=True,
        )
        assert isinstance(results[0], CommunicationError)
        assert results[1] is None
        assert not tunnel.info.rf_multi
        await tunnel.disconnect()

    async def test_not_for_tp1(self, fake_hid: FakeHIDModule) -> None:
        """Test a TP1 interface has no Domain Address to set."""
        tunnel = _tunnel()
        await tunnel.connect()
        with pytest.raises(CommunicationError, match="no KNX RF interface"):
            await tunnel.set_rf_domain_address(NEW_DOMAIN_ADDRESS)
        await tunnel.disconnect()


class TestRFMultiTypeOnTheOpenConnection:
    """Test setting the RF Multi type of a connected KNX USB RF interface."""

    async def test_set(self, fake_hid: FakeHIDModule) -> None:
        """Test PID_RF_MULTI_TYPE is written, read back and reported."""
        rf_interface(fake_hid)
        interface = fake_hid.interface
        tunnel = _tunnel()
        await tunnel.connect()
        interface.written.clear()
        await tunnel.set_rf_multi_type(True)
        assert interface.written_cemi() == [
            bytes.fromhex("f6001301331001") + b"\x01",
            bytes.fromhex("fc001301331001"),
        ]
        assert tunnel.info is not None
        assert tunnel.info.rf_multi
        await tunnel.set_rf_multi_type(False)
        assert not tunnel.info.rf_multi
        # refused: the error names it
        interface.refused_writes[(19, 51)] = 0x0B
        with pytest.raises(CommunicationError, match="Could not set the RF Multi type"):
            await tunnel.set_rf_multi_type(True)
        assert not tunnel.info.rf_multi
        await tunnel.disconnect()
        with pytest.raises(CommunicationError, match="not connected"):
            await tunnel.set_rf_multi_type(True)

    async def test_kept(self, fake_hid: FakeHIDModule) -> None:
        """Test an interface that keeps its own type: it is reported and named."""
        rf_interface(fake_hid)
        interface = fake_hid.interface
        interface.properties[(19, 51)] = b"\x00"
        interface.properties = _KeptProperties(interface.properties, (19, 51))
        tunnel = _tunnel()
        await tunnel.connect()
        with pytest.raises(CommunicationError, match="kept the KNX RF Ready type"):
            await tunnel.set_rf_multi_type(True)
        assert tunnel.info is not None
        assert not tunnel.info.rf_multi
        await tunnel.disconnect()

    async def test_not_read_back(self, fake_hid: FakeHIDModule) -> None:
        """Test a value that can't be read back fails the call."""
        rf_interface(fake_hid)
        interface = fake_hid.interface
        interface.properties = _KeptProperties(interface.properties, (19, 51))
        tunnel = _tunnel()
        await tunnel.connect()
        with pytest.raises(CommunicationError, match="Could not set the RF Multi type"):
            await tunnel.set_rf_multi_type(True)
        await tunnel.disconnect()

    async def test_not_for_tp1(self, fake_hid: FakeHIDModule) -> None:
        """Test a TP1 interface has no RF Multi type."""
        tunnel = _tunnel()
        await tunnel.connect()
        with pytest.raises(CommunicationError, match="no KNX RF interface"):
            await tunnel.set_rf_multi_type(True)
        await tunnel.disconnect()


class TestKNXIPInterfaceRF:
    """Test the RF settings through KNXIPInterface."""

    @pytest.mark.parametrize("threaded", [False, True])
    async def test_setters(self, fake_hid: FakeHIDModule, threaded: bool) -> None:
        """Test the Domain Address and the RF Multi type are set, also threaded."""
        rf_interface(fake_hid)
        xknx = XKNX(
            connection_config=ConnectionConfig(
                connection_type=ConnectionType.USB,
                usb_config=USBConfig(rf_domain_address=NEW_DOMAIN_ADDRESS),
                threaded=threaded,
                auto_reconnect=False,
            )
        )
        await xknx.connection_manager.register_loop()
        await xknx.knxip_interface.start()
        try:
            await _until(
                lambda: xknx.connection_manager.state is XknxConnectionState.CONNECTED
            )
            info = xknx.knxip_interface.usb_interface_info()
            assert info is not None
            assert info.rf_domain_address == NEW_DOMAIN_ADDRESS
            await xknx.knxip_interface.set_usb_rf_domain_address(OTHER_DOMAIN_ADDRESS)
            await xknx.knxip_interface.set_usb_rf_multi_type(True)
            info = xknx.knxip_interface.usb_interface_info()
            assert info is not None
            assert info.rf_domain_address == OTHER_DOMAIN_ADDRESS
            assert info.rf_multi
            assert fake_hid.interface.properties[(19, 56)] == OTHER_DOMAIN_ADDRESS
        finally:
            await xknx.knxip_interface.stop()
