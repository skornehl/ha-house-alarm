"""Config and options flow for House Alarm.

Setting up asks for the minimum (lock, persons, doors and windows); the
options hold everything, like the core helpers do. Further partitions are
sub-entries with their own form.
"""
from __future__ import annotations

from abc import abstractmethod
from collections.abc import Callable, Iterable, Mapping, Set as AbstractSet
from datetime import time
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowContext,
    ConfigFlowResult,
    ConfigSubentryFlow,
    OptionsFlow,
    SubentryFlowContext,
    SubentryFlowResult,
)
from homeassistant.components.siren.const import ATTR_AVAILABLE_TONES
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowContext, FlowHandler, FlowResult, section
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
    TextSelectorType,
    TimeSelector,
)

from .code import MIN_LENGTH, hash_new_code
from .const import (
    ACKNOWLEDGERS,
    ALL_PARTITIONS,
    ARMED_BY_HAND,
    ARMED_BY_MAIN,
    CONF_ARMED_BY,
    CONF_AWAY_ENTRY_DELAY,
    CONF_AWAY_EXIT_DELAY,
    CONF_CARBON_MONOXIDE_SENSORS,
    CONF_CODE_ARM_REQUIRED,
    CONF_CODE_FORMAT,
    CONF_CODE_HASH,
    CONF_CONFIRMATION,
    CONF_CONFIRMATION_TIMEOUT,
    CONF_CRITICAL,
    CONF_CONFIRM_GROUPS,
    CONF_COUNT,
    CONF_ENABLED,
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
    CONF_MQTT_NAME,
    CONF_MQTT_STATE,
    CONF_MQTT_TOPIC,
    CONF_OUTAGE_ALARM,
    CONF_PARTITIONS,
    CONF_PERIMETER_SENSORS,
    CONF_PERSONS,
    CONF_PRESENCE_SOURCES,
    CONF_RIGHTS,
    CONF_SENSOR_MODES,
    CONF_SENSORS,
    CONF_SIREN,
    CONF_SIREN_TONE,
    CONF_SIREN_VOLUME,
    CONF_SMOKE_SENSORS,
    CONF_STRICT_UNLOCK,
    CONF_TEST_MODE_DURATION,
    CONF_WATER_SENSORS,
    CONF_WINDOW,
    DEFAULT_OPTIONS,
    DOMAIN,
    ENDS,
    HAZARDS,
    MAX_CONFIRM_GROUPS,
    MAX_DURATIONS,
    NOT_ARMED,
    PARTITION_DEFAULTS,
    RECIPIENTS,
    ROLE_OPTIONS,
    SCRIPTS,
    SIRENS,
    SIREN_DURATIONS,
    SUBENTRY_PARTITION,
    SUBENTRY_USER,
    TEXT_KEYS,
    TITLE,
)
from .engine import MAIN, ROLE_KIND, ROLE_MODES, EndPolicy, Kind, Role
from .helpers import (
    describe,
    kinds,
    option,
    resolve,
    sensor_modes,
    stored_id,
    stored_ids,
)
from .mqtt_link import unique_name
from .texts import PLACEHOLDERS, plain_placeholders, text
from .users import Right, async_copy_code, users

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
CONF_CODE = "code"
GROUP_KEYS = tuple(f"group_{number}" for number in range(1, MAX_CONFIRM_GROUPS + 1))


def _entities(domain: str | list[str], device_class: list[str] | None = None) -> EntitySelector:
    config = EntitySelectorConfig(domain=domain, multiple=True)
    if device_class:
        config["device_class"] = device_class
    return EntitySelector(config)


def _number(maximum: int, unit: str, minimum: int = 0) -> NumberSelector:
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


CONTACTS = _entities("binary_sensor")

USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_LOCK): EntitySelector(EntitySelectorConfig(domain="lock")),
        vol.Optional(CONF_PERSONS, default=[]): _entities("person"),
        vol.Optional(CONF_ENTRY_SENSORS, default=[]): CONTACTS,
        vol.Optional(CONF_PERIMETER_SENSORS, default=[]): CONTACTS,
    }
)

