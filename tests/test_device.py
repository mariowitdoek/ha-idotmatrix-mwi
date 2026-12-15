"""Tests of the connection handling of a display."""

from datetime import timedelta
import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

from bleak.exc import BleakError
from idotmatrix.connection_manager import UploadError
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.idotmatrix.const import CONF_IDLE_TIMEOUT
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from .conftest import ADDRESS


async def _setup(hass: HomeAssistant, config_entry: MockConfigEntry, idle_timeout: int | None) -> None:
    config_entry.add_to_hass(hass)
    if idle_timeout is not None:
        hass.config_entries.async_update_entry(config_entry, options={CONF_IDLE_TIMEOUT: idle_timeout})
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()


async def test_the_connection_is_kept_open_by_default(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock
) -> None:
    client.disconnect.reset_mock()

    with patch("custom_components.idotmatrix.device.async_call_later") as call_later:
        await setup.runtime_data.call(client.common.turn_on())
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(hours=3))
    await hass.async_block_till_done()

    call_later.assert_not_called()
    client.disconnect.assert_not_awaited()


async def test_a_connection_that_is_kept_open_is_checked_with_the_heartbeat(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock
) -> None:
    client.set_heartbeat.assert_called_with(60)


async def test_the_connection_is_closed_when_it_is_idle(
    hass: HomeAssistant, config_entry: MockConfigEntry, client: MagicMock, reachable: None
) -> None:
    await _setup(hass, config_entry, 60)
    client.disconnect.reset_mock()

    await config_entry.runtime_data.call(client.common.turn_on())
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=30))
    await hass.async_block_till_done()
    client.disconnect.assert_not_awaited()

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=61))
    await hass.async_block_till_done()

    client.disconnect.assert_awaited_once()
    client.set_heartbeat.assert_called_with(None)


async def test_a_new_command_restarts_the_idle_timer(
    hass: HomeAssistant, config_entry: MockConfigEntry, client: MagicMock, reachable: None
) -> None:
    await _setup(hass, config_entry, 60)
    device = config_entry.runtime_data
    cancels = [MagicMock(), MagicMock()]

    with patch("custom_components.idotmatrix.device.async_call_later", side_effect=cancels) as call_later:
        await device.call(client.common.turn_on())
        await device.call(client.common.turn_on())

    assert [call.args[1] for call in call_later.call_args_list] == [60, 60]
    cancels[0].assert_called_once()
    cancels[1].assert_not_called()


async def test_the_connection_is_closed_when_home_assistant_stops(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock
) -> None:
    client.disconnect.reset_mock()

    hass.bus.async_fire(EVENT_HOMEASSISTANT_STOP)
    await hass.async_block_till_done()

    client.disconnect.assert_awaited_once()


@pytest.mark.parametrize("error", [BleakError("x"), TimeoutError(), UploadError("rejected")])
async def test_library_errors_become_home_assistant_errors(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock, error: Exception
) -> None:
    device = setup.runtime_data
    client.common.turn_on.side_effect = error

    with pytest.raises(HomeAssistantError):
        await device.call(client.common.turn_on())


async def test_a_newer_ble_device_is_handed_to_the_client(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock, ble_device
) -> None:
    setup.runtime_data.update_ble_device(ble_device)

    client.set_ble_device.assert_called_once_with(ble_device)


async def test_connect_uses_bleak_retry_connector(
    hass: HomeAssistant, setup: MockConfigEntry, ble_device
) -> None:
    from custom_components.idotmatrix import device as device_module

    callback = MagicMock()
    with patch.object(device_module, "establish_connection", AsyncMock(return_value="connected")) as establish:
        result = await setup.runtime_data._connect(ble_device, callback)

    assert result == "connected"
    assert establish.await_args.args[1] is ble_device
    assert establish.await_args.args[3] is callback
    assert establish.await_args.kwargs["ble_device_callback"]().address == ADDRESS


async def test_connect_fails_if_the_display_is_not_reachable(hass: HomeAssistant, setup: MockConfigEntry, ble_device) -> None:
    with patch("custom_components.idotmatrix.device.bluetooth.async_ble_device_from_address", return_value=None):
        with pytest.raises(BleakError, match="Could not find"):
            await setup.runtime_data._connect(ble_device, MagicMock())


