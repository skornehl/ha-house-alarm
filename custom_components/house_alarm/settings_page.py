"""The settings page: served from www/, what it reads and how it stores changes.

Only for administrators. It works on the config entry, so it also answers while
House Alarm reloads. Neither codes nor their hashes ever leave Home Assistant
here: the page gets the settings that are on it and nothing else.

The page sends what was changed, and which state it has seen. If somebody else
changed something in the meantime, nothing is stored and the page has to say so.
Every further partition and every user is stored on its own, as in its dialog.

A code only comes in, with a POST request as from the dialog: what comes over the
websocket is in the log of Home Assistant when its debug logging is on.

The gear of the integration opens it. Home Assistant links to the dialog nowhere
else then, so "Reconfigure" has a switch that gives the gear back to the dialog:
that form does not need the page. Without the page, the gear opens the dialog, too.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping
import hashlib
from http import HTTPStatus
import json
import logging
from pathlib import Path
from types import MappingProxyType
from typing import Any

from aiohttp import web
import voluptuous as vol

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.frontend import async_remove_panel
from homeassistant.components.http import StaticPathConfig
from homeassistant.components.http.decorators import require_admin as view_for_admins
from homeassistant.components.panel_custom import async_register_panel
from homeassistant.components.websocket_api import async_register_command
from homeassistant.components.websocket_api.connection import ActiveConnection
from homeassistant.components.websocket_api.const import ERR_INVALID_FORMAT, ERR_NOT_FOUND
from homeassistant.components.websocket_api.decorators import (
    async_response,
    require_admin,
    websocket_command,
)
from homeassistant.config_entries import ConfigEntry, ConfigEntryState, ConfigSubentry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.http import KEY_HASS, HomeAssistantView
from homeassistant.helpers.selector import Selector
from homeassistant.util.hass_dict import HassKey

from .code import MIN_LENGTH
from .const import (
    ACKNOWLEDGERS,
    CONF_CONFIRM_GROUPS,
    CONF_SENSOR_MODES,
    CONF_SETTINGS_PAGE,
    DOMAIN,
    MAX_CONFIRM_GROUPS,
    PARTITION_DEFAULTS,
    RECIPIENTS,
    ROLE_OPTIONS,
    SUBENTRY_PARTITION,
    SUBENTRY_USER,
)
from .engine import MAIN, ROLE_MODES, Kind, Mode, Role
from .helpers import describe, house_name, resolve, stored_id
from .push import MOBILE_APP, phones
from .settings import (
    GROUP_FIELDS,
    Moved,
    Setting,
    SettingsError,
    page_settings,
    shown_settings,
    stored_references,
    text_options,
    with_changes,
)
from .subentries import (
    CONF_CODE,
    USER_DEFAULTS,
    async_hash_code,
    partition_changes,
    partition_settings,
    shown_partition,
    shown_user,
    user_changes,
    user_settings,
)
from .texts import read_page_texts, text
from .users import async_copy_code

_LOGGER = logging.getLogger(__name__)

# Somebody else changed the settings since the page read them.
ERR_CHANGED = "changed"

# Change it with every change of the page, see CARD_VERSION in frontend.py. A test
# compares it with the file.
PAGE_VERSION = "5"
# A browser keeps a page under its name until it loads everything again: after an
# update, only a new name brings the new page. The file takes the version from its address.
PAGE_ELEMENT = f"house-alarm-settings-{PAGE_VERSION}"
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
# The same for a further partition, which only has alarms of break-ins.
PARTITION_CONTROLS: Mapping[str, tuple[str, str]] = {
    "panel": CONTROLS["panel"],
    "alarm": ("binary_sensor", "intrusion_alarm"),
}
# Sensors that are in another partition, and in which one: storing moves them.
TAKE = {str: str}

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
    async_register_command(hass, websocket_save_partition)
    async_register_command(hass, websocket_delete_partition)
    async_register_command(hass, websocket_delete_user)
    async_register_command(hass, websocket_page_texts)


async def async_serve_page(hass: HomeAssistant) -> None:
    """Serve the file of the page, once per run."""
    if not await hass.async_add_executor_job(PAGE_FILE.is_file):
        raise FileNotFoundError(PAGE_FILE)
    hass.http.register_view(SaveUserView)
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
        webcomponent_name=PAGE_ELEMENT,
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
    try:
        connection.send_result(msg["id"], _answer(hass, _entry(hass)))
    except _Refused as err:
        connection.send_error(msg["id"], err.code, str(err))


@require_admin
@websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/settings/save",
        vol.Required("revision"): str,
        vol.Required("changes"): {str: object},
        vol.Optional("take", default={}): TAKE,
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
    try:
        entry = _entry(hass)
        if msg["revision"] != _revision(shown_settings(entry.options)):
            raise _Refused(ERR_CHANGED, "The settings were changed in the meantime")
    except _Refused as err:
        connection.send_error(msg["id"], err.code, str(err))
        return
    options, moved, errors = with_changes(hass, entry, msg["changes"], msg["take"])
    if errors:
        connection.send_result(msg["id"], _not_saved(errors))
        return
    changed = sorted(
        key
        for key in options.keys() | entry.options.keys()
        if options.get(key) != entry.options.get(key)
    )
    if changed:
        # Names only: values say who gets which alarm.
        _LOGGER.info("Changed on the settings page: %s", ", ".join(changed))
        _store_moved(hass, entry, moved)
        hass.config_entries.async_update_entry(entry, options=options)
    connection.send_result(msg["id"], {"saved": True, "changed": changed, **_answer(hass, entry)})


@require_admin
@websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/settings/save_partition",
        # Without one it is a new partition.
        vol.Optional("partition"): str,
        vol.Optional("revision"): str,
        vol.Required("changes"): {str: object},
        vol.Optional("take", default={}): TAKE,
    }
)
@callback
def websocket_save_partition(
    hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
) -> None:
    """Add a partition or store changed settings of one."""
    key = msg.get("partition")
    try:
        entry = _entry(hass)
        _check_seen(entry, SUBENTRY_PARTITION, key, msg.get("revision"))
    except _Refused as err:
        connection.send_error(msg["id"], err.code, str(err))
        return
    title, data, moved, errors = partition_changes(hass, entry, key, msg["changes"], msg["take"])
    if errors:
        connection.send_result(msg["id"], _not_saved(errors))
        return
    _store_moved(hass, entry, moved)
    connection.send_result(
        msg["id"], _store(hass, entry, SUBENTRY_PARTITION, key, title, data, msg["changes"])
    )


@require_admin
@websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/settings/delete_partition",
        vol.Required("partition"): str,
        vol.Required("revision"): str,
    }
)
@callback
def websocket_delete_partition(
    hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
) -> None:
    """Delete a partition; the update listener ends its alarm."""
    _delete(hass, connection, msg, SUBENTRY_PARTITION)


@require_admin
@websocket_command(
    {
        vol.Required("type"): f"{DOMAIN}/settings/delete_user",
        vol.Required("user"): str,
        vol.Required("revision"): str,
    }
)
@callback
def websocket_delete_user(
    hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
) -> None:
    """Delete a user with the code."""
    _delete(hass, connection, msg, SUBENTRY_USER)


class SaveUserView(HomeAssistantView):
    """Adds a user or stores a changed one, with or without another code."""

    url = f"/api/{DOMAIN}/settings/user"
    name = f"api:{DOMAIN}:settings:user"

    @view_for_admins
    async def post(self, request: web.Request) -> web.Response:
        """Take ``{"user": ..., "revision": ..., "changes": {...}}``; a new one has no user."""
        try:
            data = await request.json()
            key, revision, changes = data.get("user"), data.get("revision"), data["changes"]
            if not isinstance(changes, dict) or not isinstance(key, str | None):
                raise TypeError
        except (AttributeError, KeyError, TypeError, ValueError):
            # Without what was sent: there may be a code in it.
            return self.json_message("Invalid request", HTTPStatus.BAD_REQUEST, ERR_INVALID_FORMAT)
        try:
            return self.json(await _save_user(request.app[KEY_HASS], key, revision, changes))
        except _Refused as err:
            status = HTTPStatus.CONFLICT if err.code == ERR_CHANGED else HTTPStatus.NOT_FOUND
            return self.json_message(str(err), status, err.code)


async def _save_user(
    hass: HomeAssistant, key: str | None, revision: Any, changes: dict[str, Any]
) -> dict[str, Any]:
    """Check, calculate the hash of a new code, check again and store."""

    def look() -> tuple[ConfigEntry, str, dict[str, Any], list[SettingsError]]:
        entry = _entry(hass)
        _check_seen(entry, SUBENTRY_USER, key, revision)
        return entry, *user_changes(hass, entry, key, changes)

    entry, title, data, errors = look()
    if not errors and (code := changes.get(CONF_CODE)):
        hashed = await async_hash_code(hass, entry, key, code)
        # That took a moment, in which somebody else can have changed something.
        entry, title, data, errors = look()
        if hashed is None:
            errors = [SettingsError("user", CONF_CODE, "code_taken")]
        else:
            data |= hashed
    if errors:
        return _not_saved(errors)
    return _store(hass, entry, SUBENTRY_USER, key, title, data, changes)


class _Refused(Exception):
    """Nothing is stored, and the page has to read the settings again."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def _entry(hass: HomeAssistant) -> ConfigEntry:
    """Return the entry of House Alarm; there is one at most."""
    entries = hass.config_entries.async_entries(DOMAIN, include_ignore=False)
    if not entries:
        raise _Refused(ERR_NOT_FOUND, "House Alarm is not set up")
    return entries[0]