GENERAL_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_LOCK): EntitySelector(EntitySelectorConfig(domain="lock")),
        vol.Optional(CONF_PERSONS, default=[]): _entities("person"),
        vol.Optional(CONF_PRESENCE_SOURCES, default=[]): _entities(
            ["device_tracker", "binary_sensor", "sensor"]
        ),
        vol.Optional(CONF_HOME_SSIDS, default=[]): TextSelector(
            TextSelectorConfig(multiple=True)
        ),
        vol.Required(CONF_HOME_EXIT_DELAY): _number(600, "s"),
        vol.Required(CONF_HOME_ENTRY_DELAY): _number(600, "s"),
        vol.Required(CONF_AWAY_EXIT_DELAY): _number(600, "s"),
        vol.Required(CONF_AWAY_ENTRY_DELAY): _number(600, "s"),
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
        vol.Optional(CONF_WATER_SENSORS, default=[]): _entities(
            "binary_sensor", ["moisture", "safety"]
        ),
        vol.Optional(CONF_SMOKE_SENSORS, default=[]): _entities("binary_sensor", ["smoke"]),
        vol.Optional(CONF_CARBON_MONOXIDE_SENSORS, default=[]): _entities(
            "binary_sensor", ["carbon_monoxide"]
        ),
        vol.Optional(CONF_GAS_SENSORS, default=[]): _entities("binary_sensor", ["gas"]),
        vol.Optional(CONF_HEAT_SENSORS, default=[]): _entities("binary_sensor", ["heat"]),
    }
)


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


def _delays_schema(intrusion: list[str]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Required(CONF_HOME_EXIT_DELAY): _number(600, "s"),
            vol.Required(CONF_HOME_ENTRY_DELAY): _number(600, "s"),
            vol.Required(CONF_AWAY_EXIT_DELAY): _number(600, "s"),
            vol.Required(CONF_AWAY_ENTRY_DELAY): _number(600, "s"),
            vol.Optional(CONF_OUTAGE_ALARM, default=[]): _pick(intrusion),
        }
    )


def _intrusion_sensors(options: Mapping[str, Any]) -> dict[str, Role]:
    """Return the stored intrusion sensors and their roles."""
    return {
        stored: role
        for role, key in ROLE_OPTIONS.items()
        if ROLE_KIND[role] is Kind.INTRUSION
        for stored in option(options, key)
    }


def _without_removed_sensors(options: dict[str, Any]) -> dict[str, Any]:
    """Forget the settings of sensors that are no longer picked."""
    sensors = _intrusion_sensors(options)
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


def _pick(entity_ids: list[str]) -> EntitySelector:
    """Pick some of these entities."""
    return EntitySelector(EntitySelectorConfig(include_entities=entity_ids, multiple=True))


def _alarms_schema(used: list[Kind], intrusion: list[str]) -> vol.Schema:
    fields: dict[vol.Marker, Any] = {}
    for kind in used:
        if kind in HAZARDS:
            fields[vol.Required(ENDS[kind])] = _end_policy()
            fields[vol.Required(MAX_DURATIONS[kind])] = _number(240, "min", 1)
    fields[vol.Required(CONF_FAULT_DELAY)] = _number(60, "min", 1)
    fields[vol.Optional(CONF_OUTAGE_ALARM, default=[])] = _pick(intrusion)
    fields[vol.Required(CONF_TEST_MODE_DURATION)] = _number(480, "min")
    return vol.Schema(fields)


def _confirm_schema(intrusion: list[str]) -> vol.Schema:
    group = vol.Schema(
        {
            vol.Optional(CONF_SENSORS, default=[]): _pick(intrusion),
            vol.Required(CONF_COUNT, default=2): _number(10, "", 2),
            vol.Required(CONF_WINDOW, default=60): _number(3600, "s", 1),
        }
    )
    return vol.Schema({vol.Required(key): section(group) for key in GROUP_KEYS})


