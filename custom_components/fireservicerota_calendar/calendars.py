"""Opens the calendar the options describe."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant

from .account import AccountApi, AccountProvider
from .const import (
    CONF_ACCOUNT_CALENDAR,
    CONF_BOTH_WAYS,
    CONF_CALDAV_CALENDAR,
    CONF_CALDAV_PASSWORD,
    CONF_CALDAV_URL,
    CONF_CALDAV_USERNAME,
    CONF_DUTY_CALENDAR,
    CONF_ICS_URL,
    CONF_SOURCE_CALENDAR,
    CONF_SOURCE_TYPE,
    ICLOUD_CALDAV_URL,
    SOURCE_CALDAV,
    SOURCE_ENTITY,
    SOURCE_GOOGLE,
    SOURCE_ICLOUD,
    SOURCE_OUTLOOK,
)
from .dav import DavCalendar
from .google import GOOGLE
from .outlook import OUTLOOK
from .sources import EntitySource, EventSource, IcsSource
from .twoway import TwoWayCalendar

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

PROVIDERS: dict[str, AccountProvider] = {p.key: p for p in (GOOGLE, OUTLOOK)}
DAV_SOURCES = (SOURCE_ICLOUD, SOURCE_CALDAV)


def is_both_ways(options: Mapping[str, Any]) -> bool:
    """Whether the availability is also put in the calendar."""
    kind = options.get(CONF_SOURCE_TYPE)
    return kind in PROVIDERS or (kind in DAV_SOURCES and options.get(CONF_BOTH_WAYS, False))


def duty_calendar(options: Mapping[str, Any]) -> str | None:
    """The calendar for standby duty, when it is not the calendar of everything else."""
    main = options.get(CONF_ACCOUNT_CALENDAR) or options.get(CONF_CALDAV_CALENDAR)
    duty = options.get(CONF_DUTY_CALENDAR)
    return duty if duty and duty != main else None


def open_two_way(
    hass: HomeAssistant, entry: ConfigEntry, *, duty: bool = False
) -> TwoWayCalendar | None:
    """The calendar of an entry, if it is one that can be written; or its duty calendar."""
    options = entry.options
    kind = options.get(CONF_SOURCE_TYPE)
    duty_id = duty_calendar(options)
    if duty and duty_id is None:
        return None
    if (provider := PROVIDERS.get(kind or "")) is not None:
        if provider.key not in entry.data:
            return None
        api = AccountApi(hass, provider, entry.data[provider.key], entry)
        calendar_id = duty_id if duty and duty_id else options[CONF_ACCOUNT_CALENDAR]
        return provider.open(api, calendar_id, entry.entry_id)
    if kind in DAV_SOURCES:
        return DavCalendar(
            hass,
            options.get(CONF_CALDAV_URL) or ICLOUD_CALDAV_URL,
            options[CONF_CALDAV_USERNAME],
            options[CONF_CALDAV_PASSWORD],
            duty_id if duty and duty_id else options[CONF_CALDAV_CALENDAR],
            "iCloud" if kind == SOURCE_ICLOUD else "CalDAV",
            entry.entry_id,
        )
    return None


def open_calendar(hass: HomeAssistant, entry: ConfigEntry) -> EventSource | None:
    """The calendar of an entry, or None when nothing is synced."""
    options = entry.options
    kind = options.get(CONF_SOURCE_TYPE)
    if kind is None and options.get(CONF_SOURCE_CALENDAR):
        # Set up before there was a choice of sources
        kind = SOURCE_ENTITY
    if kind in (SOURCE_GOOGLE, SOURCE_OUTLOOK):
        return IcsSource(hass, options[CONF_ICS_URL], kind.capitalize())
    if kind == SOURCE_ENTITY and options.get(CONF_SOURCE_CALENDAR):
        return EntitySource(hass, options[CONF_SOURCE_CALENDAR])
    return open_two_way(hass, entry)
