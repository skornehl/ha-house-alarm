"""An event entity for alarms, so they show in the logbook and can trigger automations."""
from __future__ import annotations

from typing import Any

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import HouseAlarmConfigEntry
from .engine import AlarmAcknowledged, AlarmEnded, AlarmRaised, Effect
from .entity import HouseAlarmEntity
from .helpers import describe
from .runtime import HouseAlarm

PARALLEL_UPDATES = 0

EVENT_TYPES = ["intrusion", "water", "smoke", "test", "acknowledged", "ended"]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HouseAlarmConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the event entity."""
    async_add_entities([AlarmEvent(entry.runtime_data)])


class AlarmEvent(HouseAlarmEntity, EventEntity):
    """Fires when an alarm starts, is acknowledged or ends."""

    _attr_event_types = EVENT_TYPES

    def __init__(self, alarm: HouseAlarm) -> None:
        """Create the entity."""
        super().__init__(alarm, "alarm")

    async def async_added_to_hass(self) -> None:
        """Follow the effects instead of the plain state updates."""
        await EventEntity.async_added_to_hass(self)
        self.async_on_remove(self._alarm.async_add_effect_listener(self._on_effect))

    @callback
    def _on_effect(self, effect: Effect) -> None:
        if isinstance(effect, AlarmRaised):
            incident = effect.incident
            attributes: dict[str, Any] = {
                "incident": incident.id,
                "kind": incident.kind.value,
                "mode": incident.mode.value if incident.mode else None,
                "test": incident.test,
            }
            if incident.sensors:
                entity_id = self._alarm.entity_id(incident.sensors[0])
                place = describe(self.hass, entity_id)
                attributes |= {"entity_id": entity_id, "room": place.room, "sensor": place.name}
            event_type = "test" if incident.detached else incident.kind.value
        elif isinstance(effect, AlarmAcknowledged):
            event_type = "acknowledged"
            attributes = {
                "incident": effect.incident.id,
                "kind": effect.incident.kind.value,
                "by": effect.by,
            }
        elif isinstance(effect, AlarmEnded):
            event_type = "ended"
            attributes = {
                "incident": effect.incident.id,
                "kind": effect.incident.kind.value,
                "reason": effect.reason.value,
            }
        else:
            return
        self._trigger_event(event_type, attributes)
        self.async_write_ha_state()
