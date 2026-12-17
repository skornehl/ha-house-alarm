"""State and commands over MQTT."""
from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from datetime import timedelta
import json
import logging
from typing import Any
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_mqtt_message,
    async_fire_time_changed,
    async_mock_service,
)

from custom_components.house_alarm.const import ARMED_BY_HAND, CONF_ARMED_BY, DOMAIN
from custom_components.house_alarm.engine import MAIN, Mode, Status
from custom_components.house_alarm.mqtt_link import MqttLink
from homeassistant.components import mqtt
from homeassistant.components.mqtt.models import DATA_MQTT
from homeassistant.const import ATTR_ENTITY_ID, CONF_NAME
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.util import dt as dt_util

from .conftest import (
    CELLAR_WINDOW,
    DOOR,
    GATE,
    LOCK,
    PERSON_A,
    entity,
    make_options,
    make_partition,
    make_user,
    set_state,
    setup_alarm,
)

CELLAR = "cellar_key"
GARAGE = "garage_key"
ON = {"mqtt_state": True, "mqtt_commands": True}
STORE_KEY = f"{DOMAIN}.alarm"


@pytest.fixture(autouse=True)
async def unload_mqtt(hass: HomeAssistant) -> AsyncIterator[None]:
    """Stop the MQTT client of the test, which leaves timers behind otherwise.

    Without the waiting time for subscriptions, as in the tests of MQTT itself.
    """
    client = "homeassistant.components.mqtt.client"
    with (
        patch(f"{client}.INITIAL_SUBSCRIBE_COOLDOWN", 0.0),
        patch(f"{client}.SUBSCRIBE_COOLDOWN", 0.0),
        patch(f"{client}.UNSUBSCRIBE_COOLDOWN", 0.0),
    ):
        yield
        await _unload_mqtt(hass)


def _stop_timer(hass: HomeAssistant) -> None:
    if (data := hass.data.get(DATA_MQTT)) is not None and (timer := data.client._misc_timer):
        # Stopped when the socket closes, which the fake client never does.
        timer.cancel()
        data.client._misc_timer = None


async def _unload_mqtt(hass: HomeAssistant) -> None:
    await hass.async_block_till_done(wait_background_tasks=True)
    _stop_timer(hass)
    for entry in hass.config_entries.async_entries("mqtt"):
        await hass.config_entries.async_unload(entry.entry_id)
    # A subscription of a client that was reloaded waits for an answer the fake
    # broker never sends: let it time out.
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=30))
    await hass.async_block_till_done()


async def setup_mqtt_house(
    hass: HomeAssistant, house: dict[str, str], *users: Any, **options: Any
) -> MockConfigEntry:
    """A house with a cellar that follows, a garage and some users."""
    entry = await setup_alarm(
        hass,
        make_options(house, **{**ON, **options}),
        partitions=(
            make_partition(CELLAR, "Test Cellar", [CELLAR_WINDOW]),
            make_partition(
                GARAGE, "Test Garage", [house[GATE]], **{CONF_ARMED_BY: ARMED_BY_HAND}
            ),
        ),
        users=users,
    )
    await hass.async_block_till_done()
    return entry


def sent(mqtt_mock: MagicMock) -> list[tuple[str, str, bool]]:
    """Return what House Alarm published: topic, payload, retained."""
    return [
        (call.args[0], call.args[1], call.args[3])
        for call in mqtt_mock.async_publish.call_args_list
        if call.args[0].startswith("house_alarm")
    ]


def results(mqtt_mock: MagicMock) -> list[dict[str, Any]]:
    """Return the answers to commands."""
    return [
        json.loads(payload)
        for topic, payload, _ in sent(mqtt_mock)
        if topic.endswith("/command/result")
    ]


def answers(publish: MagicMock) -> list[dict[str, Any]]:
    """Return the answers sent through a patched ``mqtt.async_publish``."""
    return [
        json.loads(call.args[2])
        for call in publish.call_args_list
        if call.args[1].endswith("/command/result")
    ]


async def command(
    hass: HomeAssistant, payload: Any, topic: str = "house_alarm", **kw: Any
) -> None:
    """Send a command."""
    if not isinstance(payload, str):
        payload = json.dumps(payload)
    async_fire_mqtt_message(hass, f"{topic}/command", payload, **kw)
    await hass.async_block_till_done()


