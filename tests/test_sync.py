"""Tests for the sync from another calendar."""

from __future__ import annotations

from datetime import date, datetime, timedelta
from unittest.mock import MagicMock, call

import pytest
from aiofireservicerota import (
    FireServiceRotaAuthenticationError,
    FireServiceRotaConnectionError,
    FireServiceRotaScheduleWarningError,
)
from homeassistant.components.calendar import CalendarEntity, CalendarEvent
from homeassistant.core import HomeAssistant
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    MockModule,
    MockPlatform,
    async_fire_time_changed,
    mock_integration,
    mock_platform,
)
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.fireservicerota_calendar.const import (
    CONF_CALDAV_CALENDAR,
    CONF_CALDAV_PASSWORD,
    CONF_CALDAV_URL,
    CONF_CALDAV_USERNAME,
    CONF_ICS_URL,
    CONF_MEMBERSHIP,
    CONF_SOURCE_CALENDAR,
    CONF_SOURCE_TYPE,
)

from .conftest import ICS, ICS_URL, at

SOURCE = "calendar.personal"


class SourceCalendar(CalendarEntity):
    """A calendar of the user's own, such as iCloud or Google."""

    _attr_name = "Personal"

    def __init__(self) -> None:
        self.events: list[CalendarEvent] = []

    @property
    def event(self) -> CalendarEvent | None:
        return None

    async def async_get_events(
        self, hass: HomeAssistant, start_date: datetime, end_date: datetime
    ) -> list[CalendarEvent]:
        return [
            e
            for e in self.events
            if e.end_datetime_local > start_date and e.start_datetime_local < end_date
        ]


@pytest.fixture
async def source(hass: HomeAssistant) -> SourceCalendar:
    """The source calendar, as an entity of a test integration."""
    calendar = SourceCalendar()

    async def setup_platform(hass, config, add_entities, discovery_info=None):
        add_entities([calendar])

    mock_integration(hass, MockModule("test"))
    mock_platform(hass, "test.calendar", MockPlatform(async_setup_platform=setup_platform))
    assert await async_setup_component(hass, "calendar", {"calendar": {"platform": "test"}})
    await hass.async_block_till_done()
    assert hass.states.get(SOURCE) is not None
    return calendar


