"""The connection to one iDotMatrix display."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import time, timedelta
import asyncio
import logging
from typing import Any

from bleak import BleakClient
from bleak.backends.device import BLEDevice
from bleak.exc import BleakError
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection
from idotmatrix import IDotMatrixClient, ScreenSize
from idotmatrix.connection_manager import CommandRejectedError, ConnectionListener, UploadError
from idotmatrix.transport import BleakTransport
from idotmatrix.util.device_info import DeviceInfo

from homeassistant.components import bluetooth
from homeassistant.components.bluetooth import BluetoothReachabilityIntent
from homeassistant.components.bluetooth.match import BluetoothCallbackMatcher
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util

from .const import (
    BETTER_PATH_ADVERTISEMENT_TIMEOUT,
    CLOCK_STYLES,
    DOMAIN,
    HEARTBEAT_INTERVAL,
    MAX_BRIGHTNESS_PERCENT,
    MIN_BRIGHTNESS_PERCENT,
    MODE_CLOCK,
    MODE_CONTENT,
    RECONNECT_MAX_DELAY,
    RECONNECT_MIN_DELAY,
    UPLOAD_PAUSE,
)

_LOGGER = logging.getLogger(__name__)

DEFAULT_PALETTE = [(255, 0, 0), (255, 165, 0), (255, 255, 0), (0, 255, 0), (0, 0, 255), (160, 32, 240)]


def brightness_to_percent(brightness: int) -> int:
    """Home Assistant uses 1-255, the display 5-100 %."""
    percent = round(brightness / 255 * 100)
    return max(MIN_BRIGHTNESS_PERCENT, min(MAX_BRIGHTNESS_PERCENT, percent))


@dataclass
class DeviceState:
    """
    What the integration believes the display shows. The device does not report its state, so this is what was
    sent last (assumed state).
    """

    is_on: bool = True
    brightness: int = 255  # 1-255
    flipped: bool = False
    mode: str | None = None  # what is shown, one of the MODE_ constants

    rgb_color: tuple[int, int, int] | None = None  # the last color of the main light
    effect: str | None = None  # the effect, if the mode is MODE_EFFECT

    clock_style: str = "rgb_swipe_outline"
    clock_show_date: bool = True
    clock_hour24: bool = True
    clock_color: tuple[int, int, int] = (255, 255, 255)

    music_scene: str | None = None

    night_enabled: bool = False
    night_start: time = time(22, 0)
    night_end: time = time(6, 0)
    night_brightness: int = 10  # percent


class IDotMatrixDevice:
    """Wraps the client of the library: connects on demand over the Bluetooth stack of Home Assistant."""

    def __init__(
        self,
        hass: HomeAssistant,
        address: str,
        name: str,
        screen_size: ScreenSize,
        idle_timeout: float,
    ) -> None:
        self.hass = hass
        self.address = address
        self.name = name
        self.screen_size = screen_size
        self.idle_timeout = idle_timeout
        self.state = DeviceState()
        self.firmware_version: str | None = None
        # the UTC offset of the time that was sent to the display last, to notice a switch of summer and winter time
        self._synced_utc_offset: timedelta | None = None
        self._connected = False
        # whether a Bluetooth adapter or proxy sees the display (it was found at the start, or this would fail)
        self._present = True
        # the connection dropped without being closed, or the display vanished while it was not connected: the
        # display may have restarted, so it is unavailable until it is connected and has the assumed state again
        self._link_lost = False
        # the integration closes the connection itself, which is not a lost link
        self._closing = False
        self._reconnect_task: asyncio.Task | None = None
        # the best signal strength each Bluetooth adapter or proxy (by source) received the display's advertisements
        # with, to find the one a connection should go through
        self._best_rssi: dict[str, int] = {}
        # moves the connection to an adapter or proxy that came back, see `async_scanner_added`
        self._better_path_task: asyncio.Task | None = None
        # the task that shows the pictures of a slideshow, as long as there is one
        self.slideshow: asyncio.Task | None = None

        # uploads wait for each other, and for the pause after the last one (loop time, None before the first)
        self._upload_lock = asyncio.Lock()
        self._last_upload_end: float | None = None

        self._cancel_idle: CALLBACK_TYPE | None = None
        self._listeners: list[CALLBACK_TYPE] = []
        self._connected_listeners: list[Callable[[], Awaitable[Any]]] = []

        ble_device = self._ble_device()
        if ble_device is None:
            raise BleakError(self.unreachable_reason())

        self.client = IDotMatrixClient(
            screen_size=screen_size,
            ble_device=ble_device,
            transport_factory=lambda target, on_disconnected: BleakTransport(
                target, on_disconnected, connector=self._connect
            ),
            # Home Assistant handles the signals itself, and takes care of reconnecting
            install_signal_handlers=False,
        )
        self.client.add_connection_listener(
            ConnectionListener(on_connected=self._on_connected, on_disconnected=self._on_disconnected)
        )
        self.set_idle_timeout(idle_timeout)

    def set_idle_timeout(self, idle_timeout: float) -> None:
        """
        Sets after how many seconds without a command the connection is closed. 0 keeps it open, and checks
        that the display is still there, because every new connection makes the display play an animation.
        """
        self.idle_timeout = idle_timeout
        self.client.set_heartbeat(None if idle_timeout else HEARTBEAT_INTERVAL)
        if idle_timeout:
            self._restart_idle_timer()
        else:
            self._stop_idle_timer()

    def set_screen_size(self, screen_size: ScreenSize) -> None:
        """Sets the size of the screen, after it was found out."""
        self.screen_size = screen_size
        self.client.screen_size = screen_size

    # -- connection ---------------------------------------------------------------------------------------------

    def _ble_device(self) -> BLEDevice | None:
        return bluetooth.async_ble_device_from_address(self.hass, self.address, connectable=True)

    def unreachable_reason(self) -> str:
        """Why no Bluetooth adapter or proxy can reach the device right now."""
        return (
            f"Could not find the iDotMatrix display {self.address}: "
            + bluetooth.async_address_reachability_diagnostics(
                self.hass, self.address, BluetoothReachabilityIntent.CONNECTION
            )
        )

    async def _connect(
        self, _target: str | BLEDevice, disconnected_callback: Callable[[BleakClient], None]
    ) -> BleakClient:
        """Connects like Home Assistant wants it: over any adapter or Bluetooth proxy that can reach the device."""
        ble_device = self._ble_device()
        if ble_device is None:
            raise BleakError(self.unreachable_reason())
        return await establish_connection(
            BleakClientWithServiceCache,
            ble_device,
            self.name,
            disconnected_callback,
            ble_device_callback=self._ble_device,
        )

    @callback
    def async_advertised(self, service_info: bluetooth.BluetoothServiceInfoBleak) -> None:
        """An adapter or proxy received an advertisement of the display, which is not connected then."""
        if service_info.connectable:
            self._best_rssi[service_info.source] = max(
                service_info.rssi, self._best_rssi.get(service_info.source, service_info.rssi)
            )
        self.update_ble_device(service_info.device)

    @callback
    def async_scanner_added(self, source: str, connectable: bool) -> None:
        """
        A Bluetooth adapter or proxy was (re)added, f.e. a proxy that restarted. A restarting proxy drops its
        connections, so a display that is connected now is connected through another one, chosen while the proxy was
        away (f.e. one in another room, through which uploads are slow and fail). A connected display doesn't
        advertise, so Home Assistant doesn't notice the better path by itself: if the returning one received the
        display best before, the connection is moved to it.
        """
        if not connectable or not self._connected or not self._best_rssi:
            return
        if max(self._best_rssi, key=self._best_rssi.__getitem__) != source:
            return
        if self._better_path_task is not None and not self._better_path_task.done():
            return
        self._better_path_task = self.hass.async_create_background_task(
            self._async_move_to(source), f"{DOMAIN} move connection {self.address}"
        )

    async def _async_move_to(self, source: str) -> None:
        """
        Connects again, after the upload that runs now (a closed connection would break it), so that Home Assistant
        picks the adapter or proxy with the best signal, once `source` sees the display advertising again.
        """
        async with self._upload_lock:
            if not self._connected:
                # it dropped meanwhile, the next connection picks the best path anyway
                return
            _LOGGER.info("Moving the connection to %s to %s, which reaches it better", self.address, source)
            await self._async_close()

            def _seen_by_source(service_info: bluetooth.BluetoothServiceInfoBleak) -> bool:
                return service_info.source == source

            try:
                await bluetooth.async_process_advertisements(
                    self.hass,
                    _seen_by_source,
                    BluetoothCallbackMatcher(address=self.address, connectable=True),
                    bluetooth.BluetoothScanningMode.PASSIVE,
                    BETTER_PATH_ADVERTISEMENT_TIMEOUT,
                )
            except TimeoutError:
                _LOGGER.debug("%s did not see %s, connecting through any", source, self.address)
            try:
                await self.client.connect()
            except Exception as ex:  # noqa: BLE001
                _LOGGER.debug("Could not connect to %s again: %s", self.address, ex)
                self._lose_link()

    @callback
    def update_ble_device(self, ble_device: BLEDevice) -> None:
        """The scanners found the device again, possibly through another adapter or proxy."""
        self.client.set_ble_device(ble_device)
        self._set_present(True)

    @callback
    def async_gone(self) -> None:
        """No scanner has seen the display for a while: it has no power, or it is out of reach."""
        # a connected display does not advertise, so it is only lost when it vanishes while not connected
        if not self._connected:
            self._lose_link()
        self._present = False
        self.async_state_changed()

    @property
    def available(self) -> bool:
        """
        Whether the display can be reached. A connected display stops advertising, so the scanners lose it while it
        is connected: it is unavailable when it is neither seen nor connected. It is also unavailable after the
        connection dropped (or the display vanished) until it is connected again and has the assumed state, so that
        automations see when it is back (it may have restarted and show something else).
        """
        return (self._present or self._connected) and not self._link_lost

    def _set_present(self, present: bool) -> None:
        was_available = self.available
        self._present = present
        if self.available != was_available:
            self.async_state_changed()

    async def async_disconnect(self) -> None:
        """Closes the connection."""
        self.stop_slideshow()
        if self._better_path_task is not None:
            self._better_path_task.cancel()
            self._better_path_task = None
        self._stop_idle_timer()
        if self._reconnect_task is not None:
            self._reconnect_task.cancel()
            self._reconnect_task = None
        await self._async_close()

    async def _async_close(self) -> None:
        self._closing = True
        try:
            await self.client.disconnect()
        finally:
            self._closing = False

    async def _on_connected(self) -> None:
        _LOGGER.debug("Connected to %s", self.address)
        was_available = self.available
        self._connected = True
        if not was_available:
            self.async_state_changed()
        for listener in self._connected_listeners:
            await listener()

    async def _on_disconnected(self) -> None:
        _LOGGER.debug("Disconnected from %s", self.address)
        self._connected = False
        if not self._closing:
            _LOGGER.info("The connection to %s dropped, reconnecting", self.address)
            self._lose_link()
        self.async_state_changed()

    def _lose_link(self) -> None:
        self._link_lost = True
        if self._reconnect_task is None or self._reconnect_task.done():
            self._reconnect_task = self.hass.async_create_background_task(
                self._async_reconnect(), f"{DOMAIN} reconnect {self.address}"
            )

    async def _async_reconnect(self) -> None:
        """Connects again after a lost link, as soon as a Bluetooth adapter or proxy can reach the display."""
        delay = RECONNECT_MIN_DELAY
        while self._link_lost and not self._connected:
            await asyncio.sleep(delay)
            if self._connected or not self._link_lost:
                return
            if self._ble_device() is None:
                continue
            try:
                await self.client.connect()
            except Exception as ex:  # noqa: BLE001
                _LOGGER.debug("Could not reconnect to %s: %s", self.address, ex)
                delay = min(delay * 2, RECONNECT_MAX_DELAY)

    async def async_restore_screen(self) -> None:
        """
        Sends the assumed brightness and on/off state, after every connection. A display that restarted (f.e. after a
        loss of power) starts with the screen on, and a new connection plays an animation, so the screen is set to
        what Home Assistant knows. The brightness goes first, in case it switches the screen on. The display is
        available again afterwards, also if that fails.
        """
        state = self.state
        common = self.client.common
        try:
            await self.call(common.set_brightness(brightness_to_percent(state.brightness)))
            await self.call(common.turn_on() if state.is_on else common.turn_off())
        except HomeAssistantError as ex:
            _LOGGER.debug("Could not restore the screen of %s: %s", self.address, ex)
        finally:
            if self._link_lost:
                self._link_lost = False
                self.async_state_changed()

    def add_connected_listener(self, listener: Callable[[], Awaitable[Any]]) -> CALLBACK_TYPE:
        """Calls the listener every time a connection was made."""
        self._connected_listeners.append(listener)
        return lambda: self._connected_listeners.remove(listener)

    # -- idle timeout -------------------------------------------------------------------------------------------

    def _stop_idle_timer(self) -> None:
        if self._cancel_idle is not None:
            self._cancel_idle()
            self._cancel_idle = None

    def _restart_idle_timer(self) -> None:
        self._stop_idle_timer()
        if not self.idle_timeout:
            return

        async def _disconnect(_now: Any) -> None:
            self._cancel_idle = None
            _LOGGER.debug("Closing the idle connection to %s", self.address)
            await self._async_close()

        self._cancel_idle = async_call_later(self.hass, self.idle_timeout, _disconnect)

    # -- commands -----------------------------------------------------------------------------------------------

    async def call(self, action: Awaitable[Any]) -> Any:
        """
        Runs a command of the library, which connects if needed. Errors become `HomeAssistantError`, so the user
        sees why a service call or entity action failed.
        """
        self._stop_idle_timer()
        try:
            return await action
        except (BleakError, TimeoutError, UploadError, CommandRejectedError) as ex:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"error": str(ex) or type(ex).__name__},
            ) from ex
        except (ValueError, OSError) as ex:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="invalid_value",
                translation_placeholders={"error": str(ex)},
            ) from ex
        finally:
            self._restart_idle_timer()

    async def upload(self, action: Awaitable[Any]) -> Any:
        """
        Runs a command that uploads a picture like `call()`, but not before `UPLOAD_PAUSE` has passed since the last
        upload ended, so that uploads that follow each other quickly (f.e. the cover art of a media player) do not
        overload the Bluetooth proxy.
        """
        async with self._upload_lock:
            if self._last_upload_end is not None:
                remaining = self._last_upload_end + UPLOAD_PAUSE - self.hass.loop.time()
                if remaining > 0:
                    try:
                        await asyncio.sleep(remaining)
                    except asyncio.CancelledError:
                        if asyncio.iscoroutine(action):
                            action.close()
                        raise
            try:
                return await self.call(action)
            finally:
                self._last_upload_end = self.hass.loop.time()

    async def async_sync_time(self) -> DeviceInfo | None:
        """Sets the clock of the device to the time of Home Assistant, and returns what the device tells about itself."""
        now = dt_util.now()
        info = await self.call(self.client.common.get_device_info(now.replace(tzinfo=None)))
        self._synced_utc_offset = now.utcoffset()
        if info is not None:
            self.firmware_version = info.firmware_version
        return info

    async def async_sync_time_if_utc_offset_changed(self) -> None:
        """
        Sets the clock again if the local time moved against UTC since it was set (switch between summer and winter time,
        or a new time zone). A display that is not connected gets the time with its next connection anyway.
        """
        if self._connected and dt_util.now().utcoffset() != self._synced_utc_offset:
            _LOGGER.debug("The UTC offset changed, setting the time of %s", self.address)
            await self.async_sync_time()

    # -- state --------------------------------------------------------------------------------------------------

    def add_listener(self, listener: CALLBACK_TYPE) -> CALLBACK_TYPE:
        """Calls the listener when the assumed state changed."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def stop_slideshow(self) -> None:
        """Ends the slideshow, if there is one."""
        if self.slideshow is not None:
            self.slideshow.cancel()
            self.slideshow = None

    @callback
    def async_content_changed(self, mode: str = MODE_CONTENT, *, keep_slideshow: bool = False) -> None:
        """
        Something was shown, so the screen is on and what was assumed before is not shown anymore. That ends a slideshow,
        unless it is what showed it.
        """
        if not keep_slideshow:
            self.stop_slideshow()
        self.state.is_on = True
        self.state.mode = mode
        self.async_state_changed()

    async def async_show_clock(self) -> None:
        """Shows the clock with the settings of the clock."""
        state = self.state
        await self.call(
            self.client.clock.show(
                CLOCK_STYLES[state.clock_style],
                show_date=state.clock_show_date,
                hour24=state.clock_hour24,
                color=state.clock_color,
            )
        )
        self.async_content_changed(MODE_CLOCK)

    async def async_update_clock(self, **settings: Any) -> None:
        """
        Changes settings of the clock (style, show_date, hour24, color). The display only changes if the clock is
        shown, otherwise the settings are kept for the next time the clock is shown.
        """
        for name, value in settings.items():
            setattr(self.state, f"clock_{name}", value)
        if self.state.mode == MODE_CLOCK:
            await self.async_show_clock()
        else:
            self.async_state_changed()

    async def async_apply_night_mode(self) -> None:
        """Sends the settings of the night mode (the display is dimmed between the two times)."""
        state = self.state
        await self.call(
            self.client.eco.set_mode(
                enabled=state.night_enabled,
                start_hour=state.night_start.hour,
                start_minute=state.night_start.minute,
                end_hour=state.night_end.hour,
                end_minute=state.night_end.minute,
                eco_brightness=state.night_brightness,
            )
        )
        self.async_state_changed()

    @callback
    def async_state_changed(self) -> None:
        """Tells the entities that the assumed state or the availability changed."""
        for listener in list(self._listeners):
            listener()
