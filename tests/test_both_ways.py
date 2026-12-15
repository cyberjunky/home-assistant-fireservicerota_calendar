"""The two-way sync with Outlook and with CalDAV (iCloud and others).

Outlook is a small stand-in for Microsoft Graph; CalDAV is a real server, Radicale. The
details of the sync are tested with Google; here each service goes through the same steps.
"""

from __future__ import annotations

import copy
import dataclasses
import re
import threading
import time
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock, patch
from wsgiref.simple_server import WSGIRequestHandler, make_server

import pytest
from aiofireservicerota import FireServiceRotaScheduleWarningError
from aiohttp import web
from aiohttp.test_utils import TestServer
from caldav.davclient import DAVClient
from homeassistant.core import HomeAssistant
from icalendar import Calendar
from pytest_homeassistant_custom_component.common import MockConfigEntry
from radicale import config as radicale_config
from radicale.app import Application

from custom_components.fireservicerota_calendar.dav import DavCalendar
from custom_components.fireservicerota_calendar.outlook import OUTLOOK, PROPERTY
from custom_components.fireservicerota_calendar.sources import dav_calendar_client

from .conftest import AMS, at
from .test_google import BLOCKS, MODULE, OPTIONS, FakeSchedule, _sync, schedule  # noqa: F401

type Shown = list[tuple[str, datetime, datetime]]


class FakeOutlook:
    """The parts of Microsoft Graph that are used, and what a user does in Outlook."""

    def __init__(self) -> None:
        self.events: dict[str, dict[str, Any]] = {}
        # A deleted event moves to the deleted items, where it can still be read
        self.deleted: dict[str, dict[str, Any]] = {}
        self.writes = 0

    def app(self) -> web.Application:
        app = web.Application()
        app.router.add_get("/v1.0/me/calendars/{calendar}/calendarView", self.view)
        app.router.add_post("/v1.0/me/calendars/{calendar}/events", self.insert)
        app.router.add_route("*", "/v1.0/me/calendars/{calendar}/events/{id}", self.one)
        return app

    @staticmethod
    def _utc(value: dict[str, str]) -> datetime:
        zone = UTC if value["timeZone"] == "UTC" else AMS
        return datetime.fromisoformat(value["dateTime"]).replace(tzinfo=zone)

    def _out(self, event: dict[str, Any], expand: bool) -> dict[str, Any]:
        out = copy.deepcopy(event)
        for key in ("start", "end"):
            utc = self._utc(event[key]).astimezone(UTC).replace(tzinfo=None)
            out[key] = {"dateTime": f"{utc.isoformat()}.0000000", "timeZone": "UTC"}
        out["body"]["content"] += "\r\n"
        out.setdefault("type", "singleInstance")
        if not expand:
            out.pop("singleValueExtendedProperties", None)
        return out

    async def view(self, request: web.Request) -> web.Response:
        assert 'outlook.timezone="UTC"' in request.headers["Prefer"]
        assert PROPERTY in request.query["$expand"]
        start = datetime.fromisoformat(request.query["startDateTime"]).replace(tzinfo=UTC)
        end = datetime.fromisoformat(request.query["endDateTime"]).replace(tzinfo=UTC)
        found = [
            self._out(e, True)
            for e in self.events.values()
            if self._utc(e["end"]) > start and self._utc(e["start"]) < end
        ]
        if "page" in request.query or len(found) < 2:
            return web.json_response({"value": found[1:] if "page" in request.query else found})
        return web.json_response(
            {"value": found[:1], "@odata.nextLink": str(request.url.update_query(page="2"))}
        )

    async def insert(self, request: web.Request) -> web.Response:
        event = await request.json()
        assert event["showAs"] == "free"
        assert event["isReminderOn"] is False
        return web.json_response(self._out(self._add(event), False), status=201)

    def _add(self, event: dict[str, Any]) -> dict[str, Any]:
        self.writes += 1
        event["id"] = f"AA/{self.writes}="
        self.events[event["id"]] = event
        return event

    async def one(self, request: web.Request) -> web.Response:
        event_id = request.match_info["id"]
        if request.method == "GET" and event_id in self.deleted:
            return web.json_response(self._out(self.deleted[event_id], True))
        if event_id not in self.events:
            return web.json_response({"error": {"code": "ErrorItemNotFound"}}, status=404)
        if request.method == "GET":
            return web.json_response(self._out(self.events[event_id], True))
        self.writes += 1
        if request.method == "DELETE":
            self.deleted[event_id] = self.events.pop(event_id)
            return web.Response(status=204)
        self.events[event_id].update(await request.json())
        return web.json_response(self._out(self.events[event_id], False))

    def _find(self, start: datetime) -> dict[str, Any]:
        [event] = [e for e in self.events.values() if self._utc(e["start"]) == start]
        return event

    def shown(self) -> Shown:
        events = [
            (e["subject"], self._utc(e["start"]), self._utc(e["end"])) for e in self.events.values()
        ]
        return sorted(events, key=lambda e: e[1])

    def add(self, summary: str, start: datetime, end: datetime) -> None:
        self._add({"subject": summary, "body": {"content": ""}, **_graph_times(start, end)})

    def move(self, old: datetime, start: datetime, end: datetime) -> None:
        self._find(old).update(_graph_times(start, end))

    def delete(self, start: datetime) -> None:
        event = self._find(start)
        self.deleted[event["id"]] = self.events.pop(event["id"])

    def copy(self, old: datetime, start: datetime, end: datetime) -> None:
        """Outlook may copy the property along."""
        self._add({**copy.deepcopy(self._find(old)), **_graph_times(start, end)})


