"""Configured entities that no longer exist in Home Assistant.

Deleting a device, or moving it to another integration, takes its entities out
of the registry. House Alarm then watches them no more, so it tells once: a
push, a log line, a bus event and a repair issue. Every deletion reloads the
entry; what was told is stored, so only something new is told again.
"""
from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from typing import TYPE_CHECKING, Any

from homeassistant.core import CALLBACK_TYPE, callback, valid_entity_id
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.util import dt as dt_util

from .const import CONF_FAULT_DELAY, DOMAIN, EVENT_FAULT
from .engine import MAIN
from .helpers import option

if TYPE_CHECKING:
    from .runtime import HouseAlarm

_LOGGER = logging.getLogger(__name__)

ISSUE_MISSING = "missing_entities"
REASON_MISSING = "missing"
# Devices are often deleted one after the other: wait until it is quiet.
SETTLE = timedelta(seconds=60)


@dataclass(frozen=True, slots=True)
class _Gone:
    """Since when an entity is missing and whether that was told."""

    since: datetime
    told: bool = False


class MissingEntities:
    """Tells about the configured entities that are missing."""

    def __init__(self, alarm: HouseAlarm) -> None:
        """Prepare; ``async_update`` does the work after every start."""
        self.hass = alarm.hass
        self._alarm = alarm
        # Stored reference -> since when.
        self._gone: dict[str, _Gone] = {}
        self._timer: CALLBACK_TYPE | None = None

    def __contains__(self, stored: str) -> bool:
        """Return whether a stored reference is missing."""
        return stored in self._gone

    def __iter__(self) -> Iterator[str]:
        """Iterate over the missing stored references."""
        return iter(self._gone)

    def as_dict(self) -> dict[str, Any]:
        """Return what is missing for storage."""
        return {
            stored: {"since": gone.since.isoformat(), "told": gone.told}
            for stored, gone in self._gone.items()
        }

    def load(self, data: Mapping[str, Any]) -> list[str]:
        """Restore what was missing and told; return what could not be read."""
        self._gone = {}
        unread = []
        for stored, gone in data.items():
            try:
                self._gone[stored] = _Gone(datetime.fromisoformat(gone["since"]), gone["told"])
            except (KeyError, TypeError, ValueError):
                # Counts as missing since this start.
                unread.append(f"missing {stored}")
        return unread

    @callback
    def async_stop(self) -> None:
        """Stop waiting; the next start goes on."""
        if self._timer is not None:
            self._timer()
            self._timer = None

    @callback
    def async_update(self, missing: Iterable[str], now: datetime) -> None:
        """Take over what is missing at a start."""
        before = self._gone
        self._gone = {
            # It may be late again after this start: wait for it from now on.
            stored: before[stored]
            if stored in before and (before[stored].told or not valid_entity_id(stored))
            else _Gone(now)
            for stored in missing
        }
        if not self._gone:
            ir.async_delete_issue(self.hass, DOMAIN, ISSUE_MISSING)
            if any(gone.told for gone in before.values()):
                _LOGGER.info("No configured entity is missing any more")
            return
        if not self._gone.keys() <= before.keys():
            # Something new: show the issue again even if it was ignored.
            ir.async_delete_issue(self.hass, DOMAIN, ISSUE_MISSING)
        ir.async_create_issue(
            self.hass,
            DOMAIN,
            ISSUE_MISSING,
            is_fixable=False,
            severity=ir.IssueSeverity.WARNING,
            translation_key=ISSUE_MISSING,
            translation_placeholders={"entities": ", ".join(self._entity_ids(self._gone))},
        )
        self._tell(now)

    def _entity_ids(self, stored: Iterable[str]) -> list[str]:
        return sorted(self._alarm.entity_id(item) for item in stored)

    def _due(self) -> dict[str, datetime]:
        """Return when to tell about each entity that was not told yet.

        One without a registry entry may only be late after a start, so it gets
        the time of a sensor that does not answer.
        """
        delay = timedelta(minutes=option(self._alarm.entry.options, CONF_FAULT_DELAY))
        waiting = {stored: gone.since for stored, gone in self._gone.items() if not gone.told}
        deleted = [since for stored, since in waiting.items() if not valid_entity_id(stored)]
        settled = min(max(deleted) + SETTLE, min(deleted) + delay) if deleted else None
        return {
            stored: since + delay if settled is None or valid_entity_id(stored) else settled
            for stored, since in waiting.items()
        }

    @callback
    def _tell(self, now: datetime) -> None:
        self.async_stop()
        due = self._due()
        if new := [stored for stored, when in due.items() if when <= now]:
            self._gone |= {stored: _Gone(self._gone[stored].since, told=True) for stored in new}
            alarm = self._alarm
            entity_ids = self._entity_ids(new)
            _LOGGER.warning(
                "No longer in Home Assistant: %s. Pick them again in the settings of House Alarm",
                ", ".join(entity_ids),
            )
            for stored in sorted(new, key=alarm.entity_id):
                owner = alarm.house.partition_of(stored)
                self.hass.bus.async_fire(
                    EVENT_FAULT,
                    {
                        "entity_id": alarm.entity_id(stored),
                        "reason": REASON_MISSING,
                        **alarm.partition_values(owner.partition if owner else MAIN),
                    },
                )
            alarm.push.send_missing(new, [s for s, g in self._gone.items() if g.told])
            alarm.async_save_soon()
        if later := [when for when in due.values() if when > now]:
            self._timer = async_track_point_in_utc_time(self.hass, self._on_timer, min(later))

    @callback
    def _on_timer(self, _now: datetime) -> None:
        self._timer = None
        self._tell(dt_util.utcnow())
