"""The entities of the House Alarm device."""
from __future__ import annotations

from datetime import timedelta

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.house_alarm.const import (
    CONF_ENTRY_SENSORS,
    CONF_INTRUSION_RECIPIENTS,
    CONF_SIREN,
)
from custom_components.house_alarm.engine import Kind, LockState, Mode, SensorState
from custom_components.house_alarm.helpers import (
    describe,
    is_present,
    lock_state,
    sensor_state,
)
from homeassistant.components.alarm_control_panel import DOMAIN as PANEL_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_ALARM_ARM_AWAY,
    SERVICE_ALARM_ARM_HOME,
    SERVICE_ALARM_ARM_NIGHT,
    SERVICE_ALARM_ARM_VACATION,
    SERVICE_ALARM_DISARM,
    SERVICE_ALARM_TRIGGER,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant, ServiceCall, State
from homeassistant.util import dt as dt_util

from .conftest import (
    DOOR,
    LOCK,
    SIREN,
    SMOKE,
    WATER,
    WINDOW_A,
    WINDOW_B,
    TestPhone,
    entity,
    make_options,
    setup_alarm,
)


async def _set(hass: HomeAssistant, entity_id: str, state: str) -> None:
    old = hass.states.get(entity_id)
    hass.states.async_set(entity_id, state, old.attributes if old else None)
    await hass.async_block_till_done()


async def _later(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float
) -> None:
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def _state(hass: HomeAssistant, platform: str, key: str) -> State:
    state = hass.states.get(entity(hass, platform, key))
    assert state is not None
    return state


async def _panel(hass: HomeAssistant, service: str) -> None:
    await hass.services.async_call(
        PANEL_DOMAIN,
        service,
        {ATTR_ENTITY_ID: entity(hass, "alarm_control_panel", "panel")},
        blocking=True,
    )


async def test_panel(hass: HomeAssistant, alarm_entry: MockConfigEntry) -> None:
    panel = entity(hass, "alarm_control_panel", "panel")
    assert panel == "alarm_control_panel.house_alarm"
    assert hass.states.get(panel).state == "disarmed"  # type: ignore[union-attr]

    await _panel(hass, SERVICE_ALARM_ARM_HOME)
    assert hass.states.get(panel).state == "armed_home"  # type: ignore[union-attr]
    assert _state(hass, "sensor", "status").state == "armed_home"
    await _panel(hass, SERVICE_ALARM_ARM_AWAY)
    assert hass.states.get(panel).state == "armed_away"  # type: ignore[union-attr]

    await _panel(hass, SERVICE_ALARM_TRIGGER)
    assert hass.states.get(panel).state == "triggered"  # type: ignore[union-attr]
    event = _state(hass, "event", "alarm")
    assert event.attributes["event_type"] == "intrusion"
    assert event.attributes["mode"] == "away"
    assert event.attributes["manual"] is True
    assert event.attributes["room"] is None
    assert event.attributes["sensors"] == []
    # Raised by hand: no sensor to name.
    assert _state(hass, "sensor", "last_trigger").state == STATE_UNKNOWN
    assert _state(hass, "sensor", "last_alarm").state != STATE_UNKNOWN

    await _panel(hass, SERVICE_ALARM_DISARM)
    assert hass.states.get(panel).state == "disarmed"  # type: ignore[union-attr]
    event = _state(hass, "event", "alarm")
    assert event.attributes["event_type"] == "ended"
    assert event.attributes["reason"] == "disarmed"


