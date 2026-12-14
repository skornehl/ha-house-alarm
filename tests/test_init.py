"""Setting up, unloading, restoring and removing."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
from types import MappingProxyType
from typing import Any

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import async_fire_time_changed
from pytest_homeassistant_custom_component.typing import WebSocketGenerator

from custom_components.house_alarm.const import CONF_LOCK, CONF_TEST_MODE_DURATION, DOMAIN
from custom_components.house_alarm.engine import MAIN, Status
from custom_components.house_alarm.missing import ISSUE_MISSING
from homeassistant.config_entries import ConfigEntryState, ConfigSubentry
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir
from homeassistant.loader import async_get_integration_descriptions
from homeassistant.setup import async_setup_component

from .conftest import LOCK, WINDOW_B, make_options, setup_alarm

STORE_KEY = f"{DOMAIN}.alarm"


async def test_setup_and_unload(
    hass: HomeAssistant, house: dict[str, str], hass_storage: dict[str, Any]
) -> None:
    entry = await setup_alarm(hass, make_options(house))
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.engine.status is Status.DISARMED

    # Unloading during the exit delay stops its timer and keeps the state.
    hass.states.async_set(LOCK, "locked")
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is ConfigEntryState.NOT_LOADED
    # The state is written at once on unload.
    assert hass_storage[STORE_KEY]["data"]["engine"]["status"] == "arming"


async def test_state_survives_a_reload(
    hass: HomeAssistant,
    house: dict[str, str],
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    entry = await setup_alarm(hass, make_options(house))
    hass.states.async_set(LOCK, "locked")
    await hass.async_block_till_done()
    freezer.tick(31)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    hass.states.async_set(WINDOW_B, "on")
    await hass.async_block_till_done()
    assert entry.runtime_data.engine.status is Status.TRIGGERED

    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass_storage[STORE_KEY]["data"]["engine"]["status"] == "triggered"
    engine = entry.runtime_data.engine
    assert engine.status is Status.TRIGGERED
    assert len(engine.incidents) == 1


async def test_unknown_storage_format_starts_fresh(
    hass: HomeAssistant, house: dict[str, str], hass_storage: dict[str, Any]
) -> None:
    hass_storage[STORE_KEY] = {
        "version": 1,
        "minor_version": 1,
        "key": STORE_KEY,
        "data": {"engine": {"format": 99, "status": "triggered"}, "known": {}},
    }
    entry = await setup_alarm(hass, make_options(house))
    assert entry.runtime_data.engine.status is Status.DISARMED


async def test_state_of_a_newer_version_still_watches_the_house(
    hass: HomeAssistant,
    house: dict[str, str],
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
    caplog: pytest.LogCaptureFixture,
) -> None:
    entry = await setup_alarm(hass, make_options(house))
    entry.runtime_data.trigger()
    hass.states.async_set(LOCK, "locked")
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(entry.entry_id)
    engine = hass_storage[STORE_KEY]["data"]["engine"]
    token = engine["incidents"][0]["token"]
    for incident in (*engine["incidents"], engine["last"]):
        incident["mode"] = "office"

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert "an active alarm, the last alarm" in caplog.text
    # The log must not give away the secret of a push button.
    assert token not in "".join(
        record.message for record in caplog.records if record.name.startswith("custom_components")
    )
    # The door is locked, so it arms.
    assert entry.runtime_data.engine.status is Status.ARMING
    freezer.tick(31)
    async_fire_time_changed(hass)
    await hass.async_block_till_done()
    assert entry.runtime_data.engine.status is Status.ARMED_AWAY


async def test_removing_the_entry_deletes_the_state(
    hass: HomeAssistant, house: dict[str, str], hass_storage: dict[str, Any]
) -> None:
    entry = await setup_alarm(hass, make_options(house, **{CONF_LOCK: "lock.test_gone"}))
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_MISSING) is not None
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert STORE_KEY in hass_storage

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert STORE_KEY not in hass_storage
    assert ir.async_get(hass).async_get_issue(DOMAIN, ISSUE_MISSING) is None


async def test_listed_under_integrations(
    hass: HomeAssistant, house: dict[str, str], hass_ws_client: WebSocketGenerator
) -> None:
    manifest_path = Path(__file__).parents[1] / "custom_components" / DOMAIN / "manifest.json"
    assert json.loads(manifest_path.read_text())["integration_type"] == "service"
    # Offered under "Add integration", not under "Create helper".
    descriptions = await async_get_integration_descriptions(hass)
    assert DOMAIN in descriptions["custom"]["integration"]
    assert DOMAIN not in descriptions["custom"]["helper"]

    entry = await setup_alarm(hass, make_options(house))
    assert await async_setup_component(hass, "config", {})
    client = await hass_ws_client(hass)
    # The type filters of the Integrations page and of the Helpers page.
    for type_filter, listed in (
        (["device", "hub", "service", "hardware"], [entry.entry_id]),
        (["helper"], []),
    ):
        await client.send_json_auto_id(
            {"type": "config_entries/get", "type_filter": type_filter, "domain": DOMAIN}
        )
        response = await client.receive_json()
        assert [found["entry_id"] for found in response["result"]] == listed


async def test_an_existing_entry_stays_as_it_is(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    # The integration type is not part of the entry: no migration, same options.
    options = make_options(house, **{CONF_TEST_MODE_DURATION: 0})
    entry = await setup_alarm(hass, deepcopy(options))
    assert entry.state is ConfigEntryState.LOADED
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert (entry.version, entry.minor_version, entry.unique_id) == (1, 1, None)
    assert entry.options == options


async def test_other_settings_reload_another_title_does_not(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    entry = await setup_alarm(hass, make_options(house))
    first = entry.runtime_data
    hass.config_entries.async_update_entry(entry, title="Alarm at home")
    await hass.async_block_till_done()
    assert entry.runtime_data is first

    options = {**entry.options, CONF_TEST_MODE_DURATION: 0}
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.async_block_till_done()
    second = entry.runtime_data
    assert second is not first
    # The same settings again are no change.
    hass.config_entries.async_update_entry(entry, options=options)
    await hass.async_block_till_done()
    assert entry.runtime_data is second
    assert entry.state is ConfigEntryState.LOADED


async def test_sub_entries_reload_and_change_nothing_yet(
    hass: HomeAssistant, house: dict[str, str], hass_storage: dict[str, Any]
) -> None:
    # Partitions will be sub-entries. A version that does not know them, like
    # this one, has to go on with the house as it is.
    entry = await setup_alarm(hass, make_options(house))
    hass.states.async_set(LOCK, "locked")
    await hass.async_block_till_done()
    first = entry.runtime_data
    assert first.engine.status is Status.ARMING
    subentry = ConfigSubentry(
        data=MappingProxyType({}), subentry_type="partition", title="Cellar", unique_id=None
    )
    hass.config_entries.async_add_subentry(entry, subentry)
    await hass.async_block_till_done()
    second = entry.runtime_data
    assert second is not first
    assert second.engine.status is Status.ARMING
    assert set(second.house.partitions) == {MAIN}
    assert "partitions" not in hass_storage[STORE_KEY]["data"]

    hass.config_entries.async_remove_subentry(entry, subentry.subentry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data is not second
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.engine.status is Status.ARMING
