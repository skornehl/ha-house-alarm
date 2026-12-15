"""The settings: what there is, how it is checked and how it is stored.

The dialog (config_flow.py) and the settings page (settings_page.py) use the
same. A check looks at the options as they would be stored, so it does not
matter who filled them in.

Entities are stored by registry ID where they have one. Both that and the
entity ID can be handed in.
"""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Set as AbstractSet
from datetime import time
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.components.siren.const import ATTR_AVAILABLE_TONES
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.selector import (
    BooleanSelector,
    DeviceSelector,
    DeviceSelectorConfig,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TimeSelector,
)

from .const import (
    ACKNOWLEDGERS,
    CONF_AWAY_ENTRY_DELAY,
    CONF_AWAY_EXIT_DELAY,
    CONF_CARBON_MONOXIDE_SENSORS,
    CONF_CODE_ARM_REQUIRED,
    CONF_CONFIRMATION,
    CONF_CONFIRMATION_TIMEOUT,
    CONF_CONFIRM_GROUPS,
    CONF_COUNT,
    CONF_CRITICAL,
    CONF_ENTRY_SENSORS,
    CONF_FAULT_DELAY,
    CONF_GAS_SENSORS,
    CONF_HEAT_SENSORS,
    CONF_HOME_ENTRY_DELAY,
    CONF_HOME_EXIT_DELAY,
    CONF_HOME_SSIDS,
    CONF_HOME_WINDOW_END,
    CONF_HOME_WINDOW_START,
    CONF_INTERIOR_SENSORS,
    CONF_LOCK,
    CONF_MQTT_COMMANDS,
    CONF_MQTT_STATE,
    CONF_MQTT_TOPIC,
    CONF_OUTAGE_ALARM,
    CONF_PERIMETER_SENSORS,
    CONF_PERSONS,
    CONF_PRESENCE_SOURCES,
    CONF_SENSORS,
    CONF_SENSOR_MODES,
    CONF_SIREN,
    CONF_SIREN_TONE,
    CONF_SIREN_VOLUME,
    CONF_SMOKE_SENSORS,
    CONF_STRICT_UNLOCK,
    CONF_TEST_MODE_DURATION,
    CONF_WATER_SENSORS,
    DEFAULT_OPTIONS,
    ENDS,
    HAZARDS,
    MAX_DURATIONS,
    RECIPIENTS,
    ROLE_OPTIONS,
    SCRIPTS,
    SIRENS,
    SIREN_DURATIONS,
    TEXT_KEYS,
)
from .engine import MAIN, ROLE_KIND, EndPolicy, Kind, Role
from .helpers import describe, kinds, option, resolve, stored_id, stored_ids
from .texts import PLACEHOLDERS, plain_placeholders, text

# Options that hold one entity or a list of them.
SINGLE_ENTITY = (CONF_LOCK, CONF_SIREN, *SCRIPTS.values())
ENTITY_LISTS = (
    CONF_PERSONS,
    CONF_PRESENCE_SOURCES,
    CONF_OUTAGE_ALARM,
    *ROLE_OPTIONS.values(),
)
NUMBERS = (
    CONF_HOME_EXIT_DELAY,
    CONF_HOME_ENTRY_DELAY,
    CONF_AWAY_EXIT_DELAY,
    CONF_AWAY_ENTRY_DELAY,
    CONF_FAULT_DELAY,
    CONF_TEST_MODE_DURATION,
    CONF_CONFIRMATION_TIMEOUT,
    CONF_SIREN_VOLUME,
    *MAX_DURATIONS.values(),
    *SIREN_DURATIONS.values(),
)

def entities_field(domain: str | list[str], device_class: list[str] | None = None) -> EntitySelector:
    config = EntitySelectorConfig(domain=domain, multiple=True)
    if device_class:
        config["device_class"] = device_class
    return EntitySelector(config)


def number_field(maximum: int, unit: str, minimum: int = 0) -> NumberSelector:
    return NumberSelector(
        NumberSelectorConfig(
            min=minimum,
            max=maximum,
            step=1,
            mode=NumberSelectorMode.BOX,
            unit_of_measurement=unit,
        )
    )


def _end_policy() -> SelectSelector:
    return SelectSelector(
        SelectSelectorConfig(
            options=[policy.value for policy in EndPolicy],
            mode=SelectSelectorMode.LIST,
            translation_key="end_policy",
        )
    )


