"""
Module for serialization and deserialization of APCI payloads.

APCI stands for Application Layer Protocol Control Information.

An APCI payload contains a service and payload. For example, a GroupValueWrite
is a service that takes a DPT as a value.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
import struct
from typing import (
    Any,
    ClassVar,
    Generic,
    TypeVar,
    cast,
    get_args,
)

from xknx.dpt import DPTArray, DPTBinary
from xknx.exceptions import ConversionError, UnsupportedAPCIService
from xknx.secure.data_secure_asdu import SecureData, SecurityControlField
from xknx.telegram.address import GroupAddress, IndividualAddress


def encode_cmd_and_payload(
    cmd: APCIService | APCIUserService | APCIExtendedService,
    encoded_payload: int = 0,
    appended_payload: bytes | None = None,
) -> bytearray:
    """Encode cmd and payload."""
    data = bytearray(
        [
            (cmd.value >> 8) & 0b11,
            (cmd.value & 0xFF) | (encoded_payload & DPTBinary.APCI_BITMASK),
        ]
    )
    if appended_payload:
        data.extend(appended_payload)
    return data


class APCIService(Enum):
    """Enum class for APCI services."""

    GROUP_READ = 0x0000
    GROUP_RESPONSE = 0x0040
    GROUP_WRITE = 0x0080

    INDIVIDUAL_ADDRESS_WRITE = 0x00C0
    INDIVIDUAL_ADDRESS_READ = 0x0100
    INDIVIDUAL_ADDRESS_RESPONSE = 0x140

    ADC_READ = 0x0180
    ADC_RESPONSE = 0x1C0

    SYSTEM_NETWORK_PARAMETER_READ = 0x1C8
    SYSTEM_NETWORK_PARAMETER_RESPONSE = 0x1C9
    SYSTEM_NETWORK_PARAMETER_WRITE = 0x1CA

    PROPERTY_EXT_VALUE_READ = 0x1CC
    PROPERTY_EXT_VALUE_RESPONSE = 0x1CD
    PROPERTY_EXT_VALUE_WRITE_CON = 0x1CE
    PROPERTY_EXT_VALUE_WRITE_CON_RES = 0x1CF
    PROPERTY_EXT_VALUE_WRITE_UNCON = 0x1D0
    PROPERTY_EXT_VALUE_INFO_REPORT = 0x1D1
    PROPERTY_EXT_DESCRIPTION_READ = 0x1D2
    PROPERTY_EXT_DESCRIPTION_RESPONSE = 0x1D3

    FUNCTION_PROPERTY_EXT_COMMAND = 0x1D4
    FUNCTION_PROPERTY_EXT_STATE_READ = 0x1D5
    FUNCTION_PROPERTY_EXT_STATE_RESPONSE = 0x1D6

    MEMORY_EXTENDED_WRITE = 0x1FB
    MEMORY_EXTENDED_WRITE_RESPONSE = 0x1FC
    MEMORY_EXTENDED_READ = 0x1FD
    MEMORY_EXTENDED_READ_RESPONSE = 0x1FE

    MEMORY_READ = 0x0200
    MEMORY_RESPONSE = 0x0240
    MEMORY_WRITE = 0x0280

    USER_MESSAGE = 0x02C0

    DEVICE_DESCRIPTOR_READ = 0x0300
    DEVICE_DESCRIPTOR_RESPONSE = 0x0340

    RESTART = 0x0380
    RESTART_MASTER_RESET = 0x0381
    RESTART_MASTER_RESET_RESPONSE = 0x03A1

    ESCAPE = 0x03C0


class APCIUserService(Enum):
    """Enum class for user message APCI services."""

    USER_MEMORY_READ = 0x02C0
    USER_MEMORY_RESPONSE = 0x02C1
    USER_MEMORY_WRITE = 0x02C2

    USER_MEMORY_BIT_WRITE = 0x02C4

    USER_MANUFACTURER_INFO_READ = 0x02C5
    USER_MANUFACTURER_INFO_RESPONSE = 0x02C6

    FUNCTION_PROPERTY_COMMAND = 0x02C7
    FUNCTION_PROPERTY_STATE_READ = 0x02C8
    FUNCTION_PROPERTY_STATE_RESPONSE = 0x02C9


class APCIExtendedService(Enum):
    """Enum class for extended APCI services."""

    # Coupler specific services
    FILTER_TABLE_OPEN = 0x03C0
    FILTER_TABLE_READ = 0x03C1
    FILTER_TABLE_RESPONSE = 0x03C2
    FILTER_TABLE_WRITE = 0x03C3

    ROUTER_MEMORY_READ = 0x03C8
    ROUTER_MEMORY_RESPONSE = 0x03C9
    ROUTER_MEMORY_WRITE = 0x03CA

    ROUTER_STATUS_READ = 0x03CD
    ROUTER_STATUS_RESPONSE = 0x03CE
    ROUTER_STATUS_WRITE = 0x03CF

    # not for future use
    MEMORY_BIT_WRITE = 0x03D0

    AUTHORIZE_REQUEST = 0x03D1
    AUTHORIZE_RESPONSE = 0x03D2

    KEY_WRITE = 0x03D3
    KEY_RESPONSE = 0x03D4

    PROPERTY_VALUE_READ = 0x03D5
    PROPERTY_VALUE_RESPONSE = 0x03D6
    PROPERTY_VALUE_WRITE = 0x03D7

    PROPERTY_DESCRIPTION_READ = 0x03D8
    PROPERTY_DESCRIPTION_RESPONSE = 0x03D9

    NETWORK_PARAMETER_READ = 0x03DA
    NETWORK_PARAMETER_RESPONSE = 0x03DB

    INDIVIDUAL_ADDRESS_SERIAL_READ = 0x03DC
    INDIVIDUAL_ADDRESS_SERIAL_RESPONSE = 0x03DD
    INDIVIDUAL_ADDRESS_SERIAL_WRITE = 0x03DE

    # Open media specific services
    DOMAIN_ADDRESS_WRITE = 0x03E0
    DOMAIN_ADDRESS_READ = 0x03E1
    DOMAIN_ADDRESS_RESPONSE = 0x03E2
    DOMAIN_ADDRESS_SELECTIVE_READ = 0x03E3

    NETWORK_PARAMETER_WRITE = 0x03E4

    LINK_READ = 0x03E5
    LINK_RESPONSE = 0x03E6
    LINK_WRITE = 0x03E7

    GROUP_PROP_VALUE_READ = 0x03E8
    GROUP_PROP_VALUE_RESPONSE = 0x03E9
    GROUP_PROP_VALUE_WRITE = 0x03EA
    GROUP_PROP_VALUE_INFO_REPORT = 0x03EB

    DOMAIN_ADDRESS_SERIAL_NUMBER_READ = 0x03EC
    DOMAIN_ADDRESS_SERIAL_NUMBER_RESPONSE = 0x03ED
    DOMAIN_ADDRESS_SERIAL_NUMBER_WRITE = 0x03EE

    FILE_STREAM_INFO_REPORT = 0x03F0

    # DataSecure
    APCI_SEC = 0x03F1


class ReturnCode(Enum):
    """Enum class for Generic device management Return Codes."""

    ## Basic positive Return Code
    # The service, function or command is executed successfully, without additional information.
    E_SUCCESS = 0x00
    ## Generic negative Return Codes
    # Memory cannot be accessed or only with fault(s).
    E_MEMORY_ERROR = 0xF1
    # The command is not supported by this server.
    E_COMMAND_INVALID = 0xF2
    # The command is supported and well formatted, but not possible to
    # execute right now - there is a dependency that is not fulfilled.
    E_COMMAND_IMPOSSIBLE = 0xF3
    # Requested data will not fit into a Frame supported by this server.
    # This shall be used for Device limitations of the maximum supported Frame length
    # by accessing resources (Properties, Function Properties, memory…) of the device.
    E_LENGTH_EXCEEDS_MAX_APDU_LENGTH = 0xF4
    # Writing data beyond what is reserved for the addressed Resource.
    E_DATA_OVERFLOW = 0xF5
    # Write value too low. Preferable to give this instead of “Value not supported”.
    E_DATA_MIN = 0xF6
    # Write value too high. Preferable to give this instead of “Value not supported”.
    E_DATA_MAX = 0xF7
    # The service or function is supported, but request data is not valid for this receiver.
    E_DATA_VOID = 0xF8
    # Data could generally be written, but not possible at this time.
    E_TEMPORARILY_NOT_AVAILABLE = 0xF9
    # Read access attempted to a “write only” service or Resource.
    E_ACCESS_WRITE_ONLY = 0xFA
    # Write access attempted to a “read only” service or Resource.
    E_ACCESS_READ_ONLY = 0xFB
    # Access denied due to authorization reasons. A_Authorize as well as KNX Security
    E_ACCESS_DENIED = 0xFC
    # Interface Object or Property is not present, or index is out of range.
    E_ADDRESS_VOID = 0xFD
    # Write access with a wrong datatype (Datapoint length).
    E_DATA_TYPE_CONFLICT = 0xFE
    # The service, function or command has failed without a closer indication of the problem.
    E_ERROR = 0xFF
    ## Generic positive Return Codes
    # (01h-1Fh - None proposed)
    ## Specific positive Return Codes
    # (20h-5Fh - None proposed)
    ## Specific negative Return Codes
    # (A0h-DFh - None proposed)


@dataclass(slots=True)
class APCI(ABC):
    """
    Base class for ACPI services.

    This base class is only the interface for the derived classes.
    """

    CODE: ClassVar[APCIService | APCIUserService | APCIExtendedService] = cast(
        APCIService, None
    )

    @abstractmethod
    def calculated_length(self) -> int:
        """Get length of APCI payload - to be implemented in derived class."""

    @abstractmethod
    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data - to be implemented in derived class."""
        # shall return bytearray instead of bytes so TPCI can be
        # added to first 6 bits of first byte in-place later

    @classmethod
    @abstractmethod
    def from_knx(cls, raw: bytes) -> APCI:
        """
        Parse/deserialize from KNX/IP raw data - to be implemented in derived class.

        `raw` shall be a complete APDU.
        Return APCI instance based on APCI service.

        There are only 16 possible APCI services. The
        `APCIService.USER_MESSAGE` and `APCIService.ESCAPE` service have
        several sub-services.
        """
        if len(raw) < 2:
            raise ConversionError(f"APDU too short: {raw.hex()}")
        apci = (raw[0] * 256 + raw[1]) & 0x03FF
        service = apci & 0x03C0

        try:
            if service == APCIService.GROUP_READ.value:
                return GroupValueRead.from_knx(raw)
            if service == APCIService.GROUP_WRITE.value:
                return GroupValueWrite.from_knx(raw)
            if service == APCIService.GROUP_RESPONSE.value:
                return GroupValueResponse.from_knx(raw)
            if service == APCIService.INDIVIDUAL_ADDRESS_WRITE.value:
                return IndividualAddressWrite.from_knx(raw)
            if service == APCIService.INDIVIDUAL_ADDRESS_READ.value:
                return IndividualAddressRead.from_knx(raw)
            if service == APCIService.INDIVIDUAL_ADDRESS_RESPONSE.value:
                return IndividualAddressResponse.from_knx(raw)
            if service == APCIService.ADC_READ.value:
                return ADCRead.from_knx(raw)
            if service == APCIService.ADC_RESPONSE.value:
                if apci == APCIService.SYSTEM_NETWORK_PARAMETER_READ.value:
                    return SystemNetworkParameterRead.from_knx(raw)
                if apci == APCIService.SYSTEM_NETWORK_PARAMETER_RESPONSE.value:
                    return SystemNetworkParameterResponse.from_knx(raw)
                if apci == APCIService.SYSTEM_NETWORK_PARAMETER_WRITE.value:
                    return SystemNetworkParameterWrite.from_knx(raw)
                if apci == APCIService.PROPERTY_EXT_VALUE_READ.value:
                    return PropertyExtValueRead.from_knx(raw)
                if apci == APCIService.PROPERTY_EXT_VALUE_RESPONSE.value:
                    return PropertyExtValueResponse.from_knx(raw)
                if apci == APCIService.PROPERTY_EXT_VALUE_WRITE_CON.value:
                    return PropertyExtValueWriteCon.from_knx(raw)
                if apci == APCIService.PROPERTY_EXT_VALUE_WRITE_CON_RES.value:
                    return PropertyExtValueWriteConRes.from_knx(raw)
                if apci == APCIService.PROPERTY_EXT_VALUE_WRITE_UNCON.value:
                    return PropertyExtValueWriteUnCon.from_knx(raw)
                if apci == APCIService.PROPERTY_EXT_VALUE_INFO_REPORT.value:
                    return PropertyExtValueInfoReport.from_knx(raw)
                if apci == APCIService.PROPERTY_EXT_DESCRIPTION_READ.value:
                    return PropertyExtDescriptionRead.from_knx(raw)
                if apci == APCIService.PROPERTY_EXT_DESCRIPTION_RESPONSE.value:
                    return PropertyExtDescriptionResponse.from_knx(raw)
                if apci == APCIService.MEMORY_EXTENDED_WRITE.value:
                    return MemoryExtendedWrite.from_knx(raw)
                if apci == APCIService.MEMORY_EXTENDED_WRITE_RESPONSE.value:
                    return MemoryExtendedWriteResponse.from_knx(raw)
                if apci == APCIService.MEMORY_EXTENDED_READ.value:
                    return MemoryExtendedRead.from_knx(raw)
                if apci == APCIService.MEMORY_EXTENDED_READ_RESPONSE.value:
                    return MemoryExtendedReadResponse.from_knx(raw)
                if apci == APCIService.FUNCTION_PROPERTY_EXT_COMMAND.value:
                    return FunctionPropertyExtCommand.from_knx(raw)
                if apci == APCIService.FUNCTION_PROPERTY_EXT_STATE_READ.value:
                    return FunctionPropertyExtStateRead.from_knx(raw)
                if apci == APCIService.FUNCTION_PROPERTY_EXT_STATE_RESPONSE.value:
                    return FunctionPropertyExtStateResponse.from_knx(raw)
                return ADCResponse.from_knx(raw)
            if service == APCIService.MEMORY_READ.value:
                return MemoryRead.from_knx(raw)
            if service == APCIService.MEMORY_WRITE.value:
                return MemoryWrite.from_knx(raw)
            if service == APCIService.MEMORY_RESPONSE.value:
                return MemoryResponse.from_knx(raw)
            if service == APCIService.USER_MESSAGE.value:
                if apci == APCIUserService.USER_MEMORY_READ.value:
                    return UserMemoryRead.from_knx(raw)
                if apci == APCIUserService.USER_MEMORY_RESPONSE.value:
                    return UserMemoryResponse.from_knx(raw)
                if apci == APCIUserService.USER_MEMORY_WRITE.value:
                    return UserMemoryWrite.from_knx(raw)
                if apci == APCIUserService.USER_MEMORY_BIT_WRITE.value:
                    return UserMemoryBitWrite.from_knx(raw)
                if apci == APCIUserService.USER_MANUFACTURER_INFO_READ.value:
                    return UserManufacturerInfoRead.from_knx(raw)
                if apci == APCIUserService.USER_MANUFACTURER_INFO_RESPONSE.value:
                    return UserManufacturerInfoResponse.from_knx(raw)
                if apci == APCIUserService.FUNCTION_PROPERTY_COMMAND.value:
                    return FunctionPropertyCommand.from_knx(raw)
                if apci == APCIUserService.FUNCTION_PROPERTY_STATE_READ.value:
                    return FunctionPropertyStateRead.from_knx(raw)
                if apci == APCIUserService.FUNCTION_PROPERTY_STATE_RESPONSE.value:
                    return FunctionPropertyStateResponse.from_knx(raw)
            if service == APCIService.DEVICE_DESCRIPTOR_READ.value:
                return DeviceDescriptorRead.from_knx(raw)
            if service == APCIService.DEVICE_DESCRIPTOR_RESPONSE.value:
                return DeviceDescriptorResponse.from_knx(raw)
            if service == APCIService.RESTART.value:
                if apci == APCIService.RESTART_MASTER_RESET.value:
                    return RestartMasterReset.from_knx(raw)
                if apci == APCIService.RESTART_MASTER_RESET_RESPONSE.value:
                    return RestartMasterResetResponse.from_knx(raw)
                return Restart.from_knx(raw)
            if service == APCIService.ESCAPE.value:
                if apci == APCIExtendedService.FILTER_TABLE_OPEN.value:
                    return FilterTableOpen.from_knx(raw)
                if apci == APCIExtendedService.FILTER_TABLE_READ.value:
                    return FilterTableRead.from_knx(raw)
                if apci == APCIExtendedService.FILTER_TABLE_RESPONSE.value:
                    return FilterTableResponse.from_knx(raw)
                if apci == APCIExtendedService.FILTER_TABLE_WRITE.value:
                    return FilterTableWrite.from_knx(raw)
                if apci == APCIExtendedService.ROUTER_MEMORY_READ.value:
                    return RouterMemoryRead.from_knx(raw)
                if apci == APCIExtendedService.ROUTER_MEMORY_RESPONSE.value:
                    return RouterMemoryResponse.from_knx(raw)
                if apci == APCIExtendedService.ROUTER_MEMORY_WRITE.value:
                    return RouterMemoryWrite.from_knx(raw)
                if apci == APCIExtendedService.ROUTER_STATUS_READ.value:
                    return RouterStatusRead.from_knx(raw)
                if apci == APCIExtendedService.ROUTER_STATUS_RESPONSE.value:
                    return RouterStatusResponse.from_knx(raw)
                if apci == APCIExtendedService.ROUTER_STATUS_WRITE.value:
                    return RouterStatusWrite.from_knx(raw)
                if apci == APCIExtendedService.MEMORY_BIT_WRITE.value:
                    return MemoryBitWrite.from_knx(raw)
                if apci == APCIExtendedService.AUTHORIZE_REQUEST.value:
                    return AuthorizeRequest.from_knx(raw)
                if apci == APCIExtendedService.AUTHORIZE_RESPONSE.value:
                    return AuthorizeResponse.from_knx(raw)
                if apci == APCIExtendedService.KEY_WRITE.value:
                    return KeyWrite.from_knx(raw)
                if apci == APCIExtendedService.KEY_RESPONSE.value:
                    return KeyResponse.from_knx(raw)
                if apci == APCIExtendedService.PROPERTY_VALUE_READ.value:
                    return PropertyValueRead.from_knx(raw)
                if apci == APCIExtendedService.PROPERTY_VALUE_WRITE.value:
                    return PropertyValueWrite.from_knx(raw)
                if apci == APCIExtendedService.PROPERTY_VALUE_RESPONSE.value:
                    return PropertyValueResponse.from_knx(raw)
                if apci == APCIExtendedService.PROPERTY_DESCRIPTION_READ.value:
                    return PropertyDescriptionRead.from_knx(raw)
                if apci == APCIExtendedService.PROPERTY_DESCRIPTION_RESPONSE.value:
                    return PropertyDescriptionResponse.from_knx(raw)
                if apci == APCIExtendedService.NETWORK_PARAMETER_READ.value:
                    return NetworkParameterRead.from_knx(raw)
                if apci == APCIExtendedService.NETWORK_PARAMETER_RESPONSE.value:
                    return NetworkParameterResponse.from_knx(raw)
                if apci == APCIExtendedService.INDIVIDUAL_ADDRESS_SERIAL_READ.value:
                    return IndividualAddressSerialRead.from_knx(raw)
                if apci == APCIExtendedService.INDIVIDUAL_ADDRESS_SERIAL_RESPONSE.value:
                    return IndividualAddressSerialResponse.from_knx(raw)
                if apci == APCIExtendedService.INDIVIDUAL_ADDRESS_SERIAL_WRITE.value:
                    return IndividualAddressSerialWrite.from_knx(raw)
                if apci == APCIExtendedService.DOMAIN_ADDRESS_WRITE.value:
                    return DomainAddressWrite.from_knx(raw)
                if apci == APCIExtendedService.DOMAIN_ADDRESS_READ.value:
                    return DomainAddressRead.from_knx(raw)
                if apci == APCIExtendedService.DOMAIN_ADDRESS_RESPONSE.value:
                    return DomainAddressResponse.from_knx(raw)
                if apci == APCIExtendedService.DOMAIN_ADDRESS_SELECTIVE_READ.value:
                    return DomainAddressSelectiveRead.from_knx(raw)
                if apci == APCIExtendedService.NETWORK_PARAMETER_WRITE.value:
                    return NetworkParameterWrite.from_knx(raw)
                if apci == APCIExtendedService.LINK_READ.value:
                    return LinkRead.from_knx(raw)
                if apci == APCIExtendedService.LINK_RESPONSE.value:
                    return LinkResponse.from_knx(raw)
                if apci == APCIExtendedService.LINK_WRITE.value:
                    return LinkWrite.from_knx(raw)
                if apci == APCIExtendedService.GROUP_PROP_VALUE_READ.value:
                    return GroupPropValueRead.from_knx(raw)
                if apci == APCIExtendedService.GROUP_PROP_VALUE_RESPONSE.value:
                    return GroupPropValueResponse.from_knx(raw)
                if apci == APCIExtendedService.GROUP_PROP_VALUE_WRITE.value:
                    return GroupPropValueWrite.from_knx(raw)
                if apci == APCIExtendedService.GROUP_PROP_VALUE_INFO_REPORT.value:
                    return GroupPropValueInfoReport.from_knx(raw)
                if apci == APCIExtendedService.DOMAIN_ADDRESS_SERIAL_NUMBER_READ.value:
                    return DomainAddressSerialNumberRead.from_knx(raw)
                if (
                    apci
                    == APCIExtendedService.DOMAIN_ADDRESS_SERIAL_NUMBER_RESPONSE.value
                ):
                    return DomainAddressSerialNumberResponse.from_knx(raw)
                if apci == APCIExtendedService.DOMAIN_ADDRESS_SERIAL_NUMBER_WRITE.value:
                    return DomainAddressSerialNumberWrite.from_knx(raw)
                if apci == APCIExtendedService.FILE_STREAM_INFO_REPORT.value:
                    return FileStreamInfoReport.from_knx(raw)
                if apci == APCIExtendedService.APCI_SEC.value:
                    return SecureAPDU.from_knx(raw)
        except (IndexError, struct.error, ValueError) as err:
            # Include the original exception in the message - these are raised deep
            # inside the service parsers (slicing, `struct.unpack`, enum lookups) and
            # carry the only hint about what exactly was wrong with the payload.
            raise ConversionError(
                f"Error parsing APCI {apci:#012b} from raw data: {raw.hex()}: {err!r}"
            ) from err

        raise UnsupportedAPCIService(f"Class not implemented for APCI {apci:#012b}.")


