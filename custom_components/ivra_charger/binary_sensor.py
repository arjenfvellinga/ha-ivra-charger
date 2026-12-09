"""Binary sensors for the charger."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import IvraConfigEntry, IvraCoordinator
from .entity import IvraEntity
from .protocol import ChargeCycle, ChargerData


@dataclass(frozen=True, kw_only=True)
class IvraBinarySensorDescription(BinarySensorEntityDescription):
    """Describes a charger binary sensor."""

    value_fn: Callable[[ChargerData], bool | None]


def _last(fn: Callable[[ChargeCycle], bool]) -> Callable[[ChargerData], bool | None]:
    return lambda data: fn(data.last_cycle) if data.last_cycle else None


BINARY_SENSORS: tuple[IvraBinarySensorDescription, ...] = (
    IvraBinarySensorDescription(
        key="charging",
        translation_key="charging",
        device_class=BinarySensorDeviceClass.BATTERY_CHARGING,
        value_fn=lambda data: data.measurement.charging if data.measurement else None,
    ),
    IvraBinarySensorDescription(
        key="last_cycle_completed",
        translation_key="last_cycle_completed",
        value_fn=_last(lambda c: c.completed),
    ),
    IvraBinarySensorDescription(
        key="last_cycle_deep_discharge",
        translation_key="last_cycle_deep_discharge",
        device_class=BinarySensorDeviceClass.PROBLEM,
        value_fn=_last(lambda c: c.deep_discharge),
    ),
    IvraBinarySensorDescription(
        key="last_cycle_contact_problem",
        translation_key="last_cycle_contact_problem",
        device_class=BinarySensorDeviceClass.PROBLEM,
        value_fn=_last(lambda c: c.contact_problem),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IvraConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the binary sensors."""
    coordinator = entry.runtime_data
    async_add_entities(
        IvraBinarySensor(coordinator, description) for description in BINARY_SENSORS
    )


class IvraBinarySensor(IvraEntity, BinarySensorEntity):
    """A yes/no value of the newest cycle."""

    entity_description: IvraBinarySensorDescription

    def __init__(
        self, coordinator: IvraCoordinator, description: IvraBinarySensorDescription
    ) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def is_on(self) -> bool | None:
        return self.entity_description.value_fn(self.coordinator.data)
