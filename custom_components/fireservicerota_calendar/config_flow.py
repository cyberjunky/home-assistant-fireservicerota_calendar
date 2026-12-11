"""Config flow for FireServiceRota Calendar.

Setup signs in, then asks where the calendar to sync from is: Google or Outlook (a
calendar link), iCloud or another CalDAV service (an account), a calendar already in
Home Assistant, or none. The options flow asks the same.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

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
    DEFAULT_DEFAULT_AVAILABILITY,
    DEFAULT_IGNORE_WARNINGS,
    DEFAULT_LOOKAHEAD_DAYS,
    DEFAULT_URL,
    DOMAIN,
    ICLOUD_CALDAV_URL,
    SOURCE_CALDAV,
    SOURCE_ENTITY,
    SOURCE_GOOGLE,
    SOURCE_ICLOUD,
    SOURCE_NONE,
    SOURCE_OUTLOOK,
    UNAVAILABLE,
    URL_LIST,
)
from .sources import (
    CalDavCalendar,
    IcsSource,
    SourceAuthError,
    SourceError,
    is_google_ical_link,
    is_google_link,
    is_google_public_link,
    list_caldav_calendars,
)

PASSWORD_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
URL_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.URL))
EMAIL_SELECTOR = TextSelector(
    TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="username")
)

SOURCE_MENU = [
    SOURCE_GOOGLE,
    SOURCE_OUTLOOK,
    SOURCE_ICLOUD,
    SOURCE_CALDAV,
    SOURCE_ENTITY,
    SOURCE_NONE,
]

# Links in the instructions; translations may not contain URLs themselves
PLACEHOLDERS = {
    "google_settings_url": "https://calendar.google.com/calendar/r/settings",
    "apple_account_url": "https://account.apple.com",
    "icloud_url": ICLOUD_CALDAV_URL,
}

# The options that say where the sync reads from; replaced as a whole on a new choice
SOURCE_KEYS = (
    CONF_SOURCE_TYPE,
    CONF_SOURCE_CALENDAR,
    CONF_ICS_URL,
    CONF_CALDAV_URL,
    CONF_CALDAV_USERNAME,
    CONF_CALDAV_PASSWORD,
    CONF_CALDAV_CALENDAR,
)


def _own_calendars(hass: HomeAssistant) -> list[str]:
    """The calendars of this integration: they can't be a source."""
    return sorted(
        entry.entity_id
        for entry in er.async_get(hass).entities.values()
        if entry.platform == DOMAIN and entry.domain == CALENDAR_DOMAIN
    )


def _refused_error(url: str) -> str:
    """The error for a link the calendar service refused."""
    if is_google_public_link(url):
        # The public address of a calendar that isn't public
        return "google_public_link"
    if is_google_link(url):
        return "google_link_refused"
    return "link_refused"


