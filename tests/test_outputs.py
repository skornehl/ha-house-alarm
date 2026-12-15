"""Siren, hook scripts and bus events."""
from __future__ import annotations

import asyncio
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
from pytest_homeassistant_custom_component.common import (
    async_capture_events,
    async_mock_service,
)

from .conftest import (
    DOOR,
    IN_HOUSE,
    HOOK,
    LOCK,
    MOTION,
    PERSON_A,
    SIREN,
    SMOKE,
    WATER,
    WINDOW_A,
    WINDOW_B,
    arm_away,
    entity,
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
        "repeated": False,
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


class _Siren:
    """A siren without its own duration whose state follows the calls that work."""

    def __init__(self, hass: HomeAssistant, failures: int = 0) -> None:
        self.hass = hass
        self.calls: list[str] = []
        self.failures = failures
        hass.states.async_set(SIREN, "off", NO_DURATION)
        hass.services.async_register("siren", "turn_on", self.turn_on)
        hass.services.async_register("siren", "turn_off", self.turn_off)

    async def turn_on(self, call: ServiceCall) -> None:
        self.calls.append("on")
        self.hass.states.async_set(SIREN, "on", NO_DURATION)

    async def turn_off(self, call: ServiceCall) -> None:
        self.calls.append("off")
        state = self.hass.states.get(SIREN)
        if state is not None and state.state == "unavailable":
            # Home Assistant skips an entity that is not available.
            return
        if self.failures:
            self.failures -= 1
            raise HomeAssistantError("no answer")
        self.hass.states.async_set(SIREN, "off", NO_DURATION)


async def test_turning_the_siren_off_is_tried_until_it_is_off(
    hass: HomeAssistant,
    house: dict[str, str],
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Without a duration of its own nothing else turns it off."""
    siren = _Siren(hass, failures=2)
    entry = await setup_alarm(hass, _options(house))
    entry.runtime_data.trigger()
    await hass.async_block_till_done()
    await later(hass, freezer, 181)
    assert siren.calls == ["on", "off"]
    # Another attribute: no extra try, the pause goes on.
    hass.states.async_set(SIREN, "on", {**NO_DURATION, "volume": 1})
    await hass.async_block_till_done()
    assert siren.calls == ["on", "off"]
    await later(hass, freezer, 10)
    assert siren.calls == ["on", "off", "off"]
    await later(hass, freezer, 30)
    assert siren.calls == ["on", "off", "off", "off"]
    state = hass.states.get(SIREN)
    assert state is not None and state.state == "off"
    # Off: nothing more, also when somebody turns it on by hand later.
    hass.states.async_set(SIREN, "on", NO_DURATION)
    await later(hass, freezer, 3600)
    assert siren.calls.count("off") == 3
    assert "is still on, trying again" in caplog.text


async def test_a_siren_that_was_away_is_turned_off_when_it_is_back(
    hass: HomeAssistant, house: dict[str, str], freezer: FrozenDateTimeFactory
) -> None:
    siren = _Siren(hass)
    entry = await setup_alarm(hass, _options(house))
    entry.runtime_data.trigger()
    await hass.async_block_till_done()
    hass.states.async_set(SIREN, "unavailable", NO_DURATION)
    entry.runtime_data.acknowledge(None, None)
    await hass.async_block_till_done()
    await later(hass, freezer, 3600)
    assert siren.calls == ["on", "off"]
    # Back, and still sounding.
    hass.states.async_set(SIREN, "on", NO_DURATION)
    await hass.async_block_till_done()
    assert siren.calls == ["on", "off", "off"]
    state = hass.states.get(SIREN)
    assert state is not None and state.state == "off"


async def test_the_siren_is_turned_off_after_a_restart_too(
    hass: HomeAssistant, house: dict[str, str], freezer: FrozenDateTimeFactory
) -> None:
    siren = _Siren(hass, failures=1)
    entry = await setup_alarm(hass, _options(house))
    entry.runtime_data.trigger()
    await hass.async_block_till_done()
    entry.runtime_data.acknowledge(None, None)
    await hass.async_block_till_done()
    assert siren.calls == ["on", "off"]
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert siren.calls == ["on", "off", "off"]
    state = hass.states.get(SIREN)
    assert state is not None and state.state == "off"
    # Nothing owed any more.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert siren.calls.count("off") == 2


async def test_no_second_try_with_the_tone_after_alarm_off(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    """The first try without the tone came back after "Alarm off": not again."""
    hass.states.async_set(SIREN, "off", {"supported_features": 1 | 2 | 4, "available_tones": ["tone_b"]})
    order: list[str] = []
    gate = asyncio.Event()

    async def turn_on(call: ServiceCall) -> None:
        if "tone" in call.data:
            order.append("on with tone")
            await gate.wait()
            raise HomeAssistantError("timeout")
        order.append("on without tone")

    async def turn_off(call: ServiceCall) -> None:
        order.append("off")

    hass.services.async_register("siren", "turn_on", turn_on)
    hass.services.async_register("siren", "turn_off", turn_off)
    entry = await setup_alarm(hass, _options(house))
    entry.runtime_data.trigger()
    for _ in range(5):
        await asyncio.sleep(0)
    entry.runtime_data.acknowledge(None, None)
    for _ in range(5):
        await asyncio.sleep(0)
    gate.set()
    await hass.async_block_till_done()
    assert order == ["on with tone", "off"]


async def test_a_new_alarm_cancels_a_try_to_turn_the_siren_off(
    hass: HomeAssistant, house: dict[str, str], freezer: FrozenDateTimeFactory
) -> None:
    """The try that was due would turn off the siren of the new alarm."""
    siren = _Siren(hass, failures=1)
    entry = await setup_alarm(hass, _options(house))
    entry.runtime_data.trigger()
    await hass.async_block_till_done()
    entry.runtime_data.acknowledge(None, None)
    await hass.async_block_till_done()
    assert siren.calls == ["on", "off"]
    await later(hass, freezer, 3)
    await set_state(hass, WATER, "on")
    assert siren.calls == ["on", "off", "on"]
    await later(hass, freezer, 15)
    assert siren.calls == ["on", "off", "on"]
    state = hass.states.get(SIREN)
    assert state is not None and state.state == "on"


async def test_a_new_alarm_while_the_siren_is_away(
    hass: HomeAssistant, house: dict[str, str], freezer: FrozenDateTimeFactory
) -> None:
    """When it is back, it is not turned off: the new alarm needs it."""
    siren = _Siren(hass)
    entry = await setup_alarm(hass, _options(house))
    entry.runtime_data.trigger()
    await hass.async_block_till_done()
    hass.states.async_set(SIREN, "unavailable", NO_DURATION)
    entry.runtime_data.acknowledge(None, None)
    await hass.async_block_till_done()
    await set_state(hass, WATER, "on")
    hass.states.async_set(SIREN, "on", NO_DURATION)
    await hass.async_block_till_done()
    assert siren.calls.count("off") == 1
    await later(hass, freezer, 60)
    assert siren.calls.count("off") == 1


async def test_a_siren_that_never_says_off_does_not_fill_the_log(
    hass: HomeAssistant,
    house: dict[str, str],
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """It is tried again for good, but warned about only now and then."""
    siren = _Siren(hass, failures=10**6)
    entry = await setup_alarm(hass, _options(house))
    entry.runtime_data.trigger()
    await hass.async_block_till_done()
    entry.runtime_data.acknowledge(None, None)
    await hass.async_block_till_done()
    for _ in range(2 * 3600 // 300 + 3):
        await later(hass, freezer, 300)
    warnings = [r for r in caplog.records if "is still on, trying again" in r.getMessage()]
    assert siren.calls.count("off") > 20
    # The first ones, then one an hour.
    levels = [r.levelname for r in warnings]
    assert levels.count("WARNING") == 4 + 2
    assert levels.count("DEBUG") > 10


async def test_a_new_alarm_while_turning_the_siren_off(
    hass: HomeAssistant, house: dict[str, str], freezer: FrozenDateTimeFactory
) -> None:
    """The answer of the slow call does not plan another try."""
    siren = _Siren(hass)
    gate = asyncio.Event()
    calls: list[str] = []

    async def slow_off(call: ServiceCall) -> None:
        calls.append("off")
        await gate.wait()

    hass.services.async_register("siren", "turn_off", slow_off)
    entry = await setup_alarm(hass, _options(house))
    entry.runtime_data.trigger()
    await hass.async_block_till_done()
    entry.runtime_data.acknowledge(None, None)
    for _ in range(5):
        await asyncio.sleep(0)
    hass.states.async_set(WATER, "on")
    for _ in range(5):
        await asyncio.sleep(0)
    gate.set()
    await hass.async_block_till_done()
    await later(hass, freezer, 60)
    assert calls == ["off"]
    assert siren.calls == ["on", "on"]


async def test_another_window_after_the_siren_time_starts_everything_again(
    hass: HomeAssistant, house: dict[str, str], freezer: FrozenDateTimeFactory
) -> None:
    siren = _Siren(hass)
    script = async_mock_service(hass, "script", "turn_on")
    hass.states.async_set(HOOK, "off")
    entry = await setup_alarm(hass, _options(house))
    events = async_capture_events(hass, EVENT_TRIGGERED)
    await arm_away(hass, freezer)
    await set_state(hass, WINDOW_B, "on")
    await later(hass, freezer, 100)
    # Within the siren time: only the push.
    await set_state(hass, DOOR, "on")
    assert (siren.calls, len(script), len(events)) == (["on"], 1, 1)
    await later(hass, freezer, 81)
    assert siren.calls == ["on", "off"]

    await later(hass, freezer, 4 * 3600)
    await set_state(hass, WINDOW_A, "on")
    assert siren.calls == ["on", "off", "on"]
    assert len(script) == 2
    first, again = (event.data for event in events)
    assert (first["repeated"], again["repeated"]) == (False, True)
    assert again["incident"] == first["incident"]
    assert again["started"] == first["started"]
    # What detected now, and everything in the alarm.
    assert again["entity_id"] == WINDOW_A
    assert again["sensors"] == [WINDOW_B, DOOR, WINDOW_A]
    assert script[1].data["variables"] == again
    event = hass.states.get(entity(hass, "event", "alarm"))
    assert event is not None
    assert (event.attributes["event_type"], event.attributes["repeated"]) == ("intrusion", True)

    # The new time survives a reload.
    await later(hass, freezer, 60)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await later(hass, freezer, 119)
    assert siren.calls == ["on", "off", "on"]
    await later(hass, freezer, 2)
    assert siren.calls == ["on", "off", "on", "off"]
    # The same window again: only the push.
    await set_state(hass, WINDOW_A, "off")
    await set_state(hass, WINDOW_A, "on")
    assert siren.calls == ["on", "off", "on", "off"]
    entry.runtime_data.acknowledge(None, None)
    await hass.async_block_till_done()
    assert entry.runtime_data.house.incidents == {}


async def test_alarm_off_ends_the_siren_that_started_again(
    hass: HomeAssistant, house: dict[str, str], freezer: FrozenDateTimeFactory
) -> None:
    siren = _Siren(hass)
    entry = await setup_alarm(hass, _options(house))
    await arm_away(hass, freezer)
    await set_state(hass, WINDOW_B, "on")
    await later(hass, freezer, 1000)
    await set_state(hass, WINDOW_A, "on")
    assert siren.calls == ["on", "off", "on"]
    entry.runtime_data.acknowledge(None, None)
    await hass.async_block_till_done()
    assert siren.calls == ["on", "off", "on", "off"]


async def test_starting_again_cancels_a_try_to_turn_the_siren_off(
    hass: HomeAssistant, house: dict[str, str], freezer: FrozenDateTimeFactory
) -> None:
    """The siren did not take "off" when its time was over; then a new window."""
    siren = _Siren(hass, failures=1)
    await setup_alarm(hass, _options(house))
    await arm_away(hass, freezer)
    await set_state(hass, WINDOW_B, "on")
    await later(hass, freezer, 181)
    assert siren.calls == ["on", "off"]
    await later(hass, freezer, 3)
    await set_state(hass, WINDOW_A, "on")
    assert siren.calls == ["on", "off", "on"]
    await later(hass, freezer, 60)
    state = hass.states.get(SIREN)
    assert state is not None and state.state == "on"
    await later(hass, freezer, 121)
    assert siren.calls == ["on", "off", "on", "off"]


async def test_no_siren_again_at_home_but_script_and_event(
    hass: HomeAssistant, house: dict[str, str], freezer: FrozenDateTimeFactory
) -> None:
    siren = _Siren(hass)
    script = async_mock_service(hass, "script", "turn_on")
    hass.states.async_set(HOOK, "off")
    await set_state(hass, PERSON_A, "home")
    await setup_alarm(hass, _options(house))
    events = async_capture_events(hass, EVENT_TRIGGERED)
    await set_state(hass, LOCK, "locked")
    await set_state(hass, WINDOW_B, "on")
    await later(hass, freezer, 181)
    await set_state(hass, WINDOW_A, "on")
    assert siren.calls == []
    assert (len(script), [event.data["repeated"] for event in events]) == (2, [False, True])


async def test_after_test_mode_a_new_alarm_is_no_repeat(
    hass: HomeAssistant, house: dict[str, str], freezer: FrozenDateTimeFactory
) -> None:
    siren = _Siren(hass)
    entry = await setup_alarm(hass, _options(house))
    events = async_capture_events(hass, EVENT_TRIGGERED)
    entry.runtime_data.set_test_mode(True)
    await arm_away(hass, freezer)
    await set_state(hass, WINDOW_B, "on")
    await later(hass, freezer, 1000)
    await set_state(hass, WINDOW_A, "on")
    assert len(events) == 1
    entry.runtime_data.set_test_mode(False)
    await set_state(hass, WINDOW_A, "off")
    await set_state(hass, WINDOW_A, "on")
    assert [(e.data["test"], e.data["repeated"]) for e in events] == [(True, False), (False, False)]
    assert siren.calls == ["on"]


@pytest.mark.parametrize("opened", ["while down", "afterwards"])
async def test_another_window_after_a_restart(
    hass: HomeAssistant, house: dict[str, str], freezer: FrozenDateTimeFactory, opened: str
) -> None:
    """The second detection comes after Home Assistant was restarted, or meanwhile."""
    siren = _Siren(hass)
    entry = await setup_alarm(hass, _options(house))
    events = async_capture_events(hass, EVENT_TRIGGERED)
    await arm_away(hass, freezer)
    await set_state(hass, WINDOW_B, "on")
    await later(hass, freezer, 1000)
    assert await hass.config_entries.async_unload(entry.entry_id)
    if opened == "while down":
        hass.states.async_set(WINDOW_A, "on")
    freezer.tick(60)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    if opened == "afterwards":
        assert siren.calls == ["on", "off"]
        await set_state(hass, WINDOW_A, "on")
    assert siren.calls == ["on", "off", "on"]
    assert [event.data["repeated"] for event in events] == [False, True]


@pytest.mark.parametrize(
    ("steps", "repeated"),
    [
        ([(LOCK, "unlocked"), (DOOR, "on"), (MOTION, "on")], False),
        ([(DOOR, "on"), (LOCK, "unlocked"), (MOTION, "on")], False),
        ([(DOOR, "on"), (MOTION, "on"), (PERSON_A, "home")], False),
        ([(PERSON_A, "home"), (DOOR, "on"), (LOCK, "unlocked")], False),
        ([(DOOR, "on"), (MOTION, "on")], True),
    ],
    ids=["unlock first", "door first", "phone in time", "phone first", "nobody"],
)
async def test_the_front_door_during_an_alarm_nobody_acknowledged(
    hass: HomeAssistant,
    house: dict[str, str],
    freezer: FrozenDateTimeFactory,
    steps: list[tuple[str, str]],
    repeated: bool,
) -> None:
    """Whoever comes home has the entry delay; a burglar starts everything again after it."""
    siren = _Siren(hass)
    script = async_mock_service(hass, "script", "turn_on")
    hass.states.async_set(HOOK, "off")
    await setup_alarm(hass, _options(house))
    events = async_capture_events(hass, EVENT_TRIGGERED)
    await arm_away(hass, freezer)
    await set_state(hass, WINDOW_B, "on")
    await later(hass, freezer, 8 * 3600)
    for entity_id, state in steps:
        await set_state(hass, entity_id, state)
        await later(hass, freezer, 5)
    assert (siren.calls, len(script), len(events)) == (["on", "off"], 1, 1)
    await later(hass, freezer, 30)
    if not repeated:
        assert (siren.calls, len(script), len(events)) == (["on", "off"], 1, 1)
        return
    assert (siren.calls, len(script), len(events)) == (["on", "off", "on"], 2, 2)
    data = events[1].data
    assert (data["repeated"], data["entity_id"]) == (True, DOOR)
    assert data["sensors"] == [WINDOW_B, DOOR, MOTION]


@pytest.mark.parametrize("down", ["reload", "unlocked meanwhile", "too long"])
async def test_the_front_door_waits_over_a_restart(
    hass: HomeAssistant, house: dict[str, str], freezer: FrozenDateTimeFactory, down: str
) -> None:
    siren = _Siren(hass)
    entry = await setup_alarm(hass, _options(house))
    await arm_away(hass, freezer)
    await set_state(hass, WINDOW_B, "on")
    await later(hass, freezer, 8 * 3600)
    await set_state(hass, DOOR, "on")
    assert await hass.config_entries.async_unload(entry.entry_id)
    if down == "unlocked meanwhile":
        hass.states.async_set(LOCK, "unlocked")
    freezer.tick(5 if down == "reload" else 600)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert siren.calls == ["on", "off", "on"][: 3 if down == "too long" else 2]
    await later(hass, freezer, 26)
    assert siren.calls == ["on", "off", "on"][: 2 if down == "unlocked meanwhile" else 3]
