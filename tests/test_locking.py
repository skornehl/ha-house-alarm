"""House Alarm has the door locked: when it is armed, and when the home window starts.

The state machine and the house first, then what Home Assistant gets. Locks,
doors and people are made up.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
import itertools
import json
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import (
    async_capture_events,
    async_mock_service,
)

from custom_components.house_alarm.const import (
    CONF_ENTRY_SENSORS,
    CONF_HOME_WINDOW_END,
    CONF_HOME_WINDOW_LOCK,
    CONF_HOME_WINDOW_START,
    CONF_INTRUSION_RECIPIENTS,
    CONF_LOCK,
    CONF_LOCK_WHEN_ARMING,
    CONF_PERIMETER_SENSORS,
    EVENT_FAULT,
    EVENT_NOT_LOCKED,
)
from custom_components.house_alarm.engine import (
    LOCK_SETTLE,
    LOCK_TIMEOUT,
    ArmingWarning,
    Effect,
    EngineConfig,
    FaultReason,
    FaultReported,
    LockDoor,
    LockState,
    Mode,
    ModeSettings,
    NotLocked,
    NotLockedReason,
    Role,
    SensorState,
    Status,
)
from custom_components.house_alarm.house import House
from homeassistant.components.lock import DATA_COMPONENT, LockEntity
from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util

from .conftest import (
    DOOR as FRONT_DOOR,
    IN_HOUSE,
    LOCK as FRONT_LOCK,
    PERSON_A,
    WINDOW_A,
    TestPhone,
    entity,
    later,
    make_options,
    make_partition,
    set_state,
    setup_alarm,
)

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
LOCK = "lock.test_door"
DOOR = "binary_sensor.test_door"
SIDE_DOOR = "binary_sensor.test_side_door"
WINDOW = "binary_sensor.test_window"
# A partition that follows the main one.
CELLAR = "cellar"
CELLAR_WINDOW = "binary_sensor.test_cellar_window"

OPEN, CLOSED, GONE = SensorState.OPEN, SensorState.CLOSED, SensorState.UNAVAILABLE
LOCKED, UNLOCKED = LockState.LOCKED, LockState.UNLOCKED
# From 22:00 until 06:00: the start is ten hours after T0.
NIGHT = {"home_window": (time(22), time(6)), "lock_at_window": True}
START = T0 + timedelta(hours=10)


def at(seconds: float, since: datetime = T0) -> datetime:
    """Return some seconds after T0 (or another time)."""
    return since + timedelta(seconds=seconds)


def configs(**changes: object) -> tuple[EngineConfig, dict[str, EngineConfig]]:
    """Return a house with two doors and a cellar that locks when it is armed."""
    sensors = {DOOR: Role.ENTRY, SIDE_DOOR: Role.ENTRY, WINDOW: Role.PERIMETER}
    main = EngineConfig(sensors=sensors, lock=LOCK, lock_when_arming=True)
    main = replace(main, **changes)  # type: ignore[arg-type]
    cellar = replace(
        main,
        sensors={CELLAR_WINDOW: Role.PERIMETER},
        follows=True,
        lock_when_arming=False,
        lock_at_window=False,
    )
    return main, {CELLAR: cellar}


def make(*, someone: bool = False, **changes: object) -> House:
    """Return a started house: everything closed, the door unlocked."""
    counter = itertools.count(1)
    house = House(*configs(**changes), token_factory=lambda: f"t{next(counter)}")
    house.apply_options(T0)
    for sensor in (DOOR, SIDE_DOOR, WINDOW, CELLAR_WINDOW):
        assert house.set_sensor(sensor, CLOSED, T0) == []
    assert house.set_lock(UNLOCKED, T0) == []
    house.set_presence(someone, T0)
    assert house.started(T0) == []
    return house


def statuses(house: House) -> list[Status]:
    """Return the status of the main partition and the cellar."""
    return [engine.status for engine in house.partitions.values()]


def restarted(house: House, now: datetime, **changes: object) -> tuple[House, list[Effect]]:
    """Return the house after a restart in which nothing moved, and what it told."""
    main = house.main
    again = House(*configs(**changes))
    again.load(json.loads(json.dumps(house.as_dict())))
    again.apply_options(now)
    effects: list[Effect] = []
    if main.lock is not None and main.lock is not LOCKED:
        effects += again.set_lock(main.lock, now)
    effects += again.set_presence(main.anyone_home, now)
    if main.lock is LOCKED:
        effects += again.set_lock(LOCKED, now)
    return again, effects + again.started(now)


def told(effects: list[Effect]) -> NotLocked:
    """Return the only notice that the door is not locked."""
    (notice,) = [effect for effect in effects if isinstance(effect, NotLocked)]
    return notice


def locked(house: House, now: datetime) -> None:
    """The lock answers; that changes nothing else about the alarm."""
    before = house.main.as_dict()
    assert house.set_lock(LOCKED, now) == []
    after = house.main.as_dict()
    changed = {key for key in after.keys() | before.keys() if after.get(key) != before.get(key)}
    assert changed == {"lock", "lock_position", "locking", "deadlines"}
    assert "lock" not in after["deadlines"]


# Arming


@pytest.mark.parametrize("mode", Mode)
def test_every_mode_locks_after_the_exit_delay(mode: Mode) -> None:
    delay = ModeSettings(exit_delay=timedelta(seconds=30))
    house = make(someone=True, home=delay, away=delay)
    # Not at once: whoever leaves would have to unlock, which disarms.
    assert house.arm(mode, T0) == []
    assert house.tick(at(29)) == []
    assert house.main.status is Status.ARMING
    assert house.tick(at(30)) == [LockDoor(at(30))]
    assert statuses(house) == [Status(f"armed_{mode.value}")] * 2
    locked(house, at(35))
    assert (house.main.mode, house.main.forced) == (mode, True)
    # Nothing comes later, and the follower has the lock as well.
    assert house.tick(at(3600)) == []
    assert house.partitions[CELLAR].lock_position is LOCKED
    assert statuses(house) == [Status(f"armed_{mode.value}")] * 2


def test_without_a_delay_it_locks_at_once() -> None:
    house = make(someone=True)
    assert house.arm(Mode.NIGHT, T0) == [LockDoor(T0)]


def test_a_locked_door_is_left_alone() -> None:
    house = make(someone=True)
    # Arming by the key, and by hand behind the locked door.
    assert house.set_lock(LOCKED, T0) == []
    assert house.disarm(at(10)) == []
    assert house.arm(Mode.HOME, at(20)) == []
    # Also when the lock does not answer right now: an outage is no unlocking.
    house.set_lock(LockState.UNAVAILABLE, at(30))
    house.disarm(at(40))
    assert house.arm(Mode.HOME, at(50)) == []


def test_locked_by_hand_during_the_exit_delay() -> None:
    house = make()
    house.arm(Mode.AWAY, T0)
    house.set_lock(LOCKED, at(20))
    assert house.tick(at(30)) == []
    assert house.main.status is Status.ARMED_AWAY


def test_only_the_whole_house_locks() -> None:
    """A partition has no door of its own."""
    house = make(someone=True)
    assert house.arm(Mode.HOME, T0, CELLAR) == []
    assert house.tick(at(60)) == []
    assert statuses(house) == [Status.DISARMED, Status.ARMED_HOME]


def test_off_by_default() -> None:
    config = EngineConfig(sensors={}, lock=LOCK)
    assert (config.lock_when_arming, config.lock_at_window) == (False, False)
    house = make(someone=True, lock_when_arming=False)
    for mode in Mode:
        assert house.arm(mode, T0) == []
        assert house.tick(at(60)) == []
        house.disarm(at(70))


def test_disarmed_during_the_exit_delay() -> None:
    house = make()
    house.arm(Mode.AWAY, T0)
    assert house.disarm(at(10)) == []
    assert house.tick(at(3600)) == []


def test_another_mode_during_the_exit_delay_locks_once() -> None:
    house = make(someone=True)
    house.arm(Mode.AWAY, T0)
    assert house.arm(Mode.NIGHT, at(10)) == []
    assert house.tick(at(30)) == [LockDoor(at(30))]
    assert house.main.status is Status.ARMED_NIGHT
    # Switching the mode of an armed house is no arming.
    assert house.arm(Mode.HOME, at(32)) == []
    locked(house, at(35))
    assert house.tick(at(3600)) == []


def test_disarmed_while_the_lock_turns() -> None:
    """Its "locked" would arm like a key, a moment after somebody disarmed."""
    house = make()
    house.arm(Mode.AWAY, T0)
    (lock,) = house.tick(at(30))
    assert isinstance(lock, LockDoor)
    assert house.main.wants_lock(lock.since)
    house.disarm(at(32))
    assert not house.main.wants_lock(lock.since)
    assert house.set_lock(LOCKED, at(38)) == []
    assert statuses(house) == [Status.DISARMED] * 2
    # The next one to lock is somebody else.
    house.set_lock(UNLOCKED, at(40))
    house.set_lock(LOCKED, at(45))
    assert statuses(house) == [Status.ARMING] * 2


@pytest.mark.parametrize("told", [False, True])
def test_a_slow_lock_answers_after_it_was_disarmed(told: bool) -> None:
    """Also after its time, and after the push about it: nobody armed again."""
    house = make()
    house.arm(Mode.AWAY, T0)
    house.tick(at(30))
    if told:
        assert house.tick(at(60)) == [NotLocked(NotLockedReason.TIMEOUT, True)]
    house.disarm(at(70))
    assert house.set_lock(LOCKED, at(30 + 115)) == []
    assert statuses(house) == [Status.DISARMED] * 2


def test_locked_by_hand_long_after_it_was_disarmed() -> None:
    """The lock never answered: after two minutes, locking arms as usual."""
    house = make(someone=True)
    house.arm(Mode.HOME, T0)
    house.disarm(at(5))
    house.set_lock(LOCKED, at(121))
    assert house.main.status is Status.ARMED_HOME


def test_the_lock_gave_up() -> None:
    """It went from "locking" back to "unlocked": the next "locked" is somebody's."""
    house = make(someone=True)
    house.arm(Mode.HOME, T0)
    house.lock_stopped()
    assert house.tick(at(30)) == [NotLocked(NotLockedReason.TIMEOUT, True)]
    house.disarm(at(40))
    house.set_lock(LOCKED, at(50))
    assert (house.main.status, house.main.forced) == (Status.ARMED_HOME, False)


