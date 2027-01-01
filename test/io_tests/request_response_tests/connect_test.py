"""Unit test for KNX/IP Connect Request/Response."""

from unittest.mock import patch

import pytest

from xknx.exceptions import RequestResponseError
from xknx.io.request_response import Connect
from xknx.io.transport import UDPTransport
from xknx.knxip import (
    HPAI,
    ConnectionStateRequest,
    ConnectRequest,
    ConnectResponse,
    ConnectResponseData,
    ErrorCode,
    KNXIPFrame,
)
from xknx.telegram import IndividualAddress


class TestConnect:
    """Test class for xknx/io/Connect objects."""

    async def test_connect(self) -> None:
        """Test connecting from KNX bus."""
        udp_transport = UDPTransport(("192.168.1.1", 0), ("192.168.1.2", 1234))
        local_hpai = HPAI(ip_addr="192.168.1.3", port=4321)
        connect = Connect(udp_transport, local_hpai=local_hpai)
        connect.timeout_in_seconds = 0

        assert connect.AWAITED_RESPONSE_CLASS is ConnectResponse

        # Expected KNX/IP-Frame:
        exp_knxipframe = KNXIPFrame.init_from_body(
            ConnectRequest(
                control_endpoint=local_hpai,
                data_endpoint=local_hpai,
            )
        )

        with (
            patch("xknx.io.transport.UDPTransport.send") as mock_udp_send,
            patch("xknx.io.transport.UDPTransport.getsockname") as mock_udp_getsockname,
        ):
            mock_udp_getsockname.return_value = ("192.168.1.3", 4321)
            with pytest.raises(RequestResponseError):
                await connect.request()
            mock_udp_send.assert_called_with(exp_knxipframe)

        # Response KNX/IP-Frame with wrong type
        wrong_knxipframe = KNXIPFrame.init_from_body(ConnectionStateRequest())
        with patch("logging.Logger.warning") as mock_warning:
            connect._response_rec_callback(wrong_knxipframe, HPAI(), None)
            mock_warning.assert_called_with(
                "Could not understand knxipframe for %s: %s",
                type(connect).__name__,
                wrong_knxipframe,
            )

        # Response KNX/IP-Frame with error:
        err_knxipframe = KNXIPFrame.init_from_body(
            ConnectResponse(status_code=ErrorCode.E_CONNECTION_ID)
        )
        connect._response_rec_callback(err_knxipframe, HPAI(), None)
        assert connect._response is None
        assert connect._error_code is ErrorCode.E_CONNECTION_ID

        # Refusal of 8 octets, without data endpoint and CRD:
        short_refusal, _ = KNXIPFrame.from_knx(bytes.fromhex("06 10 02 06 00 08 00 24"))
        connect._response_rec_callback(short_refusal, HPAI(), None)
        assert connect._response is None
        assert connect._error_code is ErrorCode.E_NO_MORE_CONNECTIONS

        # Correct Response KNX/IP-Frame:
        res_knxipframe = KNXIPFrame.init_from_body(
            ConnectResponse(
                communication_channel=23,
                crd=ConnectResponseData(individual_address=IndividualAddress(7)),
            )
        )
        connect._response_rec_callback(res_knxipframe, HPAI(), None)
        assert connect._response is not None
        assert connect._response.communication_channel == 23
        assert connect._response.crd.individual_address.raw == 7

    async def test_connect_route_back_true(self) -> None:
        """Test connecting from KNX bus."""
        udp_transport = UDPTransport(("192.168.1.1", 0), ("192.168.1.2", 1234))
        local_hpai = HPAI()  # route_back: No IP address, no port, UDP
        connect = Connect(udp_transport, local_hpai=local_hpai)
        connect.timeout_in_seconds = 0

        assert connect.AWAITED_RESPONSE_CLASS is ConnectResponse

        # Expected KNX/IP-Frame:
        exp_knxipframe = KNXIPFrame.init_from_body(ConnectRequest())
        with (
            patch("xknx.io.transport.UDPTransport.send") as mock_udp_send,
            patch("xknx.io.transport.UDPTransport.getsockname") as mock_udp_getsockname,
        ):
            mock_udp_getsockname.return_value = ("192.168.1.3", 4321)
            with pytest.raises(RequestResponseError):
                await connect.request()
            mock_udp_send.assert_called_with(exp_knxipframe)

        # Response KNX/IP-Frame with wrong type
        wrong_knxipframe = KNXIPFrame.init_from_body(ConnectionStateRequest())
        with patch("logging.Logger.warning") as mock_warning:
            connect._response_rec_callback(wrong_knxipframe, HPAI(), None)
            mock_warning.assert_called_with(
                "Could not understand knxipframe for %s: %s",
                type(connect).__name__,
                wrong_knxipframe,
            )

        # Response KNX/IP-Frame with error:
        err_knxipframe = KNXIPFrame.init_from_body(
            ConnectResponse(status_code=ErrorCode.E_CONNECTION_ID)
        )
        connect._response_rec_callback(err_knxipframe, HPAI(), None)
        assert connect._response is None
        assert connect._error_code is ErrorCode.E_CONNECTION_ID

        # Correct Response KNX/IP-Frame:
        res_knxipframe = KNXIPFrame.init_from_body(
            ConnectResponse(
                communication_channel=23,
                crd=ConnectResponseData(individual_address=IndividualAddress(7)),
            )
        )
        connect._response_rec_callback(res_knxipframe, HPAI(), None)
        assert connect._response is not None
        assert connect._response.communication_channel == 23
        assert connect._response.crd.individual_address.raw == 7
