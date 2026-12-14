"""House Alarm: an alarm system armed by the door lock.

Locking arms it, unlocking disarms it, and presence decides between a silent
alarm (someone is at home) and a loud one (nobody is). Water and smoke sensors
are always armed and share the push, siren and acknowledge logic.

engine.py holds the state machine, runtime.py connects it to Home Assistant.
"""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN
from .missing import ISSUE_MISSING
from .runtime import (
    ISSUE_DEFAULT_CODE,
    ISSUE_NO_PHONE,
    ISSUE_TEST_MODE,
    HouseAlarm,
    async_remove_store,
)
from .services import async_setup_services

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

type HouseAlarmConfigEntry = ConfigEntry[HouseAlarm]

PLATFORMS = [
    Platform.ALARM_CONTROL_PANEL,
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.EVENT,
    Platform.SENSOR,
    Platform.SWITCH,
]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register the actions (they work once the entry is loaded)."""
    async_setup_services(hass)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: HouseAlarmConfigEntry) -> bool:
    """Set up House Alarm from a config entry."""
    alarm = HouseAlarm(hass, entry)
    await alarm.async_load()
    entry.runtime_data = alarm
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # After the entities, so they see the first state.
    alarm.async_start()
    entry.async_on_unload(alarm.async_stop)
    entry.async_on_unload(entry.add_update_listener(_async_entry_changed))
    return True


async def _async_entry_changed(hass: HomeAssistant, entry: HouseAlarmConfigEntry) -> None:
    """Start over with other settings; another title changes nothing."""
    if entry.runtime_data.settings_changed:
        hass.config_entries.async_schedule_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: HouseAlarmConfigEntry) -> bool:
    """Unload a config entry and keep its state."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_save_now()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: HouseAlarmConfigEntry) -> None:
    """Delete the stored state and the repair issues."""
    await async_remove_store(hass, entry.entry_id)
    for issue_id in (ISSUE_MISSING, ISSUE_DEFAULT_CODE, ISSUE_NO_PHONE, ISSUE_TEST_MODE):
        ir.async_delete_issue(hass, DOMAIN, issue_id)