CONTACTS = entities_field("binary_sensor")

GENERAL_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_LOCK): EntitySelector(EntitySelectorConfig(domain="lock")),
        vol.Optional(CONF_PERSONS, default=[]): entities_field("person"),
        vol.Optional(CONF_PRESENCE_SOURCES, default=[]): entities_field(
            ["device_tracker", "binary_sensor", "sensor"]
        ),
        vol.Optional(CONF_HOME_SSIDS, default=[]): TextSelector(
            TextSelectorConfig(multiple=True)
        ),
        vol.Required(CONF_HOME_EXIT_DELAY): number_field(600, "s"),
        vol.Required(CONF_HOME_ENTRY_DELAY): number_field(600, "s"),
        vol.Required(CONF_AWAY_EXIT_DELAY): number_field(600, "s"),
        vol.Required(CONF_AWAY_ENTRY_DELAY): number_field(600, "s"),
        vol.Required(CONF_STRICT_UNLOCK): BooleanSelector(),
        vol.Optional(CONF_HOME_WINDOW_START): TimeSelector(),
        vol.Optional(CONF_HOME_WINDOW_END): TimeSelector(),
    }
)
HOME_WINDOW = (CONF_HOME_WINDOW_START, CONF_HOME_WINDOW_END)

SENSORS_SCHEMA = vol.Schema(
    {
        vol.Optional(CONF_ENTRY_SENSORS, default=[]): CONTACTS,
        vol.Optional(CONF_PERIMETER_SENSORS, default=[]): CONTACTS,
        vol.Optional(CONF_INTERIOR_SENSORS, default=[]): CONTACTS,
        vol.Optional(CONF_WATER_SENSORS, default=[]): entities_field(
            "binary_sensor", ["moisture", "safety"]
        ),
        vol.Optional(CONF_SMOKE_SENSORS, default=[]): entities_field("binary_sensor", ["smoke"]),
        vol.Optional(CONF_CARBON_MONOXIDE_SENSORS, default=[]): entities_field(
            "binary_sensor", ["carbon_monoxide"]
        ),
        vol.Optional(CONF_GAS_SENSORS, default=[]): entities_field("binary_sensor", ["gas"]),
        vol.Optional(CONF_HEAT_SENSORS, default=[]): entities_field("binary_sensor", ["heat"]),
    }
)


def intrusion_sensors(options: Mapping[str, Any]) -> dict[str, Role]:
    """Return the stored intrusion sensors and their roles."""
    return {
        stored: role
        for role, key in ROLE_OPTIONS.items()
        if ROLE_KIND[role] is Kind.INTRUSION
        for stored in option(options, key)
    }


def without_removed_sensors(options: dict[str, Any]) -> dict[str, Any]:
    """Forget the settings of sensors that are no longer picked."""
    sensors = intrusion_sensors(options)
    if CONF_SENSOR_MODES in options:
        options[CONF_SENSOR_MODES] = {
            stored: modes
            for stored, modes in options[CONF_SENSOR_MODES].items()
            if stored in sensors
        }
    if CONF_OUTAGE_ALARM in options:
        options[CONF_OUTAGE_ALARM] = [s for s in options[CONF_OUTAGE_ALARM] if s in sensors]
    if CONF_CONFIRM_GROUPS in options:
        groups = [
            {**group, CONF_SENSORS: [s for s in group[CONF_SENSORS] if s in sensors]}
            for group in options[CONF_CONFIRM_GROUPS]
        ]
        # A sensor that is left alone has nobody to confirm it.
        options[CONF_CONFIRM_GROUPS] = [g for g in groups if len(g[CONF_SENSORS]) > 1]
    return options


def pick_from(entity_ids: list[str]) -> EntitySelector:
    """Pick some of these entities."""
    return EntitySelector(EntitySelectorConfig(include_entities=entity_ids, multiple=True))


def alarms_schema(used: list[Kind], intrusion: list[str]) -> vol.Schema:
    fields: dict[vol.Marker, Any] = {}
    for kind in used:
        if kind in HAZARDS:
            fields[vol.Required(ENDS[kind])] = _end_policy()
            fields[vol.Required(MAX_DURATIONS[kind])] = number_field(240, "min", 1)
    fields[vol.Required(CONF_FAULT_DELAY)] = number_field(60, "min", 1)
    fields[vol.Optional(CONF_OUTAGE_ALARM, default=[])] = pick_from(intrusion)
    fields[vol.Required(CONF_TEST_MODE_DURATION)] = number_field(480, "min")
    return vol.Schema(fields)


