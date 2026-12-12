"""Calendars of an account the user signs in to with OAuth: Google and Microsoft.

Each service has an AccountProvider: how to sign in, how to list the calendars and how to
open one. The config flow and the sync use only that.
"""

from __future__ import annotations

import asyncio
import logging
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import OAuth2TokenRequestReauthError
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.config_entry_oauth2_flow import LocalOAuth2Implementation

from .const import (
    CHECK_INTERVAL_ACCOUNT,
    CONF_CLIENT_ID,
    CONF_CLIENT_SECRET,
    CONF_OAUTH_TOKEN,
    DOMAIN,
)
from .sources import SourceAuthError, SourceError
from .twoway import CalendarInfo, GoneError, TwoWayCalendar

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

_LOGGER = logging.getLogger(__name__)

TIMEOUT = aiohttp.ClientTimeout(total=30)


class ApiDisabledError(SourceError):
    """The calendar API is not enabled for the app the user made."""


class AccountAuth(LocalOAuth2Implementation):
    """Sign in with the OAuth client the user made."""

    def __init__(self, hass: HomeAssistant, provider: AccountProvider, client: dict) -> None:
        """Use an OAuth client."""
        super().__init__(
            hass,
            DOMAIN,
            client[CONF_CLIENT_ID],
            client[CONF_CLIENT_SECRET],
            provider.authorize_url,
            provider.token_url,
        )
        self._provider = provider

    @property
    def extra_authorize_data(self) -> dict:
        """Ask for access to calendars, and for a refresh token."""
        return {"scope": " ".join(self._provider.scopes), **self._provider.authorize_data}


@dataclass(frozen=True, slots=True)
class AccountProvider:
    """A service with calendars to sign in to."""

    # The source type, and the key of the sign-in in the entry's data
    key: str
    name: str
    authorize_url: str
    token_url: str
    api_url: str
    scopes: tuple[str, ...]
    # What the token must allow; the user can untick permissions
    required_scopes: tuple[str, ...]
    authorize_data: dict[str, str]
    async_list_calendars: Callable[[AccountApi], Any]
    open: Callable[[AccountApi, str, str], AccountCalendar]


class AccountApi:
    """Requests to the API of a service, with an access token that is kept fresh."""

    def __init__(
        self,
        hass: HomeAssistant,
        provider: AccountProvider,
        sign_in: dict[str, Any],
        entry: ConfigEntry | None = None,
    ) -> None:
        """Use a sign-in; a refreshed token is saved in the entry."""
        self.hass = hass
        self.provider = provider
        self._sign_in = sign_in
        self._entry = entry
        self._auth = AccountAuth(hass, provider, sign_in)
        self._lock = asyncio.Lock()

    async def _async_access_token(self) -> str:
        async with self._lock:
            token: dict[str, Any] = self._sign_in[CONF_OAUTH_TOKEN]
            if token["expires_at"] < time.time() + 60:
                try:
                    token = await self._auth.async_refresh_token(token)
                except OAuth2TokenRequestReauthError as err:
                    raise SourceAuthError(f"{self.provider.name} refused the sign-in") from err
                except (aiohttp.ClientError, TimeoutError) as err:
                    raise SourceError(f"Could not reach {self.provider.name} to sign in") from err
                self._sign_in = {**self._sign_in, CONF_OAUTH_TOKEN: token}
                # While the entry is being removed there is nothing to save to
                if self._entry and self.hass.config_entries.async_get_entry(self._entry.entry_id):
                    self.hass.config_entries.async_update_entry(
                        self._entry,
                        data={**self._entry.data, self.provider.key: self._sign_in},
                    )
            access_token: str = token["access_token"]
            return access_token

    async def async_request(
        self, method: str, path: str, *, headers: dict[str, str] | None = None, **kwargs: Any
    ) -> dict[str, Any]:
        """Call the API; path may be a full address, for a next page."""
        name = self.provider.name
        base = self.provider.api_url
        url = path if path.startswith(f"{base}/") else f"{base}/{path}"
        token = await self._async_access_token()
        session = async_get_clientsession(self.hass)
        try:
            async with session.request(
                method,
                url,
                headers={"Authorization": f"Bearer {token}", **(headers or {})},
                timeout=TIMEOUT,
                **kwargs,
            ) as response:
                if response.status == 204:
                    return {}
                text = await response.text()
                if response.status < 400:
                    result: dict[str, Any] = await response.json()
                    return result
        except (TimeoutError, aiohttp.ClientError, ValueError) as err:
            raise SourceError(f"Could not reach {name}: {type(err).__name__}") from err
        _LOGGER.debug("%s refused a %s: %s %s", name, method, response.status, text)
        if response.status == 401 or "insufficientPermissions" in text:
            raise SourceAuthError(f"{name} refused the sign-in")
        if "accessNotConfigured" in text or "SERVICE_DISABLED" in text:
            raise ApiDisabledError(f"The {name} API is not enabled")
        if response.status in (404, 409, 410, 412):
            raise GoneError(f"{name} no longer has this: {response.status}")
        raise SourceError(f"{name} gave an error: {response.status}")


class AccountCalendar(TwoWayCalendar, ABC):
    """A calendar of an account."""

    check_interval = CHECK_INTERVAL_ACCOUNT

    def __init__(self, api: AccountApi, calendar_id: str, owner: str) -> None:
        """Open a calendar; owner is the config entry that makes events in it."""
        self.name = api.provider.name
        self.calendar_id = calendar_id
        self.owner = owner
        self._api = api

    @abstractmethod
    async def async_list(self, start: Any, end: Any) -> Any:
        """The events that overlap a period."""


async def async_list_calendars(
    hass: HomeAssistant, provider: AccountProvider, sign_in: dict[str, Any]
) -> list[CalendarInfo]:
    """The calendars the user can write to, the main one first."""
    calendars: list[CalendarInfo] = await provider.async_list_calendars(
        AccountApi(hass, provider, sign_in)
    )
    return calendars