def test_armed_again_while_the_lock_turns() -> None:
    """It is told to lock once."""
    house = make(someone=True)
    assert house.arm(Mode.HOME, T0) == [LockDoor(T0)]
    house.disarm(at(2))
    assert house.arm(Mode.NIGHT, at(4)) == []
    assert house.main.wants_lock(T0)
    locked(house, at(8))
    assert house.main.status is Status.ARMED_NIGHT


def test_armed_again_after_the_lock_did_not_answer() -> None:
    """Then it is told again."""
    house = make(someone=True)
    house.arm(Mode.HOME, T0)
    house.disarm(at(2))
    assert house.arm(Mode.HOME, at(60)) == [LockDoor(at(60))]


def test_a_partition_disarmed_by_hand_stays_so_when_the_house_locks() -> None:
    house = make(someone=True)
    house.arm(Mode.HOME, T0)
    house.disarm(at(1), CELLAR)
    assert house.set_lock(LOCKED, at(5)) == []
    assert statuses(house) == [Status.ARMED_HOME, Status.DISARMED]
    # Unlocking disarms as always.
    house.set_lock(UNLOCKED, at(60))
    assert statuses(house) == [Status.DISARMED] * 2


def test_an_alarm_while_the_lock_turns_stays_as_loud() -> None:
    """Locking by hand gives whoever leaves an exit delay without new alarms."""
    house = make(away=ModeSettings(timedelta(0), timedelta(0)))
    house.arm(Mode.AWAY, T0)
    house.set_sensor(WINDOW, OPEN, at(2))
    assert house.main.status is Status.TRIGGERED
    assert house.set_lock(LOCKED, at(5)) == []
    assert house.main.next_deadline() is None


def test_no_locking_after_an_alarm() -> None:
    """Armed again after "Alarm off": people may be at the door."""
    house = make()
    house.arm(Mode.AWAY, T0)
    house.trigger(at(10))
    effects = house.acknowledge(None, None, at(60))
    assert house.main.status is Status.ARMED_AWAY
    assert not any(isinstance(effect, LockDoor | NotLocked) for effect in effects)
    assert house.tick(at(600)) == []


def test_strict_unlocking_still_counts_the_key() -> None:
    house = make(strict_unlock=True)
    house.arm(Mode.AWAY, T0)
    house.tick(at(30))
    locked(house, at(35))
    # Unlocked with nobody at home: the entry delay, as without locking itself.
    house.set_lock(UNLOCKED, at(600))
    assert statuses(house) == [Status.PENDING, Status.ARMED_AWAY]
    house.set_presence(True, at(610))
    assert statuses(house) == [Status.DISARMED] * 2


def test_the_lock_does_not_want_to_yet() -> None:
    """On the way to "locked" it says "unlocked" once more, or is gone for a moment."""
    house = make(someone=True)
    house.arm(Mode.HOME, T0)
    assert house.set_lock(UNLOCKED, at(1)) == []
    assert house.set_lock(LockState.UNAVAILABLE, at(2)) == []
    assert house.set_lock(UNLOCKED, at(3)) == []
    locked(house, at(4))


# Not locked


@pytest.mark.parametrize("last", [OPEN, GONE])
def test_an_open_door_is_not_locked(last: SensorState) -> None:
    """Nor one that was open when its contact stopped answering."""
    house = make(someone=True)
    house.set_sensor(SIDE_DOOR, OPEN, T0)
    house.set_sensor(SIDE_DOOR, last, T0)
    effects = house.arm(Mode.HOME, at(10))
    assert told(effects) == NotLocked(NotLockedReason.DOOR_OPEN, True, (SIDE_DOOR,))
    assert not any(isinstance(effect, LockDoor) for effect in effects)
    assert house.main.status is Status.ARMED_HOME
    # Closing it does not lock either.
    assert house.set_sensor(SIDE_DOOR, CLOSED, at(20)) == []
    assert house.tick(at(3600)) == []


def test_the_door_closed_during_the_exit_delay() -> None:
    house = make()
    house.set_sensor(DOOR, OPEN, T0)
    assert house.arm(Mode.AWAY, T0) == [ArmingWarning((DOOR,), ())]
    house.set_sensor(DOOR, CLOSED, at(20))
    assert house.tick(at(30)) == [LockDoor(at(30))]