def _check_seen(entry: ConfigEntry, kind: str, key: str | None, revision: Any) -> None:
    """Whoever changes a partition or a user has to know what it is like now."""
    if key is None:
        return
    subentry = entry.subentries.get(key)
    if subentry is None or subentry.subentry_type != kind:
        raise _Refused(ERR_NOT_FOUND, f"There is no such {kind}")
    if revision != _revision(_shown(entry, subentry)):
        raise _Refused(ERR_CHANGED, f"The {kind} was changed in the meantime")


def _shown(entry: ConfigEntry, subentry: ConfigSubentry) -> dict[str, Any]:
    if subentry.subentry_type == SUBENTRY_USER:
        return shown_user(entry, subentry)
    return shown_partition(subentry)


def _not_saved(errors: Iterable[SettingsError]) -> dict[str, Any]:
    return {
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
    }


@callback
def _store_moved(hass: HomeAssistant, entry: ConfigEntry, moved: Moved) -> None:
    """Store what is left where sensors are taken out, right before they are put in elsewhere.

    Nothing is awaited in between, so House Alarm never starts without them.
    """
    for owner, options in moved.items():
        _LOGGER.info("Changed on the settings page: sensors leave %s", owner)
        if owner == MAIN:
            hass.config_entries.async_update_entry(entry, options=options)
        else:
            hass.config_entries.async_update_subentry(
                entry, entry.subentries[owner], data=options
            )


