"""CalDAV calendars, such as iCloud, read and written."""

from __future__ import annotations

import datetime as dt
from dataclasses import replace
from typing import Any, cast
from urllib.parse import unquote
from uuid import uuid4

from caldav.davclient import DAVClient
from caldav.lib.error import AuthorizationError, DAVError
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util
from icalendar import Calendar as ICalendar
from icalendar import Event as IEvent
from icalendar import Timezone

from .const import CHECK_INTERVAL_DAV
from .sources import (
    SourceAuthError,
    SourceError,
    SourceEvent,
    dav_calendar_client,
    events_in,
    parse_calendar,
)
from .twoway import CalendarItem, Content, GoneError, local_times, make_content, user_events

# The uid of an event this integration makes starts with this and the config entry. A copy
# the user makes gets a uid of its own, so it counts as the user's.
UID_PREFIX = "fireservicerota-"

CONTENT_TYPE = {"Content-Type": "text/calendar; charset=utf-8"}


def _own_item(ics: str, etag: str | None = None) -> CalendarItem | None:
    """The event in a calendar object if this integration made it, else None."""
    events = ICalendar.from_ical(ics).walk("VEVENT")
    if len(events) != 1 or not str(events[0].get("UID", "")).startswith(UID_PREFIX):
        return None
    [event] = events
    if "RRULE" in event or "RDATE" in event:
        # The user made it repeat: now it is the user's
        return None
    uid = str(event["UID"])
    start = event.decoded("DTSTART")
    if "DTEND" in event:
        end = event.decoded("DTEND")
    else:
        end = start + (event.decoded("DURATION") if "DURATION" in event else dt.timedelta(days=1))
    return CalendarItem(
        id=uid,
        content=make_content(
            start, end, str(event.get("SUMMARY", "")), str(event.get("DESCRIPTION", ""))
        ),
        start=start,
        end=end,
        owner=uid.removeprefix(UID_PREFIX).rpartition("-")[0],
        etag=etag,
    )


def _set(event: IEvent, name: str, value: Any) -> None:
    event.pop(name, None)
    if value is not None:
        event.add(name, value)


def _add_time_zones(calendar: ICalendar) -> None:
    """Describe the time zone of the events, as calendar apps expect, once."""
    tzid = str(dt_util.get_default_time_zone())
    if any(str(zone.get("TZID")) == tzid for zone in calendar.walk("VTIMEZONE")):
        return
    today = dt_util.now().date()
    try:
        # Only the years around now, which keeps the description short
        zone = Timezone.from_tzid(
            tzid,
            first_date=today - dt.timedelta(days=366),
            last_date=today + dt.timedelta(days=731),
        )
    except ValueError:
        return
    calendar.subcomponents.insert(0, zone)


def _fill(event: IEvent, content: Content) -> None:
    """Put the content in an event; the rest of it stays as it is."""
    for name, value in zip(("DTSTART", "DTEND"), local_times(content), strict=True):
        # In the time zone of Home Assistant: in UTC some apps show UTC times
        _set(event, name, value)
    event.pop("DURATION", None)
    now = dt_util.utcnow().replace(microsecond=0)
    _set(event, "DTSTAMP", now)
    _set(event, "LAST-MODIFIED", now)
    _set(event, "SUMMARY", content["summary"])
    _set(event, "DESCRIPTION", content["description"])


