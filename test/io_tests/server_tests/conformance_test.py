"""Tests for the KNXnet/IP tunnelling server against the KNX specification at the edges."""

from __future__ import annotations

import asyncio

import pytest

from xknx.io.server import KNXIPTunnellingServer, ServerDeviceInformation
from xknx.knxip import (
    HPAI,
    SRP,
    ConnectRequest,
    ConnectRequestType,
    ConnectResponse,
    DeviceConfigurationAck,
    DeviceConfigurationRequest,
    DIBTunnelingInfo,
    ErrorCode,
    HostProtocol,
    SearchRequest,
    SearchRequestExtended,
    SearchRequestParameterType,
    SearchResponseExtended,
    TunnellingAck,
    TunnellingFeatureGet,
    TunnellingLayer,
)
from xknx.knxip.dib import TunnelingSlotStatus
from xknx.telegram import IndividualAddress

from .conftest import POOL, SERVER_IP, Backing, RawClient, RawTCPClient


async def _tunnelling_information(
    client: RawClient,
) -> dict[IndividualAddress, TunnelingSlotStatus]:
    """Return the slots of the Tunnelling Information DIB of a SEARCH_RESPONSE_EXTENDED."""
    client.send(SearchRequestExtended(discovery_endpoint=client.hpai))
    response = await client.receive(SearchResponseExtended)
    tunnelling = response.dibs[3]
    assert isinstance(tunnelling, DIBTunnelingInfo)
    return tunnelling.slots


class TestConnectResponse:
    """Test CONNECT_RESPONSEs."""

    async def test_route_back_data_endpoint(
        self, server: KNXIPTunnellingServer, client: RawClient
    ) -> None:
        """Test that a route back data endpoint is answered with a route back data endpoint."""
        client.send(ConnectRequest(control_endpoint=HPAI(), data_endpoint=HPAI()))
        response = await client.receive(ConnectResponse)
        assert response.status_code is ErrorCode.E_NO_ERROR
        assert response.data_endpoint == HPAI()
        assert response.data_endpoint.protocol is HostProtocol.IPV4_UDP
        # and the tunnel uses the address the request came from
        assert server.tunnels[0].client == client.hpai.addr_tuple

    @pytest.mark.parametrize(
        ("cri", "status_code"),
        [
            (bytes.fromhex("0277"), ErrorCode.E_CONNECTION_TYPE),
            (bytes.fromhex("04040100"), ErrorCode.E_TUNNELLING_LAYER),
        ],
    )
    async def test_unknown_cri_over_tcp(
        self, server: KNXIPTunnellingServer, cri: bytes, status_code: ErrorCode
    ) -> None:
        """Test that a CONNECT_REQUEST xknx can't parse is refused over TCP too."""
        client = await RawTCPClient.open(server)
        try:
            body = client.hpai.to_knx() + client.hpai.to_knx() + cri
            client.send_raw(
                bytes.fromhex("0610 0205") + (6 + len(body)).to_bytes(2, "big") + body
            )
            response = await client.receive(ConnectResponse)
            assert response.status_code is status_code
            assert response.calculated_length() == 2
        finally:
            client.close()


class TestRefusalOrder:
    """Test the order of the refusals - KNX v01.07.01 - Tunnelling 03.08.04 - Figure 6."""

    async def test_full_pool(self, client: RawClient) -> None:
        """Test that a full pool refuses a Basic CRI only; an Extended CRI ends at its own checks."""
        for _ in POOL:
            assert (await client.connect()).status_code is ErrorCode.E_NO_ERROR
        assert (await client.connect()).status_code is ErrorCode.E_NO_MORE_CONNECTIONS
        in_use = await client.connect(individual_address=IndividualAddress(POOL[0]))
        assert in_use.status_code is ErrorCode.E_CONNECTION_IN_USE
        no_tunnelling_address = await client.connect(
            individual_address=IndividualAddress("1.1.99")
        )
        assert no_tunnelling_address.status_code is ErrorCode.E_NO_TUNNELLING_ADDRESS
        # no connection is available: no layer check
        raw = await client.connect(knx_layer=TunnellingLayer.RAW_LAYER)
        assert raw.status_code is ErrorCode.E_NO_MORE_CONNECTIONS

    async def test_layer_before_address(self, client: RawClient) -> None:
        """Test that an unsupported layer is refused before the requested address is checked."""
        response = await client.connect(
            knx_layer=TunnellingLayer.RAW_LAYER,
            individual_address=IndividualAddress("1.1.99"),
        )
        assert response.status_code is ErrorCode.E_TUNNELLING_LAYER


