"""Tests for the availability calendar."""

from __future__ import annotations

from unittest.mock import MagicMock, call

import pytest
from aiofireservicerota import (
    FireServiceRotaAuthenticationError,
    FireServiceRotaConnectionError,
    FireServiceRotaScheduleWarningError,
    IntervalKind,
    ScheduleInterval,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_TOKEN, STATE_ON
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.typing import (
    ClientSessionGenerator,
    WebSocketGenerator,
)

from .conftest import at

ENTITY_ID = "calendar.kazerne_noord_availability"
EXCEPTION_UID = "exception/2026-12-12T14:00:00+01:00/2026-12-12T18:00:00+01:00"
RECURRING_UID = "recurring/2026-12-12T00:00:00+01:00/2026-12-12T14:00:00+01:00"
STANDBY_UID = "standby_duty/2026-12-13T08:00:00+01:00/2026-12-13T17:00:00+01:00"


async def _events(hass: HomeAssistant, start: str, end: str) -> list[dict]:
    response = await hass.services.async_call(
        "calendar",
        "get_events",
        {"entity_id": ENTITY_ID, "start_date_time": start, "end_date_time": end},
        blocking=True,
        return_response=True,
    )
    return response[ENTITY_ID]["events"]


async def test_state_is_current_event(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    """The calendar is on while an event is going on, here: available."""
    state = hass.states.get(ENTITY_ID)
    assert state is not None
    assert state.state == STATE_ON
    assert state.attributes["message"] == "Available"
    assert state.attributes["friendly_name"] == "Kazerne Noord Availability"


async def test_events(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    """Unscheduled time is left out; the code is added to the title."""
    events = await _events(hass, "2026-12-12T00:00:00+01:00", "2026-12-14T00:00:00+01:00")
    assert [(e["summary"], e["start"], e["end"]) for e in events] == [
        ("Available", "2026-12-12T00:00:00+01:00", "2026-12-12T14:00:00+01:00"),
        ("Unavailable: Vakantie", "2026-12-12T14:00:00+01:00", "2026-12-12T18:00:00+01:00"),
        ("Standby duty", "2026-12-13T08:00:00+01:00", "2026-12-13T17:00:00+01:00"),
    ]
    assert events[1]["description"] == "Werk"


async def test_events_in_dutch(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    """The titles follow the language of Home Assistant."""
    hass.config.language = "nl"
    events = await _events(hass, "2026-12-12T00:00:00+01:00", "2026-12-14T00:00:00+01:00")
    assert [e["summary"] for e in events] == [
        "Beschikbaar",
        "Niet beschikbaar: Vakantie",
        "Kazernedienst",
    ]


async def test_create_event(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """An event makes the user unavailable, as its title says."""
    await hass.services.async_call(
        "calendar",
        "create_event",
        {
            "entity_id": ENTITY_ID,
            "summary": "Niet beschikbaar",
            "description": "Verjaardag",
            "start_date_time": "2026-12-14 18:00:00",
            "end_date_time": "2026-12-14 23:00:00",
        },
        blocking=True,
    )
    mock_api.set_availability.assert_called_once_with(
        7,
        at(14, 18),
        at(14, 23),
        False,
        comments="Verjaardag",
        availability_code_id=None,
        ignore_schedule_warnings=False,
    )


async def test_create_all_day_event_with_code(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """An all-day event covers whole local days; a code name sets the code."""
    await hass.services.async_call(
        "calendar",
        "create_event",
        {
            "entity_id": ENTITY_ID,
            "summary": "Vakantie",
            "start_date": "2026-12-20",
            "end_date": "2026-12-27",
        },
        blocking=True,
    )
    mock_api.set_availability.assert_called_once_with(
        7,
        at(20),
        at(27),
        False,
        comments=None,
        availability_code_id=5,
        ignore_schedule_warnings=False,
    )


async def test_create_refused(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """A change that leaves the station short is refused with a clear error."""
    mock_api.set_availability.side_effect = FireServiceRotaScheduleWarningError("Understaffed")
    with pytest.raises(HomeAssistantError, match="short of people"):
        await hass.services.async_call(
            "calendar",
            "create_event",
            {
                "entity_id": ENTITY_ID,
                "summary": "Niet beschikbaar",
                "start_date_time": "2026-12-14 18:00:00",
                "end_date_time": "2026-12-14 23:00:00",
            },
            blocking=True,
        )


async def test_create_recurring_refused(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    mock_api: MagicMock,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Repeating events are refused."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "calendar/event/create",
            "entity_id": ENTITY_ID,
            "event": {
                "summary": "Niet beschikbaar",
                "dtstart": "2026-12-14T18:00:00+01:00",
                "dtend": "2026-12-14T23:00:00+01:00",
                "rrule": "FREQ=WEEKLY",
            },
        }
    )
    result = await client.receive_json()
    assert not result["success"]
    mock_api.set_availability.assert_not_called()


async def test_delete_exception(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    mock_api: MagicMock,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Deleting a change clears it; the recurring schedule applies again."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "calendar/event/delete", "entity_id": ENTITY_ID, "uid": EXCEPTION_UID}
    )
    result = await client.receive_json()
    assert result["success"]
    mock_api.clear_availability.assert_called_once_with(
        7, at(12, 14), at(12, 18), ignore_schedule_warnings=False
    )


async def test_delete_other_event_refused(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    mock_api: MagicMock,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Only exceptions have a uid that can be deleted."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {"type": "calendar/event/delete", "entity_id": ENTITY_ID, "uid": "standby"}
    )
    result = await client.receive_json()
    assert not result["success"]
    mock_api.clear_availability.assert_not_called()


async def test_update_event(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    mock_api: MagicMock,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Moving a change clears the old period and sets the new one."""
    client = await hass_ws_client(hass)
    await client.send_json_auto_id(
        {
            "type": "calendar/event/update",
            "entity_id": ENTITY_ID,
            "uid": EXCEPTION_UID,
            "event": {
                "summary": "Niet beschikbaar",
                "dtstart": "2026-12-12T15:00:00+01:00",
                "dtend": "2026-12-12T19:00:00+01:00",
            },
        }
    )
    result = await client.receive_json()
    assert result["success"]
    mock_api.clear_availability.assert_called_once_with(
        7, at(12, 14), at(12, 18), ignore_schedule_warnings=False
    )
    mock_api.set_availability.assert_called_once_with(
        7,
        at(12, 15),
        at(12, 19),
        False,
        comments=None,
        availability_code_id=None,
        ignore_schedule_warnings=False,
    )


async def test_refreshed_tokens_are_saved(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Tokens the library refreshed are saved in the config entry."""
    on_tokens = mock_api.created.call_args.kwargs["on_tokens"]
    on_tokens({"access_token": "access-2", "refresh_token": "refresh-2"})

    assert loaded_entry.data[CONF_TOKEN]["access_token"] == "access-2"


async def test_refused_sign_in_starts_reauth(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """When the tokens stop working, the user is asked to sign in again."""
    mock_api.get_schedule.side_effect = FireServiceRotaAuthenticationError("revoked")

    with pytest.raises(HomeAssistantError, match="sign in again"):
        await _events(hass, "2026-12-12T00:00:00+01:00", "2026-12-13T00:00:00+01:00")
    await hass.async_block_till_done()

    flows = hass.config_entries.flow.async_progress_by_handler("fireservicerota_calendar")
    assert [flow["context"]["source"] for flow in flows] == ["reauth"]


async def test_setup_auth_failure_starts_reauth(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Setup fails with a request to sign in again."""
    mock_api.get_memberships.side_effect = FireServiceRotaAuthenticationError("revoked")
    await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler("fireservicerota_calendar")
    assert [flow["context"]["source"] for flow in flows] == ["reauth"]


async def test_setup_retries_when_unreachable(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Setup is retried later when FireServiceRota can't be reached."""
    mock_api.get_memberships.side_effect = FireServiceRotaConnectionError("timed out")
    await hass.config_entries.async_setup(config_entry.entry_id)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_unload(hass: HomeAssistant, loaded_entry: MockConfigEntry) -> None:
    """The entry unloads."""
    assert await hass.config_entries.async_unload(loaded_entry.entry_id)
    assert loaded_entry.state is ConfigEntryState.NOT_LOADED


async def test_every_event_has_a_uid(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, hass_client: ClientSessionGenerator
) -> None:
    """Every event in the calendar view can be edited, so every event has a uid."""
    client = await hass_client()
    response = await client.get(
        f"/api/calendars/{ENTITY_ID}",
        params={"start": "2026-12-12T00:00:00+01:00", "end": "2026-12-14T00:00:00+01:00"},
    )
    events = await response.json()
    assert [e["uid"] for e in events] == [RECURRING_UID, EXCEPTION_UID, STANDBY_UID]


async def _ws(hass: HomeAssistant, hass_ws_client: WebSocketGenerator, message: dict) -> dict:
    client = await hass_ws_client(hass)
    await client.send_json_auto_id({"entity_id": ENTITY_ID, **message})
    return await client.receive_json()


async def test_edit_recurring_event_adds_a_change(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    mock_api: MagicMock,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Editing the recurring schedule makes a change for the new period, nothing is cleared."""
    result = await _ws(
        hass,
        hass_ws_client,
        {
            "type": "calendar/event/update",
            "uid": RECURRING_UID,
            "event": {
                "summary": "Not Available",
                "dtstart": "2026-12-12T12:00:00+01:00",
                "dtend": "2026-12-12T14:00:00+01:00",
            },
        },
    )
    assert result["success"]
    mock_api.clear_availability.assert_not_called()
    mock_api.set_availability.assert_called_once_with(
        7,
        at(12, 12),
        at(12, 14),
        False,
        comments=None,
        availability_code_id=None,
        ignore_schedule_warnings=False,
    )


def _unavailable(start, end):
    return call(
        7,
        start,
        end,
        False,
        comments=None,
        availability_code_id=None,
        ignore_schedule_warnings=False,
    )


async def test_delete_recurring_event_makes_unavailable(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    mock_api: MagicMock,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Deleting a recurring block makes the user unavailable for what is left of it."""
    result = await _ws(
        hass, hass_ws_client, {"type": "calendar/event/delete", "uid": RECURRING_UID}
    )
    assert result["success"]
    # It is 10:00: the part of the block before that is over
    assert mock_api.set_availability.call_args_list == [_unavailable(at(12, 10), at(12, 14))]
    mock_api.clear_availability.assert_not_called()


async def test_shorten_recurring_event(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    mock_api: MagicMock,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Shortening a recurring block makes the user unavailable for the dropped parts."""
    result = await _ws(
        hass,
        hass_ws_client,
        {
            "type": "calendar/event/update",
            "uid": "recurring/2026-12-14T12:00:00+01:00/2026-12-14T18:00:00+01:00",
            "event": {
                "summary": "Beschikbaar",
                "dtstart": "2026-12-14T14:00:00+01:00",
                "dtend": "2026-12-14T16:00:00+01:00",
            },
        },
    )
    assert result["success"]
    sent = mock_api.set_availability.call_args_list
    assert sent[0].args == (7, at(14, 14), at(14, 16), True)
    assert sent[1:] == [
        _unavailable(at(14, 12), at(14, 14)),
        _unavailable(at(14, 16), at(14, 18)),
    ]


async def test_delete_long_recurring_block_refused(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    mock_api: MagicMock,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """Always being available is one long event: deleting it must not wipe weeks."""
    result = await _ws(
        hass,
        hass_ws_client,
        {
            "type": "calendar/event/delete",
            "uid": "recurring/2026-12-14T00:00:00+01:00/2026-12-28T00:00:00+01:00",
        },
    )
    assert not result["success"]
    assert "longer than a day" in result["error"]["message"]
    mock_api.set_availability.assert_not_called()


@pytest.mark.parametrize("message_type", ["calendar/event/delete", "calendar/event/update"])
async def test_standby_duty_explains(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    mock_api: MagicMock,
    hass_ws_client: WebSocketGenerator,
    message_type: str,
) -> None:
    """Standby duty can't be changed here."""
    message: dict = {"type": message_type, "uid": STANDBY_UID}
    if message_type == "calendar/event/update":
        message["event"] = {
            "summary": "Niet beschikbaar",
            "dtstart": "2026-12-13T08:00:00+01:00",
            "dtend": "2026-12-13T17:00:00+01:00",
        }
    result = await _ws(hass, hass_ws_client, message)
    assert not result["success"]
    assert "duty exchange" in result["error"]["message"]
    mock_api.set_availability.assert_not_called()
    mock_api.clear_availability.assert_not_called()


async def test_delete_with_old_uid(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    mock_api: MagicMock,
    hass_ws_client: WebSocketGenerator,
) -> None:
    """A uid from before 0.2.2, without the kind, is a change of your own."""
    result = await _ws(
        hass,
        hass_ws_client,
        {
            "type": "calendar/event/delete",
            "uid": "2026-12-12T14:00:00+01:00/2026-12-12T18:00:00+01:00",
        },
    )
    assert result["success"]
    mock_api.clear_availability.assert_called_once_with(
        7, at(12, 14), at(12, 18), ignore_schedule_warnings=False
    )


async def test_extended_recurring_block_is_one_event(
    hass: HomeAssistant,
    loaded_entry: MockConfigEntry,
    mock_api: MagicMock,
    hass_ws_client: WebSocketGenerator,
    hass_client: ClientSessionGenerator,
) -> None:
    """A change that extends the recurring schedule is shown and deleted with it."""
    mock_api.get_schedule.side_effect = None
    mock_api.get_schedule.return_value = [
        ScheduleInterval(at(14, 12), at(14, 18), True, IntervalKind.RECURRING),
        ScheduleInterval(at(14, 18), at(14, 19), True, IntervalKind.EXCEPTION),
        # Not the same availability, and standby duty: events of their own
        ScheduleInterval(at(14, 19), at(14, 20), False, IntervalKind.EXCEPTION),
        ScheduleInterval(at(14, 20), at(14, 22), True, IntervalKind.STANDBY_DUTY),
        ScheduleInterval(at(14, 22), at(14, 23), True, IntervalKind.RECURRING),
    ]
    client = await hass_client()
    response = await client.get(
        f"/api/calendars/{ENTITY_ID}",
        params={"start": "2026-12-14T00:00:00+01:00", "end": "2026-12-15T00:00:00+01:00"},
    )
    events = await response.json()
    assert [
        (e["summary"], e["start"]["dateTime"][11:16], e["end"]["dateTime"][11:16]) for e in events
    ] == [
        ("Available", "12:00", "19:00"),
        ("Unavailable", "19:00", "20:00"),
        ("Standby duty", "20:00", "22:00"),
        ("Available", "22:00", "23:00"),
    ]

    result = await _ws(
        hass, hass_ws_client, {"type": "calendar/event/delete", "uid": events[0]["uid"]}
    )
    assert result["success"]
    assert mock_api.set_availability.call_args_list == [_unavailable(at(14, 12), at(14, 19))]
