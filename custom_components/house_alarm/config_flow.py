"""Config and options flow for House Alarm.

Setting up asks for the minimum (lock, persons, doors and windows); the
options hold everything, like the core helpers do.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import time
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.components.siren.const import ATTR_AVAILABLE_TONES
from homeassistant.core import HomeAssistant, callback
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

from .code import MIN_LENGTH, hash_code
from .const import (
    ACKNOWLEDGERS,
    CONF_AWAY_ENTRY_DELAY,
    CONF_AWAY_EXIT_DELAY,
    CONF_CODE_FORMAT,
    CONF_CODE_HASH,
    CONF_CONFIRMATION,
    CONF_CONFIRMATION_TIMEOUT,
    CONF_ENTRY_SENSORS,
    CONF_FAULT_DELAY,
    CONF_HOME_ENTRY_DELAY,
    CONF_HOME_EXIT_DELAY,
    CONF_HOME_SSIDS,
    CONF_HOME_WINDOW_END,
    CONF_HOME_WINDOW_START,
    CONF_INTERIOR_SENSORS,
    CONF_LOCK,
    CONF_PERIMETER_SENSORS,
    CONF_PERSONS,
    CONF_PRESENCE_SOURCES,
    CONF_SENSOR_MODES,
    CONF_SMOKE_END,
    CONF_SMOKE_MAX_DURATION,
    CONF_SIREN,
    CONF_SIREN_TONE,
    CONF_SIREN_VOLUME,
    CONF_SMOKE_SENSORS,
    CONF_SMOKE_SIREN,
    CONF_STRICT_UNLOCK,
    CONF_TEST_MODE_DURATION,
    CONF_WATER_END,
    CONF_WATER_MAX_DURATION,
    CONF_WATER_SENSORS,
    CONF_WATER_SIREN,
    DEFAULT_OPTIONS,
    DOMAIN,
    NOT_ARMED,
    RECIPIENTS,
    ROLE_OPTIONS,
    SCRIPTS,
    SIREN_DURATIONS,
    TEXT_KEYS,
    TITLE,
)
from .engine import ROLE_KIND, ROLE_MODES, EndPolicy, Kind, Role
from .helpers import option, resolve, sensor_modes, stored_id, stored_ids
from .texts import text

# Options that hold one entity or a list of them.
SINGLE_ENTITY = (CONF_LOCK, CONF_SIREN, *SCRIPTS.values())
ENTITY_LISTS = (CONF_PERSONS, CONF_PRESENCE_SOURCES, *ROLE_OPTIONS.values())
NUMBERS = (
    CONF_HOME_EXIT_DELAY,
    CONF_HOME_ENTRY_DELAY,
    CONF_AWAY_EXIT_DELAY,
    CONF_AWAY_ENTRY_DELAY,
    CONF_FAULT_DELAY,
    CONF_TEST_MODE_DURATION,
    CONF_WATER_MAX_DURATION,
    CONF_SMOKE_MAX_DURATION,
    CONF_CONFIRMATION_TIMEOUT,
    CONF_SIREN_VOLUME,
    *SIREN_DURATIONS.values(),
)
TEXT_OPTIONS = tuple(f"{key}_{part}" for key in TEXT_KEYS for part in ("title", "message"))
CONF_CODE = "code"
CONF_REMOVE_CODE = "remove_code"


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


def _without_stale_modes(options: dict[str, Any]) -> dict[str, Any]:
    """Forget the modes of sensors that are no longer picked."""
    if CONF_SENSOR_MODES in options:
        sensors = _intrusion_sensors(options)
        options[CONF_SENSOR_MODES] = {
            stored: modes
            for stored, modes in options[CONF_SENSOR_MODES].items()
            if stored in sensors
        }
    return options


PHONES = DeviceSelector(DeviceSelectorConfig(integration="mobile_app", multiple=True))

_PUSH_FIELDS: dict[vol.Marker, Any] = {
    vol.Optional(key, default=[]): PHONES
    for kind in Kind
    for key in (RECIPIENTS[kind], ACKNOWLEDGERS[kind])
}
PUSH_SCHEMA = vol.Schema(
    {
        **_PUSH_FIELDS,
        vol.Required(CONF_CONFIRMATION): BooleanSelector(),
        vol.Required(CONF_CONFIRMATION_TIMEOUT): _number(600, "s", 15),
    }
)

TEXTS_SCHEMA = vol.Schema(
    {
        vol.Optional(key): TextSelector(
            TextSelectorConfig(multiline=key.endswith("_message"))
        )
        for key in TEXT_OPTIONS
    }
)

CODE_SCHEMA = vol.Schema(
    {
        vol.Optional(CONF_CODE): TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD)),
        vol.Optional(CONF_REMOVE_CODE, default=False): BooleanSelector(),
    }
)


def _siren_schema(tones: list[SelectOptionDict]) -> vol.Schema:
    fields: dict[vol.Marker, Any] = {
        vol.Optional(CONF_SIREN): EntitySelector(EntitySelectorConfig(domain="siren")),
        vol.Optional(CONF_SIREN_TONE): SelectSelector(
            SelectSelectorConfig(
                options=tones, custom_value=True, mode=SelectSelectorMode.DROPDOWN
            )
        ),
        vol.Optional(CONF_SIREN_VOLUME): _number(100, "%"),
    }
    for kind in Kind:
        fields[vol.Required(SIREN_DURATIONS[kind])] = _number(3600, "s", 1)
    fields[vol.Required(CONF_WATER_SIREN)] = BooleanSelector()
    fields[vol.Required(CONF_SMOKE_SIREN)] = BooleanSelector()
    for kind in Kind:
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


ALARMS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_WATER_END): _end_policy(),
        vol.Required(CONF_WATER_MAX_DURATION): _number(240, "min", 1),
        vol.Required(CONF_SMOKE_END): _end_policy(),
        vol.Required(CONF_SMOKE_MAX_DURATION): _number(240, "min", 1),
        vol.Required(CONF_FAULT_DELAY): _number(60, "min", 1),
        vol.Required(CONF_TEST_MODE_DURATION): _number(480, "min"),
    }
)


def _check_sensors(user_input: Mapping[str, Any]) -> dict[str, str]:
    """Every sensor may have one role only."""
    seen: set[str] = set()
    for key in ROLE_OPTIONS.values():
        for entity_id in user_input.get(key, []):
            if entity_id in seen:
                return {"base": "duplicate_sensor"}
            seen.add(entity_id)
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
    for key in TEXT_OPTIONS:
        shown.setdefault(key, text(hass, key))
    for key in ENTITY_LISTS:
        shown[key] = [
            entity_id for stored in shown[key] if (entity_id := resolve(registry, stored))
        ]
    return shown


class HouseAlarmConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add House Alarm (one per Home Assistant, see single_config_entry)."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> HouseAlarmOptionsFlow:
        """Return the options flow."""
        return HouseAlarmOptionsFlow()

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
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = _check_sensors({**shown, **user_input})
            if not errors:
                options = {**entry.options, **_to_options(self.hass, user_input)}
                return self.async_update_reload_and_abort(
                    entry, options=_without_stale_modes(options)
                )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, user_input or shown),
            errors=errors,
        )


class HouseAlarmOptionsFlow(OptionsFlowWithReload):
    """Change everything; saving reloads the entry."""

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
                "alarms",
                "push",
                "siren",
                "texts",
                "code",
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
        return self._step("sensors", SENSORS_SCHEMA, user_input, _check_sensors)

    async def async_step_modes(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Which intrusion sensors do not count in which armed mode.

        One list per mode instead of a field per sensor. Only what differs
        from the role is stored, so a sensor added later counts as usual.
        """
        registry = er.async_get(self.hass)
        options = dict(self.config_entry.options)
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
            return self.async_create_entry(data=options)
        schema = vol.Schema(
            {
                vol.Optional(key, default=[]): EntitySelector(
                    EntitySelectorConfig(include_entities=list(sensors), multiple=True)
                )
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

    async def async_step_alarms(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """How water and smoke alarms end, fault and test mode times."""
        return self._step("alarms", ALARMS_SCHEMA, user_input)

    async def async_step_push(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Which phones get which alarms and may acknowledge them."""
        return self._step("push", PUSH_SCHEMA, user_input, _check_push)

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
                return self._save(_siren_schema([]), user_input)
            siren = user_input.get(CONF_SIREN)
            suggested: Mapping[str, Any] = user_input
        else:
            suggested = _to_form(self.hass, self.config_entry.options)
            siren = suggested.get(CONF_SIREN)
        schema = _siren_schema(_tones(self.hass, siren) or [])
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
        placeholders = {key: f"{{{key}}}" for key in ("room", "sensor", "time", "people")}
        return self._step("texts", TEXTS_SCHEMA, user_input, placeholders=placeholders)

    async def async_step_code(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Set, change or remove the code for disarming and acknowledging."""
        errors: dict[str, str] = {}
        if user_input is not None:
            options = dict(self.config_entry.options)
            code = user_input.get(CONF_CODE, "")
            if user_input[CONF_REMOVE_CODE]:
                options.pop(CONF_CODE_HASH, None)
                options.pop(CONF_CODE_FORMAT, None)
                return self.async_create_entry(data=options)
            if not code:
                # Nothing entered: keep what is set.
                return self.async_create_entry(data=options)
            if len(code) < MIN_LENGTH:
                errors = {CONF_CODE: "code_too_short"}
            else:
                options[CONF_CODE_HASH] = await self.hass.async_add_executor_job(
                    hash_code, code
                )
                options[CONF_CODE_FORMAT] = "number" if code.isdigit() else "text"
                return self.async_create_entry(data=options)
        return self.async_show_form(
            step_id="code",
            data_schema=CODE_SCHEMA,
            errors=errors,
            description_placeholders={"min_length": str(MIN_LENGTH)},
        )

    def _step(
        self,
        step_id: str,
        schema: vol.Schema,
        user_input: dict[str, Any] | None,
        check: Callable[[Mapping[str, Any]], dict[str, str]] | None = None,
        *,
        placeholders: dict[str, str] | None = None,
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = check(user_input) if check else {}
            if not errors:
                return self._save(schema, user_input)
            suggested: Mapping[str, Any] = user_input
        else:
            suggested = _to_form(self.hass, self.config_entry.options)
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
            errors=errors,
            description_placeholders=placeholders,
        )

    def _save(self, schema: vol.Schema, user_input: Mapping[str, Any]) -> ConfigFlowResult:
        """Replace the options of this step; a field left empty is removed."""
        options = {
            key: value
            for key, value in self.config_entry.options.items()
            if key not in {str(field) for field in schema.schema}
        }
        options |= _to_options(self.hass, user_input)
        return self.async_create_entry(data=_without_stale_modes(options))
