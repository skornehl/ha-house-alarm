"""Further partitions: sub-entries with their own panel, phones and alarms."""
from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from datetime import timedelta
import json
from types import MappingProxyType, SimpleNamespace
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.house_alarm.code import hash_code
from custom_components.house_alarm.const import (
    ARMED_BY_HAND,
    CONF_ARMED_BY,
    CONF_CODE_FORMAT,
    CONF_CODE_HASH,
    CONF_HOME_WINDOW_END,
    CONF_HOME_WINDOW_START,
    CONF_INTRUSION_ACKNOWLEDGERS,
    CONF_INTRUSION_RECIPIENTS,
    CONF_INTRUSION_SCRIPT,
    CONF_PERIMETER_SENSORS,
    CONF_SIREN,
    CONF_STRICT_UNLOCK,
    DOMAIN,
    EVENT_ACKNOWLEDGED,
    EVENT_ENDED,
    EVENT_FAULT,
    EVENT_OPEN_SENSORS,
    EVENT_TRIGGERED,
    TITLE,
)
from custom_components.house_alarm.diagnostics import async_get_config_entry_diagnostics
from custom_components.house_alarm.engine import MAIN, Kind, Mode, Status
from custom_components.house_alarm.entity import _below_the_house
from custom_components.house_alarm.push import ACK_PREFIX, EVENT_ACTION
from homeassistant.config_entries import ConfigEntryState, ConfigSubentry
from homeassistant.const import ATTR_ENTITY_ID, CONF_NAME
from homeassistant.core import EventOrigin, HomeAssistant, ServiceCall
from homeassistant.data_entry_flow import FlowResultType, section
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er, issue_registry as ir
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
)

from .conftest import (
    CELLAR_WINDOW,
    GATE,
    HOOK,
    LOCK,
    PERSON_A,
    SIREN,
    STRINGS,
    WATER,
    WINDOW_A,
    WINDOW_B,
    TestPhone,
    alarm_time,
    arm_away,
    entity,
    later,
    make_options,
    make_partition,
    set_state,
    setup_alarm,
)

STORE_KEY = f"{DOMAIN}.alarm"
CELLAR = "cellar_key"
GARAGE = "garage_key"
IN_GARAGE = {"partition_id": GARAGE, "partition": "Test Garage"}


async def setup_three(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone] | None = None,
    garage: dict[str, Any] | None = None,
    **changes: Any,
) -> MockConfigEntry:
    """Set up a house with a cellar that follows and a garage armed by hand."""
    if phones:
        changes[CONF_INTRUSION_RECIPIENTS] = [phones["a"].device_id]
    return await setup_alarm(
        hass,
        make_options(house, **changes),
        partitions=(
            make_partition(CELLAR, "Test Cellar", [CELLAR_WINDOW]),
            make_partition(
                GARAGE, "Test Garage", [house[GATE]], **{CONF_ARMED_BY: ARMED_BY_HAND, **(garage or {})}
            ),
        ),
    )


def panels(hass: HomeAssistant) -> list[str]:
    """Return the states of the three panels."""
    states = []
    for owner in ("alarm", CELLAR, GARAGE):
        state = hass.states.get(entity(hass, "alarm_control_panel", "panel", owner))
        assert state is not None
        states.append(state.state)
    return states


async def panel(hass: HomeAssistant, service: str, owner: str, **data: Any) -> None:
    """Use a panel."""
    data[ATTR_ENTITY_ID] = entity(hass, "alarm_control_panel", "panel", owner)
    await hass.services.async_call("alarm_control_panel", service, data, blocking=True)
    await hass.async_block_till_done()


def find_device(hass: HomeAssistant, owner: str) -> dr.DeviceEntry | None:
    """Return the device of the house or of a partition."""
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), "alarm")
    return next((d for d in devices if d.identifiers == {(DOMAIN, owner)}), None)


def pushes(phone: TestPhone) -> list[tuple[str | None, str]]:
    """Return title and message of every push."""
    return [(call.data.get("title"), call.data["message"]) for call in phone.calls]


async def test_devices_and_entities(hass: HomeAssistant, house: dict[str, str]) -> None:
    await setup_three(hass, house)
    main, garage = find_device(hass, "alarm"), find_device(hass, GARAGE)
    assert main is not None and garage is not None
    assert garage.name == "Test Garage"
    assert garage.via_device_id == main.id

    entities = er.async_get(hass)
    own = {
        e.unique_id: e.entity_id
        for e in er.async_entries_for_device(entities, garage.id, include_disabled_entities=True)
    }
    assert own == {
        f"{GARAGE}_panel": "alarm_control_panel.test_garage",
        f"{GARAGE}_status": "sensor.test_garage_status",
        f"{GARAGE}_last_trigger": "sensor.test_garage_last_trigger",
        f"{GARAGE}_last_alarm": "sensor.test_garage_last_alarm",
        f"{GARAGE}_intrusion_alarm": "binary_sensor.test_garage_intrusion_alarm",
        f"{GARAGE}_open_sensors": "binary_sensor.test_garage_open_doors_and_windows",
        f"{GARAGE}_siren_home": "switch.test_garage_siren_when_someone_is_at_home",
        f"{GARAGE}_siren_away": "switch.test_garage_siren_when_nobody_is_at_home",
    }
    assert entities.entities["sensor.test_garage_status"].config_subentry_id == GARAGE


