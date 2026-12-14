"""The config flow and the options flow."""
from __future__ import annotations

from datetime import time, timedelta
import json
from pathlib import Path
from typing import Any

import voluptuous as vol
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.house_alarm.code import check_code
from custom_components.house_alarm.const import (
    CONF_AWAY_ENTRY_DELAY,
    CONF_AWAY_EXIT_DELAY,
    CONF_CODE_FORMAT,
    CONF_CODE_HASH,
    CONF_CONFIRMATION,
    CONF_CONFIRMATION_TIMEOUT,
    CONF_CONFIRM_GROUPS,
    CONF_ENTRY_SENSORS,
    CONF_FAULT_DELAY,
    CONF_HOME_ENTRY_DELAY,
    CONF_HOME_EXIT_DELAY,
    CONF_HOME_SSIDS,
    CONF_HOME_WINDOW_END,
    CONF_HOME_WINDOW_START,
    CONF_INTERIOR_SENSORS,
    CONF_INTRUSION_ACKNOWLEDGERS,
    CONF_INTRUSION_RECIPIENTS,
    CONF_INTRUSION_SCRIPT,
    CONF_INTRUSION_SIREN_DURATION,
    CONF_LOCK,
    CONF_OUTAGE_ALARM,
    CONF_PERIMETER_SENSORS,
    CONF_PERSONS,
    CONF_PRESENCE_SOURCES,
    CONF_SENSOR_MODES,
    CONF_SIREN,
    CONF_SIREN_TONE,
    CONF_SIREN_VOLUME,
    CONF_SMOKE_END,
    CONF_SMOKE_MAX_DURATION,
    CONF_SMOKE_RECIPIENTS,
    CONF_SMOKE_SENSORS,
    CONF_SMOKE_SIREN,
    CONF_SMOKE_SIREN_DURATION,
    CONF_STRICT_UNLOCK,
    CONF_TEST_MODE_DURATION,
    CONF_WATER_END,
    CONF_WATER_MAX_DURATION,
    CONF_WATER_RECIPIENTS,
    CONF_WATER_SENSORS,
    CONF_WATER_SIREN,
    CONF_WATER_SIREN_DURATION,
    DEFAULT_OPTIONS,
    DOMAIN,
    TITLE,
)
from custom_components.house_alarm.engine import ConfirmGroup, Mode
from homeassistant import config_entries
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType, section
from homeassistant.helpers import entity_registry as er

from .conftest import (
    DOOR,
    HOOK,
    LOCK,
    MOTION,
    PERSON_A,
    PERSON_B,
    SIREN,
    SMOKE,
    SSID,
    TONES,
    WATER,
    WIFI,
    WINDOW_A,
    WINDOW_B,
    TestPhone,
    make_options,
    setup_alarm,
)

STRINGS = Path(__file__).parent.parent / "custom_components" / "house_alarm" / "strings.json"

GONE = "0123456789abcdef0123456789abcdef"


def suggested(result: Any) -> dict[str, Any]:
    """Return the suggested values of a form."""
    schema: vol.Schema = result["data_schema"]
    return {
        str(key): key.description["suggested_value"]
        for key in schema.schema
        if key.description and "suggested_value" in key.description
    }


def suggested_section(result: Any, key: str) -> dict[str, Any]:
    """Return the suggested values of a section of a form."""
    return suggested({"data_schema": result["data_schema"].schema[key].schema})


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