@pytest.mark.parametrize(
    ("service", "status", "siren_calls", "title"),
    [
        (SERVICE_ALARM_ARM_NIGHT, "armed_night", 0, "🕵️ Possible break-in: Kitchen"),
        (SERVICE_ALARM_ARM_VACATION, "armed_vacation", 1, "🚔 BREAK-IN: Kitchen"),
    ],
)
async def test_night_and_vacation(
    hass: HomeAssistant,
    house: dict[str, str],
    siren: dict[str, list[ServiceCall]],
    phones: dict[str, TestPhone],
    freezer: FrozenDateTimeFactory,
    service: str,
    status: str,
    siren_calls: int,
    title: str,
) -> None:
    phone = phones["a"]
    options = make_options(
        house, **{CONF_SIREN: SIREN, CONF_INTRUSION_RECIPIENTS: [phone.device_id]}
    )
    await setup_alarm(hass, options)
    await _panel(hass, service)
    await _later(hass, freezer, 31)
    assert _state(hass, "alarm_control_panel", "panel").state == status
    assert _state(hass, "sensor", "status").state == status

    # Siren switch and texts of home or away; the event names the mode.
    await _set(hass, WINDOW_B, "on")
    assert phone.calls[-1].data["title"] == title
    assert len(siren["turn_on"]) == siren_calls
    event = _state(hass, "event", "alarm")
    assert event.attributes["mode"] == status.removeprefix("armed_")


