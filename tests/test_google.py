"""Tests for the two-way sync with a Google calendar.

A small server stands in for Google, and a small model for FireServiceRota, so the tests
follow a change all the way: edit an event in Google, see the schedule change, and back.
"""

from __future__ import annotations

import copy
import dataclasses
import time
from collections.abc import AsyncGenerator, Generator
from datetime import datetime, timedelta
from typing import Any
from unittest.mock import MagicMock, patch
from urllib.parse import parse_qs, urlsplit

import pytest
from aiofireservicerota import (
    FireServiceRotaConnectionError,
    FireServiceRotaScheduleWarningError,
    IntervalKind,
    ScheduleInterval,
)
from aiofireservicerota.models import merge_intervals
from aiohttp import web
from aiohttp.test_utils import TestServer
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers.config_entry_oauth2_flow import _encode_jwt
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed
from pytest_homeassistant_custom_component.typing import ClientSessionGenerator

from custom_components.fireservicerota_calendar.const import (
    CONF_ACCOUNT_CALENDAR,
    CONF_DEFAULT_AVAILABILITY,
    CONF_IGNORE_WARNINGS,
    CONF_LOOKAHEAD_DAYS,
    CONF_MEMBERSHIP,
    CONF_SOURCE_TYPE,
)
from custom_components.fireservicerota_calendar.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.fireservicerota_calendar.google import GOOGLE, PROPERTY_ID, SCOPES

from .conftest import at

MODULE = "custom_components.fireservicerota_calendar"
CALENDAR = "ron@example.com"
OPTIONS = {
    CONF_SOURCE_TYPE: "google_account",
    CONF_ACCOUNT_CALENDAR: CALENDAR,
    CONF_MEMBERSHIP: "7",
    CONF_LOOKAHEAD_DAYS: 2,
    CONF_DEFAULT_AVAILABILITY: "ignore",
    CONF_IGNORE_WARNINGS: False,
}


def _when(value: dict[str, str]) -> datetime:
    if value.get("date"):
        return datetime.fromisoformat(value["date"]).replace(tzinfo=at(1).tzinfo)
    return datetime.fromisoformat(value["dateTime"])


