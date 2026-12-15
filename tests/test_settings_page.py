"""The commands of the settings page: what it gets, and what it may store."""
from __future__ import annotations

from collections.abc import AsyncIterator, Mapping
from copy import deepcopy
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.typing import WebSocketGenerator

from custom_components.house_alarm.code import hash_code
from custom_components.house_alarm.const import (
    ARMED_BY_HAND,
    CONF_ARMED_BY,
    CONF_CODE_ARM_REQUIRED,
    CONF_CODE_FORMAT,
    CONF_CODE_HASH,
    CONF_CODE_USER,
    CONF_CONFIRM_GROUPS,
    CONF_CRITICAL,
    CONF_ENTRY_SENSORS,
    CONF_FAULT_DELAY,
    CONF_GAS_SENSORS,
    CONF_HOME_SSIDS,
    CONF_HOME_WINDOW_END,
    CONF_HOME_WINDOW_START,
    CONF_INTERIOR_SENSORS,
    CONF_INTRUSION_RECIPIENTS,
    CONF_INTRUSION_SCRIPT,
    CONF_LOCK,
    CONF_MQTT_TOPIC,
    CONF_OUTAGE_ALARM,
    CONF_PERIMETER_SENSORS,
    CONF_PERSONS,
    CONF_PRESENCE_SOURCES,
    CONF_SENSOR_MODES,
    CONF_SIREN,
    CONF_SIREN_TONE,
    CONF_SIREN_VOLUME,
    CONF_SMOKE_RECIPIENTS,
    CONF_SMOKE_SENSORS,
    CONF_WATER_RECIPIENTS,
    CONF_WATER_SENSORS,
    DEFAULT_OPTIONS,
    DOMAIN,
    NOT_ARMED,
    RECIPIENTS,
    ROLE_OPTIONS,
)
from custom_components.house_alarm.engine import Kind, Mode
from custom_components.house_alarm.settings import page_settings
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.setup import async_setup_component

from .conftest import (
    CELLAR_WINDOW,
    DOOR,
    GATE,
    HOOK,
    LOCK,
    MOTION,
    PERSON_A,
    PERSON_B,
    SALT,
    SIREN,
    SMOKE,
    SSID,
    TONES,
    WATER,
    WIFI,
    WINDOW_A,
    WINDOW_B,
    TestPhone,
    entity,
    make_options,
    make_partition,
    make_user,
    setup_alarm,
)

pytestmark = pytest.mark.real_http

GARAGE = "garage_key"
GAS = "binary_sensor.test_gas"
ALL_MODES = [mode.value for mode in Mode]
GROUP = {"count": 2, "window": 60}


class Page:
    """The settings page as the websocket sees it."""

    def __init__(self, client: Any) -> None:
        self.client = client
        self.seen: dict[str, Any] = {}

    async def ask(self, command: str, **data: Any) -> dict[str, Any]:
        await self.client.send_json_auto_id({"type": f"{DOMAIN}/settings/{command}", **data})
        answer: dict[str, Any] = await self.client.receive_json()
        return answer

    async def open(self) -> dict[str, Any]:
        """Read the settings, as opening the page does."""
        answer = await self.ask("get")
        assert answer["success"], answer
        self.seen = answer["result"]
        return self.seen

    async def save(self, changes: Mapping[str, Any]) -> dict[str, Any]:
        """Store changes to what was read last."""
        answer = await self.ask("save", revision=self.seen["revision"], changes=dict(changes))
        assert answer["success"], answer
        result: dict[str, Any] = answer["result"]
        if result["saved"]:
            self.seen = result
        return result


@pytest.fixture
async def page(hass: HomeAssistant, hass_ws_client: WebSocketGenerator) -> Page:
    """The page of an administrator."""
    return Page(await hass_ws_client(hass))


@pytest.fixture(autouse=True)
async def settled(hass: HomeAssistant) -> AsyncIterator[None]:
    """Let a reload after saving finish."""
    yield
    await hass.async_block_till_done()


def _his(house: dict[str, str], phone: TestPhone) -> dict[str, Any]:
    """One phone for everything, no scripts and no sensor with modes of its own."""
    return make_options(
        house,
        **{key: [phone.device_id] for key in RECIPIENTS.values()},
        **{CONF_SENSOR_MODES: {}, CONF_HOME_WINDOW_START: "00:00:00", CONF_HOME_WINDOW_END: "05:00:00"},
    )


# Reading


@pytest.mark.parametrize(
    "command",
    [
        {"type": "get"},
        {"type": "save", "revision": "x", "changes": {CONF_FAULT_DELAY: 9}},
        {"type": "texts", "language": "en"},
    ],
)
async def test_only_administrators(
    hass: HomeAssistant,
    house: dict[str, str],
    hass_ws_client: WebSocketGenerator,
    hass_read_only_access_token: str,
    command: dict[str, Any],
) -> None:
    entry = await setup_alarm(hass, make_options(house))
    before = dict(entry.options)
    guest = Page(await hass_ws_client(hass, hass_read_only_access_token))
    kind = command["type"]
    answer = await guest.ask(kind, **{k: v for k, v in command.items() if k != "type"})
    assert (answer["success"], answer["error"]["code"]) == (False, "unauthorized")
    assert dict(entry.options) == before


