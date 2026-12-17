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
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_capture_events

from custom_components.house_alarm.const import DOMAIN
from custom_components.house_alarm.settings_page import (
    PAGE_ELEMENT,
    PAGE_FILE,
    PAGE_PATH,
    PAGE_URL,
    PAGE_VERSION,
    _answer,
)
from custom_components.house_alarm.texts import PAGE, TRANSLATIONS, read_page_texts
from homeassistant.components.frontend import (
    DATA_PANELS,
    EVENT_PANELS_UPDATED,
    async_register_built_in_panel,
)
from homeassistant.config_entries import SOURCE_RECONFIGURE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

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
    WINDOW_B,
    TestPhone,
    entity,
    make_options,
    make_partition,
    make_user,
    set_state,
    setup_alarm,
)
from .test_config_flow import suggested

# Every version of the page with its file, see test_card.py.
VERSIONS = {
    "1": "4d4ffe9749e43169b574b90176ca8f56888a5eeefc8e58096268ea83b7d5d3f5",
    "2": "c427d5947923d1d87b31ca7aeb937d5f66890793dfcd69d4a04374e83f51b5cc",
    "3": "74908ec8b493d65e165b5c2fbc0d9840dd95b22df2cc96b50a0375b21dd91e3b",
    "4": "e406e43f8bd12f043de60c72a248b429bb326a2a9be1d6e3762d1ad47e54730c",
    "5": "85ad62f3e595c5066693dbef19e19fe44066f58f96bd09a7787f64c8fb761816",
    "6": "aa96312c09594972bca7df0fb6c7de41627f3bbcd7b056bc58041926105af273",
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
    # The browser keeps the page it has under a name, so the name changes as well.
    assert PAGE_ELEMENT == f"house-alarm-settings-{PAGE_VERSION}"


def _gear(hass: HomeAssistant) -> str | None:
    """Return what the gear of the integration opens: the page, or None for the dialog."""
    panels = hass.data.get(DATA_PANELS, {}).items()
    return next((path for path, panel in panels if panel.config_panel_domain == DOMAIN), None)


async def _reconfigure(hass: HomeAssistant, entry: MockConfigEntry, **changes: Any) -> Any:
    """Fill in "Reconfigure" with what it suggests and some changes."""
    flow = hass.config_entries.flow
    form = await flow.async_init(
        DOMAIN, context={"source": SOURCE_RECONFIGURE, "entry_id": entry.entry_id}
    )
    shown = suggested(form)
    result = await flow.async_configure(form["flow_id"], {**shown, **changes})
    await hass.async_block_till_done()
    return result


async def test_the_gear_opens_the_page(
    hass: HomeAssistant, house: dict[str, str], mock_frontend: MagicMock
) -> None:
    entry = await setup_alarm(hass, make_options(house))
    (config,) = mock_frontend.async_register_static_paths.await_args_list[1].args[0]
    assert (config.url_path, Path(config.path), config.cache_headers) == (PAGE_URL, PAGE_FILE, False)
    assert _gear(hass) == PAGE_PATH
    panel = hass.data[DATA_PANELS][PAGE_PATH]
    assert panel.require_admin is True
    # Not in the sidebar: the gear is enough.
    assert panel.sidebar_title is None
    assert panel.config is not None
    custom = panel.config["_panel_custom"]
    assert (custom["module_url"], custom["name"]) == (f"{PAGE_URL}?v={PAGE_VERSION}", PAGE_ELEMENT)
    # Saving loads House Alarm again. Whoever is on the page stays there.
    updated = async_capture_events(hass, EVENT_PANELS_UPDATED)
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.data[DATA_PANELS][PAGE_PATH] is panel
    assert updated == []


async def test_the_gear_can_open_the_dialog_again(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    """With a switch that does not need the page."""
    entry = await setup_alarm(hass, make_options(house))
    alarm, before = entry.runtime_data, dict(entry.options)
    result = await _reconfigure(hass, entry, settings_page=False)
    assert result["reason"] == "reconfigure_successful"
    assert _gear(hass) is None
    # The page is still there for whoever knows its address.
    assert PAGE_PATH in hass.data[DATA_PANELS]
    menu = await hass.config_entries.options.async_init(entry.entry_id)
    assert menu["type"] is FlowResultType.MENU
    hass.config_entries.options.async_abort(menu["flow_id"])
    # No setting of the alarm: it goes on without loading again.
    assert dict(entry.options) == before
    assert entry.runtime_data is alarm
    # After a restart, too.
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert _gear(hass) is None
    await _reconfigure(hass, entry, settings_page=True)
    assert _gear(hass) == PAGE_PATH


async def test_reconfigure_keeps_what_is_not_changed(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    """Whoever only wants the dialog back must not lose a window that is late.

    Nor be held up by something old: here a sensor with two roles.
    """
    sensors = [house[WINDOW_B], "0" * 32, MOTION]
    options = make_options(house, perimeter_sensors=sensors, outage_alarm_sensors=["old"])
    entry = await setup_alarm(hass, options)
    assert (await _reconfigure(hass, entry, settings_page=False))["type"] is FlowResultType.ABORT
    assert dict(entry.options) == options
    assert _gear(hass) is None


@pytest.mark.parametrize("broken", ["registration", "file", "frontend", "web server"])
async def test_the_alarm_works_without_its_page(
    hass: HomeAssistant,
    house: dict[str, str],
    mock_frontend: MagicMock,
    caplog: pytest.LogCaptureFixture,
    broken: str,
) -> None:
    """Then the gear opens the dialog, and "Reconfigure" works as well."""
    page = "custom_components.house_alarm.settings_page"
    components = set(hass.config.components) - ({"frontend"} if broken == "frontend" else set())
    if broken == "web server":
        mock_frontend.async_register_static_paths.side_effect = [None, RuntimeError("no web server")]
    with (
        patch.object(hass.config, "components", components),
        patch(f"{page}.PAGE_FILE", Path("gone.js") if broken == "file" else PAGE_FILE),
        patch(
            f"{page}.async_register_panel",
            side_effect=ValueError("taken") if broken == "registration" else None,
        ) as register,
    ):
        entry = await setup_alarm(hass, make_options(house))
        assert ("Could not set up the settings page" in caplog.text) is (broken != "frontend")
        assert register.called is (broken == "registration")
        assert (await _reconfigure(hass, entry, settings_page=False))["reason"] == "reconfigure_successful"
    assert _gear(hass) is None
    await set_state(hass, LOCK, "locked")
    state = hass.states.get(entity(hass, "alarm_control_panel", "panel"))
    assert state is not None and state.state == "arming"


async def test_the_page_goes_with_house_alarm(hass: HomeAssistant, house: dict[str, str]) -> None:
    entry = await setup_alarm(hass, make_options(house))
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert PAGE_PATH not in hass.data[DATA_PANELS]
    # And comes back with it, in the same run of Home Assistant.
    await setup_alarm(hass, make_options(house), entry_id="again")
    assert _gear(hass) == PAGE_PATH


async def test_a_panel_of_somebody_else_stays(
    hass: HomeAssistant, house: dict[str, str], caplog: pytest.LogCaptureFixture
) -> None:
    async_register_built_in_panel(hass, "lovelace", "Mine", frontend_url_path=PAGE_PATH)
    entry = await setup_alarm(hass, make_options(house))
    assert "Could not set up the settings page" in caplog.text
    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.data[DATA_PANELS][PAGE_PATH].component_name == "lovelace"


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
    named |= {f"{kind}_{what}" for kind in ("partition", "user") for what in ("add", "new", "delete")}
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
    # Some settings of a partition or a user have another text than in the house or in a new one.
    assert german["user"]["label"]["code"] == "Neuer Code"
    assert german["new_user"]["label"]["code"] == "Code"
    assert german["partition"]["help"]["name"].startswith("So heißen sein Gerät und sein Panel")
    assert german["user"]["error"]["code_taken"].startswith("Diesen Code gibt es schon")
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
            "window_b": house[WINDOW_B],
            "window_b_entity": WINDOW_B,
            "water_entity": WATER,
            "gate": house[GATE],
            "gate_entity": GATE,
            "plain": "binary_sensor.test_plain",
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
    panel = hass.data[DATA_PANELS][PAGE_PATH].config
    assert panel is not None
    custom = panel["_panel_custom"]
    version = custom["module_url"].removeprefix(PAGE_URL)
    page = TEST_PAGE.read_text("utf-8").replace("__SCRIPT__", PAGE_FILE.as_uri() + version)
    HOME.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=HOME) as folder:
        other, file = Path(folder) / "other.js", Path(folder) / "page.html"
        other.write_text(SCRIPT.replace(f'PAGE_VERSION = "{PAGE_VERSION}"', 'PAGE_VERSION = "other"'), "utf-8")
        page = page.replace("__OTHER__", other.as_uri()).replace("__ELEMENT__", custom["name"])
        file.write_text(page.replace("__DATA__", data), "utf-8")
        results = await hass.async_add_executor_job(run, file)
    failed = [f"{r['name']}: {r['detail'][:1500]}" for r in results if not r["ok"]]
    assert not failed, "\n\n".join(failed)
    assert len(results) >= 220
    assert DOMAIN in SCRIPT
