"""Active alarms and open sensors."""
from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import HouseAlarmConfigEntry
from .engine import Kind
from .entity import HouseAlarmEntity
from .runtime import HouseAlarm

PARALLEL_UPDATES = 0

DEVICE_CLASSES = {
    None: BinarySensorDeviceClass.SAFETY,
    Kind.INTRUSION: BinarySensorDeviceClass.SAFETY,
    Kind.WATER: BinarySensorDeviceClass.MOISTURE,
    Kind.SMOKE: BinarySensorDeviceClass.SMOKE,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HouseAlarmConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the binary sensors."""
    alarm = entry.runtime_data
    async_add_entities(
        [
            AlarmActiveSensor(alarm, None),
            AlarmActiveSensor(alarm, Kind.INTRUSION),
            AlarmActiveSensor(alarm, Kind.WATER),
            AlarmActiveSensor(alarm, Kind.SMOKE),
            OpenSensorsSensor(alarm),
        ]
    )


class AlarmActiveSensor(HouseAlarmEntity, BinarySensorEntity):
    """On while an alarm (of one kind, or any) is active, test alarms included.

    Hooks such as announcements can loop while it is on.
    """

    def __init__(self, alarm: HouseAlarm, kind: Kind | None) -> None:
        """Create the sensor."""
        super().__init__(alarm, f"{kind.value}_alarm" if kind else "alarm")
        self._kind = kind
        self._attr_device_class = DEVICE_CLASSES[kind]

    @property
    def is_on(self) -> bool:
        """Return whether a matching alarm is active."""
        return any(
            self._kind is None or incident.kind is self._kind
            for incident in self._alarm.engine.incidents.values()
        )


class OpenSensorsSensor(HouseAlarmEntity, BinarySensorEntity):
    """On while a door or window of the intrusion alarm is open."""

    _attr_device_class = BinarySensorDeviceClass.OPENING

    def __init__(self, alarm: HouseAlarm) -> None:
        """Create the sensor."""
        super().__init__(alarm, "open_sensors")

    @property
    def is_on(self) -> bool:
        """Return whether anything is open."""
        return bool(self._alarm.engine.open_sensors(Kind.INTRUSION))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return which sensors are open."""
        return {
            "sensors": [
                self._alarm.entity_id(stored)
                for stored in self._alarm.engine.open_sensors(Kind.INTRUSION)
            ]
        }
