"""The settings page itself: served, its texts, and tested in a browser."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import tempfile
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from custom_components.house_alarm.const import DOMAIN
from custom_components.house_alarm.settings_page import (
    PAGE_FILE,
    PAGE_PATH,
    PAGE_URL,
    PAGE_VERSION,
    _answer,
)
from custom_components.house_alarm.texts import PAGE, TRANSLATIONS, read_page_texts
from homeassistant.components.frontend import DATA_PANELS
from homeassistant.core import HomeAssistant

from .browser import BROWSER, HOME, run
from .conftest import (
    DOOR,
    GATE,
    HOOK,
    LOCK,
    MOTION,
    SIREN,
    SMOKE,
    TONES,
    WATER,
    WINDOW_A,
    TestPhone,
    entity,
    make_options,
    make_partition,
    make_user,
    set_state,
    setup_alarm,
)

# Every version of the page with its file, see test_card.py.
VERSIONS = {
    "1": "4d4ffe9749e43169b574b90176ca8f56888a5eeefc8e58096268ea83b7d5d3f5",
}
TEST_PAGE = Path(__file__).parent / "page" / "page.test.html"
SCRIPT = PAGE_FILE.read_text("utf-8")
GONE = "0" * 32


def test_a_changed_page_has_a_new_version() -> None:
    digest = hashlib.sha256(PAGE_FILE.read_bytes()).hexdigest()
    assert VERSIONS.get(PAGE_VERSION) == digest, (
        "The page changed: raise PAGE_VERSION in settings_page.py and in the page, "
        f"and add it here with {digest}"
    )
    assert f'const PAGE_VERSION = "{PAGE_VERSION}";' in SCRIPT


async def test_served_without_a_link(
    hass: HomeAssistant, house: dict[str, str], mock_frontend: MagicMock
) -> None:
    await setup_alarm(hass, make_options(house))
    (config,) = mock_frontend.async_register_static_paths.await_args_list[1].args[0]
    assert (config.url_path, Path(config.path), config.cache_headers) == (PAGE_URL, PAGE_FILE, False)
    panel = hass.data[DATA_PANELS][PAGE_PATH]
    assert panel.require_admin is True
    # Not in the sidebar, and nothing links to it.
    assert (panel.sidebar_title, panel.config_panel_domain) == (None, None)
    assert panel.config is not None
    assert panel.config["_panel_custom"]["module_url"] == f"{PAGE_URL}?v={PAGE_VERSION}"


async def test_the_alarm_works_without_its_page(
    hass: HomeAssistant, house: dict[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    with patch(
        "custom_components.house_alarm.settings_page.async_register_panel",
        side_effect=ValueError("taken"),
    ):
        await setup_alarm(hass, make_options(house))
    assert "Could not set up the settings page" in caplog.text
    await set_state(hass, LOCK, "locked")
    state = hass.states.get(entity(hass, "alarm_control_panel", "panel"))
    assert state is not None and state.state == "arming"


# Texts


def test_names_never_become_html() -> None:
    """Names of sensors, phones and people come from elsewhere."""
    for way in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "srcdoc"):
        assert way not in SCRIPT


def test_every_text_of_the_page_is_used() -> None:
    """And the other way round: the tests in the browser look for missing ones."""
    common = json.loads((TRANSLATIONS / "en.json").read_text("utf-8"))["common"]
    keys = {key.removeprefix(PAGE) for key in common if key.startswith(PAGE)}
    named = set(re.findall(r'"([a-z][a-z_0-9]+)"', SCRIPT))
    tabs = re.search(r"const TABS = (\[.*?\]);", SCRIPT)
    assert tabs is not None
    named |= {f"tab_{tab}" for tab in json.loads(tabs[1])}
    named |= {f"right_{right}" for right in ("arm", "disarm", "acknowledge")}
    named |= {f"{key}_one" for key in named}
    assert keys <= named, sorted(keys - named)


def test_texts_in_the_language_of_the_user() -> None:
    german, english = read_page_texts("de-AT"), read_page_texts("xx")
    assert german["text"]["tab_sensors"] == "Melder"
    assert german["text"]["arm_home"] == "Zu Hause"
    assert german["label"]["fault_delay"] == "Melder ohne Antwort melden nach"
    assert german["help"]["lock"] == "Abgeschlossen heißt scharf, aufgeschlossen unscharf."
    assert german["error"]["home_window_incomplete"] == "Beide Uhrzeiten setzen oder keine."
    assert german["kind"]["water"] == "Wasser"
    assert english["text"]["tab_sensors"] == "Sensors"
    # What the page says itself comes before a text of the card with the same name.
    assert english["text"]["missing"] == "missing in Home Assistant"
    for part, texts in english.items():
        assert texts.keys() == german[part].keys()


def test_a_broken_language_is_in_english(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("custom_components.house_alarm.texts.TRANSLATIONS", tmp_path)
    (tmp_path / "en.json").write_text((TRANSLATIONS / "en.json").read_text("utf-8"), "utf-8")
    (tmp_path / "de.json").write_text('{"common": {"page_save": "Speichern"}}', "utf-8")
    texts = read_page_texts("de")
    assert (texts["text"]["save"], texts["kind"]["water"]) == ("Speichern", "Water")
    assert "Cannot use de.json for the settings page" in caplog.text


# In a browser


async def _data(
    hass: HomeAssistant, house: dict[str, str], phones: dict[str, TestPhone]
) -> dict[str, Any]:
    """Return what House Alarm answers for a house with something of everything."""
    classes = {DOOR: "door", WINDOW_A: "window", WATER: "moisture", SMOKE: "smoke", GATE: "garage_door"}
    for kind in ("carbon_monoxide", "gas", "heat"):
        classes[f"binary_sensor.test_{kind}"] = kind
    names = {"binary_sensor.test_free": "Attic window", "binary_sensor.test_plain": "A plain test sensor"}
    for entity_id, device_class in {**classes, "binary_sensor.test_free": "window"}.items():
        hass.states.async_set(
            entity_id, "off", {"device_class": device_class, "friendly_name": names.get(entity_id, entity_id)}
        )
    hass.states.async_set("binary_sensor.test_plain", "off", {"friendly_name": names["binary_sensor.test_plain"]})
    hass.states.async_set(SIREN, "off", {"friendly_name": "Test siren", "available_tones": TONES})
    hass.states.async_set(HOOK, "off", {"friendly_name": "Test hook"})
    options = make_options(
        house,
        intrusion_recipients=[phones["a"].device_id, "gone"],
        siren=SIREN,
        intrusion_script=HOOK,
        water_title="Wet: {room}",
        sensor_modes={house[DOOR]: ["away"]},
    )
    partition = make_partition("garage_key", "Test Garage", [house[GATE]], armed_by="hand")
    user = make_user("anna", "4711", "Test Anna", partitions=["main", "garage_key"])
    entry = await setup_alarm(hass, options, partitions=(partition,), users=(user,))
    answer = _answer(hass, entry)
    # Sensors that a test may pick although this house does not have them.
    extra = {GONE: {"entity_id": None, "name": "Old window", "room": None, "device_class": None, "missing": True}}
    answer["entities"] |= extra
    return {
        "answer": answer,
        "texts": {language: read_page_texts(language) for language in ("en", "de")},
        "states": {state.entity_id: state.as_dict() for state in hass.states.async_all()},
        "tones": TONES,
        "ids": {
            "window": WINDOW_A,
            "motion": MOTION,
            "door": house[DOOR],
            "water": house[WATER],
            "smoke": house[SMOKE],
            "gone": GONE,
            "free": "binary_sensor.test_free",
            "siren": SIREN,
            "script": HOOK,
            **{kind: f"binary_sensor.test_{kind}" for kind in ("carbon_monoxide", "gas", "heat")},
        },
    }


@pytest.mark.skipif(BROWSER is None, reason="needs Chromium or Chrome")
async def test_the_page_in_a_browser(
    hass: HomeAssistant, house: dict[str, str], phones: dict[str, TestPhone]
) -> None:
    """The tests in tests/page, with what House Alarm really answers."""
    data = json.dumps(await _data(hass, house, phones), default=str).replace("</", "<\\/")
    page = TEST_PAGE.read_text("utf-8").replace("__SCRIPT__", PAGE_FILE.as_uri())
    HOME.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=HOME) as folder:
        file = Path(folder) / "page.html"
        file.write_text(page.replace("__DATA__", data), "utf-8")
        results = await hass.async_add_executor_job(run, file)
    failed = [f"{r['name']}: {r['detail'][:1500]}" for r in results if not r["ok"]]
    assert not failed, "\n\n".join(failed)
    assert len(results) >= 130
    assert DOMAIN in SCRIPT
