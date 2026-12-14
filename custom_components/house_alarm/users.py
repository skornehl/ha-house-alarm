"""Users with a code of their own, each of them a sub-entry.

Versions before them know one code, in the options. A copy of one user's hash
stays there: without it, going back to such a version would let anybody disarm
without a code.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType

from homeassistant.config_entries import ConfigEntry, ConfigSubentry
from homeassistant.core import HomeAssistant, callback

from .const import (
    ALL_PARTITIONS,
    CONF_CODE_FORMAT,
    CONF_CODE_HASH,
    CONF_CODE_USER,
    CONF_ENABLED,
    CONF_PARTITIONS,
    CONF_RIGHTS,
    SUBENTRY_USER,
)
from .texts import text


class Right(StrEnum):
    """What a user may do with the code."""

    ARM = "arm"
    DISARM = "disarm"
    ACKNOWLEDGE = "acknowledge"


@dataclass(frozen=True, slots=True)
class User:
    """A user; name and hash stay out of the text form, which logs show."""

    key: str
    name: str = field(repr=False)
    code_hash: str = field(repr=False)
    code_format: str
    enabled: bool
    rights: frozenset[str]
    # Keys of partitions, deleted ones too: an empty list must not mean all.
    partitions: frozenset[str]

    def may(self, right: Right, partition: str) -> bool:
        """Return whether the user may do this in a partition."""
        return (
            self.enabled
            and right in self.rights
            and not self.partitions.isdisjoint((partition, ALL_PARTITIONS))
        )

    @property
    def unlimited(self) -> bool:
        """Return whether the user may do everything everywhere."""
        return self.enabled and self.rights.issuperset(Right) and ALL_PARTITIONS in self.partitions


def users(entry: ConfigEntry) -> list[User]:
    """Return the users as they are now, the oldest first."""
    return [
        User(
            key=key,
            name=subentry.title,
            code_hash=subentry.data[CONF_CODE_HASH],
            code_format=subentry.data[CONF_CODE_FORMAT],
            enabled=subentry.data[CONF_ENABLED],
            rights=frozenset(subentry.data[CONF_RIGHTS]),
            partitions=frozenset(subentry.data[CONF_PARTITIONS]),
        )
        for key, subentry in entry.subentries.items()
        if subentry.subentry_type == SUBENTRY_USER
    ]


def _user_to_copy(known: list[User]) -> User | None:
    """Return whose code an older version should ask for.

    Somebody's as long as there is a user, or that version would ask for none.
    """
    unlimited = [user for user in known if user.unlimited]
    disarming = [user for user in known if user.enabled and Right.DISARM in user.rights]
    return next(iter([*unlimited, *disarming, *known]), None)


@callback
def async_copy_code(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Keep the code of one user in the options; return whether that changed them."""
    options = {
        key: value
        for key, value in entry.options.items()
        if key not in (CONF_CODE_HASH, CONF_CODE_FORMAT, CONF_CODE_USER)
    }
    if (user := _user_to_copy(users(entry))) is not None:
        options |= {
            CONF_CODE_HASH: user.code_hash,
            CONF_CODE_FORMAT: user.code_format,
            CONF_CODE_USER: user.key,
        }
    if options == entry.options:
        return False
    return hass.config_entries.async_update_entry(entry, options=options)


@callback
def async_take_over_code(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Turn the code of an older version into a user, before anything is set up.

    Can be repeated: what is already there is not added again.
    """
    stored = entry.options.get(CONF_CODE_HASH)
    owner = entry.options.get(CONF_CODE_USER)
    changed = {
        CONF_CODE_HASH: stored,
        CONF_CODE_FORMAT: entry.options.get(CONF_CODE_FORMAT, "text"),
    }
    if stored and owner is None:
        if all(user.code_hash != stored for user in users(entry)):
            hass.config_entries.async_add_subentry(
                entry,
                ConfigSubentry(
                    data=MappingProxyType(
                        {
                            **changed,
                            CONF_ENABLED: True,
                            CONF_RIGHTS: [right.value for right in Right],
                            CONF_PARTITIONS: [ALL_PARTITIONS],
                        }
                    ),
                    subentry_type=SUBENTRY_USER,
                    title=text(hass, "first_user"),
                    unique_id=None,
                ),
            )
    elif stored and (subentry := entry.subentries.get(owner or "")) is not None:
        # Another code was set after going back to an older version.
        if subentry.data[CONF_CODE_HASH] != stored:
            hass.config_entries.async_update_subentry(
                entry, subentry, data={**subentry.data, **changed}
            )
    async_copy_code(hass, entry)
