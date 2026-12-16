"""Shared fixtures: a made-up house with a lock, persons and sensors.

Nothing here is real: entity IDs, names and rooms are invented for the tests.
"""
from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from unittest.mock import AsyncMock, MagicMock, patch

from freezegun.api import FrozenDateTimeFactory
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
    async_mock_service,
)
from pytest_homeassistant_custom_component.typing import WebSocketGenerator

from custom_components.house_alarm import settings_page
from custom_components.house_alarm.code import hash_code
from custom_components.house_alarm.const import (
    CONF_CODE_FORMAT,
    CONF_CODE_HASH,
    CONF_ENABLED,
    CONF_ENTRY_SENSORS,
    CONF_HOME_SSIDS,
    CONF_INTERIOR_SENSORS,
    CONF_LOCK,
    CONF_PARTITIONS,
    CONF_PERIMETER_SENSORS,
    CONF_PERSONS,
    CONF_PRESENCE_SOURCES,
    CONF_RIGHTS,
    CONF_SMOKE_SENSORS,
    CONF_WATER_SENSORS,
    DEFAULT_OPTIONS,
    DOMAIN,
    PARTITION_DEFAULTS,
    SUBENTRY_PARTITION,
    SUBENTRY_USER,
    TITLE,
)
from custom_components.house_alarm.engine import MAIN
from homeassistant.components.frontend import DATA_EXTRA_MODULE_URL
from homeassistant.config_entries import ConfigSubentryDataWithId
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.util import dt as dt_util

STRINGS = Path(__file__).parent.parent / "custom_components" / "house_alarm" / "strings.json"

LOCK = "lock.test_door"
PERSON_A = "person.test_a"
PERSON_B = "person.test_b"
WIFI = "sensor.test_phone_wifi"
DOOR = "binary_sensor.test_front_door"
WINDOW_A = "binary_sensor.test_window_a"
WINDOW_B = "binary_sensor.test_window_b"
MOTION = "binary_sensor.test_motion"
WATER = "binary_sensor.test_water"
SMOKE = "binary_sensor.test_smoke"
# Only in further partitions.
CELLAR_WINDOW = "binary_sensor.test_cellar_window"
GATE = "binary_sensor.test_gate"
SSID = "test-home-wifi"

