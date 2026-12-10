"""Siren, hook scripts and bus events of the alarms."""
from __future__ import annotations

from collections.abc import Coroutine
from datetime import datetime
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.components.siren.const import (
    ATTR_DURATION,
    ATTR_TONE,
    ATTR_VOLUME_LEVEL,
    SirenEntityFeature,
)
from homeassistant.const import ATTR_ENTITY_ID, ATTR_SUPPORTED_FEATURES
from homeassistant.core import CALLBACK_TYPE, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_call_later

from .const import (
    CONF_SIREN,
    CONF_SIREN_TONE,
    CONF_SIREN_VOLUME,
    EVENT_ACKNOWLEDGED,
    EVENT_ENDED,
    EVENT_FAULT,
    EVENT_OPEN_SENSORS,
    EVENT_TRIGGERED,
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
    def async_stop(self) -> None:
        """Stop following; a running siren keeps its duration."""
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
                },
            )
            if effect.siren_off:
                self._siren_off()
        elif isinstance(effect, AlarmEnded):
            bus.async_fire(
                EVENT_ENDED,
                {
                    "incident": effect.incident.id,
                    "kind": effect.incident.kind.value,
                    "reason": effect.reason.value,
                    "still_active": [alarm.entity_id(s) for s in effect.still_active],
                },
            )
            if effect.siren_off:
                self._siren_off()
        elif isinstance(effect, ArmingWarning):
            bus.async_fire(
                EVENT_OPEN_SENSORS,
                {
                    "open": [alarm.entity_id(s) for s in effect.open],
                    "unavailable": [alarm.entity_id(s) for s in effect.unavailable],
                },
            )
        elif isinstance(effect, FaultReported):
            bus.async_fire(
                EVENT_FAULT,
                {"entity_id": alarm.entity_id(effect.entity), "reason": effect.reason.value},
            )

    # Siren

    def _siren(self) -> str | None:
        stored = self._alarm.entry.options.get(CONF_SIREN)
        return resolve(er.async_get(self.hass), stored) if stored else None

    def _siren_on(self, incident: Incident) -> None:
        if (siren := self._siren()) is None:
            return
        options = self._alarm.entry.options
        state = self.hass.states.get(siren)
        features = SirenEntityFeature(
            state.attributes.get(ATTR_SUPPORTED_FEATURES, 0) if state else 0
        )
        duration: int = (
            TEST_SIREN_DURATION if incident.test else option(options, SIREN_DURATIONS[incident.kind])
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
            self._siren_timer = async_call_later(self.hass, duration, self._on_siren_timer)
        self._spawn(self._async_call("siren", "turn_on", data))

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
