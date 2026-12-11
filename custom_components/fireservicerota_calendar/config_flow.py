"""Config flow for FireServiceRota Calendar."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

import probatio as vol
from aiofireservicerota import (
    FireServiceRota,
    FireServiceRotaAuthenticationError,
    FireServiceRotaError,
)
from homeassistant.components.calendar import DOMAIN as CALENDAR_DOMAIN
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigEntryState,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_PASSWORD, CONF_TOKEN, CONF_URL, CONF_USERNAME
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    EntitySelector,
    EntitySelectorConfig,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectOptionDict,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from . import Station, async_get_stations
from .const import (
    AVAILABLE,
    CONF_DEFAULT_AVAILABILITY,
    CONF_IGNORE_WARNINGS,
    CONF_LOOKAHEAD_DAYS,
    CONF_MEMBERSHIP,
    CONF_SOURCE_CALENDAR,
    DEFAULT_DEFAULT_AVAILABILITY,
    DEFAULT_IGNORE_WARNINGS,
    DEFAULT_LOOKAHEAD_DAYS,
    DEFAULT_URL,
    DOMAIN,
    UNAVAILABLE,
    URL_LIST,
)

PASSWORD_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))


def _own_calendars(hass: HomeAssistant) -> set[str]:
    """The calendars of this integration: they can't be a source."""
    return {
        entry.entity_id
        for entry in er.async_get(hass).entities.values()
        if entry.platform == DOMAIN and entry.domain == CALENDAR_DOMAIN
    }


def _sync_placeholders(hass: HomeAssistant) -> dict[str, str]:
    """The calendars Home Assistant has now, to choose from."""
    own = _own_calendars(hass)
    names = sorted(
        state.name for state in hass.states.async_all(CALENDAR_DOMAIN) if state.entity_id not in own
    )
    return {
        "calendars": ", ".join(names) if names else "-",
        "icloud_url": "https://caldav.icloud.com",
    }


def _sync_schema(hass: HomeAssistant, stations: list[Station]) -> vol.Schema:
    """Which calendar to sync from, and how its events become availability."""
    return vol.Schema(
        {
            vol.Optional(CONF_SOURCE_CALENDAR): EntitySelector(
                EntitySelectorConfig(
                    domain=CALENDAR_DOMAIN, exclude_entities=sorted(_own_calendars(hass))
                )
            ),
            vol.Required(
                CONF_MEMBERSHIP, default=str(stations[0].membership_id) if stations else ""
            ): SelectSelector(
                SelectSelectorConfig(
                    options=[
                        SelectOptionDict(value=str(s.membership_id), label=s.name) for s in stations
                    ],
                    mode=SelectSelectorMode.DROPDOWN,
                )
            ),
            vol.Required(CONF_LOOKAHEAD_DAYS, default=DEFAULT_LOOKAHEAD_DAYS): NumberSelector(
                NumberSelectorConfig(
                    min=1,
                    max=365,
                    step=1,
                    mode=NumberSelectorMode.BOX,
                    unit_of_measurement="days",
                )
            ),
            vol.Required(
                CONF_DEFAULT_AVAILABILITY, default=DEFAULT_DEFAULT_AVAILABILITY
            ): SelectSelector(
                SelectSelectorConfig(
                    options=[UNAVAILABLE, AVAILABLE],
                    translation_key=CONF_DEFAULT_AVAILABILITY,
                    mode=SelectSelectorMode.LIST,
                )
            ),
            vol.Required(CONF_IGNORE_WARNINGS, default=DEFAULT_IGNORE_WARNINGS): BooleanSelector(),
        }
    )


class FireServiceRotaCalendarConfigFlow(ConfigFlow, domain=DOMAIN):
    """Sign in to FireServiceRota or BrandweerRooster."""

    VERSION = 1

    def __init__(self) -> None:
        """Start a flow."""
        self._data: dict[str, Any] = {}
        self._stations: list[Station] = []

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> FireServiceRotaCalendarOptionsFlow:
        """The sync settings."""
        return FireServiceRotaCalendarOptionsFlow()

    async def _async_tokens(
        self, url: str, username: str, password: str
    ) -> tuple[dict, str | None]:
        """Exchange the credentials for tokens; the tokens and an error key."""
        api = FireServiceRota(async_get_clientsession(self.hass), url)
        try:
            tokens = await api.login(username, password)
        except FireServiceRotaAuthenticationError:
            return {}, "invalid_auth"
        except FireServiceRotaError:
            return {}, "cannot_connect"
        return tokens, None

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask for the service and the credentials."""
        errors: dict[str, str] = {}
        if user_input is not None:
            username = user_input[CONF_USERNAME].strip()
            await self.async_set_unique_id(f"{user_input[CONF_URL]}:{username.casefold()}")
            self._abort_if_unique_id_configured()
            tokens, error = await self._async_tokens(
                user_input[CONF_URL], username, user_input[CONF_PASSWORD]
            )
            if error is None:
                self._data = {
                    CONF_URL: user_input[CONF_URL],
                    CONF_USERNAME: username,
                    CONF_TOKEN: tokens,
                }
                api = FireServiceRota(
                    async_get_clientsession(self.hass), user_input[CONF_URL], tokens=tokens
                )
                try:
                    self._stations = await async_get_stations(api)
                except FireServiceRotaError:
                    # The sync can be set up later, under Configure
                    self._stations = []
                if not self._stations:
                    return self.async_create_entry(title=username, data=self._data)
                return await self.async_step_sync()
            errors["base"] = error

        schema = vol.Schema(
            {
                vol.Required(CONF_URL, default=DEFAULT_URL): SelectSelector(
                    SelectSelectorConfig(
                        options=[
                            SelectOptionDict(value=url, label=name)
                            for url, name in URL_LIST.items()
                        ],
                        mode=SelectSelectorMode.LIST,
                    )
                ),
                vol.Required(CONF_USERNAME): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="username")
                ),
                vol.Required(CONF_PASSWORD): PASSWORD_SELECTOR,
            }
        )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(schema, user_input or {}),
            errors=errors,
        )

    async def async_step_sync(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask which calendar to sync from; it can be left empty."""
        if user_input is not None:
            return self.async_create_entry(
                title=self._data[CONF_USERNAME], data=self._data, options=user_input
            )
        return self.async_show_form(
            step_id="sync",
            data_schema=self.add_suggested_values_to_schema(
                _sync_schema(self.hass, self._stations), {}
            ),
            description_placeholders=_sync_placeholders(self.hass),
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """The tokens stopped working."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the password again."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            tokens, error = await self._async_tokens(
                entry.data[CONF_URL], entry.data[CONF_USERNAME], user_input[CONF_PASSWORD]
            )
            if error is None:
                return self.async_update_reload_and_abort(entry, data_updates={CONF_TOKEN: tokens})
            errors["base"] = error
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): PASSWORD_SELECTOR}),
            description_placeholders={"username": entry.data[CONF_USERNAME]},
            errors=errors,
        )


class FireServiceRotaCalendarOptionsFlow(OptionsFlowWithReload):
    """Which calendar to sync from, and how events become availability."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Show the sync settings."""
        entry = self.config_entry
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        stations = entry.runtime_data.stations

        if user_input is not None:
            return self.async_create_entry(data=user_input)
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                _sync_schema(self.hass, stations), dict(entry.options)
            ),
            description_placeholders=_sync_placeholders(self.hass),
        )
