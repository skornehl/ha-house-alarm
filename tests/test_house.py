"""The house level: several partitions, and what they share."""
from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
import itertools
import random

import pytest

from custom_components.house_alarm.engine import (
    ARMED_STATUSES,
    MAIN,
    AlarmAcknowledged,
    AlarmEnded,
    AlarmRaised,
    AlarmUpdated,
    ArmingWarning,
    Effect,
    Engine,
    EngineConfig,
    FaultReason,
    FaultReported,
    Incident,
    Kind,
    LockState,
    Mode,
    ModeSettings,
    PartitionsOff,
    Role,
    SensorState,
    Status,
)
from custom_components.house_alarm.house import House

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
LOCK = "lock.test_door"
DOOR = "binary_sensor.test_door"
WINDOW = "binary_sensor.test_window"
WATER = "binary_sensor.test_water"
# A partition that follows the main one, and one that is armed by hand.
CELLAR = "cellar"
CELLAR_WINDOW = "binary_sensor.test_cellar_window"
GARAGE = "garage"
GATE = "binary_sensor.test_gate"
CELLAR_DOOR = "binary_sensor.test_cellar_door"
SIDE_DOOR = "binary_sensor.test_side_door"

OPEN, CLOSED, GONE = SensorState.OPEN, SensorState.CLOSED, SensorState.UNAVAILABLE


def at(seconds: float) -> datetime:
    """Return T0 plus some seconds."""
    return T0 + timedelta(seconds=seconds)


def configs(**changes: object) -> tuple[EngineConfig, dict[str, EngineConfig]]:
    """Return the configurations of a house with three partitions."""
    main = EngineConfig(
        sensors={DOOR: Role.ENTRY, WINDOW: Role.PERIMETER, WATER: Role.WATER}, lock=LOCK
    )
    main = replace(main, **changes)  # type: ignore[arg-type]
    cellar = replace(main, sensors={CELLAR_WINDOW: Role.PERIMETER}, follows=True)
    garage = EngineConfig(sensors={GATE: Role.PERIMETER}, lock="")
    return main, {CELLAR: cellar, GARAGE: garage}


def make(**changes: object) -> House:
    """Return a started house: everything closed, the door unlocked, nobody home."""
    counter = itertools.count(1)
    house = House(*configs(**changes), token_factory=lambda: f"t{next(counter)}")
    for sensor in (DOOR, WINDOW, WATER, CELLAR_WINDOW, GATE):
        assert house.set_sensor(sensor, CLOSED, T0) == []
    assert house.set_lock(LockState.UNLOCKED, T0) == []
    assert house.tick(T0) == []
    return house


def armed(**changes: object) -> House:
    """Return a house armed away by the lock, the garage by hand."""
    house = make(**changes)
    house.set_lock(LockState.LOCKED, T0)
    house.arm(Mode.AWAY, T0, GARAGE)
    house.tick(at(30))
    assert statuses(house) == [Status.ARMED_AWAY] * 3
    return house


def statuses(house: House) -> list[Status]:
    """Return the status of the main partition, the cellar and the garage."""
    return [house.partitions[key].status for key in (MAIN, CELLAR, GARAGE)]


def raised(effects: list[Effect]) -> tuple[str, Incident]:
    """Return partition and incident of the only effect, an AlarmRaised."""
    (effect,) = effects
    assert isinstance(effect, AlarmRaised)
    return effect.partition, effect.incident


def test_the_lock_arms_and_disarms_the_followers_only() -> None:
    house = make()
    house.set_lock(LockState.LOCKED, T0)
    assert statuses(house) == [Status.ARMING, Status.ARMING, Status.DISARMED]
    house.tick(at(30))
    assert statuses(house) == [Status.ARMED_AWAY, Status.ARMED_AWAY, Status.DISARMED]
    house.set_presence(True, at(40))
    assert statuses(house)[:2] == [Status.ARMED_HOME] * 2
    house.arm(Mode.AWAY, at(50), GARAGE)
    house.tick(at(80))
    house.set_lock(LockState.UNLOCKED, at(90))
    assert statuses(house) == [Status.DISARMED, Status.DISARMED, Status.ARMED_AWAY]


def test_open_windows_are_told_per_partition() -> None:
    house = make()
    house.set_sensor(CELLAR_WINDOW, OPEN, T0)
    assert house.set_lock(LockState.LOCKED, T0) == [
        ArmingWarning((CELLAR_WINDOW,), (), partition=CELLAR),
        PartitionsOff((GARAGE,)),
    ]