def test_an_open_window_does_not_matter() -> None:
    house = make(someone=True)
    house.set_sensor(WINDOW, OPEN, T0)
    assert house.arm(Mode.HOME, T0) == [ArmingWarning((WINDOW,), ()), LockDoor(T0)]


def test_a_contact_that_never_answered_does_not_matter() -> None:
    house = make(someone=True)
    house.set_sensor(DOOR, GONE, T0)
    assert LockDoor(at(1)) in house.arm(Mode.HOME, at(1))


def test_the_lock_is_jammed_already() -> None:
    """Told with the arming, although the jam itself was told long ago."""
    house = make(someone=True)
    assert house.set_lock(LockState.JAMMED, T0) == [FaultReported(LOCK, FaultReason.JAMMED)]
    effects = house.arm(Mode.HOME, at(600))
    assert effects == [NotLocked(NotLockedReason.JAMMED, True)]
    assert house.main.status is Status.ARMED_HOME


def test_the_lock_jams() -> None:
    house = make(someone=True)
    house.arm(Mode.HOME, T0)
    # One step, so the phones get one push.
    assert house.set_lock(LockState.JAMMED, at(5)) == [
        NotLocked(NotLockedReason.JAMMED, True),
        FaultReported(LOCK, FaultReason.JAMMED),
    ]
    assert house.main.status is Status.ARMED_HOME
    assert house.set_lock(UNLOCKED, at(6)) == []
    assert house.tick(at(3600)) == []


def test_the_lock_jams_after_disarming() -> None:
    """Then it is a fault like any other."""
    house = make(someone=True)
    house.arm(Mode.HOME, T0)
    house.disarm(at(1))
    assert house.set_lock(LockState.JAMMED, at(5)) == [FaultReported(LOCK, FaultReason.JAMMED)]


def test_the_lock_does_not_answer_when_arming() -> None:
    """The fault that would come after some minutes is told with it."""
    house = make(someone=True)
    house.set_lock(LockState.UNAVAILABLE, T0)
    assert house.arm(Mode.HOME, at(10)) == []
    assert house.tick(at(39)) == []
    assert house.tick(at(40)) == [
        NotLocked(NotLockedReason.UNAVAILABLE, True),
        FaultReported(LOCK, FaultReason.UNAVAILABLE),
    ]
    assert house.main.faults == {LOCK}
    assert house.tick(at(3600)) == []
    # Back, but unlocked: nothing tries again.
    assert house.set_lock(UNLOCKED, at(3700)) == []
    assert house.main.faults == frozenset()
    assert house.tick(at(7200)) == []


@pytest.mark.parametrize("state", [UNLOCKED, LOCKED, LockState.JAMMED])
def test_the_lock_is_back_in_a_moment(state: LockState) -> None:
    """A lock that is gone for some seconds is told then, if it is still needed."""
    house = make(someone=True)
    house.set_lock(LockState.UNAVAILABLE, T0)
    house.arm(Mode.NIGHT, at(10))
    effects = house.set_lock(state, at(25))
    if state is UNLOCKED:
        assert effects == [LockDoor(at(25))]
        assert house.tick(at(54)) == []
        locked(house, at(54))
    elif state is LOCKED:
        # Somebody did it.
        assert effects == []
        assert house.set_lock(UNLOCKED, at(27)) == []
        return
    else:
        assert told(effects) == NotLocked(NotLockedReason.JAMMED, True)
    assert house.main.status is Status.ARMED_NIGHT
    assert house.tick(at(3600)) == []


def test_the_lock_is_back_and_the_door_is_open() -> None:
    house = make(someone=True)
    house.set_lock(LockState.UNAVAILABLE, T0)
    house.arm(Mode.AWAY, at(10))
    house.tick(at(40))
    house.set_sensor(DOOR, OPEN, at(41))
    effects = house.set_lock(UNLOCKED, at(45))
    assert effects == [NotLocked(NotLockedReason.DOOR_OPEN, True, (DOOR,))]
    assert not any(isinstance(e, NotLocked) for e in house.tick(at(3600)))


@pytest.mark.parametrize("seconds", [12, 41])
def test_the_lock_is_back_too_late(seconds: int) -> None:
    """Disarmed by then, or already told."""
    house = make(someone=True)
    house.set_lock(LockState.UNAVAILABLE, T0)
    house.arm(Mode.HOME, at(10))
    if seconds == 12:
        house.disarm(at(11))
    house.tick(at(40))
    assert house.set_lock(UNLOCKED, at(seconds)) == []
    assert house.tick(at(3600)) == []


def test_the_lock_was_gone_for_long_when_arming() -> None:
    """Its fault is due in the same minute: one push for both."""
    house = make(someone=True)
    house.set_lock(LockState.UNAVAILABLE, T0)
    house.arm(Mode.HOME, at(290))
    assert house.tick(at(300)) == [
        NotLocked(NotLockedReason.UNAVAILABLE, True),
        FaultReported(LOCK, FaultReason.UNAVAILABLE),
    ]
    assert house.tick(at(3600)) == []


def test_the_window_waits_for_the_lock() -> None:
    house = make(someone=True, **NIGHT)
    house.set_lock(LockState.UNAVAILABLE, at(-5, START))
    assert house.tick(START) == []
    assert house.set_lock(UNLOCKED, at(20, START)) == [LockDoor(at(20, START))]
    assert house.set_lock(LOCKED, at(27, START)) == []
    assert statuses(house) == [Status.ARMED_HOME] * 2


def test_the_lock_is_lost_while_it_turns() -> None:
    house = make(someone=True, fault_delay=timedelta(minutes=1))
    house.arm(Mode.HOME, T0)
    house.set_lock(LockState.UNAVAILABLE, at(5))
    assert house.tick(at(29)) == []
    assert house.tick(at(30)) == [
        NotLocked(NotLockedReason.UNAVAILABLE, True),
        FaultReported(LOCK, FaultReason.UNAVAILABLE),
    ]
    assert house.tick(at(3600)) == []


def test_the_lock_never_says_locked() -> None:
    house = make(someone=True)
    house.arm(Mode.HOME, T0)
    assert house.tick(at(29)) == []
    assert house.tick(T0 + LOCK_TIMEOUT) == [NotLocked(NotLockedReason.TIMEOUT, True)]
    assert house.main.status is Status.ARMED_HOME
    assert house.tick(at(3600)) == []
    # Late, but locked.
    assert house.set_lock(LOCKED, at(3601)) == []


def test_the_action_fails() -> None:
    house = make(someone=True)
    house.arm(Mode.HOME, T0)
    assert house.lock_failed(T0, at(1)) == []
    assert house.tick(at(1) + LOCK_SETTLE) == [NotLocked(NotLockedReason.FAILED, True)]
    assert house.tick(at(3600)) == []


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        (LockState.JAMMED, NotLockedReason.JAMMED),
        (LockState.UNAVAILABLE, NotLockedReason.UNAVAILABLE),
        (LOCKED, None),
    ],
)
def test_the_action_fails_and_the_lock_says_why(
    state: LockState, expected: NotLockedReason | None
) -> None:
    """It is told once, whichever comes first."""
    house = make(someone=True)
    house.arm(Mode.HOME, T0)
    effects = [
        *house.lock_failed(T0, at(1)),
        *house.set_lock(state, at(2)),
        *house.tick(at(6)),
        *house.tick(at(3600)),
    ]
    assert [e.reason for e in effects if isinstance(e, NotLocked)] == [expected][: bool(expected)]
    assert len([e for e in effects if isinstance(e, FaultReported)]) == bool(expected)


