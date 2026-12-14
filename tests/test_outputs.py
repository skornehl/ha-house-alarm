"""Siren, hook scripts and bus events."""
from __future__ import annotations

from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.house_alarm.const import (
    CONF_INTRUSION_SCRIPT,
    CONF_SIREN,
    CONF_SIREN_TONE,
    CONF_SIREN_VOLUME,
    CONF_WATER_SIREN,
    EVENT_ENDED,
    EVENT_FAULT,
    EVENT_OPEN_SENSORS,
    EVENT_TRIGGERED,
)
from custom_components.house_alarm.engine import Kind, Mode
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import async_capture_events

from .conftest import (
    IN_HOUSE,
    HOOK,
    LOCK,
    SIREN,
    SMOKE,
    WATER,
    WINDOW_A,
    WINDOW_B,
    arm_away,
    later,
    make_options,
    set_state,
    setup_alarm,
)


def _options(house: dict[str, str], **changes: Any) -> dict[str, Any]:
    return make_options(
        house,
        **{
            CONF_SIREN: SIREN,
            CONF_SIREN_TONE: "tone_b",
            CONF_INTRUSION_SCRIPT: HOOK,
            **changes,
        },
    )


async def test_siren_and_hook(
    hass: HomeAssistant,
    house: dict[str, str],
    siren: dict[str, list[ServiceCall]],
    freezer: FrozenDateTimeFactory,
) -> None:
    entry = await setup_alarm(hass, _options(house))
    triggered = async_capture_events(hass, EVENT_TRIGGERED)
    await arm_away(hass, freezer)
    await set_state(hass, WINDOW_B, "on")
    assert siren["turn_on"][0].data == {"entity_id": SIREN, "tone": "tone_b", "duration": 180}
    incident = next(iter(entry.runtime_data.engine.incidents.values()))
    data = {
        "incident": incident.id,
        "kind": "intrusion",
        "mode": "away",
        "test": False,
        "manual": False,
        "entity_id": WINDOW_B,
        "sensor": "Kitchen window",
        "room": "Kitchen",
        "sensors": [WINDOW_B],
        "unavailable": [],
        "people": [],
        "started": incident.started.isoformat(),
        **IN_HOUSE,
    }
    assert triggered[0].data == data
    assert siren["script"][0].data == {"entity_id": HOOK, "variables": data}

    entry.runtime_data.acknowledge(None, "Person A")
    await hass.async_block_till_done()
    assert siren["turn_off"][0].data == {"entity_id": SIREN}


async def test_siren_per_mode_and_kind(
    hass: HomeAssistant,
    house: dict[str, str],
    siren: dict[str, list[ServiceCall]],
) -> None:
    entry = await setup_alarm(hass, _options(house, **{CONF_WATER_SIREN: False}))
    alarm = entry.runtime_data
    # Home mode is silent unless its switch is on; water is set to silent.
    alarm.arm(Mode.HOME)
    alarm.trigger()
    await set_state(hass, WATER, "on")
    assert siren["turn_on"] == []
    # A test alarm with siren runs for 15 seconds.
    alarm.test_alarm(Kind.SMOKE, None, True)
    await hass.async_block_till_done()
    assert siren["turn_on"][0].data["duration"] == 15
    # Only break-in alarms have a hook here.
    assert [call.data["variables"]["kind"] for call in siren["script"]] == ["intrusion"]


async def test_siren_without_duration_or_tones(
    hass: HomeAssistant,
    house: dict[str, str],
    siren: dict[str, list[ServiceCall]],
    freezer: FrozenDateTimeFactory,
) -> None:
    # TURN_ON | TURN_OFF | VOLUME_SET
    hass.states.async_set(SIREN, "off", {"supported_features": 1 | 2 | 8})
    entry = await setup_alarm(hass, _options(house, **{CONF_SIREN_VOLUME: 40}))
    entry.runtime_data.trigger()
    await hass.async_block_till_done()
    assert siren["turn_on"][0].data == {"entity_id": SIREN, "volume_level": 0.4}
    # Turned off after the duration by the integration.
    await later(hass, freezer, 179)
    assert siren["turn_off"] == []
    await later(hass, freezer, 2)
    assert siren["turn_off"][0].data == {"entity_id": SIREN}


