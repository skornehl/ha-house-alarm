"""Connects the state machine to Home Assistant.

Feeds it the states of the lock, the presence sources and the sensors, wakes
it up for its deadlines, keeps its state in a Store and hands its effects to
whoever listens (entities now; push, siren and hooks build on this).
"""
from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
import logging
import math
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigSubentry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback, valid_entity_id
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import (
    device_registry as dr,
    entity_registry as er,
    issue_registry as ir,
)
from homeassistant.helpers.event import (
    EventStateChangedData,
    async_track_entity_registry_updated_event,
    async_track_point_in_utc_time,
    async_track_state_change_event,
)
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .code import find_code
from .const import (
    ALL_PARTITIONS,
    CONF_CODE_HASH,
    CONF_HOME_SSIDS,
    CONF_LOCK,
    CONF_PERSONS,
    CONF_PRESENCE_SOURCES,
    CONF_SIREN,
    DOMAIN,
    LATER_KINDS,
    RECIPIENTS,
    ROLE_OPTIONS,
    SCRIPTS,
    SUBENTRY_PARTITION,
)
from .engine import (
    MAIN,
    AlarmRaised,
    Effect,
    Engine,
    EngineConfig,
    FaultReason,
    FaultReported,
    Incident,
    Kind,
    LockState,
    Mode,
    SensorUnconfirmed,
    Status,
)
from .helpers import (
    describe,
    engine_config,
    house_name,
    is_present,
    is_unloaded,
    kinds,
    lock_state,
    option,
    partition_configs,
    resolve,
    sensor_state,
)
from .house import House
from .missing import MissingEntities
from .mqtt_link import MqttLink, async_clear_mqtt
from .outputs import Outputs
from .push import Pusher
from .texts import render, text
from .users import Right, User, users

if TYPE_CHECKING:
    from . import HouseAlarmConfigEntry

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
ISSUE_TEST_MODE = "test_mode"
ISSUE_NO_PHONE = "no_phone"
ISSUE_DEFAULT_CODE = "default_code"
ISSUE_USER = "user_without_partition"
# Same issue, other text: test mode without an end.
ISSUE_TEST_MODE_PERMANENT = "test_mode_permanent"
# Wrong codes in a row before the code is locked, and for how long.
CODE_ATTEMPTS = 3
CODE_LOCK_TIME = timedelta(seconds=60)
# Every further lock doubles the time, up to this.
CODE_LOCK_MAX = timedelta(hours=1)
# A lock that ended this long ago starts again at CODE_LOCK_TIME.
CODE_LOCK_FORGET = timedelta(hours=24)


@dataclass(frozen=True, slots=True)
class AckSource:
    """Who acknowledges, while the acknowledgement is handled."""

    by: str | None
    user_id: str | None = None
    device_id: str | None = None


def _store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    # Private: the push button tokens are in it.
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}", private=True)


async def async_remove_store(hass: HomeAssistant, entry_id: str) -> None:
    """Delete the stored state of a removed entry, and its retained MQTT states."""
    store = _store(hass, entry_id)
    data = await store.async_load() or {}
    await async_clear_mqtt(hass, data.get("mqtt_topics", []))
    await store.async_remove()


def _minutes(time: timedelta) -> int:
    """Return whole minutes, rounded up."""
    return math.ceil(time.total_seconds() / 60)


def default_code_issue(partition: str) -> str:
    """Return the issue about the default code of a panel."""
    return ISSUE_DEFAULT_CODE if partition == MAIN else f"{ISSUE_DEFAULT_CODE}_{partition}"


def _copies(entry: HouseAlarmConfigEntry) -> dict[str, ConfigSubentry]:
    """Return copies of the sub-entries: Home Assistant changes them in place."""
    return {key: replace(subentry) for key, subentry in entry.subentries.items()}


