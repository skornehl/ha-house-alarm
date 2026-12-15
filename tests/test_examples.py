"""The examples in the README do what they promise, in both languages."""
from __future__ import annotations

import asyncio
from datetime import timedelta
from pathlib import Path
import re
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import (
    async_capture_events,
    async_fire_time_changed,
    async_mock_service,
)
import yaml

from custom_components.house_alarm.engine import Kind
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from .conftest import make_options, setup_alarm

GAS = "binary_sensor.test_gas"
SMOKE = "binary_sensor.test_smoke_sensor"
ROOT = Path(__file__).parent.parent


@pytest.fixture(params=["README.md", "README.de.md"])
def readme(request: pytest.FixtureRequest) -> str:
    """Either README."""
    return (ROOT / request.param).read_text(encoding="utf-8")


@pytest.fixture(params=["en", "de"], autouse=True)
def language(request: pytest.FixtureRequest, hass: HomeAssistant) -> None:
    """Home Assistant names entities in its own language: both have to work."""
    hass.config.language = request.param


def _example(hass: HomeAssistant, readme: str, key: str) -> Any:
    """Return the only example with this key, with the entity ID of the panel put in."""
    panel = "alarmanlage" if hass.config.language == "de" else "house_alarm"
    readme = readme.replace("'alarm_control_panel.house_alarm'", f"'alarm_control_panel.{panel}'")
    blocks = re.findall(r"```yaml\n(.*?)```", readme, re.DOTALL)
    (example,) = (data for block in blocks if key in (data := yaml.safe_load(block)))
    return example


@pytest.mark.parametrize("kind", list(Kind))
async def test_lights_never_go_on_when_gas_leaks(
    hass: HomeAssistant, house: dict[str, str], readme: str, kind: Kind
) -> None:
    lights = async_mock_service(hass, "light", "turn_on")
    hass.states.async_set(GAS, "off")
    entry = await setup_alarm(hass, make_options(house, gas_sensors=[GAS]))
    assert await async_setup_component(hass, "automation", _example(hass, readme, "automation"))
    await hass.async_block_till_done()
    alarm = entry.runtime_data

    async def detect(what: Kind) -> None:
        if what is Kind.INTRUSION:
            alarm.trigger()
        elif what is Kind.GAS:
            hass.states.async_set(GAS, "on")
        else:
            hass.bus.async_fire("house_alarm_triggered", {"kind": what.value, "test": False})
        await hass.async_block_till_done()

    await detect(kind)
    assert len(lights) == (0 if kind is Kind.GAS else 1)
    lights.clear()
    # Nor for another alarm while the gas alarm is on.
    await detect(Kind.GAS)
    alarm.disarm()
    await detect(kind)
    assert lights == []


async def test_lights_stay_off_at_a_test_alarm(
    hass: HomeAssistant, house: dict[str, str], readme: str
) -> None:
    lights = async_mock_service(hass, "light", "turn_on")
    entry = await setup_alarm(hass, make_options(house))
    assert await async_setup_component(hass, "automation", _example(hass, readme, "automation"))
    entry.runtime_data.test_alarm(Kind.WATER, None, False)
    await hass.async_block_till_done()
    assert lights == []


async def test_smoke_is_announced_until_the_alarm_is_over(
    hass: HomeAssistant, house: dict[str, str], readme: str, freezer: FrozenDateTimeFactory
) -> None:
    announced = async_mock_service(hass, "tts", "speak")
    hass.states.async_set(SMOKE, "off")
    assert await async_setup_component(hass, "script", _example(hass, readme, "script"))
    entry = await setup_alarm(
        hass, make_options(house, smoke_sensors=[SMOKE], smoke_script="script.smoke_hook")
    )

    async def settle() -> None:
        # async_block_till_done would wait for the script, and it for its delay.
        for _ in range(20):
            await asyncio.sleep(0)

    async def wait() -> None:
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        await settle()

    hass.states.async_set(SMOKE, "on")
    await settle()
    assert len(announced) == 1
    assert "{{" not in announced[0].data["message"]
    await wait()
    assert len(announced) == 2
    entry.runtime_data.acknowledge(None, None)
    await wait()
    await wait()
    assert len(announced) == 2
    script = hass.states.get("script.smoke_hook")
    assert script is not None and script.state == "off"


async def test_the_smoke_example_when_the_alarm_starts_again(
    hass: HomeAssistant, house: dict[str, str], readme: str, freezer: FrozenDateTimeFactory
) -> None:
    """Another detector starts the script again while it still runs: one loop goes on."""
    other = "binary_sensor.test_other_smoke_sensor"
    announced = async_mock_service(hass, "tts", "speak")
    for sensor in (SMOKE, other):
        hass.states.async_set(sensor, "off")
    assert await async_setup_component(hass, "script", _example(hass, readme, "script"))
    entry = await setup_alarm(
        hass,
        make_options(
            house,
            smoke_sensors=[SMOKE, other],
            smoke_script="script.smoke_hook",
            smoke_siren_duration=60,
        ),
    )
    events = async_capture_events(hass, "house_alarm_triggered")

    async def wait() -> None:
        freezer.tick(timedelta(seconds=31))
        async_fire_time_changed(hass)
        for _ in range(20):
            await asyncio.sleep(0)

    hass.states.async_set(SMOKE, "on")
    for _ in range(3):
        await wait()
    count = len(announced)
    hass.states.async_set(other, "on")
    for _ in range(20):
        await asyncio.sleep(0)
    assert [event.data["repeated"] for event in events] == [False, True]
    for _ in range(3):
        await wait()
    assert len(announced) == count + 3
    entry.runtime_data.acknowledge(None, None)
    await wait()
    await wait()
    assert len(announced) == count + 3

