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
from .const import CONF_CODE_ARM_REQUIRED, DOMAIN
from .engine import Mode
from .entity import HouseAlarmEntity, add_entities
from .runtime import ISSUE_DEFAULT_CODE, HouseAlarm, default_code_issue
from .users import Right, users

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
    # Set with the codes; Home Assistant then asks for one on arming.
    _attr_code_arm_required = False
    _attr_supported_features = (
        AlarmControlPanelEntityFeature.ARM_HOME
        | AlarmControlPanelEntityFeature.ARM_NIGHT
        | AlarmControlPanelEntityFeature.ARM_AWAY
        | AlarmControlPanelEntityFeature.ARM_VACATION
        | AlarmControlPanelEntityFeature.TRIGGER
    )

    def __init__(self, alarm: HouseAlarm, partition: str) -> None:
        """Create the panel; disarming needs a code once somebody has one."""
        super().__init__(alarm, "panel", partition)
        self._attr_translation_key = None
        known = users(alarm.entry)
        if alarm.code_required:
            # A keypad only if everybody whose code works can use it.
            formats = {user.code_format for user in known if user.enabled}
            self._attr_code_format = (
                CodeFormat.NUMBER if formats == {CodeFormat.NUMBER} else CodeFormat.TEXT
            )
            self._attr_code_arm_required = alarm.entry.options.get(CONF_CODE_ARM_REQUIRED, False)

    @property
    def alarm_state(self) -> AlarmControlPanelState:
        """Return the intrusion status."""
        return AlarmControlPanelState(self._engine.status.value)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """For a dashboard: which delay runs until when, and the alarms of this partition.

        The alarm sensors of the house cover every partition; only this says
        where an alarm is. Water, smoke and the like belong to the house.
        """
        delay = self._engine.delay
        return {
            "delay": delay[0] if delay else None,
            "delay_ends": delay[1].isoformat() if delay else None,
            "alarms": sorted({i.kind.value for i in self._engine.incidents.values()}),
        }

    @property
    def changed_by(self) -> str | None:
        """Return whose code armed or disarmed it last; nobody's for the door."""
        return self._alarm.changed_by(self._partition)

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
        """Disarm (with a code, if somebody has one); water and smoke stay armed."""
        user = await self._alarm.async_check_code(code, Right.DISARM, [self._partition])
        self._alarm.disarm(self._partition, user)

    async def _async_arm(self, mode: Mode, code: str | None) -> None:
        """Arm, with a code only if the options ask for one."""
        user = None
        if self._attr_code_arm_required:
            user = await self._alarm.async_check_code(code, Right.ARM, [self._partition])
        self._alarm.arm(mode, self._partition, user)

    async def async_alarm_arm_home(self, code: str | None = None) -> None:
        """Arm home (silent); the mode then stays until disarmed."""
        await self._async_arm(Mode.HOME, code)

    async def async_alarm_arm_night(self, code: str | None = None) -> None:
        """Arm for the night: like home, with the sensors picked for the night."""
        await self._async_arm(Mode.NIGHT, code)

    async def async_alarm_arm_away(self, code: str | None = None) -> None:
        """Arm away (loud); the mode then stays until disarmed."""
        await self._async_arm(Mode.AWAY, code)

    async def async_alarm_arm_vacation(self, code: str | None = None) -> None:
        """Arm for a vacation: like away, but someone coming home changes nothing."""
        await self._async_arm(Mode.VACATION, code)

    async def async_alarm_trigger(self, code: str | None = None) -> None:
        """Raise an intrusion alarm by hand."""
        self._alarm.trigger(self._partition)
