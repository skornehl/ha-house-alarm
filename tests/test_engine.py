"""The alarm state machine, without Home Assistant.

All sensors are made up. Time is a fixed clock moved by hand.
"""
from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, time, timedelta
import itertools
from zoneinfo import ZoneInfo

import pytest

from custom_components.house_alarm.engine import (
    ROLE_KIND,
    AlarmAcknowledged,
    AlarmEnded,
    AlarmRaised,
    AlarmUpdated,
    ArmingWarning,
    ConfirmGroup,
    EndPolicy,
    EndReason,
    Engine,
    EngineConfig,
    FaultReason,
    FaultReported,
    Incident,
    Kind,
    KindSettings,
    LockState,
    Mode,
    ModeSettings,
    Role,
    SensorState,
    SensorUnconfirmed,
    Status,
    UpdateReason,
)

T0 = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)
LOCK = "lock.test_door"
DOOR = "binary_sensor.test_door"
WIN_A = "binary_sensor.test_window_a"
WIN_B = "binary_sensor.test_window_b"
WIN_B_TILT = "binary_sensor.test_window_b_tilt"
MOTION = "binary_sensor.test_motion"
WATER_A = "binary_sensor.test_water_a"
WATER_A_LEVEL = "binary_sensor.test_water_a_level"
WATER_B = "binary_sensor.test_water_b"
SMOKE_A = "binary_sensor.test_smoke_a"
SMOKE_B = "binary_sensor.test_smoke_b"

OPEN = SensorState.OPEN
CLOSED = SensorState.CLOSED
GONE = SensorState.UNAVAILABLE

SENSORS = {
    DOOR: Role.ENTRY,
    WIN_A: Role.PERIMETER,
    WIN_B: Role.PERIMETER,
    WIN_B_TILT: Role.PERIMETER,
    MOTION: Role.INTERIOR,
    WATER_A: Role.WATER,
    WATER_A_LEVEL: Role.WATER,
    WATER_B: Role.WATER,
    SMOKE_A: Role.SMOKE,
    SMOKE_B: Role.SMOKE,
}
GROUPS = {WIN_B: "device_b", WIN_B_TILT: "device_b", WATER_A: "device_w", WATER_A_LEVEL: "device_w"}
KINDS = {
    Kind.WATER: KindSettings(end_policy=EndPolicy.BUTTON, siren=True),
    Kind.SMOKE: KindSettings(
        end_policy=EndPolicy.AUTO, max_duration=timedelta(minutes=15), siren=True
    ),
}


def at(seconds: float) -> datetime:
    """Return T0 plus some seconds."""
    return T0 + timedelta(seconds=seconds)


def make(**changes: object) -> Engine:
    """Return an engine with every sensor closed and the door unlocked."""
    config = EngineConfig(
        sensors=SENSORS,
        lock=LOCK,
        groups=GROUPS,
        self_clearing=frozenset({MOTION}),
        kinds=KINDS,
    )
    config = replace(config, **changes)  # type: ignore[arg-type]
    counter = itertools.count(1)
    engine = Engine(config, token_factory=lambda: f"t{next(counter)}")
    for sensor in SENSORS:
        engine.set_sensor(sensor, CLOSED, T0)
    engine.set_lock(LockState.UNLOCKED, T0)
    return engine


def armed(mode: Mode, **changes: object) -> Engine:
    """Return an engine armed in a mode by locking the door."""
    engine = make(**changes)
    engine.set_presence(mode is Mode.HOME, T0)
    engine.set_lock(LockState.LOCKED, T0)
    engine.tick(at(60))
    assert engine.status is (Status.ARMED_HOME if mode is Mode.HOME else Status.ARMED_AWAY)
    return engine


def raised(effects: list[object]) -> Incident:
    """Return the incident of the only effect, an AlarmRaised."""
    assert len(effects) == 1
    effect = effects[0]
    assert isinstance(effect, AlarmRaised)
    return effect.incident


# Arming and disarming with the lock


def test_lock_with_someone_home_arms_home_at_once() -> None:
    engine = make()
    engine.set_presence(True, T0)
    assert engine.set_lock(LockState.LOCKED, T0) == []
    assert engine.status is Status.ARMED_HOME
    assert engine.display_status == "armed_home"
    assert engine.next_deadline() is None


def test_lock_with_nobody_home_waits_for_the_exit_delay() -> None:
    engine = make()
    engine.set_lock(LockState.LOCKED, T0)
    assert engine.status is Status.ARMING
    assert engine.next_deadline() == at(30)
    assert engine.tick(at(29)) == []
    assert engine.status is Status.ARMING
    assert engine.tick(at(30)) == []
    assert engine.status is Status.ARMED_AWAY


def test_mode_is_decided_when_the_exit_delay_ends() -> None:
    engine = make()
    engine.set_lock(LockState.LOCKED, T0)
    engine.set_presence(True, at(10))
    assert engine.status is Status.ARMING
    engine.tick(at(30))
    assert engine.status is Status.ARMED_HOME


def test_sensors_ignored_during_exit_delay() -> None:
    engine = make()
    engine.set_lock(LockState.LOCKED, T0)
    assert engine.set_sensor(WIN_A, OPEN, at(1)) == []
    engine.set_sensor(WIN_A, CLOSED, at(2))
    engine.tick(at(30))
    assert engine.bypassed == set()


def test_opened_during_the_exit_delay_is_named_at_its_end() -> None:
    engine = make(self_clearing=frozenset({MOTION}))
    engine.set_sensor(WIN_A, OPEN, T0)
    assert engine.set_lock(LockState.LOCKED, T0) == [ArmingWarning((WIN_A,), ())]
    # Nothing yet: it may close again on the way out, like the door.
    for sensor in (DOOR, WIN_B, MOTION):
        assert engine.set_sensor(sensor, OPEN, at(5)) == []
    engine.set_sensor(DOOR, CLOSED, at(10))
    assert engine.tick(at(30)) == [ArmingWarning((WIN_B,), ())]
    assert engine.bypassed == {WIN_A, WIN_B, MOTION}
    # Once: neither a change of the mode nor a restart names them again.
    again = Engine.from_dict(engine.config, engine.as_dict())
    assert again.arm(Mode.VACATION, at(40)) == []
    assert again.arm(Mode.AWAY, at(50)) == []


def test_named_again_when_it_was_closed_in_between() -> None:
    engine = make()
    engine.set_sensor(WIN_A, OPEN, T0)
    assert engine.set_lock(LockState.LOCKED, T0) == [ArmingWarning((WIN_A,), ())]
    engine.set_sensor(WIN_A, CLOSED, at(5))
    engine.set_sensor(WIN_A, OPEN, at(10))
    # Whoever closed it thinks it is closed.
    assert engine.tick(at(30)) == [ArmingWarning((WIN_A,), ())]


def test_restart_during_the_exit_delay_names_the_rest() -> None:
    engine = make()
    engine.set_sensor(WIN_A, OPEN, T0)
    engine.set_lock(LockState.LOCKED, T0)
    engine.set_sensor(WIN_B, OPEN, at(5))
    again = Engine.from_dict(engine.config, engine.as_dict())
    assert again.tick(at(30)) == [ArmingWarning((WIN_B,), ())]


def test_state_without_what_was_named_counts_as_named() -> None:
    engine = armed(Mode.AWAY)
    engine.bypassed = {WIN_A}
    engine.sensors[WIN_A] = OPEN
    data = engine.as_dict()
    del data["named"]
    # Written by an older version: no push right after the update.
    again = Engine.from_dict(engine.config, data)
    assert again.arm(Mode.VACATION, at(100)) == []
    assert again.bypassed == {WIN_A}


def test_opened_before_an_alarm_by_hand_is_named_after_it() -> None:
    engine = make()
    engine.set_lock(LockState.LOCKED, T0)
    engine.set_sensor(WIN_B, OPEN, at(5))
    engine.trigger(at(10))
    # The alarm by hand names nothing, so it is told when it is armed again.
    effects = engine.acknowledge(None, None, at(20))
    assert effects[1:] == [ArmingWarning((WIN_B,), ())]
    assert engine.status is Status.ARMED_AWAY


def test_unlock_during_exit_delay_disarms() -> None:
    engine = make()
    engine.set_lock(LockState.LOCKED, T0)
    assert engine.set_lock(LockState.UNLOCKED, at(5)) == []
    assert engine.status is Status.DISARMED
    assert engine.next_deadline() is None


def test_unlock_disarms() -> None:
    engine = armed(Mode.AWAY)
    assert engine.set_lock(LockState.UNLOCKED, at(100)) == []
    assert engine.status is Status.DISARMED
    assert engine.mode is None


def test_same_lock_state_twice_does_nothing() -> None:
    engine = armed(Mode.AWAY)
    assert engine.set_lock(LockState.LOCKED, at(100)) == []
    assert engine.status is Status.ARMED_AWAY


def test_unlock_while_disarmed_does_nothing() -> None:
    engine = armed(Mode.HOME)
    engine.disarm(at(100))
    engine.set_lock(LockState.UNAVAILABLE, at(101))
    assert engine.set_lock(LockState.UNLOCKED, at(102)) == []
    assert engine.status is Status.DISARMED


def test_open_windows_at_locking_are_reported_and_bypassed() -> None:
    engine = make()
    engine.set_sensor(WIN_A, OPEN, T0)
    engine.set_sensor(MOTION, GONE, T0)
    effects = engine.set_lock(LockState.LOCKED, at(1))
    assert effects == [ArmingWarning(open=(WIN_A,), unavailable=(MOTION,))]
    engine.tick(at(31))
    assert engine.bypassed == {WIN_A}
    # Bypassed until it closes, then watched again.
    engine.set_sensor(WIN_A, CLOSED, at(40))
    assert engine.bypassed == set()
    assert raised(engine.set_sensor(WIN_A, OPEN, at(50))).sensors == (WIN_A,)


def test_sensor_unavailable_at_locking_is_not_reported_again() -> None:
    engine = make()
    engine.set_sensor(WIN_A, GONE, T0)
    engine.set_lock(LockState.LOCKED, at(1))
    assert engine.tick(at(3600)) == []


def test_lock_back_from_unavailable_while_armed_keeps_armed() -> None:
    engine = armed(Mode.AWAY)
    engine.set_lock(LockState.UNAVAILABLE, at(100))
    assert engine.set_lock(LockState.LOCKED, at(110)) == []
    assert engine.status is Status.ARMED_AWAY



@pytest.mark.parametrize("outage", [LockState.UNAVAILABLE, LockState.JAMMED])
def test_lock_outage_after_disarming_with_the_code_does_not_arm(outage: LockState) -> None:
    engine = armed(Mode.AWAY)
    engine.disarm(at(100))
    engine.set_lock(outage, at(110))
    assert engine.set_lock(LockState.LOCKED, at(120)) == []
    assert engine.status is Status.DISARMED
    assert engine.faults == frozenset()


def test_lock_outage_after_arming_by_service_does_not_disarm() -> None:
    engine = make()
    engine.arm(Mode.AWAY, T0)
    engine.tick(at(60))
    engine.set_lock(LockState.UNAVAILABLE, at(100))
    assert engine.set_lock(LockState.UNLOCKED, at(110)) == []
    assert engine.status is Status.ARMED_AWAY


def test_lock_changed_during_an_outage_counts() -> None:
    engine = armed(Mode.AWAY)
    engine.set_lock(LockState.UNAVAILABLE, at(100))
    engine.set_lock(LockState.UNLOCKED, at(110))
    assert engine.status is Status.DISARMED


def test_lock_position_stored_before_it_was_kept() -> None:
    engine = armed(Mode.AWAY)
    engine.disarm(at(100))
    data = engine.as_dict()
    del data["lock_position"]
    restored = Engine.from_dict(engine.config, data)
    assert restored.lock_position is LockState.LOCKED
    restored.set_lock(LockState.UNAVAILABLE, at(110))
    assert restored.set_lock(LockState.LOCKED, at(120)) == []
    assert restored.status is Status.DISARMED
    # Stored during an outage: the position is not known.
    data["lock"] = LockState.UNAVAILABLE.value
    assert Engine.from_dict(engine.config, data).lock_position is None

# Presence


def test_armed_mode_follows_presence() -> None:
    engine = armed(Mode.HOME)
    assert engine.set_presence(False, at(100)) == []
    assert engine.status is Status.ARMED_AWAY
    engine.set_presence(True, at(200))
    assert engine.status is Status.ARMED_HOME
    assert engine.set_presence(True, at(300)) == []


def test_presence_while_disarmed_changes_nothing() -> None:
    engine = make()
    engine.set_presence(True, T0)
    assert engine.status is Status.DISARMED
    assert engine.mode is None


def test_arm_service_forces_the_mode() -> None:
    engine = make()
    engine.set_presence(True, T0)
    engine.arm(Mode.AWAY, T0)
    assert engine.status is Status.ARMING
    engine.tick(at(30))
    assert engine.status is Status.ARMED_AWAY
    engine.set_presence(False, at(40))
    engine.set_presence(True, at(50))
    assert engine.status is Status.ARMED_AWAY
    # Another arm call switches the forced mode.
    engine.arm(Mode.HOME, at(60))
    assert engine.status is Status.ARMED_HOME


def test_arm_service_during_exit_delay_fixes_the_mode() -> None:
    engine = make()
    engine.set_lock(LockState.LOCKED, T0)
    engine.arm(Mode.HOME, at(1))
    assert engine.status is Status.ARMING
    engine.tick(at(30))
    assert engine.status is Status.ARMED_HOME


def test_arm_service_while_triggered_does_nothing() -> None:
    engine = armed(Mode.AWAY)
    engine.set_sensor(WIN_A, OPEN, at(100))
    assert engine.arm(Mode.HOME, at(101)) == []
    assert engine.status is Status.TRIGGERED


# Intrusion alarms


def test_window_triggers_loud_alarm_when_away() -> None:
    engine = armed(Mode.AWAY)
    incident = raised(engine.set_sensor(WIN_A, OPEN, at(100)))
    assert incident == Incident(
        id="t1",
        token="t2",
        kind=Kind.INTRUSION,
        started=at(100),
        sensors=(WIN_A,),
        mode=Mode.AWAY,
        siren=True,
    )
    assert engine.status is Status.TRIGGERED
    assert engine.last == incident
    assert engine.active(Kind.INTRUSION) == incident


def test_window_triggers_silent_alarm_when_home() -> None:
    engine = armed(Mode.HOME)
    incident = raised(engine.set_sensor(WIN_A, OPEN, at(100)))
    assert incident.mode is Mode.HOME
    assert incident.siren is False


def test_siren_switch_per_mode() -> None:
    engine = armed(Mode.HOME)
    engine.set_siren_enabled(Mode.HOME, True)
    assert raised(engine.set_sensor(WIN_A, OPEN, at(100))).siren is True
    engine = armed(Mode.AWAY)
    engine.set_siren_enabled(Mode.AWAY, False)
    assert raised(engine.set_sensor(WIN_A, OPEN, at(100))).siren is False


def test_door_starts_entry_delay_and_unlock_disarms() -> None:
    engine = armed(Mode.AWAY)
    assert engine.set_sensor(DOOR, OPEN, at(100)) == []
    assert engine.status is Status.PENDING
    assert engine.next_deadline() == at(130)
    assert engine.set_lock(LockState.UNLOCKED, at(105)) == []
    assert engine.status is Status.DISARMED
    assert engine.next_deadline() is None


def test_entry_delay_runs_out() -> None:
    engine = armed(Mode.AWAY)
    engine.set_sensor(DOOR, OPEN, at(100))
    engine.set_sensor(DOOR, CLOSED, at(101))
    assert engine.status is Status.PENDING
    assert raised(engine.tick(at(130))).sensors == (DOOR,)
    assert engine.status is Status.TRIGGERED


def test_window_during_entry_delay_triggers_at_once() -> None:
    engine = armed(Mode.AWAY)
    engine.set_sensor(DOOR, OPEN, at(100))
    # Inside and the entry route follow the entry delay.
    assert engine.set_sensor(MOTION, OPEN, at(101)) == []
    assert raised(engine.set_sensor(WIN_A, OPEN, at(102))).sensors == (DOOR, WIN_A)
    assert engine.next_deadline() is None


def test_motion_only_counts_when_away() -> None:
    engine = armed(Mode.HOME)
    assert engine.set_sensor(MOTION, OPEN, at(100)) == []
    assert engine.status is Status.ARMED_HOME
    engine = armed(Mode.AWAY)
    assert raised(engine.set_sensor(MOTION, OPEN, at(100))).sensors == (MOTION,)


def test_door_when_home_triggers_at_once() -> None:
    engine = armed(Mode.HOME)
    assert raised(engine.set_sensor(DOOR, OPEN, at(100))).sensors == (DOOR,)


def test_more_sensors_join_the_alarm_once_per_device() -> None:
    engine = armed(Mode.AWAY)
    engine.set_sensor(WIN_B, OPEN, at(100))
    effects = engine.set_sensor(WIN_A, OPEN, at(101))
    assert len(effects) == 1
    update = effects[0]
    assert isinstance(update, AlarmUpdated)
    assert update.reason is UpdateReason.SENSOR_ADDED
    assert update.sensor == WIN_A
    assert update.incident.sensors == (WIN_B, WIN_A)
    # Same device as WIN_B.
    assert engine.set_sensor(WIN_B_TILT, OPEN, at(102)) == []


def test_unlock_does_not_end_a_triggered_alarm() -> None:
    engine = armed(Mode.AWAY)
    engine.set_sensor(WIN_A, OPEN, at(100))
    effects = engine.set_lock(LockState.UNLOCKED, at(110))
    assert len(effects) == 1
    update = effects[0]
    assert isinstance(update, AlarmUpdated)
    assert update.reason is UpdateReason.UNLOCKED
    assert update.sensor == LOCK
    assert update.incident.unlocked is True
    assert engine.status is Status.TRIGGERED
    # Reported once.
    engine.set_lock(LockState.LOCKED, at(120))
    assert engine.set_lock(LockState.UNLOCKED, at(130)) == []
    assert engine.status is Status.TRIGGERED