@callback
def _store(
    hass: HomeAssistant,
    entry: ConfigEntry,
    kind: str,
    key: str | None,
    title: str,
    data: dict[str, Any],
    changes: Mapping[str, Any],
) -> dict[str, Any]:
    """Store a partition or a user as its dialog does; the update listener does the rest."""
    if key is None:
        subentry = ConfigSubentry(
            data=MappingProxyType(data), subentry_type=kind, title=title, unique_id=None
        )
        key = subentry.subentry_id
        hass.config_entries.async_add_subentry(entry, subentry)
    else:
        hass.config_entries.async_update_subentry(
            entry, entry.subentries[key], title=title, data=data
        )
    if kind == SUBENTRY_USER:
        # At once, also while House Alarm is not loaded.
        async_copy_code(hass, entry)
    # What it is called and the values say too much.
    _LOGGER.info("Changed on the settings page, %s %s: %s", kind, key, ", ".join(sorted(changes)))
    return {"saved": True, "id": key, **_answer(hass, entry)}


@callback
def _delete(
    hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any], kind: str
) -> None:
    key = msg[kind]
    try:
        entry = _entry(hass)
        _check_seen(entry, kind, key, msg["revision"])
    except _Refused as err:
        connection.send_error(msg["id"], err.code, str(err))
        return
    hass.config_entries.async_remove_subentry(entry, key)
    if kind == SUBENTRY_USER:
        async_copy_code(hass, entry)
    _LOGGER.info("Deleted on the settings page: %s %s", kind, key)
    connection.send_result(msg["id"], {"saved": True, **_answer(hass, entry)})