def check_groups(
    registry: er.EntityRegistry, groups: list[dict[str, Any]]
) -> dict[str, str]:
    """A sensor is in one group only, and a group has enough devices."""
    seen: set[str] = set()
    for group in groups:
        picked = set(group[CONF_SENSORS])
        if picked & seen:
            return {"base": "confirm_duplicate"}
        seen |= picked
        devices = {
            (entry := registry.async_get(entity_id)) and entry.device_id or entity_id
            for entity_id in picked
        }
        if len(devices) < group[CONF_COUNT]:
            return {"base": "confirm_too_few"}
    return {}


PHONES = DeviceSelector(DeviceSelectorConfig(integration="mobile_app", multiple=True))


def phone_fields(used: Iterable[Kind]) -> dict[vol.Marker, Any]:
    return {
        vol.Optional(key, default=[]): PHONES
        for kind in used
        for key in (RECIPIENTS[kind], ACKNOWLEDGERS[kind])
    }


def push_schema(used: list[Kind]) -> vol.Schema:
    fields = phone_fields(used)
    fields[vol.Optional(CONF_CRITICAL, default=[])] = SelectSelector(
        SelectSelectorConfig(
            options=[kind.value for kind in used],
            multiple=True,
            mode=SelectSelectorMode.LIST,
            translation_key="alarm_kind",
        )
    )
    fields[vol.Required(CONF_CONFIRMATION)] = BooleanSelector()
    fields[vol.Required(CONF_CONFIRMATION_TIMEOUT)] = number_field(600, "s", 15)
    return vol.Schema(fields)


def text_options(used: Iterable[Kind]) -> list[str]:
    return [
        f"{key}_{part}" for kind in used for key in TEXT_KEYS[kind] for part in ("title", "message")
    ]


def texts_schema(used: list[Kind]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Optional(key): TextSelector(
                TextSelectorConfig(multiline=key.endswith("_message"))
            )
            for key in text_options(used)
        }
    )


CODE_SCHEMA = vol.Schema({vol.Required(CONF_CODE_ARM_REQUIRED, default=False): BooleanSelector()})


MQTT_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_MQTT_STATE): BooleanSelector(),
        vol.Required(CONF_MQTT_COMMANDS): BooleanSelector(),
        vol.Required(CONF_MQTT_TOPIC): TextSelector(),
    }
)
def check_topic(value: str, *, level: bool = False) -> bool:
    """Return whether a topic (or one level of it) can be published to."""
    parts = value.split("/")
    return (
        bool(value)
        and len(value) <= 200
        and not any(char in value for char in "#+\0")
        and all(parts)
        and (len(parts) == 1 or not level)
    )


def check_mqtt(user_input: Mapping[str, Any]) -> dict[str, str]:
    if not check_topic(user_input[CONF_MQTT_TOPIC]):
        return {CONF_MQTT_TOPIC: "invalid_topic"}
    return {}


def siren_schema(used: list[Kind], tones: list[SelectOptionDict]) -> vol.Schema:
    fields: dict[vol.Marker, Any] = {
        vol.Optional(CONF_SIREN): EntitySelector(EntitySelectorConfig(domain="siren")),
        vol.Optional(CONF_SIREN_TONE): SelectSelector(
            SelectSelectorConfig(
                options=tones, custom_value=True, mode=SelectSelectorMode.DROPDOWN
            )
        ),
        vol.Optional(CONF_SIREN_VOLUME): number_field(100, "%"),
    }
    for kind in used:
        fields[vol.Required(SIREN_DURATIONS[kind])] = number_field(3600, "s", 1)
    for kind in used:
        if kind in HAZARDS:
            fields[vol.Required(SIRENS[kind])] = BooleanSelector()
    for kind in used:
        fields[vol.Optional(SCRIPTS[kind])] = EntitySelector(
            EntitySelectorConfig(domain="script")
        )
    return vol.Schema(fields)


def siren_tones(hass: HomeAssistant, siren: str | None) -> list[SelectOptionDict] | None:
    """Return the tones of a siren, or None if it does not list any."""
    state = hass.states.get(siren) if siren else None
    tones = state.attributes.get(ATTR_AVAILABLE_TONES) if state else None
    if isinstance(tones, dict):
        # By name: the siren turns a name into its own key, but not "2" into 2.
        return [SelectOptionDict(value=str(name), label=str(name)) for name in tones.values()]
    if isinstance(tones, list):
        return [SelectOptionDict(value=str(tone), label=str(tone)) for tone in tones]
    return None


