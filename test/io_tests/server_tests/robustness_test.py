"""Tests for the limits of the KNXnet/IP tunnelling server towards its clients."""

from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, Mock, patch

import pytest

from xknx.cemi import CEMIMessageCode
from xknx.io.server import KNXIPTunnellingServer, connection, tunnelling_server
from xknx.io.server.raw_cemi import LDataFrame
from xknx.io.server.tunnelling_server import TCP_WRITE_BUFFER_LIMIT, _TCPStream
from xknx.knxip import (
    HPAI,
    ConnectionStateRequest,
    ConnectionStateResponse,
    ConnectRequest,
    DescriptionRequest,
    DIBTunnelingInfo,
    DisconnectRequest,
    DisconnectResponse,
    ErrorCode,
    KNXIPBody,
    KNXIPFrame,
    SearchRequest,
    SearchRequestExtended,
    SearchResponse,
    SearchResponseExtended,
    TunnellingAck,
    TunnellingFeatureResponse,
    TunnellingFeatureSet,
    TunnellingFeatureType,
    TunnellingRequest,
)
from xknx.telegram import GroupAddress, IndividualAddress
from xknx.telegram.apci import ReturnCode

from .conftest import POOL, SERVER_IP, Backing, RawClient, RawTCPClient, l_data

GROUP = GroupAddress("1/2/3")
OTHER_HOST = ("127.0.0.2", 50000)


def _raw(body: KNXIPBody) -> bytes:
    """Serialize a KNX/IP frame."""
    return KNXIPFrame.init_from_body(body).to_knx()


def _request(channel: int, sequence_counter: int, raw: bytes) -> TunnellingRequest:
    """Return a TUNNELLING_REQUEST of a client."""
    return TunnellingRequest(
        communication_channel_id=channel,
        sequence_counter=sequence_counter,
        raw_cemi=raw,
    )


async def _channel(client: RawClient | RawTCPClient) -> int:
    """Open a tunnel and return its communication channel."""
    response = await client.connect()
    assert response.status_code is ErrorCode.E_NO_ERROR
    return response.communication_channel


async def _drain(client: RawClient, timeout: float = 0.3) -> list[KNXIPBody]:
    """Return the frames received until none arrives for `timeout`; TUNNELLING_REQUESTs are acknowledged."""
    received: list[KNXIPBody] = []
    while True:
        try:
            async with asyncio.timeout(timeout):
                body = await client.frames.get()
        except TimeoutError:
            return received
        received.append(body)
        if isinstance(body, TunnellingRequest):
            client.send(
                TunnellingAck(
                    communication_channel_id=body.communication_channel_id,
                    sequence_counter=body.sequence_counter,
                )
            )


async def _set_address(
    client: RawClient, channel: int, sequence_counter: int, address: str
) -> ReturnCode:
    """Set the address of a tunnel by TUNNELLING_FEATURE_SET and return the Return Code."""
    client.send(
        TunnellingFeatureSet(
            communication_channel_id=channel,
            sequence_counter=sequence_counter,
            feature_type=TunnellingFeatureType.INTERFACE_INDIVIDUAL_ADDRESS,
            data=IndividualAddress(address).to_knx(),
        )
    )
    await client.receive(TunnellingAck)
    response = await client.receive(TunnellingFeatureResponse)
    client.send(
        TunnellingAck(
            communication_channel_id=channel,
            sequence_counter=response.sequence_counter,
        )
    )
    return response.return_code


