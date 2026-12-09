"""The IVRA charger integration (read-only, Bluetooth LE)."""

from __future__ import annotations

from homeassistant.components import bluetooth
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback

from .coordinator import IvraConfigEntry, IvraCoordinator

PLATFORMS: list[Platform] = [Platform.BINARY_SENSOR, Platform.SENSOR]


async def async_setup_entry(hass: HomeAssistant, entry: IvraConfigEntry) -> bool:
    """Set up the charger from a config entry."""
    coordinator = IvraCoordinator(hass, entry)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    @callback
    def _async_seen(
        service_info: bluetooth.BluetoothServiceInfoBleak,
        change: bluetooth.BluetoothChange,
    ) -> None:
        # The charger came back in range after a failed poll: read it right away.
        if not coordinator.last_update_success:
            entry.async_create_background_task(
                hass, coordinator.async_request_refresh(), "ivra_charger_refresh"
            )

    entry.async_on_unload(
        bluetooth.async_register_callback(
            hass,
            _async_seen,
            bluetooth.BluetoothCallbackMatcher(address=coordinator.address, connectable=True),
            bluetooth.BluetoothScanningMode.PASSIVE,
        )
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: IvraConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