def _graph_times(start: datetime, end: datetime) -> dict[str, dict[str, str]]:
    return {
        key: {"dateTime": value.astimezone(UTC).replace(tzinfo=None).isoformat(), "timeZone": "UTC"}
        for key, value in (("start", start), ("end", end))
    }


class _Quiet(WSGIRequestHandler):
    def log_message(self, *args: Any) -> None:
        """Don't log each request."""


class Dav:
    """A calendar on a CalDAV server, and what a user does with it on a phone."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.calendar_url = f"{url}/me/bwr/"
        self.count = 0
        self.request("MKCOL", f"{url}/me/")
        self.request("MKCALENDAR", self.calendar_url)

    def request(self, method: str, url: str, body: str = "", **headers: str) -> str:
        with DAVClient(url=self.url, username="me", password="secret") as client:
            response = client.request(url, method, body, headers or None)
            assert response.status < 300, (method, url, response.status)
            return response.raw if isinstance(response.raw, str) else response.raw.decode()

    def _all(self) -> dict[str, Any]:
        """Each event by its address."""
        with DAVClient(url=self.url, username="me", password="secret") as client:
            found = client.calendar(url=self.calendar_url).events()
            return {str(o.url): Calendar.from_ical(o.data) for o in found}

    @property
    def writes(self) -> str:
        """Changes when anything was written."""
        return str(sorted(c.to_ical() for c in self._all().values()))

    @staticmethod
    def _times(calendar: Any) -> tuple[datetime, datetime]:
        event = calendar.walk("VEVENT")[0]
        return tuple(  # type: ignore[return-value]
            value.astimezone(AMS)
            if isinstance(value, datetime)
            else datetime(value.year, value.month, value.day, tzinfo=AMS)
            for value in (event.decoded("DTSTART"), event.decoded("DTEND"))
        )

    def _find(self, start: datetime) -> tuple[str, Any]:
        [found] = [(u, c) for u, c in self._all().items() if self._times(c)[0] == start]
        return found

    def shown(self) -> Shown:
        events = [
            (str(c.walk("VEVENT")[0]["SUMMARY"]), *self._times(c)) for c in self._all().values()
        ]
        return sorted(events, key=lambda e: e[1])

    def add(self, summary: str, start: datetime, end: datetime, extra: str = "") -> None:
        self.count += 1
        self.request(
            "PUT",
            f"{self.calendar_url}user{self.count}.ics",
            "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//Phone//EN\r\nBEGIN:VEVENT\r\n"
            f"UID:user{self.count}\r\nDTSTAMP:20261212T000000Z\r\n"
            f"DTSTART:{start.astimezone(UTC):%Y%m%dT%H%M%SZ}\r\n"
            f"DTEND:{end.astimezone(UTC):%Y%m%dT%H%M%SZ}\r\n"
            f"SUMMARY:{summary}\r\n{extra}END:VEVENT\r\nEND:VCALENDAR\r\n",
            **{"Content-Type": "text/calendar"},
        )

    def edit(self, old: datetime, **values: Any) -> None:
        url, calendar = self._find(old)
        event = calendar.walk("VEVENT")[0]
        for name, value in values.items():
            event.pop(name, None)
            event.add(name, value)
        self.request("PUT", url, calendar.to_ical().decode(), **{"Content-Type": "text/calendar"})

    def move(self, old: datetime, start: datetime, end: datetime) -> None:
        self.edit(old, DTSTART=start.astimezone(UTC), DTEND=end.astimezone(UTC))

    def delete(self, start: datetime) -> None:
        self.request("DELETE", self._find(start)[0])

    def copy(self, old: datetime, start: datetime, end: datetime) -> None:
        """A copy gets a uid of its own."""
        self.add(str(self._find(old)[1].walk("VEVENT")[0]["SUMMARY"]), start, end)


@asynccontextmanager
async def _outlook(
    hass: HomeAssistant, config_entry: MockConfigEntry, tmp_path: Any
) -> AsyncGenerator[FakeOutlook]:
    """The entry, signed in to Microsoft."""
    fake = FakeOutlook()
    server = TestServer(fake.app())
    await server.start_server()
    token = {"access_token": "m", "refresh_token": "r", "expires_at": time.time() + 3600}
    sign_in = {"client_id": "id", "client_secret": "secret", "token": token}
    hass.config_entries.async_update_entry(
        config_entry,
        data={**config_entry.data, "outlook_account": sign_in},
        options={**OPTIONS, "source_type": "outlook_account", "account_calendar": "AQ/c="},
    )
    provider = dataclasses.replace(OUTLOOK, api_url=str(server.make_url("/v1.0")))
    with patch.dict(f"{MODULE}.calendars.PROVIDERS", {"outlook_account": provider}):
        yield fake
    await server.close()


@asynccontextmanager
async def _dav(
    hass: HomeAssistant, config_entry: MockConfigEntry, tmp_path: Any
) -> AsyncGenerator[Dav]:
    """The entry, with a calendar on a CalDAV server."""
    configuration = radicale_config.load()
    configuration.update(
        {"storage": {"filesystem_folder": str(tmp_path)}, "auth": {"type": "none"}}, "test"
    )
    server = make_server("127.0.0.1", 0, Application(configuration), handler_class=_Quiet)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    calendar = await hass.async_add_executor_job(Dav, f"http://127.0.0.1:{server.server_port}")
    options = {k: v for k, v in OPTIONS.items() if k != "account_calendar"}
    hass.config_entries.async_update_entry(
        config_entry,
        options={
            **options,
            "source_type": "caldav",
            "both_ways": True,
            # As iCloud does: the calendars are on another server than the account
            "caldav_url": calendar.url.replace("127.0.0.1", "localhost"),
            "caldav_username": "me",
            "caldav_password": "secret",
            "caldav_calendar": calendar.calendar_url,
        },
    )
    yield calendar
    server.shutdown()
    server.server_close()
    thread.join()


@pytest.fixture(params=["outlook", "dav"])
async def calendar(
    request: pytest.FixtureRequest,
    hass: HomeAssistant,
    socket_enabled: None,
    schedule: FakeSchedule,  # noqa: F811
    config_entry: MockConfigEntry,
    tmp_path: Any,
) -> AsyncGenerator[FakeOutlook | Dav]:
    """Each service in turn, after the first sync."""
    service = {"outlook": _outlook, "dav": _dav}[request.param]
    async with service(hass, config_entry, tmp_path) as running:
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done(wait_background_tasks=True)
        assert config_entry.runtime_data.sync.last_error is None
        yield running


async def test_change_availability_in_the_calendar(
    hass: HomeAssistant,
    calendar: FakeOutlook | Dav,
    schedule: FakeSchedule,  # noqa: F811
    freezer,
) -> None:
    """Availability is in the calendar; shorten, lengthen and delete it there."""
    assert calendar.shown() == BLOCKS
    writes = calendar.writes
    await _sync(hass, freezer)
    assert calendar.writes == writes

    calendar.move(at(13, 12), at(13, 14), at(13, 20))
    await _sync(hass, freezer)
    assert schedule.changes == [
        (at(13, 14), at(13, 20), True, None),
        (at(13, 12), at(13, 14), False, None),
    ]
    assert calendar.shown()[1:3] == [
        ("Unavailable", at(13, 12), at(13, 14)),
        ("Available", at(13, 14), at(13, 20)),
    ]

    calendar.delete(at(14, 12))
    await _sync(hass, freezer)
    assert schedule.changes[-1] == (at(14, 12), at(14, 18), False, None)
    assert calendar.shown()[-1] == ("Unavailable", at(14, 12), at(14, 18))

    calendar.delete(at(14, 12))
    await _sync(hass, freezer)
    assert calendar.shown()[-1] == BLOCKS[2]

    writes = calendar.writes
    await _sync(hass, freezer)
    assert calendar.writes == writes


async def test_change_elsewhere(
    hass: HomeAssistant,
    calendar: FakeOutlook | Dav,
    schedule: FakeSchedule,  # noqa: F811
    freezer,
) -> None:
    """A change in BrandweerRooster shows up, whole days as an all-day event."""
    schedule.set(7, at(13), at(14), False, comments="Vakantie")
    schedule.set(7, at(14), at(15), True)
    for _ in range(2):
        await _sync(hass, freezer)
        assert calendar.shown() == [
            BLOCKS[0],
            ("Unavailable", at(13, 12), at(13, 18)),
            ("Available", at(14), at(15)),
        ]
    assert len(schedule.changes) == 2


async def test_users_own_events_and_copies(
    hass: HomeAssistant,
    calendar: FakeOutlook | Dav,
    schedule: FakeSchedule,  # noqa: F811
    config_entry: MockConfigEntry,
    freezer,
) -> None:
    """The user's events count or are ignored, and stay when the entry is removed."""
    calendar.add("Tandarts", at(13, 9), at(13, 10))
    calendar.add("Niet beschikbaar", at(13, 14), at(13, 16))
    calendar.copy(at(14, 12), at(14, 20), at(14, 22))
    for _ in range(2):
        await _sync(hass, freezer)
        assert sorted(schedule.changes) == [
            (at(13, 14), at(13, 16), False, None),
            (at(14, 20), at(14, 22), True, None),
        ]
        assert len(calendar.shown()) == 3 + 1 + 3

    assert await hass.config_entries.async_remove(config_entry.entry_id)
    assert [e[0] for e in calendar.shown()] == ["Tandarts", "Niet beschikbaar", "Available"]


