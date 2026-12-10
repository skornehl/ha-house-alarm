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
    HOOK,
    LOCK,
    SIREN,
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
        "people": [],
        "started": incident.started.isoformat(),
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
    assert open_sensors[0].data == {"open": [WINDOW_A], "unavailable": []}
    await set_state(hass, LOCK, "jammed")
    assert faults[0].data == {"entity_id": LOCK, "reason": "jammed"}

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
