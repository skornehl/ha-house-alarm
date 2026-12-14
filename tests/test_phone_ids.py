"""Phones that were stored before Home Assistant split up shared devices."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_mock_service,
)

from custom_components.house_alarm.const import (
    CONF_INTRUSION_ACKNOWLEDGERS,
    CONF_INTRUSION_RECIPIENTS,
    CONF_WATER_RECIPIENTS,
)
from custom_components.house_alarm.push import EVENT_ACTION, phones as find_phones
from homeassistant.config_entries import ConfigSubentryDataWithId
from homeassistant.core import EventOrigin, HomeAssistant
from homeassistant.helpers import device_registry as dr

from .conftest import TestPhone, make_options, setup_alarm

# Written by Home Assistant 2026.1.3: one device of a phone and a router.
OLD_REGISTRY = Path(__file__).parent / "fixtures" / "device_registry_2026_1.json"
OLD_ID = "0123456789abcdef0123456789abcdef"
SPLITS = hasattr(dr.DeviceEntry, "is_composite_device")


@pytest.fixture
async def phone_entry(hass: HomeAssistant, hass_storage: dict[str, Any]) -> MockConfigEntry:
    """Load the old registry, as the first start after an update does."""
    entry = MockConfigEntry(
        domain="mobile_app",
        entry_id="test_phone_entry",
        data={"device_name": "Test Phone", "user_id": "test_user"},
    )
    entry.add_to_hass(hass)
    MockConfigEntry(domain="test_router", entry_id="test_router_entry").add_to_hass(hass)
    hass_storage["core.device_registry"] = json.loads(OLD_REGISTRY.read_text())
    # The test framework has loaded an empty one.
    del hass.data[dr.DATA_REGISTRY]
    if hasattr(dr, "async_setup"):
        dr.async_setup(hass)
    await dr.async_load(hass)
    return entry


async def test_the_phone_is_stored_by_its_current_id(
    hass: HomeAssistant, phone_entry: MockConfigEntry, house: dict[str, str]
) -> None:
    pushes = async_mock_service(hass, "notify", "mobile_app_test_phone")
    picked = {CONF_INTRUSION_RECIPIENTS: [OLD_ID], CONF_INTRUSION_ACKNOWLEDGERS: [OLD_ID]}
    partition = ConfigSubentryDataWithId(
        data=picked, subentry_id="garage", subentry_type="partition", title="G", unique_id=None
    )
    entry = await setup_alarm(hass, make_options(house, **picked), partitions=(partition,))
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), phone_entry.entry_id)
    assert (device.id != OLD_ID) is SPLITS
    for options in (entry.options, entry.subentries["garage"].data):
        assert options[CONF_INTRUSION_RECIPIENTS] == [device.id]
        assert options[CONF_INTRUSION_ACKNOWLEDGERS] == [device.id]
    # An ID like any other: what older versions of House Alarm look for.
    assert dr.async_get(hass).async_get(device.id) == device

    entry.runtime_data.trigger()
    await hass.async_block_till_done()
    button = pushes[0].data["data"]["actions"][0]["action"]
    # The app sends the ID Home Assistant gave it, which is the current one.
    hass.bus.async_fire(
        EVENT_ACTION, {"action": button, "device_id": device.id}, EventOrigin.remote
    )
    await hass.async_block_till_done()
    assert entry.runtime_data.house.incidents == {}

    # Nothing left to do at the next start.
    with patch.object(hass.config_entries, "async_update_entry") as update:
        assert await hass.config_entries.async_reload(entry.entry_id)
    assert not [call for call in update.call_args_list if "options" in call.kwargs]


@pytest.mark.parametrize(
    ("parts", "expected"),
    [
        # The phone and something else.
        ([("new", "old")], "new"),
        # The app was registered twice: which one it is nobody knows.
        ([("new", "old"), ("other", "old")], "old"),
        # Nothing of it is a phone, or it was never split.
        ([("new", None)], "old"),
        ([], "old"),
    ],
)
async def test_only_when_it_is_certain(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    parts: list[tuple[str, str | None]],
    expected: str,
) -> None:
    a = phones["a"].device_id
    entries = [SimpleNamespace(id=new, composite_device_id=old) for new, old in parts]
    with patch(
        "custom_components.house_alarm.push.dr.async_entries_for_config_entry",
        side_effect=[entries, []],
    ):
        entry = await setup_alarm(
            hass, make_options(house, **{CONF_INTRUSION_RECIPIENTS: [a, "old"]})
        )
    assert entry.options[CONF_INTRUSION_RECIPIENTS] == [a, expected]
    assert [phone.device_id for phone in find_phones(hass, [a])] == [a]


async def test_picked_under_both_ids(
    hass: HomeAssistant, phone_entry: MockConfigEntry, house: dict[str, str]
) -> None:
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), phone_entry.entry_id)
    # One push, not two.
    entry = await setup_alarm(
        hass, make_options(house, **{CONF_WATER_RECIPIENTS: [OLD_ID, device.id]})
    )
    assert entry.options[CONF_WATER_RECIPIENTS] == [device.id]
