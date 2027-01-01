"""Tests for tunnelling over KNX USB interfaces."""

import asyncio
from collections.abc import Callable, Sequence
import gc
import importlib.abc
from importlib.machinery import ModuleSpec
import importlib.util
import logging
from pathlib import Path
import sys
import threading
from types import ModuleType
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import pytest

from xknx import XKNX
from xknx.cemi import CEMIFrame, CEMILData, CEMIMessageCode
from xknx.core import XknxConnectionState, XknxConnectionType
from xknx.dpt import DPTBinary
from xknx.exceptions import CommunicationError
from xknx.io import ConnectionConfig, ConnectionType, USBConfig
from xknx.io.knxip_interface import KNXIPInterface, KNXIPInterfaceThreaded
from xknx.io.usb import (
    USBTunnel,
    find_usb_interfaces,
    hid_device,
    is_knx_usb_interface,
    tunnel as usb_tunnel,
)
from xknx.io.usb.const import (
    EMIID,
    DeviceFeature,
    DeviceFeatureService,
    ProtocolID,
    SupportedEMIType,
)
from xknx.io.usb.frame import USBTransferFrame, device_feature_frame
from xknx.io.usb.hid_device import HIDDevice, USBDeviceInfo
from xknx.profile.const import ResourceCEMIServerPropertyId, ResourceObjectType
from xknx.secure.keyring import sync_load_keyring
from xknx.telegram import GroupAddress, IndividualAddress, Telegram
from xknx.telegram.apci import GroupValueWrite

from .conftest import (
    SPACELOGIC_ENUMERATION,
    FakeHIDDevice,
    FakeHIDModule,
    FakeInterface,
    until,
)


def _group_write(source: IndividualAddress) -> CEMIFrame:
    """Return a plain group write L_Data.req."""
    return CEMIFrame(
        code=CEMIMessageCode.L_DATA_REQ,
        data=CEMILData.init_from_telegram(
            Telegram(
                destination_address=GroupAddress("1/2/3"),
                payload=GroupValueWrite(DPTBinary(1)),
            ),
            src_addr=source,
        ),
    )


GROUP_WRITE = _group_write(IndividualAddress("1.0.2"))


def _unplug_on(interface: FakeInterface, request_frame: bytes) -> threading.Event:
    """Unplug the simulated interface once, when it gets a request with this body."""
    unplugged = threading.Event()
    handle = interface._handle

    def unplug(frame: USBTransferFrame) -> None:
        if frame.body == request_frame and not unplugged.is_set():
            unplugged.set()
            interface.unplugged.set()
            return
        handle(frame)

    interface._handle = unplug  # type: ignore[method-assign]
    return unplugged


def _emi_type_requests(interface: FakeInterface) -> int:
    """Return how often the host asked for the supported EMI types."""
    return sum(
        frame.protocol == ProtocolID.BUS_ACCESS_SERVER_FEATURE
        and frame.service == DeviceFeatureService.GET
        and frame.body[0] == DeviceFeature.SUPPORTED_EMI_TYPE
        for frame in interface.written
    )


USB_KEYRING = (
    Path(__file__).parents[2] / "secure_tests" / "resources" / "DataSecure_usb.knxkeys"
)


@pytest.fixture(autouse=True)
def short_timeouts(monkeypatch: pytest.MonkeyPatch) -> None:
    """Don't wait long for answers the fake interface doesn't give."""
    monkeypatch.setattr(usb_tunnel, "DEVICE_FEATURE_GET_TIMEOUT", 0.2)
    monkeypatch.setattr(usb_tunnel, "LOCAL_MANAGEMENT_TIMEOUT", 0.2)
    monkeypatch.setattr(usb_tunnel, "SUPPORTED_EMI_TYPE_TIMEOUT", 0.3)
    monkeypatch.setattr(usb_tunnel, "SUPPORTED_EMI_TYPE_RETRY_WAIT", 0.01)


