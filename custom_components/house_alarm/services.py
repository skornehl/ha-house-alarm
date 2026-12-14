"""Actions: acknowledge alarms and raise test alarms."""
from __future__ import annotations

from typing import TYPE_CHECKING

import voluptuous as vol

from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv, entity_registry as er

from .const import DOMAIN, HAZARDS
from .engine import MAIN, Kind, Mode
from .users import Right

if TYPE_CHECKING:
    from .runtime import HouseAlarm

SERVICE_ACKNOWLEDGE = "acknowledge"
SERVICE_TEST_ALARM = "test_alarm"
ATTR_CODE = "code"
ATTR_KIND = "kind"
ATTR_SIREN = "siren"
ATTR_PANEL = "panel"

TEST_KINDS: dict[str, tuple[Kind, Mode | None]] = {
    "intrusion_home": (Kind.INTRUSION, Mode.HOME),
    "intrusion_away": (Kind.INTRUSION, Mode.AWAY),
    **{kind.value: (kind, None) for kind in HAZARDS},
}

ACKNOWLEDGE_SCHEMA = vol.Schema(
    {vol.Optional(ATTR_CODE): cv.string, vol.Optional(ATTR_PANEL): cv.entity_id}
)
TEST_ALARM_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_KIND): vol.In(list(TEST_KINDS)),
        vol.Optional(ATTR_SIREN, default=False): cv.boolean,
        vol.Optional(ATTR_PANEL): cv.entity_id,
    }
)


def _alarm(hass: HomeAssistant) -> HouseAlarm:
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="not_loaded")
    alarm: HouseAlarm = entries[0].runtime_data
    return alarm


def _partition(call: ServiceCall, alarm: HouseAlarm) -> str | None:
    """Return the partition of the panel that was named, if one was."""
    if (panel := call.data.get(ATTR_PANEL)) is None:
        return None
    entry = er.async_get(call.hass).async_get(panel)
    for partition in alarm.house.partitions:
        owner = alarm.entry.entry_id if partition == MAIN else partition
        if entry and entry.platform == DOMAIN and entry.unique_id == f"{owner}_panel":
            return partition
    raise ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key="unknown_panel",
        translation_placeholders={"entity_id": panel},
    )


async def _async_acknowledge(call: ServiceCall) -> None:
    """Acknowledge active alarms (siren off, pushes away, still armed).

    All of them, or the ones of one partition.
    """
    alarm = _alarm(call.hass)
    partition = _partition(call, alarm)
    partitions = list(alarm.house.partitions) if partition is None else [partition]
    user = await alarm.async_check_code(call.data.get(ATTR_CODE), Right.ACKNOWLEDGE, partitions)
    by = user.name if user else None
    user_id = call.context.user_id
    if user is not None:
        active = {incident.partition for incident in alarm.house.incidents.values()}
        active.intersection_update(partitions)
        partitions = [key for key in partitions if user.may(Right.ACKNOWLEDGE, key)]
        if active and active.isdisjoint(partitions):
            # Not a silent nothing while an alarm goes on.
            raise ServiceValidationError(translation_domain=DOMAIN, translation_key="not_allowed")
    elif user_id is not None and (account := await call.hass.auth.async_get_user(user_id)):
        by = account.name
    alarm.acknowledge(None, by, user_id=user_id, partitions=partitions)


async def _async_test_alarm(call: ServiceCall) -> None:
    """Raise a test alarm of a kind; only break-ins belong to a partition."""
    kind, mode = TEST_KINDS[call.data[ATTR_KIND]]
    alarm = _alarm(call.hass)
    partition = _partition(call, alarm) or MAIN
    if kind is not Kind.INTRUSION:
        partition = MAIN
    alarm.test_alarm(kind, mode, call.data[ATTR_SIREN], partition)


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the actions."""
    hass.services.async_register(
        DOMAIN, SERVICE_ACKNOWLEDGE, _async_acknowledge, schema=ACKNOWLEDGE_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, SERVICE_TEST_ALARM, _async_test_alarm, schema=TEST_ALARM_SCHEMA
    )
