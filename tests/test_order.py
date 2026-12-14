"""What an alarm does, and in which order.

Scripts, automations and whoever listens to the events start at once and look at
the entities: those have to show the alarm by then. And nothing that fails or
reacts in the middle may keep the rest from working.
"""
from __future__ import annotations

import asyncio
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_mock_service

from custom_components.house_alarm.binary_sensor import AlarmActiveSensor
from custom_components.house_alarm.const import SCRIPTS
from custom_components.house_alarm.engine import MAIN, Kind, Mode
from custom_components.house_alarm.mqtt_link import MqttLink
from custom_components.house_alarm.push import Pusher
from homeassistant.core import Event, HomeAssistant, ServiceCall, callback
from homeassistant.setup import async_setup_component

from .conftest import (
    GATE,
    HOOK,
    SIREN,
    TestPhone,
    entity,
    later,
    make_options,
    make_partition,
    setup_alarm,
)

GARAGE = "garage_key"
# One made-up sensor for every kind that is always armed.
SENSORS = {
    kind: f"binary_sensor.test_{kind.value}_detector" for kind in Kind if kind is not Kind.INTRUSION
}
CASES = [pytest.param(kind, MAIN, id=kind.value) for kind in Kind]
CASES.append(pytest.param(Kind.INTRUSION, GARAGE, id="garage"))


async def _setup(hass: HomeAssistant, house: dict[str, str], **options: Any) -> MockConfigEntry:
    for sensor in SENSORS.values():
        hass.states.async_set(sensor, "off")
    return await setup_alarm(
        hass,
        make_options(house, **{f"{kind}_sensors": [s] for kind, s in SENSORS.items()}, **options),
        partitions=(make_partition(GARAGE, "Test Garage", [house[GATE]]),),
    )


def _raise_alarm(
    hass: HomeAssistant, entry: MockConfigEntry, kind: Kind, partition: str
) -> None:
    if kind is Kind.INTRUSION:
        entry.runtime_data.trigger(partition)
    else:
        hass.states.async_set(SENSORS[kind], "on")


def _shown(hass: HomeAssistant, kind: Kind, partition: str) -> tuple[Any, ...]:
    """Return what the entities show of an alarm."""
    owner = "alarm" if partition == MAIN else partition
    states = [
        hass.states.get(entity(hass, platform, key, who))
        for platform, key, who in (
            ("alarm_control_panel", "panel", owner),
            ("binary_sensor", f"{kind.value}_alarm", owner),
            ("binary_sensor", "alarm", "alarm"),
            ("event", "alarm", "alarm"),
        )
    ]
    assert all(states)
    panel, kind_sensor, any_alarm, event = states
    return (
        panel.attributes["alarms"],
        kind_sensor.state,
        any_alarm.state,
        event.attributes["event_type"],
    )


@pytest.mark.parametrize(("kind", "partition"), CASES)
@pytest.mark.parametrize("end", ["acknowledged", "ended"])
async def test_listeners_see_the_new_state(
    hass: HomeAssistant, house: dict[str, str], kind: Kind, partition: str, end: str
) -> None:
    entry = await _setup(hass, house, **{f"{k}_end": "auto" for k in SENSORS})
    seen: dict[str, tuple[Any, ...]] = {}

    @callback
    def look(event: Event) -> None:
        seen[event.event_type] = _shown(hass, kind, partition)

    for name in ("triggered", "acknowledged", "ended"):
        hass.bus.async_listen(f"house_alarm_{name}", look)

    _raise_alarm(hass, entry, kind, partition)
    await hass.async_block_till_done()
    assert seen == {"house_alarm_triggered": ([kind.value], "on", "on", kind.value)}
    if end == "acknowledged":
        entry.runtime_data.acknowledge(None, "Test")
    elif kind is Kind.INTRUSION:
        entry.runtime_data.disarm(partition)
    else:
        hass.states.async_set(SENSORS[kind], "off")
    await hass.async_block_till_done()
    assert seen[f"house_alarm_{end}"] == ([], "off", "off", end)


