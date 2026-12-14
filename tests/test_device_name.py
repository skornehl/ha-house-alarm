"""The device has a name in the language of Home Assistant; nothing else changes with it."""
from __future__ import annotations

from typing import Any

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_capture_events

from custom_components.house_alarm.const import DOMAIN, TITLE
from custom_components.house_alarm.engine import MAIN
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import DeviceEntryType

from .conftest import GATE, make_options, make_partition, setup_alarm

GARAGE = "garage_key"
# What 0.8.0 created on a German Home Assistant.
GERMAN_0_8_0 = {
    ("alarm_control_panel", "panel"): "house_alarm",
    ("binary_sensor", "alarm"): "house_alarm_alarm",
    ("binary_sensor", "intrusion_alarm"): "house_alarm_einbruchalarm",
    ("binary_sensor", "water_alarm"): "house_alarm_wasseralarm",
    ("binary_sensor", "smoke_alarm"): "house_alarm_rauchalarm",
    ("binary_sensor", "open_sensors"): "house_alarm_offene_turen_und_fenster",
    ("event", "alarm"): "house_alarm_alarm",
    ("button", "test_alarm"): "house_alarm_probealarm",
    ("sensor", "status"): "house_alarm_status",
    ("sensor", "last_trigger"): "house_alarm_letzter_ausloser",
    ("sensor", "last_alarm"): "house_alarm_letzter_alarm",
    ("switch", "siren_home"): "house_alarm_sirene_wenn_jemand_zu_hause_ist",
    ("switch", "siren_away"): "house_alarm_sirene_wenn_niemand_zu_hause_ist",
    ("switch", "test_mode"): "house_alarm_testmodus",
}


async def _setup(
    hass: HomeAssistant, house: dict[str, str], language: str, title: str = TITLE
) -> MockConfigEntry:
    hass.config.language = language
    entry = await setup_alarm(
        hass,
        make_options(house, mqtt_state=True),
        partitions=(make_partition(GARAGE, "Test Garage", [house[GATE]]),),
    )
    if title != TITLE:
        hass.config_entries.async_update_entry(entry, title=title)
        await hass.async_block_till_done()
    return entry


def _device(hass: HomeAssistant, key: str = "alarm") -> dr.DeviceEntry:
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), "alarm")
    return next(device for device in devices if (DOMAIN, key) in device.identifiers)


def _ids(hass: HomeAssistant, entry: MockConfigEntry) -> dict[tuple[str, str], str]:
    return {
        (found.domain, found.unique_id.removeprefix("alarm_")): found.entity_id.split(".")[1]
        for found in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)
        if not found.unique_id.startswith(GARAGE)
    }


@pytest.mark.parametrize(
    ("language", "name", "panel", "smoke"),
    [
        ("en", "House Alarm", "house_alarm", "house_alarm_smoke_alarm"),
        ("de", "Alarmanlage", "alarmanlage", "alarmanlage_rauchalarm"),
        # No texts in this language.
        ("fr", "House Alarm", "house_alarm", "house_alarm_smoke_alarm"),
    ],
)
async def test_a_new_installation(
    hass: HomeAssistant, house: dict[str, str], language: str, name: str, panel: str, smoke: str
) -> None:
    entry = await _setup(hass, house, language)
    assert entry.title == "House Alarm"
    assert _device(hass).name == name
    ids = _ids(hass, entry)
    assert (ids["alarm_control_panel", "panel"], ids["binary_sensor", "smoke_alarm"]) == (
        panel,
        smoke,
    )
    state = hass.states.get(f"alarm_control_panel.{panel}")
    assert state is not None and state.name == name
    # The further partition is still shown below it.
    assert _device(hass, GARAGE).via_device_id == _device(hass).id
    assert _device(hass, GARAGE).name == "Test Garage"


@pytest.mark.parametrize("own_name", [None, "Test Device"])
async def test_an_update_keeps_what_is_there(
    hass: HomeAssistant, house: dict[str, str], own_name: str | None
) -> None:
    """Entity IDs, unique IDs, the device and a name the user gave it."""
    hass.config.language = "de"
    entry = MockConfigEntry(
        domain=DOMAIN, title=TITLE, options=make_options(house, mqtt_state=True), entry_id="alarm"
    )
    entry.add_to_hass(hass)
    devices, entities = dr.async_get(hass), er.async_get(hass)
    device = devices.async_get_or_create(
        config_entry_id="alarm",
        identifiers={(DOMAIN, "alarm")},
        name="House Alarm",
        entry_type=DeviceEntryType.SERVICE,
    )
    devices.async_update_device(device.id, name_by_user=own_name)
    for (domain, key), object_id in GERMAN_0_8_0.items():
        entities.async_get_or_create(
            domain,
            DOMAIN,
            f"alarm_{key}",
            suggested_object_id=object_id,
            config_entry=entry,
            device_id=device.id,
        )
    before = dict(entities.entities.items())
    assert await hass.config_entries.async_setup("alarm")
    await hass.async_block_till_done()

    assert _ids(hass, entry) == GERMAN_0_8_0
    assert {key: found.unique_id for key, found in entities.entities.items()} == {
        key: found.unique_id for key, found in before.items()
    }
    after = _device(hass)
    assert (after.id, after.name, after.name_by_user) == (device.id, "Alarmanlage", own_name)
    alarm = entry.runtime_data
    assert alarm.partition_name(MAIN) == (own_name or "Alarmanlage")
    # Topics are addresses for other systems.
    assert alarm.mqtt.topics() == {MAIN: "house_alarm"}


@pytest.mark.parametrize(
    ("language", "title", "device_name", "expected"),
    [
        ("en", TITLE, None, "House Alarm"),
        ("de", TITLE, None, "Alarmanlage"),
        ("de", TITLE, "Test Device", "Test Device"),
        ("de", "Test Title", None, "Test Title"),
        ("de", "Test Title", "Test Device", "Test Title"),
    ],
)
async def test_the_main_partition_is_called_like_its_device(
    hass: HomeAssistant,
    house: dict[str, str],
    language: str,
    title: str,
    device_name: str | None,
    expected: str,
) -> None:
    entry = await _setup(hass, house, language, title)
    dr.async_get(hass).async_update_device(_device(hass).id, name_by_user=device_name)
    events = async_capture_events(hass, "house_alarm_triggered")
    entry.runtime_data.trigger()
    entry.runtime_data.trigger(GARAGE)
    await hass.async_block_till_done()
    names: list[tuple[Any, Any]] = [
        (event.data["partition_id"], event.data["partition"]) for event in events
    ]
    assert names == [(MAIN, expected), (GARAGE, "Test Garage")]


async def test_without_a_device(hass: HomeAssistant, house: dict[str, str]) -> None:
    """Deleted by hand: it comes back with the next start, until then nothing breaks."""
    entry = await _setup(hass, house, "de")
    dr.async_get(hass).async_remove_device(_device(hass).id)
    assert entry.runtime_data.partition_name(MAIN) == "House Alarm"
