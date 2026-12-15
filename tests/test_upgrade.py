"""Updating a running version: same options, same stored state, same behaviour.

fixtures/state_<version>.json were written by that version itself (made-up
house, options as it stored them) when it was unloaded in the middle of an
alarm, an entry delay, standby and while armed. The tests that run for every
version only use what 0.3.0 had, so they pass on the old versions as well.
"""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_capture_events

from custom_components.house_alarm.const import (
    CONF_INTRUSION_RECIPIENTS,
    CONF_WATER_RECIPIENTS,
    DOMAIN,
    EVENT_TRIGGERED,
    TITLE,
)
from custom_components.house_alarm.engine import AlarmRaised, ArmingWarning, Effect, Mode, Status
from custom_components.house_alarm.push import ACK_PREFIX, EVENT_ACTION
from custom_components.house_alarm.runtime import HouseAlarm
from homeassistant.core import EventOrigin, HomeAssistant, ServiceCall
from homeassistant.helpers import entity_registry as er

from .conftest import (
    DOOR,
    LOCK,
    MOTION,
    PERSON_A,
    SIREN,
    WATER,
    WINDOW_A,
    WINDOW_B,
    TestPhone,
    later,
    set_state,
)

VERSIONS = ("0_3_0", "0_5_0")
LATEST = VERSIONS[-1]


def _written_by(version: str) -> dict[str, Any]:
    path = Path(__file__).parent / "fixtures" / f"state_{version}.json"
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


@pytest.fixture(params=VERSIONS)
def old(request: pytest.FixtureRequest) -> dict[str, Any]:
    """What a version left behind."""
    return _written_by(request.param)


@pytest.fixture(autouse=True)
async def berlin(hass: HomeAssistant, house: dict[str, str]) -> None:
    """The time zone the states were written in."""
    await hass.config.async_set_time_zone("Europe/Berlin")


async def _update(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    old: dict[str, Any],
    name: str,
    phone: TestPhone | None = None,
) -> tuple[HouseAlarm, list[Effect]]:
    """Load the entry with what is left behind; return the effects from now on."""
    hass_storage[f"{DOMAIN}.alarm"] = {
        "version": 1,
        "minor_version": 1,
        "key": f"{DOMAIN}.alarm",
        "data": deepcopy(old["stored"][name]),
    }
    options = deepcopy({**old["options"], **old.get("changes", {}).get(name, {})})
    if phone is not None:
        options[CONF_INTRUSION_RECIPIENTS] = [phone.device_id]
    entry = MockConfigEntry(domain=DOMAIN, title=TITLE, options=options, entry_id="alarm")
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    alarm: HouseAlarm = entry.runtime_data
    effects: list[Effect] = []
    alarm.async_add_effect_listener(effects.append)
    return alarm, effects


