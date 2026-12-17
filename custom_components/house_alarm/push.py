"""Pushes to the companion apps.

An alarm push is sticky and persistent, carries a tag per alarm and one button
that acknowledges exactly this alarm. Swiping it away sends it again to the
same phone. When the notify call fails, it is tried again after 30 s and
2 min; with delivery receipts (Android) a push without a receipt is sent
again, at most twice.

The button is checked: its token has to belong to an active alarm, the event
has to come from a phone, and that phone has to be one that may acknowledge
the kind of alarm. Which one it is the app says itself, so the user of the event
has to be one of that phone.

In test mode every push is quiet: no sound, no vibration, also not with Do
Not Disturb off. Real alarms keep the loud alarm stream.
"""
from __future__ import annotations

from collections.abc import Coroutine, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import partial
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_DEVICE_ID
from homeassistant.core import CALLBACK_TYPE, Event, EventOrigin, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_call_later
from homeassistant.util import dt as dt_util, slugify

from .const import (
    ACKNOWLEDGERS,
    CONF_CONFIRMATION,
    CONF_CONFIRMATION_TIMEOUT,
    CONF_CRITICAL,
    CONF_FAULT_DELAY,
    CONF_LOCK,
    DOMAIN,
    LATER_KINDS,
    PHONES_INSTEAD,
    RECIPIENTS,
    SCRIPTS,
)
from .engine import (
    MAIN,
    AlarmAcknowledged,
    AlarmEnded,
    AlarmRaised,
    AlarmUpdated,
    ArmingWarning,
    Effect,
    EndReason,
    FaultReason,
    FaultReported,
    Incident,
    Kind,
    Mode,
    NotLocked,
    PartitionsOff,
)
from .helpers import describe, option
from .texts import render, text

if TYPE_CHECKING:
    from .runtime import HouseAlarm

_LOGGER = logging.getLogger(__name__)

MOBILE_APP = "mobile_app"
EVENT_ACTION = "mobile_app_notification_action"
EVENT_CLEARED = "mobile_app_notification_cleared"
EVENT_RECEIVED = "mobile_app_notification_received"
ACK_PREFIX = "HOUSE_ALARM_ACK_"
TAG_PREFIX = f"{DOMAIN}_"
PHONE_OPTIONS = {*RECIPIENTS.values(), *ACKNOWLEDGERS.values()}
# After a failed notify call.
RETRY_DELAYS = (30, 120)
# Without a delivery receipt.
MAX_RECEIPT_RESENDS = 2
# At most one push again per alarm and phone this often after swiping it away.
RESEND_INTERVAL = timedelta(seconds=2)
# Quiet pushes get a channel of their own that real alarms never use: Android
# takes a channel's importance only when it creates the channel. "low" makes
# no sound, and a new channel does not vibrate.
QUIET_CHANNEL = "House Alarm Test"
# iOS: through a focus, but not through the silent switch.
IOS_ALARM = {"interruption-level": "time-sensitive"}
# iOS: also when the phone is muted. The sound makes it critical, the level
# alone would keep the normal one.
IOS_CRITICAL = {
    "interruption-level": "critical",
    "sound": {"name": "default", "critical": 1, "volume": 1.0},
}


def quiet_data() -> dict[str, Any]:
    """Return the notify data that keeps a push silent on Android and iOS."""
    return {
        "channel": QUIET_CHANNEL,
        "importance": "low",
        "push": {"sound": "none", "interruption-level": "passive"},
    }


@dataclass(frozen=True, slots=True)
class Phone:
    """A phone with the companion app."""

    device_id: str
    name: str
    # notify.<service>
    service: str
    # Whose phone it is, for every app on it; empty when that is not known.
    user_ids: frozenset[str]
    # The IDs the apps on it call themselves. The Android app puts this one into
    # its events, not the one of the device registry.
    app_ids: frozenset[str]

    def is_called(self, device_id: object) -> bool:
        """Return whether an ID from an event stands for this phone."""
        return isinstance(device_id, str) and (
            device_id == self.device_id or device_id in self.app_ids
        )


def _config_entry_ids(device: dr.DeviceEntry) -> set[str]:
    """Return the config entries of a device.

    Newer versions of Home Assistant know one per device. Only the ID of a
    device that had several before the update still stands for all of them, and
    the phone may be any of these.
    """
    entry_id: str | None = getattr(device, "config_entry_id", None)
    if entry_id is None or getattr(device, "is_composite_device", False):
        return device.config_entries
    return {entry_id}