async def test_reconfigure(hass: HomeAssistant, house: dict[str, str]) -> None:
    entry = await setup_alarm(hass, make_options(house, **{CONF_STRICT_UNLOCK: True}))
    before = entry.runtime_data
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "reconfigure"
    assert suggested(result) == {
        CONF_LOCK: LOCK,
        CONF_PERSONS: [PERSON_A, PERSON_B],
        CONF_ENTRY_SENSORS: [DOOR],
        CONF_PERIMETER_SENSORS: [WINDOW_A, WINDOW_B],
    }

    # The motion sensor already has a role in the options.
    user_input = {
        CONF_LOCK: LOCK,
        CONF_PERSONS: [PERSON_A],
        CONF_ENTRY_SENSORS: [DOOR],
        CONF_PERIMETER_SENSORS: [WINDOW_A, MOTION],
    }
    result = await hass.config_entries.flow.async_configure(result["flow_id"], user_input)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "duplicate_sensor"}
    assert suggested(result)[CONF_PERIMETER_SENSORS] == [WINDOW_A, MOTION]

    user_input[CONF_PERIMETER_SENSORS] = [WINDOW_A]
    result = await hass.config_entries.flow.async_configure(result["flow_id"], user_input)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done()
    assert entry.options[CONF_PERSONS] == [PERSON_A]
    assert entry.options[CONF_PERIMETER_SENSORS] == [house.get(WINDOW_A, WINDOW_A)]
    # The rest stays, and the entry runs with the new settings.
    assert entry.options[CONF_STRICT_UNLOCK] is True
    assert entry.options[CONF_INTERIOR_SENSORS] == [house.get(MOTION, MOTION)]
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data is not before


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
    assert result["menu_options"] == [
        "general",
        "sensors",
        "modes",
        "confirm",
        "alarms",
        "push",
        "siren",
        "texts",
        "code",
    ]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": step}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == step
    return result


async def test_every_field_of_the_options_has_texts(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    """A field that is in no text file would have no label either."""
    detectors = {
        f"{kind}_sensors": [f"binary_sensor.test_{kind}"]
        for kind in ("carbon_monoxide", "gas", "heat")
    }
    entry = await setup_alarm(hass, make_options(house, **detectors))
    steps = json.loads(STRINGS.read_text())["options"]["step"]
    for step in steps["init"]["menu_options"]:
        form = await _open(hass, entry, step)
        texts = steps[step]
        fields = {str(field): value for field, value in form["data_schema"].schema.items()}
        sections = {key: value for key, value in fields.items() if isinstance(value, section)}
        assert set(texts.get("data", {})) == set(fields) - set(sections)
        assert set(texts.get("sections", {})) == set(sections)
        for key, value in sections.items():
            assert set(texts["sections"][key]["data"]) == {str(f) for f in value.schema.schema}
        hass.config_entries.options.async_abort(form["flow_id"])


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



async def test_options_home_window(hass: HomeAssistant, house: dict[str, str]) -> None:
    entry = await setup_alarm(hass, make_options(house))
    general = {
        CONF_LOCK: LOCK,
        CONF_PERSONS: [PERSON_A],
        CONF_HOME_EXIT_DELAY: 0,
        CONF_HOME_ENTRY_DELAY: 0,
        CONF_AWAY_EXIT_DELAY: 30,
        CONF_AWAY_ENTRY_DELAY: 30,
        CONF_STRICT_UNLOCK: False,
    }
    result = await _open(hass, entry, "general")
    for window, error in (
        ({CONF_HOME_WINDOW_START: "22:00"}, "home_window_incomplete"),
        ({CONF_HOME_WINDOW_END: "06:00"}, "home_window_incomplete"),
        ({CONF_HOME_WINDOW_START: "22:00", CONF_HOME_WINDOW_END: "22:00:00"}, "home_window_empty"),
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"], {**general, **window}
        )
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": error}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {**general, CONF_HOME_WINDOW_START: "22:00", CONF_HOME_WINDOW_END: "06:00:00"},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options[CONF_HOME_WINDOW_START] == "22:00:00"
    assert entry.options[CONF_HOME_WINDOW_END] == "06:00:00"
    assert entry.runtime_data.engine.config.home_window == (time(22), time(6))
    assert suggested(await _open(hass, entry, "general"))[CONF_HOME_WINDOW_START] == "22:00:00"

    # Both left empty: no window, as before.
    result = await _open(hass, entry, "general")
    result = await hass.config_entries.options.async_configure(result["flow_id"], general)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert CONF_HOME_WINDOW_START not in entry.options
    assert CONF_HOME_WINDOW_END not in entry.options
    assert entry.runtime_data.engine.config.home_window is None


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


async def test_options_modes(hass: HomeAssistant, house: dict[str, str]) -> None:
    entry = await setup_alarm(hass, make_options(house))
    result = await _open(hass, entry, "modes")
    # As it is without this step: motion only counts when nobody is at home.
    shown = suggested(result)
    assert shown == {
        "not_armed_home": [MOTION],
        "not_armed_night": [MOTION],
        "not_armed_away": [],
        "not_armed_vacation": [],
    }
    # Only intrusion sensors can be picked.
    selector = result["data_schema"].schema["not_armed_home"]
    assert selector.config["include_entities"] == [DOOR, WINDOW_A, WINDOW_B, MOTION]

    # Saved as shown: nothing differs from the roles, nothing is stored.
    result = await hass.config_entries.options.async_configure(result["flow_id"], shown)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options[CONF_SENSOR_MODES] == {}

    # The kitchen window does not count at home and at night, motion counts at night.
    result = await _open(hass, entry, "modes")
    picked = {
        "not_armed_home": [MOTION, WINDOW_B],
        "not_armed_night": [WINDOW_B],
        "not_armed_away": [],
        "not_armed_vacation": [],
    }
    result = await hass.config_entries.options.async_configure(result["flow_id"], picked)
    await hass.async_block_till_done()
    assert entry.options[CONF_SENSOR_MODES] == {
        house[WINDOW_B]: ["away", "vacation"],
        MOTION: ["night", "away", "vacation"],
    }
    config = entry.runtime_data.engine.config
    assert config.counts(house[WINDOW_B], Mode.HOME) is False
    assert config.counts(house[WINDOW_B], Mode.AWAY) is True
    assert config.counts(WINDOW_A, Mode.HOME) is True
    assert config.counts(MOTION, Mode.NIGHT) is True
    shown = suggested(await _open(hass, entry, "modes"))
    assert shown == {**picked, "not_armed_home": [WINDOW_B, MOTION]}


async def test_modes_follow_the_picked_sensors(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    modes = {house[WINDOW_B]: ["away", "vacation"], WINDOW_A: ["away"]}
    options = make_options(
        house, **{CONF_INTERIOR_SENSORS: [], CONF_SENSOR_MODES: modes}
    )
    entry = await setup_alarm(hass, options)
    # The kitchen window moves to another list and keeps its modes; the other
    # window is gone; motion is new and gets the modes of its role.
    result = await _open(hass, entry, "sensors")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {CONF_ENTRY_SENSORS: [DOOR, WINDOW_B], CONF_INTERIOR_SENSORS: [MOTION]},
    )
    await hass.async_block_till_done()
    assert entry.options[CONF_SENSOR_MODES] == {house[WINDOW_B]: ["away", "vacation"]}
    shown = suggested(await _open(hass, entry, "modes"))
    assert shown["not_armed_home"] == [WINDOW_B, MOTION]
    assert shown["not_armed_away"] == []

    # Reconfiguring forgets them the same way.
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": config_entries.SOURCE_RECONFIGURE, "entry_id": entry.entry_id},
    )
    await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_LOCK: LOCK, CONF_ENTRY_SENSORS: [DOOR]}
    )
    await hass.async_block_till_done()
    assert entry.options[CONF_SENSOR_MODES] == {}


