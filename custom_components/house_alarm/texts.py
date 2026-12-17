"""The texts of the pushes, the card and the settings page, in the language of the reader.

Every language is one file, ``translations/<language>.json``; these texts are in
its section ``common``, the ones of the card with ``card_`` in front, the ones of
the settings page with ``page_``. Nothing in the code knows which languages there
are.

A text is looked up in the language with its region (pt-BR), then without (pt),
then in English, each on its own. Home Assistant itself skips the second step,
so the files are read here. The English texts of the pushes are in the code, too:
an alarm has to reach the phones whatever is wrong with a text.

One thing cannot be helped here: at a start, Home Assistant does not load an
integration at all when the file of its language is no valid JSON. The tests
read every file.
"""
from __future__ import annotations

from collections.abc import Collection, Mapping
import json
import logging
from pathlib import Path
from string import Formatter
from typing import Any

from homeassistant.const import EVENT_CORE_CONFIG_UPDATE
from homeassistant.core import Event, HomeAssistant, callback
from homeassistant.util.hass_dict import HassKey

from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)

TRANSLATIONS = Path(__file__).parent / "translations"
SECTION = "common"
CARD = "card_"
PAGE = "page_"
# The forms of the page besides the one of the house: the sub-entry and its steps.
PAGE_FORMS: Mapping[str, tuple[str, tuple[str, ...]]] = {
    "partition": ("partition", ()),
    "user": ("user", ("reconfigure",)),
    "new_user": ("user", ("user",)),
}

# Pushes follow the language of Home Assistant: its texts, always complete.
_CURRENT: HassKey[Mapping[str, str]] = HassKey(f"{DOMAIN}_texts")

