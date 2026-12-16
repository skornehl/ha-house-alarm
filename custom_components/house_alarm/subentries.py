"""Further partitions and users: what there is, how it is checked and how it is stored.

Both are sub-entries. Their dialogs (config_flow.py) and the settings page
(settings_page.py) use the same, as settings.py is for the settings of the house.
"""
from __future__ import annotations

from collections.abc import Collection, Mapping, Set as AbstractSet
from functools import cache
from types import MappingProxyType
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers.selector import (
    BooleanSelector,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
)

from .code import MIN_LENGTH, hash_new_code
from .const import (
    ALL_PARTITIONS,
    ARMED_BY_HAND,
    ARMED_BY_MAIN,
    CONF_ARMED_BY,
    CONF_AWAY_ENTRY_DELAY,
    CONF_AWAY_EXIT_DELAY,
    CONF_CODE_FORMAT,
    CONF_CODE_HASH,
    CONF_ENABLED,
    CONF_ENTRY_SENSORS,
    CONF_HOME_ENTRY_DELAY,
    CONF_HOME_EXIT_DELAY,
    CONF_INTERIOR_SENSORS,
    CONF_MQTT_NAME,
    CONF_OUTAGE_ALARM,
    CONF_PARTITIONS,
    CONF_PERIMETER_SENSORS,
    CONF_RIGHTS,
    PARTITION_DEFAULTS,
    SUBENTRY_PARTITION,
)
from .engine import MAIN, Kind
from .helpers import house_name
from .mqtt_link import unique_name
from .settings import (
    CONTACTS,
    Moved,
    Setting,
    SettingsError,
    changed_options,
    check_groups,
    check_push,
    check_sensors,
    check_topic,
    failed_checks,
    give_up,
    group_steps,
    intrusion_sensors,
    number_field,
    phone_fields,
    pick_from,
    sensors_elsewhere,
    settings_of,
    shown_settings,
    taken_names,
    without_removed_sensors,
)
from .users import Right, users

# What is typed in. Only its hash is stored.
CONF_CODE = "code"

# Partitions

PARTITION_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_NAME): TextSelector(),
        vol.Required(CONF_ARMED_BY, default=ARMED_BY_MAIN): SelectSelector(
            SelectSelectorConfig(
                options=[ARMED_BY_MAIN, ARMED_BY_HAND],
                mode=SelectSelectorMode.LIST,
                translation_key="armed_by",
            )
        ),
        vol.Optional(CONF_ENTRY_SENSORS, default=[]): CONTACTS,
        vol.Optional(CONF_PERIMETER_SENSORS, default=[]): CONTACTS,
        vol.Optional(CONF_INTERIOR_SENSORS, default=[]): CONTACTS,
    }
)


def delays_schema(intrusion: list[str]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_HOME_EXIT_DELAY): number_field(600, "s"),
            vol.Required(CONF_HOME_ENTRY_DELAY): number_field(600, "s"),
            vol.Required(CONF_AWAY_EXIT_DELAY): number_field(600, "s"),
            vol.Required(CONF_AWAY_ENTRY_DELAY): number_field(600, "s"),
            vol.Optional(CONF_OUTAGE_ALARM, default=[]): pick_from(intrusion),
        }
    )


PARTITION_PUSH_SCHEMA = vol.Schema(phone_fields([Kind.INTRUSION]))
PARTITION_MQTT_SCHEMA = vol.Schema({vol.Required(CONF_MQTT_NAME): TextSelector()})


@cache
def partition_settings() -> dict[str, Setting]:
    """Return every setting of a further partition, by the step of its dialog."""
    return settings_of(
        {
            "sensors": PARTITION_SCHEMA,
            "delays": delays_schema([]),
            **group_steps(),
            "push": PARTITION_PUSH_SCHEMA,
            "broker": PARTITION_MQTT_SCHEMA,
        },
    )


def _others(entry: ConfigEntry, kind: str, key: str | None) -> list[ConfigSubentry]:
    """Return the other sub-entries of a kind; without a key all of them."""
    return [s for k, s in entry.subentries.items() if k != key and s.subentry_type == kind]


def _check_name(name: str, taken: Collection[str]) -> dict[str, str]:
    if not name.strip():
        return {CONF_NAME: "name_missing"}
    if name.strip().casefold() in {other.casefold() for other in taken}:
        return {CONF_NAME: "name_taken"}
    return {}


