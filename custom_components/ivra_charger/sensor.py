"""Sensors for the charger."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import HISTORY_ATTRIBUTE_LIMIT
from .coordinator import IvraConfigEntry, IvraCoordinator
from .entity import IvraEntity
from .protocol import ChargerData

AMPERE_HOURS = "Ah"
MILLIOHM = "mΩ"


@dataclass(frozen=True, kw_only=True)
class IvraSensorDescription(SensorEntityDescription):
    """Describes a charger sensor."""

    value_fn: Callable[[ChargerData], Any]
    attrs_fn: Callable[[ChargerData], dict[str, Any] | None] = lambda _: None


def _last(attr: str) -> Callable[[ChargerData], Any]:
    """Value of the newest history entry (Cycle #1 in the app)."""
    return lambda data: getattr(data.last_cycle, attr) if data.last_cycle else None


def _live(attr: str) -> Callable[[ChargerData], Any]:
    """Live value (Realtime tab in the app)."""
    return lambda data: getattr(data.measurement, attr) if data.measurement else None


def _measurement_attrs(data: ChargerData) -> dict[str, Any] | None:
    if data.measurement is None:
        return None
    # Fields 7-14 aren't understood yet (fan voltage and fan RPM are among them).
    return {"state_code": data.measurement.state_code, "raw": list(data.measurement.raw)}


def _curve_attrs(data: ChargerData) -> dict[str, Any] | None:
    if (curve := data.active_curve) is None:
        return None
    return {
        "curve_index": curve.index,
        "curve_code": curve.code,
        "absorption_voltage": curve.absorption_voltage,
        "post_charge_voltage": curve.post_charge_voltage,
        "float_voltage": curve.float_voltage,
        "raw": list(curve.raw),
    }


def _history_attrs(data: ChargerData) -> dict[str, Any]:
    return {"history": [c.as_dict() for c in data.cycles[:HISTORY_ATTRIBUTE_LIMIT]]}


SENSORS: tuple[IvraSensorDescription, ...] = (
    # Realtime
    IvraSensorDescription(
        key="charge_state",
        translation_key="charge_state",
        value_fn=_live("state"),
        attrs_fn=_measurement_attrs,
    ),
    IvraSensorDescription(
        key="voltage",
        translation_key="voltage",
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        value_fn=_live("voltage"),
    ),
    IvraSensorDescription(
        key="current",
        translation_key="current",
        device_class=SensorDeviceClass.CURRENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=1,
        value_fn=_live("current"),
    ),
    IvraSensorDescription(
        key="charged",
        translation_key="charged",
        native_unit_of_measurement=AMPERE_HOURS,
        # Counts up during a charge and starts at 0 again for the next one.
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=2,
        value_fn=_live("charged_ah"),
    ),
    IvraSensorDescription(
        key="charge_time",
        translation_key="charge_time",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        value_fn=_live("charge_time_minutes"),
    ),
    IvraSensorDescription(
        key="temperature",
        translation_key="temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_live("temperature"),
    ),
    IvraSensorDescription(
        key="error",
        translation_key="error",
        value_fn=_live("error"),
    ),
    # General information
    IvraSensorDescription(
        key="nominal_voltage",
        translation_key="nominal_voltage",
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.nominal_voltage,
    ),
    IvraSensorDescription(
        key="max_current",
        translation_key="max_current",
        device_class=SensorDeviceClass.CURRENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.max_current,
    ),
    IvraSensorDescription(
        key="charge_current",
        translation_key="charge_current",
        device_class=SensorDeviceClass.CURRENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.charge_current,
    ),
    IvraSensorDescription(
        key="charge_curve",
        translation_key="charge_curve",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.active_curve.name if d.active_curve else None,
        attrs_fn=_curve_attrs,
    ),
    IvraSensorDescription(
        key="cable_compensation",
        translation_key="cable_compensation",
        native_unit_of_measurement=MILLIOHM,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.cable_compensation,
    ),
    # Cumulative data
    IvraSensorDescription(
        key="hours_charging",
        translation_key="hours_charging",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.HOURS,
        state_class=SensorStateClass.TOTAL_INCREASING,
        suggested_display_precision=2,
        value_fn=lambda d: d.hours_charging,
    ),
    IvraSensorDescription(
        key="cycles_started",
        translation_key="cycles_started",
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda d: len(d.cycles),
        attrs_fn=_history_attrs,
    ),
    IvraSensorDescription(
        key="cycles_completed",
        translation_key="cycles_completed",
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda d: d.cycles_completed,
    ),
    IvraSensorDescription(
        key="cycles_interrupted",
        translation_key="cycles_interrupted",
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda d: d.cycles_interrupted,
    ),
    IvraSensorDescription(
        key="charged_ah",
        translation_key="charged_ah",
        native_unit_of_measurement=AMPERE_HOURS,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda d: d.charged_ah,
    ),
    IvraSensorDescription(
        key="deep_discharges",
        translation_key="deep_discharges",
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda d: d.deep_discharges,
    ),
    IvraSensorDescription(
        key="contact_problems",
        translation_key="contact_problems",
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=lambda d: d.contact_problems,
    ),
    # Newest cycle (Cycle #1 in the app)
    IvraSensorDescription(
        key="last_cycle_duration",
        translation_key="last_cycle_duration",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.MINUTES,
        value_fn=_last("duration_minutes"),
    ),
    IvraSensorDescription(
        key="last_cycle_capacity",
        translation_key="last_cycle_capacity",
        native_unit_of_measurement=AMPERE_HOURS,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_last("capacity_ah"),
    ),
    IvraSensorDescription(
        key="last_cycle_state",
        translation_key="last_cycle_state",
        value_fn=_last("state"),
    ),
    IvraSensorDescription(
        key="last_cycle_voltage",
        translation_key="last_cycle_voltage",
        device_class=SensorDeviceClass.VOLTAGE,
        native_unit_of_measurement=UnitOfElectricPotential.VOLT,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_last("voltage"),
    ),
    IvraSensorDescription(
        key="last_cycle_current",
        translation_key="last_cycle_current",
        device_class=SensorDeviceClass.CURRENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_last("current"),
    ),
    IvraSensorDescription(
        key="last_cycle_temperature",
        translation_key="last_cycle_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_last("temperature"),
    ),
    IvraSensorDescription(
        key="last_cycle_pwm",
        translation_key="last_cycle_pwm",
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_last("pwm"),
    ),
    IvraSensorDescription(
        key="last_cycle_error",
        translation_key="last_cycle_error",
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_last("error"),
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: IvraConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the sensors."""
    coordinator = entry.runtime_data
    async_add_entities(IvraSensor(coordinator, description) for description in SENSORS)


class IvraSensor(IvraEntity, SensorEntity):
    """A charger sensor."""

    entity_description: IvraSensorDescription
    # The history list is large and already summarised by the other sensors.
    _unrecorded_attributes = frozenset({"history", "raw"})

    def __init__(
        self, coordinator: IvraCoordinator, description: IvraSensorDescription
    ) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self.coordinator.data)

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        return self.entity_description.attrs_fn(self.coordinator.data)