def test_acknowledge_rearms_and_bypasses_what_is_still_open() -> None:
    engine = armed(Mode.AWAY)
    incident = raised(engine.set_sensor(WIN_A, OPEN, at(100)))
    effects = engine.acknowledge(incident.id, "phone", at(110))
    assert effects == [AlarmAcknowledged(incident, "phone", siren_off=True)]
    assert engine.status is Status.ARMED_AWAY
    assert engine.display_status == "acknowledged"
    assert engine.incidents == {}
    assert engine.bypassed == {WIN_A}
    # Another window is a new alarm.
    second = raised(engine.set_sensor(WIN_B, OPEN, at(120)))
    assert second.id != incident.id
    assert engine.display_status == "triggered"


def test_acknowledge_leaves_out_the_second_contact_of_the_window() -> None:
    engine = armed(Mode.AWAY)
    raised(engine.set_sensor(WIN_B, OPEN, at(100)))
    # Same device: the alarm names the window once.
    assert engine.set_sensor(WIN_B_TILT, OPEN, at(101)) == []
    engine.acknowledge(None, None, at(110))
    assert engine.left_out() == {WIN_B, WIN_B_TILT}
    # Gone for a moment and still open: the window did not open again.
    for sensor in (WIN_B, WIN_B_TILT):
        engine.set_sensor(sensor, GONE, at(120))
        assert engine.set_sensor(sensor, OPEN, at(125)) == []
    assert engine.status is Status.ARMED_AWAY
    # Closed and opened again: an alarm, the other contact still open or not.
    engine.set_sensor(WIN_B_TILT, CLOSED, at(130))
    assert raised(engine.set_sensor(WIN_B_TILT, OPEN, at(140))).sensors == (WIN_B_TILT,)


def test_acknowledge_keeps_watching_what_is_closed() -> None:
    engine = armed(Mode.AWAY)
    raised(engine.set_sensor(WIN_B, OPEN, at(100)))
    engine.acknowledge(None, None, at(110))
    assert engine.left_out() == {WIN_B}
    # The other contact of the same device was closed.
    assert raised(engine.set_sensor(WIN_B_TILT, OPEN, at(120))).sensors == (WIN_B_TILT,)
    engine.acknowledge(None, None, at(130))
    # And so was another window.
    assert raised(engine.set_sensor(WIN_A, OPEN, at(140))).sensors == (WIN_A,)


def test_acknowledge_after_an_alarm_by_hand_during_the_exit_delay() -> None:
    engine = make()
    engine.set_sensor(WIN_A, OPEN, T0)
    assert engine.set_lock(LockState.LOCKED, T0) == [ArmingWarning((WIN_A,), ())]
    engine.trigger(at(5))
    engine.acknowledge(None, None, at(10))
    # Named when locking, so it stays out here too.
    engine.set_sensor(WIN_A, GONE, at(20))
    assert engine.set_sensor(WIN_A, OPEN, at(25)) == []
    assert engine.status is Status.ARMED_AWAY


def test_leaving_during_an_alarm_by_hand_in_the_exit_delay_names_the_window() -> None:
    home = ModeSettings(exit_delay=timedelta(seconds=10))
    engine = make(home=home, sensor_modes={WIN_A: frozenset({Mode.AWAY})})
    engine.set_presence(True, T0)
    engine.set_sensor(WIN_A, OPEN, T0)
    engine.set_lock(LockState.LOCKED, T0)
    engine.trigger(at(5))
    assert engine.set_presence(False, at(8)) == [ArmingWarning((WIN_A,), ())]
    engine.acknowledge(None, None, at(10))
    assert engine.left_out() == {WIN_A}


def test_acknowledge_follows_presence_changes_during_the_alarm() -> None:
    engine = armed(Mode.AWAY)
    incident = raised(engine.set_sensor(WIN_A, OPEN, at(100)))
    engine.set_presence(True, at(105))
    assert engine.status is Status.TRIGGERED
    engine.acknowledge(incident.id, None, at(110))
    assert engine.status is Status.ARMED_HOME


def test_disarm_ends_the_alarm() -> None:
    engine = armed(Mode.AWAY)
    incident = raised(engine.set_sensor(WIN_A, OPEN, at(100)))
    effects = engine.disarm(at(110))
    assert effects == [AlarmEnded(incident, EndReason.DISARMED, siren_off=True)]
    assert engine.status is Status.DISARMED
    assert engine.display_status == "disarmed"


def test_disarm_after_acknowledge_has_nothing_to_end() -> None:
    engine = armed(Mode.AWAY)
    incident = raised(engine.set_sensor(WIN_A, OPEN, at(100)))
    engine.acknowledge(incident.id, None, at(105))
    assert engine.disarm(at(110)) == []
    assert engine.bypassed == set()


def test_manual_trigger_while_disarmed() -> None:
    engine = make()
    engine.set_presence(True, T0)
    incident = raised(engine.trigger(at(10)))
    assert incident.manual is True
    assert incident.mode is Mode.HOME
    assert incident.sensors == ()
    assert engine.trigger(at(11)) == []
    # Locked meanwhile: arming starts after the acknowledgement.
    engine.set_lock(LockState.LOCKED, at(12))
    engine.acknowledge(incident.id, None, at(20))
    assert engine.status is Status.ARMED_HOME


def test_manual_trigger_acknowledged_with_door_unlocked_stays_disarmed() -> None:
    engine = make()
    incident = raised(engine.trigger(at(10)))
    assert engine.acknowledge(incident.id, None, at(20)) == [
        AlarmAcknowledged(incident, None, siren_off=True)
    ]
    assert engine.status is Status.DISARMED


def off_by_hand(**changes: object) -> Engine:
    """Return an engine somebody at home disarmed on the panel behind the locked door."""
    engine = armed(Mode.HOME, **changes)
    engine.disarm(at(70))
    return engine


def test_manual_trigger_while_disarmed_behind_a_locked_door_stays_disarmed() -> None:
    engine = off_by_hand()
    raised(engine.trigger(at(100)))
    assert [type(e) for e in engine.acknowledge(None, None, at(110))] == [AlarmAcknowledged]
    assert (engine.status, engine.mode, engine.display_status) == (
        Status.DISARMED, None, "disarmed",
    )
    assert engine.set_sensor(WIN_A, OPEN, at(120)) == []
    # Also when everybody leaves, like without an alarm.
    engine.set_presence(False, at(130))
    assert engine.status is Status.DISARMED


def test_unlocking_during_a_manual_alarm_stays_disarmed() -> None:
    engine = off_by_hand()
    engine.trigger(at(100))
    engine.set_lock(LockState.UNLOCKED, at(105))
    engine.acknowledge(None, None, at(110))
    assert engine.status is Status.DISARMED


@pytest.mark.parametrize("restart", [False, True])
def test_locking_during_a_manual_alarm_arms_after_it(restart: bool) -> None:
    """Whoever locked the door and left counts on it."""
    engine = off_by_hand()
    engine.trigger(at(100))
    engine.set_lock(LockState.UNLOCKED, at(105))
    engine.set_presence(False, at(106))
    engine.set_lock(LockState.LOCKED, at(107))
    if restart:
        engine = Engine.from_dict(engine.config, engine.as_dict())
    engine.acknowledge(None, None, at(110))
    assert engine.status is Status.ARMING and engine.mode is Mode.AWAY
    # Only for this alarm.
    engine.disarm(at(120))
    engine.trigger(at(130))
    engine.acknowledge(None, None, at(140))
    assert engine.status is Status.DISARMED


def test_locked_and_unlocked_again_during_a_manual_alarm_stays_disarmed() -> None:
    engine = make()
    engine.trigger(at(100))
    engine.set_lock(LockState.LOCKED, at(105))
    engine.set_lock(LockState.UNLOCKED, at(106))
    engine.acknowledge(None, None, at(110))
    assert engine.status is Status.DISARMED


def test_disarming_ends_a_manual_alarm_for_good() -> None:
    engine = off_by_hand()
    engine.trigger(at(100))
    engine.set_lock(LockState.UNLOCKED, at(105))
    engine.set_lock(LockState.LOCKED, at(106))
    engine.disarm(at(110))
    assert engine.status is Status.DISARMED
    assert "arms_later" not in engine.as_dict()


def test_a_manual_alarm_of_a_test_leaves_the_house_disarmed() -> None:
    engine = off_by_hand()
    engine.set_test_mode(True, at(90))
    engine.trigger(at(100))
    assert [type(e) for e in engine.set_test_mode(False, at(110))] == [AlarmEnded]
    assert engine.status is Status.DISARMED


def test_manual_trigger_while_arming() -> None:
    engine = make()
    engine.set_lock(LockState.LOCKED, T0)
    incident = raised(engine.trigger(at(5)))
    assert incident.mode is Mode.AWAY
    assert engine.next_deadline() is None
    engine.acknowledge(incident.id, None, at(10))
    assert engine.status is Status.ARMED_AWAY


def test_new_sensor_seen_first_while_armed_is_left_out_and_named() -> None:
    engine = armed(Mode.AWAY)
    del engine.sensors[WIN_A]
    # Moved here from another partition, or added while armed.
    assert engine.set_sensor(WIN_A, OPEN, at(100)) == [ArmingWarning((WIN_A,), ())]
    assert engine.bypassed == {WIN_A}
    # Named once, and it counts again once it was closed.
    assert engine.set_sensor(WIN_A, GONE, at(110)) == []
    assert engine.set_sensor(WIN_A, OPEN, at(120)) == []
    engine.set_sensor(WIN_A, CLOSED, at(130))
    assert raised(engine.set_sensor(WIN_A, OPEN, at(140))).sensors == (WIN_A,)


def test_new_motion_sensor_seen_first_while_armed_is_not_named() -> None:
    engine = armed(Mode.AWAY, self_clearing=frozenset({MOTION}))
    del engine.sensors[MOTION]
    assert engine.set_sensor(MOTION, OPEN, at(100)) == []
    assert engine.bypassed == {MOTION}


def test_unknown_sensor_and_disarmed_sensors_do_nothing() -> None:
    engine = make()
    assert engine.set_sensor("binary_sensor.not_configured", OPEN, T0) == []
    assert engine.set_sensor(WIN_A, OPEN, T0) == []
    assert engine.set_sensor(WIN_A, OPEN, T0) == []
    assert engine.open_sensors() == [WIN_A]
    assert engine.open_sensors(Kind.WATER) == []


# Test mode


def test_test_mode_marks_alarms_and_keeps_the_siren_off() -> None:
    engine = armed(Mode.AWAY)
    engine.set_test_mode(True, at(100))
    assert engine.test_mode(at(100)) is True
    assert engine.next_deadline() == at(100 + 3600)
    incident = raised(engine.set_sensor(WIN_A, OPEN, at(200)))
    assert incident.test is True
    assert incident.siren is False
    water = raised(engine.set_sensor(WATER_B, OPEN, at(210)))
    assert water.test is True
    assert water.siren is False


def test_test_mode_runs_out() -> None:
    engine = make()
    engine.set_test_mode(True, T0)
    engine.tick(at(3600))
    assert engine.test_mode(at(3600)) is False
    assert engine.test_mode_until is None
    assert engine.test_mode_on is False


def test_test_mode_off() -> None:
    engine = make()
    engine.set_test_mode(True, T0)
    engine.set_test_mode(False, at(1))
    assert engine.test_mode(at(2)) is False
    assert engine.next_deadline() is None


@pytest.mark.parametrize("over", ["switched off", "ran out"])
def test_alarms_of_test_mode_end_with_it(over: str) -> None:
    """A real detection later must not join them: quiet, without siren and script."""
    engine = armed(Mode.AWAY)
    engine.set_test_mode(True, at(100))
    water = raised(engine.set_sensor(WATER_A, OPEN, at(110)))
    engine.set_sensor(WATER_A, CLOSED, at(120))
    window = raised(engine.set_sensor(WIN_A, OPEN, at(130)))
    engine.set_sensor(WIN_A, CLOSED, at(140))
    assert engine.status is Status.TRIGGERED
    effects = engine.set_test_mode(False, at(150)) if over == "switched off" else engine.tick(at(3700))
    assert [(type(e), e.incident.id, e.reason, e.siren_off) for e in effects] == [
        (AlarmEnded, water.id, EndReason.TEST_OVER, False),
        (AlarmEnded, window.id, EndReason.TEST_OVER, False),
    ]
    # Armed as before, not "acknowledged": nobody did.
    assert engine.incidents == {}
    assert engine.display_status == "armed_away"
    real = raised(engine.set_sensor(WATER_A, OPEN, at(8000)))
    assert (real.test, real.siren) == (False, True)
    real = raised(engine.set_sensor(WIN_A, OPEN, at(8010)))
    assert (real.test, real.siren) == (False, True)


def test_what_still_detects_after_test_mode_is_real() -> None:
    engine = armed(Mode.AWAY)
    engine.set_test_mode(True, at(100))
    engine.set_sensor(WATER_A, OPEN, at(110))
    engine.set_sensor(WATER_B, OPEN, at(111))
    engine.set_sensor(WIN_A, OPEN, at(112))
    effects = engine.set_test_mode(False, at(120))
    assert [type(e) for e in effects] == [AlarmEnded, AlarmRaised, AlarmUpdated, AlarmEnded]
    real = engine.active(Kind.WATER)
    assert real is not None
    assert (real.test, real.siren, real.sensors) == (False, True, (WATER_A, WATER_B))
    # The open window stays out, like after "Alarm off": its push named it.
    assert engine.status is Status.ARMED_AWAY
    assert engine.left_out() == {WIN_A}


def test_unlocked_during_a_test_alarm() -> None:
    """Unlocking does not end an alarm; once the test is over it counts."""
    engine = armed(Mode.AWAY)
    engine.set_test_mode(True, at(100))
    engine.set_sensor(WIN_A, OPEN, at(110))
    engine.set_sensor(WIN_B, OPEN, at(111))
    engine.set_lock(LockState.UNLOCKED, at(120))
    assert engine.status is Status.TRIGGERED
    assert [type(e) for e in engine.set_test_mode(False, at(130))] == [AlarmEnded]
    assert engine.status is Status.DISARMED
    assert engine.set_sensor(DOOR, OPEN, at(140)) == []


def test_unlocked_during_a_test_alarm_with_nobody_at_home() -> None:
    """Strict unlocking: the door still needs somebody at home, or the code."""
    engine = armed(Mode.AWAY, strict_unlock=True)
    engine.set_test_mode(True, at(100))
    engine.set_sensor(WIN_A, OPEN, at(110))
    engine.set_lock(LockState.UNLOCKED, at(120))
    assert [type(e) for e in engine.set_test_mode(False, at(130))] == [AlarmEnded]
    assert engine.status is Status.PENDING
    engine.set_presence(True, at(135))
    assert engine.status is Status.DISARMED


def test_armed_by_hand_with_an_open_lock_stays_armed_after_the_test() -> None:
    engine = make()
    engine.arm(Mode.AWAY, at(0))
    engine.tick(at(60))
    engine.set_test_mode(True, at(100))
    engine.set_sensor(WIN_A, OPEN, at(110))
    engine.set_test_mode(False, at(130))
    assert engine.status is Status.ARMED_AWAY


def test_detection_before_test_mode_was_told_to_be_over() -> None:
    """Between the end of test mode and the next ``tick``, as after a restart."""
    engine = armed(Mode.AWAY)
    engine.set_test_mode(True, at(100))
    engine.set_sensor(WATER_A, OPEN, at(110))
    engine.set_sensor(WATER_A, CLOSED, at(111))
    engine.set_sensor(WIN_A, OPEN, at(112))
    effects = engine.set_sensor(WIN_B, OPEN, at(5000))
    assert [type(e) for e in effects] == [AlarmEnded, AlarmEnded, AlarmRaised]
    assert effects[-1].incident.sensors == (WIN_B,)
    assert effects[-1].incident.test is False
    assert engine.status is Status.TRIGGERED


def test_a_stored_test_goes_on_after_a_restart() -> None:
    engine = armed(Mode.AWAY)
    engine.set_test_mode(True, at(100))
    water = raised(engine.set_sensor(WATER_A, OPEN, at(110)))
    again = Engine.from_dict(engine.config, engine.as_dict())
    assert again.set_sensor(WATER_A, OPEN, at(200)) == []
    assert again.incidents == {water.id: water}
    (update,) = again.set_sensor(WATER_A, CLOSED, at(210))
    assert isinstance(update, AlarmUpdated) and update.reason is UpdateReason.CLEARED


def test_a_stored_alarm_of_a_test_that_is_over() -> None:
    """The stored states are old: only what reports again at the start is real."""
    engine = armed(Mode.AWAY)
    engine.set_test_mode(True, at(100))
    engine.set_sensor(WATER_A, OPEN, at(110))
    engine.set_sensor(WATER_B, OPEN, at(111))
    again = Engine.from_dict(engine.config, engine.as_dict())
    (ended,) = again.set_sensor(WATER_B, CLOSED, at(5000))
    assert isinstance(ended, AlarmEnded) and ended.reason is EndReason.TEST_OVER
    real = raised(again.set_sensor(WATER_A, OPEN, at(5000)))
    assert (real.test, real.sensors) == (False, (WATER_A,))


def test_a_stored_alarm_of_a_test_that_is_over_ends_when_clear() -> None:
    """What the sensors said during the test is forgotten, also that they detected."""
    engine = armed(Mode.AWAY)
    engine.set_test_mode(True, at(100))
    engine.set_sensor(WATER_A, OPEN, at(110))
    again = Engine.from_dict(engine.config, engine.as_dict())
    again.set_sensor(WATER_A, GONE, at(5000))
    assert again.incidents == {}
    real = raised(again.set_sensor(WATER_B, OPEN, at(5001)))
    (update,) = again.set_sensor(WATER_B, CLOSED, at(5002))
    assert isinstance(update, AlarmUpdated) and update.incident.id == real.id
    assert update.reason is UpdateReason.CLEARED


def test_test_alarms_leave_real_ones_alone() -> None:
    """The button and the action: next to a real alarm, also when test mode ends."""
    engine = armed(Mode.AWAY)
    water = raised(engine.set_sensor(WATER_A, OPEN, at(100)))
    window = raised(engine.set_sensor(WIN_A, OPEN, at(101)))
    for kind in (Kind.WATER, Kind.INTRUSION):
        engine.test_alarm(kind, None, False, at(110))
    engine.set_test_mode(True, at(120))
    assert engine.set_test_mode(False, at(130)) == []
    assert {water.id, window.id} < engine.incidents.keys()
    assert engine.active(Kind.WATER) == water and engine.active(Kind.INTRUSION) == window
    # A detection joins the real one, in test mode as well.
    engine.set_test_mode(True, at(140))
    (update,) = engine.set_sensor(WATER_B, OPEN, at(150))
    assert isinstance(update, AlarmUpdated)
    assert (update.incident.id, update.incident.test) == (water.id, False)