class FakeGoogle:
    """The parts of the Google Calendar API that are used."""

    def __init__(self) -> None:
        self.calendars: dict[str, dict[str, dict[str, Any]]] = {CALENDAR: {}, "c_bwr": {}}
        self.revoked = False
        self.api_enabled = True
        self.scope = " ".join(SCOPES)
        self.writes: list[str] = []
        self.etag = 0

    @property
    def events(self) -> dict[str, dict[str, Any]]:
        return self.calendars[CALENDAR]

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_post("/token", self.token)
        app.router.add_get("/v3/users/me/calendarList", self.calendar_list)
        app.router.add_get("/v3/calendars/{calendar}/events", self.list)
        app.router.add_post("/v3/calendars/{calendar}/events", self.insert)
        app.router.add_route("*", "/v3/calendars/{calendar}/events/{id}", self.one)
        return app

    async def token(self, request: web.Request) -> web.Response:
        data = await request.post()
        if self.revoked or data["client_secret"] != "secret":
            return web.json_response({"error": "invalid_grant"}, status=400)
        token = {"access_token": "google-2", "expires_in": 3600, "scope": self.scope}
        if data["grant_type"] == "authorization_code":
            assert data["code"] == "code"
            token["refresh_token"] = "google-refresh"
        return web.json_response(token)

    async def calendar_list(self, request: web.Request) -> web.Response:
        if not self.api_enabled:
            error = {"error": {"code": 403, "errors": [{"reason": "accessNotConfigured"}]}}
            return web.json_response(error, status=403)
        return web.json_response(
            {
                "items": [
                    {"id": "c_bwr", "summary": "BWR"},
                    {"id": CALENDAR, "summary": "Ron", "primary": True},
                ]
            }
        )

    def _store(self, calendar: str, event: dict[str, Any]) -> web.Response:
        self.etag += 1
        event["etag"] = f'"{self.etag}"'
        for key in ("start", "end"):
            event[key] = {k: v for k, v in event[key].items() if v is not None}
        if not event.get("description"):
            event.pop("description", None)
        self.calendars[calendar][event["id"]] = event
        return web.json_response(event)

    async def list(self, request: web.Request) -> web.Response:
        assert request.headers["Authorization"].startswith("Bearer google-")
        assert request.query["singleEvents"] == "true"
        start = datetime.fromisoformat(request.query["timeMin"])
        end = datetime.fromisoformat(request.query["timeMax"])
        items = []
        for event in self.calendars[request.match_info["calendar"]].values():
            if "recurrence" in event:
                # One occurrence is enough here; it has its own id and the same properties
                occurrence = {k: v for k, v in event.items() if k != "recurrence"}
                items.append({**occurrence, "id": f"{event['id']}_1"})
            else:
                items.append(event)
        found = [e for e in items if _when(e["end"]) > start and _when(e["start"]) < end]
        # Two pages
        half = len(found) // 2
        if "pageToken" in request.query:
            return web.json_response({"items": found[half:]})
        return web.json_response({"items": found[:half], "nextPageToken": "2"})

    async def insert(self, request: web.Request) -> web.Response:
        self.writes.append("insert")
        return self._store(request.match_info["calendar"], await request.json())

    async def one(self, request: web.Request) -> web.Response:
        events = self.calendars[request.match_info["calendar"]]
        event = events.get(request.match_info["id"])
        if event is None:
            return web.json_response({"error": {"code": 404}}, status=404)
        if request.method == "GET":
            return web.json_response(event)
        if request.headers.get("If-Match") not in (None, event["etag"]):
            return web.json_response({"error": {"code": 412}}, status=412)
        self.writes.append(request.method.lower())
        if request.method == "DELETE":
            del events[event["id"]]
            return web.Response(status=204)
        changes = await request.json()
        merged = copy.deepcopy(event)
        for key, value in changes.items():
            merged[key] = {**merged[key], **value} if isinstance(value, dict) else value
        return self._store(request.match_info["calendar"], merged)

    # What the user does in the app

    def add(self, summary: str, start: datetime, end: datetime, **extra: Any) -> str:
        event_id = f"user{len(self.events)}"
        times = {"start": {"dateTime": start.isoformat()}, "end": {"dateTime": end.isoformat()}}
        self._store(CALENDAR, {"id": event_id, "summary": summary, **times, **extra})
        return event_id

    def move(self, event_id: str, start: datetime, end: datetime) -> None:
        event = self.events[event_id]
        event["start"] = {"dateTime": start.isoformat()}
        event["end"] = {"dateTime": end.isoformat()}
        self._store(CALENDAR, event)

    def shown(self) -> list[tuple[str, datetime, datetime]]:
        return sorted(
            ((e["summary"], _when(e["start"]), _when(e["end"])) for e in self.events.values()),
            key=lambda e: e[1],
        )

    def find(self, start: datetime) -> str:
        [event_id] = [k for k, e in self.events.items() if _when(e["start"]) == start]
        return event_id


class FakeSchedule:
    """Available every day from 12:00 to 18:00, with changes on top of it."""

    def __init__(self, api: MagicMock) -> None:
        self.changes: list[tuple[datetime, datetime, bool, str | None]] = []
        self.standby: list[ScheduleInterval] = []
        api.get_schedule.side_effect = self.get
        api.set_availability.side_effect = self.set
        api.clear_availability.side_effect = self.clear

    def set(self, _membership, start, end, available, *, comments=None, **_: Any) -> dict:
        self.clear(_membership, start, end)
        self.changes.append((start, end, available, comments))
        return {}

    def clear(self, _membership, start, end, **_: Any) -> dict:
        rest = []
        for s, e, available, comments in self.changes:
            if s < start:
                rest.append((s, min(e, start), available, comments))
            if e > end:
                rest.append((max(s, end), e, available, comments))
        self.changes = rest
        return {}

    def get(self, _membership, start: datetime, end: datetime) -> list[ScheduleInterval]:
        step = timedelta(minutes=5)
        result = []
        moment = start.replace(hour=0, minute=0, second=0, microsecond=0)
        while moment < end:
            recurring = 12 <= moment.astimezone(at(1).tzinfo).hour < 18
            piece = ScheduleInterval(moment, moment + step, recurring, IntervalKind.RECURRING)
            for s, e, available, comments in self.changes:
                # Only what differs from the recurring schedule is a change
                if s <= moment < e and available != recurring:
                    piece = ScheduleInterval(
                        moment, moment + step, available, IntervalKind.EXCEPTION, comments=comments
                    )
            result.append(piece)
            moment += step
        return merge_intervals([*result, *self.standby])


