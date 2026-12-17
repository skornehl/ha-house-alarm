"""Constants for House Alarm."""
from __future__ import annotations

from typing import Any, Final

from .engine import EndPolicy, Kind, Mode, Role

DOMAIN: Final = "house_alarm"
TITLE: Final = "House Alarm"

# Options. Entities are stored as entity registry IDs where they have one,
# so renaming an entity does not break the configuration.
CONF_LOCK: Final = "lock"
CONF_PERSONS: Final = "persons"
CONF_PRESENCE_SOURCES: Final = "presence_sources"
CONF_HOME_SSIDS: Final = "home_ssids"
CONF_ENTRY_SENSORS: Final = "entry_sensors"
CONF_PERIMETER_SENSORS: Final = "perimeter_sensors"
CONF_INTERIOR_SENSORS: Final = "interior_sensors"
CONF_WATER_SENSORS: Final = "water_sensors"
CONF_SMOKE_SENSORS: Final = "smoke_sensors"
CONF_CARBON_MONOXIDE_SENSORS: Final = "carbon_monoxide_sensors"
CONF_GAS_SENSORS: Final = "gas_sensors"
CONF_HEAT_SENSORS: Final = "heat_sensors"
# Intrusion sensor -> modes it counts in; only those that differ from their role.
CONF_SENSOR_MODES: Final = "sensor_modes"
# Intrusion sensors that raise an alarm when they stop answering while armed.
CONF_OUTAGE_ALARM: Final = "outage_alarm_sensors"
# Confirmation groups: [{"sensors": [...], "count": 2, "window": 60 (seconds)}].
CONF_CONFIRM_GROUPS: Final = "confirm_groups"
CONF_SENSORS: Final = "sensors"
CONF_COUNT: Final = "count"
CONF_WINDOW: Final = "window"
MAX_CONFIRM_GROUPS: Final = 3

# Further partitions are sub-entries with the option names of the house for
# their sensors, delays and phones, plus this: "main" follows the main
# partition, "hand" is only armed by hand.
SUBENTRY_PARTITION: Final = "partition"
CONF_ARMED_BY: Final = "armed_by"
ARMED_BY_MAIN: Final = "main"
ARMED_BY_HAND: Final = "hand"
# Seconds.
CONF_HOME_EXIT_DELAY: Final = "home_exit_delay"
CONF_HOME_ENTRY_DELAY: Final = "home_entry_delay"
CONF_AWAY_EXIT_DELAY: Final = "away_exit_delay"
CONF_AWAY_ENTRY_DELAY: Final = "away_entry_delay"
CONF_STRICT_UNLOCK: Final = "strict_unlock"
# Local times "HH:MM:SS"; both empty: no home window.
CONF_HOME_WINDOW_START: Final = "home_window_start"
CONF_HOME_WINDOW_END: Final = "home_window_end"
# House Alarm has the door locked: when it is armed, when the home window starts.
CONF_LOCK_WHEN_ARMING: Final = "lock_when_arming"
CONF_HOME_WINDOW_LOCK: Final = "home_window_lock"
# Minutes.
CONF_FAULT_DELAY: Final = "fault_delay"
CONF_TEST_MODE_DURATION: Final = "test_mode_duration"
CONF_WATER_END: Final = "water_end"
CONF_WATER_MAX_DURATION: Final = "water_max_duration"
CONF_SMOKE_END: Final = "smoke_end"
CONF_SMOKE_MAX_DURATION: Final = "smoke_max_duration"
CONF_WATER_SIREN: Final = "water_siren"
CONF_SMOKE_SIREN: Final = "smoke_siren"
# Push: mobile_app devices (device registry IDs) per kind; who may acknowledge
# (empty: every recipient of the kind).
CONF_INTRUSION_RECIPIENTS: Final = "intrusion_recipients"
CONF_WATER_RECIPIENTS: Final = "water_recipients"
CONF_SMOKE_RECIPIENTS: Final = "smoke_recipients"
CONF_INTRUSION_ACKNOWLEDGERS: Final = "intrusion_acknowledgers"
CONF_WATER_ACKNOWLEDGERS: Final = "water_acknowledgers"
CONF_SMOKE_ACKNOWLEDGERS: Final = "smoke_acknowledgers"
# Android delivery receipts; seconds to wait for one.
CONF_CONFIRMATION: Final = "confirmation"
CONF_CONFIRMATION_TIMEOUT: Final = "confirmation_timeout"
# Kinds whose alarm push sounds on a muted iPhone as well.
CONF_CRITICAL: Final = "critical_alarms"
# Siren (durations in seconds, volume in percent) and a script per kind.
CONF_SIREN: Final = "siren"
CONF_SIREN_TONE: Final = "siren_tone"
CONF_SIREN_VOLUME: Final = "siren_volume"
CONF_INTRUSION_SIREN_DURATION: Final = "intrusion_siren_duration"
CONF_WATER_SIREN_DURATION: Final = "water_siren_duration"
CONF_SMOKE_SIREN_DURATION: Final = "smoke_siren_duration"
CONF_INTRUSION_SCRIPT: Final = "intrusion_script"
CONF_WATER_SCRIPT: Final = "water_script"
CONF_SMOKE_SCRIPT: Final = "smoke_script"
# Panel code: salted PBKDF2 hash (see code.py), never the code itself, and
# whether it is a number (for the keypad).
CONF_CODE_HASH: Final = "code_hash"
CONF_CODE_FORMAT: Final = "code_format"
# Every user is a sub-entry with these two and what it may do where. In the
# options they are a copy for older versions; "code_user" says whose.
SUBENTRY_USER: Final = "user"
CONF_ENABLED: Final = "enabled"
CONF_RIGHTS: Final = "rights"
CONF_PARTITIONS: Final = "partitions"
ALL_PARTITIONS: Final = "all"
CONF_CODE_USER: Final = "code_user"
CONF_CODE_ARM_REQUIRED: Final = "code_arm_required"
# In the data of the entry, not in the options: the gear of the integration opens
# the settings page. Switched off, it opens the dialog as before.
CONF_SETTINGS_PAGE: Final = "settings_page"
# MQTT: both off by default. The topic is the one of the main partition; a
# further partition adds its own level, set once so renaming keeps it.
CONF_MQTT_STATE: Final = "mqtt_state"
CONF_MQTT_COMMANDS: Final = "mqtt_commands"
CONF_MQTT_TOPIC: Final = "mqtt_topic"
CONF_MQTT_NAME: Final = "mqtt_name"

