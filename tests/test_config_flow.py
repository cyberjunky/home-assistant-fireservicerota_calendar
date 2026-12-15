"""Tests for the config and options flows."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from aiofireservicerota import (
    FireServiceRotaAuthenticationError,
    FireServiceRotaConnectionError,
)
from caldav.lib.error import AuthorizationError
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_PASSWORD, CONF_TOKEN, CONF_URL, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResult, FlowResultType, InvalidData
from pytest_homeassistant_custom_component.common import MockConfigEntry
from pytest_homeassistant_custom_component.test_util.aiohttp import AiohttpClientMocker

from custom_components.fireservicerota_calendar.const import (
    CONF_CALDAV_CALENDAR,
    CONF_CALDAV_PASSWORD,
    CONF_CALDAV_URL,
    CONF_CALDAV_USERNAME,
    CONF_DEFAULT_AVAILABILITY,
    CONF_ICS_URL,
    CONF_IGNORE_WARNINGS,
    CONF_LOOKAHEAD_DAYS,
    CONF_MEMBERSHIP,
    CONF_SOURCE_CALENDAR,
    CONF_SOURCE_TYPE,
    DOMAIN,
)

from .conftest import ICS, ICS_URL, TOKENS

USER_INPUT = {
    CONF_URL: "www.brandweerrooster.nl",
    CONF_USERNAME: " Brandweer@Example.com ",
    CONF_PASSWORD: "secret",
}

SETTINGS = {
    CONF_MEMBERSHIP: "7",
    CONF_LOOKAHEAD_DAYS: 60,
    CONF_DEFAULT_AVAILABILITY: "unavailable",
    CONF_IGNORE_WARNINGS: False,
}

DATA = {
    CONF_URL: "www.brandweerrooster.nl",
    CONF_USERNAME: "Brandweer@Example.com",
    CONF_TOKEN: TOKENS,
}


async def _sign_in(hass: HomeAssistant) -> FlowResult:
    """Sign in; the result is the menu that asks where the calendar is."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.MENU
    assert result["step_id"] == "source"
    assert result["menu_options"] == [
        "google_account",
        "outlook_account",
        "icloud",
        "caldav",
        "google",
        "outlook",
        "entity",
        "none",
    ]
    return result


async def _choose(hass: HomeAssistant, result: FlowResult, step: str) -> FlowResult:
    return await hass.config_entries.flow.async_configure(result["flow_id"], {"next_step_id": step})


async def _finish(hass: HomeAssistant, result: FlowResult, **extra: Any) -> dict[str, Any]:
    """Fill in the settings; the created entry."""
    assert result["step_id"] == "settings"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {**SETTINGS, **extra}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Brandweer@Example.com"
    # Tokens are stored, not the password
    assert result["data"] == DATA
    return result


@pytest.mark.parametrize("kind", ["google", "outlook"])
async def test_calendar_link(
    hass: HomeAssistant,
    mock_api: MagicMock,
    aioclient_mock: AiohttpClientMocker,
    kind: str,
) -> None:
    """Google and Outlook: the calendar link is checked and saved."""
    aioclient_mock.get(ICS_URL, text=ICS)
    result = await _choose(hass, await _sign_in(hass), kind)
    assert result["step_id"] == kind

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ICS_URL: ICS_URL.replace("https://", "webcal://")}
    )
    result = await _finish(hass, result)

    assert result["options"] == {CONF_SOURCE_TYPE: kind, CONF_ICS_URL: ICS_URL, **SETTINGS}
    assert result["result"].unique_id == "www.brandweerrooster.nl:brandweer@example.com"


@pytest.mark.parametrize(
    ("reply", "error"),
    [
        ({"status": 404}, "link_refused"),
        ({"status": 500}, "cannot_read"),
        ({"text": "<html>Not a calendar</html>"}, "cannot_read"),
    ],
)
async def test_calendar_link_errors(
    hass: HomeAssistant,
    mock_api: MagicMock,
    aioclient_mock: AiohttpClientMocker,
    reply: dict[str, Any],
    error: str,
) -> None:
    """A link that doesn't give a calendar shows an error."""
    aioclient_mock.get(ICS_URL, **reply)
    result = await _choose(hass, await _sign_in(hass), "google")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ICS_URL: ICS_URL}
    )
    assert result["errors"] == {CONF_ICS_URL: error}


