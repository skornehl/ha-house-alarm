"""The config flow and the options flow."""
from __future__ import annotations

from typing import Any

import voluptuous as vol
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.house_alarm.const import (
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
    TITLE,
)
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import (
    DOOR,
    LOCK,
    MOTION,
    PERSON_A,
    PERSON_B,
    SMOKE,
    SSID,
    WATER,
    WIFI,
    WINDOW_A,
    WINDOW_B,
    make_options,
    setup_alarm,
)

GONE = "0123456789abcdef0123456789abcdef"


def suggested(result: Any) -> dict[str, Any]:
    """Return the suggested values of a form."""
    schema: vol.Schema = result["data_schema"]
    return {
        str(key): key.description["suggested_value"]
        for key in schema.schema
        if key.description and "suggested_value" in key.description
    }


async def test_user_flow_creates_the_entry(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"
    assert result["errors"] == {}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_LOCK: LOCK,
            CONF_PERSONS: [PERSON_A],
            CONF_ENTRY_SENSORS: [DOOR],
            CONF_PERIMETER_SENSORS: [WINDOW_A, WINDOW_B],
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == TITLE
    assert result["data"] == {}
    # Registered entities by registry ID, the others by entity ID.
    assert result["options"] == {
        **DEFAULT_OPTIONS,
        CONF_LOCK: house[LOCK],
        CONF_PERSONS: [PERSON_A],
        CONF_ENTRY_SENSORS: [house[DOOR]],
        CONF_PERIMETER_SENSORS: [WINDOW_A, house[WINDOW_B]],
    }
    await hass.async_block_till_done()
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert entry.state is ConfigEntryState.LOADED


async def test_user_flow_rejects_a_sensor_twice(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    user_input = {
        CONF_LOCK: LOCK,
        CONF_ENTRY_SENSORS: [DOOR],
        CONF_PERIMETER_SENSORS: [DOOR],
    }
    result = await hass.config_entries.flow.async_configure(result["flow_id"], user_input)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "duplicate_sensor"}
    assert suggested(result)[CONF_PERIMETER_SENSORS] == [DOOR]


async def test_only_one_entry(hass: HomeAssistant) -> None:
    MockConfigEntry(domain=DOMAIN, title=TITLE).add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "single_instance_allowed"


async def _open(hass: HomeAssistant, entry: MockConfigEntry, step: str) -> Any:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == ["general", "sensors", "alarms"]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": step}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == step
    return result


async def test_options_general(hass: HomeAssistant, house: dict[str, str]) -> None:
    entry = await setup_alarm(hass, make_options(house))
    result = await _open(hass, entry, "general")
    # Stored registry IDs show as entity IDs.
    shown = suggested(result)
    assert shown[CONF_LOCK] == LOCK
    assert shown[CONF_PERSONS] == [PERSON_A, PERSON_B]
    assert shown[CONF_PRESENCE_SOURCES] == [WIFI]
    assert shown[CONF_AWAY_EXIT_DELAY] == 30

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_LOCK: LOCK,
            CONF_PERSONS: [PERSON_A],
            CONF_PRESENCE_SOURCES: [WIFI],
            CONF_HOME_SSIDS: [SSID],
            CONF_HOME_EXIT_DELAY: 0,
            CONF_HOME_ENTRY_DELAY: 10.0,
            CONF_AWAY_EXIT_DELAY: 45.0,
            CONF_AWAY_ENTRY_DELAY: 30,
            CONF_STRICT_UNLOCK: True,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options[CONF_LOCK] == house[LOCK]
    assert entry.options[CONF_PERSONS] == [PERSON_A]
    assert entry.options[CONF_HOME_ENTRY_DELAY] == 10
    assert isinstance(entry.options[CONF_AWAY_EXIT_DELAY], int)
    assert entry.options[CONF_AWAY_EXIT_DELAY] == 45
    assert entry.options[CONF_STRICT_UNLOCK] is True
    # Other sections are kept.
    assert entry.options[CONF_WATER_SENSORS] == [house[WATER]]
    # Saving reloads the entry with the new options.
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.engine.config.strict_unlock is True


async def test_options_sensors(hass: HomeAssistant, house: dict[str, str]) -> None:
    # A sensor that no longer exists is left out of the form.
    options = make_options(house, **{CONF_PERIMETER_SENSORS: [WINDOW_A, GONE]})
    entry = await setup_alarm(hass, options)
    result = await _open(hass, entry, "sensors")
    shown = suggested(result)
    assert shown[CONF_ENTRY_SENSORS] == [DOOR]
    assert shown[CONF_PERIMETER_SENSORS] == [WINDOW_A]
    assert shown[CONF_SMOKE_SENSORS] == [SMOKE]

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {CONF_ENTRY_SENSORS: [DOOR], CONF_INTERIOR_SENSORS: [DOOR]},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "duplicate_sensor"}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_ENTRY_SENSORS: [DOOR],
            CONF_PERIMETER_SENSORS: [WINDOW_B],
            CONF_INTERIOR_SENSORS: [MOTION],
            CONF_WATER_SENSORS: [],
            CONF_SMOKE_SENSORS: [SMOKE],
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options[CONF_PERIMETER_SENSORS] == [house[WINDOW_B]]
    assert entry.options[CONF_INTERIOR_SENSORS] == [MOTION]
    assert entry.options[CONF_WATER_SENSORS] == []
    assert entry.options[CONF_LOCK] == house[LOCK]


async def test_options_alarms(hass: HomeAssistant, house: dict[str, str]) -> None:
    entry = await setup_alarm(hass, make_options(house))
    result = await _open(hass, entry, "alarms")
    shown = suggested(result)
    assert shown[CONF_WATER_END] == "button"
    assert shown[CONF_SMOKE_END] == "auto"

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_WATER_END: "auto",
            CONF_WATER_MAX_DURATION: 30.0,
            CONF_SMOKE_END: "button",
            CONF_SMOKE_MAX_DURATION: 15,
            CONF_FAULT_DELAY: 10,
            CONF_TEST_MODE_DURATION: 120,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options[CONF_WATER_END] == "auto"
    assert entry.options[CONF_WATER_MAX_DURATION] == 30
    assert entry.options[CONF_SMOKE_END] == "button"
    assert entry.options[CONF_TEST_MODE_DURATION] == 120