GROUP_OFF = {"sensors": [], "count": 2, "window": 60}


async def test_options_confirm(hass: HomeAssistant, house: dict[str, str]) -> None:
    entry = await setup_alarm(hass, make_options(house))
    # Two contacts of one device.
    er.async_get(hass).async_update_entity(
        DOOR, device_id=er.async_get(hass).async_get(WINDOW_B).device_id
    )
    result = await _open(hass, entry, "confirm")
    group = result["data_schema"].schema["group_1"].schema.schema
    assert group["sensors"].config["include_entities"] == [DOOR, WINDOW_A, WINDOW_B, MOTION]
    for first, second, error in (
        ([WINDOW_A, MOTION], [MOTION, WINDOW_B], "confirm_duplicate"),
        ([WINDOW_A], [], "confirm_too_few"),
        ([DOOR, WINDOW_B], [], "confirm_too_few"),
    ):
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                "group_1": {"sensors": first, "count": 2, "window": 60},
                "group_2": {"sensors": second, "count": 2, "window": 60},
                "group_3": GROUP_OFF,
            },
        )
        assert result["type"] is FlowResultType.FORM
        assert result["errors"] == {"base": error}
        # What was picked is still there.
        shown = suggested_section(result, "group_1")
        assert shown["sensors"] == first

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "group_1": GROUP_OFF,
            "group_2": {"sensors": [WINDOW_B, MOTION], "count": 2.0, "window": 90.0},
            "group_3": GROUP_OFF,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options[CONF_CONFIRM_GROUPS] == [
        {"sensors": [house[WINDOW_B], MOTION], "count": 2, "window": 90}
    ]
    assert entry.runtime_data.engine.config.confirm_groups == (
        ConfirmGroup(frozenset({house[WINDOW_B], MOTION}), 2, timedelta(seconds=90)),
    )
    shown = suggested_section(await _open(hass, entry, "confirm"), "group_1")
    assert shown == {"sensors": [WINDOW_B, MOTION], "count": 2, "window": 90}


