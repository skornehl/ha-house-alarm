"""README.de.md says the same as README.md, with the words of the German interface."""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterator
import json
from pathlib import Path
import re
from typing import Any, NamedTuple

import pytest
import yaml

from custom_components.house_alarm.texts import TEXTS

ROOT = Path(__file__).parent.parent
COMPONENT = ROOT / "custom_components" / "house_alarm"

# Names of Home Assistant itself, looked up in its frontend (2026.1 and 2026.12).
HOME_ASSISTANT = {
    "Activity": "Aktivität",
    "Add card": "Karte hinzufügen",
    "Add integration": "Integration hinzufügen",
    "Add resource": "Ressource hinzufügen",
    "Configuration error": "Konfigurationsfehler",
    "Configure": "Konfigurieren",
    "Dashboards": "Dashboards",
    "default code": "Standardcode",
    "Delete": "Löschen",
    "Devices & services": "Geräte & Dienste",
    "Download diagnostics": "Diagnosedaten herunterladen",
    "Integration": "Integration",
    "JavaScript module": "JavaScript-Modul",
    "Mobile App": "Mobile-App",
    "Reconfigure": "Neu konfigurieren",
    "Resources": "Ressourcen",
    "Settings": "Einstellungen",
}
# The same in every language.
NAMES = {"House Alarm", "House Alarm Test", "⋮"}


def _strings(data: dict[str, Any], path: str = "") -> Iterator[tuple[str, str]]:
    for key, value in data.items():
        if isinstance(value, dict):
            yield from _strings(value, f"{path}{key}.")
        else:
            yield f"{path}{key}", value


def _card(language: str) -> dict[str, str]:
    card = (COMPONENT / "www" / "house-alarm-card.js").read_text(encoding="utf-8")
    block = re.search(rf"^    {language}: {{\n(.*?)^    }},", card, re.DOTALL | re.MULTILINE)
    assert block
    return dict(re.findall(r'^ +(\w+): "(.*)",$', block[1], re.MULTILINE))


def _pairs() -> Iterator[tuple[str, str]]:
    """English text and its German one: forms and entities, card, pushes, Home Assistant."""
    files = (COMPONENT / "translations" / f"{language}.json" for language in ("en", "de"))
    english, german = (dict(_strings(json.loads(f.read_text(encoding="utf-8")))) for f in files)
    for first, second in (
        (english, german),
        (_card("en"), _card("de")),
        (TEXTS["en"], TEXTS["de"]),
    ):
        yield from ((text, second[key]) for key, text in first.items())
    yield from HOME_ASSISTANT.items()
    yield from ((name, name) for name in NAMES)


PAIRS = list(_pairs())


def _german(name: str) -> set[str]:
    """Return what the interface calls this in German; empty if it is not a name."""
    return {german for english, german in PAIRS if english == name}


class Section(NamedTuple):
    """A part of the README below one heading."""

    level: int
    title: str
    blocks: list[tuple[str, str]]
    text: str

    @property
    def prose(self) -> str:
        """The text in one line, without code."""
        return " ".join(re.sub(r"`[^`]+`", "`", self.text).split())

    @property
    def rows(self) -> list[list[str]]:
        """The cells of the tables."""
        lines = [line for line in self.text.splitlines() if line.startswith("|")]
        return [[cell.strip() for cell in line.strip("|").split("|")] for line in lines]

    @property
    def emphasised(self) -> list[str]:
        """What is in bold or italics, without the full stop at the end."""
        found = re.findall(r"\*\*(.+?)\*\*|(?<!\*)\*([^*]+?)\*(?!\*)", self.prose)
        return [(bold or italic).rstrip(".") for bold, italic in found]


def _sections(file: str) -> list[Section]:
    text = (ROOT / file).read_text(encoding="utf-8")
    blocks: list[tuple[str, str]] = []

    def keep(match: re.Match[str]) -> str:
        blocks.append((match[1], match[2]))
        return f"@@{len(blocks) - 1}@@"

    text = re.sub(r"^```(\w*)\n(.*?)^```$", keep, text, flags=re.DOTALL | re.MULTILINE)
    parts = re.split(r"^(#+) (.+)$", text, flags=re.MULTILINE)
    return [
        Section(
            len(level),
            title,
            [blocks[int(number)] for number in re.findall(r"@@(\d+)@@", body)],
            re.sub(r"@@\d+@@", "", body),
        )
        for level, title, body in zip(parts[1::3], parts[2::3], parts[3::3], strict=True)
    ]


