"""Sync: events in one of your own calendars change your availability.

Every few minutes the events of the source calendar (Google or Outlook through a
calendar link, iCloud through CalDAV, or a calendar entity) are read. Each event is an
availability change. The sync remembers
which changes it made, so it can tell new events from ones it already sent, and undo the
change of an event that was moved or deleted. When it goes both ways the availability
is also put in the calendar; see mirror.py.
"""

from __future__ import annotations

import asyncio
import dataclasses
import logging
from collections.abc import Callable, Iterable
from contextlib import suppress
from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, NotRequired, TypedDict

from aiofireservicerota import (
    AvailabilityCode,
    FireServiceRota,
    FireServiceRotaAuthenticationError,
    FireServiceRotaConnectionError,
    FireServiceRotaError,
)
from homeassistant.components import persistent_notification
from homeassistant.core import CALLBACK_TYPE, Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.event import async_track_state_change_event, async_track_time_interval
from homeassistant.helpers.start import async_at_started
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import CONF_SOURCE_TYPE, DOMAIN, SYNC_INTERVAL
from .editor import AvailabilityEditor
from .mapping import AvailabilityChange, event_to_change, names_availability, to_datetime
from .mirror import Mirror
from .sources import EntitySource, EventSource, SourceAuthError, SourceError

if TYPE_CHECKING:
    from . import FireServiceRotaCalendarConfigEntry, Settings
    from .coordinator import ScheduleCoordinator

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1

# Tells the reauth flow that the sign-in to the calendar stopped working, and which kind
REAUTH_CALENDAR = "reauth_calendar"


