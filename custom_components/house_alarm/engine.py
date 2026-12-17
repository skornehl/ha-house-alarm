"""The alarm state machine of one partition.

Plain Python without Home Assistant imports. The integration feeds it the
state of the lock, the presence and the sensors and carries out the effects it
returns (pushes, siren, hooks, events). Time comes in as an argument, and
delays are kept as deadlines the integration wakes it up for with ``tick``.

Intrusion follows the lock: locking arms (after the exit delay), unlocking
disarms. Whether it arms "home" (silent) or "away" (loud) follows presence.
With a home window, "home" is only armed within it: outside it the locked
door waits (standby) for the window to start or for everybody to leave.
"Night" and "vacation" are armed by hand only; they use the settings of "home"
and "away" and do not follow presence. Every sensor counts in the modes of its
role unless the options say otherwise.
The main partition can have the door locked itself, when it is armed or when the
home window starts. It never does after a restart, and never unlocks.
A sensor can raise an alarm when it stops answering while armed, and sensors of
a confirmation group only raise one together.
Water, smoke, carbon monoxide, gas and heat are always armed and share the
push, siren and acknowledge logic.
"""
from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, time, timedelta, tzinfo
from enum import StrEnum
import secrets
from typing import Any

STORAGE_FORMAT = 1
# The partition of the config entry itself; water, smoke and the other hazards
# of the whole house are in it as well.
MAIN = "main"
# How long a sensor may not answer and still be the same leak or fire when it
# detects again after "Alarm off". Enough for a restart of a hub, the router or
# Home Assistant; what happened in a longer time nobody knows.
SAME_INCIDENT = timedelta(minutes=15)
# The lock has to say "locked" in this time after it was told to lock, and not
# take it back: some say "unlocked" again after a few seconds.
LOCK_TIMEOUT = timedelta(seconds=30)
# Locking failed: in this time the lock may still say why (jammed, gone).
LOCK_SETTLE = timedelta(seconds=5)
# A "locked" this late is still the answer to us, unless the lock said something
# else in between. Later it is somebody with a key.
LOCK_ANSWER = timedelta(minutes=2)
# The home window starts when its time has come, not hours later because the
# computer was asleep.
ON_TIME = timedelta(seconds=30)


class Kind(StrEnum):
    """What an alarm is about."""

    INTRUSION = "intrusion"
    WATER = "water"
    SMOKE = "smoke"
    CARBON_MONOXIDE = "carbon_monoxide"
    GAS = "gas"
    HEAT = "heat"


class Role(StrEnum):
    """What a sensor is used for."""

    # Entry route (front door): starts the entry delay.
    ENTRY = "entry"
    # Doors and windows: trigger at once.
    PERIMETER = "perimeter"
    # Motion inside: not at home or at night, unless the options say so.
    INTERIOR = "interior"
    WATER = "water"
    SMOKE = "smoke"
    CARBON_MONOXIDE = "carbon_monoxide"
    GAS = "gas"
    HEAT = "heat"


ROLE_KIND: Mapping[Role, Kind] = {
    Role.ENTRY: Kind.INTRUSION,
    Role.PERIMETER: Kind.INTRUSION,
    Role.INTERIOR: Kind.INTRUSION,
    Role.WATER: Kind.WATER,
    Role.SMOKE: Kind.SMOKE,
    Role.CARBON_MONOXIDE: Kind.CARBON_MONOXIDE,
    Role.GAS: Kind.GAS,
    Role.HEAT: Kind.HEAT,
}


class Mode(StrEnum):
    """Armed mode. The lock and presence only choose between home and away."""

    HOME = "home"
    NIGHT = "night"
    AWAY = "away"
    VACATION = "vacation"

    @property
    def base(self) -> Mode:
        """The mode (home or away) whose delays, siren switch and texts count."""
        return Mode.HOME if self in (Mode.HOME, Mode.NIGHT) else Mode.AWAY


# Modes a sensor counts in unless the options say otherwise.
ROLE_MODES: Mapping[Role, frozenset[Mode]] = {
    Role.ENTRY: frozenset(Mode),
    Role.PERIMETER: frozenset(Mode),
    Role.INTERIOR: frozenset({Mode.AWAY, Mode.VACATION}),
}


class Status(StrEnum):
    """Intrusion status, named like the alarm control panel states."""

    DISARMED = "disarmed"
    ARMING = "arming"
    ARMED_HOME = "armed_home"
    ARMED_NIGHT = "armed_night"
    ARMED_AWAY = "armed_away"
    ARMED_VACATION = "armed_vacation"
    PENDING = "pending"
    TRIGGERED = "triggered"


ARMED: Mapping[Mode, Status] = {mode: Status(f"armed_{mode.value}") for mode in Mode}
ARMED_STATUSES = frozenset(ARMED.values())


class LockState(StrEnum):
    """Lock state as the engine sees it."""

    LOCKED = "locked"
    UNLOCKED = "unlocked"
    JAMMED = "jammed"
    UNAVAILABLE = "unavailable"


class SensorState(StrEnum):
    """Sensor state as the engine sees it."""

    # Detecting: contact open, motion, water or smoke.
    OPEN = "open"
    CLOSED = "closed"
    UNAVAILABLE = "unavailable"


class EndPolicy(StrEnum):
    """How an alarm of a kind ends besides acknowledging it."""

    # Only acknowledging ends it.
    BUTTON = "button"
    # It also ends when no sensor of the kind detects any more, or after the
    # maximum duration.
    AUTO = "auto"


class EndReason(StrEnum):
    """Why an alarm ended without being acknowledged."""

    DISARMED = "disarmed"
    CLEARED = "cleared"
    TIMEOUT = "timeout"
    # Raised in test mode, which is over now.
    TEST_OVER = "test_over"


class UpdateReason(StrEnum):
    """Why an active alarm changed."""

    SENSOR_ADDED = "sensor_added"
    # The door was unlocked while the alarm was on; it stays on.
    UNLOCKED = "unlocked"
    # No sensor detects any more, but the alarm still needs the button.
    CLEARED = "cleared"


class FaultReason(StrEnum):
    """Why a sensor or the lock is reported."""

    UNAVAILABLE = "unavailable"
    JAMMED = "jammed"


class NotLockedReason(StrEnum):
    """Why the door is not locked although House Alarm should have locked it."""

    DOOR_OPEN = "door_open"
    JAMMED = "jammed"
    UNAVAILABLE = "unavailable"
    # The action failed, for example for a lock that wants a code.
    FAILED = "failed"
    # The lock did not say that it is locked.
    TIMEOUT = "timeout"
    # It did, and then said "unlocked".
    UNLOCKED_AGAIN = "unlocked_again"
    # Armed before a restart: nothing locks the door after it.
    RESTARTED = "restarted"


@dataclass(frozen=True, slots=True)
class ModeSettings:
    """Delays of one armed mode."""

    exit_delay: timedelta = timedelta(0)
    entry_delay: timedelta = timedelta(0)


@dataclass(frozen=True, slots=True)
class KindSettings:
    """Settings of one alarm kind."""

    end_policy: EndPolicy = EndPolicy.BUTTON
    max_duration: timedelta = timedelta(minutes=15)
    # Not for intrusion, which uses the siren switch of its mode.
    siren: bool = True
    # How long the siren sounds. Without a siren the distance after which
    # another device starts everything again.
    siren_duration: timedelta = timedelta(minutes=3)


@dataclass(frozen=True, slots=True)
class ConfirmGroup:
    """Intrusion sensors that only raise an alarm together."""

    sensors: frozenset[str]
    # So many devices have to detect within the window.
    count: int = 2
    window: timedelta = timedelta(seconds=60)


@dataclass(frozen=True, slots=True)
class EngineConfig:
    """Everything the engine needs from the options."""

    sensors: Mapping[str, Role]
    lock: str
    # Sensors of the same device count once per alarm (sensor -> device).
    groups: Mapping[str, str] = field(default_factory=dict)
    # Intrusion sensors that count in other modes than their role does.
    sensor_modes: Mapping[str, frozenset[Mode]] = field(default_factory=dict)
    # Sensors that go off again on their own, like motion.
    self_clearing: frozenset[str] = frozenset()
    # Intrusion sensors that raise an alarm instead of a fault when they stop
    # answering while armed.
    outage_alarm: frozenset[str] = frozenset()
    confirm_groups: tuple[ConfirmGroup, ...] = ()
    home: ModeSettings = ModeSettings()
    away: ModeSettings = ModeSettings(
        exit_delay=timedelta(seconds=30), entry_delay=timedelta(seconds=30)
    )
    kinds: Mapping[Kind, KindSettings] = field(default_factory=dict)
    # Away: unlocking only starts the entry delay; someone has to come home
    # (or the code has to be entered) within it.
    strict_unlock: bool = False
    fault_delay: timedelta = timedelta(minutes=5)
    test_mode_duration: timedelta = timedelta(minutes=60)
    # Someone at home: armed only from start until end, in local time, every
    # day (over midnight when start is later). None: whenever the door is locked.
    home_window: tuple[time, time] | None = None
    time_zone: tzinfo = UTC
    # Main partition only: have the door locked when it is armed, and when the
    # home window starts with someone at home.
    lock_when_arming: bool = False
    lock_at_window: bool = False
    # Gets the signals of the main partition from the house (see house.py),
    # which also decides whether an unlocked door counts with ``strict_unlock``.
    follows: bool = False

    def mode_settings(self, mode: Mode) -> ModeSettings:
        """Return the settings of an armed mode."""
        return self.home if mode.base is Mode.HOME else self.away

    def kind_settings(self, kind: Kind) -> KindSettings:
        """Return the settings of an alarm kind."""
        return self.kinds.get(kind, KindSettings())

    def counts(self, sensor: str, mode: Mode) -> bool:
        """Return whether an intrusion sensor counts in an armed mode."""
        return mode in self.sensor_modes.get(sensor, ROLE_MODES[self.sensors[sensor]])

    def device(self, sensor: str) -> str:
        """Return the device of a sensor (itself if it has none)."""
        return self.groups.get(sensor, sensor)

    def confirm_group(self, sensor: str) -> ConfirmGroup | None:
        """Return the group whose other sensors have to confirm a sensor."""
        return next((group for group in self.confirm_groups if sensor in group.sensors), None)


