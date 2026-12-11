"""Fixtures: a mocked FireServiceRota API and a config entry."""

from __future__ import annotations

from collections.abc import Generator
from datetime import datetime
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

import pytest
from aiofireservicerota import (
    AvailabilityCode,
    FireServiceRota,
    Group,
    IntervalKind,
    Membership,
    ScheduleInterval,
)
from homeassistant.const import CONF_TOKEN, CONF_URL, CONF_USERNAME
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.fireservicerota_calendar.const import DOMAIN

AMS = ZoneInfo("Europe/Amsterdam")
NOW = datetime(2026, 12, 12, 10, 0, tzinfo=AMS)
TOKENS = {"access_token": "access-1", "refresh_token": "refresh-1", "expires_in": 1209600}
VAKANTIE = AvailabilityCode(id=5, name="Vakantie", short_code="VAK", available_for_crewing=False)


def at(day: int, hour: int = 0, minute: int = 0) -> datetime:
    """A time in December 2026 in Amsterdam."""
    return datetime(2026, 12, day, hour, minute, tzinfo=AMS)


SCHEDULE = [
    ScheduleInterval(at(12), at(12, 14), True, IntervalKind.RECURRING),
    ScheduleInterval(
        at(12, 14),
        at(12, 18),
        False,
        IntervalKind.EXCEPTION,
        comments="Werk",
        availability_code_id=5,
    ),
    # Not scheduled: no event
    ScheduleInterval(at(12, 18), at(13, 8), False, IntervalKind.RECURRING),
    ScheduleInterval(at(13, 8), at(13, 17), True, IntervalKind.STANDBY_DUTY),
]


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Load custom_components/fireservicerota_calendar."""


@pytest.fixture(autouse=True)
async def amsterdam(hass: HomeAssistant, freezer) -> None:
    """Run in Amsterdam at NOW."""
    await hass.config.async_set_time_zone("Europe/Amsterdam")
    freezer.move_to(NOW)


@pytest.fixture
def mock_api() -> Generator[MagicMock]:
    """The library client, in both places the integration creates it."""
    api = MagicMock(spec=FireServiceRota)
    api.login.return_value = dict(TOKENS)
    api.get_memberships.return_value = [Membership(id=7, group_id=3, callsign="1234")]
    api.get_group.return_value = Group(id=3, name="Kazerne Noord")
    api.get_availability_codes.return_value = [VAKANTIE]
    api.get_schedule.side_effect = lambda _membership, start, end: [
        i for i in SCHEDULE if i.end > start and i.start < end
    ]
    api.set_availability.return_value = {}
    api.clear_availability.return_value = {}
    with (
        patch(
            "custom_components.fireservicerota_calendar.FireServiceRota", return_value=api
        ) as api_class,
        patch(
            "custom_components.fireservicerota_calendar.config_flow.FireServiceRota",
            return_value=api,
        ),
    ):
        api.created = api_class
        yield api


@pytest.fixture
def config_entry(hass: HomeAssistant) -> MockConfigEntry:
    """A config entry with tokens."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="brandweer@example.com",
        unique_id="www.brandweerrooster.nl:brandweer@example.com",
        data={
            CONF_URL: "www.brandweerrooster.nl",
            CONF_USERNAME: "brandweer@example.com",
            CONF_TOKEN: dict(TOKENS),
        },
    )
    entry.add_to_hass(hass)
    return entry


@pytest.fixture
async def loaded_entry(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> MockConfigEntry:
    """The config entry, set up."""
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    return config_entry


ICS_URL = "https://calendar.example.com/private-secret/basic.ics"

# A calendar as Google, Outlook or iCloud serves it: a weekly repeating evening, and a
# holiday as an all-day event
ICS = """BEGIN:VCALENDAR
VERSION:2.0
PRODID:-//Example//Calendar//EN
BEGIN:VEVENT
UID:evening@example.com
DTSTAMP:20261201T000000Z
DTSTART;TZID=Europe/Amsterdam:20261214T180000
DTEND;TZID=Europe/Amsterdam:20261214T230000
RRULE:FREQ=WEEKLY;COUNT=2
SUMMARY:Niet beschikbaar
DESCRIPTION:Training voetbal
END:VEVENT
BEGIN:VEVENT
UID:holiday@example.com
DTSTAMP:20261201T000000Z
DTSTART;VALUE=DATE:20261224
DTEND;VALUE=DATE:20261227
SUMMARY:Vakantie
END:VEVENT
END:VCALENDAR
"""


@pytest.fixture
def mock_caldav() -> Generator[MagicMock]:
    """A CalDAV account with two calendars; the second one holds ICS."""
    client = MagicMock()
    client.__enter__.return_value = client
    personal = MagicMock(url="https://caldav.icloud.com/1/calendars/home/", name="x")
    personal.name = "Privé"
    changes = MagicMock(url="https://caldav.icloud.com/1/calendars/bwr/")
    changes.name = "BWR wijzigingen"
    client.principal.return_value.calendars.return_value = [personal, changes]
    client.calendar.return_value.search.return_value = [MagicMock(data=ICS)]
    with patch(
        "custom_components.fireservicerota_calendar.sources.DAVClient", return_value=client
    ) as client_class:
        client.created = client_class
        yield client
