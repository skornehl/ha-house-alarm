"""Pushes, the push button, swiping away, retries and receipts."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.house_alarm.const import (
    CONF_CONFIRMATION,
    CONF_CONFIRM_GROUPS,
    CONF_CRITICAL,
    CONF_ENTRY_SENSORS,
    CONF_INTERIOR_SENSORS,
    CONF_INTRUSION_ACKNOWLEDGERS,
    CONF_INTRUSION_RECIPIENTS,
    CONF_OUTAGE_ALARM,
    CONF_PERIMETER_SENSORS,
    CONF_SENSOR_MODES,
    CONF_SIREN,
    CONF_SMOKE_RECIPIENTS,
    CONF_WATER_RECIPIENTS,
    EVENT_ACKNOWLEDGED,
    EVENT_FAULT,
    EVENT_OPEN_SENSORS,
    EVENT_TRIGGERED,
    EVENT_UNCONFIRMED,
)
from custom_components.house_alarm.diagnostics import async_get_config_entry_diagnostics
from custom_components.house_alarm.engine import Kind, Mode, Status
from custom_components.house_alarm.push import (
    ACK_PREFIX,
    EVENT_ACTION,
    EVENT_CLEARED,
    EVENT_RECEIVED,
    phones as find_phones,
)
from homeassistant.core import Context, EventOrigin, HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
)

from .conftest import (
    IN_HOUSE,
    DOOR,
    LOCK,
    MOTION,
    PERSON_A,
    SIREN,
    SMOKE,
    WATER,
    WINDOW_A,
    WINDOW_B,
    TestPhone,
    alarm_time,
    arm_away,
    entity,
    later,
    make_options,
    set_state,
    setup_alarm,
)


def _options(house: dict[str, str], phones: dict[str, TestPhone], **changes: Any) -> dict[str, Any]:
    both = [phones["a"].device_id, phones["b"].device_id]
    return make_options(
        house,
        **{
            CONF_INTRUSION_RECIPIENTS: both,
            CONF_WATER_RECIPIENTS: [phones["a"].device_id],
            CONF_SMOKE_RECIPIENTS: both,
            **changes,
        },
    )


def _press(
    hass: HomeAssistant, call: ServiceCall, user_id: str | None = None, **data: Any
) -> None:
    action = call.data["data"]["actions"][0]["action"]
    hass.bus.async_fire(
        EVENT_ACTION, {"action": action, **data}, EventOrigin.remote, context=Context(user_id=user_id)
    )


async def test_alarm_push_and_button(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    # Armed after the exit delay, so the alarm is a minute later: 05:08 here.
    freezer.move_to("2026-01-10T13:07:30+00:00")
    entry = await setup_alarm(hass, _options(house, phones))
    events = async_capture_events(hass, EVENT_ACKNOWLEDGED)
    await arm_away(hass, freezer)
    await set_state(hass, WINDOW_B, "on")

    a, b = phones["a"], phones["b"]
    assert len(a.calls) == len(b.calls) == 1
    push = a.calls[0].data
    incident = next(iter(entry.runtime_data.engine.incidents.values()))
    assert push["title"] == "🚔 BREAK-IN: Kitchen"
    assert push["message"] == "Kitchen window opened at 05:08. Nobody at home, door locked."
    assert push["data"] == {
        "tag": f"house_alarm_{incident.id}",
        "channel": "alarm_stream",
        # iOS: through a focus, not through the silent switch (not critical).
        "push": {"interruption-level": "time-sensitive"},
        "priority": "high",
        "ttl": 0,
        "sticky": True,
        "persistent": True,
        "actions": [{"action": f"{ACK_PREFIX}{incident.token}", "title": "🔕 Alarm off"}],
    }

    hass.bus.async_fire(
        EVENT_ACTION,
        {"action": push["data"]["actions"][0]["action"], "device_id": b.app_id},
        EventOrigin.remote,
    )
    await hass.async_block_till_done()
    assert entry.runtime_data.engine.display_status == "acknowledged"
    # Taken away on both phones, then who acknowledged it.
    for phone in (a, b):
        clear, info = phone.calls[1].data, phone.calls[2].data
        assert clear == {
            "message": "clear_notification",
            "data": {"tag": f"house_alarm_{incident.id}"},
        }
        assert info["title"] == "🔕 Alarm acknowledged"
        assert info["message"] == "Test Phone B acknowledged: 🚔 BREAK-IN: Kitchen"
    assert events[0].data == {
        "incident": incident.id,
        "kind": "intrusion",
        "by": "Test Phone B",
        "user_id": None,
        "device_id": b.device_id,
        **IN_HOUSE,
    }


async def test_german_texts_and_people(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
) -> None:
    hass.config.language = "de"
    entry = await setup_alarm(hass, _options(house, phones))
    await set_state(hass, "person.test_a", "home")
    await set_state(hass, LOCK, "locked")
    await set_state(hass, WINDOW_B, "on")
    push = phones["a"].calls[0].data
    assert push["title"] == "🕵️ Potenzieller Einbruch: Kitchen"
    assert push["message"] == (
        f"Kitchen window wurde um {alarm_time(entry)} geöffnet, die Haustür ist abgeschlossen. "
        "Zu Hause: Person A."
    )
    assert push["data"]["actions"][0]["title"] == "🔕 Alarm aus"


async def test_the_button_is_checked(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    a, b = phones["a"], phones["b"]
    entry = await setup_alarm(
        hass, _options(house, phones, **{CONF_INTRUSION_ACKNOWLEDGERS: [a.device_id]})
    )
    engine = entry.runtime_data.engine
    await arm_away(hass, freezer)
    await set_state(hass, WINDOW_B, "on")
    action = a.calls[0].data["data"]["actions"][0]["action"]

    def press(data: dict[str, Any], origin: EventOrigin, user_id: str | None = None) -> None:
        hass.bus.async_fire(EVENT_ACTION, data, origin, context=Context(user_id=user_id))

    # Not ours, a wrong token, not from a phone, a phone that may not.
    press({"action": "SOMETHING_ELSE", "device_id": a.app_id}, EventOrigin.remote)
    press({"action": f"{ACK_PREFIX}wrong", "device_id": a.app_id}, EventOrigin.remote)
    press({"action": action, "device_id": a.app_id}, EventOrigin.local)
    press({"action": action, "device_id": b.app_id}, EventOrigin.remote)
    press({"action": action}, EventOrigin.remote, user_id=b.user_id)
    press({"action": action}, EventOrigin.remote)
    await hass.async_block_till_done()
    assert engine.status is Status.TRIGGERED

    # Without a device ID the user of the app's registration decides.
    press({"action": action}, EventOrigin.remote, user_id=a.user_id)
    await hass.async_block_till_done()
    assert engine.display_status == "acknowledged"

    # The same button again does nothing.
    calls = len(a.calls)
    press({"action": action, "device_id": a.app_id}, EventOrigin.remote)
    await hass.async_block_till_done()
    assert len(a.calls) == calls


async def test_a_phone_cannot_claim_to_be_another_one(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """The app sends the device ID itself, Home Assistant adds whose phone it is."""
    a, b = phones["a"], phones["b"]
    entry = await setup_alarm(
        hass, _options(house, phones, **{CONF_INTRUSION_ACKNOWLEDGERS: [a.device_id]})
    )
    await arm_away(hass, freezer)
    await set_state(hass, WINDOW_B, "on")
    _press(hass, b.calls[0], device_id=a.app_id, user_id=b.user_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.engine.status is Status.TRIGGERED
    assert "claims to be Test Phone A, but another user sent it" in caplog.text
    assert b.user_id not in caplog.text

    _press(hass, a.calls[0], device_id=a.app_id, user_id=a.user_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.engine.display_status == "acknowledged"


@pytest.mark.parametrize(
    ("device_id", "works"),
    [("app", True), ("registry", True), ("unknown", True), (None, True), ("second", False), (["odd"], True)],
)
async def test_which_phone_pressed_the_button(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
    device_id: Any,
    works: bool,
) -> None:
    """Android names the phone by its own ID, and it must not fail for an odd one.

    Somebody's second phone gets the push as well, but may not acknowledge.
    """
    a, b = phones["a"], phones["b"]
    (app,) = [e for e in hass.config_entries.async_entries("mobile_app") if e.title == "Test Phone B"]
    hass.config_entries.async_update_entry(app, data={**app.data, "user_id": a.user_id})
    entry = await setup_alarm(
        hass, _options(house, phones, **{CONF_INTRUSION_ACKNOWLEDGERS: [a.device_id]})
    )
    await arm_away(hass, freezer)
    await set_state(hass, WINDOW_B, "on")
    sent = {"app": a.app_id, "registry": a.device_id, "second": b.app_id}
    if not isinstance(device_id, list):
        device_id = sent.get(device_id, device_id)
    data = {} if device_id is None else {"device_id": device_id}
    _press(hass, a.calls[0], user_id=a.user_id, **data)
    await hass.async_block_till_done()
    assert (entry.runtime_data.engine.display_status == "acknowledged") is works


@pytest.mark.parametrize("case", ["no user", "changed user", "own phone"])
async def test_the_button_works_for_every_honest_phone(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
    case: str,
) -> None:
    """When in doubt, "Alarm off" has to work."""
    caplog.set_level("INFO", "custom_components.house_alarm")
    a, b = phones["a"], phones["b"]
    (app,) = [e for e in hass.config_entries.async_entries("mobile_app") if e.title == "Test Phone A"]
    if case == "no user":
        # Nobody knows whose phone it is.
        data = {key: value for key, value in app.data.items() if key != "user_id"}
        hass.config_entries.async_update_entry(app, data=data)
    allowed = [a.device_id, b.device_id] if case == "own phone" else [a.device_id]
    entry = await setup_alarm(
        hass, _options(house, phones, **{CONF_INTRUSION_ACKNOWLEDGERS: allowed})
    )
    await arm_away(hass, freezer)
    await set_state(hass, WINDOW_B, "on")
    if case == "changed user":
        # Signed in as somebody else while the alarm is on.
        hass.config_entries.async_update_entry(app, data={**app.data, "user_id": b.user_id})
    _press(hass, a.calls[0], device_id=a.app_id, user_id=b.user_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.engine.display_status == "acknowledged"
    assert ("Nobody knows whose phone Test Phone A is" in caplog.text) is (case == "no user")


CRITICAL = {
    "interruption-level": "critical",
    "sound": {"name": "default", "critical": 1, "volume": 1.0},
}
NORMAL = {"interruption-level": "time-sensitive"}


async def test_critical_pushes_for_iphones(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    """When an alarm starts, and when it starts again. iPhones replace no critical push."""
    await setup_alarm(hass, _options(house, phones, **{CONF_CRITICAL: ["intrusion"]}))
    a = phones["a"]
    ios = lambda: [call.data["data"]["push"] for call in a.calls]  # noqa: E731
    await arm_away(hass, freezer)
    await set_state(hass, WINDOW_B, "on")
    await set_state(hass, WINDOW_A, "on")
    await set_state(hass, LOCK, "unlocked")
    assert ios() == [CRITICAL, NORMAL, NORMAL]
    await set_state(hass, LOCK, "locked")
    await later(hass, freezer, 1000)
    await set_state(hass, MOTION, "on")
    assert ios()[3:] == [CRITICAL]
    # Not picked.
    await set_state(hass, WATER, "on")
    assert ios()[4:] == [NORMAL]
    # Nothing else is different.
    first, water = a.calls[0].data["data"], a.calls[4].data["data"]
    assert first.keys() == water.keys()
    assert (first["channel"], first["sticky"]) == ("alarm_stream", True)


async def test_critical_pushes_ring_once_without_a_receipt(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    """iPhones send no receipts: the two pushes after it would ring at full volume, too."""
    changes = {CONF_CRITICAL: ["smoke"], CONF_CONFIRMATION: True}
    await setup_alarm(hass, _options(house, phones, **changes))
    calls = phones["a"].calls
    await set_state(hass, SMOKE, "on")
    for _ in range(3):
        await later(hass, freezer, 61)
    first, *again = [call.data for call in calls]
    assert first["data"]["push"] == CRITICAL
    assert again == [{**first, "data": {**first["data"], "push": NORMAL}}] * 2


async def test_critical_push_that_failed_is_sent_critical_again(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    attempts: list[ServiceCall] = []

    async def fail(call: ServiceCall) -> None:
        attempts.append(call)
        raise HomeAssistantError("no push channel")

    hass.services.async_register("notify", phones["a"].service, fail)
    await setup_alarm(hass, _options(house, phones, **{CONF_CRITICAL: ["smoke"]}))
    await set_state(hass, SMOKE, "on")
    await later(hass, freezer, 30)
    assert [call.data["data"]["push"] for call in attempts] == [CRITICAL] * 2


@pytest.mark.parametrize("test_mode", [True, False])
async def test_tests_are_never_critical(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
    test_mode: bool,
) -> None:
    options = _options(house, phones, **{CONF_CRITICAL: [kind.value for kind in Kind]})
    alarm = (await setup_alarm(hass, options)).runtime_data
    await arm_away(hass, freezer)
    alarm.set_test_mode(test_mode)
    alarm.test_alarm(Kind.INTRUSION, None, False)
    alarm.test_alarm(Kind.SMOKE, None, False)
    if test_mode:
        await set_state(hass, WINDOW_B, "on")
        await set_state(hass, SMOKE, "on")
    await hass.async_block_till_done()
    quiet = {"sound": "none", "interruption-level": "passive"}
    expected = [quiet] * 4 if test_mode else [NORMAL] * 2
    assert [call.data["data"]["push"] for call in phones["a"].calls] == expected


async def test_swiped_away_comes_back(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    await setup_alarm(hass, _options(house, phones))
    a, b = phones["a"], phones["b"]
    await set_state(hass, WATER, "on")
    tag = a.calls[0].data["data"]["tag"]

    def cleared(data: dict[str, Any]) -> None:
        hass.bus.async_fire(EVENT_CLEARED, data, EventOrigin.remote)

    cleared({"tag": tag, "device_id": a.app_id})
    await hass.async_block_till_done()
    assert len(a.calls) == 2
    assert a.calls[1].data == a.calls[0].data
    # Not again within 2 seconds, but once they are over: it comes back.
    cleared({"tag": tag, "device_id": a.app_id})
    cleared({"tag": tag, "device_id": a.app_id})
    await hass.async_block_till_done()
    assert len(a.calls) == 2
    await later(hass, freezer, 3)
    assert len(a.calls) == 3
    assert a.calls[2].data == a.calls[0].data
    await later(hass, freezer, 3)
    cleared({"tag": tag, "device_id": a.app_id})
    await hass.async_block_till_done()
    assert len(a.calls) == 4

    # Other tags, phones that do not get water alarms, no tag at all.
    cleared({"tag": "house_alarm_unknown", "device_id": a.app_id})
    cleared({"tag": "something_else", "device_id": a.app_id})
    cleared({"tag": tag, "device_id": b.app_id})
    cleared({"device_id": a.app_id})
    await hass.async_block_till_done()
    await later(hass, freezer, 3)
    assert len(a.calls) == 4
    assert b.calls == []



async def test_no_push_comes_back_after_the_alarm(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    entry = await setup_alarm(hass, _options(house, phones))
    a = phones["a"]
    await set_state(hass, WATER, "on")
    tag = a.calls[0].data["data"]["tag"]
    for _ in range(2):
        hass.bus.async_fire(EVENT_CLEARED, {"tag": tag, "device_id": a.app_id}, EventOrigin.remote)
    await hass.async_block_till_done()
    entry.runtime_data.acknowledge(None, None)
    await hass.async_block_till_done()
    count = len(a.calls)
    await later(hass, freezer, 3)
    assert len(a.calls) == count


async def test_two_alarms_swiped_away_both_come_back(
    hass: HomeAssistant, house: dict[str, str], phones: dict[str, TestPhone]
) -> None:
    await setup_alarm(hass, _options(house, phones))
    a = phones["a"]
    await set_state(hass, WATER, "on")
    await set_state(hass, SMOKE, "on")
    tags = [call.data["data"]["tag"] for call in a.calls]
    assert len(set(tags)) == 2

    for value in tags:
        hass.bus.async_fire(
            EVENT_CLEARED, {"tag": value, "device_id": a.app_id}, EventOrigin.remote
        )
    await hass.async_block_till_done()
    assert [call.data["data"]["tag"] for call in a.calls[2:]] == tags

async def test_failed_pushes_are_tried_again(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    attempts: list[ServiceCall] = []

    async def fail(call: ServiceCall) -> None:
        attempts.append(call)
        raise HomeAssistantError("no push channel")

    hass.services.async_register("notify", phones["a"].service, fail)
    entry = await setup_alarm(hass, _options(house, phones))
    await set_state(hass, SMOKE, "on")
    assert len(attempts) == 1
    await later(hass, freezer, 30)
    assert len(attempts) == 2
    await later(hass, freezer, 120)
    assert len(attempts) == 3
    await later(hass, freezer, 600)
    assert len(attempts) == 3
    assert "failed 3 times, giving up" in caplog.text
    assert len(phones["b"].calls) == 1

    # Retries of an alarm push stop once the alarm is over.
    await set_state(hass, SMOKE, "off")
    await set_state(hass, SMOKE, "on")
    attempts.clear()
    entry.runtime_data.acknowledge(None, None)
    await hass.async_block_till_done()
    assert "Could not take the alarm push away on Test Phone A" in caplog.text
    await later(hass, freezer, 30)
    assert attempts
    assert not any("actions" in call.data.get("data", {}) for call in attempts)


async def test_receipts(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    entry = await setup_alarm(hass, _options(house, phones, **{CONF_CONFIRMATION: True}))
    a, b = phones["a"], phones["b"]
    await set_state(hass, SMOKE, "on")
    push = a.calls[0].data
    assert push["data"]["confirmation"] is True

    # Phone B confirms, phone A does not.
    hass.bus.async_fire(
        EVENT_RECEIVED, {"tag": push["data"]["tag"], "device_id": b.app_id}, EventOrigin.remote
    )
    hass.bus.async_fire(EVENT_RECEIVED, {"tag": push["data"]["tag"]}, EventOrigin.remote)
    await later(hass, freezer, 61)
    assert len(a.calls) == 2
    assert len(b.calls) == 1
    await later(hass, freezer, 61)
    assert len(a.calls) == 3
    await later(hass, freezer, 61)
    # At most twice again.
    assert len(a.calls) == 3
    assert "Test Phone A did not confirm the alarm push" in caplog.text

    # Swiped away while waiting for a receipt: the wait starts again.
    hass.bus.async_fire(
        EVENT_CLEARED, {"tag": push["data"]["tag"], "device_id": b.app_id}, EventOrigin.remote
    )
    await hass.async_block_till_done()
    hass.bus.async_fire(
        EVENT_CLEARED, {"tag": push["data"]["tag"], "device_id": b.app_id}, EventOrigin.remote
    )
    await later(hass, freezer, 3)
    hass.bus.async_fire(
        EVENT_CLEARED, {"tag": push["data"]["tag"], "device_id": b.app_id}, EventOrigin.remote
    )
    await hass.async_block_till_done()
    assert len(b.calls) == 3
    # Acknowledged: nothing is waited for any more.
    entry.runtime_data.acknowledge(None, None)
    await later(hass, freezer, 61)
    assert b.calls[-1].data["title"] == "🔕 Alarm acknowledged"


async def test_receipt_wait_ends_with_the_alarm(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    entry = await setup_alarm(hass, _options(house, phones, **{CONF_CONFIRMATION: True}))
    await set_state(hass, SMOKE, "on")
    await set_state(hass, SMOKE, "off")
    # Ended at once: "over" push, nothing sent again.
    calls = len(phones["a"].calls)
    await later(hass, freezer, 61)
    assert len(phones["a"].calls) == calls

    # Timeout after the alarm is gone (taken away without a push).
    await set_state(hass, SMOKE, "on")
    incident = next(iter(entry.runtime_data.engine.incidents))
    entry.runtime_data.engine.incidents.pop(incident)
    calls = len(phones["a"].calls)
    await later(hass, freezer, 61)
    assert len(phones["a"].calls) == calls


async def test_updates_and_endings(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    await setup_alarm(hass, _options(house, phones))
    a = phones["a"]
    await arm_away(hass, freezer)
    await set_state(hass, WINDOW_B, "on")
    # Unlocking does not end the alarm; the push says so.
    await set_state(hass, LOCK, "unlocked")
    assert a.calls[-1].data["message"].endswith("The door was unlocked during the alarm.")
    # Another sensor joins.
    await set_state(hass, WINDOW_A, "on")
    assert a.calls[-1].data["title"] == "🚔 BREAK-IN: Kitchen"
    assert "Kitchen window, test_window_a opened" in a.calls[-1].data["message"]

    # Water stays until the button, and says when nothing detects any more.
    await set_state(hass, WATER, "on")
    assert a.calls[-1].data["title"] == "🌊 Water detected: Utility room"
    await set_state(hass, WATER, "off")
    assert a.calls[-1].data["message"].endswith("No sensor detects any more.")

    # Smoke ends on its own: when it clears, or after the maximum time.
    await set_state(hass, SMOKE, "on")
    await set_state(hass, SMOKE, "off")
    assert a.calls[-1].data["title"] == "✅ Alarm over"
    assert a.calls[-1].data["message"] == "No sensor detects any more: 🧯 SMOKE ALARM: unknown"
    await set_state(hass, SMOKE, "on")
    await later(hass, freezer, 15 * 60)
    assert a.calls[-1].data["message"] == (
        "Ended after 15 min: 🧯 SMOKE ALARM: unknown test_smoke still detects!"
    )


@pytest.mark.parametrize(
    ("language", "kind", "message"),
    [
        ("en", Kind.SMOKE, "TEST – not a real alarm. Raised by hand at {time}."),
        ("en", Kind.WATER, "TEST – not a real alarm. Raised by hand at {time}."),
        ("de", Kind.SMOKE, "TEST – kein echter Alarm. Von Hand ausgelöst um {time}."),
        ("de", Kind.INTRUSION, "TEST – kein echter Alarm. Von Hand ausgelöst um {time}. Niemand zu Hause."),
    ],
)
async def test_a_test_alarm_says_it_was_raised_by_hand(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    language: str,
    kind: Kind,
    message: str,
) -> None:
    """Not "Triggered by hand detects smoke": there is no sensor."""
    hass.config.language = language
    entry = await setup_alarm(hass, _options(house, phones))
    entry.runtime_data.test_alarm(kind, Mode.AWAY, False)
    await hass.async_block_till_done()
    incident = next(iter(entry.runtime_data.house.incidents.values()))
    time = dt_util.as_local(incident.started).strftime("%H:%M")
    assert phones["a"].calls[-1].data["message"] == message.format(time=time)


async def test_disarm_ends_the_alarm(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
) -> None:
    entry = await setup_alarm(hass, _options(house, phones))
    entry.runtime_data.trigger()
    await hass.async_block_till_done()
    push = phones["a"].calls[0].data
    assert push["title"] == "🚔 BREAK-IN: unknown"
    assert push["message"] == f"Raised by hand at {alarm_time(entry)}. Nobody at home."
    entry.runtime_data.disarm()
    await hass.async_block_till_done()
    assert phones["a"].calls[-1].data["message"] == "Disarmed: 🚔 BREAK-IN: unknown"


async def test_warnings_and_faults(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    await setup_alarm(hass, _options(house, phones))
    a, b = phones["a"], phones["b"]
    await set_state(hass, WINDOW_A, "on")
    await set_state(hass, DOOR, "unavailable")
    await set_state(hass, LOCK, "locked")
    assert a.calls[-1].data == {
        "title": "⚠️ Armed with open sensors",
        "message": "Left out until closed: test_window_a. Not answering: Front door contact.",
    }
    await set_state(hass, LOCK, "jammed")
    assert a.calls[-1].data == {
        "title": "⚠️ Fault: Front door lock",
        "message": "Front door lock is jammed.",
    }
    # Water faults go to the water recipients only.
    calls_b = len(b.calls)
    await set_state(hass, WATER, "unavailable")
    await later(hass, freezer, 5 * 60 + 1)
    # The fault timer was planned again when the exit delay ended.
    await later(hass, freezer, 1)
    assert a.calls[-1].data == {
        "title": "⚠️ Fault: Washing machine sensor",
        "message": "Washing machine sensor (Utility room) has not answered for 5 min.",
    }
    assert len(b.calls) == calls_b


async def test_window_opened_while_leaving(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    entry = await setup_alarm(hass, _options(house, phones))
    events = async_capture_events(hass, EVENT_OPEN_SENSORS)
    a = phones["a"]
    await set_state(hass, WINDOW_A, "on")
    await set_state(hass, LOCK, "locked")
    await set_state(hass, WINDOW_B, "on")
    await set_state(hass, MOTION, "on")
    # The front door on the way out: closed again in time.
    await set_state(hass, DOOR, "on")
    await set_state(hass, DOOR, "off")
    assert [call.data["message"] for call in a.calls] == ["Left out until closed: test_window_a."]
    await later(hass, freezer, 31)
    assert entry.runtime_data.engine.status is Status.ARMED_AWAY
    # Only what was not named before, and no motion.
    assert a.calls[-1].data["title"] == "⚠️ Armed with open sensors"
    assert [call.data["message"] for call in a.calls[1:]] == [
        "Left out until closed: Kitchen window."
    ]
    assert [event.data["open"] for event in events] == [[WINDOW_A], [WINDOW_B]]


async def test_bedroom_window_open_at_home(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    # The window may be open while someone is at home.
    options = _options(
        house, phones, **{CONF_SENSOR_MODES: {house[WINDOW_B]: ["away", "vacation"]}}
    )
    entry = await setup_alarm(hass, options)
    a = phones["a"]
    await set_state(hass, PERSON_A, "home")
    await set_state(hass, LOCK, "locked")
    await set_state(hass, WINDOW_B, "on")
    assert entry.runtime_data.engine.status is Status.ARMED_HOME
    assert a.calls == []
    # Nobody at home any more: left out, and the push says so.
    await set_state(hass, PERSON_A, "not_home")
    assert entry.runtime_data.engine.status is Status.ARMED_AWAY
    assert a.calls[-1].data == {
        "title": "⚠️ Armed with open sensors",
        "message": "Left out until closed: Kitchen window.",
    }

    # Not again while it stays open, also over a restart.
    await set_state(hass, PERSON_A, "home")
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    await set_state(hass, PERSON_A, "not_home")
    await set_state(hass, PERSON_A, "home")
    assert len(a.calls) == 1

    # Locked again at home, then the option is taken back: it counts and is named.
    await set_state(hass, LOCK, "unlocked")
    await set_state(hass, LOCK, "locked")
    assert len(a.calls) == 1
    hass.config_entries.async_update_entry(entry, options=_options(house, phones))
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.engine.status is Status.ARMED_HOME
    assert len(a.calls) == 2
    assert a.calls[-1].data["message"] == "Left out until closed: Kitchen window."
    await set_state(hass, WINDOW_B, "off")
    await set_state(hass, WINDOW_B, "on")
    assert a.calls[-1].data["title"] == "🕵️ Possible break-in: Kitchen"


@pytest.mark.parametrize(
    ("device_class", "named"),
    [("window", True), (None, True), ("motion", False), ("occupancy", False)],
)
async def test_inside_sensor_that_is_on_when_the_last_one_leaves(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    device_class: str | None,
    named: bool,
) -> None:
    options = _options(
        house, phones, **{CONF_PERIMETER_SENSORS: [], CONF_INTERIOR_SENSORS: [WINDOW_A]}
    )
    # Only a state, no registry entry: the class is known once it is there.
    attributes = {"device_class": device_class} if device_class else {}
    hass.states.async_set(WINDOW_A, "on", attributes)
    await setup_alarm(hass, options)
    a = phones["a"]
    await set_state(hass, PERSON_A, "home")
    await set_state(hass, LOCK, "locked")
    assert a.calls == []
    await set_state(hass, PERSON_A, "not_home")
    assert [call.data["title"] for call in a.calls] == ["⚠️ Armed with open sensors"] * named


async def test_inside_window_with_a_registry_entry(
    hass: HomeAssistant, house: dict[str, str], phones: dict[str, TestPhone]
) -> None:
    # The class the user picked wins over the one of the integration.
    registry = er.async_get(hass)
    registry.async_update_entity(
        WINDOW_B, device_class="window", original_device_class="vibration"
    )
    options = _options(
        house,
        phones,
        **{CONF_PERIMETER_SENSORS: [], CONF_INTERIOR_SENSORS: [house[WINDOW_B], house[DOOR]]},
        **{CONF_ENTRY_SENSORS: []},
    )
    registry.async_update_entity(DOOR, original_device_class="motion")
    entry = await setup_alarm(hass, options)
    assert entry.runtime_data.engine.config.self_clearing == {house[DOOR]}


async def test_sensor_that_stops_answering(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    siren: dict[str, list[ServiceCall]],
    freezer: FrozenDateTimeFactory,
) -> None:
    changes = {
        CONF_OUTAGE_ALARM: [house[WINDOW_B], WINDOW_A],
        CONF_SIREN: SIREN,
        # A text of the user that says "open".
        "intrusion_home_message": "{sensor} is open!",
    }
    entry = await setup_alarm(hass, _options(house, phones, **changes))
    triggered = async_capture_events(hass, EVENT_TRIGGERED)
    faults = async_capture_events(hass, EVENT_FAULT)
    a = phones["a"]
    await arm_away(hass, freezer)
    await set_state(hass, WINDOW_B, "unavailable")
    await later(hass, freezer, 301)
    push = a.calls[-1].data
    assert push["title"] == "🚔 BREAK-IN: Kitchen"
    assert push["message"] == (
        f"Kitchen window stopped answering while armed (alarm at {alarm_time(entry)}). Nobody at home."
    )
    assert push["data"]["channel"] == "alarm_stream"
    assert len(siren["turn_on"]) == 1
    assert triggered[-1].data["sensors"] == triggered[-1].data["unavailable"] == [WINDOW_B]
    assert faults == []

    # At home, and another window opens during the alarm: the text of the user
    # for what opened, the rest is named as not answering.
    entry.runtime_data.disarm()
    await set_state(hass, PERSON_A, "home")
    await set_state(hass, WINDOW_B, "off")
    entry.runtime_data.arm(Mode.HOME)
    await set_state(hass, WINDOW_B, "unavailable")
    await later(hass, freezer, 301)
    assert a.calls[-1].data["message"] == (
        f"Kitchen window stopped answering while armed (alarm at {alarm_time(entry)}). At home: Person A."
    )
    await set_state(hass, WINDOW_A, "on")
    assert a.calls[-1].data["message"] == (
        "test_window_a is open! Not answering: Kitchen window."
    )


async def test_reloaded_integration_of_a_sensor_is_no_alarm(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    options = _options(house, phones, **{CONF_OUTAGE_ALARM: [house[WINDOW_B]]})
    entry = await setup_alarm(hass, options)
    await arm_away(hass, freezer)
    # What Home Assistant writes when the integration is unloaded.
    hass.states.async_set(WINDOW_B, "unavailable", {"restored": True})
    await hass.async_block_till_done()
    await later(hass, freezer, 301)
    assert entry.runtime_data.engine.status is Status.ARMED_AWAY
    assert phones["a"].calls[-1].data["title"] == "⚠️ Fault: Kitchen window"

    # House Alarm itself reloads during an outage.
    await set_state(hass, WINDOW_B, "off")
    hass.states.async_set(WINDOW_B, "unavailable")
    await hass.async_block_till_done()
    await later(hass, freezer, 60)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await later(hass, freezer, 301)
    assert entry.runtime_data.engine.status is Status.ARMED_AWAY
    assert phones["a"].calls[-1].data["title"] == "⚠️ Fault: Kitchen window"


async def test_unconfirmed_sensor_sends_no_push(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    group = {"sensors": [house[WINDOW_B], WINDOW_A], "count": 2, "window": 60}
    entry = await setup_alarm(hass, _options(house, phones, **{CONF_CONFIRM_GROUPS: [group]}))
    unconfirmed = async_capture_events(hass, EVENT_UNCONFIRMED)
    await arm_away(hass, freezer)
    await set_state(hass, WINDOW_B, "on")
    assert entry.runtime_data.engine.status is Status.ARMED_AWAY
    assert phones["a"].calls == []
    data = {
        "entity_id": WINDOW_B,
        "sensor": "Kitchen window",
        "room": "Kitchen",
        "mode": "away",
        "reason": "open",
        **IN_HOUSE,
    }
    assert [event.data for event in unconfirmed] == [data]
    # In the logbook by the event entity.
    event = hass.states.get(entity(hass, "event", "alarm"))
    assert event is not None
    assert event.attributes["event_type"] == "unconfirmed"
    assert {key: event.attributes[key] for key in data} == data
    diagnostics = await async_get_config_entry_diagnostics(hass, entry)
    assert list(diagnostics["state"]["hits"]) == [WINDOW_B]

    await set_state(hass, WINDOW_A, "on")
    assert phones["a"].calls[-1].data["message"].startswith("Kitchen window, test_window_a opened")


@pytest.mark.parametrize(
    "template",
    ["Leak at {sensor[name]}", "{sensor[0][1]}", "{time:%H}", "{sensor.upper}", "{0}", "{sensor!x}"],
)
async def test_a_custom_text_that_cannot_be_filled_in_is_sent_as_it_is(
    hass: HomeAssistant, house: dict[str, str], phones: dict[str, TestPhone], template: str
) -> None:
    """Stored by an older version, which did not check them: the push goes out."""
    await setup_alarm(hass, _options(house, phones, water_message=template))
    await set_state(hass, WATER, "on")
    assert phones["a"].calls[-1].data["message"] == template


async def test_custom_texts_and_test_alarms(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
) -> None:
    entry = await setup_alarm(
        hass,
        _options(
            house,
            phones,
            water_title="Leak in {room}",
            water_message="{sensor} {unknown} {",
        ),
    )
    await set_state(hass, WATER, "on")
    push = phones["a"].calls[-1].data
    assert push["title"] == "Leak in Utility room"
    # A broken template is sent as it is.
    assert push["message"] == "{sensor} {unknown} {"

    entry.runtime_data.test_alarm(Kind.INTRUSION, Mode.HOME, False)
    await hass.async_block_till_done()
    push = phones["a"].calls[-1].data
    assert push["title"] == "🕵️ Possible break-in: unknown"
    assert push["message"].startswith("TEST – not a real alarm. Raised by hand at ")


QUIET = {
    "channel": "House Alarm Test",
    "importance": "low",
    "push": {"sound": "none", "interruption-level": "passive"},
}


def _is_quiet(call: ServiceCall) -> bool:
    data = call.data.get("data", {})
    return all(data.get(key) == value for key, value in QUIET.items())


async def test_test_mode_pushes_are_quiet(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    entry = await setup_alarm(hass, _options(house, phones, **{CONF_CONFIRMATION: True}))
    entry.runtime_data.set_test_mode(True)
    a = phones["a"]

    # Arming with an open window: the warning is quiet.
    await set_state(hass, WINDOW_A, "on")
    await arm_away(hass, freezer)
    assert a.calls[-1].data["title"] == "⚠️ Armed with open sensors"
    assert a.calls[-1].data["data"] == QUIET

    # The alarm push is quiet and otherwise the same: sticky, tag, button.
    await set_state(hass, WINDOW_B, "on")
    push = a.calls[-1]
    incident = next(iter(entry.runtime_data.engine.incidents.values()))
    assert push.data["message"].startswith("TEST – not a real alarm. ")
    assert push.data["data"] == {
        "tag": f"house_alarm_{incident.id}",
        "channel": "House Alarm Test",
        "importance": "low",
        "push": {"sound": "none", "interruption-level": "passive"},
        "priority": "high",
        "ttl": 0,
        "sticky": True,
        "persistent": True,
        "confirmation": True,
        "actions": [{"action": f"{ACK_PREFIX}{incident.token}", "title": "🔕 Alarm off"}],
    }

    # Sent again without a receipt and after swiping it away: still quiet.
    await later(hass, freezer, 61)
    hass.bus.async_fire(
        EVENT_CLEARED, {"tag": push.data["data"]["tag"], "device_id": a.app_id}, EventOrigin.remote
    )
    await hass.async_block_till_done()
    resent = [call for call in a.calls if call.data.get("data", {}).get("actions")]
    assert len(resent) == 3
    assert all(_is_quiet(call) for call in resent)

    # Acknowledged, and a fault: quiet info pushes.
    _press(hass, push, device_id=a.device_id)
    await hass.async_block_till_done()
    assert a.calls[-1].data["title"] == "🔕 Alarm acknowledged"
    assert _is_quiet(a.calls[-1])
    await set_state(hass, LOCK, "jammed")
    assert a.calls[-1].data["title"] == "⚠️ Fault: Front door lock"
    assert _is_quiet(a.calls[-1])


async def test_real_alarms_stay_loud_in_test_mode(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
) -> None:
    entry = await setup_alarm(hass, _options(house, phones))
    alarm = entry.runtime_data
    a = phones["a"]
    alarm.trigger()
    await hass.async_block_till_done()
    push = a.calls[-1]
    assert push.data["data"]["channel"] == "alarm_stream"
    assert "importance" not in push.data["data"]
    assert push.data["data"]["push"] == {"interruption-level": "time-sensitive"}

    # Test mode switched on during a real alarm: it stays loud.
    alarm.set_test_mode(True)
    hass.bus.async_fire(
        EVENT_CLEARED, {"tag": push.data["data"]["tag"], "device_id": a.app_id}, EventOrigin.remote
    )
    await hass.async_block_till_done()
    assert a.calls[-1].data == push.data
    alarm.acknowledge(None, "Person A")
    await hass.async_block_till_done()
    assert a.calls[-1].data["title"] == "🔕 Alarm acknowledged"
    assert not _is_quiet(a.calls[-1])


async def test_test_alarms_are_loud_unless_in_test_mode(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
) -> None:
    entry = await setup_alarm(hass, _options(house, phones))
    alarm = entry.runtime_data
    a = phones["a"]
    # Off: a test alarm tries the loud way.
    alarm.test_alarm(Kind.WATER, None, False)
    await hass.async_block_till_done()
    assert a.calls[-1].data["data"]["channel"] == "alarm_stream"
    # On: quiet.
    alarm.set_test_mode(True)
    alarm.test_alarm(Kind.WATER, None, False)
    await hass.async_block_till_done()
    assert _is_quiet(a.calls[-1])


class _OneEntry:
    """A device in newer versions of Home Assistant: one config entry."""

    name = name_by_user = None

    def __init__(self, entry_id: str) -> None:
        self.config_entry_id = entry_id
        self.is_composite_device = False

    @property
    def config_entries(self) -> set[str]:
        raise AssertionError("deprecated")


@pytest.mark.parametrize("kind", ["one entry", "had several", "older version"])
async def test_phone_devices_old_and_new(
    hass: HomeAssistant, phones: dict[str, TestPhone], kind: str
) -> None:
    (phone,) = [
        entry.entry_id
        for entry in hass.config_entries.async_entries("mobile_app")
        if entry.title == "Test Phone A"
    ]
    other = MockConfigEntry(domain="other")
    other.add_to_hass(hass)
    entries = {other.entry_id, phone}
    device: Any = {
        "one entry": _OneEntry(phone),
        # The ID from before the update: its first config entry is not the phone.
        "had several": SimpleNamespace(
            name="Old",
            name_by_user=None,
            config_entry_id=other.entry_id,
            is_composite_device=True,
            config_entries=entries,
        ),
        "older version": SimpleNamespace(name="Old", name_by_user=None, config_entries=entries),
    }[kind]
    with patch.object(dr.DeviceRegistry, "async_get", return_value=device):
        (found,) = find_phones(hass, ["any"])
    assert found.service == "mobile_app_test_phone_a"
    assert found.user_ids == {phones["a"].user_id}


async def test_two_apps_on_one_phone_may_have_two_users(
    hass: HomeAssistant, phones: dict[str, TestPhone]
) -> None:
    """Before Home Assistant split such devices; which app sent an event is not known."""
    entries = {entry.entry_id for entry in hass.config_entries.async_entries("mobile_app")}
    device = SimpleNamespace(name="Old", name_by_user=None, config_entries=entries)
    with patch.object(dr.DeviceRegistry, "async_get", return_value=device):
        (found,) = find_phones(hass, ["any"])
    assert found.user_ids == {phones["a"].user_id, phones["b"].user_id}


async def test_only_phones_get_pushes(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    caplog: pytest.LogCaptureFixture,
) -> None:
    other = MockConfigEntry(domain="other")
    other.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=other.entry_id, identifiers={("other", "x")}, name="Not a phone"
    )
    found = find_phones(hass, [device.id, "gone", phones["a"].device_id])
    assert [phone.name for phone in found] == ["Test Phone A"]
    assert found[0].service == "mobile_app_test_phone_a"
    assert "is not a phone with the companion app" in caplog.text
    assert "Phone gone no longer exists" in caplog.text


async def test_an_alarm_that_starts_again_is_confirmed_again(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Its push is as important as the first: twice more without a receipt."""
    await setup_alarm(hass, _options(house, phones, **{CONF_CONFIRMATION: True}))
    a = phones["a"]
    await arm_away(hass, freezer)
    await set_state(hass, WINDOW_B, "on")
    for _ in range(5):
        await later(hass, freezer, 61)
    assert len(a.calls) == 3
    await set_state(hass, WINDOW_A, "on")
    # The time is the one of now, not of the first detection.
    time = dt_util.as_local(dt_util.utcnow()).strftime("%H:%M")
    assert a.calls[-1].data["message"] == (
        f"Kitchen window, test_window_a opened at {time}. Nobody at home, door locked."
    )
    for _ in range(5):
        await later(hass, freezer, 61)
    assert len(a.calls) == 6

