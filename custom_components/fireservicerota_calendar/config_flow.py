"""Config flow for FireServiceRota Calendar.

Setup signs in, then asks which calendar to sync with: Google or Outlook (signing in, or a
calendar link that can only be read), iCloud or another CalDAV service (an account), a
calendar already in Home Assistant, or none. Reconfigure asks this again; the options flow
changes the settings. Google and Microsoft send the user back to a config flow only, so an
options flow can't sign in.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from typing import Any

import aiohttp
import probatio as vol
from aiofireservicerota import (
    FireServiceRota,
    FireServiceRotaAuthenticationError,
    FireServiceRotaError,
)
from homeassistant.components.calendar import DOMAIN as CALENDAR_DOMAIN
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    SOURCE_RECONFIGURE,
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
from homeassistant.helpers.config_entry_oauth2_flow import (
    MY_AUTH_CALLBACK_PATH,
    async_get_redirect_uri,
)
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
from .account import AccountAuth, AccountProvider, ApiDisabledError, async_list_calendars
from .calendars import DAV_SOURCES, PROVIDERS, is_both_ways
from .const import (
    AVAILABLE,
    CONF_ACCOUNT_CALENDAR,
    CONF_BOTH_WAYS,
    CONF_CALDAV_CALENDAR,
    CONF_CALDAV_PASSWORD,
    CONF_CALDAV_URL,
    CONF_CALDAV_USERNAME,
    CONF_CLIENT_ID,
    CONF_CLIENT_SECRET,
    CONF_DEFAULT_AVAILABILITY,
    CONF_DUTY_CALENDAR,
    CONF_ICS_URL,
    CONF_IGNORE_WARNINGS,
    CONF_LOOKAHEAD_DAYS,
    CONF_MEMBERSHIP,
    CONF_OAUTH_TOKEN,
    CONF_SHOW_UNAVAILABLE,
    CONF_SOURCE_CALENDAR,
    CONF_SOURCE_TYPE,
    DEFAULT_DEFAULT_AVAILABILITY,
    DEFAULT_IGNORE_WARNINGS,
    DEFAULT_LOOKAHEAD_DAYS,
    DEFAULT_SHOW_UNAVAILABLE,
    DEFAULT_URL,
    DOMAIN,
    ICLOUD_CALDAV_URL,
    IGNORE,
    SOURCE_CALDAV,
    SOURCE_ENTITY,
    SOURCE_GOOGLE,
    SOURCE_GOOGLE_ACCOUNT,
    SOURCE_ICLOUD,
    SOURCE_NONE,
    SOURCE_OUTLOOK,
    SOURCE_OUTLOOK_ACCOUNT,
    UNAVAILABLE,
    URL_LIST,
)
from .mirror import async_remove_mirror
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
from .sync import REAUTH_CALENDAR
from .twoway import CalendarInfo

PASSWORD_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
URL_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.URL))
EMAIL_SELECTOR = TextSelector(
    TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="username")
)

SOURCE_MENU = [
    SOURCE_GOOGLE_ACCOUNT,
    SOURCE_OUTLOOK_ACCOUNT,
    SOURCE_ICLOUD,
    SOURCE_CALDAV,
    SOURCE_GOOGLE,
    SOURCE_OUTLOOK,
    SOURCE_ENTITY,
    SOURCE_NONE,
]

# Links in the instructions; translations may not contain URLs themselves
PLACEHOLDERS = {
    "google_settings_url": "https://calendar.google.com/calendar/r/settings",
    "google_api_url": "https://console.cloud.google.com/apis/library/calendar-json.googleapis.com",
    "google_consent_url": "https://console.cloud.google.com/auth/overview",
    "google_clients_url": "https://console.cloud.google.com/auth/clients",
    "entra_apps_url": "https://entra.microsoft.com/#view/Microsoft_AAD_RegisteredApps/ApplicationsListBlade",
    "apple_account_url": "https://account.apple.com",
    "icloud_url": ICLOUD_CALDAV_URL,
}

SETTINGS_KEYS = (
    CONF_BOTH_WAYS,
    CONF_SHOW_UNAVAILABLE,
    CONF_MEMBERSHIP,
    CONF_LOOKAHEAD_DAYS,
    CONF_DEFAULT_AVAILABILITY,
    CONF_IGNORE_WARNINGS,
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


def _calendar_schema(
    key: str, calendars: list[tuple[str, str]], current: Mapping[str, Any]
) -> vol.Schema:
    """The calendar for the availability, and an optional one for standby duty."""
    ids = [calendar_id for calendar_id, _ in calendars]
    default = current.get(key) if current.get(key) in ids else ids[0]
    duty = current.get(CONF_DUTY_CALENDAR)
    options = [SelectOptionDict(value=calendar_id, label=name) for calendar_id, name in calendars]
    return vol.Schema(
        {
            vol.Required(key, default=default): SelectSelector(
                SelectSelectorConfig(options=options, mode=SelectSelectorMode.LIST)
            ),
            vol.Optional(
                CONF_DUTY_CALENDAR,
                description={"suggested_value": duty} if duty in ids else None,
            ): SelectSelector(
                SelectSelectorConfig(options=options, mode=SelectSelectorMode.DROPDOWN)
            ),
        }
    )


def _calendar_of(options: Mapping[str, Any]) -> tuple[Any, ...]:
    """Which calendar the options are about."""
    keys = (CONF_SOURCE_TYPE, CONF_ACCOUNT_CALENDAR, CONF_CALDAV_CALENDAR, CONF_DUTY_CALENDAR)
    return tuple(options.get(key) for key in keys)


def _settings_schema(stations: list[Station], kind: str | None) -> vol.Schema:
    """The station, and how events become availability."""
    both_ways: dict[Any, Any] = {}
    if kind in DAV_SOURCES:
        both_ways[vol.Required(CONF_BOTH_WAYS, default=True)] = BooleanSelector()
    if kind in DAV_SOURCES or kind in PROVIDERS:
        both_ways[vol.Required(CONF_SHOW_UNAVAILABLE, default=DEFAULT_SHOW_UNAVAILABLE)] = (
            BooleanSelector()
        )
    return vol.Schema(
        {
            **both_ways,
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
                    options=[IGNORE, UNAVAILABLE, AVAILABLE],
                    translation_key=CONF_DEFAULT_AVAILABILITY,
                    mode=SelectSelectorMode.LIST,
                )
            ),
            vol.Required(CONF_IGNORE_WARNINGS, default=DEFAULT_IGNORE_WARNINGS): BooleanSelector(),
        }
    )


class FireServiceRotaCalendarConfigFlow(ConfigFlow, domain=DOMAIN):
    """Sign in to FireServiceRota or BrandweerRooster, then choose the calendar."""

    VERSION = 1

    def __init__(self) -> None:
        """Start a flow."""
        self._data: dict[str, Any] = {}
        self._stations: list[Station] = []
        self._sync: dict[str, Any] = {}
        self._calendars: list[CalDavCalendar] = []
        self._provider: AccountProvider | None = None
        self._sign_in: dict[str, Any] = {}
        self._oauth_code: dict[str, Any] = {}
        self._oauth_error: str | None = None
        self._account_calendars: list[CalendarInfo] = []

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

    def _existing_entry(self) -> ConfigEntry | None:
        """The entry that is changed, or None in setup."""
        if self.source == SOURCE_REAUTH:
            return self._get_reauth_entry()
        if self.source == SOURCE_RECONFIGURE:
            return self._get_reconfigure_entry()
        return None

    def _current(self) -> Mapping[str, Any]:
        """The options to start from: none in setup."""
        entry = self._existing_entry()
        return entry.options if entry else {}

    async def async_step_reconfigure(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose another calendar."""
        entry = self._get_reconfigure_entry()
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        self._stations = entry.runtime_data.stations
        return await self.async_step_source()

    async def _async_finish(self, options: dict[str, Any]) -> ConfigFlowResult:
        """Save the choices."""
        kind = options[CONF_SOURCE_TYPE]
        sign_in = {kind: self._sign_in} if kind in PROVIDERS else {}
        if self.source == SOURCE_RECONFIGURE:
            entry = self._get_reconfigure_entry()
            if is_both_ways(entry.options) and _calendar_of(entry.options) != _calendar_of(options):
                # Take the availability out of the old calendar while there is access to it
                if (sync := entry.runtime_data.sync) is not None:
                    await sync.async_quit()
                await async_remove_mirror(self.hass, entry)
            data = {k: v for k, v in entry.data.items() if k not in PROVIDERS}
            return self.async_update_reload_and_abort(
                entry, data={**data, **sign_in}, options=options
            )
        return self.async_create_entry(
            title=self._data[CONF_USERNAME], data={**self._data, **sign_in}, options=options
        )

    async def async_step_source(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Ask where the calendar to sync from is."""
        return self.async_show_menu(step_id="source", menu_options=SOURCE_MENU)

    async def async_step_google_account(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Google, both ways."""
        return await self._async_client_step(PROVIDERS[SOURCE_GOOGLE_ACCOUNT], user_input)

    async def async_step_outlook_account(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Outlook, both ways."""
        return await self._async_client_step(PROVIDERS[SOURCE_OUTLOOK_ACCOUNT], user_input)

    async def _async_client_step(
        self, provider: AccountProvider, user_input: dict[str, Any] | None
    ) -> ConfigFlowResult:
        """Ask for the OAuth client to sign in with."""
        entry = self._existing_entry()
        stored: Mapping[str, Any] = entry.data.get(provider.key, {}) if entry else {}
        if self._provider is provider and self._sign_in:
            # Back after a sign-in that failed
            stored = self._sign_in
        self._provider = provider
        errors = {"base": self._oauth_error} if self._oauth_error else {}
        self._oauth_error = None
        if user_input is not None:
            client_id = user_input[CONF_CLIENT_ID].strip()
            secret = user_input.get(CONF_CLIENT_SECRET, "").strip()
            if not secret and client_id == stored.get(CONF_CLIENT_ID):
                secret = stored[CONF_CLIENT_SECRET]
            if secret:
                self._sign_in = {CONF_CLIENT_ID: client_id, CONF_CLIENT_SECRET: secret}
                return await self.async_step_oauth()
            errors = {CONF_CLIENT_SECRET: "secret_missing"}
        try:
            redirect_uri = async_get_redirect_uri(self.hass)
        except RuntimeError:
            redirect_uri = MY_AUTH_CALLBACK_PATH
        # The secret isn't sent back to the browser: it may stay empty to keep it
        required = vol.Optional if stored else vol.Required
        return self.async_show_form(
            step_id=provider.key,
            data_schema=self.add_suggested_values_to_schema(
                vol.Schema(
                    {
                        vol.Required(CONF_CLIENT_ID): TextSelector(),
                        required(CONF_CLIENT_SECRET): PASSWORD_SELECTOR,
                    }
                ),
                {CONF_CLIENT_ID: (user_input or stored).get(CONF_CLIENT_ID)},
            ),
            description_placeholders={**PLACEHOLDERS, "redirect_uri": redirect_uri},
            errors=errors,
        )

    async def async_step_oauth(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Send the user to the service, which sends them back with a code."""
        assert self._provider is not None
        if user_input is None:
            auth = AccountAuth(self.hass, self._provider, self._sign_in)
            return self.async_external_step(
                step_id="oauth", url=await auth.async_generate_authorize_url(self.flow_id)
            )
        self._oauth_code = user_input
        return self.async_external_step_done(next_step_id="oauth_done")

    async def async_step_oauth_done(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Get the tokens and read the calendars."""
        assert self._provider is not None
        self._oauth_error = await self._async_sign_in(self._provider)
        if self._oauth_error is not None:
            return await self._async_client_step(self._provider, None)
        if self.source == SOURCE_REAUTH:
            return self.async_update_reload_and_abort(
                self._get_reauth_entry(), data_updates={self._provider.key: self._sign_in}
            )
        return await self.async_step_account_calendar()

    async def _async_sign_in(self, provider: AccountProvider) -> str | None:
        """Exchange the code for tokens; an error key when that failed."""
        if "code" not in self._oauth_code:
            return "oauth_cancelled"
        auth = AccountAuth(self.hass, provider, self._sign_in)
        try:
            token = await auth.async_resolve_external_data(self._oauth_code)
        except aiohttp.ClientError, TimeoutError:
            return "oauth_failed"
        # Microsoft may put the address of its API before a permission
        granted = [scope.casefold() for scope in token.get("scope", "").split()]
        for scope in provider.required_scopes:
            if not any(have.endswith(scope.casefold()) for have in granted):
                return "oauth_permissions"
        if "refresh_token" not in token or "expires_in" not in token:
            return "oauth_failed"
        token["expires_at"] = time.time() + int(token["expires_in"])
        sign_in = {**self._sign_in, CONF_OAUTH_TOKEN: token}
        try:
            self._account_calendars = await async_list_calendars(self.hass, provider, sign_in)
        except ApiDisabledError:
            return "api_disabled"
        except SourceError:
            return "calendars_unreadable"
        if not self._account_calendars:
            return "no_calendars"
        self._sign_in = sign_in
        return None

    async def async_step_account_calendar(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Which calendar gets the availability."""
        assert self._provider is not None
        if user_input is not None:
            self._sync = {CONF_SOURCE_TYPE: self._provider.key, **user_input}
            return await self.async_step_settings()
        return self.async_show_form(
            step_id="account_calendar",
            data_schema=_calendar_schema(
                CONF_ACCOUNT_CALENDAR,
                [(c.id, c.name) for c in self._account_calendars],
                self._current(),
            ),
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
                if self.source == SOURCE_REAUTH:
                    entry = self._get_reauth_entry()
                    password = {
                        CONF_CALDAV_USERNAME: username,
                        CONF_CALDAV_PASSWORD: user_input[CONF_CALDAV_PASSWORD],
                    }
                    return self.async_update_reload_and_abort(
                        entry, options={**entry.options, **password}
                    )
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
            self._sync.update(user_input)
            return await self.async_step_settings()
        return self.async_show_form(
            step_id="caldav_calendar",
            data_schema=_calendar_schema(
                CONF_CALDAV_CALENDAR, [(c.url, c.name) for c in self._calendars], self._current()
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
        suggested = dict(self._current())
        kind = self._sync[CONF_SOURCE_TYPE]
        if kind != suggested.get(CONF_SOURCE_TYPE):
            suggested.pop(CONF_DEFAULT_AVAILABILITY, None)
            if kind in PROVIDERS or kind in DAV_SOURCES:
                # This may be the user's main calendar: leave the other events in it alone
                suggested[CONF_DEFAULT_AVAILABILITY] = IGNORE
        return self.async_show_form(
            step_id="settings",
            data_schema=self.add_suggested_values_to_schema(
                _settings_schema(self._stations, kind), suggested
            ),
        )

    async def async_step_reauth(self, entry_data: Mapping[str, Any]) -> ConfigFlowResult:
        """The tokens stopped working, of FireServiceRota or of the calendar."""
        kind = entry_data.get(REAUTH_CALENDAR)
        if kind in PROVIDERS:
            return await self._async_client_step(PROVIDERS[kind], None)
        if kind in DAV_SOURCES:
            return await self._async_account_step(kind, None)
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
    """Change the settings; Reconfigure changes the calendar."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """The station, and how events become availability."""
        entry = self.config_entry
        if entry.state is not ConfigEntryState.LOADED:
            return self.async_abort(reason="not_loaded")
        if user_input is not None:
            source = {k: v for k, v in entry.options.items() if k not in SETTINGS_KEYS}
            return self.async_create_entry(data={**source, **user_input})
        return self.async_show_form(
            step_id="init",
            data_schema=self.add_suggested_values_to_schema(
                _settings_schema(entry.runtime_data.stations, entry.options.get(CONF_SOURCE_TYPE)),
                # Set up before this was a choice: it was off
                {CONF_BOTH_WAYS: False, **entry.options},
            ),
        )