def test_test_mode_without_an_end() -> None:
    engine = armed(Mode.AWAY, test_mode_duration=timedelta(0))
    engine.set_test_mode(True, at(100))
    assert engine.test_mode_until is None
    assert engine.next_deadline() is None
    engine.tick(at(100 + 365 * 24 * 3600))
    assert engine.test_mode(at(100 + 365 * 24 * 3600)) is True
    assert raised(engine.set_sensor(WIN_A, OPEN, at(200))).test is True
    # Survives a restart, and switching it off still works.
    restored = Engine.from_dict(engine.config, engine.as_dict())
    assert restored.test_mode(at(10**8)) is True
    restored.set_test_mode(False, at(300))
    assert restored.test_mode(at(301)) is False


def test_test_mode_follows_a_changed_duration() -> None:
    timed = make()
    timed.set_test_mode(True, T0)
    data = timed.as_dict()
    # Changed to 0 while on: stays on without an end.
    permanent = Engine.from_dict(replace(timed.config, test_mode_duration=timedelta(0)), data)
    permanent.apply_test_mode_duration(at(10))
    assert permanent.test_mode_until is None
    assert permanent.next_deadline() is None
    assert permanent.test_mode(at(10**8)) is True
    # Changed back to a time: ends that long from now.
    timed = Engine.from_dict(timed.config, permanent.as_dict())
    timed.apply_test_mode_duration(at(20))
    assert timed.test_mode_until == at(20 + 3600)
    assert timed.next_deadline() == at(20 + 3600)
    # The same time again (a reload): the running end stays.
    same = Engine.from_dict(timed.config, timed.as_dict())
    same.apply_test_mode_duration(at(25))
    assert same.test_mode_until == at(20 + 3600)
    # Another time, longer or shorter: ends that long from the change.
    longer = Engine.from_dict(replace(timed.config, test_mode_duration=timedelta(hours=8)), same.as_dict())
    longer.apply_test_mode_duration(at(30))
    assert longer.test_mode_until == at(30 + 8 * 3600)
    shorter = Engine.from_dict(timed.config, longer.as_dict())
    shorter.apply_test_mode_duration(at(40))
    assert shorter.test_mode_until == at(40 + 3600)
    assert shorter.next_deadline() == at(40 + 3600)
    # Stored before the duration was kept: only on or without an end is known.
    data = shorter.as_dict()
    del data["test_mode_duration"]
    old = Engine.from_dict(replace(timed.config, test_mode_duration=timedelta(hours=8)), data)
    old.apply_test_mode_duration(at(50))
    assert old.test_mode_until == at(40 + 3600)
    old = Engine.from_dict(replace(timed.config, test_mode_duration=timedelta(0)), data)
    old.apply_test_mode_duration(at(50))
    assert old.test_mode_until is None
    # Off stays off.
    off = make(test_mode_duration=timedelta(0))
    off.apply_test_mode_duration(at(40))
    assert off.test_mode(at(40)) is False


def test_test_mode_stored_before_it_could_stay_on() -> None:
    engine = make()
    engine.set_test_mode(True, T0)
    data = engine.as_dict()
    del data["test_mode"]
    assert Engine.from_dict(engine.config, data).test_mode(at(10)) is True
    engine.set_test_mode(False, at(1))
    data = engine.as_dict()
    del data["test_mode"]
    assert Engine.from_dict(engine.config, data).test_mode(at(10)) is False


def test_test_alarm_does_not_touch_the_panel() -> None:
    engine = armed(Mode.HOME)
    incident = raised(engine.test_alarm(Kind.INTRUSION, None, False, at(100)))
    assert incident.detached is True
    assert incident.test is True
    assert incident.mode is Mode.HOME
    assert engine.status is Status.ARMED_HOME
    assert engine.last is None
    assert engine.active(Kind.INTRUSION) is None
    engine.acknowledge(incident.id, "phone", at(110))
    assert engine.status is Status.ARMED_HOME
    assert engine.display_status == "armed_home"


def test_test_alarm_with_siren_and_auto_end() -> None:
    engine = make()
    incident = raised(engine.test_alarm(Kind.SMOKE, Mode.AWAY, True, T0))
    assert incident.mode is None
    assert incident.siren is True
    effects = engine.tick(at(900))
    assert effects == [AlarmEnded(incident, EndReason.TIMEOUT, siren_off=True)]


# Water and smoke


def test_water_raises_an_alarm_even_when_disarmed() -> None:
    engine = make()
    incident = raised(engine.set_sensor(WATER_B, OPEN, T0))
    assert incident.kind is Kind.WATER
    assert incident.mode is None
    assert incident.siren is True
    assert engine.status is Status.DISARMED
    # Same device once, another sensor joins.
    engine.set_sensor(WATER_A, OPEN, at(1))
    assert engine.set_sensor(WATER_A_LEVEL, OPEN, at(2)) == []
    active = engine.active(Kind.WATER)
    assert active is not None
    assert active.sensors == (WATER_B, WATER_A)


def test_water_without_siren() -> None:
    engine = make(kinds={Kind.WATER: KindSettings(siren=False)})
    assert raised(engine.set_sensor(WATER_B, OPEN, T0)).siren is False


def test_button_policy_keeps_the_alarm_after_the_water_is_gone() -> None:
    engine = make()
    engine.set_sensor(WATER_B, OPEN, T0)
    engine.set_sensor(WATER_A, OPEN, at(1))
    assert engine.set_sensor(WATER_B, CLOSED, at(2)) == []
    effects = engine.set_sensor(WATER_A, CLOSED, at(3))
    assert len(effects) == 1
    update = effects[0]
    assert isinstance(update, AlarmUpdated)
    assert update.reason is UpdateReason.CLEARED
    assert update.incident.cleared is True
    # Reported once; water again lifts it.
    engine.set_sensor(WATER_A_LEVEL, OPEN, at(4))
    (back,) = engine.set_sensor(WATER_A_LEVEL, CLOSED, at(5))
    assert isinstance(back, AlarmUpdated)
    assert back.incident.cleared is True
    assert engine.set_sensor(WATER_A, CLOSED, at(5)) == []
    effects = engine.set_sensor(WATER_B, OPEN, at(6))
    assert len(effects) == 1
    again = effects[0]
    assert isinstance(again, AlarmUpdated)
    assert again.reason is UpdateReason.SENSOR_ADDED
    assert again.incident.cleared is False
    acked = engine.acknowledge(None, "phone", at(7))
    assert acked == [AlarmAcknowledged(again.incident, "phone", siren_off=True)]


def test_cleared_flag_without_change_reports_nothing() -> None:
    engine = make()
    engine.set_sensor(WATER_B, OPEN, T0)
    engine.set_sensor(WATER_B, CLOSED, at(1))
    engine.set_sensor(WATER_B, GONE, at(2))
    # Back from unavailable as closed: already cleared.
    assert engine.set_sensor(WATER_B, CLOSED, at(3)) == []


def test_auto_policy_ends_smoke_when_it_clears() -> None:
    engine = make()
    incident = raised(engine.set_sensor(SMOKE_A, OPEN, T0))
    engine.set_sensor(SMOKE_B, OPEN, at(1))
    assert engine.set_sensor(SMOKE_A, CLOSED, at(2)) == []
    effects = engine.set_sensor(SMOKE_B, CLOSED, at(3))
    assert len(effects) == 1
    ended = effects[0]
    assert isinstance(ended, AlarmEnded)
    assert ended.reason is EndReason.CLEARED
    assert ended.siren_off is True
    assert ended.incident.id == incident.id
    assert engine.next_deadline() is None


def test_auto_policy_ends_smoke_after_the_maximum() -> None:
    engine = make()
    incident = raised(engine.set_sensor(SMOKE_A, OPEN, T0))
    assert engine.next_deadline() == at(900)
    effects = engine.tick(at(900))
    assert effects == [
        AlarmEnded(incident, EndReason.TIMEOUT, siren_off=True, still_active=(SMOKE_A,))
    ]
    assert engine.active(Kind.SMOKE) is None


def test_closing_without_an_alarm_does_nothing() -> None:
    engine = make()
    engine.set_sensor(SMOKE_A, GONE, T0)
    assert engine.set_sensor(SMOKE_A, CLOSED, at(1)) == []


def test_siren_stays_on_while_another_alarm_needs_it() -> None:
    engine = make()
    water = raised(engine.set_sensor(WATER_B, OPEN, T0))
    smoke = raised(engine.set_sensor(SMOKE_A, OPEN, at(1)))
    assert engine.acknowledge(water.id, None, at(2)) == [
        AlarmAcknowledged(water, None, siren_off=False)
    ]
    assert engine.acknowledge(smoke.id, None, at(3)) == [
        AlarmAcknowledged(smoke, None, siren_off=True)
    ]


def test_disarm_keeps_water_and_smoke() -> None:
    engine = armed(Mode.AWAY)
    engine.set_sensor(WATER_B, OPEN, at(100))
    assert engine.disarm(at(110)) == []
    assert engine.active(Kind.WATER) is not None


# Acknowledging


def test_acknowledge_all_and_unknown() -> None:
    engine = armed(Mode.AWAY)
    intrusion = raised(engine.set_sensor(WIN_A, OPEN, at(100)))
    water = raised(engine.set_sensor(WATER_B, OPEN, at(101)))
    assert engine.incident_for_token(water.token) == water
    assert engine.incident_for_token("wrong") is None
    # Anything may come in from a phone.
    assert engine.incident_for_token("wrong token with ümlauts") is None
    assert engine.acknowledge("unknown", None, at(102)) == []
    effects = engine.acknowledge(None, "service", at(103))
    assert effects == [
        AlarmAcknowledged(intrusion, "service", siren_off=False),
        AlarmAcknowledged(water, "service", siren_off=True),
    ]
    assert engine.status is Status.ARMED_AWAY


def test_smoke_does_not_end_while_the_detector_that_saw_it_is_gone() -> None:
    """A burnt detector says nothing; another one that is clear does not end the alarm."""
    engine = make()
    engine.set_sensor(SMOKE_A, OPEN, at(0))
    engine.set_sensor(SMOKE_A, GONE, at(30))
    engine.set_sensor(SMOKE_B, GONE, at(31))
    assert engine.set_sensor(SMOKE_B, CLOSED, at(40)) == []
    assert engine.active(Kind.SMOKE) is not None
    # Also after a restart.
    engine = Engine.from_dict(engine.config, engine.as_dict())
    assert engine.set_sensor(SMOKE_B, OPEN, at(50)) != []
    assert engine.set_sensor(SMOKE_B, CLOSED, at(60)) == []
    # Back and clear: over.
    (ended,) = engine.set_sensor(SMOKE_A, CLOSED, at(70))
    assert isinstance(ended, AlarmEnded) and ended.reason is EndReason.CLEARED


def test_water_is_not_cleared_while_the_sensor_that_saw_it_is_gone() -> None:
    engine = make()
    engine.set_sensor(WATER_A, OPEN, at(0))
    engine.set_sensor(WATER_A, GONE, at(30))
    assert engine.set_sensor(WATER_B, CLOSED, at(40)) == []
    assert engine.set_sensor(WATER_B, OPEN, at(41)) != []
    assert engine.set_sensor(WATER_B, CLOSED, at(42)) == []
    incident = engine.active(Kind.WATER)
    assert incident is not None and not incident.cleared


# An acknowledged sensor that still detects


LIMIT = 15 * 60


def wet(*sensors: str, **changes: object) -> Engine:
    """Return an engine whose water sensors still detect after "Alarm off"."""
    engine = make(**changes)
    for sensor in sensors or (WATER_A,):
        engine.set_sensor(sensor, OPEN, at(0))
    engine.acknowledge(None, None, at(10))
    return engine


@pytest.mark.parametrize("role", [r for r in Role if ROLE_KIND[r] is not Kind.INTRUSION])
def test_a_short_outage_of_an_acknowledged_sensor_is_no_new_alarm(role: Role) -> None:
    engine = wet(WATER_A, sensors={WATER_A: role, WATER_B: role})
    assert engine.set_sensor(WATER_A, GONE, at(100)) == []
    assert engine.set_sensor(WATER_A, OPEN, at(130)) == []
    assert engine.incidents == {}
    # Another one of the kind raises an alarm at once, for itself only.
    assert raised(engine.set_sensor(WATER_B, OPEN, at(140))).sensors == (WATER_B,)


def test_an_acknowledged_sensor_counts_again_once_it_was_clear() -> None:
    engine = wet()
    engine.set_sensor(WATER_A, GONE, at(100))
    assert engine.set_sensor(WATER_A, CLOSED, at(130)) == []
    assert raised(engine.set_sensor(WATER_A, OPEN, at(140))).sensors == (WATER_A,)


def test_after_a_long_outage_an_acknowledged_sensor_raises_an_alarm() -> None:
    """Nobody knows whether it is the same leak. Every outage counts for itself."""
    engine = wet()
    for start in (100, 2000):
        engine.set_sensor(WATER_A, GONE, at(start))
        assert engine.set_sensor(WATER_A, OPEN, at(start + LIMIT)) == []
    engine.set_sensor(WATER_A, GONE, at(4000))
    assert raised(engine.set_sensor(WATER_A, OPEN, at(4001 + LIMIT))).sensors == (WATER_A,)


def test_an_acknowledged_sensor_stays_out_of_the_next_alarm() -> None:
    engine = wet()
    engine.set_sensor(WATER_A, GONE, at(100))
    alarm = raised(engine.set_sensor(WATER_B, OPEN, at(110)))
    assert engine.set_sensor(WATER_A, OPEN, at(500)) == []
    assert engine.active(Kind.WATER) == alarm


def test_both_sensors_of_an_acknowledged_device_are_dealt_with() -> None:
    """The alarm names one per device."""
    engine = wet(WATER_A, WATER_A_LEVEL)
    for sensor in (WATER_A, WATER_A_LEVEL):
        engine.set_sensor(sensor, GONE, at(100))
        assert engine.set_sensor(sensor, OPEN, at(130)) == []


def test_another_kind_in_the_same_device_is_not_dealt_with() -> None:
    engine = make(
        sensors={SMOKE_A: Role.SMOKE, SMOKE_B: Role.HEAT},
        groups={SMOKE_A: "device_s", SMOKE_B: "device_s"},
        kinds={Kind.HEAT: KindSettings(end_policy=EndPolicy.AUTO)},
    )
    smoke = raised(engine.set_sensor(SMOKE_A, OPEN, at(0)))
    engine.set_sensor(SMOKE_B, OPEN, at(1))
    engine.acknowledge(smoke.id, None, at(10))
    assert [type(e) for e in engine.tick(at(1000))] == [AlarmEnded]
    assert engine.incidents == {}
    for sensor, alarms in ((SMOKE_A, 0), (SMOKE_B, 1)):
        engine.set_sensor(sensor, GONE, at(2000))
        assert len(engine.set_sensor(sensor, OPEN, at(2010))) == alarms


def test_acknowledged_while_the_sensor_does_not_answer() -> None:
    """A detector that stopped in the alarm: the time runs from the acknowledgement."""
    for back, quiet in ((1000 + LIMIT, True), (1001 + LIMIT, False)):
        engine = make()
        engine.set_sensor(SMOKE_A, OPEN, at(0))
        engine.set_sensor(SMOKE_A, GONE, at(30))
        engine.acknowledge(None, None, at(1000))
        assert (engine.set_sensor(SMOKE_A, OPEN, at(back)) == []) is quiet


def test_what_nobody_acknowledged_raises_an_alarm_after_an_outage() -> None:
    engine = make()
    engine.set_sensor(SMOKE_A, OPEN, at(0))
    (ended,) = engine.tick(at(LIMIT))
    assert isinstance(ended, AlarmEnded) and ended.reason is EndReason.TIMEOUT
    # Another alarm that is acknowledged does not name it.
    engine.set_sensor(SMOKE_B, OPEN, at(1000))
    engine.acknowledge(None, None, at(1010))
    engine.set_sensor(SMOKE_A, GONE, at(1020))
    assert raised(engine.set_sensor(SMOKE_A, OPEN, at(1030))).sensors == (SMOKE_A,)


def test_acknowledged_in_test_mode_counts_only_for_the_test() -> None:
    engine = make()
    engine.set_test_mode(True, at(0))
    engine.set_sensor(WATER_A, OPEN, at(10))
    engine.acknowledge(None, None, at(20))
    engine.set_sensor(WATER_A, GONE, at(30))
    assert engine.set_sensor(WATER_A, OPEN, at(40)) == []
    assert engine.set_test_mode(False, at(50)) == []
    engine.set_sensor(WATER_A, GONE, at(60))
    real = raised(engine.set_sensor(WATER_A, OPEN, at(70)))
    assert (real.test, real.siren) == (False, True)


def test_the_end_of_test_mode_raises_nothing_for_an_acknowledged_sensor() -> None:
    engine = wet()
    engine.set_test_mode(True, at(20))
    engine.set_sensor(WATER_B, OPEN, at(30))
    ended, real = engine.set_test_mode(False, at(40))
    assert isinstance(ended, AlarmEnded) and isinstance(real, AlarmRaised)
    assert real.incident.sensors == (WATER_B,)


def test_a_test_alarm_that_is_acknowledged_silences_no_sensor() -> None:
    engine = make()
    engine.test_alarm(Kind.WATER, None, False, at(0))
    engine.acknowledge(None, None, at(10))
    assert raised(engine.set_sensor(WATER_A, OPEN, at(20))).sensors == (WATER_A,)


def restarted(engine: Engine, stored: datetime | None) -> Engine:
    """Return the engine after a restart; it was stored last at ``stored``."""
    again = Engine.from_dict(engine.config, engine.as_dict())
    again.stored_at = stored
    return again


