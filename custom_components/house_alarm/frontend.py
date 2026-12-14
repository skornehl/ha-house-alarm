"""The dashboard card: served from www/ and loaded on every dashboard.

Nothing here is needed to watch the house: without the frontend, or when
something fails here, House Alarm runs without its card.

The Companion App does not load modules added with ``add_extra_js_url``, so the
README has users add the card as a dashboard resource there. Unless that URL
changes with the card, the app keeps an old card in its cache: a resource kept
in storage is moved to the current version at every start.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit, urlunsplit

import voluptuous as vol

from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.components.lovelace.const import LOVELACE_DATA
from homeassistant.components.lovelace.resources import ResourceStorageCollection
from homeassistant.components.websocket_api import async_register_command
from homeassistant.components.websocket_api.connection import ActiveConnection
from homeassistant.components.websocket_api.decorators import async_response, websocket_command
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .const import DOMAIN
from .texts import async_card_texts

_LOGGER = logging.getLogger(__name__)

# Change it with every change of the card: browsers and the app keep a file by
# its URL, whatever the server says about caching. A test compares it with the
# file, and it has to match CARD_VERSION in the card.
CARD_VERSION = "2"
CARD_URL = f"/{DOMAIN}_static/house-alarm-card.js"
CARD_FILE = Path(__file__).parent / "www" / "house-alarm-card.js"


async def async_register_card(hass: HomeAssistant) -> None:
    """Serve the card and load it on every dashboard, once per run."""
    async_register_command(hass, websocket_card_texts)
    await hass.http.async_register_static_paths(
        [StaticPathConfig(CARD_URL, str(CARD_FILE), cache_headers=False)]
    )
    add_extra_js_url(hass, f"{CARD_URL}?v={CARD_VERSION}")
    await _async_update_resource(hass)


@websocket_command(
    {vol.Required("type"): f"{DOMAIN}/card_texts", vol.Required("language"): str}
)
@async_response
async def websocket_card_texts(
    hass: HomeAssistant, connection: ActiveConnection, msg: dict[str, Any]
) -> None:
    """Send the texts of the card in the language of the user."""
    connection.send_result(msg["id"], await async_card_texts(hass, msg["language"]))


async def _async_update_resource(hass: HomeAssistant) -> None:
    """Move a dashboard resource of the card to the current version."""
    lovelace = hass.data.get(LOVELACE_DATA)
    if lovelace is None or not isinstance(lovelace.resources, ResourceStorageCollection):
        # Not there, or kept in YAML: left as written.
        return
    resources = lovelace.resources
    await resources.async_get_info()
    for item in resources.async_items():
        parts = urlsplit(item.get("url", ""))
        if parts.path != CARD_URL:
            continue
        url = urlunsplit(parts._replace(query=f"v={CARD_VERSION}"))
        if url == item["url"]:
            continue
        try:
            await resources.async_update_item(item["id"], {"url": url})
        except HomeAssistantError as err:
            _LOGGER.warning("Could not update the dashboard resource %s: %s", item["url"], err)
            continue
        _LOGGER.info("The dashboard resource of the card now loads %s", url)
