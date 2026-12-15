"""The settings page: served from www/, what it reads and how it stores changes.

Only for administrators. It works on the config entry, so it also answers while
House Alarm reloads. Neither codes nor their hashes ever leave Home Assistant
here: the page gets the settings that are on it and nothing else.

The page sends what was changed, and which state it has seen. If somebody else
changed something in the meantime, nothing is stored and the page has to say so.

The gear of the integration opens it. Home Assistant links to the dialog nowhere
else then, so "Reconfigure" has a switch that gives the gear back to the dialog:
that form does not need the page. Without the page, the gear opens the dialog, too.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
import hashlib
import json
import logging
from pathlib import Path
from typing import Any

import voluptuous as vol

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.frontend import async_remove_panel
from homeassistant.components.http import StaticPathConfig
from homeassistant.components.panel_custom import async_register_panel
from homeassistant.components.websocket_api import async_register_command
from homeassistant.components.websocket_api.connection import ActiveConnection
from homeassistant.components.websocket_api.const import ERR_NOT_FOUND
from homeassistant.components.websocket_api.decorators import (
    async_response,
    require_admin,
    websocket_command,
)
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.selector import Selector
from homeassistant.util.hass_dict import HassKey

from .const import (
    ACKNOWLEDGERS,
    ARMED_BY_MAIN,
    CONF_ARMED_BY,
    CONF_SETTINGS_PAGE,
    DOMAIN,
    MAX_CONFIRM_GROUPS,
    RECIPIENTS,
    ROLE_OPTIONS,
    SUBENTRY_PARTITION,
)
from .engine import ROLE_MODES, Kind, Mode, Role
from .helpers import describe, house_name, option, resolve, stored_id
from .push import MOBILE_APP, phones
from .settings import (
    GROUP_FIELDS,
    page_settings,
    shown_settings,
    stored_references,
    text_options,
    with_changes,
)
from .texts import read_page_texts, text
from .users import users

_LOGGER = logging.getLogger(__name__)

# Somebody else changed the settings since the page read them.
ERR_CHANGED = "changed"

# Change it with every change of the page, see CARD_VERSION in frontend.py. A test
# compares it with the file.
PAGE_VERSION = "2"
PAGE_URL = f"/{DOMAIN}_static/house-alarm-settings.js"
PAGE_FILE = Path(__file__).parent / "www" / "house-alarm-settings.js"
# Not "house-alarm": that may well be a dashboard of the user.
PAGE_PATH = "house-alarm-settings"

# Whether the file of the page is served, and what the gear opens since the page
# was registered: our domain, or None for the dialog.
_SERVED: HassKey[bool] = HassKey(f"{DOMAIN}_page_served")
_GEAR: HassKey[str | None] = HassKey(f"{DOMAIN}_page_gear")

# What the page shows or switches of House Alarm itself: domain and key.
CONTROLS: Mapping[str, tuple[str, str]] = {
    "panel": ("alarm_control_panel", "panel"),
    "status": ("sensor", "status"),
    "alarm": ("binary_sensor", "alarm"),
    "test_mode": ("switch", "test_mode"),
    "siren_home": ("switch", "siren_home"),
    "siren_away": ("switch", "siren_away"),
}

# What a sensor is probably for, when it is not used yet.
SUGGESTED_ROLES: Mapping[str, Role] = {
    BinarySensorDeviceClass.DOOR: Role.PERIMETER,
    BinarySensorDeviceClass.GARAGE_DOOR: Role.PERIMETER,
    BinarySensorDeviceClass.OPENING: Role.PERIMETER,
    BinarySensorDeviceClass.WINDOW: Role.PERIMETER,
    BinarySensorDeviceClass.MOTION: Role.INTERIOR,
    BinarySensorDeviceClass.OCCUPANCY: Role.INTERIOR,
    BinarySensorDeviceClass.PRESENCE: Role.INTERIOR,
    BinarySensorDeviceClass.MOISTURE: Role.WATER,
    BinarySensorDeviceClass.SMOKE: Role.SMOKE,
    BinarySensorDeviceClass.CO: Role.CARBON_MONOXIDE,
    BinarySensorDeviceClass.GAS: Role.GAS,
    BinarySensorDeviceClass.HEAT: Role.HEAT,
}


@callback
def async_setup_settings_page(hass: HomeAssistant) -> None:
    """Register the commands of the page, once per run."""
    async_register_command(hass, websocket_get_settings)
    async_register_command(hass, websocket_save_settings)
    async_register_command(hass, websocket_page_texts)


async def async_serve_page(hass: HomeAssistant) -> None:
    """Serve the file of the page, once per run."""
    if not await hass.async_add_executor_job(PAGE_FILE.is_file):
        raise FileNotFoundError(PAGE_FILE)
    await hass.http.async_register_static_paths(
        [StaticPathConfig(PAGE_URL, str(PAGE_FILE), cache_headers=False)]
    )
    hass.data[_SERVED] = True


async def async_show_page(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Register the page, or change what the gear opens. Without a title it is in no sidebar.

    Nothing happens without a change: saving on the page loads House Alarm again,
    and whoever is on it must not be thrown out.
    """
    gear = DOMAIN if entry.data.get(CONF_SETTINGS_PAGE, True) else None
    if not hass.data.get(_SERVED) or (_GEAR in hass.data and hass.data[_GEAR] == gear):
        return
    async_hide_page(hass)
    await async_register_panel(
        hass,
        frontend_url_path=PAGE_PATH,
        webcomponent_name="house-alarm-settings",
        module_url=f"{PAGE_URL}?v={PAGE_VERSION}",
        require_admin=True,
        config_panel_domain=gear,
    )
    hass.data[_GEAR] = gear