def check_partition(
    hass: HomeAssistant,
    entry: ConfigEntry,
    key: str | None,
    options: Mapping[str, Any],
    elsewhere: AbstractSet[str],
) -> dict[str, str]:
    """A partition has a name of its own, and sensors that are in no other one.

    Not the name of the house either, as it is stored or as it is shown. One that
    has such a name from an older version keeps it until it is renamed.
    """
    name = options[CONF_NAME]
    others = (other.title for other in _others(entry, SUBENTRY_PARTITION, key))
    if key is None or name.strip() != entry.subentries[key].title:
        if errors := _check_name(name, [entry.title, house_name(hass, entry), *others]):
            return errors
    if not intrusion_sensors(options):
        return {"base": "no_sensors"}
    return check_sensors(hass, options, elsewhere)


def check_topic_level(entry: ConfigEntry, key: str | None, name: str) -> dict[str, str]:
    """The level can be published to, and no other partition has it."""
    if not check_topic(name, level=True):
        return {CONF_MQTT_NAME: "invalid_topic"}
    if name in _topic_levels(entry, key):
        return {CONF_MQTT_NAME: "mqtt_name_taken"}
    return {}


def _topic_levels(entry: ConfigEntry, key: str | None = None) -> set[str]:
    others = _others(entry, SUBENTRY_PARTITION, key)
    return {name for other in others if (name := other.data.get(CONF_MQTT_NAME))}