async def test_the_state_goes_out_before_the_events(
    hass: HomeAssistant, house: dict[str, str], mqtt_mock: MagicMock
) -> None:
    """Whoever gets an event or the answer to a command finds the new state on the broker."""
    entry = await setup_mqtt_house(hass, house, make_user("anna", "2468"))
    states: list[str] = []

    @callback
    def look(_event: Event) -> None:
        states.append([p for t, p, _ in sent(mqtt_mock) if t == "house_alarm/state"][-1])

    for name in ("triggered", "ended"):
        hass.bus.async_listen(f"house_alarm_{name}", look)
    entry.runtime_data.trigger()
    await hass.async_block_till_done()
    await command(hass, {"command": "DISARM", "code": "2468"})
    assert states == ["triggered", "disarmed"]
    topics = [topic for topic, payload, _ in sent(mqtt_mock) if payload]
    assert topics[-2:] == ["house_alarm/state", "house_alarm/command/result"]


async def test_off_by_default(
    hass: HomeAssistant, house: dict[str, str], mqtt_mock: MagicMock
) -> None:
    with patch.object(mqtt, "async_subscribe", wraps=mqtt.async_subscribe) as subscribe:
        entry = await setup_alarm(hass, make_options(house))
        await hass.async_block_till_done()
    assert subscribe.call_args_list == []
    assert sent(mqtt_mock) == []
    await command(hass, "ARM_AWAY")
    assert entry.runtime_data.engine.status is Status.DISARMED


async def test_without_mqtt_nothing_is_subscribed(
    hass: HomeAssistant, house: dict[str, str], mock_hass_config: None, mqtt_mock_entry: Any
) -> None:
    with (
        patch.object(MqttLink, "_attach", wraps=None) as attach,
        patch.object(mqtt, "async_subscribe") as subscribe,
    ):
        entry = await setup_alarm(hass, make_options(house, **ON))
        await hass.async_block_till_done()
        attach.assert_not_called()
        subscribe.assert_not_called()
    issue = ir.async_get(hass).async_get_issue(DOMAIN, "mqtt_missing")
    assert issue is not None
    # MQTT is set up later: from then on it works, without a restart.
    mqtt_mock = await mqtt_mock_entry()
    await hass.async_block_till_done()
    assert ("house_alarm/state", "disarmed", True) in sent(mqtt_mock)
    assert ir.async_get(hass).async_get_issue(DOMAIN, "mqtt_missing") is None
    await command(hass, "ARM_AWAY")
    assert entry.runtime_data.engine.status is Status.ARMING


