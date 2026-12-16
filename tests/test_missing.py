"""The lock, sensors and other entities that vanish from Home Assistant."""
from __future__ import annotations

import logging
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
)

from custom_components.house_alarm.const import (
    CONF_INTRUSION_RECIPIENTS,
    CONF_INTRUSION_SCRIPT,
    CONF_LOCK,
    CONF_OUTAGE_ALARM,
    CONF_PERIMETER_SENSORS,
    CONF_SIREN,
    CONF_SMOKE_RECIPIENTS,
    CONF_WATER_RECIPIENTS,
    DOMAIN,
    EVENT_FAULT,
)
from custom_components.house_alarm.diagnostics import async_get_config_entry_diagnostics
from custom_components.house_alarm.engine import Status
from custom_components.house_alarm.missing import ISSUE_MISSING
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er, issue_registry as ir

from .conftest import (
    IN_HOUSE,
    HOOK,
    LOCK,
    PERSON_A,
    SIREN,
    SMOKE,
    WATER,
    WINDOW_A,
    WINDOW_B,
    TestPhone,
    arm_away,
    later,
    make_options,
    set_state,
    setup_alarm,
)

TITLE = "⚠️ Missing in Home Assistant"
FIX = "Pick them again in the settings of House Alarm."


def _options(house: dict[str, str], phones: dict[str, TestPhone], **changes: Any) -> dict[str, Any]:
    """Phone A gets break-in and water alarms, phone B smoke."""
    return make_options(
        house,
        **{
            CONF_INTRUSION_RECIPIENTS: [phones["a"].device_id],
            CONF_WATER_RECIPIENTS: [phones["a"].device_id],
            CONF_SMOKE_RECIPIENTS: [phones["b"].device_id],
            **changes,
        },
    )


async def _delete(hass: HomeAssistant, *entity_ids: str) -> None:
    """Delete entities like Home Assistant does with a device."""
    for entity_id in entity_ids:
        hass.states.async_remove(entity_id)
        er.async_get(hass).async_remove(entity_id)
    await hass.async_block_till_done()


def _messages(phone: TestPhone) -> list[str]:
    return [call.data["message"] for call in phone.calls if call.data["title"] == TITLE]


def _issue(hass: HomeAssistant) -> ir.IssueEntry | None:
    return ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_MISSING)


