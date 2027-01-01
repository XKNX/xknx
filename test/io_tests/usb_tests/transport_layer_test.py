"""Tests for the cEMI Transport Layer of KNX USB interfaces."""

import asyncio
import logging
from pathlib import Path
from unittest.mock import Mock

import pytest

from xknx import XKNX
from xknx.cemi import CEMIErrorCode, CEMIFrame, CEMILData, CEMIMessageCode
from xknx.core import XknxConnectionState
from xknx.exceptions import CommunicationError, ManagementConnectionRefused
from xknx.io import ConnectionConfig, ConnectionType, USBConfig
from xknx.io.usb import (
    USBTunnel,
    tunnel as usb_tunnel,
)
from xknx.io.usb.const import EMIID, DeviceFeature
from xknx.io.usb.frame import USBTransferFrame
from xknx.io.usb.transport_layer import TransportLayerMapping
from xknx.secure.keyring import sync_load_keyring
from xknx.telegram import GroupAddress, IndividualAddress, Telegram, tpci
from xknx.telegram.apci import (
    DeviceDescriptorRead,
    DeviceDescriptorResponse,
    GroupValueRead,
    PropertyValueRead,
)

from .conftest import FakeHIDModule, FakeInterface, make_emi_interface, until

_DEVICE = IndividualAddress("1.0.2")
_TOOL = IndividualAddress("1.0.2")
_OTHER = IndividualAddress("1.0.7")
USB_KEYRING = (
    Path(__file__).parents[2] / "secure_tests" / "resources" / "DataSecure_usb.knxkeys"
)
# A_DeviceDescriptor_Response of mask version 07B0h
_DESCRIPTOR_RESPONSE = bytes.fromhex("034007b0")


def _request(telegram: Telegram) -> bytes:
    """Return the L_Data.req of `telegram` the way the cEMI handler sends it."""
    return CEMIFrame(
        code=CEMIMessageCode.L_DATA_REQ,
        data=CEMILData.init_from_telegram(telegram, src_addr=_TOOL),
    ).to_knx()


def _received(raw_cemi: bytes) -> Telegram:
    """Return the telegram of a received L_Data frame."""
    frame = CEMIFrame.from_knx(raw_cemi)
    assert isinstance(frame.data, CEMILData)
    return frame.data.telegram()


