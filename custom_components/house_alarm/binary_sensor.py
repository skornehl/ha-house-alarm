"""Active alarms and open sensors."""
from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import (
    DOMAIN as BINARY_SENSOR_DOMAIN,
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import HouseAlarmConfigEntry
from .const import DOMAIN
from .engine import MAIN, Kind
from .entity import HouseAlarmEntity
from .helpers import kinds
from .runtime import HouseAlarm

PARALLEL_UPDATES = 0

DEVICE_CLASSES = {
    None: BinarySensorDeviceClass.SAFETY,
    Kind.INTRUSION: BinarySensorDeviceClass.SAFETY,
    Kind.WATER: BinarySensorDeviceClass.MOISTURE,
    Kind.SMOKE: BinarySensorDeviceClass.SMOKE,
    Kind.CARBON_MONOXIDE: BinarySensorDeviceClass.CO,
    Kind.GAS: BinarySensorDeviceClass.GAS,
    Kind.HEAT: BinarySensorDeviceClass.HEAT,
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HouseAlarmConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the binary sensors."""
    alarm = entry.runtime_data
    used = kinds(entry.options)
    async_add_entities(
        [
            AlarmActiveSensor(alarm, None),
            *(AlarmActiveSensor(alarm, kind) for kind in used),
            OpenSensorsSensor(alarm, MAIN),
        ]
    )
    for partition in alarm.subentries:
        async_add_entities(
            [
                AlarmActiveSensor(alarm, Kind.INTRUSION, partition),
                OpenSensorsSensor(alarm, partition),
            ],
            config_subentry_id=partition,
        )
    # The last sensor of a kind was taken out of the options.
    registry = er.async_get(hass)
    for kind in set(Kind) - set(used):
        unique_id = f"{entry.entry_id}_{kind.value}_alarm"
        if entity_id := registry.async_get_entity_id(BINARY_SENSOR_DOMAIN, DOMAIN, unique_id):
            registry.async_remove(entity_id)


class AlarmActiveSensor(HouseAlarmEntity, BinarySensorEntity):
    """On while an alarm (of one kind, or any) is active, test alarms included.

    Hooks such as announcements can loop while it is on. The ones of the house
    are on for an alarm in any partition, so a hook works for all of them.
    """

    def __init__(self, alarm: HouseAlarm, kind: Kind | None, partition: str = MAIN) -> None:
        """Create the sensor."""
        super().__init__(alarm, f"{kind.value}_alarm" if kind else "alarm", partition)
        self._kind = kind
        self._attr_device_class = DEVICE_CLASSES[kind]

    @property
    def is_on(self) -> bool:
        """Return whether a matching alarm is active."""
        return any(
            self._kind in (None, incident.kind) and self._partition in (MAIN, incident.partition)
            for incident in self._alarm.house.incidents.values()
        )


class OpenSensorsSensor(HouseAlarmEntity, BinarySensorEntity):
    """On while a door or window of the intrusion alarm is open."""

    _attr_device_class = BinarySensorDeviceClass.OPENING

    def __init__(self, alarm: HouseAlarm, partition: str) -> None:
        """Create the sensor."""
        super().__init__(alarm, "open_sensors", partition)

    @property
    def is_on(self) -> bool:
        """Return whether anything is open."""
        return bool(self._engine.open_sensors(Kind.INTRUSION))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return which sensors are open."""
        return {
            "sensors": [
                self._alarm.entity_id(stored)
                for stored in self._engine.open_sensors(Kind.INTRUSION)
            ]
        }