def test_by_hand_on_the_main_panel_and_on_the_one_of_a_partition() -> None:
    house = make()
    house.arm(Mode.NIGHT, T0)
    assert statuses(house) == [Status.ARMED_NIGHT, Status.ARMED_NIGHT, Status.DISARMED]
    # One partition alone.
    house.disarm(at(1), CELLAR)
    assert statuses(house) == [Status.ARMED_NIGHT, Status.DISARMED, Status.DISARMED]
    house.arm(Mode.HOME, at(2), GARAGE)
    house.disarm(at(3))
    assert statuses(house) == [Status.DISARMED, Status.DISARMED, Status.ARMED_HOME]


def test_arming_by_hand_during_an_alarm_leaves_the_followers_alone() -> None:
    house = armed()
    house.disarm(at(40), CELLAR)
    house.trigger(at(50))
    assert house.arm(Mode.AWAY, at(60)) == []
    assert statuses(house)[:2] == [Status.TRIGGERED, Status.DISARMED]


def test_alarm_in_one_partition_unlocking_disarms_the_other() -> None:
    house = armed()
    partition, incident = raised(house.set_sensor(CELLAR_WINDOW, OPEN, at(100)))
    assert partition == CELLAR
    assert incident.sensors == (CELLAR_WINDOW,)
    house.set_lock(LockState.UNLOCKED, at(110))
    assert statuses(house)[:2] == [Status.DISARMED, Status.TRIGGERED]
    # The other way round.
    house = armed()
    assert raised(house.set_sensor(WINDOW, OPEN, at(100)))[0] == MAIN
    house.set_lock(LockState.UNLOCKED, at(110))
    assert statuses(house)[:2] == [Status.TRIGGERED, Status.DISARMED]


def test_the_siren_stays_on_while_another_partition_needs_it() -> None:
    house = armed()
    _, first = raised(house.set_sensor(WINDOW, OPEN, at(100)))
    _, second = raised(house.set_sensor(GATE, OPEN, at(101)))
    _, water = raised(house.set_sensor(WATER, OPEN, at(102)))
    assert first.siren and second.siren and water.siren
    (effect,) = house.acknowledge(second.id, None, at(110))
    assert effect == AlarmAcknowledged(second, None, siren_off=False, partition=GARAGE)
    # Water belongs to the house: disarming leaves it, and the siren.
    (effect,) = house.disarm(at(120))
    assert isinstance(effect, AlarmEnded)
    assert effect.siren_off is False
    (effect,) = house.acknowledge(water.id, None, at(130))
    assert isinstance(effect, AlarmAcknowledged)
    assert effect.siren_off is True


def test_acknowledge_one_partition_or_the_whole_house() -> None:
    house = armed()
    house.set_sensor(WINDOW, OPEN, at(100))
    _, garage = raised(house.set_sensor(GATE, OPEN, at(101)))
    assert house.incident_for_token(garage.token) == garage
    assert house.incident_for_token("other") is None
    assert len(house.acknowledge(None, None, at(110), GARAGE)) == 1
    assert statuses(house) == [Status.TRIGGERED, Status.ARMED_AWAY, Status.ARMED_AWAY]
    assert [type(e) for e in house.acknowledge(None, None, at(120))] == [AlarmAcknowledged]
    assert house.incidents == {}


def test_test_mode_is_for_the_whole_house() -> None:
    house = armed(test_mode_duration=timedelta(0))
    house.set_test_mode(True, at(40))
    partition, incident = raised(house.set_sensor(GATE, OPEN, at(100)))
    assert partition == GARAGE
    assert incident.test is True
    assert incident.siren is False
    house.acknowledge(None, None, at(110))
    # Also after a restart.
    again = House(*configs(test_mode_duration=timedelta(0)))
    again.load(house.as_dict())
    assert again.test_mode(at(10**6)) is True
    assert raised(again.set_sensor(CELLAR_WINDOW, OPEN, at(120)))[1].test is True
    again.set_test_mode(False, at(130))
    again.acknowledge(None, None, at(140))
    again.set_sensor(CELLAR_WINDOW, CLOSED, at(150))
    assert raised(again.set_sensor(CELLAR_WINDOW, OPEN, at(160)))[1].test is False