async def test_refused_change(
    hass: HomeAssistant,
    calendar: FakeOutlook | Dav,
    schedule: FakeSchedule,  # noqa: F811
    mock_api: MagicMock,
    freezer,
) -> None:
    """A refused change is put back."""
    mock_api.set_availability.side_effect = FireServiceRotaScheduleWarningError("Understaffed")
    calendar.move(at(13, 12), at(13, 14), at(13, 18))
    calendar.delete(at(14, 12))
    await _sync(hass, freezer)
    assert calendar.shown() == BLOCKS
    [notification] = hass.data["persistent_notification"].values()
    assert notification["message"].count("Understaffed") == 2


async def test_edit_during_a_sync_is_kept(
    hass: HomeAssistant,
    calendar: FakeOutlook | Dav,
    schedule: FakeSchedule,  # noqa: F811
    mock_api: MagicMock,
    freezer,
) -> None:
    """An event that is edited again before it is put back keeps the last edit."""

    def edit_and_refuse(*args: Any, **kwargs: Any) -> dict:
        mock_api.set_availability.side_effect = schedule.set
        calendar.move(at(13, 12), at(13, 12), at(13, 22))
        raise FireServiceRotaScheduleWarningError("Understaffed")

    mock_api.set_availability.side_effect = edit_and_refuse
    calendar.move(at(13, 12), at(13, 12), at(13, 20))
    for _ in range(2):
        await _sync(hass, freezer)
        assert calendar.shown()[1] == ("Available", at(13, 12), at(13, 22))
    assert schedule.changes == [(at(13, 12), at(13, 22), True, None)]


