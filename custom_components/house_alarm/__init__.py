"""House Alarm: an alarm system armed by the door lock.

Locking arms it, unlocking disarms it, and presence decides between a silent
alarm (someone is at home) and a loud one (nobody is). Water and smoke sensors
are always armed and share the push, siren and acknowledge logic.

The state machine lives in engine.py; the entities and the wiring to Home
Assistant follow.
"""
from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

type HouseAlarmConfigEntry = ConfigEntry[None]


async def async_setup_entry(hass: HomeAssistant, entry: HouseAlarmConfigEntry) -> bool:
    """Set up House Alarm from a config entry."""
    return True


async def async_unload_entry(hass: HomeAssistant, entry: HouseAlarmConfigEntry) -> bool:
    """Unload a config entry."""
    return True
