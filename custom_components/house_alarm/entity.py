"""Base entity for House Alarm."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .engine import MAIN, Engine
from .runtime import HouseAlarm


# Home Assistant names the device in its own language. Where it cannot, the key
# is the name.
HOUSE = "house_alarm"


def _below_the_house(alarm: HouseAlarm) -> dict[str, Any]:
    """Return the field that shows a partition below the device of the house."""
    house = (DOMAIN, alarm.entry.entry_id)
    if "via_device_id" not in DeviceInfo.__annotations__:
        # Older versions of Home Assistant.
        return {"via_device": house}
    device = dr.async_get(alarm.hass).async_get_or_create(
        config_entry_id=alarm.entry.entry_id,
        identifiers={house},
        translation_key=HOUSE,
        entry_type=DeviceEntryType.SERVICE,
    )
    return {"via_device_id": device.id}


class HouseAlarmEntity(Entity):
    """An entity of House Alarm or of a further partition, updated by the runtime."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, alarm: HouseAlarm, key: str, partition: str = MAIN) -> None:
        """Set the unique ID, the translation key and the device."""
        self._alarm = alarm
        self._partition = partition
        self._attr_translation_key = key
        if partition == MAIN:
            self._attr_unique_id = f"{alarm.entry.entry_id}_{key}"
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, alarm.entry.entry_id)},
                translation_key=HOUSE,
                entry_type=DeviceEntryType.SERVICE,
            )
            return
        self._attr_unique_id = f"{partition}_{key}"
        # Its fields differ between versions of Home Assistant.
        device_info: Callable[..., DeviceInfo] = DeviceInfo
        self._attr_device_info = device_info(
            identifiers={(DOMAIN, partition)},
            name=alarm.partition_name(partition),
            entry_type=DeviceEntryType.SERVICE,
            **_below_the_house(alarm),
        )

    @property
    def _engine(self) -> Engine:
        """The state of the partition the entity belongs to."""
        return self._alarm.house.partitions[self._partition]

    async def async_added_to_hass(self) -> None:
        """Follow the runtime."""
        await super().async_added_to_hass()
        self.async_on_remove(self._alarm.async_add_listener(self._handle_update))

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()


def add_entities(
    alarm: HouseAlarm,
    async_add_entities: AddConfigEntryEntitiesCallback,
    build: Callable[[str], list[Entity]],
) -> None:
    """Add what every partition has; a further one owns its entities.

    They go with it when it is deleted.
    """
    async_add_entities(build(MAIN))
    for partition in alarm.subentries:
        async_add_entities(build(partition), config_subentry_id=partition)
