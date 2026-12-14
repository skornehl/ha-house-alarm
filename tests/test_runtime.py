"""The runtime: following the entities, timers and the registry."""
from __future__ import annotations

from datetime import timedelta
import logging
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.house_alarm.const import (
    CONF_HOME_WINDOW_END,
    CONF_HOME_WINDOW_START,
    CONF_LOCK,
    CONF_PERIMETER_SENSORS,
    CONF_PERSONS,
    DOMAIN,
)
from custom_components.house_alarm.engine import (
    AlarmRaised,
    Effect,
    FaultReason,
    FaultReported,
    Mode,
    Status,
)
from custom_components.house_alarm.diagnostics import async_get_config_entry_diagnostics
from custom_components.house_alarm.missing import ISSUE_MISSING
from custom_components.house_alarm.runtime import HouseAlarm
from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
from homeassistant.core import CoreState, HomeAssistant
from homeassistant.helpers import entity_registry as er, issue_registry as ir

from .conftest import (
    DOOR,
    LOCK,
    MOTION,
    PERSON_A,
    SSID,
    WIFI,
    WINDOW_A,
    WINDOW_B,
    entity,
    make_options,
    setup_alarm,
)

GONE = "0123456789abcdef0123456789abcdef"


async def _later(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float
) -> None:
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def _set(hass: HomeAssistant, entity_id: str, state: str) -> None:
    old = hass.states.get(entity_id)
    hass.states.async_set(entity_id, state, old.attributes if old else None)
    await hass.async_block_till_done()


def _alarm(hass: HomeAssistant) -> HouseAlarm:
    alarm: HouseAlarm = hass.config_entries.async_entries(DOMAIN)[0].runtime_data
    return alarm


async def test_locked_at_start_arms(
    hass: HomeAssistant, house: dict[str, str], freezer: FrozenDateTimeFactory
) -> None:
    hass.states.async_set(LOCK, "locked")
    await setup_alarm(hass, make_options(house))
    alarm = _alarm(hass)
    assert alarm.engine.status is Status.ARMING
    await _later(hass, freezer, 31)
    assert alarm.engine.status is Status.ARMED_AWAY



async def _restart(hass: HomeAssistant, *states: tuple[str, str]) -> HouseAlarm:
    """Unload, change states while it is down, set up again."""
    assert await hass.config_entries.async_unload("alarm")
    for entity_id, state in states:
        old = hass.states.get(entity_id)
        hass.states.async_set(entity_id, state, old.attributes if old else None)
    assert await hass.config_entries.async_setup("alarm")
    await hass.async_block_till_done()
    return _alarm(hass)


async def test_unlocked_and_opened_while_down_is_no_alarm(
    hass: HomeAssistant, house: dict[str, str], freezer: FrozenDateTimeFactory
) -> None:
    await setup_alarm(hass, make_options(house))
    await _set(hass, LOCK, "locked")
    await _later(hass, freezer, 31)
    assert _alarm(hass).engine.status is Status.ARMED_AWAY

    alarm = await _restart(hass, (LOCK, "unlocked"), (WINDOW_A, "on"))
    assert alarm.engine.status is Status.DISARMED
    assert alarm.engine.incidents == {}


