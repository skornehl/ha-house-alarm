"""The settings: what there is, how it is checked and how it is stored.

The dialog (config_flow.py) and the settings page (settings_page.py) use the
same. A check looks at the options as they would be stored, so it does not
matter who filled them in.

Entities are stored by registry ID where they have one. Both that and the
entity ID can be handed in.
"""
from __future__ import annotations

from collections.abc import Callable, Collection, Iterable, Mapping, Set as AbstractSet
from dataclasses import dataclass
from datetime import time
from functools import cache
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.components.siren.const import ATTR_AVAILABLE_TONES
from homeassistant.const import CONF_NAME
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
    CONF_HOME_WINDOW_LOCK,
    CONF_HOME_WINDOW_START,
    CONF_INTERIOR_SENSORS,
    CONF_LOCK,
    CONF_LOCK_WHEN_ARMING,
    CONF_MQTT_COMMANDS,
    CONF_MQTT_NAME,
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
    CONF_WINDOW,
    DEFAULT_OPTIONS,
    ENDS,
    HAZARDS,
    MAX_CONFIRM_GROUPS,
    MAX_DURATIONS,
    RECIPIENTS,
    ROLE_OPTIONS,
    SCRIPTS,
    SIRENS,
    SIREN_DURATIONS,
    SUBENTRY_PARTITION,
    TEXT_KEYS,
)
from .engine import MAIN, ROLE_KIND, ROLE_MODES, EndPolicy, Kind, Mode, Role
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
        vol.Required(CONF_LOCK_WHEN_ARMING, default=False): BooleanSelector(),
        vol.Optional(CONF_HOME_WINDOW_START): TimeSelector(),
        vol.Optional(CONF_HOME_WINDOW_END): TimeSelector(),
        vol.Required(CONF_HOME_WINDOW_LOCK, default=False): BooleanSelector(),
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


# So many devices have to detect within so many seconds.
GROUP_FIELDS: dict[vol.Marker, Any] = {
    vol.Required(CONF_COUNT, default=2): number_field(10, "", 2),
    vol.Required(CONF_WINDOW, default=60): number_field(3600, "s", 1),
}