async def test_the_parent_device_in_old_and_new_versions(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    alarm = (await setup_three(hass, house)).runtime_data
    main = find_device(hass, "alarm")
    assert main is not None
    for fields, expected in (
        ({"via_device"}, {"via_device": (DOMAIN, "alarm")}),
        ({"via_device_id"}, {"via_device_id": main.id}),
    ):
        info = SimpleNamespace(__annotations__=dict.fromkeys(fields))
        with patch("custom_components.house_alarm.entity.DeviceInfo", info):
            assert _below_the_house(alarm) == expected


async def test_a_house_without_partitions_stays_as_it_was(
    hass: HomeAssistant, house: dict[str, str], hass_storage: dict[str, Any]
) -> None:
    entry = await setup_alarm(hass, make_options(house))
    entities = er.async_entries_for_config_entry(er.async_get(hass), "alarm")
    # As listed by version 0.5.0.
    assert {e.entity_id: e.unique_id for e in entities} == {
        "alarm_control_panel.house_alarm": "alarm_panel",
        "binary_sensor.house_alarm_alarm": "alarm_alarm",
        "binary_sensor.house_alarm_intrusion_alarm": "alarm_intrusion_alarm",
        "binary_sensor.house_alarm_open_doors_and_windows": "alarm_open_sensors",
        "binary_sensor.house_alarm_smoke_alarm": "alarm_smoke_alarm",
        "binary_sensor.house_alarm_water_alarm": "alarm_water_alarm",
        "button.house_alarm_test_alarm": "alarm_test_alarm",
        "event.house_alarm_alarm": "alarm_alarm",
        "sensor.house_alarm_last_alarm": "alarm_last_alarm",
        "sensor.house_alarm_last_trigger": "alarm_last_trigger",
        "sensor.house_alarm_status": "alarm_status",
        "switch.house_alarm_siren_when_nobody_is_at_home": "alarm_siren_away",
        "switch.house_alarm_siren_when_someone_is_at_home": "alarm_siren_home",
        "switch.house_alarm_test_mode": "alarm_test_mode",
    }
    assert len(dr.async_entries_for_config_entry(dr.async_get(hass), "alarm")) == 1
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert hass_storage[STORE_KEY]["data"].keys() == {"engine", "known", "names", "missing", "code"}


async def test_the_door_the_panels_and_the_status(
    hass: HomeAssistant, house: dict[str, str], freezer: FrozenDateTimeFactory
) -> None:
    await setup_three(hass, house)
    await arm_away(hass, freezer)
    assert panels(hass) == ["armed_away", "armed_away", "disarmed"]
    await panel(hass, "alarm_arm_home", GARAGE)
    await panel(hass, "alarm_disarm", CELLAR)
    assert panels(hass) == ["armed_away", "disarmed", "armed_home"]
    status = hass.states.get(entity(hass, "sensor", "status", GARAGE))
    assert status is not None and status.state == "armed_home"
    for service, state in (
        ("alarm_arm_night", "armed_night"),
        ("alarm_arm_vacation", "armed_vacation"),
        ("alarm_arm_away", "armed_away"),
        ("alarm_trigger", "triggered"),
    ):
        await panel(hass, service, GARAGE)
        assert panels(hass)[2] == state
    # The door has no say in the garage.
    await set_state(hass, LOCK, "unlocked")
    assert panels(hass) == ["disarmed", "disarmed", "triggered"]


async def test_alarm_in_a_partition(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    siren: dict[str, list[ServiceCall]],
    freezer: FrozenDateTimeFactory,
) -> None:
    entry = await setup_three(
        hass, house, phones, **{CONF_SIREN: SIREN, CONF_INTRUSION_SCRIPT: HOOK}
    )
    triggered = async_capture_events(hass, EVENT_TRIGGERED)
    acknowledged = async_capture_events(hass, EVENT_ACKNOWLEDGED)
    await panel(hass, "alarm_arm_away", GARAGE)
    await later(hass, freezer, 31)
    await set_state(hass, PERSON_A, "home")
    await set_state(hass, GATE, "on")
    assert panels(hass) == ["disarmed", "disarmed", "triggered"]
    (title, message) = pushes(phones["a"])[-1]
    # Nothing about the door of the house or that nobody is at home.
    assert title == "🚔 BREAK-IN: Garage"
    time = alarm_time(entry, GARAGE)
    assert message == f"Garage gate opened at {time}. Test Garage is armed. At home: Person A."
    assert triggered[0].data.items() >= {**IN_GARAGE, "entity_id": GATE}.items()
    assert siren["script"][0].data["variables"].items() >= IN_GARAGE.items()
    assert len(siren["turn_on"]) == 1

    # The sensors of the house cover every partition, the ones of a partition its own.
    for key, owner, state in (
        ("alarm", "alarm", "on"),
        ("intrusion_alarm", "alarm", "on"),
        ("intrusion_alarm", GARAGE, "on"),
        ("intrusion_alarm", CELLAR, "off"),
        ("open_sensors", GARAGE, "on"),
        ("open_sensors", "alarm", "off"),
    ):
        found = hass.states.get(entity(hass, "binary_sensor", key, owner))
        assert found is not None and found.state == state, (key, owner)
    last = hass.states.get(entity(hass, "sensor", "last_trigger", GARAGE))
    assert last is not None and last.state == "Garage – Garage gate"
    event = hass.states.get(entity(hass, "event", "alarm"))
    assert event is not None and event.attributes["partition"] == "Test Garage"

    button = phones["a"].calls[-1].data["data"]["actions"][0]["action"]
    assert button.startswith(ACK_PREFIX)
    hass.bus.async_fire(
        EVENT_ACTION,
        {"action": button, "device_id": phones["a"].device_id},
        EventOrigin.remote,
    )
    await hass.async_block_till_done()
    assert panels(hass)[2] == "armed_away"
    assert acknowledged[0].data.items() >= IN_GARAGE.items()
    assert len(siren["turn_off"]) == 1


async def test_two_alarms_have_their_own_push(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    siren: dict[str, list[ServiceCall]],
    freezer: FrozenDateTimeFactory,
) -> None:
    entry = await setup_three(hass, house, phones, **{CONF_SIREN: SIREN})
    await panel(hass, "alarm_arm_away", GARAGE)
    await arm_away(hass, freezer)
    phones["a"].calls.clear()
    hass.states.async_set(CELLAR_WINDOW, "on")
    hass.states.async_set(GATE, "on")
    await hass.async_block_till_done()
    first, second = phones["a"].calls
    tags = [call.data["data"]["tag"] for call in (first, second)]
    assert len(set(tags)) == 2
    assert [call.data["title"] for call in (first, second)] == [
        "🚔 BREAK-IN: unknown",
        "🚔 BREAK-IN: Garage",
    ]
    phones["a"].calls.clear()
    hass.bus.async_fire(
        EVENT_ACTION,
        {
            "action": second.data["data"]["actions"][0]["action"],
            "device_id": phones["a"].device_id,
        },
        EventOrigin.remote,
    )
    await hass.async_block_till_done()
    cleared = [c.data for c in phones["a"].calls if c.data["message"] == "clear_notification"]
    assert [data["data"]["tag"] for data in cleared] == [tags[1]]
    assert panels(hass) == ["armed_away", "triggered", "armed_away"]
    # The cellar still needs the siren.
    assert siren["turn_off"] == []
    entry.runtime_data.acknowledge(None, "Person A")
    await hass.async_block_till_done()
    assert len(siren["turn_off"]) == 1


async def test_own_phones(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    a, b = phones["a"], phones["b"]
    own = {CONF_INTRUSION_RECIPIENTS: [b.device_id], CONF_INTRUSION_ACKNOWLEDGERS: [b.device_id]}
    entry = await setup_three(hass, house, phones, garage=own)
    entry.runtime_data.trigger(GARAGE)
    await hass.async_block_till_done()
    assert (len(a.calls), len(b.calls)) == (0, 1)
    assert b.calls[0].data["message"].startswith("Raised by hand at ")
    action = b.calls[0].data["data"]["actions"][0]["action"]
    # The phone of the house cannot acknowledge it.
    for phone, state in ((a, "triggered"), (b, "armed_home")):
        hass.bus.async_fire(
            EVENT_ACTION, {"action": action, "device_id": phone.device_id}, EventOrigin.remote
        )
        await hass.async_block_till_done()
        assert (panels(hass)[2] == "triggered") is (state == "triggered")
    # Water belongs to the house.
    entry.runtime_data.trigger()
    await hass.async_block_till_done()
    assert len(a.calls) == 1

    # A phone that was deleted: the ones of the house take over.
    dr.async_get(hass).async_remove_device(b.device_id)
    await hass.async_block_till_done()
    assert [p.device_id for p in entry.runtime_data.push.recipients(Kind.INTRUSION, GARAGE)] == [
        a.device_id
    ]
    assert entry.runtime_data.push.acknowledgers(Kind.INTRUSION, GARAGE)[0].device_id == a.device_id


async def test_no_phone_in_a_partition(
    hass: HomeAssistant, house: dict[str, str], phones: dict[str, TestPhone]
) -> None:
    own = {CONF_INTRUSION_RECIPIENTS: [phones["b"].device_id]}
    await setup_three(hass, house, garage=own)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, "no_phone")
    assert issue is not None
    # The garage has a phone of its own, the cellar nobody.
    assert issue.translation_placeholders == {"kinds": "break-in: Test Cellar"}


async def test_arming_sends_one_push_per_phone(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
) -> None:
    a = phones["a"]
    await setup_three(hass, house, phones)
    events = async_capture_events(hass, EVENT_OPEN_SENSORS)
    await set_state(hass, WINDOW_B, "on")
    await set_state(hass, CELLAR_WINDOW, "on")
    await set_state(hass, LOCK, "locked")
    assert pushes(a) == [
        (
            "⚠️ Armed with open sensors",
            "Left out until closed: Kitchen window. "
            "Test Cellar: Left out until closed: test_cellar_window. "
            "Still off: Test Garage.",
        )
    ]
    assert [event.data["partition_id"] for event in events] == [MAIN, CELLAR]
    # With everything closed only the garage is left to tell.
    await set_state(hass, LOCK, "unlocked")
    await set_state(hass, WINDOW_B, "off")
    await set_state(hass, CELLAR_WINDOW, "off")
    a.calls.clear()
    await set_state(hass, LOCK, "locked")
    assert pushes(a) == [("⚠️ Not everything is armed", "Still off: Test Garage.")]
    # At home nothing is told.
    await set_state(hass, LOCK, "unlocked")
    await set_state(hass, PERSON_A, "home")
    a.calls.clear()
    await set_state(hass, LOCK, "locked")
    assert a.calls == []


async def test_delete_a_partition_during_its_alarm(
    hass: HomeAssistant,
    house: dict[str, str], delete: Callable[..., None],
    phones: dict[str, TestPhone],
    siren: dict[str, list[ServiceCall]],
    freezer: FrozenDateTimeFactory,
    hass_storage: dict[str, Any],
) -> None:
    # Its own phone, which nobody knows after the reload.
    own = {CONF_INTRUSION_RECIPIENTS: [phones["b"].device_id]}
    code = {CONF_CODE_HASH: hash_code("4711"), CONF_CODE_FORMAT: "number"}
    entry = await setup_three(hass, house, phones, garage=own, **{CONF_SIREN: SIREN}, **code)
    ended = async_capture_events(hass, EVENT_ENDED)
    registry = er.async_get(hass)
    registry.async_update_entity_options(
        entity(hass, "alarm_control_panel", "panel", GARAGE),
        "alarm_control_panel",
        {"default_code": "4711"},
    )
    await hass.async_block_till_done()
    issue = f"default_code_{GARAGE}"
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue) is not None

    await arm_away(hass, freezer)
    await panel(hass, "alarm_arm_away", GARAGE)
    await later(hass, freezer, 31)
    await set_state(hass, GATE, "on")
    assert len(siren["turn_on"]) == 1
    tag = phones["b"].calls[-1].data["data"]["tag"]
    phones["b"].calls.clear()

    delete(entry, GARAGE)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert len(siren["turn_off"]) == 1
    assert phones["b"].calls[0].data == {
        "message": "clear_notification",
        "data": {"tag": tag},
    }
    assert ended[0].data.items() >= {**IN_GARAGE, "reason": "disarmed"}.items()
    assert find_device(hass, GARAGE) is None
    assert not [e for e in registry.entities.values() if e.unique_id.startswith(GARAGE)]
    assert ir.async_get(hass).async_get_issue(DOMAIN, issue) is None
    # The rest stays armed.
    assert entry.runtime_data.engine.status is Status.ARMED_AWAY
    assert entry.runtime_data.house.incidents == {}
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert hass_storage[STORE_KEY]["data"]["partitions"].keys() == {CELLAR}


