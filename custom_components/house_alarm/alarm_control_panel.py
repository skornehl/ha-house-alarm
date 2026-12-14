"""The alarm control panel."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.components.alarm_control_panel import AlarmControlPanelEntity
from homeassistant.components.alarm_control_panel.const import (
    AlarmControlPanelEntityFeature,
    AlarmControlPanelState,
    CodeFormat,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import HouseAlarmConfigEntry
from .const import CONF_CODE_FORMAT, CONF_CODE_HASH, DOMAIN
from .engine import Mode
from .entity import HouseAlarmEntity, add_entities
from .runtime import ISSUE_DEFAULT_CODE, HouseAlarm, default_code_issue

# Everything runs in memory; no device to protect from parallel calls.
PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HouseAlarmConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the panel of every partition."""
    alarm = entry.runtime_data
    add_entities(alarm, async_add_entities, lambda partition: [HouseAlarmPanel(alarm, partition)])


class HouseAlarmPanel(HouseAlarmEntity, AlarmControlPanelEntity):
    """Shows and switches the intrusion alarm; named after the device."""

    _attr_name = None
    _attr_code_arm_required = False
    _attr_supported_features = (
        AlarmControlPanelEntityFeature.ARM_HOME
        | AlarmControlPanelEntityFeature.ARM_NIGHT
        | AlarmControlPanelEntityFeature.ARM_AWAY
        | AlarmControlPanelEntityFeature.ARM_VACATION
        | AlarmControlPanelEntityFeature.TRIGGER
    )

    def __init__(self, alarm: HouseAlarm, partition: str) -> None:
        """Create the panel; disarming needs the code if one is set."""
        super().__init__(alarm, "panel", partition)
        self._attr_translation_key = None
        options = alarm.entry.options
        if options.get(CONF_CODE_HASH):
            self._attr_code_format = (
                CodeFormat.NUMBER
                if options.get(CONF_CODE_FORMAT) == CodeFormat.NUMBER
                else CodeFormat.TEXT
            )

    @property
    def alarm_state(self) -> AlarmControlPanelState:
        """Return the intrusion status."""
        return AlarmControlPanelState(self._engine.status.value)

    async def async_added_to_hass(self) -> None:
        """Check the default code once the registry entry is known."""
        await super().async_added_to_hass()
        self._check_default_code()

    @callback
    def async_registry_entry_updated(self) -> None:
        """Check the default code again after a change in the entity settings."""
        super().async_registry_entry_updated()
        self._check_default_code()

    @callback
    def _check_default_code(self) -> None:
        """Warn when a default code would bypass the code.

        Home Assistant fills in the default code from the entity settings
        whenever disarming comes without one.
        """
        entry = self.registry_entry
        panel_options: Mapping[str, Any] = (
            entry.options.get("alarm_control_panel", {}) if entry else {}
        )
        default_code = panel_options.get("default_code")
        if default_code and self._attr_code_format is not None:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                default_code_issue(self._partition),
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_DEFAULT_CODE,
                translation_placeholders={"entity_id": self.entity_id},
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, default_code_issue(self._partition))

    async def async_alarm_disarm(self, code: str | None = None) -> None:
        """Disarm (with the code, if one is set); water and smoke stay armed."""
        await self._alarm.async_check_code(code)
        self._alarm.disarm(self._partition)

    async def async_alarm_arm_home(self, code: str | None = None) -> None:
        """Arm home (silent); the mode then stays until disarmed."""
        self._alarm.arm(Mode.HOME, self._partition)

    async def async_alarm_arm_night(self, code: str | None = None) -> None:
        """Arm for the night: like home, with the sensors picked for the night."""
        self._alarm.arm(Mode.NIGHT, self._partition)

    async def async_alarm_arm_away(self, code: str | None = None) -> None:
        """Arm away (loud); the mode then stays until disarmed."""
        self._alarm.arm(Mode.AWAY, self._partition)

    async def async_alarm_arm_vacation(self, code: str | None = None) -> None:
        """Arm for a vacation: like away, but someone coming home changes nothing."""
        self._alarm.arm(Mode.VACATION, self._partition)

    async def async_alarm_trigger(self, code: str | None = None) -> None:
        """Raise an intrusion alarm by hand."""
        self._alarm.trigger(self._partition)