@pytest.mark.parametrize("over", ["switched off", "ran out"])
def test_alarms_of_test_mode_end_in_every_partition(over: str) -> None:
    house = armed()
    house.set_test_mode(True, at(40))
    house.set_sensor(GATE, OPEN, at(100))
    house.set_sensor(GATE, CLOSED, at(101))
    house.set_sensor(CELLAR_WINDOW, OPEN, at(102))
    house.set_sensor(CELLAR_WINDOW, CLOSED, at(103))
    effects = house.set_test_mode(False, at(110)) if over == "switched off" else house.tick(at(3700))
    assert {(type(e), e.partition) for e in effects} == {(AlarmEnded, GARAGE), (AlarmEnded, CELLAR)}
    assert house.incidents == {}
    partition, incident = raised(house.set_sensor(GATE, OPEN, at(4000)))
    assert (partition, incident.test, incident.siren) == (GARAGE, False, True)


def test_every_partition_sounds_again_on_its_own() -> None:
    side_door = "binary_sensor.test_side_door"
    main, parts = configs()
    garage = replace(parts[GARAGE], sensors={GATE: Role.PERIMETER, side_door: Role.PERIMETER})
    house = House(main, {**parts, GARAGE: garage})
    for sensor in (WINDOW, GATE, side_door):
        house.set_sensor(sensor, CLOSED, T0)
    house.arm(Mode.AWAY, T0)
    house.arm(Mode.AWAY, T0, GARAGE)
    house.tick(at(60))
    _, in_house = raised(house.set_sensor(WINDOW, OPEN, at(100)))
    _, in_garage = raised(house.set_sensor(GATE, OPEN, at(5000)))
    # The one of the house is long over, the one of the garage is not.
    (effect,) = house.set_sensor(side_door, OPEN, at(5010))
    assert isinstance(effect, AlarmUpdated)
    assert house.incidents[in_house.id] == in_house
    assert house.incidents[in_garage.id].sounded is None


def test_a_partition_tells_that_it_sounds_again() -> None:
    side_door = "binary_sensor.test_side_door"
    main, parts = configs()
    garage = replace(parts[GARAGE], sensors={GATE: Role.PERIMETER, side_door: Role.PERIMETER})
    house = House(main, {**parts, GARAGE: garage})
    for sensor in (GATE, side_door):
        house.set_sensor(sensor, CLOSED, T0)
    house.arm(Mode.AWAY, T0, GARAGE)
    house.tick(at(60))
    raised(house.set_sensor(GATE, OPEN, at(100)))
    (effect,) = house.set_sensor(side_door, OPEN, at(5000))
    assert isinstance(effect, AlarmRaised)
    assert (effect.partition, effect.repeated_by) == (GARAGE, side_door)


def _with_doors() -> House:
    """Return a house with an entry door in every partition, all in an old alarm."""
    main, parts = configs()
    cellar = replace(
        parts[CELLAR], sensors={CELLAR_WINDOW: Role.PERIMETER, CELLAR_DOOR: Role.ENTRY}
    )
    garage = replace(parts[GARAGE], sensors={GATE: Role.PERIMETER, SIDE_DOOR: Role.ENTRY})
    house = House(main, {CELLAR: cellar, GARAGE: garage})
    for sensor in (DOOR, WINDOW, CELLAR_WINDOW, CELLAR_DOOR, GATE, SIDE_DOOR):
        house.set_sensor(sensor, CLOSED, T0)
    house.set_lock(LockState.LOCKED, T0)
    house.arm(Mode.AWAY, T0, GARAGE)
    house.tick(at(60))
    for sensor in (WINDOW, CELLAR_WINDOW, GATE):
        raised(house.set_sensor(sensor, OPEN, at(100)))
    return house


def _repeats(effects: list[Effect]) -> list[tuple[str, str | None]]:
    return [(e.partition, e.repeated_by) for e in effects if isinstance(e, AlarmRaised)]


def test_every_partition_waits_for_its_own_door() -> None:
    house = _with_doors()
    house.set_sensor(CELLAR_DOOR, OPEN, at(5000))
    house.set_sensor(SIDE_DOOR, OPEN, at(5010))
    # A window of the house does not end what the others wait for.
    assert house.next_deadline() == at(5030)
    assert _repeats(house.tick(at(5030))) == [(CELLAR, CELLAR_DOOR)]
    assert _repeats(house.tick(at(5040))) == [(GARAGE, SIDE_DOOR)]