class TestTunnelSlots:
    """Test that a tunnel keeps its slot for the lifetime of the connection."""

    async def test_feature_set_keeps_the_slot(
        self, server: KNXIPTunnellingServer, client: RawClient
    ) -> None:
        """Test that changed addresses don't free the slots: the pool of 2 stays the limit."""
        others = [await RawClient.open(server) for _ in range(3)]
        try:
            status_codes = []
            for index, tunnel_client in enumerate([client, *others]):
                response = await tunnel_client.connect()
                status_codes.append(response.status_code)
                if response.status_code is ErrorCode.E_NO_ERROR:
                    assert (
                        await _set_address(
                            tunnel_client,
                            response.communication_channel,
                            0,
                            f"1.1.1{index}",
                        )
                        is ReturnCode.E_SUCCESS
                    )
            assert status_codes == [
                ErrorCode.E_NO_ERROR,
                ErrorCode.E_NO_ERROR,
                ErrorCode.E_NO_MORE_CONNECTIONS,
                ErrorCode.E_NO_MORE_CONNECTIONS,
            ]
            assert len(server.tunnels) == 2
            # the slots show the addresses the tunnels use now, as occupied
            client.send(SearchRequestExtended(discovery_endpoint=client.hpai))
            response = await client.receive(SearchResponseExtended)
            tunnelling = response.dibs[3]
            assert isinstance(tunnelling, DIBTunnelingInfo)
            assert {
                address: status.free for address, status in tunnelling.slots.items()
            } == {
                IndividualAddress("1.1.10"): False,
                IndividualAddress("1.1.11"): False,
            }
        finally:
            for other in others:
                other.close()

    async def test_feature_set_refuses_addresses_in_use(
        self, server: KNXIPTunnellingServer, client: RawClient
    ) -> None:
        """Test that an address another tunnel uses, a tunnelling address or the server's own is E_DATA_VOID."""
        other = await RawClient.open(server)
        try:
            first = await _channel(client)
            second = await _channel(other)
            assert (
                await _set_address(client, first, 0, "1.1.50") is ReturnCode.E_SUCCESS
            )
            assert (
                await _set_address(other, second, 0, "1.1.50") is ReturnCode.E_DATA_VOID
            )
            assert await _set_address(other, second, 1, "1.1.240") is (
                ReturnCode.E_DATA_VOID
            )
            assert await _set_address(other, second, 2, "1.1.0") is (
                ReturnCode.E_DATA_VOID
            )
        finally:
            other.close()


class TestUDPEndpoints:
    """Test that a UDP channel takes frames from its client only."""

    async def test_other_host_is_an_unknown_channel(
        self, backing: Backing, server: KNXIPTunnellingServer, client: RawClient
    ) -> None:
        """Test that another IP address can neither disconnect, keep alive nor use a tunnel."""
        channel = await _channel(client)
        sent: list[tuple[KNXIPBody, tuple[str, int]]] = []
        with patch.object(
            KNXIPTunnellingServer,
            "send_udp",
            autospec=True,
            side_effect=lambda _server, frame, address: sent.append(
                (frame.body, address)
            ),
        ):
            hpai = HPAI(*OTHER_HOST)
            server.datagram_received(
                _raw(
                    DisconnectRequest(
                        communication_channel_id=channel, control_endpoint=hpai
                    )
                ),
                OTHER_HOST,
            )
            server.datagram_received(
                _raw(
                    ConnectionStateRequest(
                        communication_channel_id=channel, control_endpoint=hpai
                    )
                ),
                OTHER_HOST,
            )
            server.datagram_received(
                _raw(
                    _request(
                        channel, 0, l_data(CEMIMessageCode.L_DATA_REQ, "0.0.0", GROUP)
                    )
                ),
                OTHER_HOST,
            )
            await asyncio.sleep(0.05)
        assert [
            (type(body), body.status_code, address)
            for body, address in sent
            if isinstance(body, DisconnectResponse | ConnectionStateResponse)
        ] == [
            (DisconnectResponse, ErrorCode.E_CONNECTION_ID, OTHER_HOST),
            (ConnectionStateResponse, ErrorCode.E_CONNECTION_ID, OTHER_HOST),
        ]
        assert not any(isinstance(body, TunnellingAck) for body, _ in sent)
        assert backing.interface.sent == []
        assert len(server.tunnels) == 1
        # the client's own frames still have the expected sequence counter
        client.send(
            _request(channel, 0, l_data(CEMIMessageCode.L_DATA_REQ, "0.0.0", GROUP))
        )
        assert (await client.receive(TunnellingAck)).sequence_counter == 0
        await backing.interface.wait_sent()

    async def test_udp_channel_not_over_tcp(
        self, server: KNXIPTunnellingServer, client: RawClient
    ) -> None:
        """Test that a UDP channel is unknown on a TCP connection."""
        channel = await _channel(client)
        tcp = await RawTCPClient.open(server)
        try:
            tcp.send(
                ConnectionStateRequest(
                    communication_channel_id=channel, control_endpoint=tcp.hpai
                )
            )
            state = await tcp.receive(ConnectionStateResponse)
            assert state.status_code is ErrorCode.E_CONNECTION_ID
        finally:
            tcp.close()

    async def test_changed_control_port_accepted(
        self, server: KNXIPTunnellingServer, client: RawClient
    ) -> None:
        """Test that a client may use another control port of its IP address."""
        channel = await _channel(client)
        control = await RawClient.open(server)
        try:
            control.send(
                ConnectionStateRequest(
                    communication_channel_id=channel, control_endpoint=control.hpai
                )
            )
            state = await control.receive(ConnectionStateResponse)
            assert state.status_code is ErrorCode.E_NO_ERROR
            control.send(
                DisconnectRequest(
                    communication_channel_id=channel, control_endpoint=control.hpai
                )
            )
            response = await control.receive(DisconnectResponse)
            assert response.status_code is ErrorCode.E_NO_ERROR
            assert server.tunnels == []
        finally:
            control.close()

    async def test_disconnect_response_of_other_host_ignored(
        self,
        monkeypatch: pytest.MonkeyPatch,
        server: KNXIPTunnellingServer,
        client: RawClient,
    ) -> None:
        """Test that stop() waits for the DISCONNECT_RESPONSE of the client, not of anyone."""
        monkeypatch.setattr(tunnelling_server, "DISCONNECT_RESPONSE_TIMEOUT", 5)
        channel = await _channel(client)
        stopping = asyncio.create_task(server.stop())
        await client.receive(DisconnectRequest)
        response = _raw(DisconnectResponse(communication_channel_id=channel))
        server.datagram_received(response, OTHER_HOST)
        await asyncio.sleep(0.05)
        assert not stopping.done()
        client.send_raw(response)
        async with asyncio.timeout(1):
            await stopping


