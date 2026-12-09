"""Base entity for the charger."""

from __future__ import annotations

from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import IvraCoordinator


class IvraEntity(CoordinatorEntity[IvraCoordinator]):
    """An entity that belongs to the charger device."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: IvraCoordinator, key: str) -> None:
        super().__init__(coordinator)
        data = coordinator.data
        self._attr_unique_id = f"{coordinator.address}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.address)},
            connections={(CONNECTION_BLUETOOTH, coordinator.address)},
            name=coordinator.config_entry.title,
            model=f"{data.model} {data.hardware}",
            serial_number=data.serial,
            sw_version=data.firmware.removeprefix(f"{data.model} "),
        )
