"""Polls the charger over Bluetooth."""

from __future__ import annotations

from bleak.exc import BleakError
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import DOMAIN, LOGGER, UPDATE_INTERVAL
from .protocol import (
    NUS_RX_CHAR_UUID,
    NUS_TX_CHAR_UUID,
    ChargerData,
    ChargerSession,
    ProtocolError,
)

type IvraConfigEntry = ConfigEntry[IvraCoordinator]


class IvraCoordinator(DataUpdateCoordinator[ChargerData]):
    """Connects to the charger, reads everything and disconnects again."""

    config_entry: IvraConfigEntry

    def __init__(self, hass: HomeAssistant, entry: IvraConfigEntry) -> None:
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        assert entry.unique_id is not None
        self.address: str = entry.unique_id

    async def _async_update_data(self) -> ChargerData:
        ble_device = bluetooth.async_ble_device_from_address(
            self.hass, self.address, connectable=True
        )
        if ble_device is None:
            raise UpdateFailed(f"Charger {self.address} is not in range")

        try:
            client = await establish_connection(
                BleakClientWithServiceCache,
                ble_device,
                self.config_entry.title,
                max_attempts=3,
            )
        except (BleakError, TimeoutError) as err:
            raise UpdateFailed(f"Could not connect to the charger: {err}") from err

        try:
            session = ChargerSession(
                lambda data: client.write_gatt_char(NUS_RX_CHAR_UUID, data, response=True)
            )
            await client.start_notify(
                NUS_TX_CHAR_UUID, lambda _char, data: session.feed(bytes(data))
            )
            return await session.read_all()
        except (BleakError, TimeoutError, ProtocolError) as err:
            raise UpdateFailed(f"Could not read the charger: {err}") from err
        finally:
            await client.disconnect()
