"""Config and options flow for House Alarm.

Setting up asks for the minimum (lock, persons, doors and windows); the
options hold everything, like the core helpers do. Further partitions are
sub-entries with their own form.
"""
from __future__ import annotations

from abc import abstractmethod
from collections.abc import Callable, Mapping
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
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import FlowContext, FlowHandler, FlowResult, section
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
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
    CONF_CONFIRM_GROUPS,
    CONF_COUNT,
    CONF_ENABLED,
    CONF_ENTRY_SENSORS,
    CONF_HOME_ENTRY_DELAY,
    CONF_HOME_EXIT_DELAY,
    CONF_INTERIOR_SENSORS,
    CONF_LOCK,
    CONF_MQTT_NAME,
    CONF_MQTT_TOPIC,
    CONF_OUTAGE_ALARM,
    CONF_PARTITIONS,
    CONF_PERIMETER_SENSORS,
    CONF_PERSONS,
    CONF_RIGHTS,
    CONF_SENSORS,
    CONF_SENSOR_MODES,
    CONF_SETTINGS_PAGE,
    CONF_SIREN,
    CONF_WINDOW,
    DEFAULT_OPTIONS,
    DOMAIN,
    MAX_CONFIRM_GROUPS,
    NOT_ARMED,
    PARTITION_DEFAULTS,
    SUBENTRY_PARTITION,
    SUBENTRY_USER,
    TITLE,
)
from .engine import MAIN, ROLE_MODES, Kind
from .helpers import kinds, option, resolve, sensor_modes, stored_ids
from .mqtt_link import unique_name
from .settings import (
    CODE_SCHEMA,
    CONTACTS,
    GENERAL_SCHEMA,
    GROUP_FIELDS,
    MQTT_SCHEMA,
    SENSORS_SCHEMA,
    alarms_schema,
    check_general,
    check_groups,
    check_mqtt,
    check_placeholders,
    check_push,
    check_sensors,
    check_siren,
    check_topic,
    entities_field,
    intrusion_sensors,
    number_field,
    own_modes,
    own_texts,
    phone_fields,
    pick_from,
    push_schema,
    sensors_elsewhere,
    siren_schema,
    siren_tones,
    taken_names,
    texts_schema,
    to_form,
    to_options,
    without_removed_sensors,
)
from .texts import PLACEHOLDERS, text
from .users import Right, async_copy_code, users

CONF_CODE = "code"
GROUP_KEYS = tuple(f"group_{number}" for number in range(1, MAX_CONFIRM_GROUPS + 1))


USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_LOCK): EntitySelector(EntitySelectorConfig(domain="lock")),
        vol.Optional(CONF_PERSONS, default=[]): entities_field("person"),
        vol.Optional(CONF_ENTRY_SENSORS, default=[]): CONTACTS,
        vol.Optional(CONF_PERIMETER_SENSORS, default=[]): CONTACTS,
    }
)

# What the gear opens is asked here, in a form that does not need the settings page.
RECONFIGURE_SCHEMA = USER_SCHEMA.extend({vol.Optional(CONF_SETTINGS_PAGE): BooleanSelector()})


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
            vol.Required(CONF_HOME_EXIT_DELAY): number_field(600, "s"),
            vol.Required(CONF_HOME_ENTRY_DELAY): number_field(600, "s"),
            vol.Required(CONF_AWAY_EXIT_DELAY): number_field(600, "s"),
            vol.Required(CONF_AWAY_ENTRY_DELAY): number_field(600, "s"),
            vol.Optional(CONF_OUTAGE_ALARM, default=[]): pick_from(intrusion),
        }
    )


def _confirm_schema(intrusion: list[str]) -> vol.Schema:
    group = vol.Schema(
        {
            vol.Optional(CONF_SENSORS, default=[]): pick_from(intrusion),
            **GROUP_FIELDS,
        }
    )
    return vol.Schema({vol.Required(key): section(group) for key in GROUP_KEYS})


