"""Sync: events in one of your own calendars change your availability.

Every few minutes the events of the source calendar (iCloud through CalDAV, Google
Calendar, Outlook through Remote Calendar or MS365, or any other calendar entity) are
read through Home Assistant. Each event is an availability change. The sync remembers
which changes it made, so it can tell new events from ones it already sent, and undo the
change of an event that was moved or deleted.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Iterable
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, TypedDict

from aiofireservicerota import (
    AvailabilityCode,
    FireServiceRota,
    FireServiceRotaAuthenticationError,
    FireServiceRotaConnectionError,
    FireServiceRotaError,
)
from homeassistant.components import persistent_notification
from homeassistant.components.calendar import DOMAIN as CALENDAR_DOMAIN
from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN, SYNC_INTERVAL
from .mapping import AvailabilityChange, event_to_change, parse_event_time

if TYPE_CHECKING:
    from . import FireServiceRotaCalendarConfigEntry, Settings
    from .coordinator import ScheduleCoordinator

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1


class SentChange(TypedDict):
    """A change the sync made in FireServiceRota."""

    membership_id: int
    start: str
    end: str


class FailedChange(TypedDict):
    """A change FireServiceRota refused; it is not sent again until the event changes."""

    summary: str
    error: str


class StoreData(TypedDict):
    """What the sync remembers between restarts."""

    sent: dict[str, SentChange]
    failed: dict[str, FailedChange]


def _store(hass: HomeAssistant, entry_id: str) -> Store[StoreData]:
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.{entry_id}.sync")


async def async_remove_store(
    hass: HomeAssistant, entry: FireServiceRotaCalendarConfigEntry
) -> None:
    """Delete what the sync of a removed entry remembered."""
    await _store(hass, entry.entry_id).async_remove()


def _overlaps(a_start: datetime, a_end: datetime, b_start: datetime, b_end: datetime) -> bool:
    return a_start < b_end and b_start < a_end


class CalendarSync:
    """Turns the events of a source calendar into availability changes."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: FireServiceRotaCalendarConfigEntry,
        api: FireServiceRota,
        codes: list[AvailabilityCode],
        *,
        source_entity_id: str,
        membership_id: int,
        lookahead_days: int,
        settings: Settings,
        coordinators: Iterable[ScheduleCoordinator],
    ) -> None:
        """Set up the sync; async_start starts it."""
        self.hass = hass
        self.source_entity_id = source_entity_id
        self.membership_id = membership_id
        self.last_sync: datetime | None = None
        self.last_error: str | None = None
        self._entry = entry
        self._api = api
        self._codes = codes
        self._lookahead = timedelta(days=lookahead_days)
        self._settings = settings
        self._coordinators = list(coordinators)
        self._store = _store(hass, entry.entry_id)
        self._data: StoreData = {"sent": {}, "failed": {}}
        self._lock = asyncio.Lock()
        self._unsubscribe: list[CALLBACK_TYPE] = []

    @property
    def data(self) -> StoreData:
        """What the sync remembers."""
        return self._data

    @property
    def _notification_id(self) -> str:
        return f"{DOMAIN}_{self._entry.entry_id}_sync"

    async def async_start(self) -> None:
        """Load what was sent before, then sync now and every few minutes."""
        if stored := await self._store.async_load():
            self._data = stored

        @callback
        def _sync_soon(*_: Any) -> None:
            self._entry.async_create_background_task(self.hass, self.async_sync(), f"{DOMAIN} sync")

        @callback
        def _source_changed(event: Event[EventStateChangedData]) -> None:
            # The source calendar's state changes when one of its events starts or ends
            _sync_soon()

        self._unsubscribe = [
            async_track_time_interval(self.hass, _sync_soon, SYNC_INTERVAL),
            async_track_state_change_event(self.hass, self.source_entity_id, _source_changed),
            # The source calendar may belong to an integration that is still starting
            async_at_started(self.hass, _sync_soon),
        ]

    async def async_stop(self) -> None:
        """Stop syncing."""
        while self._unsubscribe:
            self._unsubscribe.pop()()

    async def async_sync(self) -> None:
        """Send new events, and undo the changes of events that are gone."""
        async with self._lock:
            try:
                changed = await self._async_sync()
            except FireServiceRotaAuthenticationError as err:
                self.last_error = str(err)
                _LOGGER.warning("Sync stopped, sign in again: %s", err)
                self._entry.async_start_reauth(self.hass)
                return
            except FireServiceRotaError as err:
                # Not reachable: try again next time
                self.last_error = str(err)
                _LOGGER.warning("Sync to FireServiceRota stopped: %s", err)
                return
            except HomeAssistantError as err:
                self.last_error = str(err)
                _LOGGER.warning("Sync from %s failed: %s", self.source_entity_id, err)
                return
            finally:
                await self._store.async_save(self._data)
            self.last_sync = dt_util.utcnow()
            self.last_error = None
        if changed:
            for coordinator in self._coordinators:
                await coordinator.async_request_refresh()

    async def _async_sync(self) -> bool:
        """One sync; True if something changed in FireServiceRota."""
        now = dt_util.now()
        wanted = await self._async_wanted_changes(now)
        sent = self._data["sent"]
        failed = self._data["failed"]
        changed = False

        # Forget changes that are over, and refusals of events that are gone
        for key in [k for k, s in sent.items() if datetime.fromisoformat(s["end"]) <= now]:
            del sent[key]
        for key in [k for k in failed if k not in wanted]:
            del failed[key]

        # Undo the changes of events that were deleted or moved
        cleared: list[tuple[datetime, datetime]] = []
        for key in [k for k in sent if k not in wanted]:
            record = sent[key]
            start = max(datetime.fromisoformat(record["start"]), now)
            end = datetime.fromisoformat(record["end"])
            await self._api.clear_availability(
                record["membership_id"],
                start,
                end,
                ignore_schedule_warnings=self._settings.ignore_schedule_warnings,
            )
            del sent[key]
            cleared.append((start, end))
            changed = True
            _LOGGER.debug("Cleared %s - %s: its event is gone", start, end)

        # Clearing a period also cleared the changes of other events in it: send them again
        for key in [k for k in sent if k in wanted]:
            change = wanted[key]
            if any(_overlaps(change.start, change.end, s, e) for s, e in cleared):
                del sent[key]

        for key, change in wanted.items():
            if key in sent or key in failed:
                continue
            start = max(change.start, now)
            try:
                await self._api.set_availability(
                    self.membership_id,
                    start,
                    change.end,
                    change.available,
                    comments=change.comments,
                    availability_code_id=change.availability_code_id,
                    ignore_schedule_warnings=self._settings.ignore_schedule_warnings,
                )
            except FireServiceRotaAuthenticationError, FireServiceRotaConnectionError:
                raise
            except FireServiceRotaError as err:
                # Refused, e.g. because the station would be short: don't send it again
                failed[key] = {"summary": _describe(change), "error": str(err)}
                _LOGGER.warning("FireServiceRota refused %s: %s", _describe(change), err)
                continue
            sent[key] = {
                "membership_id": self.membership_id,
                "start": start.isoformat(),
                "end": change.end.isoformat(),
            }
            changed = True
            _LOGGER.debug("Sent %s", _describe(change))

        self._update_notification()
        return changed

    async def _async_wanted_changes(self, now: datetime) -> dict[str, AvailabilityChange]:
        """The changes the events of the source calendar ask for, by key."""
        response = await self.hass.services.async_call(
            CALENDAR_DOMAIN,
            "get_events",
            {
                "entity_id": self.source_entity_id,
                "start_date_time": now,
                "end_date_time": now + self._lookahead,
            },
            blocking=True,
            return_response=True,
        )
        assert response is not None
        result: Any = response[self.source_entity_id]
        events: list[dict[str, Any]] = result["events"]
        wanted: dict[str, AvailabilityChange] = {}
        for event in events:
            start = parse_event_time(event["start"])
            end = parse_event_time(event["end"])
            if end <= now or end <= start:
                continue
            change = event_to_change(
                start,
                end,
                event.get("summary") or "",
                event.get("description"),
                self._codes,
                self._settings.default_available,
            )
            wanted[change.key] = change
        return wanted

    def _update_notification(self) -> None:
        """Tell the user which events FireServiceRota refused, until there are none."""
        failed = self._data["failed"]
        if not failed:
            persistent_notification.async_dismiss(self.hass, self._notification_id)
            return
        lines = "\n".join(f"- {f['summary']}: {f['error']}" for f in failed.values())
        persistent_notification.async_create(
            self.hass,
            f"FireServiceRota refused these events from {self.source_entity_id}. "
            f"Change or delete the event to try again.\n\n{lines}",
            title="FireServiceRota Calendar",
            notification_id=self._notification_id,
        )


def _describe(change: AvailabilityChange) -> str:
    what = "available" if change.available else "unavailable"
    start = dt_util.as_local(change.start).strftime("%Y-%m-%d %H:%M")
    end = dt_util.as_local(change.end).strftime("%Y-%m-%d %H:%M")
    return f"{what} {start} - {end}"