def test_the_lock_counts_for_the_followers_and_somebody_at_home_for_all() -> None:
    house = _with_doors()
    for sensor in (DOOR, CELLAR_DOOR, SIDE_DOOR):
        house.set_sensor(sensor, OPEN, at(5000))
    house.set_lock(LockState.UNLOCKED, at(5010))
    assert _repeats(house.tick(at(5030))) == [(GARAGE, SIDE_DOOR)]
    house = _with_doors()
    house.set_sensor(SIDE_DOOR, OPEN, at(5000))
    house.set_presence(True, at(5010))
    assert _repeats(house.tick(at(5030))) == []


def test_the_waiting_of_a_partition_ends_with_its_alarm_and_survives_a_restart() -> None:
    house = _with_doors()
    house.set_sensor(CELLAR_DOOR, OPEN, at(5000))
    house.set_sensor(SIDE_DOOR, OPEN, at(5000))
    data = house.as_dict()
    again = House(house.main.config, {k: house.partitions[k].config for k in (CELLAR, GARAGE)})
    again.load(data)
    assert again.as_dict() == data
    again.acknowledge(None, None, at(5010), GARAGE)
    assert _repeats(again.tick(at(5030))) == [(CELLAR, CELLAR_DOOR)]


def test_test_mode_of_the_house_stops_the_waiting_of_a_partition() -> None:
    house = _with_doors()
    house.set_sensor(SIDE_DOOR, OPEN, at(5000))
    house.set_test_mode(True, at(5010))
    house.set_test_mode(False, at(5020))
    assert _repeats(house.tick(at(5030))) == []


def test_a_lock_that_fails_is_told_once() -> None:
    house = armed()
    assert house.set_lock(LockState.JAMMED, at(100)) == [FaultReported(LOCK, FaultReason.JAMMED)]
    assert house.faults == {LOCK}
    house.set_lock(LockState.LOCKED, at(110))
    house.set_lock(LockState.UNAVAILABLE, at(120))
    house.set_sensor(GATE, GONE, at(120))
    assert house.next_deadline() == at(420)
    assert house.tick(at(420)) == [
        FaultReported(LOCK, FaultReason.UNAVAILABLE),
        FaultReported(GATE, FaultReason.UNAVAILABLE, partition=GARAGE),
    ]
    # Short outages of the lock neither arm nor disarm a follower.
    house.set_lock(LockState.LOCKED, at(500))
    assert statuses(house) == [Status.ARMED_AWAY] * 3


def test_strict_unlock_has_one_alarm_for_the_door() -> None:
    house = armed(strict_unlock=True)
    house.set_lock(LockState.UNLOCKED, at(100))
    # The main partition deals with the door, the cellar stays armed.
    assert statuses(house)[:2] == [Status.PENDING, Status.ARMED_AWAY]
    partition, incident = raised(house.tick(at(130)))
    assert partition == MAIN
    assert incident.sensors == (LOCK,)
    assert statuses(house)[:2] == [Status.TRIGGERED, Status.ARMED_AWAY]
    # Someone comes home to the unlocked door: the cellar is off.
    house.set_presence(True, at(140))
    assert statuses(house)[:2] == [Status.TRIGGERED, Status.DISARMED]


def test_strict_unlock_in_time() -> None:
    for disarm in (
        lambda house: house.set_presence(True, at(110)),
        lambda house: house.disarm(at(110)),
    ):
        house = armed(strict_unlock=True)
        house.set_lock(LockState.UNLOCKED, at(100))
        assert disarm(house) == []
        assert statuses(house)[:2] == [Status.DISARMED] * 2
        # And the next locking arms both again.
        house.set_lock(LockState.LOCKED, at(200))
        assert statuses(house)[:2] == [house.main.status] * 2 != [Status.DISARMED] * 2


def test_strict_unlock_over_a_restart() -> None:
    house = armed(strict_unlock=True)
    house.set_lock(LockState.UNLOCKED, at(100))
    again = House(*configs(strict_unlock=True))
    again.load(house.as_dict())
    assert again.as_dict() == house.as_dict()
    again.set_presence(True, at(110))
    assert statuses(again)[:2] == [Status.DISARMED] * 2