@pytest.mark.parametrize(
    ("stored", "quiet"),
    # Home Assistant runs again at 2000, the sensor is back 60 s later.
    [(at(2060 - LIMIT), True), (at(2059 - LIMIT), False), (None, False)],
)
def test_an_acknowledged_sensor_after_a_restart(stored: datetime | None, quiet: bool) -> None:
    """What Home Assistant was off counts, and unknown is too long."""
    engine = restarted(wet(), stored)
    engine.set_sensor(WATER_A, GONE, at(2000), unloaded=True)
    assert (engine.set_sensor(WATER_A, OPEN, at(2060)) == []) is quiet


def test_an_acknowledged_sensor_that_detects_right_after_a_restart() -> None:
    """No outage was seen, like before. The next one counts from its own start."""
    engine = restarted(wet(), at(20))
    assert engine.set_sensor(WATER_A, OPEN, at(5000), unloaded=True) == []
    engine.set_sensor(WATER_A, GONE, at(6000))
    assert engine.set_sensor(WATER_A, OPEN, at(6030)) == []


def test_home_assistant_stops_again_before_the_sensors_are_known() -> None:
    """The time of the first stop counts, not the one of the second."""
    engine = restarted(wet(), at(100))
    assert engine.last_heard(at(5000)) == at(100)
    engine.set_sensor(WATER_A, OPEN, at(5001), unloaded=True)
    assert engine.last_heard(at(5002)) == at(5002)


def test_a_deleted_sensor_does_not_stop_the_clock_of_the_others() -> None:
    engine = restarted(wet(WATER_A, WATER_B), at(100))
    engine.set_missing(WATER_A, at(200))
    engine.set_sensor(WATER_B, OPEN, at(200), unloaded=True)
    assert engine.last_heard(at(5000)) == at(5000)


def test_an_outage_goes_on_over_a_restart() -> None:
    engine = wet()
    engine.set_sensor(WATER_A, GONE, at(100))
    engine = restarted(engine, at(900))
    engine.set_sensor(WATER_A, GONE, at(930), unloaded=True)
    again = restarted(engine, at(940))
    assert again.set_sensor(WATER_A, OPEN, at(100 + LIMIT)) == []
    again = restarted(engine, at(940))
    raised(again.set_sensor(WATER_A, OPEN, at(101 + LIMIT)))


@pytest.mark.parametrize("late", [False, True])
def test_an_acknowledged_sensor_that_was_missing(late: bool) -> None:
    """Without a registry entry it may only be late after a start."""
    engine = restarted(wet(), at(20))
    engine.set_missing(WATER_A, at(60))
    engine = restarted(engine, at(70))
    back = engine.set_sensor(WATER_A, OPEN, at((21 if late else 20) + LIMIT), unloaded=True)
    assert (back != []) is late


def test_an_acknowledged_sensor_that_left_the_options_is_forgotten() -> None:
    engine = wet()
    sensors = {s: r for s, r in SENSORS.items() if s != WATER_A}
    again = Engine.from_dict(replace(engine.config, sensors=sensors), engine.as_dict())
    assert "handled" in engine.as_dict()
    assert "handled" not in again.as_dict()


# Another device detects during an alarm nobody acknowledged


def test_another_device_after_the_siren_time_sounds_again() -> None:
    """A false alarm in the morning must not silence the break-in in the evening."""
    engine = armed(Mode.AWAY)
    first = raised(engine.set_sensor(WIN_A, OPEN, at(100)))
    (effect,) = engine.set_sensor(WIN_B, OPEN, at(100 + 180))
    assert isinstance(effect, AlarmRaised) and effect.repeated_by == WIN_B
    again = effect.incident
    assert (again.id, again.token, again.started) == (first.id, first.token, first.started)
    assert (again.sensors, again.siren, again.sounded) == ((WIN_A, WIN_B), True, at(280))
    assert engine.incidents == {first.id: again}
    # The time starts anew.
    (effect,) = engine.set_sensor(DOOR, OPEN, at(300))
    assert isinstance(effect, AlarmUpdated)
    engine.set_sensor(MOTION, OPEN, at(280 + 180))
    assert engine.active(Kind.INTRUSION).sounded == at(460)  # type: ignore[union-attr]


def test_another_device_within_the_siren_time_only_updates() -> None:
    """One break-in: a door, then motion. Not three sirens, scripts and events."""
    engine = armed(Mode.AWAY)
    engine.set_sensor(WIN_A, OPEN, at(100))
    (effect,) = engine.set_sensor(WIN_B, OPEN, at(279))
    assert isinstance(effect, AlarmUpdated) and effect.reason is UpdateReason.SENSOR_ADDED


@pytest.mark.parametrize("sensor", [WIN_B, WIN_B_TILT], ids=["same sensor", "same device"])
def test_the_same_device_again_does_not_sound_again(sensor: str) -> None:
    """A loose contact would start the siren over and over."""
    engine = armed(Mode.AWAY)
    incident = raised(engine.set_sensor(WIN_B, OPEN, at(100)))
    engine.set_sensor(WIN_B, CLOSED, at(200))
    assert engine.set_sensor(sensor, OPEN, at(5000)) == []
    assert engine.incidents == {incident.id: incident}


def test_a_silent_alarm_keeps_the_same_distance() -> None:
    engine = armed(Mode.HOME)
    assert raised(engine.set_sensor(WIN_A, OPEN, at(100))).siren is False
    (effect,) = engine.set_sensor(DOOR, OPEN, at(200))
    assert isinstance(effect, AlarmUpdated)
    (effect,) = engine.set_sensor(WIN_B, OPEN, at(280))
    assert isinstance(effect, AlarmRaised) and effect.repeated_by == WIN_B
    assert effect.incident.siren is False


def test_the_mode_of_now_decides_about_the_siren() -> None:
    """Silent while somebody was at home; loud once everybody has left."""
    engine = armed(Mode.HOME)
    engine.set_sensor(WIN_A, OPEN, at(100))
    engine.set_presence(False, at(3000))
    (effect,) = engine.set_sensor(WIN_B, OPEN, at(5000))
    assert isinstance(effect, AlarmRaised)
    assert (effect.incident.siren, effect.incident.mode) == (True, Mode.AWAY)


def test_water_and_smoke_sound_again() -> None:
    engine = make()
    water = raised(engine.set_sensor(WATER_A, OPEN, at(0)))
    # The same device, also by its other sensor.
    engine.set_sensor(WATER_A, CLOSED, at(10))
    assert isinstance(engine.set_sensor(WATER_A_LEVEL, OPEN, at(5000))[0], AlarmUpdated)
    (effect,) = engine.set_sensor(WATER_B, OPEN, at(6000))
    assert isinstance(effect, AlarmRaised) and effect.repeated_by == WATER_B
    assert (effect.incident.id, effect.incident.siren, effect.incident.mode) == (water.id, True, None)
    # Smoke ends on its own: its longest time starts anew, or the siren would stop early.
    engine.set_sensor(SMOKE_A, OPEN, at(10000))
    assert isinstance(engine.set_sensor(SMOKE_B, OPEN, at(10000 + 200))[0], AlarmRaised)
    assert engine.tick(at(10000 + 900)) == []
    (ended,) = engine.tick(at(10200 + 900))
    assert isinstance(ended, AlarmEnded) and ended.reason is EndReason.TIMEOUT


def test_test_mode_does_not_sound_again() -> None:
    """Neither an alarm of test mode, nor a real one while test mode is on."""
    engine = armed(Mode.AWAY, test_mode_duration=timedelta(0))
    real = raised(engine.set_sensor(WATER_A, OPEN, at(100)))
    engine.set_test_mode(True, at(110))
    (effect,) = engine.set_sensor(WATER_B, OPEN, at(5000))
    assert isinstance(effect, AlarmUpdated) and effect.incident.id == real.id
    engine.set_sensor(WIN_A, OPEN, at(5010))
    (effect,) = engine.set_sensor(WIN_B, OPEN, at(6000))
    assert isinstance(effect, AlarmUpdated) and effect.incident.test is True


def test_an_alarm_raised_by_hand_sounds_again_for_a_sensor() -> None:
    engine = armed(Mode.AWAY)
    engine.trigger(at(100))
    (effect,) = engine.set_sensor(WIN_A, OPEN, at(1000))
    assert isinstance(effect, AlarmRaised) and effect.incident.sensors == (WIN_A,)


def test_sounding_again_survives_a_restart() -> None:
    engine = armed(Mode.AWAY)
    engine.set_sensor(WIN_A, OPEN, at(100))
    engine.set_sensor(WIN_B, OPEN, at(1000))
    engine = Engine.from_dict(engine.config, engine.as_dict())
    # Within the time of the second start, and after it.
    assert isinstance(engine.set_sensor(DOOR, OPEN, at(1100))[0], AlarmUpdated)
    (effect,) = engine.set_sensor(MOTION, OPEN, at(1180))
    assert isinstance(effect, AlarmRaised) and effect.repeated_by == MOTION


# Coming home to an alarm nobody acknowledged


def ignored(**changes: object) -> Engine:
    """Return an engine armed away with an alarm hours ago that nobody acknowledged."""
    engine = armed(Mode.AWAY, **changes)
    raised(engine.set_sensor(WIN_A, OPEN, at(100)))
    return engine


def joins(effects: list[object], sensor: str) -> None:
    """The sensor joins the alarm: the push is sent again, nothing starts."""
    (effect,) = effects
    assert isinstance(effect, AlarmUpdated)
    assert (effect.reason, effect.sensor) == (UpdateReason.SENSOR_ADDED, sensor)


def repeats(effects: list[object], sensor: str) -> Incident:
    """The sensor starts siren, script and event again."""
    (effect,) = effects
    assert isinstance(effect, AlarmRaised)
    assert effect.repeated_by == sensor
    return effect.incident


def test_the_front_door_waits_before_it_starts_an_alarm_again() -> None:
    """Nobody unlocks and nobody comes home: a break-in through the front door."""
    engine = ignored()
    joins(engine.set_sensor(DOOR, OPEN, at(5000)), DOOR)
    # The alarm goes on meanwhile, it is no second entry delay of the panel.
    assert (engine.status, engine.delay) == (Status.TRIGGERED, None)
    assert engine.next_deadline() == at(5030)
    assert engine.tick(at(5029)) == []
    incident = repeats(engine.tick(at(5030)), DOOR)
    assert (incident.siren, incident.sounded) == (True, at(5030))
    assert incident.sensors == (WIN_A, DOOR)
    # Once: a loose contact must not go on for good.
    engine.set_sensor(DOOR, CLOSED, at(5040))
    assert engine.set_sensor(DOOR, OPEN, at(9000)) == []
    assert engine.next_deadline() is None


def test_the_door_before_the_lock_starts_nothing_again() -> None:
    engine = ignored()
    joins(engine.set_sensor(DOOR, OPEN, at(5000)), DOOR)
    (effect,) = engine.set_lock(LockState.UNLOCKED, at(5002))
    assert isinstance(effect, AlarmUpdated) and effect.reason is UpdateReason.UNLOCKED
    assert engine.next_deadline() is None
    joins(engine.set_sensor(MOTION, OPEN, at(5005)), MOTION)
    assert engine.tick(at(9000)) == []


def test_the_lock_before_the_door_starts_nothing_again() -> None:
    engine = ignored()
    engine.set_lock(LockState.UNLOCKED, at(5000))
    joins(engine.set_sensor(DOOR, OPEN, at(5002)), DOOR)
    joins(engine.set_sensor(MOTION, OPEN, at(5004)), MOTION)
    assert engine.next_deadline() is None
    # In and out: not a push each time.
    for second in (5010, 5020):
        assert engine.set_sensor(DOOR, CLOSED, at(second)) == []
        assert engine.set_sensor(DOOR, OPEN, at(second + 5)) == []


def test_coming_home_while_the_front_door_waits() -> None:
    """The key is turned without the lock telling; the phone is seen in time."""
    engine = ignored()
    joins(engine.set_sensor(DOOR, OPEN, at(5000)), DOOR)
    assert engine.set_presence(True, at(5020)) == []
    assert engine.next_deadline() is None
    assert engine.tick(at(9000)) == []
    assert engine.status is Status.TRIGGERED


def test_a_window_starts_at_once_while_the_front_door_waits() -> None:
    engine = ignored()
    engine.set_sensor(DOOR, OPEN, at(5000))
    incident = repeats(engine.set_sensor(WIN_B, OPEN, at(5010)), WIN_B)
    assert incident.sensors == (WIN_A, DOOR, WIN_B)
    # Started already: not once more when the delay would have been over.
    assert engine.next_deadline() is None
    assert engine.tick(at(5030)) == []


def test_motion_follows_the_front_door() -> None:
    """The hall is behind the front door: whoever comes home passes it."""
    engine = ignored()
    engine.set_sensor(DOOR, OPEN, at(5000))
    joins(engine.set_sensor(MOTION, OPEN, at(5003)), MOTION)
    assert engine.next_deadline() == at(5030)
    assert repeats(engine.tick(at(5030)), DOOR).sensors == (WIN_A, DOOR, MOTION)


def test_motion_in_a_locked_empty_house_starts_at_once() -> None:
    engine = ignored()
    repeats(engine.set_sensor(MOTION, OPEN, at(5000)), MOTION)


def test_a_window_starts_again_whoever_is_at_home() -> None:
    engine = ignored()
    engine.set_lock(LockState.UNLOCKED, at(5000))
    engine.set_presence(True, at(5001))
    repeats(engine.set_sensor(WIN_B, OPEN, at(5002)), WIN_B)


def test_the_front_door_and_motion_start_nothing_while_someone_is_home() -> None:
    engine = ignored(sensor_modes={MOTION: frozenset(Mode)})
    engine.set_presence(True, at(1000))
    joins(engine.set_sensor(DOOR, OPEN, at(5000)), DOOR)
    joins(engine.set_sensor(MOTION, OPEN, at(5001)), MOTION)
    assert engine.next_deadline() is None


def test_unlocked_hours_ago_and_locked_again() -> None:
    """What counts is the lock now, not that it was unlocked during the alarm."""
    engine = ignored()
    engine.set_lock(LockState.UNLOCKED, at(1000))
    engine.set_lock(LockState.LOCKED, at(1100))
    engine.set_sensor(DOOR, OPEN, at(9000))
    incident = repeats(engine.tick(at(9030)), DOOR)
    assert incident.unlocked is True


def test_unlocking_for_the_second_time_stops_the_waiting_too() -> None:
    engine = ignored()
    engine.set_lock(LockState.UNLOCKED, at(1000))
    engine.set_lock(LockState.LOCKED, at(1100))
    engine.set_sensor(DOOR, OPEN, at(9000))
    assert engine.set_lock(LockState.UNLOCKED, at(9001)) == []
    assert engine.tick(at(9030)) == []


@pytest.mark.parametrize("order", ["lock first", "door first", "phone only"])
@pytest.mark.parametrize("when", [110, 5000], ids=["within the siren time", "hours later"])
def test_coming_home_does_not_use_up_the_front_door(order: str, when: int) -> None:
    """Locked again and left; then a break-in through the same front door."""
    engine = ignored()
    steps = {
        "lock first": [(LOCK, 0), (DOOR, 1)],
        "door first": [(DOOR, 0), (LOCK, 1)],
        "phone only": [(DOOR, 0)],
    }
    for entity, offset in steps[order]:
        if entity is LOCK:
            engine.set_lock(LockState.UNLOCKED, at(when + offset))
        else:
            joins(engine.set_sensor(entity, OPEN, at(when + offset)), entity)
    if order == "phone only":
        engine.set_presence(True, at(when + 2))
    engine.set_sensor(MOTION, OPEN, at(when + 3))
    for sensor in (DOOR, MOTION):
        engine.set_sensor(sensor, CLOSED, at(when + 10))
    engine.set_presence(False, at(when + 900))
    engine.set_lock(LockState.LOCKED, at(when + 900))
    engine.tick(at(when + 1000))
    # Told again as well: nobody knows about this one yet.
    joins(engine.set_sensor(DOOR, OPEN, at(20000)), DOOR)
    assert repeats(engine.tick(at(20030)), DOOR).siren is True
    # And only once per coming home.
    engine.set_sensor(DOOR, CLOSED, at(20040))
    assert engine.set_sensor(DOOR, OPEN, at(30000)) == []
    assert engine.next_deadline() is None


def test_coming_home_does_not_use_up_motion_that_waited_with_the_door() -> None:
    engine = ignored()
    engine.set_sensor(DOOR, OPEN, at(5000))
    engine.set_sensor(MOTION, OPEN, at(5002))
    engine.set_lock(LockState.UNLOCKED, at(5004))
    engine.set_sensor(MOTION, CLOSED, at(5010))
    engine.set_lock(LockState.LOCKED, at(6000))
    repeats(engine.set_sensor(MOTION, OPEN, at(9000)), MOTION)


def test_coming_home_also_frees_the_motion_sensor_that_raised_the_alarm() -> None:
    """Once per coming home, so a faulty one does not go on for good."""
    engine = armed(Mode.AWAY)
    raised(engine.set_sensor(MOTION, OPEN, at(100)))
    engine.set_presence(True, at(1000))
    engine.set_sensor(MOTION, CLOSED, at(1010))
    engine.set_presence(False, at(2000))
    repeats(engine.set_sensor(MOTION, OPEN, at(5000)), MOTION)
    engine.set_sensor(MOTION, CLOSED, at(5010))
    assert engine.set_sensor(MOTION, OPEN, at(9000)) == []


def test_the_window_of_the_alarm_stays_used_up_after_coming_home() -> None:
    engine = ignored()
    engine.set_lock(LockState.UNLOCKED, at(1000))
    engine.set_lock(LockState.LOCKED, at(1100))
    engine.set_sensor(WIN_A, CLOSED, at(5000))
    assert engine.set_sensor(WIN_A, OPEN, at(5001)) == []


def test_motion_of_the_same_device_does_not_free_a_window() -> None:
    """A window contact with a motion sensor in it: the window stays used up."""
    engine = ignored(groups={**GROUPS, WIN_A: "device_a", MOTION: "device_a"})
    engine.set_lock(LockState.UNLOCKED, at(1000))
    assert engine.set_sensor(MOTION, OPEN, at(1001)) == []
    engine.set_sensor(WIN_A, CLOSED, at(5000))
    assert engine.set_sensor(WIN_A, OPEN, at(5001)) == []