@pytest.fixture
async def google(hass: HomeAssistant, socket_enabled: None) -> AsyncGenerator[FakeGoogle]:
    """The stand-in for Google."""
    fake = FakeGoogle()
    server = TestServer(fake.app())
    await server.start_server()
    provider = dataclasses.replace(
        GOOGLE, api_url=str(server.make_url("/v3")), token_url=str(server.make_url("/token"))
    )
    with patch.dict(f"{MODULE}.calendars.PROVIDERS", {"google_account": provider}):
        yield fake
    await server.close()


@pytest.fixture
def schedule(mock_api: MagicMock) -> FakeSchedule:
    """The stand-in for the schedule in FireServiceRota."""
    return FakeSchedule(mock_api)


@pytest.fixture
def google_entry(hass: HomeAssistant, config_entry: MockConfigEntry) -> MockConfigEntry:
    """The entry, signed in to Google."""
    hass.config_entries.async_update_entry(
        config_entry,
        data={
            **config_entry.data,
            "google_account": {
                "client_id": "id",
                "client_secret": "secret",
                "token": {
                    "access_token": "google-1",
                    "refresh_token": "google-refresh",
                    "expires_at": time.time() + 3600,
                },
            },
        },
        options=OPTIONS,
    )
    return config_entry


@pytest.fixture
async def synced(
    hass: HomeAssistant, google: FakeGoogle, schedule: FakeSchedule, google_entry: MockConfigEntry
) -> MockConfigEntry:
    """The entry, after the first sync."""
    assert await hass.config_entries.async_setup(google_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    return google_entry


@pytest.fixture
def notifications(hass: HomeAssistant) -> Generator[dict]:
    """The notifications now."""
    return hass.data.setdefault("persistent_notification", {})


async def _sync(hass: HomeAssistant, freezer) -> None:
    freezer.tick(timedelta(minutes=5))
    async_fire_time_changed(hass)
    await hass.async_block_till_done(wait_background_tasks=True)


# From yesterday, so today and two days ahead; it is 12 December, 10:00
BLOCKS = [("Available", at(day, 12), at(day, 18)) for day in (12, 13, 14)]


async def test_availability_is_put_in_google(
    hass: HomeAssistant, google: FakeGoogle, synced: MockConfigEntry, freezer
) -> None:
    """The coming availability becomes events, once, that don't remind or block time."""
    assert google.shown() == BLOCKS
    event = google.events[google.find(at(13, 12))]
    assert event["transparency"] == "transparent"
    assert event["reminders"] == {"useDefault": False, "overrides": []}

    google.writes.clear()
    await _sync(hass, freezer)
    assert google.writes == []


async def test_change_in_bwr_shows_in_google(
    hass: HomeAssistant, google: FakeGoogle, schedule: FakeSchedule, synced, freezer
) -> None:
    """A change made elsewhere updates the event that is there."""
    event_id = google.find(at(13, 12))
    schedule.set(7, at(13, 18), at(13, 19), True)
    await _sync(hass, freezer)
    assert google.shown()[1] == ("Available", at(13, 12), at(13, 19))
    assert google.find(at(13, 12)) == event_id


async def test_change_in_home_assistant_shows_at_once(
    hass: HomeAssistant, google: FakeGoogle, schedule: FakeSchedule, synced
) -> None:
    """A change in Home Assistant's calendar doesn't wait for the next sync."""
    await hass.services.async_call(
        "calendar",
        "create_event",
        {
            "entity_id": "calendar.kazerne_noord_availability",
            "summary": "Unavailable",
            "start_date_time": "2026-12-13 12:00:00",
            "end_date_time": "2026-12-13 18:00:00",
        },
        blocking=True,
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert google.shown()[1] == ("Unavailable", at(13, 12), at(13, 18))


async def test_shorten_event_in_google(
    hass: HomeAssistant, google: FakeGoogle, schedule: FakeSchedule, synced, freezer
) -> None:
    """Shortening an event makes the user unavailable for the rest of it."""
    google.move(google.find(at(13, 12)), at(13, 14), at(13, 18))
    await _sync(hass, freezer)
    assert (at(13, 12), at(13, 14), False, None) in schedule.changes
    assert google.shown() == [
        BLOCKS[0],
        ("Unavailable", at(13, 12), at(13, 14)),
        ("Available", at(13, 14), at(13, 18)),
        BLOCKS[2],
    ]
    google.writes.clear()
    await _sync(hass, freezer)
    assert google.writes == []


async def test_extend_event_in_google(
    hass: HomeAssistant, google: FakeGoogle, schedule: FakeSchedule, synced, freezer
) -> None:
    """Extending an event makes the user available longer, and it stays one event."""
    google.move(google.find(at(13, 12)), at(13, 12), at(13, 20))
    await _sync(hass, freezer)
    assert schedule.changes == [(at(13, 12), at(13, 20), True, None)]
    assert google.shown() == [BLOCKS[0], ("Available", at(13, 12), at(13, 20)), BLOCKS[2]]


async def test_rename_event_in_google(
    hass: HomeAssistant, google: FakeGoogle, schedule: FakeSchedule, synced, freezer
) -> None:
    """Another title makes the user unavailable, with the rest of the title as comment."""
    event = google.events[google.find(at(13, 12))]
    google._store(CALENDAR, {**event, "summary": "Niet beschikbaar tandarts"})
    await _sync(hass, freezer)
    assert schedule.changes == [(at(13, 12), at(13, 18), False, "Niet beschikbaar tandarts")]
    assert google.shown()[1] == ("Unavailable", at(13, 12), at(13, 18))


async def test_delete_event_in_google(
    hass: HomeAssistant, google: FakeGoogle, schedule: FakeSchedule, synced, freezer
) -> None:
    """Deleting a block makes the user unavailable; deleting that brings the block back."""
    del google.events[google.find(at(13, 12))]
    await _sync(hass, freezer)
    assert schedule.changes == [(at(13, 12), at(13, 18), False, None)]
    assert google.shown()[1] == ("Unavailable", at(13, 12), at(13, 18))

    del google.events[google.find(at(13, 12))]
    await _sync(hass, freezer)
    assert schedule.changes == []
    assert google.shown() == BLOCKS


async def test_edit_is_picked_up_between_syncs(
    hass: HomeAssistant,
    google: FakeGoogle,
    schedule: FakeSchedule,
    synced,
    freezer,
    mock_api: MagicMock,
) -> None:
    """Google is read every 30 seconds; FireServiceRota only when something changed in it."""

    async def wait() -> None:
        freezer.tick(timedelta(seconds=30))
        async_fire_time_changed(hass)
        await hass.async_block_till_done(wait_background_tasks=True)

    # The first sync made events, so the calendar is different once more
    await wait()
    sync = synced.runtime_data.sync
    last_sync = sync.last_sync
    with patch.object(sync.mirror, "async_write", wraps=sync.mirror.async_write) as write:
        await wait()
        assert write.call_count == 0
        assert sync.last_sync == last_sync

        google.move(google.find(at(13, 12)), at(13, 12), at(13, 20))
        await wait()
        assert write.called
    # The write is seen as a change once; after that it is quiet again
    await wait()
    await wait()
    with patch.object(sync.mirror, "async_write", wraps=sync.mirror.async_write) as write:
        await wait()
        await wait()
        assert write.call_count == 0
    assert schedule.changes == [(at(13, 12), at(13, 20), True, None)]

    # Not reachable: the next full sync tries again, not every check
    google.move(google.find(at(13, 12)), at(13, 12), at(13, 21))
    mock_api.set_availability.side_effect = FireServiceRotaConnectionError("Down")
    mock_api.set_availability.reset_mock()
    await wait()
    await wait()
    assert mock_api.set_availability.call_count == 1
    assert sync.last_error == "Down"
    mock_api.set_availability.side_effect = schedule.set
    await _sync(hass, freezer)
    assert schedule.changes[-1] == (at(13, 12), at(13, 21), True, None)


async def test_edit_during_a_sync_is_kept(
    hass: HomeAssistant,
    google: FakeGoogle,
    schedule: FakeSchedule,
    synced,
    freezer,
    mock_api: MagicMock,
) -> None:
    """An event that is edited again while its first edit is being sent keeps the last edit."""
    event_id = google.find(at(13, 12))
    # The new title becomes a comment, so this sync also has to write the event
    google.events[event_id]["summary"] = "Available from home"
    google.move(event_id, at(13, 12), at(13, 20))

    def set_and_edit(*args: Any, **kwargs: Any) -> dict:
        mock_api.set_availability.side_effect = schedule.set
        google.move(event_id, at(13, 12), at(13, 22))
        return schedule.set(*args, **kwargs)

    mock_api.set_availability.side_effect = set_and_edit
    await _sync(hass, freezer)
    await _sync(hass, freezer)
    assert schedule.changes == [(at(13, 12), at(13, 22), True, "Available from home")]
    # The comment is only on the part that differs from the recurring schedule
    assert google.shown()[1:3] == [
        ("Available", at(13, 12), at(13, 18)),
        ("Available", at(13, 18), at(13, 22)),
    ]


async def test_refused_change_is_put_back(
    hass: HomeAssistant,
    google: FakeGoogle,
    schedule: FakeSchedule,
    synced,
    mock_api: MagicMock,
    notifications,
    freezer,
) -> None:
    """When the station would be short, the event goes back and the user is told."""
    mock_api.set_availability.side_effect = FireServiceRotaScheduleWarningError("Understaffed")
    del google.events[google.find(at(13, 12))]
    google.move(google.find(at(14, 12)), at(14, 12), at(14, 20))
    await _sync(hass, freezer)
    assert google.shown() == BLOCKS
    [notification] = notifications.values()
    assert notification["message"].count("Understaffed") == 2

    mock_api.set_availability.reset_mock()
    await _sync(hass, freezer)
    mock_api.set_availability.assert_not_called()


async def test_unreachable_change_is_retried(
    hass: HomeAssistant, google: FakeGoogle, schedule: FakeSchedule, synced, mock_api, freezer
) -> None:
    """When FireServiceRota can't be reached, the change is kept and sent later."""
    mock_api.set_availability.side_effect = FireServiceRotaConnectionError("timed out")
    google.move(google.find(at(13, 12)), at(13, 12), at(13, 20))
    await _sync(hass, freezer)
    assert google.shown()[1] == ("Available", at(13, 12), at(13, 20))

    mock_api.set_availability.side_effect = schedule.set
    await _sync(hass, freezer)
    assert schedule.changes == [(at(13, 12), at(13, 20), True, None)]


async def test_standby_duty_is_put_back(
    hass: HomeAssistant, google: FakeGoogle, schedule: FakeSchedule, synced, notifications, freezer
) -> None:
    """Standby duty can't be deleted in Google."""
    schedule.standby = [ScheduleInterval(at(14, 20), at(14, 23), True, IntervalKind.STANDBY_DUTY)]
    await _sync(hass, freezer)
    assert google.shown()[-1] == ("Standby duty", at(14, 20), at(14, 23))
    del google.events[google.find(at(14, 20))]
    await _sync(hass, freezer)
    assert schedule.changes == []
    assert google.shown()[-1] == ("Standby duty", at(14, 20), at(14, 23))
    assert len(notifications) == 1


async def test_users_events(
    hass: HomeAssistant, google: FakeGoogle, schedule: FakeSchedule, synced, freezer
) -> None:
    """The user's events change the availability or are ignored, and are left as they are."""
    google.add("Tandarts", at(13, 9), at(13, 10))
    off = google.add("Niet beschikbaar", at(13, 14), at(13, 16))
    google.add("Niet beschikbaar", at(14, 12), at(14, 18), eventType="outOfOffice")
    before = copy.deepcopy({k: v for k, v in google.events.items() if k.startswith("user")})
    await _sync(hass, freezer)
    await _sync(hass, freezer)

    assert schedule.changes == [(at(13, 14), at(13, 16), False, None)]
    assert {k: v for k, v in google.events.items() if k.startswith("user")} == before
    # The user's event isn't shown a second time
    assert [e for e in google.shown() if e[1].day == 13] == [
        ("Tandarts", at(13, 9), at(13, 10)),
        ("Available", at(13, 12), at(13, 14)),
        ("Niet beschikbaar", at(13, 14), at(13, 16)),
        ("Available", at(13, 16), at(13, 18)),
    ]

    del google.events[off]
    await _sync(hass, freezer)
    assert schedule.changes == []
    assert ("Available", at(13, 12), at(13, 18)) in google.shown()


async def test_copied_and_repeated_events_are_the_users(
    hass: HomeAssistant, google: FakeGoogle, schedule: FakeSchedule, synced, freezer
) -> None:
    """A copy of an event, or an event made to repeat, counts as made by the user."""
    event = google.events[google.find(at(13, 12))]
    google._store(CALENDAR, {**copy.deepcopy(event), "id": "copy"})
    google.move("copy", at(13, 20), at(13, 22))
    assert google.events["copy"]["extendedProperties"]["private"][PROPERTY_ID] == event["id"]
    google.events[google.find(at(14, 12))]["recurrence"] = ["RRULE:FREQ=WEEKLY"]
    await _sync(hass, freezer)
    assert (at(13, 20), at(13, 22), True, None) in schedule.changes
    assert not any(available is False for _, _, available, _ in schedule.changes)
    assert len(google.events) == 4


async def test_emptied_calendar_is_filled_again(
    hass: HomeAssistant,
    google: FakeGoogle,
    schedule: FakeSchedule,
    google_entry: MockConfigEntry,
    notifications,
    freezer,
) -> None:
    """Emptying the calendar doesn't make the user unavailable for weeks."""
    hass.config_entries.async_update_entry(
        google_entry, options={**OPTIONS, CONF_LOOKAHEAD_DAYS: 10}
    )
    assert await hass.config_entries.async_setup(google_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert len(google.events) == 11
    google.events.clear()
    await _sync(hass, freezer)
    assert schedule.changes == []
    assert len(google.events) == 11
    assert len(notifications) == 1


async def test_edit_while_home_assistant_was_off(
    hass: HomeAssistant, google: FakeGoogle, schedule: FakeSchedule, synced
) -> None:
    """Edits made while Home Assistant was off are applied after the start."""
    assert await hass.config_entries.async_unload(synced.entry_id)
    del google.events[google.find(at(13, 12))]
    assert await hass.config_entries.async_setup(synced.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert schedule.changes == [(at(13, 12), at(13, 18), False, None)]


async def test_past_events_stay(
    hass: HomeAssistant, google: FakeGoogle, schedule: FakeSchedule, synced, freezer
) -> None:
    """Events that are over stay, and the next day is added."""
    freezer.move_to(at(13, 9))
    await _sync(hass, freezer)
    assert schedule.changes == []
    assert google.shown() == [*BLOCKS, ("Available", at(15, 12), at(15, 18))]


async def test_remove(
    hass: HomeAssistant, google: FakeGoogle, schedule: FakeSchedule, synced
) -> None:
    """Removing the entry takes the events out, and leaves the user's."""
    google.add("Tandarts", at(13, 9), at(13, 10))
    assert await hass.config_entries.async_remove(synced.entry_id)
    assert [e["summary"] for e in google.events.values()] == ["Tandarts"]
    assert schedule.changes == []


async def test_switch_sync_off(
    hass: HomeAssistant, google: FakeGoogle, schedule: FakeSchedule, synced
) -> None:
    """Choosing no calendar takes the events out, and forgets the sign-in."""
    result = await synced.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "none"}
    )
    settings = {
        k: v for k, v in OPTIONS.items() if k not in (CONF_SOURCE_TYPE, CONF_ACCOUNT_CALENDAR)
    }
    await hass.config_entries.flow.async_configure(result["flow_id"], settings)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert google.events == {}
    assert schedule.changes == []
    assert "google_account" not in synced.data


async def test_token_is_refreshed_and_revoked_token_asks_to_sign_in(
    hass: HomeAssistant, google: FakeGoogle, synced: MockConfigEntry, freezer
) -> None:
    """A new token is saved; when Google refuses, the user is asked to sign in again."""
    freezer.tick(timedelta(hours=1))
    await _sync(hass, freezer)
    token = synced.data["google_account"]["token"]
    assert (token["access_token"], token["refresh_token"]) == ("google-2", "google-refresh")

    google.revoked = True
    freezer.tick(timedelta(hours=1))
    await _sync(hass, freezer)
    [flow] = hass.config_entries.flow.async_progress()
    assert flow["context"]["source"] == SOURCE_REAUTH
    assert flow["step_id"] == "google_account"


async def test_diagnostics_have_no_google_secrets(
    hass: HomeAssistant, synced: MockConfigEntry
) -> None:
    """The sign-in and the calendar id, an email address, are left out."""
    text = str(await async_get_config_entry_diagnostics(hass, synced))
    assert "google-1" not in text
    assert "secret'" not in text
    assert "@example.com" not in text
    assert "'events_in_calendar': 3" in text


async def _sign_in(
    hass: HomeAssistant,
    hass_client: ClientSessionGenerator,
    result: dict,
    answer: str = "code=code",
) -> dict:
    """Fill in the OAuth client and come back from Google."""
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"client_id": "id", "client_secret": "secret"}
    )
    assert result["type"] is FlowResultType.EXTERNAL_STEP
    query = parse_qs(urlsplit(result["url"]).query)
    assert query["scope"] == [" ".join(SCOPES)]
    assert query["access_type"] == ["offline"]
    state = _encode_jwt(
        hass, {"flow_id": result["flow_id"], "redirect_uri": query["redirect_uri"][0]}
    )
    client = await hass_client()
    response = await client.get(f"/auth/external/callback?state={state}&{answer}")
    assert response.status == 200
    return await hass.config_entries.flow.async_configure(result["flow_id"])


