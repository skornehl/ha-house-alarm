"""Constants for House Alarm."""
from __future__ import annotations

from typing import Any, Final

from .engine import EndPolicy, Role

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
# Seconds.
CONF_HOME_EXIT_DELAY: Final = "home_exit_delay"
CONF_HOME_ENTRY_DELAY: Final = "home_entry_delay"
CONF_AWAY_EXIT_DELAY: Final = "away_exit_delay"
CONF_AWAY_ENTRY_DELAY: Final = "away_entry_delay"
CONF_STRICT_UNLOCK: Final = "strict_unlock"
# Minutes.
CONF_FAULT_DELAY: Final = "fault_delay"
CONF_TEST_MODE_DURATION: Final = "test_mode_duration"
CONF_WATER_END: Final = "water_end"
CONF_WATER_MAX_DURATION: Final = "water_max_duration"
CONF_SMOKE_END: Final = "smoke_end"
CONF_SMOKE_MAX_DURATION: Final = "smoke_max_duration"
CONF_WATER_SIREN: Final = "water_siren"
CONF_SMOKE_SIREN: Final = "smoke_siren"

ROLE_OPTIONS: Final[dict[Role, str]] = {
    Role.ENTRY: CONF_ENTRY_SENSORS,
    Role.PERIMETER: CONF_PERIMETER_SENSORS,
    Role.INTERIOR: CONF_INTERIOR_SENSORS,
    Role.WATER: CONF_WATER_SENSORS,
    Role.SMOKE: CONF_SMOKE_SENSORS,
}

DEFAULT_OPTIONS: Final[dict[str, Any]] = {
    CONF_PERSONS: [],
    CONF_PRESENCE_SOURCES: [],
    CONF_HOME_SSIDS: [],
    CONF_ENTRY_SENSORS: [],
    CONF_PERIMETER_SENSORS: [],
    CONF_INTERIOR_SENSORS: [],
    CONF_WATER_SENSORS: [],
    CONF_SMOKE_SENSORS: [],
    CONF_HOME_EXIT_DELAY: 0,
    CONF_HOME_ENTRY_DELAY: 0,
    CONF_AWAY_EXIT_DELAY: 30,
    CONF_AWAY_ENTRY_DELAY: 30,
    CONF_STRICT_UNLOCK: False,
    CONF_FAULT_DELAY: 5,
    CONF_TEST_MODE_DURATION: 60,
    CONF_WATER_END: EndPolicy.BUTTON.value,
    CONF_WATER_MAX_DURATION: 15,
    CONF_SMOKE_END: EndPolicy.AUTO.value,
    CONF_SMOKE_MAX_DURATION: 15,
    CONF_WATER_SIREN: True,
    CONF_SMOKE_SIREN: True,
}

# Panel states plus "acknowledged" (armed again after an alarm).
STATUS_OPTIONS: Final = [
    "disarmed",
    "arming",
    "armed_home",
    "armed_away",
    "pending",
    "triggered",
    "acknowledged",
]