@pytest.fixture
async def syncing(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock, source
) -> MockConfigEntry:
    """The entry, set up to sync from the source calendar."""
    hass.config_entries.async_update_entry(
        config_entry, options={CONF_SOURCE_CALENDAR: SOURCE, CONF_MEMBERSHIP: "7"}
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


async def _next_sync(hass: HomeAssistant, freezer) -> None:
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def _set_call(start, end, available, comments=None, code=None):
    return call(
        7,
        start,
        end,
        available,
        comments=comments,
        availability_code_id=code,
        ignore_schedule_warnings=False,
    )


async def test_new_events_are_sent_once(
    hass: HomeAssistant, source: SourceCalendar, syncing, mock_api: MagicMock, freezer
) -> None:
    """Each event is sent once, as its title says."""
    source.events = [
        CalendarEvent(at(14, 18), at(14, 23), "Niet beschikbaar", "Verjaardag"),
        CalendarEvent(at(15, 8), at(15, 17), "Beschikbaar"),
        CalendarEvent(date(2026, 12, 20), date(2026, 12, 27), "Vakantie Spanje"),
    ]
    await _next_sync(hass, freezer)

    assert mock_api.set_availability.call_args_list == [
        _set_call(at(14, 18), at(14, 23), False, "Verjaardag"),
        _set_call(at(15, 8), at(15, 17), True),
        _set_call(at(20), at(27), False, "Vakantie Spanje", 5),
    ]

    await _next_sync(hass, freezer)
    assert mock_api.set_availability.call_count == 3
    mock_api.clear_availability.assert_not_called()


async def test_deleted_and_moved_events_are_undone(
    hass: HomeAssistant, source: SourceCalendar, syncing, mock_api: MagicMock, freezer
) -> None:
    """A deleted event is cleared; a moved one is cleared and sent again."""
    birthday = CalendarEvent(at(14, 18), at(14, 23), "Niet beschikbaar")
    dentist = CalendarEvent(at(15, 9), at(15, 11), "Tandarts")
    source.events = [birthday, dentist]
    await _next_sync(hass, freezer)
    mock_api.set_availability.reset_mock()

    source.events = [CalendarEvent(at(15, 13), at(15, 15), "Tandarts")]
    await _next_sync(hass, freezer)

    assert mock_api.clear_availability.call_args_list == [
        call(7, at(14, 18), at(14, 23), ignore_schedule_warnings=False),
        call(7, at(15, 9), at(15, 11), ignore_schedule_warnings=False),
    ]
    assert mock_api.set_availability.call_args_list == [
        _set_call(at(15, 13), at(15, 15), False, "Tandarts")
    ]


async def test_clearing_resends_overlapping_events(
    hass: HomeAssistant, source: SourceCalendar, syncing, mock_api: MagicMock, freezer
) -> None:
    """Clearing a deleted event also clears an overlapping one, which is sent again."""
    week = CalendarEvent(date(2026, 12, 14), date(2026, 12, 21), "Niet beschikbaar")
    evening = CalendarEvent(at(16, 18), at(16, 22), "Beschikbaar")
    source.events = [week, evening]
    await _next_sync(hass, freezer)
    mock_api.set_availability.reset_mock()

    source.events = [evening]
    await _next_sync(hass, freezer)

    mock_api.clear_availability.assert_called_once_with(
        7, at(14), at(21), ignore_schedule_warnings=False
    )
    assert mock_api.set_availability.call_args_list == [_set_call(at(16, 18), at(16, 22), True)]


async def test_event_in_progress_starts_now(
    hass: HomeAssistant, source: SourceCalendar, syncing, mock_api: MagicMock, freezer
) -> None:
    """The part of an event that is over is not sent."""
    source.events = [CalendarEvent(at(12, 8), at(12, 16), "Niet beschikbaar")]
    await _next_sync(hass, freezer)

    mock_api.set_availability.assert_called_once_with(
        7,
        at(12, 10, 5),
        at(12, 16),
        False,
        comments=None,
        availability_code_id=None,
        ignore_schedule_warnings=False,
    )


async def test_refused_event_is_reported_not_retried(
    hass: HomeAssistant, source: SourceCalendar, syncing, mock_api: MagicMock, freezer
) -> None:
    """A refused event gives a notification and is not sent again until it changes."""
    mock_api.set_availability.side_effect = FireServiceRotaScheduleWarningError("Understaffed")
    source.events = [CalendarEvent(at(14, 18), at(14, 23), "Niet beschikbaar")]
    await _next_sync(hass, freezer)

    notifications = hass.data["persistent_notification"]
    [notification] = notifications.values()
    assert "Understaffed" in notification["message"]

    await _next_sync(hass, freezer)
    assert mock_api.set_availability.call_count == 1

    # Deleting the event removes the notification
    source.events = []
    await _next_sync(hass, freezer)
    assert not hass.data["persistent_notification"]
    mock_api.clear_availability.assert_not_called()


async def test_unreachable_is_retried(
    hass: HomeAssistant, source: SourceCalendar, syncing, mock_api: MagicMock, freezer
) -> None:
    """When FireServiceRota can't be reached, the next sync tries again."""
    mock_api.set_availability.side_effect = FireServiceRotaConnectionError("timed out")
    source.events = [CalendarEvent(at(14, 18), at(14, 23), "Niet beschikbaar")]
    await _next_sync(hass, freezer)

    mock_api.set_availability.side_effect = None
    await _next_sync(hass, freezer)
    assert mock_api.set_availability.call_count == 2
    assert not hass.data["persistent_notification"]


async def test_sent_changes_survive_a_restart(
    hass: HomeAssistant, source: SourceCalendar, syncing, mock_api: MagicMock, freezer
) -> None:
    """After a reload the sync knows what it sent and doesn't send it again."""
    source.events = [CalendarEvent(at(14, 18), at(14, 23), "Niet beschikbaar")]
    await _next_sync(hass, freezer)

    assert await hass.config_entries.async_reload(syncing.entry_id)
    await hass.async_block_till_done()
    await _next_sync(hass, freezer)

    assert mock_api.set_availability.call_count == 1
    mock_api.clear_availability.assert_not_called()


async def test_missing_source_calendar(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: MagicMock,
    freezer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A source calendar that doesn't exist changes nothing and is logged."""
    hass.config_entries.async_update_entry(
        config_entry, options={CONF_SOURCE_CALENDAR: "calendar.gone"}
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await _next_sync(hass, freezer)

    mock_api.set_availability.assert_not_called()
    mock_api.clear_availability.assert_not_called()
    assert "calendar.gone" in caplog.text


async def test_sign_in_refused_starts_reauth(
    hass: HomeAssistant, source: SourceCalendar, syncing, mock_api: MagicMock, freezer
) -> None:
    """When the tokens stop working, the sync asks the user to sign in again."""
    mock_api.set_availability.side_effect = FireServiceRotaAuthenticationError("revoked")
    source.events = [CalendarEvent(at(14, 18), at(14, 23), "Niet beschikbaar")]
    await _next_sync(hass, freezer)

    flows = hass.config_entries.flow.async_progress_by_handler("fireservicerota_calendar")
    assert [flow["context"]["source"] for flow in flows] == ["reauth"]
    assert not hass.data["persistent_notification"]


async def _setup_with(hass: HomeAssistant, config_entry: MockConfigEntry, options: dict) -> None:
    hass.config_entries.async_update_entry(config_entry, options=options)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()


# The repeating evening twice, and the holiday as whole days, from the sample calendar
EXPECTED_FROM_ICS = [
    _set_call(at(14, 18), at(14, 23), False, "Training voetbal"),
    _set_call(at(21, 18), at(21, 23), False, "Training voetbal"),
    _set_call(at(24), at(27), False, None, 5),
]


async def test_sync_from_google_link(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: MagicMock,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Events from a Google or Outlook calendar link change the availability."""
    aioclient_mock.get(ICS_URL, text=ICS)
    await _setup_with(
        hass,
        config_entry,
        {CONF_SOURCE_TYPE: "google", CONF_ICS_URL: ICS_URL, CONF_MEMBERSHIP: "7"},
    )

    assert sorted(mock_api.set_availability.call_args_list, key=str) == sorted(
        EXPECTED_FROM_ICS, key=str
    )


async def test_sync_from_icloud(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: MagicMock,
    mock_caldav: MagicMock,
) -> None:
    """Events from an iCloud calendar change the availability."""
    await _setup_with(
        hass,
        config_entry,
        {
            CONF_SOURCE_TYPE: "icloud",
            CONF_CALDAV_URL: "https://caldav.icloud.com",
            CONF_CALDAV_USERNAME: "me@icloud.com",
            CONF_CALDAV_PASSWORD: "abcd-efgh-ijkl-mnop",
            CONF_CALDAV_CALENDAR: "https://caldav.icloud.com/1/calendars/bwr/",
            CONF_MEMBERSHIP: "7",
        },
    )

    mock_caldav.calendar.assert_called_with(url="https://caldav.icloud.com/1/calendars/bwr/")
    assert sorted(mock_api.set_availability.call_args_list, key=str) == sorted(
        EXPECTED_FROM_ICS, key=str
    )


async def test_unreadable_calendar_is_logged_once(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: MagicMock,
    aioclient_mock: AiohttpClientMocker,
    freezer,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A calendar that can't be read changes nothing, and is logged once."""
    aioclient_mock.get(ICS_URL, status=500)
    await _setup_with(
        hass,
        config_entry,
        {CONF_SOURCE_TYPE: "outlook", CONF_ICS_URL: ICS_URL, CONF_MEMBERSHIP: "7"},
    )
    await _next_sync(hass, freezer)

    mock_api.set_availability.assert_not_called()
    mock_api.clear_availability.assert_not_called()
    assert caplog.text.count("Could not read Outlook") == 1