# Always armed: everything but break-ins.
HAZARDS: Final = tuple(kind for kind in Kind if kind is not Kind.INTRUSION)
# Added later than the others: their settings and entities only show up once a
# sensor is picked, and without phones of their own they use other ones.
LATER_KINDS: Final = (Kind.CARBON_MONOXIDE, Kind.GAS, Kind.HEAT)
PHONES_INSTEAD: Final = (Kind.SMOKE, Kind.INTRUSION)

# Option names per kind.
RECIPIENTS: Final = {kind: f"{kind.value}_recipients" for kind in Kind}
ACKNOWLEDGERS: Final = {kind: f"{kind.value}_acknowledgers" for kind in Kind}
SIREN_DURATIONS: Final = {kind: f"{kind.value}_siren_duration" for kind in Kind}
SCRIPTS: Final = {kind: f"{kind.value}_script" for kind in Kind}
ENDS: Final = {kind: f"{kind.value}_end" for kind in HAZARDS}
MAX_DURATIONS: Final = {kind: f"{kind.value}_max_duration" for kind in HAZARDS}
SIRENS: Final = {kind: f"{kind.value}_siren" for kind in HAZARDS}
# Push texts that can be changed: "<key>_title" and "<key>_message".
TEXT_KEYS: Final[dict[Kind, tuple[str, ...]]] = {
    Kind.INTRUSION: ("intrusion_home", "intrusion_away"),
    **{kind: (kind.value,) for kind in HAZARDS},
}
TEST_SIREN_DURATION: Final = 15

ROLE_OPTIONS: Final[dict[Role, str]] = {
    Role.ENTRY: CONF_ENTRY_SENSORS,
    Role.PERIMETER: CONF_PERIMETER_SENSORS,
    Role.INTERIOR: CONF_INTERIOR_SENSORS,
    Role.WATER: CONF_WATER_SENSORS,
    Role.SMOKE: CONF_SMOKE_SENSORS,
    Role.CARBON_MONOXIDE: CONF_CARBON_MONOXIDE_SENSORS,
    Role.GAS: CONF_GAS_SENSORS,
    Role.HEAT: CONF_HEAT_SENSORS,
}

# Fields of the options step: intrusion sensors that do not count in a mode.
NOT_ARMED: Final[dict[Mode, str]] = {mode: f"not_armed_{mode.value}" for mode in Mode}