class TestBacklog:
    """Test the bounded queues between the tunnels and the interface."""

    async def test_udp_backlog_overflow(
        self, monkeypatch: pytest.MonkeyPatch, backing: Backing, client: RawClient
    ) -> None:
        """Test that frames beyond a full backlog get a negative L_Data.con."""
        monkeypatch.setattr(tunnelling_server, "MAX_BACKLOG", 3)
        backing.interface.release.clear()
        channel = await _channel(client)
        frame = l_data(CEMIMessageCode.L_DATA_REQ, "0.0.0", GROUP)
        # the first frame waits in the interface
        client.send(_request(channel, 0, frame))
        await client.receive(TunnellingAck)
        await asyncio.sleep(0.05)
        for sequence_counter in range(1, 6):
            client.send(_request(channel, sequence_counter, frame))
        received = await _drain(client)
        acks = [body for body in received if isinstance(body, TunnellingAck)]
        assert [ack.sequence_counter for ack in acks] == [1, 2, 3, 4, 5]
        confirmations = [
            LDataFrame(body.raw_cemi)
            for body in received
            if isinstance(body, TunnellingRequest)
        ]
        assert len(confirmations) == 2
        assert all(confirmation.confirm_error for confirmation in confirmations)
        backing.interface.release.set()
        assert len(await backing.interface.wait_sent(4)) == 4
        received = await _drain(client)
        assert len(received) == 4
        assert len(backing.interface.sent) == 4

    async def test_tcp_backlog_pauses_reading(
        self,
        monkeypatch: pytest.MonkeyPatch,
        backing: Backing,
        server: KNXIPTunnellingServer,
    ) -> None:
        """Test that a full backlog stops the reading from the TCP connection instead of refusing frames."""
        monkeypatch.setattr(tunnelling_server, "MAX_BACKLOG", 2)
        backing.interface.release.clear()
        client = await RawTCPClient.open(server)
        try:
            channel = await _channel(client)
            frame = l_data(CEMIMessageCode.L_DATA_REQ, "0.0.0", GROUP)
            client.send_raw(
                b"".join(_raw(_request(channel, 0, frame)) for _ in range(10))
            )
            await asyncio.sleep(0.2)
            tunnel = server._connections[channel]
            stream = tunnel.data_peer
            assert isinstance(stream, _TCPStream)
            assert len(tunnel.backlog) == 2
            assert stream._paused
            backing.interface.release.set()
            await backing.interface.wait_sent(10)
            confirmations = [
                LDataFrame((await client.receive(TunnellingRequest)).raw_cemi)
                for _ in range(10)
            ]
            assert not any(confirmation.confirm_error for confirmation in confirmations)
            assert not stream._paused
        finally:
            client.close()

    async def test_tunnels_take_turns(
        self, backing: Backing, server: KNXIPTunnellingServer, client: RawClient
    ) -> None:
        """Test that a busy tunnel can't starve the others."""
        backing.interface.release.clear()
        other = await RawClient.open(server)
        try:
            first = await _channel(client)
            second = await _channel(other)
            frame = l_data(CEMIMessageCode.L_DATA_REQ, "0.0.0", GROUP)
            for sequence_counter in range(3):
                client.send(_request(first, sequence_counter, frame))
                await client.receive(TunnellingAck)
            for sequence_counter in range(3):
                other.send(_request(second, sequence_counter, frame))
                await other.receive(TunnellingAck)
            backing.interface.release.set()
            sent = await backing.interface.wait_sent(6)
            first_address, second_address = (IndividualAddress(a) for a in POOL)
            assert [LDataFrame(raw).source for raw in sent] == [
                first_address,
                first_address,
                second_address,
                first_address,
                second_address,
                second_address,
            ]
            await _drain(other)
        finally:
            other.close()

    async def test_requests_to_a_slow_client_bounded(
        self,
        monkeypatch: pytest.MonkeyPatch,
        backing: Backing,
        server: KNXIPTunnellingServer,
        client: RawClient,
    ) -> None:
        """Test that requests for a client that doesn't acknowledge are dropped beyond MAX_OUTGOING."""
        monkeypatch.setattr(connection, "MAX_OUTGOING", 2)
        channel = await _channel(client)
        indication = l_data(CEMIMessageCode.L_DATA_IND, "1.1.5", GROUP)
        backing.interface.receive(indication)
        await asyncio.sleep(0.05)
        for _ in range(4):
            backing.interface.receive(indication)
        # one is sent and waits for its acknowledgement, two wait, two are dropped
        assert server._connections[channel]._outgoing.qsize() == 2

    def test_tcp_client_that_doesnt_read_closed(
        self, server: KNXIPTunnellingServer
    ) -> None:
        """Test that a TCP client is closed when too many octets wait for it."""
        stream = _TCPStream(server)
        transport = Mock()
        transport.is_closing.return_value = False
        transport.get_write_buffer_size.return_value = 0
        stream._transport = transport
        frame = KNXIPFrame.init_from_body(DescriptionRequest())
        stream.send(frame)
        transport.write.assert_called_once()
        transport.get_write_buffer_size.return_value = TCP_WRITE_BUFFER_LIMIT + 1
        stream.send(frame)
        transport.abort.assert_called_once()
        assert transport.write.call_count == 1