@dataclass(frozen=True, slots=True)
class Incident:
    """One alarm, from triggering until it is acknowledged or ends."""

    id: str
    # Secret part of the push button, so old or guessed buttons do nothing.
    # Not in the text form, which the debug log shows.
    token: str = field(repr=False)
    kind: Kind
    started: datetime
    sensors: tuple[str, ...] = ()
    mode: Mode | None = None
    test: bool = False
    siren: bool = False
    # Intrusion: the door was unlocked while it was on.
    unlocked: bool = False
    # No sensor detects any more, but it still needs the button.
    cleared: bool = False
    # Raised by the trigger service, not by a sensor.
    manual: bool = False
    # Test alarm: does not touch the panel.
    detached: bool = False
    # Those of the sensors that stopped answering instead of opening.
    unanswered: tuple[str, ...] = ()
    # When siren and script started again for another device, None: never.
    sounded: datetime | None = None
    # Those of the entry route and inside that somebody coming home has freed:
    # in the alarm, but they may start it again once more.
    released: frozenset[str] = frozenset()
    # Where it happened. Not stored: it is stored with its partition.
    partition: str = MAIN

    def as_dict(self) -> dict[str, Any]:
        """Return the incident for storage."""
        return {
            "id": self.id,
            "token": self.token,
            "kind": self.kind.value,
            "started": self.started.isoformat(),
            "sensors": list(self.sensors),
            "mode": self.mode.value if self.mode else None,
            "test": self.test,
            "siren": self.siren,
            "unlocked": self.unlocked,
            "cleared": self.cleared,
            "manual": self.manual,
            "detached": self.detached,
            "unanswered": list(self.unanswered),
            **({"sounded": self.sounded.isoformat()} if self.sounded else {}),
            **({"released": sorted(self.released)} if self.released else {}),
        }

    @classmethod
    def from_dict(cls, data: Mapping[str, Any], partition: str = MAIN) -> Incident:
        """Build an incident from storage."""
        return cls(
            id=data["id"],
            token=data["token"],
            kind=Kind(data["kind"]),
            started=datetime.fromisoformat(data["started"]),
            sensors=tuple(data.get("sensors", ())),
            mode=Mode(data["mode"]) if data.get("mode") else None,
            test=data.get("test", False),
            siren=data.get("siren", False),
            unlocked=data.get("unlocked", False),
            cleared=data.get("cleared", False),
            manual=data.get("manual", False),
            detached=data.get("detached", False),
            unanswered=tuple(data.get("unanswered", ())),
            sounded=_moment(data.get("sounded")),
            released=frozenset(data.get("released", ())),
            partition=partition,
        )


@dataclass(frozen=True, slots=True)
class AlarmRaised:
    """A new alarm: push, siren (if ``incident.siren``), hook and event.

    ``repeated_by``: not new. Another device detected after the siren time of
    an alarm that nobody acknowledged, so everything starts again.
    """

    incident: Incident
    repeated_by: str | None = None
    partition: str = MAIN


@dataclass(frozen=True, slots=True)
class AlarmUpdated:
    """An active alarm changed; the push is sent again with the new text."""

    incident: Incident
    reason: UpdateReason
    sensor: str | None = None
    partition: str = MAIN


@dataclass(frozen=True, slots=True)
class AlarmAcknowledged:
    """The button (or the service) acknowledged an alarm."""

    incident: Incident
    # A name, so not in the text form, which the debug log shows.
    by: str | None = field(repr=False)
    # Turn the siren off: this alarm used it and no other active one does.
    siren_off: bool
    partition: str = MAIN


@dataclass(frozen=True, slots=True)
class AlarmEnded:
    """An alarm ended without the button."""

    incident: Incident
    reason: EndReason
    siren_off: bool
    # Sensors of the kind that still detect (ended by the maximum duration).
    still_active: tuple[str, ...] = ()
    partition: str = MAIN


@dataclass(frozen=True, slots=True)
class ArmingWarning:
    """Arming with open or unreachable sensors; the open ones are bypassed.

    Also when a switch of the mode makes open sensors count, except those that
    clear on their own, like motion.
    """

    open: tuple[str, ...]
    unavailable: tuple[str, ...]
    partition: str = MAIN


@dataclass(frozen=True, slots=True)
class FaultReported:
    """A sensor or the lock does not answer (or is jammed)."""

    entity: str
    reason: FaultReason
    partition: str = MAIN


@dataclass(frozen=True, slots=True)
class PartitionsOff:
    """The house arms away, but partitions that are armed by hand are off."""

    partitions: tuple[str, ...]
    partition: str = MAIN


@dataclass(frozen=True, slots=True)
class SensorUnconfirmed:
    """A sensor of a confirmation group detected; alone it raises no alarm."""

    sensor: str
    mode: Mode | None
    unanswered: bool = False
    partition: str = MAIN


@dataclass(frozen=True, slots=True)
class LockDoor:
    """The door has to be locked."""

    # When it was asked for, to tell an answer that comes late.
    since: datetime
    partition: str = MAIN


@dataclass(frozen=True, slots=True)
class NotLocked:
    """The door should be locked by now, but it is not."""

    reason: NotLockedReason
    armed: bool
    # What is open.
    sensors: tuple[str, ...] = ()
    partition: str = MAIN


@dataclass(frozen=True, slots=True)
class _Hit:
    """When a sensor of a confirmation group detected last."""

    when: datetime
    unanswered: bool


@dataclass(frozen=True, slots=True)
class _Handled:
    """A water, smoke, ... sensor that still detected when its alarm was acknowledged."""

    # Since when it does not answer, None: it does.
    gone: datetime | None
    # Acknowledged in test mode, so it says nothing about a real alarm.
    test: bool


type Effect = (
    AlarmRaised
    | AlarmUpdated
    | AlarmAcknowledged
    | AlarmEnded
    | ArmingWarning
    | FaultReported
    | SensorUnconfirmed
    | PartitionsOff
    | LockDoor
    | NotLocked
)

_EXIT = "exit"
_ENTRY = "entry"
# The entry delay before the front door starts an alarm again.
_AGAIN = "again"
# The exit delay after somebody locked the door during an alarm.
_LEAVING = "leaving"
_TEST_MODE = "test_mode"
_WINDOW = "home_window"
# The lock has to say "locked" until then.
_LOCK = "lock"
_END = "end:"
_FAULT = "fault:"


def _moment(value: Any) -> datetime | None:
    """Return a stored time, or None if there is none or it cannot be read."""
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def _window_of(edges: Any) -> tuple[time, time]:
    start, end = edges
    return time.fromisoformat(start), time.fromisoformat(end)


def _new_token() -> str:
    return secrets.token_urlsafe(16)


