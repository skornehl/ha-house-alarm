"""The alarm control panel."""
from __future__ import annotations

from homeassistant.components.alarm_control_panel import AlarmControlPanelEntity
from homeassistant.components.alarm_control_panel.const import (
    AlarmControlPanelEntityFeature,
    AlarmControlPanelState,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import HouseAlarmConfigEntry
from .engine import Mode
from .entity import HouseAlarmEntity
from .runtime import HouseAlarm

# Everything runs in memory; no device to protect from parallel calls.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HouseAlarmConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the panel."""
    async_add_entities([HouseAlarmPanel(entry.runtime_data)])


class HouseAlarmPanel(HouseAlarmEntity, AlarmControlPanelEntity):
    """Shows and switches the intrusion alarm; named after the device."""

    _attr_name = None
    _attr_code_arm_required = False
    _attr_supported_features = (
        AlarmControlPanelEntityFeature.ARM_HOME
        | AlarmControlPanelEntityFeature.ARM_AWAY
        | AlarmControlPanelEntityFeature.TRIGGER
    )

    def __init__(self, alarm: HouseAlarm) -> None:
        """Create the panel."""
        super().__init__(alarm, "panel")
        self._attr_translation_key = None

    @property
    def alarm_state(self) -> AlarmControlPanelState:
        """Return the intrusion status."""
        return AlarmControlPanelState(self._alarm.engine.status.value)

    async def async_alarm_disarm(self, code: str | None = None) -> None:
        """Disarm; water and smoke stay armed."""
        self._alarm.disarm()

    async def async_alarm_arm_home(self, code: str | None = None) -> None:
        """Arm home (silent); the mode then stays until disarmed."""
        self._alarm.arm(Mode.HOME)

    async def async_alarm_arm_away(self, code: str | None = None) -> None:
        """Arm away (loud); the mode then stays until disarmed."""
        self._alarm.arm(Mode.AWAY)

    async def async_alarm_trigger(self, code: str | None = None) -> None:
        """Raise an intrusion alarm by hand."""
        self._alarm.trigger()
