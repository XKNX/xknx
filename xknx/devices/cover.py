"""
Module for managing a cover via KNX.

It provides functionality for

* moving cover up/down or to a specific position
* reading the current state from KNX bus.
* Cover will also predict the current position.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
import logging
from typing import TYPE_CHECKING, Any, Final

from xknx.core import Task
from xknx.remote_value import (
    GroupAddressesType,
    RemoteValue,
    RemoteValueScaling,
    RemoteValueStep,
    RemoteValueSwitch,
    RemoteValueUpDown,
)

from .device import Device, DeviceCallbackType
from .travelcalculator import TravelCalculator, TravelStatus

if TYPE_CHECKING:
    from xknx.telegram import GroupValueTelegram, Telegram
    from xknx.xknx import XKNX

logger = logging.getLogger("xknx.log")


DEFAULT_TRAVEL_TIME: Final = 25
TRAVELING_CALLBACK_INTERVAL: Final = 1


class Cover(Device):
    """Class for managing a cover."""

    # number of own up/down telegrams remembered until they are processed
    _UPDOWN_TELEGRAMS_MAX: Final = 16

    def __init__(
        self,
        xknx: XKNX,
        *,
        name: str | None = None,
        group_address_long: GroupAddressesType = None,
        group_address_short: GroupAddressesType = None,
        group_address_stop: GroupAddressesType = None,
        group_address_position: GroupAddressesType = None,
        group_address_position_state: GroupAddressesType = None,
        group_address_angle: GroupAddressesType = None,
        group_address_angle_state: GroupAddressesType = None,
        group_address_locked_state: GroupAddressesType = None,
        sync_state: bool | int | float | str = True,
        travel_time_down: float = DEFAULT_TRAVEL_TIME,
        travel_time_up: float = DEFAULT_TRAVEL_TIME,
        invert_updown: bool = False,
        invert_position: bool = False,
        invert_angle: bool = False,
        device_updated_cb: DeviceCallbackType[Cover] | None = None,
    ) -> None:
        """Initialize Cover class."""
        super().__init__(xknx, name=name, device_updated_cb=device_updated_cb)
        # self.after_update for position changes is called after updating the
        # travelcalculator (in process_group_write and set_*) - angle changes
        # are updated from RemoteValue objects
        self.updown = RemoteValueUpDown(
            xknx,
            group_address_long,
            device_name=self.name,
            after_update_cb=None,
            invert=invert_updown,
        )

        self.step = RemoteValueStep(
            xknx,
            group_address_short,
            device_name=self.name,
            after_update_cb=self.after_update,
            invert=invert_updown,
        )

        self.stop_ = RemoteValueSwitch(
            xknx,
            group_address=group_address_stop,
            sync_state=False,
            device_name=self.name,
            after_update_cb=None,
        )

        position_range_from = 100 if invert_position else 0
        position_range_to = 0 if invert_position else 100
        self.position_current = RemoteValueScaling(
            xknx,
            group_address_state=group_address_position_state,
            sync_state=sync_state,
            device_name=self.name,
            feature_name="Position",
            after_update_cb=self._current_position_from_rv,
            range_from=position_range_from,
            range_to=position_range_to,
        )
        self.position_target = RemoteValueScaling(
            xknx,
            group_address=group_address_position,
            device_name=self.name,
            feature_name="Target position",
            after_update_cb=self._target_position_from_rv,
            range_from=position_range_from,
            range_to=position_range_to,
        )

        angle_range_from = 100 if invert_angle else 0
        angle_range_to = 0 if invert_angle else 100
        self.angle = RemoteValueScaling(
            xknx,
            group_address_angle,
            group_address_angle_state,
            sync_state=sync_state,
            device_name=self.name,
            feature_name="Tilt angle",
            after_update_cb=self.after_update,
            range_from=angle_range_from,
            range_to=angle_range_to,
        )

        self.locked = RemoteValueSwitch(
            xknx,
            group_address_state=group_address_locked_state,
            sync_state=sync_state,
            device_name=self.name,
            feature_name="Locked",
            after_update_cb=self.after_update,
        )

        self.travel_time_down = travel_time_down
        self.travel_time_up = travel_time_up
        self.travelcalculator = TravelCalculator(travel_time_down, travel_time_up)

        self._auto_stop_task = Task(
            name=f"cover.auto_stopper_{id(self)}",
            target=self._auto_stop,
        )
        # up/down telegrams sent by this device that were not processed yet - in
        # the order they were sent
        self._updown_telegrams: list[Telegram] = []
        # the up/down telegram of `set_position()` the auto stopper was started for,
        # until it is processed. Processing it or an up/down telegram sent before it
        # shall not cancel the auto stopper.
        self._auto_stop_telegram: Telegram | None = None
        self._periodic_update_task = Task(
            name=f"cover.periodic_update_{id(self)}",
            target=self._periodic_updater,
        )
        self._travel_direction_tilt: TravelStatus | None = None

    def _iter_remote_values(self) -> Iterator[RemoteValue[Any]]:
        """Iterate the devices RemoteValue classes."""
        yield self.updown
        yield self.step
        yield self.stop_
        yield self.position_current
        yield self.position_target
        yield self.angle
        yield self.locked

    def async_remove_tasks(self) -> None:
        """Remove async tasks of device."""
        self.xknx.task_registry.remove_task(self._auto_stop_task)
        self._auto_stop_telegram = None
        self._updown_telegrams.clear()
        self.xknx.task_registry.remove_task(self._periodic_update_task)

    async def set_down(self) -> None:
        """Move cover down."""
        if self.updown.writable:
            self._send_updown(RemoteValueUpDown.Direction.DOWN)
            self._travel_direction_tilt = None
            self._start_position_update(
                target_position=self.travelcalculator.position_closed
            )
        elif self.position_target.writable:
            self.position_target.set(self.travelcalculator.position_closed)

    async def set_up(self) -> None:
        """Move cover up."""
        if self.updown.writable:
            self._send_updown(RemoteValueUpDown.Direction.UP)
            self._travel_direction_tilt = None
            self._start_position_update(
                target_position=self.travelcalculator.position_open
            )
        elif self.position_target.writable:
            self.position_target.set(self.travelcalculator.position_open)

    async def set_short_down(self) -> None:
        """Move cover short down."""
        self.step.increase()

    async def set_short_up(self) -> None:
        """Move cover short up."""
        self.step.decrease()

    async def stop(self) -> None:
        """Stop cover."""
        if self.stop_.writable:
            self.stop_.on()
        elif self.step.writable:
            if TravelStatus.DIRECTION_UP in (
                self.travelcalculator.travel_direction,
                self._travel_direction_tilt,
            ):
                self.step.decrease()
            elif TravelStatus.DIRECTION_DOWN in (
                self.travelcalculator.travel_direction,
                self._travel_direction_tilt,
            ):
                self.step.increase()
        else:
            logger.warning("Stop not supported for device %s", self.get_name())
            return
        self._travel_direction_tilt = None
        self._stop_position_update()

    async def set_position(self, position: int) -> None:
        """Move cover to a desginated position."""
        if self.position_target.writable:
            self.position_target.set(position)
            return
        # No direct positioning group address defined
        # fully open or close is always possible even if current position is not known
        current_position = self.travelcalculator.current_position()
        if current_position is None:
            if position == self.travelcalculator.position_open:
                self._send_updown(RemoteValueUpDown.Direction.UP)
            elif position == self.travelcalculator.position_closed:
                self._send_updown(RemoteValueUpDown.Direction.DOWN)
            else:
                logger.warning(
                    "Current position unknown. Initialize cover by moving to end position."
                )
                return
            self._start_position_update(target_position=position)
            return
        if position < current_position:
            telegram = self._send_updown(RemoteValueUpDown.Direction.UP)
        elif position > current_position:
            telegram = self._send_updown(RemoteValueUpDown.Direction.DOWN)
        else:
            return  # already in position
        self._start_position_update(target_position=position)
        if self.supports_stop:
            # If device does not support positioning, we stop the device when position is reached
            self._start_auto_stopper(current_position, position, telegram)

    def _send_updown(self, direction: RemoteValueUpDown.Direction) -> Telegram | None:
        """Send an up/down telegram and remember it until it is processed."""
        telegram = self.updown.send_raw(self.updown.to_knx(direction))
        if telegram is not None:
            self._updown_telegrams.append(telegram)
            # telegrams that were never sent (eg. while disconnected) are only
            # removed when a later one is processed - don't collect them endlessly
            del self._updown_telegrams[: -self._UPDOWN_TELEGRAMS_MAX]
        return telegram

    def _start_position_update(self, target_position: int) -> None:
        """Start the travel calculator and run device callbacks."""
        self.travelcalculator.start_travel(target_position)
        self.after_update()
        if self.travelcalculator.is_traveling():
            # restarts when already running
            self.xknx.task_registry.start_task(self._periodic_update_task)

    async def _periodic_updater(self) -> None:
        """Run callback periodically while traveling."""
        while self.travelcalculator.is_traveling():
            await asyncio.sleep(TRAVELING_CALLBACK_INTERVAL)
            if self.travelcalculator.is_traveling():
                # else _stop_position_update will call after_update a second time
                self.after_update()
        self._stop_position_update()

    def _stop_position_update(self) -> None:
        """Stop the travel calculator and periodic device callbacks."""
        if not self.travelcalculator.position_reached():
            self.travelcalculator.stop()
        self._periodic_update_task.cancel()
        self.after_update()

    def _start_auto_stopper(
        self,
        current_position: int,
        target_position: int,
        updown_telegram: Telegram | None,
    ) -> None:
        """Start or restart the auto stopper task for the sent `updown_telegram`."""
        # Unless traveling to fully open or fully closed state, send stop command
        if target_position in (
            self.travelcalculator.position_open,
            self.travelcalculator.position_closed,
        ):
            return

        stop_in_seconds = self.travelcalculator.calculate_travel_time(
            from_position=current_position, to_position=target_position
        )
        self._auto_stop_task.wait_before_start = stop_in_seconds
        self.xknx.task_registry.start_task(self._auto_stop_task)
        self._auto_stop_telegram = updown_telegram

    async def _auto_stop(self) -> None:
        """Stop the cover when the auto stopper has elapsed."""
        self._auto_stop_telegram = None
        await self.stop()

    def _cancel_auto_stopper(self) -> None:
        """Cancel the auto stopper task."""
        self._auto_stop_task.cancel()
        self._auto_stop_telegram = None

    def _updown_keeps_auto_stopper(self, telegram: GroupValueTelegram) -> bool:
        """
        Return if a processed up/down telegram shall not cancel the auto stopper.

        This is the telegram the auto stopper was started for and every up/down
        telegram this device sent before it - eg. of a previous `set_position()` or
        `set_up()` call that was still queued. Any other up/down telegram - from
        the bus, or sent by this device later - is a new command.
        """
        own_index = next(
            (
                index
                for index, own_telegram in enumerate(self._updown_telegrams)
                if own_telegram is telegram
            ),
            None,
        )
        if own_index is None:
            return False
        # telegrams are processed in the order they were sent - the ones sent
        # before this one that are still here were never sent to the bus
        del self._updown_telegrams[: own_index + 1]
        if self._auto_stop_telegram is None:
            return False
        if telegram is self._auto_stop_telegram:
            self._auto_stop_telegram = None
            return True
        # sent before the telegram of the auto stopper if that is still to be processed
        return any(
            own_telegram is self._auto_stop_telegram
            for own_telegram in self._updown_telegrams
        )

    def _target_position_from_rv(self, new_target_postion: int) -> None:
        """Update the target position from RemoteValue (Callback)."""
        self._start_position_update(target_position=new_target_postion)

    def _current_position_from_rv(self, new_position: int) -> None:
        """Update the current position from RemoteValue (Callback)."""
        position_before_update = self.travelcalculator.current_position()
        if self.is_traveling():
            self.travelcalculator.update_position(new_position)
        else:
            self.travelcalculator.set_position(new_position)
        if (
            position_before_update != self.travelcalculator.current_position()
            and position_before_update is not None  # None on first move
        ):
            # restarts when already running
            self.xknx.task_registry.start_task(self._periodic_update_task)
        # a telegram confirming an unchanged position is new information too - it
        # tells a consumer that the position isn't just an assumption anymore
        self.after_update()

    async def set_angle(self, angle: int) -> None:
        """Move cover to designated angle."""
        if not self.supports_angle:
            logger.warning("Angle not supported for device %s", self.get_name())
            return

        current_angle = self.current_angle()
        self._travel_direction_tilt = (
            TravelStatus.DIRECTION_DOWN
            if current_angle is not None and angle >= current_angle
            else TravelStatus.DIRECTION_UP
        )

        self.angle.set(angle)

    async def sync(self, wait_for_result: bool = False) -> None:
        """Read states of device from KNX bus."""
        await self.position_current.read_state(wait_for_result=wait_for_result)
        await self.angle.read_state(wait_for_result=wait_for_result)

    def process_group_write(self, telegram: GroupValueTelegram) -> None:
        """Process incoming and outgoing GROUP WRITE telegram."""
        # call after_update to account for travelcalculator changes
        if self.updown.process(telegram):
            if not self._updown_keeps_auto_stopper(telegram):
                self._cancel_auto_stopper()
            if (
                not self.is_opening()
                and self.updown.value == RemoteValueUpDown.Direction.UP
            ):
                self._start_position_update(
                    target_position=self.travelcalculator.position_open
                )
            elif (
                not self.is_closing()
                and self.updown.value == RemoteValueUpDown.Direction.DOWN
            ):
                self._start_position_update(
                    target_position=self.travelcalculator.position_closed
                )
        # stop from bus
        if self.stop_.process(telegram) or self.step.process(telegram):
            self._cancel_auto_stopper()
            if self.is_traveling():
                self._stop_position_update()

        self.position_current.process(telegram, always_callback=True)
        self.position_target.process(telegram, always_callback=True)
        self.angle.process(telegram)
        self.locked.process(telegram)

    def current_position(self) -> int | None:
        """Return current position of cover."""
        return self.travelcalculator.current_position()

    def current_angle(self) -> int | None:
        """Return current tilt angle of cover."""
        return self.angle.value

    def is_locked(self) -> bool | None:
        """Return if the cover is currently locked for manual movement."""
        return self.locked.value

    def is_traveling(self) -> bool:
        """Return if cover is traveling at the moment."""
        return self.travelcalculator.is_traveling()

    def remaining_travel_time(self) -> float:
        """Return the estimated seconds until the designated position is reached. 0 if not traveling."""
        return self.travelcalculator.remaining_travel_time()

    def position_reached(self) -> bool:
        """Return if cover has reached its final position."""
        return self.travelcalculator.position_reached()

    def is_open(self) -> bool:
        """Return if cover is open."""
        return self.travelcalculator.is_open()

    def is_closed(self) -> bool:
        """Return if cover is closed."""
        return self.travelcalculator.is_closed()

    def is_opening(self) -> bool:
        """Return if the cover is opening or not."""
        return self.travelcalculator.is_opening()

    def is_closing(self) -> bool:
        """Return if the cover is closing or not."""
        return self.travelcalculator.is_closing()

    @property
    def supports_stop(self) -> bool:
        """Return if cover supports manual stopping."""
        return self.stop_.writable or self.step.writable

    @property
    def supports_locked(self) -> bool:
        """Return if cover supports locking."""
        return self.locked.initialized

    @property
    def supports_position(self) -> bool:
        """Return if cover supports direct positioning."""
        return self.position_target.initialized

    @property
    def supports_angle(self) -> bool:
        """Return if cover supports tilt angle."""
        return self.angle.initialized

    def __str__(self) -> str:
        """Return object as readable string."""
        return (
            f'<Cover name="{self.name}" '
            f"updown={self.updown.group_addr_str()} "
            f"step={self.step.group_addr_str()} "
            f"stop_={self.stop_.group_addr_str()} "
            f"position_current={self.position_current.group_addr_str()} "
            f"position_target={self.position_target.group_addr_str()} "
            f"angle={self.angle.group_addr_str()} "
            f"locked={self.locked.group_addr_str()} "
            f'travel_time_down="{self.travel_time_down}" '
            f'travel_time_up="{self.travel_time_up}" '
            "/>"
        )
