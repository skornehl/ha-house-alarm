"""Entity references, names, presence and the engine configuration."""
from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from datetime import time, timedelta
from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_RESTORED,
    STATE_HOME,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.util import dt as dt_util

from .const import (
    ARMED_BY_MAIN,
    CONF_ARMED_BY,
    CONF_AWAY_ENTRY_DELAY,
    CONF_AWAY_EXIT_DELAY,
    CONF_CONFIRM_GROUPS,
    CONF_COUNT,
    CONF_FAULT_DELAY,
    CONF_HOME_ENTRY_DELAY,
    CONF_HOME_EXIT_DELAY,
    CONF_HOME_WINDOW_END,
    CONF_HOME_WINDOW_LOCK,
    CONF_HOME_WINDOW_START,
    CONF_LOCK,
    CONF_LOCK_WHEN_ARMING,
    CONF_OUTAGE_ALARM,
    CONF_SENSOR_MODES,
    CONF_SENSORS,
    CONF_STRICT_UNLOCK,
    CONF_TEST_MODE_DURATION,
    CONF_WINDOW,
    DEFAULT_OPTIONS,
    DOMAIN,
    ENDS,
    HAZARDS,
    LATER_KINDS,
    MAX_DURATIONS,
    ROLE_OPTIONS,
    SIREN_DURATIONS,
    SIRENS,
    TITLE,
)
from .engine import (
    ROLE_KIND,
    ConfirmGroup,
    EndPolicy,
    EngineConfig,
    Kind,
    KindSettings,
    LockState,
    Mode,
    ModeSettings,
    Role,
    SensorState,
)

LOCK_STATES: Mapping[str, LockState] = {
    "locked": LockState.LOCKED,
    "unlocked": LockState.UNLOCKED,
    # Unlatched: the door can be opened.
    "open": LockState.UNLOCKED,
    "jammed": LockState.JAMMED,
    STATE_UNAVAILABLE: LockState.UNAVAILABLE,
    STATE_UNKNOWN: LockState.UNAVAILABLE,
}


# Device classes of sensors that go off again on their own. One without a class
# may be a window, so it is not among them.
SELF_CLEARING = {
    BinarySensorDeviceClass.MOTION,
    BinarySensorDeviceClass.MOVING,
    BinarySensorDeviceClass.OCCUPANCY,
    BinarySensorDeviceClass.PRESENCE,
    BinarySensorDeviceClass.SOUND,
    BinarySensorDeviceClass.VIBRATION,
}


def option(options: Mapping[str, Any], key: str) -> Any:
    """Return an option or its default."""
    return options.get(key, DEFAULT_OPTIONS.get(key))


def kinds(options: Mapping[str, Any]) -> list[Kind]:
    """Return the kinds that have settings and entities.

    The ones that came later only once a sensor is picked, so an update adds
    nothing to a house without them.
    """
    picked = {ROLE_KIND[role] for role, key in ROLE_OPTIONS.items() if option(options, key)}
    return [kind for kind in Kind if kind not in LATER_KINDS or kind in picked]


def stored_id(registry: er.EntityRegistry, entity_id: str) -> str:
    """Return the registry ID of an entity, or the entity ID if it has none."""
    entry = registry.async_get(entity_id)
    return entry.id if entry is not None else entity_id


def stored_ids(registry: er.EntityRegistry, entity_ids: Iterable[str]) -> list[str]:
    """Return the registry IDs of entities (see ``stored_id``)."""
    return [stored_id(registry, entity_id) for entity_id in entity_ids]


def resolve(registry: er.EntityRegistry, stored: str) -> str | None:
    """Return the current entity ID of a stored reference."""
    return er.async_resolve_entity_id(registry, stored)


def lock_state(state: State | None) -> LockState | None:
    """Map a lock state; ``None`` for locking/unlocking (wait for the result)."""
    if state is None:
        return LockState.UNAVAILABLE
    return LOCK_STATES.get(state.state)


def sensor_state(state: State | None) -> SensorState:
    """Map a binary sensor state."""
    if state is None or state.state not in ("on", "off"):
        return SensorState.UNAVAILABLE
    return SensorState.OPEN if state.state == STATE_ON else SensorState.CLOSED


def is_unloaded(state: State | None) -> bool:
    """Return whether a sensor is gone because its integration is not loaded.

    Home Assistant marks the states it writes at the start and while an
    integration reloads as restored.
    """
    return state is None or bool(state.attributes.get(ATTR_RESTORED))


def is_present(state: State | None, home_ssids: Iterable[str]) -> bool:
    """Return whether a person or another presence source says "at home".

    Unknown and unavailable count as away.
    """
    if state is None:
        return False
    if state.domain in ("person", "device_tracker"):
        return state.state == STATE_HOME
    if state.domain == "binary_sensor":
        return state.state == STATE_ON
    # A Wi-Fi sensor of the companion app: connected to a home network.
    return state.state in set(home_ssids)


def house_name(hass: HomeAssistant, entry: ConfigEntry) -> str:
    """Return what the user calls the house, the main partition.

    It has the name of its device, unless the user gave the entry another one.
    """
    if entry.title != TITLE:
        return entry.title
    house = (DOMAIN, entry.entry_id)
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return next(
        (d.name_by_user or d.name or TITLE for d in devices if house in d.identifiers), TITLE
    )


@dataclass(frozen=True, slots=True)
class Place:
    """Where an entity is and what it is called, for texts."""

    room: str | None
    name: str