PARTITION_MQTT_SCHEMA = vol.Schema({vol.Required(CONF_MQTT_NAME): TextSelector()})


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
            options = {**DEFAULT_OPTIONS, **to_options(self.hass, user_input)}
            errors = check_sensors(self.hass, options)
            if not errors:
                return self.async_create_entry(title=TITLE, data={}, options=options)
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(USER_SCHEMA, user_input or {}),
            errors=errors,
        )

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Change what the setup asked for, and what the gear opens; the options stay.

        Only what was changed is checked and stored. The form cannot show a sensor
        that is missing, and whoever only wants the dialog back must not lose it.
        """
        entry = self._get_reconfigure_entry()
        elsewhere = sensors_elsewhere(self.hass, entry, MAIN)
        shown = {
            **to_form(self.hass, entry.options),
            CONF_SETTINGS_PAGE: entry.data.get(CONF_SETTINGS_PAGE, True),
        }
        changed = {k: value for k, value in (user_input or {}).items() if value != shown[k]}
        page = changed.pop(CONF_SETTINGS_PAGE, None)
        options = {**entry.options, **to_options(self.hass, changed)}
        errors: dict[str, str] = {}
        if user_input is not None:
            errors = check_sensors(self.hass, options, elsewhere) if changed else {}
            if not errors:
                return self.async_update_and_abort(
                    entry,
                    data_updates={} if page is None else {CONF_SETTINGS_PAGE: page},
                    options=without_removed_sensors(options) if changed else options,
                )
        return self.async_show_form(
            step_id="reconfigure",
            data_schema=self.add_suggested_values_to_schema(
                RECONFIGURE_SCHEMA, user_input or shown
            ),
            errors=errors,
            description_placeholders=taken_names(self.hass, options, elsewhere),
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
            for stored, role in intrusion_sensors(options).items()
            if (entity_id := resolve(registry, stored))
        }
        if user_input is not None:
            counts = {
                stored: [m.value for m, key in NOT_ARMED.items() if entity_id not in user_input[key]]
                for entity_id, (stored, _) in sensors.items()
            }
            options[CONF_SENSOR_MODES] = own_modes(options, counts)
            return self._finish(options)
        schema = vol.Schema(
            {
                vol.Optional(key, default=[]): pick_from(list(sensors))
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
            options[CONF_CONFIRM_GROUPS] = [
                {
                    CONF_SENSORS: stored_ids(registry, group[CONF_SENSORS]),
                    CONF_COUNT: int(group[CONF_COUNT]),
                    CONF_WINDOW: int(group[CONF_WINDOW]),
                }
                for group in user_input.values()
                if group[CONF_SENSORS]
            ]
            errors = check_groups(self.hass, options)
            if not errors:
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
        resolved = (resolve(registry, s) for s in intrusion_sensors(self._settings))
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
            errors = check(self._changed(schema, user_input)) if check else {}
            if not errors:
                return self._save(schema, user_input)
            suggested: Mapping[str, Any] = user_input
        else:
            suggested = to_form(self.hass, self._settings)
        return self.async_show_form(
            step_id=step_id,
            data_schema=self.add_suggested_values_to_schema(schema, suggested),
            errors=errors,
            description_placeholders=placeholders,
        )

    def _changed(self, schema: vol.Schema, user_input: Mapping[str, Any]) -> dict[str, Any]:
        """Replace the options of this step; a field left empty is removed."""
        options = {
            key: value
            for key, value in self._settings.items()
            if key not in {str(field) for field in schema.schema}
        }
        return options | to_options(self.hass, user_input)

    def _save(self, schema: vol.Schema, user_input: Mapping[str, Any]) -> ResultT:
        return self._finish(without_removed_sensors(self._changed(schema, user_input)))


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
        return self._step("general", GENERAL_SCHEMA, user_input, check_general)

    async def async_step_sensors(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Which sensors raise which alarm."""
        elsewhere = sensors_elsewhere(self.hass, self.config_entry, MAIN)
        return self._step(
            "sensors",
            SENSORS_SCHEMA,
            user_input,
            lambda options: check_sensors(self.hass, options, elsewhere),
            placeholders=taken_names(self.hass, to_options(self.hass, user_input or {}), elsewhere),
        )

    async def async_step_alarms(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """How the alarms end that are always armed, faults and test mode."""
        schema = alarms_schema(self._kinds(), self._intrusion_entities())
        return self._step("alarms", schema, user_input)

    async def async_step_push(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Which phones get which alarms and may acknowledge them."""
        return self._step("push", push_schema(self._kinds()), user_input, check_push)

    async def async_step_siren(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Siren, tone, durations and a script per kind."""
        errors: dict[str, str] = {}
        if user_input is not None:
            schema = siren_schema(self._kinds(), [])
            errors = check_siren(self.hass, self._changed(schema, user_input))
            if not errors:
                return self._save(schema, user_input)
            siren = user_input.get(CONF_SIREN)
            suggested: Mapping[str, Any] = user_input
        else:
            suggested = to_form(self.hass, self.config_entry.options)
            siren = suggested.get(CONF_SIREN)
        schema = siren_schema(self._kinds(), siren_tones(self.hass, siren) or [])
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
            user_input = own_texts(self.hass, user_input)
        # Shown as they are in the description.
        placeholders = {key: f"{{{key}}}" for key in PLACEHOLDERS}
        schema = texts_schema(self._kinds())
        return self._step(
            "texts", schema, user_input, check_placeholders, placeholders=placeholders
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
        return self._step("broker", MQTT_SCHEMA, user_input, check_mqtt)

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
            data = {**PARTITION_DEFAULTS, **to_options(self.hass, user_input)}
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
            **to_form(self.hass, self._settings),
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
            if not check_topic(name, level=True):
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
        schema = vol.Schema(phone_fields([Kind.INTRUSION]))
        return self._step("push", schema, user_input, check_push)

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
        if not intrusion_sensors(user_input):
            return {"base": "no_sensors"}
        return check_sensors(self.hass, user_input, self._elsewhere())

    def _elsewhere(self) -> set[str]:
        return sensors_elsewhere(self.hass, self._get_entry(), self._own_key or "")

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
            description_placeholders=taken_names(self.hass, user_input, self._elsewhere()),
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
