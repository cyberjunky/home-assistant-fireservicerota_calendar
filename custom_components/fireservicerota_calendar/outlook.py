"""Outlook calendars (Outlook.com, Microsoft 365), read and written through Microsoft Graph."""

from __future__ import annotations

import datetime as dt
from typing import Any
from urllib.parse import quote
from uuid import uuid4

from homeassistant.util import dt as dt_util

from .account import AccountApi, AccountCalendar, AccountProvider
from .const import SOURCE_OUTLOOK_ACCOUNT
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

# An extended property on the events this integration makes: the config entry and a unique
# code. Outlook users don't see it. The GUID is this integration's own.
PROPERTY = "String {6f1c7c1e-3a52-4f0b-9d0e-7b1f4f2a9c35} Name fireservicerota"
EXPAND = f"singleValueExtendedProperties($filter=id eq '{PROPERTY}')"

# Times in UTC, the description as plain text, and ids that stay the same
PREFER = 'outlook.timezone="UTC", outlook.body-content-type="text", IdType="ImmutableId"'


def _parse_time(value: dict[str, str], all_day: bool) -> dt.date | dt.datetime:
    time = dt.datetime.fromisoformat(value["dateTime"]).replace(tzinfo=None)
    if all_day:
        # Midnight in the zone of the event, which in UTC can be in the day before
        return (time + dt.timedelta(hours=12)).date()
    return time.replace(tzinfo=dt.UTC)


def _parse(event: dict[str, Any]) -> CalendarItem:
    all_day = event.get("isAllDay", False)
    start, end = _parse_time(event["start"], all_day), _parse_time(event["end"], all_day)
    owner = tag = None
    if event.get("type", "singleInstance") == "singleInstance":
        for prop in event.get("singleValueExtendedProperties") or []:
            if prop["id"].casefold() == PROPERTY.casefold():
                tag = prop["value"]
                owner = tag.partition(":")[0]
    return CalendarItem(
        id=event["id"],
        content=make_content(
            start, end, event.get("subject") or "", (event.get("body") or {}).get("content")
        ),
        start=start,
        end=end,
        owner=owner,
        tag=tag,
    )


def _is_relevant(event: dict[str, Any]) -> bool:
    """Leave out cancelled events and declined invitations."""
    response = (event.get("responseStatus") or {}).get("response")
    return not event.get("isCancelled") and response != "declined"


def _body(content: Content) -> dict[str, Any]:
    start, end = local_times(content)
    all_day = is_all_day(start)
    body: dict[str, Any] = {
        "subject": content["summary"],
        "body": {"contentType": "text", "content": content["description"] or ""},
        "isAllDay": all_day,
    }
    for key, value in (("start", start), ("end", end)):
        if isinstance(value, dt.datetime):
            utc = dt_util.as_utc(value).replace(tzinfo=None)
            body[key] = {"dateTime": utc.isoformat(), "timeZone": "UTC"}
        else:
            body[key] = {
                "dateTime": f"{value.isoformat()}T00:00:00",
                "timeZone": str(dt_util.get_default_time_zone()),
            }
    return body


async def _async_pages(
    api: AccountApi, path: str, params: dict[str, str], headers: dict[str, str] | None = None
) -> list[dict[str, Any]]:
    page = await api.async_request("GET", path, params=params, headers=headers)
    items: list[dict[str, Any]] = list(page["value"])
    while link := page.get("@odata.nextLink"):
        page = await api.async_request("GET", link, headers=headers)
        items.extend(page["value"])
    return items


async def _async_list_calendars(api: AccountApi) -> list[CalendarInfo]:
    calendars = [
        calendar
        for calendar in await _async_pages(api, "me/calendars", {"$top": "100"})
        if calendar.get("canEdit", True)
    ]
    calendars.sort(key=lambda calendar: not calendar.get("isDefaultCalendar", False))
    return [CalendarInfo(calendar["id"], calendar.get("name", "")) for calendar in calendars]


class OutlookCalendar(AccountCalendar):
    """An Outlook calendar."""

    @property
    def _path(self) -> str:
        return f"me/calendars/{quote(self.calendar_id, safe='')}"

    async def _async_call(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        return await self._api.async_request(
            method, f"{self._path}/{path}", headers={"Prefer": PREFER}, **kwargs
        )

    async def async_list(self, start: dt.datetime, end: dt.datetime) -> list[CalendarItem]:
        """The events that overlap a period; a repeating event as its occurrences."""
        params = {
            "startDateTime": dt_util.as_utc(start).replace(tzinfo=None).isoformat(),
            "endDateTime": dt_util.as_utc(end).replace(tzinfo=None).isoformat(),
            "$top": "250",
            "$expand": EXPAND,
        }
        events = await _async_pages(
            self._api, f"{self._path}/calendarView", params, {"Prefer": PREFER}
        )
        return [_parse(event) for event in events if _is_relevant(event)]

    async def async_get_events(self, start: dt.datetime, end: dt.datetime) -> list[SourceEvent]:
        """The user's own events that overlap a period."""
        return user_events(await self.async_list(start, end))

    async def async_get(self, event_id: str) -> CalendarItem | None:
        """One event, or None when it was deleted."""
        try:
            event = await self._async_call(
                "GET", f"events/{quote(event_id, safe='')}", params={"$expand": EXPAND}
            )
        except GoneError:
            return None
        return _parse(event)

    async def async_insert(self, content: Content) -> CalendarItem:
        """Add an event of ours: no reminder, and the user's time stays free."""
        tag = f"{self.owner}:{uuid4().hex}"
        event = await self._async_call(
            "POST",
            "events",
            json={
                **_body(content),
                "showAs": "free",
                "isReminderOn": False,
                "singleValueExtendedProperties": [{"id": PROPERTY, "value": tag}],
            },
        )
        return _parse(event)

    async def _async_check_unchanged(self, item: CalendarItem) -> None:
        """Read the event again: Graph documents no conditional change for events."""
        current = await self.async_get(item.id)
        if current is None or current.content != item.content or current.owner != item.owner:
            raise GoneError("Changed by the user")

    async def async_patch(self, item: CalendarItem, content: Content) -> CalendarItem:
        """Change an event, unless the user changed it since it was read."""
        await self._async_check_unchanged(item)
        return _parse(
            await self._async_call(
                "PATCH", f"events/{quote(item.id, safe='')}", json=_body(content)
            )
        )

    async def async_delete(self, item: CalendarItem) -> None:
        """Delete an event, unless the user changed it since it was read."""
        await self._async_check_unchanged(item)
        await self._async_call("DELETE", f"events/{quote(item.id, safe='')}")


OUTLOOK = AccountProvider(
    key=SOURCE_OUTLOOK_ACCOUNT,
    name="Outlook",
    authorize_url="https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
    token_url="https://login.microsoftonline.com/common/oauth2/v2.0/token",
    api_url="https://graph.microsoft.com/v1.0",
    scopes=("offline_access", "Calendars.ReadWrite"),
    required_scopes=("Calendars.ReadWrite",),
    authorize_data={"prompt": "select_account"},
    async_list_calendars=_async_list_calendars,
    open=OutlookCalendar,
)