class TestSearch:
    """Test the searches."""

    async def test_extended_search_over_tcp(
        self, server: KNXIPTunnellingServer
    ) -> None:
        """Test that a SEARCH_REQUEST_EXTENDED is answered over TCP, a SEARCH_REQUEST isn't."""
        client = await RawTCPClient.open(server)
        try:
            client.send(SearchRequest(discovery_endpoint=client.hpai))
            client.send(SearchRequestExtended(discovery_endpoint=client.hpai))
            response = await client.receive(SearchResponseExtended)
            assert response.control_endpoint == HPAI(protocol=HostProtocol.IPV4_TCP)
            assert isinstance(response.dibs[3], DIBTunnelingInfo)
            await client.silence()
        finally:
            client.close()

    @pytest.mark.parametrize(("mandatory", "answered"), [(False, True), (True, False)])
    async def test_unknown_srp(
        self, client: RawClient, mandatory: bool, answered: bool
    ) -> None:
        """Test that an unknown SRP is ignored unless its mandatory bit is set."""
        client.send(
            SearchRequestExtended(
                discovery_endpoint=client.hpai,
                srps=[SRP(0x7F, mandatory=mandatory, data=b"\x01\x02")],
            )
        )
        if answered:
            await client.receive(SearchResponseExtended)
        else:
            await client.silence()

    async def test_invalid_srp_type(self, client: RawClient) -> None:
        """Test that SRP type 00h with the mandatory bit isn't answered."""
        client.send(
            SearchRequestExtended(
                discovery_endpoint=client.hpai,
                srps=[SRP(SearchRequestParameterType.INVALID, mandatory=True)],
            )
        )
        await client.silence()


class TestUnknownFeature:
    """Test an Interface Feature xknx doesn't know."""

    @pytest.mark.parametrize("service", ["0422", "0424"])
    async def test_answered_with_address_void(
        self, client: RawClient, service: str
    ) -> None:
        """Test that TUNNELLING_FEATURE_GET/_SET of feature 55h is acknowledged and answered with E_ADDRESS_VOID."""
        channel = (await client.connect()).communication_channel
        value = "0001" if service == "0424" else ""
        body = bytes.fromhex(f"04 {channel:02x} 00 00 55 00 {value}")
        client.send_raw(
            bytes.fromhex(f"0610 {service}") + (6 + len(body)).to_bytes(2, "big") + body
        )
        ack = await client.receive(TunnellingAck)
        assert ack.sequence_counter == 0
        async with asyncio.timeout(3):
            response = await client.unparsable.get()
        assert response == bytes.fromhex(f"0610 0423 000c 04 {channel:02x} 00 00 55 fd")
        # a repetition is acknowledged again but not answered
        client.send_raw(
            bytes.fromhex(f"0610 {service}") + (6 + len(body)).to_bytes(2, "big") + body
        )
        assert (await client.receive(TunnellingAck)).sequence_counter == 0
        await client.silence()
        assert client.unparsable.empty()
        # the next request of the tunnel is expected with the next sequence counter
        client.send(
            TunnellingFeatureGet(communication_channel_id=channel, sequence_counter=1)
        )
        assert (await client.receive(TunnellingAck)).sequence_counter == 1

    async def test_unknown_channel_ignored(self, client: RawClient) -> None:
        """Test that an unknown feature on an unknown channel or a malformed one is ignored."""
        await client.connect()
        client.send_raw(bytes.fromhex("0610 0422 000c 04 99 00 00 55 00"))
        # a known feature that can't be parsed: missing value of a SET
        client.send_raw(bytes.fromhex("0610 0424 000c 04 01 00 00 06 00"))
        # too short
        client.send_raw(bytes.fromhex("0610 0422 000a 04 01 00 00"))
        # no complete header
        client.send_raw(bytes.fromhex("0610"))
        await client.silence()