def test_locking_behind_oneself_leaves_the_exit_delay() -> None:
    """In, the lock turns on its own, and on through the house: no siren."""
    engine = ignored()
    engine.set_lock(LockState.UNLOCKED, at(5000))
    engine.set_sensor(DOOR, OPEN, at(5001))
    engine.set_lock(LockState.LOCKED, at(5010))
    joins(engine.set_sensor(MOTION, OPEN, at(5020)), MOTION)
    engine.set_sensor(MOTION, CLOSED, at(5025))
    assert engine.tick(at(5040)) == []
    # After that like always: nobody at home, so it is a break-in.
    repeats(engine.set_sensor(MOTION, OPEN, at(5041)), MOTION)


# Strict: unlocking alone is not enough


def test_strict_unlocking_does_not_stop_the_waiting() -> None:
    engine = ignored(strict_unlock=True)
    engine.set_sensor(DOOR, OPEN, at(5000))
    engine.set_lock(LockState.UNLOCKED, at(5001))
    repeats(engine.tick(at(5030)), DOOR)


def test_strict_coming_home_stops_the_waiting() -> None:
    engine = ignored(strict_unlock=True)
    engine.set_lock(LockState.UNLOCKED, at(5000))
    joins(engine.set_sensor(DOOR, OPEN, at(5001)), DOOR)
    assert engine.next_deadline() == at(5031)
    engine.set_presence(True, at(5020))
    assert engine.tick(at(5031)) == []


def test_strict_motion_after_unlocking_waits_like_the_door() -> None:
    """The motion sensor may report before the contact."""
    engine = ignored(strict_unlock=True)
    engine.set_lock(LockState.UNLOCKED, at(5000))
    joins(engine.set_sensor(MOTION, OPEN, at(5001)), MOTION)
    repeats(engine.tick(at(5031)), MOTION)


def test_strict_locking_again_gives_a_burglar_no_exit_delay() -> None:
    engine = ignored(strict_unlock=True)
    engine.set_lock(LockState.UNLOCKED, at(5000))
    engine.set_lock(LockState.LOCKED, at(5001))
    repeats(engine.set_sensor(MOTION, OPEN, at(5002)), MOTION)


# What ends the waiting, and what does not


@pytest.mark.parametrize("how", ["alarm off", "disarm"])
def test_the_waiting_ends_with_the_alarm(how: str) -> None:
    engine = ignored()
    joins(engine.set_sensor(DOOR, OPEN, at(5000)), DOOR)
    if how == "alarm off":
        engine.acknowledge(None, None, at(5010))
    else:
        engine.disarm(at(5010))
    assert engine.next_deadline() is None
    assert engine.tick(at(5030)) == []


def test_the_exit_delay_after_locking_ends_with_the_alarm() -> None:
    engine = ignored()
    engine.set_lock(LockState.UNLOCKED, at(5000))
    engine.set_lock(LockState.LOCKED, at(5010))
    assert engine.next_deadline() == at(5040)
    engine.acknowledge(None, None, at(5015))
    assert engine.next_deadline() is None


def test_the_waiting_of_one_alarm_does_not_reach_the_next() -> None:
    engine = ignored()
    joins(engine.set_sensor(DOOR, OPEN, at(5000)), DOOR)
    engine.acknowledge(None, None, at(5010))
    raised(engine.set_sensor(WIN_B, OPEN, at(5015)))
    assert engine.tick(at(5030)) == []


def test_another_alarm_that_ends_does_not_stop_the_waiting() -> None:
    engine = ignored()
    water = raised(engine.set_sensor(WATER_A, OPEN, at(4000)))
    test = raised(engine.test_alarm(Kind.INTRUSION, None, False, at(4001)))
    engine.set_sensor(DOOR, OPEN, at(5000))
    for incident in (water, test):
        engine.acknowledge(incident.id, None, at(5010))
    repeats(engine.tick(at(5030)), DOOR)


def test_an_alarm_of_test_mode_never_waits() -> None:
    engine = armed(Mode.AWAY, test_mode_duration=timedelta(0))
    engine.set_test_mode(True, at(90))
    raised(engine.set_sensor(WIN_A, OPEN, at(100)))
    joins(engine.set_sensor(DOOR, OPEN, at(5000)), DOOR)
    assert engine.next_deadline() is None
    (ended,) = engine.set_test_mode(False, at(5010))
    assert isinstance(ended, AlarmEnded) and ended.reason is EndReason.TEST_OVER
    assert engine.tick(at(9000)) == []


def test_test_mode_switched_on_while_the_front_door_waits() -> None:
    engine = ignored(test_mode_duration=timedelta(0))
    joins(engine.set_sensor(DOOR, OPEN, at(5000)), DOOR)
    engine.set_test_mode(True, at(5010))
    assert engine.next_deadline() is None
    # Over before the delay would have been: nothing left of it.
    engine.set_test_mode(False, at(5020))
    assert engine.tick(at(5030)) == []


def test_without_an_entry_delay_the_front_door_starts_at_once() -> None:
    engine = ignored(away=ModeSettings(exit_delay=timedelta(seconds=30)))
    repeats(engine.set_sensor(DOOR, OPEN, at(5000)), DOOR)


def test_the_entry_delay_is_the_one_of_the_mode_of_now() -> None:
    """Raised with somebody at home (no delay); by now everybody has left."""
    engine = armed(Mode.HOME)
    raised(engine.set_sensor(WIN_A, OPEN, at(100)))
    engine.set_presence(False, at(3000))
    joins(engine.set_sensor(DOOR, OPEN, at(5000)), DOOR)
    assert repeats(engine.tick(at(5030)), DOOR).mode is Mode.AWAY


def test_within_the_siren_time_the_front_door_does_not_wait() -> None:
    engine = ignored()
    joins(engine.set_sensor(DOOR, OPEN, at(110)), DOOR)
    assert engine.next_deadline() is None


def test_a_front_door_that_stops_answering_does_not_wait() -> None:
    """Nobody comes home by that."""
    engine = ignored(outage_alarm=frozenset({DOOR}))
    engine.set_sensor(DOOR, GONE, at(5000))
    repeats(engine.tick(at(5300)), DOOR)


def test_a_front_door_somebody_passed_that_stops_answering_is_told_as_that() -> None:
    """It opened before, but that is not what it does now."""
    engine = ignored(outage_alarm=frozenset({DOOR}))
    engine.set_lock(LockState.UNLOCKED, at(5000))
    engine.set_sensor(DOOR, OPEN, at(5001))
    engine.set_sensor(DOOR, CLOSED, at(5002))
    engine.set_lock(LockState.LOCKED, at(5003))
    engine.set_sensor(DOOR, GONE, at(9000))
    incident = repeats(engine.tick(at(9300)), DOOR)
    assert (incident.sensors, incident.unanswered) == ((WIN_A, DOOR), (DOOR,))
    # Once, like opening.
    engine.set_sensor(DOOR, CLOSED, at(9400))
    engine.set_sensor(DOOR, GONE, at(9500))
    assert engine.tick(at(9800)) == [FaultReported(DOOR, FaultReason.UNAVAILABLE)]


def test_an_alarm_by_hand_while_disarmed() -> None:
    """No mode to take the delay from; the open door is nothing new."""
    engine = make()
    engine.trigger(at(100))
    joins(engine.set_sensor(DOOR, OPEN, at(5000)), DOOR)
    assert engine.next_deadline() is None
    engine = make(lock="")
    engine.lock = engine.lock_position = None
    engine.trigger(at(100))
    joins(engine.set_sensor(DOOR, OPEN, at(5000)), DOOR)
    repeats(engine.tick(at(5030)), DOOR)


def test_armed_by_hand_behind_an_unlocked_door() -> None:
    """Nobody unlocked anything: the door counts as without an alarm."""
    engine = make()
    engine.arm(Mode.AWAY, T0)
    engine.tick(at(60))
    raised(engine.set_sensor(WIN_A, OPEN, at(100)))
    engine.set_sensor(DOOR, OPEN, at(5000))
    repeats(engine.tick(at(5030)), DOOR)


# With confirmation groups


def test_a_group_with_the_front_door_waits() -> None:
    engine = ignored(confirm_groups=(ConfirmGroup(frozenset({DOOR, MOTION})),))
    joins(engine.set_sensor(DOOR, OPEN, at(5000)), DOOR)
    assert engine.next_deadline() is None
    joins(engine.set_sensor(MOTION, OPEN, at(5010)), MOTION)
    repeats(engine.tick(at(5040)), MOTION)


def test_a_group_with_a_window_starts_at_once() -> None:
    engine = ignored(confirm_groups=(ConfirmGroup(frozenset({DOOR, WIN_B})),))
    joins(engine.set_sensor(WIN_B, OPEN, at(5000)), WIN_B)
    repeats(engine.set_sensor(DOOR, OPEN, at(5010)), DOOR)


@pytest.mark.parametrize("order", ["lock first", "door first"])
def test_coming_home_confirms_no_window(order: str) -> None:
    """The group is there because the window alone can be wrong."""
    engine = ignored(confirm_groups=(ConfirmGroup(frozenset({DOOR, WIN_B})),))
    if order == "lock first":
        engine.set_lock(LockState.UNLOCKED, at(5000))
    engine.set_sensor(DOOR, OPEN, at(5001))
    if order == "door first":
        engine.set_lock(LockState.UNLOCKED, at(5002))
    engine.set_sensor(DOOR, CLOSED, at(5005))
    joins(engine.set_sensor(WIN_B, OPEN, at(5010)), WIN_B)


# Over a restart


@pytest.mark.parametrize("end", ["nobody", "unlocked", "late"])
def test_the_waiting_survives_a_restart(end: str) -> None:
    engine = ignored()
    engine.set_sensor(DOOR, OPEN, at(5000))
    data = engine.as_dict()
    engine = Engine.from_dict(engine.config, data)
    assert engine.as_dict() == data
    if end == "unlocked":
        engine.set_lock(LockState.UNLOCKED, at(5010))
        assert engine.tick(at(5030)) == []
        return
    if end == "nobody":
        assert engine.tick(at(5029)) == []
    # Home Assistant may come back after the delay: then at once.
    repeats(engine.tick(at(5030 if end == "nobody" else 8000)), DOOR)


def test_a_front_door_freed_by_coming_home_survives_a_restart() -> None:
    engine = ignored()
    engine.set_lock(LockState.UNLOCKED, at(1000))
    engine.set_sensor(DOOR, OPEN, at(1001))
    engine.set_sensor(DOOR, CLOSED, at(1010))
    engine.set_lock(LockState.LOCKED, at(1100))
    data = engine.as_dict()
    engine = Engine.from_dict(engine.config, data)
    assert engine.as_dict() == data
    engine.set_sensor(DOOR, OPEN, at(5000))
    repeats(engine.tick(at(5030)), DOOR)


def test_a_front_door_removed_from_the_options_while_it_waits() -> None:
    engine = ignored()
    engine.set_sensor(DOOR, OPEN, at(5000))
    config = replace(engine.config, sensors={s: r for s, r in SENSORS.items() if s != DOOR})
    engine = Engine.from_dict(config, engine.as_dict())
    assert engine.tick(at(5030)) == []
    # What is left goes on.
    engine.set_presence(True, at(6000))
    repeats(engine.set_sensor(WIN_B, OPEN, at(6001)), WIN_B)


def test_an_alarm_stored_before_the_waiting_existed() -> None:
    """The front door is used up there; a window is not."""
    engine = ignored()
    engine.set_sensor(DOOR, OPEN, at(110))
    data = engine.as_dict()
    assert "again_by" not in data
    assert "released" not in data["incidents"][0]
    again = Engine.from_dict(engine.config, data)
    again.set_sensor(DOOR, CLOSED, at(120))
    assert again.set_sensor(DOOR, OPEN, at(5000)) == []
    repeats(again.set_sensor(WIN_B, OPEN, at(5001)), WIN_B)


# Strict unlock


def test_strict_unlock_needs_someone_at_home() -> None:
    engine = armed(Mode.AWAY, strict_unlock=True)
    assert engine.set_lock(LockState.UNLOCKED, at(100)) == []
    assert engine.status is Status.PENDING
    assert engine.next_deadline() == at(130)
    assert engine.set_presence(True, at(110)) == []
    assert engine.status is Status.DISARMED


def test_strict_unlock_runs_out() -> None:
    engine = armed(Mode.AWAY, strict_unlock=True)
    engine.set_lock(LockState.UNLOCKED, at(100))
    # Unlocked again after an outage: still waiting.
    engine.set_lock(LockState.UNAVAILABLE, at(101))
    assert engine.set_lock(LockState.UNLOCKED, at(102)) == []
    assert engine.status is Status.PENDING
    assert raised(engine.tick(at(130))).sensors == (LOCK,)


def test_strict_unlock_then_locked_again() -> None:
    engine = armed(Mode.AWAY, strict_unlock=True)
    engine.set_lock(LockState.UNLOCKED, at(100))
    assert engine.set_lock(LockState.LOCKED, at(105)) == []
    assert engine.status is Status.ARMED_AWAY
    assert engine.next_deadline() is None


def test_strict_unlock_without_entry_delay_triggers_at_once() -> None:
    engine = armed(
        Mode.AWAY,
        strict_unlock=True,
        away=ModeSettings(exit_delay=timedelta(seconds=30)),
    )
    assert raised(engine.set_lock(LockState.UNLOCKED, at(100))).sensors == (LOCK,)


def test_strict_unlock_when_home_disarms() -> None:
    engine = armed(Mode.HOME, strict_unlock=True)
    engine.set_lock(LockState.UNLOCKED, at(100))
    assert engine.status is Status.DISARMED


def test_strict_unlock_after_the_door_opened() -> None:
    """The contact often reports before the lock: unlocking still needs someone at home."""
    engine = armed(Mode.AWAY, strict_unlock=True)
    assert engine.set_sensor(DOOR, OPEN, at(100)) == []
    assert engine.set_lock(LockState.UNLOCKED, at(101)) == []
    assert engine.status is Status.PENDING
    assert raised(engine.tick(at(130))).sensors == (DOOR, LOCK)


@pytest.mark.parametrize("how", ["coming home", "code"])
def test_strict_unlock_after_the_door_opened_then_disarmed(how: str) -> None:
    engine = armed(Mode.AWAY, strict_unlock=True)
    engine.set_sensor(DOOR, OPEN, at(100))
    engine.set_lock(LockState.UNLOCKED, at(101))
    if how == "coming home":
        engine.set_presence(True, at(110))
    else:
        engine.disarm(at(110))
    assert engine.status is Status.DISARMED
    assert engine.tick(at(130)) == []


def test_strict_unlock_after_the_door_opened_then_locked_again() -> None:
    """Locking takes back the unlocking, not the open door."""
    engine = armed(Mode.AWAY, strict_unlock=True)
    engine.set_sensor(DOOR, OPEN, at(100))
    engine.set_lock(LockState.UNLOCKED, at(101))
    assert engine.set_lock(LockState.LOCKED, at(105)) == []
    assert engine.status is Status.PENDING
    assert raised(engine.tick(at(130))).sensors == (DOOR,)


@pytest.mark.parametrize(
    ("mode", "changes"),
    [
        (Mode.AWAY, {}),
        (Mode.AWAY, {"strict_unlock": True, "follows": True}),
        (Mode.HOME, {"strict_unlock": True}),
    ],
    ids=["not strict", "follower", "someone at home"],
)
def test_unlocking_after_the_door_opened_disarms(mode: Mode, changes: dict[str, bool]) -> None:
    engine = armed(mode, home=ModeSettings(entry_delay=timedelta(seconds=30)), **changes)
    engine.set_sensor(DOOR, OPEN, at(100))
    assert engine.status is Status.PENDING
    engine.set_lock(LockState.UNLOCKED, at(101))
    assert engine.status is Status.DISARMED


def test_strict_unlock_after_the_door_opened_on_vacation() -> None:
    engine = armed(Mode.AWAY, strict_unlock=True)
    engine.arm(Mode.VACATION, at(90))
    assert engine.status is Status.ARMED_VACATION
    engine.set_sensor(DOOR, OPEN, at(100))
    engine.set_lock(LockState.UNLOCKED, at(101))
    assert engine.status is Status.PENDING


def test_strict_entry_delay_keeps_the_door_and_triggers_on_a_window() -> None:
    engine = armed(Mode.AWAY, strict_unlock=True)
    engine.set_lock(LockState.UNLOCKED, at(100))
    assert engine.set_sensor(DOOR, OPEN, at(101)) == []
    assert raised(engine.set_sensor(WIN_A, OPEN, at(102))).sensors == (LOCK, WIN_A)


# Faults


def test_jammed_lock_is_reported_at_once_and_only_once() -> None:
    engine = armed(Mode.AWAY)
    assert engine.set_lock(LockState.JAMMED, at(100)) == [
        FaultReported(LOCK, FaultReason.JAMMED)
    ]
    assert engine.status is Status.ARMED_AWAY
    engine.set_lock(LockState.UNAVAILABLE, at(101))
    # Already reported: no delayed report on top.
    assert engine.next_deadline() is None
    assert engine.set_lock(LockState.JAMMED, at(102)) == []


def test_jammed_lock_then_locked_arms() -> None:
    engine = make()
    engine.set_presence(True, T0)
    engine.set_lock(LockState.JAMMED, T0)
    assert engine.set_lock(LockState.LOCKED, at(10)) == []
    assert engine.status is Status.ARMED_HOME


def test_unavailable_lock_is_reported_after_the_fault_delay() -> None:
    engine = make()
    engine.set_lock(LockState.UNAVAILABLE, T0)
    assert engine.tick(at(299)) == []
    assert engine.tick(at(300)) == [FaultReported(LOCK, FaultReason.UNAVAILABLE)]


def test_lock_back_before_the_fault_delay_is_not_reported() -> None:
    engine = make()
    engine.set_lock(LockState.UNAVAILABLE, T0)
    engine.set_lock(LockState.UNLOCKED, at(10))
    assert engine.next_deadline() is None