ENGLISH = _sections("README.md")
GERMAN = _sections("README.de.md")
BOTH = [
    pytest.param(english, german, id=english.title)
    for english, german in zip(ENGLISH, GERMAN, strict=False)
]


def test_same_headings() -> None:
    assert [s.level for s in GERMAN] == [s.level for s in ENGLISH]


def test_each_links_to_the_other() -> None:
    assert "\n\n**English** | [Deutsch](README.de.md)\n\n" in ENGLISH[0].text
    assert "\n\n[English](README.md) | **Deutsch**\n\n" in GERMAN[0].text


@pytest.mark.parametrize(("english", "german"), BOTH)
def test_same_structure(english: Section, german: Section) -> None:
    """Lists, tables, links and numbers: a change in one file only shows here."""
    assert [[bool(cell) for cell in row] for row in german.rows] == [
        [bool(cell) for cell in row] for row in english.rows
    ]
    for pattern in (r"^- ", r"^\d+\. "):
        assert len(re.findall(pattern, german.text, re.MULTILINE)) == len(
            re.findall(pattern, english.text, re.MULTILINE)
        ), pattern
    link, number = r"\]\((http[^)]+)\)", r"\d+(?::\d+)?"
    assert re.findall(link, german.text) == re.findall(link, english.text)
    assert Counter(re.findall(number, german.prose)) == Counter(re.findall(number, english.prose))


@pytest.mark.parametrize(("english", "german"), BOTH)
def test_same_technical_names(english: Section, german: Section) -> None:
    inline = r"`([^`]+)`"
    assert Counter(re.findall(inline, german.text)) == Counter(re.findall(inline, english.text))


def _without_words(block: tuple[str, str]) -> Any:
    """Return an example without what may be translated."""
    language, code = block
    if language != "yaml":
        return block

    def blank(data: Any) -> Any:
        if isinstance(data, dict):
            return {k: "" if k in ("alias", "message") else blank(v) for k, v in data.items()}
        return [blank(item) for item in data] if isinstance(data, list) else data

    return blank(yaml.safe_load(code))


@pytest.mark.parametrize(("english", "german"), BOTH)
def test_same_examples(english: Section, german: Section) -> None:
    assert [_without_words(b) for b in german.blocks] == [_without_words(b) for b in english.blocks]


@pytest.mark.parametrize(("english", "german"), BOTH)
def test_names_of_the_german_interface(english: Section, german: Section) -> None:
    """Whoever reads a name in the interface finds it in the README, and the other way round."""
    # Menus, fields and entities in bold or italics; menus as a path.
    wanted = Counter(
        name for path in english.emphasised for name in path.split(" → ") if _german(name)
    )
    found = Counter(name for path in german.emphasised for name in path.split(" → "))
    for name, count in wanted.items():
        assert sum(found[german_name] for german_name in _german(name)) >= count, name
    # Every step of a path is a name; nothing else has an arrow.
    for section, names in ((english, {e for e, _ in PAIRS}), (german, {g for _, g in PAIRS})):
        for path in section.emphasised:
            if " → " in path:
                assert set(path.split(" → ")) <= names, path
    # Tables: the same cell, which can list several.
    for english_row, german_row in zip(english.rows, german.rows, strict=True):
        for english_cell, german_cell in zip(english_row, german_row, strict=True):
            if translated := _german(english_cell.replace("**", "")):
                assert german_cell.replace("**", "") in translated, english_cell
                continue
            for name in english_cell.split(", "):
                if translated := _german(name):
                    assert any(text in german_cell for text in translated), name


@pytest.mark.parametrize(("english", "german"), BOTH)
def test_messages_of_the_german_interface(english: Section, german: Section) -> None:
    """Messages in quotes, or a part of them."""
    quoted = re.findall(r"„([^“]+)“", german.prose)
    for message in re.findall(r'"([^"]+)"', english.prose):
        translated = {g for e, g in PAIRS if message in e}
        assert translated, message
        assert any(q in text for q in quoted for text in translated), message


def test_references_to_headings() -> None:
    """"See *Examples*" names a heading of the same file."""
    titles = {e.title: g.title for e, g in zip(ENGLISH, GERMAN, strict=True)}
    for english, german in zip(ENGLISH, GERMAN, strict=True):
        found = Counter(german.emphasised)
        for title, count in Counter(english.emphasised).items():
            if title in titles:
                assert found[titles[title]] >= count, (english.title, title)