class TestTunnellingInformation:
    """Test the slots of the Tunnelling Information DIB."""

    async def test_not_usable_without_bus_connection(
        self, backing: Backing, client: RawClient
    ) -> None:
        """Test that the slots are not usable while the interface has no bus connection."""
        slots = await _tunnelling_information(client)
        assert all(status.usable for status in slots.values())
        await backing.interface.disconnect()
        slots = await _tunnelling_information(client)
        assert not any(status.usable for status in slots.values())

    async def test_not_usable_while_busmonitor_open(self, backing: Backing) -> None:
        """Test that the free slots are not usable while the bus monitor tunnel is open."""
        server = KNXIPTunnellingServer(
            backing.xknx,
            individual_addresses=POOL,
            local_ip=SERVER_IP,
            port=0,
            discovery=False,
            tcp=False,
            busmonitor=True,
        )
        await server.start()
        client = await RawClient.open(server)
        try:
            response = await client.connect(knx_layer=TunnellingLayer.BUSMONITOR_LAYER)
            assert response.status_code is ErrorCode.E_NO_ERROR
            slots = await _tunnelling_information(client)
            assert slots == {
                IndividualAddress(POOL[0]): TunnelingSlotStatus(
                    usable=True, authorized=True, free=False
                ),
                IndividualAddress(POOL[1]): TunnelingSlotStatus(
                    usable=False, authorized=True, free=True
                ),
            }
        finally:
            client.close()
            await server.stop()

    async def test_reserved_bits_set(self, client: RawClient) -> None:
        """Test that the reserved status bits are sent as 1."""
        client.send(SearchRequestExtended(discovery_endpoint=client.hpai))
        response = await client.receive(SearchResponseExtended)
        raw = response.dibs[3].to_knx()
        assert raw[4:] == bytes.fromhex("11f0 ffff 11f1 ffff")


class TestDeviceManagement:
    """Test the services of a device management connection."""

    async def _read(
        self, client: RawClient, channel: int, sequence_counter: int, request: str
    ) -> bytes:
        """Send a cEMI frame over the connection and return the answer."""
        client.send(
            DeviceConfigurationRequest(
                communication_channel_id=channel,
                sequence_counter=sequence_counter,
                raw_cemi=bytes.fromhex(request),
            )
        )
        await client.receive(DeviceConfigurationAck)
        answer = await client.receive(DeviceConfigurationRequest)
        client.send(
            DeviceConfigurationAck(
                communication_channel_id=channel,
                sequence_counter=answer.sequence_counter,
            )
        )
        return answer.raw_cemi

    async def test_function_properties_confirmed(self, client: RawClient) -> None:
        """Test M_FuncPropCommand.req and M_FuncPropStateRead.req get a .con without return code and data."""
        response = await client.connect(
            connection_type=ConnectRequestType.DEVICE_MGMT_CONNECTION
        )
        channel = response.communication_channel
        for sequence_counter, code in enumerate(("f8", "f9")):
            answer = await self._read(
                client, channel, sequence_counter, f"{code} 000b 01 34 01"
            )
            assert answer == bytes.fromhex("fa 000b 01 34")

    @pytest.mark.parametrize(
        ("property_id", "value"),
        [
            (55, "01"),
            (57, "7f000001"),
            (58, "00000000"),
            (59, "00000000"),
            (60, "7f000001"),
            (61, "00000000"),
            (62, "00000000"),
            (66, "00000000"),
            (67, "10"),
        ],
    )
    async def test_mandatory_properties(
        self, client: RawClient, property_id: int, value: str
    ) -> None:
        """Test the KNXnet/IP Parameter Object properties a conformance test reads."""
        response = await client.connect(
            connection_type=ConnectRequestType.DEVICE_MGMT_CONNECTION
        )
        answer = await self._read(
            client,
            response.communication_channel,
            0,
            f"fc 000b 01 {property_id:02x} 1001",
        )
        assert answer == bytes.fromhex(f"fb 000b 01 {property_id:02x} 1001 {value}")


class TestAPI:
    """Test the constructor."""

    def test_defaults(self, backing: Backing) -> None:
        """Test that the point-to-point mapping is off and the device information has defaults."""
        server = KNXIPTunnellingServer(backing.xknx, individual_addresses=POOL)
        assert server.map_point_to_point is False
        assert server.device_information == ServerDeviceInformation()
        assert server._own_address() == backing.xknx.current_address

    def test_device_information(self, backing: Backing) -> None:
        """Test that the device information is used."""
        server = KNXIPTunnellingServer(
            backing.xknx,
            individual_addresses=POOL,
            device_information=ServerDeviceInformation(
                individual_address="1.1.100",
                device_descriptor=0x57B0,
                manufacturer_code=0x00C5,
            ),
        )
        assert server._own_address() == IndividualAddress("1.1.100")
        dib = server._device_information()
        assert dib.individual_address == IndividualAddress("1.1.100")

    def test_advanced_arguments_keyword_only(self, backing: Backing) -> None:
        """Test that the advanced arguments can't be passed by position."""
        with pytest.raises(TypeError):
            KNXIPTunnellingServer(  # type: ignore[misc] # pylint: disable=too-many-function-args
                backing.xknx,
                POOL,
                "0.0.0.0",
                3671,
                "name",
                True,
                True,
                False,
                False,
                ServerDeviceInformation(),
            )