def test_home_window_and_standby_of_a_follower() -> None:
    house = make(home_window=(time(22), time(6)))
    house.apply_options(T0)
    house.tick(T0)
    house.set_presence(True, T0)
    house.set_lock(LockState.LOCKED, at(60))
    assert [house.partitions[key].display_status for key in (MAIN, CELLAR)] == ["standby"] * 2
    house.tick(T0 + timedelta(hours=10))
    assert statuses(house)[:2] == [Status.ARMED_HOME] * 2
    house.tick(T0 + timedelta(hours=18))
    assert [house.partitions[key].held for key in (MAIN, CELLAR)] == [True, True]
    # The garage has no window.
    assert GARAGE not in {
        key for key, engine in house.partitions.items() if engine.next_deadline() is not None
    }


def _with_new_cellar(house: House) -> House:
    """Add the cellar to a house that only had the main partition."""
    main, partitions = configs()
    again = House(main, {CELLAR: partitions[CELLAR]})
    again.load({"engine": house.as_dict()["engine"]})
    return again


def test_a_new_follower_arms_with_what_is_open() -> None:
    house = _with_new_cellar(armed())
    # The inputs of a start: the window is open, the door still locked.
    assert house.set_sensor(CELLAR_WINDOW, OPEN, at(100)) == []
    assert house.set_lock(LockState.LOCKED, at(100)) == []
    assert house.started(at(100)) == [ArmingWarning((CELLAR_WINDOW,), (), partition=CELLAR)]
    house.tick(at(130))
    assert house.partitions[CELLAR].status is Status.ARMED_AWAY


def test_a_new_follower_knows_who_is_at_home() -> None:
    house = make()
    house.set_presence(True, T0)
    house.set_lock(LockState.LOCKED, T0)
    again = _with_new_cellar(house)
    again.set_sensor(CELLAR_WINDOW, CLOSED, at(10))
    again.started(at(10))
    assert again.partitions[CELLAR].status is Status.ARMED_HOME


def test_a_new_follower_stays_off_in_a_disarmed_house() -> None:
    house = armed()
    house.disarm(at(40))
    again = _with_new_cellar(house)
    again.set_sensor(CELLAR_WINDOW, CLOSED, at(50))
    again.started(at(50))
    assert again.partitions[CELLAR].status is Status.DISARMED
    # It follows from the next time on.
    again.set_lock(LockState.UNLOCKED, at(60))
    again.set_lock(LockState.LOCKED, at(70))
    assert again.partitions[CELLAR].status is Status.ARMING


def _changed(house: House, seconds: float, **follows: bool) -> House:
    """Restart with partitions that follow or no longer do."""
    main, parts = configs(home_window=house.main.config.home_window)
    window = main.home_window
    for key, follow in follows.items():
        parts[key] = replace(
            parts[key],
            follows=follow,
            lock=LOCK if follow else "",
            home_window=window if follow else None,
        )
    again = House(main, parts)
    again.load(house.as_dict())
    again.apply_options(at(seconds))
    return again


def test_a_follower_becomes_armed_by_hand() -> None:
    again = _changed(armed(), 50, cellar=False)
    assert again.started(at(50)) == []
    # It stays armed, but neither the door nor presence has a say any more.
    assert again.set_presence(True, at(60)) == []
    assert statuses(again) == [Status.ARMED_HOME, Status.ARMED_AWAY, Status.ARMED_AWAY]
    again.set_lock(LockState.UNLOCKED, at(70))
    assert statuses(again)[:2] == [Status.DISARMED, Status.ARMED_AWAY]


def test_a_waiting_follower_becomes_armed_by_hand() -> None:
    house = make(home_window=(time(22), time(6)))
    house.set_presence(True, T0)
    house.set_lock(LockState.LOCKED, T0)
    assert house.partitions[CELLAR].held is True
    again = _changed(house, 50, cellar=False)
    again.started(at(50))
    again.set_presence(False, at(60))
    assert statuses(again) == [Status.ARMING, Status.DISARMED, Status.DISARMED]


@pytest.mark.parametrize("by_hand", [True, False])
def test_armed_by_hand_becomes_a_follower(by_hand: bool) -> None:
    house = armed()
    if not by_hand:
        house.disarm(at(40), GARAGE)
    again = _changed(house, 50, garage=True)
    # The gate was opened meanwhile: not while arming on an old state.
    effects = again.set_sensor(GATE, OPEN, at(50), unloaded=True)
    if by_hand:
        # It was armed, so this is a break-in.
        assert raised(effects)[0] == GARAGE
        return
    assert effects == []
    assert again.started(at(50)) == [ArmingWarning((GATE,), (), partition=GARAGE)]
    assert statuses(again)[2] is Status.ARMING
    again.set_lock(LockState.UNLOCKED, at(60))
    assert statuses(again) == [Status.DISARMED] * 3