async def test_alarm_sensors_and_event(
    hass: HomeAssistant, alarm_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    assert _state(hass, "sensor", "last_trigger").state == STATE_UNKNOWN
    assert _state(hass, "sensor", "last_alarm").state == STATE_UNKNOWN

    # Open while disarmed: shown, and named in the arming warning.
    await _set(hass, WINDOW_A, "on")
    open_sensors = _state(hass, "binary_sensor", "open_sensors")
    assert open_sensors.state == STATE_ON
    assert open_sensors.attributes["sensors"] == [WINDOW_A]
    await _set(hass, WINDOW_A, "off")
    assert _state(hass, "binary_sensor", "open_sensors").state == STATE_OFF

    await _set(hass, LOCK, "locked")
    await _later(hass, freezer, 31)
    await _set(hass, WINDOW_B, "on")
    assert _state(hass, "binary_sensor", "alarm").state == STATE_ON
    assert _state(hass, "binary_sensor", "intrusion_alarm").state == STATE_ON
    assert _state(hass, "binary_sensor", "water_alarm").state == STATE_OFF
    # Room from the device's area, name from the device.
    assert _state(hass, "sensor", "last_trigger").state == "Kitchen – Kitchen window"
    event = _state(hass, "event", "alarm")
    assert event.attributes["event_type"] == "intrusion"
    assert event.attributes["entity_id"] == WINDOW_B
    assert event.attributes["room"] == "Kitchen"
    assert event.attributes["sensor"] == "Kitchen window"

    alarm_entry.runtime_data.acknowledge(None, "Person A")
    await hass.async_block_till_done()
    event = _state(hass, "event", "alarm")
    assert event.attributes["event_type"] == "acknowledged"
    assert event.attributes["by"] == "Person A"
    assert _state(hass, "sensor", "status").state == "acknowledged"
    assert _state(hass, "binary_sensor", "alarm").state == STATE_OFF


async def test_water_and_smoke(hass: HomeAssistant, alarm_entry: MockConfigEntry) -> None:
    await _set(hass, WATER, "on")
    assert _state(hass, "binary_sensor", "water_alarm").state == STATE_ON
    # Room from the entity's own area.
    assert _state(hass, "sensor", "last_trigger").state == "Utility room – Washing machine sensor"
    assert _state(hass, "event", "alarm").attributes["event_type"] == "water"
    # Water ends with the button only.
    await _set(hass, WATER, "off")
    assert _state(hass, "binary_sensor", "water_alarm").state == STATE_ON

    await _set(hass, SMOKE, "on")
    assert _state(hass, "binary_sensor", "smoke_alarm").state == STATE_ON
    # No device and no area: the entity's name.
    assert _state(hass, "sensor", "last_trigger").state == "test_smoke"
    # Smoke ends on its own when it clears.
    await _set(hass, SMOKE, "off")
    assert _state(hass, "binary_sensor", "smoke_alarm").state == STATE_OFF
    event = _state(hass, "event", "alarm")
    assert event.attributes["event_type"] == "ended"
    assert event.attributes["kind"] == "smoke"
    assert event.attributes["reason"] == "cleared"
    assert alarm_entry.runtime_data.engine.active(Kind.WATER) is not None


async def test_switches(
    hass: HomeAssistant, alarm_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    engine = alarm_entry.runtime_data.engine
    home = entity(hass, "switch", "siren_home")
    away = entity(hass, "switch", "siren_away")
    test_mode = entity(hass, "switch", "test_mode")
    assert hass.states.get(home).state == STATE_OFF  # type: ignore[union-attr]
    assert hass.states.get(away).state == STATE_ON  # type: ignore[union-attr]

    await hass.services.async_call("switch", SERVICE_TURN_ON, {ATTR_ENTITY_ID: home}, blocking=True)
    await hass.services.async_call("switch", SERVICE_TURN_OFF, {ATTR_ENTITY_ID: away}, blocking=True)
    assert engine.siren_enabled == {Mode.HOME: True, Mode.AWAY: False}
    assert hass.states.get(home).state == STATE_ON  # type: ignore[union-attr]
    assert hass.states.get(away).state == STATE_OFF  # type: ignore[union-attr]

    assert hass.states.get(test_mode).attributes["ends"] is None  # type: ignore[union-attr]
    await hass.services.async_call(
        "switch", SERVICE_TURN_ON, {ATTR_ENTITY_ID: test_mode}, blocking=True
    )
    state = hass.states.get(test_mode)
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes["ends"] == (dt_util.utcnow() + timedelta(minutes=60)).isoformat()
    # It switches itself off.
    await _later(hass, freezer, 60 * 60 + 1)
    assert hass.states.get(test_mode).state == STATE_OFF  # type: ignore[union-attr]

    await hass.services.async_call(
        "switch", SERVICE_TURN_ON, {ATTR_ENTITY_ID: test_mode}, blocking=True
    )
    await hass.services.async_call(
        "switch", SERVICE_TURN_OFF, {ATTR_ENTITY_ID: test_mode}, blocking=True
    )
    assert hass.states.get(test_mode).state == STATE_OFF  # type: ignore[union-attr]


async def test_new_sensor_while_armed_is_bypassed(
    hass: HomeAssistant, house: dict[str, str], freezer: FrozenDateTimeFactory
) -> None:
    # The door is added in the options while armed and already open.
    entry = await setup_alarm(hass, make_options(house, **{CONF_ENTRY_SENSORS: []}))
    await _set(hass, LOCK, "locked")
    await _later(hass, freezer, 31)
    await _set(hass, DOOR, "on")
    hass.config_entries.async_update_entry(
        entry, options={**entry.options, CONF_ENTRY_SENSORS: [house[DOOR]]}
    )
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    engine = entry.runtime_data.engine
    assert engine.status.value == "armed_away"
    assert house[DOOR] in engine.bypassed
    # Closing and opening again is an alarm.
    await _set(hass, DOOR, "off")
    await _set(hass, DOOR, "on")
    assert engine.status.value == "pending"


def test_helpers_without_state(hass: HomeAssistant) -> None:
    assert lock_state(None) is LockState.UNAVAILABLE
    assert lock_state(State(LOCK, "locking")) is None
    assert lock_state(State(LOCK, "open")) is LockState.UNLOCKED
    assert sensor_state(None) is SensorState.UNAVAILABLE
    assert sensor_state(State(DOOR, "unknown")) is SensorState.UNAVAILABLE
    assert is_present(None, []) is False
    assert is_present(State("device_tracker.test_phone", "home"), []) is True
    assert is_present(State("binary_sensor.test_presence", "on"), []) is True
    assert is_present(State("binary_sensor.test_presence", "off"), []) is False
    place = describe(hass, "binary_sensor.test_nothing")
    assert place.room is None
    assert place.name == "binary_sensor.test_nothing"