def _settings_schema(stations: list[Station]) -> vol.Schema:
    """The station, and how events become availability."""
    return vol.Schema(
        {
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
                    min=1, max=365, step=1, mode=NumberSelectorMode.BOX, unit_of_measurement="days"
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


class SyncSteps:
    """The steps that choose the calendar to sync from, shared by both flows."""

    hass: HomeAssistant
    _stations: list[Station]
    _sync: dict[str, Any]
    _calendars: list[CalDavCalendar]

    if TYPE_CHECKING:

        def async_show_form(self, **kwargs: Any) -> ConfigFlowResult: ...

        def async_show_menu(self, **kwargs: Any) -> ConfigFlowResult: ...

        def add_suggested_values_to_schema(
            self, data_schema: vol.Schema, suggested_values: Mapping[str, Any] | None
        ) -> vol.Schema: ...

    def _current(self) -> Mapping[str, Any]:
        """The options to start from: none in setup, the saved ones in Configure."""
        return {}

    async def _async_finish(self, options: dict[str, Any]) -> ConfigFlowResult:
        """Save the options."""
        raise NotImplementedError

    # Menu choices shown before the calendar services: "keep" in Configure
    _menu_extra: tuple[str, ...] = ()

    async def async_step_source(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask where the calendar to sync from is."""
        return self.async_show_menu(
            step_id="source", menu_options=[*self._menu_extra, *SOURCE_MENU]
        )

    async def async_step_google(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Google: the secret address in iCal format."""
        return await self._async_ics_step(SOURCE_GOOGLE, user_input)

    async def async_step_outlook(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Outlook: the ICS link of a published calendar."""
        return await self._async_ics_step(SOURCE_OUTLOOK, user_input)

    async def _async_ics_step(
        self, kind: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            url = user_input[CONF_ICS_URL]
            if is_google_link(url) and not is_google_ical_link(url):
                # A web page or embed link: never a calendar
                errors[CONF_ICS_URL] = "google_not_ical"
            else:
                source = IcsSource(self.hass, url, kind)
                try:
                    await source.async_fetch()
                except SourceAuthError:
                    errors[CONF_ICS_URL] = _refused_error(url)
                except SourceError:
                    errors[CONF_ICS_URL] = "cannot_read"
                else:
                    self._sync = {CONF_SOURCE_TYPE: kind, CONF_ICS_URL: source.url}
                    return await self.async_step_settings()
        current = self._current()
        if user_input is not None:
            suggested: Mapping[str, Any] = user_input
        elif current.get(CONF_SOURCE_TYPE) == kind:
            suggested = {CONF_ICS_URL: current.get(CONF_ICS_URL)}
        else:
            suggested = {}
        return self.async_show_form(
            step_id=kind,
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema({vol.Required(CONF_ICS_URL): URL_SELECTOR}), suggested
            ),
            description_placeholders=PLACEHOLDERS,
            errors=errors,
        )

    async def async_step_icloud(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """iCloud: the Apple Account and an app-specific password."""
        return await self._async_account_step(SOURCE_ICLOUD, user_input)

    async def async_step_caldav(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Another CalDAV service, such as Nextcloud or Fastmail."""
        return await self._async_account_step(SOURCE_CALDAV, user_input)

    async def _async_account_step(
        self, kind: str, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            url = ICLOUD_CALDAV_URL if kind == SOURCE_ICLOUD else user_input[CONF_CALDAV_URL]
            username = user_input[CONF_CALDAV_USERNAME].strip()
            try:
                self._calendars = await self.hass.async_add_executor_job(
                    list_caldav_calendars, url, username, user_input[CONF_CALDAV_PASSWORD]
                )
            except SourceAuthError:
                errors["base"] = "caldav_auth"
            except SourceError:
                errors["base"] = "cannot_read"
            else:
                if not self._calendars:
                    errors["base"] = "no_calendars"
                else:
                    self._sync = {
                        CONF_SOURCE_TYPE: kind,
                        CONF_CALDAV_URL: url,
                        CONF_CALDAV_USERNAME: username,
                        CONF_CALDAV_PASSWORD: user_input[CONF_CALDAV_PASSWORD],
                    }
                    return await self.async_step_caldav_calendar()

        fields: dict[Any, Any] = {}
        if kind == SOURCE_CALDAV:
            fields[vol.Required(CONF_CALDAV_URL)] = URL_SELECTOR
        fields[vol.Required(CONF_CALDAV_USERNAME)] = EMAIL_SELECTOR
        fields[vol.Required(CONF_CALDAV_PASSWORD)] = PASSWORD_SELECTOR
        current = self._current()
        if user_input is not None:
            suggested = {k: v for k, v in user_input.items() if k != CONF_CALDAV_PASSWORD}
        elif current.get(CONF_SOURCE_TYPE) == kind:
            suggested = {k: current.get(k) for k in (CONF_CALDAV_URL, CONF_CALDAV_USERNAME)}
        else:
            suggested = {}
        return self.async_show_form(
            step_id=kind,
            data_schema=self.add_suggested_values_to_schema(vol.Schema(fields), suggested),
            description_placeholders=PLACEHOLDERS,
            errors=errors,
        )

    async def async_step_caldav_calendar(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Which calendar of the account."""
        if user_input is not None:
            self._sync[CONF_CALDAV_CALENDAR] = user_input[CONF_CALDAV_CALENDAR]
            return await self.async_step_settings()
        options = [SelectOptionDict(value=c.url, label=c.name) for c in self._calendars]
        current = self._current().get(CONF_CALDAV_CALENDAR)
        default = current if current in {c.url for c in self._calendars} else options[0]["value"]
        return self.async_show_form(
            step_id="caldav_calendar",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_CALDAV_CALENDAR, default=default): SelectSelector(
                        SelectSelectorConfig(options=options, mode=SelectSelectorMode.LIST)
                    )
                }
            ),
        )

    async def async_step_entity(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """A calendar another integration added to Home Assistant."""
        if user_input is not None:
            self._sync = {
                CONF_SOURCE_TYPE: SOURCE_ENTITY,
                CONF_SOURCE_CALENDAR: user_input[CONF_SOURCE_CALENDAR],
            }
            return await self.async_step_settings()
        own = _own_calendars(self.hass)
        names = sorted(
            state.name
            for state in self.hass.states.async_all(CALENDAR_DOMAIN)
            if state.entity_id not in own
        )
        return self.async_show_form(
            step_id="entity",
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required(CONF_SOURCE_CALENDAR): EntitySelector(
                            EntitySelectorConfig(domain=CALENDAR_DOMAIN, exclude_entities=own)
                        )
                    }
                ),
                {CONF_SOURCE_CALENDAR: self._current().get(CONF_SOURCE_CALENDAR)},
            ),
            description_placeholders={"calendars": ", ".join(names) if names else "-"},
        )

    async def async_step_none(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Don't sync from a calendar."""
        self._sync = {CONF_SOURCE_TYPE: SOURCE_NONE}
        return await self.async_step_settings()

    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """The station, and how events become availability."""
        if user_input is not None:
            return await self._async_finish({**self._sync, **user_input})
        return self.async_show_form(
            step_id="settings",
            data_schema=self.add_suggested_values_to_schema(
                _settings_schema(self._stations), dict(self._current())
            ),
        )


class FireServiceRotaCalendarConfigFlow(SyncSteps, ConfigFlow, domain=DOMAIN):
    """Sign in to FireServiceRota or BrandweerRooster, then choose the calendar."""

    VERSION = 1

    def __init__(self) -> None:
        """Start a flow."""
        self._data: dict[str, Any] = {}
        self._stations = []
        self._sync = {}
        self._calendars = []

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> FireServiceRotaCalendarOptionsFlow:
        """The sync settings."""
        return FireServiceRotaCalendarOptionsFlow()

    async def _async_tokens(
        self, url: str, username: str, password: str
    ) -> tuple[dict[str, Any], str | None]:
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
                return await self.async_step_source()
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
                vol.Required(CONF_USERNAME): EMAIL_SELECTOR,
                vol.Required(CONF_PASSWORD): PASSWORD_SELECTOR,
            }
        )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(schema, user_input or {}),
            errors=errors,
        )

    async def _async_finish(self, options: dict[str, Any]) -> ConfigFlowResult:
        return self.async_create_entry(
            title=self._data[CONF_USERNAME], data=self._data, options=options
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


class FireServiceRotaCalendarOptionsFlow(SyncSteps, OptionsFlowWithReload):
    """Choose the calendar to sync from again, or change the settings."""

    def __init__(self) -> None:
        """Start a flow."""
        self._stations = []
        self._sync = {}
        self._calendars = []

    def _current(self) -> Mapping[str, Any]:
        return self.config_entry.options

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask where the calendar is, or to keep the current one."""
        entry = self.config_entry
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        self._stations = entry.runtime_data.stations
        self._menu_extra = ("keep",)
        return await self.async_step_source()

    async def async_step_keep(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Keep the calendar; change only the settings."""
        self._sync = {k: v for k, v in self.config_entry.options.items() if k in SOURCE_KEYS}
        return await self.async_step_settings()

    async def _async_finish(self, options: dict[str, Any]) -> ConfigFlowResult:
        return self.async_create_entry(data=options)
