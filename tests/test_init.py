"""Setting up, unloading, restoring and removing."""
from __future__ import annotations

from typing import Any

from freezegun.api import FrozenDateTimeFactory
from pytest_homeassistant_custom_component.common import async_fire_time_changed

from custom_components.house_alarm.const import CONF_LOCK, DOMAIN
from custom_components.house_alarm.engine import Status
from custom_components.house_alarm.runtime import ISSUE_MISSING
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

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