async def test_settings_of_a_removed_sensor_are_forgotten(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    changes = {
        CONF_OUTAGE_ALARM: [WINDOW_A, house[WINDOW_B]],
        CONF_CONFIRM_GROUPS: [
            {"sensors": [WINDOW_A, MOTION, house[WINDOW_B]], "count": 2, "window": 60},
            {"sensors": [WINDOW_A, house[DOOR]], "count": 2, "window": 60},
        ],
    }
    entry = await setup_alarm(hass, make_options(house, **changes))
    result = await _open(hass, entry, "sensors")
    await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_ENTRY_SENSORS: [DOOR],
            CONF_PERIMETER_SENSORS: [WINDOW_B],
            CONF_INTERIOR_SENSORS: [MOTION],
        },
    )
    await hass.async_block_till_done()
    assert entry.options[CONF_OUTAGE_ALARM] == [house[WINDOW_B]]
    # One group is left without a partner.
    assert entry.options[CONF_CONFIRM_GROUPS] == [
        {"sensors": [MOTION, house[WINDOW_B]], "count": 2, "window": 60}
    ]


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
            CONF_OUTAGE_ALARM: [WINDOW_B],
            CONF_TEST_MODE_DURATION: 0,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options[CONF_WATER_END] == "auto"
    assert entry.options[CONF_WATER_MAX_DURATION] == 30
    assert entry.options[CONF_SMOKE_END] == "button"
    assert entry.options[CONF_TEST_MODE_DURATION] == 0


async def test_options_push(
    hass: HomeAssistant, house: dict[str, str], phones: dict[str, TestPhone]
) -> None:
    entry = await setup_alarm(hass, make_options(house))
    a, b = phones["a"].device_id, phones["b"].device_id
    result = await _open(hass, entry, "push")
    assert suggested(result)[CONF_CONFIRMATION] is False

    # Only phones that get an alarm can acknowledge it.
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_INTRUSION_RECIPIENTS: [a],
            CONF_INTRUSION_ACKNOWLEDGERS: [b],
            CONF_CONFIRMATION: False,
            CONF_CONFIRMATION_TIMEOUT: 60,
        },
    )
    assert result["errors"] == {"base": "acknowledger_not_recipient"}

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_INTRUSION_RECIPIENTS: [a, b],
            CONF_INTRUSION_ACKNOWLEDGERS: [b],
            CONF_SMOKE_RECIPIENTS: [a, b],
            CONF_CONFIRMATION: True,
            CONF_CONFIRMATION_TIMEOUT: 90.0,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options[CONF_INTRUSION_RECIPIENTS] == [a, b]
    assert entry.options[CONF_INTRUSION_ACKNOWLEDGERS] == [b]
    assert entry.options[CONF_WATER_RECIPIENTS] == []
    assert entry.options[CONF_CONFIRMATION_TIMEOUT] == 90


