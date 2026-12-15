"""Status and commands over MQTT, both off by default.

Per partition, under its topic: ``state`` (retained, the state of its panel),
``command`` and ``command/result``. Disarming and acknowledging always need a
code there. Nothing sent repeats a code or names a person.

The MQTT module is only imported once the MQTT integration is loaded, so
without it nothing is subscribed, not even for a moment.
"""
from __future__ import annotations

from collections.abc import Callable, Coroutine
import json
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_COMPONENT_LOADED
from homeassistant.core import CALLBACK_TYPE, Event, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import slugify

from .const import (
    CONF_CODE_ARM_REQUIRED,
    CONF_MQTT_COMMANDS,
    CONF_MQTT_NAME,
    CONF_MQTT_STATE,
    CONF_MQTT_TOPIC,
    DOMAIN,
    SUBENTRY_PARTITION,
)
from .engine import MAIN, Mode, Status
from .helpers import option
from .users import Right

if TYPE_CHECKING:
    from homeassistant.components.mqtt.models import ReceiveMessage

    from .runtime import HouseAlarm

_LOGGER = logging.getLogger(__name__)

MQTT = "mqtt"
ISSUE_MQTT_MISSING = "mqtt_missing"
ARM = {
    "ARM_HOME": Mode.HOME,
    "ARM_NIGHT": Mode.NIGHT,
    "ARM_AWAY": Mode.AWAY,
    "ARM_VACATION": Mode.VACATION,
}
DISARM = "DISARM"
ACKNOWLEDGE = "ACKNOWLEDGE"
# Longer is no command.
MAX_PAYLOAD = 1024


def _parse(payload: Any) -> tuple[str | None, str | None]:
    """Return command and code of "ARM_AWAY" or {"command": ..., "code": ...}.

    MQTT hands it over as text, decoded as UTF-8.
    """
    if not isinstance(payload, str) or len(payload) > MAX_PAYLOAD:
        return None, None
    text = payload.strip()
    if not text.startswith("{"):
        return text.upper() or None, None
    try:
        data = json.loads(text)
    except ValueError:
        return None, None
    command = data.get("command") if isinstance(data, dict) else None
    code = data.get("code")
    if not isinstance(command, str):
        return None, None
    return command.strip().upper(), None if code is None else str(code)


def unique_name(title: str, taken: set[str]) -> str:
    """Return the topic level of a partition: its name, made unique."""
    base = slugify(title) or "partition"
    name, number = base, 2
    while name in taken:
        name, number = f"{base}_{number}", number + 1
    return name


async def async_clear_mqtt(hass: HomeAssistant, topics: list[str]) -> None:
    """Clear retained states, if MQTT is there to do it."""
    if not topics or MQTT not in hass.config.components:
        return
    from homeassistant.components import mqtt  # noqa: PLC0415

    for topic in topics:
        try:
            await mqtt.async_publish(hass, topic, "", qos=1, retain=True)
        except HomeAssistantError as err:
            _LOGGER.warning("Could not clear %s: %s", topic, err)