class DavCalendar:
    """One calendar of a CalDAV account, such as iCloud."""

    check_interval = CHECK_INTERVAL_DAV

    def __init__(
        self,
        hass: HomeAssistant,
        url: str,
        username: str,
        password: str,
        calendar_url: str,
        name: str,
        owner: str,
    ) -> None:
        """Use the calendar at calendar_url of the account at url."""
        self.hass = hass
        self.name = name
        self.calendar_id = calendar_url
        self.owner = owner
        self._account = (url, username, password)

    def _open(self) -> DAVClient:
        url, username, password = self._account
        return dav_calendar_client(url, self.calendar_id, username, password)

    def _search(self, start: dt.datetime, end: dt.datetime) -> list[tuple[str, str]]:
        """The address and the data of the events that overlap a period."""
        with self._open() as client:
            calendar = client.calendar(url=self.calendar_id)
            found = calendar.search(start=start, end=end, event=True)
            return [(str(obj.url), obj.data) for obj in found]

    def _event_url(self, uid: str) -> str:
        return f"{self.calendar_id.rstrip('/')}/{uid}.ics"

    def _request(
        self, client: DAVClient, method: str, uid: str, body: str = "", **headers: str
    ) -> Any:
        """One request for an event of ours."""
        extra = {k.replace("_", "-"): v for k, v in headers.items()}
        if body:
            extra |= CONTENT_TYPE
        try:
            response = client.request(self._event_url(uid), method, body, extra)
        except AuthorizationError as err:
            # The events were just read, so the password is right
            raise SourceError(f"{self.name} doesn't allow changes to this calendar") from err
        if response.status in (404, 409, 410, 412):
            raise GoneError(f"{self.name} no longer has this: {response.status}")
        if response.status >= 400:
            raise SourceError(f"{self.name} gave an error: {response.status}")
        return response

    def _list(self, start: dt.datetime, end: dt.datetime) -> list[CalendarItem]:
        items: list[CalendarItem] = []
        for url, ics in self._search(start, end):
            own = _own_item(ics)
            # Only an event where it was put: a service may let a copy keep the uid
            if own is not None and unquote(url).endswith(f"/{own.id}.ics"):
                items.append(own)
                continue
            items.extend(
                CalendarItem(
                    id="",
                    content=make_content(e.start, e.end, e.summary, e.description),
                    start=e.start,
                    end=e.end,
                )
                for e in events_in(parse_calendar(ics), start, end)
            )
        return items

    def _get(self, client: DAVClient, uid: str) -> tuple[str, CalendarItem]:
        """The calendar object of an event, and the event."""
        response = self._request(client, "GET", uid)
        ics = response.raw if isinstance(response.raw, str) else response.raw.decode()
        etag = {k.lower(): v for k, v in response.headers.items()}.get("etag")
        if (item := _own_item(ics, etag)) is not None:
            return ics, item
        # Made to repeat by the user: there, but no longer ours
        [first, *_] = ICalendar.from_ical(ics).walk("VEVENT")
        start = first.decoded("DTSTART")
        return ics, CalendarItem(uid, make_content(start, start, "", None), start, start)

    def _get_or_none(self, uid: str) -> CalendarItem | None:
        with self._open() as client:
            try:
                return self._get(client, uid)[1]
            except GoneError:
                return None

    def _written(self, client: DAVClient, uid: str, content: Content) -> CalendarItem:
        """The event as the service stored it."""
        _, item = self._get(client, uid)
        if (item.content["start"], item.content["end"]) != (content["start"], content["end"]):
            # The user moved it since: what was written is what the next sync compares with
            return replace(item, content=content)
        return item

    def _insert(self, content: Content) -> CalendarItem:
        uid = f"{UID_PREFIX}{self.owner}-{uuid4().hex}"
        event = IEvent()
        event.add("UID", uid)
        event.add("TRANSP", "TRANSPARENT")
        _fill(event, content)
        calendar = ICalendar()
        calendar.add("VERSION", "2.0")
        calendar.add("PRODID", "-//cyberjunky//FireServiceRota Calendar//EN")
        calendar.add_component(event)
        _add_time_zones(calendar)
        with self._open() as client:
            self._request(client, "PUT", uid, calendar.to_ical().decode(), If_None_Match="*")
            return self._written(client, uid, content)

    def _unchanged(self, client: DAVClient, item: CalendarItem) -> tuple[str, dict[str, str]]:
        """The calendar object, when it still is what was read before."""
        ics, current = self._get(client, item.id)
        if current.content != item.content or current.owner != item.owner:
            raise GoneError("Changed by the user")
        return ics, {"If_Match": current.etag} if current.etag else {}

    def _patch(self, item: CalendarItem, content: Content) -> CalendarItem:
        with self._open() as client:
            ics, match = self._unchanged(client, item)
            calendar = ICalendar.from_ical(ics)
            event = cast(IEvent, calendar.walk("VEVENT")[0])
            _fill(event, content)
            _set(event, "SEQUENCE", int(event.get("SEQUENCE", 0)) + 1)
            _add_time_zones(calendar)
            self._request(client, "PUT", item.id, calendar.to_ical().decode(), **match)
            return self._written(client, item.id, content)

    def _delete(self, item: CalendarItem) -> None:
        with self._open() as client:
            _, match = self._unchanged(client, item)
            self._request(client, "DELETE", item.id, **match)

    async def _async_run(self, job: Any, *args: Any) -> Any:
        """Run a job in the executor, with the errors the sync knows."""
        try:
            return await self.hass.async_add_executor_job(job, *args)
        except AuthorizationError as err:
            raise SourceAuthError("The user name or password was refused") from err
        except (DAVError, OSError, ValueError) as err:
            raise SourceError(f"Could not use {self.name}: {err}") from err

    async def async_list(self, start: dt.datetime, end: dt.datetime) -> list[CalendarItem]:
        """The events that overlap a period; a repeating event as its occurrences."""
        items: list[CalendarItem] = await self._async_run(self._list, start, end)
        return items

    async def async_get_events(self, start: dt.datetime, end: dt.datetime) -> list[SourceEvent]:
        """The user's own events that overlap a period."""
        return user_events(await self.async_list(start, end))

    async def async_get(self, event_id: str) -> CalendarItem | None:
        """One event, or None when it was deleted."""
        item: CalendarItem | None = await self._async_run(self._get_or_none, event_id)
        return item

    async def async_insert(self, content: Content) -> CalendarItem:
        """Add an event of ours: no reminder, and the user's time stays free."""
        item: CalendarItem = await self._async_run(self._insert, content)
        return item

    async def async_patch(self, item: CalendarItem, content: Content) -> CalendarItem:
        """Change an event, unless the user changed it since it was read."""
        patched: CalendarItem = await self._async_run(self._patch, item, content)
        return patched

    async def async_delete(self, item: CalendarItem) -> None:
        """Delete an event, unless the user changed it since it was read."""
        await self._async_run(self._delete, item)
