"""Connects the state machine to Home Assistant.

Feeds it the states of the lock, the presence sources and the sensors, wakes
it up for its deadlines, keeps its state in a Store and hands its effects to
whoever listens (entities now; push, siren and hooks build on this).
"""
from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er, issue_registry as ir
from homeassistant.helpers.event import (
    EventStateChangedData,
    async_track_entity_registry_updated_event,
    async_track_point_in_utc_time,
    async_track_state_change_event,
)
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import (
    CONF_HOME_SSIDS,
    CONF_LOCK,
    CONF_PERSONS,
    CONF_PRESENCE_SOURCES,
    DOMAIN,
    ROLE_OPTIONS,
)
from .engine import STORAGE_FORMAT, Effect, Engine, Mode
from .helpers import (
    engine_config,
    is_present,
    lock_state,
    option,
    resolve,
    sensor_state,
)

if TYPE_CHECKING:
    from . import HouseAlarmConfigEntry

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
ISSUE_MISSING = "missing_entities"


def _store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    # Private: the push button tokens are in it.
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}", private=True)


async def async_remove_store(hass: HomeAssistant, entry_id: str) -> None:
    """Delete the stored state of a removed entry."""
    await _store(hass, entry_id).async_remove()


class HouseAlarm:
    """The alarm system of one config entry."""

    def __init__(self, hass: HomeAssistant, entry: HouseAlarmConfigEntry) -> None:
        """Prepare; ``async_load`` and ``async_start`` do the work."""
        self.hass = hass
        self.entry = entry
        self.engine = Engine(engine_config(hass, entry.options))
        self._store = _store(hass, entry.entry_id)
        # Last entity ID seen per stored reference, to name missing ones.
        self._known: dict[str, str] = {}
        # Entity ID -> stored reference, for the tracked sensors.
        self._sensors: dict[str, str] = {}
        self._lock: str | None = None
        self._presence: list[str] = []
        self._listeners: list[CALLBACK_TYPE] = []
        self._effect_listeners: list[Callable[[Effect], None]] = []
        self._unsubs: list[CALLBACK_TYPE] = []
        self._timer: CALLBACK_TYPE | None = None

    # Lifecycle

    async def async_load(self) -> None:
        """Restore the state from the Store."""
        data = await self._store.async_load() or {}
        engine = data.get("engine")
        if engine and engine.get("format") == STORAGE_FORMAT:
            self.engine = Engine.from_dict(self.engine.config, engine)
        self._known = dict(data.get("known", {}))

    @callback
    def async_start(self) -> None:
        """Start following the entities once Home Assistant runs.

        Waiting for the start keeps half-loaded integrations (persons not yet
        restored, sensors not yet there) from flipping the alarm.
        """
        self._unsubs.append(async_at_started(self.hass, self._async_started))

    async def _async_started(self, _hass: HomeAssistant) -> None:
        registry = er.async_get(self.hass)
        options = self.entry.options
        missing: list[str] = []

        def track(stored: str) -> str | None:
            entity_id = resolve(registry, stored)
            if entity_id is None or (
                entity_id == stored and self.hass.states.get(entity_id) is None
            ):
                missing.append(self._known.get(stored, stored))
                return None
            self._known[stored] = entity_id
            return entity_id

        self._lock = track(options[CONF_LOCK])
        self._presence = [
            entity_id
            for stored in [*option(options, CONF_PERSONS), *option(options, CONF_PRESENCE_SOURCES)]
            if (entity_id := track(stored))
        ]
        self._sensors = {
            entity_id: stored
            for key in ROLE_OPTIONS.values()
            for stored in option(options, key)
            if (entity_id := track(stored))
        }
        self._update_missing_issue(missing)

        now = dt_util.utcnow()
        effects: list[Effect] = []
        for entity_id, stored in self._sensors.items():
            if (state := self.hass.states.get(entity_id)) is not None:
                effects += self.engine.set_sensor(stored, sensor_state(state), now)
        effects += self.engine.set_presence(self._anyone_home(), now)
        if self._lock is not None and (
            locked := lock_state(self.hass.states.get(self._lock))
        ) is not None:
            effects += self.engine.set_lock(locked, now)
        # Deadlines that passed while Home Assistant was down.
        effects += self.engine.tick(now)

        tracked = [*self._sensors, *self._presence]
        if self._lock is not None:
            tracked.append(self._lock)
        self._unsubs.append(
            async_track_state_change_event(self.hass, tracked, self._on_state_change)
        )
        self._unsubs.append(
            async_track_entity_registry_updated_event(
                self.hass, tracked, self._on_registry_update
            )
        )
        self._handle(effects)

    @callback
    def async_stop(self) -> None:
        """Stop following the entities."""
        while self._unsubs:
            self._unsubs.pop()()
        if self._timer is not None:
            self._timer()
            self._timer = None

    async def async_save_now(self) -> None:
        """Write the state at once (unload)."""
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
    def arm(self, mode: Mode) -> None:
        """Arm in a fixed mode."""
        self._handle(self.engine.arm(mode, dt_util.utcnow()))

    @callback
    def disarm(self) -> None:
        """Disarm."""
        self._handle(self.engine.disarm(dt_util.utcnow()))

    @callback
    def trigger(self) -> None:
        """Raise an intrusion alarm by hand."""
        self._handle(self.engine.trigger(dt_util.utcnow()))

    @callback
    def acknowledge(self, incident_id: str | None, by: str | None) -> None:
        """Acknowledge one alarm or all."""
        self._handle(self.engine.acknowledge(incident_id, by, dt_util.utcnow()))

    @callback
    def set_siren_enabled(self, mode: Mode, enabled: bool) -> None:
        """Switch the intrusion siren of a mode."""
        self.engine.set_siren_enabled(mode, enabled)
        self._handle([])

    @callback
    def set_test_mode(self, enabled: bool) -> None:
        """Switch test mode."""
        self.engine.set_test_mode(enabled, dt_util.utcnow())
        self._handle([])

    # Views

    def entity_id(self, stored: str) -> str:
        """Return the entity ID of a stored reference (or the reference)."""
        return resolve(er.async_get(self.hass), stored) or self._known.get(stored, stored)

    def people_home(self) -> list[str]:
        """Return the names of the presence sources that say "at home"."""
        ssids = option(self.entry.options, CONF_HOME_SSIDS)
        return [
            state.name
            for entity_id in self._presence
            if is_present(state := self.hass.states.get(entity_id), ssids) and state
        ]

    # Internals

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
            effects += self.engine.set_lock(locked, now)
        if entity_id in self._presence:
            effects += self.engine.set_presence(self._anyone_home(), now)
        if (stored := self._sensors.get(entity_id)) is not None:
            effects += self.engine.set_sensor(stored, sensor_state(new_state), now)
        self._handle(effects)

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
        self._handle(self.engine.tick(now))

    @callback
    def _handle(self, effects: list[Effect]) -> None:
        for effect in effects:
            _LOGGER.debug("Effect: %s", effect)
            for effect_listener in list(self._effect_listeners):
                effect_listener(effect)
        self._store.async_delay_save(self._data, 1)
        if self._timer is not None:
            self._timer()
            self._timer = None
        if (deadline := self.engine.next_deadline()) is not None:
            self._timer = async_track_point_in_utc_time(self.hass, self._on_timer, deadline)
        for listener in list(self._listeners):
            listener()

    def _data(self) -> dict[str, Any]:
        return {"engine": self.engine.as_dict(), "known": self._known}

    def _update_missing_issue(self, missing: list[str]) -> None:
        if missing:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                ISSUE_MISSING,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_MISSING,
                translation_placeholders={"entities": ", ".join(sorted(missing))},
            )
        else:
            ir.async_delete_issue(self.hass, DOMAIN, ISSUE_MISSING)
