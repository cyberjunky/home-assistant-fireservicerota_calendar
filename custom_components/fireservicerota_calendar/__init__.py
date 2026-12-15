"""FireServiceRota Calendar: your availability as a calendar you can change."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from aiofireservicerota import (
    AvailabilityCode,
    FireServiceRota,
    FireServiceRotaAuthenticationError,
    FireServiceRotaError,
    Membership,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_TOKEN, CONF_URL, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed, ConfigEntryNotReady
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .calendars import is_both_ways, open_calendar, open_two_way
from .const import (
    AVAILABLE,
    CONF_DEFAULT_AVAILABILITY,
    CONF_IGNORE_WARNINGS,
    CONF_LOOKAHEAD_DAYS,
    CONF_MEMBERSHIP,
    CONF_SHOW_UNAVAILABLE,
    DEFAULT_DEFAULT_AVAILABILITY,
    DEFAULT_IGNORE_WARNINGS,
    DEFAULT_LOOKAHEAD_DAYS,
    DEFAULT_SHOW_UNAVAILABLE,
    DOMAIN,
    IGNORE,
)
from .coordinator import ScheduleCoordinator
from .mirror import Mirror, async_remove_mirror
from .sync import CalendarSync, async_remove_store

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.CALENDAR]

type FireServiceRotaCalendarConfigEntry = ConfigEntry[FireServiceRotaCalendarData]


@dataclass(frozen=True, slots=True)
class Station:
    """A membership of the user: their availability at one station."""

    membership_id: int
    name: str


@dataclass(frozen=True, slots=True)
class Settings:
    """How changes are made, from the options."""

    default_available: bool
    ignore_other_events: bool
    ignore_schedule_warnings: bool
    # Whether the user's own calendar shows when the user is unavailable
    show_unavailable: bool = True


@dataclass(slots=True)
class FireServiceRotaCalendarData:
    """Everything a config entry runs."""

    api: FireServiceRota
    stations: list[Station]
    codes: list[AvailabilityCode]
    coordinators: dict[int, ScheduleCoordinator]
    settings: Settings
    sync: CalendarSync | None


async def async_setup_entry(hass: HomeAssistant, entry: FireServiceRotaCalendarConfigEntry) -> bool:
    """Read the stations and their schedules, then start the calendar and the sync."""

    @callback
    def save_tokens(tokens: dict[str, Any]) -> None:
        hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_TOKEN: tokens})

    api = FireServiceRota(
        async_get_clientsession(hass),
        entry.data[CONF_URL],
        tokens=entry.data[CONF_TOKEN],
        on_tokens=save_tokens,
    )

    try:
        stations = await async_get_stations(api)
        codes = await api.get_availability_codes()
    except FireServiceRotaAuthenticationError as err:
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="auth_failed"
        ) from err
    except FireServiceRotaError as err:
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN,
            translation_key="setup_failed",
            translation_placeholders={"error": str(err)},
        ) from err

    coordinators = {
        station.membership_id: ScheduleCoordinator(hass, entry, api, station.membership_id)
        for station in stations
    }
    for coordinator in coordinators.values():
        await coordinator.async_config_entry_first_refresh()

    options = entry.options
    settings = Settings(
        default_available=options.get(CONF_DEFAULT_AVAILABILITY, DEFAULT_DEFAULT_AVAILABILITY)
        == AVAILABLE,
        ignore_other_events=options.get(CONF_DEFAULT_AVAILABILITY) == IGNORE,
        ignore_schedule_warnings=options.get(CONF_IGNORE_WARNINGS, DEFAULT_IGNORE_WARNINGS),
        show_unavailable=options.get(CONF_SHOW_UNAVAILABLE, DEFAULT_SHOW_UNAVAILABLE),
    )

    sync = None
    source = open_calendar(hass, entry)
    mirror = duty_mirror = None
    if source is not None and stations:
        membership_id = int(options.get(CONF_MEMBERSHIP, stations[0].membership_id))
        if membership_id not in coordinators:
            _LOGGER.warning(
                "Membership %s is gone; syncing to %s instead", membership_id, stations[0].name
            )
            membership_id = stations[0].membership_id
        if is_both_ways(options) and (two_way := open_two_way(hass, entry)) is not None:
            source = two_way
            duty = open_two_way(hass, entry, duty=True)
            mirror = Mirror(
                hass,
                entry,
                api,
                codes,
                two_way,
                membership_id,
                settings,
                duty=None if duty is None else False,
                show_unavailable=settings.show_unavailable,
            )
            if duty is not None:
                duty_mirror = Mirror(
                    hass, entry, api, codes, duty, membership_id, settings, duty=True
                )
        sync = CalendarSync(
            hass,
            entry,
            api,
            codes,
            source=source,
            membership_id=membership_id,
            lookahead_days=int(options.get(CONF_LOOKAHEAD_DAYS, DEFAULT_LOOKAHEAD_DAYS)),
            settings=settings,
            coordinators=list(coordinators.values()),
            mirror=mirror,
            duty_mirror=duty_mirror,
        )
    if mirror is None:
        # Both ways was switched off: take the availability out of the calendar again
        entry.async_create_background_task(
            hass, async_remove_mirror(hass, entry), f"{DOMAIN} remove mirror"
        )

    entry.runtime_data = FireServiceRotaCalendarData(
        api, stations, codes, coordinators, settings, sync
    )

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    if sync is not None:
        await sync.async_start()
    return True


async def async_get_stations(api: FireServiceRota) -> list[Station]:
    """The stations of the user, with their names."""
    return [await _async_station(api, membership) for membership in await api.get_memberships()]


async def _async_station(api: FireServiceRota, membership: Membership) -> Station:
    """A membership with the name of its station."""
    try:
        group = await api.get_group(membership.group_id)
    except FireServiceRotaAuthenticationError:
        raise
    except FireServiceRotaError as err:
        _LOGGER.debug("No name for group %s: %s", membership.group_id, err)
        name = membership.callsign or f"Station {membership.group_id}"
    else:
        name = group.name
    return Station(membership.id, name)


async def async_unload_entry(
    hass: HomeAssistant, entry: FireServiceRotaCalendarConfigEntry
) -> bool:
    """Stop the sync and unload the calendars."""
    if entry.runtime_data.sync is not None:
        await entry.runtime_data.sync.async_stop()
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(
    hass: HomeAssistant, entry: FireServiceRotaCalendarConfigEntry
) -> None:
    """Delete what the sync remembers, and the events it made."""
    await async_remove_mirror(hass, entry)
    await async_remove_store(hass, entry)