def describe(hass: HomeAssistant, entity_id: str) -> Place:
    """Return the room and the name of an entity.

    The room is the area of the entity, else the one of its device. The name is
    the device name (what people call the window), else the entity's name.
    """
    entry = er.async_get(hass).async_get(entity_id)
    device = None
    if entry is not None and entry.device_id:
        device = dr.async_get(hass).async_get(entry.device_id)
    area_id = (entry.area_id if entry else None) or (device.area_id if device else None)
    area = ar.async_get(hass).async_get_area(area_id) if area_id else None
    if device is not None:
        name = device.name_by_user or device.name or entity_id
    elif (state := hass.states.get(entity_id)) is not None:
        name = state.name
    else:
        name = entity_id
    return Place(area.name if area else None, name)


def _sensor_settings(hass: HomeAssistant, options: Mapping[str, Any]) -> dict[str, Any]:
    """Return the part of the engine configuration every partition has.

    Sensors are keyed by their stored reference, so renaming them does not
    lose their state.
    """
    registry = er.async_get(hass)
    sensors: dict[str, Role] = {}
    groups: dict[str, str] = {}
    self_clearing: set[str] = set()
    for role, key in ROLE_OPTIONS.items():
        for stored in options.get(key, ()):
            sensors[stored] = role
            entity_id = resolve(registry, stored)
            entry = registry.async_get(entity_id) if entity_id else None
            if entry is not None and entry.device_id:
                groups[stored] = entry.device_id
            device_class = entry and (entry.device_class or entry.original_device_class)
            if not device_class and entity_id and (state := hass.states.get(entity_id)):
                device_class = state.attributes.get(ATTR_DEVICE_CLASS)
            if device_class in SELF_CLEARING:
                self_clearing.add(stored)
    return {
        "sensors": sensors,
        "groups": groups,
        "sensor_modes": sensor_modes(options),
        "self_clearing": frozenset(self_clearing),
        "outage_alarm": frozenset(option(options, CONF_OUTAGE_ALARM)),
        "confirm_groups": tuple(
            ConfirmGroup(
                frozenset(group[CONF_SENSORS]),
                group[CONF_COUNT],
                timedelta(seconds=group[CONF_WINDOW]),
            )
            for group in options.get(CONF_CONFIRM_GROUPS, [])
        ),
        "home": ModeSettings(
            exit_delay=timedelta(seconds=option(options, CONF_HOME_EXIT_DELAY)),
            entry_delay=timedelta(seconds=option(options, CONF_HOME_ENTRY_DELAY)),
        ),
        "away": ModeSettings(
            exit_delay=timedelta(seconds=option(options, CONF_AWAY_EXIT_DELAY)),
            entry_delay=timedelta(seconds=option(options, CONF_AWAY_ENTRY_DELAY)),
        ),
    }


def _siren_duration(options: Mapping[str, Any], kind: Kind) -> timedelta:
    return timedelta(seconds=option(options, SIREN_DURATIONS[kind]))


def engine_config(hass: HomeAssistant, options: Mapping[str, Any]) -> EngineConfig:
    """Build the configuration of the main partition from the options."""
    return EngineConfig(
        **_sensor_settings(hass, options),
        lock=options[CONF_LOCK],
        kinds={
            Kind.INTRUSION: KindSettings(siren_duration=_siren_duration(options, Kind.INTRUSION)),
            **{
                kind: KindSettings(
                    end_policy=EndPolicy(option(options, ENDS[kind])),
                    max_duration=timedelta(minutes=option(options, MAX_DURATIONS[kind])),
                    siren=option(options, SIRENS[kind]),
                    siren_duration=_siren_duration(options, kind),
                )
                for kind in HAZARDS
            },
        },
        strict_unlock=option(options, CONF_STRICT_UNLOCK),
        fault_delay=timedelta(minutes=option(options, CONF_FAULT_DELAY)),
        test_mode_duration=timedelta(minutes=option(options, CONF_TEST_MODE_DURATION)),
        home_window=home_window(options),
        time_zone=dt_util.get_default_time_zone(),
        lock_when_arming=option(options, CONF_LOCK_WHEN_ARMING),
        lock_at_window=option(options, CONF_HOME_WINDOW_LOCK),
    )


def partition_configs(
    hass: HomeAssistant, main: EngineConfig, subentries: Mapping[str, ConfigSubentry]
) -> dict[str, EngineConfig]:
    """Build the configurations of the further partitions.

    One that follows the main partition shares its lock, its home window and
    strict unlocking; one armed by hand knows none of them.
    """
    return {
        key: EngineConfig(
            **_sensor_settings(hass, subentry.data),
            lock=main.lock if follows else "",
            kinds={Kind.INTRUSION: main.kind_settings(Kind.INTRUSION)},
            follows=follows,
            strict_unlock=main.strict_unlock and follows,
            home_window=main.home_window if follows else None,
            fault_delay=main.fault_delay,
            time_zone=main.time_zone,
        )
        for key, subentry in subentries.items()
        for follows in [subentry.data.get(CONF_ARMED_BY, ARMED_BY_MAIN) == ARMED_BY_MAIN]
    }


def sensor_modes(options: Mapping[str, Any]) -> dict[str, frozenset[Mode]]:
    """Return the modes of the intrusion sensors that differ from their role."""
    return {
        stored: frozenset(Mode(mode) for mode in modes)
        for stored, modes in options.get(CONF_SENSOR_MODES, {}).items()
    }


def home_window(options: Mapping[str, Any]) -> tuple[time, time] | None:
    """Return the home window, or None when it is not set."""
    start = options.get(CONF_HOME_WINDOW_START)
    end = options.get(CONF_HOME_WINDOW_END)
    if not start or not end:
        return None
    return time.fromisoformat(start), time.fromisoformat(end)
