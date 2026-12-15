"""Diagnostics: settings and the alarm state.

Left out: names and code hashes of the users, push tokens, texts and Wi-Fi
names. People and phones are only counted. Further partitions come without
their names.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.core import HomeAssistant

from . import HouseAlarmConfigEntry
from .const import (
    ACKNOWLEDGERS,
    CONF_CODE_HASH,
    CONF_HOME_SSIDS,
    CONF_MQTT_NAME,
    CONF_MQTT_TOPIC,
    CONF_PERSONS,
    CONF_PRESENCE_SOURCES,
    RECIPIENTS,
    TEXT_KEYS,
)
from .engine import Engine
from .helpers import option
from .runtime import HouseAlarm
from .users import users

COUNTED = {CONF_PERSONS, CONF_PRESENCE_SOURCES, *RECIPIENTS.values(), *ACKNOWLEDGERS.values()}
TO_REDACT = {
    CONF_CODE_HASH,
    CONF_HOME_SSIDS,
    # Made of names.
    CONF_MQTT_NAME,
    CONF_MQTT_TOPIC,
    *(
        f"{key}_{part}"
        for keys in TEXT_KEYS.values()
        for key in keys
        for part in ("title", "message")
    ),
}


def _settings(options: Mapping[str, Any]) -> dict[str, Any]:
    counted = {key: len(value) if key in COUNTED else value for key, value in options.items()}
    return async_redact_data(counted, TO_REDACT)


def _state(alarm: HouseAlarm, engine: Engine) -> dict[str, Any]:
    """Return the state of a partition with entity IDs instead of registry IDs."""
    state = engine.as_dict()
    state["bypassed"] = sorted(engine.left_out())

    def incident(data: dict[str, Any] | None) -> dict[str, Any] | None:
        if data is None:
            return None
        data = {key: value for key, value in data.items() if key != "token"}
        for key in ("sensors", "unanswered", "released"):
            if key in data:
                data[key] = [alarm.entity_id(stored) for stored in data[key]]
        return data

    state["incidents"] = [incident(data) for data in state["incidents"]]
    state["last"] = incident(state["last"])
    state["sensors"] = {
        alarm.entity_id(stored): value for stored, value in state["sensors"].items()
    }
    for key in ("bypassed", "counted", "faults"):
        state[key] = [alarm.entity_id(stored) for stored in state[key]]
    state["hits"] = {alarm.entity_id(stored): hit for stored, hit in state["hits"].items()}
    if "handled" in state:
        state["handled"] = {
            alarm.entity_id(stored): item for stored, item in state["handled"].items()
        }
    state["pending_more"] = [alarm.entity_id(stored) for stored in state["pending_more"]]
    for key in ("pending_sensor", "again_by"):
        if state.get(key) is not None:
            state[key] = alarm.entity_id(state[key])

    def deadline(key: str) -> str:
        name, _, stored = key.partition(":")
        return f"fault:{alarm.entity_id(stored)}" if name == "fault" else key

    state["deadlines"] = {deadline(key): value for key, value in state["deadlines"].items()}
    return state


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: HouseAlarmConfigEntry
) -> dict[str, Any]:
    """Return the settings and the state of the alarm."""
    alarm = entry.runtime_data
    presence = {
        *option(entry.options, CONF_PERSONS),
        *option(entry.options, CONF_PRESENCE_SOURCES),
    }
    return {
        "entry": {
            "version": entry.version,
            "minor_version": entry.minor_version,
            "options": _settings(entry.options),
        },
        "state": _state(alarm, alarm.engine),
        "partitions": [
            {
                "options": _settings(subentry.data),
                "state": _state(alarm, alarm.house.partitions[key]),
            }
            for key, subentry in alarm.subentries.items()
        ],
        "users": [
            {
                "enabled": user.enabled,
                "code_format": user.code_format,
                "rights": sorted(user.rights),
                "partitions": sorted(user.partitions),
            }
            for user in users(entry)
        ],
        # People are counted, not named.
        "missing": sorted(
            alarm.entity_id(stored) for stored in alarm.missing if stored not in presence
        ),
        "missing_presence": len(presence.intersection(alarm.missing)),
        "people_home": len(alarm.people_home()),
    }