@pytest.mark.parametrize("seconds", [8, 30, 31])
def test_the_lock_unlocks_again(seconds: int) -> None:
    """By itself or by a person: it disarms as always, but right after locking it is told."""
    house = make(someone=True)
    house.arm(Mode.NIGHT, T0)
    house.set_lock(LOCKED, at(5))
    house.set_lock(LockState.UNAVAILABLE, at(6))
    effects = house.set_lock(UNLOCKED, at(seconds))
    again = NotLocked(NotLockedReason.UNLOCKED_AGAIN, False)
    assert effects == ([again] if seconds <= 30 else [])
    assert statuses(house) == [Status.DISARMED] * 2
    # Once. And what somebody locks then arms as always.
    assert house.set_lock(LOCKED, at(40)) == []
    assert statuses(house) == [Status.ARMED_HOME] * 2
    assert house.set_lock(UNLOCKED, at(41)) == []


def test_unlocking_after_locking_by_hand_is_nothing_special() -> None:
    house = make(someone=True, **NIGHT)
    house.set_lock(LOCKED, at(0, START))
    assert house.set_lock(UNLOCKED, at(3, START)) == []
    # Nor after somebody disarmed.
    house.arm(Mode.NIGHT, at(10, START))
    house.set_lock(LOCKED, at(15, START))
    house.disarm(at(17, START))
    assert house.set_lock(UNLOCKED, at(19, START)) == []
    # Or before the lock had turned.
    house.arm(Mode.NIGHT, at(60, START))
    house.disarm(at(62, START))
    house.set_lock(LOCKED, at(67, START))
    assert house.set_lock(UNLOCKED, at(70, START)) == []


def test_the_window_locks_and_the_lock_unlocks_again() -> None:
    house = make(someone=True, **NIGHT)
    house.tick(START)
    house.set_lock(LOCKED, at(12, START))
    assert statuses(house) == [Status.ARMED_HOME] * 2
    assert house.set_lock(UNLOCKED, at(27, START)) == [
        NotLocked(NotLockedReason.UNLOCKED_AGAIN, False)
    ]
    assert statuses(house) == [Status.DISARMED] * 2


def test_armed_again_right_after_the_action_failed() -> None:
    house = make(someone=True)
    house.arm(Mode.HOME, T0)
    house.lock_failed(T0, at(1))
    house.tick(at(6))
    house.disarm(at(8))
    assert house.arm(Mode.HOME, at(10)) == [LockDoor(at(10))]
    # Nor is a key the answer to it.
    house.lock_failed(at(10), at(11))
    house.tick(at(16))
    house.disarm(at(18))
    house.set_lock(LOCKED, at(20))
    assert (house.main.status, house.main.forced) == (Status.ARMED_HOME, False)


def test_an_action_of_before_fails() -> None:
    house = make(someone=True)
    house.arm(Mode.HOME, T0)
    house.set_lock(LOCKED, at(1))
    house.set_lock(UNLOCKED, at(2))
    house.arm(Mode.HOME, at(3))
    assert house.lock_failed(T0, at(4)) == []
    assert house.tick(at(32)) == []
    assert house.tick(at(33)) == [NotLocked(NotLockedReason.TIMEOUT, True)]


@pytest.mark.parametrize("first", ["fails", "disarmed"])
def test_after_a_failed_action_locking_arms_at_once(first: str) -> None:
    """Disarmed as well: nothing turns any more, so the next "locked" is somebody."""
    house = make(someone=True)
    house.arm(Mode.HOME, T0)
    steps = [lambda: house.lock_failed(T0, at(1)), lambda: house.disarm(at(1))]
    for step in steps if first == "fails" else reversed(steps):
        assert step() == []
    assert house.tick(at(6)) == []
    house.set_lock(LOCKED, at(10))
    assert house.main.status is Status.ARMED_HOME


def test_a_lock_that_is_gone_from_home_assistant() -> None:
    """That has a push and a repair issue of its own."""
    house = make(someone=True, **NIGHT)
    house.arm(Mode.HOME, T0)
    house.set_missing(LOCK, at(1))
    assert house.tick(at(60)) == []
    house.disarm(at(70))
    house.set_sensor(DOOR, OPEN, at(75))
    assert house.arm(Mode.HOME, at(80)) == [ArmingWarning((DOOR,), ())]
    house.disarm(at(90))
    assert house.tick(START) == []
    assert house.main.status is Status.DISARMED


# The home window


def test_the_window_starts_with_an_unlocked_door() -> None:
    """The house locks, and that arms as if somebody had locked it."""
    house = make(someone=True, lock_when_arming=False, **NIGHT)
    assert house.tick(START) == [LockDoor(START)]
    assert statuses(house) == [Status.DISARMED] * 2
    assert house.set_lock(LOCKED, at(5, START)) == []
    assert statuses(house) == [Status.ARMED_HOME] * 2
    # It follows presence and the window, like with a key.
    assert house.main.forced is False
    assert house.tick(START + timedelta(hours=8)) == []
    assert statuses(house) == [Status.DISARMED] * 2
    assert house.main.display_status == "standby"
    # Every evening.
    house.set_lock(UNLOCKED, START + timedelta(hours=9))
    tomorrow = START + timedelta(days=1)
    assert house.tick(tomorrow) == [LockDoor(tomorrow)]


def test_the_window_starts_with_a_locked_door() -> None:
    house = make(someone=True, **NIGHT)
    house.set_lock(LOCKED, T0)
    assert house.main.display_status == "standby"
    assert house.tick(START) == []
    assert statuses(house) == [Status.ARMED_HOME] * 2


def test_the_window_starts_with_an_open_door() -> None:
    house = make(someone=True, **NIGHT)
    house.set_sensor(DOOR, OPEN, T0)
    assert house.tick(START) == [NotLocked(NotLockedReason.DOOR_OPEN, False, (DOOR,))]
    assert statuses(house) == [Status.DISARMED] * 2
    assert house.set_sensor(DOOR, CLOSED, at(60, START)) == []
    assert house.tick(at(3600, START)) == []


@pytest.mark.parametrize("reason", ["jammed", "unavailable", "timeout"])
def test_the_lock_fails_when_the_window_starts(reason: str) -> None:
    """Then the house stays as it is, and the phones know."""
    house = make(someone=True, **NIGHT)
    house.tick(START)
    if reason == "timeout":
        effects = house.tick(at(30, START))
    else:
        effects = house.set_lock(LockState(reason), at(5, START))
        effects += house.tick(at(30, START))
    assert told(effects) == NotLocked(NotLockedReason(reason), False)
    assert statuses(house) == [Status.DISARMED] * 2
    assert house.tick(at(7200, START)) == []


def test_the_lock_is_late_when_the_window_starts() -> None:
    """Told by then, but "locked" arms as if somebody had locked it."""
    house = make(someone=True, **NIGHT)
    house.tick(START)
    assert house.tick(at(30, START)) == [NotLocked(NotLockedReason.TIMEOUT, False)]
    assert house.set_lock(LOCKED, at(45, START)) == []
    assert statuses(house) == [Status.ARMED_HOME] * 2
    assert house.main.forced is False