APCIResponseT = TypeVar("APCIResponseT", bound=APCI)


class _APCIWithResponse(APCI, ABC, Generic[APCIResponseT]):
    """
    Base class for APCI services with a KNX-spec-defined response.

    Subclass one of `APCIRequest` or `APCIBroadcastRequest` instead of this,
    parametrized with the response APCI class. `RESPONSE_TYPE` is derived from
    that type argument, so the two can not disagree.
    Deriving from `APCI` keeps these usable wherever an `APCI` is expected;
    listing both as bases would be an MRO error.
    """

    # not @dataclass(slots=True) like the services below: that recreates the
    # class, leaving the __class__ cell of __init_subclass__ pointing at the
    # original, so its zero argument super() raises on Python < 3.12
    __slots__ = ()

    RESPONSE_TYPE: ClassVar[type[APCIResponseT]]

    def __init_subclass__(cls, **kwargs: Any) -> None:
        """Derive `RESPONSE_TYPE` from the type argument."""
        super().__init_subclass__(**kwargs)
        for orig_base in cls.__dict__.get("__orig_bases__", ()):
            # a generic intermediate class parametrizes with its own TypeVar -
            # only a concrete subclass names the response class itself
            if (args := get_args(orig_base)) and isinstance(args[0], type):
                cls.RESPONSE_TYPE = args[0]
                return


class APCIRequest(_APCIWithResponse[APCIResponseT], ABC):
    """
    Base class for point-to-point request services.

    `P2PConnection.request()` and `P2PConnectionless.request()` infer the
    expected response from the payload's type, wait for a received telegram
    that `is_response()` accepts and return it narrowed to
    `Telegram[<the response class>]`.
    """

    __slots__ = ()

    def is_response(self, payload: APCI | None) -> bool:
        """
        Return whether `payload` is the response to this request.

        It has to be a `RESPONSE_TYPE`. Services that address memory or an
        Interface Object Property also need the response to name the same
        address or Property, as the remote application answers with the values
        of the request - KNX v02.01.01 - Application Layer 03.03.07 - §3.4,
        §3.5. A late response to an earlier request, e.g. one repeated after a
        timeout, is no response to this one then. A late response to an earlier
        request with the same address or Property can not be told apart and is
        accepted, e.g. the answer to a timed out read of the Property this
        request reads again.
        """
        return isinstance(payload, self.RESPONSE_TYPE)


class APCIBroadcastRequest(_APCIWithResponse[APCIResponseT], ABC):
    """
    Base class for broadcast request services.

    These are answered by any number of devices over the broadcast channel
    rather than by one peer, so they are sent with `Broadcast.request()`, which
    filters the channel by the response type declared here and yields every
    answer until it times out.
    """

    __slots__ = ()


@dataclass(slots=True)
class GroupValueRead(APCI):
    """
    GroupValueRead service.

    Does not have any payload.
    """

    CODE: ClassVar = APCIService.GROUP_READ

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 1

    @classmethod
    def from_knx(cls, raw: bytes) -> GroupValueRead:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 2:
            raise ConversionError(
                f"Invalid length for A_GroupValue_Read in CEMI: {raw.hex()}"
            )
        return cls()

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        return encode_cmd_and_payload(self.CODE)

    def __str__(self) -> str:
        """Return object as readable string."""
        return "<GroupValueRead />"


@dataclass(slots=True)
class GroupValueWrite(APCI):
    """
    GroupValueRead service.

    Takes a value (DPT) as payload.
    """

    CODE: ClassVar = APCIService.GROUP_WRITE

    value: DPTBinary | DPTArray

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        if isinstance(self.value, DPTBinary):
            return 1
        return 1 + len(self.value.value)

    @classmethod
    def from_knx(cls, raw: bytes) -> GroupValueWrite:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) == 2:
            return cls(value=DPTBinary(raw[1] & DPTBinary.APCI_BITMASK))

        return cls(value=DPTArray(raw[2:]))

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if isinstance(self.value, DPTBinary):
            return encode_cmd_and_payload(self.CODE, encoded_payload=self.value.value)

        return encode_cmd_and_payload(
            self.CODE, appended_payload=bytes(self.value.value)
        )

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<GroupValueWrite value="{self.value}" />'


@dataclass(slots=True)
class GroupValueResponse(APCI):
    """
    GroupValueResponse service.

    Takes a value (DPT) as payload.
    """

    CODE: ClassVar = APCIService.GROUP_RESPONSE

    value: DPTBinary | DPTArray

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        if isinstance(self.value, DPTBinary):
            return 1
        return 1 + len(self.value.value)

    @classmethod
    def from_knx(cls, raw: bytes) -> GroupValueResponse:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) == 2:
            return cls(value=DPTBinary(raw[1] & DPTBinary.APCI_BITMASK))
        return cls(value=DPTArray(raw[2:]))

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if isinstance(self.value, DPTBinary):
            return encode_cmd_and_payload(self.CODE, encoded_payload=self.value.value)
        return encode_cmd_and_payload(
            self.CODE, appended_payload=bytes(self.value.value)
        )

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<GroupValueResponse value="{self.value}" />'


@dataclass(slots=True)
class IndividualAddressWrite(APCI):
    """
    IndividualAddressWrite service.

    Payload contains the serial number and (new) address of the device.
    """

    CODE: ClassVar = APCIService.INDIVIDUAL_ADDRESS_WRITE

    address: IndividualAddress

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 3

    @classmethod
    def from_knx(cls, raw: bytes) -> IndividualAddressWrite:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 4:
            raise ConversionError(
                f"Invalid length for A_IndividualAddress_Write in CEMI: {raw.hex()}"
            )
        (raw_address,) = struct.unpack("!H", raw[2:])
        return cls(address=IndividualAddress(raw_address))

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        return encode_cmd_and_payload(self.CODE, appended_payload=self.address.to_knx())

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<IndividualAddressWrite address="{self.address}" />'


@dataclass(slots=True)
class IndividualAddressResponse(APCI):
    """
    IndividualAddressResponse service.

    There is no payload, since the Telegram's source address is used as a
    response address.
    """

    CODE: ClassVar = APCIService.INDIVIDUAL_ADDRESS_RESPONSE

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 1

    @classmethod
    def from_knx(cls, raw: bytes) -> IndividualAddressResponse:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 2:
            raise ConversionError(
                f"Invalid length for A_IndividualAddress_Response in CEMI: {raw.hex()}"
            )
        return cls()

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        return encode_cmd_and_payload(self.CODE)

    def __str__(self) -> str:
        """Return object as readable string."""
        return "<IndividualAddressResponse />"


@dataclass(slots=True)
class IndividualAddressRead(APCIBroadcastRequest[IndividualAddressResponse]):
    """IndividualAddressRead service."""

    CODE: ClassVar = APCIService.INDIVIDUAL_ADDRESS_READ

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 1

    @classmethod
    def from_knx(cls, raw: bytes) -> IndividualAddressRead:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 2:
            raise ConversionError(
                f"Invalid length for A_IndividualAddress_Read in CEMI: {raw.hex()}"
            )
        return cls()

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        return encode_cmd_and_payload(self.CODE)

    def __str__(self) -> str:
        """Return object as readable string."""
        return "<IndividualAddressRead />"