def test_window_unavailable_while_armed_is_reported() -> None:
    engine = armed(Mode.AWAY)
    assert engine.set_sensor(WIN_A, GONE, at(100)) == []
    assert engine.tick(at(400)) == [FaultReported(WIN_A, FaultReason.UNAVAILABLE)]
    # Back and gone again: reported again.
    engine.set_sensor(WIN_A, CLOSED, at(500))
    engine.set_sensor(WIN_A, GONE, at(600))
    assert engine.tick(at(900)) == [FaultReported(WIN_A, FaultReason.UNAVAILABLE)]


def test_window_unavailable_while_disarmed_is_not_reported() -> None:
    engine = make()
    engine.set_sensor(WIN_A, GONE, T0)
    assert engine.next_deadline() is None


def test_disarm_drops_pending_window_faults() -> None:
    engine = armed(Mode.AWAY)
    engine.set_sensor(WIN_A, GONE, at(100))
    engine.set_lock(LockState.UNLOCKED, at(110))
    assert engine.next_deadline() is None


def test_water_sensor_unavailable_is_reported_while_disarmed() -> None:
    engine = make()
    engine.set_sensor(WATER_B, GONE, T0)
    assert engine.tick(at(300)) == [FaultReported(WATER_B, FaultReason.UNAVAILABLE)]


# Storage


def test_round_trip() -> None:
    engine = armed(Mode.AWAY)
    engine.set_sensor(WIN_A, OPEN, at(100))
    engine.set_sensor(SMOKE_A, OPEN, at(101))
    engine.set_sensor(WATER_B, GONE, at(102))
    engine.set_test_mode(True, at(103))
    engine.set_siren_enabled(Mode.HOME, True)
    data = engine.as_dict()
    restored = Engine.from_dict(engine.config, data)
    assert restored.as_dict() == data
    assert restored.status is Status.TRIGGERED
    assert restored.incidents == engine.incidents
    assert restored.last == engine.last
    assert restored.next_deadline() == engine.next_deadline()


def test_round_trip_of_a_strict_entry_delay() -> None:
    engine = armed(Mode.AWAY, strict_unlock=True)
    engine.set_lock(LockState.UNLOCKED, at(100))
    restored = Engine.from_dict(engine.config, engine.as_dict())
    assert restored.set_presence(True, at(101)) == []
    assert restored.status is Status.DISARMED


def test_restore_drops_sensors_that_left_the_options() -> None:
    engine = armed(Mode.AWAY)
    engine.set_sensor(WATER_B, GONE, at(100))
    data = engine.as_dict()
    data["bypassed"] = [WIN_A, "binary_sensor.removed"]
    data["sensors"]["binary_sensor.removed"] = "open"
    data["faults"] = ["binary_sensor.removed"]
    data["deadlines"]["fault:binary_sensor.removed"] = at(400).isoformat()
    restored = Engine.from_dict(engine.config, data)
    assert "binary_sensor.removed" not in restored.sensors
    assert restored.bypassed == {WIN_A}
    assert restored.tick(at(400)) == [FaultReported(WATER_B, FaultReason.UNAVAILABLE)]


def test_restore_of_minimal_data() -> None:
    restored = Engine.from_dict(make().config, {"status": "disarmed"})
    assert restored.status is Status.DISARMED
    assert restored.lock is None
    assert restored.last is None
    assert restored.siren_enabled == {Mode.HOME: False, Mode.AWAY: True}


def test_incident_from_minimal_data() -> None:
    incident = Incident.from_dict(
        {"id": "a", "token": "b", "kind": "smoke", "started": T0.isoformat()}
    )
    assert incident == Incident(id="a", token="b", kind=Kind.SMOKE, started=T0)


@pytest.mark.parametrize(
    ("key", "status"),
    [
        ("exit", Status.ARMED_AWAY),
        ("entry", Status.ARMED_AWAY),
        ("end:gone", Status.ARMED_AWAY),
        (f"fault:{WIN_A}", Status.ARMED_AWAY),
    ],
)
def test_stale_deadlines_do_nothing(key: str, status: Status) -> None:
    engine = armed(Mode.AWAY)
    data = engine.as_dict()
    data["deadlines"] = {key: at(100).isoformat()}
    restored = Engine.from_dict(engine.config, data)
    assert restored.tick(at(100)) == []
    assert restored.status is status


def test_kind_settings_default() -> None:
    config = EngineConfig(sensors={}, lock=LOCK)
    assert config.kind_settings(Kind.WATER) == KindSettings()
    assert config.mode_settings(Mode.HOME) == ModeSettings()


def test_default_tokens_are_random() -> None:
    engine = Engine(EngineConfig(sensors={}, lock=LOCK))
    first = raised(engine.test_alarm(Kind.WATER, None, False, T0))
    second = raised(engine.test_alarm(Kind.WATER, None, False, T0))
    assert len(first.token) >= 20
    assert first.token != second.token


# Home window: with someone at home, armed only 22:00–06:00 (Berlin time).

BERLIN = ZoneInfo("Europe/Berlin")
WINDOW = (time(22), time(6))


def berlin(day: int, hour: int, minute: int = 0, second: int = 0) -> datetime:
    """Return a time in January 2026 in Berlin (UTC+1) as UTC."""
    return datetime(2026, 1, day, hour, minute, second, tzinfo=BERLIN).astimezone(UTC)


def windowed(**changes: object) -> Engine:
    """Return an engine with the home window, someone at home, door unlocked."""
    engine = make(home_window=WINDOW, time_zone=BERLIN, **changes)
    engine.apply_home_window(T0)
    assert engine.tick(T0) == []
    engine.set_presence(True, T0)
    assert engine.next_deadline() == berlin(1, 22)
    return engine


def test_home_window_evening_locking_waits_for_the_start() -> None:
    engine = windowed(home=ModeSettings(exit_delay=timedelta(seconds=10)))
    assert engine.set_lock(LockState.LOCKED, berlin(1, 20)) == []
    assert engine.status is Status.DISARMED
    assert engine.held is True
    assert engine.display_status == "standby"
    # The window starts with the door locked: home exit delay, then armed home.
    assert engine.tick(berlin(1, 22)) == []
    assert engine.status is Status.ARMING
    assert engine.held is False
    engine.tick(berlin(1, 22, 0, 10))
    assert engine.status is Status.ARMED_HOME
    assert engine.next_deadline() == berlin(2, 6)


def test_home_window_evening_locking_inside_arms_as_before() -> None:
    engine = windowed()
    engine.tick(berlin(1, 22))
    engine.set_lock(LockState.LOCKED, berlin(1, 23))
    assert engine.status is Status.ARMED_HOME


def test_home_window_start_with_the_door_unlocked_does_nothing() -> None:
    engine = windowed()
    engine.set_lock(LockState.LOCKED, berlin(1, 20))
    # Unlocking ends the standby.
    engine.set_lock(LockState.UNLOCKED, berlin(1, 21))
    assert engine.held is False
    assert engine.display_status == "disarmed"
    engine.tick(berlin(1, 22))
    assert engine.status is Status.DISARMED


def test_home_window_morning_end_disarms_without_a_word() -> None:
    engine = windowed()
    engine.tick(berlin(1, 22))
    engine.set_lock(LockState.LOCKED, berlin(1, 23))
    assert engine.tick(berlin(2, 6)) == []
    assert engine.status is Status.DISARMED
    assert engine.held is True
    # The bedroom window for airing is no alarm.
    assert engine.set_sensor(WIN_A, OPEN, berlin(2, 6, 1)) == []


def test_home_window_end_leaves_forced_arming_alone() -> None:
    engine = windowed()
    engine.tick(berlin(1, 22))
    engine.arm(Mode.HOME, berlin(1, 23))
    engine.tick(berlin(2, 6))
    assert engine.status is Status.ARMED_HOME


def test_home_window_end_keeps_a_running_alarm() -> None:
    engine = windowed()
    engine.tick(berlin(1, 22))
    engine.set_lock(LockState.LOCKED, berlin(1, 23))
    raised(engine.set_sensor(WIN_A, OPEN, berlin(2, 5, 59)))
    assert engine.tick(berlin(2, 6)) == []
    assert engine.status is Status.TRIGGERED
    # Acknowledged after the window: standby instead of armed home again.
    engine.acknowledge(None, None, berlin(2, 6, 5))
    assert engine.status is Status.DISARMED
    assert engine.held is True


@pytest.mark.parametrize("restart", [False, True])
def test_home_window_standby_goes_on_after_a_manual_alarm(restart: bool) -> None:
    engine = windowed()
    engine.set_lock(LockState.LOCKED, berlin(1, 14))
    engine.trigger(berlin(1, 15))
    assert engine.display_status == "triggered"
    if restart:
        engine = Engine.from_dict(engine.config, engine.as_dict())
    engine.acknowledge(None, None, berlin(1, 15, 1))
    assert engine.display_status == "standby"
    engine.set_presence(False, berlin(1, 15, 2))
    assert engine.status is Status.ARMING and engine.mode is Mode.AWAY


def test_home_window_leaving_during_a_manual_alarm_in_standby_arms_away() -> None:
    engine = windowed()
    engine.set_lock(LockState.LOCKED, berlin(1, 14))
    engine.trigger(berlin(1, 15))
    engine.set_presence(False, berlin(1, 15, 1))
    assert engine.status is Status.TRIGGERED
    engine.acknowledge(None, None, berlin(1, 15, 2))
    assert engine.status is Status.ARMING and engine.mode is Mode.AWAY


@pytest.mark.parametrize("someone_home", [True, False])
def test_home_window_that_starts_during_a_manual_alarm(someone_home: bool) -> None:
    """Disarmed by hand before. Its start arms the house only with someone at home."""
    engine = windowed()
    engine.set_lock(LockState.LOCKED, berlin(1, 14))
    engine.disarm(berlin(1, 15))
    engine.set_presence(someone_home, berlin(1, 16))
    engine.trigger(berlin(1, 21, 59))
    assert engine.tick(berlin(1, 22)) == []
    assert engine.status is Status.TRIGGERED
    engine.acknowledge(None, None, berlin(1, 22, 1))
    assert engine.status is (Status.ARMED_HOME if someone_home else Status.DISARMED)


def test_home_window_end_also_ends_an_entry_delay() -> None:
    # PENDING in home mode means someone at home opened the entry door just
    # before the end; the household is up, so it ends like armed home.
    engine = windowed(home=ModeSettings(entry_delay=timedelta(seconds=30)))
    engine.tick(berlin(1, 22))
    engine.set_lock(LockState.LOCKED, berlin(1, 23))
    engine.set_sensor(DOOR, OPEN, berlin(2, 5, 59, 50))
    assert engine.status is Status.PENDING
    assert engine.tick(berlin(2, 6)) == []
    assert engine.status is Status.DISARMED
    assert engine.tick(berlin(2, 6, 1)) == []


def test_home_window_leaving_after_locking_arms_away() -> None:
    engine = windowed()
    # Locked from outside while the phone is still on the home Wi-Fi.
    engine.set_lock(LockState.LOCKED, berlin(1, 14))
    assert engine.held is True
    assert engine.set_presence(False, berlin(1, 14, 2)) == []
    assert engine.status is Status.ARMING
    assert engine.mode is Mode.AWAY
    engine.tick(berlin(1, 14, 2, 30))
    assert engine.status is Status.ARMED_AWAY


def test_home_window_coming_home_outside_is_standby() -> None:
    engine = windowed()
    engine.set_presence(False, berlin(1, 13))
    engine.set_lock(LockState.LOCKED, berlin(1, 14))
    engine.tick(berlin(1, 14, 0, 30))
    assert engine.status is Status.ARMED_AWAY
    assert engine.set_presence(True, berlin(1, 15)) == []
    assert engine.status is Status.DISARMED
    assert engine.held is True
    # Someone comes home during the away exit delay: standby too.
    engine.set_presence(False, berlin(1, 16))
    assert engine.status is Status.ARMING
    engine.set_presence(True, berlin(1, 16, 0, 10))
    engine.tick(berlin(1, 16, 0, 30))
    assert engine.status is Status.DISARMED
    assert engine.held is True


def test_home_window_coming_home_inside_switches_to_home() -> None:
    engine = windowed()
    engine.set_presence(False, berlin(1, 13))
    engine.tick(berlin(1, 22))
    engine.set_lock(LockState.LOCKED, berlin(1, 23))
    engine.tick(berlin(1, 23, 0, 30))
    engine.set_presence(True, berlin(1, 23, 30))
    assert engine.status is Status.ARMED_HOME


def test_home_window_coming_home_with_strict_unlock_stays_armed() -> None:
    # Presence alone must not disarm when unlocking needs someone at home.
    engine = windowed(strict_unlock=True)
    engine.set_presence(False, berlin(1, 13))
    engine.set_lock(LockState.LOCKED, berlin(1, 14))
    engine.tick(berlin(1, 14, 0, 30))
    engine.set_presence(True, berlin(1, 15))
    assert engine.status is Status.ARMED_HOME
    assert engine.set_lock(LockState.UNLOCKED, berlin(1, 15, 1)) == []
    assert engine.status is Status.DISARMED


def test_home_window_leaves_away_to_the_lock() -> None:
    engine = windowed()
    engine.set_presence(False, berlin(1, 13))
    engine.set_lock(LockState.LOCKED, berlin(1, 14))
    engine.tick(berlin(1, 14, 0, 30))
    for moment in (berlin(1, 22), berlin(2, 6)):
        assert engine.tick(moment) == []
        assert engine.status is Status.ARMED_AWAY


def test_home_window_change_while_stored_is_caught_up() -> None:
    engine = windowed()
    engine.set_lock(LockState.LOCKED, berlin(1, 20))
    # Down from 20:00 to 23:00: the start is caught up.
    restored = Engine.from_dict(engine.config, engine.as_dict())
    assert restored.held is True
    restored.apply_home_window(berlin(1, 23))
    assert restored.next_deadline() == berlin(1, 22)
    restored.tick(berlin(1, 23))
    assert restored.status is Status.ARMED_HOME
    # Down from 05:00 to 07:00: the end is caught up.
    again = Engine.from_dict(engine.config, restored.as_dict())
    again.tick(berlin(2, 7))
    assert again.status is Status.DISARMED
    assert again.held is True
    assert again.next_deadline() == berlin(2, 22)


def test_home_window_set_and_removed_in_the_options() -> None:
    engine = make()
    engine.set_presence(True, T0)
    engine.set_lock(LockState.LOCKED, T0)
    assert engine.status is Status.ARMED_HOME
    # Set at 14:00: armed home outside the window goes to standby at once.
    config = replace(engine.config, home_window=WINDOW, time_zone=BERLIN)
    windowed_ = Engine.from_dict(config, engine.as_dict())
    windowed_.apply_home_window(berlin(1, 14))
    windowed_.tick(berlin(1, 14))
    assert windowed_.held is True
    assert windowed_.next_deadline() == berlin(1, 22)
    # Removed again: the locked door arms as without a window.
    plain = Engine.from_dict(engine.config, windowed_.as_dict())
    plain.apply_home_window(berlin(1, 15))
    plain.tick(berlin(1, 15))
    assert plain.status is Status.ARMED_HOME
    assert plain.next_deadline() is None
    # Without standby, removing it changes nothing.
    plain.disarm(berlin(1, 16))
    data = plain.as_dict()
    data["home_window"] = [edge.isoformat() for edge in WINDOW]
    unchanged = Engine.from_dict(engine.config, data)
    unchanged.apply_home_window(berlin(1, 17))
    assert unchanged.tick(berlin(1, 17)) == []
    assert unchanged.status is Status.DISARMED


def test_home_window_in_local_time_with_daylight_saving() -> None:
    engine = make(home_window=WINDOW, time_zone=BERLIN)
    # Summer time starts on 29 March 2026: 06:00 is 04:00 UTC, not 05:00.
    engine.apply_home_window(datetime(2026, 3, 28, 21, 0, tzinfo=UTC))
    engine.tick(datetime(2026, 3, 28, 21, 0, tzinfo=UTC))
    assert engine.next_deadline() == datetime(2026, 3, 29, 4, 0, tzinfo=UTC)
    assert engine.in_home_window(datetime(2026, 3, 29, 3, 59, tzinfo=UTC)) is True
    assert engine.in_home_window(datetime(2026, 3, 29, 4, 0, tzinfo=UTC)) is False
    # It ends on 25 October 2026: 22:00 the evening before is 20:00 UTC,
    # 06:00 that morning 05:00 UTC.
    engine.tick(datetime(2026, 10, 24, 12, 0, tzinfo=UTC))
    assert engine.next_deadline() == datetime(2026, 10, 24, 20, 0, tzinfo=UTC)
    engine.tick(datetime(2026, 10, 24, 20, 0, tzinfo=UTC))
    assert engine.next_deadline() == datetime(2026, 10, 25, 5, 0, tzinfo=UTC)
    # A window within one day.
    day = make(home_window=(time(9), time(17)), time_zone=BERLIN)
    assert day.in_home_window(berlin(1, 9)) is True
    assert day.in_home_window(berlin(1, 17)) is False


def test_home_window_edge_in_the_hour_that_comes_twice() -> None:
    """On 25 October 2026 it is 02:30 at 00:30 UTC and again at 01:30 UTC."""
    first, between, second = (
        datetime(2026, 10, 25, hour, minute, tzinfo=UTC) for hour, minute in ((0, 30), (1, 10), (1, 30))
    )
    # Locked when it is 02:10 again: standby, armed at the second 02:30.
    start = make(home_window=(time(2, 30), time(6)), time_zone=BERLIN)
    start.set_presence(True, T0)
    start.apply_home_window(first - timedelta(hours=1))
    start.tick(first)
    start.set_lock(LockState.LOCKED, between)
    assert start.display_status == "standby"
    start.tick(second)
    assert start.status is Status.ARMED_HOME
    assert start.next_deadline() == datetime(2026, 10, 25, 5, 0, tzinfo=UTC)
    # And it ends at the second one, too.
    end = make(home_window=(time(22), time(2, 30)), time_zone=BERLIN)
    end.set_presence(True, T0)
    end.apply_home_window(first - timedelta(hours=1))
    end.tick(first)
    end.set_lock(LockState.LOCKED, between)
    assert end.status is Status.ARMED_HOME
    end.tick(second)
    assert end.display_status == "standby"


