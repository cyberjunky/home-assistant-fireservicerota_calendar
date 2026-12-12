"""How calendar events and FireServiceRota availability map onto each other."""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, replace

from aiofireservicerota import AvailabilityCode, IntervalKind, ScheduleInterval
from homeassistant.components.calendar import CalendarEvent
from homeassistant.util import dt as dt_util

# Checked in this order: "niet beschikbaar" contains "beschikbaar"
UNAVAILABLE_WORDS = (
    "niet beschikbaar",
    "onbeschikbaar",
    "not available",
    "unavailable",
)
AVAILABLE_WORDS = ("beschikbaar", "available")

LABELS = {
    "en": {
        "available": "Available",
        "unavailable": "Unavailable",
        "standby_duty": "Standby duty",
        "standby_duty_absent": "Standby duty (absent)",
    },
    "nl": {
        "available": "Beschikbaar",
        "unavailable": "Niet beschikbaar",
        "standby_duty": "Kazernedienst",
        "standby_duty_absent": "Kazernedienst (afwezig)",
    },
}


@dataclass(frozen=True, slots=True)
class AvailabilityChange:
    """A period to make the user available or unavailable for."""

    start: dt.datetime
    end: dt.datetime
    available: bool
    availability_code_id: int | None = None
    comments: str | None = None

    @property
    def key(self) -> str:
        """Identifies the change: the same event gives the same key on every sync."""
        return "|".join(
            (
                self.start.isoformat(),
                self.end.isoformat(),
                "1" if self.available else "0",
                str(self.availability_code_id or ""),
                self.comments or "",
            )
        )


def to_datetime(value: dt.date | dt.datetime) -> dt.datetime:
    """An event start or end as an aware local datetime; a date is its local midnight."""
    if isinstance(value, dt.datetime):
        if value.tzinfo is None:
            return value.replace(tzinfo=dt_util.get_default_time_zone())
        return dt_util.as_local(value)
    return dt_util.start_of_local_day(value)


def _contains_word(text: str, word: str) -> bool:
    return re.search(rf"(?<!\w){re.escape(word)}(?!\w)", text) is not None


def find_code(title: str, codes: list[AvailabilityCode]) -> AvailabilityCode | None:
    """The availability code named in a title: its name, or its short code as a word."""
    text = title.casefold()
    for code in sorted(codes, key=lambda c: len(c.name), reverse=True):
        if code.name and _contains_word(text, code.name.casefold()):
            return code
    for code in codes:
        if len(code.short_code) > 1 and _contains_word(text, code.short_code.casefold()):
            return code
    return None


def names_availability(title: str, codes: list[AvailabilityCode]) -> bool:
    """Whether a title says if the user is available, in words or with a code."""
    text = title.casefold()
    if any(word in text for word in (*UNAVAILABLE_WORDS, *AVAILABLE_WORDS)):
        return True
    code = find_code(title, codes)
    return code is not None and code.available_for_crewing is not None


def event_to_change(
    start: dt.datetime,
    end: dt.datetime,
    title: str,
    description: str | None,
    codes: list[AvailabilityCode],
    default_available: bool,
) -> AvailabilityChange:
    """The availability change an event asks for.

    "Niet beschikbaar" or "Unavailable" in the title makes the user unavailable,
    "Beschikbaar" or "Available" available. Otherwise an availability code named in
    the title decides, and else the default. The description becomes the comment; with
    none, a title that says more than the availability and the code does.
    """
    text = title.casefold()
    code = find_code(title, codes)
    if any(word in text for word in UNAVAILABLE_WORDS):
        available = False
    elif any(word in text for word in AVAILABLE_WORDS):
        available = True
    elif code is not None and code.available_for_crewing is not None:
        available = code.available_for_crewing
    else:
        available = default_available

    comments = (description or "").strip() or None
    if comments is None:
        rest = text
        for word in (*UNAVAILABLE_WORDS, *AVAILABLE_WORDS):
            rest = rest.replace(word, " ")
        if code is not None:
            rest = rest.replace(code.name.casefold(), " ")
        if re.search(r"\w", rest):
            comments = title.strip()

    return AvailabilityChange(
        start=start,
        end=end,
        available=available,
        availability_code_id=code.id if code else None,
        comments=comments,
    )


def is_shown(interval: ScheduleInterval) -> bool:
    """Whether an interval is an event on the calendar.

    Times the recurring schedule makes the user unavailable are simply not
    scheduled, so they are left out.
    """
    return interval.available or interval.kind is not IntervalKind.RECURRING


def shown_intervals(intervals: list[ScheduleInterval]) -> list[ScheduleInterval]:
    """The intervals to show as events, with a change joined to the schedule it extends.

    FireServiceRota keeps only the part of a change that differs from the recurring
    schedule: making 12:00-18:00 an hour longer gives a change of 18:00-19:00 next to it.
    Together they are one event, which is edited like a block of the recurring schedule.
    """
    shown: list[ScheduleInterval] = []
    for interval in filter(is_shown, intervals):
        last = shown[-1] if shown else None
        if (
            last is not None
            and IntervalKind.STANDBY_DUTY not in (last.kind, interval.kind)
            and replace(last, kind=interval.kind).continues_with(interval)
        ):
            kind = last.kind if last.kind is interval.kind else IntervalKind.RECURRING
            shown[-1] = replace(last, end=interval.end, kind=kind)
        else:
            shown.append(interval)
    return shown


@dataclass(frozen=True, slots=True)
class EventId:
    """What an event of the calendar is: its kind and its period."""

    kind: IntervalKind
    start: dt.datetime
    end: dt.datetime


def interval_uid(interval: ScheduleInterval) -> str:
    """The uid of an interval's event: its kind and its period."""
    return f"{interval.kind.value}/{interval.start.isoformat()}/{interval.end.isoformat()}"


def parse_uid(uid: str) -> EventId | None:
    """What an event uid stands for, or None if it is not one of ours."""
    parts = uid.split("/")
    if len(parts) == 2:
        # Before 0.2.2 only exceptions had a uid, without the kind
        parts = [IntervalKind.EXCEPTION.value, *parts]
    if len(parts) != 3:
        return None
    try:
        return EventId(
            IntervalKind(parts[0]),
            dt.datetime.fromisoformat(parts[1]),
            dt.datetime.fromisoformat(parts[2]),
        )
    except ValueError:
        return None


def interval_to_event(
    interval: ScheduleInterval,
    codes: dict[int, AvailabilityCode],
    language: str,
) -> CalendarEvent:
    """The calendar event for an interval."""
    labels = LABELS["nl" if language.startswith("nl") else "en"]
    if interval.kind is IntervalKind.STANDBY_DUTY:
        summary = labels["standby_duty" if interval.available else "standby_duty_absent"]
    else:
        summary = labels["available" if interval.available else "unavailable"]
    code = codes.get(interval.availability_code_id or -1)
    if code is not None:
        summary = f"{summary}: {code.name}"
    return CalendarEvent(
        start=dt_util.as_local(interval.start),
        end=dt_util.as_local(interval.end),
        summary=summary,
        description=interval.comments,
        uid=interval_uid(interval),
    )