def test_the_window_starts_with_nobody_at_home() -> None:
    house = make(**NIGHT)
    assert house.tick(START) == []
    # Nor does coming home later.
    assert house.set_presence(True, at(600, START)) == []
    assert house.tick(at(3600, START)) == []


def test_the_window_without_its_switch() -> None:
    house = make(someone=True, **{**NIGHT, "lock_at_window": False})
    assert house.tick(START) == []
    assert statuses(house) == [Status.DISARMED] * 2


def test_the_switch_without_a_window() -> None:
    house = make(someone=True, lock_at_window=True)
    assert house.tick(START) == []
    # Nor when the window was just taken away.
    house = make(someone=True, **NIGHT)
    house.update_config(*configs(lock_at_window=True))
    house.apply_options(at(60))
    assert house.tick(at(60)) == []


def test_the_window_starts_while_armed_by_hand() -> None:
    house = make(someone=True, lock_when_arming=False, **NIGHT)
    house.arm(Mode.NIGHT, T0)
    house.disarm(at(1), CELLAR)
    assert house.tick(START) == [LockDoor(START)]
    assert house.set_lock(LOCKED, at(5, START)) == []
    assert (house.main.status, house.main.forced) == (Status.ARMED_NIGHT, True)
    # The window arms what follows the house, as with a locked door.
    assert house.partitions[CELLAR].status is Status.ARMED_HOME


@pytest.mark.parametrize("status", [Status.ARMING, Status.PENDING, Status.TRIGGERED])
def test_the_window_starts_at_a_bad_moment(status: Status) -> None:
    """Somebody is leaving or coming, or there is an alarm: the door stays as it is."""
    house = make(someone=True, lock_when_arming=False, **NIGHT)
    house.arm(Mode.AWAY, at(-10 if status is Status.ARMING else -40, START))
    house.tick(at(-5, START))
    if status is Status.PENDING:
        house.set_sensor(DOOR, OPEN, at(-5, START))
        house.set_sensor(DOOR, CLOSED, at(-4, START))
    elif status is Status.TRIGGERED:
        house.trigger(at(-5, START))
    assert house.main.status is status
    assert house.tick(START) == []


def test_the_window_starts_late() -> None:
    """The computer was asleep: nobody expects the door to lock now."""
    house = make(someone=True, **NIGHT)
    assert house.tick(START + timedelta(hours=1)) == []
    # What is behind a locked door is armed all the same.
    house = make(someone=True, **NIGHT)
    house.set_lock(LOCKED, T0)
    assert house.tick(START + timedelta(hours=1)) == []
    assert house.main.status is Status.ARMED_HOME


def test_disarmed_while_the_window_locks() -> None:
    house = make(someone=True, **NIGHT)
    house.tick(START)
    house.disarm(at(1, START))
    assert house.set_lock(LOCKED, at(5, START)) == []
    assert statuses(house) == [Status.DISARMED] * 2


def test_armed_by_hand_while_the_window_locks() -> None:
    house = make(someone=True, **NIGHT)
    assert house.tick(START) == [LockDoor(START)]
    assert house.arm(Mode.NIGHT, at(2, START)) == []
    locked(house, at(5, START))
    assert house.main.status is Status.ARMED_NIGHT


# Restarts


def test_a_restart_never_locks() -> None:
    """Armed behind an unlocked door, or in the exit delay when it stopped."""
    house = make(someone=True)
    house.arm(Mode.HOME, T0)
    house.tick(at(60))
    again, effects = restarted(house, at(300))
    assert effects == []
    assert again.main.status is Status.ARMED_HOME
    assert again.tick(at(3600)) == []


@pytest.mark.parametrize("seconds", [10, 100])
def test_a_restart_during_the_exit_delay(seconds: int) -> None:
    """Nobody knows what happened in between, so it only says that it did not lock."""
    house = make()
    house.arm(Mode.AWAY, T0)
    again, effects = restarted(house, at(seconds))
    effects += again.tick(at(200))
    assert effects == [NotLocked(NotLockedReason.RESTARTED, True)]
    assert again.main.status is Status.ARMED_AWAY
    # The next time is like any other.
    again.disarm(at(300))
    again.arm(Mode.AWAY, at(400))
    assert again.tick(at(430)) == [LockDoor(at(430))]


def test_armed_while_home_assistant_still_starts() -> None:
    """Which doors are open is only known from before the restart."""
    house = make(someone=True)
    again = House(*configs())
    again.load(json.loads(json.dumps(house.as_dict())))
    assert again.arm(Mode.HOME, at(60)) == [NotLocked(NotLockedReason.RESTARTED, True)]
    assert again.main.status is Status.ARMED_HOME
    # One whose exit delay ends after the start locks: it was armed after the restart.
    again.disarm(at(70))
    again.arm(Mode.AWAY, at(80))
    assert again.set_sensor(DOOR, OPEN, at(90)) == []
    assert again.started(at(90)) == []
    again.set_sensor(DOOR, CLOSED, at(95))
    assert again.tick(at(110)) == [LockDoor(at(110))]


def test_the_window_starts_while_home_assistant_still_starts() -> None:
    """Even on time: somebody used the panel, so the clock runs already."""
    house = make(someone=True, **NIGHT)
    again = House(*configs(**NIGHT))
    again.load(json.loads(json.dumps(house.as_dict())))
    again.apply_options(at(-20, START))
    assert again.tick(START) == []
    assert again.started(at(10, START)) == []
    assert again.tick(at(3600, START)) == []


def test_a_partition_that_is_new_when_the_lock_answers() -> None:
    """It does not know the door yet, so it arms with the house as always."""
    house = make(someone=True)
    house.arm(Mode.NIGHT, T0)
    data = json.loads(json.dumps(house.as_dict()))
    del data["partitions"]
    again = House(*configs())
    again.load(data)
    assert again.set_lock(LOCKED, at(10)) == []
    assert again.started(at(10)) == []
    assert statuses(again) == [Status.ARMED_NIGHT, Status.ARMED_HOME]


def test_armed_again_after_a_restart_during_the_exit_delay() -> None:
    house = make()
    house.arm(Mode.AWAY, T0)
    again, _ = restarted(house, at(10))
    again.disarm(at(15))
    again.arm(Mode.AWAY, at(20))
    assert again.tick(at(50)) == [LockDoor(at(50))]


def test_a_restart_during_the_exit_delay_of_a_locked_door() -> None:
    house = make()
    house.arm(Mode.AWAY, T0)
    house.set_lock(LOCKED, at(5))
    again, effects = restarted(house, at(10))
    assert effects + again.tick(at(30)) == []
    # The window may lock later that evening, after it was unlocked.
    assert again.main.status is Status.ARMED_AWAY


def test_the_window_locks_after_an_interrupted_exit_delay() -> None:
    house = make(someone=True, lock_when_arming=False, **NIGHT)
    house.arm(Mode.VACATION, T0)
    again, _ = restarted(house, at(10), lock_when_arming=False, **NIGHT)
    assert again.tick(at(30)) == []
    assert again.tick(START) == [LockDoor(START)]


