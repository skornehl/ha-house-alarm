"""Users with a code of their own."""
from __future__ import annotations

from collections.abc import Callable
import asyncio
from copy import deepcopy
import json
import logging
import threading
from types import MappingProxyType
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_capture_events,
)

from custom_components.house_alarm import code as code_module
from custom_components.house_alarm.code import (
    check_code,
    find_code,
    hash_code,
    hash_new_code,
)
from custom_components.house_alarm.const import (
    ARMED_BY_HAND,
    CONF_ARMED_BY,
    CONF_CODE_FORMAT,
    CONF_CODE_HASH,
    CONF_CODE_USER,
    DOMAIN,
    EVENT_ACKNOWLEDGED,
    EVENT_ENDED,
)
from custom_components.house_alarm.diagnostics import async_get_config_entry_diagnostics
from custom_components.house_alarm.engine import MAIN, Kind, Mode, Status
from custom_components.house_alarm.users import users
from homeassistant.config_entries import ConfigEntryState, ConfigSubentry
from homeassistant.const import ATTR_ENTITY_ID, CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import issue_registry as ir

from .conftest import (
    CELLAR_WINDOW,
    GATE,
    LOCK,
    SALT,
    STRINGS,
    WINDOW_B,
    TestPhone,
    arm_away,
    entity,
    later,
    make_options,
    make_partition,
    make_user,
    set_state,
    setup_alarm,
)

CELLAR = "cellar_key"
GARAGE = "garage_key"
ANNA, BERT, CARL = "Test Anna", "Test Bert", "Test Carl"
STORE_KEY = f"{DOMAIN}.alarm"
# As version 0.6.0 stores its code: with a salt of its own.
OLD_CODE = {CONF_CODE_HASH: hash_code("4711"), CONF_CODE_FORMAT: "number"}


async def setup_users(
    hass: HomeAssistant, house: dict[str, str], *known: Any, **options: Any
) -> MockConfigEntry:
    """Set up a house with a cellar that follows, a garage and some users."""
    return await setup_alarm(
        hass,
        make_options(house, **options),
        partitions=(
            make_partition(CELLAR, "Test Cellar", [CELLAR_WINDOW]),
            make_partition(GARAGE, "Test Garage", [house[GATE]], **{CONF_ARMED_BY: ARMED_BY_HAND}),
        ),
        users=known,
    )


async def panel(
    hass: HomeAssistant, service: str, owner: str = "alarm", code: str | None = None
) -> str:
    """Use a panel; return "ok" or why not."""
    data = {ATTR_ENTITY_ID: entity(hass, "alarm_control_panel", "panel", owner)}
    if code is not None:
        data["code"] = code
    try:
        await hass.services.async_call("alarm_control_panel", service, data, blocking=True)
    except ServiceValidationError as err:
        assert code is None or code not in str(err)
        return err.translation_key or ""
    finally:
        await hass.async_block_till_done()
    return "ok"


async def acknowledge(hass: HomeAssistant, **data: Any) -> str:
    """Use the action; return "ok" or why not."""
    try:
        await hass.services.async_call(DOMAIN, "acknowledge", data, blocking=True)
    except ServiceValidationError as err:
        return err.translation_key or ""
    finally:
        await hass.async_block_till_done()
    return "ok"


def attribute(hass: HomeAssistant, key: str, owner: str = "alarm") -> Any:
    """Return an attribute of a panel."""
    state = hass.states.get(entity(hass, "alarm_control_panel", "panel", owner))
    assert state is not None
    return state.attributes[key]


def copied(entry: MockConfigEntry, *codes: str) -> list[str]:
    """Return which of the codes version 0.6.0 would take."""
    stored = entry.options.get(CONF_CODE_HASH)
    return [code for code in codes if stored and check_code(code, stored)]


# Hashes


def test_one_calculation_for_all_users_of_a_house() -> None:
    known = [hash_code(f"{number}", salt=SALT) for number in range(1000, 1010)]
    other = hash_code("2000")
    with patch.object(code_module, "hash_code", wraps=hash_code) as calculate:
        assert find_code("1007", known) == known[7]
        assert find_code("9999", known) is None
        assert calculate.call_count == 2
        # One with another salt, as from an older version, still works.
        assert find_code("2000", [*known, other]) == other
        assert calculate.call_count == 4
    assert find_code("1007", ["broken", "md5$1$00$00", "pbkdf2_sha256$x$y$z", known[7]]) == known[7]
    assert find_code("1007", []) is None