DEFAULT_OPTIONS: Final[dict[str, Any]] = {
    CONF_PERSONS: [],
    CONF_PRESENCE_SOURCES: [],
    CONF_HOME_SSIDS: [],
    CONF_ENTRY_SENSORS: [],
    CONF_PERIMETER_SENSORS: [],
    CONF_INTERIOR_SENSORS: [],
    CONF_WATER_SENSORS: [],
    CONF_SMOKE_SENSORS: [],
    CONF_OUTAGE_ALARM: [],
    CONF_HOME_EXIT_DELAY: 0,
    CONF_HOME_ENTRY_DELAY: 0,
    CONF_AWAY_EXIT_DELAY: 30,
    CONF_AWAY_ENTRY_DELAY: 30,
    CONF_STRICT_UNLOCK: False,
    CONF_LOCK_WHEN_ARMING: False,
    CONF_HOME_WINDOW_LOCK: False,
    CONF_FAULT_DELAY: 5,
    CONF_TEST_MODE_DURATION: 60,
    CONF_WATER_END: EndPolicy.BUTTON.value,
    CONF_WATER_MAX_DURATION: 15,
    CONF_SMOKE_END: EndPolicy.AUTO.value,
    CONF_SMOKE_MAX_DURATION: 15,
    CONF_WATER_SIREN: True,
    CONF_SMOKE_SIREN: True,
    CONF_INTRUSION_RECIPIENTS: [],
    CONF_WATER_RECIPIENTS: [],
    CONF_SMOKE_RECIPIENTS: [],
    CONF_INTRUSION_ACKNOWLEDGERS: [],
    CONF_WATER_ACKNOWLEDGERS: [],
    CONF_SMOKE_ACKNOWLEDGERS: [],
    CONF_CONFIRMATION: False,
    CONF_CONFIRMATION_TIMEOUT: 60,
    CONF_CRITICAL: [],
    CONF_MQTT_STATE: False,
    CONF_MQTT_COMMANDS: False,
    CONF_MQTT_TOPIC: "house_alarm",
    CONF_INTRUSION_SIREN_DURATION: 180,
    CONF_WATER_SIREN_DURATION: 180,
    CONF_SMOKE_SIREN_DURATION: 900,
    # Dangerous and not gone with the next reading: only the button ends them.
    **{
        key: value
        for kind in LATER_KINDS
        for key, value in {
            f"{kind.value}_sensors": [],
            RECIPIENTS[kind]: [],
            ACKNOWLEDGERS[kind]: [],
            ENDS[kind]: EndPolicy.BUTTON.value,
            MAX_DURATIONS[kind]: 15,
            SIRENS[kind]: True,
            SIREN_DURATIONS[kind]: 900,
        }.items()
    },
}

PARTITION_DEFAULTS: Final[dict[str, Any]] = {
    CONF_ARMED_BY: ARMED_BY_MAIN,
    **{
        key: DEFAULT_OPTIONS[key]
        for key in (
            CONF_ENTRY_SENSORS,
            CONF_PERIMETER_SENSORS,
            CONF_INTERIOR_SENSORS,
            CONF_OUTAGE_ALARM,
            CONF_HOME_EXIT_DELAY,
            CONF_HOME_ENTRY_DELAY,
            CONF_AWAY_EXIT_DELAY,
            CONF_AWAY_ENTRY_DELAY,
            CONF_INTRUSION_RECIPIENTS,
            CONF_INTRUSION_ACKNOWLEDGERS,
        )
    },
}

# Bus events for automations.
EVENT_TRIGGERED: Final = f"{DOMAIN}_triggered"
EVENT_ACKNOWLEDGED: Final = f"{DOMAIN}_acknowledged"
EVENT_ENDED: Final = f"{DOMAIN}_ended"
EVENT_OPEN_SENSORS: Final = f"{DOMAIN}_open_sensors"
EVENT_FAULT: Final = f"{DOMAIN}_fault"
EVENT_UNCONFIRMED: Final = f"{DOMAIN}_unconfirmed"
EVENT_NOT_LOCKED: Final = f"{DOMAIN}_not_locked"

# Panel states plus "acknowledged" (armed again after an alarm) and "standby"
# (door locked, someone at home outside the home window).
STATUS_OPTIONS: Final = [
    "disarmed",
    "arming",
    "armed_home",
    "armed_night",
    "armed_away",
    "armed_vacation",
    "pending",
    "triggered",
    "acknowledged",
    "standby",
]
