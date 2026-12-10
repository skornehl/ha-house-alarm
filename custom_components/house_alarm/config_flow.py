"""Config and options flow for House Alarm.

Setting up asks for the minimum (lock, persons, doors and windows); the
options hold everything, like the core helpers do.
"""
from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
)

from .const import (
    CONF_AWAY_ENTRY_DELAY,
    CONF_AWAY_EXIT_DELAY,
    CONF_ENTRY_SENSORS,
    CONF_FAULT_DELAY,
    CONF_HOME_ENTRY_DELAY,
    CONF_HOME_EXIT_DELAY,
    CONF_HOME_SSIDS,
    CONF_INTERIOR_SENSORS,
    CONF_LOCK,
    CONF_PERIMETER_SENSORS,
    CONF_PERSONS,
    CONF_PRESENCE_SOURCES,
    CONF_SMOKE_END,
    CONF_SMOKE_MAX_DURATION,
    CONF_SMOKE_SENSORS,
    CONF_STRICT_UNLOCK,
    CONF_TEST_MODE_DURATION,
    CONF_WATER_END,
    CONF_WATER_MAX_DURATION,
    CONF_WATER_SENSORS,
    DEFAULT_OPTIONS,
    DOMAIN,
    ROLE_OPTIONS,
    TITLE,
)
from .engine import EndPolicy
from .helpers import resolve, stored_id, stored_ids

# Options that hold one entity or a list of them.
SINGLE_ENTITY = (CONF_LOCK,)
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
)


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
    }
)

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

ALARMS_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_WATER_END): _end_policy(),
        vol.Required(CONF_WATER_MAX_DURATION): _number(240, "min", 1),
        vol.Required(CONF_SMOKE_END): _end_policy(),
        vol.Required(CONF_SMOKE_MAX_DURATION): _number(240, "min", 1),
        vol.Required(CONF_FAULT_DELAY): _number(60, "min", 1),
        vol.Required(CONF_TEST_MODE_DURATION): _number(480, "min", 5),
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
    return options


def _to_form(hass: HomeAssistant, options: Mapping[str, Any]) -> dict[str, Any]:
    """Show stored entities by their current entity IDs."""
    registry = er.async_get(hass)
    shown = {**DEFAULT_OPTIONS, **options}
    shown[CONF_LOCK] = resolve(registry, shown[CONF_LOCK])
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


class HouseAlarmOptionsFlow(OptionsFlowWithReload):
    """Change everything; saving reloads the entry."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Pick a section."""
        return self.async_show_menu(step_id="init", menu_options=["general", "sensors", "alarms"])

    async def async_step_general(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Lock, presence and delays."""
        return self._step("general", GENERAL_SCHEMA, user_input)

    async def async_step_sensors(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Which sensors raise which alarm."""
        return self._step("sensors", SENSORS_SCHEMA, user_input, _check_sensors)

    async def async_step_alarms(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """How water and smoke alarms end, fault and test mode times."""
        return self._step("alarms", ALARMS_SCHEMA, user_input)

    def _step(
        self,
        step_id: str,
        schema: vol.Schema,
        user_input: dict[str, Any] | None,
        check: Callable[[Mapping[str, Any]], dict[str, str]] | None = None,
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = check(user_input) if check else {}
            if not errors:
                return self.async_create_entry(
                    data={**self.config_entry.options, **_to_options(self.hass, user_input)}
                )
            suggested: Mapping[str, Any] = user_input
        else:
            suggested = _to_form(self.hass, self.config_entry.options)
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
            errors=errors,
        )