class TestLengths:
    """Test L_Data.req frames with a wrong length."""

    async def test_longer_than_max_apdu_length(
        self, backing: Backing, client: RawClient
    ) -> None:
        """Test that a frame longer than the maximum APDU length gets a negative L_Data.con."""
        channel = await _channel(client)
        too_long = l_data(CEMIMessageCode.L_DATA_REQ, "0.0.0", GROUP, bytes(17))
        client.send(_request(channel, 0, too_long))
        await client.receive(TunnellingAck)
        confirmation = LDataFrame((await client.receive_cemi()).raw_cemi)
        assert confirmation.code is CEMIMessageCode.L_DATA_CON
        assert confirmation.confirm_error
        assert backing.interface.sent == []

    async def test_inconsistent_length_octet(
        self, backing: Backing, client: RawClient
    ) -> None:
        """Test that a truncated or over-long frame isn't sent."""
        channel = await _channel(client)
        truncated = bytes.fromhex("1100bce0110a0a03050081")
        over_long = bytes.fromhex("1100bce0110a0a0301008100")
        client.send(_request(channel, 0, truncated))
        client.send(_request(channel, 1, over_long))
        await client.receive(TunnellingAck)
        await client.receive(TunnellingAck)
        await client.silence()
        assert backing.interface.sent == []