@pytest.fixture
async def account_step(
    hass: HomeAssistant, google: FakeGoogle, schedule: FakeSchedule, loaded_entry: MockConfigEntry
) -> dict:
    """Reconfigure, at the step that asks for the OAuth client."""
    hass.config.components.add("my")
    assert await hass.config_entries.async_reload(loaded_entry.entry_id)
    assert await async_setup_component(hass, "auth", {})
    result = await loaded_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "google_account"}
    )
    assert result["step_id"] == "google_account"
    assert "my.home-assistant.io" in result["description_placeholders"]["redirect_uri"]
    return result


async def test_sign_in_with_google(
    hass: HomeAssistant,
    google: FakeGoogle,
    loaded_entry: MockConfigEntry,
    account_step: dict,
    hass_client: ClientSessionGenerator,
) -> None:
    """Sign in, choose the main calendar, and the availability is in it."""
    result = await _sign_in(hass, hass_client, account_step)
    assert result["step_id"] == "account_calendar"
    [key, _duty] = result["data_schema"].schema
    assert key.default() == CALENDAR

    # Standby duty in a calendar of its own
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ACCOUNT_CALENDAR: CALENDAR, "duty_calendar": "c_bwr"}
    )
    assert result["step_id"] == "settings"
    suggested = {str(k): k.description for k in result["data_schema"].schema}
    assert suggested[CONF_DEFAULT_AVAILABILITY] == {"suggested_value": "ignore"}
    assert "show_unavailable" in suggested

    settings = {
        k: v for k, v in OPTIONS.items() if k not in (CONF_SOURCE_TYPE, CONF_ACCOUNT_CALENDAR)
    }
    result = await hass.config_entries.flow.async_configure(result["flow_id"], settings)
    assert result["reason"] == "reconfigure_successful"
    await hass.async_block_till_done(wait_background_tasks=True)
    assert loaded_entry.options == {
        **OPTIONS,
        "duty_calendar": "c_bwr",
        "show_unavailable": True,
    }
    assert google.shown() == BLOCKS
    assert loaded_entry.runtime_data.sync.duty_mirror is not None

    # Signing in again may leave the secret empty
    flow = await loaded_entry.start_reauth_flow(hass, data={"reauth_calendar": "google_account"})
    result = await hass.config_entries.flow.async_configure(flow["flow_id"], {"client_id": "id"})
    assert result["type"] is FlowResultType.EXTERNAL_STEP