def check_groups(hass: HomeAssistant, options: Mapping[str, Any]) -> dict[str, str]:
    """A sensor is in one group only, and a group has enough devices."""
    registry = er.async_get(hass)
    seen: set[str] = set()
    for group in options.get(CONF_CONFIRM_GROUPS, []):
        picked = set(group[CONF_SENSORS])
        if picked & seen:
            return {"base": "confirm_duplicate"}
        seen |= picked
        devices = {
            (entry := registry.async_get(stored)) and entry.device_id or stored
            for stored in picked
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


def check_mqtt(options: Mapping[str, Any]) -> dict[str, str]:
    """The topic can be published to."""
    if not check_topic(option(options, CONF_MQTT_TOPIC)):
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


def check_siren(hass: HomeAssistant, options: Mapping[str, Any]) -> dict[str, str]:
    """The siren knows its tone, if it says which ones it has."""
    siren = options.get(CONF_SIREN)
    tones = siren_tones(hass, siren and resolve(er.async_get(hass), siren))
    tone = options.get(CONF_SIREN_TONE)
    if tone and tones is not None and tone not in [known["value"] for known in tones]:
        return {CONF_SIREN_TONE: "unknown_tone"}
    return {}


def _picked_sensors(hass: HomeAssistant, options: Mapping[str, Any]) -> list[str]:
    """Return the sensors of every role, each by the same reference everywhere.

    One that was stored by its entity ID may have a registry ID by now.
    """
    registry = er.async_get(hass)
    return [
        stored_id(registry, stored)
        for key in ROLE_OPTIONS.values()
        for stored in options.get(key) or ()
    ]


def sensors_elsewhere(
    hass: HomeAssistant,
    entry: ConfigEntry,
    partition: str | None,
    moved: Mapping[str, Mapping[str, Any]] | None = None,
) -> set[str]:
    """Return the sensors in all other partitions (None: one that is not stored yet).

    ``moved`` has the settings of those that are about to give up sensors.
    """
    settings = {
        MAIN: entry.options,
        **{key: s.data for key, s in entry.subentries.items()},
        **(moved or {}),
    }
    return {
        stored
        for key, options in settings.items()
        if key != partition
        for stored in _picked_sensors(hass, options)
    }


def taken_names(
    hass: HomeAssistant, options: Mapping[str, Any] | None, elsewhere: AbstractSet[str]
) -> dict[str, str]:
    """Name the picked sensors of other partitions, for the error text."""
    registry = er.async_get(hass)
    taken = elsewhere & set(_picked_sensors(hass, options or {}))
    names = (describe(hass, resolve(registry, stored) or stored).name for stored in taken)
    return {"taken": ", ".join(sorted(names))}


def check_sensors(
    hass: HomeAssistant, options: Mapping[str, Any], elsewhere: AbstractSet[str] = frozenset()
) -> dict[str, str]:
    """Every sensor may have one role in one partition only."""
    picked = _picked_sensors(hass, options)
    if len(set(picked)) < len(picked):
        return {"base": "duplicate_sensor"}
    if not elsewhere.isdisjoint(picked):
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


def check_general(options: Mapping[str, Any]) -> dict[str, str]:
    """The home window needs both times, and they have to differ."""
    start, end = (options.get(key) for key in HOME_WINDOW)
    if not start and not end:
        return {}
    if not start or not end:
        return {"base": "home_window_incomplete"}
    if time.fromisoformat(start) == time.fromisoformat(end):
        return {"base": "home_window_empty"}
    return {}


def check_push(options: Mapping[str, Any]) -> dict[str, str]:
    """Only recipients of a kind can acknowledge it (they get the button)."""
    for kind in Kind:
        if not set(options.get(ACKNOWLEDGERS[kind], [])) <= set(
            options.get(RECIPIENTS[kind], [])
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



def own_texts(hass: HomeAssistant, texts: Mapping[str, str]) -> dict[str, str]:
    """Return the changed texts; one left as it is follows the built-in one."""
    return {key: value for key, value in texts.items() if value.strip() and value != text(hass, key)}


def check_placeholders(options: Mapping[str, Any]) -> dict[str, str]:
    """Only the known names, each alone in curly brackets."""
    return {
        key: "unknown_placeholder"
        for key in text_options(Kind)
        if key in options
        and ((found := plain_placeholders(options[key])) is None or not found <= set(PLACEHOLDERS))
    }


def own_modes(
    options: Mapping[str, Any], counts: Mapping[str, Collection[str]]
) -> dict[str, list[str]]:
    """Return the modes to store: only what differs from the role of a sensor.

    So one that is added later counts as usual.
    """
    return {
        stored: [mode.value for mode in Mode if mode.value in counts[stored]]
        for stored, role in intrusion_sensors(options).items()
        if stored in counts and {Mode(mode) for mode in counts[stored]} != ROLE_MODES[role]
    }


# The page: every setting by its name, instead of one step after the other.


class _Modes:
    """The modes of single sensors: ``{sensor: [mode, ...]}``, only what differs."""

    schema = vol.Schema({str: [vol.In([mode.value for mode in Mode])]})

    def __call__(self, data: Any) -> dict[str, list[str]]:
        result: dict[str, list[str]] = self.schema(data)
        return result


class _Groups:
    """The confirmation groups: ``[{"sensors": [...], "count": 2, "window": 60}]``."""

    schema = vol.Schema(
        vol.All(
            [{vol.Required(CONF_SENSORS): [str], **GROUP_FIELDS}], vol.Length(max=MAX_CONFIRM_GROUPS)
        )
    )

    def __call__(self, data: Any) -> list[dict[str, Any]]:
        return [
            {**group, CONF_COUNT: int(group[CONF_COUNT]), CONF_WINDOW: int(group[CONF_WINDOW])}
            for group in self.schema(data)
        ]


@dataclass(frozen=True, slots=True)
class Setting:
    """One setting of the page."""

    # The step of the dialog: what is in one is checked together.
    step: str
    validator: Any
    # What an option that is not stored means. None: nothing is picked.
    default: Any
    # Nothing can be picked: the option is removed then.
    optional: bool


def group_steps() -> dict[str, vol.Schema]:
    """Return the steps that the page shows as they are stored, not as the dialog does."""
    return {
        "modes": vol.Schema({vol.Optional(CONF_SENSOR_MODES, default={}): _Modes()}),
        "confirm": vol.Schema({vol.Optional(CONF_CONFIRM_GROUPS, default=[]): _Groups()}),
    }


@cache
def page_settings() -> dict[str, Setting]:
    """Return every setting of the house on the page, for every kind of alarm."""
    every = list(Kind)
    return settings_of(
        {
            "general": GENERAL_SCHEMA,
            "sensors": SENSORS_SCHEMA,
            **group_steps(),
            "alarms": alarms_schema(every, []),
            "push": push_schema(every),
            "siren": siren_schema(every, []),
            "texts": texts_schema(every),
            "code": CODE_SCHEMA,
            "broker": MQTT_SCHEMA,
        }
    )


def settings_of(steps: Mapping[str, vol.Schema]) -> dict[str, Setting]:
    """Return every setting in some steps of a dialog."""
    result = {}
    for step, schema in steps.items():
        for marker, validator in schema.schema.items():
            has_default = not isinstance(marker.default, vol.Undefined)
            result[str(marker)] = Setting(
                step,
                validator,
                DEFAULT_OPTIONS.get(str(marker), marker.default() if has_default else None),
                isinstance(marker, vol.Optional) and not has_default,
            )
    return result


def shown_settings(
    options: Mapping[str, Any], settings: Mapping[str, Setting] | None = None
) -> dict[str, Any]:
    """Return the settings as they are stored, nothing else: no code, no hash.

    Those of the house, if nothing else is said.
    """
    settings = settings or page_settings()
    return {key: options.get(key, setting.default) for key, setting in settings.items()}


def stored_references(settings: Mapping[str, Any]) -> set[str]:
    """Return every entity in the settings as it is stored."""
    return {
        *(settings[key] for key in SINGLE_ENTITY if settings.get(key)),
        *(stored for key in ENTITY_LISTS for stored in settings.get(key, ())),
    }


@dataclass(frozen=True, slots=True)
class SettingsError:
    """Why changes are not stored: the keys of the dialog's error texts."""

    step: str
    # None: several settings do not go together.
    setting: str | None
    error: str
    placeholders: Mapping[str, str] | None = None


@dataclass(frozen=True, slots=True)
class Changed:
    """Options with some settings changed, before they are checked together."""

    options: dict[str, Any]
    # The steps of the dialog with a change.
    steps: set[str]
    errors: list[SettingsError]


def changed_options(
    hass: HomeAssistant,
    stored: Mapping[str, Any],
    changes: Mapping[str, Any],
    settings: Mapping[str, Setting],
) -> Changed:
    """Change some settings (None: removed). Only what is different is touched."""
    before = shown_settings(stored, settings)
    options = dict(stored)
    errors: list[SettingsError] = []
    values: dict[str, Any] = {}
    for key, value in changes.items():
        if (setting := settings.get(key)) is None:
            errors.append(SettingsError("", key, "unknown_setting"))
        elif value == before[key]:
            continue
        elif value is None and setting.optional:
            values[key] = None
        else:
            try:
                values[key] = _valid(hass, key, value, setting.validator, before)
            except (vol.Invalid, TypeError, ValueError):
                errors.append(SettingsError(setting.step, key, "invalid_value"))
    if errors:
        return Changed(options, set(), errors)
    texts = {key: values.pop(key) or "" for key in text_options(Kind) if key in values}
    values |= {key: own_texts(hass, {key: value}).get(key) for key, value in texts.items()}
    steps = set()
    # The modes last: which ones differ depends on the role of the sensor.
    for key in sorted(values, key=CONF_SENSOR_MODES.__eq__):
        value = values[key]
        if key == CONF_SENSOR_MODES:
            value = own_modes(options, value)
        if value == before[key]:
            continue
        steps.add(settings[key].step)
        if value is None:
            del options[key]
        else:
            options[key] = value
    return Changed(options, steps, _wrong_sensors(options, values, settings))


def failed_checks(
    checks: Mapping[str, Callable[[], dict[str, str]]],
    steps: AbstractSet[str],
    taken: Callable[[], dict[str, str]],
) -> list[SettingsError]:
    """Check the steps with a change: something old that nobody touches must not be in the way."""
    return [
        SettingsError(
            step,
            None if found == "base" else found,
            error,
            taken() if error == "sensor_elsewhere" else None,
        )
        for step, check in checks.items()
        if step in steps
        for found, error in check().items()
    ]


# The settings of the partitions that give up sensors, by partition.
type Moved = dict[str, dict[str, Any]]


def give_up(
    hass: HomeAssistant,
    entry: ConfigEntry,
    partition: str | None,
    options: Mapping[str, Any],
    take: Mapping[str, str],
) -> tuple[Moved, list[SettingsError]]:
    """Take sensors out of other partitions that are picked in this one now.

    ``take`` says where each of them is, as the page has seen it. Only doors,
    windows and motion sensors can move. Whatever does not fit stays where it is,
    and the check of the sensors says so.
    """
    registry = er.async_get(hass)
    picked = set(_picked_sensors(hass, options))
    partitions = {
        key: subentry
        for key, subentry in entry.subentries.items()
        if subentry.subentry_type == SUBENTRY_PARTITION
    }
    moved: Moved = {}
    errors = []
    for owner in sorted(set(take.values()) - {partition}):
        if owner != MAIN and owner not in partitions:
            continue
        before = entry.options if owner == MAIN else partitions[owner].data
        leaving = picked & {
            stored_id(registry, stored) for stored, where in take.items() if where == owner
        }
        going = {s for s in intrusion_sensors(before) if stored_id(registry, s) in leaving}
        if not going:
            continue
        after = dict(before)
        for role, key in ROLE_OPTIONS.items():
            if ROLE_KIND[role] is Kind.INTRUSION and key in after:
                after[key] = [stored for stored in after[key] if stored not in going]
        if owner != MAIN and not intrusion_sensors(after):
            names = {"partition": partitions[owner].title}
            errors.append(SettingsError("sensors", None, "last_sensor", names))
        moved[owner] = without_removed_sensors(after)
    return moved, errors


def with_changes(
    hass: HomeAssistant,
    entry: ConfigEntry,
    changes: Mapping[str, Any],
    take: Mapping[str, str] | None = None,
) -> tuple[dict[str, Any], Moved, list[SettingsError]]:
    """Return the options of the house with some settings changed, or what is wrong.

    And what the partitions have left that give up a sensor for it.
    """
    changed = changed_options(hass, entry.options, changes, page_settings())
    options = changed.options
    if not changed.steps:
        return options, {}, changed.errors
    moved, last = give_up(hass, entry, MAIN, options, take or {})
    elsewhere = sensors_elsewhere(hass, entry, MAIN, moved)
    errors = failed_checks(
        {
            "general": lambda: check_general(options),
            "sensors": lambda: check_sensors(hass, options, elsewhere),
            "confirm": lambda: check_groups(hass, options),
            "push": lambda: check_push(options),
            "siren": lambda: check_siren(hass, options),
            "texts": lambda: check_placeholders(options),
            "broker": lambda: check_mqtt(options),
        },
        changed.steps,
        lambda: taken_names(hass, options, elsewhere),
    )
    return without_removed_sensors(options), moved, [*changed.errors, *last, *errors]


def _wrong_sensors(
    options: Mapping[str, Any], values: Mapping[str, Any], settings: Mapping[str, Setting]
) -> list[SettingsError]:
    """Modes, groups and outages are for doors, windows and motion sensors only."""
    picked = intrusion_sensors(options).keys()
    named = {
        CONF_SENSOR_MODES: set(values.get(CONF_SENSOR_MODES, ())),
        CONF_OUTAGE_ALARM: set(values.get(CONF_OUTAGE_ALARM, ())),
        CONF_CONFIRM_GROUPS: {
            stored for group in values.get(CONF_CONFIRM_GROUPS, ()) for stored in group[CONF_SENSORS]
        },
    }
    return [
        SettingsError(settings[key].step, key, "invalid_value")
        for key, sensors in named.items()
        if not sensors <= picked
    ]


def _valid(
    hass: HomeAssistant, key: str, value: Any, validator: Any, before: Mapping[str, Any]
) -> Any:
    """Return a setting as it is stored; raises if it cannot be.

    An entity that is missing in Home Assistant stays as it is stored: somebody
    who adds a window must not lose another one that is only late. And one that
    has a registry ID by now keeps its entity ID, which its modes and its state
    are stored with.
    """
    registry = er.async_get(hass)
    sensors = {stored for role in ROLE_OPTIONS.values() for stored in before.get(role) or ()}

    def reference(
        stored: str, known: Collection[str] = sensors, check: Callable[[str], Any] | None = None
    ) -> str:
        entity_id = resolve(registry, stored)
        if entity_id is None and stored not in known:
            raise vol.Invalid("Not in Home Assistant")
        if entity_id is not None and check is not None:
            check(entity_id)
        return stored if stored in known else stored_id(registry, stored)

    if key in SINGLE_ENTITY:
        return reference(value, [before[key]], validator)
    if key in ENTITY_LISTS:
        if not isinstance(value, list):
            raise vol.Invalid("Not a list")
        known = before[key] if key in (CONF_PERSONS, CONF_PRESENCE_SOURCES) else sensors
        return [
            reference(stored, known, lambda entity_id: validator([entity_id])) for stored in value
        ]
    value = validator(value)
    if key == CONF_SENSOR_MODES:
        return {reference(stored): modes for stored, modes in value.items()}
    if key == CONF_CONFIRM_GROUPS:
        return [
            {**group, CONF_SENSORS: [reference(stored) for stored in group[CONF_SENSORS]]}
            for group in value
        ]
    if key in (CONF_MQTT_TOPIC, CONF_MQTT_NAME, CONF_NAME):
        return value.strip()
    return to_options(hass, {key: value})[key]