@callback
def async_hide_page(hass: HomeAssistant) -> None:
    """Take the page away, if it is ours."""
    if _GEAR in hass.data:
        del hass.data[_GEAR]
        async_remove_panel(hass, PAGE_PATH)


@require_admin
@websocket_command(
    {vol.Required("type"): f"{DOMAIN}/settings/texts", vol.Required("language"): str}
)
@async_response
async def websocket_page_texts(
    hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
) -> None:
    """Send the texts of the page in the language of the user."""
    texts = await hass.async_add_executor_job(read_page_texts, msg["language"])
    connection.send_result(msg["id"], texts)


@require_admin
@websocket_command({vol.Required("type"): f"{DOMAIN}/settings/get"})
@callback
def websocket_get_settings(
    hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
) -> None:
    """Send the settings and what the page needs to show them."""
    if (entry := _entry(hass, connection, msg)) is not None:
        connection.send_result(msg["id"], _answer(hass, entry))


@require_admin
@websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/settings/save",
        vol.Required("revision"): str,
        vol.Required("changes"): {str: object},
    }
)
@callback
def websocket_save_settings(
    hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
) -> None:
    """Store changed settings; the update listener reloads the entry.

    Nothing is awaited between the comparison and storing, so nobody can get in
    between.
    """
    if (entry := _entry(hass, connection, msg)) is None:
        return
    if msg["revision"] != _revision(entry.options):
        connection.send_error(msg["id"], ERR_CHANGED, "The settings were changed in the meantime")
        return
    options, errors = with_changes(hass, entry, msg["changes"])
    if errors:
        connection.send_result(
            msg["id"],
            {
                "saved": False,
                "errors": [
                    {
                        "step": error.step,
                        "setting": error.setting,
                        "error": error.error,
                        "placeholders": dict(error.placeholders or {}),
                    }
                    for error in errors
                ],
            },
        )
        return
    changed = sorted(
        key
        for key in options.keys() | entry.options.keys()
        if options.get(key) != entry.options.get(key)
    )
    if changed:
        # Names only: values say who gets which alarm.
        _LOGGER.info("Changed on the settings page: %s", ", ".join(changed))
        hass.config_entries.async_update_entry(entry, options=options)
    connection.send_result(msg["id"], {"saved": True, "changed": changed, **_answer(hass, entry)})


def _entry(
    hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
) -> ConfigEntry | None:
    """Return the entry of House Alarm (there is one at most), or say that there is none."""
    entries = hass.config_entries.async_entries(DOMAIN, include_ignore=False)
    if not entries:
        connection.send_error(msg["id"], ERR_NOT_FOUND, "House Alarm is not set up")
        return None
    return entries[0]


def _revision(options: Mapping[str, Any]) -> str:
    """Return what tells two states of the settings apart.

    Only of what the page shows: another code is no reason to start over.
    """
    stored = json.dumps(shown_settings(options), sort_keys=True)
    return hashlib.sha256(stored.encode()).hexdigest()