def test_state_of_an_unknown_format_starts_disarmed() -> None:
    house = armed()
    data = house.as_dict()
    data["partitions"][CELLAR]["format"] = 99
    data["partitions"]["removed"] = data["partitions"][GARAGE]
    again = House(*configs())
    again.load(data)
    assert statuses(again) == [Status.ARMED_AWAY, Status.DISARMED, Status.ARMED_AWAY]
    assert set(again.partitions) == {MAIN, CELLAR, GARAGE}


def test_partitions_armed_by_hand_are_named_when_the_house_arms_away() -> None:
    house = make()
    off = PartitionsOff((GARAGE,))
    # Somebody is at home: nothing to tell.
    house.set_presence(True, T0)
    assert house.set_lock(LockState.LOCKED, T0) == []
    # The last one leaves.
    assert house.set_presence(False, at(10)) == [off]
    assert house.tick(at(40)) == []
    # Whoever disarms one later knows.
    house.arm(Mode.AWAY, at(50), GARAGE)
    assert house.disarm(at(60), GARAGE) == []
    # Told once, also over a restart.
    again = House(*configs())
    again.load(house.as_dict())
    assert again.started(at(70)) == []
    # A vacation armed on the panel counts as well.
    assert house.arm(Mode.VACATION, at(80)) == []
    house.disarm(at(90))
    assert house.arm(Mode.VACATION, at(100)) == [off]
    house.disarm(at(110))
    house.arm(Mode.AWAY, at(120), GARAGE)
    assert house.arm(Mode.AWAY, at(130)) == []
    # The cellar follows; disarmed alone it was somebody's decision.
    house.disarm(at(140), CELLAR)
    assert house.tick(at(200)) == []


@pytest.mark.parametrize("alone", [True, False])
def test_removing_a_partition_ends_its_alarm(alone: bool) -> None:
    house = armed()
    _, incident = raised(house.set_sensor(GATE, OPEN, at(100)))
    if not alone:
        house.set_sensor(WATER, OPEN, at(101))
    (effect,) = house.remove(GARAGE, at(110))
    assert isinstance(effect, AlarmEnded)
    assert effect.incident.id == incident.id
    assert effect.partition == GARAGE
    # The water alarm of the house still needs the siren.
    assert effect.siren_off is alone
    assert statuses(house) == [Status.ARMED_AWAY, Status.ARMED_AWAY, Status.DISARMED]
    assert len(house.incidents) == (0 if alone else 1)


def test_removing_a_partition_ends_its_test_alarm() -> None:
    house = armed()
    raised(house.test_alarm(Kind.INTRUSION, Mode.AWAY, True, at(100), GARAGE))
    (effect,) = house.remove(GARAGE, at(110))
    assert isinstance(effect, AlarmAcknowledged)
    assert effect.siren_off is True
    assert house.incidents == {}


def test_two_alarms_at_once_are_acknowledged_on_their_own() -> None:
    house = armed()
    _, cellar = raised(house.set_sensor(CELLAR_WINDOW, OPEN, at(100)))
    _, garage = raised(house.set_sensor(GATE, OPEN, at(100)))
    assert cellar.id != garage.id and cellar.token != garage.token
    assert cellar.partition == CELLAR and garage.partition == GARAGE
    house.acknowledge(cellar.id, None, at(110))
    assert list(house.incidents) == [garage.id]
    assert statuses(house)[1:] == [Status.ARMED_AWAY, Status.TRIGGERED]