@pytest.mark.parametrize("calendar", ["outlook"], indirect=True)
async def test_outlook_edit_before_delete_is_kept(
    hass: HomeAssistant,
    calendar: FakeOutlook,
    schedule: FakeSchedule,  # noqa: F811
    mock_api: MagicMock,
    config_entry: MockConfigEntry,
) -> None:
    """An event that is no longer needed is not deleted when the user just changed it."""
    schedule.set(7, at(13, 12), at(13, 18), False)

    def edit_and_get(*args: Any) -> list:
        mock_api.get_schedule.side_effect = schedule.get
        calendar.move(at(13, 12), at(13, 14), at(13, 20))
        return [i for i in schedule.get(*args) if i.available]

    mock_api.get_schedule.side_effect = edit_and_get
    await config_entry.runtime_data.sync.async_sync()
    assert calendar.shown()[1] == ("Available", at(13, 14), at(13, 20))


@pytest.mark.parametrize("calendar", ["dav"], indirect=True)
async def test_caldav_edit_right_after_a_write_is_kept(
    hass: HomeAssistant,
    calendar: Dav,
    schedule: FakeSchedule,  # noqa: F811
    freezer,
) -> None:
    """CalDAV is read back after a write: what the user changed in between is an edit."""
    request = DavCalendar._request

    def write_and_edit(self: DavCalendar, client: Any, method: str, *args: Any, **kw: Any) -> Any:
        response = request(self, client, method, *args, **kw)
        if method == "PUT":
            calendar.move(at(13, 12), at(13, 12), at(13, 21))
        return response

    schedule.set(7, at(13, 18), at(13, 19), True)
    with patch.object(DavCalendar, "_request", write_and_edit):
        await _sync(hass, freezer)
    await _sync(hass, freezer)
    assert calendar.shown()[1] == ("Available", at(13, 12), at(13, 21))
    assert schedule.changes[-1] == (at(13, 12), at(13, 21), True, None)