@pytest.mark.parametrize(("kind", "partition"), CASES)
async def test_a_script_that_loops_while_the_alarm_is_on(
    hass: HomeAssistant,
    house: dict[str, str],
    freezer: FrozenDateTimeFactory,
    kind: Kind,
    partition: str,
) -> None:
    """The loop of a real script is checked before anything else happens."""
    announced = async_mock_service(hass, "tts", "speak")
    entry = await _setup(hass, house, **{SCRIPTS[kind]: "script.announce"})
    sensor = entity(
        hass, "binary_sensor", f"{kind.value}_alarm", "alarm" if partition == MAIN else partition
    )
    sequence = [{"action": "tts.speak"}, {"delay": 30}]
    loop = {"while": [{"condition": "state", "entity_id": sensor, "state": "on"}]}
    assert await async_setup_component(
        hass,
        "script",
        {"script": {"announce": {"sequence": [{"repeat": {**loop, "sequence": sequence}}]}}},
    )

    async def settle() -> None:
        # async_block_till_done would wait for the script, and it for its delay.
        for _ in range(20):
            await asyncio.sleep(0)

    _raise_alarm(hass, entry, kind, partition)
    await settle()
    assert len(announced) == 1
    entry.runtime_data.acknowledge(None, None)
    await later(hass, freezer, 31)
    assert len(announced) == 1
    script = hass.states.get("script.announce")
    assert script is not None and script.state == "off"


@pytest.mark.broken_part
@pytest.mark.parametrize(
    "broken",
    [
        (AlarmActiveSensor, "async_write_ha_state"),
        (MqttLink, "async_update"),
        (Pusher, "_send_alarm"),
    ],
    ids=["entity", "mqtt", "push"],
)
async def test_one_broken_part_does_not_stop_the_alarm(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    siren: dict[str, list[ServiceCall]],
    caplog: pytest.LogCaptureFixture,
    broken: tuple[type, str],
) -> None:
    entry = await _setup(
        hass,
        house,
        siren=SIREN,
        smoke_script=HOOK,
        smoke_recipients=[phones["a"].device_id],
    )
    with patch.object(*broken, side_effect=RuntimeError("broken")):
        _raise_alarm(hass, entry, Kind.SMOKE, MAIN)
        await hass.async_block_till_done()
    assert "Part of House Alarm failed, the rest goes on" in caplog.text
    assert len(siren["turn_on"]) == len(siren["script"]) == 1
    assert len(phones["a"].calls) == (0 if broken[0] is Pusher else 1)
    panel = hass.states.get(entity(hass, "alarm_control_panel", "panel"))
    assert panel is not None and panel.attributes["alarms"] == ["smoke"]


async def test_disarming_in_the_middle_of_an_alarm(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    siren: dict[str, list[ServiceCall]],
) -> None:
    """Reacting to the panel comes before the siren is even on: it must not stay on."""
    entry = await _setup(
        hass, house, siren=SIREN, intrusion_recipients=[phones["a"].device_id]
    )
    alarm = entry.runtime_data
    alarm.arm(Mode.AWAY)
    panel = entity(hass, "alarm_control_panel", "panel")
    order: list[str] = []

    @callback
    def disarm(event: Event) -> None:
        if event.data["entity_id"] == panel:
            order.append(event.data["new_state"].state)
            if event.data["new_state"].state == "triggered":
                alarm.disarm()

    @callback
    def note(event: Event) -> None:
        order.append(event.event_type)

    hass.bus.async_listen("state_changed", disarm)
    for name in ("triggered", "ended"):
        hass.bus.async_listen(f"house_alarm_{name}", note)

    alarm.trigger()
    await hass.async_block_till_done()
    assert order == ["triggered", "house_alarm_triggered", "disarmed", "house_alarm_ended"]
    assert len(siren["turn_on"]) == 1
    # The last word is "off", and the push is gone.
    assert len(siren["turn_off"]) == 1
    assert phones["a"].calls[-1].data["title"] == "✅ Alarm over"