# TURN_ON | TURN_OFF: the integration turns it off after the duration.
NO_DURATION = {"supported_features": 1 | 2}


async def test_siren_timer_survives_a_reload(
    hass: HomeAssistant,
    house: dict[str, str],
    siren: dict[str, list[ServiceCall]],
    freezer: FrozenDateTimeFactory,
) -> None:
    hass.states.async_set(SIREN, "off", NO_DURATION)
    entry = await setup_alarm(hass, _options(house))
    entry.runtime_data.trigger()
    await hass.async_block_till_done()
    await later(hass, freezer, 60)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await later(hass, freezer, 119)
    assert siren["turn_off"] == []
    await later(hass, freezer, 2)
    assert siren["turn_off"][0].data == {"entity_id": SIREN}
    assert len(siren["turn_on"]) == 1


@pytest.mark.parametrize(("state", "turned_off"), [("on", 1), ("off", 0)])
async def test_siren_time_over_during_a_restart(
    hass: HomeAssistant,
    house: dict[str, str],
    siren: dict[str, list[ServiceCall]],
    freezer: FrozenDateTimeFactory,
    state: str,
    turned_off: int,
) -> None:
    hass.states.async_set(SIREN, "off", NO_DURATION)
    entry = await setup_alarm(hass, _options(house))
    entry.runtime_data.trigger()
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(entry.entry_id)
    freezer.tick(200)
    hass.states.async_set(SIREN, state, NO_DURATION)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert len(siren["turn_off"]) == turned_off


async def test_test_alarm_keeps_the_siren_of_a_real_one(
    hass: HomeAssistant,
    house: dict[str, str],
    siren: dict[str, list[ServiceCall]],
    freezer: FrozenDateTimeFactory,
) -> None:
    hass.states.async_set(SIREN, "off", NO_DURATION)
    entry = await setup_alarm(hass, _options(house))
    alarm = entry.runtime_data
    alarm.trigger()
    await hass.async_block_till_done()
    await later(hass, freezer, 10)
    alarm.test_alarm(Kind.SMOKE, None, True)
    await hass.async_block_till_done()
    assert len(siren["turn_on"]) == 1
    # Not cut to the 15 s of the test alarm.
    await later(hass, freezer, 160)
    assert siren["turn_off"] == []
    test = next(incident for incident in alarm.engine.incidents.values() if incident.test)
    alarm.acknowledge(test.id, "Person A")
    await hass.async_block_till_done()
    assert siren["turn_off"] == []
    await later(hass, freezer, 11)
    assert len(siren["turn_off"]) == 1


async def test_acknowledging_the_real_alarm_silences_a_test_alarm(
    hass: HomeAssistant,
    house: dict[str, str],
    siren: dict[str, list[ServiceCall]],
) -> None:
    entry = await setup_alarm(hass, _options(house))
    alarm = entry.runtime_data
    alarm.trigger()
    alarm.test_alarm(Kind.SMOKE, None, True)
    await hass.async_block_till_done()
    real = next(incident for incident in alarm.engine.incidents.values() if not incident.test)
    alarm.acknowledge(real.id, "Person A")
    await hass.async_block_till_done()
    assert len(siren["turn_off"]) == 1