def _answer(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    settings = shown_settings(entry.options)
    return {
        "revision": _revision(entry.options),
        "title": house_name(hass, entry),
        "settings": settings,
        "fields": _fields(),
        "texts": {key: text(hass, key) for key in text_options(Kind)},
        "entities": {
            stored: _entity(hass, entry, stored) for stored in sorted(stored_references(settings))
        },
        "available": _available(hass, entry),
        "controls": {
            name: er.async_get(hass).async_get_entity_id(domain, DOMAIN, f"{entry.entry_id}_{key}")
            for name, (domain, key) in CONTROLS.items()
        },
        "phones": _phones(hass, settings),
        "partitions": [
            {
                "id": key,
                "name": subentry.title,
                "armed_by": subentry.data.get(CONF_ARMED_BY, ARMED_BY_MAIN),
                "sensors": sum(len(option(subentry.data, role)) for role in ROLE_OPTIONS.values()),
            }
            for key, subentry in entry.subentries.items()
            if subentry.subentry_type == SUBENTRY_PARTITION
        ],
        "users": [
            {
                "id": user.key,
                "name": user.name,
                "enabled": user.enabled,
                "rights": sorted(user.rights),
                "partitions": sorted(user.partitions),
            }
            for user in users(entry)
        ],
    }


def _fields() -> dict[str, dict[str, Any]]:
    """Return what can be entered where, from the same rules that check it."""
    fields = {}
    for key, setting in page_settings().items():
        if isinstance(setting.validator, Selector):
            fields[key] = {
                "step": setting.step,
                "optional": setting.optional,
                **setting.validator.serialize()["selector"],
            }
        else:
            fields[key] = {"step": setting.step, "optional": setting.optional}
    fields["sensor_modes"]["modes"] = {
        # What counts without an entry of its own.
        ROLE_OPTIONS[role]: [mode.value for mode in Mode if mode in modes]
        for role, modes in ROLE_MODES.items()
    }
    fields["confirm_groups"] |= {
        "groups": MAX_CONFIRM_GROUPS,
        **{
            str(marker): validator.serialize()["selector"]
            for marker, validator in GROUP_FIELDS.items()
        },
    }
    return fields


def _entity(hass: HomeAssistant, entry: ConfigEntry, stored: str) -> dict[str, Any]:
    """Return what an entity in the settings is called, also when it is gone."""
    registry = er.async_get(hass)
    entity_id = resolve(registry, stored)
    state = hass.states.get(entity_id) if entity_id else None
    if entity_id is None or (state is None and registry.async_get(entity_id) is None):
        name = stored
        if entry.state is ConfigEntryState.LOADED:
            name = entry.runtime_data.name(stored)
        return {
            "entity_id": entity_id,
            "name": name,
            "room": None,
            "device_class": None,
            "missing": True,
        }
    place = describe(hass, entity_id)
    return {
        "entity_id": entity_id,
        "name": place.name,
        "room": place.room,
        "device_class": _device_class(hass, entity_id),
        "missing": False,
    }


def _device_class(hass: HomeAssistant, entity_id: str) -> str | None:
    """Return what kind of sensor it is, also while it does not answer."""
    registered = er.async_get(hass).async_get(entity_id)
    if registered and (known := registered.device_class or registered.original_device_class):
        return known
    state = hass.states.get(entity_id)
    return state.attributes.get("device_class") if state else None


def _available(hass: HomeAssistant, entry: ConfigEntry) -> list[dict[str, Any]]:
    """Return the detectors that are in no partition yet, with what they are probably for."""
    registry = er.async_get(hass)
    used = {
        stored_id(registry, stored)
        for options in (entry.options, *(s.data for s in entry.subentries.values()))
        for key in ROLE_OPTIONS.values()
        for stored in options.get(key, ())
    }
    found = []
    for state in hass.states.async_all("binary_sensor"):
        device_class = _device_class(hass, state.entity_id)
        role = SUGGESTED_ROLES.get(device_class or "")
        registered = registry.async_get(state.entity_id)
        if role is None or stored_id(registry, state.entity_id) in used:
            continue
        if registered and (
            registered.platform == DOMAIN or registered.hidden_by or registered.entity_category
        ):
            # Our own alarms, and what is not meant to be used.
            continue
        place = describe(hass, state.entity_id)
        found.append(
            {
                "id": stored_id(registry, state.entity_id),
                "entity_id": state.entity_id,
                "name": place.name,
                "room": place.room,
                "device_class": device_class,
                "role": ROLE_OPTIONS[role],
            }
        )
    return sorted(found, key=lambda item: (item["name"].casefold(), item["entity_id"]))


def _phones(hass: HomeAssistant, settings: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return the phones with the companion app, and picked ones that are gone."""
    devices = dr.async_get(hass)
    picked = {
        device_id
        for keys in (RECIPIENTS, ACKNOWLEDGERS)
        for key in keys.values()
        for device_id in settings[key]
    }
    apps: Iterable[ConfigEntry] = hass.config_entries.async_entries(MOBILE_APP)
    ids = {
        device.id
        for app in apps
        for device in dr.async_entries_for_config_entry(devices, app.entry_id)
    }
    existing = [device_id for device_id in ids | picked if devices.async_get(device_id)]
    found = {phone.device_id: phone.name for phone in phones(hass, existing)}
    return [
        *(
            {"id": device_id, "name": name, "missing": False}
            for device_id, name in sorted(found.items(), key=lambda item: item[1].casefold())
        ),
        *({"id": device_id, "name": None, "missing": True} for device_id in sorted(picked - found.keys())),
    ]