async def test_switched_off_with_mqtt_missing_tells_nothing(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    await setup_alarm(hass, make_options(house))
    assert ir.async_get(hass).async_get_issue(DOMAIN, "mqtt_missing") is None


async def test_state_per_partition(
    hass: HomeAssistant, house: dict[str, str], mqtt_mock: MagicMock
) -> None:
    entry = await setup_mqtt_house(hass, house, mqtt_commands=False)
    assert sorted(sent(mqtt_mock)) == [
        ("house_alarm/state", "disarmed", True),
        ("house_alarm/test_cellar/state", "disarmed", True),
        ("house_alarm/test_garage/state", "disarmed", True),
    ]
    mqtt_mock.async_publish.reset_mock()
    await set_state(hass, LOCK, "locked")
    # Only what changed, retained.
    assert sorted(sent(mqtt_mock)) == [
        ("house_alarm/state", "arming", True),
        ("house_alarm/test_cellar/state", "arming", True),
    ]
    # Commands are off.
    await command(hass, "ARM_AWAY", "house_alarm/test_garage")
    assert entry.runtime_data.house.partitions[GARAGE].status is Status.DISARMED


async def test_old_topics_are_cleared(
    hass: HomeAssistant, house: dict[str, str], delete: Callable[..., None], mqtt_mock: MagicMock
) -> None:
    entry = await setup_mqtt_house(hass, house)
    mqtt_mock.async_publish.reset_mock()
    options = {**entry.options, "mqtt_topic": "alarm/house"}
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.async_block_till_done()
    published = [(c.args[0], c.args[1], c.args[3]) for c in mqtt_mock.async_publish.call_args_list]
    assert ("house_alarm/state", "", True) in published
    assert ("house_alarm/test_garage/state", "", True) in published
    assert ("alarm/house/test_garage/state", "disarmed", True) in published
    # Deleting a partition and switching the state off clear theirs.
    mqtt_mock.async_publish.reset_mock()
    delete(entry, GARAGE)
    await hass.async_block_till_done()
    cleared = [c.args[0] for c in mqtt_mock.async_publish.call_args_list if c.args[1] == ""]
    assert cleared == ["alarm/house/test_garage/state"]
    mqtt_mock.async_publish.reset_mock()
    hass.config_entries.async_update_entry(entry, options={**entry.options, "mqtt_state": False})
    await hass.async_block_till_done()
    cleared = sorted(c.args[0] for c in mqtt_mock.async_publish.call_args_list if c.args[1] == "")
    assert cleared == ["alarm/house/state", "alarm/house/test_cellar/state"]
    assert entry.runtime_data.mqtt_topics == []
    # Also when all of it is removed.
    hass.config_entries.async_update_entry(entry, options={**entry.options, "mqtt_state": True})
    await hass.async_block_till_done()
    mqtt_mock.async_publish.reset_mock()
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    cleared = sorted(c.args[0] for c in mqtt_mock.async_publish.call_args_list if c.args[1] == "")
    assert cleared == ["alarm/house/state", "alarm/house/test_cellar/state"]


async def test_commands(
    hass: HomeAssistant,
    house: dict[str, str],
    mqtt_mock: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    entry = await setup_mqtt_house(
        hass,
        house,
        make_user("anna", "824193", "Test Anna"),
        make_user("bert", "571306", "Test Bert", rights=["arm"], partitions=[GARAGE]),
    )
    # After the setup: the logger integration of MQTT resets the levels.
    caplog.set_level(logging.DEBUG, logger="custom_components.house_alarm")
    house_alarm = entry.runtime_data.house
    garage = "house_alarm/test_garage"
    await command(hass, "arm_away", garage)
    assert house_alarm.partitions[GARAGE].status is Status.ARMING
    # An alarm, so there is something in the debug log.
    entry.runtime_data.trigger(GARAGE)
    for payload, result in (
        ("DISARM", "code_required"),
        ({"command": "DISARM", "code": "000000"}, "invalid_code"),
        ({"command": "DISARM", "code": 571306}, "not_allowed"),
        ({"command": "DISARM", "code": "824193"}, "ok"),
        ({"command": "OPEN_SESAME", "code": "824193"}, "unknown_command"),
        # Just the code: not repeated in the answer.
        ("824193", "unknown_command"),
        ({"command": "824193"}, "unknown_command"),
        ("{not json", "unknown_command"),
        ({"code": "824193"}, "unknown_command"),
        (["DISARM"], "unknown_command"),
        ("x" * 2000, "unknown_command"),
    ):
        mqtt_mock.async_publish.reset_mock()
        await command(hass, payload, garage)
        (answer,) = results(mqtt_mock)
        assert answer["result"] == result, payload
        assert set(answer) == {"command", "result"}
        if result == "unknown_command":
            assert answer["command"] is None
    assert house_alarm.partitions[GARAGE].status is Status.DISARMED
    # Who it was is on the panel, not on MQTT.
    state = hass.states.get(entity(hass, "alarm_control_panel", "panel", GARAGE))
    assert state is not None and state.attributes["changed_by"] == "Test Anna"
    published = json.dumps([call.args for call in mqtt_mock.async_publish.call_args_list])
    # The debug log of the MQTT integration itself shows every message.
    ours = "\n".join(r.getMessage() for r in caplog.records if "house_alarm" in r.name)
    assert "Effect:" in ours
    for secret in ("824193", "571306", "Test Anna", "Test Bert"):
        assert secret not in published and secret not in ours


async def test_acknowledge_and_disarm_need_a_code(
    hass: HomeAssistant, house: dict[str, str], mqtt_mock: MagicMock
) -> None:
    entry = await setup_mqtt_house(hass, house)
    alarm = entry.runtime_data
    await set_state(hass, LOCK, "locked")
    alarm.trigger()
    await hass.async_block_till_done()
    # Without users nobody on the broker may.
    for payload in ("DISARM", "ACKNOWLEDGE", {"command": "DISARM", "code": "1234"}):
        mqtt_mock.async_publish.reset_mock()
        await command(hass, payload)
        assert results(mqtt_mock) == [
            {"command": payload if isinstance(payload, str) else "DISARM", "result": "no_codes"}
        ]
    assert alarm.engine.status is Status.TRIGGERED


async def test_acknowledge_one_partition(
    hass: HomeAssistant, house: dict[str, str], mqtt_mock: MagicMock
) -> None:
    entry = await setup_mqtt_house(hass, house, make_user("anna", "1111"))
    alarm = entry.runtime_data
    alarm.arm(Mode.AWAY, GARAGE)
    alarm.trigger(GARAGE)
    alarm.trigger()
    await hass.async_block_till_done()
    await command(hass, {"command": "ACKNOWLEDGE", "code": "1111"}, "house_alarm/test_garage")
    assert {incident.partition for incident in alarm.house.incidents.values()} == {MAIN}


async def test_commands_are_cleared_from_the_broker(
    hass: HomeAssistant, house: dict[str, str], mqtt_mock: MagicMock
) -> None:
    entry = await setup_mqtt_house(hass, house, make_user("anna", "824193"))
    await set_state(hass, LOCK, "locked")
    mqtt_mock.async_publish.reset_mock()
    # Sent retained by mistake: a live subscriber gets it like any other.
    await command(hass, {"command": "DISARM", "code": "824193"})
    assert entry.runtime_data.engine.status is Status.DISARMED
    # Cleared at once, and that comes back empty without an answer or a loop.
    assert sorted(sent(mqtt_mock)) == [
        ("house_alarm/command", "", True),
        ("house_alarm/command/result", '{"command": "DISARM", "result": "ok"}', False),
        ("house_alarm/state", "disarmed", True),
        ("house_alarm/test_cellar/state", "disarmed", True),
    ]
    mqtt_mock.async_publish.reset_mock()
    await command(hass, "")
    assert sent(mqtt_mock) == []


async def test_retained_commands_are_ignored(
    hass: HomeAssistant,
    house: dict[str, str],
    mqtt_mock: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    entry = await setup_mqtt_house(hass, house)
    mqtt_mock.async_publish.reset_mock()
    await command(hass, "ARM_AWAY", retain=True)
    assert entry.runtime_data.engine.status is Status.DISARMED
    assert results(mqtt_mock) == []
    assert "Ignoring a retained command on house_alarm/command" in caplog.text
    # And it is no longer left on the broker.
    assert sent(mqtt_mock) == [("house_alarm/command", "", True)]


async def test_the_lock_counts_mqtt_too(
    hass: HomeAssistant, house: dict[str, str], mqtt_mock: MagicMock
) -> None:
    entry = await setup_mqtt_house(hass, house, make_user("anna", "1111"))
    await set_state(hass, LOCK, "locked")
    for code in ("9991", "9992"):
        await command(hass, {"command": "DISARM", "code": code})
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "alarm_control_panel",
            "alarm_disarm",
            {ATTR_ENTITY_ID: entity(hass, "alarm_control_panel", "panel"), "code": "9993"},
            blocking=True,
        )
    mqtt_mock.async_publish.reset_mock()
    await command(hass, {"command": "DISARM", "code": "1111"})
    assert results(mqtt_mock) == [{"command": "DISARM", "result": "code_locked"}]
    assert entry.runtime_data.engine.status is not Status.DISARMED


async def test_another_mode_while_armed_is_like_disarming(
    hass: HomeAssistant, house: dict[str, str], mqtt_mock: MagicMock
) -> None:
    bert = make_user("bert", "2222", rights=["arm"])
    entry = await setup_mqtt_house(hass, house, make_user("anna", "1111"), bert)
    alarm = entry.runtime_data
    await command(hass, "ARM_AWAY")
    assert alarm.engine.status is Status.ARMING
    # Home leaves the motion sensors out.
    for payload, result in (
        ("ARM_HOME", "code_required"),
        ({"command": "ARM_HOME", "code": "2222"}, "not_allowed"),
        ({"command": "ARM_AWAY", "code": "0000"}, "invalid_code"),
    ):
        mqtt_mock.async_publish.reset_mock()
        await command(hass, payload)
        assert results(mqtt_mock)[0]["result"] == result
        assert alarm.engine.mode is Mode.AWAY
    await command(hass, {"command": "ARM_HOME", "code": "1111"})
    assert alarm.engine.mode is Mode.HOME


async def test_another_mode_without_users_is_refused(
    hass: HomeAssistant, house: dict[str, str], mqtt_mock: MagicMock
) -> None:
    entry = await setup_mqtt_house(hass, house)
    await command(hass, "ARM_AWAY")
    mqtt_mock.async_publish.reset_mock()
    await command(hass, "ARM_HOME")
    assert results(mqtt_mock) == [{"command": "ARM_HOME", "result": "no_codes"}]
    assert entry.runtime_data.engine.mode is Mode.AWAY


async def test_a_failing_command_does_not_log_the_code(
    hass: HomeAssistant,
    house: dict[str, str],
    mqtt_mock: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    entry = await setup_mqtt_house(hass, house, make_user("anna", "824193"))
    with patch.object(type(entry.runtime_data), "disarm", side_effect=RuntimeError("boom")):
        await command(hass, {"command": "DISARM", "code": "824193"})
    assert results(mqtt_mock)[-1] == {"command": "DISARM", "result": "error"}
    assert "Command DISARM on house_alarm/command failed" in caplog.text
    # Nothing but the code, and something fails: not named either.
    with patch.object(MqttLink, "_async_run", side_effect=RuntimeError("boom")):
        await command(hass, "824193")
    assert results(mqtt_mock)[-1] == {"command": None, "result": "error"}
    assert "Command None on house_alarm/command failed" in caplog.text
    # Only the debug log of MQTT itself shows the messages.
    for record in caplog.records:
        if record.levelno > logging.DEBUG or "house_alarm" in record.name:
            assert "824193" not in record.getMessage() + (record.exc_text or "")


async def test_arming_with_a_code_when_asked_for(
    hass: HomeAssistant, house: dict[str, str], mqtt_mock: MagicMock
) -> None:
    entry = await setup_mqtt_house(hass, house, make_user("anna", "1111"), code_arm_required=True)
    await command(hass, "ARM_HOME")
    assert results(mqtt_mock)[-1]["result"] == "code_required"
    await command(hass, {"command": "ARM_HOME", "code": "1111"})
    assert entry.runtime_data.engine.status is Status.ARMED_HOME


async def test_arming_the_house_weakens_no_partition_without_a_code(
    hass: HomeAssistant,
    house: dict[str, str],
    mqtt_mock: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The cellar follows the house: ARM_HOME on the house would change it too."""
    entry = await setup_mqtt_house(hass, house, make_user("anna", "1111"))
    alarm = entry.runtime_data
    cellar = alarm.house.partitions[CELLAR]
    alarm.arm(Mode.AWAY, CELLAR)
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert (alarm.engine.status, cellar.status) == (Status.DISARMED, Status.ARMED_AWAY)
    await command(hass, "ARM_HOME")
    assert results(mqtt_mock)[-1] == {"command": "ARM_HOME", "result": "code_required"}
    assert (alarm.engine.status, cellar.mode) == (Status.DISARMED, Mode.AWAY)
    await command(hass, {"command": "ARM_HOME", "code": "1111"})
    assert results(mqtt_mock)[-1]["result"] == "ok"
    assert cellar.mode is Mode.HOME


async def test_arming_the_house_with_every_partition_off_needs_no_code(
    hass: HomeAssistant, house: dict[str, str], mqtt_mock: MagicMock
) -> None:
    entry = await setup_mqtt_house(hass, house, make_user("anna", "1111"))
    await command(hass, "ARM_AWAY")
    assert results(mqtt_mock)[-1]["result"] == "ok"
    assert entry.runtime_data.engine.status is Status.ARMING


@pytest.mark.parametrize("state", ["pending", "triggered"])
async def test_arming_during_an_entry_delay_or_an_alarm_says_so(
    hass: HomeAssistant,
    house: dict[str, str],
    mqtt_mock: MagicMock,
    freezer: FrozenDateTimeFactory,
    state: str,
) -> None:
    """Nothing changes then: the keypad is not told "ok"."""
    entry = await setup_mqtt_house(hass, house, make_user("anna", "1111"))
    alarm = entry.runtime_data
    await set_state(hass, LOCK, "locked")
    freezer.tick(timedelta(seconds=31))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    if state == "pending":
        await set_state(hass, DOOR, "on")
    else:
        alarm.trigger()
        await hass.async_block_till_done()
    assert alarm.engine.status.value == state
    await command(hass, {"command": "ARM_HOME", "code": "1111"})
    assert results(mqtt_mock)[-1] == {"command": "ARM_HOME", "result": "not_now"}
    assert alarm.engine.status.value == state


async def test_reconnect_and_reload_of_mqtt(
    hass: HomeAssistant, house: dict[str, str], mqtt_mock: MagicMock
) -> None:
    entry = await setup_mqtt_house(hass, house)
    mqtt_mock.async_publish.reset_mock()
    # The broker restarted and lost what was retained.
    async_dispatcher_send(hass, mqtt.MQTT_CONNECTION_STATE, False)
    await set_state(hass, LOCK, "locked")
    assert sent(mqtt_mock) == []
    async_dispatcher_send(hass, mqtt.MQTT_CONNECTION_STATE, True)
    await hass.async_block_till_done()
    assert ("house_alarm/state", "arming", True) in sent(mqtt_mock)
    # Again without a change: the broker may have lost it anyway.
    mqtt_mock.async_publish.reset_mock()
    async_dispatcher_send(hass, mqtt.MQTT_CONNECTION_STATE, False)
    async_dispatcher_send(hass, mqtt.MQTT_CONNECTION_STATE, True)
    await hass.async_block_till_done()
    assert ("house_alarm/state", "arming", True) in sent(mqtt_mock)
    # MQTT itself reloaded: commands still work.
    (mqtt_entry,) = hass.config_entries.async_entries("mqtt")
    _stop_timer(hass)
    assert await hass.config_entries.async_reload(mqtt_entry.entry_id)
    await hass.async_block_till_done()
    await set_state(hass, LOCK, "unlocked")
    await command(hass, "ARM_NIGHT")
    assert entry.runtime_data.engine.status is Status.ARMED_NIGHT
    # Subscribed once: one answer. The client is a new one now.
    with patch.object(mqtt, "async_publish", wraps=mqtt.async_publish) as publish:
        await command(hass, {"command": "DISARM", "code": "0000"})
    assert answers(publish) == [{"command": "DISARM", "result": "no_codes"}]


async def test_one_subscription_after_reconnects_and_reloads(
    hass: HomeAssistant, house: dict[str, str], mqtt_mock: MagicMock
) -> None:
    entry = await setup_mqtt_house(hass, house, make_user("anna", "1111"))
    await set_state(hass, LOCK, "locked")
    for _ in range(2):
        async_dispatcher_send(hass, mqtt.MQTT_CONNECTION_STATE, False)
        async_dispatcher_send(hass, mqtt.MQTT_CONNECTION_STATE, True)
        await hass.async_block_till_done()
    (mqtt_entry,) = hass.config_entries.async_entries("mqtt")
    _stop_timer(hass)
    assert await hass.config_entries.async_reload(mqtt_entry.entry_id)
    await hass.async_block_till_done()
    with patch.object(mqtt, "async_publish", wraps=mqtt.async_publish) as publish:
        await command(hass, {"command": "DISARM", "code": "0000"})
    # One answer, and the wrong code counts once.
    assert answers(publish) == [{"command": "DISARM", "result": "invalid_code"}]
    assert entry.runtime_data._code_failures == 1


async def test_partition_topics(
    hass: HomeAssistant, house: dict[str, str], mqtt_mock: MagicMock
) -> None:
    # Partitions from before this version get a level once.
    older = make_partition(CELLAR, "Test Küche", [CELLAR_WINDOW])
    twin = make_partition(GARAGE, "Test Kuche", [house[GATE]])
    for partition in (older, twin):
        partition["data"] = {k: v for k, v in partition["data"].items() if k != "mqtt_name"}
    entry = await setup_alarm(hass, make_options(house, **ON), partitions=(older, twin))
    await hass.async_block_till_done()
    names = sorted(s.data["mqtt_name"] for s in entry.subentries.values())
    assert names == ["test_kuche", "test_kuche_2"]
    # Renaming keeps it.
    hass.config_entries.async_update_subentry(entry, entry.subentries[CELLAR], title="Test Cellar")
    await hass.async_block_till_done()
    assert entry.subentries[CELLAR].data["mqtt_name"] in names

    flows = hass.config_entries.subentries
    context = {"source": "reconfigure", "subentry_id": GARAGE}

    async def change(name: str) -> dict[str, Any]:
        menu = await flows.async_init((entry.entry_id, "partition"), context=context)
        form = await flows.async_configure(menu["flow_id"], {"next_step_id": "broker"})
        assert form["description_placeholders"] == {"topic": "house_alarm"}
        result = await flows.async_configure(form["flow_id"], {"mqtt_name": name})
        await hass.async_block_till_done()
        return dict(result)

    for name, error in (("a/b", "invalid_topic"), ("#", "invalid_topic"), (" ", "invalid_topic")):
        assert (await change(name))["errors"] == {"mqtt_name": error}
    other = entry.subentries[CELLAR].data["mqtt_name"]
    assert (await change(other))["errors"] == {"mqtt_name": "mqtt_name_taken"}
    assert (await change(" shed "))["type"] is FlowResultType.ABORT
    assert entry.subentries[GARAGE].data["mqtt_name"] == "shed"
    await command(hass, "ARM_AWAY", "house_alarm/shed")
    assert entry.runtime_data.house.partitions[GARAGE].status is Status.ARMING

    # A new one gets its level from its name.
    form = await flows.async_init((entry.entry_id, "partition"), context={"source": "user"})
    await flows.async_configure(
        form["flow_id"],
        {CONF_NAME: "Shed", "armed_by": "hand", "perimeter_sensors": ["binary_sensor.test_x"]},
    )
    await hass.async_block_till_done()
    assert sorted(s.data["mqtt_name"] for s in entry.subentries.values()) == sorted(
        [other, "shed", "shed_2"]
    )


async def test_options_topic(hass: HomeAssistant, house: dict[str, str]) -> None:
    entry = await setup_alarm(hass, make_options(house))
    options = hass.config_entries.options
    menu = await options.async_init(entry.entry_id)
    form = await options.async_configure(menu["flow_id"], {"next_step_id": "broker"})
    for topic in ("", "a/#", "a//b", "a/+/b", "/a", "a\0b"):
        result = await options.async_configure(
            form["flow_id"], {"mqtt_state": True, "mqtt_commands": False, "mqtt_topic": topic}
        )
        assert result["errors"] == {"mqtt_topic": "invalid_topic"}, topic
    result = await options.async_configure(
        form["flow_id"],
        {"mqtt_state": True, "mqtt_commands": False, "mqtt_topic": " home/alarm0 "},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options["mqtt_topic"] == "home/alarm0"


async def test_when_mqtt_fails(
    hass: HomeAssistant,
    house: dict[str, str],
    mqtt_mock: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Set up, but not connected yet: the connection starts it.
    with patch.object(mqtt, "is_connected", side_effect=KeyError):
        entry = await setup_mqtt_house(hass, house)
    assert sent(mqtt_mock) == []
    async_dispatcher_send(hass, mqtt.MQTT_CONNECTION_STATE, True)
    await hass.async_block_till_done()
    assert ("house_alarm/state", "disarmed", True) in sent(mqtt_mock)

    # Sending fails: a warning, and the alarm goes on.
    mqtt_mock.async_publish.side_effect = HomeAssistantError("broker gone")
    await set_state(hass, LOCK, "locked")
    assert "Could not send to house_alarm/state: broker gone" in caplog.text
    assert entry.runtime_data.engine.status is Status.ARMING

    # MQTT forgot the subscriptions already.
    for unsubscribe in entry.runtime_data.mqtt._subscriptions:
        assert callable(unsubscribe)
    entry.runtime_data.mqtt._subscriptions = [MagicMock(side_effect=HomeAssistantError)]
    # Clearing fails too when the entry is removed.
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert "Could not clear house_alarm/state: broker gone" in caplog.text


async def test_users_deleted_while_a_command_waits(
    hass: HomeAssistant, house: dict[str, str], mqtt_mock: MagicMock
) -> None:
    entry = await setup_mqtt_house(hass, house, make_user("anna", "1111"))
    await set_state(hass, LOCK, "locked")
    with patch.object(type(entry.runtime_data), "async_check_code", return_value=None):
        await command(hass, {"command": "DISARM", "code": "1111"})
    assert results(mqtt_mock) == [{"command": "DISARM", "result": "no_codes"}]
    assert entry.runtime_data.engine.status is not Status.DISARMED



async def test_arming_over_mqtt_locks_the_door(
    hass: HomeAssistant, house: dict[str, str], mqtt_mock: MagicMock
) -> None:
    """Like every other way of arming by hand."""
    calls = async_mock_service(hass, "lock", "lock")
    await setup_mqtt_house(hass, house, lock_when_arming=True, home_exit_delay=0)
    await set_state(hass, PERSON_A, "home")
    await command(hass, "ARM_NIGHT")
    assert results(mqtt_mock)[-1] == {"command": "ARM_NIGHT", "result": "ok"}
    assert [call.data for call in calls] == [{"entity_id": LOCK}]
