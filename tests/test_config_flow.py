"""Tests for the config and options flows."""

from __future__ import annotations

from unittest.mock import MagicMock

from aiofireservicerota import (
    FireServiceRotaAuthenticationError,
    FireServiceRotaConnectionError,
)
from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_PASSWORD, CONF_TOKEN, CONF_URL, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.fireservicerota_calendar.const import (
    CONF_DEFAULT_AVAILABILITY,
    CONF_IGNORE_WARNINGS,
    CONF_LOOKAHEAD_DAYS,
    CONF_MEMBERSHIP,
    CONF_SOURCE_CALENDAR,
    DOMAIN,
)

from .conftest import TOKENS

USER_INPUT = {
    CONF_URL: "www.brandweerrooster.nl",
    CONF_USERNAME: " Brandweer@Example.com ",
    CONF_PASSWORD: "secret",
}


async def test_user_flow(hass: HomeAssistant, mock_api: MagicMock) -> None:
    """Signing in stores the tokens, not the password."""
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": SOURCE_USER})
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.flow.async_configure(result["flow_id"], USER_INPUT)

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Brandweer@Example.com"
    assert result["data"] == {
        CONF_URL: "www.brandweerrooster.nl",
        CONF_USERNAME: "Brandweer@Example.com",
        CONF_TOKEN: TOKENS,
    }
    assert result["result"].unique_id == "www.brandweerrooster.nl:brandweer@example.com"


async def test_user_flow_errors_then_success(hass: HomeAssistant, mock_api: MagicMock) -> None:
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
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_user_flow_already_configured(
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


async def test_options(
    hass: HomeAssistant, loaded_entry: MockConfigEntry, mock_api: MagicMock
) -> None:
    """The sync settings are saved; the integration's own calendar is refused."""
    result = await hass.config_entries.options.async_init(loaded_entry.entry_id)
    assert result["type"] is FlowResultType.FORM

    options = {
        CONF_SOURCE_CALENDAR: "calendar.kazerne_noord_availability",
        CONF_MEMBERSHIP: "7",
        CONF_LOOKAHEAD_DAYS: 30,
        CONF_DEFAULT_AVAILABILITY: "unavailable",
        CONF_IGNORE_WARNINGS: False,
    }
    result = await hass.config_entries.options.async_configure(result["flow_id"], options)
    assert result["errors"] == {CONF_SOURCE_CALENDAR: "own_calendar"}

    options[CONF_SOURCE_CALENDAR] = "calendar.personal"
    result = await hass.config_entries.options.async_configure(result["flow_id"], options)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert loaded_entry.options == options
