"""Partitions and users on the settings page: what is stored, and what is refused."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable, Mapping
from copy import deepcopy
from datetime import timedelta
import json
import logging
from typing import Any
from unittest.mock import patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.house_alarm.code import check_code, hash_new_code
from custom_components.house_alarm.const import (
    CONF_CODE_HASH,
    CONF_CODE_USER,
    DOMAIN,
    PARTITION_DEFAULTS,
    SUBENTRY_PARTITION,
    SUBENTRY_USER,
)
from custom_components.house_alarm.engine import Mode, Status
from custom_components.house_alarm.helpers import house_name
from custom_components.house_alarm.runtime import HouseAlarm
from custom_components.house_alarm.settings_page import SaveUserView
from custom_components.house_alarm.users import users
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.setup import async_setup_component

from .conftest import (
    CELLAR_WINDOW,
    DOOR,
    GATE,
    LOCK,
    SALT,
    WATER,
    WINDOW_A,
    WINDOW_B,
    Page,
    TestPhone,
    arm_away,
    entity,
    later,
    make_options,
    make_partition,
    make_user,
    set_state,
    setup_alarm,
)
from .test_users import panel

pytestmark = pytest.mark.real_http

CELLAR, GARAGE = "cellar_key", "garage_key"
SHED = "binary_sensor.test_shed"
URL = f"/api/{DOMAIN}/settings/user"
GONE = "0" * 32


@pytest.fixture(autouse=True)
async def settled(hass: HomeAssistant) -> AsyncIterator[None]:
    """Let a reload after saving finish."""
    yield
    await hass.async_block_till_done()


@pytest.fixture
async def entry(hass: HomeAssistant, house: dict[str, str]) -> MockConfigEntry:
    """A house with a cellar that follows, a garage armed by hand and two users."""
    # As in Home Assistant: the web server is there first.
    assert await async_setup_component(hass, "http", {})
    hass.states.async_set(SHED, "off", {"friendly_name": "Test shed"})
    return await setup_alarm(
        hass,
        make_options(house),
        partitions=(
            make_partition(CELLAR, "Test Cellar", [CELLAR_WINDOW], mqtt_name="test_cellar"),
            make_partition(
                GARAGE, "Test Garage", [house[GATE], GONE], armed_by="hand", mqtt_name="test_garage"
            ),
        ),
        users=(make_user("anna", "1111"), make_user("bert", "2222", partitions=[GARAGE])),
    )


class Writer(Page):
    """The page with what it needs to store partitions and users."""

    http: Any

    async def partition(
        self, changes: Mapping[str, Any], key: str | None = None, **more: Any
    ) -> dict[str, Any]:
        """Add a partition, or change one as it was read last."""
        known = {"partition": key, "revision": self.item("partition", key)["revision"]} if key else {}
        answer = await self.ask("save_partition", changes=dict(changes), **known, **more)
        assert answer["success"], answer
        return self._seen(answer["result"])

    async def user(self, changes: Mapping[str, Any], key: str | None = None) -> dict[str, Any]:
        """Add a user, or change one as they were read last."""
        known = {"user": key, "revision": self.item("user", key)["revision"]} if key else {}
        answer = await self.http.post(URL, json={"changes": dict(changes), **known})
        assert answer.status == 200, await answer.text()
        return self._seen(await answer.json())

    def _seen(self, result: dict[str, Any]) -> dict[str, Any]:
        if result["saved"]:
            self.seen = result
        return result


@pytest.fixture
async def writer(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    hass_ws_client: Any,
    hass_client: ClientSessionGenerator,
) -> Writer:
    """The page of an administrator, opened."""
    page = Writer(await hass_ws_client(hass))
    page.http = await hass_client()
    await page.open()
    return page


def errors(result: Mapping[str, Any]) -> dict[str | None, str]:
    """Return what is wrong where."""
    assert result["saved"] is False
    return {error["setting"]: error["error"] for error in result["errors"]}


def stored(entry: MockConfigEntry) -> Any:
    """Return everything that is stored, to see that nothing has changed."""
    return deepcopy(
        (dict(entry.options), {k: (s.title, dict(s.data)) for k, s in entry.subentries.items()})
    )


async def in_dialog(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    kind: str,
    key: str | None,
    step: str | None,
    changes: Mapping[str, Any],
) -> None:
    """Fill in a form of the dialog with what it suggests and some changes."""
    flows = hass.config_entries.subentries
    context = {"source": "reconfigure", "subentry_id": key} if key else {"source": "user"}
    form = await flows.async_init((entry.entry_id, kind), context=context)
    if step:
        form = await flows.async_configure(form["flow_id"], {"next_step_id": step})
    suggested = {}
    for field in form["data_schema"].schema:
        if field.description and "suggested_value" in field.description:
            suggested[str(field)] = field.description["suggested_value"]
    result = await flows.async_configure(form["flow_id"], {**suggested, **changes})
    assert result["type"] in (FlowResultType.ABORT, FlowResultType.CREATE_ENTRY), result
    await hass.async_block_till_done()


# Reading


async def test_what_the_page_gets(
    hass: HomeAssistant, house: dict[str, str], entry: MockConfigEntry, writer: Writer
) -> None:
    seen = writer.seen
    garage = writer.item("partition", GARAGE)
    data = entry.subentries[GARAGE].data
    assert garage["settings"] == {
        **{key: data[key] for key in data},
        CONF_NAME: "Test Garage",
        "sensor_modes": {},
        "confirm_groups": [],
    }
    assert garage["settings"].keys() == seen["partition_fields"].keys() == seen["new_partition"].keys()
    assert garage["controls"] == {
        "panel": entity(hass, "alarm_control_panel", "panel", GARAGE),
        "alarm": entity(hass, "binary_sensor", "intrusion_alarm", GARAGE),
    }
    # Its sensors have names, also the one that is missing.
    assert seen["entities"][house[GATE]]["entity_id"] == GATE
    assert seen["entities"][GONE]["missing"] is True
    assert seen["partition_fields"]["home_exit_delay"]["number"]["max"] == 600
    assert seen["partition_fields"]["armed_by"]["select"]["options"] == ["main", "hand"]
    assert writer.item("user", "bert")["settings"] == {
        CONF_NAME: "Test bert",
        "enabled": True,
        "rights": ["arm", "disarm", "acknowledge"],
        "partitions": [GARAGE],
    }
    assert seen["user_fields"]["code"] == {"min_length": 4}
    assert seen["new_user"] == {
        CONF_NAME: None, "enabled": True, "rights": ["arm", "disarm", "acknowledge"], "partitions": ["all"],
    }
    # Not the codes as they are: four digits can be in any ID.
    for secret in (SALT, CONF_CODE_HASH, CONF_CODE_USER, "pbkdf2"):
        assert secret not in json.dumps(seen)


async def test_picked_phones_of_a_partition_have_names(
    hass: HomeAssistant, entry: MockConfigEntry, phones: dict[str, TestPhone], writer: Writer
) -> None:
    result = await writer.partition(
        {"intrusion_recipients": [phones["a"].device_id, "gone"]}, GARAGE
    )
    assert [(p["id"], p["missing"]) for p in result["phones"] if p["missing"]] == [("gone", True)]


# Partitions


async def test_add_a_partition(hass: HomeAssistant, entry: MockConfigEntry, writer: Writer) -> None:
    result = await writer.partition({CONF_NAME: " Test Shed ", "perimeter_sensors": [SHED]})
    await hass.async_block_till_done()
    key = result["id"]
    shed = entry.subentries[key]
    assert (shed.title, shed.subentry_type) == ("Test Shed", SUBENTRY_PARTITION)
    assert shed.data == {**PARTITION_DEFAULTS, "perimeter_sensors": [SHED], "mqtt_name": "test_shed"}
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get(entity(hass, "alarm_control_panel", "panel", key)) is not None
    # The same as from the dialog.
    await writer.ask("delete_partition", partition=key, revision=writer.item("partition", key)["revision"])
    await hass.async_block_till_done()
    assert key not in entry.subentries
    form = {CONF_NAME: "Test Shed", "armed_by": "main", "perimeter_sensors": [SHED]}
    await in_dialog(hass, entry, SUBENTRY_PARTITION, None, None, form)
    assert list(entry.subentries.values())[-1].data == shed.data


async def test_a_new_partition_has_a_topic_of_its_own(
    entry: MockConfigEntry, writer: Writer
) -> None:
    result = await writer.partition({CONF_NAME: "Test-Garage", "perimeter_sensors": [SHED]})
    assert entry.subentries[result["id"]].data["mqtt_name"] == "test_garage_2"


async def test_add_a_partition_with_everything(
    hass: HomeAssistant, entry: MockConfigEntry, phones: dict[str, TestPhone], writer: Writer
) -> None:
    hass.states.async_set("binary_sensor.test_shed_2", "off")
    both = [SHED, "binary_sensor.test_shed_2"]
    settings = {
        "armed_by": "hand",
        "entry_sensors": [both[0]],
        "interior_sensors": [both[1]],
        "home_exit_delay": 5,
        "outage_alarm_sensors": [both[0]],
        "sensor_modes": {both[1]: ["home", "night", "away", "vacation"]},
        "confirm_groups": [{"sensors": both, "count": 2, "window": 30}],
        "intrusion_recipients": [phones["b"].device_id],
        "intrusion_acknowledgers": [phones["b"].device_id],
        "mqtt_name": "outside",
    }
    result = await writer.partition({CONF_NAME: "Shed", **settings})
    assert entry.subentries[result["id"]].data == {**PARTITION_DEFAULTS, **settings}
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({}, {CONF_NAME: "name_missing"}),
        ({CONF_NAME: " ", "perimeter_sensors": [SHED]}, {CONF_NAME: "name_missing"}),
        ({CONF_NAME: "TEST garage", "perimeter_sensors": [SHED]}, {CONF_NAME: "name_taken"}),
        ({CONF_NAME: "House alarm", "perimeter_sensors": [SHED]}, {CONF_NAME: "name_taken"}),
        ({CONF_NAME: "New"}, {None: "no_sensors"}),
        ({CONF_NAME: "New", "perimeter_sensors": [CELLAR_WINDOW]}, {None: "sensor_elsewhere"}),
        ({CONF_NAME: "New", "perimeter_sensors": [DOOR]}, {None: "sensor_elsewhere"}),
        (
            {CONF_NAME: "New", "perimeter_sensors": [SHED], "entry_sensors": [SHED]},
            {None: "duplicate_sensor"},
        ),
        # A sensor that is missing cannot be taken from somewhere else.
        ({CONF_NAME: "New", "perimeter_sensors": [GONE]}, {"perimeter_sensors": "invalid_value"}),
        ({CONF_NAME: "New", "perimeter_sensors": SHED}, {"perimeter_sensors": "invalid_value"}),
        ({CONF_NAME: 7, "armed_by": "nobody"}, {CONF_NAME: "invalid_value", "armed_by": "invalid_value"}),
        ({CONF_NAME: "New", "water_sensors": [SHED]}, {"water_sensors": "unknown_setting"}),
        (
            {CONF_NAME: "New", "perimeter_sensors": [SHED], "mqtt_name": "a/b"},
            {"mqtt_name": "invalid_topic"},
        ),
        (
            {CONF_NAME: "New", "perimeter_sensors": [SHED], "mqtt_name": "test_garage"},
            {"mqtt_name": "mqtt_name_taken"},
        ),
        (
            {CONF_NAME: "New", "perimeter_sensors": [SHED], "intrusion_acknowledgers": ["x"]},
            {None: "acknowledger_not_recipient"},
        ),
        (
            {
                CONF_NAME: "New",
                "perimeter_sensors": [SHED],
                "confirm_groups": [{"sensors": [SHED], "count": 2, "window": 60}],
            },
            {None: "confirm_too_few"},
        ),
        (
            {CONF_NAME: "New", "perimeter_sensors": [SHED], "outage_alarm_sensors": [CELLAR_WINDOW]},
            {"outage_alarm_sensors": "invalid_value"},
        ),
    ],
)
async def test_what_a_new_partition_must_not_be(
    entry: MockConfigEntry, writer: Writer, changes: dict[str, Any], expected: dict[str | None, str]
) -> None:
    before = stored(entry)
    result = await writer.partition(changes)
    assert errors(result) == expected
    assert stored(entry) == before
    if None in expected and expected[None] == "sensor_elsewhere":
        assert result["errors"][0]["placeholders"]["taken"]


async def _in_german(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    """Show the house as "Alarmanlage"."""
    hass.config.language = "de"
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert house_name(hass, entry) == "Alarmanlage"


@pytest.mark.parametrize("name", ["alarmanlage", "HOUSE ALARM"])
async def test_no_partition_has_the_name_of_the_house(
    hass: HomeAssistant, entry: MockConfigEntry, writer: Writer, name: str
) -> None:
    """Neither the one it is stored with, nor the one it is shown with."""
    await _in_german(hass, entry)
    before = stored(entry)
    new = {CONF_NAME: name, "perimeter_sensors": [SHED]}
    assert errors(await writer.partition(new)) == {CONF_NAME: "name_taken"}
    assert errors(await writer.partition({CONF_NAME: name}, GARAGE)) == {CONF_NAME: "name_taken"}
    # In the dialog, too.
    flows = hass.config_entries.subentries
    form = await flows.async_init((entry.entry_id, SUBENTRY_PARTITION), context={"source": "user"})
    result = await flows.async_configure(form["flow_id"], {**new, "armed_by": "main"})
    assert result["errors"] == {CONF_NAME: "name_taken"}
    assert stored(entry) == before


async def test_an_old_name_is_not_in_the_way(
    hass: HomeAssistant, entry: MockConfigEntry, writer: Writer
) -> None:
    """Version 1.0 took it. Its sensors can still be changed, here and in the dialog."""
    await _in_german(hass, entry)
    hass.config_entries.async_update_subentry(entry, entry.subentries[CELLAR], title="Alarmanlage")
    await hass.async_block_till_done()
    await writer.open()
    sensors = {"perimeter_sensors": [CELLAR_WINDOW, SHED]}
    assert (await writer.partition(sensors, CELLAR))["saved"] is True
    await hass.async_block_till_done()
    await in_dialog(
        hass, entry, SUBENTRY_PARTITION, CELLAR, "sensors", {"perimeter_sensors": [CELLAR_WINDOW]}
    )
    assert entry.subentries[CELLAR].data["perimeter_sensors"] == [CELLAR_WINDOW]


DIALOG = {
    "name": ("sensors", {CONF_NAME: "Workshop"}, None),
    "armed_by": ("sensors", {"armed_by": "hand"}, None),
    "sensors": ("sensors", {"interior_sensors": [SHED]}, None),
    "delays": ("delays", {"home_exit_delay": 7, "outage_alarm_sensors": [CELLAR_WINDOW]}, None),
    "modes": (
        "modes",
        {"not_armed_home": [CELLAR_WINDOW]},
        {"sensor_modes": {CELLAR_WINDOW: ["night", "away", "vacation"]}},
    ),
    "topic": ("broker", {"mqtt_name": " cellar "}, None),
}


@pytest.mark.parametrize("name", DIALOG)
async def test_the_dialog_and_the_page_do_the_same_to_a_partition(
    hass: HomeAssistant, entry: MockConfigEntry, writer: Writer, name: str
) -> None:
    step, dialog, own = DIALOG[name]
    before = entry.subentries[CELLAR].title, dict(entry.subentries[CELLAR].data)
    assert (await writer.partition(own or dialog, CELLAR))["saved"] is True
    await hass.async_block_till_done()
    cellar = entry.subentries[CELLAR]
    here = cellar.title, dict(cellar.data)
    assert here != before
    hass.config_entries.async_update_subentry(entry, cellar, title=before[0], data=before[1])
    await hass.async_block_till_done()
    await in_dialog(hass, entry, SUBENTRY_PARTITION, CELLAR, step, dialog)
    cellar = entry.subentries[CELLAR]
    # The dialog also stores what was not touched.
    there = {key: cellar.data[key] for key in here[1]}
    assert (cellar.title, there) == here


async def test_a_missing_sensor_is_not_lost(
    hass: HomeAssistant, house: dict[str, str], entry: MockConfigEntry, writer: Writer
) -> None:
    sensors = [house[GATE], GONE]
    assert (await writer.partition({"perimeter_sensors": [*sensors, SHED]}, GARAGE))["saved"]
    assert entry.subentries[GARAGE].data["perimeter_sensors"] == [*sensors, SHED]
    assert (await writer.partition({CONF_NAME: "Workshop", "home_exit_delay": 3}, GARAGE))["saved"]
    assert entry.subentries[GARAGE].data["perimeter_sensors"] == [*sensors, SHED]


async def test_only_what_changed_is_stored(
    hass: HomeAssistant, house: dict[str, str], hass_ws_client: Any
) -> None:
    """A partition of an older version gets no defaults, nor is something old in the way."""
    old = make_partition(GARAGE, "House Alarm", [house[GATE]], mqtt_name="with/slash")
    old["data"] = {key: old["data"][key] for key in ("perimeter_sensors", "armed_by", "mqtt_name")}
    entry = await setup_alarm(hass, make_options(house), partitions=(old,))
    page = Writer(await hass_ws_client(hass))
    await page.open()
    assert (await page.partition({"home_exit_delay": 9, "away_exit_delay": 30}, GARAGE))["saved"]
    assert entry.subentries[GARAGE].data == {**old["data"], "home_exit_delay": 9}
    # What is picked no longer takes its settings along.
    assert (await page.partition({"outage_alarm_sensors": [house[GATE]]}, GARAGE))["saved"]
    hass.states.async_set(SHED, "off")
    changes = {CONF_NAME: "Garage", "perimeter_sensors": [SHED]}
    assert (await page.partition(changes, GARAGE))["saved"]
    assert entry.subentries[GARAGE].data["outage_alarm_sensors"] == []


async def test_renaming_keeps_every_id(
    hass: HomeAssistant, entry: MockConfigEntry, writer: Writer
) -> None:
    panel_id = entity(hass, "alarm_control_panel", "panel", GARAGE)
    assert (await writer.partition({CONF_NAME: "Workshop"}, GARAGE))["id"] == GARAGE
    await hass.async_block_till_done()
    assert entity(hass, "alarm_control_panel", "panel", GARAGE) == panel_id
    state = hass.states.get(panel_id)
    assert state is not None and state.attributes["friendly_name"] == "Workshop"
    assert entry.subentries[GARAGE].data["mqtt_name"] == "test_garage"


async def test_change_a_partition_while_its_alarm_runs(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    freezer: FrozenDateTimeFactory,
    writer: Writer,
) -> None:
    """As in the dialog: it stays armed, and the alarm goes on."""
    await arm_away(hass, freezer)
    entry.runtime_data.arm(Mode.AWAY, GARAGE)
    await later(hass, freezer, 31)
    await set_state(hass, GATE, "on")
    alarm = entry.runtime_data
    (incident,) = alarm.house.incidents
    assert (await writer.partition({"home_exit_delay": 4, CONF_NAME: "Workshop"}, GARAGE))["saved"]
    await hass.async_block_till_done()
    assert entry.runtime_data is not alarm
    assert list(entry.runtime_data.house.incidents) == [incident]
    assert entry.runtime_data.house.partitions[GARAGE].status is Status.TRIGGERED
    assert entry.runtime_data.engine.status is Status.ARMED_AWAY


# A sensor moves from one partition to another


async def test_a_new_partition_takes_a_window_of_the_house(
    hass: HomeAssistant,
    house: dict[str, str],
    entry: MockConfigEntry,
    writer: Writer,
    freezer: FrozenDateTimeFactory,
) -> None:
    """In one step, so it is watched all the time. What was set for it stays behind."""
    window, other = house[WINDOW_B], WINDOW_A
    settings = {
        "sensor_modes": {window: ["away"], other: ["away"]},
        "outage_alarm_sensors": [window, other],
        "confirm_groups": [{"sensors": [window, other], "count": 2, "window": 60}],
    }
    answer = await writer.ask("save", revision=writer.seen["revision"], changes=settings)
    assert answer["result"]["saved"]
    await hass.async_block_till_done()
    await set_state(hass, WINDOW_B, "on")
    await arm_away(hass, freezer)
    # The page picks by entity ID; the house has the ID of the registry.
    new = {CONF_NAME: "Test Shed", "perimeter_sensors": [WINDOW_B], "armed_by": "main"}
    assert errors(await writer.partition(new)) == {None: "sensor_elsewhere"}
    result = await writer.partition(new, take={WINDOW_B: "main"})
    assert result["saved"] is True
    await hass.async_block_till_done()
    assert entry.subentries[result["id"]].data["perimeter_sensors"] == [window]
    assert entry.options["perimeter_sensors"] == [other]
    assert entry.options["sensor_modes"] == {other: ["away"]}
    assert entry.options["outage_alarm_sensors"] == [other]
    assert entry.options["confirm_groups"] == []
    assert entry.runtime_data.house.incidents == {}
    assert entry.runtime_data.engine.status is Status.ARMED_AWAY
    await later(hass, freezer, 31)
    await set_state(hass, WINDOW_B, "off")
    await set_state(hass, WINDOW_B, "on")
    partitions = entry.runtime_data.house.partitions
    assert partitions[result["id"]].status is Status.TRIGGERED
    assert entry.runtime_data.engine.status is Status.ARMED_AWAY


@pytest.mark.parametrize("armed_by", ["main", "hand"])
async def test_one_push_about_an_open_window_that_moves_while_armed(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    entry: MockConfigEntry,
    writer: Writer,
    freezer: FrozenDateTimeFactory,
    armed_by: str,
) -> None:
    """As in two steps of the dialog: nothing is said twice, and everything stays armed."""
    changes = {"intrusion_recipients": [phones["a"].device_id]}
    answer = await writer.ask("save", revision=writer.seen["revision"], changes=changes)
    writer.seen = answer["result"]
    await writer.partition({"armed_by": armed_by}, GARAGE)
    await hass.async_block_till_done()
    await set_state(hass, WINDOW_B, "on")
    if armed_by == "hand":
        entry.runtime_data.arm(Mode.AWAY, GARAGE)
    await arm_away(hass, freezer)
    phones["a"].calls.clear()
    starts = []
    with patch(
        "custom_components.house_alarm.HouseAlarm",
        side_effect=lambda *args: starts.append(1) or HouseAlarm(*args),
    ):
        sensors = [house[GATE], GONE, WINDOW_B]
        result = await writer.partition({"perimeter_sensors": sensors}, GARAGE, take={WINDOW_B: "main"})
        await hass.async_block_till_done()
    assert result["saved"] is True
    assert [call.data["message"] for call in phones["a"].calls] == [
        "Test Garage: Left out until closed: Kitchen window."
    ]
    partitions = entry.runtime_data.house.partitions
    assert {partitions[key].status for key in (CELLAR, GARAGE)} == {Status.ARMED_AWAY}
    assert entry.runtime_data.engine.status is Status.ARMED_AWAY
    assert entry.runtime_data.house.incidents == {}
    assert len(starts) == 1


async def test_from_one_partition_to_another_and_back_to_the_house(
    hass: HomeAssistant, house: dict[str, str], entry: MockConfigEntry, writer: Writer
) -> None:
    gate = house[GATE]
    await writer.partition({"perimeter_sensors": [gate, SHED, GONE]}, GARAGE)
    sensors = [CELLAR_WINDOW, gate]
    result = await writer.partition({"perimeter_sensors": sensors}, CELLAR, take={gate: GARAGE})
    assert result["saved"] is True
    assert entry.subentries[CELLAR].data["perimeter_sensors"] == sensors
    # The one that is missing in Home Assistant stays.
    assert entry.subentries[GARAGE].data["perimeter_sensors"] == [SHED, GONE]
    await hass.async_block_till_done()
    changes = {"entry_sensors": [*entry.options["entry_sensors"], gate]}
    answer = await writer.ask(
        "save", revision=result["revision"], changes=changes, take={gate: CELLAR}
    )
    assert answer["result"]["saved"] is True
    assert entry.options["entry_sensors"] == changes["entry_sensors"]
    assert entry.subentries[CELLAR].data["perimeter_sensors"] == [CELLAR_WINDOW]


@pytest.mark.parametrize(
    ("sensor", "owner", "expected"),
    [
        # Nobody may take the last one: a partition without sensors watches nothing.
        (CELLAR_WINDOW, CELLAR, "last_sensor"),
        # It is not there (any more), or that is no partition.
        (WINDOW_B, CELLAR, "sensor_elsewhere"),
        (WINDOW_B, GARAGE, "sensor_elsewhere"),
        (WINDOW_B, "anna", "sensor_elsewhere"),
        (WINDOW_B, "gone", "sensor_elsewhere"),
        # Water and smoke are for the house only.
        (WATER, "main", "sensor_elsewhere"),
    ],
)
async def test_what_does_not_move(
    entry: MockConfigEntry, writer: Writer, sensor: str, owner: str, expected: str
) -> None:
    before = stored(entry)
    new = {CONF_NAME: "Test Shed", "perimeter_sensors": [SHED, sensor]}
    result = await writer.partition(new, take={sensor: owner})
    assert errors(result) == {None: expected}
    if expected == "last_sensor":
        assert result["errors"][0]["placeholders"] == {"partition": "Test Cellar"}
    assert stored(entry) == before


async def test_every_sensor_moves_from_where_it_was_seen(
    house: dict[str, str], entry: MockConfigEntry, writer: Writer
) -> None:
    before = stored(entry)
    new = {CONF_NAME: "Test Shed", "perimeter_sensors": [WINDOW_A, WINDOW_B]}
    result = await writer.partition(new, take={WINDOW_A: "main", WINDOW_B: GARAGE})
    assert errors(result) == {None: "sensor_elsewhere"}
    assert "Kitchen window" in result["errors"][0]["placeholders"]["taken"]
    assert stored(entry) == before


async def test_a_sensor_that_is_stored_by_its_old_name_moves_too(
    hass: HomeAssistant, house: dict[str, str], entry: MockConfigEntry, writer: Writer
) -> None:
    """It had no registry ID when it was picked."""
    old = {**entry.options, "perimeter_sensors": [WINDOW_A, WINDOW_B]}
    hass.config_entries.async_update_entry(entry, options=old)
    await hass.async_block_till_done()
    new = {CONF_NAME: "Test Shed", "perimeter_sensors": [WINDOW_B]}
    result = await writer.partition(new, take={WINDOW_B: "main"})
    assert entry.subentries[result["id"]].data["perimeter_sensors"] == [house[WINDOW_B]]
    assert entry.options["perimeter_sensors"] == [WINDOW_A]


async def test_the_house_does_not_take_the_last_sensor_either(
    entry: MockConfigEntry, writer: Writer
) -> None:
    before = stored(entry)
    answer = await writer.ask(
        "save",
        revision=writer.seen["revision"],
        changes={"entry_sensors": [*entry.options["entry_sensors"], CELLAR_WINDOW]},
        take={CELLAR_WINDOW: CELLAR},
    )
    assert errors(answer["result"]) == {None: "last_sensor"}
    assert stored(entry) == before


async def test_only_what_is_picked_is_taken(
    house: dict[str, str], entry: MockConfigEntry, writer: Writer
) -> None:
    before = entry.options["perimeter_sensors"]
    take = {WINDOW_B: "main", SHED: GARAGE, house[GATE]: GARAGE}
    sensors = [house[GATE], GONE, SHED]
    assert (await writer.partition({"perimeter_sensors": sensors}, GARAGE, take=take))["saved"]
    assert entry.options["perimeter_sensors"] == before
    assert entry.subentries[GARAGE].data["perimeter_sensors"] == sensors


# Somebody else was faster


async def test_a_partition_changed_in_the_meantime(
    hass: HomeAssistant, entry: MockConfigEntry, writer: Writer
) -> None:
    garage = entry.subentries[GARAGE]
    seen = writer.item("partition", GARAGE)["revision"]
    # Others are not in the way, nor are the settings of the house.
    hass.config_entries.async_update_subentry(entry, entry.subentries[CELLAR], title="Basement")
    hass.config_entries.async_update_entry(entry, options={**entry.options, "fault_delay": 9})
    await hass.async_block_till_done()
    assert (await writer.partition({"home_exit_delay": 1}, GARAGE))["saved"]
    await hass.async_block_till_done()
    before = stored(entry)
    for command, data in (
        ("save_partition", {"changes": {CONF_NAME: "Mine"}}),
        ("delete_partition", {}),
    ):
        answer = await writer.ask(command, partition=GARAGE, revision=seen, **data)
        assert answer["error"]["code"] == "changed"
    # What is gone, or is something else, is not changed either.
    for command, data in (
        ("save_partition", {"partition": "gone", "changes": {}}),
        ("save_partition", {"partition": "anna", "changes": {CONF_NAME: "Mine"}}),
        ("delete_partition", {"partition": "anna"}),
        ("delete_user", {"user": GARAGE}),
        ("delete_user", {"user": "gone"}),
    ):
        for item in (*writer.seen["partitions"], *writer.seen["users"]):
            answer = await writer.ask(command, revision=item["revision"], **data)
            assert answer["error"]["code"] == "not_found", command
    # A change without knowing the state is none.
    answer = await writer.ask("save_partition", partition=GARAGE, changes={CONF_NAME: "Mine"})
    assert answer["error"]["code"] == "changed"
    assert stored(entry) == before
    assert garage.title == "Test Garage"


# Users


async def test_add_a_user(
    hass: HomeAssistant,
    entry: MockConfigEntry,
    writer: Writer,
    hass_ws_client: Any,
    caplog: pytest.LogCaptureFixture,
) -> None:
    caplog.set_level(logging.DEBUG)
    await Page(await hass_ws_client(hass)).open()
    result = await writer.user({CONF_NAME: " Test Carl ", "code": "47081599", "partitions": ["main"]})
    await hass.async_block_till_done()
    carl = entry.subentries[result["id"]]
    assert (carl.title, carl.subentry_type) == ("Test Carl", SUBENTRY_USER)
    code_hash = carl.data[CONF_CODE_HASH]
    assert check_code("47081599", code_hash)
    # One salt for all: one calculation finds out whose code it is.
    assert code_hash.split("$")[2] == SALT
    assert {k: v for k, v in carl.data.items() if k != CONF_CODE_HASH} == {
        "code_format": "number",
        "enabled": True,
        "rights": ["arm", "disarm", "acknowledge"],
        "partitions": ["main"],
    }
    await set_state(hass, LOCK, "locked")
    assert await panel(hass, "alarm_disarm", code="47081598") == "invalid_code"
    # Nowhere but in the hash. Home Assistant has the websocket in its log here.
    assert "settings/get" in caplog.text
    for text in (caplog.text, json.dumps(result), json.dumps(stored(entry))):
        assert "47081599" not in text
    for text in (caplog.text, json.dumps(result)):
        assert code_hash not in text and SALT not in text
    assert "Test Carl" not in "".join(r.getMessage() for r in caplog.records if DOMAIN in r.name)
    assert await panel(hass, "alarm_disarm", code="47081599") == "ok"


@pytest.mark.parametrize(
    ("key", "changes", "expected"),
    [
        (None, {}, {CONF_NAME: "name_missing", "code": "code_too_short"}),
        (None, {CONF_NAME: "Carl", "code": ""}, {"code": "code_too_short"}),
        (None, {CONF_NAME: "Carl", "code": "123"}, {"code": "code_too_short"}),
        (None, {CONF_NAME: "Carl", "code": "2222"}, {"code": "code_taken"}),
        (None, {CONF_NAME: "TEST anna", "code": "3333"}, {CONF_NAME: "name_taken"}),
        (None, {CONF_NAME: "Carl", "code": 3333}, {"code": "invalid_value"}),
        (None, {CONF_NAME: "Carl", "code": ["3333"]}, {"code": "invalid_value"}),
        (None, {CONF_NAME: "Carl", "code": "3333", "code_hash": "x"}, {"code_hash": "unknown_setting"}),
        (
            None,
            {CONF_NAME: "Carl", "code": "3333", "rights": [], "partitions": []},
            {"rights": "no_rights", "partitions": "no_partition"},
        ),
        ("anna", {"code": "2222"}, {"code": "code_taken"}),
        ("anna", {"code": "1"}, {"code": "code_too_short"}),
        ("anna", {CONF_NAME: ""}, {CONF_NAME: "name_missing"}),
        ("anna", {"rights": ["fly"]}, {"rights": "invalid_value"}),
        ("anna", {"partitions": ["gone"]}, {"partitions": "invalid_value"}),
        ("anna", {"partitions": ["bert"]}, {"partitions": "invalid_value"}),
        ("anna", {"partitions": "main"}, {"partitions": "invalid_value"}),
    ],
)
async def test_what_a_user_must_not_be(
    entry: MockConfigEntry,
    writer: Writer,
    key: str | None,
    changes: dict[str, Any],
    expected: dict[str | None, str],
) -> None:
    before = stored(entry)
    result = await writer.user(changes, key)
    assert errors(result) == expected
    assert "3333" not in json.dumps(result)
    assert stored(entry) == before


async def test_change_a_user(hass: HomeAssistant, entry: MockConfigEntry, writer: Writer) -> None:
    before = dict(entry.subentries["anna"].data)
    # Without a new code the old one stays.
    for code in ({}, {"code": ""}, {"code": None}):
        assert (await writer.user({CONF_NAME: "Test Dora", **code}, "anna"))["saved"]
        assert entry.subentries["anna"].data == before
    assert entry.subentries["anna"].title == "Test Dora"
    assert (await writer.user({"code": "geheim"}, "anna"))["saved"]
    await hass.async_block_till_done()
    data = entry.subentries["anna"].data
    assert (data["code_format"], check_code("geheim", data[CONF_CODE_HASH])) == ("text", True)
    # An older version would ask for it now.
    assert entry.options[CONF_CODE_HASH] == data[CONF_CODE_HASH]
    # The own one again is no problem.
    assert (await writer.user({"code": "geheim", "enabled": False}, "anna"))["saved"]
    await hass.async_block_till_done()
    assert entry.subentries["anna"].data["enabled"] is False
    assert (await writer.user({"partitions": ["main", "all"]}, "bert"))["saved"]
    assert entry.subentries["bert"].data["partitions"] == ["all"]


@pytest.mark.parametrize(
    "changes",
    [
        {CONF_NAME: "Test Emil"},
        {"code": "987654"},
        {"enabled": False},
        {"rights": ["disarm"]},
        {"partitions": [CELLAR, "main"]},
    ],
)
async def test_the_dialog_and_the_page_do_the_same_to_a_user(
    hass: HomeAssistant, entry: MockConfigEntry, writer: Writer, changes: dict[str, Any]
) -> None:
    before = entry.subentries["bert"].title, dict(entry.subentries["bert"].data)
    assert (await writer.user(changes, "bert"))["saved"]
    await hass.async_block_till_done()
    here = stored(entry)
    hass.config_entries.async_update_subentry(
        entry, entry.subentries["bert"], title=before[0], data=before[1]
    )
    await hass.async_block_till_done()
    assert stored(entry) != here
    await in_dialog(hass, entry, SUBENTRY_USER, "bert", None, changes)
    assert stored(entry) == here


async def test_a_user_of_a_deleted_partition(
    hass: HomeAssistant, entry: MockConfigEntry, writer: Writer, delete: Callable[..., None]
) -> None:
    """Whoever was limited to it may do nothing, until something else is picked."""
    delete(entry, GARAGE)
    await hass.async_block_till_done()
    await writer.open()
    assert writer.item("user", "bert")["settings"]["partitions"] == []
    assert (await writer.user({CONF_NAME: "Test Emil"}, "bert"))["saved"]
    assert entry.subentries["bert"].data["partitions"] == [GARAGE]
    await hass.async_block_till_done()
    assert (await writer.user({"partitions": [CELLAR]}, "bert"))["saved"]
    assert entry.subentries["bert"].data["partitions"] == [CELLAR]


async def test_the_same_code_at_the_same_time(entry: MockConfigEntry, writer: Writer) -> None:
    results = await asyncio.gather(
        *(
            writer.http.post(URL, json={"changes": {CONF_NAME: name, "code": "3333"}})
            for name in ("Test Carl", "Test Dora")
        )
    )
    found = [await result.json() for result in results]
    assert sorted(result["saved"] for result in found) == [False, True]
    (refused,) = (result for result in found if not result["saved"])
    assert errors(refused) == {"code": "code_taken"}
    assert len(users(entry)) == 3


@pytest.mark.parametrize("what", ["changed", "deleted", "house"])
async def test_somebody_else_while_the_code_is_calculated(
    hass: HomeAssistant, entry: MockConfigEntry, writer: Writer, what: str
) -> None:
    config = hass.config_entries

    def slow(code: str, others: list[str]) -> str | None:
        async def change() -> None:
            if what == "changed":
                config.async_update_subentry(entry, entry.subentries["anna"], title="Test Emil")
            elif what == "deleted":
                config.async_remove_subentry(entry, "anna")
            else:
                await config.async_remove(entry.entry_id)

        asyncio.run_coroutine_threadsafe(change(), hass.loop).result()
        return hash_new_code(code, others)

    revision = writer.item("user", "anna")["revision"]
    with patch("custom_components.house_alarm.subentries.hash_new_code", slow):
        answer = await writer.http.post(
            URL, json={"user": "anna", "revision": revision, "changes": {"code": "987654"}}
        )
    expected = (409, "changed") if what == "changed" else (404, "not_found")
    assert (answer.status, (await answer.json())["code"]) == expected
    if what == "changed":
        assert check_code("1111", entry.subentries["anna"].data[CONF_CODE_HASH])


async def test_a_name_taken_while_the_code_is_calculated(
    hass: HomeAssistant, entry: MockConfigEntry, writer: Writer
) -> None:
    def slow(code: str, others: list[str]) -> str | None:
        hass.loop.call_soon_threadsafe(
            lambda: hass.config_entries.async_update_subentry(
                entry, entry.subentries["bert"], title="Test Carl"
            )
        )
        return hash_new_code(code, others)

    with patch("custom_components.house_alarm.subentries.hash_new_code", slow):
        result = await writer.user({CONF_NAME: "Test Carl", "code": "3333"})
    assert errors(result) == {CONF_NAME: "name_taken"}
    assert len(users(entry)) == 2


@pytest.mark.parametrize(
    "body",
    [
        "",
        "code-xq9",
        "[code-xq9]",
        '{"code": "code-xq9"}',
        '{"changes": "code-xq9"}',
        '{"changes": {"code": "code-xq9"}, "user": ["code-xq9"]}',
        '{"changes": {"code": "code-xq9"',
    ],
)
async def test_a_broken_request(
    entry: MockConfigEntry, writer: Writer, caplog: pytest.LogCaptureFixture, body: str
) -> None:
    # Not digits: the port of the test server could have them.
    before = stored(entry)
    answer = await writer.http.post(URL, data=body, headers={"Content-Type": "application/json"})
    assert answer.status == 400
    assert "code-xq9" not in await answer.text() and "code-xq9" not in caplog.text
    assert stored(entry) == before


async def test_users_are_for_administrators(
    entry: MockConfigEntry,
    writer: Writer,
    hass_client: ClientSessionGenerator,
    hass_client_no_auth: ClientSessionGenerator,
    hass_read_only_access_token: str,
) -> None:
    before = stored(entry)
    changes = {"changes": {CONF_NAME: "Test Carl", "code": "3333"}}
    guest = await hass_client(hass_read_only_access_token)
    nobody = await hass_client_no_auth()
    for client in (guest, nobody):
        assert (await client.post(URL, json=changes)).status == 401
        assert (await client.get(URL)).status == 405
    assert stored(entry) == before
    assert SaveUserView.requires_auth is True


async def test_delete_the_last_users(
    hass: HomeAssistant, entry: MockConfigEntry, writer: Writer
) -> None:
    await set_state(hass, LOCK, "locked")
    for key, left in (("anna", "invalid_code"), ("bert", "ok")):
        answer = await writer.ask(
            "delete_user", user=key, revision=writer.item("user", key)["revision"]
        )
        assert answer["result"]["saved"] is True
        writer.seen = answer["result"]
        await hass.async_block_till_done()
        assert await panel(hass, "alarm_disarm", code="1111") == left
    assert writer.seen["users"] == []
    assert CONF_CODE_HASH not in entry.options


# While House Alarm is not running, or just starting


async def test_while_it_is_not_loaded(
    hass: HomeAssistant, entry: MockConfigEntry, writer: Writer
) -> None:
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert (await writer.user({"code": "987654"}, "anna"))["saved"]
    assert (await writer.partition({"home_exit_delay": 4}, GARAGE))["saved"]
    # The copy for an older version is there at once.
    assert check_code("987654", entry.options[CONF_CODE_HASH])
    answer = await writer.ask(
        "delete_user", user="anna", revision=writer.item("user", "anna")["revision"]
    )
    assert answer["success"]
    assert entry.options[CONF_CODE_USER] == "bert"
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.runtime_data.house.partitions[GARAGE] is not None


async def test_one_change_right_after_the_other(
    hass: HomeAssistant, entry: MockConfigEntry, writer: Writer, freezer: FrozenDateTimeFactory
) -> None:
    """The second one comes while House Alarm is still starting with the first one."""
    waiting, go_on = asyncio.Event(), asyncio.Event()
    forward = hass.config_entries.async_forward_entry_setups

    async def slow(*args: Any) -> None:
        waiting.set()
        await go_on.wait()
        await forward(*args)

    with patch.object(hass.config_entries, "async_forward_entry_setups", slow):
        assert (await writer.partition({"away_exit_delay": 40}, GARAGE))["saved"]
        await waiting.wait()
        assert (await writer.partition({"away_exit_delay": 50}, GARAGE))["saved"]
        go_on.set()
        await hass.async_block_till_done()
    partition = entry.runtime_data.house.partitions[GARAGE]
    assert partition.config.mode_settings(Mode.AWAY).exit_delay == timedelta(seconds=50)


async def test_changed_and_removed_at_once(
    hass: HomeAssistant, entry: MockConfigEntry, writer: Writer, caplog: pytest.LogCaptureFixture
) -> None:
    """Nothing starts House Alarm again that is being removed."""
    changed = {**entry.options, "fault_delay": 9}
    hass.config_entries.async_update_entry(entry, options=changed)
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.config_entries.async_entries(DOMAIN) == []
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert not [record for record in caplog.records if record.levelno >= logging.ERROR]