async def test_icloud(hass: HomeAssistant, mock_api: MagicMock, mock_caldav: MagicMock) -> None:
    """iCloud: the account is checked, then a calendar is chosen."""
    result = await _choose(hass, await _sign_in(hass), "icloud")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_CALDAV_USERNAME: " me@icloud.com ", CONF_CALDAV_PASSWORD: "abcd-efgh-ijkl-mnop"},
    )
    mock_caldav.created.assert_called_with(
        url="https://caldav.icloud.com",
        username="me@icloud.com",
        password="abcd-efgh-ijkl-mnop",
        timeout=30,
    )
    assert result["step_id"] == "caldav_calendar"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CALDAV_CALENDAR: "https://caldav.icloud.com/1/calendars/bwr/"}
    )
    result = await _finish(hass, result, both_ways=False)

    assert result["options"] == {
        CONF_SOURCE_TYPE: "icloud",
        CONF_CALDAV_URL: "https://caldav.icloud.com",
        CONF_CALDAV_USERNAME: "me@icloud.com",
        CONF_CALDAV_PASSWORD: "abcd-efgh-ijkl-mnop",
        CONF_CALDAV_CALENDAR: "https://caldav.icloud.com/1/calendars/bwr/",
        **SETTINGS,
        "both_ways": False,
        "show_unavailable": True,
    }


async def test_other_caldav(
    hass: HomeAssistant, mock_api: MagicMock, mock_caldav: MagicMock
) -> None:
    """Another CalDAV service also asks for its address."""
    result = await _choose(hass, await _sign_in(hass), "caldav")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {
            CONF_CALDAV_URL: "https://cloud.example.com/remote.php/dav",
            CONF_CALDAV_USERNAME: "me",
            CONF_CALDAV_PASSWORD: "secret",
        },
    )
    assert result["step_id"] == "caldav_calendar"
    mock_caldav.created.assert_called_with(
        url="https://cloud.example.com/remote.php/dav",
        username="me",
        password="secret",
        timeout=30,
    )


async def test_icloud_password_refused(
    hass: HomeAssistant, mock_api: MagicMock, mock_caldav: MagicMock
) -> None:
    """A refused app-specific password shows an error."""
    mock_caldav.principal.side_effect = AuthorizationError("401")
    result = await _choose(hass, await _sign_in(hass), "icloud")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_CALDAV_USERNAME: "me@icloud.com", CONF_CALDAV_PASSWORD: "wrong"},
    )
    assert result["errors"] == {"base": "caldav_auth"}


async def test_entity(hass: HomeAssistant, mock_api: MagicMock) -> None:
    """A calendar already in Home Assistant can be the source."""
    hass.states.async_set("calendar.personal", "off", {"friendly_name": "Persoonlijk"})
    result = await _choose(hass, await _sign_in(hass), "entity")
    assert result["description_placeholders"] == {"calendars": "Persoonlijk"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SOURCE_CALENDAR: "calendar.personal"}
    )
    result = await _finish(hass, result)
    assert result["options"] == {
        CONF_SOURCE_TYPE: "entity",
        CONF_SOURCE_CALENDAR: "calendar.personal",
        **SETTINGS,
    }


async def test_no_sync(hass: HomeAssistant, mock_api: MagicMock) -> None:
    """Syncing can be skipped."""
    result = await _choose(hass, await _sign_in(hass), "none")
    result = await _finish(hass, result)
    assert result["options"] == {CONF_SOURCE_TYPE: "none", **SETTINGS}


async def test_stations_unreadable(hass: HomeAssistant, mock_api: MagicMock) -> None:
    """When the stations can't be read, setup finishes; the sync is set up later."""
    mock_api.get_memberships.side_effect = FireServiceRotaConnectionError("timed out")
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["options"] == {}


async def test_sign_in_errors_then_success(hass: HomeAssistant, mock_api: MagicMock) -> None:
    """Wrong credentials and connection failures show an error and allow a retry."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})

    mock_api.login.side_effect = FireServiceRotaAuthenticationError("wrong")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["errors"] == {"base": "invalid_auth"}

    mock_api.login.side_effect = FireServiceRotaConnectionError("timed out")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["errors"] == {"base": "cannot_connect"}

    mock_api.login.side_effect = None
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["step_id"] == "source"


async def test_already_configured(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """The same account can't be added twice."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Signing in again replaces the tokens."""
    result = await loaded_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"

    mock_api.login.side_effect = FireServiceRotaAuthenticationError("wrong")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "wrong"}
    )
    assert result["errors"] == {"base": "invalid_auth"}

    mock_api.login.side_effect = None
    mock_api.login.return_value = {**TOKENS, "access_token": "new"}
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "right"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert loaded_entry.data[CONF_TOKEN]["access_token"] == "new"