async def test_siren_runs_until_the_last_alarm_is_over(
    hass: HomeAssistant,
    house: dict[str, str],
    siren: dict[str, list[ServiceCall]],
    freezer: FrozenDateTimeFactory,
) -> None:
    entry = await setup_alarm(hass, _options(house))
    alarm = entry.runtime_data
    await set_state(hass, SMOKE, "on")
    await later(hass, freezer, 60)
    alarm.trigger()
    await hass.async_block_till_done()
    # Smoke has 900 s, break-in 180 s: the second call keeps the smoke time.
    assert [call.data["duration"] for call in siren["turn_on"]] == [900, 840]
    # Acknowledging smoke leaves the break-in time: the integration ends it then.
    smoke = next(i for i in alarm.engine.incidents.values() if i.kind is Kind.SMOKE)
    alarm.acknowledge(smoke.id, "Person A")
    await hass.async_block_till_done()
    assert siren["turn_off"] == []
    await later(hass, freezer, 180)
    assert len(siren["turn_off"]) == 1


async def test_no_siren(
    hass: HomeAssistant,
    house: dict[str, str],
    siren: dict[str, list[ServiceCall]],
) -> None:
    entry = await setup_alarm(hass, make_options(house))
    entry.runtime_data.trigger()
    entry.runtime_data.disarm()
    await hass.async_block_till_done()
    assert siren["turn_on"] == siren["turn_off"] == siren["script"] == []
    # A siren that is gone: nothing to turn on.
    hass.states.async_remove(SIREN)
    await hass.config_entries.async_unload(entry.entry_id)
    entry2 = await setup_alarm(hass, _options(house, **{CONF_SIREN_TONE: None}), "second")
    entry2.runtime_data.trigger()
    await hass.async_block_till_done()
    assert siren["turn_on"][0].data == {"entity_id": SIREN}


async def test_failing_siren_is_logged(
    hass: HomeAssistant,
    house: dict[str, str],
    siren: dict[str, list[ServiceCall]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    async def fail(call: ServiceCall) -> None:
        raise HomeAssistantError("siren offline")

    hass.services.async_register("siren", "turn_on", fail)
    entry = await setup_alarm(hass, _options(house))
    entry.runtime_data.trigger()
    await hass.async_block_till_done()
    assert "siren.turn_on for siren.test_siren failed: siren offline" in caplog.text


async def test_bus_events(
    hass: HomeAssistant,
    house: dict[str, str],
    freezer: FrozenDateTimeFactory,
) -> None:
    entry = await setup_alarm(hass, make_options(house))
    ended = async_capture_events(hass, EVENT_ENDED)
    open_sensors = async_capture_events(hass, EVENT_OPEN_SENSORS)
    faults = async_capture_events(hass, EVENT_FAULT)

    await set_state(hass, WINDOW_A, "on")
    await set_state(hass, LOCK, "locked")
    assert open_sensors[0].data == {"open": [WINDOW_A], "unavailable": [], **IN_HOUSE}
    await set_state(hass, LOCK, "jammed")
    assert faults[0].data == {"entity_id": LOCK, "reason": "jammed", **IN_HOUSE}

    entry.runtime_data.trigger()
    entry.runtime_data.disarm()
    await hass.async_block_till_done()
    assert ended[0].data["reason"] == "disarmed"
    assert ended[0].data["kind"] == "intrusion"
    assert ended[0].data["still_active"] == []


async def test_siren_without_the_tone(
    hass: HomeAssistant,
    house: dict[str, str],
    siren: dict[str, list[ServiceCall]],
    caplog: pytest.LogCaptureFixture,
) -> None:
    calls: list[ServiceCall] = []

    async def picky(call: ServiceCall) -> None:
        calls.append(call)
        if "tone" in call.data:
            raise ValueError("Invalid tone specified")

    hass.services.async_register("siren", "turn_on", picky)
    entry = await setup_alarm(hass, _options(house))
    entry.runtime_data.trigger()
    await hass.async_block_till_done()
    assert [dict(call.data) for call in calls] == [
        {"entity_id": SIREN, "tone": "tone_b", "duration": 180},
        {"entity_id": SIREN, "duration": 180},
    ]
    assert "did not take tone tone_b" in caplog.text
