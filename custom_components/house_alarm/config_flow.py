"""Config flow for House Alarm."""
from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigFlow, ConfigFlowResult

from .const import DOMAIN, TITLE


class HouseAlarmConfigFlow(ConfigFlow, domain=DOMAIN):
    """Add House Alarm (one per Home Assistant, see single_config_entry)."""

    VERSION = 1

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm adding House Alarm."""
        if user_input is not None:
            return self.async_create_entry(title=TITLE, data={}, options={})
        return self.async_show_form(step_id="user")