@dataclass(slots=True)
class ADCResponse(APCI):
    """
    ADCResponse service.

    Payload contains the channel, number of samples and value.
    """

    CODE: ClassVar = APCIService.ADC_RESPONSE

    channel: int
    count: int = 1
    value: int = 0

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 4

    @classmethod
    def from_knx(cls, raw: bytes) -> ADCResponse:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 5:
            raise ConversionError(
                f"Invalid length for A_ADC_Response in CEMI: {raw.hex()}"
            )
        channel, count, value = struct.unpack("!BBH", raw[1:])

        return cls(
            channel=channel & DPTBinary.APCI_BITMASK,
            count=count,
            value=value,
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        payload = struct.pack("!BBH", self.channel, self.count, self.value)

        return encode_cmd_and_payload(
            self.CODE, encoded_payload=payload[0], appended_payload=payload[1:]
        )

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<ADCResponse channel="{self.channel}" count="{self.count}" value="{self.value}" />'


@dataclass(slots=True)
class ADCRead(APCIRequest[ADCResponse]):
    """
    ADCRead service.

    Payload contains the channel and number of samples to take.
    """

    CODE: ClassVar = APCIService.ADC_READ

    channel: int
    count: int = 1

    def is_response(self, payload: APCI | None) -> bool:
        """
        Return whether `payload` is the response to this request.

        It reads the same channel - KNX v02.01.01 - Application Layer 03.03.07 -
        §3.5.2.
        """
        return isinstance(payload, ADCResponse) and payload.channel == self.channel

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 2

    @classmethod
    def from_knx(cls, raw: bytes) -> ADCRead:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 3:
            raise ConversionError(f"Invalid length for A_ADC_Read in CEMI: {raw.hex()}")
        channel, count = struct.unpack("!BB", raw[1:])

        return cls(
            channel=channel & DPTBinary.APCI_BITMASK,
            count=count,
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        payload = struct.pack("!BB", self.channel, self.count)

        return encode_cmd_and_payload(
            self.CODE, encoded_payload=payload[0], appended_payload=payload[1:]
        )

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<ADCRead channel="{self.channel}" count="{self.count}" />'


def _pack_function_property_ext_header(
    interface_object_type: int, object_instance: int, property_id: int
) -> bytes:
    """
    Serialize the A_FunctionPropertyExt* ASDU header.

    16 bit interface_object_type, then a 12 bit object_instance
    followed by a 12 bit property_id, packed into 3 bytes. See KNX
    v02.01.01 - Application Layer 03.03.07 - §3.4.8.2.
    """
    if not 0 <= interface_object_type <= 0xFFFF:
        raise ConversionError("Interface object type out of range.")
    if not 0 <= object_instance <= 0xFFF:
        raise ConversionError("Object instance out of range.")
    if not 0 <= property_id <= 0xFFF:
        raise ConversionError("Property ID out of range.")
    return struct.pack(
        "!HBBB",
        interface_object_type,
        object_instance >> 4,
        ((object_instance & 0xF) << 4) | (property_id >> 8),
        property_id & 0xFF,
    )


def _unpack_function_property_ext_header(raw: bytes) -> tuple[int, int, int]:
    """
    Parse the A_FunctionPropertyExt* ASDU header.

    `raw` shall be the complete APDU (raw[2:4] is the 16 bit
    interface_object_type, raw[4:7] packs the 12 bit object_instance and
    12 bit property_id with no reserved bits). See KNX v02.01.01 -
    Application Layer 03.03.07 - §3.4.8.
    """
    interface_object_type = (raw[2] << 8) | raw[3]
    object_instance = (raw[4] << 4) | (raw[5] >> 4)
    property_id = ((raw[5] & 0x0F) << 8) | raw[6]
    return interface_object_type, object_instance, property_id


@dataclass(slots=True)
class FunctionPropertyExtCommand(APCI):
    """
    FunctionPropertyExtCommand service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.4.8.1
    A_FunctionPropertyExtCommand.

    Payload contains a 16 bit Interface Object Type, a 12 bit Object
    Instance, a 12 bit Property ID, and function-specific input data of
    variable length.
    """

    CODE: ClassVar = APCIService.FUNCTION_PROPERTY_EXT_COMMAND

    interface_object_type: int
    object_instance: int
    property_id: int
    data: bytes = b""

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 6 + len(self.data)

    @classmethod
    def from_knx(cls, raw: bytes) -> FunctionPropertyExtCommand:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 7:
            raise ConversionError(
                f"Invalid length for A_FunctionPropertyExtCommand in CEMI: {raw.hex()}"
            )
        interface_object_type, object_instance, property_id = (
            _unpack_function_property_ext_header(raw)
        )

        return cls(
            interface_object_type=interface_object_type,
            object_instance=object_instance,
            property_id=property_id,
            data=raw[7:],
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        header = _pack_function_property_ext_header(
            self.interface_object_type, self.object_instance, self.property_id
        )

        return encode_cmd_and_payload(self.CODE, appended_payload=header + self.data)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            "<FunctionPropertyExtCommand "
            f'interface_object_type="{self.interface_object_type}" '
            f'object_instance="{self.object_instance}" '
            f'property_id="{self.property_id}" '
            f'data="{self.data.hex()}" />'
        )


@dataclass(slots=True)
class FunctionPropertyExtStateResponse(APCI):
    """
    FunctionPropertyExtStateResponse service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.4.8.2
    A_FunctionPropertyExtState_Response.

    Same header as FunctionPropertyExtStateRead (16 bit
    Interface Object Type, 12 bit Object Instance, 12 bit Property ID),
    followed by a 1 byte return_code and function-specific output data
    of variable length.

    The return_code is always present. A negative response as defined in
    §3.4.8.3 of the same document (Property not present, not accessible
    or not of Property Datatype PDT_FUNCTION or PDT_CONTROL) carries the
    appropriate generic negative Return Code and no data.

    The function result is defined in a function-specific way, so any
    1 byte value is a valid return_code. Values of the unified Return
    Code schema are represented as `ReturnCode`, function-specific
    values (e.g. from the specific ranges 20h-5Fh and A0h-DFh, or from
    existing functions not compatible with the schema - see NOTE 12)
    as `int`.
    """

    CODE: ClassVar = APCIService.FUNCTION_PROPERTY_EXT_STATE_RESPONSE

    interface_object_type: int
    object_instance: int
    property_id: int
    return_code: ReturnCode | int
    data: bytes = b""

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 7 + len(self.data)

    @classmethod
    def from_knx(cls, raw: bytes) -> FunctionPropertyExtStateResponse:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 8:
            raise ConversionError(
                f"Invalid length for A_FunctionPropertyExtState_Response in CEMI: {raw.hex()}"
            )
        interface_object_type, object_instance, property_id = (
            _unpack_function_property_ext_header(raw)
        )
        return_code: ReturnCode | int
        try:
            return_code = ReturnCode(raw[7])
        except ValueError:
            # function-specific return code
            return_code = raw[7]

        return cls(
            interface_object_type=interface_object_type,
            object_instance=object_instance,
            property_id=property_id,
            return_code=return_code,
            data=raw[8:],
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        header = _pack_function_property_ext_header(
            self.interface_object_type, self.object_instance, self.property_id
        )
        return_code = (
            self.return_code.value
            if isinstance(self.return_code, ReturnCode)
            else self.return_code
        )
        if not 0 <= return_code <= 0xFF:
            raise ConversionError(f"Return code out of range: {return_code}")

        return encode_cmd_and_payload(
            self.CODE,
            appended_payload=header + bytes([return_code]) + self.data,
        )

    def __str__(self) -> str:
        """Return object as readable string."""
        return_code = (
            self.return_code.name
            if isinstance(self.return_code, ReturnCode)
            else f"0x{self.return_code:02X}"
        )
        return (
            "<FunctionPropertyExtStateResponse "
            f'interface_object_type="{self.interface_object_type}" '
            f'object_instance="{self.object_instance}" '
            f'property_id="{self.property_id}" '
            f'return_code="{return_code}" '
            f'data="{self.data.hex()}" />'
        )


@dataclass(slots=True)
class FunctionPropertyExtStateRead(APCIRequest[FunctionPropertyExtStateResponse]):
    """
    FunctionPropertyExtStateRead service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.4.8.2
    A_FunctionPropertyExtState_Read.

    Payload contains a 16 bit Interface Object Type, a 12 bit Object
    Instance, a 12 bit Property ID, and function-specific input data of
    variable length.
    """

    CODE: ClassVar = APCIService.FUNCTION_PROPERTY_EXT_STATE_READ

    interface_object_type: int
    object_instance: int
    property_id: int
    data: bytes = b""

    def is_response(self, payload: APCI | None) -> bool:
        """
        Return whether `payload` is the response to this request.

        It names the same Interface Object and Property - KNX v02.01.01 -
        Application Layer 03.03.07 - §3.4.8.2.
        """
        return (
            isinstance(payload, FunctionPropertyExtStateResponse)
            and payload.interface_object_type == self.interface_object_type
            and payload.object_instance == self.object_instance
            and payload.property_id == self.property_id
        )

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 6 + len(self.data)

    @classmethod
    def from_knx(cls, raw: bytes) -> FunctionPropertyExtStateRead:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 7:
            raise ConversionError(
                f"Invalid length for A_FunctionPropertyExtState_Read in CEMI: {raw.hex()}"
            )
        interface_object_type, object_instance, property_id = (
            _unpack_function_property_ext_header(raw)
        )

        return cls(
            interface_object_type=interface_object_type,
            object_instance=object_instance,
            property_id=property_id,
            data=raw[7:],
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        header = _pack_function_property_ext_header(
            self.interface_object_type, self.object_instance, self.property_id
        )

        return encode_cmd_and_payload(self.CODE, appended_payload=header + self.data)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            "<FunctionPropertyExtStateRead "
            f'interface_object_type="{self.interface_object_type}" '
            f'object_instance="{self.object_instance}" '
            f'property_id="{self.property_id}" '
            f'data="{self.data.hex()}" />'
        )


def _pack_system_network_parameter_header(object_type: int, property_id: int) -> bytes:
    """
    Serialize the A_SystemNetworkParameter_Read/Response ASDU header.

    16 bit object_type, then a 12 bit property_id followed by 4 reserved
    bits (always emitted as 0). See KNX v02.01.01 - Application Layer
    03.03.07 - §3.3.8.
    """
    if not 0 <= object_type <= 0xFFFF:
        raise ConversionError("Object type out of range.")
    if not 0 <= property_id <= 0xFFF:
        raise ConversionError("Property ID out of range.")
    return struct.pack("!HH", object_type, property_id << 4)


def _unpack_system_network_parameter_header(raw: bytes) -> tuple[int, int]:
    """
    Parse the A_SystemNetworkParameter_Read/Response ASDU header.

    `raw` shall be the complete APDU (raw[2:4] is the 16 bit object_type,
    raw[4] and the upper nibble of raw[5] form the 12 bit property_id, the
    lower nibble of raw[5] is reserved and discarded). See KNX v02.01.01 -
    Application Layer 03.03.07 - §3.3.8.
    """
    object_type = (raw[2] << 8) | raw[3]
    property_id = (raw[4] << 4) | (raw[5] >> 4)
    return object_type, property_id


@dataclass(slots=True)
class SystemNetworkParameterResponse(APCI):
    """
    SystemNetworkParameterResponse service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.3.8
    A_SystemNetworkParameter_Response.

    Same header as SystemNetworkParameterRead (16 bit object_type, 12 bit
    property_id, 4 reserved bits). Beyond that, the PDU has two
    variable-length fields, test_info and test_result, with no length
    indicator on the wire separating them - the boundary is only known if
    the original request's test_info length is known. Since APCI parsing
    here is stateless, both are kept together as `test_info_and_result`
    instead of guessing a split.
    """

    CODE: ClassVar = APCIService.SYSTEM_NETWORK_PARAMETER_RESPONSE

    object_type: int
    property_id: int
    test_info_and_result: bytes = b""

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 5 + len(self.test_info_and_result)

    @classmethod
    def from_knx(cls, raw: bytes) -> SystemNetworkParameterResponse:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 6:
            raise ConversionError(
                f"Invalid length for A_SystemNetworkParameter_Response in CEMI: {raw.hex()}"
            )
        object_type, property_id = _unpack_system_network_parameter_header(raw)

        return cls(
            object_type=object_type,
            property_id=property_id,
            test_info_and_result=raw[6:],
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        payload = _pack_system_network_parameter_header(
            self.object_type, self.property_id
        )

        return encode_cmd_and_payload(
            self.CODE, appended_payload=payload + self.test_info_and_result
        )

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            f'<SystemNetworkParameterResponse object_type="{self.object_type}" '
            f'property_id="{self.property_id}" '
            f'test_info_and_result="{self.test_info_and_result.hex()}" />'
        )


@dataclass(slots=True)
class SystemNetworkParameterRead(APCIBroadcastRequest[SystemNetworkParameterResponse]):
    """
    SystemNetworkParameterRead service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.3.8
    A_SystemNetworkParameter_Read.

    APCI 0x1C8 falls within the same 4 bit service nibble (0b0111) that is
    otherwise used for A_ADC_Response, but is a distinct, dedicated service.
    Payload contains a 16 bit interface object type, a 12 bit Property ID
    and a PID-specific, variable-length test_info used eg. by ETS to
    discover devices and system parameters via broadcast.
    """

    CODE: ClassVar = APCIService.SYSTEM_NETWORK_PARAMETER_READ

    object_type: int
    property_id: int
    test_info: bytes = b""

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 5 + len(self.test_info)

    @classmethod
    def from_knx(cls, raw: bytes) -> SystemNetworkParameterRead:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 6:
            raise ConversionError(
                f"Invalid length for A_SystemNetworkParameter_Read in CEMI: {raw.hex()}"
            )
        object_type, property_id = _unpack_system_network_parameter_header(raw)

        return cls(
            object_type=object_type,
            property_id=property_id,
            test_info=raw[6:],
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        payload = _pack_system_network_parameter_header(
            self.object_type, self.property_id
        )

        return encode_cmd_and_payload(
            self.CODE, appended_payload=payload + self.test_info
        )

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            f'<SystemNetworkParameterRead object_type="{self.object_type}" '
            f'property_id="{self.property_id}" test_info="{self.test_info.hex()}" />'
        )


@dataclass(slots=True)
class SystemNetworkParameterWrite(APCI):
    """
    SystemNetworkParameterWrite service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.3.9
    A_SystemNetworkParameter_Write.

    Same header as SystemNetworkParameterRead/Response (16 bit object_type,
    12 bit property_id, 4 reserved bits), followed by a PID-specific,
    variable-length value to write.
    """

    CODE: ClassVar = APCIService.SYSTEM_NETWORK_PARAMETER_WRITE

    object_type: int
    property_id: int
    value: bytes = b""

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 5 + len(self.value)

    @classmethod
    def from_knx(cls, raw: bytes) -> SystemNetworkParameterWrite:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 6:
            raise ConversionError(
                f"Invalid length for A_SystemNetworkParameter_Write in CEMI: {raw.hex()}"
            )
        object_type, property_id = _unpack_system_network_parameter_header(raw)

        return cls(
            object_type=object_type,
            property_id=property_id,
            value=raw[6:],
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        payload = _pack_system_network_parameter_header(
            self.object_type, self.property_id
        )

        return encode_cmd_and_payload(self.CODE, appended_payload=payload + self.value)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            f'<SystemNetworkParameterWrite object_type="{self.object_type}" '
            f'property_id="{self.property_id}" value="{self.value.hex()}" />'
        )


@dataclass(slots=True)
class PropertyExtValueWriteConRes(APCI):
    """
    PropertyExtValueWriteConRes service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.4.5.2
    A_PropertyExtValue_WriteConRes (defined alongside
    A_PropertyExtValue_WriteCon-service).

    Same payload as PropertyExtValueRead: a 16 bit Interface Object
    Type, a 12 bit Object Instance, a 12 bit Property ID, a 1 byte
    Number of Elements and a 2 byte Start Index, followed by a 1 byte
    return_code.
    """

    CODE: ClassVar = APCIService.PROPERTY_EXT_VALUE_WRITE_CON_RES

    interface_object_type: int
    object_instance: int
    property_id: int
    return_code: ReturnCode
    nr_of_elem: int = 1
    start_index: int = 0

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 10

    @classmethod
    def from_knx(cls, raw: bytes) -> PropertyExtValueWriteConRes:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 11:
            raise ConversionError(
                f"Invalid length for A_PropertyExtValue_WriteConRes in CEMI: {raw.hex()}"
            )
        interface_object_type, object_instance, property_id = (
            _unpack_function_property_ext_header(raw)
        )
        nr_of_elem, start_index = struct.unpack("!BH", raw[7:10])
        try:
            return_code = ReturnCode(raw[10])
        except ValueError:
            raise ConversionError(
                f"Invalid return code for A_PropertyExtValue_WriteConRes in CEMI: {raw.hex()}"
            ) from None

        return cls(
            interface_object_type=interface_object_type,
            object_instance=object_instance,
            property_id=property_id,
            return_code=return_code,
            nr_of_elem=nr_of_elem,
            start_index=start_index,
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        header = _pack_function_property_ext_header(
            self.interface_object_type, self.object_instance, self.property_id
        )
        if not 0 <= self.nr_of_elem <= 0xFF:
            raise ConversionError("Number of elements out of range.")
        if not 0 <= self.start_index <= 0xFFFF:
            raise ConversionError("Start index out of range.")
        payload = (
            header
            + struct.pack("!BH", self.nr_of_elem, self.start_index)
            + bytes([self.return_code.value])
        )

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            "<PropertyExtValueWriteConRes "
            f'interface_object_type="{self.interface_object_type}" '
            f'object_instance="{self.object_instance}" '
            f'property_id="{self.property_id}" '
            f'nr_of_elem="{self.nr_of_elem}" '
            f'start_index="{self.start_index}" '
            f'return_code="{self.return_code.name}" />'
        )


@dataclass(slots=True)
class PropertyExtValueWriteCon(APCIRequest[PropertyExtValueWriteConRes]):
    """
    PropertyExtValueWriteCon service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.4.5.2
    A_PropertyExtValue_WriteCon-service.

    Same payload as PropertyExtValueResponse: a 16 bit Interface Object
    Type, a 12 bit Object Instance, a 12 bit Property ID, a 1 byte
    Number of Elements, a 2 byte Start Index and variable-length data.
    """

    CODE: ClassVar = APCIService.PROPERTY_EXT_VALUE_WRITE_CON

    interface_object_type: int
    object_instance: int
    property_id: int
    nr_of_elem: int = 1
    start_index: int = 0
    data: bytes = b""

    def is_response(self, payload: APCI | None) -> bool:
        """
        Return whether `payload` is the response to this request.

        It names the same Interface Object, Property and start index - KNX
        v02.01.01 - Application Layer 03.03.07 - §3.4.5.2.
        """
        return (
            isinstance(payload, PropertyExtValueWriteConRes)
            and payload.interface_object_type == self.interface_object_type
            and payload.object_instance == self.object_instance
            and payload.property_id == self.property_id
            and payload.start_index == self.start_index
        )

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 9 + len(self.data)

    @classmethod
    def from_knx(cls, raw: bytes) -> PropertyExtValueWriteCon:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 10:
            raise ConversionError(
                f"Invalid length for A_PropertyExtValue_WriteCon in CEMI: {raw.hex()}"
            )
        interface_object_type, object_instance, property_id = (
            _unpack_function_property_ext_header(raw)
        )
        nr_of_elem, start_index = struct.unpack("!BH", raw[7:10])

        return cls(
            interface_object_type=interface_object_type,
            object_instance=object_instance,
            property_id=property_id,
            nr_of_elem=nr_of_elem,
            start_index=start_index,
            data=raw[10:],
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        header = _pack_function_property_ext_header(
            self.interface_object_type, self.object_instance, self.property_id
        )
        if not 0 <= self.nr_of_elem <= 0xFF:
            raise ConversionError("Number of elements out of range.")
        if not 0 <= self.start_index <= 0xFFFF:
            raise ConversionError("Start index out of range.")
        payload = (
            header + struct.pack("!BH", self.nr_of_elem, self.start_index) + self.data
        )

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            "<PropertyExtValueWriteCon "
            f'interface_object_type="{self.interface_object_type}" '
            f'object_instance="{self.object_instance}" '
            f'property_id="{self.property_id}" '
            f'nr_of_elem="{self.nr_of_elem}" '
            f'start_index="{self.start_index}" '
            f'data="{self.data.hex()}" />'
        )


@dataclass(slots=True)
class PropertyExtValueWriteUnCon(APCI):
    """
    PropertyExtValueWriteUnCon service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.4.5.3
    A_PropertyExtValue_WriteUnCon-service.

    Same payload as PropertyExtValueWriteCon (and PropertyExtValueResponse):
    a 16 bit Interface Object Type, a 12 bit Object Instance, a 12 bit
    Property ID, a 1 byte Number of Elements, a 2 byte Start Index and
    variable-length data. Unconfirmed - not followed by a response.
    """

    CODE: ClassVar = APCIService.PROPERTY_EXT_VALUE_WRITE_UNCON

    interface_object_type: int
    object_instance: int
    property_id: int
    nr_of_elem: int = 1
    start_index: int = 0
    data: bytes = b""

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 9 + len(self.data)

    @classmethod
    def from_knx(cls, raw: bytes) -> PropertyExtValueWriteUnCon:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 10:
            raise ConversionError(
                f"Invalid length for A_PropertyExtValue_WriteUnCon in CEMI: {raw.hex()}"
            )
        interface_object_type, object_instance, property_id = (
            _unpack_function_property_ext_header(raw)
        )
        nr_of_elem, start_index = struct.unpack("!BH", raw[7:10])

        return cls(
            interface_object_type=interface_object_type,
            object_instance=object_instance,
            property_id=property_id,
            nr_of_elem=nr_of_elem,
            start_index=start_index,
            data=raw[10:],
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        header = _pack_function_property_ext_header(
            self.interface_object_type, self.object_instance, self.property_id
        )
        if not 0 <= self.nr_of_elem <= 0xFF:
            raise ConversionError("Number of elements out of range.")
        if not 0 <= self.start_index <= 0xFFFF:
            raise ConversionError("Start index out of range.")
        payload = (
            header + struct.pack("!BH", self.nr_of_elem, self.start_index) + self.data
        )

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            "<PropertyExtValueWriteUnCon "
            f'interface_object_type="{self.interface_object_type}" '
            f'object_instance="{self.object_instance}" '
            f'property_id="{self.property_id}" '
            f'nr_of_elem="{self.nr_of_elem}" '
            f'start_index="{self.start_index}" '
            f'data="{self.data.hex()}" />'
        )


@dataclass(slots=True)
class PropertyExtValueInfoReport(APCI):
    """
    PropertyExtValueInfoReport service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.4.5.4
    A_PropertyExtValue_InfoReport-service.

    Same payload as PropertyExtValueResponse/WriteCon/WriteUnCon: a 16
    bit Interface Object Type, a 12 bit Object Instance, a 12 bit
    Property ID, a 1 byte Number of Elements, a 2 byte Start Index and
    variable-length data. Unconfirmed - not followed by a response.
    """

    CODE: ClassVar = APCIService.PROPERTY_EXT_VALUE_INFO_REPORT

    interface_object_type: int
    object_instance: int
    property_id: int
    nr_of_elem: int = 1
    start_index: int = 0
    data: bytes = b""

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 9 + len(self.data)

    @classmethod
    def from_knx(cls, raw: bytes) -> PropertyExtValueInfoReport:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 10:
            raise ConversionError(
                f"Invalid length for A_PropertyExtValue_InfoReport in CEMI: {raw.hex()}"
            )
        interface_object_type, object_instance, property_id = (
            _unpack_function_property_ext_header(raw)
        )
        nr_of_elem, start_index = struct.unpack("!BH", raw[7:10])

        return cls(
            interface_object_type=interface_object_type,
            object_instance=object_instance,
            property_id=property_id,
            nr_of_elem=nr_of_elem,
            start_index=start_index,
            data=raw[10:],
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        header = _pack_function_property_ext_header(
            self.interface_object_type, self.object_instance, self.property_id
        )
        if not 0 <= self.nr_of_elem <= 0xFF:
            raise ConversionError("Number of elements out of range.")
        if not 0 <= self.start_index <= 0xFFFF:
            raise ConversionError("Start index out of range.")
        payload = (
            header + struct.pack("!BH", self.nr_of_elem, self.start_index) + self.data
        )

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            "<PropertyExtValueInfoReport "
            f'interface_object_type="{self.interface_object_type}" '
            f'object_instance="{self.object_instance}" '
            f'property_id="{self.property_id}" '
            f'nr_of_elem="{self.nr_of_elem}" '
            f'start_index="{self.start_index}" '
            f'data="{self.data.hex()}" />'
        )


@dataclass(slots=True)
class PropertyExtValueResponse(APCI):
    """
    PropertyExtValueResponse service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.4.5.1
    A_PropertyExtValue_Response (defined alongside A_PropertyExtValue_Read).

    Payload contains a 16 bit Interface Object Type, a 12 bit Object
    Instance, a 12 bit Property ID, a 1 byte Number of Elements, a 2
    byte Start Index and variable-length data.
    """

    CODE: ClassVar = APCIService.PROPERTY_EXT_VALUE_RESPONSE

    interface_object_type: int
    object_instance: int
    property_id: int
    nr_of_elem: int = 1
    start_index: int = 0
    data: bytes = b""

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 9 + len(self.data)

    @classmethod
    def from_knx(cls, raw: bytes) -> PropertyExtValueResponse:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 10:
            raise ConversionError(
                f"Invalid length for A_PropertyExtValue_Response in CEMI: {raw.hex()}"
            )
        interface_object_type, object_instance, property_id = (
            _unpack_function_property_ext_header(raw)
        )
        nr_of_elem, start_index = struct.unpack("!BH", raw[7:10])

        return cls(
            interface_object_type=interface_object_type,
            object_instance=object_instance,
            property_id=property_id,
            nr_of_elem=nr_of_elem,
            start_index=start_index,
            data=raw[10:],
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        header = _pack_function_property_ext_header(
            self.interface_object_type, self.object_instance, self.property_id
        )
        if not 0 <= self.nr_of_elem <= 0xFF:
            raise ConversionError("Number of elements out of range.")
        if not 0 <= self.start_index <= 0xFFFF:
            raise ConversionError("Start index out of range.")
        payload = (
            header + struct.pack("!BH", self.nr_of_elem, self.start_index) + self.data
        )

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            "<PropertyExtValueResponse "
            f'interface_object_type="{self.interface_object_type}" '
            f'object_instance="{self.object_instance}" '
            f'property_id="{self.property_id}" '
            f'nr_of_elem="{self.nr_of_elem}" '
            f'start_index="{self.start_index}" '
            f'data="{self.data.hex()}" />'
        )


@dataclass(slots=True)
class PropertyExtValueRead(APCIRequest[PropertyExtValueResponse]):
    """
    PropertyExtValueRead service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.4.5.1
    A_PropertyExtValue_Read.

    Payload contains a 16 bit Interface Object Type, a 12 bit Object
    Instance, a 12 bit Property ID, a 1 byte Number of Elements and a
    2 byte Start Index.
    """

    CODE: ClassVar = APCIService.PROPERTY_EXT_VALUE_READ

    interface_object_type: int
    object_instance: int
    property_id: int
    nr_of_elem: int = 1
    start_index: int = 0

    def is_response(self, payload: APCI | None) -> bool:
        """
        Return whether `payload` is the response to this request.

        It names the same Interface Object, Property and start index - KNX
        v02.01.01 - Application Layer 03.03.07 - §3.4.5.1.
        """
        return (
            isinstance(payload, PropertyExtValueResponse)
            and payload.interface_object_type == self.interface_object_type
            and payload.object_instance == self.object_instance
            and payload.property_id == self.property_id
            and payload.start_index == self.start_index
        )

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 9

    @classmethod
    def from_knx(cls, raw: bytes) -> PropertyExtValueRead:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 10:
            raise ConversionError(
                f"Invalid length for A_PropertyExtValue_Read in CEMI: {raw.hex()}"
            )
        interface_object_type, object_instance, property_id = (
            _unpack_function_property_ext_header(raw)
        )
        nr_of_elem, start_index = struct.unpack("!BH", raw[7:10])

        return cls(
            interface_object_type=interface_object_type,
            object_instance=object_instance,
            property_id=property_id,
            nr_of_elem=nr_of_elem,
            start_index=start_index,
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        header = _pack_function_property_ext_header(
            self.interface_object_type, self.object_instance, self.property_id
        )
        if not 0 <= self.nr_of_elem <= 0xFF:
            raise ConversionError("Number of elements out of range.")
        if not 0 <= self.start_index <= 0xFFFF:
            raise ConversionError("Start index out of range.")
        payload = header + struct.pack("!BH", self.nr_of_elem, self.start_index)

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            "<PropertyExtValueRead "
            f'interface_object_type="{self.interface_object_type}" '
            f'object_instance="{self.object_instance}" '
            f'property_id="{self.property_id}" '
            f'nr_of_elem="{self.nr_of_elem}" '
            f'start_index="{self.start_index}" />'
        )


@dataclass(slots=True)
class PropertyExtDescriptionResponse(APCI):
    """
    PropertyExtDescriptionResponse service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.4.3.2
    A_PropertyExtDescription_Response (defined alongside
    A_PropertyExtDescription_Read-service).

    Same header as A_PropertyExtDescription_Read (16 bit Interface
    Object Type, 12 bit Object Instance, 12 bit Property ID, 4 bit
    Property Description Type, 12 bit Property Index), followed by a
    2 byte DPT main number, a 2 byte DPT sub number, a 1 bit writable
    flag, a reserved bit (always 0), a 6 bit PDT, a 2 byte Max Number
    of Elements, a 4 bit read level and a 4 bit write level.
    """

    CODE: ClassVar = APCIService.PROPERTY_EXT_DESCRIPTION_RESPONSE

    interface_object_type: int
    object_instance: int
    property_id: int
    description_type: int = 0
    property_index: int = 0
    dpt_main: int = 0
    dpt_sub: int = 0
    writable: bool = False
    pdt: int = 0
    max_nr_of_elem: int = 0
    read_level: int = 0
    write_level: int = 0

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 16

    @classmethod
    def from_knx(cls, raw: bytes) -> PropertyExtDescriptionResponse:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 17:
            raise ConversionError(
                f"Invalid length for A_PropertyExtDescription_Response in CEMI: {raw.hex()}"
            )
        interface_object_type, object_instance, property_id = (
            _unpack_function_property_ext_header(raw)
        )
        description_type = raw[7] >> 4
        property_index = ((raw[7] & 0x0F) << 8) | raw[8]
        dpt_main, dpt_sub, writable_pdt, max_nr_of_elem, level = struct.unpack(
            "!HHBHB", raw[9:17]
        )

        return cls(
            interface_object_type=interface_object_type,
            object_instance=object_instance,
            property_id=property_id,
            description_type=description_type,
            property_index=property_index,
            dpt_main=dpt_main,
            dpt_sub=dpt_sub,
            writable=bool(writable_pdt & 0x80),
            pdt=writable_pdt & 0x3F,
            max_nr_of_elem=max_nr_of_elem,
            read_level=level >> 4,
            write_level=level & 0x0F,
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        header = _pack_function_property_ext_header(
            self.interface_object_type, self.object_instance, self.property_id
        )
        if not 0 <= self.description_type <= 0xF:
            raise ConversionError("Property description type out of range.")
        if not 0 <= self.property_index <= 0xFFF:
            raise ConversionError("Property index out of range.")
        if not 0 <= self.dpt_main <= 0xFFFF:
            raise ConversionError("DPT main number out of range.")
        if not 0 <= self.dpt_sub <= 0xFFFF:
            raise ConversionError("DPT sub number out of range.")
        if not 0 <= self.pdt <= 0x3F:
            raise ConversionError("PDT out of range.")
        if not 0 <= self.max_nr_of_elem <= 0xFFFF:
            raise ConversionError("Max number of elements out of range.")
        if not 0 <= self.read_level <= 0xF:
            raise ConversionError("Read level out of range.")
        if not 0 <= self.write_level <= 0xF:
            raise ConversionError("Write level out of range.")

        payload = (
            header
            + struct.pack(
                "!BB",
                (self.description_type << 4) | (self.property_index >> 8),
                self.property_index & 0xFF,
            )
            + struct.pack(
                "!HHBHB",
                self.dpt_main,
                self.dpt_sub,
                (0x80 if self.writable else 0x00) | self.pdt,
                self.max_nr_of_elem,
                (self.read_level << 4) | self.write_level,
            )
        )

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            "<PropertyExtDescriptionResponse "
            f'interface_object_type="{self.interface_object_type}" '
            f'object_instance="{self.object_instance}" '
            f'property_id="{self.property_id}" '
            f'description_type="{self.description_type}" '
            f'property_index="{self.property_index}" '
            f'dpt_main="{self.dpt_main}" '
            f'dpt_sub="{self.dpt_sub}" '
            f'writable="{self.writable}" '
            f'pdt="{self.pdt}" '
            f'max_nr_of_elem="{self.max_nr_of_elem}" '
            f'read_level="{self.read_level}" '
            f'write_level="{self.write_level}" />'
        )


@dataclass(slots=True)
class PropertyExtDescriptionRead(APCIRequest[PropertyExtDescriptionResponse]):
    """
    PropertyExtDescriptionRead service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.4.3.2
    A_PropertyExtDescription_Read-service.

    Same header as A_PropertyExtValue_* (16 bit Interface Object Type,
    12 bit Object Instance, 12 bit Property ID), followed by a 4 bit
    Property Description Type and a 12 bit Property Index.
    """

    CODE: ClassVar = APCIService.PROPERTY_EXT_DESCRIPTION_READ

    interface_object_type: int
    object_instance: int
    property_id: int
    description_type: int = 0
    property_index: int = 0

    def is_response(self, payload: APCI | None) -> bool:
        """
        Return whether `payload` is the response to this request.

        It names the same Interface Object, and the same Property ID, or the
        same Property index when the request's Property ID is 0 - KNX v02.01.01 -
        Application Layer 03.03.07 - §3.4.3.2.
        """
        return (
            isinstance(payload, PropertyExtDescriptionResponse)
            and payload.interface_object_type == self.interface_object_type
            and payload.object_instance == self.object_instance
            and (
                payload.property_id == self.property_id
                if self.property_id
                else payload.property_index == self.property_index
            )
        )

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 8

    @classmethod
    def from_knx(cls, raw: bytes) -> PropertyExtDescriptionRead:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 9:
            raise ConversionError(
                f"Invalid length for A_PropertyExtDescription_Read in CEMI: {raw.hex()}"
            )
        interface_object_type, object_instance, property_id = (
            _unpack_function_property_ext_header(raw)
        )
        description_type = raw[7] >> 4
        property_index = ((raw[7] & 0x0F) << 8) | raw[8]

        return cls(
            interface_object_type=interface_object_type,
            object_instance=object_instance,
            property_id=property_id,
            description_type=description_type,
            property_index=property_index,
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        header = _pack_function_property_ext_header(
            self.interface_object_type, self.object_instance, self.property_id
        )
        if not 0 <= self.description_type <= 0xF:
            raise ConversionError("Property description type out of range.")
        if not 0 <= self.property_index <= 0xFFF:
            raise ConversionError("Property index out of range.")
        payload = header + struct.pack(
            "!BB",
            (self.description_type << 4) | (self.property_index >> 8),
            self.property_index & 0xFF,
        )

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            "<PropertyExtDescriptionRead "
            f'interface_object_type="{self.interface_object_type}" '
            f'object_instance="{self.object_instance}" '
            f'property_id="{self.property_id}" '
            f'description_type="{self.description_type}" '
            f'property_index="{self.property_index}" />'
        )


@dataclass(slots=True)
class MemoryExtendedWriteResponse(APCI):
    """
    MemoryExtendedWriteResponse service.

    Payload indicates return code, address (16 MiB) and confirmation data.
    """

    CODE: ClassVar = APCIService.MEMORY_EXTENDED_WRITE_RESPONSE

    return_code: int
    address: int
    confirmation_data: bytes = b""

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 5 + len(self.confirmation_data)

    @classmethod
    def from_knx(cls, raw: bytes) -> MemoryExtendedWriteResponse:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 6:
            raise ConversionError(
                f"Invalid length for A_MemoryExtended_Write_Response in CEMI: {raw.hex()}"
            )
        return_code = raw[2]
        address = int.from_bytes(raw[3:6], "big")
        confirmation_data = raw[6:]

        return cls(
            return_code=return_code,
            address=address,
            confirmation_data=confirmation_data,
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.address <= 0xFFFFFF:
            raise ConversionError("Address out of range.")
        if not 0 <= self.return_code <= 255:
            raise ConversionError("Return code out of range.")

        size = len(self.confirmation_data)
        payload = struct.pack(
            f"!BI{size}s", self.return_code, self.address, self.confirmation_data
        )
        # suppress first byte of address
        payload = payload[:1] + payload[2:]

        return encode_cmd_and_payload(self.CODE, 0, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<MemoryExtendedWriteResponse return_code="{self.return_code}" address="{hex(self.address)}" confirmation_data="{self.confirmation_data.hex()}" />'


@dataclass(slots=True)
class MemoryExtendedWrite(APCIRequest[MemoryExtendedWriteResponse]):
    """
    MemoryExtendedWrite service.

    Payload indicates address (16 MiB), count (1-255 bytes) and data.
    """

    CODE: ClassVar = APCIService.MEMORY_EXTENDED_WRITE

    address: int
    data: bytes
    count: int = None  # type: ignore[assignment]

    def is_response(self, payload: APCI | None) -> bool:
        """
        Return whether `payload` is the response to this request.

        It names the same address - KNX v02.01.01 - Application Layer 03.03.07 -
        §3.4.9.2.
        """
        return (
            isinstance(payload, MemoryExtendedWriteResponse)
            and payload.address == self.address
        )

    def __post_init__(self) -> None:
        """Post-initialization steps."""
        if self.count is None:
            self.count = len(self.data)  # type: ignore[unreachable]

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 5 + len(self.data)

    @classmethod
    def from_knx(cls, raw: bytes) -> MemoryExtendedWrite:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 6:
            raise ConversionError(
                f"Invalid length for A_MemoryExtended_Write in CEMI: {raw.hex()}"
            )
        count = raw[2]
        address = int.from_bytes(raw[3:6], "big")
        data = raw[6:]

        return cls(
            count=count,
            address=address,
            data=data,
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.address <= 0xFFFFFF:
            raise ConversionError("Address out of range.")
        if not 0 <= self.count <= 250:
            raise ConversionError("Count out of range.")

        size = len(self.data)
        payload = struct.pack(f"!BI{size}s", self.count, self.address, self.data)
        # suppress first byte of address
        payload = payload[:1] + payload[2:]

        return encode_cmd_and_payload(self.CODE, 0, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<MemoryExtendedWrite address="{hex(self.address)}" count="{self.count}" data="{self.data.hex()}" />'


@dataclass(slots=True)
class MemoryExtendedReadResponse(APCI):
    """
    MemoryExtendedReadResponse service.

    Payload indicates return code, address (16 MiB) and data.
    """

    CODE: ClassVar = APCIService.MEMORY_EXTENDED_READ_RESPONSE

    return_code: int
    address: int
    data: bytes = b""

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 5 + len(self.data)

    @classmethod
    def from_knx(cls, raw: bytes) -> MemoryExtendedReadResponse:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 6:
            raise ConversionError(
                f"Invalid length for A_MemoryExtended_Read_Response in CEMI: {raw.hex()}"
            )
        return_code = raw[2]
        address = int.from_bytes(raw[3:6], "big")
        data = raw[6:]

        return cls(
            return_code=return_code,
            address=address,
            data=data,
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.address <= 0xFFFFFF:
            raise ConversionError("Address out of range.")

        if not 0 <= self.return_code <= 255:
            raise ConversionError("Return code out of range.")

        size = len(self.data)
        payload = struct.pack(f"!BI{size}s", self.return_code, self.address, self.data)
        # suppress first byte of address
        payload = payload[:1] + payload[2:]

        return encode_cmd_and_payload(self.CODE, 0, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<MemoryExtendedReadResponse return_code="{self.return_code}" address="{hex(self.address)}" data="{self.data.hex()}" />'


@dataclass(slots=True)
class MemoryExtendedRead(APCIRequest[MemoryExtendedReadResponse]):
    """
    MemoryExtendedRead service.

    Payload indicates count and address (16 MiB).
    """

    CODE: ClassVar = APCIService.MEMORY_EXTENDED_READ

    count: int
    address: int

    def is_response(self, payload: APCI | None) -> bool:
        """
        Return whether `payload` is the response to this request.

        It names the same address - KNX v02.01.01 - Application Layer 03.03.07 -
        §3.4.9.1.
        """
        return (
            isinstance(payload, MemoryExtendedReadResponse)
            and payload.address == self.address
        )

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 5

    @classmethod
    def from_knx(cls, raw: bytes) -> MemoryExtendedRead:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 6:
            raise ConversionError(
                f"Invalid length for A_MemoryExtended_Read in CEMI: {raw.hex()}"
            )
        count = raw[2]
        address = int.from_bytes(raw[3:6], "big")

        return cls(
            count=count,
            address=address,
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.address <= 0xFFFFFF:
            raise ConversionError("Address out of range.")
        if not 0 <= self.count <= 250:
            raise ConversionError("Count out of range.")

        payload = struct.pack("!BI", self.count, self.address)
        # suppress first byte of address
        payload = payload[:1] + payload[2:]

        return encode_cmd_and_payload(self.CODE, 0, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            f'<MemoryExtendedRead count="{self.count}" address="{hex(self.address)}" />'
        )


@dataclass(slots=True)
class MemoryWrite(APCI):
    """
    MemoryWrite service.

    Payload indicates address (64 KiB), count (1-63 bytes) and data.
    """

    CODE: ClassVar = APCIService.MEMORY_WRITE

    address: int
    data: bytes
    count: int = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        """Post-initialization steps."""
        if self.count is None:
            self.count = len(self.data)  # type: ignore[unreachable]

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 3 + len(self.data)

    @classmethod
    def from_knx(cls, raw: bytes) -> MemoryWrite:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 4:
            raise ConversionError(
                f"Invalid length for A_Memory_Write in CEMI: {raw.hex()}"
            )
        size = len(raw) - 4

        count, address, data = struct.unpack(f"!BH{size}s", raw[1:])

        return cls(
            count=count & DPTBinary.APCI_BITMASK,
            address=address,
            data=data,
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.address <= 0xFFFF:
            raise ConversionError("Address out of range.")
        if not 0 <= self.count <= 0x3F:
            raise ConversionError("Count out of range.")

        size = len(self.data)
        payload = struct.pack(f"!BH{size}s", self.count, self.address, self.data)

        return encode_cmd_and_payload(
            self.CODE, encoded_payload=payload[0], appended_payload=payload[1:]
        )

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<MemoryWrite address="{hex(self.address)}" count="{self.count}" data="{self.data.hex()}" />'


@dataclass(slots=True)
class MemoryResponse(APCI):
    """
    MemoryResponse service.

    Payload indicates address (64 KiB), count (1-63 bytes) and data.
    """

    CODE: ClassVar = APCIService.MEMORY_RESPONSE

    address: int
    data: bytes
    count: int = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        """Post-initialization steps."""
        if self.count is None:
            self.count = len(self.data)  # type: ignore[unreachable]

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 3 + len(self.data)

    @classmethod
    def from_knx(cls, raw: bytes) -> MemoryResponse:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 4:
            raise ConversionError(
                f"Invalid length for A_Memory_Response in CEMI: {raw.hex()}"
            )
        size = len(raw) - 4

        count, address, data = struct.unpack(f"!BH{size}s", raw[1:])

        return cls(
            count=count & DPTBinary.APCI_BITMASK,
            address=address,
            data=data,
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.address <= 0xFFFF:
            raise ConversionError("Address out of range.")
        if not 0 <= self.count <= 0x3F:
            raise ConversionError("Count out of range.")

        size = len(self.data)
        payload = struct.pack(f"!BH{size}s", self.count, self.address, self.data)

        return encode_cmd_and_payload(
            self.CODE, encoded_payload=payload[0], appended_payload=payload[1:]
        )

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<MemoryResponse address="{hex(self.address)}" count="{self.count}" data="{self.data.hex()}" />'


@dataclass(slots=True)
class MemoryRead(APCIRequest[MemoryResponse]):
    """
    MemoryRead service.

    Payload indicates address (64 KiB) and count (1-63 bytes).
    """

    CODE: ClassVar = APCIService.MEMORY_READ

    address: int
    count: int = 1

    def is_response(self, payload: APCI | None) -> bool:
        """
        Return whether `payload` is the response to this request.

        It names the same address - KNX v02.01.01 - Application Layer 03.03.07 -
        §3.5.3.
        """
        return isinstance(payload, MemoryResponse) and payload.address == self.address

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 3

    @classmethod
    def from_knx(cls, raw: bytes) -> MemoryRead:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 4:
            raise ConversionError(
                f"Invalid length for A_Memory_Read in CEMI: {raw.hex()}"
            )
        count, address = struct.unpack("!BH", raw[1:])

        return cls(
            address=address,
            count=count & DPTBinary.APCI_BITMASK,
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.address <= 0xFFFF:
            raise ConversionError("Address out of range.")
        if not 0 <= self.count <= 0x3F:
            raise ConversionError("Count out of range.")

        payload = struct.pack("!BH", self.count, self.address)

        return encode_cmd_and_payload(
            self.CODE, encoded_payload=payload[0], appended_payload=payload[1:]
        )

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<MemoryRead address="{hex(self.address)}" count="{self.count}" />'


@dataclass(slots=True)
class DeviceDescriptorResponse(APCI):
    """
    DeviceDescriptorResponse service.

    Payload contains the descriptor and value.
    """

    CODE: ClassVar = APCIService.DEVICE_DESCRIPTOR_RESPONSE

    descriptor: int = 0
    value: int = 0

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 3

    @classmethod
    def from_knx(cls, raw: bytes) -> DeviceDescriptorResponse:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 4:
            raise ConversionError(
                f"Invalid length for A_DeviceDescriptor_Response in CEMI: {raw.hex()}"
            )
        descriptor, value = struct.unpack("!BH", raw[1:])

        return cls(descriptor=descriptor & 0x3F, value=value)

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.descriptor <= 0x3F:
            raise ConversionError("Descriptor out of range.")

        payload = struct.pack("!H", self.value)

        return encode_cmd_and_payload(
            self.CODE, encoded_payload=self.descriptor, appended_payload=payload
        )

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<DeviceDescriptorResponse descriptor="{self.descriptor}" value="{self.value}" />'


@dataclass(slots=True)
class DeviceDescriptorRead(APCIRequest[DeviceDescriptorResponse]):
    """
    DeviceDescriptorRead service.

    Payload contains the descriptor.
    """

    CODE: ClassVar = APCIService.DEVICE_DESCRIPTOR_READ

    descriptor: int = 0

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 1

    @classmethod
    def from_knx(cls, raw: bytes) -> DeviceDescriptorRead:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 2:
            raise ConversionError(
                f"Invalid length for A_DeviceDescriptor_Read in CEMI: {raw.hex()}"
            )
        return cls(descriptor=raw[1] & 0x3F)

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.descriptor <= 0x3F:
            raise ConversionError("Descriptor out of range.")

        return encode_cmd_and_payload(self.CODE, encoded_payload=self.descriptor)

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<DeviceDescriptorRead descriptor="{self.descriptor}" />'


@dataclass(slots=True)
class Restart(APCI):
    """
    Restart service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.4.2.2
    A_Restart. The 10 bit APCI for the A_Restart family is 4 bits
    (1110) selecting the service, 1 bit for request (0) vs response
    (1), 4 reserved bits (0), and 1 bit for restart type: 0 for Basic
    Restart (this class, no payload) or 1 for Master Reset (see
    RestartMasterReset).
    """

    CODE: ClassVar = APCIService.RESTART

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 1

    @classmethod
    def from_knx(cls, raw: bytes) -> Restart:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 2:
            raise ConversionError(f"Invalid length for A_Restart in CEMI: {raw.hex()}")
        return cls()

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        return encode_cmd_and_payload(self.CODE)

    def __str__(self) -> str:
        """Return object as readable string."""
        return "<Restart />"


@dataclass(slots=True)
class RestartMasterResetResponse(APCI):
    """
    RestartMasterResetResponse service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.4.2.2
    A_Restart_Response - a Basic Restart (RestartMasterReset with
    restart_type unset) is never confirmed at the application layer, so
    this is only ever sent in reply to a Master Reset request.

    Payload contains a 1 byte error_code and a 2 byte process_time.
    """

    CODE: ClassVar = APCIService.RESTART_MASTER_RESET_RESPONSE

    error_code: int
    process_time: int

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 4

    @classmethod
    def from_knx(cls, raw: bytes) -> RestartMasterResetResponse:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 5:
            raise ConversionError(
                f"Invalid length for A_Restart_Response in CEMI: {raw.hex()}"
            )
        error_code, process_time = struct.unpack("!BH", raw[2:])

        return cls(error_code=error_code, process_time=process_time)

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.error_code <= 0xFF:
            raise ConversionError("Error code out of range.")
        if not 0 <= self.process_time <= 0xFFFF:
            raise ConversionError("Process time out of range.")
        payload = struct.pack("!BH", self.error_code, self.process_time)

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            f'<RestartMasterResetResponse error_code="{self.error_code}" '
            f'process_time="{self.process_time}" />'
        )


@dataclass(slots=True)
class RestartMasterReset(APCIRequest[RestartMasterResetResponse]):
    """
    RestartMasterReset service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.4.2.2
    A_Restart_Master_Reset - the request variant (restart type bit set,
    see Restart's docstring for the full APCI bit layout).

    Payload contains a 1 byte erase_code and a 1 byte channel_number.
    """

    CODE: ClassVar = APCIService.RESTART_MASTER_RESET

    erase_code: int
    channel_number: int = 0

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 3

    @classmethod
    def from_knx(cls, raw: bytes) -> RestartMasterReset:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 4:
            raise ConversionError(
                f"Invalid length for A_Restart_Master_Reset in CEMI: {raw.hex()}"
            )
        erase_code, channel_number = struct.unpack("!BB", raw[2:])

        return cls(erase_code=erase_code, channel_number=channel_number)

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.erase_code <= 0xFF:
            raise ConversionError("Erase code out of range.")
        if not 0 <= self.channel_number <= 0xFF:
            raise ConversionError("Channel number out of range.")
        payload = struct.pack("!BB", self.erase_code, self.channel_number)

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            f'<RestartMasterReset erase_code="{self.erase_code}" '
            f'channel_number="{self.channel_number}" />'
        )


@dataclass(slots=True)
class UserMemoryWrite(APCI):
    """
    UserMemoryWrite service.

    Payload indicates address (1 MiB), count and data.
    """

    CODE: ClassVar = APCIUserService.USER_MEMORY_WRITE

    address: int
    data: bytes
    count: int = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        """Post-initialization steps."""
        if self.count is None:
            self.count = len(self.data)  # type: ignore[unreachable]

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 4 + len(self.data)

    @classmethod
    def from_knx(cls, raw: bytes) -> UserMemoryWrite:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 5:
            raise ConversionError(
                f"Invalid length for A_UserMemory_Write in CEMI: {raw.hex()}"
            )
        size = len(raw) - 5

        byte0, address, data = struct.unpack(f"!BH{size}s", raw[2:])

        return cls(
            address=(((byte0 & 0xF0) >> 4) << 16) + address,
            data=data,
            count=byte0 & 0x0F,
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.address <= 0xFFFFF:
            raise ConversionError("Address out of range.")
        if not 0 <= self.count <= 0xF:
            raise ConversionError("Count out of range.")

        byte0 = (((self.address & 0x0F0000) >> 16) << 4) | (self.count & 0x0F)
        address = self.address & 0xFFFF

        size = len(self.data)
        payload = struct.pack(f"!BH{size}s", byte0, address, self.data)

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<UserMemoryWrite address="{hex(self.address)}" count="{self.count}" data="{self.data.hex()}" />'


@dataclass(slots=True)
class UserMemoryResponse(APCI):
    """
    UserMemoryResponse service.

    Payload indicates address (1 MiB), count and data.
    """

    CODE: ClassVar = APCIUserService.USER_MEMORY_RESPONSE

    address: int
    data: bytes
    count: int = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        """Post-initialization steps."""
        if self.count is None:
            self.count = len(self.data)  # type: ignore[unreachable]

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 4 + len(self.data)

    @classmethod
    def from_knx(cls, raw: bytes) -> UserMemoryResponse:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 5:
            raise ConversionError(
                f"Invalid length for A_UserMemory_Response in CEMI: {raw.hex()}"
            )
        size = len(raw) - 5

        byte0, address, data = struct.unpack(f"!BH{size}s", raw[2:])

        return cls(
            address=(((byte0 & 0xF0) >> 4) << 16) + address,
            data=data,
            count=byte0 & 0x0F,
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.address <= 0xFFFFF:
            raise ConversionError("Address out of range.")
        if not 0 <= self.count <= 0xF:
            raise ConversionError("Count out of range.")

        byte0 = (((self.address & 0x0F0000) >> 16) << 4) | (self.count & 0x0F)
        address = self.address & 0xFFFF

        size = len(self.data)
        payload = struct.pack(f"!BH{size}s", byte0, address, self.data)

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<UserMemoryResponse address="{hex(self.address)}" count="{self.count}" data="{self.data.hex()}" />'


@dataclass(slots=True)
class UserMemoryRead(APCIRequest[UserMemoryResponse]):
    """
    UserMemoryRead service.

    Payload indicates address (1 MiB) and count (1-15 bytes).
    """

    CODE: ClassVar = APCIUserService.USER_MEMORY_READ

    address: int = 0
    count: int = 1

    def is_response(self, payload: APCI | None) -> bool:
        """
        Return whether `payload` is the response to this request.

        It names the same address - KNX v02.01.01 - Application Layer 03.03.07 -
        §3.5.6.2.
        """
        return (
            isinstance(payload, UserMemoryResponse) and payload.address == self.address
        )

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 4

    @classmethod
    def from_knx(cls, raw: bytes) -> UserMemoryRead:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 5:
            raise ConversionError(
                f"Invalid length for A_UserMemory_Read in CEMI: {raw.hex()}"
            )
        byte0, address = struct.unpack("!BH", raw[2:])

        return cls(
            count=byte0 & 0x0F,
            address=(((byte0 & 0xF0) >> 4) << 16) + address,
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.address <= 0xFFFFF:
            raise ConversionError("Address out of range.")
        if not 0 <= self.count <= 0xF:
            raise ConversionError("Count out of range.")

        byte0 = (((self.address & 0x0F0000) >> 16) << 4) | (self.count & 0x0F)
        address = self.address & 0xFFFF

        payload = struct.pack("!BH", byte0, address)

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<UserMemoryRead address="{hex(self.address)}" count="{self.count}" />'


@dataclass(slots=True)
class UserMemoryBitWrite(APCI):
    """
    UserMemoryBitWrite service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.5.6.4
    A_UserMemoryBit_Write.

    Payload contains a 1 byte number (octet count of the contiguous
    block to modify, 1-5), a 2 byte memory_address, and_data and
    xor_data - both `number` bytes long. Each result bit is computed as
    (and_data_bit AND block_bit) XOR xor_data_bit, i.e. and_data=0/
    xor_data=0 clears a bit, and_data=0/xor_data=1 sets it, and_data=1/
    xor_data=0 leaves it unmodified and and_data=1/xor_data=1 inverts
    it.
    """

    CODE: ClassVar = APCIUserService.USER_MEMORY_BIT_WRITE

    address: int
    and_data: bytes
    xor_data: bytes

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 4 + len(self.and_data) + len(self.xor_data)

    @classmethod
    def from_knx(cls, raw: bytes) -> UserMemoryBitWrite:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 6:
            raise ConversionError(
                f"Invalid length for A_UserMemoryBit_Write in CEMI: {raw.hex()}"
            )
        number = raw[2]
        if len(raw) != 5 + 2 * number:
            raise ConversionError(
                f"Invalid length for A_UserMemoryBit_Write in CEMI: {raw.hex()}"
            )
        address = (raw[3] << 8) | raw[4]
        and_data = raw[5 : 5 + number]
        xor_data = raw[5 + number : 5 + 2 * number]

        return cls(address=address, and_data=and_data, xor_data=xor_data)

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.address <= 0xFFFF:
            raise ConversionError("Address out of range.")
        number = len(self.and_data)
        if not 0 <= number <= 0xFF:
            raise ConversionError("Number out of range.")
        if len(self.xor_data) != number:
            raise ConversionError("and_data and xor_data must have the same length.")

        payload = (
            struct.pack("!BH", number, self.address) + self.and_data + self.xor_data
        )

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            f'<UserMemoryBitWrite address="{hex(self.address)}" '
            f'and_data="{self.and_data.hex()}" xor_data="{self.xor_data.hex()}" />'
        )


@dataclass(slots=True)
class UserManufacturerInfoResponse(APCI):
    """UserManufacturerInfoResponse service."""

    CODE: ClassVar = APCIUserService.USER_MANUFACTURER_INFO_RESPONSE

    manufacturer_id: int = 0
    data: bytes = b"\x00\x00"

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 4

    @classmethod
    def from_knx(cls, raw: bytes) -> UserManufacturerInfoResponse:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 5:
            raise ConversionError(
                f"Invalid length for A_UserManufacturerInfo_Response in CEMI: {raw.hex()}"
            )
        manufacturer_id, data = struct.unpack("!B2s", raw[2:])
        return cls(manufacturer_id=manufacturer_id, data=data)

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        payload = struct.pack("!B2s", self.manufacturer_id, self.data)

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<UserManufacturerInfoResponse manufacturer_id="{self.manufacturer_id}" data="{self.data.hex()}" />'


@dataclass(slots=True)
class UserManufacturerInfoRead(APCIRequest[UserManufacturerInfoResponse]):
    """UserManufacturerInfoRead service."""

    CODE: ClassVar = APCIUserService.USER_MANUFACTURER_INFO_READ

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 1

    @classmethod
    def from_knx(cls, raw: bytes) -> UserManufacturerInfoRead:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 2:
            raise ConversionError(
                f"Invalid length for A_UserManufacturerInfo_Read in CEMI: {raw.hex()}"
            )
        return cls()

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""

        return encode_cmd_and_payload(self.CODE)

    def __str__(self) -> str:
        """Return object as readable string."""
        return "<UserManufacturerInfoRead />"


@dataclass(slots=True)
class FunctionPropertyCommand(APCI):
    """FunctionPropertyCommand service."""

    CODE: ClassVar = APCIUserService.FUNCTION_PROPERTY_COMMAND

    object_index: int = 0
    property_id: int = 0
    data: bytes = b""

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 3 + len(self.data)

    @classmethod
    def from_knx(cls, raw: bytes) -> FunctionPropertyCommand:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 4:
            raise ConversionError(
                f"Invalid length for A_FunctionProperty_Command in CEMI: {raw.hex()}"
            )
        size = len(raw) - 4
        object_index, property_id, data = struct.unpack(f"!BB{size}s", raw[2:])
        return cls(
            object_index=object_index,
            property_id=property_id,
            data=data,
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        size = len(self.data)
        payload = struct.pack(
            f"!BB{size}s", self.object_index, self.property_id, self.data
        )

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<FunctionPropertyCommand object_index="{self.object_index}" property_id="{self.property_id}" data="{self.data.hex()}" />'


@dataclass(slots=True)
class FunctionPropertyStateResponse(APCI):
    """
    FunctionPropertyStateResponse service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.4.7.2
    A_FunctionPropertyState_Response.

    Payload contains a 1 byte object index and a 1 byte Property ID,
    followed by a 1 byte return_code and function-specific output data
    of variable length. A return_code of 0 is the positive result,
    any other value is a function-specific error.

    The negative response defined in §3.4.7.3 of the same document (the addressed Property is
    not of Property Datatype PDT_Function) contains neither return_code
    nor data. It is represented by `return_code=None`.
    """

    CODE: ClassVar = APCIUserService.FUNCTION_PROPERTY_STATE_RESPONSE

    object_index: int = 0
    property_id: int = 0
    return_code: int | None = 0
    data: bytes = b""

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 3 + int(self.return_code is not None) + len(self.data)

    @classmethod
    def from_knx(cls, raw: bytes) -> FunctionPropertyStateResponse:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 4:
            raise ConversionError(
                f"Invalid length for A_FunctionPropertyState_Response in CEMI: {raw.hex()}"
            )

        if len(raw) == 4:
            return cls(
                object_index=raw[2],
                property_id=raw[3],
                return_code=None,
            )

        size = len(raw) - 5
        object_index, property_id, return_code, data = struct.unpack(
            f"!BBB{size}s", raw[2:]
        )
        return cls(
            object_index=object_index,
            property_id=property_id,
            return_code=return_code,
            data=data,
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if self.return_code is None:
            if self.data:
                raise ConversionError("Function property data requires a return code")
            return encode_cmd_and_payload(
                self.CODE,
                appended_payload=bytes((self.object_index, self.property_id)),
            )

        size = len(self.data)
        payload = struct.pack(
            f"!BBB{size}s",
            self.object_index,
            self.property_id,
            self.return_code,
            self.data,
        )
        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            f'<FunctionPropertyStateResponse object_index="{self.object_index}" '
            f'property_id="{self.property_id}" '
            f'return_code="{self.return_code}" data="{self.data.hex()}" />'
        )


@dataclass(slots=True)
class FunctionPropertyStateRead(APCIRequest[FunctionPropertyStateResponse]):
    """FunctionPropertyStateRead service."""

    CODE: ClassVar = APCIUserService.FUNCTION_PROPERTY_STATE_READ

    object_index: int = 0
    property_id: int = 0
    data: bytes = b""

    def is_response(self, payload: APCI | None) -> bool:
        """
        Return whether `payload` is the response to this request.

        It names the same Interface Object and Property - KNX v02.01.01 -
        Application Layer 03.03.07 - §3.4.7.2.
        """
        return (
            isinstance(payload, FunctionPropertyStateResponse)
            and payload.object_index == self.object_index
            and payload.property_id == self.property_id
        )

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 3 + len(self.data)

    @classmethod
    def from_knx(cls, raw: bytes) -> FunctionPropertyStateRead:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 4:
            raise ConversionError(
                f"Invalid length for A_FunctionPropertyState_Read in CEMI: {raw.hex()}"
            )
        size = len(raw) - 4
        object_index, property_id, data = struct.unpack(f"!BB{size}s", raw[2:])
        return cls(
            object_index=object_index,
            property_id=property_id,
            data=data,
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        size = len(self.data)
        payload = struct.pack(
            f"!BB{size}s", self.object_index, self.property_id, self.data
        )

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<FunctionPropertyStateRead object_index="{self.object_index}" property_id="{self.property_id}" data="{self.data.hex()}" />'


@dataclass(slots=True)
class FilterTableOpen(APCI):
    """
    FilterTableOpen service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.6.1
    A_FilterTable_Open. Coupler specific service - opens access to the
    remote Filter Table before A_FilterTable_Read/Write are used. No
    payload.
    """

    CODE: ClassVar = APCIExtendedService.FILTER_TABLE_OPEN

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 1

    @classmethod
    def from_knx(cls, raw: bytes) -> FilterTableOpen:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 2:
            raise ConversionError(
                f"Invalid length for A_FilterTable_Open in CEMI: {raw.hex()}"
            )
        return cls()

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        return encode_cmd_and_payload(self.CODE)

    def __str__(self) -> str:
        """Return object as readable string."""
        return "<FilterTableOpen />"


@dataclass(slots=True)
class FilterTableWrite(APCI):
    """
    FilterTableWrite service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.6.3
    A_FilterTable_Write. Coupler specific service - requires
    A_FilterTable_Open first.

    Same payload as FilterTableResponse: a 1 byte number (octet count
    to write, 1-254), a 2 byte filter_table_address and `number` bytes
    of data.
    """

    CODE: ClassVar = APCIExtendedService.FILTER_TABLE_WRITE

    filter_table_address: int
    data: bytes = b""
    number: int = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        """Post-initialization steps."""
        if self.number is None:
            self.number = len(self.data)  # type: ignore[unreachable]

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 4 + len(self.data)

    @classmethod
    def from_knx(cls, raw: bytes) -> FilterTableWrite:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 6:
            raise ConversionError(
                f"Invalid length for A_FilterTable_Write in CEMI: {raw.hex()}"
            )
        size = len(raw) - 5
        number, filter_table_address, data = struct.unpack(f"!BH{size}s", raw[2:])

        return cls(
            filter_table_address=filter_table_address,
            data=data,
            number=number,
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 1 <= self.number <= 254:
            raise ConversionError("Number out of range.")
        if not 0 <= self.filter_table_address <= 0xFFFF:
            raise ConversionError("Filter table address out of range.")

        size = len(self.data)
        payload = struct.pack(
            f"!BH{size}s", self.number, self.filter_table_address, self.data
        )

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            "<FilterTableWrite "
            f'filter_table_address="{hex(self.filter_table_address)}" '
            f'number="{self.number}" data="{self.data.hex()}" />'
        )


@dataclass(slots=True)
class FilterTableResponse(APCI):
    """
    FilterTableResponse service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.6.2
    A_FilterTable_Response (defined alongside A_FilterTable_Read).
    Coupler specific service.

    Payload contains a 1 byte number (octet count), a 2 byte
    filter_table_address and `number` bytes of data. A device signals
    an error (e.g. address space unreachable or protected, illegal
    number of octets requested) by responding with number=0 and no
    data.
    """

    CODE: ClassVar = APCIExtendedService.FILTER_TABLE_RESPONSE

    filter_table_address: int
    data: bytes = b""
    number: int = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        """Post-initialization steps."""
        if self.number is None:
            self.number = len(self.data)  # type: ignore[unreachable]

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 4 + len(self.data)

    @classmethod
    def from_knx(cls, raw: bytes) -> FilterTableResponse:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 5:
            raise ConversionError(
                f"Invalid length for A_FilterTable_Response in CEMI: {raw.hex()}"
            )
        size = len(raw) - 5
        number, filter_table_address, data = struct.unpack(f"!BH{size}s", raw[2:])

        return cls(
            filter_table_address=filter_table_address,
            data=data,
            number=number,
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.number <= 254:
            raise ConversionError("Number out of range.")
        if not 0 <= self.filter_table_address <= 0xFFFF:
            raise ConversionError("Filter table address out of range.")

        size = len(self.data)
        payload = struct.pack(
            f"!BH{size}s", self.number, self.filter_table_address, self.data
        )

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            "<FilterTableResponse "
            f'filter_table_address="{hex(self.filter_table_address)}" '
            f'number="{self.number}" data="{self.data.hex()}" />'
        )


@dataclass(slots=True)
class FilterTableRead(APCIRequest[FilterTableResponse]):
    """
    FilterTableRead service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.6.2
    A_FilterTable_Read. Coupler specific service - requires
    A_FilterTable_Open first.

    Payload contains a 1 byte number (octet count to read, 1-254) and
    a 2 byte filter_table_address.
    """

    CODE: ClassVar = APCIExtendedService.FILTER_TABLE_READ

    filter_table_address: int
    number: int = 1

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 4

    @classmethod
    def from_knx(cls, raw: bytes) -> FilterTableRead:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 5:
            raise ConversionError(
                f"Invalid length for A_FilterTable_Read in CEMI: {raw.hex()}"
            )
        number, filter_table_address = struct.unpack("!BH", raw[2:])

        return cls(filter_table_address=filter_table_address, number=number)

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 1 <= self.number <= 254:
            raise ConversionError("Number out of range.")
        if not 0 <= self.filter_table_address <= 0xFFFF:
            raise ConversionError("Filter table address out of range.")

        payload = struct.pack("!BH", self.number, self.filter_table_address)

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            "<FilterTableRead "
            f'filter_table_address="{hex(self.filter_table_address)}" '
            f'number="{self.number}" />'
        )


@dataclass(slots=True)
class RouterMemoryWrite(APCI):
    """
    RouterMemoryWrite service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.6.5
    A_RouterMemory_Write. Coupler specific service - writes the memory
    of the second controller of the remote communication controller.

    Same payload as RouterMemoryResponse: a 1 byte number (octet count
    to write, 1-254), a 2 byte memory_address and `number` bytes of
    data.
    """

    CODE: ClassVar = APCIExtendedService.ROUTER_MEMORY_WRITE

    memory_address: int
    data: bytes = b""
    number: int = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        """Post-initialization steps."""
        if self.number is None:
            self.number = len(self.data)  # type: ignore[unreachable]

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 4 + len(self.data)

    @classmethod
    def from_knx(cls, raw: bytes) -> RouterMemoryWrite:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 6:
            raise ConversionError(
                f"Invalid length for A_RouterMemory_Write in CEMI: {raw.hex()}"
            )
        size = len(raw) - 5
        number, memory_address, data = struct.unpack(f"!BH{size}s", raw[2:])

        return cls(
            memory_address=memory_address,
            data=data,
            number=number,
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 1 <= self.number <= 254:
            raise ConversionError("Number out of range.")
        if not 0 <= self.memory_address <= 0xFFFF:
            raise ConversionError("Memory address out of range.")

        size = len(self.data)
        payload = struct.pack(
            f"!BH{size}s", self.number, self.memory_address, self.data
        )

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            "<RouterMemoryWrite "
            f'memory_address="{hex(self.memory_address)}" number="{self.number}" '
            f'data="{self.data.hex()}" />'
        )


@dataclass(slots=True)
class RouterMemoryResponse(APCI):
    """
    RouterMemoryResponse service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.6.4
    A_RouterMemory_Response (defined alongside A_RouterMemory_Read).
    Coupler specific service.

    Payload contains a 1 byte number (octet count), a 2 byte
    memory_address and `number` bytes of data.
    """

    CODE: ClassVar = APCIExtendedService.ROUTER_MEMORY_RESPONSE

    memory_address: int
    data: bytes = b""
    number: int = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        """Post-initialization steps."""
        if self.number is None:
            self.number = len(self.data)  # type: ignore[unreachable]

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 4 + len(self.data)

    @classmethod
    def from_knx(cls, raw: bytes) -> RouterMemoryResponse:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 5:
            raise ConversionError(
                f"Invalid length for A_RouterMemory_Response in CEMI: {raw.hex()}"
            )
        size = len(raw) - 5
        number, memory_address, data = struct.unpack(f"!BH{size}s", raw[2:])

        return cls(
            memory_address=memory_address,
            data=data,
            number=number,
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.number <= 254:
            raise ConversionError("Number out of range.")
        if not 0 <= self.memory_address <= 0xFFFF:
            raise ConversionError("Memory address out of range.")

        size = len(self.data)
        payload = struct.pack(
            f"!BH{size}s", self.number, self.memory_address, self.data
        )

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            "<RouterMemoryResponse "
            f'memory_address="{hex(self.memory_address)}" number="{self.number}" '
            f'data="{self.data.hex()}" />'
        )


@dataclass(slots=True)
class RouterMemoryRead(APCIRequest[RouterMemoryResponse]):
    """
    RouterMemoryRead service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.6.4
    A_RouterMemory_Read. Coupler specific service - reads the memory of
    the second controller of the remote communication controller.

    Payload contains a 1 byte number (octet count to read, 1-254) and
    a 2 byte memory_address.
    """

    CODE: ClassVar = APCIExtendedService.ROUTER_MEMORY_READ

    memory_address: int
    number: int = 1

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 4

    @classmethod
    def from_knx(cls, raw: bytes) -> RouterMemoryRead:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 5:
            raise ConversionError(
                f"Invalid length for A_RouterMemory_Read in CEMI: {raw.hex()}"
            )
        number, memory_address = struct.unpack("!BH", raw[2:])

        return cls(memory_address=memory_address, number=number)

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 1 <= self.number <= 254:
            raise ConversionError("Number out of range.")
        if not 0 <= self.memory_address <= 0xFFFF:
            raise ConversionError("Memory address out of range.")

        payload = struct.pack("!BH", self.number, self.memory_address)

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            "<RouterMemoryRead "
            f'memory_address="{hex(self.memory_address)}" number="{self.number}" />'
        )


@dataclass(slots=True)
class RouterStatusWrite(APCI):
    """
    RouterStatusWrite service.

    APCI 0x3CF, canonically A_Write_Router_Status_Request in the
    coding table (BCU alias "LcGroupWrite" - Line Coupler Group config
    write). NOT IMPLEMENTED - see RouterStatusRead's docstring: this
    set a BCU1-generation coupler's group-telegram routing mode (route
    all / block all / use filter table), a hardware register with no
    current Application Layer PDU spec. Use the Router Object's
    PID_MAIN_LCGRPCONFIG/PID_SUB_LCGRPCONFIG via A_PropertyValue_Write
    instead.
    """

    CODE: ClassVar = APCIExtendedService.ROUTER_STATUS_WRITE

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        raise NotImplementedError(
            "A_RouterStatus_Write is a legacy BCU coupler service with no current "
            "Application Layer spec definition - see class docstring."
        )

    @classmethod
    def from_knx(cls, raw: bytes) -> RouterStatusWrite:
        """Parse/deserialize from KNX/IP raw data."""
        # Rejected as UnsupportedCEMIMessage by CEMILData.from_knx instead of
        # crashing the receive path - see class docstring.
        raise UnsupportedAPCIService(
            f"A_RouterStatus_Write is not supported: {raw.hex()}"
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        raise NotImplementedError(
            "A_RouterStatus_Write is a legacy BCU coupler service with no current "
            "Application Layer spec definition - see class docstring."
        )

    def __str__(self) -> str:
        """Return object as readable string."""
        return "<RouterStatusWrite (not implemented) />"


@dataclass(slots=True)
class RouterStatusResponse(APCI):
    """
    RouterStatusResponse service.

    APCI 0x3CE, A_RouterStatus_Response. NOT IMPLEMENTED - see
    RouterStatusRead's docstring: this is a legacy EIB/BCU1-era coupler
    status readout with no current Application Layer PDU spec. Use the
    Router Object's PID_LINE_STATUS (and related PIDs) via
    A_PropertyValue_Read instead.
    """

    CODE: ClassVar = APCIExtendedService.ROUTER_STATUS_RESPONSE

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        raise NotImplementedError(
            "A_RouterStatus_Response is a legacy BCU coupler service with no current "
            "Application Layer spec definition - see class docstring."
        )

    @classmethod
    def from_knx(cls, raw: bytes) -> RouterStatusResponse:
        """Parse/deserialize from KNX/IP raw data."""
        # Rejected as UnsupportedCEMIMessage by CEMILData.from_knx instead of
        # crashing the receive path - see class docstring.
        raise UnsupportedAPCIService(
            f"A_RouterStatus_Response is not supported: {raw.hex()}"
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        raise NotImplementedError(
            "A_RouterStatus_Response is a legacy BCU coupler service with no current "
            "Application Layer spec definition - see class docstring."
        )

    def __str__(self) -> str:
        """Return object as readable string."""
        return "<RouterStatusResponse (not implemented) />"


@dataclass(slots=True)
class RouterStatusRead(APCIRequest[RouterStatusResponse]):
    """
    RouterStatusRead service.

    APCI 0x3CD, A_RouterStatus_Read. NOT IMPLEMENTED - and not planned:
    this is a legacy EIB/BCU1-era line coupler management service, not
    part of the current Application Layer spec (KNX v02.01.01 -
    Application Layer 03.03.07 lists the APCI code with no PDU/payload
    definition - the coupler status byte
    was a BCU1/BCU2 hardware memory register, documented only in
    manufacturer-era EIB Bus Coupling Unit memory maps, not the KNX
    standard). Modern ETS configures couplers exclusively through the
    Router Object (Interface Object Type 6) properties
    (PID_MAIN_LCGRPCONFIG/PID_SUB_LCGRPCONFIG, PID_MAIN_LCCONFIG/
    PID_SUB_LCCONFIG, PID_ROUTETABLE_CONTROL, PID_LINE_STATUS - see
    AN161 Coupler Model 2.0) via A_PropertyValue_Read/Write - implement
    against that instead of this APCI. Kept as a stub only so the APCI
    code table is complete and dispatch doesn't misroute it. from_knx
    raises ConversionError so a real incoming frame is rejected as
    UnsupportedCEMIMessage; calculated_length/to_knx raise
    NotImplementedError since there's no legitimate way to construct an
    instance to send.
    """

    CODE: ClassVar = APCIExtendedService.ROUTER_STATUS_READ

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        raise NotImplementedError(
            "A_RouterStatus_Read is a legacy BCU coupler service with no current "
            "Application Layer spec definition - see class docstring."
        )

    @classmethod
    def from_knx(cls, raw: bytes) -> RouterStatusRead:
        """Parse/deserialize from KNX/IP raw data."""
        # Rejected as UnsupportedCEMIMessage by CEMILData.from_knx instead of
        # crashing the receive path - see class docstring.
        raise UnsupportedAPCIService(
            f"A_RouterStatus_Read is not supported: {raw.hex()}"
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        raise NotImplementedError(
            "A_RouterStatus_Read is a legacy BCU coupler service with no current "
            "Application Layer spec definition - see class docstring."
        )

    def __str__(self) -> str:
        """Return object as readable string."""
        return "<RouterStatusRead (not implemented) />"


@dataclass(slots=True)
class MemoryBitWrite(APCI):
    """
    MemoryBitWrite service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.5.5
    A_MemoryBit_Write. Marked "not for future use" by the coupler
    services table, but fully defined - same layout as
    A_UserMemoryBit_Write.

    Payload contains a 1 byte number (octet count of the contiguous
    block to modify, 1-5), a 2 byte memory_address, and_data and
    xor_data - both `number` bytes long. Each result bit is computed as
    (and_data_bit AND block_bit) XOR xor_data_bit, i.e. and_data=0/
    xor_data=0 clears a bit, and_data=0/xor_data=1 sets it, and_data=1/
    xor_data=0 leaves it unmodified and and_data=1/xor_data=1 inverts
    it.
    """

    CODE: ClassVar = APCIExtendedService.MEMORY_BIT_WRITE

    memory_address: int
    and_data: bytes
    xor_data: bytes

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 4 + len(self.and_data) + len(self.xor_data)

    @classmethod
    def from_knx(cls, raw: bytes) -> MemoryBitWrite:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 6:
            raise ConversionError(
                f"Invalid length for A_MemoryBit_Write in CEMI: {raw.hex()}"
            )
        number = raw[2]
        if len(raw) != 5 + 2 * number:
            raise ConversionError(
                f"Invalid length for A_MemoryBit_Write in CEMI: {raw.hex()}"
            )
        memory_address = (raw[3] << 8) | raw[4]
        and_data = raw[5 : 5 + number]
        xor_data = raw[5 + number : 5 + 2 * number]

        return cls(memory_address=memory_address, and_data=and_data, xor_data=xor_data)

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.memory_address <= 0xFFFF:
            raise ConversionError("Memory address out of range.")
        number = len(self.and_data)
        if not 0 <= number <= 0xFF:
            raise ConversionError("Number out of range.")
        if len(self.xor_data) != number:
            raise ConversionError("and_data and xor_data must have the same length.")

        payload = (
            struct.pack("!BH", number, self.memory_address)
            + self.and_data
            + self.xor_data
        )

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            f'<MemoryBitWrite memory_address="{hex(self.memory_address)}" '
            f'and_data="{self.and_data.hex()}" xor_data="{self.xor_data.hex()}" />'
        )


@dataclass(slots=True)
class AuthorizeResponse(APCI):
    """AuthorizeResponse service."""

    CODE: ClassVar = APCIExtendedService.AUTHORIZE_RESPONSE

    level: int = 0

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 2

    @classmethod
    def from_knx(cls, raw: bytes) -> AuthorizeResponse:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 3:
            raise ConversionError(
                f"Invalid length for A_Authorize_Response in CEMI: {raw.hex()}"
            )
        (level,) = struct.unpack("!B", raw[2:])
        return cls(level=level)

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        payload = struct.pack("!B", self.level)

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<AuthorizeResponse level="{self.level}"/>'


@dataclass(slots=True)
class AuthorizeRequest(APCIRequest[AuthorizeResponse]):
    """AuthorizeRequest service."""

    CODE: ClassVar = APCIExtendedService.AUTHORIZE_REQUEST

    key: int = 0

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 6

    @classmethod
    def from_knx(cls, raw: bytes) -> AuthorizeRequest:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 7:
            raise ConversionError(
                f"Invalid length for A_Authorize_Request in CEMI: {raw.hex()}"
            )
        _, key = struct.unpack("!BI", raw[2:])
        return cls(key=key)

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        payload = struct.pack("!BI", 0, self.key)

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<AuthorizeRequest key="{self.key}" />'


@dataclass(slots=True)
class KeyResponse(APCI):
    """
    KeyResponse service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.5.8
    A_Key_Response (defined alongside A_Key_Write). Contains the access
    level set for the key, or 0xFF if the current access level was
    higher than the level being written.

    Payload contains a 1 byte level.
    """

    CODE: ClassVar = APCIExtendedService.KEY_RESPONSE

    level: int

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 2

    @classmethod
    def from_knx(cls, raw: bytes) -> KeyResponse:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 3:
            raise ConversionError(
                f"Invalid length for A_Key_Response in CEMI: {raw.hex()}"
            )
        (level,) = struct.unpack("!B", raw[2:])

        return cls(level=level)

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.level <= 0xFF:
            raise ConversionError("Level out of range.")

        payload = struct.pack("!B", self.level)

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<KeyResponse level="{self.level}" />'


@dataclass(slots=True)
class KeyWrite(APCIRequest[KeyResponse]):
    """
    KeyWrite service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.5.8 A_Key_Write.
    Modifies (or, with key=0xFFFFFFFF, deletes) the key associated to
    an access level.

    Payload contains a 1 byte level and a 4 byte key.
    """

    CODE: ClassVar = APCIExtendedService.KEY_WRITE

    level: int
    key: int

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 6

    @classmethod
    def from_knx(cls, raw: bytes) -> KeyWrite:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 7:
            raise ConversionError(
                f"Invalid length for A_Key_Write in CEMI: {raw.hex()}"
            )
        level, key = struct.unpack("!BI", raw[2:])

        return cls(level=level, key=key)

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.level <= 0xFF:
            raise ConversionError("Level out of range.")
        if not 0 <= self.key <= 0xFFFFFFFF:
            raise ConversionError("Key out of range.")

        payload = struct.pack("!BI", self.level, self.key)

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<KeyWrite level="{self.level}" key="{self.key:#010x}" />'


@dataclass(slots=True)
class PropertyValueResponse(APCI):
    """
    PropertyValueResponse service.

    Payload indicates object, property, count, start and data itself. Size of
    the payload depends on the data.
    """

    CODE: ClassVar = APCIExtendedService.PROPERTY_VALUE_RESPONSE

    object_index: int = 0
    property_id: int = 0
    count: int = 1
    start_index: int = 0
    data: bytes = b""

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 5 + len(self.data)

    @classmethod
    def from_knx(cls, raw: bytes) -> PropertyValueResponse:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 6:
            raise ConversionError(
                f"Invalid length for A_PropertyValue_Response in CEMI: {raw.hex()}"
            )
        size = len(raw) - 6
        (
            object_index,
            property_id,
            count,
            start_index,
            data,
        ) = struct.unpack(f"!BBBB{size}s", raw[2:])
        return cls(
            object_index=object_index,
            property_id=property_id,
            count=count >> 4,
            start_index=(count & 0xF) * 256 + start_index,
            data=data,
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.count <= 0xF:
            raise ConversionError("Count out of range.")
        if not 0 <= self.start_index <= 0xFFF:
            raise ConversionError("Start index out of range.")

        size = len(self.data)
        payload = struct.pack(
            f"!BBBB{size}s",
            self.object_index,
            self.property_id,
            (self.count << 4) + (self.start_index >> 8),
            self.start_index & 0xFF,
            self.data,
        )

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            "<PropertyValueResponse "
            f'object_index="{self.object_index}" '
            f'property_id="{self.property_id}" '
            f'count="{self.count}" '
            f'start_index="{self.start_index}" '
            f'data="{self.data.hex()}" '
            "/>"
        )


@dataclass(slots=True)
class PropertyValueWrite(APCIRequest[PropertyValueResponse]):
    """
    PropertyValueWrite service.

    Payload indicates object, property, count, start and data itself.
    """

    CODE: ClassVar = APCIExtendedService.PROPERTY_VALUE_WRITE

    object_index: int = 0
    property_id: int = 0
    count: int = 1
    start_index: int = 0
    data: bytes = b""

    def is_response(self, payload: APCI | None) -> bool:
        """
        Return whether `payload` is the response to this request.

        It names the same Interface Object, Property and start index - KNX
        v02.01.01 - Application Layer 03.03.07 - §3.4.4.2.
        """
        return (
            isinstance(payload, PropertyValueResponse)
            and payload.object_index == self.object_index
            and payload.property_id == self.property_id
            and payload.start_index == self.start_index
        )

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 5 + len(self.data)

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.count <= 0xF:
            raise ConversionError("Count out of range.")
        if not 0 <= self.start_index <= 0xFFF:
            raise ConversionError("Start index out of range.")

        size = len(self.data)
        payload = struct.pack(
            f"!BBBB{size}s",
            self.object_index,
            self.property_id,
            (self.count << 4) + (self.start_index >> 8),
            self.start_index & 0xFF,
            self.data,
        )

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    @classmethod
    def from_knx(cls, raw: bytes) -> PropertyValueWrite:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 6:
            raise ConversionError(
                f"Invalid length for A_PropertyValue_Write in CEMI: {raw.hex()}"
            )
        size = len(raw) - 6
        (
            object_index,
            property_id,
            count,
            start_index,
            data,
        ) = struct.unpack(f"!BBBB{size}s", raw[2:])
        return cls(
            object_index=object_index,
            property_id=property_id,
            count=count >> 4,
            start_index=(count & 0xF) * 256 + start_index,
            data=data,
        )

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            "<PropertyValueWrite "
            f'object_index="{self.object_index}" '
            f'property_id="{self.property_id}" '
            f'count="{self.count}" '
            f'start_index="{self.start_index}" '
            f'data="{self.data.hex()}" '
            "/>"
        )


@dataclass(slots=True)
class PropertyValueRead(APCIRequest[PropertyValueResponse]):
    """
    PropertyValueRead service.

    Payload indicates object, property, count and start.
    """

    CODE: ClassVar = APCIExtendedService.PROPERTY_VALUE_READ

    object_index: int = 0
    property_id: int = 0
    count: int = 1
    start_index: int = 1

    def is_response(self, payload: APCI | None) -> bool:
        """
        Return whether `payload` is the response to this request.

        It names the same Interface Object, Property and start index - KNX
        v02.01.01 - Application Layer 03.03.07 - §3.4.4.1.
        """
        return (
            isinstance(payload, PropertyValueResponse)
            and payload.object_index == self.object_index
            and payload.property_id == self.property_id
            and payload.start_index == self.start_index
        )

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 5

    @classmethod
    def from_knx(cls, raw: bytes) -> PropertyValueRead:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 6:
            raise ConversionError(
                f"Invalid length for A_PropertyValue_Read in CEMI: {raw.hex()}"
            )
        (
            object_index,
            property_id,
            count,
            start_index,
        ) = struct.unpack("!BBBB", raw[2:])
        return cls(
            object_index=object_index,
            property_id=property_id,
            count=count >> 4,
            start_index=(count & 0xF) * 256 + start_index,
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.count <= 0xF:
            raise ConversionError("Count out of range.")
        if not 0 <= self.start_index <= 0xFFF:
            raise ConversionError("Start index out of range.")

        payload = struct.pack(
            "!BBBB",
            self.object_index,
            self.property_id,
            (self.count << 4) + (self.start_index >> 8),
            self.start_index & 0xFF,
        )

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            "<PropertyValueRead "
            f'object_index="{self.object_index}" '
            f'property_id="{self.property_id}" '
            f'count="{self.count}" '
            f'start_index="{self.start_index}" '
            "/>"
        )


@dataclass(slots=True)
class PropertyDescriptionResponse(APCI):
    """
    PropertyDescriptionResponse service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.4.3.1
    A_PropertyDescription_Response-PDU: `type_` is the whole octet holding the
    write_enable bit and the 6 bit PDT, `access` the octet holding the 4 bit
    read_level and write_level. `writable`, `pdt`, `read_level` and
    `write_level` give the single fields.

    If the Interface Object or the Property doesn't exist, `type_`, `max_count`
    and `access` are all zero, so `max_count == 0` means the Property doesn't
    exist and `pdt` then reads as PDT_CONTROL.
    """

    CODE: ClassVar = APCIExtendedService.PROPERTY_DESCRIPTION_RESPONSE

    object_index: int = 0
    property_id: int = 0
    property_index: int = 0
    type_: int = 0
    max_count: int = 1
    access: int = 0

    @property
    def writable(self) -> bool:
        """Return whether the Property can be written."""
        return bool(self.type_ & 0x80)

    @property
    def pdt(self) -> int:
        """Return the Property Datatype (see `xknx.profile.PropertyDataType`)."""
        return self.type_ & 0x3F

    @property
    def read_level(self) -> int:
        """Return the access level required to read the Property."""
        return self.access >> 4

    @property
    def write_level(self) -> int:
        """Return the access level required to write the Property."""
        return self.access & 0x0F

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 8

    @classmethod
    def from_knx(cls, raw: bytes) -> PropertyDescriptionResponse:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 9:
            raise ConversionError(
                f"Invalid length for A_PropertyDescription_Response in CEMI: {raw.hex()}"
            )
        (
            object_index,
            property_id,
            property_index,
            type_,
            max_count,
            access,
        ) = struct.unpack("!BBBBHB", raw[2:])

        return cls(
            object_index=object_index,
            property_id=property_id,
            property_index=property_index,
            type_=type_,
            max_count=max_count & 0x0FFF,
            access=access,
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.max_count <= 0x0FFF:
            raise ConversionError("Max count out of range.")

        payload = struct.pack(
            "!BBBBHB",
            self.object_index,
            self.property_id,
            self.property_index,
            self.type_,
            self.max_count & 0x0FFF,
            self.access,
        )

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<PropertyDescriptionResponse object_index="{self.object_index}" property_id="{self.property_id}" property_index="{self.property_index}" type="{self.type_}" max_count="{self.max_count}" access="{self.access}" />'


@dataclass(slots=True)
class PropertyDescriptionRead(APCIRequest[PropertyDescriptionResponse]):
    """PropertyDescriptionRead service."""

    CODE: ClassVar = APCIExtendedService.PROPERTY_DESCRIPTION_READ

    object_index: int = 0
    property_id: int = 0
    property_index: int = 0

    def is_response(self, payload: APCI | None) -> bool:
        """
        Return whether `payload` is the response to this request.

        It names the same Interface Object, and the same Property ID, or the
        same Property index when the request's Property ID is 0 - KNX v02.01.01 -
        Application Layer 03.03.07 - §3.4.3.1.
        """
        return (
            isinstance(payload, PropertyDescriptionResponse)
            and payload.object_index == self.object_index
            and (
                payload.property_id == self.property_id
                if self.property_id
                else payload.property_index == self.property_index
            )
        )

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 4

    @classmethod
    def from_knx(cls, raw: bytes) -> PropertyDescriptionRead:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 5:
            raise ConversionError(
                f"Invalid length for A_PropertyDescription_Read in CEMI: {raw.hex()}"
            )
        object_index, property_id, property_index = struct.unpack("!BBB", raw[2:])
        return cls(
            object_index=object_index,
            property_id=property_id,
            property_index=property_index,
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        payload = struct.pack(
            "!BBB", self.object_index, self.property_id, self.property_index
        )

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<PropertyDescriptionRead object_index="{self.object_index}" property_id="{self.property_id}" property_index="{self.property_index}" />'


@dataclass(slots=True)
class NetworkParameterResponse(APCI):
    """
    NetworkParameterResponse service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.2.6
    A_NetworkParameter_Response (defined alongside
    A_NetworkParameter_Read).

    Same header as NetworkParameterRead (16 bit object_type, 8 bit
    property_id). Beyond that, the PDU has two variable-length fields,
    test_info and test_result, with no length indicator on the wire
    separating them - the boundary is only known if the original
    request's test_info length is known. Since APCI parsing here is
    stateless, both are kept together as `test_info_and_result` instead
    of guessing a split.
    """

    CODE: ClassVar = APCIExtendedService.NETWORK_PARAMETER_RESPONSE

    object_type: int
    property_id: int
    test_info_and_result: bytes = b""

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 4 + len(self.test_info_and_result)

    @classmethod
    def from_knx(cls, raw: bytes) -> NetworkParameterResponse:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 5:
            raise ConversionError(
                f"Invalid length for A_NetworkParameter_Response in CEMI: {raw.hex()}"
            )
        object_type, property_id = struct.unpack("!HB", raw[2:5])

        return cls(
            object_type=object_type,
            property_id=property_id,
            test_info_and_result=raw[5:],
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.object_type <= 0xFFFF:
            raise ConversionError("Object type out of range.")
        if not 0 <= self.property_id <= 0xFF:
            raise ConversionError("Property ID out of range.")

        payload = struct.pack("!HB", self.object_type, self.property_id)

        return encode_cmd_and_payload(
            self.CODE, appended_payload=payload + self.test_info_and_result
        )

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            f'<NetworkParameterResponse object_type="{self.object_type}" '
            f'property_id="{self.property_id}" '
            f'test_info_and_result="{self.test_info_and_result.hex()}" />'
        )


@dataclass(slots=True)
class NetworkParameterRead(APCIBroadcastRequest[NetworkParameterResponse]):
    """
    NetworkParameterRead service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.2.6
    A_NetworkParameter_Read. Sent point-to-point or as broadcast to
    check the configuration of a network parameter.

    Payload contains a 16 bit object_type, an 8 bit property_id and a
    PID-specific, variable-length test_info. Unlike
    A_SystemNetworkParameter_Read, property_id here is a full octet
    with no reserved bits.
    """

    CODE: ClassVar = APCIExtendedService.NETWORK_PARAMETER_READ

    object_type: int
    property_id: int
    test_info: bytes = b""

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 4 + len(self.test_info)

    @classmethod
    def from_knx(cls, raw: bytes) -> NetworkParameterRead:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 5:
            raise ConversionError(
                f"Invalid length for A_NetworkParameter_Read in CEMI: {raw.hex()}"
            )
        object_type, property_id = struct.unpack("!HB", raw[2:5])

        return cls(
            object_type=object_type,
            property_id=property_id,
            test_info=raw[5:],
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.object_type <= 0xFFFF:
            raise ConversionError("Object type out of range.")
        if not 0 <= self.property_id <= 0xFF:
            raise ConversionError("Property ID out of range.")

        payload = struct.pack("!HB", self.object_type, self.property_id)

        return encode_cmd_and_payload(
            self.CODE, appended_payload=payload + self.test_info
        )

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            f'<NetworkParameterRead object_type="{self.object_type}" '
            f'property_id="{self.property_id}" test_info="{self.test_info.hex()}" />'
        )


@dataclass(slots=True)
class IndividualAddressSerialResponse(APCI):
    """IndividualAddressSerialResponse service."""

    CODE: ClassVar = APCIExtendedService.INDIVIDUAL_ADDRESS_SERIAL_RESPONSE

    serial: bytes
    address: IndividualAddress

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 11

    @classmethod
    def from_knx(cls, raw: bytes) -> IndividualAddressSerialResponse:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 12:
            raise ConversionError(
                f"Invalid length for A_IndividualAddressSerialNumber_Response in CEMI: {raw.hex()}"
            )
        serial, raw_address, _ = struct.unpack("!6sHH", raw[2:])
        return cls(
            serial=serial,
            address=IndividualAddress(raw_address),
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if len(self.serial) != 6:
            raise ConversionError("Serial must be 6 bytes.")

        payload = struct.pack("!6s2sH", self.serial, self.address.to_knx(), 0)

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<IndividualAddressSerialResponse serial="{self.serial.hex()}" address="{self.address}" />'


@dataclass(slots=True)
class IndividualAddressSerialRead(
    APCIBroadcastRequest[IndividualAddressSerialResponse]
):
    """IndividualAddressSerialRead service."""

    CODE: ClassVar = APCIExtendedService.INDIVIDUAL_ADDRESS_SERIAL_READ

    serial: bytes

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 7

    @classmethod
    def from_knx(cls, raw: bytes) -> IndividualAddressSerialRead:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 8:
            raise ConversionError(
                f"Invalid length for A_IndividualAddressSerialNumber_Read in CEMI: {raw.hex()}"
            )
        (serial,) = struct.unpack("!6s", raw[2:])
        return cls(serial=serial)

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if len(self.serial) != 6:
            raise ConversionError("Serial must be 6 bytes.")

        payload = struct.pack("!6s", self.serial)

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<IndividualAddressSerialRead serial="{self.serial.hex()}" />'


@dataclass(slots=True)
class IndividualAddressSerialWrite(APCI):
    """IndividualAddressSerialWrite service."""

    CODE: ClassVar = APCIExtendedService.INDIVIDUAL_ADDRESS_SERIAL_WRITE

    serial: bytes
    address: IndividualAddress

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 13

    @classmethod
    def from_knx(cls, raw: bytes) -> IndividualAddressSerialWrite:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 14:
            raise ConversionError(
                f"Invalid length for A_IndividualAddressSerialNumber_Write in CEMI: {raw.hex()}"
            )
        serial, raw_address, _ = struct.unpack("!6sHI", raw[2:])
        return cls(
            serial=serial,
            address=IndividualAddress(raw_address),
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if len(self.serial) != 6:
            raise ConversionError("Serial must be 6 bytes.")

        payload = struct.pack("!6s2sI", self.serial, self.address.to_knx(), 0)

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<IndividualAddressSerialWrite serial="{self.serial.hex()}" address="{self.address}" />'


@dataclass(slots=True)
class DomainAddressWrite(APCI):
    """
    DomainAddressWrite service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.3.3
    A_DomainAddress_Write. Open media specific service - the
    destination is selected manually (eg. a button on the target
    device), not addressed.

    Payload is a 2 octet (KNX-PL110) or 6 octet (KNX-RF) domain_address.
    """

    CODE: ClassVar = APCIExtendedService.DOMAIN_ADDRESS_WRITE

    domain_address: bytes

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 1 + len(self.domain_address)

    @classmethod
    def from_knx(cls, raw: bytes) -> DomainAddressWrite:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) not in (4, 8):
            raise ConversionError(
                f"Invalid length for A_DomainAddress_Write in CEMI: {raw.hex()}"
            )

        return cls(domain_address=raw[2:])

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if len(self.domain_address) not in (2, 6):
            raise ConversionError(
                "Domain address must be 2 (KNX-PL110) or 6 (KNX-RF) octets long."
            )

        return encode_cmd_and_payload(self.CODE, appended_payload=self.domain_address)

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<DomainAddressWrite domain_address="{self.domain_address.hex()}" />'


@dataclass(slots=True)
class DomainAddressResponse(APCI):
    """
    DomainAddressResponse service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.3.4
    A_DomainAddress_Response (defined alongside A_DomainAddress_Read).

    Same payload as DomainAddressWrite: a 2 octet (KNX-PL110) or 6
    octet (KNX-RF) domain_address.
    """

    CODE: ClassVar = APCIExtendedService.DOMAIN_ADDRESS_RESPONSE

    domain_address: bytes

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 1 + len(self.domain_address)

    @classmethod
    def from_knx(cls, raw: bytes) -> DomainAddressResponse:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) not in (4, 8):
            raise ConversionError(
                f"Invalid length for A_DomainAddress_Response in CEMI: {raw.hex()}"
            )

        return cls(domain_address=raw[2:])

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if len(self.domain_address) not in (2, 6):
            raise ConversionError(
                "Domain address must be 2 (KNX-PL110) or 6 (KNX-RF) octets long."
            )

        return encode_cmd_and_payload(self.CODE, appended_payload=self.domain_address)

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<DomainAddressResponse domain_address="{self.domain_address.hex()}" />'


@dataclass(slots=True)
class DomainAddressRead(APCIBroadcastRequest[DomainAddressResponse]):
    """
    DomainAddressRead service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.3.4
    A_DomainAddress_Read. Open media specific service - the
    destination is selected manually (eg. a button on the target
    device), not addressed. No payload.
    """

    CODE: ClassVar = APCIExtendedService.DOMAIN_ADDRESS_READ

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 1

    @classmethod
    def from_knx(cls, raw: bytes) -> DomainAddressRead:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 2:
            raise ConversionError(
                f"Invalid length for A_DomainAddress_Read in CEMI: {raw.hex()}"
            )

        return cls()

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        return encode_cmd_and_payload(self.CODE)

    def __str__(self) -> str:
        """Return object as readable string."""
        return "<DomainAddressRead />"


@dataclass(slots=True)
class DomainAddressSelectiveRead(APCI):
    """
    DomainAddressSelectiveRead service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.3.5
    A_DomainAddressSelective_Read. Open media specific service - reads
    the Domain Address from an identified communication partner, eg. to
    check for open media devices with a given Domain Address in a
    neighbouring installation. Only specified for the 2 octet
    (KNX-PL110) Domain Address format.

    Payload is a variable-length asdu.
    """

    CODE: ClassVar = APCIExtendedService.DOMAIN_ADDRESS_SELECTIVE_READ

    asdu: bytes

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 1 + len(self.asdu)

    @classmethod
    def from_knx(cls, raw: bytes) -> DomainAddressSelectiveRead:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) <= 2:
            raise ConversionError(
                f"Invalid length for A_DomainAddressSelective_Read in CEMI: {raw.hex()}"
            )

        return cls(asdu=raw[2:])

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not self.asdu:
            raise ConversionError("asdu must not be empty.")

        return encode_cmd_and_payload(self.CODE, appended_payload=self.asdu)

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<DomainAddressSelectiveRead asdu="{self.asdu.hex()}" />'


@dataclass(slots=True)
class NetworkParameterWrite(APCI):
    """
    NetworkParameterWrite service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.2.7
    A_NetworkParameter_Write. Sent point-to-point or as broadcast to
    set network configuration information in one or multiple
    management servers.

    Same header as NetworkParameterRead: a 16 bit object_type, an 8 bit
    property_id and a PID-specific, variable-length value.
    """

    CODE: ClassVar = APCIExtendedService.NETWORK_PARAMETER_WRITE

    object_type: int
    property_id: int
    value: bytes = b""

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 4 + len(self.value)

    @classmethod
    def from_knx(cls, raw: bytes) -> NetworkParameterWrite:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 5:
            raise ConversionError(
                f"Invalid length for A_NetworkParameter_Write in CEMI: {raw.hex()}"
            )
        object_type, property_id = struct.unpack("!HB", raw[2:5])

        return cls(
            object_type=object_type,
            property_id=property_id,
            value=raw[5:],
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.object_type <= 0xFFFF:
            raise ConversionError("Object type out of range.")
        if not 0 <= self.property_id <= 0xFF:
            raise ConversionError("Property ID out of range.")

        payload = struct.pack("!HB", self.object_type, self.property_id)

        return encode_cmd_and_payload(self.CODE, appended_payload=payload + self.value)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            f'<NetworkParameterWrite object_type="{self.object_type}" '
            f'property_id="{self.property_id}" value="{self.value.hex()}" />'
        )


@dataclass(slots=True)
class LinkWrite(APCI):
    """
    LinkWrite service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.4.6.2
    A_Link_Write. Adds or removes a single Group Address to/from a
    Group Object.

    Payload contains a 1 byte group_object_number, a byte with 6
    reserved bits followed by the d (delete) and s (sending) flags, and
    a 2 octet group_address. `sending` is only meaningful when
    `delete` is False - if delete is True, the Group Address is removed
    from the Group Object regardless of `sending`.
    """

    CODE: ClassVar = APCIExtendedService.LINK_WRITE

    group_object_number: int
    group_address: GroupAddress
    delete: bool = False
    sending: bool = False

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 5

    @classmethod
    def from_knx(cls, raw: bytes) -> LinkWrite:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 6:
            raise ConversionError(
                f"Invalid length for A_Link_Write in CEMI: {raw.hex()}"
            )
        group_object_number, flags = struct.unpack("!BB", raw[2:4])

        return cls(
            group_object_number=group_object_number,
            group_address=GroupAddress.from_knx(raw[4:6]),
            delete=bool(flags & 0b10),
            sending=bool(flags & 0b01),
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.group_object_number <= 0xFF:
            raise ConversionError("Group object number out of range.")

        flags = (self.delete << 1) | self.sending
        payload = (
            struct.pack("!BB", self.group_object_number, flags)
            + self.group_address.to_knx()
        )

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            f'<LinkWrite group_object_number="{self.group_object_number}" '
            f'delete="{self.delete}" sending="{self.sending}" '
            f'group_address="{self.group_address}" />'
        )


@dataclass(slots=True)
class LinkResponse(APCI):
    """
    LinkResponse service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.4.6.1
    A_Link_Response (defined alongside A_Link_Read).

    Payload contains a 1 byte group_object_number, a byte with a 4 bit
    sending_address (the sending Group Address's index in the list,
    1-15, 0 if none) followed by a 4 bit start_index, and 0-6 linked
    Group Addresses (2 octets each). A negative response (addressed
    Group Object does not exist, or no Group Addresses assigned from
    the requested start index) is signalled with an empty
    group_address_list and start_index=0.
    """

    CODE: ClassVar = APCIExtendedService.LINK_RESPONSE

    group_object_number: int
    sending_address: int = 0
    start_index: int = 0
    group_address_list: list[GroupAddress] = field(default_factory=list)

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 3 + 2 * len(self.group_address_list)

    @classmethod
    def from_knx(cls, raw: bytes) -> LinkResponse:
        """Parse/deserialize from KNX/IP raw data."""
        remainder = len(raw) - 4
        if remainder < 0 or remainder % 2 or remainder > 12:
            raise ConversionError(
                f"Invalid length for A_Link_Response in CEMI: {raw.hex()}"
            )
        group_object_number, byte1 = struct.unpack("!BB", raw[2:4])
        group_address_list = [
            GroupAddress.from_knx(raw[i : i + 2]) for i in range(4, len(raw), 2)
        ]

        return cls(
            group_object_number=group_object_number,
            sending_address=byte1 >> 4,
            start_index=byte1 & 0x0F,
            group_address_list=group_address_list,
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.group_object_number <= 0xFF:
            raise ConversionError("Group object number out of range.")
        if not 0 <= self.sending_address <= 0xF:
            raise ConversionError("Sending address out of range.")
        if not 0 <= self.start_index <= 0xF:
            raise ConversionError("Start index out of range.")
        if len(self.group_address_list) > 6:
            raise ConversionError(
                "Group address list must contain at most 6 addresses."
            )

        byte1 = (self.sending_address << 4) | self.start_index
        payload = struct.pack("!BB", self.group_object_number, byte1) + b"".join(
            ga.to_knx() for ga in self.group_address_list
        )

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        addresses = ", ".join(str(ga) for ga in self.group_address_list)
        return (
            f'<LinkResponse group_object_number="{self.group_object_number}" '
            f'sending_address="{self.sending_address}" '
            f'start_index="{self.start_index}" '
            f'group_address_list="{addresses}" />'
        )


@dataclass(slots=True)
class LinkRead(APCIRequest[LinkResponse]):
    """
    LinkRead service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.4.6.1
    A_Link_Read. Reads the Group Addresses linked to a Group Object,
    starting at start_index.

    Payload contains a 1 byte group_object_number and a byte with 4
    reserved bits followed by a 4 bit start_index.
    """

    CODE: ClassVar = APCIExtendedService.LINK_READ

    group_object_number: int
    start_index: int = 0

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 3

    @classmethod
    def from_knx(cls, raw: bytes) -> LinkRead:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 4:
            raise ConversionError(
                f"Invalid length for A_Link_Read in CEMI: {raw.hex()}"
            )
        group_object_number, byte1 = struct.unpack("!BB", raw[2:])

        return cls(group_object_number=group_object_number, start_index=byte1 & 0x0F)

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.group_object_number <= 0xFF:
            raise ConversionError("Group object number out of range.")
        if not 0 <= self.start_index <= 0xF:
            raise ConversionError("Start index out of range.")

        payload = struct.pack("!BB", self.group_object_number, self.start_index)

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            f'<LinkRead group_object_number="{self.group_object_number}" '
            f'start_index="{self.start_index}" />'
        )


def _pack_group_prop_value_header(
    object_type: int, object_instance: int, property_id: int
) -> bytes:
    """
    Serialize the A_GroupPropValue* ASDU header.

    16 bit object_type, 8 bit object_instance, 8 bit property_id. See
    KNX v01.02.02 - Logical Tag Extended 10.01 - §7.6.4.
    """
    if not 0 <= object_type <= 0xFFFF:
        raise ConversionError("Object type out of range.")
    if not 0 <= object_instance <= 0xFF:
        raise ConversionError("Object instance out of range.")
    if not 0 <= property_id <= 0xFF:
        raise ConversionError("Property ID out of range.")
    return struct.pack("!HBB", object_type, object_instance, property_id)


def _unpack_group_prop_value_header(raw: bytes) -> tuple[int, int, int]:
    """
    Parse the A_GroupPropValue* ASDU header.

    `raw` shall be the complete APDU (raw[2:4] is the 16 bit
    object_type, raw[4] is the 8 bit object_instance, raw[5] is the 8
    bit property_id). See KNX v01.02.02 - Logical Tag Extended 10.01 -
    §7.6.4.
    """
    object_type = (raw[2] << 8) | raw[3]
    object_instance = raw[4]
    property_id = raw[5]
    return object_type, object_instance, property_id


@dataclass(slots=True)
class GroupPropValueRead(APCI):
    """
    GroupPropValueRead service.

    See KNX v01.02.02 - Logical Tag Extended 10.01 - §7.6.4
    A_GroupPropValue_Read. Not part of KNX v02.01.01 - Application Layer
    03.03.07 - defined in the LTE extension for reading Interface Object
    Server properties via group communication.

    Payload contains a 16 bit object_type, an 8 bit object_instance and
    an 8 bit property_id.
    """

    CODE: ClassVar = APCIExtendedService.GROUP_PROP_VALUE_READ

    object_type: int
    object_instance: int
    property_id: int

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 5

    @classmethod
    def from_knx(cls, raw: bytes) -> GroupPropValueRead:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 6:
            raise ConversionError(
                f"Invalid length for A_GroupPropValue_Read in CEMI: {raw.hex()}"
            )
        object_type, object_instance, property_id = _unpack_group_prop_value_header(raw)

        return cls(
            object_type=object_type,
            object_instance=object_instance,
            property_id=property_id,
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        payload = _pack_group_prop_value_header(
            self.object_type, self.object_instance, self.property_id
        )

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            f'<GroupPropValueRead object_type="{self.object_type}" '
            f'object_instance="{self.object_instance}" '
            f'property_id="{self.property_id}" />'
        )


@dataclass(slots=True)
class GroupPropValueResponse(APCI):
    """
    GroupPropValueResponse service.

    See KNX v01.02.02 - Logical Tag Extended 10.01 - §7.6.4
    A_GroupPropValue_Response (defined alongside A_GroupPropValue_Read).

    Same header as GroupPropValueRead (16 bit object_type, 8 bit
    object_instance, 8 bit property_id), followed by variable-length
    data.
    """

    CODE: ClassVar = APCIExtendedService.GROUP_PROP_VALUE_RESPONSE

    object_type: int
    object_instance: int
    property_id: int
    data: bytes = b""

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 5 + len(self.data)

    @classmethod
    def from_knx(cls, raw: bytes) -> GroupPropValueResponse:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 6:
            raise ConversionError(
                f"Invalid length for A_GroupPropValue_Response in CEMI: {raw.hex()}"
            )
        object_type, object_instance, property_id = _unpack_group_prop_value_header(raw)

        return cls(
            object_type=object_type,
            object_instance=object_instance,
            property_id=property_id,
            data=raw[6:],
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        payload = _pack_group_prop_value_header(
            self.object_type, self.object_instance, self.property_id
        )

        return encode_cmd_and_payload(self.CODE, appended_payload=payload + self.data)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            f'<GroupPropValueResponse object_type="{self.object_type}" '
            f'object_instance="{self.object_instance}" '
            f'property_id="{self.property_id}" data="{self.data.hex()}" />'
        )


@dataclass(slots=True)
class GroupPropValueWrite(APCI):
    """
    GroupPropValueWrite service.

    See KNX v01.02.02 - Logical Tag Extended 10.01 - §7.6.5
    A_GroupPropValue_Write.

    Same payload as GroupPropValueResponse: a 16 bit object_type, an 8
    bit object_instance, an 8 bit property_id and variable-length data.
    """

    CODE: ClassVar = APCIExtendedService.GROUP_PROP_VALUE_WRITE

    object_type: int
    object_instance: int
    property_id: int
    data: bytes = b""

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 5 + len(self.data)

    @classmethod
    def from_knx(cls, raw: bytes) -> GroupPropValueWrite:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 6:
            raise ConversionError(
                f"Invalid length for A_GroupPropValue_Write in CEMI: {raw.hex()}"
            )
        object_type, object_instance, property_id = _unpack_group_prop_value_header(raw)

        return cls(
            object_type=object_type,
            object_instance=object_instance,
            property_id=property_id,
            data=raw[6:],
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        payload = _pack_group_prop_value_header(
            self.object_type, self.object_instance, self.property_id
        )

        return encode_cmd_and_payload(self.CODE, appended_payload=payload + self.data)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            f'<GroupPropValueWrite object_type="{self.object_type}" '
            f'object_instance="{self.object_instance}" '
            f'property_id="{self.property_id}" data="{self.data.hex()}" />'
        )


@dataclass(slots=True)
class GroupPropValueInfoReport(APCI):
    """
    GroupPropValueInfoReport service.

    See KNX v01.02.02 - Logical Tag Extended 10.01 - §7.6.6
    A_GroupPropValue_InfoReport.

    Same payload as GroupPropValueResponse: a 16 bit object_type, an 8
    bit object_instance, an 8 bit property_id and variable-length data.
    """

    CODE: ClassVar = APCIExtendedService.GROUP_PROP_VALUE_INFO_REPORT

    object_type: int
    object_instance: int
    property_id: int
    data: bytes = b""

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 5 + len(self.data)

    @classmethod
    def from_knx(cls, raw: bytes) -> GroupPropValueInfoReport:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 6:
            raise ConversionError(
                f"Invalid length for A_GroupPropValue_InfoReport in CEMI: {raw.hex()}"
            )
        object_type, object_instance, property_id = _unpack_group_prop_value_header(raw)

        return cls(
            object_type=object_type,
            object_instance=object_instance,
            property_id=property_id,
            data=raw[6:],
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        payload = _pack_group_prop_value_header(
            self.object_type, self.object_instance, self.property_id
        )

        return encode_cmd_and_payload(self.CODE, appended_payload=payload + self.data)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            f'<GroupPropValueInfoReport object_type="{self.object_type}" '
            f'object_instance="{self.object_instance}" '
            f'property_id="{self.property_id}" data="{self.data.hex()}" />'
        )


@dataclass(slots=True)
class DomainAddressSerialNumberResponse(APCI):
    """
    DomainAddressSerialNumberResponse service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.3.6
    A_DomainAddressSerialNumber_Response (defined alongside
    A_DomainAddressSerialNumber_Read).

    Payload is a 6 octet serial followed by a 2 octet (KNX-PL110) or 6
    octet (KNX-RF) domain_address.
    """

    CODE: ClassVar = APCIExtendedService.DOMAIN_ADDRESS_SERIAL_NUMBER_RESPONSE

    serial: bytes
    domain_address: bytes

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 7 + len(self.domain_address)

    @classmethod
    def from_knx(cls, raw: bytes) -> DomainAddressSerialNumberResponse:
        """Parse/deserialize from KNX/IP raw data."""
        domain_address = raw[8:]
        if len(raw) < 8 or len(domain_address) not in (2, 6):
            raise ConversionError(
                "Invalid length for A_DomainAddressSerialNumber_Response in "
                f"CEMI: {raw.hex()}"
            )

        return cls(serial=raw[2:8], domain_address=domain_address)

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if len(self.serial) != 6:
            raise ConversionError("Serial must be 6 bytes.")
        if len(self.domain_address) not in (2, 6):
            raise ConversionError(
                "Domain address must be 2 (KNX-PL110) or 6 (KNX-RF) octets long."
            )

        return encode_cmd_and_payload(
            self.CODE, appended_payload=self.serial + self.domain_address
        )

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            f'<DomainAddressSerialNumberResponse serial="{self.serial.hex()}" '
            f'domain_address="{self.domain_address.hex()}" />'
        )


@dataclass(slots=True)
class DomainAddressSerialNumberRead(
    APCIBroadcastRequest[DomainAddressSerialNumberResponse]
):
    """
    DomainAddressSerialNumberRead service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.3.6
    A_DomainAddressSerialNumber_Read. Open media specific service -
    identifies the target by its unique 6 octet KNX Serial Number
    rather than an address.

    Payload is a 6 octet serial.
    """

    CODE: ClassVar = APCIExtendedService.DOMAIN_ADDRESS_SERIAL_NUMBER_READ

    serial: bytes

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 7

    @classmethod
    def from_knx(cls, raw: bytes) -> DomainAddressSerialNumberRead:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) != 8:
            raise ConversionError(
                f"Invalid length for A_DomainAddressSerialNumber_Read in CEMI: {raw.hex()}"
            )
        (serial,) = struct.unpack("!6s", raw[2:])
        return cls(serial=serial)

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if len(self.serial) != 6:
            raise ConversionError("Serial must be 6 bytes.")

        payload = struct.pack("!6s", self.serial)

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<DomainAddressSerialNumberRead serial="{self.serial.hex()}" />'


@dataclass(slots=True)
class DomainAddressSerialNumberWrite(APCI):
    """
    DomainAddressSerialNumberWrite service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.3.7
    A_DomainAddressSerialNumber_Write.

    Payload is a 6 octet serial followed by a domain_address of one of:
    - 2 octets (KNX-PL110)
    - 6 octets (KNX-RF)
    - 4 octets (IP multicast address, KNXnet/IP only)
    - 4 octets (IP multicast address) + a 1 octet
      routing_security_version + a 16 octet backbone_key, for KNX IP
      Secure. `routing_security_version` and `backbone_key` are only
      valid together with a 4 octet domain_address and are otherwise
      `None`.
    """

    CODE: ClassVar = APCIExtendedService.DOMAIN_ADDRESS_SERIAL_NUMBER_WRITE

    serial: bytes
    domain_address: bytes
    routing_security_version: int | None = None
    backbone_key: bytes | None = None

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        secure_length = 17 if self.routing_security_version is not None else 0
        return 7 + len(self.domain_address) + secure_length

    @classmethod
    def from_knx(cls, raw: bytes) -> DomainAddressSerialNumberWrite:
        """Parse/deserialize from KNX/IP raw data."""
        remainder = raw[8:]
        if len(raw) < 8 or len(remainder) not in (2, 4, 6, 21):
            raise ConversionError(
                "Invalid length for A_DomainAddressSerialNumber_Write in "
                f"CEMI: {raw.hex()}"
            )
        serial = raw[2:8]

        if len(remainder) == 21:
            return cls(
                serial=serial,
                domain_address=remainder[:4],
                routing_security_version=remainder[4],
                backbone_key=remainder[5:21],
            )
        return cls(serial=serial, domain_address=remainder)

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if len(self.serial) != 6:
            raise ConversionError("Serial must be 6 bytes.")
        if len(self.domain_address) not in (2, 4, 6):
            raise ConversionError(
                "Domain address must be 2 (KNX-PL110), 4 (IP multicast) or "
                "6 (KNX-RF) octets long."
            )

        payload = self.serial + self.domain_address

        if self.routing_security_version is not None or self.backbone_key is not None:
            if len(self.domain_address) != 4:
                raise ConversionError(
                    "Routing security version and backbone key are only valid "
                    "with a 4 octet (IP multicast) domain address."
                )
            if self.routing_security_version is None or self.backbone_key is None:
                raise ConversionError(
                    "Routing security version and backbone key must be set together."
                )
            if not 0 <= self.routing_security_version <= 0xFF:
                raise ConversionError("Routing security version out of range.")
            if len(self.backbone_key) != 16:
                raise ConversionError("Backbone key must be 16 bytes.")
            payload += bytes([self.routing_security_version]) + self.backbone_key

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            f'<DomainAddressSerialNumberWrite serial="{self.serial.hex()}" '
            f'domain_address="{self.domain_address.hex()}" '
            f'routing_security_version="{self.routing_security_version}" '
            f'backbone_key="{self.backbone_key.hex() if self.backbone_key else None}" />'
        )


@dataclass(slots=True)
class FileStreamInfoReport(APCI):
    """
    FileStreamInfoReport service.

    See KNX v02.01.01 - Application Layer 03.03.07 - §3.4.2.3
    A_FileStream_InfoReport. Unconfirmed - sends one file block to a
    remote File Server client.

    Payload contains a byte with a 4 bit file_handle followed by a 4
    bit file_block_seq_number, and a variable-length file_block.
    """

    CODE: ClassVar = APCIExtendedService.FILE_STREAM_INFO_REPORT

    file_handle: int
    file_block_seq_number: int
    file_block: bytes = b""

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 2 + len(self.file_block)

    @classmethod
    def from_knx(cls, raw: bytes) -> FileStreamInfoReport:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 3:
            raise ConversionError(
                f"Invalid length for A_FileStream_InfoReport in CEMI: {raw.hex()}"
            )
        byte0 = raw[2]

        return cls(
            file_handle=byte0 >> 4,
            file_block_seq_number=byte0 & 0x0F,
            file_block=raw[3:],
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        if not 0 <= self.file_handle <= 0xF:
            raise ConversionError("File handle out of range.")
        if not 0 <= self.file_block_seq_number <= 0xF:
            raise ConversionError("File block sequence number out of range.")

        byte0 = (self.file_handle << 4) | self.file_block_seq_number
        payload = bytes([byte0]) + self.file_block

        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            f'<FileStreamInfoReport file_handle="{self.file_handle}" '
            f'file_block_seq_number="{self.file_block_seq_number}" '
            f'file_block="{self.file_block.hex()}" />'
        )


@dataclass(slots=True)
class SecureAPDU(APCI):
    """SecureAPDU service."""

    CODE: ClassVar = APCIExtendedService.APCI_SEC

    scf: SecurityControlField
    secured_data: SecureData

    def calculated_length(self) -> int:
        """Get length of APCI payload."""
        return 2 + len(self.secured_data)

    @classmethod
    def from_knx(cls, raw: bytes) -> SecureAPDU:
        """Parse/deserialize from KNX/IP raw data."""
        if len(raw) < 13:
            raise ConversionError(f"Invalid length for A_Sec in CEMI: {raw.hex()}")
        return cls(
            scf=SecurityControlField.from_knx(raw[2]),
            secured_data=SecureData.from_knx(raw[3:]),
        )

    def to_knx(self) -> bytearray:
        """Serialize to KNX/IP raw data."""
        payload = self.scf.to_knx() + self.secured_data.to_knx()
        return encode_cmd_and_payload(self.CODE, appended_payload=payload)

    def __str__(self) -> str:
        """Return object as readable string."""
        return f'<SecureAPDU scf="{self.scf}" secured_data={self.secured_data!r} />'