async def test_opened_and_locked_while_down_arms_without_the_window(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    await _set(hass, PERSON_A, "home")
    await setup_alarm(hass, make_options(house))
    assert _alarm(hass).engine.status is Status.DISARMED

    alarm = await _restart(hass, (WINDOW_A, "on"), (LOCK, "locked"))
    assert alarm.engine.status is Status.ARMED_HOME
    assert alarm.engine.bypassed == {house.get(WINDOW_A, WINDOW_A)}
    assert alarm.engine.incidents == {}


async def test_motion_while_leaving_during_a_restart_is_no_alarm(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    await _set(hass, PERSON_A, "home")
    await setup_alarm(hass, make_options(house))
    await _set(hass, LOCK, "locked")
    assert _alarm(hass).engine.status is Status.ARMED_HOME

    alarm = await _restart(hass, (MOTION, "on"), (PERSON_A, "not_home"))
    assert alarm.engine.status is Status.ARMED_AWAY
    assert alarm.engine.incidents == {}


async def test_lock_unavailable_at_start_does_not_arm_again(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    await _set(hass, PERSON_A, "home")
    await setup_alarm(hass, make_options(house))
    await _set(hass, LOCK, "locked")
    _alarm(hass).disarm()
    await hass.async_block_till_done()

    # The lock integration reports unavailable first after a restart.
    alarm = await _restart(hass, (LOCK, "unavailable"))
    await _set(hass, LOCK, "locked")
    assert alarm.engine.status is Status.DISARMED


async def test_device_class_known_once_started(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    # A template without a registry entry shows up after the setup of the entry.
    hass.states.async_remove(MOTION)
    hass.set_state(CoreState.starting)
    entry = await setup_alarm(hass, make_options(house))
    engine = entry.runtime_data.engine
    assert engine.config.self_clearing == frozenset()
    hass.states.async_set(MOTION, "off", {"device_class": "motion"})
    hass.set_state(CoreState.running)
    hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
    await hass.async_block_till_done()
    assert engine.config.self_clearing == {MOTION}


async def test_home_window_in_local_time(
    hass: HomeAssistant, house: dict[str, str], freezer: FrozenDateTimeFactory
) -> None:
    await hass.config.async_set_time_zone("Europe/Berlin")
    # 14:00 in Berlin.
    freezer.move_to("2026-01-01 13:00:00+00:00")
    await _set(hass, PERSON_A, "home")
    window = {CONF_HOME_WINDOW_START: "22:00:00", CONF_HOME_WINDOW_END: "06:00:00"}
    entry = await setup_alarm(hass, make_options(house, **window))
    await _set(hass, LOCK, "locked")

    # Locked with someone at home in the afternoon: standby, the panel disarmed.
    def state(platform: str, key: str) -> str:
        current = hass.states.get(entity(hass, platform, key))
        assert current is not None
        return current.state

    assert state("sensor", "status") == "standby"
    assert state("alarm_control_panel", "panel") == "disarmed"
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["state"]["held"] is True
    assert diagnostics["state"]["deadlines"]["home_window"] == "2026-01-01T21:00:00+00:00"

    # 22:00 in Berlin: armed home.
    await _later(hass, freezer, 8 * 3600)
    assert _alarm(hass).engine.status is Status.ARMED_HOME
    assert state("alarm_control_panel", "panel") == "armed_home"


async def test_lock_and_presence(
    hass: HomeAssistant, house: dict[str, str], freezer: FrozenDateTimeFactory
) -> None:
    await setup_alarm(hass, make_options(house))
    alarm = _alarm(hass)
    await _set(hass, LOCK, "locked")
    assert alarm.engine.status is Status.ARMING

    # Someone comes home during the exit delay: armed home.
    await _set(hass, PERSON_A, "home")
    assert alarm.people_home() == ["Person A"]
    await _later(hass, freezer, 31)
    assert alarm.engine.status is Status.ARMED_HOME

    await _set(hass, PERSON_A, "not_home")
    assert alarm.engine.status is Status.ARMED_AWAY

    # Locking and unlocking are transitions: wait for the result.
    await _set(hass, LOCK, "unlocking")
    assert alarm.engine.status is Status.ARMED_AWAY
    await _set(hass, LOCK, "unlocked")
    assert alarm.engine.status is Status.DISARMED


async def test_wifi_presence(hass: HomeAssistant, house: dict[str, str]) -> None:
    await setup_alarm(hass, make_options(house))
    alarm = _alarm(hass)
    assert alarm.engine.anyone_home is False
    hass.states.async_set(WIFI, SSID, {"friendly_name": "Phone Wi-Fi"})
    await hass.async_block_till_done()
    assert alarm.engine.anyone_home is True
    assert alarm.people_home() == ["Phone Wi-Fi"]
    # Unknown counts as away.
    await _set(hass, WIFI, "unknown")
    assert alarm.engine.anyone_home is False


async def test_sensors_raise_alarms(
    hass: HomeAssistant, house: dict[str, str], freezer: FrozenDateTimeFactory
) -> None:
    await setup_alarm(hass, make_options(house))
    alarm = _alarm(hass)
    effects: list[Effect] = []
    alarm.async_add_effect_listener(effects.append)

    await _set(hass, LOCK, "locked")
    await _later(hass, freezer, 31)
    # The entry route starts the entry delay, the window raises the alarm.
    await _set(hass, DOOR, "on")
    assert alarm.engine.status is Status.PENDING
    await _set(hass, WINDOW_A, "on")
    assert alarm.engine.status is Status.TRIGGERED
    raised = [effect for effect in effects if isinstance(effect, AlarmRaised)]
    assert len(raised) == 1
    # The entry route that started the delay comes first.
    assert raised[0].incident.sensors == (house[DOOR], WINDOW_A)
    assert raised[0].incident.mode is Mode.AWAY

    alarm.acknowledge(None, "Person A")
    await hass.async_block_till_done()
    assert alarm.engine.incidents == {}
    assert alarm.engine.display_status == "acknowledged"


async def test_motion_and_unavailable_sensor(
    hass: HomeAssistant, house: dict[str, str], freezer: FrozenDateTimeFactory
) -> None:
    await setup_alarm(hass, make_options(house))
    alarm = _alarm(hass)
    effects: list[Effect] = []
    alarm.async_add_effect_listener(effects.append)
    await _set(hass, LOCK, "locked")
    await _later(hass, freezer, 31)

    await _set(hass, MOTION, "unavailable")
    await _later(hass, freezer, 5 * 60 + 1)
    assert FaultReported(MOTION, FaultReason.UNAVAILABLE) in effects


async def test_jammed_lock_is_a_fault(hass: HomeAssistant, house: dict[str, str]) -> None:
    await setup_alarm(hass, make_options(house))
    alarm = _alarm(hass)
    effects: list[Effect] = []
    remove = alarm.async_add_effect_listener(effects.append)
    await _set(hass, LOCK, "jammed")
    assert effects == [FaultReported(house[LOCK], FaultReason.JAMMED)]
    remove()
    await _set(hass, LOCK, "unlocked")
    assert len(effects) == 1


async def test_faults_are_logged_once(
    hass: HomeAssistant,
    house: dict[str, str],
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.INFO, logger="custom_components.house_alarm")
    entry = await setup_alarm(hass, make_options(house))

    def logged() -> list[str]:
        return [
            record.getMessage()
            for record in caplog.records
            if record.name == "custom_components.house_alarm.runtime"
            and record.levelno >= logging.INFO
        ]

    await _set(hass, LOCK, "jammed")
    await _set(hass, LOCK, "jammed")
    await _set(hass, LOCK, "locked")
    await _later(hass, freezer, 31)
    await _set(hass, MOTION, "unavailable")
    await _later(hass, freezer, 5 * 60 + 1)
    await _later(hass, freezer, 60)
    assert logged() == [f"{LOCK} is jammed", f"{LOCK} is back", f"{MOTION} is unavailable"]

    # Not again after a restart.
    caplog.clear()
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await _later(hass, freezer, 60)
    assert logged() == []
    await _set(hass, MOTION, "off")
    assert logged() == [f"{MOTION} is back"]


async def test_missing_entities_raise_an_issue(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    options = make_options(
        house,
        **{
            CONF_LOCK: "lock.test_gone",
            CONF_PERSONS: ["person.test_gone"],
            CONF_PERIMETER_SENSORS: [GONE, WINDOW_B],
        },
    )
    entry = await setup_alarm(hass, options)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_MISSING)
    assert issue is not None
    assert issue.translation_placeholders == {
        "entities": f"{GONE}, lock.test_gone, person.test_gone"
    }
    # The panel still works without the lock.
    assert entry.runtime_data.engine.status is Status.DISARMED

    hass.states.async_set("lock.test_gone", "unlocked")
    hass.states.async_set("person.test_gone", "not_home")
    hass.config_entries.async_update_entry(
        entry, options={**options, CONF_PERIMETER_SENSORS: [WINDOW_B]}
    )
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_MISSING) is None


async def test_renamed_entity_reloads(
    hass: HomeAssistant, house: dict[str, str], freezer: FrozenDateTimeFactory
) -> None:
    entry = await setup_alarm(hass, make_options(house))
    first = entry.runtime_data
    registry = er.async_get(hass)

    # A new name is not a new entity ID: nothing to do.
    registry.async_update_entity(WINDOW_B, name="Renamed")
    await hass.async_block_till_done()
    assert entry.runtime_data is first

    registry.async_update_entity(WINDOW_B, new_entity_id="binary_sensor.test_window_new")
    hass.states.async_set("binary_sensor.test_window_new", "off")
    await hass.async_block_till_done()
    alarm = entry.runtime_data
    assert alarm is not first
    assert alarm.entity_id(house[WINDOW_B]) == "binary_sensor.test_window_new"

    await _set(hass, LOCK, "locked")
    await _later(hass, freezer, 31)
    await _set(hass, "binary_sensor.test_window_new", "on")
    assert alarm.engine.status is Status.TRIGGERED


async def test_removed_entity_reloads_and_raises_an_issue(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    entry = await setup_alarm(hass, make_options(house))
    first = entry.runtime_data
    er.async_get(hass).async_remove(WINDOW_B)
    await hass.async_block_till_done()
    alarm = entry.runtime_data
    assert alarm is not first
    issue = ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_MISSING)
    assert issue is not None
    # Named by the entity ID it had.
    assert issue.translation_placeholders == {"entities": WINDOW_B}
    assert alarm.entity_id(house[WINDOW_B]) == WINDOW_B


async def test_actions(hass: HomeAssistant, house: dict[str, str]) -> None:
    await setup_alarm(hass, make_options(house))
    alarm = _alarm(hass)
    calls: list[Any] = []
    remove = alarm.async_add_listener(lambda: calls.append(None))

    alarm.arm(Mode.HOME)
    assert alarm.engine.status is Status.ARMED_HOME
    assert alarm.engine.forced is True
    alarm.trigger()
    assert alarm.engine.status is Status.TRIGGERED
    alarm.disarm()
    assert alarm.engine.status is Status.DISARMED
    alarm.set_siren_enabled(Mode.HOME, True)
    assert alarm.engine.siren_enabled[Mode.HOME] is True
    alarm.set_test_mode(True)
    assert alarm.engine.test_mode_until is not None
    alarm.set_test_mode(False)
    assert alarm.engine.test_mode_until is None
    assert len(calls) == 6
    remove()
    alarm.disarm()
    assert len(calls) == 6