def new_partition(entry: ConfigEntry, options: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    """Return the name of a new partition and what is stored: the rest has defaults.

    Its topic level is fixed now, so renaming it later keeps the topics.
    """
    data = {**PARTITION_DEFAULTS, **options}
    title = data.pop(CONF_NAME).strip()
    data.setdefault(CONF_MQTT_NAME, unique_name(title, _topic_levels(entry)))
    return title, data


def shown_partition(subentry: ConfigSubentry) -> dict[str, Any]:
    """Return the settings of a partition as they are stored, with its name."""
    return shown_settings({**subentry.data, CONF_NAME: subentry.title}, partition_settings())


def partition_changes(
    hass: HomeAssistant,
    entry: ConfigEntry,
    key: str | None,
    changes: Mapping[str, Any],
    take: Mapping[str, str] | None = None,
) -> tuple[str, dict[str, Any], Moved, list[SettingsError]]:
    """Return name and data of a partition with some settings changed, or what is wrong.

    Without a key it is a new one. As for the house, only what is different is
    touched, only steps with a change are checked, and others can give up a
    sensor for it.
    """
    if key is None:
        before: dict[str, Any] = {}
    else:
        before = {**entry.subentries[key].data, CONF_NAME: entry.subentries[key].title}
    changed = changed_options(hass, before, changes, partition_settings())
    options = changed.options
    if key is None:
        options.setdefault(CONF_NAME, "")
    errors = changed.errors
    moved: Moved = {}
    if not errors and (changed.steps or key is None):
        moved, last = give_up(hass, entry, key, options, take or {})
        elsewhere = sensors_elsewhere(hass, entry, key, moved)
        errors = last + failed_checks(
            {
                "sensors": lambda: check_partition(hass, entry, key, options, elsewhere),
                "confirm": lambda: check_groups(hass, options),
                "push": lambda: check_push(options),
                "broker": lambda: check_topic_level(entry, key, options[CONF_MQTT_NAME]),
            },
            changed.steps | ({"sensors"} if key is None else set()),
            lambda: taken_names(hass, options, elsewhere),
        )
    if errors:
        return "", {}, {}, errors
    options = without_removed_sensors(options)
    if key is None:
        return *new_partition(entry, options), moved, []
    return options.pop(CONF_NAME), options, moved, []


# Users

# A new one may do everything everywhere.
USER_DEFAULTS: Mapping[str, Any] = MappingProxyType(
    {
        CONF_ENABLED: True,
        CONF_RIGHTS: [right.value for right in Right],
        CONF_PARTITIONS: [ALL_PARTITIONS],
    }
)
RIGHTS = SelectSelector(
    SelectSelectorConfig(
        options=[right.value for right in Right],
        multiple=True,
        mode=SelectSelectorMode.LIST,
        translation_key="rights",
    )
)


@cache
def user_settings() -> dict[str, Setting]:
    """Return every setting of a user but the code, which is never shown."""
    return settings_of(
        {
            "user": vol.Schema(
                {
                    vol.Required(CONF_NAME): TextSelector(),
                    vol.Required(CONF_ENABLED, default=True): BooleanSelector(),
                    vol.Optional(CONF_RIGHTS, default=[]): RIGHTS,
                    vol.Optional(CONF_PARTITIONS, default=[]): vol.Schema([str]),
                }
            )
        }
    )


def user_partitions(entry: ConfigEntry) -> list[str]:
    """Return what a code can be limited to."""
    return [
        ALL_PARTITIONS,
        MAIN,
        *(s.subentry_id for s in _others(entry, SUBENTRY_PARTITION, None)),
    ]


def shown_user(entry: ConfigEntry, subentry: ConfigSubentry) -> dict[str, Any]:
    """Return what is stored about a user: no code, no hash, no deleted partition."""
    existing = user_partitions(entry)
    return {
        CONF_NAME: subentry.title,
        **{key: subentry.data[key] for key in (CONF_ENABLED, CONF_RIGHTS)},
        CONF_PARTITIONS: [key for key in subentry.data[CONF_PARTITIONS] if key in existing],
    }


def check_user(
    entry: ConfigEntry, key: str | None, settings: Mapping[str, Any]
) -> dict[str, str]:
    """A user has a name of their own, a code, and something it is for.

    Whether somebody else has the code is found out while it is hashed.
    """
    errors = _check_name(
        settings[CONF_NAME], [user.name for user in users(entry) if user.key != key]
    )
    code = settings.get(CONF_CODE) or ""
    if (code or key is None) and len(code) < MIN_LENGTH:
        errors[CONF_CODE] = "code_too_short"
    if not settings[CONF_RIGHTS]:
        errors[CONF_RIGHTS] = "no_rights"
    if not settings[CONF_PARTITIONS]:
        errors[CONF_PARTITIONS] = "no_partition"
    return errors


async def async_hash_code(
    hass: HomeAssistant, entry: ConfigEntry, key: str | None, code: str
) -> dict[str, Any] | None:
    """Return what to store for a new code, or None if somebody else has it.

    It is calculated elsewhere, so the entry can be another one afterwards.
    Whoever calls this stores the result without awaiting anything in between.
    """

    def others() -> list[str]:
        return [user.code_hash for user in users(entry) if user.key != key]

    code_hash = await hass.async_add_executor_job(hash_new_code, code, others())
    # Added in another window meanwhile: the same salt, so the same hash.
    if code_hash is None or code_hash in others():
        return None
    return {CONF_CODE_HASH: code_hash, CONF_CODE_FORMAT: "number" if code.isdigit() else "text"}


def stored_user(settings: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
    """Return the name and what is stored besides the code."""
    partitions = settings[CONF_PARTITIONS]
    return settings[CONF_NAME].strip(), {
        CONF_ENABLED: settings[CONF_ENABLED],
        CONF_RIGHTS: settings[CONF_RIGHTS],
        CONF_PARTITIONS: [ALL_PARTITIONS] if ALL_PARTITIONS in partitions else partitions,
    }


def user_changes(
    hass: HomeAssistant, entry: ConfigEntry, key: str | None, changes: Mapping[str, Any]
) -> tuple[str, dict[str, Any], list[SettingsError]]:
    """Return name and data of a user with some settings changed, or what is wrong.

    Without a key it is a new one. The code is checked, but it is not in the data.
    What nobody touches stays as it is stored: also a partition that was deleted,
    as long as nothing else is picked.
    """
    changes = dict(changes)
    code = changes.pop(CONF_CODE, None)
    if code is not None and not isinstance(code, str):
        return "", {}, [SettingsError("user", CONF_CODE, "invalid_value")]
    if key is None:
        before = {CONF_NAME: "", **USER_DEFAULTS}
    else:
        before = shown_user(entry, entry.subentries[key])
    changed = changed_options(hass, before, changes, user_settings())
    settings = changed.options
    touched = {name for name, value in settings.items() if value != before[name]}
    if errors := changed.errors:
        return "", {}, errors
    if not set(settings[CONF_PARTITIONS]) <= set(user_partitions(entry)):
        return "", {}, [SettingsError("user", CONF_PARTITIONS, "invalid_value")]
    if code:
        touched.add(CONF_CODE)
    errors = [
        SettingsError("user", name, error)
        for name, error in check_user(entry, key, {**settings, CONF_CODE: code}).items()
        # Something old that nobody touches must not be in the way.
        if key is None or name in touched
    ]
    if errors:
        return "", {}, errors
    title, data = stored_user(settings)
    if key is None:
        return title, data, []
    stored = entry.subentries[key].data
    return title, {**stored, **{name: data[name] for name in touched if name in data}}, []