@pytest.fixture(autouse=True)
def short_timeouts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Don't wait long for answers the fake interface doesn't give."""
    monkeypatch.setattr(usb_tunnel, "DEVICE_FEATURE_GET_TIMEOUT", 0.2)
    monkeypatch.setattr(usb_tunnel, "LOCAL_MANAGEMENT_TIMEOUT", 0.2)


class TestTransportLayerMapping:
    """Test mapping L_Data telegrams to cEMI Transport Layer messages and back."""

    def test_connect_and_disconnect_stay_local(self) -> None:
        """Test T_Connect and T_Disconnect are only confirmed."""
        mapping = TransportLayerMapping(_DEVICE)
        for control in (tpci.TConnect(), tpci.TDisconnect(), tpci.TAck(5)):
            request = _request(Telegram(destination_address=_DEVICE, tpci=control))
            message, received = mapping.outgoing(request)
            assert message is None
            (confirmation,) = received
            assert confirmation == bytes((0x2E,)) + request[1:]

    def test_connected_data(self) -> None:
        """Test T_Data_Connected goes to the device, acknowledged locally."""
        mapping = TransportLayerMapping(_DEVICE)
        request = _request(
            Telegram(
                destination_address=_DEVICE,
                tpci=tpci.TDataConnected(sequence_number=3),
                payload=DeviceDescriptorRead(0),
            )
        )
        message, (confirmation, ack) = mapping.outgoing(request)
        # message code, no additional information, reserved, L, APCI without the TPCI
        assert message == bytes.fromhex("4100 000000000000 01 0300")
        assert CEMIFrame.from_knx(confirmation).code is CEMIMessageCode.L_DATA_CON
        acknowledgement = _received(ack)
        assert acknowledgement.source_address == _DEVICE
        assert acknowledgement.destination_address == _TOOL
        assert acknowledgement.tpci == tpci.TAck(sequence_number=3)

    def test_individual_data(self) -> None:
        """Test T_Data_Individual goes to the device without an acknowledgement."""
        mapping = TransportLayerMapping(_DEVICE)
        request = _request(
            Telegram(
                destination_address=_DEVICE,
                tpci=tpci.TDataIndividual(),
                payload=PropertyValueRead(0, 11, 1, 1),
            )
        )
        message, received = mapping.outgoing(request)
        assert message is not None
        assert message[0] == 0x4A
        assert message[2:8] == bytes(6)
        apdu = PropertyValueRead(0, 11, 1, 1).to_knx()
        assert message[8] == len(apdu) - 1
        assert message[9:] == apdu
        assert len(received) == 1

    def test_only_the_own_device(self) -> None:
        """Test group telegrams and other devices are refused."""
        mapping = TransportLayerMapping(_DEVICE)
        with pytest.raises(CommunicationError, match="group telegrams"):
            mapping.outgoing(
                _request(
                    Telegram(
                        destination_address=GroupAddress("1/2/3"),
                        payload=GroupValueRead(),
                    )
                )
            )
        with pytest.raises(CommunicationError, match=r"not 1\.0\.7"):
            mapping.outgoing(
                _request(Telegram(destination_address=_OTHER, tpci=tpci.TConnect()))
            )
        with pytest.raises(CommunicationError, match="Only L_Data requests"):
            mapping.outgoing(bytes.fromhex("fc000801341001"))
        with pytest.raises(CommunicationError, match="too short"):
            mapping.outgoing(bytes.fromhex("1100bc60"))

    def test_unknown_device_address(self) -> None:
        """Test the device is the one connected to when its address is unknown."""
        mapping = TransportLayerMapping(None)
        mapping.outgoing(
            _request(Telegram(destination_address=_OTHER, tpci=tpci.TConnect()))
        )
        assert mapping.device_address == _OTHER
        mapping.open()
        indication = mapping.incoming(
            bytes.fromhex("8900 000000000000 03") + _DESCRIPTOR_RESPONSE, _TOOL
        )
        assert indication is not None
        assert _received(indication).source_address == _OTHER

    def test_incoming(self) -> None:
        """Test indications get the sequence numbers xknx's transport layer expects."""
        mapping = TransportLayerMapping(_DEVICE)
        mapping.open()
        connected = bytes.fromhex("8900 000000000000 03") + _DESCRIPTOR_RESPONSE
        numbers = []
        for _ in range(17):
            indication = mapping.incoming(connected, _TOOL)
            assert indication is not None
            telegram = _received(indication)
            assert isinstance(telegram.tpci, tpci.TDataConnected)
            numbers.append(telegram.tpci.sequence_number)
            assert telegram.payload == DeviceDescriptorResponse(0, 0x07B0)
            assert telegram.source_address == _DEVICE
            assert telegram.destination_address == _TOOL
        assert numbers == [*range(16), 0]
        # a new connection starts again at 0
        mapping.open()
        indication = mapping.incoming(connected, _TOOL)
        assert indication is not None
        assert _received(indication).tpci == tpci.TDataConnected(sequence_number=0)
        individual = mapping.incoming(
            bytes.fromhex("9400 000000000000 03") + _DESCRIPTOR_RESPONSE, _TOOL
        )
        assert individual is not None
        assert _received(individual).tpci == tpci.TDataIndividual()

    def test_long_apdu_is_an_extended_frame(self) -> None:
        """Test an APDU longer than a standard frame takes is passed on in an extended frame."""
        mapping = TransportLayerMapping(_DEVICE)
        mapping.open()
        apdu = bytes.fromhex("03d6") + bytes(30)
        indication = mapping.incoming(
            bytes.fromhex("8900 000000000000") + bytes((len(apdu) - 1,)) + apdu, _TOOL
        )
        assert indication is not None
        assert indication[2] & 0x80 == 0
        assert _received(indication).payload is not None

    def test_incoming_other_messages(self) -> None:
        """Test other and truncated messages are not mapped."""
        mapping = TransportLayerMapping(_DEVICE)
        assert mapping.incoming(b"", _TOOL) is None
        assert mapping.incoming(bytes.fromhex("2900bc60"), _TOOL) is None
        assert mapping.incoming(bytes.fromhex("8900 0000"), _TOOL) is None
        assert (
            mapping.incoming(bytes.fromhex("8900 000000000000 05 0340"), _TOOL) is None
        )

    def test_connected_data_without_connection(self) -> None:
        """Test a T_Data_Connected is dropped while none of xknx's connections is open."""
        mapping = TransportLayerMapping(_DEVICE)
        connected = bytes.fromhex("8900 000000000000 03") + _DESCRIPTOR_RESPONSE
        assert mapping.incoming(connected, _TOOL) is None
        individual = bytes.fromhex("9400 000000000000 03") + _DESCRIPTOR_RESPONSE
        assert mapping.incoming(individual, _TOOL) is not None
        mapping.open()
        assert mapping.incoming(connected, _TOOL) is not None
        mapping.connected = False
        assert mapping.incoming(connected, _TOOL) is None

    def test_disconnect_indication(self) -> None:
        """Test the T_Disconnect from the device passed on when the server's connection ended."""
        mapping = TransportLayerMapping(_DEVICE)
        assert mapping.disconnect_indication(_TOOL) is None
        mapping.open()
        indication = mapping.disconnect_indication(_TOOL)
        assert indication is not None
        telegram = _received(indication)
        assert telegram.tpci == tpci.TDisconnect()
        assert telegram.source_address == _DEVICE
        assert telegram.destination_address == _TOOL
        assert not mapping.connected
        assert mapping.disconnect_indication(_TOOL) is None

    def test_connection_request(self) -> None:
        """Test T_Connect and T_Disconnect requests are told apart from other ones."""
        assert TransportLayerMapping.connection_request(
            _request(Telegram(destination_address=_DEVICE, tpci=tpci.TConnect()))
        )
        assert (
            TransportLayerMapping.connection_request(
                _request(Telegram(destination_address=_DEVICE, tpci=tpci.TDisconnect()))
            )
            is False
        )
        assert (
            TransportLayerMapping.connection_request(
                _request(Telegram(destination_address=_DEVICE, tpci=tpci.TAck(1)))
            )
            is None
        )
        assert TransportLayerMapping.connection_request(b"\x11") is None