class HouseAlarm:
    """The alarm system of one config entry."""

    def __init__(self, hass: HomeAssistant, entry: HouseAlarmConfigEntry) -> None:
        """Prepare; ``async_load`` and ``async_start`` do the work."""
        self.hass = hass
        self.entry = entry
        # What it runs with, to tell another title from other settings. The
        # further partitions stay known while one is deleted.
        self._settings = (entry.options, _copies(entry))
        self.subentries = {
            key: subentry
            for key, subentry in self._settings[1].items()
            if subentry.subentry_type == SUBENTRY_PARTITION
        }
        self.house = House(*self._configs())
        self._store = _store(hass, entry.entry_id)
        # About to be loaded again with other settings.
        self.replaced = False
        # Unloaded: what ends later, like the check of a code, changes nothing.
        self._closed = False
        # Last entity ID and name seen per stored reference, to name missing ones.
        self._known: dict[str, str] = {}
        self._names: dict[str, str] = {}
        # Entity ID -> stored reference, for the tracked sensors.
        self._sensors: dict[str, str] = {}
        self._lock: str | None = None
        self._presence: list[str] = []
        self._listeners: list[CALLBACK_TYPE] = []
        self._effect_listeners: list[Callable[[Effect], None]] = []
        # Effects that still have to be told, and who caused them.
        self._waiting: deque[tuple[list[Effect], AckSource | None]] = deque()
        self._telling = False
        self._unsubs: list[CALLBACK_TYPE] = []
        self._timer: CALLBACK_TYPE | None = None
        self.push = Pusher(self)
        # State topics of MQTT that hold a retained message of ours.
        self.mqtt_topics: list[str] = []
        self.mqtt = MqttLink(self)
        self.outputs = Outputs(self)
        self.missing = MissingEntities(self)
        # Set while an acknowledgement or disarming is told (for the push and the events).
        self.ack_source: AckSource | None = None
        # Partition -> key of the user whose code armed or disarmed it last, and
        # what the partitions were when that was noted.
        self._changed_by: dict[str, str] = {}
        self._modes = self._current_modes()
        # One code at a time, so the lock also counts for codes sent at once.
        self._code_check = asyncio.Lock()
        self._code_failures = 0
        # Locks in a row; reset by the code of a user without limits.
        self._code_locks = 0
        self._code_locked_until: datetime | None = None
        # Test mode and its end as the repair issue shows them; unset before the first check.
        self._test_mode_issue: tuple[bool, datetime | None] = (False, None)
        self._test_mode_issue_known = False
        # Faults already in the log, so each is logged once.
        self._logged_faults: frozenset[str] = frozenset()

    @property
    def engine(self) -> Engine:
        """Return the main partition."""
        return self.house.main

    @property
    def settings_changed(self) -> bool:
        """Return whether the entry has other settings than this runs with."""
        return self._settings != (self.entry.options, _copies(self.entry))

    def _configs(self) -> tuple[EngineConfig, dict[str, EngineConfig]]:
        main = engine_config(self.hass, self.entry.options)
        return main, partition_configs(self.hass, main, self.subentries)

    def partition_name(self, partition: str) -> str:
        """Return what the user calls a partition."""
        if partition != MAIN:
            return self.subentries[partition].title
        return house_name(self.hass, self.entry)

    def partition_values(self, partition: str) -> dict[str, Any]:
        """Return the fields of a partition for events: a fixed key and the name."""
        return {"partition_id": partition, "partition": self.partition_name(partition)}

    # Lifecycle

    async def async_load(self) -> None:
        """Restore the state from the Store."""
        data = await self._store.async_load() or {}
        self.house.load(data)
        self.engine.stored_at = dt_util.parse_datetime(data.get("last_heard", ""))
        unread = [*self.house.unread, *self.missing.load(data.get("missing", {}))]
        self._known = dict(data.get("known", {}))
        self._names = dict(data.get("names", {}))
        self.mqtt_topics = list(data.get("mqtt_topics", []))
        self.outputs.off_owed = data.get("siren_off") is True
        code = data.get("code", {})
        self._code_failures = code.get("failures", 0)
        self._code_locks = code.get("locks", 0)
        if locked_until := code.get("locked_until"):
            try:
                self._code_locked_until = datetime.fromisoformat(locked_until)
            except (TypeError, ValueError):
                unread.append("the code lock")
        if unread:
            _LOGGER.warning(
                "Part of the stored state was not read, a newer version may have written it: %s",
                ", ".join(unread),
            )
        self._changed_by = dict(data.get("changed_by", {}))
        self._modes = self._current_modes()
        self._logged_faults = self.house.faults
        # The duration and the home window may have changed in the options.
        self.house.apply_options(dt_util.utcnow())

    @callback
    def async_start(self) -> None:
        """Start following the entities once Home Assistant runs.

        Waiting for the start keeps half-loaded integrations (persons not yet
        restored, sensors not yet there) from flipping the alarm.
        """
        self.push.async_start()
        self.outputs.async_start()
        self._unsubs.append(async_at_started(self.hass, self._async_started))
        self._unsubs.append(
            self.hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, self._on_stop)
        )

    async def _async_started(self, _hass: HomeAssistant) -> None:
        registry = er.async_get(self.hass)
        options = self.entry.options
        missing: list[str] = []

        def track(stored: str) -> str | None:
            entity_id = resolve(registry, stored)
            if entity_id is None or (
                entity_id == stored and self.hass.states.get(entity_id) is None
            ):
                missing.append(stored)
                return None
            self._known[stored] = entity_id
            self._names[stored] = describe(self.hass, entity_id).name
            return entity_id

        self._lock = track(options[CONF_LOCK])
        self._presence = [
            entity_id
            for stored in [*option(options, CONF_PERSONS), *option(options, CONF_PRESENCE_SOURCES)]
            if (entity_id := track(stored))
        ]
        self._sensors = {
            entity_id: stored
            for settings in (options, *(subentry.data for subentry in self.subentries.values()))
            for key in ROLE_OPTIONS.values()
            for stored in settings.get(key, ())
            if (entity_id := track(stored))
        }
        # Not followed, but an alarm without them is not what was set up.
        others = [
            entity_id
            for key in (CONF_SIREN, *SCRIPTS.values())
            if (stored := options.get(key)) and (entity_id := track(stored))
        ]
        for stored in missing:
            self.house.set_missing(stored, dt_util.utcnow())
        self._logged_faults = self.house.faults
        self._follow_missing(missing)

        # Entities without a registry entry have their device class only now.
        self.house.update_config(*self._configs())
        now = dt_util.utcnow()
        effects = self.house.apply_sensor_modes(now)
        locked = lock_state(self.hass.states.get(self._lock)) if self._lock else None
        anyone_home = self._anyone_home()
        # What changed while Home Assistant was down came in an unknown order.
        # Unlocking and coming home go before the sensors, locking and leaving
        # after them: a sensor change counts with the less watchful of both.
        if locked is not None and locked is not LockState.LOCKED:
            effects += self.house.set_lock(locked, now)
        if anyone_home:
            effects += self.house.set_presence(True, now)
        for entity_id, stored in self._sensors.items():
            if (state := self.hass.states.get(entity_id)) is not None:
                effects += self.house.set_sensor(
                    stored, sensor_state(state), now, unloaded=True
                )
        effects += self.house.set_presence(anyone_home, now)
        if locked is LockState.LOCKED:
            effects += self.house.set_lock(locked, now)
        # Deadlines that passed while Home Assistant was down.
        effects += self.house.started(now)
        self.outputs.async_resume()

        tracked = [*self._sensors, *self._presence]
        if self._lock is not None:
            tracked.append(self._lock)
        self._unsubs.append(
            async_track_state_change_event(self.hass, tracked, self._on_state_change)
        )
        self._unsubs.append(
            async_track_entity_registry_updated_event(
                self.hass, [*tracked, *others], self._on_registry_update
            )
        )
        self._handle(effects)
        self.missing.async_update(missing, now)
        self._update_no_phone_issue()
        # A phone that is deleted or comes back: at once, not at the next start.
        self._unsubs.append(
            self.hass.bus.async_listen(dr.EVENT_DEVICE_REGISTRY_UPDATED, self._on_device_change)
        )
        self._update_user_issue()
        self.mqtt.async_start()

    @callback
    def async_end_deleted(self) -> None:
        """End the alarms of partitions that were deleted, before the reload.

        This still knows their phones and names; afterwards nobody does.
        """
        for partition in [key for key in self.subentries if key not in self.entry.subentries]:
            self._handle(self.house.remove(partition, dt_util.utcnow()))
            ir.async_delete_issue(self.hass, DOMAIN, default_code_issue(partition))

    @callback
    def async_stop(self) -> None:
        """Stop following the entities."""
        while self._unsubs:
            self._unsubs.pop()()
        if self._timer is not None:
            self._timer()
            self._timer = None
        self.push.async_stop()
        self.outputs.async_stop()
        self.mqtt.async_stop()
        self.missing.async_stop()
        # Nothing runs in test mode any more; shown again after a reload.
        ir.async_delete_issue(self.hass, DOMAIN, ISSUE_TEST_MODE)
        self._test_mode_issue_known = False

    @callback
    def async_save_soon(self) -> None:
        """Write the state in a moment."""
        if not self._closed:
            self._store.async_delay_save(self._data, 1)

    async def async_save_now(self) -> None:
        """Write the state at once (unload); from now on the next instance has it."""
        self._closed = True
        await self._store.async_save(self._data())

    # Listeners

    @callback
    def async_add_listener(self, listener: CALLBACK_TYPE) -> CALLBACK_TYPE:
        """Call ``listener`` after every change of the state."""
        self._listeners.append(listener)
        return lambda: self._listeners.remove(listener)

    @callback
    def async_add_effect_listener(
        self, listener: Callable[[Effect], None]
    ) -> CALLBACK_TYPE:
        """Call ``listener`` with every effect of the state machine."""
        self._effect_listeners.append(listener)
        return lambda: self._effect_listeners.remove(listener)

    # Actions

    @callback
    def arm(self, mode: Mode, partition: str = MAIN, user: User | None = None) -> None:
        """Arm in a fixed mode."""
        self._handle(self.house.arm(mode, dt_util.utcnow(), partition), user)

    @callback
    def disarm(self, partition: str = MAIN, user: User | None = None) -> None:
        """Disarm."""
        self._handle(
            self.house.disarm(dt_util.utcnow(), partition),
            user,
            AckSource(user.name if user else None),
        )

    @callback
    def trigger(self, partition: str = MAIN) -> None:
        """Raise an intrusion alarm by hand."""
        self._handle(self.house.trigger(dt_util.utcnow(), partition))

    @callback
    def acknowledge(
        self,
        incident_id: str | None,
        by: str | None,
        *,
        user_id: str | None = None,
        device_id: str | None = None,
        partitions: Iterable[str] | None = None,
    ) -> None:
        """Acknowledge one alarm or all (of some partitions): siren off, push away, still armed."""
        now = dt_util.utcnow()
        self._handle(
            [
                effect
                for partition in ([None] if partitions is None else partitions)
                for effect in self.house.acknowledge(incident_id, by, now, partition)
            ],
            source=AckSource(by, user_id, device_id),
        )

    @callback
    def lock_failed(self, since: datetime) -> None:
        """Locking the door did not work."""
        self._handle(self.house.lock_failed(since, dt_util.utcnow()))

    @callback
    def test_alarm(
        self, kind: Kind, mode: Mode | None, siren: bool, partition: str = MAIN
    ) -> None:
        """Raise a test alarm: push, siren (if asked for) and hook only."""
        self._handle(self.house.test_alarm(kind, mode, siren, dt_util.utcnow(), partition))

    @property
    def code_required(self) -> bool:
        """Return whether a code is needed, also when nobody has one that works now."""
        return bool(users(self.entry)) or bool(self.entry.options.get(CONF_CODE_HASH))

    def changed_by(self, partition: str) -> str | None:
        """Return the name of the user who armed or disarmed a partition last."""
        key = self._changed_by.get(partition)
        return next((user.name for user in users(self.entry) if user.key == key), None)

    async def async_check_code(
        self, code: str | None, right: Right, partitions: Collection[str]
    ) -> User | None:
        """Return whose code it is, or None if none is needed.

        Raises unless the user may do it in one of the partitions. After three
        wrong codes every code is locked for a minute and the intrusion
        recipients get one push. Every further lock in a row doubles the time,
        up to an hour.

        Only the code of a user without limits starts again at zero: somebody
        with another one could enter it in between and guess without end.
        """
        async with self._code_check:
            if not self.code_required:
                return None
            now = dt_util.utcnow()
            if (locked_until := self._code_locked_until) is not None and now < locked_until:
                raise ServiceValidationError(
                    translation_domain=DOMAIN,
                    translation_key="code_locked",
                    translation_placeholders={"minutes": str(_minutes(locked_until - now))},
                )
            if not code:
                raise ServiceValidationError(
                    translation_domain=DOMAIN, translation_key="code_required"
                )
            hashes = [user.code_hash for user in users(self.entry) if user.enabled]
            found = await self.hass.async_add_executor_job(find_code, code, hashes)
            # Looked up again: the user may have been deleted in the meantime.
            user = next(
                (u for u in users(self.entry) if u.enabled and u.code_hash == found), None
            )
            if user is None:
                self._count_wrong_code(now)
                raise ServiceValidationError(
                    translation_domain=DOMAIN, translation_key="invalid_code"
                )
            if self._closed:
                # Reloaded in the meantime: say so, or it would look disarmed.
                raise ServiceValidationError(
                    translation_domain=DOMAIN, translation_key="not_loaded"
                )
            if user.unlimited and (self._code_failures or self._code_locks):
                self._code_failures = 0
                self._code_locks = 0
                self._code_locked_until = None
                self.async_save_soon()
        if not any(user.may(right, partition) for partition in partitions):
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="not_allowed")
        return user

    def _count_wrong_code(self, now: datetime) -> None:
        self._code_failures += 1
        if self._code_failures >= CODE_ATTEMPTS:
            locked_until = self._code_locked_until
            if locked_until is None or now - locked_until > CODE_LOCK_FORGET:
                self._code_locks = 0
            self._code_failures = 0
            self._code_locks += 1
            lock_time = min(CODE_LOCK_TIME * 2 ** (self._code_locks - 1), CODE_LOCK_MAX)
            self._code_locked_until = now + lock_time
            self.push.send_code_locked(_minutes(lock_time))
        self.async_save_soon()

    @callback
    def set_siren_enabled(self, mode: Mode, enabled: bool, partition: str = MAIN) -> None:
        """Switch the intrusion siren of a mode."""
        self.house.partitions[partition].set_siren_enabled(mode, enabled)
        self._handle([])

    @callback
    def set_test_mode(self, enabled: bool) -> None:
        """Switch test mode."""
        self._handle(self.house.set_test_mode(enabled, dt_util.utcnow()))

    # Views

    def entity_id(self, stored: str) -> str:
        """Return the entity ID of a stored reference (or the reference)."""
        return resolve(er.async_get(self.hass), stored) or self._known.get(stored, stored)

    def name(self, stored: str) -> str:
        """Return what people call an entity, also when it is gone."""
        if stored in self.missing and stored in self._names:
            return self._names[stored]
        return describe(self.hass, self.entity_id(stored)).name

    def event_values(self, effect: AlarmRaised) -> dict[str, Any]:
        """Return what events and hook scripts know about an alarm.

        IDs, the sensor that raised it (or started it again), all sensors and
        the people.
        """
        incident = effect.incident
        sensor = effect.repeated_by or next(iter(incident.sensors), None)
        entity_id = self.entity_id(sensor) if sensor else None
        place = describe(self.hass, entity_id) if entity_id else None
        return {
            "incident": incident.id,
            "kind": incident.kind.value,
            "mode": incident.mode.value if incident.mode else None,
            "test": incident.test,
            "manual": incident.manual,
            "repeated": effect.repeated_by is not None,
            "entity_id": entity_id,
            "sensor": place.name if place else None,
            "room": place.room if place else None,
            "sensors": [self.entity_id(stored) for stored in incident.sensors],
            "unavailable": [self.entity_id(stored) for stored in incident.unanswered],
            "people": self.people_home(),
            "started": incident.started.isoformat(),
            **self.partition_values(incident.partition),
        }

    def incident_values(self, incident: Incident) -> dict[str, Any]:
        """Return what is known about an alarm as words, for texts."""
        entity_ids = [self.entity_id(stored) for stored in incident.sensors]
        places = [describe(self.hass, entity_id) for entity_id in entity_ids]
        people = self.people_home()
        rooms = list(dict.fromkeys(place.room for place in places if place.room))
        return {
            "room": ", ".join(rooms) or text(self.hass, "unknown_room"),
            "sensor": ", ".join(place.name for place in places) or text(self.hass, "manual"),
            # Of the last start: in the evening, the morning would be wrong.
            "time": dt_util.as_local(incident.sounded or incident.started).strftime("%H:%M"),
            "people": ", ".join(people) or text(self.hass, "nobody"),
            "partition": self.partition_name(incident.partition),
        }

    def unconfirmed_values(self, effect: SensorUnconfirmed) -> dict[str, Any]:
        """Return what is known about a sensor that detected alone."""
        entity_id = self.entity_id(effect.sensor)
        place = describe(self.hass, entity_id)
        return {
            "entity_id": entity_id,
            "sensor": place.name,
            "room": place.room,
            "mode": effect.mode.value if effect.mode else None,
            "reason": "unavailable" if effect.unanswered else "open",
            **self.partition_values(effect.partition),
        }

    def people_home(self) -> list[str]:
        """Return the names of the presence sources that say "at home"."""
        ssids = option(self.entry.options, CONF_HOME_SSIDS)
        return [
            state.name
            for entity_id in self._presence
            if is_present(state := self.hass.states.get(entity_id), ssids) and state
        ]

    # Internals

    @callback
    def _on_stop(self, _event: Event[Any]) -> None:
        """Store when Home Assistant stops, to know how long it was off."""
        self.async_save_soon()

    def _anyone_home(self) -> bool:
        ssids = option(self.entry.options, CONF_HOME_SSIDS)
        return any(
            is_present(self.hass.states.get(entity_id), ssids)
            for entity_id in self._presence
        )

    @callback
    def _on_state_change(self, event: Event[EventStateChangedData]) -> None:
        entity_id = event.data["entity_id"]
        new_state = event.data["new_state"]
        now = dt_util.utcnow()
        effects: list[Effect] = []
        if entity_id == self._lock and (locked := lock_state(new_state)) is not None:
            old = event.data["old_state"]
            if locked is LockState.UNLOCKED and old is not None and old.state == "locking":
                # It gave up, so the next "locked" is somebody's.
                self.house.lock_stopped()
            effects += self.house.set_lock(locked, now)
        if entity_id in self._presence:
            effects += self.house.set_presence(self._anyone_home(), now)
        if (stored := self._sensors.get(entity_id)) is not None:
            effects += self.house.set_sensor(
                stored, sensor_state(new_state), now, unloaded=is_unloaded(new_state)
            )
        self._handle(effects)

    @callback
    def _follow_missing(self, missing: list[str]) -> None:
        """Start over when a missing entity comes back."""

        @callback
        def reload_if_back(_event: Event[Any]) -> None:
            registry = er.async_get(self.hass)
            if any(
                self.hass.states.get(stored) if valid_entity_id(stored) else resolve(registry, stored)
                for stored in missing
            ):
                self.hass.config_entries.async_schedule_reload(self.entry.entry_id)

        if late := [stored for stored in missing if valid_entity_id(stored)]:
            self._unsubs.append(
                async_track_state_change_event(self.hass, late, reload_if_back)
            )
        if len(late) < len(missing):
            self._unsubs.append(
                self.hass.bus.async_listen(er.EVENT_ENTITY_REGISTRY_UPDATED, reload_if_back)
            )

    @callback
    def _on_registry_update(self, event: Event[er.EventEntityRegistryUpdatedData]) -> None:
        # A renamed or removed entity: start over with the new entity IDs.
        data = event.data
        if data["action"] == "remove" or (
            data["action"] == "update" and "entity_id" in data["changes"]
        ):
            self.hass.config_entries.async_schedule_reload(self.entry.entry_id)

    @callback
    def _on_timer(self, now: datetime) -> None:
        self._timer = None
        self._handle(self.house.tick(now))

    def _current_modes(self) -> dict[str, Mode | None]:
        """Return the mode of every partition, None while it is disarmed."""
        return {
            key: None if engine.status is Status.DISARMED else engine.mode
            for key, engine in self.house.partitions.items()
        }

    def _note_changed_by(self, user: User | None) -> None:
        """Keep who changed a partition; the door and presence are nobody."""
        before, self._modes = self._modes, self._current_modes()
        for partition, mode in self._modes.items():
            if mode is before.get(partition):
                continue
            if user is None:
                self._changed_by.pop(partition, None)
            else:
                self._changed_by[partition] = user.key

    @callback
    def _handle(
        self,
        effects: list[Effect],
        user: User | None = None,
        source: AckSource | None = None,
    ) -> None:
        """Keep the new state, show it, then tell what happened.

        An automation can react to that at once, in the middle of the telling,
        and disarm. What follows from it waits its turn: otherwise the siren
        would start for an alarm that is already over.
        """
        if self._closed:
            return
        self._note_changed_by(user)
        self.async_save_soon()
        self._follow_deadline()
        self._waiting.append((effects, source))
        if self._telling:
            return
        self._telling = True
        try:
            while self._waiting:
                self._tell(*self._waiting.popleft())
        finally:
            self._telling = False

    def _tell(self, effects: list[Effect], source: AckSource | None) -> None:
        """Update the entities, then send events and pushes and start siren and scripts.

        In this order: a script or automation that starts with an alarm looks at
        the entities at once, and would see no alarm yet.
        """
        for listener in list(self._listeners):
            self._guarded(listener)
        self._guarded(self.mqtt.async_update)
        self.ack_source = source
        for effect in effects:
            _LOGGER.debug("Effect: %s", effect)
            for effect_listener in list(self._effect_listeners):
                self._guarded(effect_listener, effect)
        self._guarded(self.push.tell_arming)
        self.ack_source = None
        self._log_faults(effects)
        self._update_test_mode_issue()

    @staticmethod
    def _guarded[*Args](call: Callable[[*Args], None], *args: *Args) -> None:
        """One thing that fails must not keep the rest of an alarm from working."""
        try:
            call(*args)
        except Exception:
            _LOGGER.exception("Part of House Alarm failed, the rest goes on")

    def _follow_deadline(self) -> None:
        if self._timer is not None:
            self._timer()
            self._timer = None
        if (deadline := self.house.next_deadline()) is not None:
            self._timer = async_track_point_in_utc_time(self.hass, self._on_timer, deadline)

    def _log_faults(self, effects: list[Effect]) -> None:
        """Log a lock or sensor once when it fails and once when it is back."""
        jammed = {
            e.entity
            for e in effects
            if isinstance(e, FaultReported) and e.reason is FaultReason.JAMMED
        }
        faults = self.house.faults
        for stored in sorted(faults - self._logged_faults):
            _LOGGER.warning(
                "%s is %s",
                self.entity_id(stored),
                "jammed" if stored in jammed else "unavailable",
            )
        for stored in sorted(self._logged_faults - faults):
            _LOGGER.info("%s is back", self.entity_id(stored))
        self._logged_faults = faults

    def _data(self) -> dict[str, Any]:
        heard = self.engine.last_heard(dt_util.utcnow())
        return {
            **self.house.as_dict(),
            "known": self._known,
            "names": self._names,
            "missing": self.missing.as_dict(),
            "code": {
                "failures": self._code_failures,
                "locks": self._code_locks,
                "locked_until": (
                    self._code_locked_until.isoformat() if self._code_locked_until else None
                ),
            },
            # What Home Assistant is off counts for acknowledged sensors.
            **({"last_heard": heard.isoformat()} if heard else {}),
            # Keys, not names.
            **({"changed_by": self._changed_by} if self._changed_by else {}),
            **({"mqtt_topics": self.mqtt_topics} if self.mqtt_topics else {}),
            # Turned off, but the siren has not said "off" yet.
            **({"siren_off": True} if self.outputs.off_owed else {}),
        }

    def _update_test_mode_issue(self) -> None:
        on = self.house.test_mode(dt_util.utcnow())
        until = self.engine.test_mode_until if on else None
        if self._test_mode_issue_known and (on, until) == self._test_mode_issue:
            return
        self._test_mode_issue_known = True
        self._test_mode_issue = (on, until)
        if not on:
            ir.async_delete_issue(self.hass, DOMAIN, ISSUE_TEST_MODE)
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            ISSUE_TEST_MODE,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_TEST_MODE if until else ISSUE_TEST_MODE_PERMANENT,
            translation_placeholders=(
                {"ends": dt_util.as_local(until).strftime("%H:%M")} if until else None
            ),
        )

    def _update_user_issue(self) -> None:
        """Tell when a code opens nothing any more, because its partitions were deleted."""
        existing = {ALL_PARTITIONS, *self.house.partitions}
        if all(
            not user.enabled or not user.partitions.isdisjoint(existing)
            for user in users(self.entry)
        ):
            ir.async_delete_issue(self.hass, DOMAIN, ISSUE_USER)
            return
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            ISSUE_USER,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_USER,
        )

    @callback
    def _on_device_change(self, _event: Event[Any]) -> None:
        self._update_no_phone_issue()

    def _update_no_phone_issue(self) -> None:
        """Tell when an alarm would reach nobody.

        For the kinds that came later and for further partitions. The others
        without phones reach nobody on purpose, but phones that were picked
        and are all gone do not.
        """
        options = self.entry.options
        unheard = [
            kind
            for kind in kinds(options)
            if (kind in LATER_KINDS or option(options, RECIPIENTS[kind]))
            and not self.push.recipients(kind)
        ]
        names = ", ".join(
            [text(self.hass, f"kind_{kind.value}") for kind in unheard]
            + [
                render(text(self.hass, "kind_partition"), partition=subentry.title)
                for key, subentry in self.subentries.items()
                if not self.push.recipients(Kind.INTRUSION, key)
            ]
        )
        if not names:
            ir.async_delete_issue(self.hass, DOMAIN, ISSUE_NO_PHONE)
            return
        _LOGGER.warning("No phone gets these alarms: %s", names)
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            ISSUE_NO_PHONE,
            is_fixable=False,
            severity=ir.IssueSeverity.ERROR,
            translation_key=ISSUE_NO_PHONE,
            translation_placeholders={"kinds": names},
        )
