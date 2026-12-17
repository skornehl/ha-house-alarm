"""The whole house: the main partition and the ones next to it.

Plain Python without Home Assistant imports, like the state machine. Every
partition is an ``Engine`` with its own doors, windows and motion sensors. What
exists once in a house is decided here: the lock and presence, water, smoke
and the other hazards (in the main partition), test mode, and whether an alarm
anywhere still needs the siren.

A partition either follows the main one, so it gets the lock, presence, the
home window and the arming and disarming by hand as well, or it is only armed
by hand. With ``strict_unlock`` the main partition alone deals with the door;
else every follower would raise an alarm of its own for it.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import replace
from datetime import datetime
from typing import Any

from .engine import (
    MAIN,
    ROLE_KIND,
    STORAGE_FORMAT,
    AlarmAcknowledged,
    AlarmEnded,
    Effect,
    Engine,
    EngineConfig,
    Incident,
    Kind,
    LockState,
    Mode,
    PartitionsOff,
    SensorState,
    Status,
    _new_token,
)


class House:
    """The partitions of one house."""

    def __init__(
        self,
        config: EngineConfig,
        partitions: Mapping[str, EngineConfig] | None = None,
        *,
        token_factory: Callable[[], str] = _new_token,
    ) -> None:
        """Start with everything disarmed."""
        self._new_token = token_factory
        # What of the stored state could not be read, for the log.
        self.unread: list[str] = []
        self.main = Engine(config, token_factory=token_factory)
        self.partitions: dict[str, Engine] = {MAIN: self.main} | {
            key: Engine(
                other, token_factory=token_factory, partition=key, test_mode_of=self.test_mode
            )
            for key, other in (partitions or {}).items()
        }
        # Whether the house was armed away after the last step.
        self._away = False
        # Followers that do not know the lock yet, because they are new or were
        # armed by hand so far; they take it over once the sensors are known.
        self._adopting: set[str] = set()

    # Views

    @property
    def incidents(self) -> dict[str, Incident]:
        """Return the active alarms of the whole house."""
        return {
            key: incident
            for engine in self.partitions.values()
            for key, incident in engine.incidents.items()
        }

    @property
    def faults(self) -> frozenset[str]:
        """Return the entities with a reported fault."""
        return frozenset().union(*(engine.faults for engine in self.partitions.values()))

    def test_mode(self, now: datetime) -> bool:
        """Return whether test mode is on."""
        return self.main.test_mode(now)

    def partition_of(self, sensor: str) -> Engine | None:
        """Return the partition a sensor belongs to."""
        return next(
            (engine for engine in self.partitions.values() if sensor in engine.config.sensors),
            None,
        )

    def kind_of(self, entity: str) -> Kind:
        """Return the kind of alarm an entity belongs to; break-ins for the lock."""
        engine = self.partition_of(entity)
        return ROLE_KIND[engine.config.sensors[entity]] if engine else Kind.INTRUSION

    def incident_for_token(self, token: str) -> Incident | None:
        """Return the active alarm a push button belongs to."""
        found = (engine.incident_for_token(token) for engine in self.partitions.values())
        return next((incident for incident in found if incident is not None), None)

    def next_deadline(self) -> datetime | None:
        """Return when ``tick`` has to run next."""
        deadlines = (engine.next_deadline() for engine in self.partitions.values())
        return min((deadline for deadline in deadlines if deadline is not None), default=None)

    # Inputs

    def set_lock(self, state: LockState, now: datetime) -> list[Effect]:
        """Handle a new lock state; a lock that fails is told once."""
        silent = state is LockState.LOCKED and self.main.locks_silently(now)
        effects = self.main.set_lock(state, now)
        if silent:
            # Locked by House Alarm: that arms no follower either.
            for key, follower in self._followers():
                if key not in self._adopting:
                    follower.lock = follower.lock_position = state
        return self._finish(effects, now)

    def lock_stopped(self) -> None:
        """The lock went from "locking" back to "unlocked"."""
        self.main.lock_stopped()

    def lock_failed(self, since: datetime, now: datetime) -> list[Effect]:
        """The action to lock the door failed."""
        return self._finish(self.main.lock_failed(since, now), now)

    def set_presence(self, anyone_home: bool, now: datetime) -> list[Effect]:
        """Handle a change of "anyone at home"."""
        return self._finish(
            self._each(lambda engine: engine.set_presence(anyone_home, now)), now
        )

    def set_sensor(
        self, sensor: str, state: SensorState, now: datetime, *, unloaded: bool = False
    ) -> list[Effect]:
        """Handle a new sensor state."""
        return self._finish(
            self._each(lambda engine: engine.set_sensor(sensor, state, now, unloaded=unloaded)),
            now,
        )

    def arm(self, mode: Mode, now: datetime, partition: str = MAIN) -> list[Effect]:
        """Arm by hand; the main partition takes its followers with it."""
        engine = self.partitions[partition]
        effects = self._tag(partition, engine.arm(mode, now))
        if engine is self.main and (engine.armed or engine.status is Status.ARMING):
            for key, follower in self._followers():
                effects += self._tag(key, follower.arm(mode, now))
        return self._finish(effects, now)

    def disarm(self, now: datetime, partition: str = MAIN) -> list[Effect]:
        """Disarm by hand; the main partition takes its followers with it."""
        effects = self._tag(partition, self.partitions[partition].disarm(now))
        if partition == MAIN:
            for key, follower in self._followers():
                effects += self._tag(key, follower.disarm(now))
        return self._finish(effects, now)

    def trigger(self, now: datetime, partition: str = MAIN) -> list[Effect]:
        """Raise an intrusion alarm by hand."""
        return self._finish(self._tag(partition, self.partitions[partition].trigger(now)), now)

    def test_alarm(
        self, kind: Kind, mode: Mode | None, siren: bool, now: datetime, partition: str = MAIN
    ) -> list[Effect]:
        """Raise a test alarm."""
        engine = self.partitions[partition]
        return self._finish(self._tag(partition, engine.test_alarm(kind, mode, siren, now)), now)

    def acknowledge(
        self, incident_id: str | None, by: str | None, now: datetime, partition: str | None = None
    ) -> list[Effect]:
        """Acknowledge one alarm, all of a partition, or all of the house."""
        effects: list[Effect] = []
        for key, engine in self.partitions.items():
            if partition in (None, key):
                effects += self._tag(key, engine.acknowledge(incident_id, by, now))
        return self._finish(effects, now)

    def tick(self, now: datetime) -> list[Effect]:
        """Run every deadline that is due."""
        return self._finish(self._each(lambda engine: engine.tick(now)), now)

    def started(self, now: datetime) -> list[Effect]:
        """Finish a start: the sensors are known, so a new partition can arm."""
        self._adopting.clear()
        effects = self.tick(now)
        self.main.starting = False
        return effects

    def remove(self, partition: str, now: datetime) -> list[Effect]:
        """End everything in a partition that is being deleted."""
        engine = self.partitions[partition]
        effects = engine.disarm(now) + engine.acknowledge(None, None, now)
        return self._finish(self._tag(partition, effects), now)

    def set_test_mode(self, enabled: bool, now: datetime) -> list[Effect]:
        """Switch test mode of the house; its alarms end with it, in every partition."""
        effects = self.main.set_test_mode(enabled, now)
        return self._finish(
            effects + self._each(lambda engine: engine.end_test_alarms(now)), now
        )

    # After a start

    def update_config(
        self, config: EngineConfig, partitions: Mapping[str, EngineConfig] | None = None
    ) -> None:
        """Take over what is only known once Home Assistant has started."""
        for key, other in {MAIN: config, **(partitions or {})}.items():
            self.partitions[key].update_config(other)

    def apply_options(self, now: datetime) -> None:
        """Follow a changed test mode duration and home window."""
        self.main.apply_test_mode_duration(now)
        for engine in self.partitions.values():
            engine.apply_home_window(now)

    def apply_sensor_modes(self, now: datetime) -> list[Effect]:
        """Treat sensors that count since a change of the options."""
        return self._finish(self._each(lambda engine: engine.apply_sensor_modes(now)), now)

    def set_missing(self, entity: str, now: datetime) -> bool:
        """The lock or a sensor no longer exists; return whether it is one."""
        engine = self.main if entity == self.main.config.lock else self.partition_of(entity)
        if engine is None:
            return False
        engine.set_missing(entity, now)
        return True

    # Internals

    def _followers(self) -> Iterator[tuple[str, Engine]]:
        return (
            (key, engine) for key, engine in self.partitions.items() if engine.config.follows
        )

    @staticmethod
    def _tag(partition: str, effects: list[Effect]) -> list[Effect]:
        if partition == MAIN:
            return effects
        return [replace(effect, partition=partition) for effect in effects]

    def _each(self, action: Callable[[Engine], list[Effect]]) -> list[Effect]:
        return [
            effect
            for key, engine in self.partitions.items()
            for effect in self._tag(key, action(engine))
        ]

    def _finish(self, effects: list[Effect], now: datetime) -> list[Effect]:
        """Pass the lock on to the followers, and settle what is shared."""
        for key, follower in self._followers():
            if key not in self._adopting:
                effects = effects + self._tag(key, self._pass_lock_on(follower, now))
        return self._settle_siren(effects + self._partitions_off())

    @property
    def _is_away(self) -> bool:
        mode = self.main.mode
        return (
            mode is not None
            and mode.base is Mode.AWAY
            and self.main.status is not Status.DISARMED
        )

    def _partitions_off(self) -> list[Effect]:
        """Tell which partitions are off when the house starts to be armed away.

        Only those armed by hand, the others follow. Not when one is disarmed
        later: whoever does that knows.
        """
        was_away, self._away = self._away, self._is_away
        if was_away or not self._away:
            return []
        off = tuple(
            key
            for key, engine in self.partitions.items()
            if key != MAIN and not engine.config.follows and engine.status is Status.DISARMED
        )
        return [PartitionsOff(off)] if off else []

    def _settle_siren(self, effects: list[Effect]) -> list[Effect]:
        """Turn the siren off once, and only if no partition needs it any more."""
        # A partition only knows its own alarms.
        sounding = {
            key
            for key, engine in self.partitions.items()
            if any(incident.siren for incident in engine.incidents.values())
        }
        result: list[Effect] = []
        done = False
        for effect in reversed(effects):
            if isinstance(effect, AlarmAcknowledged | AlarmEnded) and effect.siren_off:
                if done or sounding - {effect.partition}:
                    effect = replace(effect, siren_off=False)
                done = True
            result.append(effect)
        return result[::-1]

    def _pass_lock_on(self, follower: Engine, now: datetime) -> list[Effect]:
        """Lock or unlock a follower like the door of the main partition.

        Read from the states instead of the event, so it also holds after a
        restart. An unlocked door that does not count yet (``strict_unlock``
        with nobody at home) counts once someone is, or once the main partition
        was disarmed. Until then the main partition alone deals with the door.
        """
        main = self.main
        position = main.lock_position
        if position is None or position is follower.lock_position:
            return []
        if (
            position is LockState.UNLOCKED
            and main.config.strict_unlock
            and not main.anyone_home
            and main.status is not Status.DISARMED
        ):
            return []
        if follower.lock_position is None and main.status is Status.DISARMED and not main.held:
            # New, and the main partition was disarmed by hand behind the
            # locked door: nothing to arm.
            follower.lock = follower.lock_position = position
            return []
        return follower.set_lock(position, now)

    # Storage

    def as_dict(self) -> dict[str, Any]:
        """Return the state for storage; like before without further partitions."""
        data: dict[str, Any] = {"engine": self.main.as_dict()}
        if others := {
            key: engine.as_dict() for key, engine in self.partitions.items() if key != MAIN
        }:
            data["partitions"] = others
        return data

    def load(self, data: Mapping[str, Any]) -> None:
        """Restore what is stored; a partition without a known state starts disarmed."""
        stored = {MAIN: data.get("engine"), **data.get("partitions", {})}
        for key, engine in self.partitions.items():
            state = stored.get(key)
            if state and state.get("format") == STORAGE_FORMAT:
                engine = Engine.from_dict(
                    engine.config,
                    state,
                    token_factory=self._new_token,
                    partition=key,
                    test_mode_of=None if key == MAIN else self.test_mode,
                )
                self.unread += engine.unread
            elif key != MAIN:
                engine.anyone_home = self.main.anyone_home
            if engine.config.follows:
                if engine.lock_position is None:
                    self._adopting.add(key)
            elif key != MAIN and engine.lock_position is not None:
                engine.leave_lock()
            self.partitions[key] = engine
            if key == MAIN:
                self.main = engine
        # Told before the restart.
        self._away = self._is_away
        # Nothing locks the door before ``started``.
        self.main.starting = True
