"""A button for a test alarm."""
from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from . import HouseAlarmConfigEntry
from .engine import Kind
from .entity import HouseAlarmEntity
from .runtime import HouseAlarm

PARALLEL_UPDATES = 0


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HouseAlarmConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the button."""
    async_add_entities([TestAlarmButton(entry.runtime_data)])


class TestAlarmButton(HouseAlarmEntity, ButtonEntity):
    """Raises a test intrusion alarm without the siren (push and hook only)."""

    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, alarm: HouseAlarm) -> None:
        """Create the button."""
        super().__init__(alarm, "test_alarm")

    async def async_press(self) -> None:
        """Raise the test alarm."""
        self._alarm.test_alarm(Kind.INTRUSION, None, False)
