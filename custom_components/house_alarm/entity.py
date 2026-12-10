"""Base entity for House Alarm."""
from __future__ import annotations

from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity import Entity

from .const import DOMAIN, TITLE
from .runtime import HouseAlarm


class HouseAlarmEntity(Entity):
    """An entity of the House Alarm service device, updated by the runtime."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, alarm: HouseAlarm, key: str) -> None:
        """Set the unique ID, the translation key and the device."""
        self._alarm = alarm
        self._attr_unique_id = f"{alarm.entry.entry_id}_{key}"
        self._attr_translation_key = key
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, alarm.entry.entry_id)},
            name=TITLE,
            entry_type=DeviceEntryType.SERVICE,
        )

    async def async_added_to_hass(self) -> None:
        """Follow the runtime."""
        await super().async_added_to_hass()
        self.async_on_remove(self._alarm.async_add_listener(self._handle_update))

    @callback
    def _handle_update(self) -> None:
        self.async_write_ha_state()
