"""The dashboard card: served, loaded, kept current, and tested in a browser."""
from __future__ import annotations

from collections.abc import Iterator
import hashlib
import html
import json
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from typing import Any
from unittest.mock import MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest

from custom_components.house_alarm.engine import Kind
from custom_components.house_alarm.frontend import CARD_FILE, CARD_URL, CARD_VERSION
from homeassistant.components.frontend import DATA_EXTRA_MODULE_URL
from homeassistant.components.lovelace.const import LOVELACE_DATA
from homeassistant.components.lovelace.resources import ResourceStorageCollection
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.util import dt as dt_util

from .conftest import (
    GATE,
    LOCK,
    entity,
    make_options,
    make_partition,
    set_state,
    setup_alarm,
)

# Every version of the card with its file. A change of the card needs a new
# version, or browsers and the app keep the old one.
VERSIONS = {
    "1": "e775231090ddd72302c007cd05e6f3a7df395e5989c058c8f0d9e1540953b4f1",
    "2": "a978f00fc4376832577420ab580fea2d2dbc905a9e7ba0f659145c7da5fe3d62",
}
TEST_PAGE = Path(__file__).parent / "card" / "card.test.html"


def test_a_changed_card_has_a_new_version() -> None:
    digest = hashlib.sha256(CARD_FILE.read_bytes()).hexdigest()
    assert VERSIONS.get(CARD_VERSION) == digest, (
        "The card changed: raise CARD_VERSION in frontend.py and in the card, "
        f"and add it here with {digest}"
    )
    assert f'const CARD_VERSION = "{CARD_VERSION}";' in CARD_FILE.read_text()


async def test_served_and_loaded_everywhere(
    hass: HomeAssistant, house: dict[str, str], mock_frontend: MagicMock
) -> None:
    await setup_alarm(hass, make_options(house))
    (config,) = mock_frontend.async_register_static_paths.await_args.args[0]
    assert (config.url_path, Path(config.path), config.cache_headers) == (CARD_URL, CARD_FILE, False)
    hass.data[DATA_EXTRA_MODULE_URL].add.assert_called_once_with(f"{CARD_URL}?v={CARD_VERSION}")


@pytest.fixture
def resources(hass: HomeAssistant, hass_storage: dict[str, Any]) -> Iterator[ResourceStorageCollection]:
    """Dashboard resources kept in storage, as the app needs one for the card."""
    hass_storage["lovelace_resources"] = {
        "version": 1,
        "key": "lovelace_resources",
        "data": {
            "items": [
                {"id": "card", "type": "module", "url": f"{CARD_URL}?v=0"},
                {"id": "plain", "type": "module", "url": CARD_URL},
                {"id": "other", "type": "module", "url": "/local/other-card.js?v=0"},
            ]
        },
    }
    collection = ResourceStorageCollection(hass, MagicMock())
    hass.data[LOVELACE_DATA] = MagicMock(resources=collection)
    yield collection


async def test_resource_moves_to_the_current_version(
    hass: HomeAssistant, house: dict[str, str], resources: ResourceStorageCollection
) -> None:
    await setup_alarm(hass, make_options(house))
    urls = {item["id"]: item["url"] for item in resources.async_items()}
    assert urls == {
        "card": f"{CARD_URL}?v={CARD_VERSION}",
        "plain": f"{CARD_URL}?v={CARD_VERSION}",
        "other": "/local/other-card.js?v=0",
    }