class TestUSBTransportLayer:
    """Test a USB tunnel in the cEMI Transport Layer against a simulated interface."""

    def setup_method(self) -> None:
        """Set up test class."""
        # pylint: disable=attribute-defined-outside-init
        self.xknx = XKNX()
        self.cemi_received = Mock()

    def tunnel(self, **kwargs: object) -> USBTunnel:
        """Create a tunnel in the cEMI Transport Layer."""
        return USBTunnel(
            self.xknx,
            cemi_received_callback=self.cemi_received,
            auto_reconnect=False,
            transport_layer=True,
            **kwargs,  # type: ignore[arg-type]
        )

    async def test_connect_and_disconnect(self, fake_hid: FakeHIDModule) -> None:
        """Test the communication mode is set to the cEMI Transport Layer and back to no layer."""
        tunnel = self.tunnel()
        await tunnel.connect()
        interface = fake_hid.interface
        assert interface.written_cemi()[:2] == [
            bytes.fromhex("f600080134100106"),  # PID_COMM_MODE := cEMI Transport Layer
            bytes.fromhex("fc000801341001"),  # read back
        ]
        assert tunnel.info is not None
        assert tunnel.info.transport_layer
        await tunnel.disconnect()
        assert interface.written_cemi()[-1] == bytes.fromhex("f6000801341001ff")
        assert interface.properties[(8, 52)] == b"\xff"

    @pytest.mark.parametrize(
        ("error_code", "message"),
        [
            (CEMIErrorCode.CEMI_ERROR_ILLEGAL_COMMAND, "does not support the cEMI"),
            (CEMIErrorCode.CEMI_ERROR_TEMPORARILY_READ_ONLY, "already has another"),
            (CEMIErrorCode.CEMI_ERROR_VOID_DP, "has no communication mode"),
            (CEMIErrorCode.CEMI_ERROR_MEMORY, "Writing property PID_COMM_MODE failed"),
        ],
    )
    async def test_refused(
        self, fake_hid: FakeHIDModule, error_code: CEMIErrorCode, message: str
    ) -> None:
        """Test why an interface refused the cEMI Transport Layer is told."""
        fake_hid.interface.transport_layer_refusal = error_code
        with pytest.raises(CommunicationError, match=message):
            await self.tunnel().connect()

    async def test_needs_cemi(self, fake_hid: FakeHIDModule) -> None:
        """Test an EMI2 interface can't use the cEMI Transport Layer."""
        make_emi_interface(fake_hid.interface, EMIID.EMI2, 0x0025)
        with pytest.raises(CommunicationError, match="needs cEMI"):
            await self.tunnel().connect()

    def test_not_with_busmonitor(self) -> None:
        """Test the bus monitor mode and the cEMI Transport Layer exclude each other."""
        with pytest.raises(ValueError, match="bus monitor"):
            self.tunnel(busmonitor=True)

    async def test_without_bus(self, fake_hid: FakeHIDModule) -> None:
        """Test the own device is reached while the interface reports no bus connection."""
        fake_hid.interface.features[DeviceFeature.BUS_CONNECTION_STATUS] = b"\x00"
        states: list[XknxConnectionState] = []
        self.xknx.connection_manager.register_connection_state_changed_cb(states.append)
        tunnel = self.tunnel()
        await tunnel.connect()
        assert states[-1] is XknxConnectionState.CONNECTED
        await tunnel.send_cemi(
            CEMIFrame.from_knx(
                _request(Telegram(destination_address=_DEVICE, tpci=tpci.TConnect()))
            )
        )
        await tunnel.disconnect()

    async def test_device_management(self, fake_hid: FakeHIDModule) -> None:
        """Test xknx's management reads the own device through the cEMI Transport Layer."""
        interface = fake_hid.interface
        requests: list[tuple[int, bytes]] = []

        def own_device(code: int, apdu: bytes) -> tuple[int, bytes] | None:
            requests.append((code, apdu))
            if code == 0x41 and apdu[:2] == b"\x03\x00":
                return 0x89, _DESCRIPTOR_RESPONSE
            return None

        interface.own_device = own_device
        xknx = XKNX(
            connection_config=ConnectionConfig(
                connection_type=ConnectionType.USB,
                usb_config=USBConfig(transport_layer=True),
                auto_reconnect=False,
            )
        )
        await xknx.start()
        try:
            async with xknx.management.connection(_DEVICE) as connection:
                response = await connection.request(DeviceDescriptorRead(0))
            assert response.payload == DeviceDescriptorResponse(0, 0x07B0)
            assert requests == [(0x41, b"\x03\x00")]
            # the device's answer was acknowledged locally: nothing else went out
            assert [cemi[0] for cemi in interface.written_cemi()].count(0x41) == 1
            with pytest.raises(CommunicationError):
                await xknx.knxip_interface.send_cemi(
                    CEMIFrame.from_knx(
                        _request(
                            Telegram(
                                destination_address=GroupAddress("1/2/3"),
                                payload=GroupValueRead(),
                            )
                        )
                    )
                )
        finally:
            await xknx.stop()
        assert interface.properties[(8, 52)] == b"\xff"

    async def test_other_frames_are_ignored(self, fake_hid: FakeHIDModule) -> None:
        """Test frames other than cEMI Transport Layer indications are not passed on."""
        tunnel = self.tunnel()
        await tunnel.connect()
        self.cemi_received.reset_mock()
        fake_hid.interface.send_cemi(bytes.fromhex("2900bce01005010201 00 0080"))
        fake_hid.interface.send_cemi(
            bytes.fromhex("9400 000000000000 03") + _DESCRIPTOR_RESPONSE
        )
        await until(lambda: self.cemi_received.call_count == 1)
        (raw_cemi,) = self.cemi_received.call_args.args
        assert _received(raw_cemi).payload == DeviceDescriptorResponse(0, 0x07B0)
        await tunnel.disconnect()

    async def test_disconnect_without_answer(self, fake_hid: FakeHIDModule) -> None:
        """Test the interface is closed when it doesn't confirm the end of the cEMI Transport Layer."""
        tunnel = self.tunnel()
        await tunnel.connect()
        fake_hid.interface.answers = False
        await tunnel.disconnect()
        assert fake_hid.interface.properties[(8, 52)] == b"\x06"
        with pytest.raises(CommunicationError, match="not connected"):
            await tunnel.send_cemi(
                CEMIFrame.from_knx(
                    _request(
                        Telegram(destination_address=_DEVICE, tpci=tpci.TConnect())
                    )
                )
            )

    async def test_keep_alive_without_answer(
        self, fake_hid: FakeHIDModule, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test keeping alive goes on when a read is not answered."""
        monkeypatch.setattr(usb_tunnel, "KEEP_ALIVE_INTERVAL", 0.05)
        monkeypatch.setattr(usb_tunnel, "LOCAL_MANAGEMENT_TIMEOUT", 0.05)
        interface = fake_hid.interface
        tunnel = self.tunnel()
        await tunnel.connect()
        mode_read = bytes.fromhex("fc000801341001")
        interface.answers = False
        start = interface.written_cemi().count(mode_read)
        await until(lambda: interface.written_cemi().count(mode_read) >= start + 2)
        interface.answers = True
        await tunnel.disconnect()

    async def test_keep_alive_pauses_after_a_failure(
        self, fake_hid: FakeHIDModule, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test a failed keep-alive is retried after a pause, not at once."""
        monkeypatch.setattr(usb_tunnel, "KEEP_ALIVE_INTERVAL", 0.01)
        monkeypatch.setattr(usb_tunnel, "KEEP_ALIVE_RETRY_WAIT", 0.1)
        tunnel = self.tunnel()
        await tunnel.connect()
        reads = 0

        async def failing_read(*_: object) -> bytes:
            nonlocal reads
            reads += 1
            await asyncio.sleep(0)
            raise CommunicationError("write failed")

        monkeypatch.setattr(USBTunnel, "_property_read", failing_read)
        await asyncio.sleep(0.25)
        assert 1 <= reads <= 4
        await tunnel.disconnect()

    async def test_keep_alive(
        self, fake_hid: FakeHIDModule, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test the connection is kept alive, and set up again when the interface left it."""
        monkeypatch.setattr(usb_tunnel, "KEEP_ALIVE_INTERVAL", 0.05)
        interface = fake_hid.interface
        tunnel = self.tunnel()
        await tunnel.connect()
        mode_reads = bytes.fromhex("fc000801341001")
        start = interface.written_cemi().count(mode_reads)
        await until(lambda: interface.written_cemi().count(mode_reads) >= start + 2)
        # the interface ended the connection on its own: it is set up again
        interface.properties[(8, 52)] = b"\x00"
        await until(lambda: interface.properties[(8, 52)] == b"\x06")
        await tunnel.disconnect()

    @staticmethod
    def mode_writes(interface: FakeInterface) -> list[str]:
        """Return the values written to PID_COMM_MODE, in hex."""
        return [
            cemi[7:].hex()
            for cemi in interface.written_cemi()
            if cemi[:5] == bytes.fromhex("f600080134")
        ]

    async def send(self, tunnel: USBTunnel, control: tpci.TPCI) -> None:
        """Send a telegram with `control` to the device."""
        await tunnel.send_cemi(
            CEMIFrame.from_knx(
                _request(Telegram(destination_address=_DEVICE, tpci=control))
            )
        )

    def management_xknx(self, interface: FakeInterface) -> XKNX:
        """Return an XKNX in the cEMI Transport Layer whose device answers A_DeviceDescriptor_Read."""

        def own_device(code: int, apdu: bytes) -> tuple[int, bytes] | None:
            if code == 0x41 and apdu[:2] == b"\x03\x00":
                return 0x89, _DESCRIPTOR_RESPONSE
            return None

        interface.own_device = own_device
        return XKNX(
            connection_config=ConnectionConfig(
                connection_type=ConnectionType.USB,
                usb_config=USBConfig(transport_layer=True),
                auto_reconnect=False,
            )
        )

    async def test_reset_during_management_connection(
        self, fake_hid: FakeHIDModule
    ) -> None:
        """Test a reset of the interface ends an open management connection."""
        interface = fake_hid.interface
        xknx = self.management_xknx(interface)
        await xknx.start()
        try:
            with pytest.raises(ManagementConnectionRefused):
                async with xknx.management.connection(_DEVICE) as connection:
                    await connection.request(DeviceDescriptorRead(0))
                    interface.reset()
                    await until(lambda: not connection._connected)
                    with pytest.raises(ManagementConnectionRefused):
                        await connection.request(DeviceDescriptorRead(0))
            await until(
                lambda: xknx.connection_manager.state is XknxConnectionState.CONNECTED
            )
            # set up again: a new connection works, its sequence numbers from 0
            async with xknx.management.connection(_DEVICE) as connection:
                response = await connection.request(DeviceDescriptorRead(0))
            assert response.payload == DeviceDescriptorResponse(0, 0x07B0)
        finally:
            await xknx.stop()
        assert self.mode_writes(interface) == [
            "06",  # setup
            "06",  # setup after the reset
            "ff",  # second connection ended
            "ff",  # disconnected
        ]

    async def test_connections_are_the_device_ones(
        self, fake_hid: FakeHIDModule
    ) -> None:
        """Test each management connection is a connection of its own for the device."""
        interface = fake_hid.interface
        xknx = self.management_xknx(interface)
        await xknx.start()
        try:
            async with xknx.management.connection(_DEVICE) as connection:
                await connection.request(DeviceDescriptorRead(0))
            assert self.mode_writes(interface) == ["06", "ff"]
            # a late answer to the connection that was closed
            interface.send_cemi(
                bytes.fromhex("8900 000000000000 03") + _DESCRIPTOR_RESPONSE
            )
            await asyncio.sleep(0.05)
            async with xknx.management.connection(_DEVICE) as connection:
                assert self.mode_writes(interface) == ["06", "ff", "06"]
                response = await connection.request(DeviceDescriptorRead(0))
            # the answer to this request, with sequence number 0
            assert response.payload == DeviceDescriptorResponse(0, 0x07B0)
            assert response.tpci == tpci.TDataConnected(sequence_number=0)
            assert self.mode_writes(interface) == ["06", "ff", "06", "ff"]
        finally:
            await xknx.stop()

    async def test_late_answer_not_taken_by_next_connection(
        self, fake_hid: FakeHIDModule
    ) -> None:
        """Test an answer that arrives after T_Disconnect is not passed to the next connection."""
        tunnel = self.tunnel()
        await tunnel.connect()
        await self.send(tunnel, tpci.TConnect())
        await self.send(tunnel, tpci.TDisconnect())
        await asyncio.sleep(0.01)  # its confirmation
        self.cemi_received.reset_mock()
        fake_hid.interface.send_cemi(
            bytes.fromhex("8900 000000000000 03") + _DESCRIPTOR_RESPONSE
        )
        await asyncio.sleep(0.05)
        await self.send(tunnel, tpci.TConnect())
        await asyncio.sleep(0.05)
        # only the local confirmation of the T_Connect
        (call,) = self.cemi_received.call_args_list
        assert CEMIFrame.from_knx(call.args[0]).code is CEMIMessageCode.L_DATA_CON
        await tunnel.disconnect()

    async def test_connection_not_ended(self, fake_hid: FakeHIDModule) -> None:
        """Test a connection that could not be ended is ended by the next T_Connect first."""
        interface = fake_hid.interface
        tunnel = self.tunnel()
        await tunnel.connect()
        await self.send(tunnel, tpci.TConnect())
        interface.refused_writes[(8, 52)] = 0x00
        await self.send(tunnel, tpci.TDisconnect())
        del interface.refused_writes[(8, 52)]
        await self.send(tunnel, tpci.TConnect())
        assert self.mode_writes(interface) == ["06", "ff", "ff", "06"]
        await tunnel.disconnect()

    async def test_connection_refused(self, fake_hid: FakeHIDModule) -> None:
        """Test a T_Connect fails when the device has another connection meanwhile."""
        interface = fake_hid.interface
        tunnel = self.tunnel()
        await tunnel.connect()
        await self.send(tunnel, tpci.TConnect())
        await self.send(tunnel, tpci.TDisconnect())
        interface.transport_layer_refusal = (
            CEMIErrorCode.CEMI_ERROR_TEMPORARILY_READ_ONLY
        )
        with pytest.raises(CommunicationError, match="already has another"):
            await self.send(tunnel, tpci.TConnect())
        await tunnel.disconnect()

    async def test_no_keep_alive_while_ended(
        self, fake_hid: FakeHIDModule, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test a connection xknx ended is not kept alive or set up again."""
        monkeypatch.setattr(usb_tunnel, "KEEP_ALIVE_INTERVAL", 0.02)
        interface = fake_hid.interface
        tunnel = self.tunnel()
        await tunnel.connect()
        await self.send(tunnel, tpci.TConnect())
        await self.send(tunnel, tpci.TDisconnect())
        mode_read = bytes.fromhex("fc000801341001")
        reads = interface.written_cemi().count(mode_read)
        await asyncio.sleep(0.15)
        assert interface.written_cemi().count(mode_read) == reads
        assert interface.properties[(8, 52)] == b"\xff"
        await tunnel.disconnect()

    async def test_failed_keep_alive_makes_a_new_connection(
        self, fake_hid: FakeHIDModule, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test a failed keep-alive ends xknx's connection and makes a new one."""
        monkeypatch.setattr(usb_tunnel, "KEEP_ALIVE_INTERVAL", 0.05)
        monkeypatch.setattr(usb_tunnel, "KEEP_ALIVE_RETRY_WAIT", 0.01)
        monkeypatch.setattr(usb_tunnel, "LOCAL_MANAGEMENT_TIMEOUT", 0.05)
        interface = fake_hid.interface
        tunnel = self.tunnel()
        await tunnel.connect()
        await self.send(tunnel, tpci.TConnect())
        handle = interface._handle
        unanswered = [True]

        def drop_one_mode_read(frame: USBTransferFrame) -> None:
            if frame.body == bytes.fromhex("fc000801341001") and unanswered:
                unanswered.pop()
                return
            handle(frame)

        interface._handle = drop_one_mode_read  # type: ignore[method-assign]
        await asyncio.sleep(0.01)  # the T_Connect's confirmation
        self.cemi_received.reset_mock()
        await until(lambda: self.mode_writes(interface)[-2:] == ["ff", "06"])
        (call,) = self.cemi_received.call_args_list
        assert _received(call.args[0]).tpci == tpci.TDisconnect()
        # the next T_Connect uses the new connection
        await self.send(tunnel, tpci.TConnect())
        assert self.mode_writes(interface) == ["06", "ff", "06"]
        await tunnel.disconnect()

    async def test_keep_alive_error_is_logged(
        self,
        fake_hid: FakeHIDModule,
        monkeypatch: pytest.MonkeyPatch,
        caplog: pytest.LogCaptureFixture,
    ) -> None:
        """Test an unexpected error that ends the keep-alive is logged."""

        async def broken(_: USBTunnel) -> None:
            raise RuntimeError("boom")

        monkeypatch.setattr(USBTunnel, "_keep_alive", broken)
        tunnel = self.tunnel()
        with caplog.at_level(logging.ERROR, logger="xknx.log"):
            await tunnel.connect()
            await until(lambda: "alive failed: RuntimeError('boom')" in caplog.text)
        await tunnel.disconnect()

    async def test_device_object_address(
        self, fake_hid: FakeHIDModule, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Test the device's address is the Device Object's, not checked against the keyring."""
        interface = fake_hid.interface
        interface.features[DeviceFeature.DEVICE_DESCRIPTOR_TYPE_0] = b"\x23\x11"
        interface.properties[(8, 57)] = b"\x11"
        interface.properties[(8, 58)] = b"\x07"
        keyring = sync_load_keyring(USB_KEYRING, "test")
        self.xknx.cemi_handler.data_secure_init(keyring)
        tunnel = self.tunnel(keyring=keyring)
        with caplog.at_level(logging.WARNING, logger="xknx.log"):
            await tunnel.connect()
        assert self.xknx.current_address == IndividualAddress("1.0.2")
        assert "no interface of the keyring" not in caplog.text
        # the device is reached at that address
        await self.send(tunnel, tpci.TConnect())
        await tunnel.disconnect()
