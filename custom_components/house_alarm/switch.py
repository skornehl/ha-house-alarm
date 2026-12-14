"""Siren per mode and test mode."""
from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from . import HouseAlarmConfigEntry
from .engine import Mode
from .entity import HouseAlarmEntity, add_entities
from .runtime import HouseAlarm

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HouseAlarmConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the switches."""
    alarm = entry.runtime_data
    add_entities(
        alarm,
        async_add_entities,
        lambda partition: [
            SirenSwitch(alarm, Mode.HOME, partition),
            SirenSwitch(alarm, Mode.AWAY, partition),
        ],
    )
    async_add_entities([TestModeSwitch(alarm)])


class SirenSwitch(HouseAlarmEntity, SwitchEntity):
    """Whether an intrusion alarm in a mode turns the siren on."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, alarm: HouseAlarm, mode: Mode, partition: str) -> None:
        """Create the switch."""
        super().__init__(alarm, f"siren_{mode.value}", partition)
        self._mode = mode

    @property
    def is_on(self) -> bool:
        """Return whether the siren is on for the mode."""
        return self._engine.siren_enabled[self._mode]

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Use the siren in this mode."""
        self._alarm.set_siren_enabled(self._mode, True, self._partition)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Push only in this mode."""
        self._alarm.set_siren_enabled(self._mode, False, self._partition)


class TestModeSwitch(HouseAlarmEntity, SwitchEntity):
    """Test mode: no siren, pushes marked as test; switches itself off."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, alarm: HouseAlarm) -> None:
        """Create the switch."""
        super().__init__(alarm, "test_mode")

    @property
    def is_on(self) -> bool:
        """Return whether test mode is on."""
        return self._alarm.house.test_mode(dt_util.utcnow())

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return when test mode ends."""
        until = self._alarm.engine.test_mode_until
        return {"ends": until.isoformat() if until else None}

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Start test mode."""
        self._alarm.set_test_mode(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """End test mode."""
        self._alarm.set_test_mode(False)
