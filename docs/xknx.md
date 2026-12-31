---
layout: default
title: XKNX Object
nav_order: 3
---

# [](#header-1)The XKNX Object

# [](#header-2)Overview

The `XKNX()` object is the core element of any XKNX installation. It should be only initialized once per implementation. The XKNX object is responsible for:

- connecting to a KNX/IP device and managing the connection
- processing all incoming KNX telegrams
- organizing all connected devices and keeping their state
- updating all connected devices from time to time
- keeping the global configuration

# [](#header-2)Initialization

```python
xknx = XKNX(
    address_format=GroupAddressType.LONG,
    connection_state_changed_cb=None,
    telegram_received_cb=None,
    device_updated_cb=None,
    rate_limit=0,
    multicast_group=DEFAULT_MCAST_GRP,
    multicast_port=DEFAULT_MCAST_PORT,
    log_directory=None,
    state_updater=False,
    daemon_mode=False,
    connection_config=ConnectionConfig(),
)
```

The constructor of the XKNX object takes several parameters:

- `address_format` may be used to specify the type of group addresses to use. Possible values are:
  - FREE: integer or hex representation
  - SHORT: representation like '1/34' without middle groups
  - LONG: representation like '1/2/34' with middle groups
- `connection_state_changed_cb` is a callback which is called every time the connection state to the gateway changes. See [callbacks](#callbacks) documentation for details.
- `telegram_received_cb` is a callback which is called after every received KNX telegram. See [callbacks](#callbacks) documentation for details.
- `device_updated_cb` is a callback after a [XKNX device](#devices) was updated. See [callbacks](#callbacks) documentation for details.
- `rate_limit` in telegrams per second - can be used to limit the outgoing traffic to the KNX/IP interface by the telegram queue. `0` disables rate limiter. Disabled by default.
- `multicast_group` is the multicast group used for discovery - can be used to override the default multicast address (`224.0.23.12`)
- `multicast_port` is the multicast port used for discovery - can be used to override the default multicast port (`3671`)
- `log_directory` is the path to the log directory - when set to a valid directory we log to a dedicated file in this directory called `xknx.log`. The log files are rotated each night and will exist for 7 days. After that the oldest one will be deleted.
- `state_updater` is used to set the default state-updating mechanism used by devices. `False` to  disable state-updating by default, `True` to use default 60 minutes expire-interval, a number between 2 to 1440 to configure expire-time or a string "expire 50", "every 90" for strict periodically update or "init" for update when a connection is established. Default: `False`.
- if `daemon_mode` is set, start will only stop if Control-X is pressed. This function is useful for using XKNX as a daemon, e.g. for using the callback functions or using the internal action logic.
- `connection_config` replaces a ConnectionConfig() that was read from a yaml config file.

# [](#header-2)Connection configuration

```python
from xknx.io import ConnectionConfig, ConnectionType, SecureConfig

secure_config = SecureConfig(
    knxkeys_file_path="/Users/me/xknx/Keyfile.knxkeys",
    knxkeys_password="secret",
)
connection_config = ConnectionConfig(
    connection_type=ConnectionType.TUNNELING_TCP_SECURE,
    gateway_ip="10.1.0.123",
    individual_address="1.0.240",
    secure_config=secure_config,
)
xknx = XKNX(connection_config=connection_config)
```

An explicit connection configuration can be used. In this case a `connection_type` other than `ConnectionType.AUTOMATIC` shall be passed.
KNX Data Secure credentials are sourced from a keyfile exported from ETS.
IP Secure keys can be configured directly or sourced from a keyfile.

A specific tunnel endpoint can be requested by setting `individual_address`.
For AUTOMATIC connections this setting selects a host from a given keyfile.
For TCP TUNNELING connections this setting requests a tunnel to that individual address.
For SECURE tunnels this setting selects an interface from a given keyfile.

## KNX USB interfaces

```python
from xknx.io import ConnectionConfig, ConnectionType, USBConfig
from xknx.io.usb import find_usb_interfaces

print(find_usb_interfaces())  # the KNX USB interfaces connected to this host
connection_config = ConnectionConfig(
    connection_type=ConnectionType.USB,
    usb_config=USBConfig(serial_number="00C501053FB2"),
)
xknx = XKNX(connection_config=connection_config)
```

KNX USB interfaces need the optional `hidapi` package: `pip install xknx[usb]`. They work without a special driver on Windows, Linux and macOS; on Linux the user needs access to the interface's `/dev/hidraw*` (or `/dev/bus/usb`) device, e.g. through a udev rule. An interface that can't be opened through `/dev/hidraw*` is opened through libusb (`/dev/bus/usb`) where that is allowed. `find_usb_interfaces()` blocks while the operating system enumerates the USB devices; from an event loop call it through `loop.run_in_executor()`. On macOS hidapi has to be shut down at exit while the thread that imported it is still running, else the interpreter crashes then; xknx therefore imports it on a thread of its own that is kept until the interpreter exits. That only helps when xknx is the first to import `hid` in the process.

Without a `USBConfig` the first known KNX USB interface is used. `vendor_id` and `product_id` select an interface, also one that is not among the known ones, `serial_number` one of several, and `path` the one at a hidapi device path - `path` alone also selects one that is not among the known ones. An unplugged interface is connected again when it is back (`auto_reconnect`), also on another USB port; of several identical interfaces without a serial number, the one at the old path is preferred, else the first one found is used.

cEMI is used where the interface supports it, else EMI2 or EMI1 (older interfaces, standard frames only; cEMI and EMI1 have been tested with interfaces, EMI2 has not). On connect the interface is switched to the data link layer, and its own individual address becomes `xknx.current_address` (a cEMI interface whose address can't be read gives it in its first confirmation). This is the address stored in the interface, which may still be the one of another installation: it has to be unique and belong to the line the interface is connected to, else answers of devices in other lines don't reach it. xknx only reads the address; set it with the software the installation is commissioned with. An EMI1/EMI2 interface is switched back to its normal mode on disconnect, or restarted when its mode before isn't known. While the interface reports no bus connection, the connection state is DISCONNECTED and telegrams can't be sent. `xknx.knxip_interface.usb_interface_info()` returns what the interface reported: individual address, maximum APDU length (informational), supported EMI types, bus connection status, KNX manufacturer code and mask version.

Through a KNX RF interface (mask 2311h) every telegram is sent with the interface's own Domain Address and frame number, which the interface inserts. `usb_interface_info()` reports the `medium` (None when the interface doesn't tell), `rf_domain_address`, the Domain Address the interface uses, and `rf_multi`, whether it operates as a KNX RF Multi device. With `USBConfig(rf_domain_address=...)` (6 octets, not the void `000000000000`) the interface's Domain Address is set to that one on connect when it has another; the change persists in the interface, and the connect fails when it can't be set. `await xknx.knxip_interface.set_usb_rf_domain_address(...)` sets it on the open connection, and a reconnect sets it again. In an interface combined with an end device, the end device shares this Domain Address, so it changes with it. `await xknx.knxip_interface.set_usb_rf_multi_type(True)` switches the interface to the KNX RF Multi type (`False`: KNX RF Ready); this is only meant for an interface in its ex-factory state, the value is read back afterwards, and the interface keeps it over a reconnect.

Data Secure needs a cEMI interface: an EMI1/EMI2 interface can't send or receive extended frames, which most Data Secure telegrams need - xknx warns about it on connect. Devices ignore Data Secure telegrams from a sender they don't know, and the source address is part of the MAC: while the interface's individual address is unknown, Data Secure telegrams are not sent (receiving works), and an address that is none of the keyring's interfaces is warned about, as its telegrams may be dropped unless the devices know this address as a sender.

## KNXnet/IP tunnelling server

```python
from xknx.io.server import KNXIPTunnellingServer

async with XKNX(connection_config=connection_config) as xknx:  # e.g. a KNX USB interface
    server = KNXIPTunnellingServer(
        xknx,
        individual_addresses=["1.1.240", "1.1.241", "1.1.242"],
        local_ip="0.0.0.0",
        port=3671,
        name="xknx bridge",
    )
    await server.start()
    print(server.tunnels)  # communication channel, individual address, client of each tunnel
    ...
    await server.stop()
```

The server makes the bus connection of an XKNX instance - usually a KNX USB interface - a KNXnet/IP interface for other tunnelling clients: another xknx, Home Assistant or a commissioning tool connect to it over UDP or TCP. Each tunnel gets one of `individual_addresses`, which must be free addresses of the line. Telegrams of a tunnel are sent through the interface, with the tunnel's address when their source is 0.0.0; the confirmation goes back to that tunnel. Group telegrams from the bus go to every tunnel, point-to-point telegrams only to the tunnel with that address, and a telegram a tunnel or the XKNX instance sends reaches the other tunnels too. The XKNX instance keeps receiving the bus as before and also receives the telegrams of the tunnels.

The server answers searches (also on 224.0.23.12, unless `discovery=False`) and description requests. Its UDP and TCP endpoints are bound to `local_ip`; with a specific `local_ip` a socket of its own receives the searches sent to 224.0.23.12, and only them. `tcp=False` offers UDP only. A tunnel keeps its address slot until it disconnects, also when it sets another address. A tunnel without a heartbeat for 120 seconds is closed, and `stop()` disconnects every client. Each tunnel has a backlog of 32 telegrams waiting for the interface; the tunnels take turns, and a telegram beyond a full backlog is refused (negative confirmation) - over TCP the server stops reading from the client meanwhile. Device management connections read the server's own properties, which are read-only. For an interface in bus monitor mode (`USBTunnel(busmonitor=True)`) pass `busmonitor=True`: then one bus monitor tunnel receives every frame on the bus.

How the server describes itself is set with `device_information=ServerDeviceInformation(...)`: its own individual address (default `xknx.current_address`), the MAC address (the host's) and the serial number (derived from the MAC address), the medium and maximum APDU length (default: what a KNX USB interface reports, else TP1 and 15), the mask version (091Ah) and the manufacturer code.

An interface such as a KNX USB interface receives point-to-point telegrams for its own individual address only, and acknowledges only those on the bus. With `map_point_to_point=True` a tunnel's point-to-point telegrams (e.g. of a commissioning tool) go out with the interface's own address, and the device's answers go back to that tunnel only - not to the XKNX instance. A device belongs to one tunnel until 6 s after its last telegram or a T_Disconnect; meanwhile another tunnel's telegrams to it are refused (negative L_Data.con). This departs from the Tunnelling specification (KNX v01.07.01 - Tunnelling 03.08.04 - §2.2.2), by which a telegram with a source address other than 0.0.0 is sent unchanged, so it is off by default, and ignored for a routing connection, which receives every telegram. As the source address is part of their MAC, a tunnel's point-to-point Data Secure telegrams can't be verified by the device then, and while a tunnel is connected to a device, the XKNX instance's own connection to it gets no answers. Without it, a tunnel through such an interface reaches devices point-to-point when it uses the interface's own address, e.g. a server with `individual_addresses=[xknx.current_address]` and one tunnel.

`xknx.cemi_handler.register_cemi_received_cb()` lets a callback observe every raw cEMI frame received from the interface, e.g. to read the RF medium information of a KNX RF frame with `CEMIFrame.from_knx(raw).info.rf_medium_info()`. It returns the function that unregisters the callback; the callback can't change or stop the handling of the frame.

# [](#header-2)Starting

```python
await xknx.start()
```

`xknx.start()` will search for KNX/IP devices in the network and either build a KNX/IP-Tunnel or open a multicast KNX/IP-Routing connection. `start()` will not take any parameters.

# [](#header-2)Stopping

```python
await xknx.stop()
```

Will disconnect from tunneling devices and stop the different queues.

# [](#header-2)Using XKNX as an asynchronous context manager

You can also use an asynchronous context manager instead of calling `xknx.start()` and `xknx.stop()`:

```python
import asyncio


async def main():
    async with XKNX() as xknx:
        switch = Switch(xknx, name="TestSwitch", group_address="1/1/11")
        xknx.devices.async_add(switch)

        await switch.set_on()


asyncio.run(main())
```

# [](#header-2)Devices

To attach a device to XKNX call `xknx.devices.async_add(device)`. Keep your own reference to the device object to interact with it. When an update via KNX GroupValueWrite or GroupValueResponse was received devices will be updated accordingly.
To remove a device from XKNX call `xknx.devices.async_remove(device)`. This cancels background tasks of that device and disconnects it from receiving new telegrams. Removed devices can be re-added at a later point.
Adding a device object that is already registered, or removing one that isn't, raises a `ValueError`.
Devices are indexed by their group addresses when they are added, so a devices group addresses must not be changed while it is registered.

Example:

```python
switch = Switch(xknx, name="TestSwitch", group_address="1/1/11")
xknx.devices.async_add(switch)

await switch.set_on()
await switch.set_off()
```

# [](#header-2)Callbacks

A callback `telegram_received_cb` will be called for each KNX telegram received by the XKNX daemon. Example:

```python
import asyncio
from xknx import XKNX
from xknx.telegram import Telegram


def telegram_received_cb(telegram: Telegram):
    print("Telegram received: {0}".format(telegram))


async def main():
    xknx = XKNX(telegram_received_cb=telegram_received_cb, daemon_mode=True)
    await xknx.start()
    await xknx.stop()


asyncio.run(main())
```

For all devices stored in the `devices` storage (see [above](#devices)) a callback for each update may be defined:

```python
import asyncio
from xknx import XKNX
from xknx.devices import Device, Switch


def device_updated_cb(device: Device):
    print("Callback received from {0}".format(device.name))


async def main():
    xknx = XKNX(device_updated_cb=device_updated_cb, daemon_mode=True)
    switch = Switch(xknx, name="TestSwitch", group_address="1/1/11")

    await xknx.start()
    await xknx.stop()


asyncio.run(main())
```

A callback `connection_state_changed_cb` will be called every time the connection state to the gateway changes. Example:

```python
import asyncio
from xknx import XKNX
from xknx.core import XknxConnectionState


def connection_state_changed_cb(state: XknxConnectionState):
    print("Callback received with state {0}".format(state.name))


async def main():
    xknx = XKNX(
        connection_state_changed_cb=connection_state_changed_cb, daemon_mode=True
    )
    await xknx.start()
    await xknx.stop()


asyncio.run(main())
```