def test_a_new_code_takes_the_salt_of_the_others() -> None:
    first = hash_new_code("1111", [])
    assert first is not None
    second = hash_new_code("2222", ["broken", first])
    assert second is not None
    assert second.split("$")[:3] == first.split("$")[:3]
    assert hash_new_code("1111", [first, second]) is None
    # Another house has another one.
    assert hash_new_code("1111", []) != first
    assert hash_new_code("1111", ["broken"]) is not None


# The code of an older version


@pytest.mark.parametrize(("language", "name"), [("en", "House code"), ("de", "Hauscode")])
async def test_the_old_code_becomes_the_first_user(
    hass: HomeAssistant, house: dict[str, str], language: str, name: str
) -> None:
    hass.config.language = language
    entry = await setup_alarm(hass, make_options(house, **OLD_CODE))
    (user,) = users(entry)
    assert user.name == name
    assert user.unlimited is True
    assert user.code_hash == OLD_CODE[CONF_CODE_HASH]
    assert entry.options == {**make_options(house, **OLD_CODE), CONF_CODE_USER: user.key}
    await set_state(hass, LOCK, "locked")
    assert attribute(hass, "code_format") == "number"
    assert await panel(hass, "alarm_disarm") == "code_required"
    assert await panel(hass, "alarm_disarm", code="1234") == "invalid_code"
    assert await panel(hass, "alarm_disarm", code="4711") == "ok"
    # Nothing more to do at the next start.
    before = (dict(entry.options), list(entry.subentries))
    assert await hass.config_entries.async_reload(entry.entry_id)
    assert (dict(entry.options), list(entry.subentries)) == before


async def test_a_crash_before_anything_was_saved(hass: HomeAssistant, house: dict[str, str]) -> None:
    # What is on the disk when the user was added but not saved yet is the old
    # entry, so it starts all over: one user, the same code.
    for number in range(2):
        entry = await setup_alarm(hass, make_options(house, **OLD_CODE))
        assert [user.code_hash for user in users(entry)] == [OLD_CODE[CONF_CODE_HASH]], number
        await set_state(hass, LOCK, "locked")
        assert await panel(hass, "alarm_disarm") == "code_required"
        await hass.config_entries.async_remove(entry.entry_id)
        await hass.async_block_till_done()


async def test_never_two_users_with_the_old_code(hass: HomeAssistant, house: dict[str, str]) -> None:
    # The user was saved, but not that the code in the options is its copy.
    old = make_user("first", "4711", **OLD_CODE)
    entry = await setup_alarm(hass, make_options(house, **OLD_CODE), users=(old,))
    assert [user.key for user in users(entry)] == ["first"]
    assert entry.options[CONF_CODE_USER] == "first"


async def test_no_code_no_user(hass: HomeAssistant, house: dict[str, str]) -> None:
    entry = await setup_alarm(hass, make_options(house))
    assert users(entry) == []
    assert entry.options == make_options(house)
    await set_state(hass, LOCK, "locked")
    assert attribute(hass, "code_format") is None
    assert await panel(hass, "alarm_disarm") == "ok"
    assert await panel(hass, "alarm_disarm", code="whatever") == "ok"


# The copy for going back to an older version