def _current_phone_id(hass: HomeAssistant, device_id: str) -> str:
    """Return the ID a phone has now, or the same one when that is not certain.

    Newer versions of Home Assistant split a device of several integrations into
    one for each. The ID from before still finds all of them, for a while, but
    the phone itself only knows its new one.
    """
    devices = dr.async_get(hass)
    device = devices.async_get(device_id)
    if device is not None and not getattr(device, "is_composite_device", False):
        return device_id
    found = [
        part.id
        for entry in hass.config_entries.async_entries(MOBILE_APP)
        for part in dr.async_entries_for_config_entry(devices, entry.entry_id)
        if getattr(part, "composite_device_id", None) == device_id
    ]
    return found[0] if len(found) == 1 else device_id


def _with_current_phones(hass: HomeAssistant, options: Mapping[str, Any]) -> dict[str, Any]:
    """Return the options with the current ID of every phone."""
    return {
        key: list(dict.fromkeys(_current_phone_id(hass, device_id) for device_id in value))
        if key in PHONE_OPTIONS
        else value
        for key, value in options.items()
    }


@callback
def async_update_phone_ids(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Store the current IDs of the phones, before anything follows the entry."""
    options = _with_current_phones(hass, entry.options)
    if options != entry.options:
        _LOGGER.info("Stored the phones by their current device IDs")
        hass.config_entries.async_update_entry(entry, options=options)
    # Further partitions keep theirs in sub-entries.
    for subentry in entry.subentries.values():
        data = _with_current_phones(hass, subentry.data)
        if data != subentry.data:
            hass.config_entries.async_update_subentry(entry, subentry, data=data)


def phones(hass: HomeAssistant, device_ids: Iterable[str]) -> list[Phone]:
    """Return the phones of mobile_app devices; others are left out."""
    devices = dr.async_get(hass)
    result: list[Phone] = []
    for device_id in device_ids:
        if (device := devices.async_get(device_id)) is None:
            _LOGGER.warning("Phone %s no longer exists", device_id)
            continue
        apps = [
            entry
            for entry_id in _config_entry_ids(device)
            if (entry := hass.config_entries.async_get_entry(entry_id)) is not None
            and entry.domain == MOBILE_APP
        ]
        if not apps:
            _LOGGER.warning("Device %s is not a phone with the companion app", device_id)
            continue
        # The legacy notify service is named after the registration.
        device_name = apps[0].data.get("device_name") or apps[0].title
        result.append(
            Phone(
                device_id=device_id,
                name=device.name_by_user or device.name or device_name,
                service=slugify(f"{MOBILE_APP}_{device_name}"),
                user_ids=frozenset(user for app in apps if (user := app.data.get("user_id"))),
                app_ids=frozenset(
                    app_id for app in apps if (app_id := app.data.get(ATTR_DEVICE_ID))
                ),
            )
        )
    return result


def tag(incident: Incident) -> str:
    """Return the notification tag of an alarm."""
    return f"{TAG_PREFIX}{incident.id}"


class Pusher:
    """Sends the pushes of one House Alarm and handles the phones' events."""

    def __init__(self, alarm: HouseAlarm) -> None:
        """Prepare; ``async_start`` subscribes."""
        self.hass = alarm.hass
        self._alarm = alarm
        self._unsubs: list[CALLBACK_TYPE] = []
        # Retries and receipt timeouts, to cancel on stop.
        self._timers: set[CALLBACK_TYPE] = set()
        # (alarm, phone) -> receipt timeout and how often it was sent again.
        self._receipts: dict[tuple[str, str], CALLBACK_TYPE] = {}
        self._resends: dict[tuple[str, str], int] = {}
        # (alarm, phone) -> when it was sent again after swiping it away.
        self._last_resend: dict[tuple[str, str], datetime] = {}
        # Swiped away again within the interval: sent once it is over.
        self._deferred: set[tuple[str, str]] = set()
        # What arming told in the current step, for one push per phone.
        self._arming: list[ArmingWarning | PartitionsOff | NotLocked] = []

    @callback
    def async_start(self) -> None:
        """Follow the alarm and the phones."""
        bus = self.hass.bus
        self._unsubs += [
            self._alarm.async_add_effect_listener(self._on_effect),
            bus.async_listen(EVENT_ACTION, self._on_action),
            bus.async_listen(EVENT_CLEARED, self._on_cleared),
            bus.async_listen(EVENT_RECEIVED, self._on_received),
        ]

    @callback
    def async_stop(self) -> None:
        """Stop and cancel what is scheduled."""
        while self._unsubs:
            self._unsubs.pop()()
        for cancel in [*self._timers, *self._receipts.values()]:
            cancel()
        self._timers.clear()
        self._receipts.clear()

    # Recipients

    def _phone_kind(self, kind: Kind) -> Kind:
        """Return the kind whose phones are used.

        Carbon monoxide, gas and heat came later: without phones of their own
        they use the ones of smoke, else of break-ins. Such an alarm must not
        go nowhere because nobody picked a phone yet or the phone is gone.
        """
        if kind not in LATER_KINDS:
            return kind
        options = self._alarm.entry.options
        return next(
            (
                other
                for other in (kind, *PHONES_INSTEAD)
                if phones(self.hass, option(options, RECIPIENTS[other]))
            ),
            kind,
        )

    def _phone_options(self, kind: Kind, partition: str) -> tuple[Mapping[str, Any], Kind]:
        """Return where the phones are picked: in the partition or for the house."""
        if partition != MAIN and kind is Kind.INTRUSION:
            own = self._alarm.subentries[partition].data
            if phones(self.hass, option(own, RECIPIENTS[kind])):
                return own, kind
        return self._alarm.entry.options, self._phone_kind(kind)

    def recipients(self, kind: Kind, partition: str = MAIN) -> list[Phone]:
        """Return the phones that get alarms of a kind."""
        options, kind = self._phone_options(kind, partition)
        return phones(self.hass, option(options, RECIPIENTS[kind]))

    def acknowledgers(self, kind: Kind, partition: str = MAIN) -> list[Phone]:
        """Return the phones that may acknowledge alarms of a kind."""
        options, kind = self._phone_options(kind, partition)
        allowed = option(options, ACKNOWLEDGERS[kind]) or option(options, RECIPIENTS[kind])
        return phones(self.hass, allowed)

    # Texts

    def alarm_texts(self, incident: Incident) -> tuple[str, str]:
        """Return title and message of an alarm push."""
        values = self._alarm.incident_values(incident)
        key = incident.kind.value
        if incident.kind is Kind.INTRUSION:
            key = f"{key}_{(incident.mode or Mode.AWAY).base.value}"
        options = self._alarm.entry.options
        title = render(options.get(f"{key}_title") or text(self.hass, f"{key}_title"), **values)
        template = options.get(f"{key}_message") or text(self.hass, f"{key}_message")
        unanswered = f"{key}_unanswered"
        if incident.partition != MAIN:
            # The texts of the house speak about its door and who is at home.
            template = options.get(f"{key}_message") or text(self.hass, "partition_message")
            unanswered = "partition_unanswered"
        if not incident.sensors and not options.get(f"{key}_message"):
            # Raised by hand or a test alarm: no sensor that "detects".
            if incident.kind is not Kind.INTRUSION:
                template = text(self.hass, "manual_hazard")
            elif incident.partition != MAIN:
                template = text(self.hass, "manual_partition")
            else:
                template = text(self.hass, f"manual_{key}")
        opened = [s for s in incident.sensors if s not in incident.unanswered]
        if incident.unanswered and not opened:
            # "Opened" would be wrong, also in a text of the user.
            template = text(self.hass, unanswered)
        elif incident.unanswered:
            values["sensor"] = self._names(opened)
        message = render(template, **values)
        if incident.unanswered and opened:
            silent = self._names(incident.unanswered)
            message += " " + render(text(self.hass, "arming_unavailable"), sensors=silent)
        if incident.unlocked:
            message = f"{message} {text(self.hass, 'unlocked')}"
        if incident.cleared:
            message = f"{message} {text(self.hass, 'cleared')}"
        if incident.test:
            message = f"{text(self.hass, 'test_prefix')} {message}"
        return title, message

    def quiet(self, incident: Incident | None = None) -> bool:
        """Return whether a push makes no sound.

        Alarms raised in test mode are always quiet, real alarms never. A test
        alarm (button or action) and the info pushes are quiet while test mode
        is on, so a test alarm can still try the loud way.
        """
        if incident is not None and not incident.detached:
            return incident.test
        return self._alarm.house.test_mode(dt_util.utcnow())

    def alarm_payload(self, incident: Incident, *, starts: bool = False) -> dict[str, Any]:
        """Return the notify data of an alarm push.

        ``starts``: the alarm starts, or starts again. Only then is the push
        critical: iOS never replaces such a push, so every change would stay on
        the phone as one more, at full volume.
        """
        title, message = self.alarm_texts(incident)
        critical = (
            starts
            and incident.kind.value in option(self._alarm.entry.options, CONF_CRITICAL)
            # Neither in test mode nor for a test alarm.
            and not incident.test
        )
        data: dict[str, Any] = {
            "tag": tag(incident),
            "channel": "alarm_stream",
            "push": IOS_CRITICAL if critical else IOS_ALARM,
            "priority": "high",
            "ttl": 0,
            "sticky": True,
            "persistent": True,
            "actions": [
                {
                    "action": f"{ACK_PREFIX}{incident.token}",
                    "title": text(self.hass, "action_acknowledge"),
                }
            ],
        }
        if option(self._alarm.entry.options, CONF_CONFIRMATION):
            data["confirmation"] = True
        if self.quiet(incident):
            data.update(quiet_data())
        return {"title": title, "message": message, "data": data}

    def _names(self, stored: Iterable[str]) -> str:
        return ", ".join(self._alarm.name(item) for item in stored)

    # Effects

    @callback
    def _on_effect(self, effect: Effect) -> None:
        if isinstance(effect, AlarmRaised | AlarmUpdated):
            if isinstance(effect, AlarmRaised) and effect.repeated_by:
                # Like a new alarm: sent again without a receipt, too.
                for key in [key for key in self._resends if key[0] == effect.incident.id]:
                    del self._resends[key]
            self._send_alarm(effect.incident, starts=isinstance(effect, AlarmRaised))
        elif isinstance(effect, AlarmAcknowledged):
            source = self._alarm.ack_source
            by = (source.by if source else effect.by) or text(self.hass, "someone")
            self._finish(
                effect.incident,
                text(self.hass, "acknowledged_title"),
                render(
                    text(self.hass, "acknowledged_message"),
                    by=by,
                    alarm=self.alarm_texts(effect.incident)[0],
                ),
            )
        elif isinstance(effect, AlarmEnded):
            self._finish(effect.incident, text(self.hass, "ended_title"), self._ended(effect))
        elif isinstance(effect, ArmingWarning | PartitionsOff | NotLocked):
            self._arming.append(effect)
        elif isinstance(effect, FaultReported):
            if effect.entity == self._alarm.engine.config.lock and any(
                isinstance(other, NotLocked) for other in self._arming
            ):
                # The same push says that the door is not locked, and why.
                return
            self._send_fault(effect)

    @callback
    def tell_arming(self) -> None:
        """Tell what is left out and what is off, in one push per phone.

        Locking the door arms several partitions at once.
        """
        effects, self._arming = self._arming, []
        parts: dict[Phone, list[str]] = {}
        left_out: set[Phone] = set()
        unlocked: set[Phone] = set()
        for effect in effects:
            for phone in self.recipients(Kind.INTRUSION, effect.partition):
                parts.setdefault(phone, []).append(self._arming_text(effect))
                if isinstance(effect, ArmingWarning):
                    left_out.add(phone)
                elif isinstance(effect, NotLocked):
                    unlocked.add(phone)
        for phone, texts in parts.items():
            title = "arming_title" if phone in left_out else "partitions_title"
            if phone in unlocked:
                title = "not_locked_title"
            self._send_info([phone], text(self.hass, title), " ".join(texts))

    def _arming_text(self, effect: ArmingWarning | PartitionsOff | NotLocked) -> str:
        if isinstance(effect, NotLocked):
            return self._not_locked_text(effect)
        if isinstance(effect, PartitionsOff):
            names = ", ".join(self._alarm.partition_name(key) for key in effect.partitions)
            return render(text(self.hass, "partitions_off"), partitions=names)
        parts = []
        if effect.partition != MAIN:
            parts.append(f"{self._alarm.partition_name(effect.partition)}:")
        if effect.open:
            parts.append(render(text(self.hass, "arming_open"), sensors=self._names(effect.open)))
        if effect.unavailable:
            parts.append(
                render(
                    text(self.hass, "arming_unavailable"),
                    sensors=self._names(effect.unavailable),
                )
            )
        return " ".join(parts)

    def _not_locked_text(self, effect: NotLocked) -> str:
        """Say why the door is not locked, and what that means for the alarm."""
        why = render(
            text(self.hass, f"not_locked_{effect.reason.value}"),
            lock=self._alarm.name(self._alarm.engine.config.lock),
            sensors=self._names(effect.sensors),
        )
        armed = "not_locked_armed" if effect.armed else "not_locked_disarmed"
        return f"{why} {text(self.hass, armed)}"

    def _ended(self, effect: AlarmEnded) -> str:
        alarm = self.alarm_texts(effect.incident)[0]
        if effect.reason is EndReason.DISARMED:
            return render(text(self.hass, "ended_disarmed"), alarm=alarm)
        if effect.reason is EndReason.CLEARED:
            return render(text(self.hass, "ended_cleared"), alarm=alarm)
        if effect.reason is EndReason.TEST_OVER:
            return render(text(self.hass, "ended_test_over"), alarm=alarm)
        minutes = round((dt_util.utcnow() - effect.incident.started).total_seconds() / 60)
        message = render(text(self.hass, "ended_timeout"), alarm=alarm, minutes=minutes)
        if effect.still_active:
            still = render(text(self.hass, "still_active"), sensors=self._names(effect.still_active))
            message = f"{message} {still}"
        return message

    def _send_fault(self, effect: FaultReported) -> None:
        kind = self._alarm.house.kind_of(effect.entity)
        place = describe(self.hass, self._alarm.entity_id(effect.entity))
        values = {
            "sensor": place.name,
            "room": place.room or text(self.hass, "unknown_room"),
            "minutes": option(self._alarm.entry.options, CONF_FAULT_DELAY),
        }
        key = "fault_jammed" if effect.reason is FaultReason.JAMMED else "fault_unavailable"
        self._send_info(
            self.recipients(kind, effect.partition),
            render(text(self.hass, "fault_title"), **values),
            render(text(self.hass, key), **values),
        )

    @callback
    def send_missing(self, new: Iterable[str], missing: Iterable[str]) -> None:
        """Tell once what no longer exists, everything in one push per phone.

        Water and smoke sensors go to the phones of their kind, the rest to the
        ones of break-in alarms. A missing script changes nothing about the
        alarm itself: the log and the repair issue are enough.
        """
        options = self._alarm.entry.options
        house = self._alarm.house
        scripts = {options.get(key) for key in SCRIPTS.values()}

        def told(stored: str) -> list[Phone]:
            if stored in scripts:
                return []
            owner = house.partition_of(stored)
            return self.recipients(house.kind_of(stored), owner.partition if owner else MAIN)

        recipients = {phone for stored in new for phone in told(stored)}
        lists = {
            phone: [stored for stored in missing if phone in told(stored)] for phone in recipients
        }
        for phone, items in lists.items():
            # The contacts of one window have one name.
            names = ", ".join(dict.fromkeys(self._alarm.name(stored) for stored in items))
            parts = [render(text(self.hass, "missing_message"), names=names)]
            if options[CONF_LOCK] in items:
                parts.append(text(self.hass, "missing_lock"))
            if any(house.partition_of(stored) for stored in items):
                parts.append(text(self.hass, "missing_sensors"))
            parts.append(text(self.hass, "missing_fix"))
            # The tag replaces the push before with the longer list.
            data: dict[str, Any] = {"tag": f"{TAG_PREFIX}missing"}
            if self.quiet():
                data.update(quiet_data())
            payload = {
                "title": text(self.hass, "missing_title"),
                "message": " ".join(parts),
                "data": data,
            }
            self._spawn(self._async_send(phone, payload))

    @callback
    def send_code_locked(self, minutes: int) -> None:
        """Tell the intrusion recipients that the code was wrong too often."""
        self._send_info(
            self.recipients(Kind.INTRUSION),
            text(self.hass, "code_title"),
            render(text(self.hass, "code_message"), minutes=minutes),
        )

    # Sending

    def _send_alarm(self, incident: Incident, *, starts: bool) -> None:
        payload = self.alarm_payload(incident, starts=starts)
        for phone in self.recipients(incident.kind, incident.partition):
            self._spawn(self._async_send(phone, payload, incident.id))

    def _send_info(self, recipients: Iterable[Phone], title: str, message: str) -> None:
        payload: dict[str, Any] = {"title": title, "message": message}
        if self.quiet():
            payload["data"] = quiet_data()
        for phone in recipients:
            self._spawn(self._async_send(phone, payload))

    def _finish(self, incident: Incident, title: str, message: str) -> None:
        """Take the alarm push away on every phone and say why."""
        for key in [key for key in self._receipts if key[0] == incident.id]:
            self._receipts.pop(key)()
        for key in [key for key in self._resends if key[0] == incident.id]:
            del self._resends[key]
        for key in [key for key in self._last_resend if key[0] == incident.id]:
            del self._last_resend[key]
        clear = {"message": "clear_notification", "data": {"tag": tag(incident)}}
        data: dict[str, Any] = {"tag": f"{tag(incident)}_done"}
        if self.quiet(incident):
            data.update(quiet_data())
        info = {"title": title, "message": message, "data": data}
        for phone in self.recipients(incident.kind, incident.partition):
            self._spawn(self._async_clear_and_send(phone, clear, info))

    async def _async_clear_and_send(
        self, phone: Phone, clear: dict[str, Any], info: dict[str, Any]
    ) -> None:
        try:
            await self._async_call(phone, clear)
        except HomeAssistantError as err:
            _LOGGER.warning("Could not take the alarm push away on %s: %s", phone.name, err)
        await self._async_send(phone, info)

    async def _async_call(self, phone: Phone, payload: dict[str, Any]) -> None:
        await self.hass.services.async_call("notify", phone.service, payload, blocking=True)

    async def _async_send(
        self,
        phone: Phone,
        payload: dict[str, Any],
        incident_id: str | None = None,
        attempt: int = 0,
    ) -> None:
        """Send a push; try again on errors; wait for a receipt for alarms."""
        if incident_id is not None and incident_id not in self._alarm.house.incidents:
            # Acknowledged or ended in the meantime.
            return
        try:
            await self._async_call(phone, payload)
        except HomeAssistantError as err:
            if attempt < len(RETRY_DELAYS):
                delay = RETRY_DELAYS[attempt]
                _LOGGER.warning(
                    "Push to %s failed (%s), trying again in %s s", phone.name, err, delay
                )
                self._later(
                    delay,
                    lambda: self._async_send(phone, payload, incident_id, attempt + 1),
                )
            else:
                _LOGGER.error(
                    "Push to %s failed %s times, giving up: %s", phone.name, attempt + 1, err
                )
            return
        if incident_id is not None and option(self._alarm.entry.options, CONF_CONFIRMATION):
            self._expect_receipt(phone, payload, incident_id)

    def _expect_receipt(self, phone: Phone, payload: dict[str, Any], incident_id: str) -> None:
        key = (incident_id, phone.device_id)
        if (cancel := self._receipts.pop(key, None)) is not None:
            cancel()
        timeout = option(self._alarm.entry.options, CONF_CONFIRMATION_TIMEOUT)
        self._receipts[key] = async_call_later(
            self.hass, timeout, partial(self._on_no_receipt, phone, payload, incident_id)
        )

    @callback
    def _on_no_receipt(
        self, phone: Phone, payload: dict[str, Any], incident_id: str, _now: datetime
    ) -> None:
        key = (incident_id, phone.device_id)
        self._receipts.pop(key, None)
        if incident_id not in self._alarm.house.incidents:
            return
        resends = self._resends.get(key, 0)
        if resends >= MAX_RECEIPT_RESENDS:
            _LOGGER.warning("%s did not confirm the alarm push", phone.name)
            return
        self._resends[key] = resends + 1
        _LOGGER.info("No receipt from %s, sending the alarm push again", phone.name)
        if payload["data"]["push"] == IOS_CRITICAL:
            # An iPhone sends no receipts, so it rang already.
            payload = {**payload, "data": {**payload["data"], "push": IOS_ALARM}}
        self._spawn(self._async_send(phone, payload, incident_id))

    def _spawn(self, coro: Coroutine[Any, Any, None]) -> None:
        self._alarm.entry.async_create_task(self.hass, coro, "house_alarm push")

    def _later(self, delay: float, factory: Any) -> None:
        @callback
        def run(_now: datetime) -> None:
            self._timers.discard(cancel)
            self._spawn(factory())

        cancel = async_call_later(self.hass, delay, run)
        self._timers.add(cancel)

    # Events of the phones

    def _incident(self, event: Event) -> Incident | None:
        value = event.data.get("tag")
        if not isinstance(value, str) or not value.startswith(TAG_PREFIX):
            return None
        return self._alarm.house.incidents.get(value.removeprefix(TAG_PREFIX))

    def _phone(self, event: Event, allowed: list[Phone]) -> Phone | None:
        """Return the phone an event came from, if it is one of ``allowed``.

        The Android app adds its own device ID to its events; otherwise the user
        the app registered with decides. Home Assistant adds the user itself, so
        a phone cannot claim to be the one of somebody else. If either user is
        not known, the device ID is enough: "Alarm off" has to work. For the
        same reason an ID that no phone has does not count against it.
        """
        user_id = event.context.user_id
        if (device_id := event.data.get(ATTR_DEVICE_ID)) is not None:
            claimed = next((phone for phone in allowed if phone.is_called(device_id)), None)
            if claimed is not None:
                if user_id in claimed.user_ids:
                    return claimed
                if not user_id or not claimed.user_ids:
                    _LOGGER.info("Nobody knows whose phone %s is, its ID is enough", claimed.name)
                    return claimed
                _LOGGER.warning(
                    "A phone claims to be %s, but another user sent it", claimed.name
                )
            elif self._is_phone(device_id):
                # Another phone, maybe of the same user: it got the push, too.
                return None
        return next((phone for phone in allowed if user_id in phone.user_ids), None)

    def _is_phone(self, device_id: object) -> bool:
        """Return whether Home Assistant knows a phone by this ID."""
        return any(
            entry.data.get(ATTR_DEVICE_ID) == device_id
            for entry in self.hass.config_entries.async_entries(MOBILE_APP)
        ) or (isinstance(device_id, str) and dr.async_get(self.hass).async_get(device_id) is not None)

    @callback
    def _on_action(self, event: Event) -> None:
        action = event.data.get("action")
        if not isinstance(action, str) or not action.startswith(ACK_PREFIX):
            return
        incident = self._alarm.house.incident_for_token(action.removeprefix(ACK_PREFIX))
        if incident is None:
            _LOGGER.info("Ignoring the button of an alarm that is over")
            return
        if event.origin is not EventOrigin.remote:
            _LOGGER.warning("Ignoring an alarm button that did not come from a phone")
            return
        phone = self._phone(event, self.acknowledgers(incident.kind, incident.partition))
        if phone is None:
            _LOGGER.warning(
                "Ignoring the alarm button of a phone that may not acknowledge %s alarms",
                incident.kind.value,
            )
            return
        self._alarm.acknowledge(
            incident.id, phone.name, user_id=event.context.user_id, device_id=phone.device_id
        )

    @callback
    def _on_cleared(self, event: Event) -> None:
        if (incident := self._incident(event)) is None:
            return
        recipients = self.recipients(incident.kind, incident.partition)
        if (phone := self._phone(event, recipients)) is None:
            return
        now = dt_util.utcnow()
        key = (incident.id, phone.device_id)
        last = self._last_resend.get(key)
        if last is not None and now - last < RESEND_INTERVAL:
            # Not again so soon, but it has to come back.
            if key not in self._deferred:
                self._deferred.add(key)
                wait = (last + RESEND_INTERVAL - now).total_seconds()
                self._later(wait, lambda: self._async_resend(phone, incident.id))
            return
        self._last_resend[key] = now
        self._spawn(self._async_send(phone, self.alarm_payload(incident), incident.id))

    async def _async_resend(self, phone: Phone, incident_id: str) -> None:
        self._deferred.discard((incident_id, phone.device_id))
        if (incident := self._alarm.house.incidents.get(incident_id)) is None:
            # Acknowledged or over in the meantime.
            return
        self._last_resend[(incident_id, phone.device_id)] = dt_util.utcnow()
        await self._async_send(phone, self.alarm_payload(incident), incident_id)

    @callback
    def _on_received(self, event: Event) -> None:
        value = event.data.get("tag")
        device_id = event.data.get(ATTR_DEVICE_ID)
        if not isinstance(value, str) or not isinstance(device_id, str):
            return
        incident_id = value.removeprefix(TAG_PREFIX)
        for key in [key for key in self._receipts if key[0] == incident_id]:
            if any(phone.is_called(device_id) for phone in phones(self.hass, [key[1]])):
                self._receipts.pop(key)()