# The same as in translations/en.json, which a test checks.
ENGLISH: Mapping[str, str] = {
    "intrusion_home_title": "🕵️ Possible break-in: {room}",
    "intrusion_home_message": (
        "{sensor} opened at {time} while the door is locked. At home: {people}."
    ),
    "intrusion_home_unanswered": (
        "{sensor} stopped answering while armed (alarm at {time}). At home: {people}."
    ),
    "intrusion_away_title": "🚔 BREAK-IN: {room}",
    "intrusion_away_message": "{sensor} opened at {time}. Nobody at home, door locked.",
    "intrusion_away_unanswered": (
        "{sensor} stopped answering while armed (alarm at {time}). Nobody at home."
    ),
    "water_title": "🌊 Water detected: {room}",
    "water_message": "{sensor} detects water ({time}).",
    "smoke_title": "🧯 SMOKE ALARM: {room}",
    "smoke_message": "{sensor} detects smoke ({time})!",
    "carbon_monoxide_title": "☠️ CARBON MONOXIDE: {room}",
    "carbon_monoxide_message": (
        "{sensor} detects carbon monoxide ({time})! You cannot smell it. Everybody out into "
        "fresh air now, then call the emergency services."
    ),
    "gas_title": "💥 GAS ALARM: {room}",
    "gas_message": (
        "{sensor} detects gas ({time})! No flames, do not touch switches or plugs, do not "
        "ring. Everybody out, then call the emergency services from outside."
    ),
    "heat_title": "🔥 HEAT ALARM: {room}",
    "heat_message": "{sensor} detects strong heat ({time}), there may be a fire!",
    "kind_intrusion": "break-in",
    "kind_water": "water",
    "kind_smoke": "smoke",
    "kind_carbon_monoxide": "carbon monoxide",
    "kind_gas": "gas",
    "kind_heat": "heat",
    "partition_message": "{sensor} opened at {time}. {partition} is armed. At home: {people}.",
    "partition_unanswered": (
        "{sensor} stopped answering while {partition} is armed (alarm at {time}). "
        "At home: {people}."
    ),
    "partitions_title": "⚠️ Not everything is armed",
    "partitions_off": "Still off: {partitions}.",
    "kind_partition": "break-in: {partition}",
    "first_user": "House code",
    "all_partitions": "All, also later ones",
    "test_prefix": "TEST – not a real alarm.",
    "manual": "Triggered by hand",
    "manual_hazard": "Raised by hand at {time}.",
    "manual_intrusion_home": "Raised by hand at {time}. At home: {people}.",
    "manual_intrusion_away": "Raised by hand at {time}. Nobody at home.",
    "manual_partition": "Raised by hand at {time}. {partition} is armed. At home: {people}.",
    "unknown_room": "unknown",
    "nobody": "nobody",
    "someone": "someone",
    "action_acknowledge": "🔕 Alarm off",
    "unlocked": "The door was unlocked during the alarm.",
    "cleared": "No sensor detects any more.",
    "acknowledged_title": "🔕 Alarm acknowledged",
    "acknowledged_message": "{by} acknowledged: {alarm}",
    "ended_title": "✅ Alarm over",
    "ended_disarmed": "Disarmed: {alarm}",
    "ended_cleared": "No sensor detects any more: {alarm}",
    "ended_test_over": "Test mode is over: {alarm}",
    "ended_timeout": "Ended after {minutes} min: {alarm}",
    "still_active": "{sensors} still detects!",
    "arming_title": "⚠️ Armed with open sensors",
    "arming_open": "Left out until closed: {sensors}.",
    "arming_unavailable": "Not answering: {sensors}.",
    "not_locked_title": "🔓 The door is not locked",
    "not_locked_door_open": "Not locked, because it is open: {sensors}.",
    "not_locked_jammed": "{lock} is jammed.",
    "not_locked_unavailable": "{lock} does not answer.",
    "not_locked_failed": "{lock} could not be locked.",
    "not_locked_timeout": "{lock} should be locked by now, but does not say so.",
    "not_locked_unlocked_again": "{lock} said that it is locked, and then unlocked again.",
    "not_locked_restarted": (
        "Home Assistant restarted at that moment, so {lock} was not told to lock."
    ),
    "not_locked_armed": "The alarm is armed.",
    "not_locked_disarmed": "The alarm is not armed.",
    "fault_title": "⚠️ Fault: {sensor}",
    "fault_unavailable": "{sensor} ({room}) has not answered for {minutes} min.",
    "fault_jammed": "{sensor} is jammed.",
    "missing_title": "⚠️ Missing in Home Assistant",
    "missing_message": "No longer in Home Assistant: {names}.",
    "missing_lock": (
        "Without the lock, locking the door no longer arms and unlocking no longer "
        "disarms the alarm, use the panel."
    ),
    "missing_sensors": "Missing sensors raise no alarm.",
    "missing_fix": "Pick them again in the settings of House Alarm.",
    "code_title": "🔐 Wrong code",
    "code_message": "The alarm code was wrong 3 times; it is locked for {minutes} min.",
}


def placeholders(text: str) -> set[str]:
    """Return the names in curly brackets; raises ValueError if they are broken."""
    return {name for _, name, _, _ in Formatter().parse(text) if name is not None}


def _files(language: str) -> list[Path]:
    """Return the files for a language, the next best ones first."""
    # By name, not by path: the language can come from a browser.
    try:
        files = {path.stem: path for path in TRANSLATIONS.glob("*.json")}
    except OSError as err:
        _LOGGER.error("Cannot read the languages, texts are in English: %s", err)
        return []
    names = dict.fromkeys(("en", language.split("-")[0], language))
    return [files[name] for name in names if name in files]


def read_texts(language: str) -> dict[str, str]:
    """Return every text in a language, with the next best one where it has none.

    Reads files. Never raises: what cannot be used is logged and left out.
    """
    texts = dict(ENGLISH)
    for path in _files(language):
        texts.update(_read_file(path, texts))
    return texts