async def test_options_keep_calendar(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_api: MagicMock,
    aioclient_mock: AiohttpClientMocker,
) -> None:
    """Configure changes the settings and keeps the calendar."""
    aioclient_mock.get(ICS_URL, text=ICS)
    hass.config_entries.async_update_entry(
        config_entry,
        options={CONF_SOURCE_TYPE: "google", CONF_ICS_URL: ICS_URL, **SETTINGS},
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["step_id"] == "init"
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {**SETTINGS, CONF_LOOKAHEAD_DAYS: 30}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {
        CONF_SOURCE_TYPE: "google",
        CONF_ICS_URL: ICS_URL,
        **SETTINGS,
        CONF_LOOKAHEAD_DAYS: 30,
    }


async def test_reconfigure_own_calendar_refused(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """The integration's own calendar can't be the source."""
    result = await loaded_entry.start_reconfigure_flow(hass)
    result = await _choose(hass, result, "entity")
    with pytest.raises(InvalidData):
        await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_SOURCE_CALENDAR: "calendar.kazerne_noord_availability"}
        )


async def test_reconfigure_to_another_calendar(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """Reconfigure replaces the calendar and reloads."""
    hass.states.async_set("calendar.personal", "off")
    result = await _choose(hass, await loaded_entry.start_reconfigure_flow(hass), "entity")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_SOURCE_CALENDAR: "calendar.personal"}
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], SETTINGS)
    await hass.async_block_till_done()
    assert result["reason"] == "reconfigure_successful"
    assert loaded_entry.options[CONF_SOURCE_CALENDAR] == "calendar.personal"
    assert loaded_entry.runtime_data.sync.source.name == "calendar.personal"


GOOGLE = "https://calendar.google.com/calendar/ical/c_abc%40group.calendar.google.com"


@pytest.mark.parametrize(
    ("url", "reply", "error"),
    [
        # The public address of a calendar that isn't public
        (f"{GOOGLE}/public/basic.ics", {"status": 404}, "google_public_link"),
        # The secret address after a reset, or on a Workspace account that blocks it
        (f"{GOOGLE}/private-0123abcd/basic.ics", {"status": 404}, "google_link_refused"),
        # A web page instead of a calendar link: refused without downloading
        (
            "https://calendar.google.com/calendar/embed?src=c_abc%40group.calendar.google.com",
            None,
            "google_not_ical",
        ),
        ("https://calendar.google.com/calendar/r/settings", None, "google_not_ical"),
    ],
)
async def test_google_link_errors(
    hass: HomeAssistant,
    mock_api: MagicMock,
    aioclient_mock: AiohttpClientMocker,
    url: str,
    reply: dict[str, Any] | None,
    error: str,
) -> None:
    """Google links that give no calendar explain which link to use."""
    if reply is not None:
        aioclient_mock.get(url, **reply)
    result = await _choose(hass, await _sign_in(hass), "google")
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {CONF_ICS_URL: url})
    assert result["errors"] == {CONF_ICS_URL: error}
    if reply is None:
        assert aioclient_mock.call_count == 0


async def test_google_public_link_of_public_calendar(
    hass: HomeAssistant, mock_api: MagicMock, aioclient_mock: AiohttpClientMocker
) -> None:
    """The public address works when the calendar is public."""
    aioclient_mock.get(f"{GOOGLE}/public/basic.ics", text=ICS)
    result = await _choose(hass, await _sign_in(hass), "google")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ICS_URL: f"{GOOGLE}/public/basic.ics"}
    )
    assert result["step_id"] == "settings"


async def test_icloud_password_again(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, mock_caldav: MagicMock
) -> None:
    """A refused app-specific password can be replaced; the calendar is kept."""
    options = {
        CONF_SOURCE_TYPE: "icloud",
        CONF_CALDAV_USERNAME: "me@icloud.com",
        CONF_CALDAV_PASSWORD: "old",
        CONF_CALDAV_CALENDAR: "https://caldav.icloud.com/1/calendars/bwr/",
        **SETTINGS,
    }
    hass.config_entries.async_update_entry(loaded_entry, options=options)
    result = await loaded_entry.start_reauth_flow(hass, data={"reauth_calendar": "icloud"})
    assert result["step_id"] == "icloud"
    mock_caldav.calendar.return_value.search.return_value = []
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CALDAV_USERNAME: "me@icloud.com", CONF_CALDAV_PASSWORD: "new"}
    )
    assert result["reason"] == "reauth_successful"
    assert loaded_entry.options == {**options, CONF_CALDAV_PASSWORD: "new"}
