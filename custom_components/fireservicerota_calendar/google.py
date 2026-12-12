"""Google Calendar, read and written through its API."""

from __future__ import annotations

import datetime as dt
from typing import Any
from urllib.parse import quote
from uuid import uuid4

from homeassistant.util import dt as dt_util

from .account import AccountApi, AccountCalendar, AccountProvider
from .const import SOURCE_GOOGLE_ACCOUNT
from .sources import SourceEvent
from .twoway import (
    CalendarInfo,
    CalendarItem,
    Content,
    GoneError,
    is_all_day,
    local_times,
    make_content,
    user_events,
)

# Private properties on the events this integration makes. The id is the event's own id:
# a copy the user makes of such an event has another id, so it counts as the user's.
PROPERTY_ID = "fireservicerota_id"
PROPERTY_OWNER = "fireservicerota_owner"


def _parse_time(value: dict[str, str]) -> dt.date | dt.datetime:
    if "date" in value:
        return dt.date.fromisoformat(value["date"])
    return dt.datetime.fromisoformat(value["dateTime"])


def _parse(item: dict[str, Any]) -> CalendarItem:
    start, end = _parse_time(item["start"]), _parse_time(item["end"])
    private = item.get("extendedProperties", {}).get("private", {})
    own = private.get(PROPERTY_ID) == item["id"] and "recurrence" not in item
    return CalendarItem(
        id=item["id"],
        content=make_content(start, end, item.get("summary") or "", item.get("description")),
        start=start,
        end=end,
        owner=private.get(PROPERTY_OWNER) if own else None,
        etag=item.get("etag"),
    )


def _is_relevant(item: dict[str, Any]) -> bool:
    """Leave out birthdays, working locations and such, and declined invitations."""
    return (
        item.get("status") != "cancelled"
        and item.get("eventType", "default") == "default"
        and not any(
            attendee.get("self") and attendee.get("responseStatus") == "declined"
            for attendee in item.get("attendees", [])
        )
    )


def _body(content: Content) -> dict[str, Any]:
    """The event as the API wants it. A patch merges, so the other form of time is cleared."""
    body: dict[str, Any] = {
        "summary": content["summary"],
        "description": content["description"] or "",
    }
    zone = str(dt_util.get_default_time_zone())
    for key, value in zip(("start", "end"), local_times(content), strict=True):
        if is_all_day(value):
            body[key] = {"date": value.isoformat(), "dateTime": None, "timeZone": None}
        else:
            body[key] = {"dateTime": value.isoformat(), "timeZone": zone, "date": None}
    return body


async def _async_list_calendars(api: AccountApi) -> list[CalendarInfo]:
    items: list[dict[str, Any]] = []
    params = {"minAccessRole": "writer", "maxResults": "250"}
    while True:
        page = await api.async_request("GET", "users/me/calendarList", params=params)
        items.extend(page.get("items", []))
        if not (token := page.get("nextPageToken")):
            break
        params["pageToken"] = token
    items.sort(key=lambda item: not item.get("primary", False))
    return [
        CalendarInfo(item["id"], item.get("summaryOverride") or item.get("summary", ""))
        for item in items
    ]


class GoogleCalendar(AccountCalendar):
    """A Google calendar."""

    async def _async_call(self, method: str, path: str = "", **kwargs: Any) -> dict[str, Any]:
        calendar = quote(self.calendar_id, safe="")
        return await self._api.async_request(method, f"calendars/{calendar}/events{path}", **kwargs)

    async def async_list(self, start: dt.datetime, end: dt.datetime) -> list[CalendarItem]:
        """The events that overlap a period; a repeating event as its occurrences."""
        params = {
            "timeMin": start.isoformat(),
            "timeMax": end.isoformat(),
            "singleEvents": "true",
            "maxResults": "2500",
        }
        items: list[CalendarItem] = []
        while True:
            page = await self._async_call("GET", params=params)
            items.extend(_parse(item) for item in page.get("items", []) if _is_relevant(item))
            if not (token := page.get("nextPageToken")):
                return items
            params["pageToken"] = token

    async def async_get_events(self, start: dt.datetime, end: dt.datetime) -> list[SourceEvent]:
        """The user's own events that overlap a period."""
        return user_events(await self.async_list(start, end))

    async def async_get(self, event_id: str) -> CalendarItem | None:
        """One event, or None when it was deleted."""
        try:
            item = await self._async_call("GET", f"/{event_id}")
        except GoneError:
            return None
        return None if item.get("status") == "cancelled" else _parse(item)

    async def async_insert(self, content: Content) -> CalendarItem:
        """Add an event of ours: no reminder, and the user's time stays free."""
        event_id = uuid4().hex
        body = _body(content)
        for key in ("start", "end"):
            body[key] = {k: v for k, v in body[key].items() if v is not None}
        event = {
            **body,
            "id": event_id,
            "transparency": "transparent",
            "reminders": {"useDefault": False, "overrides": []},
            "extendedProperties": {"private": {PROPERTY_ID: event_id, PROPERTY_OWNER: self.owner}},
        }
        return _parse(await self._async_call("POST", json=event))

    async def async_patch(self, item: CalendarItem, content: Content) -> CalendarItem:
        """Change an event, unless the user changed it since it was read."""
        return _parse(
            await self._async_call(
                "PATCH", f"/{item.id}", json=_body(content), headers=_if_match(item)
            )
        )

    async def async_delete(self, item: CalendarItem) -> None:
        """Delete an event, unless the user changed it since it was read."""
        await self._async_call("DELETE", f"/{item.id}", headers=_if_match(item))


def _if_match(item: CalendarItem) -> dict[str, str]:
    return {"If-Match": item.etag} if item.etag else {}


SCOPES = (
    "https://www.googleapis.com/auth/calendar.events",
    "https://www.googleapis.com/auth/calendar.calendarlist.readonly",
)

GOOGLE = AccountProvider(
    key=SOURCE_GOOGLE_ACCOUNT,
    name="Google Calendar",
    authorize_url="https://accounts.google.com/o/oauth2/v2/auth",
    token_url="https://oauth2.googleapis.com/token",
    api_url="https://www.googleapis.com/calendar/v3",
    scopes=SCOPES,
    required_scopes=SCOPES,
    authorize_data={"access_type": "offline", "prompt": "consent"},
    async_list_calendars=_async_list_calendars,
    open=GoogleCalendar,
)