@pytest.mark.parametrize(
    ("answer", "change", "error"),
    [
        ("error=access_denied", {}, "oauth_cancelled"),
        ("code=code", {"revoked": True}, "oauth_failed"),
        ("code=code", {"scope": SCOPES[0]}, "oauth_permissions"),
        ("code=code", {"api_enabled": False}, "api_disabled"),
    ],
)
async def test_sign_in_errors(
    hass: HomeAssistant,
    google: FakeGoogle,
    account_step: dict,
    hass_client: ClientSessionGenerator,
    answer: str,
    change: dict[str, Any],
    error: str,
) -> None:
    """Each problem is explained, and the user can try again."""
    for key, value in change.items():
        setattr(google, key, value)
    result = await _sign_in(hass, hass_client, account_step, answer)
    assert result["step_id"] == "google_account"
    assert result["errors"] == {"base": error}


async def test_outlook_asks_for_its_own_permissions(
    hass: HomeAssistant, account_step: dict, loaded_entry: MockConfigEntry
) -> None:
    """Outlook signs in with Microsoft."""
    hass.config_entries.flow.async_abort(account_step["flow_id"])
    result = await loaded_entry.start_reconfigure_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": "outlook_account"}
    )
    assert result["step_id"] == "outlook_account"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"client_id": "id", "client_secret": "secret"}
    )
    url = urlsplit(result["url"])
    assert url.hostname == "login.microsoftonline.com"
    assert parse_qs(url.query)["scope"] == ["offline_access Calendars.ReadWrite"]