@pytest.mark.parametrize("seconds", [1, 20, 3600])
def test_a_restart_around_the_start_of_the_window(seconds: int) -> None:
    house = make(someone=True, **NIGHT)
    again, effects = restarted(house, at(seconds, START), **NIGHT)
    assert effects == []
    assert again.tick(START + timedelta(hours=8)) == []
    tomorrow = START + timedelta(days=1)
    assert again.tick(tomorrow) == [LockDoor(tomorrow)]


def test_a_window_that_is_set_while_it_runs() -> None:
    house = make(someone=True)
    again, effects = restarted(house, at(60, START), **NIGHT)
    assert effects == []
    assert again.tick(at(3600, START)) == []


def test_a_restart_while_the_lock_turns() -> None:
    """It is not told again to lock, but somebody hears when it did not."""
    house = make(someone=True)
    house.arm(Mode.HOME, T0)
    again, effects = restarted(house, at(20))
    assert effects == []
    assert again.tick(at(30)) == [NotLocked(NotLockedReason.TIMEOUT, True)]
    again, effects = restarted(house, at(600))
    assert effects == [NotLocked(NotLockedReason.TIMEOUT, True)]


def test_a_restart_while_the_lock_does_not_answer() -> None:
    """Back after it: nothing locks, and that is told."""
    house = make(someone=True)
    house.set_lock(LockState.UNAVAILABLE, T0)
    house.arm(Mode.HOME, at(10))
    again, effects = restarted(house, at(20))
    assert effects == []
    assert again.set_lock(UNLOCKED, at(25)) == []
    assert again.tick(at(40)) == [NotLocked(NotLockedReason.RESTARTED, True)]


def test_a_restart_after_disarming_while_the_lock_turns() -> None:
    house = make(someone=True)
    house.arm(Mode.HOME, T0)
    house.disarm(at(2))
    again, _ = restarted(house, at(10))
    again.set_lock(LOCKED, at(12))
    assert statuses(again) == [Status.DISARMED] * 2


def test_what_is_stored_of_the_lock_cannot_be_read() -> None:
    house = make(someone=True)
    house.arm(Mode.HOME, T0)
    data = house.as_dict()
    data["engine"]["locking"] = {"since": "soon"}
    again = House(*configs())
    again.load(data)
    assert again.unread == ["the lock"]
    assert again.main.status is Status.ARMED_HOME


def test_nothing_new_is_stored_without_locking() -> None:
    house = make(someone=True, lock_when_arming=False)
    house.arm(Mode.AWAY, T0)
    house.tick(at(30))
    for engine in house.partitions.values():
        assert "locking" not in engine.as_dict()
        assert "lock" not in engine.as_dict()["deadlines"]


# In Home Assistant


@pytest.fixture
def lock_calls(hass: HomeAssistant, house: dict[str, str]) -> Iterator[list[ServiceCall]]:
    """A lock that does nothing but remember what it was told. Never to unlock or open."""
    others = [async_mock_service(hass, "lock", service) for service in ("unlock", "open")]
    yield async_mock_service(hass, "lock", "lock")
    assert others == [[], []]


def _options(house: dict[str, str], phones: dict[str, TestPhone], **changes: Any) -> dict[str, Any]:
    phone = {CONF_INTRUSION_RECIPIENTS: [phones["a"].device_id]}
    return make_options(house, **{CONF_LOCK_WHEN_ARMING: True, **phone, **changes})


async def _arm(hass: HomeAssistant, mode: str = "home") -> None:
    """Arm on the panel."""
    panel = {"entity_id": entity(hass, "alarm_control_panel", "panel")}
    await hass.services.async_call("alarm_control_panel", f"alarm_arm_{mode}", panel, blocking=True)
    await hass.async_block_till_done()


def _panel(hass: HomeAssistant, owner: str = "alarm") -> str:
    state = hass.states.get(entity(hass, "alarm_control_panel", "panel", owner))
    assert state is not None
    return state.state


def _pushes(phones: dict[str, TestPhone]) -> list[tuple[str, str]]:
    """Return title and message of every push, and forget them."""
    calls, phones["a"].calls[:] = list(phones["a"].calls), []
    return [(call.data["title"], call.data["message"]) for call in calls]


NOT_LOCKED = "🔓 The door is not locked"


