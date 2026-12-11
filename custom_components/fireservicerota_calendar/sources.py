"""The calendars the sync reads: a calendar link (ICS), a CalDAV account, or an entity.

Google and Outlook offer a private link to a calendar in iCalendar format; iCloud, and
other services such as Nextcloud and Fastmail, offer CalDAV. Both are read with the
libraries Home Assistant's own calendar integrations use: ical for the iCalendar data,
including repeating events, and caldav for the CalDAV protocol.
"""

from __future__ import annotations

import datetime as dt
import logging
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlsplit

import aiohttp
from caldav.davclient import DAVClient
from caldav.lib.error import AuthorizationError, DAVError
from homeassistant.components.calendar import DOMAIN as CALENDAR_DOMAIN
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.util import dt as dt_util
from ical.calendar import Calendar
from ical.calendar_stream import IcsCalendarStream
from ical.exceptions import CalendarParseError

from .const import (
    CONF_CALDAV_CALENDAR,
    CONF_CALDAV_PASSWORD,
    CONF_CALDAV_URL,
    CONF_CALDAV_USERNAME,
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

_LOGGER = logging.getLogger(__name__)

TIMEOUT = aiohttp.ClientTimeout(total=30)


class SourceError(Exception):
    """The calendar could not be read."""


class SourceAuthError(SourceError):
    """The calendar refused the user name or password."""


@dataclass(frozen=True, slots=True)
class SourceEvent:
    """An event, or one occurrence of a repeating event."""

    start: dt.date | dt.datetime
    end: dt.date | dt.datetime
    summary: str
    description: str | None = None


class EventSource(Protocol):
    """A calendar to read events from."""

    name: str

    async def async_get_events(self, start: dt.datetime, end: dt.datetime) -> list[SourceEvent]:
        """The events that overlap a period."""


def _events_in(calendar: Calendar, start: dt.datetime, end: dt.datetime) -> list[SourceEvent]:
    """The events and occurrences of repeating events that overlap a period."""
    timeline = calendar.timeline_tz(dt_util.get_default_time_zone())
    return [
        SourceEvent(
            start=event.start,
            end=event.end,
            summary=event.summary or "",
            description=event.description,
        )
        for event in timeline.overlapping(start, end)
    ]


def _parse(ics: str) -> Calendar:
    try:
        return IcsCalendarStream.calendar_from_ics(ics)
    except CalendarParseError as err:
        raise SourceError(f"Not a valid calendar: {err}") from err


def normalize_ics_url(url: str) -> str:
    """A calendar link as an https URL; webcal:// links are https underneath."""
    url = url.strip()
    if url.startswith("webcal://"):
        return f"https://{url.removeprefix('webcal://')}"
    return url


GOOGLE_HOST = "calendar.google.com"


def is_google_link(url: str) -> bool:
    """Whether a link is a Google Calendar link."""
    return urlsplit(normalize_ics_url(url)).hostname == GOOGLE_HOST


def is_google_ical_link(url: str) -> bool:
    """Whether a Google Calendar link is an iCal address, not a web page or embed link."""
    parts = urlsplit(normalize_ics_url(url))
    return parts.hostname == GOOGLE_HOST and parts.path.startswith("/calendar/ical/")


def is_google_public_link(url: str) -> bool:
    """Whether a Google iCal address is the public one, not the secret one.

    The public address ends in /public/basic.ics and works only for a public calendar;
    the secret address ends in /private-<code>/basic.ics and works for any calendar.
    """
    return is_google_ical_link(url) and "/public/" in urlsplit(normalize_ics_url(url)).path


class IcsSource:
    """A calendar link in iCalendar format, such as Google's secret address."""

    def __init__(self, hass: HomeAssistant, url: str, name: str) -> None:
        """Read the calendar at url."""
        self.hass = hass
        self.url = normalize_ics_url(url)
        self.name = name

    async def async_fetch(self) -> Calendar:
        """Download and parse the calendar."""
        session = async_get_clientsession(self.hass)
        try:
            async with session.get(self.url, timeout=TIMEOUT) as response:
                if response.status in (401, 403, 404):
                    raise SourceAuthError(f"The calendar link was refused: {response.status}")
                response.raise_for_status()
                text = await response.text()
        except (TimeoutError, aiohttp.ClientError) as err:
            raise SourceError(f"Could not download the calendar: {type(err).__name__}") from err
        # Parsing a large calendar takes a while: not in the event loop
        return await self.hass.async_add_executor_job(_parse, text)

    async def async_get_events(self, start: dt.datetime, end: dt.datetime) -> list[SourceEvent]:
        """The events that overlap a period."""
        calendar = await self.async_fetch()
        return await self.hass.async_add_executor_job(_events_in, calendar, start, end)


@dataclass(frozen=True, slots=True)
class CalDavCalendar:
    """A calendar of a CalDAV account."""

    url: str
    name: str


def _client(url: str, username: str, password: str) -> DAVClient:
    return DAVClient(url=url, username=username, password=password, timeout=30)


def list_caldav_calendars(url: str, username: str, password: str) -> list[CalDavCalendar]:
    """The calendars of a CalDAV account. Runs in the executor."""
    try:
        with _client(url, username, password) as client:
            calendars = client.principal().calendars()
            return [
                CalDavCalendar(url=str(calendar.url), name=calendar.name or str(calendar.url))
                for calendar in calendars
            ]
    except AuthorizationError as err:
        raise SourceAuthError("The user name or password was refused") from err
    except (DAVError, OSError, ValueError) as err:
        raise SourceError(f"Could not read the calendars: {err}") from err


class CalDavSource:
    """One calendar of a CalDAV account, such as iCloud."""

    def __init__(
        self,
        hass: HomeAssistant,
        url: str,
        username: str,
        password: str,
        calendar_url: str,
        name: str,
    ) -> None:
        """Read the calendar at calendar_url of the account at url."""
        self.hass = hass
        self.name = name
        self._url = url
        self._username = username
        self._password = password
        self._calendar_url = calendar_url

    def _get_events(self, start: dt.datetime, end: dt.datetime) -> list[SourceEvent]:
        try:
            with _client(self._url, self._username, self._password) as client:
                calendar = client.calendar(url=self._calendar_url)
                objects = calendar.search(start=start, end=end, event=True)
                data = [obj.data for obj in objects]
        except AuthorizationError as err:
            raise SourceAuthError("The user name or password was refused") from err
        except (DAVError, OSError, ValueError) as err:
            raise SourceError(f"Could not read the calendar: {err}") from err
        events: list[SourceEvent] = []
        for ics in data:
            events.extend(_events_in(_parse(ics), start, end))
        return events

    async def async_get_events(self, start: dt.datetime, end: dt.datetime) -> list[SourceEvent]:
        """The events that overlap a period."""
        return await self.hass.async_add_executor_job(self._get_events, start, end)


class EntitySource:
    """A calendar entity of another integration in Home Assistant."""

    def __init__(self, hass: HomeAssistant, entity_id: str) -> None:
        """Read the calendar entity entity_id."""
        self.hass = hass
        self.entity_id = entity_id
        self.name = entity_id

    async def async_get_events(self, start: dt.datetime, end: dt.datetime) -> list[SourceEvent]:
        """The events that overlap a period."""
        try:
            response = await self.hass.services.async_call(
                CALENDAR_DOMAIN,
                "get_events",
                {"entity_id": self.entity_id, "start_date_time": start, "end_date_time": end},
                blocking=True,
                return_response=True,
            )
        except HomeAssistantError as err:
            raise SourceError(f"Could not read {self.entity_id}: {err}") from err
        assert response is not None
        result: Any = response[self.entity_id]
        return [
            SourceEvent(
                start=_parse_time(event["start"]),
                end=_parse_time(event["end"]),
                summary=event.get("summary") or "",
                description=event.get("description"),
            )
            for event in result["events"]
        ]


def _parse_time(value: str) -> dt.date | dt.datetime:
    if len(value) == 10:
        return dt.date.fromisoformat(value)
    return dt.datetime.fromisoformat(value)


def source_from_options(hass: HomeAssistant, options: dict[str, Any]) -> EventSource | None:
    """The source the options describe, or None when nothing is synced."""
    kind = options.get(CONF_SOURCE_TYPE)
    if kind is None and options.get(CONF_SOURCE_CALENDAR):
        # Set up before there was a choice of sources
        kind = SOURCE_ENTITY
    if kind in (SOURCE_GOOGLE, SOURCE_OUTLOOK):
        return IcsSource(hass, options[CONF_ICS_URL], kind.capitalize())
    if kind in (SOURCE_ICLOUD, SOURCE_CALDAV):
        return CalDavSource(
            hass,
            options.get(CONF_CALDAV_URL) or ICLOUD_CALDAV_URL,
            options[CONF_CALDAV_USERNAME],
            options[CONF_CALDAV_PASSWORD],
            options[CONF_CALDAV_CALENDAR],
            "iCloud" if kind == SOURCE_ICLOUD else "CalDAV",
        )
    if kind == SOURCE_ENTITY and options.get(CONF_SOURCE_CALENDAR):
        return EntitySource(hass, options[CONF_SOURCE_CALENDAR])
    return None
