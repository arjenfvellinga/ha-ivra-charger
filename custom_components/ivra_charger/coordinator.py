"""Polls the charger over Bluetooth."""

from __future__ import annotations

from dataclasses import replace
import time

from bleak.exc import BleakError
from bleak_retry_connector import BleakClientWithServiceCache, establish_connection

from homeassistant.components import bluetooth
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .const import (
    ALLOWED_FAILED_POLLS,
    DOMAIN,
    FULL_REFRESH_INTERVAL,
    LOGGER,
    UPDATE_INTERVAL,
)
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
        self._last_full_read = 0.0
        self._failed_polls = 0

    async def _async_update_data(self) -> ChargerData:
        """Poll, but ride out short Bluetooth hiccups.

        After a failed poll the last values are kept, so the entities stay
        available. Only after more than ALLOWED_FAILED_POLLS failures in a row
        does the failure go through and the entities become unavailable.
        """
        try:
            data = await self._poll()
        except UpdateFailed as err:
            self._failed_polls += 1
            if self.data is not None and self._failed_polls <= ALLOWED_FAILED_POLLS:
                LOGGER.debug(
                    "Poll failed (%s of %s allowed), keeping last values: %s",
                    self._failed_polls,
                    ALLOWED_FAILED_POLLS,
                    err,
                )
                return self.data
            raise
        self._failed_polls = 0
        return data

    async def _poll(self) -> ChargerData:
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
            return await self._read(session)
        except (BleakError, TimeoutError, ProtocolError) as err:
            raise UpdateFailed(f"Could not read the charger: {err}") from err
        finally:
            await client.disconnect()

    async def _read(self, session: ChargerSession) -> ChargerData:
        """Read the live values; re-read everything else only when needed."""
        measurement = await session.read_measurement()
        cycle_range = await session.read_cycle_range()
        previous = self.data
        if (
            previous is None
            or cycle_range != previous.cycle_range
            or time.monotonic() - self._last_full_read > FULL_REFRESH_INTERVAL.total_seconds()
        ):
            data = await session.read_info()
            data.cycle_range = cycle_range
            data.cycles = await session.read_cycles(*cycle_range)
            self._last_full_read = time.monotonic()
        else:
            data = replace(previous)
        data.measurement = measurement
        return data