@pytest.mark.parametrize("window", [CLOSED, OPEN, GONE])
def test_a_sensor_moves_to_another_partition_while_armed(window: SensorState) -> None:
    house = armed()
    if window is GONE:
        house.set_sensor(WINDOW, GONE, at(50))
    data = house.as_dict()
    main, parts = configs(sensors={DOOR: Role.ENTRY, WATER: Role.WATER})
    parts[GARAGE] = replace(parts[GARAGE], sensors={GATE: Role.PERIMETER, WINDOW: Role.PERIMETER})
    again = House(main, parts)
    again.load(data)
    # The inputs of a start.
    effects = again.apply_sensor_modes(at(100))
    effects += again.set_sensor(WINDOW, window, at(100), unloaded=True)
    effects += again.started(at(100))
    assert statuses(again) == [Status.ARMED_AWAY] * 3
    assert effects == ([ArmingWarning((WINDOW,), (), partition=GARAGE)] if window is OPEN else [])
    # It belongs to the garage from now on.
    again.set_sensor(WINDOW, CLOSED, at(110))
    assert raised(again.set_sensor(WINDOW, OPEN, at(120)))[0] == GARAGE
    assert again.main.status is Status.ARMED_AWAY


def test_a_running_entry_delay_goes_on_when_its_sensor_moves() -> None:
    house = armed(away=ModeSettings(timedelta(0), timedelta(seconds=30)))
    assert house.set_sensor(DOOR, OPEN, at(100)) == []
    assert house.main.status is Status.PENDING
    main, parts = configs(sensors={WINDOW: Role.PERIMETER, WATER: Role.WATER})
    parts[GARAGE] = replace(parts[GARAGE], sensors={GATE: Role.PERIMETER, DOOR: Role.ENTRY})
    again = House(main, parts)
    again.load(house.as_dict())
    # Saving a form must not call off what may be a break-in.
    assert again.set_sensor(DOOR, OPEN, at(110), unloaded=True) == []
    partition, incident = raised(again.tick(at(130)))
    assert partition == MAIN
    assert incident.sensors == (DOOR,)


def test_missing_entities_go_to_their_partition() -> None:
    house = armed()
    assert house.set_missing(LOCK, at(70)) is True
    assert house.set_missing(GATE, at(70)) is True
    assert house.set_missing("person.test", at(70)) is False
    assert house.main.lock is LockState.UNAVAILABLE
    assert house.partitions[GARAGE].sensors[GATE] is GONE
    assert house.kind_of(WATER) is Kind.WATER
    assert house.kind_of(LOCK) is Kind.INTRUSION
    assert statuses(house) == [Status.ARMED_AWAY] * 3


def test_options_after_the_start_and_test_alarms() -> None:
    house = armed()
    main, partitions = configs(sensors={DOOR: Role.ENTRY, WINDOW: Role.INTERIOR})
    house.update_config(main, partitions)
    assert house.main.config.sensors[WINDOW] is Role.INTERIOR
    assert house.apply_sensor_modes(at(50)) == []
    partition, incident = raised(house.test_alarm(Kind.INTRUSION, None, False, at(60), GARAGE))
    assert partition == GARAGE
    assert incident.detached is True
    assert House(main).as_dict().keys() == {"engine"}


def _check_told(
    house: House, told: dict[str, set[str]], effects: list[Effect], where: tuple[object, ...]
) -> None:
    """Nothing is left out while armed that nobody was told about, and nobody twice.

    ``told``: the open sensors that were named per partition, by the push when
    arming or by the one of an alarm.
    """
    for effect in effects:
        if isinstance(effect, ArmingWarning):
            assert not set(effect.open) & told[effect.partition], (where, effect)
            told[effect.partition].update(effect.open)
    for key, engine in house.partitions.items():
        told[key] -= {sensor for sensor, state in engine.sensors.items() if state is CLOSED}
        alarms = [*engine.incidents.values()]
        alarms += [
            effect.incident
            for effect in effects
            if isinstance(effect, AlarmAcknowledged) and effect.partition == key
        ]
        for incident in alarms:
            # Also one that was closed and opened again during the alarm.
            told[key].update(set(incident.sensors) & set(engine.open_sensors()))
        if engine.status in ARMED_STATUSES:
            assert engine.bypassed <= told[key], (where, key, engine.bypassed - told[key])
        elif engine.status is Status.DISARMED:
            told[key].clear()