def _revision(shown: Mapping[str, Any]) -> str:
    """Return what tells two states apart.

    Only of what the page shows: another code is no reason to start over.
    """
    return hashlib.sha256(json.dumps(shown, sort_keys=True).encode()).hexdigest()


def _answer(hass: HomeAssistant, entry: ConfigEntry) -> dict[str, Any]:
    settings = shown_settings(entry.options)
    partitions = {
        key: shown_partition(subentry)
        for key, subentry in entry.subentries.items()
        if subentry.subentry_type == SUBENTRY_PARTITION
    }
    known = {
        key: shown_user(entry, subentry)
        for key, subentry in entry.subentries.items()
        if subentry.subentry_type == SUBENTRY_USER
    }
    everywhere = [settings, *partitions.values()]
    references = {stored for shown in everywhere for stored in stored_references(shown)}
    return {
        # A page of another version says that it is one.
        "page_version": PAGE_VERSION,
        "revision": _revision(settings),
        "title": house_name(hass, entry),
        "settings": settings,
        "fields": _fields(page_settings()),
        "texts": {key: text(hass, key) for key in text_options(Kind)},
        "entities": {stored: _entity(hass, entry, stored) for stored in sorted(references)},
        "available": _available(hass, entry),
        "controls": _controls(hass, entry.entry_id, CONTROLS),
        "phones": _phones(hass, everywhere),
        "partitions": [
            {
                "id": key,
                "revision": _revision(shown),
                "settings": shown,
                "controls": _controls(hass, key, PARTITION_CONTROLS),
            }
            for key, shown in partitions.items()
        ],
        "partition_fields": _fields(partition_settings()),
        "users": [
            {"id": key, "revision": _revision(shown), "settings": shown}
            for key, shown in known.items()
        ],
        "user_fields": {**_fields(user_settings()), CONF_CODE: {"min_length": MIN_LENGTH}},
        # What a new one starts with.
        "new_partition": shown_settings(PARTITION_DEFAULTS, partition_settings()),
        "new_user": shown_settings(USER_DEFAULTS, user_settings()),
    }


def _controls(
    hass: HomeAssistant, owner: str, controls: Mapping[str, tuple[str, str]]
) -> dict[str, str | None]:
    registry = er.async_get(hass)
    return {
        name: registry.async_get_entity_id(domain, DOMAIN, f"{owner}_{key}")
        for name, (domain, key) in controls.items()
    }


def _fields(settings: Mapping[str, Setting]) -> dict[str, dict[str, Any]]:
    """Return what can be entered where, from the same rules that check it."""
    fields: dict[str, dict[str, Any]] = {}
    for key, setting in settings.items():
        if isinstance(setting.validator, Selector):
            fields[key] = {
                "step": setting.step,
                "optional": setting.optional,
                **setting.validator.serialize()["selector"],
            }
        else:
            fields[key] = {"step": setting.step, "optional": setting.optional}
    if CONF_SENSOR_MODES not in fields:
        return fields
    fields[CONF_SENSOR_MODES]["modes"] = {
        # What counts without an entry of its own.
        ROLE_OPTIONS[role]: [mode.value for mode in Mode if mode in modes]
        for role, modes in ROLE_MODES.items()
    }
    fields[CONF_CONFIRM_GROUPS] |= {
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


def _phones(
    hass: HomeAssistant, everywhere: Iterable[Mapping[str, Any]]
) -> list[dict[str, Any]]:
    """Return the phones with the companion app, and picked ones that are gone."""
    devices = dr.async_get(hass)
    picked = {
        device_id
        for settings in everywhere
        for keys in (RECIPIENTS, ACKNOWLEDGERS)
        for key in keys.values()
        for device_id in settings.get(key, ())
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