class SentChange(TypedDict):
    """A change the sync made in FireServiceRota."""

    membership_id: int
    start: str
    end: str
    # Missing in changes sent before 0.4.0
    available: NotRequired[bool]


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
        source: EventSource,
        membership_id: int,
        lookahead_days: int,
        settings: Settings,
        coordinators: Iterable[ScheduleCoordinator],
        mirror: Mirror | None = None,
        duty_mirror: Mirror | None = None,
    ) -> None:
        """Set up the sync; async_start starts it."""
        self.hass = hass
        self.source = source
        self._source = source
        self.mirror = mirror
        # Standby duty in a calendar of its own: the user's events in it are ignored
        self.duty_mirror = duty_mirror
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
        self._stopped = False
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
            # A calendar entity may belong to an integration that is still starting
            async_at_started(self.hass, _sync_soon),
        ]
        if self.mirror is not None:

            @callback
            def _check(*_: Any) -> None:
                if not self._lock.locked():
                    self._entry.async_create_background_task(
                        self.hass, self.async_sync(only_if_changed=True), f"{DOMAIN} check"
                    )

            check_interval = min(m.check_interval for m in self._mirrors)
            self._unsubscribe.append(async_track_time_interval(self.hass, _check, check_interval))
            # Show a change made in Home Assistant or BrandweerRooster as soon as it is read
            for coordinator in self._coordinators:
                if coordinator.membership_id == self.membership_id:
                    self._unsubscribe.append(
                        coordinator.async_add_listener(_schedule_listener(coordinator, _sync_soon))
                    )
        if isinstance(self._source, EntitySource):
            self._unsubscribe.append(
                async_track_state_change_event(self.hass, self._source.entity_id, _source_changed)
            )

    async def async_stop(self) -> None:
        """Stop syncing."""
        while self._unsubscribe:
            self._unsubscribe.pop()()

    async def async_quit(self) -> None:
        """Stop syncing, and wait for a sync that is going on."""
        await self.async_stop()
        async with self._lock:
            self._stopped = True

    async def async_sync(self, *, only_if_changed: bool = False) -> None:
        """Send new events, and undo the changes of events that are gone.

        With only_if_changed nothing more is done when a two-way calendar is as it was the
        last time it was read: that needs no request to FireServiceRota.
        """
        async with self._lock:
            if self._stopped:
                return
            save = False
            try:
                wanted = await self._async_wanted_changes(now := dt_util.now())
                if only_if_changed and not any(m.changed for m in self._mirrors):
                    return
                save = True
                changed = await self._async_sync(now, wanted)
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
            except SourceError as err:
                # Log a problem with the calendar once, not on every sync
                if str(err) != self.last_error:
                    _LOGGER.warning("Could not read %s: %s", self._source.name, err)
                self.last_error = str(err)
                if self.mirror is not None and isinstance(err, SourceAuthError):
                    self._entry.async_start_reauth(
                        self.hass, data={REAUTH_CALENDAR: self._entry.options[CONF_SOURCE_TYPE]}
                    )
                return
            finally:
                if save:
                    await self._store.async_save(self._data)
                    for mirror in self._mirrors:
                        await mirror.async_save()
            self.last_sync = dt_util.utcnow()
            self.last_error = None
        if changed:
            for coordinator in self._coordinators:
                await coordinator.async_request_refresh()

    @property
    def _mirrors(self) -> list[Mirror]:
        return [m for m in (self.mirror, self.duty_mirror) if m is not None]

    def _editor(self, membership_id: int) -> AvailabilityEditor:
        return AvailabilityEditor(self._api, membership_id, self._settings)

    async def _async_sync(self, now: datetime, wanted: dict[str, AvailabilityChange]) -> bool:
        """One sync; True if something changed in FireServiceRota."""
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
            editor = self._editor(record["membership_id"])
            await editor.async_clear(start, end)
            hidden = self.mirror is not None and not self._settings.show_unavailable
            if hidden and record.get("available"):
                # The calendar shows no event where the user is unavailable: so it must be
                with suppress(ServiceValidationError):
                    await editor.async_set(AvailabilityChange(start, end, available=False))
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
                await self._editor(self.membership_id).async_set(
                    dataclasses.replace(change, start=start)
                )
            except FireServiceRotaAuthenticationError, FireServiceRotaConnectionError:
                raise
            except (FireServiceRotaError, HomeAssistantError) as err:
                # Refused, e.g. because the station would be short: don't send it again
                failed[key] = {"summary": _describe(change), "error": str(err)}
                _LOGGER.warning("FireServiceRota refused %s: %s", _describe(change), err)
                continue
            sent[key] = {
                "membership_id": self.membership_id,
                "start": start.isoformat(),
                "end": change.end.isoformat(),
                "available": change.available,
            }
            changed = True
            _LOGGER.debug("Sent %s", _describe(change))

        self._update_notification()

        covered = [change for key, change in wanted.items() if key in sent]
        for mirror in self._mirrors:
            changed |= await mirror.async_apply_edits(now)
            await mirror.async_write(now, covered if mirror is self.mirror else [])
        return changed

    async def _async_wanted_changes(self, now: datetime) -> dict[str, AvailabilityChange]:
        """The changes the events of the source calendar ask for, by key."""
        wanted: dict[str, AvailabilityChange] = {}
        if self.mirror is not None:
            events = await self.mirror.async_read(now, self._lookahead)
            if self.duty_mirror is not None:
                await self.duty_mirror.async_read(now, self._lookahead)
        else:
            events = await self._source.async_get_events(now, now + self._lookahead)
        for event in events:
            start = to_datetime(event.start)
            end = to_datetime(event.end)
            if end <= now or end <= start:
                continue
            if self._settings.ignore_other_events and not names_availability(
                event.summary, self._codes
            ):
                continue
            change = event_to_change(
                start,
                end,
                event.summary,
                event.description,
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
            f"FireServiceRota refused these events from {self._source.name}. "
            f"Change or delete the event to try again.\n\n{lines}",
            title="FireServiceRota Calendar",
            notification_id=self._notification_id,
        )


def _schedule_listener(
    coordinator: ScheduleCoordinator, sync_soon: Callable[[], None]
) -> CALLBACK_TYPE:
    """A listener that syncs when the schedule is different, not on every read of it."""
    last = coordinator.data

    @callback
    def _listener() -> None:
        nonlocal last
        if coordinator.data != last:
            last = coordinator.data
            sync_soon()

    return _listener


def _describe(change: AvailabilityChange) -> str:
    what = "available" if change.available else "unavailable"
    start = dt_util.as_local(change.start).strftime("%Y-%m-%d %H:%M")
    end = dt_util.as_local(change.end).strftime("%Y-%m-%d %H:%M")
    return f"{what} {start} - {end}"
