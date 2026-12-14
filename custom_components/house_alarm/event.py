"""An event entity for alarms, so they show in the logbook and can trigger automations."""
from __future__ import annotations

from typing import Any

from homeassistant.components.event import EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import HouseAlarmConfigEntry
from .engine import (
    AlarmAcknowledged,
    AlarmEnded,
    AlarmRaised,
    Effect,
    Kind,
    SensorUnconfirmed,
)
from .entity import HouseAlarmEntity
from .runtime import HouseAlarm

PARALLEL_UPDATES = 0

EVENT_TYPES = [
    *(kind.value for kind in Kind),
    "unconfirmed",
    "test",
    "acknowledged",
    "ended",
]


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HouseAlarmConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the event entity."""
    async_add_entities([AlarmEvent(entry.runtime_data)])


class AlarmEvent(HouseAlarmEntity, EventEntity):
    """Fires when an alarm starts, is acknowledged or ends.

    Also when a sensor of a confirmation group detects alone.
    """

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
            attributes: dict[str, Any] = self._alarm.incident_values(incident, for_event=True)
            event_type = "test" if incident.detached else incident.kind.value
        elif isinstance(effect, AlarmAcknowledged):
            event_type = "acknowledged"
            attributes = {
                "incident": effect.incident.id,
                "kind": effect.incident.kind.value,
                "by": effect.by,
                **self._alarm.partition_values(effect.partition),
            }
        elif isinstance(effect, AlarmEnded):
            event_type = "ended"
            attributes = {
                "incident": effect.incident.id,
                "kind": effect.incident.kind.value,
                "reason": effect.reason.value,
                "by": self._alarm.ack_source.by if self._alarm.ack_source else None,
                **self._alarm.partition_values(effect.partition),
            }
        elif isinstance(effect, SensorUnconfirmed):
            event_type = "unconfirmed"
            attributes = self._alarm.unconfirmed_values(effect)
        else:
            return
        self._trigger_event(event_type, attributes)
        self.async_write_ha_state()
