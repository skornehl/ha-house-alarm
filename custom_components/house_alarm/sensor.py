"""Status, last trigger and time of the last alarm."""
from __future__ import annotations

from datetime import datetime

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import HouseAlarmConfigEntry
from .const import STATUS_OPTIONS
from .entity import HouseAlarmEntity, add_entities
from .helpers import describe
from .runtime import HouseAlarm

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HouseAlarmConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the sensors."""
    alarm = entry.runtime_data
    add_entities(
        alarm,
        async_add_entities,
        lambda partition: [
            StatusSensor(alarm, partition),
            LastTriggerSensor(alarm, partition),
            LastAlarmSensor(alarm, partition),
        ],
    )


class StatusSensor(HouseAlarmEntity, SensorEntity):
    """The intrusion status including "acknowledged"."""

    _attr_device_class = SensorDeviceClass.ENUM
    _attr_options = STATUS_OPTIONS

    def __init__(self, alarm: HouseAlarm, partition: str) -> None:
        """Create the sensor."""
        super().__init__(alarm, "status", partition)

    @property
    def native_value(self) -> str:
        """Return the status."""
        return self._engine.display_status


class LastTriggerSensor(HouseAlarmEntity, SensorEntity):
    """Room and name of what raised the last alarm."""

    def __init__(self, alarm: HouseAlarm, partition: str) -> None:
        """Create the sensor."""
        super().__init__(alarm, "last_trigger", partition)

    @property
    def native_value(self) -> str | None:
        """Return "room – name" of the first sensor of the last alarm."""
        last = self._engine.last
        if last is None or not last.sensors:
            return None
        place = describe(self.hass, self._alarm.entity_id(last.sensors[0]))
        return f"{place.room} – {place.name}" if place.room else place.name


class LastAlarmSensor(HouseAlarmEntity, SensorEntity):
    """When the last alarm started."""

    _attr_device_class = SensorDeviceClass.TIMESTAMP

    def __init__(self, alarm: HouseAlarm, partition: str) -> None:
        """Create the sensor."""
        super().__init__(alarm, "last_alarm", partition)

    @property
    def native_value(self) -> datetime | None:
        """Return the start of the last alarm."""
        last = self._engine.last
        return last.started if last else None