@pytest.mark.parametrize("calendar", ["dav"], indirect=True)
async def test_caldav_keeps_what_the_user_added(
    hass: HomeAssistant,
    calendar: Dav,
    schedule: FakeSchedule,  # noqa: F811
    freezer,
) -> None:
    """A change leaves a location alone; an event made to repeat becomes the user's."""
    calendar.edit(at(13, 12), LOCATION="Kazerne")
    schedule.set(7, at(13, 18), at(13, 19), True)
    await _sync(hass, freezer)
    _, changed = calendar._find(at(13, 12))
    assert changed.walk("VEVENT")[0]["LOCATION"] == "Kazerne"
    assert calendar.shown()[1] == ("Available", at(13, 12), at(13, 19))

    calendar.edit(at(14, 12), RRULE={"FREQ": "WEEKLY", "COUNT": 2})
    await _sync(hass, freezer)
    await _sync(hass, freezer)
    assert not any(available is False for _, _, available, _ in schedule.changes)
    assert len(calendar.shown()) == 3


@pytest.mark.parametrize("calendar", ["dav"], indirect=True)
async def test_switch_both_ways_off(
    hass: HomeAssistant,
    calendar: Dav,
    schedule: FakeSchedule,  # noqa: F811
    config_entry: MockConfigEntry,
) -> None:
    """Both ways can be switched off under Configure: the events are taken out."""
    assert calendar.shown() == BLOCKS
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    settings = {str(k): k.default() for k in result["data_schema"].schema}
    await hass.config_entries.options.async_configure(
        result["flow_id"], {**settings, "both_ways": False}
    )
    await hass.async_block_till_done(wait_background_tasks=True)
    assert calendar.shown() == []
    assert schedule.changes == []


def test_icloud_servers() -> None:
    """The calendars are on a server of the account; answers may name the general one."""
    calendar = "https://p1-caldav.icloud.com:443/123/calendars/bwr/"
    client = dav_calendar_client("https://caldav.icloud.com", calendar, "me", "secret")
    assert str(client.calendar(url=calendar).url) == calendar
    for href in ("/123/calendars/bwr/a.ics", "https://caldav.icloud.com/123/calendars/bwr/a.ics"):
        url = client.calendar(url=calendar).url.join(href)
        assert str(url) == "https://p1-caldav.icloud.com:443/123/calendars/bwr/a.ics"


def test_outlook_property_is_a_named_property() -> None:
    """Graph wants this exact form."""
    assert re.fullmatch(r"String \{[0-9a-f-]{36}\} Name \w+", PROPERTY)


@pytest.mark.parametrize("calendar", ["dav"], indirect=True)
async def test_caldav_times_are_local(
    hass: HomeAssistant,
    calendar: Dav,
    schedule: FakeSchedule,  # noqa: F811
    freezer,
) -> None:
    """Events are in the time zone of Home Assistant, which the calendar describes once."""
    schedule.set(7, at(13, 18), at(13, 19), True)
    await _sync(hass, freezer)
    for start in (at(13, 12), at(14, 12)):
        _, written = calendar._find(start)
        assert written.walk("VEVENT")[0]["DTSTART"].params["TZID"] == "Europe/Amsterdam"
        assert [tz["TZID"] for tz in written.walk("VTIMEZONE")] == ["Europe/Amsterdam"]


@pytest.mark.parametrize("calendar", ["dav"], indirect=True)
async def test_caldav_events_in_utc_are_written_again(
    hass: HomeAssistant, calendar: Dav, config_entry: MockConfigEntry, freezer
) -> None:
    """Events made before 0.4.0, in UTC, get local times once."""
    calendar.move(at(13, 12), at(13, 12), at(13, 18))
    _, before = calendar._find(at(13, 12))
    assert "TZID" not in before.walk("VEVENT")[0]["DTSTART"].params
    mirror = config_entry.runtime_data.sync.mirror
    await mirror.async_save()
    del mirror._data["version"]
    await mirror._store.async_save(mirror._data)
    mirror._data = None
    await _sync(hass, freezer)
    _, after = calendar._find(at(13, 12))
    assert after.walk("VEVENT")[0]["DTSTART"].params["TZID"] == "Europe/Amsterdam"
    assert calendar.shown() == BLOCKS
    writes = calendar.writes
    await _sync(hass, freezer)
    assert calendar.writes == writes