async def test_the_copy_is_never_nobodys(
    hass: HomeAssistant, house: dict[str, str], delete: Callable[..., None]
) -> None:
    anna = make_user("anna", "1111")
    bert = make_user("bert", "2222", rights=["disarm"], partitions=[MAIN])
    carl = make_user("carl", "3333", rights=["acknowledge"])
    entry = await setup_users(hass, house, carl, bert, anna)
    codes = ("1111", "2222", "3333")
    config = hass.config_entries

    def change(key: str, **changes: Any) -> None:
        subentry = entry.subentries[key]
        config.async_update_subentry(entry, subentry, data={**subentry.data, **changes})

    assert copied(entry, *codes) == ["1111"]
    # Switched off: the next one who may disarm.
    change("anna", enabled=False)
    await hass.async_block_till_done()
    assert copied(entry, *codes) == ["2222"]
    change("anna", enabled=True)
    await hass.async_block_till_done()
    assert copied(entry, *codes) == ["1111"]
    # Deleted.
    delete(entry, "anna")
    await hass.async_block_till_done()
    assert copied(entry, *codes) == ["2222"]
    # Nobody may disarm: still somebody's code rather than none.
    change("bert", rights=["arm"])
    await hass.async_block_till_done()
    assert len(copied(entry, *codes)) == 1
    change("bert", enabled=False)
    change("carl", enabled=False)
    await hass.async_block_till_done()
    assert len(copied(entry, *codes)) == 1
    await set_state(hass, LOCK, "locked")
    # Here too: all switched off does not mean that no code is needed.
    assert await panel(hass, "alarm_disarm") == "code_required"
    assert await panel(hass, "alarm_disarm", code="2222") == "invalid_code"
    # Without users there is no code, as asked for.
    for key in ("bert", "carl"):
        delete(entry, key)
    await hass.async_block_till_done()
    assert not {CONF_CODE_HASH, CONF_CODE_FORMAT, CONF_CODE_USER} & entry.options.keys()
    assert await panel(hass, "alarm_disarm") == "ok"


