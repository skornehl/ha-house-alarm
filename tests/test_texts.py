"""One file per language, and an alarm that does not depend on any of them."""
from __future__ import annotations

import asyncio
from collections.abc import Iterator
import json
from pathlib import Path
import re
import threading
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from custom_components.house_alarm import texts
from custom_components.house_alarm.const import CONF_SMOKE_RECIPIENTS
from custom_components.house_alarm.frontend import CARD_FILE, websocket_card_texts
from custom_components.house_alarm.texts import (
    CARD,
    ENGLISH,
    PAGE,
    placeholders,
    read_texts,
    render,
    text,
)
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from .conftest import SMOKE, STRINGS, TestPhone, make_options, set_state, setup_alarm

LANGUAGES = sorted(texts.TRANSLATIONS.glob("*.json"))
# The texts of 0.8.0, when they were still in the code. Changing one on purpose
# means changing it here as well.
OLD = json.loads((Path(__file__).parent / "fixtures" / "texts_0_8_0.json").read_text("utf-8"))


def _flat(data: dict[str, Any], path: str = "") -> Iterator[tuple[str, str]]:
    for key, value in data.items():
        if isinstance(value, dict):
            yield from _flat(value, f"{path}{key}.")
        else:
            yield f"{path}{key}", value


def _read(path: Path) -> dict[str, str]:
    return dict(_flat(json.loads(path.read_text(encoding="utf-8"))))


# The files in the repository


@pytest.mark.parametrize("path", [STRINGS, *LANGUAGES], ids=lambda path: path.name)
def test_every_language_is_complete(path: Path) -> None:
    """The same texts as in English, none empty, with the same placeholders."""
    english = _read(texts.TRANSLATIONS / "en.json")
    found = _read(path)
    assert found.keys() == english.keys()
    assert [key for key, value in found.items() if not value.strip()] == []
    assert [k for k, value in found.items() if placeholders(value) != placeholders(english[k])] == []


def test_the_code_has_the_same_english_texts() -> None:
    common = json.loads((texts.TRANSLATIONS / "en.json").read_text("utf-8"))["common"]
    card = {k.removeprefix(CARD): v for k, v in common.items() if k.startswith(CARD)}
    # The settings page has no texts of its own: without House Alarm it shows nothing.
    assert {k: v for k, v in common.items() if not k.startswith((CARD, PAGE))} == ENGLISH
    block = re.search(r"const ENGLISH = {\n(.*?)^  };", CARD_FILE.read_text("utf-8"), re.S | re.M)
    assert block
    assert dict(re.findall(r'^ +(\w+): "(.*)",$', block[1], re.MULTILINE)) == card


@pytest.mark.parametrize("language", ["en", "de"])
def test_texts_are_the_ones_of_0_8_0(language: str) -> None:
    found = read_texts(language)
    for key, value in OLD[language]["push"].items():
        # The space behind the prefix of a test is in the code now.
        assert found[key] == value.strip()
    for key, value in OLD[language]["card"].items():
        assert found[f"{CARD}{key}"] == value


# Looking up a language


@pytest.fixture
def languages(tmp_path: Path) -> Iterator[Path]:
    """A folder of languages to play with; it starts with English only."""
    english = {"common": {**ENGLISH, "card_open": "Open", "card_by": "By"}}
    (tmp_path / "en.json").write_text(json.dumps(english), "utf-8")
    with patch.object(texts, "TRANSLATIONS", tmp_path):
        yield tmp_path


def _add(folder: Path, language: str, **common: Any) -> None:
    (folder / f"{language}.json").write_text(json.dumps({"common": common}), "utf-8")


def test_region_then_language_then_english(languages: Path) -> None:
    _add(languages, "pt", nobody="ninguém", someone="alguém", card_open="Aberto")
    _add(languages, "pt-BR", nobody="ninguém (BR)")
    found = read_texts("pt-BR")
    assert (found["nobody"], found["someone"], found["manual"]) == (
        "ninguém (BR)",
        "alguém",
        "Triggered by hand",
    )
    assert (found["card_open"], found["card_by"]) == ("Aberto", "By")
    assert read_texts("pt-PT")["nobody"] == read_texts("pt")["nobody"] == "ninguém"
    assert read_texts("fr") == read_texts("en-GB") == read_texts("en")


@pytest.mark.parametrize(
    "content",
    [b"", b"{", b"[]", b"{}", b'{"common": []}', b'{"common": null}', b"\xff\xfe\x00", b"[" * 100000],
    ids=["empty", "cut off", "list", "no section", "section a list", "null", "binary", "deep"],
)
@pytest.mark.parametrize("broken", ["de", "en"])
def test_a_broken_file(
    languages: Path, caplog: pytest.LogCaptureFixture, content: bytes, broken: str
) -> None:
    (languages / f"{broken}.json").write_bytes(content)
    found = read_texts("de")
    assert {key: found[key] for key in ENGLISH} == ENGLISH
    assert f"Cannot use {broken}.json" in caplog.text


def test_files_that_cannot_be_read(languages: Path, caplog: pytest.LogCaptureFixture) -> None:
    (languages / "de.json").mkdir()
    assert read_texts("de")["nobody"] == "nobody"
    assert "Cannot use de.json" in caplog.text
    with patch.object(texts, "TRANSLATIONS", MagicMock(glob=MagicMock(side_effect=OSError("gone")))):
        assert read_texts("de") == ENGLISH
    assert "Cannot read the languages" in caplog.text


