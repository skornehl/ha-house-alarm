"""House Alarm: an alarm system armed by the door lock.

Locking arms it, unlocking disarms it, and presence decides between a silent
alarm (someone is at home) and a loud one (nobody is). Water and smoke sensors
are always armed and share the push, siren and acknowledge logic.

engine.py holds the state machine, runtime.py connects it to Home Assistant.
"""
from __future__ import annotations

import logging

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import config_validation as cv, issue_registry as ir
from homeassistant.helpers.typing import ConfigType

from .const import DOMAIN
from .frontend import async_register_card
from .mqtt_link import async_name_partition_topics
from .push import async_update_phone_ids
from .runtime import HouseAlarm, async_remove_store
from .services import async_setup_services
from .settings_page import (
    async_hide_page,
    async_serve_page,
    async_setup_settings_page,
    async_show_page,
)
from .texts import async_setup_texts
from .users import async_copy_code, async_take_over_code

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

_LOGGER = logging.getLogger(__name__)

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
    """Register the actions (they work once the entry is loaded), the page and the card."""
    async_setup_services(hass)
    async_setup_settings_page(hass)
    await async_setup_texts(hass)
    if "frontend" in hass.config.components:
        try:
            await async_register_card(hass)
        except Exception:
            # The house is watched without its card, too.
            _LOGGER.exception("Could not set up the dashboard card")
        try:
            await async_serve_page(hass)
        except Exception:
            _LOGGER.exception("Could not set up the settings page")
    return True


async def _async_show_page(hass: HomeAssistant, entry: HouseAlarmConfigEntry) -> None:
    """Have the gear open what the user wants. The alarm works without it."""
    try:
        await async_show_page(hass, entry)
    except Exception:
        # The gear opens the dialog then.
        _LOGGER.exception("Could not set up the settings page")


async def async_setup_entry(hass: HomeAssistant, entry: HouseAlarmConfigEntry) -> bool:
    """Set up House Alarm from a config entry."""
    async_take_over_code(hass, entry)
    async_name_partition_topics(hass, entry)
    async_update_phone_ids(hass, entry)
    alarm = HouseAlarm(hass, entry)
    await alarm.async_load()
    entry.runtime_data = alarm
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    # After the entities, so they see the first state.
    alarm.async_start()
    entry.async_on_unload(alarm.async_stop)
    entry.async_on_unload(entry.add_update_listener(_async_entry_changed))
    await _async_show_page(hass, entry)
    if alarm.settings_changed:
        # Stored while it was starting, when nobody was listening yet.
        await _async_entry_changed(hass, entry)
    return True


async def _async_entry_changed(hass: HomeAssistant, entry: HouseAlarmConfigEntry) -> None:
    """Start over with other settings; another title changes nothing."""
    if async_copy_code(hass, entry):
        # Called again for that change.
        return
    await _async_show_page(hass, entry)
    alarm = entry.runtime_data
    if alarm.settings_changed:
        alarm.async_end_deleted()
        if not alarm.replaced:
            alarm.replaced = True
            # Not yet: a sensor that moves is stored in two steps, one right after the
            # other, and House Alarm must not start in between.
            hass.loop.call_soon(_reload, hass, entry)


@callback
def _reload(hass: HomeAssistant, entry: HouseAlarmConfigEntry) -> None:
    """Start with the settings there are now, unless it is ending anyway."""
    if entry.state in (ConfigEntryState.LOADED, ConfigEntryState.SETUP_IN_PROGRESS):
        hass.config_entries.async_schedule_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: HouseAlarmConfigEntry) -> bool:
    """Unload a config entry and keep its state."""
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.async_save_now()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: HouseAlarmConfigEntry) -> None:
    """Delete the stored state, the settings page and the repair issues."""
    await async_remove_store(hass, entry.entry_id)
    async_hide_page(hass)
    # There is one entry only, so all of them belong to it.
    for domain, issue_id in list(ir.async_get(hass).issues):
        if domain == DOMAIN:
            ir.async_delete_issue(hass, DOMAIN, issue_id)