class TestUSBTunnel:
    """Test USBTunnel against a simulated interface."""

    def setup_method(self) -> None:
        """Set up test class."""
        # pylint: disable=attribute-defined-outside-init
        self.xknx = XKNX()
        self.cemi_received = Mock()
        self.states: list[tuple[XknxConnectionState, XknxConnectionType]] = []
        self.xknx.connection_manager.register_connection_state_changed_cb(
            lambda state: self.states.append(
                (state, self.xknx.connection_manager.connection_type)
            )
        )

    def tunnel(self, **kwargs: object) -> USBTunnel:
        """Create a tunnel."""
        return USBTunnel(
            self.xknx,
            cemi_received_callback=self.cemi_received,
            auto_reconnect=False,
            **kwargs,  # type: ignore[arg-type]
        )

    async def test_connect(self, fake_hid: FakeHIDModule) -> None:
        """Test setting up the interface on connect."""
        tunnel = self.tunnel()
        await tunnel.connect()
        interface = fake_hid.interface

        feature_frames = [
            (frame.service, frame.body)
            for frame in interface.written
            if frame.protocol == ProtocolID.BUS_ACCESS_SERVER_FEATURE
        ]
        assert feature_frames == [
            (DeviceFeatureService.GET, b"\x01"),
            # set although cEMI is the only type - the interface reported none active
            (DeviceFeatureService.SET, b"\x05\x03"),
            (DeviceFeatureService.GET, b"\x03"),
            (DeviceFeatureService.GET, b"\x04"),
            (DeviceFeatureService.GET, b"\x02"),
        ]
        assert interface.written_cemi() == [
            bytes.fromhex("f6000801341001 00"),  # PID_COMM_MODE := data link layer
            bytes.fromhex("fc000801341001"),  # PID_COMM_MODE read back
            bytes.fromhex("fc000001391001"),  # PID_SUBNET_ADDR
            bytes.fromhex("fc0000013a1001"),  # PID_DEVICE_ADDR
            bytes.fromhex("fc000001381001"),  # PID_MAX_APDU_LENGTH
        ]
        assert interface.properties[(8, 52)] == b"\x00"
        assert self.xknx.current_address == IndividualAddress("1.0.2")
        info = tunnel.info
        assert info is not None
        assert info.individual_address == IndividualAddress("1.0.2")
        assert info.max_apdu_length == 55
        assert info.supported_emi_types == SupportedEMIType.CEMI
        assert info.bus_connected
        assert info.manufacturer_code == 0x00C5
        assert info.mask_version == 0x07B0
        assert info.device.serial_number == "00C501053FB2"
        assert self.states == [
            (XknxConnectionState.CONNECTING, XknxConnectionType.USB),
            (XknxConnectionState.CONNECTED, XknxConnectionType.USB),
        ]
        await tunnel.disconnect()

    async def test_disconnect(self, fake_hid: FakeHIDModule) -> None:
        """Test disconnect closes the device as it is."""
        tunnel = self.tunnel()
        await tunnel.connect()
        sent = len(fake_hid.interface.written)
        await tunnel.disconnect()
        interface = fake_hid.interface
        # nothing is sent on disconnect: the next connect sets the mode again
        assert len(interface.written) == sent
        assert interface.properties[(8, 52)] == b"\x00"
        assert fake_hid.closed == 1
        assert self.states[-1][0] is XknxConnectionState.DISCONNECTED
        # a reset indication (e.g. after another client reset it) isn't passed on
        tunnel.cemi_received_callback = self.cemi_received
        tunnel._cemi_received(b"\xf0")
        self.cemi_received.assert_not_called()
        with pytest.raises(CommunicationError):
            await tunnel.send_cemi(
                CEMIFrame(code=CEMIMessageCode.M_RESET_REQ, data=None)
            )

    async def test_send_and_receive(self, fake_hid: FakeHIDModule) -> None:
        """Test frames are sent in cEMI and confirmations and indications passed on."""
        tunnel = self.tunnel()
        await tunnel.connect()
        cemi = CEMIFrame(
            code=CEMIMessageCode.L_DATA_REQ,
            data=CEMILData.init_from_telegram(
                Telegram(
                    destination_address=GroupAddress("1/2/3"),
                    payload=GroupValueWrite(DPTBinary(1)),
                ),
                src_addr=IndividualAddress("1.0.2"),
            ),
        )
        await tunnel.send_cemi(cemi)
        raw = cemi.to_knx()
        assert fake_hid.interface.written_cemi()[-1] == raw
        await until(lambda: self.cemi_received.call_count == 1)
        assert self.cemi_received.call_args.args[0] == bytes((0x2E,)) + raw[1:]

        # an indication from the bus
        fake_hid.interface.send_cemi(bytes.fromhex("2900bce0102f0012030080346a"))
        await until(lambda: self.cemi_received.call_count == 2)
        assert self.cemi_received.call_args.args[0] == bytes.fromhex(
            "2900bce0102f0012030080346a"
        )
        # property confirmations nobody of this connection waits for are passed on
        fake_hid.interface.send_cemi(bytes.fromhex("fb000001391001 10"))
        await until(lambda: self.cemi_received.call_count == 3)
        # frames in another EMI type and other protocols are ignored
        fake_hid.interface.send_frame(
            device_feature_frame(
                DeviceFeatureService.INFO, DeviceFeature.MANUFACTURER_CODE
            )
        )
        await asyncio.sleep(0.2)
        assert self.cemi_received.call_count == 3
        await tunnel.disconnect()

    async def test_busmonitor(self, fake_hid: FakeHIDModule) -> None:
        """Test the bus monitor mode."""
        tunnel = self.tunnel(busmonitor=True)
        await tunnel.connect()
        interface = fake_hid.interface
        assert interface.written_cemi()[0] == bytes.fromhex("f60008013410 0101")
        assert interface.properties[(8, 52)] == b"\x01"
        busmon = bytes.fromhex("2b0703010304020300bce0102f0012030080346a")
        interface.send_cemi(busmon)
        await until(lambda: self.cemi_received.call_count == 1)
        assert self.cemi_received.call_args.args[0] == busmon
        with pytest.raises(CommunicationError, match="bus monitor mode"):
            await tunnel.send_cemi(
                CEMIFrame(code=CEMIMessageCode.M_RESET_REQ, data=None)
            )
        await tunnel.disconnect()

    async def test_bus_connection_info(self, fake_hid: FakeHIDModule) -> None:
        """Test the bus connection info sets the connection state."""
        tunnel = self.tunnel()
        await tunnel.connect()
        self.states.clear()
        for status in (b"\x00", b"\x00", b"\x01", b"\x01"):
            fake_hid.interface.send_frame(
                device_feature_frame(
                    DeviceFeatureService.INFO,
                    DeviceFeature.BUS_CONNECTION_STATUS,
                    status,
                )
            )
        await until(lambda: len(self.states) == 2)
        await asyncio.sleep(0.05)
        # a repeated info changes nothing
        assert self.states == [
            (XknxConnectionState.DISCONNECTED, XknxConnectionType.NOT_CONNECTED),
            (XknxConnectionState.CONNECTED, XknxConnectionType.USB),
        ]
        assert tunnel.info is not None and tunnel.info.bus_connected
        await tunnel.disconnect()

    async def test_no_emi_type(self, fake_hid: FakeHIDModule) -> None:
        """Test an interface without any EMI type is refused."""
        fake_hid.interface.features[DeviceFeature.SUPPORTED_EMI_TYPE] = b"\x00\x08"
        tunnel = self.tunnel()
        with pytest.raises(CommunicationError, match="supports no EMI type"):
            await tunnel.connect()
        # nothing tunnelled to it
        assert fake_hid.interface.written_cemi() == []
        assert fake_hid.closed == 1
        assert self.states[-1][0] is XknxConnectionState.DISCONNECTED

    async def test_several_emi_types(self, fake_hid: FakeHIDModule) -> None:
        """Test the active EMI type is checked when there is a choice."""
        interface = fake_hid.interface
        interface.features[DeviceFeature.SUPPORTED_EMI_TYPE] = b"\x00\x06"
        interface.features[DeviceFeature.ACTIVE_EMI_TYPE] = b"\x02"
        tunnel = self.tunnel()
        await tunnel.connect()
        assert interface.features[DeviceFeature.ACTIVE_EMI_TYPE] == b"\x03"
        assert tunnel.info is not None
        assert tunnel.info.supported_emi_types == (
            SupportedEMIType.EMI2 | SupportedEMIType.CEMI
        )
        await tunnel.disconnect()

        # an interface that doesn't switch
        interface.features[DeviceFeature.ACTIVE_EMI_TYPE] = b"\x02"
        interface.accepts_emi_set = False
        with pytest.raises(CommunicationError, match="did not activate cEMI"):
            await self.tunnel().connect()

    async def test_no_answer(self, fake_hid: FakeHIDModule) -> None:
        """Test an interface not answering the mandatory feature."""
        fake_hid.interface.silent_features.add(DeviceFeature.SUPPORTED_EMI_TYPE)
        with pytest.raises(CommunicationError, match="did not answer"):
            await self.tunnel().connect()

    @pytest.mark.parametrize("first_answer", [b"\x00\x00", None])
    async def test_emi_type_asked_again(
        self, fake_hid: FakeHIDModule, first_answer: bytes | None
    ) -> None:
        """Test an interface not ready yet is asked again for its EMI types."""
        interface = fake_hid.interface
        interface.first_emi_type_answers = [first_answer]
        tunnel = self.tunnel()
        await tunnel.connect()
        assert tunnel.info is not None
        assert tunnel.info.supported_emi_types == SupportedEMIType.CEMI
        assert _emi_type_requests(interface) == 2
        assert interface.open_count == 1
        assert self.states[-1][0] is XknxConnectionState.CONNECTED
        await tunnel.disconnect()

    async def test_emi_type_late_answer(self, fake_hid: FakeHIDModule) -> None:
        """Test a late answer without an EMI type to an earlier request."""
        interface = fake_hid.interface
        interface.first_emi_type_answers = [None, b"\x00\x00"]
        handle = interface._handle

        def answer_late(frame: USBTransferFrame) -> None:
            if _emi_type_requests(interface) == 2 and frame.body[:1] == bytes(
                (DeviceFeature.SUPPORTED_EMI_TYPE,)
            ):
                # the answer to the first request comes with the one to the second
                interface.send_frame(
                    device_feature_frame(
                        DeviceFeatureService.RESPONSE,
                        DeviceFeature.SUPPORTED_EMI_TYPE,
                        b"\x00\x00",
                    )
                )
            handle(frame)

        interface._handle = answer_late  # type: ignore[method-assign]
        tunnel = self.tunnel()
        await tunnel.connect()
        assert tunnel.info is not None
        assert tunnel.info.supported_emi_types == SupportedEMIType.CEMI
        assert _emi_type_requests(interface) == 3
        await tunnel.disconnect()

    async def test_emi_type_never_reported(self, fake_hid: FakeHIDModule) -> None:
        """Test asking again for the EMI types ends."""
        interface = fake_hid.interface
        interface.features[DeviceFeature.SUPPORTED_EMI_TYPE] = b"\x00\x00"
        with pytest.raises(CommunicationError, match="supports no EMI type"):
            await self.tunnel().connect()
        assert _emi_type_requests(interface) > 2
        assert interface.open_count == 1
        assert fake_hid.closed == 1

    async def test_emi_type_not_asked_again_when_lost(
        self, fake_hid: FakeHIDModule, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test a lost interface is not asked again for its EMI types."""
        monkeypatch.setattr(usb_tunnel, "SUPPORTED_EMI_TYPE_TIMEOUT", 5)
        monkeypatch.setattr(usb_tunnel, "SUPPORTED_EMI_TYPE_RETRY_WAIT", 0.05)
        interface = fake_hid.interface
        interface.features[DeviceFeature.SUPPORTED_EMI_TYPE] = b"\x00\x00"
        task = asyncio.create_task(self.tunnel().connect())
        await until(lambda: _emi_type_requests(interface) >= 2)
        interface.unplugged.set()
        with pytest.raises(CommunicationError):
            async with asyncio.timeout(1):
                await task
        asked = _emi_type_requests(interface)
        await asyncio.sleep(0.15)
        assert _emi_type_requests(interface) == asked
        assert fake_hid.closed == 1

    async def test_emi_type_not_asked_again_when_write_fails(
        self, fake_hid: FakeHIDModule, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test an interface that takes no report is not asked again."""
        monkeypatch.setattr(usb_tunnel, "SUPPORTED_EMI_TYPE_TIMEOUT", 5)
        interface = fake_hid.interface
        writes = 0
        write = interface.write

        def failing_write(report: bytes) -> int:
            nonlocal writes
            writes += 1
            return -1

        interface.write = failing_write  # type: ignore[method-assign]
        with pytest.raises(CommunicationError, match="returned -1"):
            async with asyncio.timeout(1):
                await self.tunnel().connect()
        interface.write = write  # type: ignore[method-assign]
        assert writes == 1
        assert fake_hid.closed == 1

    async def test_disconnect_while_asking_again(
        self, fake_hid: FakeHIDModule, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test disconnecting while the interface is asked again for its EMI types."""
        monkeypatch.setattr(usb_tunnel, "SUPPORTED_EMI_TYPE_TIMEOUT", 5)
        monkeypatch.setattr(usb_tunnel, "SUPPORTED_EMI_TYPE_RETRY_WAIT", 0.05)
        interface = fake_hid.interface
        interface.features[DeviceFeature.SUPPORTED_EMI_TYPE] = b"\x00\x00"
        tunnel = self.tunnel()
        task = asyncio.create_task(tunnel.connect())
        await until(lambda: _emi_type_requests(interface) >= 2)
        async with asyncio.timeout(0.5):
            await tunnel.disconnect()
            with pytest.raises(CommunicationError):
                await task
        asked = _emi_type_requests(interface)
        await asyncio.sleep(0.15)
        assert _emi_type_requests(interface) == asked
        assert fake_hid.closed == 1

    async def test_optional_values_missing(self, fake_hid: FakeHIDModule) -> None:
        """Test an interface without the optional features and properties."""
        interface = fake_hid.interface
        interface.silent_features |= {
            DeviceFeature.MANUFACTURER_CODE,
            DeviceFeature.DEVICE_DESCRIPTOR_TYPE_0,
        }
        del interface.properties[(0, 56)]
        del interface.properties[(0, 57)]
        tunnel = self.tunnel()
        await tunnel.connect()
        assert tunnel.info is not None
        assert tunnel.info.manufacturer_code is None
        assert tunnel.info.mask_version is None
        assert tunnel.info.max_apdu_length == 15
        assert tunnel.info.individual_address is None
        assert self.xknx.current_address == IndividualAddress(0)
        await tunnel.disconnect()

    async def test_empty_property_response(self, fake_hid: FakeHIDModule) -> None:
        """Test a confirmation without data is no answer and doesn't break the connect."""
        fake_hid.interface.properties[(0, 57)] = b""
        tunnel = self.tunnel()
        await tunnel.connect()
        assert tunnel.info is not None
        assert tunnel.info.individual_address is None
        await tunnel.disconnect()

    async def test_cemi_server_address(self, fake_hid: FakeHIDModule) -> None:
        """Test a stand-alone USB interface's address is in the cEMI Server Object."""
        interface = fake_hid.interface
        interface.features[DeviceFeature.DEVICE_DESCRIPTOR_TYPE_0] = b"\x03\x10"
        interface.properties[(8, 57)] = b"\x11"
        interface.properties[(8, 58)] = b"\x07"
        tunnel = self.tunnel()
        await tunnel.connect()
        assert interface.written_cemi()[2:4] == [
            bytes.fromhex("fc000801391001"),  # PID_CEMI_SERVER_SNA
            bytes.fromhex("fc0008013a1001"),  # PID_CEMI_SERVER_DEVICE_ADDRESS
        ]
        assert self.xknx.current_address == IndividualAddress("1.1.7")
        await tunnel.disconnect()

    async def test_cemi_server_address_falls_back(
        self, fake_hid: FakeHIDModule
    ) -> None:
        """Test the Device Object is read when the cEMI Server Object isn't answered."""
        interface = fake_hid.interface
        interface.features[DeviceFeature.DEVICE_DESCRIPTOR_TYPE_0] = b"\x03\x10"
        tunnel = self.tunnel()
        await tunnel.connect()
        assert interface.written_cemi()[2:5] == [
            bytes.fromhex("fc000801391001"),  # PID_CEMI_SERVER_SNA: not answered
            bytes.fromhex("fc000001391001"),  # PID_SUBNET_ADDR
            bytes.fromhex("fc0000013a1001"),  # PID_DEVICE_ADDR
        ]
        assert self.xknx.current_address == IndividualAddress("1.0.2")
        await tunnel.disconnect()

    async def test_address_from_confirmation(
        self, fake_hid: FakeHIDModule, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Test an address that can't be read is taken from the first L_Data.con."""
        interface = fake_hid.interface
        del interface.properties[(0, 57)]
        # the interface puts in its own address for the requested 0.0.0
        interface.confirmation_source = b"\x10\x02"
        tunnel = self.tunnel()
        await tunnel.connect()
        assert self.xknx.current_address == IndividualAddress(0)
        # a request with a source of its own doesn't tell the interface's address
        await tunnel.send_cemi(GROUP_WRITE)
        await until(lambda: self.cemi_received.call_count == 1)
        assert tunnel.info is not None
        assert tunnel.info.individual_address is None
        with caplog.at_level(logging.INFO, logger="xknx.log"):
            await tunnel.send_cemi(_group_write(IndividualAddress(0)))
            await until(lambda: self.cemi_received.call_count == 2)
        assert self.xknx.current_address == IndividualAddress("1.0.2")
        assert tunnel.info.individual_address == IndividualAddress("1.0.2")
        assert "sends with the individual address 1.0.2" in caplog.text
        # no "sent with ... instead of 0.0.0"
        assert "instead of" not in caplog.text
        await tunnel.disconnect()

    async def test_data_secure_unknown_address(
        self, fake_hid: FakeHIDModule, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Test Data Secure telegrams wait for the interface's address; the connect doesn't fail."""
        interface = fake_hid.interface
        del interface.properties[(0, 57)]
        interface.confirmation_source = b"\x10\x02"
        keyring = sync_load_keyring(USB_KEYRING, "test")
        self.xknx.cemi_handler.data_secure_init(keyring)
        tunnel = self.tunnel(keyring=keyring)
        with caplog.at_level(logging.WARNING, logger="xknx.log"):
            await tunnel.connect()
        assert "Data Secure telegrams are not sent until it is known" in caplog.text
        assert self.states[-1][0] is XknxConnectionState.CONNECTED
        with pytest.raises(CommunicationError, match="Data Secure telegrams can't"):
            await tunnel.send_cemi(self._secure_write())
        assert not [cemi for cemi in interface.written_cemi() if cemi[0] == 0x11]
        # a plain telegram tells the address; 1.0.2 is not the keyring's 1.0.12
        caplog.clear()
        with caplog.at_level(logging.WARNING, logger="xknx.log"):
            await tunnel.send_cemi(_group_write(IndividualAddress(0)))
            await until(lambda: self.cemi_received.call_count == 1)
        assert "1.0.2, which is no interface of the keyring" in caplog.text
        assert "may be dropped unless the devices know this address" in caplog.text
        await tunnel.send_cemi(self._secure_write())
        await tunnel.disconnect()

    def _secure_write(self) -> CEMIFrame:
        """Return a Data Secure group write from the interface's address."""
        data_secure = self.xknx.cemi_handler.data_secure
        assert data_secure is not None
        secure_data = data_secure.outgoing_cemi(
            CEMILData.init_from_telegram(
                Telegram(
                    destination_address=GroupAddress("31/7/255"),
                    payload=GroupValueWrite(DPTBinary(1)),
                ),
                src_addr=self.xknx.current_address,
            )
        )
        return CEMIFrame(code=CEMIMessageCode.L_DATA_REQ, data=secure_data)

    @staticmethod
    def _note_hid_imports(
        fake_hid: FakeHIDModule, monkeypatch: pytest.MonkeyPatch
    ) -> list[threading.Thread]:
        """Make `hid` importable as the fake module again; return the importing threads."""
        threads: list[threading.Thread] = []

        class Loader(importlib.abc.Loader):
            """Load the fake hidapi module."""

            def create_module(self, spec: ModuleSpec) -> ModuleType:
                """Return the fake hidapi module."""
                return fake_hid

            def exec_module(self, module: ModuleType) -> None:
                """Leave the fake module as it is."""

        class Finder(importlib.abc.MetaPathFinder):
            """Find hidapi and note the thread importing it."""

            def find_spec(
                self,
                fullname: str,
                path: Sequence[str] | None,
                target: ModuleType | None = None,
            ) -> ModuleSpec | None:
                """Return the spec of the fake hidapi module for `hid`."""
                if fullname != "hid":
                    return None
                threads.append(threading.current_thread())
                return importlib.util.spec_from_loader(fullname, Loader())

        monkeypatch.delitem(sys.modules, "hid")
        monkeypatch.setattr(sys, "meta_path", [Finder(), *sys.meta_path])
        return threads

    async def test_backends_imported_on_a_kept_thread_on_macos(
        self, fake_hid: FakeHIDModule, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test hidapi is first imported on a thread that is kept, on macOS."""
        threads = self._note_hid_imports(fake_hid, monkeypatch)
        monkeypatch.setattr(sys, "platform", "darwin")
        tunnel = self.tunnel()
        await tunnel.connect()
        await tunnel.disconnect()
        await tunnel.connect()
        await tunnel.disconnect()
        # hidapi crashes the interpreter at exit when the thread that imported it has
        # ended by then: imported once, on a daemon thread that is still running
        assert len(threads) == 1
        thread = threads[0]
        assert thread.name == "xknx-hid-import"
        assert thread.daemon
        assert thread.is_alive()
        assert thread is not threading.current_thread()

    def test_backends_imported_on_the_calling_thread_elsewhere(
        self, fake_hid: FakeHIDModule, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test hidapi is imported on the calling thread on other platforms."""
        threads = self._note_hid_imports(fake_hid, monkeypatch)
        monkeypatch.setattr(sys, "platform", "linux")
        assert hid_device._backend("hid") is fake_hid
        assert threads == [threading.current_thread()]

    def test_backend_imported_meanwhile_on_macos(
        self, fake_hid: FakeHIDModule, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test an import waiting for the lock uses the module another thread imported."""
        threads = self._note_hid_imports(fake_hid, monkeypatch)
        monkeypatch.setattr(sys, "platform", "darwin")

        class ImportedMeanwhile:
            """A lock another thread held while it imported hidapi."""

            def __enter__(self) -> None:
                sys.modules["hid"] = fake_hid

            def __exit__(self, *args: object) -> None:
                """Release nothing."""

        monkeypatch.setattr(hid_device, "_IMPORT_LOCK", ImportedMeanwhile())
        assert hid_device._backend("hid") is fake_hid
        # found imported: no thread of its own
        assert not threads

    def test_missing_backend_on_macos(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Test a missing hidapi is reported from the import thread on macOS."""

        class Missing(importlib.abc.MetaPathFinder):
            """Fail the import of hidapi as if it was not installed."""

            def find_spec(
                self,
                fullname: str,
                path: Sequence[str] | None,
                target: ModuleType | None = None,
            ) -> ModuleSpec | None:
                """Raise for `hid`."""
                if fullname != "hid":
                    return None
                raise ModuleNotFoundError(fullname)

        monkeypatch.setattr(sys, "platform", "darwin")
        monkeypatch.delitem(sys.modules, "hid", raising=False)
        monkeypatch.setattr(sys, "meta_path", [Missing(), *sys.meta_path])
        with pytest.raises(CommunicationError, match="pip install xknx"):
            hid_device._backend("hid")

    @pytest.mark.parametrize(("address", "warned"), [(b"\x0c", False), (b"\x02", True)])
    async def test_data_secure_keyring_address(
        self,
        fake_hid: FakeHIDModule,
        caplog: pytest.LogCaptureFixture,
        address: bytes,
        warned: bool,
    ) -> None:
        """Test the address is checked against the keyring's interfaces."""
        fake_hid.interface.properties[(0, 58)] = address
        keyring = sync_load_keyring(USB_KEYRING, "test")
        self.xknx.cemi_handler.data_secure_init(keyring)
        tunnel = self.tunnel(keyring=keyring)
        with caplog.at_level(logging.WARNING, logger="xknx.log"):
            await tunnel.connect()
        assert ("no interface of the keyring" in caplog.text) is warned
        if warned:
            assert "USB interfaces of the keyring: 1.0.12" in caplog.text
        await tunnel.disconnect()

    async def test_confirmation_source(
        self, fake_hid: FakeHIDModule, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Test an interface sending with another source than requested is warned about once."""
        tunnel = self.tunnel()
        await tunnel.connect()
        assert usb_tunnel._l_data_source(b"\x2e") is None
        assert usb_tunnel._l_data_source(bytes.fromhex("2e00bce0")) is None
        with caplog.at_level(logging.WARNING, logger="xknx.log"):
            # too short to tell a source
            tunnel._check_confirmation_source(bytes.fromhex("2e00bce0"))
            # without a request: compared with the interface's address
            tunnel._cemi_received(bytes.fromhex("2e00bce010020a03010081"))
            assert not caplog.text
        fake_hid.interface.confirmation_source = b"\x10\x09"
        with caplog.at_level(logging.WARNING, logger="xknx.log"):
            await tunnel.send_cemi(GROUP_WRITE)
            await until(lambda: self.cemi_received.call_count == 2)
            await tunnel.send_cemi(GROUP_WRITE)
            await until(lambda: self.cemi_received.call_count == 3)
        assert caplog.text.count("sent with the individual address 1.0.9") == 1
        assert "instead of 1.0.2" in caplog.text
        await tunnel.disconnect()

    async def test_reset_sets_up_again(self, fake_hid: FakeHIDModule) -> None:
        """Test M_Reset.ind: the communication mode is set again."""
        tunnel = self.tunnel()
        await tunnel.connect()
        interface = fake_hid.interface
        self.states.clear()
        interface.reset()
        await until(lambda: interface.properties[(8, 52)] == b"\x00")
        await until(
            lambda: (
                bool(self.states)
                and self.states[-1][0] is XknxConnectionState.CONNECTED
            )
        )
        assert self.states == [
            (XknxConnectionState.CONNECTING, XknxConnectionType.USB),
            (XknxConnectionState.CONNECTED, XknxConnectionType.USB),
        ]
        assert interface.features[DeviceFeature.ACTIVE_EMI_TYPE] == b"\x03"
        # the reset indication isn't passed on
        self.cemi_received.assert_not_called()
        await tunnel.send_cemi(GROUP_WRITE)
        await tunnel.disconnect()

    async def test_reset_reconnects_when_setup_fails(
        self, fake_hid: FakeHIDModule
    ) -> None:
        """Test an interface not answering after M_Reset.ind is reconnected."""
        tunnel = USBTunnel(
            self.xknx,
            cemi_received_callback=self.cemi_received,
            auto_reconnect=True,
            auto_reconnect_wait=0,
        )
        await tunnel.connect()
        interface = fake_hid.interface
        interface.answers = False
        interface.reset()
        await until(lambda: self.states[-1][0] is XknxConnectionState.DISCONNECTED)
        interface.answers = True
        await until(lambda: self.states[-1][0] is XknxConnectionState.CONNECTED)
        assert interface.open_count >= 2
        await tunnel.stop_reconnect()
        await tunnel.disconnect()

    async def test_reset_during_setup(self, fake_hid: FakeHIDModule) -> None:
        """Test M_Reset.ind and a bus connection info before the connection is set up."""
        tunnel = self.tunnel()
        tunnel._cemi_received(b"\xf0")
        assert tunnel._setup_task is None
        self.cemi_received.assert_not_called()
        # taken over, but the state is only set when the setup is done
        tunnel._bus_connection_changed(True)
        assert not self.states

    async def test_bus_not_connected_on_connect(self, fake_hid: FakeHIDModule) -> None:
        """Test an interface without bus connection is connected, but the state is disconnected."""
        interface = fake_hid.interface
        interface.features[DeviceFeature.BUS_CONNECTION_STATUS] = b"\x00"
        tunnel = self.tunnel()
        await tunnel.connect()
        assert self.states[-1][0] is XknxConnectionState.DISCONNECTED
        with pytest.raises(CommunicationError, match="not connected to the bus"):
            await tunnel.send_cemi(GROUP_WRITE)
        interface.send_frame(
            device_feature_frame(
                DeviceFeatureService.INFO, DeviceFeature.BUS_CONNECTION_STATUS, b"\x01"
            )
        )
        await until(lambda: self.states[-1][0] is XknxConnectionState.CONNECTED)
        await tunnel.send_cemi(GROUP_WRITE)
        await tunnel.disconnect()

    async def test_unexpected_error_on_connect(self, fake_hid: FakeHIDModule) -> None:
        """Test any error during the setup closes the interface again."""
        tunnel = self.tunnel()
        with (
            patch.object(USBTunnel, "_setup", AsyncMock(side_effect=IndexError)),
            pytest.raises(IndexError),
        ):
            await tunnel.connect()
        assert fake_hid.closed == 1
        assert self.states[-1][0] is XknxConnectionState.DISCONNECTED

    async def test_lost_during_first_connect(self, fake_hid: FakeHIDModule) -> None:
        """Test an interface lost while connecting the first time isn't reconnected."""
        interface = fake_hid.interface
        handle = interface._handle

        def unplug_on_comm_mode(frame: USBTransferFrame) -> None:
            if frame.body[:1] == b"\xf6":
                interface.unplugged.set()
                return
            handle(frame)

        interface._handle = unplug_on_comm_mode  # type: ignore[method-assign]
        tunnel = USBTunnel(
            self.xknx,
            cemi_received_callback=self.cemi_received,
            auto_reconnect=True,
            auto_reconnect_wait=0,
        )
        with pytest.raises(CommunicationError):
            await tunnel.connect()
        assert tunnel._reconnect_task is None
        await asyncio.sleep(0.05)
        assert interface.open_count == 1
        assert fake_hid.closed == 1

    @pytest.mark.parametrize(
        ("request_frame", "error"),
        [
            # Device Feature Get "manufacturer code": more requests follow
            (b"\x04", "not connected"),
            # M_PropRead.req of PID_MAX_APDU_LENGTH: the last request of the setup
            (bytes.fromhex("fc000001381001"), "lost during the setup"),
        ],
    )
    async def test_lost_during_optional_request_of_first_connect(
        self, fake_hid: FakeHIDModule, request_frame: bytes, error: str
    ) -> None:
        """Test an interface lost while an answer it may not give is awaited fails the connect."""
        interface = fake_hid.interface
        _unplug_on(interface, request_frame)
        tunnel = USBTunnel(
            self.xknx,
            cemi_received_callback=self.cemi_received,
            auto_reconnect=True,
            auto_reconnect_wait=0,
        )
        with pytest.raises(CommunicationError, match=error):
            await tunnel.connect()
        assert interface.written[-1].body == request_frame
        assert tunnel._reconnect_task is None
        assert self.states[-1][0] is XknxConnectionState.DISCONNECTED
        assert interface.open_count == 1
        assert fake_hid.closed == 1

    async def test_lost_during_optional_request_of_reconnect(
        self, fake_hid: FakeHIDModule
    ) -> None:
        """Test an interface lost at the end of a reconnect's setup is reconnected again."""
        tunnel = USBTunnel(
            self.xknx,
            cemi_received_callback=self.cemi_received,
            auto_reconnect=True,
            auto_reconnect_wait=0,
        )
        await tunnel.connect()
        interface = fake_hid.interface
        interface.unplugged.set()
        await until(lambda: self.states[-1][0] is XknxConnectionState.DISCONNECTED)
        unplugged = _unplug_on(interface, bytes.fromhex("fc000001381001"))
        interface.unplugged.clear()
        # lost again while the reconnect reads PID_MAX_APDU_LENGTH
        await until(lambda: unplugged.is_set() and tunnel._lost)
        assert not tunnel._established
        interface.unplugged.clear()
        await until(lambda: self.states[-1][0] is XknxConnectionState.CONNECTED)
        assert interface.open_count == 3
        assert tunnel._device is not None
        assert tunnel._device._reader is not None
        assert tunnel._device._reader.is_alive()
        await tunnel.send_cemi(GROUP_WRITE)
        await tunnel.stop_reconnect()
        await tunnel.disconnect()

    async def test_lost_during_setup_after_reset(self, fake_hid: FakeHIDModule) -> None:
        """Test an interface lost while it is set up again after a reset is reconnected."""
        tunnel = USBTunnel(
            self.xknx,
            cemi_received_callback=self.cemi_received,
            auto_reconnect=True,
            auto_reconnect_wait=0,
        )
        await tunnel.connect()
        interface = fake_hid.interface
        unplugged = _unplug_on(interface, bytes.fromhex("fc000001381001"))
        interface.reset()
        await until(lambda: unplugged.is_set() and tunnel._lost)
        # the setup doesn't go on beside the reconnect
        await until(lambda: tunnel._setup_task is None)
        assert not tunnel._established
        interface.unplugged.clear()
        await until(lambda: self.states[-1][0] is XknxConnectionState.CONNECTED)
        assert interface.open_count == 2
        await tunnel.stop_reconnect()
        await tunnel.disconnect()

    async def test_comm_mode_refused(self, fake_hid: FakeHIDModule) -> None:
        """Test an interface refusing the data link layer."""
        interface = fake_hid.interface

        def refuse(frame: object, original=interface._handle) -> None:  # noqa: ANN001
            body = getattr(frame, "body", b"")
            if body[:1] == b"\xf6":
                interface.send_cemi(
                    bytes((0xF5,)) + body[1:5] + bytes((0x00, 0x01, 0x05))
                )
                return
            original(frame)

        interface._handle = refuse  # type: ignore[method-assign]
        with pytest.raises(CommunicationError, match="PID_COMM_MODE"):
            await self.tunnel().connect()

    async def test_no_comm_mode(self, fake_hid: FakeHIDModule) -> None:
        """Test an interface without PID_COMM_MODE: it supports the data link layer only."""
        interface = fake_hid.interface
        del interface.properties[(8, 52)]
        # "Void DP": write access to a non existing property
        interface.refused_writes[(8, 52)] = 0x07
        tunnel = self.tunnel()
        await tunnel.connect()
        assert interface.written_cemi() == [
            bytes.fromhex("f6000801341001 00"),  # PID_COMM_MODE := data link layer
            # not read back
            bytes.fromhex("fc000001391001"),  # PID_SUBNET_ADDR
            bytes.fromhex("fc0000013a1001"),  # PID_DEVICE_ADDR
            bytes.fromhex("fc000001381001"),  # PID_MAX_APDU_LENGTH
        ]
        assert self.states[-1][0] is XknxConnectionState.CONNECTED
        await tunnel.send_cemi(GROUP_WRITE)
        await until(lambda: self.cemi_received.call_count == 1)
        # after a reset it is set up again the same way
        interface.reset()
        await until(lambda: len(interface.written_cemi()) == 9)
        await until(lambda: self.states[-1][0] is XknxConnectionState.CONNECTED)
        await tunnel.disconnect()

    async def test_no_comm_mode_for_busmonitor(self, fake_hid: FakeHIDModule) -> None:
        """Test an interface without PID_COMM_MODE can't be switched to the bus monitor mode."""
        interface = fake_hid.interface
        del interface.properties[(8, 52)]
        interface.refused_writes[(8, 52)] = 0x07
        with pytest.raises(
            CommunicationError, match="PID_COMM_MODE failed: CEMI_ERROR_VOID_DP"
        ):
            await self.tunnel(busmonitor=True).connect()
        assert fake_hid.closed == 1

    async def test_comm_mode_not_switched(self, fake_hid: FakeHIDModule) -> None:
        """Test an interface confirming the data link layer without switching to it."""
        interface = fake_hid.interface

        def ignore(frame: object, original=interface._handle) -> None:  # noqa: ANN001
            body = getattr(frame, "body", b"")
            if body[:1] == b"\xf6":
                interface.send_cemi(bytes((0xF5,)) + body[1:7])
                return
            original(frame)

        interface._handle = ignore  # type: ignore[method-assign]
        with pytest.raises(CommunicationError, match=r"did not switch.*it is in ff"):
            await self.tunnel().connect()

    async def test_not_found(self, fake_hid: FakeHIDModule) -> None:
        """Test no interface found."""
        fake_hid.enumeration.clear()
        with pytest.raises(CommunicationError, match="No KNX USB interface found"):
            await self.tunnel().connect()
        assert self.states[-1][0] is XknxConnectionState.DISCONNECTED

    async def test_by_path(self, fake_hid: FakeHIDModule) -> None:
        """Test selecting an interface by its path."""
        await (tunnel := self.tunnel(path=b"usb-path-1")).connect()
        await tunnel.disconnect()
        with pytest.raises(CommunicationError, match="No KNX USB interface at"):
            await self.tunnel(path=b"elsewhere").connect()

    async def test_open_fails(self, fake_hid: FakeHIDModule) -> None:
        """Test an interface that can't be opened."""
        fake_hid.interfaces.clear()
        with pytest.raises(CommunicationError, match="Could not open"):
            await self.tunnel().connect()

    async def test_unplugged_without_reconnect(self, fake_hid: FakeHIDModule) -> None:
        """Test unplugging the interface."""
        tunnel = self.tunnel()
        await tunnel.connect()
        fake_hid.interface.unplugged.set()
        await until(lambda: self.states[-1][0] is XknxConnectionState.DISCONNECTED)
        await until(lambda: fake_hid.closed == 1)
        with pytest.raises(CommunicationError):
            await tunnel.send_cemi(
                CEMIFrame(code=CEMIMessageCode.M_RESET_REQ, data=None)
            )
        await tunnel.disconnect()

    async def test_unplugged_and_reconnected(self, fake_hid: FakeHIDModule) -> None:
        """Test the interface is connected again when it's back."""
        tunnel = USBTunnel(
            self.xknx,
            cemi_received_callback=self.cemi_received,
            auto_reconnect=True,
            auto_reconnect_wait=0,
        )
        await tunnel.connect()
        interface = fake_hid.interface
        interface.unplugged.set()
        await until(lambda: self.states[-1][0] is XknxConnectionState.DISCONNECTED)
        # reconnect attempts fail while it is unplugged
        await asyncio.sleep(0.05)
        assert [state for state, _ in self.states].count(
            XknxConnectionState.CONNECTING
        ) > 2
        interface.unplugged.clear()
        await until(lambda: self.states[-1][0] is XknxConnectionState.CONNECTED)
        assert interface.open_count == 2
        await tunnel.stop_reconnect()
        await tunnel.disconnect()

    async def test_stop_reconnect(self, fake_hid: FakeHIDModule) -> None:
        """Test a running reconnect is stopped."""
        tunnel = USBTunnel(
            self.xknx,
            cemi_received_callback=self.cemi_received,
            auto_reconnect=True,
            auto_reconnect_wait=0,
        )
        await tunnel.connect()
        fake_hid.interface.unplugged.set()
        await until(lambda: self.states[-1][0] is XknxConnectionState.DISCONNECTED)
        await tunnel.stop_reconnect()
        await asyncio.sleep(0.1)
        await tunnel.disconnect()
        assert self.states[-1][0] is XknxConnectionState.DISCONNECTED

    @pytest.mark.parametrize("stop_reconnect_first", [False, True])
    async def test_stopped_while_reconnect_opens(
        self,
        fake_hid: FakeHIDModule,
        monkeypatch: pytest.MonkeyPatch,
        stop_reconnect_first: bool,
    ) -> None:
        """Test the interface a stopped reconnect was opening is closed again."""
        tunnel = USBTunnel(
            self.xknx,
            cemi_received_callback=self.cemi_received,
            auto_reconnect=True,
            auto_reconnect_wait=0,
        )
        await tunnel.connect()
        interface = fake_hid.interface
        interface.unplugged.set()
        await until(lambda: self.states[-1][0] is XknxConnectionState.DISCONNECTED)
        await until(lambda: fake_hid.closed == 1)

        opening = threading.Event()
        opened = threading.Event()
        open_path = FakeHIDDevice.open_path

        def slow_open_path(device: FakeHIDDevice, path: bytes) -> None:
            opening.set()
            assert opened.wait(2)
            open_path(device, path)

        monkeypatch.setattr(FakeHIDDevice, "open_path", slow_open_path)
        interface.unplugged.clear()
        await until(opening.is_set)
        stop = asyncio.create_task(
            tunnel.stop_reconnect() if stop_reconnect_first else tunnel.disconnect()
        )
        await asyncio.sleep(0.05)
        # the executor's thread still opens the interface: that is waited for
        assert not stop.done()
        opened.set()
        await stop
        assert tunnel._reconnect_task is None
        assert interface.open_count == 2
        assert fake_hid.closed == 2
        await tunnel.disconnect()
        assert fake_hid.closed == 2
        assert self.states[-1][0] is XknxConnectionState.DISCONNECTED

    async def test_open_cancelled(
        self, fake_hid: FakeHIDModule, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test a cancelled open keeps what was opened for close(), and nothing when opening failed."""
        info = find_usb_interfaces()[0]
        opening = threading.Event()
        opened = threading.Event()
        open_path = FakeHIDDevice.open_path

        def slow_open_path(device: FakeHIDDevice, path: bytes) -> None:
            opening.set()
            assert opened.wait(2)
            open_path(device, path)

        monkeypatch.setattr(FakeHIDDevice, "open_path", slow_open_path)
        for unplugged, closed in ((False, 1), (True, 1)):
            opening.clear()
            opened.clear()
            if unplugged:
                fake_hid.interface.unplugged.set()
            device = HIDDevice(info, report_received=Mock(), connection_lost=Mock())
            task = asyncio.create_task(device.open())
            await until(opening.is_set)
            task.cancel()
            await asyncio.sleep(0)
            opened.set()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert (device._device is None) is unplugged
            assert device._reader is None
            await device.close()
            assert fake_hid.closed == closed

    async def test_ignored_frames(self, fake_hid: FakeHIDModule) -> None:
        """Test invalid and foreign frames are dropped."""
        tunnel = self.tunnel()
        await tunnel.connect()
        interface = fake_hid.interface
        # header length 7
        interface.send_report(bytes.fromhex("011309000700010f01000001"))
        # a partial packet without start packet
        interface.send_report(bytes.fromhex("012403000102"))
        interface.send_frame(
            USBTransferFrame(
                protocol=ProtocolID.KNX_TUNNEL, service=EMIID.EMI2, body=b"\x29\x00"
            )
        )
        interface.send_frame(
            USBTransferFrame(protocol=ProtocolID.M_BUS_TUNNEL, service=0, body=b"\x00")
        )
        interface.send_frame(
            USBTransferFrame(
                protocol=ProtocolID.BUS_ACCESS_SERVER_FEATURE,
                service=DeviceFeatureService.INFO,
                body=b"\x99",
            )
        )
        # a property confirmation too short to parse
        interface.send_cemi(bytes.fromhex("fb0000"))
        # and one frame that is passed on, after all others were handled
        interface.send_cemi(bytes.fromhex("2900bce0102f0012030080346a"))
        await until(lambda: self.cemi_received.call_count == 1)
        assert self.cemi_received.call_args.args[0][0] == 0x29
        await tunnel.disconnect()

    async def test_requests_failed_by_unplugging(
        self, fake_hid: FakeHIDModule, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test requests waiting for an answer fail when the interface is gone."""
        monkeypatch.setattr(usb_tunnel, "DEVICE_FEATURE_GET_TIMEOUT", 5)
        monkeypatch.setattr(usb_tunnel, "LOCAL_MANAGEMENT_TIMEOUT", 5)
        tunnel = self.tunnel()
        await tunnel.connect()
        interface = fake_hid.interface
        interface.answers = False
        feature = asyncio.create_task(
            tunnel._feature_get(DeviceFeature.MANUFACTURER_CODE)
        )
        prop = asyncio.create_task(tunnel._read_max_apdu_length())
        await until(lambda: len(interface.written) >= 11)
        interface.unplugged.set()
        with pytest.raises(CommunicationError, match="USB connection closed"):
            await feature
        # the APDU length falls back to the one of a short frame
        assert await prop == 15
        await tunnel.disconnect()

    async def test_management_timeout(self, fake_hid: FakeHIDModule) -> None:
        """Test a property request without confirmation."""
        tunnel = self.tunnel()
        await tunnel.connect()
        fake_hid.interface.answers = False
        with pytest.raises(CommunicationError, match="did not confirm"):
            await tunnel._property_write(
                ResourceObjectType.OBJECT_CEMI_SERVER,
                ResourceCEMIServerPropertyId.PID_COMM_MODE,
                b"\x01",
            )
        await tunnel.disconnect()

    async def test_disconnect_when_writing_fails(self, fake_hid: FakeHIDModule) -> None:
        """Test disconnecting an interface that no longer takes writes."""
        tunnel = self.tunnel()
        await tunnel.connect()
        fake_hid.interface.write_result = -1
        await tunnel.disconnect()
        assert fake_hid.closed == 1
        # nothing to write to any more
        with pytest.raises(CommunicationError, match="not connected"):
            await tunnel._send_tunnel_frame(b"\xf1")

    async def test_failing_write_reconnects(self, fake_hid: FakeHIDModule) -> None:
        """Test an interface that takes no reports any more is reconnected."""
        tunnel = USBTunnel(
            self.xknx,
            cemi_received_callback=self.cemi_received,
            auto_reconnect=True,
            auto_reconnect_wait=0,
        )
        await tunnel.connect()
        interface = fake_hid.interface
        # reading goes on without an error
        interface.write_result = -1
        with pytest.raises(CommunicationError, match="returned -1"):
            await tunnel.send_cemi(GROUP_WRITE)
        assert self.states[-1][0] is XknxConnectionState.DISCONNECTED
        with pytest.raises(CommunicationError, match="not connected"):
            await tunnel.send_cemi(GROUP_WRITE)
        # reconnecting fails while it takes none
        await until(lambda: interface.open_count >= 3)
        assert XknxConnectionState.CONNECTED not in [
            state for state, _ in self.states[2:]
        ]
        interface.write_result = None
        await until(lambda: self.states[-1][0] is XknxConnectionState.CONNECTED)
        await tunnel.send_cemi(GROUP_WRITE)
        await tunnel.stop_reconnect()
        await tunnel.disconnect()
        assert fake_hid.closed == interface.open_count

    async def test_failing_write_leaves_no_unretrieved_exception(
        self, fake_hid: FakeHIDModule
    ) -> None:
        """Test a request failing while it is sent leaves no exception for asyncio to report."""
        reported: list[dict[str, Any]] = []
        loop = asyncio.get_running_loop()
        loop.set_exception_handler(lambda _loop, context: reported.append(context))
        tunnel = USBTunnel(
            self.xknx,
            cemi_received_callback=self.cemi_received,
            auto_reconnect=True,
            auto_reconnect_wait=0,
        )
        await tunnel.connect()
        interface = fake_hid.interface
        opened = interface.open_count
        interface.write_result = -1
        with pytest.raises(CommunicationError, match="returned -1"):
            await tunnel.send_cemi(GROUP_WRITE)
        # every reconnect fails sending its first request
        await until(lambda: interface.open_count >= opened + 3)
        interface.write_result = None
        await until(lambda: self.states[-1][0] is XknxConnectionState.CONNECTED)
        await tunnel.stop_reconnect()
        await tunnel.disconnect()
        gc.collect()
        assert not reported

    async def test_failing_write_without_reconnect(
        self, fake_hid: FakeHIDModule, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Test an interface that takes no reports any more is closed without auto_reconnect."""
        tunnel = self.tunnel()
        await tunnel.connect()
        fake_hid.interface.write_result = -1
        with pytest.raises(CommunicationError, match="returned -1"):
            await tunnel.send_cemi(GROUP_WRITE)
        assert self.states[-1][0] is XknxConnectionState.DISCONNECTED
        await until(lambda: fake_hid.closed == 1)
        assert "did not take a report" in caplog.text
        assert "auto_reconnect is disabled" in caplog.text
        await tunnel.disconnect()
        assert fake_hid.interface.open_count == 1

    async def test_failing_write_to_lost_interface(
        self, fake_hid: FakeHIDModule, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Test a write failing because the interface was lost meanwhile is no second loss."""
        tunnel = USBTunnel(
            self.xknx,
            cemi_received_callback=self.cemi_received,
            auto_reconnect=True,
            auto_reconnect_wait=0,
        )
        await tunnel.connect()

        async def write(device: HIDDevice, report: bytes) -> None:
            # the reader thread noticed first
            tunnel._device_lost()
            raise CommunicationError("Writing failed")

        with (
            patch.object(HIDDevice, "write", write),
            pytest.raises(CommunicationError, match="Writing failed"),
        ):
            await tunnel.send_cemi(GROUP_WRITE)
        assert caplog.text.count("Lost connection") == 1
        assert "did not take a report" not in caplog.text
        reconnect_task = tunnel._reconnect_task
        assert reconnect_task is not None
        await until(lambda: self.states[-1][0] is XknxConnectionState.CONNECTED)
        assert reconnect_task.done()
        assert fake_hid.interface.open_count == 2
        await tunnel.stop_reconnect()
        await tunnel.disconnect()

    async def test_failing_write_on_first_connect(
        self, fake_hid: FakeHIDModule, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Test an interface that takes no reports fails the first connect, without a reconnect."""
        fake_hid.interface.write_result = -1
        tunnel = USBTunnel(
            self.xknx,
            cemi_received_callback=self.cemi_received,
            auto_reconnect=True,
            auto_reconnect_wait=0,
        )
        with (
            caplog.at_level(logging.WARNING, logger="xknx.log"),
            pytest.raises(CommunicationError, match="returned -1"),
        ):
            await tunnel.connect()
        assert "did not take a report" not in caplog.text
        assert tunnel._reconnect_task is None
        assert fake_hid.interface.open_count == 1
        assert fake_hid.closed == 1

    async def test_reconnect_survives_unexpected_errors(
        self, fake_hid: FakeHIDModule
    ) -> None:
        """Test reconnecting goes on after an unexpected error, until disconnected."""
        tunnel = USBTunnel(
            self.xknx,
            cemi_received_callback=self.cemi_received,
            auto_reconnect=True,
            auto_reconnect_wait=0,
        )
        await tunnel.connect()
        with patch.object(
            USBTunnel, "_connect", AsyncMock(side_effect=RuntimeError("boom"))
        ) as connect:
            fake_hid.interface.unplugged.set()
            await until(lambda: connect.await_count >= 2)
            # disconnecting ends the reconnect
            await tunnel.disconnect()
            count = connect.await_count
            await asyncio.sleep(0.05)
            assert connect.await_count == count


class TestWriteIndividualAddress:
    """Setting the individual address of a cEMI interface on connect."""

    def tunnel(self, **kwargs: object) -> USBTunnel:
        """Create a tunnel."""
        # pylint: disable=attribute-defined-outside-init
        self.xknx = XKNX()
        return USBTunnel(
            self.xknx,
            cemi_received_callback=Mock(),
            auto_reconnect=False,
            **kwargs,  # type: ignore[arg-type]
        )

    @staticmethod
    def property_writes(interface: FakeInterface) -> list[str]:
        """Return the M_PropWrite.req the host sent, in hex."""
        return [cemi.hex() for cemi in interface.written_cemi() if cemi[0] == 0xF6]

    @staticmethod
    def handle_writes(
        interface: FakeInterface,
        handler: Callable[[FakeInterface, tuple[int, int], bytes], bool],
    ) -> None:
        """Let `handler` see each M_PropWrite.req first; it returns whether it handled it."""
        handle = interface._handle

        def handle_write(frame: USBTransferFrame) -> None:
            cemi = frame.body
            if frame.protocol == ProtocolID.KNX_TUNNEL and cemi[:1] == b"\xf6":
                key = (int.from_bytes(cemi[1:3], "big"), cemi[4])
                if handler(interface, key, cemi):
                    return
            handle(frame)

        interface._handle = handle_write  # type: ignore[method-assign]

    async def test_write(
        self, fake_hid: FakeHIDModule, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Test another address is written to the Device Object, only the octet that differs."""
        interface = fake_hid.interface
        tunnel = self.tunnel(individual_address=IndividualAddress("1.0.12"))
        with caplog.at_level(logging.INFO, logger="xknx.log"):
            await tunnel.connect()
        assert self.property_writes(interface)[1:] == [
            "f60000013a10010c",  # PID_DEVICE_ADDR
        ]
        assert interface.properties[(0, 57)] == b"\x10"
        assert interface.properties[(0, 58)] == b"\x0c"
        assert self.xknx.current_address == IndividualAddress("1.0.12")
        assert tunnel.info is not None
        assert tunnel.info.individual_address == IndividualAddress("1.0.12")
        assert "Changed the individual address of KNX USB interface" in caplog.text
        assert "from 1.0.2 to 1.0.12" in caplog.text
        await tunnel.disconnect()

        # connected again: it has that address now, only PID_COMM_MODE is written
        interface.written.clear()
        await tunnel.connect()
        assert self.property_writes(interface) == ["f600080134100100"]
        await tunnel.disconnect()

    async def test_write_both_octets(self, fake_hid: FakeHIDModule) -> None:
        """Test both properties are written when both octets differ, and read back."""
        interface = fake_hid.interface
        tunnel = self.tunnel(individual_address=IndividualAddress("2.3.12"))
        await tunnel.connect()
        assert self.property_writes(interface)[1:] == [
            "f600000139100123",  # PID_SUBNET_ADDR
            "f60000013a10010c",  # PID_DEVICE_ADDR
        ]
        reads = [cemi.hex() for cemi in interface.written_cemi() if cemi[0] == 0xFC]
        # read by the setup, before writing and back
        assert reads.count("fc000001391001") == 3
        assert reads.count("fc0000013a1001") == 3
        assert self.xknx.current_address == IndividualAddress("2.3.12")
        await tunnel.disconnect()

    async def test_without_address_nothing_is_written(
        self, fake_hid: FakeHIDModule
    ) -> None:
        """Test the address is only read without a configured one."""
        tunnel = self.tunnel()
        await tunnel.connect()
        assert self.property_writes(fake_hid.interface) == ["f600080134100100"]
        await tunnel.disconnect()

    async def test_cemi_server_object(self, fake_hid: FakeHIDModule) -> None:
        """Test a stand-alone USB interface's address is written to the cEMI Server Object."""
        interface = fake_hid.interface
        interface.features[DeviceFeature.DEVICE_DESCRIPTOR_TYPE_0] = b"\x03\x10"
        interface.properties[(8, 57)] = b"\x11"
        interface.properties[(8, 58)] = b"\x07"
        tunnel = self.tunnel(individual_address=IndividualAddress("1.2.8"))
        await tunnel.connect()
        assert self.property_writes(interface)[1:] == [
            "f600080139100112",  # PID_CEMI_SERVER_SNA
            "f60008013a100108",  # PID_CEMI_SERVER_DEVICE_ADDRESS
        ]
        # the end device part's address is left alone
        assert interface.properties[(0, 58)] == b"\x02"
        assert self.xknx.current_address == IndividualAddress("1.2.8")
        await tunnel.disconnect()

    async def test_end_device_address_refused(self, fake_hid: FakeHIDModule) -> None:
        """Test the cEMI Server of a combined device doesn't get the end device part's address."""
        interface = fake_hid.interface
        interface.features[DeviceFeature.DEVICE_DESCRIPTOR_TYPE_0] = b"\x23\x11"
        interface.properties[(8, 57)] = b"\x11"
        interface.properties[(8, 58)] = b"\x07"
        tunnel = self.tunnel(individual_address=IndividualAddress("1.0.2"))
        with pytest.raises(
            CommunicationError,
            match=(
                "to 1.0.2: 1.0.2 is the individual address of the end device part "
                r"of the interface \(Device Object\)"
            ),
        ):
            await tunnel.connect()
        assert self.property_writes(interface) == ["f600080134100100"]
        assert interface.properties[(8, 57)] == b"\x11"

    async def test_end_device_address_unanswered(self, fake_hid: FakeHIDModule) -> None:
        """Test the cEMI Server gets the address when the Device Object isn't answered."""
        interface = fake_hid.interface
        interface.features[DeviceFeature.DEVICE_DESCRIPTOR_TYPE_0] = b"\x23\x11"
        interface.properties[(8, 57)] = b"\x11"
        interface.properties[(8, 58)] = b"\x07"
        del interface.properties[(0, 57)]
        tunnel = self.tunnel(individual_address=IndividualAddress("1.0.2"))
        await tunnel.connect()
        assert interface.properties[(8, 57)] == b"\x10"
        assert interface.properties[(8, 58)] == b"\x02"
        await tunnel.disconnect()

    async def test_unknown_address_is_written(
        self, fake_hid: FakeHIDModule, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Test an address that can't be read is written."""
        interface = fake_hid.interface
        del interface.properties[(0, 57)]
        tunnel = self.tunnel(individual_address=IndividualAddress("1.0.12"))
        with caplog.at_level(logging.INFO, logger="xknx.log"):
            await tunnel.connect()
        assert "from unknown to 1.0.12" in caplog.text
        assert self.property_writes(interface)[1:] == [
            "f600000139100110",  # PID_SUBNET_ADDR
            "f60000013a10010c",  # PID_DEVICE_ADDR
        ]
        assert self.xknx.current_address == IndividualAddress("1.0.12")
        await tunnel.disconnect()

    async def test_unknown_address_not_read_back(self, fake_hid: FakeHIDModule) -> None:
        """Test the confirmations are taken when the address can't be read at all."""
        interface = fake_hid.interface
        del interface.properties[(0, 57)]

        def confirm_only(
            fake: FakeInterface, key: tuple[int, int], cemi: bytes
        ) -> bool:
            if key == (8, 52):
                return False
            fake.send_cemi(bytes((0xF5,)) + cemi[1:7])
            return True

        self.handle_writes(interface, confirm_only)
        tunnel = self.tunnel(individual_address=IndividualAddress("1.0.12"))
        await tunnel.connect()
        assert self.xknx.current_address == IndividualAddress("1.0.12")
        await tunnel.disconnect()

    @pytest.mark.parametrize(
        ("error_code", "message"),
        [(0x0B, "CEMI_ERROR_ACCESS_DENIED"), (0x0C, "0ch")],
    )
    async def test_refused(
        self, fake_hid: FakeHIDModule, error_code: int, message: str
    ) -> None:
        """Test a refused write fails the connect, e.g. by an interface in Security Mode."""
        interface = fake_hid.interface
        interface.refused_writes[(0, 57)] = error_code
        tunnel = self.tunnel(individual_address=IndividualAddress("2.3.12"))
        with pytest.raises(
            CommunicationError,
            match=(
                "Could not set the individual address .* to 2.3.12: "
                f"Writing property PID_SUBNET_ADDR failed: {message}$"
            ),
        ):
            await tunnel.connect()
        assert fake_hid.closed == 1
        assert interface.properties[(0, 58)] == b"\x02"

    async def test_second_write_refused(self, fake_hid: FakeHIDModule) -> None:
        """Test the subnetwork address is written back when the device address is refused."""
        interface = fake_hid.interface
        interface.refused_writes[(0, 58)] = 0x05
        tunnel = self.tunnel(individual_address=IndividualAddress("2.3.12"))
        with pytest.raises(
            CommunicationError,
            match=(
                r"Writing property PID_DEVICE_ADDR failed: CEMI_ERROR_READ_ONLY - the "
                r"subnetwork address was written back, the interface has the "
                r"individual address 1.0.2 again"
            ),
        ):
            await tunnel.connect()
        assert self.property_writes(interface)[1:] == [
            "f600000139100123",  # PID_SUBNET_ADDR
            "f60000013a10010c",  # PID_DEVICE_ADDR, refused
            "f600000139100110",  # PID_SUBNET_ADDR before
        ]
        assert interface.properties[(0, 57)] == b"\x10"
        assert interface.properties[(0, 58)] == b"\x02"

    async def test_second_write_unanswered(self, fake_hid: FakeHIDModule) -> None:
        """Test the subnetwork address is written back when the device address isn't answered."""
        interface = fake_hid.interface
        self.handle_writes(interface, lambda fake, key, cemi: key == (0, 58))
        tunnel = self.tunnel(individual_address=IndividualAddress("2.3.12"))
        with pytest.raises(
            CommunicationError,
            match=(
                r"did not confirm M_PROP_WRITE_REQ .* - the subnetwork address was written back, the "
                r"interface has the individual address 1.0.2 again"
            ),
        ):
            await tunnel.connect()
        assert interface.properties[(0, 57)] == b"\x10"

    async def test_second_write_not_written_back(self, fake_hid: FakeHIDModule) -> None:
        """Test the error names the address the interface has when writing back fails too."""
        interface = fake_hid.interface
        interface.refused_writes[(0, 58)] = 0x04

        def refuse_after_first(
            fake: FakeInterface, key: tuple[int, int], cemi: bytes
        ) -> bool:
            if key == (0, 57) and fake.properties[key] != b"\x10":
                fake.refused_writes[key] = 0x04
            return False

        self.handle_writes(interface, refuse_after_first)
        tunnel = self.tunnel(individual_address=IndividualAddress("2.3.12"))
        with pytest.raises(
            CommunicationError,
            match=(
                r"the subnetwork address could not be written back, the interface "
                r"has the individual address 2.3.2 now"
            ),
        ):
            await tunnel.connect()
        assert interface.properties[(0, 57)] == b"\x23"

    async def test_second_write_refused_unknown_address(
        self, fake_hid: FakeHIDModule
    ) -> None:
        """Test the error names the subnetwork address when the address before is unknown."""
        interface = fake_hid.interface
        del interface.properties[(0, 57)]
        interface.refused_writes[(0, 58)] = 0x04
        tunnel = self.tunnel(individual_address=IndividualAddress("2.3.12"))
        with pytest.raises(
            CommunicationError,
            match=(
                r"the interface has the subnetwork address 2.3 now, its device "
                r"address is unknown"
            ),
        ):
            await tunnel.connect()

    async def test_reads_back_otherwise(self, fake_hid: FakeHIDModule) -> None:
        """Test a positive confirmation of an address that isn't taken fails the connect."""
        interface = fake_hid.interface

        def confirm_only(
            fake: FakeInterface, key: tuple[int, int], cemi: bytes
        ) -> bool:
            if key == (8, 52):
                return False
            fake.send_cemi(bytes((0xF5,)) + cemi[1:7])
            return True

        self.handle_writes(interface, confirm_only)
        tunnel = self.tunnel(individual_address=IndividualAddress("1.0.12"))
        with pytest.raises(
            CommunicationError, match=r"to 1.0.12: it reads back as 1.0.2"
        ):
            await tunnel.connect()

    async def test_not_read_back(self, fake_hid: FakeHIDModule) -> None:
        """Test an address that can't be read back fails the connect."""
        interface = fake_hid.interface

        def forget(fake: FakeInterface, key: tuple[int, int], cemi: bytes) -> bool:
            if key == (0, 58):
                del fake.properties[(0, 57)]
            return False

        self.handle_writes(interface, forget)
        tunnel = self.tunnel(individual_address=IndividualAddress("1.0.12"))
        with pytest.raises(
            CommunicationError,
            match=r"to 1.0.12: it can't be read back: Reading property PID_SUBNET_ADDR",
        ):
            await tunnel.connect()

    @pytest.mark.parametrize(
        ("address", "message"),
        [
            ("1.1.0", "device address 0 is the one of a Router"),
            ("0.0.0", "device address 0 is the one of a Router"),
            ("15.15.255", "15.15.255 is the default individual address"),
        ],
    )
    async def test_address_refused(
        self, fake_hid: FakeHIDModule, address: str, message: str
    ) -> None:
        """Test an address an interface must not get is not written."""
        interface = fake_hid.interface
        tunnel = self.tunnel(individual_address=IndividualAddress(address))
        with pytest.raises(CommunicationError, match=f"to {address}: {message}"):
            await tunnel.connect()
        assert self.property_writes(interface) == ["f600080134100100"]

    async def test_failed_write_not_retried_on_reconnect(
        self, fake_hid: FakeHIDModule, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Test a failed write is tried again by `connect()` only, not on every reconnect."""
        interface = fake_hid.interface
        interface.refused_writes[(0, 58)] = 0x04
        tunnel = self.tunnel(individual_address=IndividualAddress("1.0.12"))
        with pytest.raises(CommunicationError):
            await tunnel.connect()

        # what `_reconnect()` calls
        interface.written.clear()
        with caplog.at_level(logging.WARNING, logger="xknx.log"):
            await tunnel._connect()
        assert self.property_writes(interface) == ["f600080134100100"]
        assert self.xknx.current_address == IndividualAddress("1.0.2")
        assert "keeps the individual address 1.0.2: setting 1.0.12 failed" in (
            caplog.text
        )
        await tunnel.disconnect()

        # the user connects again: tried again
        interface.written.clear()
        with pytest.raises(CommunicationError):
            await tunnel.connect()
        assert self.property_writes(interface)[1:] == ["f60000013a10010c"]

    async def test_failed_write_not_retried_after_reset(
        self, fake_hid: FakeHIDModule
    ) -> None:
        """Test a write that fails in the setup after an M_Reset.ind isn't tried again by the reconnect."""
        interface = fake_hid.interface
        self.xknx = XKNX()  # pylint: disable=attribute-defined-outside-init
        tunnel = USBTunnel(
            self.xknx,
            cemi_received_callback=Mock(),
            auto_reconnect=True,
            auto_reconnect_wait=0,
            individual_address=IndividualAddress("1.0.2"),
        )
        await tunnel.connect()
        # meanwhile the interface got another address and refuses to change it
        interface.properties[(0, 58)] = b""
        interface.refused_writes[(0, 58)] = 0x04
        interface.written.clear()
        interface.reset()
        await until(
            lambda: len(self.property_writes(interface)) >= 3 and tunnel._established
        )
        await asyncio.sleep(0.05)
        assert self.property_writes(interface) == [
            "f600080134100100",  # PID_COMM_MODE
            "f60000013a100102",  # PID_DEVICE_ADDR, refused
            "f600080134100100",  # reconnected: PID_COMM_MODE only
        ]
        assert self.xknx.current_address == IndividualAddress("1.0.5")
        await tunnel.disconnect()


class TestHIDDevice:
    """Test the hidapi wrapper."""

    async def test_write_errors(self, fake_hid: FakeHIDModule) -> None:
        """Test failing writes and closing raise or log, as they should."""
        info = find_usb_interfaces()[0]
        device = HIDDevice(info, report_received=Mock(), connection_lost=Mock())
        with pytest.raises(CommunicationError, match="not open"):
            await device.write(bytes(64))
        await device.open()
        fake_hid.interface.write_result = -1
        with pytest.raises(CommunicationError, match="returned -1"):
            await device.write(bytes(64))
        fake_hid.close_error = True
        await device.close()
        assert fake_hid.closed == 0

    def test_reader_stops_when_the_loop_is_closed(
        self, fake_hid: FakeHIDModule, caplog: pytest.LogCaptureFixture
    ) -> None:
        """Test the reader thread ends when the event loop was closed first."""
        info = find_usb_interfaces()[0]
        report_received = Mock()
        device = HIDDevice(
            info, report_received=report_received, connection_lost=Mock()
        )
        loop = asyncio.new_event_loop()
        loop.close()
        device._loop = loop
        device._device = Mock(read=Mock(return_value=list(bytes(64))))
        with caplog.at_level(logging.DEBUG, logger="xknx.log"):
            device._read_reports()
        assert "Event loop closed" in caplog.text
        report_received.assert_not_called()


class TestDiscovery:
    """Test finding KNX USB interfaces."""

    def test_known_interfaces(self, fake_hid: FakeHIDModule) -> None:
        """Test only KNX USB interfaces are listed."""
        fake_hid.enumeration += [
            # a keyboard of a KNX vendor
            {**SPACELOGIC_ENUMERATION, "path": b"kbd", "usage_page": 0x01},
            # an unknown vendor-defined HID device
            {**SPACELOGIC_ENUMERATION, "path": b"other", "vendor_id": 0x1234},
            # a known KNX USB interface, without serial number and usage page
            {
                **SPACELOGIC_ENUMERATION,
                "path": b"weinzierl",
                "vendor_id": 0x0E77,
                "product_id": 0x0102,
                "usage_page": 0,
                "serial_number": None,
            },
            # another product of the same vendor
            {
                **SPACELOGIC_ENUMERATION,
                "path": b"weinzierl-other",
                "vendor_id": 0x0E77,
                "product_id": 0x9999,
            },
            # the same device twice
            dict(SPACELOGIC_ENUMERATION),
        ]
        devices = find_usb_interfaces()
        assert [device.path for device in devices] == [b"usb-path-1", b"weinzierl"]
        assert devices[1].serial_number == ""
        assert str(devices[0]) == (
            "KNX Manufacturer KNX-USB Interface (16de:008e serial 00C501053FB2)"
        )
        # an explicit vendor or path finds unknown interfaces
        assert [device.path for device in find_usb_interfaces(0x1234)] == [b"other"]
        assert [device.path for device in find_usb_interfaces(path=b"other")] == [
            b"other"
        ]
        assert not find_usb_interfaces(path=b"kbd")
        assert not find_usb_interfaces(serial_number="nope")
        assert is_knx_usb_interface(0x135E, 0x0022)
        assert is_knx_usb_interface(0x28C2, 0x001E)
        # of the KNX Association's registry, also those sold by other manufacturers
        assert is_knx_usb_interface(0x36CE, 0x0008)
        assert is_knx_usb_interface(0x0E77, 0x011E)
        assert not is_knx_usb_interface(0x135E, 0x4711)
        assert not is_knx_usb_interface(0x16DE, 0x0001)

    async def test_by_path_unknown_interface(self, fake_hid: FakeHIDModule) -> None:
        """Test `path` alone connects to an interface missing from the known ones."""
        fake_hid.enumeration.append(
            {**SPACELOGIC_ENUMERATION, "path": b"other", "vendor_id": 0x1234}
        )
        fake_hid.interfaces[b"other"] = FakeInterface()
        tunnel = USBTunnel(XKNX(), cemi_received_callback=Mock(), path=b"other")
        await tunnel.connect()
        assert tunnel.device_info is not None
        assert tunnel.device_info.vendor_id == 0x1234
        await tunnel.disconnect()

    def test_reconnect_prefers_old_path(self, fake_hid: FakeHIDModule) -> None:
        """Test of identical interfaces without serial number the one at the old path is used."""
        fake_hid.enumeration = [
            {**SPACELOGIC_ENUMERATION, "path": path, "serial_number": None}
            for path in (b"usb-1", b"usb-2")
        ]
        tunnel = USBTunnel(XKNX(), cemi_received_callback=Mock())
        assert tunnel._find_device().path == b"usb-1"
        tunnel.device_info = USBDeviceInfo(0x16DE, 0x008E, b"usb-2")
        assert tunnel._find_device().path == b"usb-2"
        # gone: another identical one
        fake_hid.enumeration.pop()
        assert tunnel._find_device().path == b"usb-1"
        fake_hid.enumeration.clear()
        with pytest.raises(CommunicationError, match="No KNX USB interface found"):
            tunnel._find_device()

    async def test_without_hidapi(self, monkeypatch: pytest.MonkeyPatch) -> None:
        """Test a clear error without hidapi installed."""
        monkeypatch.setitem(sys.modules, "hid", None)
        monkeypatch.setitem(sys.modules, "hidraw", None)
        with pytest.raises(CommunicationError, match="xknx\\[usb\\]"):
            find_usb_interfaces()
        device = HIDDevice(
            USBDeviceInfo(0x16DE, 0x008E, b"p"),
            report_received=Mock(),
            connection_lost=Mock(),
        )
        with pytest.raises(CommunicationError, match="xknx\\[usb\\]"):
            await device.open()
        with pytest.raises(CommunicationError, match="xknx\\[usb\\]"):
            hid_device._open_device(device.info)

    async def test_backends_in_order(
        self, fake_hid: FakeHIDModule, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test the first backend that finds an interface is used, also to open it."""
        monkeypatch.setattr(hid_device, "_BACKENDS", ("hidraw", "hid"))
        hidraw = FakeHIDModule()
        monkeypatch.setitem(sys.modules, "hidraw", hidraw)
        # hidraw finds nothing (a kernel without it): libusb's
        hidraw.enumeration.clear()
        devices = find_usb_interfaces()
        assert [device.backend for device in devices] == ["hid"]
        # hidraw finds it
        hidraw.enumeration.append({**SPACELOGIC_ENUMERATION, "path": b"/dev/hidraw3"})
        hidraw.interfaces[b"/dev/hidraw3"] = hidraw.interface
        devices = find_usb_interfaces()
        assert [(device.backend, device.path) for device in devices] == [
            ("hidraw", b"/dev/hidraw3")
        ]
        device = HIDDevice(devices[0], report_received=Mock(), connection_lost=Mock())
        await device.open()
        await device.close()
        assert hidraw.interface.open_count == 1
        assert fake_hid.interface.open_count == 0

    async def test_libusb_when_hidraw_fails_to_open(
        self, fake_hid: FakeHIDModule, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Test an interface hidraw can't open (e.g. no permission) is opened through libusb."""
        monkeypatch.setattr(hid_device, "_BACKENDS", ("hidraw", "hid"))
        hidraw = FakeHIDModule()
        monkeypatch.setitem(sys.modules, "hidraw", hidraw)
        hidraw.enumeration = [{**SPACELOGIC_ENUMERATION, "path": b"/dev/hidraw3"}]
        # nothing to open at that path
        hidraw.interfaces.clear()
        xknx = XKNX()
        tunnel = USBTunnel(xknx, cemi_received_callback=Mock(), auto_reconnect=False)
        await tunnel.connect()
        assert tunnel.device_info is not None
        assert (tunnel.device_info.backend, tunnel.device_info.path) == (
            "hid",
            b"usb-path-1",
        )
        assert fake_hid.interface.open_count == 1
        await tunnel.disconnect()
        # neither opens it
        fake_hid.interfaces.clear()
        with pytest.raises(CommunicationError, match="Could not open"):
            await USBTunnel(xknx, cemi_received_callback=Mock()).connect()
        # the last backend has no other one to fall back to
        assert not hid_device._in_other_backends(tunnel.device_info)
        assert not hid_device._in_other_backends(
            USBDeviceInfo(0x16DE, 0x008E, b"p", backend="other")
        )
        monkeypatch.setitem(sys.modules, "hid", None)
        assert not hid_device._in_other_backends(
            USBDeviceInfo(0x16DE, 0x008E, b"p", backend="hidraw")
        )


class TestThreadedUSB:
    """A KNX USB interface in the connection thread of a threaded interface."""

    async def test_threaded(self, fake_hid: FakeHIDModule) -> None:
        """Test connecting, sending and receiving through the connection thread."""
        xknx = XKNX(
            connection_config=ConnectionConfig(
                connection_type=ConnectionType.USB,
                threaded=True,
                auto_reconnect=False,
            )
        )
        assert isinstance(xknx.knxip_interface, KNXIPInterfaceThreaded)
        await xknx.connection_manager.register_loop()
        await xknx.knxip_interface.start()
        try:
            await until(
                lambda: xknx.connection_manager.state is XknxConnectionState.CONNECTED
            )
            info = xknx.knxip_interface.usb_interface_info()
            assert info is not None
            assert info.individual_address == IndividualAddress("1.0.2")
            # returns when the interface's L_Data.con reached the main loop
            await xknx.cemi_handler.send_telegram(
                Telegram(
                    destination_address=GroupAddress("1/2/3"),
                    payload=GroupValueWrite(DPTBinary(1)),
                )
            )
            assert fake_hid.interface.written_cemi()[-1][0] == 0x11
        finally:
            await xknx.knxip_interface.stop()
        assert fake_hid.closed == 1
        assert xknx.connection_manager.state is XknxConnectionState.DISCONNECTED


class TestKNXIPInterfaceUSB:
    """Test starting a USB connection from the connection config."""

    async def test_start_usb(self) -> None:
        """Test ConnectionType.USB starts a USB tunnel."""
        xknx = XKNX()
        interface = KNXIPInterface(
            xknx,
            connection_config=ConnectionConfig(
                connection_type=ConnectionType.USB,
                usb_config=USBConfig(vendor_id=0x16DE, serial_number="00C501053FB2"),
                auto_reconnect_wait=7,
                individual_address="1.0.12",
            ),
        )
        with patch.object(USBTunnel, "connect", AsyncMock()) as connect:
            await interface.start()
        connect.assert_awaited_once()
        tunnel = interface._interface
        assert isinstance(tunnel, USBTunnel)
        assert tunnel.vendor_id == 0x16DE
        assert tunnel.serial_number == "00C501053FB2"
        assert tunnel.auto_reconnect_wait == 7
        assert tunnel.individual_address == IndividualAddress("1.0.12")
        assert tunnel.keyring is None
        assert interface.usb_interface_info() is None
        assert await interface.gateway_info() is None

    def test_no_usb_interface_info_without_a_usb_interface(self) -> None:
        """Test usb_interface_info is None for a connection that is not a USB one."""
        assert XKNX().knxip_interface.usb_interface_info() is None

    def test_usb_config_default(self) -> None:
        """Test the default USB config."""
        assert ConnectionConfig().usb_config == USBConfig()
