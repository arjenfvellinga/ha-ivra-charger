"""Home Assistant tests: config flow and setup with a fake Bluetooth client."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import time
from unittest.mock import patch

from bleak.backends.device import BLEDevice
from bleak.exc import BleakError
from bleak.backends.scanner import AdvertisementData
from habluetooth import BluetoothServiceInfoBleak
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from homeassistant.config_entries import SOURCE_BLUETOOTH, SOURCE_USER, ConfigEntryState
from homeassistant.const import CONF_ADDRESS
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.ivra_charger.const import ALLOWED_FAILED_POLLS, DOMAIN
from custom_components.ivra_charger.protocol import NUS_SERVICE_UUID, NUS_TX_CHAR_UUID

from .test_protocol import _load_capture, _screenshot_meas_index

ADDRESS = "C9:CC:D0:09:D2:0F"
NAME = "26177600003_____2412"


def _service_info(name: str = NAME, uuids: list[str] | None = None) -> BluetoothServiceInfoBleak:
    device = BLEDevice(ADDRESS, name, None)
    uuids = [NUS_SERVICE_UUID] if uuids is None else uuids
    return BluetoothServiceInfoBleak(
        name=name,
        address=ADDRESS,
        rssi=-60,
        manufacturer_data={},
        service_data={},
        service_uuids=uuids,
        source="local",
        device=device,
        advertisement=AdvertisementData(
            local_name=name,
            manufacturer_data={},
            service_data={},
            service_uuids=uuids,
            tx_power=None,
            rssi=-60,
            platform_data=(),
        ),
        connectable=True,
        time=time.monotonic(),
        tx_power=None,
        raw=None,
    )


class FakeBleakClient:
    """Stands in for the connected charger, answering with the recorded replies."""

    def __init__(self) -> None:
        self.replies, self.meas = _load_capture()
        self.meas_index = _screenshot_meas_index()
        self.notify: Callable[[object, bytearray], None] | None = None
        self.written: list[bytes] = []
        self.disconnected = False

    async def start_notify(self, char: str, callback: Callable) -> None:
        assert char == NUS_TX_CHAR_UUID
        self.notify = callback

    async def write_gatt_char(self, char: str, data: bytes, response: bool) -> None:
        self.written.append(data)
        command = data.decode().rstrip("\r")
        if command == "MEAS:":
            reply = self.meas[self.meas_index]
        else:
            reply = self.replies[command]
        loop = asyncio.get_running_loop()
        for i in range(0, len(reply), 20):
            loop.call_soon(self.notify, None, bytearray(reply[i : i + 20]))

    async def disconnect(self) -> None:
        self.disconnected = True


async def test_bluetooth_discovery(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=_service_info()
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "bluetooth_confirm"

    with patch("custom_components.ivra_charger.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Charger 26177600003"
    assert result["result"].unique_id == ADDRESS


@pytest.mark.parametrize(
    ("name", "uuids"),
    [("Nordic_UART", None), (NAME, ["0000180f-0000-1000-8000-00805f9b34fb"])],
)
async def test_bluetooth_discovery_other_device(
    hass: HomeAssistant, name: str, uuids: list[str] | None
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_BLUETOOTH}, data=_service_info(name, uuids)
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "not_supported"


async def test_user_flow(hass: HomeAssistant) -> None:
    with patch(
        "custom_components.ivra_charger.config_flow.async_discovered_service_info",
        return_value=[_service_info(), _service_info("Something else")],
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
    assert result["type"] is FlowResultType.FORM
    assert result["data_schema"].schema[CONF_ADDRESS].container == {
        ADDRESS: "Charger 26177600003"
    }

    with patch("custom_components.ivra_charger.async_setup_entry", return_value=True):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_ADDRESS: ADDRESS}
        )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_nothing_found(hass: HomeAssistant) -> None:
    with patch(
        "custom_components.ivra_charger.config_flow.async_discovered_service_info",
        return_value=[],
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": SOURCE_USER}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_devices_found"


async def test_setup_creates_entities(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=ADDRESS, title="Charger 26177600003")
    entry.add_to_hass(hass)
    client = FakeBleakClient()

    with (
        patch(
            "custom_components.ivra_charger.coordinator.bluetooth.async_ble_device_from_address",
            return_value=BLEDevice(ADDRESS, NAME, None),
        ),
        patch(
            "custom_components.ivra_charger.coordinator.establish_connection",
            return_value=client,
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert client.disconnected
    # Read-only: only the app's query commands were sent.
    commands = [d.decode().removesuffix("\r") for d in client.written]
    assert all("=" not in c or c.endswith("=") for c in commands)
    assert set(commands) <= set(client.replies)

    expected = {
        "sensor.charger_26177600003_charge_state": "Bulk charge",
        "sensor.charger_26177600003_voltage": "27.749",
        "sensor.charger_26177600003_current": "10.08",
        "sensor.charger_26177600003_charged": "0.01",
        "sensor.charger_26177600003_charge_time": "1",
        "sensor.charger_26177600003_temperature": "20",
        "sensor.charger_26177600003_error": "0",
        "binary_sensor.charger_26177600003_charging": "on",
        "sensor.charger_26177600003_nominal_voltage": "24",
        "sensor.charger_26177600003_max_current": "12",
        "sensor.charger_26177600003_charge_current": "10",
        "sensor.charger_26177600003_charge_curve": "Gel-combicurve",
        "sensor.charger_26177600003_cable_compensation": "20",
        "sensor.charger_26177600003_hours_charging": "118.23",
        "sensor.charger_26177600003_cycles_started": "12",
        "sensor.charger_26177600003_cycles_completed": "11",
        "sensor.charger_26177600003_cycles_interrupted": "1",
        "sensor.charger_26177600003_charged_ah": "272",
        "sensor.charger_26177600003_deep_discharges": "0",
        "sensor.charger_26177600003_contact_problems": "0",
        "sensor.charger_26177600003_last_cycle_time": "304",
        "sensor.charger_26177600003_last_cycle_capacity": "20",
        "sensor.charger_26177600003_last_cycle_state": "Absorption charge",
        "sensor.charger_26177600003_last_cycle_voltage": "28.8",
        "sensor.charger_26177600003_last_cycle_current": "1.1",
        "sensor.charger_26177600003_last_cycle_temperature": "36",
        "sensor.charger_26177600003_last_cycle_u_pwm": "54",
        "sensor.charger_26177600003_last_cycle_error": "0",
        "binary_sensor.charger_26177600003_last_cycle_completed": "off",
        "binary_sensor.charger_26177600003_last_cycle_deep_discharge": "off",
        "binary_sensor.charger_26177600003_last_cycle_contact_problem": "off",
    }
    actual = {entity_id: hass.states.get(entity_id) for entity_id in expected}
    assert {k: v.state if v else None for k, v in actual.items()} == expected

    history = actual["sensor.charger_26177600003_cycles_started"].attributes["history"]
    assert history[0]["cycle"] == 1 and history[0]["capacity_ah"] == 20
    assert len(history) == 12

    # Next poll: only the live values and the cycle count are read.
    client.written.clear()
    client.meas_index = len(client.meas) - 1  # battery disconnected
    with (
        patch(
            "custom_components.ivra_charger.coordinator.bluetooth.async_ble_device_from_address",
            return_value=BLEDevice(ADDRESS, NAME, None),
        ),
        patch(
            "custom_components.ivra_charger.coordinator.establish_connection",
            return_value=client,
        ),
    ):
        await entry.runtime_data.async_refresh()
        await hass.async_block_till_done()
    assert [d.decode().rstrip("\r") for d in client.written] == ["MEAS:", "NR_CYCLES:"]
    assert hass.states.get("sensor.charger_26177600003_charge_state").state == "Not charging"
    assert hass.states.get("binary_sensor.charger_26177600003_charging").state == "off"
    assert hass.states.get("sensor.charger_26177600003_charged_ah").state == "272"

    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_setup_retries_when_out_of_range(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(domain=DOMAIN, unique_id=ADDRESS, title="Charger 26177600003")
    entry.add_to_hass(hass)
    with patch(
        "custom_components.ivra_charger.coordinator.bluetooth.async_ble_device_from_address",
        return_value=None,
    ):
        await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_short_outage_keeps_last_values(hass: HomeAssistant) -> None:
    """A few failed polls keep the values; only a longer outage blanks the device."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id=ADDRESS, title="Charger 26177600003")
    entry.add_to_hass(hass)
    client = FakeBleakClient()
    coordinator_mod = "custom_components.ivra_charger.coordinator"
    voltage = "sensor.charger_26177600003_voltage"

    with (
        patch(
            f"{coordinator_mod}.bluetooth.async_ble_device_from_address",
            return_value=BLEDevice(ADDRESS, NAME, None),
        ),
        patch(f"{coordinator_mod}.establish_connection") as connect,
    ):
        connect.return_value = client
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
        coordinator = entry.runtime_data
        assert hass.states.get(voltage).state == "27.749"

        connect.side_effect = BleakError("out of range")
        for _ in range(ALLOWED_FAILED_POLLS):
            await coordinator.async_refresh()
            await hass.async_block_till_done()
            assert hass.states.get(voltage).state == "27.749"

        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert hass.states.get(voltage).state == "unavailable"
        assert hass.states.get("binary_sensor.charger_26177600003_charging").state == "unavailable"

        # Back in range: values return and the failure count starts over.
        connect.side_effect = None
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert hass.states.get(voltage).state == "27.749"

        connect.side_effect = BleakError("hiccup")
        await coordinator.async_refresh()
        await hass.async_block_till_done()
        assert hass.states.get(voltage).state == "27.749"

    assert await hass.config_entries.async_unload(entry.entry_id)