def read_page_texts(language: str) -> dict[str, dict[str, Any]]:
    """Return the texts of the settings page.

    What a setting is called, what it does and what can be wrong with it is the
    same as in the dialog. Those of partitions and users are on their own: some
    settings have the name of one of the house, but another text. Reads files,
    and never raises either.
    """
    texts: dict[str, dict[str, Any]] = {"label": {}, "help": {}, "error": {}, "kind": {}}
    texts |= {name: {"label": {}, "help": {}, "error": {}} for name in PAGE_FORMS}
    for path in _files(language):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            _add_form(texts, data["options"])
            for name, (kind, steps) in PAGE_FORMS.items():
                _add_form(texts[name], data["config_subentries"][kind], steps)
            texts["kind"] |= data["selector"]["alarm_kind"]["options"]
        except Exception as err:
            _LOGGER.error("Cannot use %s for the settings page: %r", path.name, err)
    known = read_texts(language)
    for prefix in (CARD, PAGE):
        # The card has the names of the modes; a text of the page comes first.
        texts.setdefault("text", {}).update(
            {key.removeprefix(prefix): text for key, text in known.items() if key.startswith(prefix)}
        )
    return texts


def _add_form(
    texts: dict[str, Any], dialog: Mapping[str, Any], steps: Collection[str] = ()
) -> None:
    """Add what a dialog says about its fields, in some steps or in all of them."""
    for name, step in dialog["step"].items():
        if not steps or name in steps:
            texts["label"] |= step.get("data", {})
            texts["help"] |= step.get("data_description", {})
    texts["error"] |= dialog["error"]


def _read_file(path: Path, english: Mapping[str, str]) -> dict[str, str]:
    """Return the texts of a file that can be used."""
    try:
        found = json.loads(path.read_text(encoding="utf-8"))[SECTION].items()
    except Exception as err:
        _LOGGER.error("Cannot use %s, its texts are in another language: %r", path.name, err)
        return {}
    texts = {}
    for key, text in found:
        try:
            usable = bool(text.strip()) and (
                key not in english or placeholders(text) == placeholders(english[key])
            )
        except (AttributeError, ValueError):
            usable = False
        if usable:
            texts[key] = text
        else:
            _LOGGER.error("Cannot use the text %s in %s", key, path.name)
    return texts


async def async_setup_texts(hass: HomeAssistant) -> None:
    """Load the texts in the language of Home Assistant, and again when it changes."""

    async def load(event: Event | None = None) -> None:
        if event is not None and "language" not in event.data:
            return
        language = hass.config.language
        texts = await hass.async_add_executor_job(read_texts, language)
        if language == hass.config.language:
            # Not changed again in the meantime.
            hass.data[_CURRENT] = texts

    hass.bus.async_listen(EVENT_CORE_CONFIG_UPDATE, load)
    await load()


async def async_card_texts(hass: HomeAssistant, language: str) -> dict[str, str]:
    """Return the texts of the card in the language of a user."""
    texts = await hass.async_add_executor_job(read_texts, language)
    return {key.removeprefix(CARD): text for key, text in texts.items() if key.startswith(CARD)}


@callback
def text(hass: HomeAssistant, key: str) -> str:
    """Return a built-in text in the language of Home Assistant."""
    return hass.data.get(_CURRENT, ENGLISH)[key]


class _Keep(dict[str, Any]):
    """Leaves unknown placeholders as they are."""

    def __missing__(self, key: str) -> str:
        return f"{{{key}}}"


PLACEHOLDERS = ("room", "sensor", "time", "people", "partition")


def plain_placeholders(template: str) -> set[str] | None:
    """Return the names in curly brackets, or None if one is more than a name.

    ``{sensor[name]}`` or ``{sensor.upper}`` would reach into the values.
    """
    try:
        fields = [
            (name, spec, conversion)
            for _, name, spec, conversion in Formatter().parse(template)
            if name is not None
        ]
    except ValueError:
        return None
    if any(not name.isidentifier() or spec or conversion for name, spec, conversion in fields):
        return None
    return {name for name, _, _ in fields}


def render(template: str, **values: Any) -> str:
    """Fill in the placeholders; a template that cannot be filled in is sent as it is.

    An alarm push has to go out, whatever a text of the user looks like.
    """
    if plain_placeholders(template) is None:
        return template
    try:
        return template.format_map(_Keep(values))
    except Exception:  # noqa: BLE001
        return template