@callback
def async_name_partition_topics(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Give older partitions a topic level, so renaming them keeps it."""
    taken = {
        subentry.data[CONF_MQTT_NAME]
        for subentry in entry.subentries.values()
        if CONF_MQTT_NAME in subentry.data
    }
    for subentry in list(entry.subentries.values()):
        if subentry.subentry_type != SUBENTRY_PARTITION or CONF_MQTT_NAME in subentry.data:
            continue
        name = unique_name(subentry.title, taken)
        taken.add(name)
        hass.config_entries.async_update_subentry(
            entry, subentry, data={**subentry.data, CONF_MQTT_NAME: name}
        )


class MqttLink:
    """Publishes the states and follows the commands of all partitions."""

    def __init__(self, alarm: HouseAlarm) -> None:
        """Prepare; ``async_start`` does the work."""
        self.hass = alarm.hass
        self._alarm = alarm
        options = alarm.entry.options
        self._state: bool = option(options, CONF_MQTT_STATE)
        self._commands: bool = option(options, CONF_MQTT_COMMANDS)
        # What was sent last per state topic, also before a restart: what is
        # no longer wanted is cleared.
        self._sent: dict[str, str] = {}
        self._connected = False
        self._unsubs: list[CALLBACK_TYPE] = []
        self._subscriptions: list[Callable[[], None]] = []

    def topics(self) -> dict[str, str]:
        """Return the topic of every partition."""
        base: str = option(self._alarm.entry.options, CONF_MQTT_TOPIC)
        return {
            MAIN: base,
            **{
                key: f"{base}/{subentry.data.get(CONF_MQTT_NAME) or key}"
                for key, subentry in self._alarm.subentries.items()
            },
        }

    @callback
    def async_start(self) -> None:
        """Start once MQTT is there; nothing at all if it is not wanted."""
        on = self._state or self._commands
        if not on and not self._alarm.mqtt_topics:
            ir.async_delete_issue(self.hass, DOMAIN, ISSUE_MQTT_MISSING)
            return
        if MQTT in self.hass.config.components:
            self._attach()
            return
        self._unsubs.append(self.hass.bus.async_listen(EVENT_COMPONENT_LOADED, self._on_loaded))
        if on:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                ISSUE_MQTT_MISSING,
                is_fixable=False,
                severity=ir.IssueSeverity.WARNING,
                translation_key=ISSUE_MQTT_MISSING,
            )

    @callback
    def async_stop(self) -> None:
        """Stop following MQTT; retained states stay."""
        while self._unsubs:
            self._unsubs.pop()()
        self._unsubscribe()
        self._connected = False

    @callback
    def async_update(self) -> None:
        """Send the states that changed."""
        if not self._connected:
            return
        for topic, payload in self._states().items():
            if self._sent.get(topic) != payload:
                self._publish(topic, payload, retain=True)

    # Internals

    @callback
    def _on_loaded(self, event: Event) -> None:
        if event.data.get("component") == MQTT:
            self._attach()

    @callback
    def _attach(self) -> None:
        from homeassistant.components import mqtt  # noqa: PLC0415

        ir.async_delete_issue(self.hass, DOMAIN, ISSUE_MQTT_MISSING)
        self._unsubs.append(mqtt.async_subscribe_connection_status(self.hass, self._on_connection))
        try:
            connected = mqtt.is_connected(self.hass)
        except KeyError:
            # Set up but not started yet: the connection says when.
            return
        if connected:
            self._on_connection(True)

    @callback
    def _on_connection(self, connected: bool) -> None:
        """Start over at every connection: the broker may have lost everything."""
        self._connected = connected
        if not connected:
            return
        self._alarm.entry.async_create_task(self.hass, self._async_subscribe(), "house_alarm mqtt")
        states = self._states()
        for topic in self._alarm.mqtt_topics:
            if topic not in states:
                # A topic that is not used any more: clear its retained state.
                self._publish(topic, "", retain=True)
        self._sent.clear()
        self.async_update()
        self._alarm.mqtt_topics = list(states)
        self._alarm.async_save_soon()

    def _states(self) -> dict[str, str]:
        if not self._state:
            return {}
        partitions = self._alarm.house.partitions
        return {
            f"{topic}/state": partitions[key].status.value
            for key, topic in self.topics().items()
            if key in partitions
        }

    async def _async_subscribe(self) -> None:
        from homeassistant.components import mqtt  # noqa: PLC0415

        self._unsubscribe()
        if not self._commands:
            return
        for partition, topic in self.topics().items():
            self._subscriptions.append(
                await mqtt.async_subscribe(
                    self.hass, f"{topic}/command", self._handler(partition, topic), qos=1
                )
            )

    def _handler(
        self, partition: str, topic: str
    ) -> Callable[[ReceiveMessage], Coroutine[Any, Any, None]]:
        async def async_on_command(msg: ReceiveMessage) -> None:
            await self._async_on_command(partition, topic, msg)

        return async_on_command

    def _unsubscribe(self) -> None:
        while self._subscriptions:
            unsubscribe = self._subscriptions.pop()
            try:
                unsubscribe()
            except HomeAssistantError:
                # MQTT was reloaded meanwhile and has forgotten it already.
                continue

    def _publish(
        self, topic: str, payload: str, *, retain: bool = False, remember: bool = True
    ) -> None:
        from homeassistant.components import mqtt  # noqa: PLC0415

        if retain and remember:
            self._sent[topic] = payload

        async def publish() -> None:
            try:
                await mqtt.async_publish(self.hass, topic, payload, qos=1, retain=retain)
            except HomeAssistantError as err:
                _LOGGER.warning("Could not send to %s: %s", topic, err)

        self._alarm.entry.async_create_task(self.hass, publish(), "house_alarm mqtt")

    async def _async_on_command(self, partition: str, topic: str, msg: ReceiveMessage) -> None:
        if not msg.payload:
            # How a retained message is deleted, also by us below.
            return
        # A command sent retained stays on the broker, code and all, and comes
        # again at every connection. Live subscribers cannot tell it apart, so
        # it is cleared after every command, which arrives here empty.
        self._publish(msg.topic, "", retain=True, remember=False)
        if msg.retain:
            _LOGGER.warning("Ignoring a retained command on %s", msg.topic)
            return
        command, code = _parse(msg.payload)
        # Not what was not understood: a keypad may have sent nothing but the code.
        known = command if command in (*ARM, DISARM, ACKNOWLEDGE) else None
        try:
            result = await self._async_run(partition, command, code)
        except Exception:
            # MQTT would log the message, and the code with it.
            _LOGGER.exception("Command %s on %s failed", known, msg.topic)
            result = "error"
        payload = json.dumps({"command": known, "result": result})
        self._publish(f"{topic}/command/result", payload)

    async def _async_run(self, partition: str, command: str | None, code: str | None) -> str:
        alarm = self._alarm
        try:
            if command in ARM:
                house = alarm.house
                if house.partitions[partition].status in (Status.PENDING, Status.TRIGGERED):
                    # Arming changes nothing then: disarm or acknowledge first.
                    return "not_now"
                user = None
                # The house takes the partitions along that follow it.
                changed = [partition] + (
                    [key for key, e in house.partitions.items() if e.config.follows]
                    if partition == MAIN
                    else []
                )
                if any(house.partitions[key].status is not Status.DISARMED for key in changed):
                    # Another mode leaves sensors out: as much as disarming.
                    if not alarm.code_required:
                        return "no_codes"
                    user = await alarm.async_check_code(code, Right.DISARM, changed)
                elif option(alarm.entry.options, CONF_CODE_ARM_REQUIRED) and alarm.code_required:
                    user = await alarm.async_check_code(code, Right.ARM, [partition])
                alarm.arm(ARM[command], partition, user)
            elif command in (DISARM, ACKNOWLEDGE):
                if not alarm.code_required:
                    # Nobody on the broker may disarm without one.
                    return "no_codes"
                right = Right.DISARM if command == DISARM else Right.ACKNOWLEDGE
                if (user := await alarm.async_check_code(code, right, [partition])) is None:
                    return "no_codes"
                if command == DISARM:
                    alarm.disarm(partition, user)
                else:
                    alarm.acknowledge(None, user.name, partitions=[partition])
            else:
                return "unknown_command"
        except ServiceValidationError as err:
            return err.translation_key or "error"
        return "ok"