@pytest.mark.parametrize(
    "value",
    ["Rauch: {raum}", "Rauch", "Rauch: {room} {room2}", "Rauch: {room", "", "  ", None, 7, ["{room}"]],
)
def test_one_text_that_cannot_be_used(
    languages: Path, caplog: pytest.LogCaptureFixture, value: Any
) -> None:
    """Only this one is in English."""
    _add(languages, "de", smoke_title=value, nobody="niemand")
    found = read_texts("de")
    assert (found["smoke_title"], found["nobody"]) == (ENGLISH["smoke_title"], "niemand")
    assert "Cannot use the text smoke_title in de.json" in caplog.text


# In Home Assistant


async def _smoke_push(
    hass: HomeAssistant, house: dict[str, str], phones: dict[str, TestPhone]
) -> dict[str, Any]:
    await setup_alarm(
        hass, make_options(house, **{CONF_SMOKE_RECIPIENTS: [phones["a"].device_id]})
    )
    await set_state(hass, SMOKE, "on")
    return phones["a"].calls[-1].data


async def test_a_push_does_not_need_its_language(
    hass: HomeAssistant, house: dict[str, str], phones: dict[str, TestPhone], languages: Path
) -> None:
    (languages / "de.json").write_text("{", "utf-8")
    (languages / "en.json").unlink()
    hass.config.language = "de"
    push = await _smoke_push(hass, house, phones)
    assert push["title"].startswith("🧯 SMOKE ALARM: ")


async def test_pushes_follow_home_assistant(
    hass: HomeAssistant, house: dict[str, str], phones: dict[str, TestPhone]
) -> None:
    assert text(hass, "nobody") == "nobody"
    await _smoke_push(hass, house, phones)
    # Changed in the settings: no restart needed.
    await hass.config.async_update(language="de")
    await hass.async_block_till_done()
    assert text(hass, "nobody") == "niemand"
    with patch.object(texts, "read_texts") as read:
        await hass.config.async_update(location_name="Test")
        await hass.async_block_till_done()
    read.assert_not_called()
    await set_state(hass, SMOKE, "off")
    await set_state(hass, SMOKE, "on")
    assert phones["a"].calls[-1].data["title"].startswith("🧯 RAUCHALARM: ")


async def test_the_last_language_wins(hass: HomeAssistant) -> None:
    """Two changes in a row: the files are read in threads, in any order."""
    slow = threading.Event()

    def read(language: str) -> dict[str, str]:
        if language == "de":
            slow.wait(5)
        return {"nobody": language}

    with patch.object(texts, "read_texts", read):
        await texts.async_setup_texts(hass)
        await hass.config.async_update(language="de")
        await hass.config.async_update(language="fr")
        async with asyncio.timeout(5):
            while text(hass, "nobody") != "fr":
                await asyncio.sleep(0.01)
        slow.set()
        await hass.async_block_till_done()
    assert text(hass, "nobody") == "fr"


async def test_files_are_not_read_in_the_event_loop(hass: HomeAssistant, house: dict[str, str]) -> None:
    threads = []

    def read(language: str) -> dict[str, str]:
        threads.append(threading.current_thread())
        return read_texts(language)

    with patch.object(texts, "read_texts", read):
        await setup_alarm(hass, make_options(house))
        await texts.async_card_texts(hass, "de")
    assert len(threads) == 2
    assert threading.current_thread() not in threads


@pytest.mark.parametrize(
    ("language", "disarm"),
    [("de", "Entschärfen"), ("de-AT", "Entschärfen"), ("en", "Disarm"), ("../de", "Disarm")],
)
async def test_the_card_gets_the_texts_of_the_user(
    hass: HomeAssistant, language: str, disarm: str
) -> None:
    connection = MagicMock()
    websocket_card_texts(
        hass, connection, {"id": 5, "type": "house_alarm/card_texts", "language": language}
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    number, sent = connection.send_result.call_args.args
    assert number == 5
    assert sent["disarm"] == disarm
    # Nothing but the card.
    assert sent.keys() == OLD["en"]["card"].keys()


async def test_only_changed_push_texts_are_kept(
    hass: HomeAssistant, house: dict[str, str]
) -> None:
    """The form shows the texts of the language; left as they are, they follow it."""
    hass.config.language = "de"
    own = {"water_title": "Eigener Titel"}
    entry = await setup_alarm(hass, make_options(house, **own))
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "texts"}
    )
    assert result["type"] is FlowResultType.FORM
    shown = {
        str(key): key.description["suggested_value"]
        for key in result["data_schema"].schema
        if key.description
    }
    assert shown["water_title"] == "Eigener Titel"
    assert shown["smoke_title"] == OLD["de"]["push"]["smoke_title"]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**shown, "smoke_message": "Geändert"}
    )
    kept = {key: value for key, value in entry.options.items() if key in OLD["de"]["push"]}
    assert kept == {"water_title": "Eigener Titel", "smoke_message": "Geändert"}


def test_render_never_fails() -> None:
    """An alarm push goes out whatever a text of the user looks like."""

    class Broken:
        def __format__(self, spec: str) -> str:
            raise RuntimeError("cannot be shown")

    assert render("Leak at {sensor}", sensor="Washing machine") == "Leak at Washing machine"
    # Unknown names stay, so the text still says something.
    assert render("{sensor} in {raum}", sensor="Sensor") == "Sensor in {raum}"
    for template in ("{sensor[name]}", "{sensor.upper}", "{0}", "{}", "{sensor!r}", "{x:%H}", "{"):
        assert render(template, sensor="Sensor") == template
    assert render("Leak at {sensor}", sensor=Broken()) == "Leak at {sensor}"

