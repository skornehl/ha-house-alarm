"""Push texts in English and German.

The alarm texts can be changed in the options; the rest follows the language
of Home Assistant. Placeholders that are not known stay as they are.
"""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.core import HomeAssistant

TEXTS: Mapping[str, Mapping[str, str]] = {
    "en": {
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
        "test_prefix": "TEST – not a real alarm. ",
        "manual": "Triggered by hand",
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
        "ended_timeout": "Ended after {minutes} min: {alarm}",
        "still_active": "{sensors} still detects!",
        "arming_title": "⚠️ Armed with open sensors",
        "arming_open": "Left out until closed: {sensors}.",
        "arming_unavailable": "Not answering: {sensors}.",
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
        "missing_fix": "Pick them again in the options of House Alarm.",
        "code_title": "🔐 Wrong code",
        "code_message": "The alarm code was wrong 3 times; it is locked for {minutes} min.",
    },
    "de": {
        "intrusion_home_title": "🕵️ Potenzieller Einbruch: {room}",
        "intrusion_home_message": (
            "{sensor} wurde um {time} geöffnet, die Haustür ist abgeschlossen. "
            "Zu Hause: {people}."
        ),
        "intrusion_home_unanswered": (
            "{sensor} antwortet nicht mehr, obwohl die Anlage scharf ist (Alarm um {time}). "
            "Zu Hause: {people}."
        ),
        "intrusion_away_unanswered": (
            "{sensor} antwortet nicht mehr, obwohl die Anlage scharf ist (Alarm um {time}). "
            "Niemand zu Hause."
        ),
        "intrusion_away_title": "🚔 EINBRUCH: {room}",
        "intrusion_away_message": (
            "{sensor} wurde um {time} geöffnet. Niemand zu Hause, Haustür abgeschlossen."
        ),
        "water_title": "🌊 Wasser erkannt: {room}",
        "water_message": "{sensor} meldet Wasser ({time}).",
        "smoke_title": "🧯 RAUCHALARM: {room}",
        "smoke_message": "{sensor} meldet Rauch ({time})!",
        "carbon_monoxide_title": "☠️ KOHLENMONOXID: {room}",
        "carbon_monoxide_message": (
            "{sensor} meldet Kohlenmonoxid ({time})! Man riecht es nicht. Alle sofort raus an "
            "die frische Luft, dann 112 rufen."
        ),
        "gas_title": "💥 GASALARM: {room}",
        "gas_message": (
            "{sensor} meldet Gas ({time})! Kein Feuer, keine Schalter und Stecker anfassen, nicht "
            "klingeln. Alle raus, dann von draußen 112 rufen."
        ),
        "heat_title": "🔥 HITZEALARM: {room}",
        "heat_message": "{sensor} meldet starke Hitze ({time}), es kann brennen!",
        "kind_carbon_monoxide": "Kohlenmonoxid",
        "kind_gas": "Gas",
        "kind_heat": "Hitze",
        "partition_message": (
            "{sensor} wurde um {time} geöffnet. {partition} ist scharf. Zu Hause: {people}."
        ),
        "partition_unanswered": (
            "{sensor} antwortet nicht mehr, obwohl {partition} scharf ist (Alarm um {time}). "
            "Zu Hause: {people}."
        ),
        "partitions_title": "⚠️ Nicht alles ist scharf",
        "partitions_off": "Noch unscharf: {partitions}.",
        "kind_partition": "Einbruch: {partition}",
        "first_user": "Hauscode",
        "all_partitions": "Alle, auch künftige",
        "test_prefix": "TEST – kein echter Alarm. ",
        "manual": "Von Hand ausgelöst",
        "unknown_room": "unbekannt",
        "nobody": "niemand",
        "someone": "jemand",
        "action_acknowledge": "🔕 Alarm aus",
        "unlocked": "Die Haustür wurde während des Alarms aufgeschlossen.",
        "cleared": "Kein Melder meldet mehr.",
        "acknowledged_title": "🔕 Alarm quittiert",
        "acknowledged_message": "{by} hat quittiert: {alarm}",
        "ended_title": "✅ Alarm beendet",
        "ended_disarmed": "Entschärft: {alarm}",
        "ended_cleared": "Kein Melder meldet mehr: {alarm}",
        "ended_timeout": "Nach {minutes} min beendet: {alarm}",
        "still_active": "{sensors} meldet weiterhin!",
        "arming_title": "⚠️ Scharf mit offenen Meldern",
        "arming_open": "Bis zum Schließen ausgenommen: {sensors}.",
        "arming_unavailable": "Antworten nicht: {sensors}.",
        "fault_title": "⚠️ Störung: {sensor}",
        "fault_unavailable": "{sensor} ({room}) antwortet seit {minutes} min nicht.",
        "fault_jammed": "{sensor} ist blockiert.",
        "missing_title": "⚠️ Fehlt in Home Assistant",
        "missing_message": "Nicht mehr in Home Assistant: {names}.",
        "missing_lock": (
            "Ohne das Schloss schärft Abschließen nicht mehr und Aufschließen entschärft "
            "nicht mehr, nutze das Panel."
        ),
        "missing_sensors": "Fehlende Melder lösen keinen Alarm aus.",
        "missing_fix": "In den Optionen von House Alarm neu auswählen.",
        "code_title": "🔐 Falscher Code",
        "code_message": "Der Alarmcode war 3-mal falsch; er ist für {minutes} min gesperrt.",
    },
}


def language(hass: HomeAssistant) -> str:
    """Return "de" for German, else "en"."""
    return "de" if hass.config.language.split("-")[0] == "de" else "en"


def text(hass: HomeAssistant, key: str) -> str:
    """Return a built-in text in the language of Home Assistant."""
    return TEXTS[language(hass)][key]


class _Keep(dict[str, Any]):
    """Leaves unknown placeholders as they are."""

    def __missing__(self, key: str) -> str:
        return f"{{{key}}}"


def render(template: str, **values: Any) -> str:
    """Fill in the placeholders; a broken template is sent as it is."""
    try:
        return template.format_map(_Keep(values))
    except (ValueError, IndexError, AttributeError):
        return template