def _advertisement(source: str, rssi: int, ble_device) -> MagicMock:
    service_info = MagicMock()
    service_info.source = source
    service_info.rssi = rssi
    service_info.connectable = True
    service_info.device = ble_device
    return service_info


async def _connected(device) -> None:
    await device._on_connected()


async def test_a_returning_proxy_that_reached_the_display_best_gets_the_connection(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock, ble_device
) -> None:
    device = setup.runtime_data
    device.async_advertised(_advertisement("living-room-proxy", -60, ble_device))
    device.async_advertised(_advertisement("other-room-proxy", -85, ble_device))
    # the living room proxy restarted, the display connected through the other one meanwhile
    await _connected(device)
    client.disconnect.reset_mock()
    client.connect = AsyncMock()

    with patch(
        "custom_components.idotmatrix.device.bluetooth.async_process_advertisements", AsyncMock()
    ) as wait_for_advertisement:
        device.async_scanner_added("living-room-proxy", connectable=True)
        await hass.async_block_till_done()

    client.disconnect.assert_awaited_once()
    assert wait_for_advertisement.await_args.args[1](_advertisement("living-room-proxy", -60, ble_device))
    assert not wait_for_advertisement.await_args.args[1](_advertisement("other-room-proxy", -85, ble_device))
    client.connect.assert_awaited_once()
    # closing the connection on purpose is not a lost link
    assert device.available


async def test_the_connection_is_moved_after_the_running_upload(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock, ble_device
) -> None:
    device = setup.runtime_data
    device.async_advertised(_advertisement("living-room-proxy", -60, ble_device))
    await _connected(device)
    client.disconnect.reset_mock()
    client.connect = AsyncMock()
    upload_done = asyncio.Event()

    async def _upload() -> None:
        await upload_done.wait()

    with patch("custom_components.idotmatrix.device.bluetooth.async_process_advertisements", AsyncMock()):
        upload = hass.async_create_task(device.upload(_upload()))
        await asyncio.sleep(0)
        device.async_scanner_added("living-room-proxy", connectable=True)
        await asyncio.sleep(0.01)
        client.disconnect.assert_not_awaited()

        upload_done.set()
        await upload
        await hass.async_block_till_done()

    client.disconnect.assert_awaited_once()
    client.connect.assert_awaited_once()


async def test_the_connection_goes_through_any_proxy_if_the_returning_one_does_not_see_the_display(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock, ble_device
) -> None:
    device = setup.runtime_data
    device.async_advertised(_advertisement("living-room-proxy", -60, ble_device))
    await _connected(device)
    client.connect = AsyncMock()

    with patch(
        "custom_components.idotmatrix.device.bluetooth.async_process_advertisements", AsyncMock(side_effect=TimeoutError)
    ):
        device.async_scanner_added("living-room-proxy", connectable=True)
        await hass.async_block_till_done()

    client.connect.assert_awaited_once()


@pytest.mark.parametrize(
    ("source", "connectable", "connected"),
    [
        ("other-room-proxy", True, True),  # not the one that reached the display best
        ("living-room-proxy", False, True),  # a passive scanner cannot connect
        ("living-room-proxy", True, False),  # not connected: the next connection picks the best path anyway
    ],
)
async def test_the_connection_stays_where_it_is(
    hass: HomeAssistant, setup: MockConfigEntry, client: MagicMock, ble_device, source: str, connectable: bool,
    connected: bool,
) -> None:
    device = setup.runtime_data
    device.async_advertised(_advertisement("living-room-proxy", -60, ble_device))
    device.async_advertised(_advertisement("other-room-proxy", -85, ble_device))
    if connected:
        await _connected(device)
    client.disconnect.reset_mock()

    device.async_scanner_added(source, connectable=connectable)
    await hass.async_block_till_done()

    client.disconnect.assert_not_awaited()


async def test_the_best_signal_of_each_proxy_is_kept(hass: HomeAssistant, setup: MockConfigEntry, ble_device) -> None:
    device = setup.runtime_data
    device.async_advertised(_advertisement("living-room-proxy", -60, ble_device))
    device.async_advertised(_advertisement("living-room-proxy", -90, ble_device))

    assert device._best_rssi == {"living-room-proxy": -60}