async def test_in_the_middle_of_an_alarm(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    old: dict[str, Any],
    siren: dict[str, list[ServiceCall]],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    # The alarm started at 14:00:31, the siren runs for 180 s.
    freezer.move_to("2026-01-10T13:02:00+00:00")
    await set_state(hass, LOCK, "locked")
    await set_state(hass, WINDOW_B, "on")
    hass.states.async_set(SIREN, "on", {"supported_features": 1 | 2})
    phone = phones["a"]
    alarm, effects = await _update(hass, hass_storage, old, "alarm", phone)
    assert alarm.engine.status is Status.TRIGGERED
    assert effects == []
    assert siren["turn_on"] == siren["turn_off"] == []
    await later(hass, freezer, 90)
    assert siren["turn_off"] == []
    await later(hass, freezer, 2)
    assert len(siren["turn_off"]) == 1

    # The button of the push the old version sent still works.
    token = old["stored"]["alarm"]["engine"]["incidents"][0]["token"]
    hass.bus.async_fire(
        EVENT_ACTION,
        {"action": f"{ACK_PREFIX}{token}", "device_id": phone.device_id},
        EventOrigin.remote,
    )
    await hass.async_block_till_done()
    assert alarm.engine.status is Status.ARMED_AWAY
    assert alarm.engine.display_status == "acknowledged"
    # The open window stays out until it closes.
    await set_state(hass, WINDOW_B, "unavailable")
    await set_state(hass, WINDOW_B, "on")
    assert alarm.engine.status is Status.ARMED_AWAY
    await set_state(hass, WINDOW_B, "off")
    await set_state(hass, WINDOW_B, "on")
    assert alarm.engine.status is Status.TRIGGERED
    assert isinstance(effects[-1], AlarmRaised)
    assert effects[-1].incident.siren is True
    assert effects[-1].incident.mode is Mode.AWAY


async def test_in_the_entry_delay(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    old: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    # It ends at 14:01:01.
    freezer.move_to("2026-01-10T13:00:50+00:00")
    await set_state(hass, LOCK, "locked")
    await set_state(hass, DOOR, "on")
    alarm, effects = await _update(hass, hass_storage, old, "entry_delay")
    assert alarm.engine.status is Status.PENDING
    await later(hass, freezer, 10)
    assert effects == []
    await later(hass, freezer, 2)
    assert alarm.engine.status is Status.TRIGGERED
    assert [type(effect) for effect in effects] == [AlarmRaised]


async def test_unlocking_ends_the_entry_delay(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    old: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    freezer.move_to("2026-01-10T13:00:50+00:00")
    await set_state(hass, LOCK, "locked")
    await set_state(hass, DOOR, "on")
    alarm, effects = await _update(hass, hass_storage, old, "entry_delay")
    await set_state(hass, LOCK, "unlocked")
    assert alarm.engine.status is Status.DISARMED
    assert effects == []


async def test_entry_delay_over_during_the_update(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    old: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    freezer.move_to("2026-01-10T13:05:00+00:00")
    await set_state(hass, LOCK, "locked")
    await set_state(hass, DOOR, "on")
    alarm, _ = await _update(hass, hass_storage, old, "entry_delay")
    assert alarm.engine.status is Status.TRIGGERED


async def test_in_standby(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    old: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    freezer.move_to("2026-01-10T13:05:00+00:00")
    await set_state(hass, PERSON_A, "home")
    await set_state(hass, LOCK, "locked")
    alarm, effects = await _update(hass, hass_storage, old, "standby")
    assert alarm.engine.display_status == "standby"
    # Everybody leaves: exit delay, then armed away.
    await set_state(hass, PERSON_A, "not_home")
    assert alarm.engine.status is Status.ARMING
    await later(hass, freezer, 31)
    assert alarm.engine.status is Status.ARMED_AWAY
    # Home again outside the window: standby, armed when it starts.
    await set_state(hass, PERSON_A, "home")
    assert alarm.engine.display_status == "standby"
    freezer.move_to("2026-01-10T23:00:01+00:00")
    await later(hass, freezer, 0)
    assert alarm.engine.status is Status.ARMED_HOME
    assert effects == []


async def test_while_armed_home(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    old: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    freezer.move_to("2026-01-10T23:30:00+00:00")
    await set_state(hass, PERSON_A, "home")
    await set_state(hass, LOCK, "locked")
    await set_state(hass, WINDOW_A, "on")
    alarm, effects = await _update(hass, hass_storage, old, "armed_home")
    assert alarm.engine.status is Status.ARMED_HOME
    # Left out when it was armed; motion does not count with someone at home.
    await set_state(hass, WINDOW_A, "unavailable")
    await set_state(hass, WINDOW_A, "on")
    await set_state(hass, MOTION, "on")
    await set_state(hass, MOTION, "off")
    # Everybody leaves and comes back.
    await set_state(hass, PERSON_A, "not_home")
    assert alarm.engine.status is Status.ARMED_AWAY
    await set_state(hass, PERSON_A, "home")
    assert alarm.engine.status is Status.ARMED_HOME
    assert effects == []
    # The window ends at 05:00: standby without a push.
    freezer.move_to("2026-01-11T04:00:01+00:00")
    await later(hass, freezer, 0)
    assert alarm.engine.display_status == "standby"
    assert effects == []
    # Locked again with the window open: named as before.
    await set_state(hass, LOCK, "unlocked")
    await set_state(hass, PERSON_A, "not_home")
    await set_state(hass, LOCK, "locked")
    assert effects == [ArmingWarning((WINDOW_A,), ())]


async def test_saving_old_options_unchanged_changes_nothing(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    old: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    freezer.move_to("2026-01-10T13:05:00+00:00")
    await set_state(hass, PERSON_A, "home")
    await set_state(hass, LOCK, "locked")
    alarm, effects = await _update(hass, hass_storage, old, "standby")
    flow = hass.config_entries.options
    result = await flow.async_init(alarm.entry.entry_id)
    result = await flow.async_configure(result["flow_id"], {"next_step_id": "sensors"})
    shown = {
        str(key): key.description["suggested_value"] for key in result["data_schema"].schema
    }
    await flow.async_configure(result["flow_id"], shown)
    await hass.async_block_till_done()
    # The made-up sensors are in the registry here and stored by its ID now.
    registry = er.async_get(hass)
    sensors = {
        key: [er.async_resolve_entity_id(registry, stored) for stored in alarm.entry.options[key]]
        for key in shown
    }
    # A list that the old version did not have may be there, but empty.
    saved = {
        key: value
        for key, value in {**alarm.entry.options, **sensors}.items()
        if key in old["options"] or value != []
    }
    assert saved == old["options"]
    assert effects == []


async def test_test_mode_without_an_end_goes_on(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    freezer.move_to("2026-01-10T13:05:00+00:00")
    await set_state(hass, LOCK, "locked")
    await set_state(hass, WINDOW_B, "on")
    old = _written_by(LATEST)
    alarm, effects = await _update(hass, hass_storage, old, "test_mode", phones["a"])
    assert alarm.engine.status is Status.TRIGGERED
    (incident,) = alarm.engine.incidents.values()
    assert incident.test is True
    await later(hass, freezer, 30 * 24 * 3600)
    alarm.acknowledge(None, None)
    await set_state(hass, WINDOW_A, "on")
    assert isinstance(effects[-1], AlarmRaised)
    assert effects[-1].incident.test is True
    assert effects[-1].incident.siren is False
    assert phones["a"].calls[-1].data["data"]["channel"] == "House Alarm Test"


async def test_detection_before_the_update_is_confirmed_after_it(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: FrozenDateTimeFactory
) -> None:
    # The window opened at 14:00:31, motion has 300 s to confirm it.
    freezer.move_to("2026-01-10T13:03:00+00:00")
    await set_state(hass, LOCK, "locked")
    await set_state(hass, WINDOW_A, "on")
    alarm, effects = await _update(hass, hass_storage, _written_by(LATEST), "unconfirmed")
    assert alarm.engine.status is Status.ARMED_AWAY
    await set_state(hass, MOTION, "on")
    (raised,) = effects
    assert isinstance(raised, AlarmRaised)
    assert raised.incident.sensors == (WINDOW_A, MOTION)


async def test_stores_the_same_as_before(
    hass: HomeAssistant, hass_storage: dict[str, Any], freezer: FrozenDateTimeFactory
) -> None:
    # One partition: what an older version knows is the same, the rest it skips.
    freezer.move_to("2026-01-10T13:02:00+00:00")
    await set_state(hass, LOCK, "locked")
    await set_state(hass, WINDOW_B, "on")
    old = _written_by(LATEST)
    alarm, _ = await _update(hass, hass_storage, old, "alarm")
    assert await hass.config_entries.async_unload(alarm.entry.entry_id)
    stored = hass_storage[f"{DOMAIN}.alarm"]["data"]
    before = old["stored"]["alarm"]
    assert stored.keys() == before.keys()
    # New since: what detected when it last answered; older versions skip it.
    assert stored["engine"] == {**before["engine"], "named": [], "detected": [WINDOW_B]}


async def test_old_alarms_of_test_mode_do_not_swallow_real_ones(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    siren: dict[str, list[ServiceCall]],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    """0.8.1 kept them after test mode was switched off, and later alarms joined them."""
    old = _written_by("0_8_1")
    old["options"][CONF_WATER_RECIPIENTS] = [phones["a"].device_id]
    freezer.move_to("2026-01-11T13:00:00+00:00")
    await set_state(hass, LOCK, "locked")
    calls = phones["a"].calls
    alarm, _ = await _update(hass, hass_storage, old, "test_alarms", phones["a"])
    assert alarm.house.incidents == {}
    assert alarm.engine.display_status == "armed_away"
    messages = [call.data["message"] for call in calls]
    assert messages.count("clear_notification") == 2
    assert {m.split(":")[0] for m in messages} == {"clear_notification", "Test mode is over"}
    triggered = async_capture_events(hass, EVENT_TRIGGERED)

    await set_state(hass, WATER, "on")
    await set_state(hass, WINDOW_A, "on")
    assert [event.data["kind"] for event in triggered] == ["water", "intrusion"]
    assert not any(event.data["test"] for event in triggered)
    assert [call.data["data"]["channel"] for call in calls[-2:]] == ["alarm_stream"] * 2
    assert len(siren["turn_on"]) == len(siren["script"]) == 2


@pytest.mark.parametrize(
    ("where", "value"),
    [
        (("engine", "deadlines"), {"exit": "not a time"}),
        (("engine", "test_mode_until"), "not a time"),
        (("engine", "home_window"), ["25:00:00", "06:00:00"]),
        (("engine", "hits"), {WINDOW_A: "bad"}),
        (("missing",), {WINDOW_A: {"since": "not a time", "told": True}}),
        (("code",), {"failures": 0, "locks": 1, "locked_until": "not a time"}),
    ],
    ids=["deadline", "test_mode_until", "home_window", "hits", "missing", "code lock"],
)
async def test_one_value_that_cannot_be_read(
    hass: HomeAssistant,
    hass_storage: dict[str, Any],
    caplog: pytest.LogCaptureFixture,
    where: tuple[str, ...],
    value: Any,
) -> None:
    """Only that part is dropped: a house that is not watched at all would be worse."""
    old = _written_by(LATEST)
    stored = old["stored"]["alarm"]
    target = stored
    for key in where[:-1]:
        target = target[key]
    target[where[-1]] = value
    alarm, _ = await _update(hass, hass_storage, old, "alarm")
    assert alarm.engine.status is Status.TRIGGERED
    assert "was not read" in caplog.text

