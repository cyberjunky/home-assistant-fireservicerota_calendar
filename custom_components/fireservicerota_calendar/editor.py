"""Edits to events that show availability, as changes in FireServiceRota.

Used for the calendar in Home Assistant and for the events in the user's own calendar,
so moving or deleting an event means the same in both.
"""

from __future__ import annotations

import datetime as dt
from typing import TYPE_CHECKING

from aiofireservicerota import FireServiceRota, IntervalKind
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .mapping import AvailabilityChange, EventId

if TYPE_CHECKING:
    from . import Settings

# The longest block of the recurring schedule one edit may drop: a day, also when the
# clock goes back
MAX_DROPPED_BLOCK = dt.timedelta(hours=25)


class AvailabilityEditor:
    """Changes the availability at one station."""

    def __init__(self, api: FireServiceRota, membership_id: int, settings: Settings) -> None:
        """Edit the availability of a membership."""
        self._api = api
        self._membership_id = membership_id
        self._settings = settings

    async def async_set(self, change: AvailabilityChange) -> None:
        """Make the user available or unavailable."""
        await self._api.set_availability(
            self._membership_id,
            change.start,
            change.end,
            change.available,
            comments=change.comments,
            availability_code_id=change.availability_code_id,
            ignore_schedule_warnings=self._settings.ignore_schedule_warnings,
        )

    async def async_delete(self, event_id: EventId) -> None:
        """Remove a change, or be unavailable during a block of the recurring schedule."""
        _check_changeable(event_id)
        if event_id.kind is IntervalKind.RECURRING:
            _check_block_length(event_id)
            await self._async_set_unavailable(event_id.start, event_id.end)
        else:
            await self._async_clear(event_id)

    async def async_update(self, event_id: EventId, change: AvailabilityChange) -> None:
        """Change availability for an event's new period.

        A change of the user's own is replaced: its old period is cleared first. A block of
        the recurring schedule gets changes on top of it: the new period, and when that is
        still available, unavailable for the parts of the block it no longer covers.
        """
        _check_changeable(event_id)
        dropped: list[tuple[dt.datetime, dt.datetime]] = []
        if event_id.kind is IntervalKind.RECURRING and change.available:
            now = dt_util.now()
            dropped = [
                (start, end)
                for start, end in (
                    (event_id.start, min(event_id.end, change.start)),
                    (max(event_id.start, change.end), event_id.end),
                )
                if max(start, now) < end
            ]
            if dropped:
                _check_block_length(event_id)
        if event_id.kind is IntervalKind.EXCEPTION:
            await self._async_clear(event_id)
        await self.async_set(change)
        for start, end in dropped:
            await self._async_set_unavailable(start, end)

    async def _async_set_unavailable(self, start: dt.datetime, end: dt.datetime) -> None:
        """Make the user unavailable for the part of a period that is still to come."""
        start = max(start, dt_util.now())
        if start < end:
            await self.async_set(AvailabilityChange(start, end, available=False))

    async def _async_clear(self, event_id: EventId) -> None:
        await self._api.clear_availability(
            self._membership_id,
            event_id.start,
            event_id.end,
            ignore_schedule_warnings=self._settings.ignore_schedule_warnings,
        )


def _check_changeable(event_id: EventId) -> None:
    """Standby duty can't be changed here."""
    if event_id.kind is IntervalKind.STANDBY_DUTY:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="standby_duty_not_changeable"
        )


def _check_block_length(event_id: EventId) -> None:
    """Refuse to drop a long block: always being available is one event of weeks."""
    if event_id.end - event_id.start > MAX_DROPPED_BLOCK:
        raise ServiceValidationError(
            translation_domain=DOMAIN, translation_key="recurring_too_long"
        )