# Entities in the registry: device name, area of the device, area of the entity.
# The others exist as states only.
REGISTERED: dict[str, tuple[str | None, str | None, str | None]] = {
    LOCK: ("Front door lock", "Hall", None),
    DOOR: ("Front door contact", "Hall", None),
    WINDOW_B: ("Kitchen window", "Kitchen", None),
    WATER: ("Washing machine sensor", None, "Utility room"),
    SMOKE: (None, None, None),
    GATE: ("Garage gate", "Garage", None),
}


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Let Home Assistant load the integration from custom_components."""


def pytest_configure(config: pytest.Config) -> None:
    """Tests that need the web server of Home Assistant."""
    config.addinivalue_line("markers", "real_http: without the stand-in for the frontend")
    config.addinivalue_line("markers", "broken_part: something in House Alarm fails on purpose")


@pytest.fixture(autouse=True)
def mock_frontend(
    hass: HomeAssistant, request: pytest.FixtureRequest
) -> Iterator[MagicMock | None]:
    """Stand in for frontend and http: the tests have no frontend build.

    House Alarm only registers the static path and the module of its card.
    """
    if request.node.get_closest_marker("real_http"):
        # The frontend itself needs its build.
        hass.config.components.add("frontend")
        with patch("custom_components.house_alarm.async_register_card"):
            yield None
        return
    hass.config.components.update({"frontend", "http"})
    hass.http = MagicMock(async_register_static_paths=AsyncMock())
    hass.data[DATA_EXTRA_MODULE_URL] = MagicMock()
    yield hass.http


@pytest.fixture(autouse=True)
def nothing_deprecated(caplog: pytest.LogCaptureFixture) -> Iterator[None]:
    """Fail when Home Assistant reports that the integration uses something deprecated."""
    yield
    reports = {
        record.getMessage()
        for when in ("setup", "call")
        for record in caplog.get_records(when)
        if "custom integration 'house_alarm'" in record.getMessage()
    }
    assert not reports


@pytest.fixture
def house(hass: HomeAssistant) -> dict[str, str]:
    """Create the made-up entities; return entity ID -> registry ID."""
    entities = er.async_get(hass)
    devices = dr.async_get(hass)
    areas = ar.async_get(hass)
    source = MockConfigEntry(domain="test")
    source.add_to_hass(hass)
    ids: dict[str, str] = {}
    for entity_id, (device_name, device_area, entity_area) in REGISTERED.items():
        domain, object_id = entity_id.split(".")
        device_id = None
        if device_name is not None:
            device = devices.async_get_or_create(
                config_entry_id=source.entry_id,
                identifiers={("test", object_id)},
                name=device_name,
            )
            if device_area is not None:
                area = areas.async_get_or_create(device_area)
                devices.async_update_device(device.id, area_id=area.id)
            device_id = device.id
        entry = entities.async_get_or_create(
            domain,
            "test",
            object_id,
            suggested_object_id=object_id,
            config_entry=source,
            device_id=device_id,
        )
        if entity_area is not None:
            area = areas.async_get_or_create(entity_area)
            # An area of its own needs a name of its own (Home Assistant 2026.10).
            entities.async_update_entity(entry.entity_id, area_id=area.id, name="Leak")
        ids[entity_id] = entry.id
    hass.states.async_set(LOCK, "unlocked")
    hass.states.async_set(PERSON_A, "not_home", {"friendly_name": "Person A"})
    hass.states.async_set(PERSON_B, "not_home", {"friendly_name": "Person B"})
    hass.states.async_set(WIFI, "other-wifi", {"friendly_name": "Phone Wi-Fi"})
    for sensor in (DOOR, WINDOW_A, WINDOW_B, MOTION, WATER, SMOKE, CELLAR_WINDOW, GATE):
        hass.states.async_set(sensor, "off", {"friendly_name": sensor.split(".")[1]})
    motion = {"friendly_name": "test_motion", "device_class": "motion"}
    hass.states.async_set(MOTION, "off", motion)
    return ids


@pytest.fixture(autouse=True)
def nothing_fails(
    caplog: pytest.LogCaptureFixture, request: pytest.FixtureRequest
) -> Iterator[None]:
    """Fail when a part of the alarm raised: House Alarm only logs that and goes on."""
    yield
    if not request.node.get_closest_marker("broken_part"):
        messages = [r.getMessage() for when in ("setup", "call") for r in caplog.get_records(when)]
        assert "Part of House Alarm failed, the rest goes on" not in messages


def make_options(ids: Mapping[str, str], **changes: Any) -> dict[str, Any]:
    """Return options as the config flow stores them (registry IDs where there are)."""

    def ref(entity_id: str) -> str:
        return ids.get(entity_id, entity_id)

    return {
        **DEFAULT_OPTIONS,
        CONF_LOCK: ref(LOCK),
        CONF_PERSONS: [PERSON_A, PERSON_B],
        CONF_PRESENCE_SOURCES: [WIFI],
        CONF_HOME_SSIDS: [SSID],
        CONF_ENTRY_SENSORS: [ref(DOOR)],
        CONF_PERIMETER_SENSORS: [ref(WINDOW_A), ref(WINDOW_B)],
        CONF_INTERIOR_SENSORS: [ref(MOTION)],
        CONF_WATER_SENSORS: [ref(WATER)],
        CONF_SMOKE_SENSORS: [ref(SMOKE)],
        **changes,
    }


# All users of a house share one.
SALT = "00112233445566778899aabbccddeeff"
# The main partition in events.
IN_HOUSE = {"partition_id": MAIN, "partition": TITLE}


def make_partition(
    key: str, title: str, sensors: list[str], **changes: Any
) -> ConfigSubentryDataWithId:
    """Return a further partition as its form stores it."""
    return ConfigSubentryDataWithId(
        data={**PARTITION_DEFAULTS, CONF_PERIMETER_SENSORS: sensors, **changes},
        subentry_id=key,
        subentry_type=SUBENTRY_PARTITION,
        title=title,
        unique_id=None,
    )


def make_user(
    key: str, code: str, name: str | None = None, **changes: Any
) -> ConfigSubentryDataWithId:
    """Return a user as the form stores one, by default without limits."""
    return ConfigSubentryDataWithId(
        data={
            CONF_CODE_HASH: hash_code(code, salt=SALT),
            CONF_CODE_FORMAT: "number" if code.isdigit() else "text",
            CONF_ENABLED: True,
            CONF_RIGHTS: ["arm", "disarm", "acknowledge"],
            CONF_PARTITIONS: ["all"],
            **changes,
        },
        subentry_id=key,
        subentry_type=SUBENTRY_USER,
        title=name or f"Test {key}",
        unique_id=None,
    )


async def setup_alarm(
    hass: HomeAssistant,
    options: dict[str, Any],
    entry_id: str = "alarm",
    partitions: tuple[ConfigSubentryDataWithId, ...] = (),
    users: tuple[ConfigSubentryDataWithId, ...] = (),
) -> MockConfigEntry:
    """Add and set up the House Alarm entry."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title=TITLE,
        options=options,
        entry_id=entry_id,
        subentries_data=(*partitions, *users),
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