class TestStop:
    """Test stopping a server with connections."""

    async def test_no_connection_while_stopping(
        self,
        monkeypatch: pytest.MonkeyPatch,
        server: KNXIPTunnellingServer,
        client: RawClient,
    ) -> None:
        """Test that a CONNECT_REQUEST during the stop is refused and nothing is left open."""
        monkeypatch.setattr(tunnelling_server, "DISCONNECT_RESPONSE_TIMEOUT", 0.5)
        await _channel(client)
        forwarder = server._forwarder
        assert forwarder is not None
        stopping = asyncio.create_task(server.stop())
        await client.receive(DisconnectRequest)
        late = await RawClient.open(server)
        try:
            refused = await late.connect()
            assert refused.status_code is ErrorCode.E_NO_MORE_CONNECTIONS
        finally:
            late.close()
        await stopping
        assert server._connections == {}
        assert forwarder.done()
        assert server._forwarder is None
        assert server._transport is None

    async def test_cancelled_stop_closes_endpoints(
        self,
        monkeypatch: pytest.MonkeyPatch,
        server: KNXIPTunnellingServer,
        client: RawClient,
    ) -> None:
        """Test that the endpoints are closed also when stop() is cancelled while it waits."""
        monkeypatch.setattr(tunnelling_server, "DISCONNECT_RESPONSE_TIMEOUT", 5)
        await _channel(client)
        stopping = asyncio.create_task(server.stop())
        await client.receive(DisconnectRequest)
        stopping.cancel()
        with pytest.raises(asyncio.CancelledError):
            await stopping
        assert server._connections == {}
        assert server._transport is None
        assert server._tcp_server is None
        assert server._forwarder is None

    async def test_restart_after_stop(self, server: KNXIPTunnellingServer) -> None:
        """Test that a stopped server accepts connections again after start()."""
        await server.stop()
        server._port = 0
        await server.start()
        client = await RawClient.open(server)
        try:
            await _channel(client)
        finally:
            client.close()


class TestForwarder:
    """Test the supervision of the forwarder."""

    async def test_failure_logged(
        self,
        monkeypatch: pytest.MonkeyPatch,
        server: KNXIPTunnellingServer,
        client: RawClient,
    ) -> None:
        """Test that a forwarder that stops with an error is logged."""
        monkeypatch.setattr(
            KNXIPTunnellingServer,
            "_forward",
            AsyncMock(side_effect=RuntimeError("bug")),
        )
        channel = await _channel(client)
        with patch.object(tunnelling_server.logger, "error") as error:
            client.send(
                _request(channel, 0, l_data(CEMIMessageCode.L_DATA_REQ, "0.0.0", GROUP))
            )
            await client.receive(TunnellingAck)
            await asyncio.sleep(0.05)
        error.assert_called_once()
        assert server._forwarder is not None
        assert server._forwarder.done()

    async def test_cancel_not_logged(self) -> None:
        """Test that a cancelled forwarder isn't logged."""
        task = asyncio.create_task(asyncio.sleep(1))
        task.cancel()
        await asyncio.wait([task])
        with patch.object(tunnelling_server.logger, "error") as error:
            tunnelling_server._forwarder_done(task)
        error.assert_not_called()


class TestDiscoveryEndpoint:
    """Test the sockets with a specific `local_ip` and discovery."""

    async def test_unicast_socket_bound_to_local_ip(self, backing: Backing) -> None:
        """Test that the control and data endpoint stays bound to local_ip with discovery on its port."""
        server = KNXIPTunnellingServer(
            backing.xknx,
            individual_addresses=POOL,
            local_ip=SERVER_IP,
            port=0,
            tcp=False,
            # port 0: discovery on the server's port
            multicast_port=0,
        )
        await server.start()
        try:
            assert server._transport is not None
            assert server._transport.get_extra_info("sockname") == (
                SERVER_IP,
                server.port,
            )
            if server._multicast_transport is not None:
                assert server._multicast_transport.get_extra_info("sockname")[1] == (
                    server.port
                )
        finally:
            await server.stop()

    async def test_discovery_endpoint_takes_searches_only(
        self, server: KNXIPTunnellingServer, client: RawClient
    ) -> None:
        """Test that the discovery socket answers SEARCH_REQUESTs only."""
        address = client.hpai.addr_tuple
        server.datagram_received(
            _raw(
                ConnectRequest(control_endpoint=client.hpai, data_endpoint=client.hpai)
            ),
            address,
            discovery_only=True,
        )
        # an unknown connection type isn't refused there either
        body = client.hpai.to_knx() + client.hpai.to_knx() + bytes.fromhex("0277")
        server.datagram_received(
            bytes.fromhex("0610 0205") + (6 + len(body)).to_bytes(2, "big") + body,
            address,
            discovery_only=True,
        )
        await client.silence()
        assert server.tunnels == []
        server.datagram_received(
            _raw(SearchRequest(discovery_endpoint=client.hpai)),
            address,
            discovery_only=True,
        )
        await client.receive(SearchResponse)
