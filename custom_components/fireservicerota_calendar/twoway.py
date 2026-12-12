"""What the two-way sync needs from a calendar, whichever service it is in."""

from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Protocol, TypedDict

from homeassistant.util import dt as dt_util

from .mapping import to_datetime
from .sources import EventSource, SourceError, SourceEvent


class GoneError(SourceError):
    """The event doesn't exist, or the user changed it in the meantime."""


class Content(TypedDict):
    """What an event says; times are in UTC, so they compare as text."""

    start: str
    end: str
    summary: str
    description: str | None


@dataclass(frozen=True, slots=True)
class CalendarItem:
    """An event, or one occurrence of a repeating event."""

    id: str
    content: Content
    start: dt.date | dt.datetime
    end: dt.date | dt.datetime
    # The config entry that made the event, or None for an event of the user
    owner: str | None = None
    # Unique for each event an entry makes. Services that copy it along when the user
    # copies an event give two events with the same tag.
    tag: str | None = None
    etag: str | None = None


@dataclass(frozen=True, slots=True)
class CalendarInfo:
    """A calendar the user can write to."""

    id: str
    name: str


class TwoWayCalendar(EventSource, Protocol):
    """A calendar that is read and written."""

    calendar_id: str
    owner: str
    # How often to look for changes; less often for services that may limit requests
    check_interval: dt.timedelta

    async def async_list(self, start: dt.datetime, end: dt.datetime) -> list[CalendarItem]:
        """The events that overlap a period; a repeating event as its occurrences."""

    async def async_get(self, event_id: str) -> CalendarItem | None:
        """One event this integration made, or None when it was deleted."""

    async def async_insert(self, content: Content) -> CalendarItem:
        """Add an event of ours: no reminder, and the user's time stays free."""

    async def async_patch(self, item: CalendarItem, content: Content) -> CalendarItem:
        """Change an event; GoneError if the user changed or deleted it since it was read."""

    async def async_delete(self, item: CalendarItem) -> None:
        """Delete an event; GoneError if the user changed or deleted it since it was read."""


def time_text(value: dt.date | dt.datetime) -> str:
    """A time as it is in Content."""
    return dt_util.as_utc(to_datetime(value)).isoformat()


def make_content(
    start: dt.date | dt.datetime, end: dt.date | dt.datetime, summary: str, description: str | None
) -> Content:
    """The content of an event."""
    return Content(
        start=time_text(start),
        end=time_text(end),
        summary=summary.strip(),
        description=(description or "").replace("\r\n", "\n").strip() or None,
    )


def local_times(content: Content) -> tuple[dt.date | dt.datetime, dt.date | dt.datetime]:
    """The local start and end of an event: dates when it covers whole days."""
    start = dt_util.as_local(dt.datetime.fromisoformat(content["start"]))
    end = dt_util.as_local(dt.datetime.fromisoformat(content["end"]))
    if start.time() == end.time() == dt.time():
        return start.date(), end.date()
    return start, end


def is_all_day(value: dt.date | dt.datetime) -> bool:
    """Whether a start or end is a date."""
    return not isinstance(value, dt.datetime)


def user_events(items: list[CalendarItem]) -> list[SourceEvent]:
    """The events the user made, as the sync reads them from any calendar."""
    return [
        SourceEvent(
            start=item.start,
            end=item.end,
            summary=item.content["summary"],
            description=item.content["description"],
        )
        for item in items
        if item.owner is None
    ]