def test_home_window_edge_in_the_hour_that_is_skipped() -> None:
    """On 29 March 2026 there is no 02:30: 03:30 counts, and nothing before it."""
    engine = make(home_window=(time(22), time(2, 30)), time_zone=BERLIN)
    night = datetime(2026, 3, 28, 22, 0, tzinfo=UTC)
    engine.apply_home_window(night)
    engine.tick(night)
    assert engine.next_deadline() == datetime(2026, 3, 29, 1, 30, tzinfo=UTC)


def test_home_window_ignores_test_mode() -> None:
    engine = windowed(test_mode_duration=timedelta(0))
    engine.set_test_mode(True, berlin(1, 19))
    engine.set_lock(LockState.LOCKED, berlin(1, 20))
    assert engine.held is True
    engine.tick(berlin(1, 22))
    assert engine.status is Status.ARMED_HOME
    assert raised(engine.set_sensor(WIN_A, OPEN, berlin(1, 23))).test is True


# Modes per sensor, night and vacation.

# The bedroom window counts only when nobody is at home.
BEDROOM = {WIN_A: frozenset({Mode.AWAY, Mode.VACATION})}


def test_sensor_that_does_not_count_at_home() -> None:
    engine = make(sensor_modes=BEDROOM)
    engine.set_presence(True, T0)
    engine.set_sensor(WIN_A, OPEN, T0)
    # Open at locking: no warning, not left out.
    assert engine.set_lock(LockState.LOCKED, at(1)) == []
    assert engine.status is Status.ARMED_HOME
    assert engine.left_out() == set()
    assert engine.set_sensor(WIN_A, CLOSED, at(2)) == []
    assert engine.set_sensor(WIN_A, OPEN, at(3)) == []
    # Not answering is no fault either, also later when it stays away.
    engine.set_sensor(WIN_A, GONE, at(4))
    assert engine.next_deadline() is None
    # The other window counts as before.
    assert raised(engine.set_sensor(WIN_B, OPEN, at(5))).sensors == (WIN_B,)


def test_sensor_counts_again_when_nobody_is_home() -> None:
    engine = armed(Mode.AWAY, sensor_modes=BEDROOM)
    assert raised(engine.set_sensor(WIN_A, OPEN, at(100))).sensors == (WIN_A,)


def test_leaving_with_an_open_window_that_starts_to_count() -> None:
    engine = armed(Mode.HOME, sensor_modes=BEDROOM)
    engine.set_sensor(WIN_A, OPEN, at(100))
    # Named like at arming, left out until it closes, no alarm.
    assert engine.set_presence(False, at(110)) == [ArmingWarning((WIN_A,), ())]
    assert engine.status is Status.ARMED_AWAY
    assert engine.left_out() == {WIN_A}
    engine.set_sensor(WIN_A, GONE, at(120))
    assert engine.set_sensor(WIN_A, OPEN, at(130)) == []
    # Presence that comes and goes does not name it again.
    assert engine.set_presence(True, at(140)) == []
    assert engine.left_out() == set()
    assert engine.set_presence(False, at(150)) == []
    assert engine.left_out() == {WIN_A}
    # Closed once, it is watched again, and named again if it is left open.
    engine.set_sensor(WIN_A, CLOSED, at(160))
    assert raised(engine.set_sensor(WIN_A, OPEN, at(170))).sensors == (WIN_A,)


def test_leaving_with_a_window_that_is_open_and_not_answering() -> None:
    engine = armed(Mode.HOME, sensor_modes=BEDROOM)
    engine.set_sensor(WIN_A, OPEN, at(100))
    engine.set_sensor(WIN_A, GONE, at(101))
    assert engine.set_presence(False, at(110)) == [ArmingWarning((WIN_A,), ())]
    assert engine.set_sensor(WIN_A, OPEN, at(120)) == []
    assert engine.status is Status.ARMED_AWAY


def test_motion_that_is_on_when_the_last_one_leaves() -> None:
    engine = armed(Mode.HOME)
    engine.set_sensor(MOTION, OPEN, at(100))
    # Motion clears on its own: left out, but no push.
    assert engine.set_presence(False, at(101)) == []
    assert engine.left_out() == {MOTION}
    # A short outage is no new motion.
    engine.set_sensor(MOTION, GONE, at(102))
    assert engine.set_sensor(MOTION, OPEN, at(103)) == []
    engine.set_sensor(MOTION, CLOSED, at(110))
    assert raised(engine.set_sensor(MOTION, OPEN, at(120))).sensors == (MOTION,)


def test_window_in_the_inside_list_is_named_when_the_last_one_leaves() -> None:
    # Inside sensors do not count at home, but this one does not clear itself.
    engine = make(sensors={**SENSORS, WIN_A: Role.INTERIOR})
    engine.set_presence(True, T0)
    engine.set_sensor(WIN_A, OPEN, T0)
    engine.set_sensor(MOTION, OPEN, T0)
    assert engine.set_lock(LockState.LOCKED, T0) == []
    assert engine.status is Status.ARMED_HOME
    assert engine.set_presence(False, at(300)) == [ArmingWarning((WIN_A,), ())]
    assert engine.status is Status.ARMED_AWAY
    assert engine.left_out() == {WIN_A, MOTION}


def test_motion_of_an_entry_delay_that_stops_and_starts_to_count() -> None:
    engine = armed(Mode.AWAY, strict_unlock=True)
    # Motion follows the entry delay; locked again, it is still on.
    engine.set_lock(LockState.UNLOCKED, at(100))
    assert engine.set_sensor(MOTION, OPEN, at(101)) == []
    engine.set_lock(LockState.LOCKED, at(102))
    assert engine.status is Status.ARMED_AWAY
    # Someone comes home and leaves: left out until it clears.
    engine.set_presence(True, at(110))
    engine.set_presence(False, at(120))
    engine.set_sensor(MOTION, GONE, at(130))
    assert engine.set_sensor(MOTION, OPEN, at(131)) == []
    assert engine.status is Status.ARMED_AWAY


def test_motion_is_not_reported_at_home() -> None:
    engine = make()
    engine.set_presence(True, T0)
    engine.set_sensor(MOTION, OPEN, T0)
    assert engine.set_lock(LockState.LOCKED, T0) == []
    engine.set_sensor(MOTION, GONE, at(1))
    assert engine.next_deadline() is None


def test_fault_follows_the_mode() -> None:
    engine = armed(Mode.HOME, sensor_modes=BEDROOM)
    engine.set_sensor(WIN_A, GONE, at(100))
    assert engine.next_deadline() is None
    # It starts to count: reported after the fault delay.
    assert engine.set_presence(False, at(200)) == []
    assert engine.next_deadline() == at(500)
    # It stops to count before: no report.
    engine.set_presence(True, at(300))
    assert engine.next_deadline() is None
    engine.set_presence(False, at(400))
    assert engine.tick(at(700)) == [FaultReported(WIN_A, FaultReason.UNAVAILABLE)]
    # Reported once, however often the mode switches.
    engine.set_presence(True, at(800))
    engine.set_presence(False, at(900))
    assert engine.next_deadline() is None


def test_motion_can_count_at_home() -> None:
    engine = armed(Mode.HOME, sensor_modes={MOTION: frozenset(Mode)})
    assert raised(engine.set_sensor(MOTION, OPEN, at(100))).mode is Mode.HOME


def test_manual_alarm_while_disarmed_takes_every_sensor() -> None:
    engine = make(sensor_modes={WIN_A: frozenset()})
    raised(engine.trigger(T0))
    assert isinstance(engine.set_sensor(WIN_A, OPEN, at(1))[0], AlarmUpdated)


def test_changed_modes_apply_at_the_next_start() -> None:
    engine = armed(Mode.HOME, sensor_modes=BEDROOM)
    engine.set_sensor(WIN_A, OPEN, at(100))
    data = engine.as_dict()
    # Same options: nothing to tell.
    same = Engine.from_dict(engine.config, data)
    assert same.apply_sensor_modes(at(110)) == []
    assert same.left_out() == set()
    # The bedroom window counts at home now and is open: left out and named.
    changed = Engine.from_dict(replace(engine.config, sensor_modes={}), data)
    assert changed.apply_sensor_modes(at(110)) == [ArmingWarning((WIN_A,), ())]
    changed.set_sensor(WIN_A, GONE, at(120))
    assert changed.set_sensor(WIN_A, OPEN, at(130)) == []
    # Disarmed: nothing to do.
    assert make().apply_sensor_modes(T0) == []


def test_bypassed_window_that_becomes_a_water_sensor() -> None:
    engine = make()
    engine.set_sensor(WIN_A, OPEN, T0)
    engine.set_lock(LockState.LOCKED, T0)
    engine.tick(at(60))
    assert engine.left_out() == {WIN_A}
    config = replace(engine.config, sensors={**SENSORS, WIN_A: Role.WATER})
    restored = Engine.from_dict(config, engine.as_dict())
    assert restored.apply_sensor_modes(at(100)) == []
    assert restored.set_presence(True, at(110)) == []
    assert restored.left_out() == set()


@pytest.mark.parametrize(
    ("mode", "status", "exit_delay", "siren"),
    [
        (Mode.NIGHT, Status.ARMED_NIGHT, 5, False),
        (Mode.VACATION, Status.ARMED_VACATION, 30, True),
    ],
)
def test_night_and_vacation(mode: Mode, status: Status, exit_delay: int, siren: bool) -> None:
    home = ModeSettings(exit_delay=timedelta(seconds=5), entry_delay=timedelta(seconds=7))
    engine = make(home=home)
    engine.arm(mode, T0)
    assert engine.status is Status.ARMING
    assert engine.next_deadline() == at(exit_delay)
    engine.tick(at(exit_delay))
    assert engine.status is status
    # Presence does not change the mode.
    for anyone_home in (True, False):
        assert engine.set_presence(anyone_home, at(50)) == []
        assert engine.status is status
    # Entry delay, siren and "acknowledged" as at home or away.
    engine.set_sensor(DOOR, OPEN, at(60))
    assert engine.status is Status.PENDING
    assert engine.next_deadline() == at(60 + (7 if mode is Mode.NIGHT else 30))
    incident = raised(engine.tick(at(90)))
    assert incident.mode is mode
    assert incident.siren is siren
    engine.acknowledge(None, None, at(100))
    assert engine.status is status
    assert engine.display_status == "acknowledged"
    # Stored and restored.
    restored = Engine.from_dict(engine.config, engine.as_dict())
    assert restored.status is status
    assert restored.mode is mode
    # Unlocking disarms.
    restored.set_lock(LockState.LOCKED, at(110))
    assert restored.set_lock(LockState.UNLOCKED, at(120)) == []
    assert restored.status is Status.DISARMED


def test_motion_counts_on_vacation_but_not_at_night() -> None:
    engine = make()
    engine.arm(Mode.NIGHT, T0)
    assert engine.status is Status.ARMED_NIGHT
    assert engine.set_sensor(MOTION, OPEN, at(1)) == []
    # Switched by hand while armed: like a switch by presence.
    assert engine.arm(Mode.VACATION, at(2)) == []
    assert engine.status is Status.ARMED_VACATION
    assert engine.left_out() == {MOTION}
    engine.set_sensor(MOTION, CLOSED, at(3))
    assert raised(engine.set_sensor(MOTION, OPEN, at(4))).mode is Mode.VACATION


def test_window_named_when_the_night_starts_to_count_it() -> None:
    engine = armed(Mode.HOME, sensor_modes={WIN_A: frozenset({Mode.NIGHT})})
    engine.set_sensor(WIN_A, OPEN, at(100))
    assert engine.arm(Mode.NIGHT, at(110)) == [ArmingWarning((WIN_A,), ())]
    # Unlocked, closed, locked: the next arming starts fresh.
    engine.disarm(at(120))
    engine.arm(Mode.HOME, at(130))
    assert engine.arm(Mode.NIGHT, at(140)) == [ArmingWarning((WIN_A,), ())]


def test_switch_to_night_during_the_exit_delay() -> None:
    engine = make(sensor_modes={WIN_A: frozenset({Mode.NIGHT})})
    engine.set_sensor(WIN_A, OPEN, T0)
    assert engine.set_lock(LockState.LOCKED, T0) == []
    assert engine.status is Status.ARMING
    assert engine.arm(Mode.NIGHT, at(5)) == [ArmingWarning((WIN_A,), ())]
    assert engine.status is Status.ARMING
    engine.tick(at(30))
    assert engine.status is Status.ARMED_NIGHT
    assert engine.left_out() == {WIN_A}


def test_leaving_during_the_exit_delay_names_the_window() -> None:
    home = ModeSettings(exit_delay=timedelta(seconds=10))
    engine = make(home=home, sensor_modes=BEDROOM)
    engine.set_presence(True, T0)
    engine.set_sensor(WIN_A, OPEN, T0)
    assert engine.set_lock(LockState.LOCKED, T0) == []
    assert engine.set_presence(False, at(5)) == [ArmingWarning((WIN_A,), ())]
    engine.tick(at(10))
    assert engine.status is Status.ARMED_AWAY
    assert engine.left_out() == {WIN_A}


def test_vacation_with_strict_unlock_needs_someone_at_home() -> None:
    engine = make(strict_unlock=True)
    engine.set_lock(LockState.LOCKED, T0)
    engine.arm(Mode.VACATION, T0)
    engine.tick(at(30))
    engine.set_lock(LockState.UNLOCKED, at(100))
    assert engine.status is Status.PENDING
    # Locked again: still on vacation.
    engine.set_lock(LockState.LOCKED, at(110))
    assert engine.status is Status.ARMED_VACATION
    engine.set_lock(LockState.UNLOCKED, at(200))
    assert engine.set_presence(True, at(210)) == []
    assert engine.status is Status.DISARMED
    # Nobody comes home: alarm.
    engine.set_presence(False, at(300))
    engine.set_lock(LockState.LOCKED, at(300))
    engine.arm(Mode.VACATION, at(301))
    engine.tick(at(330))
    engine.set_lock(LockState.UNLOCKED, at(400))
    assert raised(engine.tick(at(430))).mode is Mode.VACATION
    # At night unlocking disarms at once, strict or not.
    night = make(strict_unlock=True)
    night.set_lock(LockState.LOCKED, T0)
    night.arm(Mode.NIGHT, T0)
    night.tick(at(30))
    night.set_lock(LockState.UNLOCKED, at(40))
    assert night.status is Status.DISARMED


def test_home_window_leaves_the_night_alone() -> None:
    engine = windowed()
    engine.set_lock(LockState.LOCKED, berlin(1, 20))
    assert engine.display_status == "standby"
    # Armed by hand out of standby.
    engine.arm(Mode.NIGHT, berlin(1, 21))
    assert engine.held is False
    for moment in (berlin(1, 22), berlin(2, 6)):
        assert engine.tick(moment) == []
        assert engine.status is Status.ARMED_NIGHT
    # An alarm acknowledged outside the window leaves it armed for the night.
    raised(engine.set_sensor(WIN_A, OPEN, berlin(2, 7)))
    engine.acknowledge(None, None, berlin(2, 7, 1))
    assert engine.status is Status.ARMED_NIGHT


def test_home_window_leaves_the_vacation_alone() -> None:
    engine = windowed()
    engine.set_lock(LockState.LOCKED, berlin(1, 14))
    engine.arm(Mode.VACATION, berlin(1, 14))
    engine.tick(berlin(1, 14, 1))
    # Leaving and someone looking after the plants, outside the window.
    for anyone_home in (False, True):
        assert engine.set_presence(anyone_home, berlin(1, 15)) == []
        assert engine.status is Status.ARMED_VACATION
    engine.set_lock(LockState.UNLOCKED, berlin(1, 15, 1))
    assert engine.status is Status.DISARMED


# A sensor that stops answering while armed raises an alarm (opt-in).

OUTAGE = frozenset({WIN_A, WIN_B, WIN_B_TILT, DOOR, MOTION})


def test_outage_raises_an_alarm_after_the_fault_delay() -> None:
    engine = armed(Mode.AWAY, outage_alarm=OUTAGE)
    assert engine.set_sensor(WIN_A, GONE, at(100)) == []
    assert engine.tick(at(399)) == []
    incident = raised(engine.tick(at(400)))
    assert incident.sensors == incident.unanswered == (WIN_A,)
    assert incident.siren is True
    # No fault push on top, and no second alarm while it stays away.
    assert engine.faults == {WIN_A}
    engine.acknowledge(None, None, at(410))
    assert engine.status is Status.ARMED_AWAY
    assert engine.next_deadline() is None
    # Back and open: an alarm like any other.
    again = raised(engine.set_sensor(WIN_A, OPEN, at(500)))
    assert again.unanswered == ()


def test_short_outage_is_no_alarm() -> None:
    engine = armed(Mode.AWAY, outage_alarm=OUTAGE)
    engine.set_sensor(WIN_A, GONE, at(100))
    engine.set_sensor(WIN_A, CLOSED, at(200))
    assert engine.tick(at(1000)) == []
    assert engine.status is Status.ARMED_AWAY


def test_outage_of_other_sensors_stays_a_fault() -> None:
    engine = armed(Mode.AWAY, outage_alarm=frozenset({WIN_A, WATER_A}))
    engine.set_sensor(WIN_B, GONE, at(100))
    # Water is never a break-in, whatever the options say.
    engine.set_sensor(WATER_A, GONE, at(101))
    assert engine.tick(at(401)) == [
        FaultReported(WIN_B, FaultReason.UNAVAILABLE),
        FaultReported(WATER_A, FaultReason.UNAVAILABLE),
    ]


def test_outage_before_arming_is_no_alarm() -> None:
    # Gone when the door is locked: named in the warning, nothing more.
    engine = make(outage_alarm=OUTAGE)
    engine.set_sensor(WIN_A, GONE, T0)
    engine.set_lock(LockState.LOCKED, at(1))
    # Gone during the exit delay: a fault.
    engine.set_sensor(WIN_B, GONE, at(5))
    assert engine.tick(at(31)) == []
    assert engine.tick(at(1000)) == [FaultReported(WIN_B, FaultReason.UNAVAILABLE)]
    assert engine.status is Status.ARMED_AWAY


