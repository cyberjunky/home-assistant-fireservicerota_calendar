"""Your availability in your own calendar, as events you can change there.

Every sync compares three things: the events this integration made as it last saw them,
the same events as they are in the calendar now, and the schedule in FireServiceRota. An event
the user changed or deleted becomes a change in FireServiceRota. After that the events are
made to match the schedule, whatever changed it. Events the user made are never touched.
"""

from __future__ import annotations

import asyncio
import datetime as dt
import logging
from collections.abc import Iterable
from contextlib import suppress
from dataclasses import replace
from typing import TYPE_CHECKING, NotRequired, TypedDict

from aiofireservicerota import (
    AvailabilityCode,
    FireServiceRota,
    FireServiceRotaAuthenticationError,
    FireServiceRotaConnectionError,
    FireServiceRotaError,
    IntervalKind,
    ScheduleInterval,
)
from homeassistant.components import persistent_notification
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .calendars import open_two_way
from .const import DOMAIN
from .dav import DavCalendar
from .editor import AvailabilityEditor
from .mapping import (
    AvailabilityChange,
    EventId,
    event_to_change,
    interval_to_event,
    shown_intervals,
)
from .sources import SourceError, SourceEvent
from .twoway import CalendarItem, Content, GoneError, TwoWayCalendar, time_text, user_events

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

    from . import Settings

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1

# When at least this many events are gone, and none are left, the calendar was emptied:
# put them back instead of making the user unavailable for weeks
EMPTIED = 5


class MirroredEvent(TypedDict):
    """An event this integration made."""

    kind: str
    available: bool
    # What was sent to the calendar, and what the service made of it
    written: Content
    seen: Content


class MirrorData(TypedDict):
    """What is remembered between restarts."""

    calendar_id: str
    membership_id: int
    events: dict[str, MirroredEvent]
    # 2 since CalDAV events are in local time instead of UTC
    version: NotRequired[int]


VERSION = 2


def _store(hass: HomeAssistant, entry_id: str, duty: bool = False) -> Store[MirrorData]:
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}.{'duty' if duty else 'mirror'}")