async def _setup(hass: HomeAssistant, entry: MockConfigEntry, **options: Any) -> None:
    hass.config_entries.async_update_entry(entry, options={**OPTIONS, **options})
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)


async def test_only_available_is_shown(
    hass: HomeAssistant, google: FakeGoogle, schedule: FakeSchedule, google_entry, freezer
) -> None:
    """Without unavailable events, deleting an available event makes the user unavailable."""
    schedule.set(7, at(13, 14), at(13, 16), False)
    await _setup(hass, google_entry, show_unavailable=False)
    assert google.shown()[1:3] == [
        ("Available", at(13, 12), at(13, 14)),
        ("Available", at(13, 16), at(13, 18)),
    ]

    # Available in the gap, from an event of the user
    mine = google.add("Beschikbaar", at(13, 14), at(13, 16))
    await _sync(hass, freezer)
    assert schedule.changes == [(at(13, 14), at(13, 16), True, None)]

    # Gone again: unavailable, though the recurring schedule says available
    del google.events[mine]
    await _sync(hass, freezer)
    assert schedule.changes == [(at(13, 14), at(13, 16), False, None)]
    assert google.shown()[1:3] == [
        ("Available", at(13, 12), at(13, 14)),
        ("Available", at(13, 16), at(13, 18)),
    ]

    # An available change of the user's own, deleted: unavailable too
    schedule.set(7, at(14, 18), at(14, 20), True)
    await _sync(hass, freezer)
    assert google.shown()[-1] == ("Available", at(14, 12), at(14, 20))
    schedule.changes.clear()
    google.move(google.find(at(14, 12)), at(14, 12), at(14, 16))
    await _sync(hass, freezer)
    assert google.shown()[-1] == ("Available", at(14, 12), at(14, 16))
    assert (at(14, 16), at(14, 20), False, None) in schedule.changes