def test_outage_during_an_alarm_raised_by_hand_ends_with_it() -> None:
    engine = make(outage_alarm=OUTAGE)
    engine.set_lock(LockState.LOCKED, T0)
    engine.disarm(at(1))
    engine.trigger(at(10))
    engine.set_lock(LockState.UNLOCKED, at(11))
    engine.set_lock(LockState.LOCKED, at(12))
    engine.set_sensor(WIN_A, GONE, at(20))
    # Acknowledged: the door locked meanwhile arms, the window is gone already.
    effects = engine.acknowledge(None, None, at(300))
    assert effects[-1] == ArmingWarning((), (WIN_A,))
    assert engine.tick(at(330)) == []
    assert engine.tick(at(1000)) == []
    assert engine.status is Status.ARMED_AWAY


def test_outage_of_a_sensor_that_is_left_out_is_no_alarm() -> None:
    engine = make(outage_alarm=OUTAGE)
    engine.set_sensor(WIN_A, OPEN, T0)
    engine.set_lock(LockState.LOCKED, T0)
    engine.tick(at(30))
    engine.set_sensor(WIN_A, GONE, at(100))
    assert engine.tick(at(400)) == [FaultReported(WIN_A, FaultReason.UNAVAILABLE)]


def test_outage_that_starts_to_count_is_no_alarm() -> None:
    engine = armed(Mode.HOME, outage_alarm=OUTAGE)
    engine.set_sensor(MOTION, GONE, at(100))
    engine.set_presence(False, at(200))
    assert engine.tick(at(500)) == [FaultReported(MOTION, FaultReason.UNAVAILABLE)]
    # Gone while it counts, then it does not any more.
    engine.set_sensor(MOTION, CLOSED, at(600))
    engine.set_sensor(MOTION, GONE, at(601))
    engine.set_presence(True, at(602))
    assert engine.tick(at(2000)) == []


def test_outage_by_a_restart_or_reload_is_no_alarm() -> None:
    # The integration of the sensor is not loaded.
    engine = armed(Mode.AWAY, outage_alarm=OUTAGE)
    engine.set_sensor(WIN_A, GONE, at(100), unloaded=True)
    assert engine.tick(at(400)) == [FaultReported(WIN_A, FaultReason.UNAVAILABLE)]
    # It went away first, then its integration was unloaded.
    engine.set_sensor(WIN_B, GONE, at(500))
    engine.set_sensor(WIN_B, GONE, at(501), unloaded=True)
    assert engine.tick(at(800)) == [FaultReported(WIN_B, FaultReason.UNAVAILABLE)]
    # Home Assistant or House Alarm restarts during the outage.
    engine.set_sensor(DOOR, GONE, at(900))
    restored = Engine.from_dict(engine.config, engine.as_dict())
    assert restored.tick(at(5000)) == [FaultReported(DOOR, FaultReason.UNAVAILABLE)]
    assert restored.status is Status.ARMED_AWAY


def test_outage_of_the_entry_route_has_no_entry_delay() -> None:
    engine = armed(Mode.AWAY, outage_alarm=OUTAGE)
    engine.set_sensor(DOOR, GONE, at(100))
    assert raised(engine.tick(at(400))).unanswered == (DOOR,)


def test_outages_and_openings_in_one_alarm() -> None:
    engine = armed(Mode.AWAY, outage_alarm=OUTAGE)
    raised(engine.set_sensor(WIN_A, OPEN, at(100)))
    engine.set_sensor(WIN_B, GONE, at(101))
    # After the siren time: as much a detection as opening.
    (again,) = engine.tick(at(401))
    assert isinstance(again, AlarmRaised) and again.repeated_by == WIN_B
    assert again.incident.sensors == (WIN_A, WIN_B)
    assert again.incident.unanswered == (WIN_B,)
    # The other contact of the same window: told already, a fault only.
    engine.set_sensor(WIN_B_TILT, GONE, at(402))
    assert engine.tick(at(702)) == [FaultReported(WIN_B_TILT, FaultReason.UNAVAILABLE)]
    # The window answers: it is open.
    (update,) = engine.set_sensor(WIN_B, OPEN, at(800))
    assert isinstance(update, AlarmUpdated)
    assert update.incident.sensors == (WIN_A, WIN_B)
    assert update.incident.unanswered == ()
    restored = Engine.from_dict(engine.config, engine.as_dict())
    assert restored.as_dict() == engine.as_dict()


# Confirmation groups: an alarm only when several sensors detect.

PAIR = (ConfirmGroup(frozenset({WIN_A, WIN_B, WIN_B_TILT})),)


def test_one_sensor_of_a_group_alone_raises_no_alarm() -> None:
    engine = armed(Mode.AWAY, confirm_groups=PAIR)
    assert engine.set_sensor(WIN_A, OPEN, at(100)) == [SensorUnconfirmed(WIN_A, Mode.AWAY)]
    assert engine.status is Status.ARMED_AWAY
    # Open and not answering for a moment is no second detection.
    engine.set_sensor(WIN_A, GONE, at(101))
    assert engine.set_sensor(WIN_A, OPEN, at(102)) == []
    # Too late.
    assert engine.set_sensor(WIN_B, OPEN, at(161)) == [SensorUnconfirmed(WIN_B, Mode.AWAY)]
    # Closed and opened again within the window: the two confirm each other.
    engine.set_sensor(WIN_A, CLOSED, at(170))
    incident = raised(engine.set_sensor(WIN_A, OPEN, at(221)))
    assert incident.sensors == (WIN_B, WIN_A)


def test_two_contacts_of_one_window_do_not_confirm_each_other() -> None:
    engine = armed(Mode.AWAY, confirm_groups=PAIR)
    engine.set_sensor(WIN_B, OPEN, at(100))
    assert engine.set_sensor(WIN_B_TILT, OPEN, at(101)) == [
        SensorUnconfirmed(WIN_B_TILT, Mode.AWAY)
    ]
    # Another device does; the window is named once.
    assert raised(engine.set_sensor(WIN_A, OPEN, at(110))).sensors == (WIN_B, WIN_A)


def test_group_survives_a_restart() -> None:
    engine = armed(Mode.AWAY, confirm_groups=PAIR)
    engine.set_sensor(WIN_A, OPEN, at(100))
    restored = Engine.from_dict(engine.config, engine.as_dict())
    assert restored.as_dict() == engine.as_dict()
    raised(restored.set_sensor(WIN_B, OPEN, at(160)))


def test_group_starts_over_when_armed_again() -> None:
    engine = armed(Mode.AWAY, confirm_groups=PAIR)
    engine.set_sensor(WIN_A, OPEN, at(100))
    engine.set_sensor(WIN_A, CLOSED, at(101))
    engine.disarm(at(102))
    engine.arm(Mode.HOME, at(103))
    assert engine.set_sensor(WIN_B, OPEN, at(104)) == [SensorUnconfirmed(WIN_B, Mode.HOME)]


def test_sensors_outside_the_group_and_hazards_need_no_confirmation() -> None:
    sensors = {**SENSORS, "binary_sensor.other": Role.PERIMETER}
    groups = (ConfirmGroup(frozenset({WIN_A, WIN_B, WATER_A, SMOKE_A})),)
    engine = armed(Mode.AWAY, sensors=sensors, confirm_groups=groups)
    assert raised(engine.set_sensor(WATER_A, OPEN, at(100))).kind is Kind.WATER
    assert raised(engine.set_sensor(SMOKE_A, OPEN, at(101))).kind is Kind.SMOKE
    engine.set_sensor("binary_sensor.other", CLOSED, at(102))
    incident = raised(engine.set_sensor("binary_sensor.other", OPEN, at(103)))
    # With an alarm on, the sensors of the group just join.
    (update,) = engine.set_sensor(WIN_A, OPEN, at(104))
    assert isinstance(update, AlarmUpdated)
    assert update.incident.sensors == (*incident.sensors, WIN_A)


def test_open_sensor_of_a_group_is_named_at_arming_and_the_rest_is_enough() -> None:
    engine = make(confirm_groups=PAIR)
    engine.set_sensor(WIN_A, OPEN, T0)
    assert engine.set_lock(LockState.LOCKED, T0) == [ArmingWarning((WIN_A,), ())]
    engine.tick(at(30))
    # The open window cannot confirm anything: the other would be silent for good.
    assert raised(engine.set_sensor(WIN_B, OPEN, at(100))).sensors == (WIN_B,)


def test_group_with_a_sensor_that_cannot_detect() -> None:
    # Does not count in the mode.
    engine = armed(Mode.HOME, confirm_groups=PAIR, sensor_modes=BEDROOM)
    raised(engine.set_sensor(WIN_B, OPEN, at(100)))
    # Does not answer.
    engine = armed(Mode.AWAY, confirm_groups=PAIR)
    engine.set_sensor(WIN_A, GONE, at(100))
    raised(engine.set_sensor(WIN_B, OPEN, at(101)))
    # Answers: it has to confirm.
    engine = armed(Mode.AWAY, confirm_groups=PAIR)
    engine.set_sensor(WIN_A, GONE, at(100))
    engine.set_sensor(WIN_A, CLOSED, at(101))
    assert isinstance(engine.set_sensor(WIN_B, OPEN, at(102))[0], SensorUnconfirmed)


def test_group_of_the_entry_route_and_motion_keeps_the_entry_delay() -> None:
    groups = (ConfirmGroup(frozenset({DOOR, MOTION})),)
    engine = armed(Mode.AWAY, confirm_groups=groups)
    assert isinstance(engine.set_sensor(DOOR, OPEN, at(100))[0], SensorUnconfirmed)
    assert engine.status is Status.ARMED_AWAY
    assert engine.set_sensor(MOTION, OPEN, at(105)) == []
    assert engine.status is Status.PENDING
    # Stored with both sensors; the alarm names both.
    restored = Engine.from_dict(engine.config, engine.as_dict())
    assert restored.as_dict() == engine.as_dict()
    assert raised(restored.tick(at(135))).sensors == (DOOR, MOTION)


def test_group_with_a_window_raises_at_once() -> None:
    groups = (ConfirmGroup(frozenset({DOOR, WIN_A})),)
    engine = armed(Mode.AWAY, confirm_groups=groups)
    engine.set_sensor(DOOR, OPEN, at(100))
    assert raised(engine.set_sensor(WIN_A, OPEN, at(105))).sensors == (DOOR, WIN_A)
    # Also during an entry delay that something else started.
    engine = armed(Mode.AWAY, confirm_groups=PAIR)
    engine.set_sensor(DOOR, OPEN, at(100))
    assert isinstance(engine.set_sensor(WIN_A, OPEN, at(101))[0], SensorUnconfirmed)
    assert raised(engine.set_sensor(WIN_B, OPEN, at(102))).sensors == (DOOR, WIN_A, WIN_B)


def test_outage_in_a_group_has_to_be_confirmed() -> None:
    engine = armed(Mode.AWAY, confirm_groups=PAIR, outage_alarm=OUTAGE)
    engine.set_sensor(WIN_A, GONE, at(100))
    # Alone: the fault push as without the option, and the detection is kept.
    assert engine.tick(at(400)) == [
        SensorUnconfirmed(WIN_A, Mode.AWAY, unanswered=True),
        FaultReported(WIN_A, FaultReason.UNAVAILABLE),
    ]
    incident = raised(engine.set_sensor(WIN_B, OPEN, at(430)))
    assert incident.sensors == (WIN_A, WIN_B)
    assert incident.unanswered == (WIN_A,)


def test_group_of_three() -> None:
    sensors = {**SENSORS, "binary_sensor.other": Role.PERIMETER}
    groups = (
        ConfirmGroup(
            frozenset({WIN_A, WIN_B, "binary_sensor.other"}), 3, timedelta(seconds=10)
        ),
    )
    engine = armed(Mode.AWAY, sensors=sensors, confirm_groups=groups)
    engine.set_sensor("binary_sensor.other", CLOSED, at(99))
    assert isinstance(engine.set_sensor(WIN_A, OPEN, at(100))[0], SensorUnconfirmed)
    assert isinstance(engine.set_sensor(WIN_B, OPEN, at(105))[0], SensorUnconfirmed)
    raised(engine.set_sensor("binary_sensor.other", OPEN, at(110)))


# A state that a newer version stored.


def test_unknown_last_alarm_is_dropped() -> None:
    engine = armed(Mode.AWAY)
    engine.set_sensor(SMOKE_A, OPEN, at(100))
    data = engine.as_dict()
    data["last"]["kind"] = "earthquake"
    data["siren_enabled"]["office"] = True
    restored = Engine.from_dict(engine.config, data)
    assert restored.unread == ["the last alarm", "siren switch office"]
    assert restored.last is None
    # The rest goes on as it was.
    assert restored.status is Status.ARMED_AWAY
    assert restored.incidents == engine.incidents
    assert restored.siren_enabled == engine.siren_enabled


def test_unknown_active_alarm_is_dropped() -> None:
    engine = armed(Mode.AWAY)
    engine.set_sensor(SMOKE_A, OPEN, at(100))
    smoke = engine.active(Kind.SMOKE)
    engine.set_sensor(WATER_A, OPEN, at(101))
    data = engine.as_dict()
    data["incidents"][1]["kind"] = "earthquake"
    restored = Engine.from_dict(engine.config, data)
    assert restored.unread == ["an active alarm"]
    assert restored.status is Status.ARMED_AWAY
    assert list(restored.incidents.values()) == [smoke]


@pytest.mark.parametrize(
    "changes",
    [
        {"status": "armed_office"},
        {"mode": "office"},
        {"status": "armed_office", "mode": "office"},
        {"status": None},
        # An alarm was on, but it cannot be read.
        {"status": "triggered"},
    ],
)
def test_unknown_status_follows_the_lock_and_presence(changes: dict[str, object]) -> None:
    engine = armed(Mode.HOME)
    engine.set_test_mode(True, at(70))
    data = {**engine.as_dict(), **changes}
    restored = Engine.from_dict(engine.config, data)
    assert restored.status is Status.DISARMED
    assert restored.test_mode(at(80)) is True
    # The start reports the locked door: armed again, what is open is named.
    restored.set_sensor(WIN_A, OPEN, at(90))
    assert restored.set_lock(LockState.LOCKED, at(90)) == [ArmingWarning((WIN_A,), ())]
    assert restored.status is Status.ARMED_HOME
    # An unlocked door leaves it disarmed.
    restored = Engine.from_dict(engine.config, data)
    assert restored.set_lock(LockState.UNLOCKED, at(90)) == []
    assert restored.status is Status.DISARMED


def test_unknown_status_during_an_alarm_that_is_known() -> None:
    engine = armed(Mode.AWAY)
    incident = raised(engine.set_sensor(WIN_A, OPEN, at(100)))
    data = {**engine.as_dict(), "status": "shouting", "mode": "office"}
    restored = Engine.from_dict(engine.config, data)
    assert restored.status is Status.TRIGGERED
    assert restored.mode is Mode.AWAY
    restored.acknowledge(incident.id, None, at(110))
    assert restored.status is Status.ARMED_AWAY


def test_unknown_lock_and_sensor_states_are_not_known() -> None:
    engine = armed(Mode.AWAY)
    data = engine.as_dict()
    data["lock"] = "melted"
    data["lock_position"] = "ajar"
    data["sensors"][WIN_A] = "tilted"
    restored = Engine.from_dict(engine.config, data)
    assert restored.unread == ["lock state melted", "lock state ajar", "sensor state tilted"]
    assert restored.status is Status.ARMED_AWAY
    assert restored.lock is None
    assert WIN_A not in restored.sensors



def test_which_delay_runs_and_until_when() -> None:
    engine = make(away=ModeSettings(timedelta(seconds=30), timedelta(seconds=20)))
    assert engine.delay is None
    engine.set_lock(LockState.LOCKED, T0)
    assert engine.delay == ("exit", at(30))
    engine.tick(at(30))
    assert engine.delay is None
    engine.set_sensor(DOOR, OPEN, at(100))
    assert engine.delay == ("entry", at(120))
    engine.tick(at(120))
    assert engine.status is Status.TRIGGERED
    assert engine.delay is None


def test_one_sensor_of_a_group_does_not_start_an_alarm_again() -> None:
    """The group is there because one of them alone can be wrong."""
    engine = armed(Mode.AWAY, confirm_groups=(ConfirmGroup(frozenset({WIN_B, MOTION})),))
    raised(engine.set_sensor(WIN_A, OPEN, at(100)))
    (effect,) = engine.set_sensor(WIN_B, OPEN, at(5000))
    assert isinstance(effect, AlarmUpdated)
    # The second one within the time confirms it.
    (effect,) = engine.set_sensor(MOTION, OPEN, at(5030))
    assert isinstance(effect, AlarmRaised) and effect.repeated_by == MOTION
    assert effect.incident.sensors == (WIN_A, WIN_B, MOTION)


def test_the_last_sensor_of_a_group_is_enough_to_start_again() -> None:
    """The other one is open in the alarm already: it cannot detect any more."""
    engine = armed(Mode.AWAY, confirm_groups=(ConfirmGroup(frozenset({WIN_B, MOTION})),))
    raised(engine.set_sensor(WIN_A, OPEN, at(100)))
    assert isinstance(engine.set_sensor(WIN_B, OPEN, at(5000))[0], AlarmUpdated)
    (effect,) = engine.set_sensor(MOTION, OPEN, at(9000))
    assert isinstance(effect, AlarmRaised) and effect.repeated_by == MOTION


def test_detections_during_an_alarm_confirm_nothing_after_it() -> None:
    engine = armed(Mode.AWAY, confirm_groups=(ConfirmGroup(frozenset({WIN_B, MOTION})),))
    raised(engine.set_sensor(WIN_A, OPEN, at(100)))
    engine.set_sensor(WIN_B, OPEN, at(110))
    engine.set_sensor(WIN_B, CLOSED, at(111))
    engine.acknowledge(None, None, at(112))
    assert engine.set_sensor(MOTION, OPEN, at(115)) == [SensorUnconfirmed(MOTION, Mode.AWAY)]


def test_an_unreadable_start_does_not_lose_the_alarm() -> None:
    engine = armed(Mode.AWAY)
    engine.set_sensor(WIN_A, OPEN, at(100))
    engine.set_sensor(WIN_B, OPEN, at(1000))
    data = engine.as_dict()
    data["incidents"][0]["sounded"] = "not a time"
    again = Engine.from_dict(engine.config, data)
    incident = again.active(Kind.INTRUSION)
    assert incident is not None and incident.sounded is None
    assert again.status is Status.TRIGGERED