class Engine:
    """The alarm state machine."""

    def __init__(
        self,
        config: EngineConfig,
        *,
        token_factory: Callable[[], str] = _new_token,
        partition: str = MAIN,
        test_mode_of: Callable[[datetime], bool] | None = None,
    ) -> None:
        """Start disarmed with nothing known.

        ``test_mode_of``: test mode of the house instead of one of its own.
        """
        self._config = config
        self.partition = partition
        self._test_mode_of = test_mode_of
        self._new_token = token_factory
        self.status = Status.DISARMED
        # Armed mode; kept while pending or triggered.
        self.mode: Mode | None = None
        # The mode came from a service call and does not follow presence.
        self.forced = False
        # Armed again after an acknowledged intrusion alarm.
        self.acknowledged = False
        self.lock: LockState | None = None
        # Last locked or unlocked state: an outage or a jam in between is no
        # locking or unlocking.
        self.lock_position: LockState | None = None
        self.anyone_home = False
        self.sensors: dict[str, SensorState] = {}
        # Their state is from before the restart; they have not reported since.
        self._unconfirmed: set[str] = set()
        # Detected when they last answered: a detector that stops answering
        # (burnt, battery, hub) still counts as detecting until it is clear.
        self._detected: set[str] = set()
        # Raise no new alarm until they were clear, or gone for too long.
        self._handled: dict[str, _Handled] = {}
        # After a restart: ``last_heard`` as it was stored, None: not known.
        self.stored_at: datetime | None = None
        # Open since before they counted: left out until they close. Holds
        # sensors that do not count in the mode as well, see ``left_out``.
        self.bypassed: set[str] = set()
        # Named in a warning since arming. Not stored: at worst the push about
        # an open window comes once more after a restart.
        self._named: set[str] = set()
        # The sensors that counted at the last arming or switch of the mode.
        self._counted: set[str] = set()
        self.incidents: dict[str, Incident] = {}
        self.last: Incident | None = None
        # Night and vacation use the switch of home and away.
        self.siren_enabled: dict[Mode, bool] = {Mode.HOME: False, Mode.AWAY: True}
        self.test_mode_on = False
        # None while on: no end (test mode duration 0).
        self.test_mode_until: datetime | None = None
        # The duration test mode was switched on with, to follow a change.
        self._test_mode_duration: timedelta | None = None
        # What started the entry delay.
        self._pending: tuple[str, ...] = ()
        self._pending_unlock = False
        # What started the delay after which the alarm starts again.
        self._again_by: str | None = None
        self._deadlines: dict[str, datetime] = {}
        self._faults: set[str] = set()
        # Stopped answering while armed: an alarm after the fault delay. Not
        # stored, so a restart never raises one; it is a fault then.
        self._outages: set[str] = set()
        # Sensors of confirmation groups that detected since arming.
        self._hits: dict[str, _Hit] = {}
        # What of the stored state could not be read, for the log.
        self.unread: list[str] = []
        # Locked while someone is at home outside the home window: disarmed,
        # armed when the window starts or away when everybody has left.
        self.held = False
        # An alarm raised by hand while disarmed is on, and what arms the house
        # (locking, the home window, standby) has its turn after it.
        self._arms_later = False
        # The home window the next change was planned for.
        self._window: tuple[time, time] | None = None
        # No longer in Home Assistant; told apart from the faults.
        self._missing: set[str] = set()
        # When the lock was told to lock; None once it answered.
        self._locking: datetime | None = None
        # Until then "locked" is the answer to us, see ``LOCK_ANSWER``.
        self._answer_until: datetime | None = None
        # What it answers then arms nothing: it was armed already, and may have
        # been disarmed since.
        self._locking_only = False
        # Locking failed, which is told unless the lock itself says why.
        self._lock_failed = False
        # The lock does not answer right now; it is told to lock once it does.
        # Not stored: nothing locks after a restart.
        self._lock_awaited = False
        # Locked by us: when it is unlocked again until then, it is told. Not
        # stored, as a restart is no time to say who moved the lock.
        self._locked_until: datetime | None = None
        # The exit delay is from before a restart.
        self._interrupted = False
        # After a restart or reload, until the house knows what is open now.
        self.starting = False

    # Views

    @property
    def config(self) -> EngineConfig:
        """Return the configuration."""
        return self._config

    @property
    def armed(self) -> bool:
        """Return whether a mode is armed (no delay running, no alarm)."""
        return self.status in ARMED_STATUSES

    @property
    def display_status(self) -> str:
        """Return the status including "acknowledged" (armed again after an alarm)."""
        if self.acknowledged and self.armed:
            return "acknowledged"
        if self.held:
            return "standby"
        return self.status.value

    def test_mode(self, now: datetime) -> bool:
        """Return whether test mode is on (for the whole house)."""
        if self._test_mode_of is not None:
            return self._test_mode_of(now)
        return self.test_mode_on and (
            self.test_mode_until is None or now < self.test_mode_until
        )

    def in_home_window(self, now: datetime) -> bool:
        """Return whether "home" may be armed now (always without a window)."""
        if (window := self._config.home_window) is None:
            return True
        start, end = window
        local = now.astimezone(self._config.time_zone).time()
        if start < end:
            return start <= local < end
        return local >= start or local < end

    def open_sensors(self, kind: Kind | None = None) -> list[str]:
        """Return the sensors that detect, optionally of one kind."""
        return [
            sensor
            for sensor, role in self._config.sensors.items()
            if self.sensors.get(sensor) is SensorState.OPEN
            and (kind is None or ROLE_KIND[role] is kind)
        ]

    def last_heard(self, now: datetime) -> datetime | None:
        """Return the time to store: until then the acknowledged sensors were followed.

        None without any. Not now while one has not reported since a restart.
        """
        if not self._handled:
            return None
        waiting = {s for s, handled in self._handled.items() if handled.gone is None}
        return self.stored_at if waiting & self._unconfirmed else now

    def left_out(self) -> set[str]:
        """Return the bypassed sensors that would count otherwise."""
        return self.bypassed & self._counting(self.mode)

    def active(self, kind: Kind) -> Incident | None:
        """Return the active alarm of a kind (test alarms excluded)."""
        for incident in self.incidents.values():
            if incident.kind is kind and not incident.detached:
                return incident
        return None

    def incident_for_token(self, token: str) -> Incident | None:
        """Return the active alarm a push button belongs to."""
        # Bytes: the token comes from outside and may hold any character.
        given = token.encode()
        for incident in self.incidents.values():
            if secrets.compare_digest(incident.token.encode(), given):
                return incident
        return None

    def next_deadline(self) -> datetime | None:
        """Return when ``tick`` has to run next."""
        return min(self._deadlines.values(), default=None)

    # Inputs

    def set_lock(self, state: LockState, now: datetime) -> list[Effect]:
        """Handle a new lock state."""
        if state is self.lock:
            return []
        self.lock = state
        lock = self._config.lock
        if state is LockState.JAMMED:
            waiting = _LOCK in self._deadlines
            self._stop_locking()
            return self._not_locked(NotLockedReason.JAMMED) if waiting else (
                self._report_fault(lock, FaultReason.JAMMED)
            )
        if state is LockState.UNAVAILABLE:
            self._start_fault(lock, now)
            return []
        self._clear_fault(lock)
        if state is self.lock_position:
            return self._lock_door(now, silently=self._locking_only) if self._lock_awaited else []
        self.lock_position = state
        if state is LockState.LOCKED:
            silent = self.locks_silently(now)
            ours = self._locking if _LOCK in self._deadlines else None
            self._stop_locking()
            self._locked_until = ours + LOCK_TIMEOUT if ours else None
            return [] if silent else self._on_locked(now)
        again = self._locked_until is not None and now <= self._locked_until
        self._stop_locking()
        effects = self._on_unlocked(now)
        if again:
            # By a person or by itself, nobody can tell: whoever relies on the
            # locked door has to know.
            effects += self._not_locked(NotLockedReason.UNLOCKED_AGAIN)
        return effects

    def set_presence(self, anyone_home: bool, now: datetime) -> list[Effect]:
        """Handle a change of "anyone at home"."""
        if anyone_home == self.anyone_home:
            return []
        self.anyone_home = anyone_home
        if anyone_home:
            self._welcome()
        if self.status is Status.PENDING and self._pending_unlock and anyone_home:
            return self._disarm()
        if self.held and not anyone_home:
            # Locked while someone was still at home: armed away now.
            return self._start_arming(None, now)
        if (
            anyone_home
            and not self.forced
            and not self._config.strict_unlock
            and self.status in (Status.ARMED_AWAY, Status.PENDING)
            and not self.in_home_window(now)
        ):
            # Coming home outside the window: standby, as if locked now.
            # With strict unlocking presence alone never disarms.
            return self._hold()
        if self.mode is not None and not self.forced:
            return self._switch_mode(self._presence_mode(), now)
        return []

    def set_sensor(
        self, sensor: str, state: SensorState, now: datetime, *, unloaded: bool = False
    ) -> list[Effect]:
        """Handle a new sensor state.

        ``unloaded``: unavailable because Home Assistant or the integration of
        the sensor starts, not because the sensor stopped answering.
        """
        # First, so nothing joins an alarm of a test that is over.
        return [
            *self.end_test_alarms(now),
            *self._set_sensor(sensor, state, now, unloaded=unloaded),
        ]

    def _set_sensor(
        self, sensor: str, state: SensorState, now: datetime, *, unloaded: bool
    ) -> list[Effect]:
        role = self._config.sensors.get(sensor)
        if role is None:
            return []
        previous = self.sensors.get(sensor)
        if state is SensorState.UNAVAILABLE:
            self._keep_gone(sensor, now)
        self._unconfirmed.discard(sensor)
        if unloaded:
            self._outages.discard(sensor)
        if previous is state:
            return []
        self.sensors[sensor] = state
        if state is SensorState.OPEN:
            self._detected.add(sensor)
        elif state is SensorState.CLOSED:
            self._detected.discard(sensor)
            self._handled.pop(sensor, None)
        kind = ROLE_KIND[role]
        if state is SensorState.UNAVAILABLE:
            if self._fault_relevant(sensor):
                self._start_fault(sensor, now)
                if (
                    kind is Kind.INTRUSION
                    and sensor in self._config.outage_alarm
                    and not unloaded
                    and previous is not None
                    and self.status is not Status.ARMING
                    and sensor not in self.bypassed
                ):
                    self._outages.add(sensor)
            return []
        self._clear_fault(sensor)
        if state is SensorState.CLOSED:
            self.bypassed.discard(sensor)
            self._named.discard(sensor)
            if kind is Kind.INTRUSION:
                return []
            return self._on_hazard_cleared(kind)
        if kind is not Kind.INTRUSION:
            if self._same_incident(sensor, now):
                return []
            return self._raise_hazard(kind, sensor, now)
        if previous is None and self.status is not Status.DISARMED:
            # First report of a sensor (new in the options, or moved here from
            # another partition): no transition seen, so it is bypassed and
            # named like at arming instead of triggering.
            self.bypassed.add(sensor)
            return self._name_left_out()
        return self._on_intrusion_open(sensor, now)

    def arm(self, mode: Mode, now: datetime) -> list[Effect]:
        """Arm in a fixed mode (service call); it does not follow presence."""
        if self.status is Status.DISARMED:
            return self._start_arming(mode, now)
        if self.status is Status.ARMING or self.armed:
            self.forced = True
            return self._switch_mode(mode, now)
        return []

    def disarm(self, now: datetime) -> list[Effect]:
        """Disarm (code checked by the caller); only for intrusion."""
        return self._disarm()

    def trigger(self, now: datetime) -> list[Effect]:
        """Raise an intrusion alarm by hand."""
        if self.status is Status.TRIGGERED:
            return []
        return self._raise_intrusion((), now, manual=True)

    def test_alarm(
        self, kind: Kind, mode: Mode | None, siren: bool, now: datetime
    ) -> list[Effect]:
        """Raise a test alarm; it runs the push, siren and hook path only."""
        if kind is Kind.INTRUSION:
            mode = mode or self._presence_mode()
        else:
            mode = None
        incident = Incident(
            id=self._new_token(),
            token=self._new_token(),
            kind=kind,
            started=now,
            mode=mode,
            test=True,
            siren=siren,
            detached=True,
            partition=self.partition,
        )
        self._add(incident, now)
        return [AlarmRaised(incident)]

    def acknowledge(
        self, incident_id: str | None, by: str | None, now: datetime
    ) -> list[Effect]:
        """Acknowledge one alarm (or all with ``None``): siren off, push away."""
        if incident_id is None:
            targets = list(self.incidents.values())
        elif (incident := self.incidents.get(incident_id)) is not None:
            targets = [incident]
        else:
            return []
        effects: list[Effect] = []
        for incident in targets:
            siren_off = self._remove(incident)
            effects.append(AlarmAcknowledged(incident, by, siren_off))
            if incident.kind is not Kind.INTRUSION:
                self._keep_handled(incident, now)
            elif not incident.detached:
                effects.extend(self._resume_after_alarm(incident, now))
        return effects

    def set_siren_enabled(self, mode: Mode, enabled: bool) -> None:
        """Switch the intrusion siren of a mode on or off."""
        self.siren_enabled[mode] = enabled

    def set_test_mode(self, enabled: bool, now: datetime) -> list[Effect]:
        """Switch test mode on (for the configured time, 0 = no end) or off."""
        self._deadlines.pop(_TEST_MODE, None)
        self.test_mode_on = enabled
        self.test_mode_until = None
        duration = self._config.test_mode_duration
        self._test_mode_duration = duration if enabled else None
        if enabled and duration > timedelta(0):
            self.test_mode_until = now + duration
            self._deadlines[_TEST_MODE] = self.test_mode_until
        return self.end_test_alarms(now)

    def end_test_alarms(self, now: datetime) -> list[Effect]:
        """End what was raised in test mode once that is over.

        Such an alarm is quiet and without siren. A real one of the same kind
        would join it and be the same. What still detects now is real.
        """
        if self.test_mode(now):
            # Nothing starts again in test mode, nor once it is over.
            self._stop_waiting()
            return []
        self._handled = {s: h for s, h in self._handled.items() if not h.test}
        effects: list[Effect] = []
        for incident in list(self.incidents.values()):
            if not incident.test or incident.detached:
                continue
            effects.append(AlarmEnded(incident, EndReason.TEST_OVER, self._remove(incident)))
            if incident.kind is not Kind.INTRUSION:
                for sensor in self.open_sensors(incident.kind):
                    if sensor in self._handled:
                        continue
                    if sensor in self._unconfirmed:
                        # Counts as new if it reports the same at the start.
                        del self.sensors[sensor]
                        self._detected.discard(sensor)
                    else:
                        effects += self._raise_hazard(incident.kind, sensor, now)
                continue
            # Its push named what is open, as after "Alarm off".
            left_out = self._resume_after_alarm(incident, now)
            # Nobody acknowledged it.
            self.acknowledged = False
            if incident.unlocked and self.lock_position is LockState.UNLOCKED:
                effects += self._on_unlocked(now)
            if self.status is not Status.DISARMED:
                effects += left_out
        return effects

    def update_config(self, config: EngineConfig) -> None:
        """Take over what is only known once Home Assistant has started."""
        self._config = config

    def set_missing(self, entity: str, now: datetime) -> None:
        """The lock or a sensor no longer exists: it does not answer any more.

        Not a new state from outside, so nothing is raised, armed or ended.
        """
        if entity == self._config.lock:
            self.lock = LockState.UNAVAILABLE
        else:
            self._keep_gone(entity, now)
            self.sensors[entity] = SensorState.UNAVAILABLE
        self._clear_fault(entity)
        self._missing.add(entity)

    def apply_sensor_modes(self, now: datetime) -> list[Effect]:
        """Treat sensors that count since a change of the options like a switch of the mode."""
        return self._switch_mode(self.mode, now) if self.mode is not None else []

    @property
    def delay(self) -> tuple[str, datetime] | None:
        """Return which delay runs ("exit" or "entry") and when it ends."""
        for key, status in ((_EXIT, Status.ARMING), (_ENTRY, Status.PENDING)):
            if self.status is status and (end := self._deadlines.get(key)) is not None:
                return key, end
        return None

    def leave_lock(self) -> None:
        """Go on without a lock: what is armed stays so until it is disarmed.

        For a partition that no longer follows the main one.
        """
        self.lock = self.lock_position = None
        self.held = False
        self.forced = self.mode is not None

    def apply_home_window(self, now: datetime) -> None:
        """Follow a changed home window from the next ``tick`` on."""
        if self._config.home_window == self._window:
            return
        self._window = self._config.home_window
        self._deadlines[_WINDOW] = now

    def apply_test_mode_duration(self, now: datetime) -> None:
        """Follow a changed duration: 0 keeps test mode on, a time ends it after that time."""
        if not self.test_mode(now):
            return
        duration = self._config.test_mode_duration
        if self._test_mode_duration is None:
            # Stored before the duration was kept: only on or without an end is known.
            changed = (self.test_mode_until is None) is not (duration == timedelta(0))
        else:
            changed = duration != self._test_mode_duration
        if changed:
            self.set_test_mode(True, now)

    def tick(self, now: datetime) -> list[Effect]:
        """Run every deadline that is due."""
        effects: list[Effect] = []
        while due := [(when, key) for key, when in self._deadlines.items() if when <= now]:
            when, key = min(due)
            del self._deadlines[key]
            if key == _WINDOW:
                on_time = not self.starting and now - when < ON_TIME
                effects += self._on_window(now, on_time=on_time)
            else:
                effects += self._on_deadline(key, now)
        return [*effects, *self.end_test_alarms(now)]

    # The lock

    def wants_lock(self, since: datetime) -> bool:
        """Return whether the door still has to be locked."""
        return self._locking == since and _LOCK in self._deadlines

    def locks_silently(self, now: datetime) -> bool:
        """Return whether "locked" would be the answer to us and arm nothing."""
        return (
            self._locking_only and self._answer_until is not None and now <= self._answer_until
        )

    def lock_stopped(self) -> None:
        """The lock went from "locking" back to "unlocked": what it does next is somebody's."""
        self._answer_until = None

    def lock_failed(self, since: datetime, now: datetime) -> list[Effect]:
        """The action to lock the door failed; it is told in a moment."""
        if self._locking != since:
            return []
        if _LOCK not in self._deadlines:
            # Disarmed in the meantime. The next "locked" is not from us.
            self._stop_locking()
            return []
        self._lock_failed = True
        self._deadlines[_LOCK] = now + LOCK_SETTLE
        return []

    def _lock_door(
        self, now: datetime, *, silently: bool, interrupted: bool = False
    ) -> list[Effect]:
        """Have the door locked, or tell why not.

        ``silently``: it is armed already, so "locked" arms nothing then.
        """
        if self.lock_position is LockState.LOCKED or self._config.lock in self._missing:
            return []
        # Waited for already: told once, with what is known now.
        self._deadlines.pop(_LOCK, None)
        self._lock_awaited = False
        if interrupted or self.starting:
            return self._not_locked(NotLockedReason.RESTARTED)
        # Also one that was open when it stopped answering.
        open_ = tuple(
            sensor
            for sensor, role in self._config.sensors.items()
            if role is Role.ENTRY and sensor in self._detected
        )
        if open_:
            return self._not_locked(NotLockedReason.DOOR_OPEN, open_)
        if self.lock is LockState.JAMMED:
            return self._not_locked(NotLockedReason.JAMMED)
        self._locking_only = silently
        self._deadlines[_LOCK] = now + LOCK_TIMEOUT
        # A lock that is gone for some seconds is nothing special.
        self._lock_awaited = self.lock is not LockState.UNLOCKED
        if self._lock_awaited:
            return []
        if self._locking is not None and now - self._locking <= LOCK_TIMEOUT:
            # Disarmed and armed again while the lock still turns.
            return []
        self._locking = now
        self._answer_until = now + LOCK_ANSWER
        return [LockDoor(now)]

    def _not_locked(
        self, reason: NotLockedReason, sensors: tuple[str, ...] = ()
    ) -> list[Effect]:
        """Tell it once: a fault of the lock comes with it, not later as well."""
        effects: list[Effect] = [
            NotLocked(reason, self.status is not Status.DISARMED, sensors)
        ]
        if reason is NotLockedReason.JAMMED:
            effects += self._report_fault(self._config.lock, FaultReason.JAMMED)
        if reason is NotLockedReason.UNAVAILABLE:
            effects += self._report_fault(self._config.lock, FaultReason.UNAVAILABLE)
        return effects

    def _stop_locking(self) -> None:
        self._deadlines.pop(_LOCK, None)
        self._locking = self._answer_until = None
        self._lock_failed = False
        self._lock_awaited = False
        self._locked_until = None

    def _on_lock_timeout(self) -> list[Effect]:
        """The lock did not say "locked" in time.

        It may still: that is the answer to us for a while, see ``LOCK_ANSWER``.
        """
        failed, told = self._lock_failed, self._locking is not None
        self._lock_failed = self._lock_awaited = False
        if failed:
            # Nothing turns, so arming again tells it again.
            self._locking = self._answer_until = None
        if self._config.lock in self._missing:
            return []
        if self.lock is LockState.UNAVAILABLE:
            return self._not_locked(NotLockedReason.UNAVAILABLE)
        if not told:
            # It did not answer before the restart, so it was not told to lock.
            return self._not_locked(NotLockedReason.RESTARTED)
        return self._not_locked(NotLockedReason.FAILED if failed else NotLockedReason.TIMEOUT)

    # Intrusion

    def _presence_mode(self) -> Mode:
        return Mode.HOME if self.anyone_home else Mode.AWAY

    def _intrusion_sensors(self) -> list[str]:
        return [
            sensor
            for sensor, role in self._config.sensors.items()
            if ROLE_KIND[role] is Kind.INTRUSION
        ]

    def _counting(self, mode: Mode | None) -> set[str]:
        """Return the intrusion sensors that count in a mode (without one: all)."""
        return {
            sensor
            for sensor in self._intrusion_sensors()
            if mode is None or self._config.counts(sensor, mode)
        }

    def _switch_mode(self, mode: Mode, now: datetime) -> list[Effect]:
        """Change the mode while arming, armed or in an alarm.

        Sensors that start to count are treated like at arming: what is open
        stays out until it closes, and is named unless it clears on its own.
        What no longer counts is no fault.
        """
        self.mode = mode
        if self.armed:
            self.status = ARMED[mode]
        counting = self._counting(mode)
        for sensor in self._counted - counting:
            self._deadlines.pop(_FAULT + sensor, None)
            self._outages.discard(sensor)
            if self.sensors.get(sensor) is SensorState.OPEN:
                # Still open when it counts again: no alarm.
                self.bypassed.add(sensor)
        added = counting - self._counted
        self._counted = counting
        for sensor in sorted(added):
            if self.sensors.get(sensor) is SensorState.UNAVAILABLE:
                self._start_fault(sensor, now)
        self.bypassed |= added & set(self.open_sensors(Kind.INTRUSION))
        return self._name_left_out()

    def _name_left_out(self) -> list[Effect]:
        """Name the open sensors that are left out without anybody knowing.

        Motion clears on its own; whatever else is open has to be told, once.
        """
        unknown = self._counted & self.bypassed - self._named - self._config.self_clearing
        if not unknown:
            return []
        self._named |= unknown
        return [ArmingWarning(tuple(s for s in self._config.sensors if s in unknown), ())]

    def _next_window_change(self, window: tuple[time, time], now: datetime) -> datetime:
        zone = self._config.time_zone
        today = now.astimezone(zone).date()
        moments: set[datetime] = set()
        for offset in range(2):
            for edge in window:
                local = datetime.combine(today + timedelta(days=offset), edge, zone)
                first = local.astimezone(UTC)
                # In the hour that comes twice when summer time ends, both count.
                # One that is skipped when it starts has an earlier "second".
                moments |= {first, max(first, local.replace(fold=1).astimezone(UTC))}
        return min(moment for moment in moments if moment > now)

    def _on_window(self, now: datetime, *, on_time: bool) -> list[Effect]:
        """The home window started or ended (or changed in the options).

        ``on_time``: just now, and not while Home Assistant was down.
        """
        window = self._config.home_window
        if window is not None:
            self._deadlines[_WINDOW] = self._next_window_change(window, now)
        if self.in_home_window(now):
            if (
                self.lock_position is LockState.LOCKED
                and self.anyone_home
                and (self.held or window is not None)
            ):
                if self.status is Status.DISARMED:
                    return self._start_arming(None, now)
                self._arms_later = self.status is Status.TRIGGERED and self.mode is None
            elif (
                on_time
                and window is not None
                and self._config.lock_at_window
                and self.anyone_home
                and (self.armed or self.status is Status.DISARMED)
            ):
                # Once it is locked, that arms as if somebody had locked it.
                return self._lock_door(now, silently=False)
            return []
        if (
            not self.forced
            and self.mode is Mode.HOME
            and self.status in (Status.ARMING, Status.ARMED_HOME, Status.PENDING)
        ):
            return self._hold()
        return []

    def _hold(self) -> list[Effect]:
        """Disarm without a word; standby while the door stays locked."""
        effects = self._disarm()
        self.held = self.lock_position is LockState.LOCKED
        return effects

    def _on_locked(self, now: datetime) -> list[Effect]:
        if self.status is Status.DISARMED:
            return self._start_arming(None, now)
        self._arms_later = self.status is Status.TRIGGERED and self.mode is None
        if self.status is Status.PENDING and self._pending_unlock:
            # Locked again within the strict entry delay: what unlocking did
            # is undone. An entry delay a door started goes on.
            self._pending_unlock = False
            self._pending = tuple(s for s in self._pending if s != self._config.lock)
            if not self._pending:
                self._clear_pending()
                assert self.mode is not None
                self.status = ARMED[self.mode]
        incident = self.active(Kind.INTRUSION)
        if incident is not None and not self._unlocking_needs_someone():
            # On the way out, or in and locked behind oneself: like at arming.
            delay = self._config.mode_settings(self._mode_of(incident)).exit_delay
            if delay > timedelta(0):
                self._deadlines[_LEAVING] = now + delay
        return []

    def _on_unlocked(self, now: datetime) -> list[Effect]:
        self.held = False
        if self.status is Status.ARMING or self.armed:
            if self.armed and self._unlocking_needs_someone():
                self._pending_unlock = True
                return self._start_entry_delay((self._config.lock,), now)
            return self._disarm()
        if self.status is Status.PENDING:
            # The entry delay is there for exactly this. With strict unlocking
            # it needs someone at home or the code, also when the door
            # reported before the lock and started the delay.
            if not self._unlocking_needs_someone():
                return self._disarm()
            self._pending_unlock = True
            self._pending = tuple(dict.fromkeys((*self._pending, self._config.lock)))
            return []
        if self.status is Status.TRIGGERED:
            # Unlocking from inside must not end the alarm.
            if not self._unlocking_needs_someone():
                self._welcome()
            incident = self.active(Kind.INTRUSION)
            if incident is not None and not incident.unlocked:
                incident = replace(incident, unlocked=True)
                self.incidents[incident.id] = incident
                return [AlarmUpdated(incident, UpdateReason.UNLOCKED, self._config.lock)]
        return []

    def _unlocking_needs_someone(self) -> bool:
        """Return whether unlocking only starts or keeps the entry delay (strict mode)."""
        return (
            self.mode in (Mode.AWAY, Mode.VACATION)
            and self._config.strict_unlock
            and not self._config.follows
            and not self.anyone_home
        )

    def _start_arming(self, mode: Mode | None, now: datetime) -> list[Effect]:
        if mode is None and self.anyone_home and not self.in_home_window(now):
            # Locked with someone at home outside the window: standby.
            self.held = True
            return []
        self.held = False
        self._interrupted = False
        self.forced = mode is not None
        self.mode = mode or self._presence_mode()
        self.acknowledged = False
        effects: list[Effect] = []
        self._counted = self._counting(self.mode)
        sensors = [s for s in self._intrusion_sensors() if s in self._counted]
        open_ = tuple(s for s in sensors if self.sensors.get(s) is SensorState.OPEN)
        unavailable = tuple(
            s for s in sensors if self.sensors.get(s) is SensorState.UNAVAILABLE
        )
        self._named = set(open_)
        self._hits.clear()
        # Gone already when arming: a fault at most.
        self._outages.clear()
        if open_ or unavailable:
            effects.append(ArmingWarning(open_, unavailable))
            # Already reported with the warning.
            self._faults.update(unavailable)
        delay = self._config.mode_settings(self.mode).exit_delay
        if delay > timedelta(0):
            self.status = Status.ARMING
            self._deadlines[_EXIT] = now + delay
        else:
            effects += self._arm_now(now)
        return effects

    def _arm_now(self, now: datetime) -> list[Effect]:
        assert self.mode is not None
        if not self.forced and self.mode is Mode.HOME and not self.in_home_window(now):
            # Someone came home during the exit delay, outside the window.
            return self._hold()
        self.status = ARMED[self.mode]
        self.bypassed = set(self.open_sensors(Kind.INTRUSION))
        # Opened since locking the door, and still open.
        effects = self._name_left_out()
        if self._config.lock_when_arming:
            effects += self._lock_door(now, silently=True, interrupted=self._interrupted)
        return effects

    def _on_intrusion_open(self, sensor: str, now: datetime) -> list[Effect]:
        if sensor in self.bypassed or self.status in (Status.DISARMED, Status.ARMING):
            return []
        if sensor not in self._counting(self.mode):
            # Still open when a switch of the mode makes it count: no alarm.
            self.bypassed.add(sensor)
            return []
        return self._on_trigger(sensor, now)

    def _on_trigger(
        self, sensor: str, now: datetime, *, unanswered: bool = False
    ) -> list[Effect]:
        """An armed sensor opened, or stopped answering for too long."""
        if self.status is Status.TRIGGERED:
            return self._on_trigger_in_alarm(sensor, now, unanswered)
        if (
            self.status is Status.PENDING
            and self._role(sensor, unanswered) is not Role.PERIMETER
        ):
            # Entry route and inside follow the running entry delay.
            return []
        hits = {sensor: _Hit(now, unanswered)}
        if (group := self._config.confirm_group(sensor)) is not None:
            self._hits |= hits
            hits = self._recent_hits(group, now)
            if len({self._config.device(s) for s in hits}) < self._needed(group, hits):
                if not unanswered:
                    # Like at arming: out until it closes. A short outage of
                    # the open sensor is no second detection.
                    self.bypassed.add(sensor)
                    # In the logbook, on purpose not on the phone.
                    self._named.add(sensor)
                return [SensorUnconfirmed(sensor, self.mode, unanswered)]
        roles = {self._role(s, hit.unanswered) for s, hit in hits.items()}
        assert self.mode is not None
        if (
            Role.ENTRY in roles
            and Role.PERIMETER not in roles
            and self._config.mode_settings(self.mode).entry_delay > timedelta(0)
        ):
            return self._start_entry_delay(tuple(hits), now)
        return self._raise_intrusion(
            tuple(hits), now, unanswered={s for s, hit in hits.items() if hit.unanswered}
        )

    def _role(self, sensor: str, unanswered: bool) -> Role:
        """Return the role of a detection.

        Nobody comes home by a sensor that stops answering: no entry delay.
        """
        return Role.PERIMETER if unanswered else self._config.sensors[sensor]

    def _on_trigger_in_alarm(
        self, sensor: str, now: datetime, unanswered: bool
    ) -> list[Effect]:
        """A sensor joins the break-in alarm and may start it again.

        The entry route and inside only do if nobody comes home: they wait for
        the entry delay, like without an alarm.
        """
        incident = self.active(Kind.INTRUSION)
        assert incident is not None
        updated = self._joined(incident, sensor, unanswered)
        device = self._config.device(sensor)
        still_released = frozenset(
            s for s in incident.released if self._config.device(s) != device
        )
        new = updated.sensors != incident.sensors or still_released != incident.released
        on_the_way = self._role(sensor, unanswered) is not Role.PERIMETER
        roles: set[Role] = set()
        if on_the_way and self._comes_home(incident, now):
            if new:
                # Now in the alarm, but not used up.
                listed = {s for s in updated.sensors if self._config.device(s) == device}
                updated = replace(updated, released=incident.released | listed)
            new = False
        else:
            updated = replace(updated, released=still_released)
            if not on_the_way or _AGAIN not in self._deadlines:
                roles = self._confirming(sensor, now, unanswered)
        self.incidents[incident.id] = updated
        if not new and replace(updated, released=incident.released) == incident:
            return []
        if new and roles and self._starts_again(incident, now):
            delay = self._config.mode_settings(self._mode_of(incident)).entry_delay
            # Strict: unlocked, but nobody at home yet. Motion may be first.
            waits = Role.ENTRY in roles or self._was_unlocked(incident)
            if Role.PERIMETER in roles or not waits or delay <= timedelta(0):
                return self._start_again(updated, sensor, now)
            self._deadlines[_AGAIN] = now + delay
            self._again_by = sensor
        return [AlarmUpdated(updated, UpdateReason.SENSOR_ADDED, sensor)]

    def _comes_home(self, incident: Incident, now: datetime) -> bool:
        """Return whether the entry route and inside detect people who may be there."""
        if self.anyone_home:
            return True
        if self._was_unlocked(incident):
            return not self._unlocking_needs_someone()
        return now < self._deadlines.get(_LEAVING, now)

    def _was_unlocked(self, incident: Incident) -> bool:
        """Return whether the door was unlocked during the alarm and still is.

        Armed by hand behind an unlocked door, nobody has unlocked anything.
        """
        return self.lock_position is LockState.UNLOCKED and (
            incident.unlocked or not self.forced
        )

    def _welcome(self) -> None:
        """Somebody unlocked the door or came home during a break-in alarm.

        Nothing waits to start it again. And the entry route and motion in the
        alarm may do so once more later, or a break-in through the front door
        would be silent as soon as somebody came home once.
        """
        incident = self.active(Kind.INTRUSION)
        if incident is None:
            return
        self._stop_waiting()
        passed = frozenset(
            sensor
            for sensor, role in self._config.sensors.items()
            if role in (Role.ENTRY, Role.INTERIOR)
        )
        self.incidents[incident.id] = replace(
            incident, released=passed.intersection(incident.sensors)
        )
        # They confirm no window either.
        self._hits = {s: hit for s, hit in self._hits.items() if s not in passed}

    def _stop_waiting(self) -> None:
        self._deadlines.pop(_AGAIN, None)
        self._again_by = None

    def _confirming(self, sensor: str, now: datetime, unanswered: bool) -> set[Role]:
        """Return the roles of what could have raised an alarm itself.

        Empty for one of a confirmation group that is alone.
        """
        if (group := self._config.confirm_group(sensor)) is None:
            return {self._role(sensor, unanswered)}
        self._hits[sensor] = _Hit(now, unanswered)
        hits = self._recent_hits(group, now)
        incident = self.active(Kind.INTRUSION)
        in_alarm = {self._config.device(s) for s in incident.sensors} if incident else set()
        # Open in the alarm already: cannot detect again.
        spent = {
            s
            for s in group.sensors
            if self._config.device(s) in in_alarm and self.sensors.get(s) is SensorState.OPEN
        }
        if len({self._config.device(s) for s in hits}) < self._needed(group, hits, spent):
            return set()
        return {self._role(s, hit.unanswered) for s, hit in hits.items()}

    def _recent_hits(self, group: ConfirmGroup, now: datetime) -> dict[str, _Hit]:
        """Return the sensors that detected within the window, oldest first."""
        members = group.sensors & self._counting(self.mode)
        recent = {
            sensor: hit
            for sensor, hit in self._hits.items()
            if sensor in members and now - hit.when <= group.window
        }
        return dict(sorted(recent.items(), key=lambda item: item[1].when))

    def _needed(
        self, group: ConfirmGroup, hits: Mapping[str, _Hit], spent: Collection[str] = ()
    ) -> int:
        """Return how many devices have to detect.

        A sensor that cannot detect now (does not count in the mode, open since
        arming, not answering) would keep the others silent for good. When too
        few are left, those that are left are enough.
        """
        able = {
            self._config.device(sensor)
            for sensor in group.sensors & self._counting(self.mode)
            if sensor in hits
            or (
                self.sensors.get(sensor) in (SensorState.OPEN, SensorState.CLOSED)
                and sensor not in spent
                and (sensor not in self.bypassed or sensor in self._hits)
            )
        }
        return min(group.count, len(able))

    def _start_entry_delay(self, sensors: tuple[str, ...], now: datetime) -> list[Effect]:
        assert self.mode is not None
        delay = self._config.mode_settings(self.mode).entry_delay
        if delay <= timedelta(0):
            return self._raise_intrusion(sensors, now)
        self.status = Status.PENDING
        self._pending = sensors
        self._deadlines[_ENTRY] = now + delay
        return []

    def _clear_pending(self) -> None:
        self._deadlines.pop(_ENTRY, None)
        self._pending = ()
        self._pending_unlock = False

    def _raise_intrusion(
        self,
        sensors: tuple[str, ...],
        now: datetime,
        *,
        manual: bool = False,
        unanswered: Collection[str] = (),
    ) -> list[Effect]:
        involved = self._dedupe([*self._pending, *sensors])
        self._clear_pending()
        self._hits.clear()
        self._arms_later = self.held
        self.held = False
        self._deadlines.pop(_EXIT, None)
        mode = self.mode or self._presence_mode()
        test = self.test_mode(now)
        incident = Incident(
            id=self._new_token(),
            token=self._new_token(),
            kind=Kind.INTRUSION,
            started=now,
            sensors=tuple(involved),
            mode=mode,
            test=test,
            siren=not test and self.siren_enabled[mode.base],
            manual=manual,
            unanswered=tuple(s for s in involved if s in unanswered),
            partition=self.partition,
        )
        self._add(incident, now)
        self.status = Status.TRIGGERED
        self.acknowledged = False
        return [AlarmRaised(incident)]

    def _resume_after_alarm(self, incident: Incident, now: datetime) -> list[Effect]:
        """Arm again after an acknowledged intrusion alarm.

        Raised by hand while disarmed, it leaves the house as it was: disarmed,
        unless something would have armed it in the meantime.
        """
        # What detected during the alarm confirms nothing after it.
        self._hits.clear()
        arms_later, self._arms_later = self._arms_later, False
        if self.mode is None:
            self.status = Status.DISARMED
            self.acknowledged = False
            if arms_later and self.lock_position is LockState.LOCKED:
                return self._start_arming(None, now)
            return []
        if not self.forced and self.mode is Mode.HOME and not self.in_home_window(now):
            return self._hold()
        self.status = ARMED[self.mode]
        self.acknowledged = True
        # Whatever is still open stays out until it closes, also what the alarm
        # does not name: the second contact of a window, motion.
        self.bypassed.update(self.open_sensors(Kind.INTRUSION))
        devices = {self._config.device(sensor) for sensor in incident.sensors}
        self._named |= {s for s in self.bypassed if self._config.device(s) in devices}
        return self._name_left_out()

    def _disarm(self) -> list[Effect]:
        effects: list[Effect] = []
        if (incident := self.active(Kind.INTRUSION)) is not None:
            siren_off = self._remove(incident)
            effects.append(AlarmEnded(incident, EndReason.DISARMED, siren_off))
        self._clear_pending()
        self._deadlines.pop(_EXIT, None)
        self.status = Status.DISARMED
        self.mode = None
        self.forced = False
        self.acknowledged = False
        self.held = False
        self._arms_later = False
        # Not any more; if the lock turns already, that arms nothing.
        self._deadlines.pop(_LOCK, None)
        self._lock_awaited = False
        self._locked_until = None
        self._locking_only = True
        if self._lock_failed:
            self._stop_locking()
        self.bypassed.clear()
        self._named.clear()
        self._hits.clear()
        for sensor in self._intrusion_sensors():
            self._clear_fault(sensor)
        return effects

    # Water, smoke, carbon monoxide, gas and heat

    def _keep_handled(self, incident: Incident, now: datetime) -> None:
        """Remember what still detects in an alarm that was acknowledged.

        By device: the alarm names only one sensor of each.
        """
        devices = {self._config.device(sensor) for sensor in incident.sensors}
        self._handled |= {
            sensor: _Handled(
                None if self.sensors.get(sensor) is SensorState.OPEN else now, incident.test
            )
            for sensor, role in self._config.sensors.items()
            if ROLE_KIND[role] is incident.kind
            and sensor in self._detected
            and self._config.device(sensor) in devices
        }

    def _keep_gone(self, sensor: str, now: datetime) -> None:
        """Keep since when an acknowledged sensor does not answer.

        Not heard of since a restart: since before that, the time Home Assistant
        was off counts. Not known how long that was: too long.
        """
        handled = self._handled.get(sensor)
        if handled is None or handled.gone is not None:
            return
        since = self.stored_at if sensor in self._unconfirmed else now
        if since is None:
            del self._handled[sensor]
        else:
            self._handled[sensor] = replace(handled, gone=since)

    def _same_incident(self, sensor: str, now: datetime) -> bool:
        """Return whether a sensor only detects again what was acknowledged."""
        handled = self._handled.pop(sensor, None)
        if handled is None or (handled.gone and now - handled.gone > SAME_INCIDENT):
            return False
        self._handled[sensor] = replace(handled, gone=None)
        return True

    def _raise_hazard(self, kind: Kind, sensor: str, now: datetime) -> list[Effect]:
        if (incident := self.active(kind)) is not None:
            updated = self._joined(incident, sensor)
            if updated == incident:
                return []
            if updated.sensors != incident.sensors and self._starts_again(incident, now):
                return self._start_again(updated, sensor, now)
            self.incidents[incident.id] = updated
            return [AlarmUpdated(updated, UpdateReason.SENSOR_ADDED, sensor)]
        test = self.test_mode(now)
        incident = Incident(
            id=self._new_token(),
            token=self._new_token(),
            kind=kind,
            started=now,
            sensors=(sensor,),
            test=test,
            siren=not test and self._config.kind_settings(kind).siren,
        )
        self._add(incident, now)
        return [AlarmRaised(incident)]

    def _on_hazard_cleared(self, kind: Kind) -> list[Effect]:
        incident = self.active(kind)
        detecting = (
            sensor
            for sensor, role in self._config.sensors.items()
            if ROLE_KIND[role] is kind and sensor in self._detected
        )
        if incident is None or any(detecting):
            return []
        if self._config.kind_settings(kind).end_policy is EndPolicy.AUTO:
            siren_off = self._remove(incident)
            return [AlarmEnded(incident, EndReason.CLEARED, siren_off)]
        if incident.cleared:
            return []
        incident = replace(incident, cleared=True)
        self.incidents[incident.id] = incident
        return [AlarmUpdated(incident, UpdateReason.CLEARED)]

    # Incidents

    def _dedupe(self, sensors: list[str]) -> list[str]:
        result: list[str] = []
        seen: set[str] = set()
        for sensor in sensors:
            device = self._config.device(sensor)
            if device not in seen:
                seen.add(device)
                result.append(sensor)
        return result

    def _joined(self, incident: Incident, sensor: str, unanswered: bool = False) -> Incident:
        """Return the alarm with one more sensor (the same if its device is in it)."""
        sensors = tuple(self._dedupe([*incident.sensors, sensor]))
        silent = incident.unanswered
        if not unanswered:
            # Detects after all.
            device = self._config.device(sensor)
            silent = tuple(s for s in silent if self._config.device(s) != device)
        elif sensor in sensors and (
            sensor not in incident.sensors or sensor in incident.released
        ):
            silent = tuple(dict.fromkeys((*silent, sensor)))
        return replace(incident, sensors=sensors, unanswered=silent, cleared=False)

    def _starts_again(self, incident: Incident, now: datetime) -> bool:
        """Return whether another device starts siren, script and event again.

        Within the siren time it is the same break-in or leak. A device that is
        in the alarm already never does: a loose contact would go on for good.
        Except for the entry route and motion after somebody came home, see
        ``_welcome``.
        """
        if incident.test or self.test_mode(now):
            return False
        duration = self._config.kind_settings(incident.kind).siren_duration
        return now >= (incident.sounded or incident.started) + duration

    def _mode_of(self, incident: Incident) -> Mode:
        """Return the mode of now: everybody may have left since the alarm."""
        return self.mode or incident.mode or self._presence_mode()

    def _start_again(self, incident: Incident, sensor: str, now: datetime) -> list[Effect]:
        settings = self._config.kind_settings(incident.kind)
        mode, siren = None, settings.siren
        if incident.kind is Kind.INTRUSION:
            self._stop_waiting()
            mode = self._mode_of(incident)
            siren = self.siren_enabled[mode.base]
        incident = replace(incident, mode=mode, siren=siren, sounded=now)
        self.incidents[incident.id] = incident
        if _END + incident.id in self._deadlines:
            # Or the alarm would end in the middle of it.
            self._deadlines[_END + incident.id] = now + settings.max_duration
        return [AlarmRaised(incident, repeated_by=sensor)]

    def _add(self, incident: Incident, now: datetime) -> None:
        self.incidents[incident.id] = incident
        if not incident.detached:
            self.last = incident
        settings = self._config.kind_settings(incident.kind)
        if incident.kind is not Kind.INTRUSION and settings.end_policy is EndPolicy.AUTO:
            self._deadlines[_END + incident.id] = now + settings.max_duration

    def _remove(self, incident: Incident) -> bool:
        """Drop an alarm; return whether the siren has to go off."""
        self.incidents.pop(incident.id, None)
        self._deadlines.pop(_END + incident.id, None)
        if incident.kind is Kind.INTRUSION and not incident.detached:
            self._stop_waiting()
            self._deadlines.pop(_LEAVING, None)
        return incident.siren and not any(i.siren for i in self.incidents.values())

    # Deadlines and faults

    def _on_deadline(self, key: str, now: datetime) -> list[Effect]:
        if key == _EXIT:
            if self.status is Status.ARMING:
                return self._arm_now(now)
            return []
        if key == _LOCK:
            return self._on_lock_timeout()
        if key == _ENTRY:
            if self.status is Status.PENDING:
                return self._raise_intrusion((), now)
            return []
        if key == _AGAIN:
            incident, sensor = self.active(Kind.INTRUSION), self._again_by
            self._stop_waiting()
            if incident is None or sensor is None:
                return []
            return self._start_again(incident, sensor, now)
        if key == _LEAVING:
            return []
        if key == _TEST_MODE:
            self.test_mode_on = False
            self.test_mode_until = None
            self._test_mode_duration = None
            return []
        if key.startswith(_END):
            incident = self.incidents.get(key.removeprefix(_END))
            if incident is None:
                return []
            siren_off = self._remove(incident)
            return [
                AlarmEnded(
                    incident,
                    EndReason.TIMEOUT,
                    siren_off,
                    tuple(self.open_sensors(incident.kind)),
                )
            ]
        entity = key.removeprefix(_FAULT)
        if not self._is_unavailable(entity) or not self._fault_relevant(entity):
            return []
        if entity == self._config.lock and _LOCK in self._deadlines:
            # One push for both.
            self._stop_locking()
            return self._not_locked(NotLockedReason.UNAVAILABLE)
        effects: list[Effect] = []
        if entity in self._outages:
            self._outages.discard(entity)
            effects = self._on_trigger(entity, now, unanswered=True)
            if any(isinstance(effect, AlarmRaised | AlarmUpdated) for effect in effects):
                # The alarm says it; not reported again until it is back.
                self._faults.add(entity)
                return effects
        return [*effects, *self._report_fault(entity, FaultReason.UNAVAILABLE)]

    def _is_unavailable(self, entity: str) -> bool:
        if entity == self._config.lock:
            return self.lock is LockState.UNAVAILABLE
        return self.sensors.get(entity) is SensorState.UNAVAILABLE

    def _fault_relevant(self, entity: str) -> bool:
        role = self._config.sensors.get(entity)
        if role is None or ROLE_KIND[role] is not Kind.INTRUSION:
            # The lock and what is always armed always count.
            return True
        return self.status is not Status.DISARMED and entity in self._counting(self.mode)

    def _start_fault(self, entity: str, now: datetime) -> None:
        if entity not in self._faults | self._missing:
            self._deadlines[_FAULT + entity] = now + self._config.fault_delay

    def _report_fault(self, entity: str, reason: FaultReason) -> list[Effect]:
        self._deadlines.pop(_FAULT + entity, None)
        if entity in self._faults:
            return []
        self._faults.add(entity)
        return [FaultReported(entity, reason)]

    def _clear_fault(self, entity: str) -> None:
        self._deadlines.pop(_FAULT + entity, None)
        self._faults.discard(entity)
        self._outages.discard(entity)

    @property
    def faults(self) -> frozenset[str]:
        """Return the entities with a reported fault."""
        return frozenset(self._faults)

    # Storage

    def as_dict(self) -> dict[str, Any]:
        """Return the state for storage."""
        handled = {
            s: [h.gone.isoformat() if h.gone else None, h.test] for s, h in self._handled.items()
        }
        return {
            "format": STORAGE_FORMAT,
            "status": self.status.value,
            "mode": self.mode.value if self.mode else None,
            "forced": self.forced,
            "acknowledged": self.acknowledged,
            "lock": self.lock.value if self.lock else None,
            "lock_position": self.lock_position.value if self.lock_position else None,
            "anyone_home": self.anyone_home,
            "sensors": {s: v.value for s, v in self.sensors.items()},
            "bypassed": sorted(self.bypassed),
            "incidents": [i.as_dict() for i in self.incidents.values()],
            "last": self.last.as_dict() if self.last else None,
            "siren_enabled": {m.value: v for m, v in self.siren_enabled.items()},
            "test_mode": self.test_mode_on,
            "test_mode_until": (
                self.test_mode_until.isoformat() if self.test_mode_until else None
            ),
            "test_mode_duration": (
                self._test_mode_duration.total_seconds()
                if self._test_mode_duration is not None
                else None
            ),
            "pending_sensor": self._pending[0] if self._pending else None,
            "pending_more": list(self._pending[1:]),
            "pending_unlock": self._pending_unlock,
            **({"again_by": self._again_by} if self._again_by else {}),
            "deadlines": {k: v.isoformat() for k, v in self._deadlines.items()},
            "faults": sorted(self._faults),
            "held": self.held,
            "home_window": [edge.isoformat() for edge in self._window] if self._window else None,
            "counted": sorted(self._counted),
            "hits": {s: [h.when.isoformat(), h.unanswered] for s, h in self._hits.items()},
            "named": sorted(self._named),
            "detected": sorted(self._detected),
            **({"arms_later": True} if self._arms_later else {}),
            **({"handled": handled} if handled else {}),
            **(
                {
                    "locking": {
                        "since": self._locking.isoformat(),
                        "silent": self._locking_only,
                        "answer": self._answer_until.isoformat() if self._answer_until else None,
                    }
                }
                if self._locking
                else {}
            ),
        }

    @classmethod
    def from_dict(
        cls,
        config: EngineConfig,
        data: Mapping[str, Any],
        *,
        token_factory: Callable[[], str] = _new_token,
        partition: str = MAIN,
        test_mode_of: Callable[[datetime], bool] | None = None,
    ) -> Engine:
        """Restore the state; sensors that left the options are dropped.

        A newer version may have stored something this one does not know, like
        another kind of alarm. Only that is dropped then: a house that is not
        watched at all would be worse.
        """
        engine = cls(
            config, token_factory=token_factory, partition=partition, test_mode_of=test_mode_of
        )

        def incident_of(item: Mapping[str, Any]) -> Incident:
            return Incident.from_dict(item, partition)

        def read[T](build: Callable[[Any], T], value: Any, what: str) -> T | None:
            try:
                return build(value)
            except (KeyError, IndexError, TypeError, ValueError):
                engine.unread.append(what)
                return None

        def handled_of(item: Any) -> _Handled:
            return _Handled(datetime.fromisoformat(item[0]) if item[0] else None, item[1])

        known = set(config.sensors) | {config.lock}
        stored_mode = data.get("mode")
        status = read(Status, data.get("status"), f"status {data.get('status')}")
        mode = read(Mode, stored_mode, f"mode {stored_mode}") if stored_mode else None
        engine.forced = data.get("forced", False)
        engine.acknowledged = data.get("acknowledged", False)
        if lock := data.get("lock"):
            engine.lock = read(LockState, lock, f"lock state {lock}")
        if position := data.get("lock_position"):
            engine.lock_position = read(LockState, position, f"lock state {position}")
        elif engine.lock in (LockState.LOCKED, LockState.UNLOCKED):
            # Stored before the position was kept separately.
            engine.lock_position = engine.lock
        engine.anyone_home = data.get("anyone_home", False)
        engine.sensors = {
            s: state
            for s, v in data.get("sensors", {}).items()
            if s in known and (state := read(SensorState, v, f"sensor state {v}"))
        }
        engine._unconfirmed = set(engine.sensors)
        engine.bypassed = {s for s in data.get("bypassed", ()) if s in known}
        for item in data.get("incidents", ()):
            if incident := read(incident_of, item, "an active alarm"):
                engine.incidents[incident.id] = incident
        if last := data.get("last"):
            engine.last = read(incident_of, last, "the last alarm")
        for key, enabled in data.get("siren_enabled", {}).items():
            if switch := read(Mode, key, f"siren switch {key}"):
                engine.siren_enabled[switch] = enabled
        if until := data.get("test_mode_until"):
            engine.test_mode_until = read(datetime.fromisoformat, until, "the end of test mode")
        # Stored before test mode could stay on: on whenever it had an end.
        engine.test_mode_on = data.get("test_mode", engine.test_mode_until is not None)
        if (seconds := data.get("test_mode_duration")) is not None:
            engine._test_mode_duration = timedelta(seconds=seconds)
        if sensor := data.get("pending_sensor"):
            engine._pending = (sensor, *data.get("pending_more", ()))
        engine._pending_unlock = data.get("pending_unlock", False)
        if (sensor := data.get("again_by")) in known:
            engine._again_by = sensor
        engine._deadlines = {
            key: moment
            for key, when in data.get("deadlines", {}).items()
            if (not key.startswith(_FAULT) or key.removeprefix(_FAULT) in known)
            and (moment := read(datetime.fromisoformat, when, f"deadline {key}"))
        }
        engine._faults = {f for f in data.get("faults", ()) if f in known}
        engine.held = data.get("held", False)
        if window := data.get("home_window"):
            # Read again from the options at the start if it cannot be read.
            engine._window = read(_window_of, window, "the home window")
        counted = data.get("counted")
        # Stored before sensors had modes: nothing starts to count.
        engine._counted = engine._counting(engine.mode) if counted is None else set(counted)
        # Stored before this was kept: what is left out has been told.
        named = data.get("named", data.get("bypassed", ()))
        engine._named = {s for s in named if s in known}
        engine._hits = {
            s: hit
            for s, item in data.get("hits", {}).items()
            if s in known
            and (hit := read(lambda v: _Hit(datetime.fromisoformat(v[0]), v[1]), item, f"hit {s}"))
        }
        # Stored before this was kept: what is open detects.
        detected = data.get("detected", [s for s, v in engine.sensors.items() if v is SensorState.OPEN])
        engine._detected = {s for s in detected if s in known}
        engine._arms_later = data.get("arms_later", False)
        if (stored := data.get("locking")) and (
            locking := read(
                lambda v: (datetime.fromisoformat(v["since"]), v["silent"], _moment(v["answer"])),
                stored,
                "the lock",
            )
        ):
            engine._locking, engine._locking_only, engine._answer_until = locking
        engine._handled = {
            s: handled
            for s, item in data.get("handled", {}).items()
            if s in known and (handled := read(handled_of, item, f"acknowledged {s}"))
        }
        alarm = engine.active(Kind.INTRUSION)
        unclear = status is None or (stored_mode and mode is None)
        if alarm is not None and unclear:
            status, mode = Status.TRIGGERED, alarm.mode
        elif unclear or (status is Status.TRIGGERED and alarm is None):
            engine._start_over()
            return engine
        assert status is not None
        engine.status = status
        engine.mode = mode
        engine._interrupted = status is Status.ARMING
        return engine

    def _start_over(self) -> None:
        """Forget whether it was armed, so the lock and presence decide anew.

        Without a known position of the lock, the state it reports at the start
        counts as locking or unlocking.
        """
        self._disarm()
        self._stop_locking()
        self.lock = self.lock_position = None