def entity(hass: HomeAssistant, platform: str, key: str, owner: str = "alarm") -> str:
    """Return the entity ID of a House Alarm entity by its key."""
    entity_id = er.async_get(hass).async_get_entity_id(platform, DOMAIN, f"{owner}_{key}")
    assert entity_id is not None
    return entity_id


def alarm_time(entry: MockConfigEntry, partition: str = MAIN) -> str:
    """Return the time of the last alarm as the pushes show it.

    Not the clock: an alarm after a delay started when that was over, which can
    be the minute before.
    """
    last = entry.runtime_data.house.partitions[partition].last
    assert last is not None
    return dt_util.as_local(last.started).strftime("%H:%M")


@pytest.fixture
async def alarm_entry(hass: HomeAssistant, house: dict[str, str]) -> MockConfigEntry:
    """The House Alarm entry, set up with every made-up entity."""
    return await setup_alarm(hass, make_options(house))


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

    def item(self, kind: str, key: str) -> dict[str, Any]:
        """Return a partition or a user as it was read last."""
        found: dict[str, Any] = next(i for i in self.seen[f"{kind}s"] if i["id"] == key)
        return found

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


@pytest.fixture(params=["integration page", "settings page"])
def delete(hass: HomeAssistant, request: pytest.FixtureRequest) -> Callable[..., None]:
    """Delete a partition or a user, there or here: it has to be the same."""

    def remove(entry: MockConfigEntry, key: str) -> None:
        subentry = entry.subentries[key]
        if request.param == "integration page":
            hass.config_entries.async_remove_subentry(entry, key)
            return
        connection = MagicMock()
        settings_page.websocket_get_settings(hass, connection, {"id": 1})
        kind = subentry.subentry_type
        (shown,) = [i for i in connection.send_result.call_args.args[1][f"{kind}s"] if i["id"] == key]
        command = {"user": settings_page.websocket_delete_user}.get(
            kind, settings_page.websocket_delete_partition
        )
        command(hass, connection, {"id": 2, kind: key, "revision": shown["revision"]})
        assert connection.send_result.call_args.args[1]["saved"] is True

    return remove


SIREN = "siren.test_siren"
HOOK = "script.test_hook"
TONES = ["tone_a", "tone_b"]
# TURN_ON | TURN_OFF | TONES | DURATION
SIREN_FEATURES = 1 | 2 | 4 | 16


@dataclass
class TestPhone:
    """A made-up phone with the companion app."""

    __test__ = False

    device_id: str
    user_id: str
    service: str
    calls: list[ServiceCall]
    # What the Android app calls the phone in its events; device_id is the one of
    # the device registry.
    app_id: str = ""


@pytest.fixture
async def phones(hass: HomeAssistant) -> dict[str, TestPhone]:
    """Two phones with their notify services (calls recorded)."""
    devices = dr.async_get(hass)
    result: dict[str, TestPhone] = {}
    for key in ("a", "b"):
        name = f"Test Phone {key.upper()}"
        user = await hass.auth.async_create_user(f"Person {key.upper()}")
        entry = MockConfigEntry(
            domain="mobile_app",
            title=name,
            data={
                "device_id": f"phone_{key}",
                "device_name": name,
                "user_id": user.id,
                "webhook_id": f"hook_{key}",
            },
        )
        entry.add_to_hass(hass)
        device = devices.async_get_or_create(
            config_entry_id=entry.entry_id,
            identifiers={("mobile_app", f"phone_{key}")},
            name=name,
        )
        service = f"mobile_app_test_phone_{key}"
        result[key] = TestPhone(
            device.id,
            user.id,
            service,
            async_mock_service(hass, "notify", service),
            f"phone_{key}",
        )
    return result


@pytest.fixture
def siren(hass: HomeAssistant) -> dict[str, list[ServiceCall]]:
    """A siren with tones and durations; its turn_on/turn_off calls."""
    hass.states.async_set(
        SIREN, "off", {"supported_features": SIREN_FEATURES, "available_tones": TONES}
    )
    hass.states.async_set(HOOK, "off")
    return {
        "turn_on": async_mock_service(hass, "siren", "turn_on"),
        "turn_off": async_mock_service(hass, "siren", "turn_off"),
        "script": async_mock_service(hass, "script", "turn_on"),
    }


async def set_state(hass: HomeAssistant, entity_id: str, state: str) -> None:
    """Change a state, keeping its attributes."""
    old = hass.states.get(entity_id)
    hass.states.async_set(entity_id, state, old.attributes if old else None)
    await hass.async_block_till_done()


async def later(hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float) -> None:
    """Let time pass and run what is due."""
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


async def arm_away(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    """Lock the door with nobody at home and wait for the exit delay."""
    await set_state(hass, LOCK, "locked")
    await later(hass, freezer, 31)