async def test_a_code_changed_in_an_older_version(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    entry = await setup_users(hass, house, make_user("anna", "1111"), make_user("bert", "2222"))
    assert await hass.config_entries.async_unload(entry.entry_id)
    # 0.6.0 keeps what it does not know and stores the new code with another salt.
    options = {**entry.options, CONF_CODE_HASH: hash_code("secret"), CONF_CODE_FORMAT: "text"}
    hass.config_entries.async_update_entry(entry, options=options)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert [user.name for user in users(entry)] == ["Test anna", "Test bert"]
    assert attribute(hass, "code_format") == "text"
    await set_state(hass, LOCK, "locked")
    for code, result in (("1111", "invalid_code"), ("2222", "ok"), ("secret", "ok")):
        assert await panel(hass, "alarm_disarm", code=code) == result

    # It removed the code: the users are still there, and so is the copy.
    assert await hass.config_entries.async_unload(entry.entry_id)
    options = {k: v for k, v in entry.options.items() if k not in OLD_CODE}
    hass.config_entries.async_update_entry(entry, options=options)
    assert await hass.config_entries.async_setup(entry.entry_id)
    assert copied(entry, "1111", "2222", "secret") == ["secret"]


async def test_changes_while_it_is_not_loaded(
    hass: HomeAssistant, house: dict[str, str], delete: Callable[..., None]
) -> None:
    entry = await setup_users(hass, house, make_user("anna", "1111"), make_user("bert", "2222"))
    assert await hass.config_entries.async_unload(entry.entry_id)
    result = await _reconfigure(hass, entry, "anna", code="9999")
    assert result["reason"] == "reconfigure_successful"
    assert copied(entry, "1111", "9999") == ["9999"]
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    # The new code, not the one from before.
    await set_state(hass, LOCK, "locked")
    assert await panel(hass, "alarm_disarm", code="1111") == "invalid_code"
    assert await panel(hass, "alarm_disarm", code="9999") == "ok"

    assert await hass.config_entries.async_unload(entry.entry_id)
    for key in ("anna", "bert"):
        delete(entry, key)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    # Deleted is deleted: the copy does not bring one back.
    assert users(entry) == []
    assert CONF_CODE_HASH not in entry.options


# Never without a code


async def test_no_gap_while_settings_change(hass: HomeAssistant, house: dict[str, str]) -> None:
    """Somebody tries to disarm without a code all the time, also during reloads."""
    entry = await setup_alarm(hass, make_options(house, **OLD_CODE))
    await set_state(hass, LOCK, "locked")
    config = hass.config_entries
    main = entity(hass, "alarm_control_panel", "panel")
    done = False
    tries: dict[str, int] = {}

    async def burglar() -> None:
        while not done:
            try:
                await hass.services.async_call(
                    "alarm_control_panel", "alarm_disarm", {ATTR_ENTITY_ID: main}, blocking=True
                )
                key = "no panel"
            except ServiceValidationError as err:
                key = err.translation_key or ""
            tries[key] = tries.get(key, 0) + 1
            await asyncio.sleep(0)

    task = hass.async_create_task(burglar())

    async def settle() -> None:
        for _ in range(200):
            await asyncio.sleep(0)
        assert entry.state is ConfigEntryState.LOADED
        assert entry.runtime_data.engine.status is not Status.DISARMED

    (first,) = entry.subentries.values()
    anna = make_user("anna", "1111")
    config.async_add_subentry(
        entry,
        ConfigSubentry(
            data=MappingProxyType(dict(anna["data"])),
            subentry_id="anna",
            subentry_type="user",
            title=ANNA,
            unique_id=None,
        ),
    )
    await settle()
    config.async_update_subentry(entry, first, data={**first.data, "enabled": False})
    await settle()
    config.async_remove_subentry(entry, first.subentry_id)
    await settle()
    config.async_update_entry(entry, options={**entry.options, "away_exit_delay": 5})
    await settle()
    for _ in range(3):
        assert await config.async_reload(entry.entry_id)
        await settle()
    done = True
    await task
    assert tries["code_required"] > 100
    assert entry.runtime_data.engine.status is not Status.DISARMED
    assert await panel(hass, "alarm_disarm", code="1111") == "ok"


async def test_user_deleted_while_the_code_is_checked(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    entry = await setup_users(hass, house, make_user("anna", "1111"), make_user("bert", "2222"))
    await set_state(hass, LOCK, "locked")

    def slow(code: str, stored: list[str]) -> str | None:
        hass.loop.call_soon_threadsafe(
            hass.config_entries.async_remove_subentry, entry, "bert"
        )
        return find_code(code, stored)

    with patch("custom_components.house_alarm.runtime.find_code", slow):
        assert await panel(hass, "alarm_disarm", code="2222") == "invalid_code"
    assert entry.runtime_data.engine.status is not Status.DISARMED


@pytest.mark.parametrize(("code", "result"), [("1111", "not_loaded"), ("9999", "invalid_code")])
async def test_code_check_that_ends_after_a_reload(
    hass: HomeAssistant,
    house: dict[str, str],
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
    code: str,
    result: str,
) -> None:
    """What was loaded before must not write its old state over the new one."""
    entry = await setup_users(hass, house, make_user("anna", "1111"))
    await arm_away(hass, freezer)
    before = entry.runtime_data
    running, go_on = threading.Event(), threading.Event()

    def slow(code: str, stored: list[str]) -> str | None:
        running.set()
        assert go_on.wait(10)
        return find_code(code, stored)

    with patch("custom_components.house_alarm.runtime.find_code", slow):
        check = asyncio.create_task(panel(hass, "alarm_disarm", code=code))
        while not running.is_set():
            # The clock stands still, so no time to wait for.
            await asyncio.sleep(0)
        assert await hass.config_entries.async_reload(entry.entry_id)
        go_on.set()
        # Nothing was disarmed, and it says so.
        assert await check == result
    assert entry.runtime_data is not before
    await set_state(hass, WINDOW_B, "on")
    await hass.async_block_till_done()
    assert before._timer is None
    assert before._store._data is None
    # Whatever else comes too late for it.
    before.trigger()
    before.async_save_soon()
    assert before._timer is None
    assert before._store._data is None
    assert entry.runtime_data.engine.status is Status.TRIGGERED


async def test_many_codes_at_once_are_locked_out_too(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    entry = await setup_users(hass, house, make_user("anna", "0007"))
    await set_state(hass, LOCK, "locked")
    results = await asyncio.gather(
        *(
            hass.services.async_call(
                "alarm_control_panel",
                "alarm_disarm",
                {
                    ATTR_ENTITY_ID: entity(hass, "alarm_control_panel", "panel"),
                    "code": f"{number:04}",
                },
                blocking=True,
            )
            for number in range(20)
        ),
        return_exceptions=True,
    )
    keys = [getattr(result, "translation_key", "ok") for result in results]
    assert keys == ["invalid_code"] * 3 + ["code_locked"] * 17
    assert entry.runtime_data.engine.status is not Status.DISARMED


# What a user may do


async def test_rights_and_partitions(
    hass: HomeAssistant, house: dict[str, str], freezer: FrozenDateTimeFactory
) -> None:
    bert = make_user("bert", "2222", rights=["disarm"], partitions=[GARAGE])
    carl = make_user("carl", "3333", rights=["arm"], partitions=[MAIN])
    entry = await setup_users(
        hass, house, make_user("anna", "1111"), bert, carl, code_arm_required=True
    )
    # Locking the door needs no code.
    await arm_away(hass, freezer)
    assert entry.runtime_data.engine.status is Status.ARMED_AWAY
    assert attribute(hass, "code_arm_required") is True
    for service, owner, code, result in (
        ("alarm_arm_away", GARAGE, None, "code_arm_required"),
        ("alarm_arm_away", GARAGE, "2222", "not_allowed"),
        ("alarm_arm_away", GARAGE, "3333", "not_allowed"),
        ("alarm_arm_away", GARAGE, "1111", "ok"),
        ("alarm_disarm", "alarm", "2222", "not_allowed"),
        ("alarm_disarm", GARAGE, "3333", "not_allowed"),
        ("alarm_disarm", GARAGE, "2222", "ok"),
        ("alarm_disarm", "alarm", "3333", "not_allowed"),
        ("alarm_arm_night", "alarm", "3333", "ok"),
        ("alarm_arm_home", "alarm", "1111", "ok"),
        ("alarm_arm_vacation", "alarm", "1111", "ok"),
        ("alarm_disarm", "alarm", "1111", "ok"),
    ):
        assert await panel(hass, service, owner, code) == result, (service, owner, code)
    # None of that counted as a wrong code.
    assert await panel(hass, "alarm_disarm", code="9999") == "invalid_code"


async def test_arming_without_a_code_as_before(hass: HomeAssistant, house: dict[str, str]) -> None:
    await setup_users(hass, house, make_user("anna", "1111"))
    assert attribute(hass, "code_arm_required") is False
    assert await panel(hass, "alarm_arm_away") == "ok"
    assert attribute(hass, "changed_by") is None
    # A code nobody asked for is not looked at.
    assert await panel(hass, "alarm_arm_home", code="9999") == "ok"


async def test_arming_needs_no_code_without_users(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    await setup_users(hass, house, code_arm_required=True)
    assert attribute(hass, "code_arm_required") is False
    assert await panel(hass, "alarm_arm_away") == "ok"


async def test_acknowledge_with_limits(hass: HomeAssistant, house: dict[str, str]) -> None:
    bert = make_user("bert", "2222", rights=["acknowledge"], partitions=[GARAGE, CELLAR])
    carl = make_user("carl", "3333", rights=["disarm"])
    entry = await setup_users(hass, house, make_user("anna", "1111"), bert, carl)
    alarm = entry.runtime_data
    alarm.arm(Mode.AWAY, GARAGE)
    alarm.trigger(GARAGE)
    alarm.trigger()
    await hass.async_block_till_done()
    garage = entity(hass, "alarm_control_panel", "panel", GARAGE)
    main = entity(hass, "alarm_control_panel", "panel")

    def active() -> set[str]:
        return {incident.partition for incident in alarm.house.incidents.values()}

    assert await acknowledge(hass) == "code_required"
    assert await acknowledge(hass, code="3333") == "not_allowed"
    assert await acknowledge(hass, code="2222", panel=main) == "not_allowed"
    assert active() == {MAIN, GARAGE}
    # Without a panel: what the code may.
    assert await acknowledge(hass, code="2222") == "ok"
    assert active() == {MAIN}
    # Only the alarm of the house is left: not a silent nothing.
    assert await acknowledge(hass, code="2222") == "not_allowed"
    assert await acknowledge(hass, code="2222", panel=garage) == "ok"
    assert await acknowledge(hass, code="1111") == "ok"
    assert active() == set()
    assert await acknowledge(hass, code="2222") == "ok"


async def test_only_a_code_without_limits_resets_the_lock(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
) -> None:
    bert = make_user("bert", "2222", partitions=[GARAGE])
    options = {"intrusion_recipients": [phones["a"].device_id]}
    await setup_users(hass, house, make_user("anna", "1111"), bert, **options)
    await set_state(hass, LOCK, "locked")
    phones["a"].calls.clear()
    # Bert guesses the code of the house and enters his own in between.
    for code in ("9991", "9992"):
        assert await panel(hass, "alarm_disarm", code=code) == "invalid_code"
        assert await panel(hass, "alarm_disarm", GARAGE, code="2222") == "ok"
    assert await panel(hass, "alarm_disarm", code="9993") == "invalid_code"
    for owner, code in (("alarm", "1111"), (GARAGE, "2222")):
        assert await panel(hass, "alarm_disarm", owner, code) == "code_locked"
    assert await acknowledge(hass, code="1111") == "code_locked"
    assert [call.data["title"] for call in phones["a"].calls] == ["🔐 Wrong code"]
    await later(hass, freezer, 61)
    # Anna starts it again at zero.
    for code in ("9991", "9992"):
        assert await panel(hass, "alarm_disarm", code=code) == "invalid_code"
    assert await panel(hass, "alarm_disarm", code="1111") == "ok"
    for code in ("9991", "9992"):
        assert await panel(hass, "alarm_disarm", code=code) == "invalid_code"
    assert await panel(hass, "alarm_disarm", code="1111") == "ok"


async def test_a_deleted_partition_does_not_open_the_others(
    hass: HomeAssistant, house: dict[str, str], delete: Callable[..., None]
) -> None:
    bert = make_user("bert", "2222", partitions=[GARAGE])
    entry = await setup_users(hass, house, make_user("anna", "1111"), bert)
    issues = ir.async_get(hass)
    assert issues.async_get_issue(DOMAIN, "user_without_partition") is None
    delete(entry, GARAGE)
    await hass.async_block_till_done()
    issue = issues.async_get_issue(DOMAIN, "user_without_partition")
    assert issue is not None
    # Everybody can read repair issues.
    assert issue.translation_placeholders is None
    await set_state(hass, LOCK, "locked")
    assert await panel(hass, "alarm_disarm", code="2222") == "not_allowed"
    # The form does not turn that into "all" either.
    result = await _reconfigure(hass, entry, "bert", partitions=[])
    assert result["errors"] == {"partitions": "no_partition"}
    await _reconfigure(hass, entry, "bert", partitions=[CELLAR])
    assert issues.async_get_issue(DOMAIN, "user_without_partition") is None
    assert await panel(hass, "alarm_disarm", CELLAR, "2222") == "ok"


async def test_keypad_only_when_all_codes_are_digits(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    bert = make_user("bert", "secret")
    entry = await setup_users(hass, house, make_user("anna", "1111"), bert)
    assert attribute(hass, "code_format") == attribute(hass, "code_format", GARAGE) == "text"
    subentry = entry.subentries["bert"]
    hass.config_entries.async_update_subentry(
        entry, subentry, data={**subentry.data, "enabled": False}
    )
    await hass.async_block_till_done()
    assert attribute(hass, "code_format") == "number"


# Who it was


async def test_who_changed_it(
    hass: HomeAssistant,
    house: dict[str, str],
    delete: Callable[..., None],
    hass_storage: dict[str, Any],
) -> None:
    entry = await setup_users(
        hass, house, make_user("anna", "1111", ANNA), make_user("bert", "2222", BERT)
    )
    await set_state(hass, LOCK, "locked")
    assert attribute(hass, "changed_by") is None
    assert await panel(hass, "alarm_disarm", code="1111") == "ok"
    # The cellar follows, the garage has nothing to do with it.
    changed = [attribute(hass, "changed_by", owner) for owner in ("alarm", CELLAR, GARAGE)]
    assert changed == [ANNA, ANNA, None]
    # The door is nobody.
    await set_state(hass, LOCK, "unlocked")
    await set_state(hass, LOCK, "locked")
    assert attribute(hass, "changed_by") is None
    assert await panel(hass, "alarm_disarm", code="2222") == "ok"
    assert attribute(hass, "changed_by") == BERT

    # Over a restart and under another name; only the key is stored.
    hass.config_entries.async_update_subentry(entry, entry.subentries["bert"], title=CARL)
    await hass.async_block_till_done()
    assert attribute(hass, "changed_by") == CARL
    assert await hass.config_entries.async_unload(entry.entry_id)
    stored = json.dumps(hass_storage[STORE_KEY]["data"])
    assert BERT not in stored and CARL not in stored
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert attribute(hass, "changed_by") == CARL
    delete(entry, "bert")
    await hass.async_block_till_done()
    assert attribute(hass, "changed_by") is None


async def test_events_say_who_it_was(hass: HomeAssistant, house: dict[str, str]) -> None:
    entry = await setup_users(hass, house, make_user("anna", "1111", ANNA))
    ended = async_capture_events(hass, EVENT_ENDED)
    acknowledged = async_capture_events(hass, EVENT_ACKNOWLEDGED)
    event = entity(hass, "event", "alarm")

    entry.runtime_data.trigger()
    assert await acknowledge(hass, code="1111") == "ok"
    assert acknowledged[0].data["by"] == ANNA
    entry.runtime_data.trigger()
    assert await panel(hass, "alarm_disarm", code="1111") == "ok"
    assert ended[0].data["by"] == ANNA
    state = hass.states.get(event)
    assert state is not None and state.attributes["by"] == ANNA
    # Nobody's code.
    entry.runtime_data.trigger()
    entry.runtime_data.disarm()
    await hass.async_block_till_done()
    assert ended[1].data["by"] is None


async def test_names_and_codes_stay_private(
    hass: HomeAssistant, house: dict[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG, logger="custom_components.house_alarm")
    entry = await setup_users(
        hass, house, make_user("anna", "824193", ANNA), make_user("bert", "571306", BERT)
    )
    entry.runtime_data.trigger()
    assert await acknowledge(hass, code="824193") == "ok"
    assert await panel(hass, "alarm_disarm", code="571306") == "ok"
    for _ in range(4):
        await panel(hass, "alarm_disarm", code="660942")
    diagnostics = json.dumps(await async_get_config_entry_diagnostics(hass, entry))
    logs = "\n".join(
        record.getMessage() for record in caplog.records if "house_alarm" in record.name
    )
    assert "Effect: AlarmAcknowledged" in logs
    for where in (diagnostics, logs, repr(users(entry))):
        for secret in (ANNA, BERT, "824193", "571306", "660942", SALT):
            assert secret not in where
    assert json.loads(diagnostics)["users"][0] == {
        "enabled": True,
        "code_format": "number",
        "rights": ["acknowledge", "arm", "disarm"],
        "partitions": ["all"],
    }


# The form


async def _reconfigure(
    hass: HomeAssistant, entry: MockConfigEntry, key: str, **changes: Any
) -> dict[str, Any]:
    """Change some fields of a user, the rest as the form shows it."""
    flows = hass.config_entries.subentries
    form = await flows.async_init(
        (entry.entry_id, "user"), context={"source": "reconfigure", "subentry_id": key}
    )
    shown = {
        str(field): field.description["suggested_value"]
        for field in form["data_schema"].schema
        if (field.description or {}).get("suggested_value") is not None
    }
    assert "code" not in shown
    result = await flows.async_configure(form["flow_id"], {**shown, **changes})
    await hass.async_block_till_done()
    return dict(result)


async def test_add_users_by_form(hass: HomeAssistant, house: dict[str, str]) -> None:
    entry = await setup_users(hass, house)
    flows = hass.config_entries.subentries

    async def add(**changes: Any) -> dict[str, Any]:
        form = await flows.async_init((entry.entry_id, "user"), context={"source": "user"})
        assert form["type"] is FlowResultType.FORM
        entered = {
            CONF_NAME: f" {ANNA} ",
            "code": "1111",
            "enabled": True,
            "rights": ["arm", "disarm", "acknowledge"],
            "partitions": ["all"],
            **changes,
        }
        result = await flows.async_configure(form["flow_id"], entered)
        await hass.async_block_till_done()
        return dict(result)

    for changes, errors in (
        ({CONF_NAME: " "}, {CONF_NAME: "name_missing"}),
        ({"code": "123"}, {"code": "code_too_short"}),
        ({"code": ""}, {"code": "code_too_short"}),
        ({"rights": []}, {"rights": "no_rights"}),
        ({"partitions": []}, {"partitions": "no_partition"}),
    ):
        assert (await add(**changes))["errors"] == errors
    result = await add(partitions=["all", GARAGE])
    assert result["type"] is FlowResultType.CREATE_ENTRY
    (anna,) = users(entry)
    assert anna.name == ANNA
    assert anna.unlimited is True
    assert "code" not in entry.subentries[anna.key].data
    assert copied(entry, "1111") == ["1111"]
    assert attribute(hass, "code_format") == "number"

    result = await add(**{CONF_NAME: ANNA.upper(), "code": "2222"})
    assert result["errors"] == {CONF_NAME: "name_taken"}
    # Nobody learns whose it is, and it is not shown again.
    result = await add(**{CONF_NAME: BERT})
    assert result["errors"] == {"code": "code_taken"}
    assert ANNA not in json.dumps(result["description_placeholders"])
    # A partition of the same name is no problem.
    result = await add(**{CONF_NAME: "Test Garage", "code": "2222", "partitions": [GARAGE]})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    bert = users(entry)[1]
    assert bert.partitions == {GARAGE}
    assert bert.code_hash.split("$")[:3] == anna.code_hash.split("$")[:3]
    # And the other way round.
    partition = await flows.async_init(
        (entry.entry_id, "partition"), context={"source": "user"}
    )
    result = dict(
        await flows.async_configure(
            partition["flow_id"], {CONF_NAME: ANNA, "perimeter_sensors": ["binary_sensor.test_x"]}
        )
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_every_field_of_a_user_has_texts(hass: HomeAssistant, house: dict[str, str]) -> None:
    entry = await setup_users(hass, house, make_user("anna", "1111"))
    steps = json.loads(STRINGS.read_text())["config_subentries"]["user"]["step"]
    flows = hass.config_entries.subentries
    reconfigure = {"source": "reconfigure", "subentry_id": "anna"}
    for context in ({"source": "user"}, reconfigure):
        form = await flows.async_init((entry.entry_id, "user"), context=context)
        fields = {str(field) for field in form["data_schema"].schema}
        assert set(steps[form["step_id"]]["data"]) == fields
    assert set(steps) == {"user", "reconfigure"}


async def test_the_same_code_in_two_windows(hass: HomeAssistant, house: dict[str, str]) -> None:
    entry = await setup_users(hass, house, make_user("anna", "1111"))
    flows = hass.config_entries.subentries
    forms = [
        await flows.async_init((entry.entry_id, "user"), context={"source": "user"})
        for _ in range(2)
    ]
    rights = {"enabled": True, "rights": ["disarm"], "partitions": ["all"]}
    results = await asyncio.gather(
        *(
            flows.async_configure(form["flow_id"], {CONF_NAME: name, "code": "2222", **rights})
            for form, name in zip(forms, (BERT, CARL), strict=True)
        )
    )
    await hass.async_block_till_done()
    assert sorted(result["type"] for result in results) == ["create_entry", "form"]
    assert len({user.code_hash for user in users(entry)}) == len(users(entry)) == 2


async def test_change_a_user_by_form(hass: HomeAssistant, house: dict[str, str]) -> None:
    off = make_user("carl", "3333", enabled=False)
    entry = await setup_users(
        hass, house, make_user("anna", "1111", ANNA), make_user("bert", "2222", BERT), off
    )
    before = deepcopy(dict(entry.subentries["anna"].data))
    result = await _reconfigure(hass, entry, "anna")
    assert result["reason"] == "reconfigure_successful"
    assert dict(entry.subentries["anna"].data) == before
    for changes, errors in (
        ({CONF_NAME: BERT}, {CONF_NAME: "name_taken"}),
        ({"code": "2222"}, {"code": "code_taken"}),
        # Also the one of somebody who is switched off.
        ({"code": "3333"}, {"code": "code_taken"}),
        ({"code": "1"}, {"code": "code_too_short"}),
    ):
        assert (await _reconfigure(hass, entry, "anna", **changes))["errors"] == errors
    # The own one again is fine, and an empty one keeps it.
    for code in ("1111", ""):
        result = await _reconfigure(hass, entry, "anna", code=code)
        assert result["type"] is FlowResultType.ABORT
        assert entry.subentries["anna"].data == before
    await _reconfigure(hass, entry, "anna", **{CONF_NAME: "Test Dora", "code": "geheim"})
    (dora, *_) = users(entry)
    assert (dora.name, dora.code_format) == ("Test Dora", "text")
    assert copied(entry, "1111", "geheim") == ["geheim"]
    await set_state(hass, LOCK, "locked")
    assert await panel(hass, "alarm_disarm", code="1111") == "invalid_code"
    assert await panel(hass, "alarm_disarm", code="geheim") == "ok"


async def test_alarms_of_the_house_need_the_main_partition(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    bert = make_user("bert", "2222", partitions=[GARAGE])
    entry = await setup_users(hass, house, make_user("anna", "1111"), bert)
    entry.runtime_data.test_alarm(Kind.WATER, None, False)
    assert await acknowledge(hass, code="2222") == "not_allowed"
    assert await acknowledge(hass, code="1111") == "ok"