async def async_remove_mirror(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Delete the coming events this integration made, and forget about them."""
    for duty in (False, True):
        await _async_remove(hass, entry, duty)


async def _async_remove(hass: HomeAssistant, entry: ConfigEntry, duty: bool) -> None:
    store = _store(hass, entry.entry_id, duty)
    if (data := await store.async_load()) is None:
        return
    calendar = open_two_way(hass, entry, duty=duty)
    if calendar is not None and calendar.calendar_id == data["calendar_id"]:
        now = dt_util.utcnow()
        try:
            async with asyncio.timeout(60):
                for event_id, record in data["events"].items():
                    if _time(record["seen"]["end"]) <= now:
                        continue
                    item = await calendar.async_get(event_id)
                    if item is not None and item.owner == calendar.owner:
                        with suppress(GoneError):
                            await calendar.async_delete(item)
        except (SourceError, TimeoutError) as err:
            _LOGGER.warning(
                "Could not delete all availability events from %s: %s", calendar.name, err
            )
    await store.async_remove()


def _time(text: str) -> dt.datetime:
    return dt_util.as_local(dt.datetime.fromisoformat(text))


def _subtract(
    interval: ScheduleInterval, covered: Iterable[AvailabilityChange]
) -> list[ScheduleInterval]:
    """The parts of an interval that no event of the user already shows."""
    parts = [interval]
    if interval.kind is IntervalKind.STANDBY_DUTY:
        return parts
    for change in covered:
        if change.available != interval.available:
            continue
        rest: list[ScheduleInterval] = []
        for part in parts:
            if change.start >= part.end or change.end <= part.start:
                rest.append(part)
                continue
            if part.start < change.start:
                rest.append(replace(part, end=change.start))
            if change.end < part.end:
                rest.append(replace(part, start=change.end))
        parts = rest
    return parts


def shows(interval: ScheduleInterval, *, duty: bool | None, unavailable: bool) -> bool:
    """Whether a calendar shows an interval.

    duty is True for a calendar of standby duty only, False for one without it, and None
    for one with everything.
    """
    is_duty = interval.kind is IntervalKind.STANDBY_DUTY
    if duty is not None and is_duty != duty:
        return False
    return is_duty or unavailable or interval.available


class Mirror:
    """Keeps the events in the calendar and the schedule in FireServiceRota the same."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        api: FireServiceRota,
        codes: list[AvailabilityCode],
        source: TwoWayCalendar,
        membership_id: int,
        settings: Settings,
        *,
        duty: bool | None = None,
        show_unavailable: bool = True,
    ) -> None:
        """Set up the mirror of one station in one calendar.

        duty is True for the calendar of standby duty only, False for the calendar of
        everything else, and None when one calendar has everything. Without
        show_unavailable only the periods the user is available are shown.
        """
        self.hass = hass
        self._entry = entry
        self._api = api
        self._codes = codes
        self._source = source
        self._membership_id = membership_id
        self._duty = duty
        self._show_unavailable = show_unavailable
        self._editor = AvailabilityEditor(
            api, membership_id, settings, unavailable_hidden=not show_unavailable
        )
        self._store = _store(hass, entry.entry_id, duty is True)
        self._data: MirrorData | None = None
        self._live: dict[str, CalendarItem] = {}
        self._last_read: list[CalendarItem] | None = None
        # Whether the calendar was different the last time it was read
        self.changed = False
        self._start = self._end = dt_util.now()

    @property
    def check_interval(self) -> dt.timedelta:
        """How often to look for changes in the calendar."""
        return self._source.check_interval

    @property
    def count(self) -> int:
        """How many events there are in the calendar now."""
        return len(self._data["events"]) if self._data else 0

    async def _async_load(self) -> MirrorData:
        """What was remembered, unless it is about another calendar or station."""
        data = await self._store.async_load()
        if (
            data is None
            or data["calendar_id"] != self._source.calendar_id
            or data["membership_id"] != self._membership_id
        ):
            data = {
                "calendar_id": self._source.calendar_id,
                "membership_id": self._membership_id,
                "events": {},
            }
        elif data.get("version", 1) < 2 and isinstance(self._source, DavCalendar):
            # Write the events again, now in local time: some apps showed UTC times
            for record in data["events"].values():
                record["written"] = Content(**{**record["written"], "summary": ""})
        data["version"] = VERSION
        return data

    async def async_save(self) -> None:
        """Remember the events."""
        if self._data is not None:
            await self._store.async_save(self._data)

    async def async_read(self, now: dt.datetime, lookahead: dt.timedelta) -> list[SourceEvent]:
        """Read the calendar; the events the user made."""
        if self._data is None:
            self._data = await self._async_load()
        # Whole days, from yesterday so that a night that started then is complete
        today = dt_util.start_of_local_day(now)
        self._start = dt_util.start_of_local_day(today.date() - dt.timedelta(days=1))
        self._end = dt_util.start_of_local_day(today.date() + lookahead + dt.timedelta(days=1))
        items = await self._source.async_list(self._start, self._end)
        # A service may give the same events in another order
        items.sort(key=lambda item: (item.id, *map(str, item.content.values())))
        self.changed = items != self._last_read
        self._last_read = list(items)
        self._live = {}
        tags: dict[str, str] = {}
        # Of two events with the same tag the one that is remembered is ours, else the first
        records = self._data["events"]
        for item in sorted(items, key=lambda item: item.id not in records):
            if item.owner != self._source.owner:
                continue
            if item.tag is not None and tags.setdefault(item.tag, item.id) != item.id:
                # A copy the user made
                items[items.index(item)] = replace(item, owner=None)
                continue
            self._live[item.id] = item
        return user_events(items)

    async def async_apply_edits(self, now: dt.datetime) -> bool:
        """Change the availability as the user changed the events; True if anything changed."""
        assert self._data is not None
        records = self._data["events"]
        deleted: list[str] = []
        edited: list[str] = []
        for event_id, record in list(records.items()):
            if _time(record["seen"]["end"]) <= now:
                # Over: stays in the calendar as it is
                del records[event_id]
                self._live.pop(event_id, None)
                continue
            event = self._live.get(event_id)
            if event is None:
                event = await self._source.async_get(event_id)
                if event is not None and self._should_be_listed(event):
                    if event.content != record["seen"]:
                        # Changed while this sync runs: the next one handles it
                        raise SourceError("The calendar changed during the sync")
                    # Outlook still gives an event that is in the deleted items
                    event = None
            if event is None:
                deleted.append(event_id)
            elif event.owner != self._source.owner:
                # The user made it repeat: its occurrences now count as the user's events
                del records[event_id]
            else:
                self._live[event_id] = event
                if event.content != record["seen"]:
                    edited.append(event_id)

        if len(deleted) >= EMPTIED and len(deleted) == len(records):
            records.clear()
            self._notify(
                f"All availability events were deleted from {self._source.name} at once. "
                "Your availability was not changed and the events were put back. To stop "
                "syncing, choose Reconfigure for the integration."
            )
            return False

        refused: list[str] = []
        changed = False
        for event_id in (*deleted, *edited):
            record = records[event_id]
            try:
                await self._async_apply(record, self._live.get(event_id), now)
            except FireServiceRotaAuthenticationError, FireServiceRotaConnectionError:
                # Still differs from what is remembered, so the next sync tries again
                raise
            except (FireServiceRotaError, HomeAssistantError) as err:
                # The event is put back as it was
                _LOGGER.warning("Change of %s refused: %s", record["seen"]["summary"], err)
                start = _time(record["seen"]["start"]).strftime("%Y-%m-%d %H:%M")
                refused.append(f"- {record['seen']['summary']} {start}: {err}")
            changed = True
            # Without a record, an event is only compared with the schedule
            del records[event_id]
        if refused:
            self._notify(
                f"These changes in {self._source.name} were refused, so the events were put "
                "back:\n\n" + "\n".join(refused)
            )
        return changed

    def _should_be_listed(self, event: CalendarItem) -> bool:
        """Whether an event of ours is in the period that was read."""
        return (
            event.owner == self._source.owner
            and _time(event.content["end"]) > self._start
            and _time(event.content["start"]) < self._end
        )

    async def _async_apply(
        self, record: MirroredEvent, event: CalendarItem | None, now: dt.datetime
    ) -> None:
        """Apply one changed or deleted event."""
        seen = record["seen"]
        event_id = EventId(IntervalKind(record["kind"]), _time(seen["start"]), _time(seen["end"]))
        if event is None or _time(event.content["end"]) <= now:
            await self._editor.async_delete(event_id)
            return
        change = event_to_change(
            max(_time(event.content["start"]), now),
            _time(event.content["end"]),
            event.content["summary"],
            event.content["description"],
            self._codes,
            record["available"],
        )
        await self._editor.async_update(event_id, change)

    def _notify(self, message: str) -> None:
        persistent_notification.async_create(
            self.hass,
            message,
            title="FireServiceRota Calendar",
            notification_id=f"{DOMAIN}_{self._entry.entry_id}_mirror",
        )

    async def async_write(self, now: dt.datetime, covered: list[AvailabilityChange]) -> None:
        """Make the events match the schedule, except where the user has an event for it."""
        assert self._data is not None
        records = self._data["events"]
        schedule = await self._api.get_schedule(self._membership_id, self._start, self._end)
        wanted = [
            (part, self._content(part))
            for interval in shown_intervals(schedule)
            if shows(interval, duty=self._duty, unavailable=self._show_unavailable)
            for part in _subtract(interval, covered)
            if part.end > now and part.start < self._end
        ]
        left = {k: e for k, e in self._live.items() if _time(e.content["end"]) > now}

        missing: list[tuple[ScheduleInterval, Content]] = []
        for part, content in wanted:
            for event_id, event in left.items():
                if self._is_current(event, records.get(event_id), content):
                    self._remember(part, content, event)
                    del left[event_id]
                    break
            else:
                missing.append((part, content))

        for part, content in missing:
            match = _best_match(left, content)
            if match is None:
                self._remember(part, content, await self._source.async_insert(content))
                continue
            del left[match.id]
            try:
                self._remember(part, content, await self._source.async_patch(match, content))
            except GoneError:
                # Changed or deleted by the user just now. An event that was just edited has no
                # record left; without one the next sync would undo this newer edit.
                if match.id not in records:
                    self._remember(part, content, replace(match, content=content))

        for event_id, event in left.items():
            try:
                await self._source.async_delete(event)
            except GoneError:
                continue
            records.pop(event_id, None)

    def _content(self, interval: ScheduleInterval) -> Content:
        """The event for an interval."""
        event = interval_to_event(
            interval, {code.id: code for code in self._codes}, self.hass.config.language
        )
        return Content(
            start=time_text(max(interval.start, self._start)),
            end=time_text(min(interval.end, self._end)),
            summary=event.summary,
            description=event.description or None,
        )

    def _is_current(
        self, event: CalendarItem, record: MirroredEvent | None, content: Content
    ) -> bool:
        """Whether an event already says what it should."""
        # The service may store text slightly differently, so compare with what was sent
        actual = event.content
        if record is not None and record["seen"] == actual:
            actual = record["written"]
        if _time(content["start"]) <= self._start and _time(actual["start"]) < self._start:
            # Started before the period that was read: its start is not known
            content = Content(**{**content, "start": actual["start"]})
        return actual == content

    def _remember(self, part: ScheduleInterval, content: Content, event: CalendarItem) -> None:
        assert self._data is not None
        self._data["events"][event.id] = {
            "kind": part.kind.value,
            "available": part.available,
            "written": content,
            "seen": event.content,
        }


def _best_match(events: dict[str, CalendarItem], content: Content) -> CalendarItem | None:
    """The event that overlaps most, to change instead of deleting and adding one."""
    best: CalendarItem | None = None
    longest = dt.timedelta()
    for event in events.values():
        overlap = min(_time(event.content["end"]), _time(content["end"])) - max(
            _time(event.content["start"]), _time(content["start"])
        )
        if overlap > longest:
            best, longest = event, overlap
    return best