async def test_lock_deleted_while_armed(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    entry = await setup_alarm(hass, _options(house, phones))
    faults = async_capture_events(hass, EVENT_FAULT)
    a = phones["a"]
    await arm_away(hass, freezer)
    await _delete(hass, LOCK)
    assert entry.runtime_data.engine.status is Status.ARMED_AWAY
    assert _issue(hass) is not None
    await later(hass, freezer, 59)
    assert a.calls == []
    await later(hass, freezer, 2)
    assert _messages(a) == [
        "No longer in Home Assistant: Front door lock. Without the lock, locking the door no "
        "longer arms and unlocking no longer disarms the alarm, use the panel. " + FIX
    ]
    assert [event.data for event in faults] == [
        {"entity_id": LOCK, "reason": "missing", **IN_HOUSE}
    ]
    assert f"No longer in Home Assistant: {LOCK}" in caplog.text
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert diagnostics["missing"] == [LOCK]

    # Told once: not again after the fault delay, a reload or a restart.
    await later(hass, freezer, 600)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await later(hass, freezer, 600)
    assert len(a.calls) == 1
    # The alarm itself goes on.
    await set_state(hass, WINDOW_B, "on")
    assert entry.runtime_data.engine.status is Status.TRIGGERED


@pytest.mark.parametrize("order", ["state first", "registry first", "integration unloaded"])
@pytest.mark.parametrize("entity_id", [LOCK, WINDOW_B])
async def test_order_of_a_deletion_does_not_matter(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
    order: str,
    entity_id: str,
) -> None:
    entry = await setup_alarm(hass, _options(house, phones))
    await arm_away(hass, freezer)
    if order == "state first":
        hass.states.async_remove(entity_id)
        await hass.async_block_till_done()
    elif order == "integration unloaded":
        hass.states.async_set(entity_id, "unavailable", {"restored": True})
        await hass.async_block_till_done()
    er.async_get(hass).async_remove(entity_id)
    hass.states.async_remove(entity_id)
    await later(hass, freezer, 61)
    await later(hass, freezer, 600)
    # One push, no fault push on top, still armed.
    assert len(phones["a"].calls) == len(_messages(phones["a"])) == 1
    assert entry.runtime_data.engine.status is Status.ARMED_AWAY


@pytest.mark.parametrize("before", ["off", "on"])
async def test_late_after_a_restart_while_armed_is_no_alarm(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
    before: str,
) -> None:
    # A template without a registry entry, closed or open and left out.
    hass.states.async_set(WINDOW_A, before)
    entry = await setup_alarm(hass, _options(house, phones))
    await arm_away(hass, freezer)
    pushes = len(phones["a"].calls)
    assert await hass.config_entries.async_unload(entry.entry_id)
    hass.states.async_remove(WINDOW_A)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await later(hass, freezer, 30)
    hass.states.async_set(WINDOW_A, before)
    await hass.async_block_till_done()
    await later(hass, freezer, 600)
    assert entry.runtime_data.engine.status is Status.ARMED_AWAY
    assert len(phones["a"].calls) == pushes
    # Watched again.
    await set_state(hass, WINDOW_A, "off")
    await set_state(hass, WINDOW_A, "on")
    assert entry.runtime_data.engine.status is Status.TRIGGERED


async def test_deleted_while_home_assistant_is_off(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    entry = await setup_alarm(hass, _options(house, phones))
    assert await hass.config_entries.async_unload(entry.entry_id)
    await _delete(hass, WINDOW_B)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await later(hass, freezer, 61)
    a = phones["a"]
    assert _messages(a) == [
        "No longer in Home Assistant: Kitchen window. Missing sensors raise no alarm. " + FIX
    ]
    # It does not count as closed any more: named when locking, no fault push.
    await set_state(hass, LOCK, "locked")
    assert a.calls[-1].data["message"] == "Not answering: Kitchen window."
    await later(hass, freezer, 600)
    assert len(a.calls) == 2


async def test_several_deleted_one_after_the_other_make_one_push(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    await setup_alarm(hass, _options(house, phones))
    a, b = phones["a"], phones["b"]
    # Every deletion reloads the entry and starts the minute again.
    for entity_id in (LOCK, WINDOW_B, WATER, SMOKE):
        await _delete(hass, entity_id)
        await later(hass, freezer, 40)
        assert a.calls == b.calls == []
    await later(hass, freezer, 25)
    assert len(a.calls) == len(b.calls) == 1
    (message,) = _messages(a)
    assert message.startswith(
        "No longer in Home Assistant: Front door lock, Kitchen window, Washing machine sensor."
    )
    assert "use the panel. Missing sensors raise no alarm." in message
    # Smoke has its own phone, which hears nothing of the rest.
    assert _messages(b) == [
        "No longer in Home Assistant: test_smoke. Missing sensors raise no alarm. " + FIX
    ]
    # Something new later: the list is complete and replaces the push before.
    await _delete(hass, "binary_sensor.test_front_door")
    await later(hass, freezer, 61)
    assert len(a.calls) == 2
    assert len(b.calls) == 1
    assert "Front door contact" in _messages(a)[-1]
    assert "Kitchen window" in _messages(a)[-1]
    tags = {call.data["data"]["tag"] for call in a.calls}
    assert tags == {"house_alarm_missing"}


async def test_many_deletions_do_not_put_it_off_for_good(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    registry = er.async_get(hass)
    sensors = [
        registry.async_get_or_create("binary_sensor", "test", f"extra_{number}")
        for number in range(8)
    ]
    for sensor in sensors:
        hass.states.async_set(sensor.entity_id, "off")
    options = _options(house, phones, **{CONF_PERIMETER_SENSORS: [s.id for s in sensors]})
    await setup_alarm(hass, options)
    for sensor in sensors:
        await _delete(hass, sensor.entity_id)
        await later(hass, freezer, 45)
    # The fault delay of five minutes at the latest.
    assert len(phones["a"].calls) == 1


async def test_replaced_by_an_entity_with_the_same_id(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    entry = await setup_alarm(hass, _options(house, phones))
    await _delete(hass, LOCK)
    # Another integration brings a lock with the same entity ID.
    new = er.async_get(hass).async_get_or_create(
        "lock", "other", "new", suggested_object_id="test_door"
    )
    assert new.entity_id == LOCK
    assert new.id != house[LOCK]
    hass.states.async_set(LOCK, "locked")
    await later(hass, freezer, 61)
    # House Alarm does not follow it, so it is still missing.
    assert entry.runtime_data.engine.status is Status.DISARMED
    assert "Front door lock" in _messages(phones["a"])[0]

    with caplog.at_level(logging.INFO):
        options = {**entry.options, CONF_LOCK: new.id}
        hass.config_entries.async_update_entry(entry, options=options)
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()
    assert _issue(hass) is None
    assert "No configured entity is missing any more" in caplog.text
    assert entry.runtime_data.engine.status is Status.ARMING


async def test_restored_with_the_same_registry_id(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    entry = await setup_alarm(hass, _options(house, phones))
    await _delete(hass, WINDOW_B)
    assert _issue(hass) is not None
    back = er.async_get(hass).async_get_or_create("binary_sensor", "test", "test_window_b")
    assert back.id == house[WINDOW_B]
    hass.states.async_set(WINDOW_B, "off")
    await hass.async_block_till_done()
    # Followed again without a reload by hand, and nothing to tell.
    assert _issue(hass) is None
    await later(hass, freezer, 61)
    assert phones["a"].calls == []
    await arm_away(hass, freezer)
    await set_state(hass, WINDOW_B, "on")
    assert entry.runtime_data.engine.status is Status.TRIGGERED


async def test_entity_without_a_registry_entry_may_be_late(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    # A template of the YAML configuration that is not there yet.
    hass.states.async_remove(WINDOW_A)
    entry = await setup_alarm(hass, _options(house, phones))
    assert _issue(hass) is not None
    await later(hass, freezer, 290)
    assert phones["a"].calls == []
    hass.states.async_set(WINDOW_A, "off")
    await hass.async_block_till_done()
    assert _issue(hass) is None
    await later(hass, freezer, 600)
    assert phones["a"].calls == []
    # Followed from now on.
    await arm_away(hass, freezer)
    await set_state(hass, WINDOW_A, "on")
    assert entry.runtime_data.engine.status is Status.TRIGGERED


async def test_late_again_after_a_restart(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    hass.states.async_remove(WINDOW_A)
    entry = await setup_alarm(hass, _options(house, phones))
    await later(hass, freezer, 120)
    # Off for an hour; the wait before does not count.
    assert await hass.config_entries.async_unload(entry.entry_id)
    freezer.tick(3600)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await later(hass, freezer, 290)
    assert phones["a"].calls == []
    await later(hass, freezer, 11)
    assert len(phones["a"].calls) == 1


async def test_entity_without_a_registry_entry_that_stays_away(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    hass.states.async_remove(WINDOW_A)
    await setup_alarm(hass, _options(house, phones))
    await _delete(hass, LOCK)
    # The lock is deleted for sure, the template may still come.
    await later(hass, freezer, 61)
    assert "test_window_a" not in _messages(phones["a"])[0]
    await later(hass, freezer, 240)
    assert "Front door lock, binary_sensor.test_window_a" in _messages(phones["a"])[1]


async def test_ignored_issue_comes_back_with_something_new(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    entry = await setup_alarm(hass, _options(house, phones))
    await _delete(hass, WINDOW_B)
    ir.async_ignore_issue(hass, DOMAIN, ISSUE_MISSING, True)
    # The push does not depend on the issue.
    await later(hass, freezer, 61)
    assert len(phones["a"].calls) == 1
    # Nothing new: stays ignored.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    issue = _issue(hass)
    assert issue is not None
    assert issue.dismissed_version is not None

    await _delete(hass, LOCK)
    issue = _issue(hass)
    assert issue is not None
    assert issue.dismissed_version is None
    assert issue.translation_placeholders == {"entities": f"{WINDOW_B}, {LOCK}"}
    await later(hass, freezer, 61)
    assert "Front door lock" in _messages(phones["a"])[-1]


async def test_persons_and_siren_are_told_scripts_are_not(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    siren: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    registry = er.async_get(hass)
    ids = {}
    for entity_id in (SIREN, HOOK):
        domain, object_id = entity_id.split(".")
        # The ID is only free without a state.
        hass.states.async_remove(entity_id)
        ids[entity_id] = registry.async_get_or_create(
            domain, "test", object_id, suggested_object_id=object_id
        ).id
        hass.states.async_set(entity_id, "off")
    options = _options(
        house, phones, **{CONF_SIREN: ids[SIREN], CONF_INTRUSION_SCRIPT: ids[HOOK]}
    )
    await setup_alarm(hass, options)
    await _delete(hass, HOOK)
    await later(hass, freezer, 61)
    assert phones["a"].calls == []
    issue = _issue(hass)
    assert issue is not None
    assert issue.translation_placeholders == {"entities": HOOK}

    hass.states.async_remove(PERSON_A)
    await _delete(hass, SIREN)
    await later(hass, freezer, 61)
    assert _messages(phones["a"]) == ["No longer in Home Assistant: test siren. " + FIX]
    # Without a registry entry the person might only be late.
    await later(hass, freezer, 240)
    assert _messages(phones["a"])[-1].startswith("No longer in Home Assistant: Person A, test siren.")


async def test_quiet_in_test_mode_and_in_german(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    hass.config.language = "de"
    entry = await setup_alarm(hass, _options(house, phones))
    entry.runtime_data.set_test_mode(True)
    await _delete(hass, LOCK)
    await later(hass, freezer, 61)
    push = phones["a"].calls[-1].data
    assert push["title"] == "⚠️ Fehlt in Home Assistant"
    assert push["message"] == (
        "Nicht mehr in Home Assistant: Front door lock. Ohne das Schloss schärft Abschließen "
        "nicht mehr und Aufschließen entschärft nicht mehr, nutze das Panel. "
        "In den Einstellungen von House Alarm neu auswählen."
    )
    assert push["data"]["channel"] == "House Alarm Test"


async def test_missing_when_updating_from_a_version_that_did_not_tell(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    entry: MockConfigEntry = await setup_alarm(hass, _options(house, phones))
    assert await hass.config_entries.async_unload(entry.entry_id)
    await _delete(hass, LOCK)
    stored = hass_storage[f"{DOMAIN}.alarm"]["data"]
    del stored["missing"], stored["names"]
    assert await hass.config_entries.async_setup(entry.entry_id)
    await later(hass, freezer, 61)
    # The name is not known, so it is the entity ID.
    assert _messages(phones["a"])[0].startswith(f"No longer in Home Assistant: {LOCK}.")


@pytest.mark.parametrize("gone_before", [0, 120])
async def test_deleted_sensor_with_outage_alarm_is_no_alarm(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
    gone_before: int,
) -> None:
    options = _options(house, phones, **{CONF_OUTAGE_ALARM: [house[WINDOW_B]]})
    entry = await setup_alarm(hass, options)
    await arm_away(hass, freezer)
    if gone_before:
        # Stopped answering while armed, deleted before that raised the alarm.
        await set_state(hass, WINDOW_B, "unavailable")
        await later(hass, freezer, gone_before)
    er.async_get(hass).async_remove(WINDOW_B)
    hass.states.async_remove(WINDOW_B)
    await later(hass, freezer, 61)
    await later(hass, freezer, 900)
    assert entry.runtime_data.engine.status is Status.ARMED_AWAY
    assert len(phones["a"].calls) == len(_messages(phones["a"])) == 1