async def test_delete_a_partition_while_the_house_needs_the_siren(
    hass: HomeAssistant,
    house: dict[str, str], delete: Callable[..., None],
    siren: dict[str, list[ServiceCall]],
) -> None:
    entry = await setup_three(hass, house, **{CONF_SIREN: SIREN})
    await set_state(hass, WATER, "on")
    entry.runtime_data.arm(Mode.AWAY, GARAGE)
    entry.runtime_data.trigger(GARAGE)
    await hass.async_block_till_done()
    delete(entry, GARAGE)
    await hass.async_block_till_done()
    assert siren["turn_off"] == []
    assert [i.kind for i in entry.runtime_data.house.incidents.values()] == [Kind.WATER]


async def test_a_partition_brings_its_device_and_takes_it_along(
    hass: HomeAssistant, house: dict[str, str], delete: Callable[..., None]
) -> None:
    """The rules dynamic-devices and stale-devices, without a restart."""
    entry = await setup_alarm(hass, make_options(house))

    def devices_and_entities() -> tuple[int, int]:
        return (
            len(dr.async_entries_for_config_entry(dr.async_get(hass), "alarm")),
            len(er.async_entries_for_config_entry(er.async_get(hass), "alarm")),
        )

    assert devices_and_entities() == (1, 14)
    flows = hass.config_entries.subentries
    form = await flows.async_init((entry.entry_id, "partition"), context={"source": "user"})
    await flows.async_configure(
        form["flow_id"],
        {CONF_NAME: "Test Garage", CONF_ARMED_BY: "hand", CONF_PERIMETER_SENSORS: [GATE]},
    )
    await hass.async_block_till_done()
    assert devices_and_entities() == (2, 22)
    (key,) = entry.subentries
    assert find_device(hass, key) is not None
    delete(entry, key)
    await hass.async_block_till_done()
    assert devices_and_entities() == (1, 14)
    assert find_device(hass, key) is None
    assert hass.states.get("alarm_control_panel.test_garage") is None


