"""The examples in the README do what they promise."""
from __future__ import annotations

from pathlib import Path
import re
from typing import Any

import pytest
from pytest_homeassistant_custom_component.common import async_mock_service
import yaml

from custom_components.house_alarm.engine import Kind
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component

from .conftest import make_options, setup_alarm

GAS = "binary_sensor.test_gas"
README = Path(__file__).parent.parent / "README.md"


def _example(key: str) -> Any:
    """Return the only example with this key."""
    blocks = re.findall(r"```yaml\n(.*?)```", README.read_text(), re.DOTALL)
    (example,) = (data for block in blocks if key in (data := yaml.safe_load(block)))
    return example


@pytest.mark.parametrize("kind", list(Kind))
async def test_lights_never_go_on_when_gas_leaks(
    hass: HomeAssistant, house: dict[str, str], kind: Kind
) -> None:
    lights = async_mock_service(hass, "light", "turn_on")
    hass.states.async_set(GAS, "off")
    entry = await setup_alarm(hass, make_options(house, gas_sensors=[GAS]))
    assert await async_setup_component(hass, "automation", _example("automation"))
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
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    lights = async_mock_service(hass, "light", "turn_on")
    entry = await setup_alarm(hass, make_options(house))
    assert await async_setup_component(hass, "automation", _example("automation"))
    entry.runtime_data.test_alarm(Kind.WATER, None, False)
    await hass.async_block_till_done()
    assert lights == []