async def test_it_locks_the_door(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    lock_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> None:
    """Also in test mode: locking the door is no alarm."""
    events = async_capture_events(hass, EVENT_NOT_LOCKED)
    entry = await setup_alarm(hass, _options(house, phones))
    entry.runtime_data.set_test_mode(True)
    await _arm(hass, "away")
    assert _panel(hass) == "arming"
    assert lock_calls == []
    await later(hass, freezer, 31)
    assert _panel(hass) == "armed_away"
    assert [(call.domain, call.service, call.data) for call in lock_calls] == [
        ("lock", "lock", {"entity_id": FRONT_LOCK})
    ]
    for state in ("locking", "unlocked", "locking", "locked"):
        await set_state(hass, FRONT_LOCK, state)
        assert _panel(hass) == "armed_away"
    await later(hass, freezer, 600)
    assert len(lock_calls) == 1
    assert (_pushes(phones), events) == ([], [])


async def test_with_both_switches_off(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    lock_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> None:
    """The door is nobody's business, locked or not, open or jammed."""
    freezer.move_to(_local(21))
    await set_state(hass, PERSON_A, "home")
    window = {CONF_HOME_WINDOW_START: "22:00:00", CONF_HOME_WINDOW_END: "06:00:00"}
    options = _options(house, phones, **window, **{CONF_LOCK_WHEN_ARMING: False})
    await setup_alarm(hass, options)
    events = async_capture_events(hass, EVENT_NOT_LOCKED)
    await _arm(hass, "night")
    await set_state(hass, FRONT_LOCK, "locking")
    await set_state(hass, FRONT_LOCK, "unlocked")
    await later(hass, freezer, 3601)
    await later(hass, freezer, 600)
    assert _panel(hass) == "armed_night"
    assert (lock_calls, _pushes(phones), events) == ([], [], [])


@pytest.mark.parametrize(
    "error", [HomeAssistantError("wants a code"), ValueError("no"), TimeoutError()]
)
async def test_the_action_raises(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    caplog: pytest.LogCaptureFixture,
    freezer: FrozenDateTimeFactory,
    error: Exception,
) -> None:
    async_mock_service(hass, "lock", "lock", raise_exception=error)
    events = async_capture_events(hass, EVENT_NOT_LOCKED)
    await setup_alarm(hass, _options(house, phones))
    await _arm(hass)
    assert f"Locking {FRONT_LOCK} failed: {error or 'TimeoutError'}" in caplog.text
    assert _pushes(phones) == []
    await later(hass, freezer, 6)
    message = "Front door lock could not be locked. The alarm is armed."
    assert _pushes(phones) == [(NOT_LOCKED, message)]
    (event,) = events
    assert event.data == {
        "entity_id": FRONT_LOCK,
        "reason": "failed",
        "open": [],
        "armed": True,
        **IN_HOUSE,
    }
    assert _panel(hass) == "armed_home"
    await later(hass, freezer, 3600)
    assert _pushes(phones) == []


class RealLock(LockEntity):
    """A lock of an integration, which Home Assistant itself asks for a code."""

    _attr_should_poll = False
    _attr_name = "Test back door"
    _attr_is_locked = False
    codes: list[str | None] = []

    async def async_lock(self, **kwargs: Any) -> None:
        """Lock, and say so on the way."""
        self.codes.append(kwargs.get("code"))
        self._attr_is_locking = True
        self.async_write_ha_state()
        await asyncio.sleep(0)
        self._attr_is_locking, self._attr_is_locked = False, True
        self.async_write_ha_state()


@pytest.mark.parametrize("code_format", [None, r"^\d{4}$"])
async def test_a_lock_that_wants_a_code(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
    code_format: str | None,
) -> None:
    """House Alarm has none: without a default code in Home Assistant it fails."""
    lock = RealLock()
    lock.codes, lock._attr_code_format = [], code_format
    assert await async_setup_component(hass, "lock", {})
    await hass.data[DATA_COMPONENT].async_add_entities([lock])
    await setup_alarm(hass, _options(house, phones, **{CONF_LOCK: lock.entity_id}))
    await _arm(hass, "night")
    await later(hass, freezer, 6)
    state = hass.states.get(lock.entity_id)
    assert state is not None
    assert _panel(hass) == "armed_night"
    if code_format is None:
        assert (state.state, len(lock.codes), _pushes(phones)) == ("locked", 1, [])
    else:
        assert (state.state, lock.codes) == ("unlocked", [])
        ((title, message),) = _pushes(phones)
        assert title == NOT_LOCKED
        assert message.startswith("Test back door could not be locked.")


async def test_the_open_door_is_in_the_push_about_arming(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    lock_calls: list[ServiceCall],
) -> None:
    events = async_capture_events(hass, EVENT_NOT_LOCKED)
    doors = {
        CONF_ENTRY_SENSORS: [house[FRONT_DOOR], WINDOW_A],
        CONF_PERIMETER_SENSORS: [],
    }
    await setup_alarm(hass, _options(house, phones, **doors))
    await set_state(hass, WINDOW_A, "on")
    await _arm(hass)
    assert lock_calls == []
    # The one that is open, not the front door.
    assert _pushes(phones) == [
        (
            NOT_LOCKED,
            "Left out until closed: test_window_a. Not locked, because it is open: "
            "test_window_a. The alarm is armed.",
        )
    ]
    assert [(e.data["reason"], e.data["open"]) for e in events] == [("door_open", [WINDOW_A])]


@pytest.mark.parametrize("state", ["jammed", "unavailable"])
async def test_one_push_for_a_lock_that_fails(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    lock_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
    state: str,
) -> None:
    """Not a second one about the fault. Automations still hear of both."""
    missed = async_capture_events(hass, EVENT_NOT_LOCKED)
    faults = async_capture_events(hass, EVENT_FAULT)
    await setup_alarm(hass, _options(house, phones))
    await _arm(hass)
    await set_state(hass, FRONT_LOCK, state)
    await later(hass, freezer, 31)
    await later(hass, freezer, 600)
    why = {"jammed": "is jammed", "unavailable": "does not answer"}[state]
    assert _pushes(phones) == [(NOT_LOCKED, f"Front door lock {why}. The alarm is armed.")]
    assert [event.data["reason"] for event in (*missed, *faults)] == [state, state]
    # Later it is a fault like any other.
    await set_state(hass, FRONT_LOCK, "unlocked")
    await set_state(hass, FRONT_LOCK, "jammed")
    assert _pushes(phones) == [("⚠️ Fault: Front door lock", "Front door lock is jammed.")]


@pytest.mark.parametrize("state", ["open", "opening", "unlocking", "locking"])
@pytest.mark.parametrize("then", ["unlocked", "locked", "jammed", "stays"])
async def test_a_lock_that_is_moving(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    lock_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
    state: str,
    then: str,
) -> None:
    """Somebody opens the latch, unlocks or locks it: once it says "unlocked", it is told."""
    await setup_alarm(hass, _options(house, phones))
    await set_state(hass, FRONT_LOCK, state)
    await _arm(hass, "night")
    assert lock_calls == []
    await later(hass, freezer, 12)
    if then != "stays":
        await set_state(hass, FRONT_LOCK, then)
    assert len(lock_calls) == (then == "unlocked")
    if then == "unlocked":
        await set_state(hass, FRONT_LOCK, "locked")
    await later(hass, freezer, 20)
    # Once, also when it moves again.
    await set_state(hass, FRONT_LOCK, "unlocking")
    await set_state(hass, FRONT_LOCK, "unlocked")
    assert len(lock_calls) == (then == "unlocked")
    pushes = _pushes(phones)
    if then in ("unlocked", "locked"):
        # Locked in time; unlocking later disarms as always.
        assert (pushes, _panel(hass)) == ([], "disarmed")
    elif then == "jammed":
        assert pushes == [(NOT_LOCKED, "Front door lock is jammed. The alarm is armed.")]
    else:
        assert pushes == [(NOT_LOCKED, "Front door lock should be locked by now, but does not say so. The alarm is armed.")]


async def test_armed_again_while_the_lock_is_moving(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    lock_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> None:
    await setup_alarm(hass, _options(house, phones))
    panel = {"entity_id": entity(hass, "alarm_control_panel", "panel")}
    await set_state(hass, FRONT_LOCK, "opening")
    await _arm(hass)
    await hass.services.async_call("alarm_control_panel", "alarm_disarm", panel, blocking=True)
    await _arm(hass, "night")
    await set_state(hass, FRONT_LOCK, "open")
    await set_state(hass, FRONT_LOCK, "unlocked")
    assert len(lock_calls) == 1


async def test_a_lock_that_is_moving_until_it_is_too_late(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    lock_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> None:
    await setup_alarm(hass, _options(house, phones))
    await set_state(hass, FRONT_LOCK, "opening")
    await _arm(hass)
    await later(hass, freezer, 31)
    assert len(_pushes(phones)) == 1
    await set_state(hass, FRONT_LOCK, "unlocked")
    assert lock_calls == []
    # Nothing turns: the next arming tells it again.
    panel = {"entity_id": entity(hass, "alarm_control_panel", "panel")}
    await hass.services.async_call("alarm_control_panel", "alarm_disarm", panel, blocking=True)
    await _arm(hass, "night")
    assert len(lock_calls) == 1


async def test_a_slow_lock_after_disarming(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    lock_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> None:
    """It says "locked" long after it was told, and after somebody disarmed."""
    await setup_alarm(hass, _options(house, phones))
    await _arm(hass, "away")
    await later(hass, freezer, 31)
    assert len(lock_calls) == 1
    await set_state(hass, FRONT_LOCK, "locking")
    await later(hass, freezer, 3)
    await hass.services.async_call(
        "alarm_control_panel", "alarm_disarm", {"entity_id": entity(hass, "alarm_control_panel", "panel")}, blocking=True
    )
    await later(hass, freezer, 37)
    await set_state(hass, FRONT_LOCK, "locked")
    await later(hass, freezer, 60)
    assert _panel(hass) == "disarmed"
    # A key later is a key.
    await set_state(hass, FRONT_LOCK, "unlocked")
    await set_state(hass, FRONT_LOCK, "locked")
    assert _panel(hass) == "arming"


async def test_a_lock_that_gives_up(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    lock_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> None:
    """From "locking" back to "unlocked": then a key arms at once."""
    await setup_alarm(hass, _options(house, phones))
    await _arm(hass)
    await set_state(hass, FRONT_LOCK, "locking")
    await set_state(hass, FRONT_LOCK, "unlocked")
    await later(hass, freezer, 31)
    assert len(_pushes(phones)) == 1
    await hass.services.async_call(
        "alarm_control_panel", "alarm_disarm", {"entity_id": entity(hass, "alarm_control_panel", "panel")}, blocking=True
    )
    await later(hass, freezer, 5)
    await set_state(hass, FRONT_LOCK, "locked")
    assert _panel(hass) == "arming"


async def test_the_lock_unlocks_again_by_itself(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    lock_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> None:
    await setup_alarm(hass, _options(house, phones))
    await _arm(hass, "night")
    await later(hass, freezer, 12)
    await set_state(hass, FRONT_LOCK, "locked")
    await later(hass, freezer, 15)
    # Straight away, without "unlocking".
    await set_state(hass, FRONT_LOCK, "unlocked")
    assert _panel(hass) == "disarmed"
    why = "Front door lock said that it is locked, and then unlocked again."
    assert _pushes(phones) == [(NOT_LOCKED, f"{why} The alarm is not armed.")]
    await set_state(hass, FRONT_LOCK, "unlocking")
    await set_state(hass, FRONT_LOCK, "unlocked")
    assert _pushes(phones) == []
    assert len(lock_calls) == 1


async def test_an_automation_disarms_at_once(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    lock_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> None:
    entry = await setup_alarm(hass, _options(house, phones))
    alarm = entry.runtime_data

    @callback
    def disarm() -> None:
        if disarms and alarm.engine.armed:
            alarm.disarm()

    disarms = True
    alarm.async_add_listener(disarm)
    await _arm(hass)
    assert (_panel(hass), lock_calls) == ("disarmed", [])
    # Armed again within the minute, it locks.
    disarms = False
    await _arm(hass)
    assert len(lock_calls) == 1
    await later(hass, freezer, 5)


async def test_a_reload_during_the_exit_delay(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    lock_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> None:
    entry = await setup_alarm(hass, _options(house, phones))
    await _arm(hass, "away")
    await later(hass, freezer, 10)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await later(hass, freezer, 21)
    assert (_panel(hass), lock_calls) == ("armed_away", [])
    ((title, message),) = _pushes(phones)
    assert title == NOT_LOCKED
    assert message.startswith("Home Assistant restarted at that moment")


async def test_a_slow_lock_does_not_hold_up_a_reload(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    caplog: pytest.LogCaptureFixture,
) -> None:
    done = asyncio.Event()
    finished: list[str] = []

    async def lock(call: ServiceCall) -> None:
        await done.wait()
        finished.append(call.data["entity_id"])
        raise HomeAssistantError("too late")

    hass.services.async_register("lock", "lock", lock)
    entry = await setup_alarm(hass, _options(house, phones))
    entry.runtime_data.arm(Mode.HOME)
    async with asyncio.timeout(5):
        assert await hass.config_entries.async_reload(entry.entry_id)
    assert finished == []
    done.set()
    await hass.async_block_till_done()
    # Nor is it cut off in the middle.
    assert finished == [FRONT_LOCK]
    assert _panel(hass) == "armed_home"


def _local(hour: int) -> datetime:
    """Return a time today in the zone of Home Assistant."""
    return dt_util.now().replace(hour=hour, minute=0, second=0, microsecond=0)


@pytest.fixture
async def window(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    lock_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> Callable[..., Any]:
    """Set up the house in the evening, with somebody at home and the door unlocked."""

    async def setup(**changes: Any) -> None:
        freezer.move_to(_local(21))
        await set_state(hass, PERSON_A, "home")
        options = {
            CONF_LOCK_WHEN_ARMING: False,
            CONF_HOME_WINDOW_START: "22:00:00",
            CONF_HOME_WINDOW_END: "06:00:00",
            CONF_HOME_WINDOW_LOCK: True,
            **changes,
        }
        cellar = make_partition(CELLAR, "Cellar", ["binary_sensor.test_cellar_window"])
        await setup_alarm(hass, _options(house, phones, **options), partitions=(cellar,))

    return setup


@pytest.mark.parametrize("test_mode", [False, True])
async def test_the_home_window_locks_the_door(
    hass: HomeAssistant,
    window: Callable[..., Any],
    phones: dict[str, TestPhone],
    lock_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
    test_mode: bool,
) -> None:
    await window()
    if test_mode:
        # Locking the door is no alarm.
        (entry,) = hass.config_entries.async_entries("house_alarm")
        entry.runtime_data.set_test_mode(True)
    await later(hass, freezer, 3599)
    assert lock_calls == []
    await later(hass, freezer, 1)
    assert [call.data for call in lock_calls] == [{"entity_id": FRONT_LOCK}]
    assert _panel(hass) == "disarmed"
    await set_state(hass, FRONT_LOCK, "locked")
    assert (_panel(hass), _panel(hass, CELLAR)) == ("armed_home", "armed_home")
    await later(hass, freezer, 3600)
    assert (len(lock_calls), _pushes(phones)) == (1, [])


async def test_the_home_window_and_a_door_that_stays_unlocked(
    hass: HomeAssistant,
    window: Callable[..., Any],
    phones: dict[str, TestPhone],
    lock_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> None:
    await window()
    await later(hass, freezer, 3600)
    await later(hass, freezer, 30)
    assert _panel(hass) == "disarmed"
    ((title, message),) = _pushes(phones)
    assert title == NOT_LOCKED
    assert message.endswith("but does not say so. The alarm is not armed.")


@pytest.mark.parametrize("before", ["disarmed", "by hand", "by the lock"])
async def test_a_lock_that_is_confused_after_a_restart(
    hass: HomeAssistant,
    window: Callable[..., Any],
    phones: dict[str, TestPhone],
    lock_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
    before: str,
) -> None:
    """Within the window, and with both switches on: nothing of it makes the door lock."""
    await window(**{CONF_LOCK_WHEN_ARMING: True})
    (entry,) = hass.config_entries.async_entries("house_alarm")
    await later(hass, freezer, 3600)
    await later(hass, freezer, 60)
    if before == "by hand":
        await _arm(hass, "night")
        await later(hass, freezer, 60)
    elif before == "by the lock":
        await set_state(hass, FRONT_LOCK, "locked")
        assert _panel(hass) == "armed_home"
    lock_calls.clear()
    _pushes(phones)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await set_state(hass, FRONT_LOCK, "unavailable")
    assert await hass.config_entries.async_setup(entry.entry_id)
    for state in ("unlocked", "locking", "unavailable", "unlocking", "opening", "unlocked"):
        await set_state(hass, FRONT_LOCK, state)
        await later(hass, freezer, 4)
    await later(hass, freezer, 60)
    # As without the switches: unlocked disarms what the lock had armed.
    assert _panel(hass) == ("armed_night" if before == "by hand" else "disarmed")
    assert (lock_calls, _pushes(phones)) == ([], [])


async def test_the_home_window_while_home_assistant_restarts(
    hass: HomeAssistant,
    window: Callable[..., Any],
    phones: dict[str, TestPhone],
    lock_calls: list[ServiceCall],
    freezer: FrozenDateTimeFactory,
) -> None:
    await window()
    (entry,) = hass.config_entries.async_entries("house_alarm")
    await later(hass, freezer, 3590)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await later(hass, freezer, 12)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await later(hass, freezer, 3600)
    assert (_panel(hass), lock_calls, _pushes(phones)) == ("disarmed", [], [])
