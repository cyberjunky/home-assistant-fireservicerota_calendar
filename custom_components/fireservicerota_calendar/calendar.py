"""Your availability per station, as a calendar you can add to and change."""

from __future__ import annotations

import datetime as dt
from typing import Any

from aiofireservicerota import (
    FireServiceRotaAuthenticationError,
    FireServiceRotaError,
    FireServiceRotaScheduleWarningError,
    IntervalKind,
)
from homeassistant.components.calendar import (
    EVENT_DESCRIPTION,
    EVENT_END,
    EVENT_RRULE,
    EVENT_START,
    EVENT_SUMMARY,
    CalendarEntity,
    CalendarEntityFeature,
    CalendarEvent,
)
from homeassistant.const import CONF_URL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from . import FireServiceRotaCalendarConfigEntry, FireServiceRotaCalendarData, Station
from .const import DOMAIN, URL_LIST
from .coordinator import ScheduleCoordinator
from .mapping import (
    EventId,
    event_to_change,
    interval_to_event,
    is_shown,
    parse_uid,
    to_datetime,
)

# Every change goes through the API, which allows one at a time per user
PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant,
    entry: FireServiceRotaCalendarConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """One calendar per station."""
    data = entry.runtime_data
    async_add_entities(
        AvailabilityCalendar(entry, data, station, data.coordinators[station.membership_id])
        for station in data.stations
    )


class AvailabilityCalendar(CoordinatorEntity[ScheduleCoordinator], CalendarEntity):
    """Availability at one station: available, unavailable and standby duty."""

    _attr_has_entity_name = True
    _attr_translation_key = "availability"
    _attr_supported_features = (
        CalendarEntityFeature.CREATE_EVENT
        | CalendarEntityFeature.DELETE_EVENT
        | CalendarEntityFeature.UPDATE_EVENT
    )

    def __init__(
        self,
        entry: FireServiceRotaCalendarConfigEntry,
        data: FireServiceRotaCalendarData,
        station: Station,
        coordinator: ScheduleCoordinator,
    ) -> None:
        """Set up the calendar of a station."""
        super().__init__(coordinator)
        self._data = data
        self._membership_id = station.membership_id
        self._attr_unique_id = f"{station.membership_id}_availability"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, str(station.membership_id))},
            name=station.name,
            manufacturer=URL_LIST.get(entry.data[CONF_URL], "FireServiceRota"),
            entry_type=DeviceEntryType.SERVICE,
            configuration_url=f"https://{entry.data[CONF_URL]}",
        )

    @property
    def _codes(self) -> dict:
        return {code.id: code for code in self._data.codes}

    @property
    def event(self) -> CalendarEvent | None:
        """The current or next event."""
        now = dt_util.now()
        for interval in self.coordinator.data or []:
            if interval.end > now and is_shown(interval):
                return interval_to_event(interval, self._codes, self.hass.config.language)
        return None

    async def async_get_events(
        self, hass: HomeAssistant, start_date: dt.datetime, end_date: dt.datetime
    ) -> list[CalendarEvent]:
        """The events between two times, read from the API."""
        try:
            intervals = await self._data.api.get_schedule(self._membership_id, start_date, end_date)
        except FireServiceRotaError as err:
            raise self._error(err, "read_failed") from err
        return [
            interval_to_event(interval, self._codes, hass.config.language)
            for interval in intervals
            if is_shown(interval)
        ]

    async def async_create_event(self, **kwargs: Any) -> None:
        """Make the user available or unavailable, as the title says."""
        await self._async_set(kwargs)
        await self.coordinator.async_request_refresh()

    async def async_delete_event(
        self,
        uid: str,
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        """Remove a change: the recurring schedule applies again."""
        event_id = self._event_id(uid)
        if event_id.kind is IntervalKind.RECURRING:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="recurring_not_deletable"
            )
        await self._async_clear(event_id)
        await self.coordinator.async_request_refresh()

    async def async_update_event(
        self,
        uid: str,
        event: dict[str, Any],
        recurrence_id: str | None = None,
        recurrence_range: str | None = None,
    ) -> None:
        """Change availability for the event's new period.

        A change of your own is replaced: its old period is cleared first. The recurring
        schedule stays as it is; the edited event becomes a change on top of it.
        """
        event_id = self._event_id(uid)
        if event_id.kind is IntervalKind.EXCEPTION:
            await self._async_clear(event_id)
        try:
            await self._async_set(event)
        finally:
            await self.coordinator.async_request_refresh()

    def _event_id(self, uid: str) -> EventId:
        """What an event is; standby duty can't be changed here."""
        if (event_id := parse_uid(uid)) is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="not_an_exception"
            )
        if event_id.kind is IntervalKind.STANDBY_DUTY:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="standby_duty_not_changeable"
            )
        return event_id

    async def _async_set(self, event: dict[str, Any]) -> None:
        if event.get(EVENT_RRULE):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="recurring_not_supported"
            )
        change = event_to_change(
            to_datetime(event[EVENT_START]),
            to_datetime(event[EVENT_END]),
            event.get(EVENT_SUMMARY) or "",
            event.get(EVENT_DESCRIPTION),
            self._data.codes,
            self._data.settings.default_available,
        )
        try:
            await self._data.api.set_availability(
                self._membership_id,
                change.start,
                change.end,
                change.available,
                comments=change.comments,
                availability_code_id=change.availability_code_id,
                ignore_schedule_warnings=self._data.settings.ignore_schedule_warnings,
            )
        except FireServiceRotaError as err:
            raise self._error(err, "write_failed") from err

    async def _async_clear(self, event_id: EventId) -> None:
        try:
            await self._data.api.clear_availability(
                self._membership_id,
                event_id.start,
                event_id.end,
                ignore_schedule_warnings=self._data.settings.ignore_schedule_warnings,
            )
        except FireServiceRotaError as err:
            raise self._error(err, "write_failed") from err

    def _error(self, err: FireServiceRotaError, translation_key: str) -> HomeAssistantError:
        """The error to show for a failed request; sign in again when needed."""
        if isinstance(err, FireServiceRotaAuthenticationError):
            self.coordinator.config_entry.async_start_reauth(self.hass)
            translation_key = "auth_failed"
        elif isinstance(err, FireServiceRotaScheduleWarningError):
            translation_key = "schedule_warning"
        return HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key=translation_key,
            translation_placeholders={"error": str(err)},
        )
