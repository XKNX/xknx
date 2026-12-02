"""
CEMI Frame handler.

This class represents a CEMI Client vaguely according to KNX specification 3/6/3 §4.1.2.
It is responsible for sending and receiving CEMI frames to/from a CEMI Server - this
can be a remote server when using IP tunnelling or a local server when using IP routing.
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from functools import partial
import logging
from typing import TYPE_CHECKING

from xknx.exceptions import (
    CommunicationError,
    ConfirmationError,
    ConversionError,
    CouldNotParseCEMI,
    DataSecureError,
    UnsupportedCEMIMessage,
)
from xknx.secure.data_secure import DataSecure, is_data_secure
from xknx.secure.keyring import Keyring
from xknx.telegram import IndividualAddress, Telegram, TelegramDirection, tpci

from .cemi_frame import CEMIFrame, CEMILData
from .const import CEMIMessageCode

if TYPE_CHECKING:
    from xknx.xknx import XKNX

logger = logging.getLogger("xknx.cemi")
data_secure_logger = logging.getLogger("xknx.data_secure")

# See 3/6/3 EMI_IMI §4.1.5 Data Link Layer messages
REQUEST_TO_CONFIRMATION_TIMEOUT = 3


class CEMIHandler:
    """Class for handling CEMI frames from/to the TelegramQueue."""

    __slots__ = (
        "_cemi_consumers",
        "_cemi_received_cbs",
        "_l_data_confirmation_event",
        "_raw_confirmation",
        "_send_lock",
        "data_secure",
        "xknx",
    )

    def __init__(self, xknx: XKNX) -> None:
        """Initialize CEMIHandler class."""
        self.xknx = xknx
        self.data_secure: DataSecure | None = None
        self._l_data_confirmation_event = asyncio.Event()
        # Only one L_Data.req may be outstanding at a time: the L_Data.con is
        # matched to its request by order only, so sends are serialized until
        # the confirmation of the previous request has arrived.
        # KNX v01.02.03 - Transport Layer 03.03.04 - §3.6
        self._send_lock = asyncio.Lock()
        # the L_Data.con awaited by `send_cemi_frame()`
        self._raw_confirmation: asyncio.Future[bytes] | None = None
        self._cemi_received_cbs: list[Callable[[bytes], None]] = []
        self._cemi_consumers: list[Callable[[bytes], bool]] = []

    def register_cemi_received_cb(
        self, cemi_received_cb: Callable[[bytes], None]
    ) -> Callable[[], None]:
        """
        Register a callback observing the raw cEMI frames received from the interface.

        It is called with every frame before the frame is handled - also with frames
        xknx can't parse - except the L_Data.con answering a `send_cemi_frame()`,
        which that call returns instead. The callback can't change or stop the
        handling of the frame. Returns the unregister function.
        """
        self._cemi_received_cbs.append(cemi_received_cb)
        return partial(self.unregister_cemi_received_cb, cemi_received_cb)

    def unregister_cemi_received_cb(
        self, cemi_received_cb: Callable[[bytes], None]
    ) -> None:
        """Unregister a callback observing the raw cEMI frames received from the interface."""
        if cemi_received_cb in self._cemi_received_cbs:
            self._cemi_received_cbs.remove(cemi_received_cb)

    def _register_cemi_consumer(
        self, consumer: Callable[[bytes], bool]
    ) -> Callable[[], None]:
        """
        Register a callback that may take a received raw cEMI frame from xknx.

        Called after the observing callbacks; a frame it returns True for is not
        handled further. For the KNXnet/IP tunnelling server only. Returns the
        unregister function.
        """
        self._cemi_consumers.append(consumer)

        def unregister() -> None:
            if consumer in self._cemi_consumers:
                self._cemi_consumers.remove(consumer)

        return unregister

    async def send_cemi_frame(self, cemi: CEMIFrame) -> bytes:
        """
        Send a cEMI L_Data.req frame as it is and return the raw L_Data.con for it.

        Unlike `send_telegram()` neither the source address nor Data Secure is
        applied - for frames of another client, e.g. a tunnel of a KNXnet/IP server.
        Sends are serialized with `send_telegram()`, as the L_Data.con is matched
        to its request by order only. Raise CommunicationError or ConversionError
        when the interface can't send the frame, ConfirmationError when no
        L_Data.con arrives in time.
        """
        async with self._send_lock:
            confirmation: asyncio.Future[bytes] = (
                asyncio.get_running_loop().create_future()
            )
            self._raw_confirmation = confirmation
            try:
                await self.xknx.knxip_interface.send_cemi(cemi)
                async with asyncio.timeout(REQUEST_TO_CONFIRMATION_TIMEOUT):
                    return await confirmation
            except TimeoutError:
                raise ConfirmationError(
                    f"L_DATA_CON Data Link Layer confirmation timed out for {cemi}"
                ) from None
            finally:
                self._raw_confirmation = None

    def data_secure_init(self, keyring: Keyring | None) -> None:
        """Initialize DataSecure."""
        if keyring is None:
            self.data_secure = None
        else:
            self.data_secure = DataSecure.init_from_keyring(keyring)

    async def send_telegram(self, telegram: Telegram) -> None:
        """
        Create a CEMIFrame from a Telegram and send it to the CEMI Server.

        Returns when the L_Data.con for this request was received. Concurrent calls
        are serialized so a confirmation can never be attributed to the wrong request.
        """
        cemi_data = CEMILData.init_from_telegram(
            telegram=telegram,
            src_addr=(
                self.xknx.current_address if telegram.source_address.raw == 0 else None
            ),
        )
        cemi = CEMIFrame(
            code=CEMIMessageCode.L_DATA_REQ,
            data=cemi_data,
        )

        logger.debug("Outgoing CEMI: %s", cemi)
        if self.data_secure is not None:
            cemi.data = self.data_secure.outgoing_cemi(cemi_data=cemi_data)
            telegram.data_secure = is_data_secure(cemi.data)
        else:
            telegram.data_secure = False

        async with self._send_lock:
            self._l_data_confirmation_event.clear()
            try:
                await self.xknx.knxip_interface.send_cemi(cemi)
            except (ConversionError, CommunicationError) as ex:
                logger.warning("Could not send CEMI frame: %s for %s", ex, cemi)
                self.xknx.connection_manager.cemi_count_outgoing_error += 1
                raise ex

            try:
                async with asyncio.timeout(REQUEST_TO_CONFIRMATION_TIMEOUT):
                    await self._l_data_confirmation_event.wait()
            except TimeoutError:
                self.xknx.connection_manager.cemi_count_outgoing_error += 1
                raise ConfirmationError(
                    f"L_DATA_CON Data Link Layer confirmation timed out for {cemi}"
                ) from None
            self.xknx.connection_manager.cemi_count_outgoing += 1

    def handle_raw_cemi(self, raw_cemi: bytes) -> None:
        """Parse and handle incoming raw CEMI Frames."""
        if self._raw_confirmation is not None and raw_cemi[:1] == bytes(
            (CEMIMessageCode.L_DATA_CON.value,)
        ):
            if not self._raw_confirmation.done():
                self._raw_confirmation.set_result(raw_cemi)
            logger.debug("Incoming CEMI confirmation: %s", raw_cemi.hex())
            return
        for cemi_received_cb in list(self._cemi_received_cbs):
            try:
                cemi_received_cb(raw_cemi)
            except Exception:  # pylint: disable=broad-exception-caught
                logger.exception("Unexpected error in cEMI received callback")
        for consumer in list(self._cemi_consumers):
            try:
                if consumer(raw_cemi):
                    return
            except Exception:  # pylint: disable=broad-exception-caught
                logger.exception("Unexpected error in cEMI consumer")
        try:
            cemi = CEMIFrame.from_knx(raw_cemi)
        except CouldNotParseCEMI as cemi_parse_err:
            logger.warning("CEMI Frame failed to parse: %s", cemi_parse_err)
            self.xknx.connection_manager.cemi_count_incoming_error += 1
            return
        except UnsupportedCEMIMessage as unsupported_cemi_err:
            logger.info("CEMI not supported: %s", unsupported_cemi_err)
            self.xknx.connection_manager.cemi_count_incoming_error += 1
            return
        except Exception:  # pylint: disable=broad-exception-caught
            # Last-resort guard: a malformed frame must never crash the receive
            # loop. `CEMIFrame.from_knx` is expected to raise only CouldNotParseCEMI
            # / UnsupportedCEMIMessage; anything else is an unforeseen parsing bug,
            # so log it loudly (with traceback) rather than swallow it silently.
            logger.exception("Unexpected error parsing CEMI frame: %s", raw_cemi.hex())
            self.xknx.connection_manager.cemi_count_incoming_error += 1
            return
        self.handle_cemi_frame(cemi)

    def handle_cemi_frame(self, cemi: CEMIFrame) -> None:
        """Handle incoming CEMI Frames."""
        if not isinstance(cemi.data, CEMILData):
            logger.debug("Ignoring incoming non-link-layer CEMI: %s", cemi)
            return

        if cemi.code is CEMIMessageCode.L_DATA_CON:
            # L_DATA_CON confirmation frame signals ready to send next telegram
            self._l_data_confirmation_event.set()
            logger.debug("Incoming CEMI confirmation: %s", cemi)
            return
        if cemi.code is CEMIMessageCode.L_DATA_REQ:
            # L_DATA_REQ frames should only be outgoing.
            logger.warning("Received unexpected L_DATA_REQ frame: %s", cemi)
            self.xknx.connection_manager.cemi_count_incoming_error += 1
            return
        logger.debug("Incoming CEMI: %s", cemi)
        self.xknx.connection_manager.cemi_count_incoming += 1

        _cemi_data_is_data_secure = is_data_secure(cemi.data)
        if self.data_secure is None:
            if _cemi_data_is_data_secure:
                data_secure_logger.debug(
                    "Received DataSecure encrypted CEMI frame but no keys for DataSecure are initialized: %s",
                    cemi,
                )
                self.handle_data_secure_key_issue(cemi.data, _cemi_data_is_data_secure)
                return
        else:
            try:
                cemi.data = self.data_secure.received_cemi(cemi_data=cemi.data)
            except DataSecureError as err:
                data_secure_logger.log(
                    err.log_level,
                    "Could not decrypt CEMI frame: %s",
                    err,
                )
                self.handle_data_secure_key_issue(cemi.data, _cemi_data_is_data_secure)
                return

        # direction passed on creation so incoming telegrams never pick up a context
        telegram = cemi.data.telegram(TelegramDirection.INCOMING)
        telegram.data_secure = _cemi_data_is_data_secure
        self.telegram_received(telegram)

    def telegram_received(self, telegram: Telegram) -> None:
        """Forward Telegram to upper layer."""
        if isinstance(telegram.tpci, tpci.TDataGroup):
            self.xknx.telegrams.put_nowait(telegram)
            return
        if (
            isinstance(telegram.destination_address, IndividualAddress)
            and telegram.destination_address != self.xknx.current_address
        ):
            return
        self.xknx.management.process(telegram)

    def handle_data_secure_key_issue(
        self, cemi_data: CEMILData, received_data_secure: bool
    ) -> None:
        """Handle DataSecure telegrams with missing or invalid keys."""
        self.xknx.connection_manager.undecoded_data_secure += 1
        if isinstance(cemi_data.tpci, tpci.TDataGroup):
            telegram = cemi_data.telegram(TelegramDirection.INCOMING)
            telegram.data_secure = received_data_secure
            self.xknx.telegram_queue.received_data_secure_group_key_issue(telegram)