async def test_resource_that_cannot_be_changed(
    hass: HomeAssistant,
    house: dict[str, str],
    resources: ResourceStorageCollection,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with patch.object(resources, "async_update_item", side_effect=HomeAssistantError("no")):
        await setup_alarm(hass, make_options(house))
    assert f"Could not update the dashboard resource {CARD_URL}?v=0: no" in caplog.text


async def test_the_alarm_works_without_its_card(
    hass: HomeAssistant,
    house: dict[str, str],
    mock_frontend: MagicMock,
    caplog: pytest.LogCaptureFixture,
) -> None:
    mock_frontend.async_register_static_paths.side_effect = RuntimeError("no web server")
    entry = await setup_alarm(hass, make_options(house))
    assert entry.runtime_data.engine is not None
    assert "Could not set up the dashboard card" in caplog.text
    await set_state(hass, LOCK, "locked")
    state = hass.states.get(entity(hass, "alarm_control_panel", "panel"))
    assert state is not None and state.state == "arming"


async def test_without_the_frontend(
    hass: HomeAssistant, house: dict[str, str], mock_frontend: MagicMock
) -> None:
    others = set(hass.config.components) - {"frontend"}
    with patch.object(hass.config, "components", others):
        entry = await setup_alarm(hass, make_options(house))
    assert entry.runtime_data.engine is not None
    mock_frontend.async_register_static_paths.assert_not_called()


async def test_resources_in_yaml_stay(hass: HomeAssistant, house: dict[str, str]) -> None:
    hass.data[LOVELACE_DATA] = MagicMock(resources=MagicMock(spec=[]))
    entry = await setup_alarm(hass, make_options(house))
    assert entry.runtime_data is not None


async def test_alarms_per_partition(hass: HomeAssistant, house: dict[str, str]) -> None:
    entry = await setup_alarm(
        hass,
        make_options(house),
        partitions=(make_partition("garage_key", "Test Garage", [house[GATE]], armed_by="hand"),),
    )
    alarm = entry.runtime_data
    alarm.trigger("garage_key")
    alarm.test_alarm(Kind.WATER, None, False)
    await hass.async_block_till_done()
    found = []
    for owner in ("alarm", "garage_key"):
        state = hass.states.get(entity(hass, "alarm_control_panel", "panel", owner))
        assert state is not None
        found.append(state.attributes["alarms"])
    # The water alarm belongs to the house, the break-in only to the garage.
    assert found == [["water"], ["intrusion"]]


async def test_countdown_on_the_panel(
    hass: HomeAssistant, house: dict[str, str], freezer: FrozenDateTimeFactory
) -> None:
    await setup_alarm(hass, make_options(house))
    panel = entity(hass, "alarm_control_panel", "panel")
    state = hass.states.get(panel)
    assert state is not None
    assert (state.attributes["delay"], state.attributes["delay_ends"]) == (None, None)
    await set_state(hass, LOCK, "locked")
    state = hass.states.get(panel)
    assert state is not None
    assert state.attributes["delay"] == "exit"
    ends = dt_util.parse_datetime(state.attributes["delay_ends"])
    assert ends is not None
    assert round((ends - dt_util.utcnow()).total_seconds()) == 30


def _browser() -> str | None:
    return next(
        (path for name in ("chromium", "google-chrome", "chromium-browser") if (path := shutil.which(name))),
        None,
    )


@pytest.mark.skipif(_browser() is None, reason="needs Chromium or Chrome")
def test_the_card_in_a_browser() -> None:
    """The tests in tests/card, in a real browser without Home Assistant."""
    browser = _browser()
    assert browser is not None
    # A snap of Chromium cannot write to /tmp.
    home = Path.home() / ".cache"
    home.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=home) as profile:
        dom = subprocess.run(
            [
                browser,
                "--headless=new",
                "--disable-gpu",
                "--no-sandbox",
                "--no-first-run",
                f"--user-data-dir={profile}",
                "--allow-file-access-from-files",
                # The page waits 30 s for a forgotten code, in virtual time.
                "--virtual-time-budget=60000",
                "--dump-dom",
                TEST_PAGE.as_uri(),
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=True,
        ).stdout
    found = re.search(r'<pre id="result">(.*?)</pre>', dom, re.DOTALL)
    assert found is not None, dom[:500]
    results = json.loads(html.unescape(found.group(1)))
    failed = [f"{r['name']}: {r['detail']}" for r in results if not r["ok"]]
    assert not failed
    assert len(results) >= 30