async def test_add_and_rename_a_partition(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    options = make_options(house, **{CONF_INTRUSION_RECIPIENTS: [phones["a"].device_id]})
    entry = await setup_alarm(hass, options)
    await arm_away(hass, freezer)
    await set_state(hass, CELLAR_WINDOW, "on")
    cellar = make_partition(CELLAR, "Test Cellar", [CELLAR_WINDOW])
    hass.config_entries.async_add_subentry(
        entry,
        ConfigSubentry(
            data=MappingProxyType(dict(cellar["data"])),
            subentry_id=CELLAR,
            subentry_type=cellar["subentry_type"],
            title=cellar["title"],
            unique_id=None,
        ),
    )
    await hass.async_block_till_done()
    # It follows the locked door, and the open window is named.
    house_state = entry.runtime_data.house
    assert house_state.main.status is Status.ARMED_AWAY
    assert house_state.partitions[CELLAR].status is Status.ARMING
    assert [message for _, message in pushes(phones["a"])] == [
        "Test Cellar: Left out until closed: test_cellar_window."
    ]
    await later(hass, freezer, 31)
    assert entry.runtime_data.house.partitions[CELLAR].status is Status.ARMED_AWAY

    hass.config_entries.async_update_subentry(entry, entry.subentries[CELLAR], title="Basement")
    await hass.async_block_till_done()
    device = find_device(hass, CELLAR)
    assert device is not None and device.name == "Basement"
    assert entry.runtime_data.house.partitions[CELLAR].status is Status.ARMED_AWAY
    assert len(phones["a"].calls) == 1


async def test_move_an_open_window_while_armed(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    entry = await setup_three(hass, house, phones)
    await set_state(hass, WINDOW_B, "on")
    await panel(hass, "alarm_arm_away", GARAGE)
    await arm_away(hass, freezer)
    phones["a"].calls.clear()
    # The form only takes a sensor that was given up before, so two steps.
    options = {**entry.options, CONF_PERIMETER_SENSORS: [WINDOW_A]}
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.async_block_till_done()
    garage = entry.subentries[GARAGE]
    sensors = [house[GATE], house[WINDOW_B]]
    hass.config_entries.async_update_subentry(
        entry, garage, data={**garage.data, CONF_PERIMETER_SENSORS: sensors}
    )
    await hass.async_block_till_done()
    assert panels(hass) == ["armed_away"] * 3
    assert [message for _, message in pushes(phones["a"])] == [
        "Test Garage: Left out until closed: Kitchen window."
    ]
    await set_state(hass, WINDOW_B, "off")
    await set_state(hass, WINDOW_B, "on")
    assert panels(hass) == ["armed_away", "armed_away", "triggered"]


async def test_standby_home_window_and_restart(
    hass: HomeAssistant, house: dict[str, str], freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to("2026-01-10 20:00:00+00:00")
    await hass.config.async_set_time_zone("UTC")
    window = {CONF_HOME_WINDOW_START: "22:00:00", CONF_HOME_WINDOW_END: "06:00:00"}
    entry = await setup_three(hass, house, **window)
    await set_state(hass, PERSON_A, "home")
    await set_state(hass, LOCK, "locked")

    def shown() -> list[str]:
        states = (hass.states.get(entity(hass, "sensor", "status", o)) for o in ("alarm", CELLAR))
        return [state.state for state in states if state]

    assert shown() == ["standby"] * 2
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert shown() == ["standby"] * 2
    await later(hass, freezer, 2 * 3600 + 1)
    assert shown() == ["armed_home"] * 2
    # Down over the end of the window.
    assert await hass.config_entries.async_unload(entry.entry_id)
    freezer.tick(timedelta(hours=9))
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert shown() == ["standby"] * 2
    await set_state(hass, PERSON_A, "not_home")
    assert shown() == ["arming"] * 2


async def test_strict_unlock_with_a_follower(
    hass: HomeAssistant, house: dict[str, str], freezer: FrozenDateTimeFactory
) -> None:
    entry = await setup_three(hass, house, **{CONF_STRICT_UNLOCK: True})
    await arm_away(hass, freezer)
    await set_state(hass, LOCK, "unlocked")
    assert panels(hass)[:2] == ["pending", "armed_away"]
    # Over a restart too.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert panels(hass)[:2] == ["pending", "armed_away"]
    await set_state(hass, PERSON_A, "home")
    assert panels(hass)[:2] == ["disarmed", "disarmed"]


async def test_missing_sensor_of_a_partition(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    a, b = phones["a"], phones["b"]
    own = {CONF_INTRUSION_RECIPIENTS: [b.device_id]}
    await setup_three(hass, house, phones, garage=own)
    faults = async_capture_events(hass, EVENT_FAULT)
    er.async_get(hass).async_remove(GATE)
    hass.states.async_remove(GATE)
    await hass.async_block_till_done()
    await later(hass, freezer, 61)
    issue = ir.async_get(hass).async_get_issue(DOMAIN, "missing_entities")
    assert issue is not None and issue.translation_placeholders == {"entities": GATE}
    assert [event.data for event in faults] == [
        {"entity_id": GATE, "reason": "missing", **IN_GARAGE}
    ]
    assert a.calls == []
    assert b.calls[0].data["message"].startswith("No longer in Home Assistant: Garage gate.")


async def test_fault_and_outage_of_a_partition(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    own = {CONF_INTRUSION_RECIPIENTS: [phones["b"].device_id]}
    own["outage_alarm_sensors"] = []
    await setup_three(hass, house, phones, garage=own)
    await panel(hass, "alarm_arm_away", GARAGE)
    await later(hass, freezer, 31)
    await set_state(hass, GATE, "unavailable")
    await later(hass, freezer, 301)
    assert phones["a"].calls == []
    assert pushes(phones["b"])[-1][0] == "⚠️ Fault: Garage gate"


async def test_outage_alarm_of_a_partition(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    own = {"outage_alarm_sensors": [house[GATE]]}
    entry = await setup_three(hass, house, phones, garage=own)
    await panel(hass, "alarm_arm_away", GARAGE)
    await later(hass, freezer, 31)
    await set_state(hass, GATE, "unavailable")
    await later(hass, freezer, 301)
    assert panels(hass)[2] == "triggered"
    time = alarm_time(entry, GARAGE)
    assert pushes(phones["a"])[-1][1] == (
        f"Garage gate stopped answering while Test Garage is armed (alarm at {time}). "
        "At home: nobody."
    )


async def test_actions_take_a_panel(
    hass: HomeAssistant, house: dict[str, str], siren: dict[str, list[ServiceCall]]
) -> None:
    entry = await setup_three(hass, house)
    alarm = entry.runtime_data
    garage = entity(hass, "alarm_control_panel", "panel", GARAGE)
    main = entity(hass, "alarm_control_panel", "panel")

    async def call(service: str, **data: Any) -> None:
        await hass.services.async_call(DOMAIN, service, data, blocking=True)

    def active() -> list[tuple[str, Kind]]:
        return [(i.partition, i.kind) for i in alarm.house.incidents.values()]

    await call("test_alarm", kind="intrusion_away", panel=garage)
    await call("test_alarm", kind="intrusion_away", panel=main)
    # Only break-ins belong to a partition.
    await call("test_alarm", kind="smoke", panel=garage)
    assert active() == [(MAIN, Kind.INTRUSION), (MAIN, Kind.SMOKE), (GARAGE, Kind.INTRUSION)]
    await call("acknowledge", panel=garage)
    assert active() == [(MAIN, Kind.INTRUSION), (MAIN, Kind.SMOKE)]
    await call("test_alarm", kind="intrusion_home", panel=garage)
    await call("acknowledge")
    assert active() == []

    for wrong in (LOCK, "alarm_control_panel.gone", entity(hass, "sensor", "status", GARAGE)):
        for service, data in (("acknowledge", {}), ("test_alarm", {"kind": "intrusion_home"})):
            with pytest.raises(ServiceValidationError) as error:
                await call(service, panel=wrong, **data)
            assert error.value.translation_key == "unknown_panel"
            assert error.value.translation_placeholders == {"entity_id": wrong}


async def test_the_code_counts_on_every_panel(hass: HomeAssistant, house: dict[str, str]) -> None:
    code = {CONF_CODE_HASH: hash_code("4711"), CONF_CODE_FORMAT: "number"}
    await setup_three(hass, house, **code)
    await panel(hass, "alarm_arm_home", GARAGE)
    for _ in range(3):
        with pytest.raises(ServiceValidationError):
            await panel(hass, "alarm_disarm", GARAGE, code="1234")
    # Locked on all of them.
    with pytest.raises(ServiceValidationError) as error:
        await panel(hass, "alarm_disarm", "alarm", code="4711")
    assert error.value.translation_key == "code_locked"


async def test_siren_switches_per_partition(
    hass: HomeAssistant, house: dict[str, str], siren: dict[str, list[ServiceCall]]
) -> None:
    entry = await setup_three(hass, house, **{CONF_SIREN: SIREN})
    switch = entity(hass, "switch", "siren_home", GARAGE)
    await hass.services.async_call("switch", "turn_on", {ATTR_ENTITY_ID: switch}, blocking=True)
    for owner, state in (("alarm", "off"), (GARAGE, "on")):
        found = hass.states.get(entity(hass, "switch", "siren_home", owner))
        assert found is not None and found.state == state
    entry.runtime_data.arm(Mode.HOME, GARAGE)
    entry.runtime_data.trigger(GARAGE)
    await hass.async_block_till_done()
    assert len(siren["turn_on"]) == 1
    await hass.services.async_call("switch", "turn_off", {ATTR_ENTITY_ID: switch}, blocking=True)
    assert entry.runtime_data.house.partitions[GARAGE].siren_enabled[Mode.HOME] is False


async def test_diagnostics_without_names(
    hass: HomeAssistant, house: dict[str, str], phones: dict[str, TestPhone]
) -> None:
    own = {CONF_INTRUSION_RECIPIENTS: [phones["b"].device_id]}
    entry = await setup_three(hass, house, phones, garage=own)
    entry.runtime_data.trigger(GARAGE)
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    cellar, garage = diagnostics["partitions"]
    assert cellar["options"][CONF_ARMED_BY] == "main"
    assert garage["options"][CONF_INTRUSION_RECIPIENTS] == 1
    assert garage["state"]["status"] == "triggered"
    assert garage["state"]["sensors"] == {GATE: "closed"}
    text = json.dumps(diagnostics)
    # Also not as the level of its MQTT topics.
    for name in ("Test Garage", "Test Cellar", '"test_garage"', '"test_cellar"'):
        assert name not in text
    assert next(iter(entry.runtime_data.house.incidents.values())).token not in text


async def test_state_survives_a_reload_and_the_old_version(
    hass: HomeAssistant,
    house: dict[str, str],
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    entry = await setup_three(hass, house)
    await arm_away(hass, freezer)
    await panel(hass, "alarm_arm_vacation", GARAGE)
    await later(hass, freezer, 31)
    assert await hass.config_entries.async_unload(entry.entry_id)
    stored = deepcopy(hass_storage[STORE_KEY]["data"])
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert panels(hass) == ["armed_away", "armed_away", "armed_vacation"]
    # The part an older version reads has the same format as before.
    assert stored["engine"]["format"] == 1
    assert stored["engine"]["status"] == "armed_away"


async def test_add_and_change_by_form(
    hass: HomeAssistant, house: dict[str, str], phones: dict[str, TestPhone]
) -> None:
    entry = await setup_alarm(hass, make_options(house))
    flows = hass.config_entries.subentries

    async def start() -> dict[str, Any]:
        result = await flows.async_init((entry.entry_id, "partition"), context={"source": "user"})
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "user"
        return dict(result)

    result = await start()
    entered: dict[str, Any] = {
        CONF_NAME: " Test Garage ",
        CONF_ARMED_BY: "hand",
        CONF_PERIMETER_SENSORS: [GATE],
    }
    for changes, errors in (
        ({CONF_NAME: "  "}, {CONF_NAME: "name_missing"}),
        ({CONF_NAME: TITLE.lower()}, {CONF_NAME: "name_taken"}),
        ({CONF_PERIMETER_SENSORS: []}, {"base": "no_sensors"}),
        ({"entry_sensors": [GATE]}, {"base": "duplicate_sensor"}),
        ({CONF_PERIMETER_SENSORS: [GATE, WINDOW_B, WATER]}, {"base": "sensor_elsewhere"}),
    ):
        result = dict(await flows.async_configure(result["flow_id"], {**entered, **changes}))
        assert result["errors"] == errors
    assert result["description_placeholders"] == {"taken": "Kitchen window, Washing machine sensor"}
    result = dict(await flows.async_configure(result["flow_id"], entered))
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    (subentry,) = entry.subentries.values()
    assert subentry.title == "Test Garage"
    assert subentry.data[CONF_PERIMETER_SENSORS] == [house[GATE]]
    assert CONF_NAME not in subentry.data
    assert hass.states.get("alarm_control_panel.test_garage") is not None

    # The name is taken now, and the sensor too: also in the options.
    result = await start()
    result = dict(await flows.async_configure(result["flow_id"], entered | {CONF_NAME: "test garage"}))
    assert result["errors"] == {CONF_NAME: "name_taken"}
    flows.async_abort(result["flow_id"])
    menu = await hass.config_entries.options.async_init(entry.entry_id)
    form = await hass.config_entries.options.async_configure(
        menu["flow_id"], {"next_step_id": "sensors"}
    )
    form = await hass.config_entries.options.async_configure(
        form["flow_id"], {CONF_PERIMETER_SENSORS: [WINDOW_A, GATE]}
    )
    assert form["errors"] == {"base": "sensor_elsewhere"}
    assert form["description_placeholders"] == {"taken": "Garage gate"}
    form = await entry.start_reconfigure_flow(hass)
    form = await hass.config_entries.flow.async_configure(
        form["flow_id"], {"lock": LOCK, CONF_PERIMETER_SENSORS: [GATE]}
    )
    assert form["errors"] == {"base": "sensor_elsewhere"}


async def test_every_field_of_a_partition_has_texts(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    entry = await setup_three(hass, house)
    flows = hass.config_entries.subentries
    steps = json.loads(STRINGS.read_text())["config_subentries"]["partition"]["step"]
    context = {"source": "reconfigure", "subentry_id": GARAGE}
    menu = await flows.async_init((entry.entry_id, "partition"), context=context)
    assert menu["menu_options"] == list(steps["reconfigure"]["menu_options"])
    assert set(steps) == {"user", "reconfigure", *menu["menu_options"]}
    forms = [await flows.async_init((entry.entry_id, "partition"), context={"source": "user"})]
    for step in menu["menu_options"]:
        menu = await flows.async_init((entry.entry_id, "partition"), context=context)
        forms.append(await flows.async_configure(menu["flow_id"], {"next_step_id": step}))
    for form in forms:
        texts = steps[form["step_id"]]
        fields = {str(field): value for field, value in form["data_schema"].schema.items()}
        sections = {key: value for key, value in fields.items() if isinstance(value, section)}
        assert set(texts.get("data", {})) == set(fields) - set(sections)
        assert set(texts.get("sections", {})) == set(sections)
        for key, value in sections.items():
            assert set(texts["sections"][key]["data"]) == {str(f) for f in value.schema.schema}


async def _change(
    hass: HomeAssistant, entry: MockConfigEntry, step: str, user_input: dict[str, Any]
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Change the garage in one section; return the form and the result."""
    flows = hass.config_entries.subentries
    menu = await flows.async_init(
        (entry.entry_id, "partition"), context={"source": "reconfigure", "subentry_id": GARAGE}
    )
    assert menu["type"] is FlowResultType.MENU
    assert step in menu["menu_options"]
    form = await flows.async_configure(menu["flow_id"], {"next_step_id": step})
    assert form["type"] is FlowResultType.FORM
    result = await flows.async_configure(form["flow_id"], user_input)
    await hass.async_block_till_done()
    return dict(form), dict(result)


def _suggested(form: dict[str, Any]) -> dict[str, Any]:
    return {
        str(field): (field.description or {}).get("suggested_value")
        for field in form["data_schema"].schema
    }


async def test_change_a_partition_by_form(
    hass: HomeAssistant, house: dict[str, str], phones: dict[str, TestPhone]
) -> None:
    entry = await setup_three(hass, house, phones)

    form, result = await _change(
        hass,
        entry,
        "sensors",
        {
            CONF_NAME: "Test Shed ",
            CONF_ARMED_BY: "main",
            CONF_PERIMETER_SENSORS: [GATE],
            "interior_sensors": ["binary_sensor.test_shed_motion"],
        },
    )
    assert _suggested(form)[CONF_NAME] == "Test Garage"
    assert _suggested(form)[CONF_PERIMETER_SENSORS] == [GATE]
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reconfigure_successful"
    garage = entry.subentries[GARAGE]
    assert garage.title == "Test Shed"
    assert garage.data[CONF_ARMED_BY] == "main"
    assert CONF_NAME not in garage.data
    assert garage.data["away_exit_delay"] == 30

    _, result = await _change(
        hass,
        entry,
        "sensors",
        {CONF_NAME: "test cellar", CONF_ARMED_BY: "main", CONF_PERIMETER_SENSORS: [GATE]},
    )
    assert result["errors"] == {CONF_NAME: "name_taken"}

    delays = {
        "home_exit_delay": 5,
        "home_entry_delay": 6,
        "away_exit_delay": 7,
        "away_entry_delay": 8,
        "outage_alarm_sensors": [GATE],
    }
    await _change(hass, entry, "delays", delays)
    data = entry.subentries[GARAGE].data
    assert data["away_exit_delay"] == 7
    assert data["outage_alarm_sensors"] == [house[GATE]]
    assert entry.subentries[GARAGE].title == "Test Shed"

    await _change(
        hass,
        entry,
        "modes",
        {
            "not_armed_home": [GATE],
            "not_armed_night": [],
            "not_armed_away": [],
            "not_armed_vacation": [],
        },
    )
    modes = entry.subentries[GARAGE].data["sensor_modes"]
    assert modes[house[GATE]] == ["night", "away", "vacation"]

    group = {"sensors": [GATE, "binary_sensor.test_shed_motion"], "count": 2, "window": 30}
    empty: dict[str, Any] = {"sensors": [], "count": 2, "window": 60}
    _, result = await _change(
        hass, entry, "confirm", {"group_1": group, "group_2": group, "group_3": empty}
    )
    assert result["errors"] == {"base": "confirm_duplicate"}
    await _change(hass, entry, "confirm", {"group_1": group, "group_2": empty, "group_3": empty})
    (stored,) = entry.subentries[GARAGE].data["confirm_groups"]
    assert stored["sensors"] == [house[GATE], "binary_sensor.test_shed_motion"]

    a, b = phones["a"].device_id, phones["b"].device_id
    _, result = await _change(
        hass, entry, "push", {"intrusion_recipients": [a], "intrusion_acknowledgers": [b]}
    )
    assert result["errors"] == {"base": "acknowledger_not_recipient"}
    await _change(hass, entry, "push", {"intrusion_recipients": [b]})
    assert entry.subentries[GARAGE].data["intrusion_recipients"] == [b]
    engine = entry.runtime_data.house.partitions[GARAGE]
    assert engine.config.follows is True
    assert engine.config.away.exit_delay == timedelta(seconds=7)
    assert engine.config.confirm_groups[0].count == 2

    # A sensor that is given up takes its settings along.
    await _change(
        hass,
        entry,
        "sensors",
        {
            CONF_NAME: "Test Shed",
            CONF_ARMED_BY: "main",
            "interior_sensors": ["binary_sensor.test_shed_motion"],
        },
    )
    data = entry.subentries[GARAGE].data
    assert list(data["sensor_modes"]) == ["binary_sensor.test_shed_motion"]
    assert data["outage_alarm_sensors"] == []
    assert data["confirm_groups"] == []