async def test_every_command_of_the_page_is_for_administrators(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    """The test above has to know them all."""
    await setup_alarm(hass, make_options(house))
    ours = {name for name in hass.data["websocket_api"] if name.startswith(f"{DOMAIN}/settings/")}
    assert ours == {f"{DOMAIN}/settings/{name}" for name in ("get", "save", "texts")}


async def test_without_house_alarm(hass: HomeAssistant, page: Page) -> None:
    assert await async_setup_component(hass, DOMAIN, {})
    for command, data in (("get", {}), ("save", {"revision": "", "changes": {}})):
        answer = await page.ask(command, **data)
        assert (answer["success"], answer["error"]["code"]) == (False, "not_found")


async def test_what_the_page_gets(
    hass: HomeAssistant, house: dict[str, str], phones: dict[str, TestPhone], page: Page
) -> None:
    hass.states.async_set(SIREN, "off", {"friendly_name": "<b>Siren</b>"})
    hass.states.async_set("binary_sensor.test_new", "off", {"device_class": "smoke", "friendly_name": "Attic"})
    hass.states.async_set("binary_sensor.test_battery", "off", {"device_class": "battery"})
    hass.states.async_set(GATE, "off", {"device_class": "garage_door"})
    code = hash_code("4711", salt=SALT)
    entry = await setup_alarm(
        hass,
        make_options(
            house,
            **{
                CONF_CODE_HASH: code,
                CONF_CODE_FORMAT: "number",
                CONF_CODE_USER: "anna",
                CONF_SIREN: SIREN,
                CONF_INTRUSION_RECIPIENTS: [phones["a"].device_id, "gone"],
                CONF_WATER_SENSORS: [house[WATER], "binary_sensor.test_late", "0" * 32],
            },
        ),
        partitions=(make_partition(GARAGE, "Garage", [house[GATE]], **{CONF_ARMED_BY: ARMED_BY_HAND}),),
        users=(make_user("anna", "4711", "Anna", rights=["disarm"], partitions=[GARAGE]),),
    )
    seen = await page.open()

    # No code, no hash, nothing that was not asked for.
    dumped = json.dumps(seen)
    for secret in (code, SALT, code.rsplit("$", 1)[-1], CONF_CODE_HASH, CONF_CODE_USER, "4711"):
        assert secret not in dumped
    assert seen["settings"].keys() == seen["fields"].keys() == page_settings().keys()
    for key, value in seen["settings"].items():
        assert value == entry.options.get(key, page_settings()[key].default)

    entities = seen["entities"]
    assert entities[house[LOCK]] == {
        "entity_id": LOCK,
        "name": "Front door lock",
        "room": "Hall",
        "device_class": None,
        "missing": False,
    }
    assert entities[MOTION]["device_class"] == "motion"
    # Only a name, whatever is in it.
    assert entities[SIREN]["name"] == "<b>Siren</b>"
    assert [entities[key]["missing"] for key in ("binary_sensor.test_late", "0" * 32)] == [True] * 2
    assert [(p["name"], p["missing"]) for p in seen["phones"]] == [
        ("Test Phone A", False), ("Test Phone B", False), (None, True),
    ]
    # Detectors nobody uses yet. Not ours, not a battery, not the one of the garage.
    assert seen["available"] == [
        {
            "id": "binary_sensor.test_new",
            "entity_id": "binary_sensor.test_new",
            "name": "Attic",
            "room": None,
            "device_class": "smoke",
            "role": CONF_SMOKE_SENSORS,
        }
    ]
    assert seen["partitions"] == [
        {"id": GARAGE, "name": "Garage", "armed_by": "hand", "sensors": 1}
    ]
    assert seen["users"] == [
        {"id": "anna", "name": "Anna", "enabled": True, "rights": ["disarm"], "partitions": [GARAGE]}
    ]
    assert seen["title"] == "House Alarm"
    assert seen["texts"]["water_title"] == "🌊 Water detected: {room}"
    assert seen["controls"] == {
        "panel": entity(hass, "alarm_control_panel", "panel"),
        "status": entity(hass, "sensor", "status"),
        "alarm": entity(hass, "binary_sensor", "alarm"),
        "test_mode": entity(hass, "switch", "test_mode"),
        "siren_home": entity(hass, "switch", "siren_home"),
        "siren_away": entity(hass, "switch", "siren_away"),
    }


async def test_available_sensors_follow_the_registry(
    hass: HomeAssistant, house: dict[str, str], page: Page
) -> None:
    """Not what is hidden, ours, or only there to diagnose a device."""
    registry = er.async_get(hass)
    source = hass.config_entries.async_entries("test")[0]
    for name, changes in {
        "fine": {},
        "hidden": {"hidden_by": er.RegistryEntryHider.USER},
        "diagnostic": {"entity_category": er.EntityCategory.DIAGNOSTIC},
    }.items():
        made = registry.async_get_or_create(
            "binary_sensor", "test", name, suggested_object_id=f"test_{name}", config_entry=source
        )
        registry.async_update_entity(made.entity_id, **changes)
        hass.states.async_set(made.entity_id, "off", {"device_class": "window"})
    # What the user says it is counts, also while it does not answer.
    changed = registry.async_get("binary_sensor.test_fine")
    assert changed is not None
    registry.async_update_entity(changed.entity_id, device_class="door")
    hass.states.async_set(changed.entity_id, "unavailable")
    own = registry.async_get_or_create("binary_sensor", DOMAIN, "own", suggested_object_id="own")
    hass.states.async_set(own.entity_id, "off", {"device_class": "smoke"})
    await setup_alarm(hass, make_options(house))
    available = (await page.open())["available"]
    assert [item["entity_id"] for item in available] == ["binary_sensor.test_fine"]
    assert available[0]["id"] == registry.async_get("binary_sensor.test_fine").id  # type: ignore[union-attr]
    assert (available[0]["role"], available[0]["device_class"]) == (CONF_PERIMETER_SENSORS, "door")


async def test_texts_of_the_page(hass: HomeAssistant, house: dict[str, str], page: Page) -> None:
    await setup_alarm(hass, make_options(house))
    answer = await page.ask("texts", language="de")
    assert answer["result"]["text"]["tab_sensors"] == "Melder"


async def test_limits_come_from_the_rules(
    hass: HomeAssistant, house: dict[str, str], page: Page
) -> None:
    await setup_alarm(hass, make_options(house))
    fields = (await page.open())["fields"]
    assert fields[CONF_FAULT_DELAY]["number"] == {
        "min": 1, "max": 60, "step": 1, "mode": "box", "unit_of_measurement": "min",
    }
    assert fields["smoke_end"]["select"]["options"] == ["button", "auto"]
    assert fields[CONF_LOCK]["entity"]["domain"] == ["lock"]
    assert fields[CONF_LOCK]["optional"] is False
    assert fields[CONF_SIREN]["optional"] is True
    assert fields[CONF_SENSOR_MODES]["modes"] == {
        CONF_ENTRY_SENSORS: ALL_MODES,
        CONF_PERIMETER_SENSORS: ALL_MODES,
        CONF_INTERIOR_SENSORS: ["away", "vacation"],
    }
    groups = fields[CONF_CONFIRM_GROUPS]
    assert (groups["groups"], groups["count"]["number"]["min"], groups["window"]["number"]["max"]) == (
        3, 2, 3600,
    )


async def test_the_settings_are_there_while_it_is_not_loaded(
    hass: HomeAssistant, house: dict[str, str], page: Page
) -> None:
    entry = await setup_alarm(hass, make_options(house, **{CONF_WATER_SENSORS: ["0" * 32]}))
    devices = dr.async_get(hass)
    (device,) = dr.async_entries_for_config_entry(devices, entry.entry_id)
    devices.async_update_device(device.id, name_by_user="Test Villa")
    assert (await page.open())["title"] == "Test Villa"
    assert await hass.config_entries.async_unload(entry.entry_id)
    # The same name while it loads again after saving.
    seen = await page.open()
    assert seen["title"] == "Test Villa"
    assert seen["entities"]["0" * 32]["name"] == "0" * 32
    assert (await page.save({CONF_FAULT_DELAY: 7}))["changed"] == [CONF_FAULT_DELAY]
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert entry.options[CONF_FAULT_DELAY] == 7


# Every setting


async def _form(hass: HomeAssistant, entry: MockConfigEntry, step: str) -> Any:
    flows = hass.config_entries.options
    menu = await flows.async_init(entry.entry_id)
    return await flows.async_configure(menu["flow_id"], {"next_step_id": step})


async def test_every_option_is_on_the_page(hass: HomeAssistant, house: dict[str, str]) -> None:
    """A new option must not be forgotten there."""
    detectors = {f"{kind}_sensors": [f"binary_sensor.test_{kind}"] for kind in ("carbon_monoxide", "gas", "heat")}
    entry = await setup_alarm(hass, make_options(house, **detectors))
    flows = hass.config_entries.options
    menu = await flows.async_init(entry.entry_id)
    flows.async_abort(menu["flow_id"])
    dialog = {}
    for step in menu["menu_options"]:
        form = await _form(hass, entry, step)
        dialog[step] = {str(field) for field in form["data_schema"].schema}
        flows.async_abort(form["flow_id"])
    # Shown in another way than in the dialog.
    assert dialog.pop("modes") == set(NOT_ARMED.values())
    assert dialog.pop("confirm") == {"group_1", "group_2", "group_3"}
    dialog |= {"modes": {CONF_SENSOR_MODES}, "confirm": {CONF_CONFIRM_GROUPS}}
    here: dict[str, set[str]] = {}
    for key, setting in page_settings().items():
        here.setdefault(setting.step, set()).add(key)
    assert here == dialog
    assert DEFAULT_OPTIONS.keys() <= page_settings().keys()


# Saving


@pytest.mark.parametrize("sent", ["nothing", "everything"])
async def test_saving_without_a_change_writes_nothing(
    hass: HomeAssistant, house: dict[str, str], phones: dict[str, TestPhone], page: Page, sent: str
) -> None:
    """With settings like the ones this runs with."""
    entry = await setup_alarm(hass, _his(house, phones["a"]))
    alarm, before = entry.runtime_data, deepcopy(dict(entry.options))
    seen = await page.open()
    with patch.object(hass.config_entries, "async_update_entry") as update:
        result = await page.save(seen["settings"] if sent == "everything" else {})
    await hass.async_block_till_done()
    update.assert_not_called()
    assert (result["saved"], result["changed"], result["revision"]) == (True, [], seen["revision"])
    assert dict(entry.options) == before
    # Not even loaded again.
    assert entry.runtime_data is alarm


@pytest.mark.parametrize("version", ["0_3_0", "0_5_0", "0_8_1"])
async def test_settings_of_older_versions_stay_as_they_are(
    hass: HomeAssistant, house: dict[str, str], page: Page, version: str
) -> None:
    """Keys they did not know are not written either."""
    path = Path(__file__).parent / "fixtures" / f"state_{version}.json"
    entry = await setup_alarm(hass, json.loads(path.read_text(encoding="utf-8"))["options"])
    before = deepcopy(dict(entry.options))
    seen = await page.open()
    assert (await page.save(seen["settings"]))["changed"] == []
    assert dict(entry.options) == before


async def test_only_the_change_is_written(
    hass: HomeAssistant, house: dict[str, str], phones: dict[str, TestPhone], page: Page
) -> None:
    entry = await setup_alarm(hass, _his(house, phones["a"]))
    alarm, before = entry.runtime_data, deepcopy(dict(entry.options))
    await page.open()
    result = await page.save({**page.seen["settings"], CONF_FAULT_DELAY: 10.0})
    assert result["changed"] == [CONF_FAULT_DELAY]
    assert result["settings"][CONF_FAULT_DELAY] == 10
    assert dict(entry.options) == {**before, CONF_FAULT_DELAY: 10}
    assert type(entry.options[CONF_FAULT_DELAY]) is int
    await hass.async_block_till_done()
    assert entry.runtime_data is not alarm
    assert entry.runtime_data.engine.config.fault_delay.total_seconds() == 600
    # The page goes on with what it was told.
    assert (await page.save({CONF_FAULT_DELAY: 11}))["changed"] == [CONF_FAULT_DELAY]


async def test_an_old_page_overwrites_nothing(
    hass: HomeAssistant, house: dict[str, str], hass_ws_client: WebSocketGenerator, page: Page
) -> None:
    entry = await setup_alarm(hass, make_options(house))
    other = Page(await hass_ws_client(hass))
    await page.open()
    await other.open()
    assert (await other.save({CONF_FAULT_DELAY: 20}))["saved"]
    before = dict(entry.options)
    # Another setting, but made with the old state in view.
    answer = await page.ask("save", revision=page.seen["revision"], changes={CONF_SIREN_VOLUME: 50})
    assert (answer["success"], answer["error"]["code"]) == (False, "changed")
    assert dict(entry.options) == before
    # Saved in the dialog: the same.
    form = await _form(hass, entry, "code")
    await hass.config_entries.options.async_configure(form["flow_id"], {CONF_CODE_ARM_REQUIRED: True})
    answer = await other.ask("save", revision=other.seen["revision"], changes={})
    assert answer["error"]["code"] == "changed"
    # Read again, it works.
    await page.open()
    assert (await page.save({CONF_SIREN_VOLUME: 50}))["saved"]


async def test_another_code_does_not_disturb_the_page(
    hass: HomeAssistant, house: dict[str, str], page: Page
) -> None:
    entry = await setup_alarm(hass, make_options(house), users=(make_user("anna", "1111"),))
    await page.open()
    anna, other = entry.subentries["anna"], hash_code("2222")
    hass.config_entries.async_update_subentry(entry, anna, data={**anna.data, CONF_CODE_HASH: other})
    await hass.async_block_till_done()
    # The copy for older versions is in the options.
    assert entry.options[CONF_CODE_HASH] == other
    assert (await page.save({CONF_FAULT_DELAY: 8}))["changed"] == [CONF_FAULT_DELAY]
    assert entry.options[CONF_CODE_HASH] == other


async def _in_dialog(
    hass: HomeAssistant, entry: MockConfigEntry, step: str, changes: Mapping[str, Any]
) -> Any:
    """Fill in a form of the dialog with what it suggests and some changes."""
    form = await _form(hass, entry, step)
    shown = {
        str(key): key.description["suggested_value"]
        for key in form["data_schema"].schema
        if key.description and key.description.get("suggested_value") is not None
    }
    if step == "confirm":
        shown = {f"group_{number}": {"sensors": [], **GROUP} for number in (1, 2, 3)}
    filled = {key: value for key, value in {**shown, **changes}.items() if value is not None}
    return await hass.config_entries.options.async_configure(form["flow_id"], filled)


def _changes(house: dict[str, str], phones: dict[str, TestPhone]) -> dict[str, tuple[str, Any, Any]]:
    """Return changes: step, what the dialog gets, and the page (None: the same)."""
    a, b = phones["a"].device_id, phones["b"].device_id
    return {
        "delays": ("general", {"away_exit_delay": 45.0, "strict_unlock": True}, None),
        "people": ("general", {CONF_PERSONS: [PERSON_B], CONF_PRESENCE_SOURCES: [], CONF_HOME_SSIDS: ["x"]}, None),
        "window": ("general", {CONF_HOME_WINDOW_START: "22:00", CONF_HOME_WINDOW_END: "06:00:00"}, None),
        "no window": ("general", {CONF_HOME_WINDOW_START: None, CONF_HOME_WINDOW_END: None}, None),
        "half a window": ("general", {CONF_HOME_WINDOW_END: None}, None),
        "empty window": ("general", {CONF_HOME_WINDOW_END: "01:00"}, None),
        "new sensor": ("sensors", {CONF_PERIMETER_SENSORS: [WINDOW_A, WINDOW_B, CELLAR_WINDOW]}, None),
        "other role": ("sensors", {CONF_PERIMETER_SENSORS: [WINDOW_A], CONF_ENTRY_SENSORS: [DOOR, WINDOW_B]}, None),
        "sensor gone": ("sensors", {CONF_PERIMETER_SENSORS: [WINDOW_A]}, None),
        "twice": ("sensors", {CONF_ENTRY_SENSORS: [DOOR, WINDOW_B]}, None),
        "in the garage": ("sensors", {CONF_PERIMETER_SENSORS: [WINDOW_A, WINDOW_B, GATE]}, None),
        "modes": (
            "modes",
            {"not_armed_home": [WINDOW_A, MOTION], "not_armed_night": [], "not_armed_away": [], "not_armed_vacation": []},
            {CONF_SENSOR_MODES: {WINDOW_A: ["vacation", "away", "night"], MOTION: ["night", "away", "vacation"], house[DOOR]: ALL_MODES}},
        ),
        "groups": (
            "confirm",
            {"group_1": {"sensors": [DOOR, MOTION], "count": 2.0, "window": 30.0}},
            {CONF_CONFIRM_GROUPS: [{"sensors": [house[DOOR], MOTION], "count": 2, "window": 30.0}]},
        ),
        "sensor in two groups": (
            "confirm",
            {"group_1": {"sensors": [DOOR, MOTION], **GROUP}, "group_2": {"sensors": [WINDOW_A, MOTION], **GROUP}},
            {CONF_CONFIRM_GROUPS: [{"sensors": [DOOR, MOTION], **GROUP}, {"sensors": [WINDOW_A, MOTION], **GROUP}]},
        ),
        "small group": (
            "confirm",
            {"group_1": {"sensors": [DOOR, MOTION], "count": 3, "window": 60}},
            {CONF_CONFIRM_GROUPS: [{"sensors": [DOOR, MOTION], "count": 3, "window": 60}]},
        ),
        "alarms": ("alarms", {"water_end": "auto", "test_mode_duration": 0, CONF_OUTAGE_ALARM: [WINDOW_A]}, None),
        "phones": ("push", {CONF_INTRUSION_RECIPIENTS: [a, b], "intrusion_acknowledgers": [b], "confirmation": True}, None),
        "stranger": ("push", {"water_acknowledgers": [b]}, None),
        "critical": ("push", {CONF_CRITICAL: ["smoke", "intrusion"]}, None),
        "siren": ("siren", {CONF_SIREN_TONE: TONES[1], CONF_SIREN_VOLUME: 70, CONF_INTRUSION_SCRIPT: HOOK}, None),
        "no siren": ("siren", {CONF_SIREN: None, CONF_SIREN_TONE: None}, None),
        "tone": ("siren", {CONF_SIREN_TONE: "unknown"}, None),
        "text": ("texts", {"water_title": "Wet: {room}", "water_message": "  "}, None),
        "same text": ("texts", {"smoke_title": "🧯 SMOKE ALARM: {room}"}, None),
        "broken text": ("texts", {"water_title": "Wet: {nobody}"}, None),
        "code": ("code", {CONF_CODE_ARM_REQUIRED: True}, None),
        "topic": ("broker", {CONF_MQTT_TOPIC: " home/alarm ", "mqtt_state": True}, None),
        "bad topic": ("broker", {CONF_MQTT_TOPIC: "home/#"}, None),
    }


@pytest.mark.parametrize("name", list(_changes(dict.fromkeys((DOOR,), ""), {k: TestPhone("", "", "", []) for k in "ab"})))
async def test_the_dialog_and_the_page_do_the_same(
    hass: HomeAssistant, house: dict[str, str], phones: dict[str, TestPhone], page: Page, name: str
) -> None:
    """The same options, or the same reason why not."""
    hass.states.async_set(SIREN, "off", {"available_tones": TONES})
    hass.states.async_set(HOOK, "off")
    start = {
        **_his(house, phones["a"]),
        CONF_SIREN: SIREN,
        CONF_SIREN_TONE: TONES[0],
        "smoke_title": "Fire!",
        "water_message": "Wet!",
        CONF_SENSOR_MODES: {house[WINDOW_B]: ["away"]},
        CONF_CONFIRM_GROUPS: [{"sensors": [house[WINDOW_B], MOTION], **GROUP}],
        CONF_OUTAGE_ALARM: [house[WINDOW_B]],
        CONF_CODE_ARM_REQUIRED: False,
    }
    entry = await setup_alarm(hass, start, partitions=(make_partition(GARAGE, "Garage", [house[GATE]]),))
    step, dialog, own = _changes(house, phones)[name]

    await page.open()
    result = await page.save(own or dialog)
    by_page = deepcopy(dict(entry.options))
    await hass.async_block_till_done()
    hass.config_entries.async_update_entry(entry, options=deepcopy(start))
    await hass.async_block_till_done()
    form = await _in_dialog(hass, entry, step, dialog)
    await hass.async_block_till_done()

    if form["type"] is FlowResultType.CREATE_ENTRY:
        assert result["saved"], result
        assert by_page == dict(entry.options)
        assert list(result["changed"]) == sorted(k for k in by_page.keys() | start.keys() if by_page.get(k) != start.get(k))
        assert result["changed"]
        if name == "text":
            # An empty one means the built-in one.
            assert "water_message" not in by_page
        return
    assert by_page == start
    assert {error["setting"] or "base": error["error"] for error in result["errors"]} == form["errors"]
    assert {error["step"] for error in result["errors"]} == {step}
    taken = (form["description_placeholders"] or {}).get("taken")
    if name == "in the garage":
        assert result["errors"][0]["placeholders"] == {"taken": taken} == {"taken": "Garage gate"}


async def test_sensors_that_are_missing_stay(
    hass: HomeAssistant, house: dict[str, str], page: Page
) -> None:
    """Somebody adds a window while another one is late or its device is gone."""
    gone, late = "0" * 32, "binary_sensor.test_late"
    options = make_options(
        house,
        **{
            CONF_PERIMETER_SENSORS: [house[WINDOW_B], gone, late],
            CONF_SENSOR_MODES: {gone: ["away"]},
            CONF_OUTAGE_ALARM: [gone],
        },
    )
    entry = await setup_alarm(hass, options)
    seen = await page.open()
    picked = seen["settings"][CONF_PERIMETER_SENSORS]
    assert (await page.save({CONF_PERIMETER_SENSORS: [*picked, WINDOW_A]}))["saved"]
    assert entry.options[CONF_PERIMETER_SENSORS] == [house[WINDOW_B], gone, late, WINDOW_A]
    assert entry.options[CONF_SENSOR_MODES] == {gone: ["away"]}
    assert entry.options[CONF_OUTAGE_ALARM] == [gone]
    await hass.async_block_till_done()
    # It can get another role, but it is no lock.
    assert not (await page.save({CONF_LOCK: gone}))["saved"]
    moved = {CONF_PERIMETER_SENSORS: [house[WINDOW_B], late, WINDOW_A], CONF_ENTRY_SENSORS: [house[DOOR], gone]}
    assert (await page.save(moved))["changed"] == sorted(moved)
    await hass.async_block_till_done()
    # Until somebody removes it.
    assert (await page.save({CONF_ENTRY_SENSORS: [house[DOOR]]}))["changed"] == sorted(
        [CONF_ENTRY_SENSORS, CONF_SENSOR_MODES, CONF_OUTAGE_ALARM]
    )
    assert page.seen["settings"][CONF_SENSOR_MODES] == {}


async def test_a_sensor_that_got_a_registry_entry_later(
    hass: HomeAssistant, house: dict[str, str], page: Page
) -> None:
    """It keeps its reference, or its modes and its state would be lost."""
    options = make_options(house, **{CONF_SENSOR_MODES: {WINDOW_A: ["away"]}})
    entry = await setup_alarm(hass, options)
    hass.states.async_remove(WINDOW_A)
    made = er.async_get(hass).async_get_or_create(
        "binary_sensor", "test", "late", suggested_object_id=WINDOW_A.split(".")[1]
    )
    assert made.entity_id == WINDOW_A
    hass.states.async_set(WINDOW_A, "off", {"device_class": "window"})
    await hass.async_block_till_done()
    await page.open()
    assert WINDOW_A not in {item["entity_id"] for item in page.seen["available"]}
    sensors = page.seen["settings"][CONF_PERIMETER_SENSORS]
    assert (await page.save({CONF_PERIMETER_SENSORS: [*sensors, CELLAR_WINDOW]}))["saved"]
    assert entry.options[CONF_PERIMETER_SENSORS] == [WINDOW_A, house[WINDOW_B], CELLAR_WINDOW]
    assert entry.options[CONF_SENSOR_MODES] == {WINDOW_A: ["away"]}
    # By either name it is the same sensor.
    await hass.async_block_till_done()
    result = await page.save({CONF_INTERIOR_SENSORS: [MOTION, made.id]})
    assert [error["error"] for error in result["errors"]] == ["duplicate_sensor"]


async def test_a_new_kind_with_everything_at_once(
    hass: HomeAssistant, house: dict[str, str], phones: dict[str, TestPhone], page: Page
) -> None:
    """In the dialog its settings only show up after the sensor was stored."""
    hass.states.async_set(GAS, "off", {"device_class": "gas"})
    entry = await setup_alarm(hass, make_options(house))
    await page.open()
    phone = phones["b"].device_id
    changes = {
        CONF_GAS_SENSORS: [GAS],
        "gas_recipients": [phone],
        "gas_end": "auto",
        CONF_PERIMETER_SENSORS: [WINDOW_A, house[WINDOW_B], CELLAR_WINDOW],
        CONF_SENSOR_MODES: {CELLAR_WINDOW: ["away", "vacation"]},
        CONF_CONFIRM_GROUPS: [{"sensors": [CELLAR_WINDOW, MOTION], **GROUP}],
    }
    result = await page.save(changes)
    assert result["changed"] == sorted(changes)
    await hass.async_block_till_done()
    alarm = entry.runtime_data
    assert [p.device_id for p in alarm.push.recipients(Kind.GAS)] == [phone]
    assert alarm.engine.config.sensor_modes == {CELLAR_WINDOW: {Mode.AWAY, Mode.VACATION}}


async def test_something_old_is_not_in_the_way(
    hass: HomeAssistant, house: dict[str, str], phones: dict[str, TestPhone], page: Page
) -> None:
    """Only what belongs to a change is checked."""
    a, b = phones["a"].device_id, phones["b"].device_id
    broken = {CONF_WATER_RECIPIENTS: [a], "water_acknowledgers": [b], "smoke_title": "{nobody}"}
    entry = await setup_alarm(hass, make_options(house, **broken))
    await page.open()
    assert (await page.save({CONF_FAULT_DELAY: 12}))["saved"]
    await hass.async_block_till_done()
    result = await page.save({CONF_SMOKE_RECIPIENTS: [a]})
    assert [(e["step"], e["error"]) for e in result["errors"]] == [("push", "acknowledger_not_recipient")]
    assert entry.options[CONF_SMOKE_RECIPIENTS] == []
    # A text that is the built-in one is no change of the texts.
    same = {"gas_title": page.seen["texts"]["gas_title"], CONF_FAULT_DELAY: 13}
    assert (await page.save(same))["changed"] == [CONF_FAULT_DELAY]


async def test_a_value_that_is_not_allowed_any_more_can_stay(
    hass: HomeAssistant, house: dict[str, str], page: Page
) -> None:
    entry = await setup_alarm(hass, make_options(house, **{CONF_SIREN_VOLUME: 150}))
    seen = await page.open()
    result = await page.save({**seen["settings"], CONF_FAULT_DELAY: 14})
    assert result["changed"] == [CONF_FAULT_DELAY]
    assert entry.options[CONF_SIREN_VOLUME] == 150


@pytest.mark.parametrize(
    "changes",
    [
        {CONF_SENSOR_MODES: {WINDOW_A: ALL_MODES, MOTION: ["vacation", "away"]}},
        {CONF_HOME_WINDOW_START: "00:00"},
        {"water_title": " ", "smoke_title": None, "gas_title": "💥 GAS ALARM: {room}"},
        {CONF_SIREN: None},
        {CONF_MQTT_TOPIC: " house_alarm "},
        {CONF_CODE_ARM_REQUIRED: False, CONF_CONFIRM_GROUPS: []},
    ],
)
async def test_the_same_in_other_words_writes_nothing(
    hass: HomeAssistant,
    house: dict[str, str],
    phones: dict[str, TestPhone],
    page: Page,
    changes: dict[str, Any],
) -> None:
    options = _his(house, phones["a"])
    del options[CONF_SENSOR_MODES]
    entry = await setup_alarm(hass, options)
    await page.open()
    assert (await page.save(changes))["changed"] == []
    assert dict(entry.options) == options


@pytest.mark.parametrize(
    ("changes", "wrong"),
    [
        ({CONF_CODE_HASH: "x"}, (CONF_CODE_HASH, "unknown_setting")),
        ({CONF_CODE_USER: None}, (CONF_CODE_USER, "unknown_setting")),
        ({"not_armed_home": []}, ("not_armed_home", "unknown_setting")),
        ({CONF_LOCK: None}, (CONF_LOCK, "invalid_value")),
        ({CONF_LOCK: PERSON_A}, (CONF_LOCK, "invalid_value")),
        ({CONF_LOCK: "1" * 32}, (CONF_LOCK, "invalid_value")),
        ({CONF_LOCK: ["lock.test_door"]}, (CONF_LOCK, "invalid_value")),
        ({CONF_FAULT_DELAY: 0}, (CONF_FAULT_DELAY, "invalid_value")),
        ({CONF_FAULT_DELAY: "soon"}, (CONF_FAULT_DELAY, "invalid_value")),
        ({CONF_FAULT_DELAY: None}, (CONF_FAULT_DELAY, "invalid_value")),
        ({CONF_PERSONS: PERSON_A}, (CONF_PERSONS, "invalid_value")),
        ({CONF_PERSONS: None}, (CONF_PERSONS, "invalid_value")),
        ({CONF_PERSONS: [WIFI]}, (CONF_PERSONS, "invalid_value")),
        ({CONF_PERSONS: [{"a": 1}]}, (CONF_PERSONS, "invalid_value")),
        ({CONF_WATER_SENSORS: ["1" * 32]}, (CONF_WATER_SENSORS, "invalid_value")),
        ({"smoke_end": "never"}, ("smoke_end", "invalid_value")),
        ({CONF_HOME_WINDOW_START: "25:00"}, (CONF_HOME_WINDOW_START, "invalid_value")),
        ({"water_title": 5}, ("water_title", "invalid_value")),
        ({CONF_SENSOR_MODES: {WINDOW_A: ["office"]}}, (CONF_SENSOR_MODES, "invalid_value")),
        ({CONF_SENSOR_MODES: {SMOKE: ["away"]}}, (CONF_SENSOR_MODES, "invalid_value")),
        ({CONF_SENSOR_MODES: [WINDOW_A]}, (CONF_SENSOR_MODES, "invalid_value")),
        ({CONF_OUTAGE_ALARM: [SMOKE]}, (CONF_OUTAGE_ALARM, "invalid_value")),
        ({CONF_CONFIRM_GROUPS: [{"sensors": [SMOKE, MOTION], **GROUP}]}, (CONF_CONFIRM_GROUPS, "invalid_value")),
        ({CONF_CONFIRM_GROUPS: [{"sensors": [DOOR, MOTION], "count": 1}]}, (CONF_CONFIRM_GROUPS, "invalid_value")),
        ({CONF_CONFIRM_GROUPS: [{"sensors": [DOOR, MOTION], **GROUP}] * 4}, (CONF_CONFIRM_GROUPS, "invalid_value")),
    ],
)
async def test_what_cannot_be_stored(
    hass: HomeAssistant,
    house: dict[str, str],
    page: Page,
    changes: dict[str, Any],
    wrong: tuple[str, str],
) -> None:
    entry = await setup_alarm(hass, make_options(house))
    before = deepcopy(dict(entry.options))
    await page.open()
    result = await page.save({**changes, "water_siren": False})
    assert not result["saved"]
    assert [(error["setting"], error["error"]) for error in result["errors"]] == [wrong]
    # Nothing of it, not even what was right.
    assert dict(entry.options) == before


async def test_the_log_names_settings_not_values(
    hass: HomeAssistant, house: dict[str, str], page: Page, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level("INFO", "custom_components.house_alarm")
    await setup_alarm(hass, make_options(house))
    await page.open()
    await page.save({CONF_HOME_SSIDS: [SSID, "test-other-wifi"], "water_title": "Wet at Test Person"})
    lines = [r.getMessage() for r in caplog.records if r.name.startswith("custom_components.house_alarm")]
    assert "Changed on the settings page: home_ssids, water_title" in lines
    assert not any("test-other-wifi" in line or "Test Person" in line for line in lines)


async def test_a_phone_by_its_id_from_before_the_update(
    hass: HomeAssistant, house: dict[str, str], phones: dict[str, TestPhone], page: Page
) -> None:
    """Newer versions of Home Assistant still find it, but list it under another ID."""
    await setup_alarm(hass, make_options(house, **{CONF_WATER_RECIPIENTS: [phones["a"].device_id]}))
    with patch.object(dr, "async_entries_for_config_entry", return_value=[]):
        seen = await page.open()
    assert seen["phones"] == [{"id": phones["a"].device_id, "name": "Test Phone A", "missing": False}]


def test_roles_are_settings_of_the_page() -> None:
    assert set(ROLE_OPTIONS.values()) <= page_settings().keys()


async def test_phones_of_other_integrations_are_none(
    hass: HomeAssistant, house: dict[str, str], page: Page
) -> None:
    other = MockConfigEntry(domain="other")
    other.add_to_hass(hass)
    device = dr.async_get(hass).async_get_or_create(
        config_entry_id=other.entry_id, identifiers={("other", "x")}, name="Not a phone"
    )
    await setup_alarm(hass, make_options(house, **{CONF_WATER_RECIPIENTS: [device.id]}))
    assert (await page.open())["phones"] == [{"id": device.id, "name": None, "missing": True}]
