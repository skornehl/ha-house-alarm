"""Siren, hook scripts, the door lock and bus events of the alarms."""
from __future__ import annotations

from collections.abc import Coroutine
from datetime import datetime, timedelta
import logging
import math
from typing import TYPE_CHECKING, Any

from homeassistant.components.lock.const import DOMAIN as LOCK_DOMAIN, LockState
from homeassistant.components.siren.const import (
    ATTR_DURATION,
    ATTR_TONE,
    ATTR_VOLUME_LEVEL,
    SirenEntityFeature,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_SUPPORTED_FEATURES,
    SERVICE_LOCK,
    STATE_OFF,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import (
    async_call_later,
    async_track_point_in_utc_time,
    async_track_state_change_event,
)
from homeassistant.util import dt as dt_util

from .const import (
    CONF_SIREN,
    CONF_SIREN_TONE,
    CONF_SIREN_VOLUME,
    EVENT_ACKNOWLEDGED,
    EVENT_ENDED,
    EVENT_FAULT,
    EVENT_NOT_LOCKED,
    EVENT_OPEN_SENSORS,
    EVENT_TRIGGERED,
    EVENT_UNCONFIRMED,
    SCRIPTS,
    SIREN_DURATIONS,
    TEST_SIREN_DURATION,
)
from .engine import (
    AlarmAcknowledged,
    AlarmEnded,
    AlarmRaised,
    ArmingWarning,
    Effect,
    FaultReported,
    Incident,
    LockDoor,
    NotLocked,
    SensorUnconfirmed,
)
from .helpers import option, resolve

if TYPE_CHECKING:
    from .runtime import HouseAlarm

_LOGGER = logging.getLogger(__name__)

# Seconds between tries to turn off a siren that is still on; the last repeats.
OFF_RETRIES = (10, 30, 60, 300)
# After the first ones, warn about every so many tries only (an hour).
OFF_WARN_EVERY = 12
# A siren that does not answer: tried again once it is back.
_AWAY = (STATE_UNAVAILABLE, STATE_UNKNOWN)


class Outputs:
    """Turns the siren on and off, starts the hook scripts, locks the door, fires bus events."""

    def __init__(self, alarm: HouseAlarm) -> None:
        """Prepare; ``async_start`` subscribes."""
        self.hass = alarm.hass
        self._alarm = alarm
        self._unsub: CALLBACK_TYPE | None = None
        # Turns off a siren that cannot take a duration itself.
        self._siren_timer: CALLBACK_TYPE | None = None
        # Turned off, but it has not said "off" yet: tried again until it
        # does, also after a restart. Nothing else turns off a siren without
        # a duration of its own.
        self.off_owed = False
        self._off_tries = 0
        self._off_retry: CALLBACK_TYPE | None = None
        self._unsub_siren: CALLBACK_TYPE | None = None
        # Waits for a lock that was moving to say "unlocked".
        self._lock_waits: CALLBACK_TYPE | None = None

    @callback
    def async_start(self) -> None:
        """Follow the alarm and the siren."""
        self._unsub = self._alarm.async_add_effect_listener(self._on_effect)
        if (siren := self._siren()) is not None:
            self._unsub_siren = async_track_state_change_event(
                self.hass, [siren], self._on_siren_state
            )

    @callback
    def async_resume(self) -> None:
        """Pick a running siren up again after a restart or reload.

        A siren without a duration of its own is only turned off by the timer,
        which is gone after a restart: set it again for the rest of the time,
        or turn the siren off if that time is over.
        """
        if not any(incident.siren for incident in self._alarm.house.incidents.values()):
            if self.off_owed:
                self._siren_off()
            return
        if sounding := self._sounding(dt_util.utcnow()):
            self._set_siren_timer(max(self._siren_end(incident) for incident in sounding))
        elif (siren := self._siren()) is not None and not self.hass.states.is_state(
            siren, STATE_OFF
        ):
            self._siren_off()

    @callback
    def async_stop(self) -> None:
        """Stop following; ``async_resume`` sets the siren timer again."""
        if self._unsub is not None:
            self._unsub()
            self._unsub = None
        if self._unsub_siren is not None:
            self._unsub_siren()
            self._unsub_siren = None
        self._cancel_siren_timer()
        self._cancel_off_retry()
        self._stop_waiting_for_lock()

    @callback
    def _on_effect(self, effect: Effect) -> None:
        alarm = self._alarm
        bus = self.hass.bus
        if isinstance(effect, AlarmRaised):
            data = alarm.event_values(effect)
            bus.async_fire(EVENT_TRIGGERED, data)
            if effect.incident.siren:
                self._siren_on(effect.incident)
            self._run_hook(effect.incident, data)
        elif isinstance(effect, AlarmAcknowledged):
            source = alarm.ack_source
            bus.async_fire(
                EVENT_ACKNOWLEDGED,
                {
                    "incident": effect.incident.id,
                    "kind": effect.incident.kind.value,
                    "by": source.by if source else effect.by,
                    "user_id": source.user_id if source else None,
                    "device_id": source.device_id if source else None,
                    **alarm.partition_values(effect.partition),
                },
            )
            self._siren_after(effect.incident, effect.siren_off)
        elif isinstance(effect, AlarmEnded):
            bus.async_fire(
                EVENT_ENDED,
                {
                    "incident": effect.incident.id,
                    "kind": effect.incident.kind.value,
                    "reason": effect.reason.value,
                    "by": alarm.ack_source.by if alarm.ack_source else None,
                    "still_active": [alarm.entity_id(s) for s in effect.still_active],
                    **alarm.partition_values(effect.partition),
                },
            )
            self._siren_after(effect.incident, effect.siren_off)
        elif isinstance(effect, ArmingWarning):
            bus.async_fire(
                EVENT_OPEN_SENSORS,
                {
                    "open": [alarm.entity_id(s) for s in effect.open],
                    "unavailable": [alarm.entity_id(s) for s in effect.unavailable],
                    **alarm.partition_values(effect.partition),
                },
            )
        elif isinstance(effect, FaultReported):
            bus.async_fire(
                EVENT_FAULT,
                {
                    "entity_id": alarm.entity_id(effect.entity),
                    "reason": effect.reason.value,
                    **alarm.partition_values(effect.partition),
                },
            )
        elif isinstance(effect, SensorUnconfirmed):
            bus.async_fire(EVENT_UNCONFIRMED, alarm.unconfirmed_values(effect))
        elif isinstance(effect, LockDoor):
            # Not a task of the entry: a slow lock would hold up a reload, and
            # cancelling it could leave the door half locked.
            self.hass.async_create_task(
                self._async_lock(effect.since), "house_alarm lock the door"
            )
        elif isinstance(effect, NotLocked):
            lock = alarm.entity_id(alarm.engine.config.lock)
            _LOGGER.warning("%s is not locked: %s", lock, effect.reason.value)
            bus.async_fire(
                EVENT_NOT_LOCKED,
                {
                    "entity_id": lock,
                    "reason": effect.reason.value,
                    "open": [alarm.entity_id(s) for s in effect.sensors],
                    "armed": effect.armed,
                    **alarm.partition_values(effect.partition),
                },
            )

    # The door

    async def _async_lock(self, since: datetime) -> None:
        """Lock the door, if it still has to be and the lock says it is unlocked.

        A lock that is moving (somebody opens the latch, unlocks or locks it) is
        waited for: once it says "unlocked", it is told to lock, as long as House
        Alarm still waits for that. Whether it worked, the lock has to say.
        """
        alarm = self._alarm
        lock = alarm.entity_id(alarm.engine.config.lock)
        self._stop_waiting_for_lock()
        if not alarm.house.main.wants_lock(since):
            # Disarmed by whoever reacted to the arming.
            alarm.lock_failed(since)
            return
        if not self.hass.states.is_state(lock, LockState.UNLOCKED):
            self._wait_for_lock(lock, since)
            return
        try:
            await self.hass.services.async_call(
                LOCK_DOMAIN, SERVICE_LOCK, {ATTR_ENTITY_ID: lock}, blocking=True
            )
        except Exception as err:
            # Whatever it is, the door is not locked.
            _LOGGER.error("Locking %s failed: %s", lock, err or type(err).__name__)
            alarm.lock_failed(since)

    def _wait_for_lock(self, lock: str, since: datetime) -> None:
        """Look again whenever the lock says something else."""

        @callback
        def again(_event: Event[EventStateChangedData]) -> None:
            self.hass.async_create_task(self._async_lock(since), "house_alarm lock the door")

        self._lock_waits = async_track_state_change_event(self.hass, [lock], again)

    def _stop_waiting_for_lock(self) -> None:
        if self._lock_waits is not None:
            self._lock_waits()
            self._lock_waits = None

    # Siren

    def _siren(self) -> str | None:
        stored = self._alarm.entry.options.get(CONF_SIREN)
        return resolve(er.async_get(self.hass), stored) if stored else None

    def _siren_end(self, incident: Incident) -> datetime:
        seconds: int = (
            TEST_SIREN_DURATION
            if incident.test
            else option(self._alarm.entry.options, SIREN_DURATIONS[incident.kind])
        )
        return (incident.sounded or incident.started) + timedelta(seconds=seconds)

    def _sounding(self, now: datetime) -> list[Incident]:
        """Return the active alarms whose siren time is not over."""
        return [
            incident
            for incident in self._alarm.house.incidents.values()
            if incident.siren and self._siren_end(incident) > now
        ]

    def _siren_on(self, incident: Incident) -> None:
        if (siren := self._siren()) is None:
            return
        now = dt_util.utcnow()
        sounding = self._sounding(now)
        if incident.test and any(not other.test for other in sounding):
            _LOGGER.debug("Test alarm: the siren keeps sounding for the real alarm")
            return
        # Several alarms: the siren runs until the last one's time is over.
        until = max(self._siren_end(other) for other in [incident, *sounding])
        duration = math.ceil((until - now).total_seconds())
        options = self._alarm.entry.options
        state = self.hass.states.get(siren)
        features = SirenEntityFeature(
            state.attributes.get(ATTR_SUPPORTED_FEATURES, 0) if state else 0
        )
        data: dict[str, Any] = {ATTR_ENTITY_ID: siren}
        if (tone := options.get(CONF_SIREN_TONE)) and SirenEntityFeature.TONES in features:
            data[ATTR_TONE] = tone
        volume = options.get(CONF_SIREN_VOLUME)
        if volume is not None and SirenEntityFeature.VOLUME_SET in features:
            data[ATTR_VOLUME_LEVEL] = volume / 100
        self._cancel_siren_timer()
        # A try to turn it off that is due would silence this alarm.
        self._owe_off(False)
        self._cancel_off_retry()
        if SirenEntityFeature.DURATION in features:
            data[ATTR_DURATION] = duration
        else:
            self._set_siren_timer(until)
        self._spawn(self._async_siren_on(data))

    def _siren_after(self, incident: Incident, siren_off: bool) -> None:
        """An alarm is over: turn the siren off unless another one still needs it."""
        if siren_off:
            self._siren_off()
            return
        if not incident.siren:
            return
        sounding = self._sounding(dt_util.utcnow())
        if not incident.test:
            # Acknowledging a real alarm also silences a test alarm.
            sounding = [other for other in sounding if not other.test]
        if not sounding:
            self._siren_off()
            return
        self._set_siren_timer(max(self._siren_end(other) for other in sounding))

    def _set_siren_timer(self, until: datetime) -> None:
        self._cancel_siren_timer()
        self._siren_timer = async_track_point_in_utc_time(
            self.hass, self._on_siren_timer, until
        )

    @callback
    def _on_siren_timer(self, _now: datetime) -> None:
        self._siren_timer = None
        self._siren_off()

    def _siren_off(self) -> None:
        self._cancel_siren_timer()
        if (siren := self._siren()) is not None:
            self._owe_off(True)
            self._off_tries = 0
            self._spawn(self._async_siren_off(siren))

    async def _async_siren_on(self, data: dict[str, Any]) -> None:
        try:
            await self.hass.services.async_call("siren", "turn_on", data, blocking=True)
        except (HomeAssistantError, ValueError) as err:
            if ATTR_TONE not in data:
                _LOGGER.error("siren.turn_on for %s failed: %s", data[ATTR_ENTITY_ID], err)
                return
            if not self._sounding(dt_util.utcnow()):
                # "Alarm off" came while it was trying: no second try.
                return
            # A siren rejects a tone it no longer has with a ValueError;
            # sounding without the tone beats not sounding.
            _LOGGER.warning(
                "%s did not take tone %s (%s), turning it on without",
                data[ATTR_ENTITY_ID],
                data[ATTR_TONE],
                err,
            )
            await self._async_siren_on({k: v for k, v in data.items() if k != ATTR_TONE})

    async def _async_siren_off(self, siren: str) -> None:
        self._cancel_off_retry()
        if not self._still_owed():
            # An alarm needs it again.
            return
        await self._async_call("siren", "turn_off", {ATTR_ENTITY_ID: siren})
        if not self._still_owed():
            return
        state = self.hass.states.get(siren)
        if state is None or state.state == STATE_OFF:
            self._owe_off(False)
            return
        if state.state in _AWAY:
            # Home Assistant skips it: tried again once it is back.
            return
        delay = OFF_RETRIES[min(self._off_tries, len(OFF_RETRIES) - 1)]
        self._off_tries += 1
        # A siren that never says "off" (an assumed state) is tried for good,
        # but warned about only now and then.
        loud = self._off_tries <= len(OFF_RETRIES) or self._off_tries % OFF_WARN_EVERY == 0
        _LOGGER.log(
            logging.WARNING if loud else logging.DEBUG,
            "%s is still on, trying again in %s s",
            siren,
            delay,
        )

        @callback
        def again(_now: datetime) -> None:
            self._off_retry = None
            self._spawn(self._async_siren_off(siren))

        self._off_retry = async_call_later(self.hass, delay, again)

    @callback
    def _on_siren_state(self, event: Event[EventStateChangedData]) -> None:
        if not self.off_owed or (new := event.data["new_state"]) is None:
            return
        if new.state == STATE_OFF:
            self._owe_off(False)
            self._cancel_off_retry()
            return
        old = event.data["old_state"]
        if new.state not in _AWAY and (old is None or old.state in _AWAY):
            # Back, and not off.
            self._spawn(self._async_siren_off(new.entity_id))

    def _still_owed(self) -> bool:
        """Read anew: an alarm may need the siren again since the last look."""
        return self.off_owed

    def _owe_off(self, owed: bool) -> None:
        if owed != self.off_owed:
            self.off_owed = owed
            self._alarm.async_save_soon()

    def _cancel_off_retry(self) -> None:
        if self._off_retry is not None:
            self._off_retry()
            self._off_retry = None

    def _cancel_siren_timer(self) -> None:
        if self._siren_timer is not None:
            self._siren_timer()
            self._siren_timer = None

    # Hooks

    def _run_hook(self, incident: Incident, data: dict[str, Any]) -> None:
        stored = self._alarm.entry.options.get(SCRIPTS[incident.kind])
        if not stored or (script := resolve(er.async_get(self.hass), stored)) is None:
            return
        self._spawn(
            self._async_call(
                "script", "turn_on", {ATTR_ENTITY_ID: script, "variables": data}
            )
        )

    async def _async_call(self, domain: str, service: str, data: dict[str, Any]) -> None:
        try:
            await self.hass.services.async_call(domain, service, data, blocking=True)
        except (HomeAssistantError, ValueError) as err:
            _LOGGER.error("%s.%s for %s failed: %s", domain, service, data[ATTR_ENTITY_ID], err)

    def _spawn(self, coro: Coroutine[Any, Any, None]) -> None:
        self._alarm.entry.async_create_task(self.hass, coro, "house_alarm output")