async def test_options_siren(hass: HomeAssistant, house: dict[str, str]) -> None:
    hass.states.async_set(SIREN, "off", {"available_tones": TONES})
    hass.states.async_set("siren.test_named", "off", {"available_tones": {1: "Loud", 2: "Soft"}})
    hass.states.async_set(HOOK, "off")
    entry = await setup_alarm(hass, make_options(house, **{CONF_SIREN: SIREN}))
    result = await _open(hass, entry, "siren")
    shown = suggested(result)
    assert shown[CONF_SIREN] == SIREN
    assert shown[CONF_SMOKE_SIREN_DURATION] == 900
    tones = result["data_schema"].schema[CONF_SIREN_TONE].config["options"]
    assert [tone["value"] for tone in tones] == TONES

    fields = {
        CONF_INTRUSION_SIREN_DURATION: 120,
        CONF_WATER_SIREN_DURATION: 60,
        CONF_SMOKE_SIREN_DURATION: 600,
        CONF_WATER_SIREN: True,
        CONF_SMOKE_SIREN: False,
    }
    # A tone the newly picked siren does not know: shown again with its tones.
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_SIREN: "siren.test_named", CONF_SIREN_TONE: "tone_a", **fields}
    )
    assert result["errors"] == {CONF_SIREN_TONE: "unknown_tone"}
    tones = result["data_schema"].schema[CONF_SIREN_TONE].config["options"]
    assert tones == [{"value": "Loud", "label": "Loud"}, {"value": "Soft", "label": "Soft"}]

    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_SIREN: "siren.test_named",
            CONF_SIREN_TONE: "Soft",
            CONF_SIREN_VOLUME: 80,
            CONF_INTRUSION_SCRIPT: HOOK,
            **fields,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options[CONF_SIREN] == "siren.test_named"
    assert entry.options[CONF_SIREN_TONE] == "Soft"
    assert entry.options[CONF_SMOKE_SIREN] is False
    assert entry.options[CONF_INTRUSION_SCRIPT] == HOOK

    # Leaving fields empty removes them.
    result = await _open(hass, entry, "siren")
    result = await hass.config_entries.options.async_configure(result["flow_id"], fields)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    for key in (CONF_SIREN, CONF_SIREN_TONE, CONF_SIREN_VOLUME, CONF_INTRUSION_SCRIPT):
        assert key not in entry.options


async def test_options_siren_without_tones(hass: HomeAssistant, house: dict[str, str]) -> None:
    hass.states.async_set(SIREN, "off")
    entry = await setup_alarm(hass, make_options(house))
    result = await _open(hass, entry, "siren")
    assert result["data_schema"].schema[CONF_SIREN_TONE].config["options"] == []
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_SIREN: SIREN,
            CONF_SIREN_TONE: "anything",
            CONF_INTRUSION_SIREN_DURATION: 120,
            CONF_WATER_SIREN_DURATION: 60,
            CONF_SMOKE_SIREN_DURATION: 600,
            CONF_WATER_SIREN: True,
            CONF_SMOKE_SIREN: True,
        },
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_options_texts(hass: HomeAssistant, house: dict[str, str]) -> None:
    entry = await setup_alarm(hass, make_options(house, water_title="Leak: {room}"))
    result = await _open(hass, entry, "texts")
    assert result["description_placeholders"]["room"] == "{room}"
    shown = suggested(result)
    assert shown["water_title"] == "Leak: {room}"
    # Built-in texts are shown.
    assert shown["smoke_title"] == "🧯 SMOKE ALARM: {room}"

    texts = {**shown, "water_title": "  ", "smoke_message": "Smoke in {room}!"}
    result = await hass.config_entries.options.async_configure(result["flow_id"], texts)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    # Empty and unchanged texts follow the built-in ones.
    assert "water_title" not in entry.options
    assert "smoke_title" not in entry.options
    assert entry.options["smoke_message"] == "Smoke in {room}!"


async def test_options_code(hass: HomeAssistant, house: dict[str, str]) -> None:
    entry = await setup_alarm(hass, make_options(house))
    result = await _open(hass, entry, "code")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"code": "12", "remove_code": False}
    )
    assert result["errors"] == {"code": "code_too_short"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"code": "4711", "remove_code": False}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    stored = entry.options[CONF_CODE_HASH]
    # Only the hash is stored (the random salt may contain any digits).
    assert stored.startswith("pbkdf2_sha256$")
    assert "4711" not in entry.options.values()
    assert check_code("4711", stored)
    assert entry.options[CONF_CODE_FORMAT] == "number"

    # Nothing entered keeps it.
    result = await _open(hass, entry, "code")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"remove_code": False}
    )
    await hass.async_block_till_done()
    assert entry.options[CONF_CODE_HASH] == stored

    result = await _open(hass, entry, "code")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"code": "open sesame", "remove_code": False}
    )
    await hass.async_block_till_done()
    assert entry.options[CONF_CODE_FORMAT] == "text"

    result = await _open(hass, entry, "code")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"remove_code": True}
    )
    await hass.async_block_till_done()
    assert CONF_CODE_HASH not in entry.options
    assert CONF_CODE_FORMAT not in entry.options