def sensors_elsewhere(hass: HomeAssistant, entry: ConfigEntry, partition: str) -> set[str]:
    """Return the entity IDs of the sensors in all other partitions."""
    registry = er.async_get(hass)
    settings = {MAIN: entry.options, **{key: s.data for key, s in entry.subentries.items()}}
    return {
        entity_id
        for key, options in settings.items()
        if key != partition
        for role in ROLE_OPTIONS.values()
        for stored in options.get(role, ())
        if (entity_id := resolve(registry, stored))
    }


def taken_names(
    hass: HomeAssistant, user_input: Mapping[str, Any] | None, elsewhere: AbstractSet[str]
) -> dict[str, str]:
    """Name the picked sensors of other partitions, for the error text."""
    picked = {s for key in ROLE_OPTIONS.values() for s in (user_input or {}).get(key, ())}
    return {"taken": ", ".join(sorted(describe(hass, s).name for s in picked & elsewhere))}


def check_sensors(
    user_input: Mapping[str, Any], elsewhere: AbstractSet[str] = frozenset()
) -> dict[str, str]:
    """Every sensor may have one role in one partition only."""
    seen: set[str] = set()
    for key in ROLE_OPTIONS.values():
        for entity_id in user_input.get(key, []):
            if entity_id in seen:
                return {"base": "duplicate_sensor"}
            seen.add(entity_id)
    if seen & elsewhere:
        return {"base": "sensor_elsewhere"}
    return {}


def to_options(hass: HomeAssistant, user_input: Mapping[str, Any]) -> dict[str, Any]:
    """Store entities by registry ID and numbers as whole numbers."""
    registry = er.async_get(hass)
    options = dict(user_input)
    for key in SINGLE_ENTITY:
        if key in options:
            options[key] = stored_id(registry, options[key])
    for key in ENTITY_LISTS:
        if key in options:
            options[key] = stored_ids(registry, options[key])
    for key in NUMBERS:
        if key in options:
            options[key] = int(options[key])
    for key in HOME_WINDOW:
        if options.get(key):
            options[key] = time.fromisoformat(options[key]).isoformat()
    return options


def check_general(user_input: Mapping[str, Any]) -> dict[str, str]:
    """The home window needs both times, and they have to differ."""
    start, end = (user_input.get(key) for key in HOME_WINDOW)
    if not start and not end:
        return {}
    if not start or not end:
        return {"base": "home_window_incomplete"}
    if time.fromisoformat(start) == time.fromisoformat(end):
        return {"base": "home_window_empty"}
    return {}


def check_push(user_input: Mapping[str, Any]) -> dict[str, str]:
    """Only recipients of a kind can acknowledge it (they get the button)."""
    for kind in Kind:
        if not set(user_input.get(ACKNOWLEDGERS[kind], [])) <= set(
            user_input.get(RECIPIENTS[kind], [])
        ):
            return {"base": "acknowledger_not_recipient"}
    return {}


def to_form(hass: HomeAssistant, options: Mapping[str, Any]) -> dict[str, Any]:
    """Show stored entities by their current entity IDs and the default texts."""
    registry = er.async_get(hass)
    shown = {**DEFAULT_OPTIONS, **options}
    for key in SINGLE_ENTITY:
        if shown.get(key):
            shown[key] = resolve(registry, shown[key])
    for key in text_options(Kind):
        shown.setdefault(key, text(hass, key))
    for key in ENTITY_LISTS:
        shown[key] = [
            entity_id for stored in shown[key] if (entity_id := resolve(registry, stored))
        ]
    # A kind whose sensors are gone is no choice any more.
    used = {kind.value for kind in kinds(options)}
    shown[CONF_CRITICAL] = [kind for kind in shown[CONF_CRITICAL] if kind in used]
    return shown



def check_placeholders(user_input: Mapping[str, Any]) -> dict[str, str]:
    """Only the known names, each alone in curly brackets."""
    return {
        key: "unknown_placeholder"
        for key, value in user_input.items()
        if (found := plain_placeholders(value)) is None or not found <= set(PLACEHOLDERS)
    }
