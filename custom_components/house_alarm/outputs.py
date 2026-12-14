"""Siren, hook scripts and bus events of the alarms."""
from __future__ import annotations

from collections.abc import Coroutine
from datetime import datetime, timedelta
import logging
import math
from typing import TYPE_CHECKING, Any

from homeassistant.components.siren.const import (
    ATTR_DURATION,
    ATTR_TONE,
    ATTR_VOLUME_LEVEL,
    SirenEntityFeature,
)
from homeassistant.const import ATTR_ENTITY_ID, ATTR_SUPPORTED_FEATURES, STATE_OFF
from homeassistant.core import CALLBACK_TYPE, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.util import dt as dt_util

from .const import (
    CONF_SIREN,
    CONF_SIREN_TONE,
    CONF_SIREN_VOLUME,
    EVENT_ACKNOWLEDGED,
    EVENT_ENDED,
    EVENT_FAULT,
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
    SensorUnconfirmed,
)
from .helpers import option, resolve

if TYPE_CHECKING:
    from .runtime import HouseAlarm

_LOGGER = logging.getLogger(__name__)


class Outputs:
    """Turns the siren on and off, starts the hook scripts, fires bus events."""

    def __init__(self, alarm: HouseAlarm) -> None:
        """Prepare; ``async_start`` subscribes."""
        self.hass = alarm.hass
        self._alarm = alarm
        self._unsub: CALLBACK_TYPE | None = None
        # Turns off a siren that cannot take a duration itself.
        self._siren_timer: CALLBACK_TYPE | None = None

    @callback
    def async_start(self) -> None:
        """Follow the alarm."""
        self._unsub = self._alarm.async_add_effect_listener(self._on_effect)

    @callback
    def async_resume(self) -> None:
        """Pick a running siren up again after a restart or reload.

        A siren without a duration of its own is only turned off by the timer,
        which is gone after a restart: set it again for the rest of the time,
        or turn the siren off if that time is over.
        """
        if not any(incident.siren for incident in self._alarm.house.incidents.values()):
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
        self._cancel_siren_timer()

    @callback
    def _on_effect(self, effect: Effect) -> None:
        alarm = self._alarm
        bus = self.hass.bus
        if isinstance(effect, AlarmRaised):
            data = alarm.incident_values(effect.incident, for_event=True)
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
        return incident.started + timedelta(seconds=seconds)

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
        if SirenEntityFeature.DURATION in features:
            data[ATTR_DURATION] = duration
        else:
            self._set_siren_timer(until)
        self._spawn(self._async_call("siren", "turn_on", data))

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
            self._spawn(self._async_call("siren", "turn_off", {ATTR_ENTITY_ID: siren}))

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
            # A siren rejects a tone it no longer has with a ValueError;
            # sounding without the tone beats not sounding.
            if domain == "siren" and ATTR_TONE in data:
                _LOGGER.warning(
                    "%s did not take tone %s (%s), turning it on without",
                    data[ATTR_ENTITY_ID],
                    data[ATTR_TONE],
                    err,
                )
                data = {key: value for key, value in data.items() if key != ATTR_TONE}
                await self._async_call(domain, service, data)
                return
            _LOGGER.error("%s.%s for %s failed: %s", domain, service, data[ATTR_ENTITY_ID], err)

    def _spawn(self, coro: Coroutine[Any, Any, None]) -> None:
        self._alarm.entry.async_create_task(self.hass, coro, "house_alarm output")
