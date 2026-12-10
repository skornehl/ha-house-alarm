"""Actions: acknowledge alarms and raise test alarms."""
from __future__ import annotations

from typing import TYPE_CHECKING

import voluptuous as vol

from homeassistant.core import HomeAssistant, ServiceCall, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import config_validation as cv

from .const import DOMAIN
from .engine import Kind, Mode

if TYPE_CHECKING:
    from .runtime import HouseAlarm

SERVICE_ACKNOWLEDGE = "acknowledge"
SERVICE_TEST_ALARM = "test_alarm"
ATTR_CODE = "code"
ATTR_KIND = "kind"
ATTR_SIREN = "siren"

TEST_KINDS: dict[str, tuple[Kind, Mode | None]] = {
    "intrusion_home": (Kind.INTRUSION, Mode.HOME),
    "intrusion_away": (Kind.INTRUSION, Mode.AWAY),
    "water": (Kind.WATER, None),
    "smoke": (Kind.SMOKE, None),
}

ACKNOWLEDGE_SCHEMA = vol.Schema({vol.Optional(ATTR_CODE): cv.string})
TEST_ALARM_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_KIND): vol.In(list(TEST_KINDS)),
        vol.Optional(ATTR_SIREN, default=False): cv.boolean,
    }
)


def _alarm(hass: HomeAssistant) -> HouseAlarm:
    entries = hass.config_entries.async_loaded_entries(DOMAIN)
    if not entries:
        raise ServiceValidationError(translation_domain=DOMAIN, translation_key="not_loaded")
    alarm: HouseAlarm = entries[0].runtime_data
    return alarm


async def _async_acknowledge(call: ServiceCall) -> None:
    """Acknowledge every active alarm (siren off, pushes away, still armed)."""
    alarm = _alarm(call.hass)
    await alarm.async_check_code(call.data.get(ATTR_CODE))
    by = None
    if (user_id := call.context.user_id) is not None and (
        user := await call.hass.auth.async_get_user(user_id)
    ) is not None:
        by = user.name
    alarm.acknowledge(None, by, user_id=user_id)


async def _async_test_alarm(call: ServiceCall) -> None:
    """Raise a test alarm of a kind."""
    kind, mode = TEST_KINDS[call.data[ATTR_KIND]]
    _alarm(call.hass).test_alarm(kind, mode, call.data[ATTR_SIREN])


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register the actions."""
    hass.services.async_register(
        DOMAIN, SERVICE_ACKNOWLEDGE, _async_acknowledge, schema=ACKNOWLEDGE_SCHEMA
    )
    hass.services.async_register(
        DOMAIN, SERVICE_TEST_ALARM, _async_test_alarm, schema=TEST_ALARM_SCHEMA
    )