@pytest.mark.parametrize("strict", [False, True])
def test_random_sequences(strict: bool) -> None:
    """Follow the rules of a house with three partitions through random days.

    The cellar gets the same sensor signals as the main partition, so without
    ``strict_unlock`` both have to be in the same state all the time.
    """
    twins = {DOOR: "c_door", WINDOW: "c_window"}
    for seed in range(300):
        rnd = random.Random(seed)
        main = EngineConfig(
            sensors={DOOR: Role.ENTRY, WINDOW: Role.PERIMETER, WATER: Role.WATER},
            lock=LOCK,
            home=ModeSettings(timedelta(seconds=rnd.choice([0, 10]))),
            strict_unlock=strict,
            test_mode_duration=timedelta(0),
            home_window=(time(0), time(5)) if rnd.random() < 0.5 else None,
        )
        cellar = replace(
            main, sensors={twins[DOOR]: Role.ENTRY, twins[WINDOW]: Role.PERIMETER}, follows=True
        )
        garage = EngineConfig(sensors={GATE: Role.PERIMETER}, lock="")
        parts = {CELLAR: cellar, GARAGE: garage}
        house = House(main, parts)
        now = T0
        told: dict[str, set[str]] = {key: set() for key in house.partitions}
        house.apply_options(now)
        for sensor in (*twins, *twins.values(), WATER, GATE):
            house.set_sensor(sensor, CLOSED, now)
        house.set_lock(LockState.UNLOCKED, now)
        house.tick(now)
        for _ in range(60):
            now += timedelta(seconds=rnd.choice([0, 5, 31, 121, 301, 3600, 14000]))
            before = set(house.incidents)
            by_hand = statuses(house)[2]
            effects = house.tick(now)
            # On its own: the action may arm again what the time has disarmed.
            _check_told(house, told, effects, (seed, strict, now, "tick"))
            ticked = len(effects)
            match rnd.choice(["sensor"] * 6 + ["lock"] * 4 + ["presence"] * 3 + list("adgtmr")):
                case "sensor":
                    state = rnd.choice([OPEN, OPEN, CLOSED, CLOSED, GONE])
                    sensor = rnd.choice([*twins, WATER, GATE])
                    effects += house.set_sensor(sensor, state, now)
                    if sensor in twins:
                        effects += house.set_sensor(twins[sensor], state, now)
                    if sensor == GATE:
                        by_hand = statuses(house)[2]
                case "lock":
                    effects += house.set_lock(rnd.choice(list(LockState)), now)
                case "presence":
                    effects += house.set_presence(rnd.random() < 0.5, now)
                case "a":
                    effects += house.arm(rnd.choice(list(Mode)), now)
                case "d":
                    effects += house.disarm(now)
                case "g":
                    effects += (
                        house.arm(Mode.AWAY, now, GARAGE)
                        if rnd.random() < 0.7
                        else house.disarm(now, GARAGE)
                    )
                    by_hand = statuses(house)[2]
                case "t":
                    effects += house.acknowledge(None, None, now)
                    by_hand = statuses(house)[2]
                case "m":
                    effects += house.set_test_mode(rnd.random() < 0.5, now)
                    # Its alarms end with it, also the one of the garage.
                    by_hand = statuses(house)[2]
                case "r":
                    again = House(main, parts)
                    again.load(house.as_dict())
                    assert again.as_dict() == house.as_dict()
                    house = again

            where = (seed, strict, now, statuses(house))
            # The lock, presence and the window never touch the garage.
            if by_hand is not Status.ARMING:
                assert statuses(house)[2] is by_hand, where
            if not house.test_mode(now):
                assert not any(i.test for i in house.incidents.values()), where
            if not strict:
                assert house.main.display_status == house.partitions[CELLAR].display_status, where
            elif house.main.status is Status.DISARMED and not house.main.held:
                # In standby after an acknowledged alarm the cellar may still be
                # armed: with strict unlocking presence alone never disarms.
                assert house.partitions[CELLAR].status not in ARMED_STATUSES, where
            _check_told(house, told, effects[ticked:], where)
            for effect in effects:
                if isinstance(effect, FaultReported) and effect.entity == LOCK:
                    assert effect.partition == MAIN, where
                if isinstance(effect, AlarmRaised) and effect.incident.id not in before:
                    assert LOCK not in effect.incident.sensors or effect.partition == MAIN, where
                    if effect.incident.test:
                        assert not effect.incident.siren, where
                if isinstance(effect, AlarmAcknowledged | AlarmEnded) and effect.siren_off:
                    others = (
                        incident
                        for key, engine in house.partitions.items()
                        if key != effect.partition
                        for incident in engine.incidents.values()
                    )
                    assert not any(i.siren and i.id in before for i in others), where


def test_an_engine_alone_has_its_own_test_mode() -> None:
    main, _ = configs()
    assert Engine(main).test_mode(T0) is False