async def test_unavailable_is_shown_by_default(
    hass: HomeAssistant, google: FakeGoogle, schedule: FakeSchedule, google_entry
) -> None:
    """As before: unavailable periods are events too."""
    schedule.set(7, at(13, 14), at(13, 16), False)
    await _setup(hass, google_entry)
    assert ("Unavailable", at(13, 14), at(13, 16)) in google.shown()


async def test_standby_duty_in_a_calendar_of_its_own(
    hass: HomeAssistant,
    google: FakeGoogle,
    schedule: FakeSchedule,
    google_entry,
    notifications,
    freezer,
) -> None:
    """Standby duty goes to its own calendar, where the user's events change nothing."""
    schedule.standby = [ScheduleInterval(at(14, 20), at(14, 23), True, IntervalKind.STANDBY_DUTY)]
    await _setup(hass, google_entry, duty_calendar="c_bwr")
    assert google.shown() == BLOCKS
    duty = google.calendars["c_bwr"]
    assert [e["summary"] for e in duty.values()] == ["Standby duty"]

    google._store(
        "c_bwr",
        {
            "id": "mine",
            "summary": "Niet beschikbaar",
            "start": {"dateTime": at(13, 12).isoformat()},
            "end": {"dateTime": at(13, 18).isoformat()},
        },
    )
    [duty_id] = [k for k in duty if k != "mine"]
    del duty[duty_id]
    await _sync(hass, freezer)
    assert schedule.changes == []
    assert sorted(e["summary"] for e in duty.values()) == ["Niet beschikbaar", "Standby duty"]
    assert len(notifications) == 1

    # Removed: the availability leaves both calendars
    await hass.config_entries.async_remove(google_entry.entry_id)
    await hass.async_block_till_done(wait_background_tasks=True)
    assert google.shown() == []
    assert list(duty) == ["mine"]


async def test_standby_duty_is_not_changed_by_events(
    hass: HomeAssistant, google: FakeGoogle, schedule: FakeSchedule, synced, notifications, freezer
) -> None:
    """An event over standby duty changes only the time around it."""
    schedule.standby = [ScheduleInterval(at(14, 20), at(14, 23), True, IntervalKind.STANDBY_DUTY)]
    google.add("Niet beschikbaar", at(14, 19), at(14, 23))
    google.add("Niet beschikbaar", at(13, 20), at(13, 22))
    google.add("Vakantie", at(14, 20), at(14, 22))
    schedule.standby.append(
        ScheduleInterval(at(13, 20), at(13, 22), True, IntervalKind.STANDBY_DUTY)
    )
    await _sync(hass, freezer)
    assert schedule.changes == [(at(14, 19), at(14, 20), False, None)]
    # The events that are only standby duty are refused
    [message] = [n["message"] for n in notifications.values()]
    assert message.count("\n- ") == 2
