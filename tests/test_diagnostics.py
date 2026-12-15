"""Diagnostics: settings and state, nothing secret or personal."""
from __future__ import annotations

import json

from freezegun.api import FrozenDateTimeFactory

from custom_components.house_alarm.code import hash_code
from custom_components.house_alarm.const import (
    CONF_CODE_HASH,
    CONF_INTRUSION_RECIPIENTS,
)
from custom_components.house_alarm.diagnostics import async_get_config_entry_diagnostics
from homeassistant.core import HomeAssistant

from .conftest import (
    DOOR,
    LOCK,
    MOTION,
    SSID,
    WINDOW_A,
    WINDOW_B,
    TestPhone,
    arm_away,
    later,
    make_options,
    set_state,
    setup_alarm,
)


async def test_diagnostics(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    code = hash_code("4711")
    entry = await setup_alarm(
        hass,
        make_options(
            house,
            **{
                CONF_CODE_HASH: code,
                CONF_INTRUSION_RECIPIENTS: [phones["a"].device_id],
                "water_title": "Water at Person A's",
            },
        ),
    )
    await set_state(hass, WINDOW_A, "on")
    await arm_away(hass, freezer)
    await set_state(hass, DOOR, "on")
    await set_state(hass, MOTION, "unavailable")
    await set_state(hass, WINDOW_B, "on")

    result = await async_get_config_entry_diagnostics(hass, entry)
    options = result["entry"]["options"]
    assert options["persons"] == 2
    assert options["intrusion_recipients"] == 1
    assert options["home_ssids"] == "**REDACTED**"
    assert options["code_hash"] == "**REDACTED**"
    assert options["water_title"] == "**REDACTED**"
    assert options["lock"] == house[LOCK]

    state = result["state"]
    assert state["status"] == "triggered"
    assert state["bypassed"] == [WINDOW_A]
    assert state["sensors"][DOOR] == "open"
    [incident] = state["incidents"]
    assert "token" not in incident
    assert incident["sensors"] == [DOOR, WINDOW_B]
    assert state["last"] == incident
    assert f"fault:{MOTION}" in state["deadlines"]
    assert result["people_home"] == 0

    dumped = json.dumps(result)
    for secret in (
        code,
        SSID,
        "Person A",
        phones["a"].device_id,
        *(i.token for i in entry.runtime_data.engine.incidents.values()),
    ):
        assert secret not in dumped


async def test_diagnostics_while_pending(
    hass: HomeAssistant, house: dict[str, str], freezer: FrozenDateTimeFactory
) -> None:
    entry = await setup_alarm(hass, make_options(house))
    await arm_away(hass, freezer)
    await set_state(hass, DOOR, "on")
    result = await async_get_config_entry_diagnostics(hass, entry)
    assert result["state"]["pending_sensor"] == DOOR
    assert result["state"]["last"] is None


async def test_diagnostics_while_the_front_door_waits(
    hass: HomeAssistant, house: dict[str, str], freezer: FrozenDateTimeFactory
) -> None:
    entry = await setup_alarm(hass, make_options(house))
    await arm_away(hass, freezer)
    await set_state(hass, WINDOW_B, "on")
    await later(hass, freezer, 1000)
    await set_state(hass, DOOR, "on")
    state = (await async_get_config_entry_diagnostics(hass, entry))["state"]
    assert state["again_by"] == DOOR
    assert "again" in state["deadlines"]
    await set_state(hass, LOCK, "unlocked")
    state = (await async_get_config_entry_diagnostics(hass, entry))["state"]
    assert "again_by" not in state
    assert state["incidents"][0]["released"] == [DOOR]


async def test_missing_people_are_counted_not_named(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    entry = await setup_alarm(
        hass,
        make_options(
            house,
            persons=["person.test_missing"],
            presence_sources=["device_tracker.test_missing_phone"],
            water_sensors=["binary_sensor.test_missing_water"],
        ),
    )
    result = await async_get_config_entry_diagnostics(hass, entry)
    assert result["missing"] == ["binary_sensor.test_missing_water"]
    assert result["missing_presence"] == 2
    dumped = json.dumps(result)
    assert "test_missing_phone" not in dumped and "person.test_missing" not in dumped