def _check_groups(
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


def _phone_fields(used: Iterable[Kind]) -> dict[vol.Marker, Any]:
    return {
        vol.Optional(key, default=[]): PHONES
        for kind in used
        for key in (RECIPIENTS[kind], ACKNOWLEDGERS[kind])
    }


def _push_schema(used: list[Kind]) -> vol.Schema:
    fields = _phone_fields(used)
    fields[vol.Optional(CONF_CRITICAL, default=[])] = SelectSelector(
        SelectSelectorConfig(
            options=[kind.value for kind in used],
            multiple=True,
            mode=SelectSelectorMode.LIST,
            translation_key="alarm_kind",
        )
    )
    fields[vol.Required(CONF_CONFIRMATION)] = BooleanSelector()
    fields[vol.Required(CONF_CONFIRMATION_TIMEOUT)] = _number(600, "s", 15)
    return vol.Schema(fields)


def _text_options(used: Iterable[Kind]) -> list[str]:
    return [
        f"{key}_{part}" for kind in used for key in TEXT_KEYS[kind] for part in ("title", "message")
    ]


def _texts_schema(used: list[Kind]) -> vol.Schema:
    return vol.Schema(
        {
            vol.Optional(key): TextSelector(
                TextSelectorConfig(multiline=key.endswith("_message"))
            )
            for key in _text_options(used)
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
PARTITION_MQTT_SCHEMA = vol.Schema({vol.Required(CONF_MQTT_NAME): TextSelector()})


def _check_topic(value: str, *, level: bool = False) -> bool:
    """Return whether a topic (or one level of it) can be published to."""
    parts = value.split("/")
    return (
        bool(value)
        and len(value) <= 200
        and not any(char in value for char in "#+\0")
        and all(parts)
        and (len(parts) == 1 or not level)
    )


def _check_mqtt(user_input: Mapping[str, Any]) -> dict[str, str]:
    if not _check_topic(user_input[CONF_MQTT_TOPIC]):
        return {CONF_MQTT_TOPIC: "invalid_topic"}
    return {}


def _user_schema(hass: HomeAssistant, entry: ConfigEntry, *, new: bool) -> vol.Schema:
    partitions = [
        SelectOptionDict(value=ALL_PARTITIONS, label=text(hass, "all_partitions")),
        SelectOptionDict(value=MAIN, label=entry.title),
        *(
            SelectOptionDict(value=key, label=subentry.title)
            for key, subentry in entry.subentries.items()
            if subentry.subentry_type == SUBENTRY_PARTITION
        ),
    ]
    code = vol.Required(CONF_CODE) if new else vol.Optional(CONF_CODE)
    return vol.Schema(
        {
            vol.Required(CONF_NAME): TextSelector(),
            code: TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
            vol.Required(CONF_ENABLED, default=True): BooleanSelector(),
            vol.Optional(CONF_RIGHTS, default=[]): SelectSelector(
                SelectSelectorConfig(
                    options=[right.value for right in Right],
                    multiple=True,
                    mode=SelectSelectorMode.LIST,
                    translation_key="rights",
                )
            ),
            vol.Optional(CONF_PARTITIONS, default=[]): SelectSelector(
                SelectSelectorConfig(
                    options=partitions, multiple=True, mode=SelectSelectorMode.LIST
                )
            ),
        }
    )


def _siren_schema(used: list[Kind], tones: list[SelectOptionDict]) -> vol.Schema:
    fields: dict[vol.Marker, Any] = {
        vol.Optional(CONF_SIREN): EntitySelector(EntitySelectorConfig(domain="siren")),
        vol.Optional(CONF_SIREN_TONE): SelectSelector(
            SelectSelectorConfig(
                options=tones, custom_value=True, mode=SelectSelectorMode.DROPDOWN
            )
        ),
        vol.Optional(CONF_SIREN_VOLUME): _number(100, "%"),
    }
    for kind in used:
        fields[vol.Required(SIREN_DURATIONS[kind])] = _number(3600, "s", 1)
    for kind in used:
        if kind in HAZARDS:
            fields[vol.Required(SIRENS[kind])] = BooleanSelector()
    for kind in used:
        fields[vol.Optional(SCRIPTS[kind])] = EntitySelector(
            EntitySelectorConfig(domain="script")
        )
    return vol.Schema(fields)


def _tones(hass: HomeAssistant, siren: str | None) -> list[SelectOptionDict] | None:
    """Return the tones of a siren, or None if it does not list any."""
    state = hass.states.get(siren) if siren else None
    tones = state.attributes.get(ATTR_AVAILABLE_TONES) if state else None
    if isinstance(tones, dict):
        # By name: the siren turns a name into its own key, but not "2" into 2.
        return [SelectOptionDict(value=str(name), label=str(name)) for name in tones.values()]
    if isinstance(tones, list):
        return [SelectOptionDict(value=str(tone), label=str(tone)) for tone in tones]
    return None


def _sensors_elsewhere(hass: HomeAssistant, entry: ConfigEntry, partition: str) -> set[str]:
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


def _taken(
    hass: HomeAssistant, user_input: Mapping[str, Any] | None, elsewhere: AbstractSet[str]
) -> dict[str, str]:
    """Name the picked sensors of other partitions, for the error text."""
    picked = {s for key in ROLE_OPTIONS.values() for s in (user_input or {}).get(key, ())}
    return {"taken": ", ".join(sorted(describe(hass, s).name for s in picked & elsewhere))}


def _check_sensors(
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


def _to_options(hass: HomeAssistant, user_input: Mapping[str, Any]) -> dict[str, Any]:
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


def _check_general(user_input: Mapping[str, Any]) -> dict[str, str]:
    """The home window needs both times, and they have to differ."""
    start, end = (user_input.get(key) for key in HOME_WINDOW)
    if not start and not end:
        return {}
    if not start or not end:
        return {"base": "home_window_incomplete"}
    if time.fromisoformat(start) == time.fromisoformat(end):
        return {"base": "home_window_empty"}
    return {}


def _check_push(user_input: Mapping[str, Any]) -> dict[str, str]:
    """Only recipients of a kind can acknowledge it (they get the button)."""
    for kind in Kind:
        if not set(user_input.get(ACKNOWLEDGERS[kind], [])) <= set(
            user_input.get(RECIPIENTS[kind], [])
        ):
            return {"base": "acknowledger_not_recipient"}
    return {}


def _to_form(hass: HomeAssistant, options: Mapping[str, Any]) -> dict[str, Any]:
    """Show stored entities by their current entity IDs and the default texts."""
    registry = er.async_get(hass)
    shown = {**DEFAULT_OPTIONS, **options}
    for key in SINGLE_ENTITY:
        if shown.get(key):
            shown[key] = resolve(registry, shown[key])
    for key in _text_options(Kind):
        shown.setdefault(key, text(hass, key))
    for key in ENTITY_LISTS:
        shown[key] = [
            entity_id for stored in shown[key] if (entity_id := resolve(registry, stored))
        ]
    # A kind whose sensors are gone is no choice any more.
    used = {kind.value for kind in kinds(options)}
    shown[CONF_CRITICAL] = [kind for kind in shown[CONF_CRITICAL] if kind in used]
    return shown



def _check_placeholders(user_input: Mapping[str, Any]) -> dict[str, str]:
    """Only the known names, each alone in curly brackets."""
    return {
        key: "unknown_placeholder"
        for key, value in user_input.items()
        if (found := plain_placeholders(value)) is None or not found <= set(PLACEHOLDERS)
    }

class HouseAlarmConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add House Alarm (one per Home Assistant, see single_config_entry)."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> HouseAlarmOptionsFlow:
        """Return the options flow."""
        return HouseAlarmOptionsFlow()

    @classmethod
    @callback
    def async_get_supported_subentry_types(
        cls, config_entry: ConfigEntry
    ) -> dict[str, type[ConfigSubentryFlow]]:
        """Further partitions and the users with a code are sub-entries."""
        return {SUBENTRY_PARTITION: PartitionFlow, SUBENTRY_USER: UserFlow}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the lock, the persons and the doors and windows."""
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _check_sensors(user_input)
            if not errors:
                options = {**DEFAULT_OPTIONS, **_to_options(self.hass, user_input)}
                return self.async_create_entry(title=TITLE, data={}, options=options)
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, user_input or {}),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change what the setup asked for; the other options stay."""
        entry = self._get_reconfigure_entry()
        shown = _to_form(self.hass, entry.options)
        elsewhere = _sensors_elsewhere(self.hass, entry, MAIN)
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _check_sensors({**shown, **user_input}, elsewhere)
            if not errors:
                options = {**entry.options, **_to_options(self.hass, user_input)}
                return self.async_update_and_abort(
                    entry, options=_without_removed_sensors(options)
                )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, user_input or shown),
            errors=errors,
            description_placeholders=_taken(self.hass, user_input, elsewhere),
        )


class _SettingsFlow[ContextT: FlowContext, ResultT: FlowResult[Any, Any], HandlerT](
    FlowHandler[ContextT, ResultT, HandlerT]
):
    """Steps that the house and a further partition have in common."""

    @property
    @abstractmethod
    def _settings(self) -> Mapping[str, Any]:
        """The settings that are changed."""

    @abstractmethod
    def _finish(self, options: dict[str, Any]) -> ResultT:
        """Store the changed settings."""

    async def async_step_modes(
        self, user_input: dict[str, Any] | None = None
    ) -> ResultT:
        """Which intrusion sensors do not count in which armed mode.

        One list per mode instead of a field per sensor. Only what differs
        from the role is stored, so a sensor added later counts as usual.
        """
        registry = er.async_get(self.hass)
        options = dict(self._settings)
        modes = sensor_modes(options)
        sensors = {
            entity_id: (stored, role)
            for stored, role in _intrusion_sensors(options).items()
            if (entity_id := resolve(registry, stored))
        }
        if user_input is not None:
            changed: dict[str, list[str]] = {}
            for entity_id, (stored, role) in sensors.items():
                counts = [m for m, key in NOT_ARMED.items() if entity_id not in user_input[key]]
                if frozenset(counts) != ROLE_MODES[role]:
                    changed[stored] = [mode.value for mode in counts]
            options[CONF_SENSOR_MODES] = changed
            return self._finish(options)
        schema = vol.Schema(
            {
                vol.Optional(key, default=[]): _pick(list(sensors))
                for key in NOT_ARMED.values()
            }
        )
        suggested = {
            key: [
                entity_id
                for entity_id, (stored, role) in sensors.items()
                if mode not in modes.get(stored, ROLE_MODES[role])
            ]
            for mode, key in NOT_ARMED.items()
        }
        return self.async_show_form(
            step_id="modes",
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
        )

    async def async_step_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ResultT:
        """Groups of sensors that only raise an alarm together."""
        registry = er.async_get(self.hass)
        options = dict(self._settings)
        errors: dict[str, str] = {}
        suggested: dict[str, Any] = {}
        if user_input is not None:
            groups = [group for group in user_input.values() if group[CONF_SENSORS]]
            errors = _check_groups(registry, groups)
            if not errors:
                options[CONF_CONFIRM_GROUPS] = [
                    {
                        CONF_SENSORS: stored_ids(registry, group[CONF_SENSORS]),
                        CONF_COUNT: int(group[CONF_COUNT]),
                        CONF_WINDOW: int(group[CONF_WINDOW]),
                    }
                    for group in groups
                ]
                return self._finish(options)
            suggested = user_input
        else:
            for key, group in zip(GROUP_KEYS, options.get(CONF_CONFIRM_GROUPS, []), strict=False):
                sensors = (resolve(registry, stored) for stored in group[CONF_SENSORS])
                suggested[key] = {**group, CONF_SENSORS: [s for s in sensors if s]}
        return self.async_show_form(
            step_id="confirm",
            data_schema=self.add_suggested_values_to_schema(
                _confirm_schema(self._intrusion_entities()), suggested
            ),
            errors=errors,
        )

    def _intrusion_entities(self) -> list[str]:
        registry = er.async_get(self.hass)
        resolved = (resolve(registry, s) for s in _intrusion_sensors(self._settings))
        return [entity_id for entity_id in resolved if entity_id]

    def _step(
        self,
        step_id: str,
        schema: vol.Schema,
        user_input: dict[str, Any] | None,
        check: Callable[[Mapping[str, Any]], dict[str, str]] | None = None,
        *,
        placeholders: dict[str, str] | None = None,
    ) -> ResultT:
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = check(user_input) if check else {}
            if not errors:
                return self._save(schema, user_input)
            suggested: Mapping[str, Any] = user_input
        else:
            suggested = _to_form(self.hass, self._settings)
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
            errors=errors,
            description_placeholders=placeholders,
        )

    def _save(self, schema: vol.Schema, user_input: Mapping[str, Any]) -> ResultT:
        """Replace the options of this step; a field left empty is removed."""
        options = {
            key: value
            for key, value in self._settings.items()
            if key not in {str(field) for field in schema.schema}
        }
        options |= _to_options(self.hass, user_input)
        return self._finish(_without_removed_sensors(options))


class HouseAlarmOptionsFlow(
    _SettingsFlow[ConfigFlowContext, ConfigFlowResult, str], OptionsFlow
):
    """Change everything; the update listener reloads the entry."""

    @property
    def _settings(self) -> Mapping[str, Any]:
        return self.config_entry.options

    def _finish(self, options: dict[str, Any]) -> ConfigFlowResult:
        return self.async_create_entry(data=options)

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick a section."""
        return self.async_show_menu(
            step_id="init",
            menu_options=[
                "general",
                "sensors",
                "modes",
                "confirm",
                "alarms",
                "push",
                "siren",
                "texts",
                "code",
                "broker",
            ],
        )

    async def async_step_general(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Lock, presence, delays and the home window."""
        return self._step("general", GENERAL_SCHEMA, user_input, _check_general)

    async def async_step_sensors(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Which sensors raise which alarm."""
        elsewhere = _sensors_elsewhere(self.hass, self.config_entry, MAIN)
        return self._step(
            "sensors",
            SENSORS_SCHEMA,
            user_input,
            lambda picked: _check_sensors(picked, elsewhere),
            placeholders=_taken(self.hass, user_input, elsewhere),
        )

    async def async_step_alarms(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """How the alarms end that are always armed, faults and test mode."""
        schema = _alarms_schema(self._kinds(), self._intrusion_entities())
        return self._step("alarms", schema, user_input)

    async def async_step_push(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Which phones get which alarms and may acknowledge them."""
        return self._step("push", _push_schema(self._kinds()), user_input, _check_push)

    async def async_step_siren(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Siren, tone, durations and a script per kind."""
        errors: dict[str, str] = {}
        if user_input is not None:
            tones = _tones(self.hass, user_input.get(CONF_SIREN))
            tone = user_input.get(CONF_SIREN_TONE)
            if tone and tones is not None and tone not in [t["value"] for t in tones]:
                errors = {CONF_SIREN_TONE: "unknown_tone"}
            else:
                return self._save(_siren_schema(self._kinds(), []), user_input)
            siren = user_input.get(CONF_SIREN)
            suggested: Mapping[str, Any] = user_input
        else:
            suggested = _to_form(self.hass, self.config_entry.options)
            siren = suggested.get(CONF_SIREN)
        schema = _siren_schema(self._kinds(), _tones(self.hass, siren) or [])
        return self.async_show_form(
            step_id="siren",
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
            errors=errors,
        )

    async def async_step_texts(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The alarm texts; a text left as it is follows the built-in one."""
        if user_input is not None:
            user_input = {
                key: value
                for key, value in user_input.items()
                if value.strip() and value != text(self.hass, key)
            }
        # Shown as they are in the description.
        placeholders = {key: f"{{{key}}}" for key in PLACEHOLDERS}
        schema = _texts_schema(self._kinds())
        return self._step(
            "texts", schema, user_input, _check_placeholders, placeholders=placeholders
        )

    async def async_step_code(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Whether arming needs a code; the codes belong to the users."""
        return self._step("code", CODE_SCHEMA, user_input)

    async def async_step_broker(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """State and commands over MQTT."""
        if user_input is not None:
            user_input = {**user_input, CONF_MQTT_TOPIC: user_input[CONF_MQTT_TOPIC].strip()}
        return self._step("broker", MQTT_SCHEMA, user_input, _check_mqtt)

    def _kinds(self) -> list[Kind]:
        return kinds(self.config_entry.options)


class PartitionFlow(
    _SettingsFlow[SubentryFlowContext, SubentryFlowResult, tuple[str, str]], ConfigSubentryFlow
):
    """Add or change a further partition; the update listener reloads the entry."""

    @property
    def _settings(self) -> Mapping[str, Any]:
        return self._get_reconfigure_subentry().data

    def _finish(self, options: dict[str, Any]) -> SubentryFlowResult:
        title = options.pop(CONF_NAME, self._get_reconfigure_subentry().title)
        return self.async_update_and_abort(
            self._get_entry(), self._get_reconfigure_subentry(), data=options, title=title
        )

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Name, how it is armed and its sensors; the rest has defaults."""
        errors = self._check(user_input)
        if user_input is not None and not errors:
            data = {**PARTITION_DEFAULTS, **_to_options(self.hass, user_input)}
            title = data.pop(CONF_NAME).strip()
            taken = {s.data.get(CONF_MQTT_NAME) for s in self._get_entry().subentries.values()}
            data[CONF_MQTT_NAME] = unique_name(title, {name for name in taken if name})
            return self.async_create_entry(title=title, data=data)
        return self._form("user", user_input or {}, user_input, errors)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Pick a section."""
        return self.async_show_menu(
            step_id="reconfigure",
            menu_options=["sensors", "delays", "modes", "confirm", "push", "broker"],
        )

    async def async_step_sensors(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Name, how it is armed and its sensors."""
        errors = self._check(user_input)
        if user_input is not None and not errors:
            user_input = {**user_input, CONF_NAME: user_input[CONF_NAME].strip()}
            return self._save(PARTITION_SCHEMA, user_input)
        shown = {
            **_to_form(self.hass, self._settings),
            CONF_NAME: self._get_reconfigure_subentry().title,
        }
        return self._form("sensors", user_input or shown, user_input, errors)

    async def async_step_delays(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Exit and entry delays and what happens when a sensor stops answering."""
        return self._step("delays", _delays_schema(self._intrusion_entities()), user_input)

    async def async_step_broker(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """The level of its MQTT topics below the one of the house."""
        errors: dict[str, str] = {}
        if user_input is not None:
            name = user_input[CONF_MQTT_NAME].strip()
            taken = {
                subentry.data.get(CONF_MQTT_NAME)
                for key, subentry in self._get_entry().subentries.items()
                if key != self._own_key
            }
            if not _check_topic(name, level=True):
                errors = {CONF_MQTT_NAME: "invalid_topic"}
            elif name in taken:
                errors = {CONF_MQTT_NAME: "mqtt_name_taken"}
            else:
                return self._save(PARTITION_MQTT_SCHEMA, {CONF_MQTT_NAME: name})
        base = option(self._get_entry().options, CONF_MQTT_TOPIC)
        return self.async_show_form(
            step_id="broker",
            data_schema=self.add_suggested_values_to_schema(
                PARTITION_MQTT_SCHEMA, user_input or self._settings
            ),
            errors=errors,
            description_placeholders={"topic": base},
        )

    async def async_step_push(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Phones of its own."""
        schema = vol.Schema(_phone_fields([Kind.INTRUSION]))
        return self._step("push", schema, user_input, _check_push)

    @property
    def _own_key(self) -> str | None:
        return self.context.get("subentry_id")

    def _check(self, user_input: Mapping[str, Any] | None) -> dict[str, str]:
        if user_input is None:
            return {}
        entry = self._get_entry()
        name = user_input[CONF_NAME].strip()
        names = {
            entry.title.casefold(),
            *(
                subentry.title.casefold()
                for key, subentry in entry.subentries.items()
                if key != self._own_key and subentry.subentry_type == SUBENTRY_PARTITION
            ),
        }
        if not name:
            return {CONF_NAME: "name_missing"}
        if name.casefold() in names:
            return {CONF_NAME: "name_taken"}
        if not _intrusion_sensors(user_input):
            return {"base": "no_sensors"}
        return _check_sensors(user_input, self._elsewhere())

    def _elsewhere(self) -> set[str]:
        return _sensors_elsewhere(self.hass, self._get_entry(), self._own_key or "")

    def _form(
        self,
        step_id: str,
        shown: Mapping[str, Any],
        user_input: Mapping[str, Any] | None,
        errors: dict[str, str],
    ) -> SubentryFlowResult:
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(PARTITION_SCHEMA, shown),
            errors=errors,
            description_placeholders=_taken(self.hass, user_input, self._elsewhere()),
        )


class UserFlow(ConfigSubentryFlow):
    """Add or change a user with a code."""

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Name, code and what it opens."""
        errors = self._check(user_input)
        if user_input is not None and not errors:
            if (code := await self._hash(user_input[CONF_CODE])) is None:
                errors = {CONF_CODE: "code_taken"}
            else:
                name, data = self._stored(user_input)
                return self.async_create_entry(title=name, data={**code, **data})
        shown = {CONF_RIGHTS: list(Right), CONF_PARTITIONS: [ALL_PARTITIONS]}
        return self._form("user", user_input or shown, errors)

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> SubentryFlowResult:
        """Change it; without a new code the old one stays."""
        entry = self._get_entry()
        subentry = self._get_reconfigure_subentry()
        errors = self._check(user_input)
        if user_input is not None and not errors:
            code: dict[str, Any] | None = {}
            if user_input.get(CONF_CODE):
                code = await self._hash(user_input[CONF_CODE])
            if code is None:
                errors = {CONF_CODE: "code_taken"}
            else:
                name, data = self._stored(user_input)
                result = self.async_update_and_abort(
                    entry, subentry, title=name, data={**subentry.data, **code, **data}
                )
                # At once, also while House Alarm is not loaded.
                async_copy_code(self.hass, entry)
                return result
        return self._form(
            "reconfigure", user_input or {**subentry.data, CONF_NAME: subentry.title}, errors
        )

    @property
    def _own_key(self) -> str | None:
        return self.context.get("subentry_id")

    def _check(self, user_input: Mapping[str, Any] | None) -> dict[str, str]:
        if user_input is None:
            return {}
        name = user_input[CONF_NAME].strip()
        others = {
            user.name.casefold() for user in users(self._get_entry()) if user.key != self._own_key
        }
        if not name:
            return {CONF_NAME: "name_missing"}
        if name.casefold() in others:
            return {CONF_NAME: "name_taken"}
        if (code := user_input.get(CONF_CODE)) and len(code) < MIN_LENGTH:
            return {CONF_CODE: "code_too_short"}
        if not user_input[CONF_RIGHTS]:
            return {CONF_RIGHTS: "no_rights"}
        if not user_input[CONF_PARTITIONS]:
            return {CONF_PARTITIONS: "no_partition"}
        return {}

    async def _hash(self, code: str) -> dict[str, Any] | None:
        """Return what to store for a new code, or None if somebody else has it."""

        def others() -> list[str]:
            return [u.code_hash for u in users(self._get_entry()) if u.key != self._own_key]

        code_hash = await self.hass.async_add_executor_job(hash_new_code, code, others())
        # Added in another window meanwhile: the same salt, so the same hash.
        if code_hash is None or code_hash in others():
            return None
        return {CONF_CODE_HASH: code_hash, CONF_CODE_FORMAT: "number" if code.isdigit() else "text"}

    @staticmethod
    def _stored(user_input: Mapping[str, Any]) -> tuple[str, dict[str, Any]]:
        """Return the name and what is stored besides the code."""
        partitions = user_input[CONF_PARTITIONS]
        return user_input[CONF_NAME].strip(), {
            CONF_ENABLED: user_input[CONF_ENABLED],
            CONF_RIGHTS: user_input[CONF_RIGHTS],
            CONF_PARTITIONS: [ALL_PARTITIONS] if ALL_PARTITIONS in partitions else partitions,
        }

    def _form(
        self, step_id: str, shown: Mapping[str, Any], errors: dict[str, str]
    ) -> SubentryFlowResult:
        entry = self._get_entry()
        existing = {ALL_PARTITIONS, MAIN, *entry.subentries}
        shown = {
            **{key: value for key, value in shown.items() if key != CONF_CODE},
            CONF_PARTITIONS: [key for key in shown[CONF_PARTITIONS] if key in existing],
        }
        schema = _user_schema(self.hass, entry, new=step_id == "user")
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(schema, shown),
            errors=errors,
            description_placeholders={"min_length": str(MIN_LENGTH)},
        )
