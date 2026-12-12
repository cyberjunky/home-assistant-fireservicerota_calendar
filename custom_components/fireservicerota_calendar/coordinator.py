"""Keeps the coming availability of one station up to date."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING

from aiofireservicerota import (
    FireServiceRota,
    FireServiceRotaAuthenticationError,
    FireServiceRotaError,
    ScheduleInterval,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import DOMAIN, SCHEDULE_DAYS, UPDATE_INTERVAL

if TYPE_CHECKING:
    from . import FireServiceRotaCalendarConfigEntry

_LOGGER = logging.getLogger(__name__)


class ScheduleCoordinator(DataUpdateCoordinator[list[ScheduleInterval]]):
    """The schedule of one membership from today until SCHEDULE_DAYS ahead."""

    config_entry: FireServiceRotaCalendarConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: FireServiceRotaCalendarConfigEntry,
        api: FireServiceRota,
        membership_id: int,
    ) -> None:
        """Set up the coordinator for a membership."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} membership {membership_id}",
            update_interval=UPDATE_INTERVAL,
        )
        self.api = api
        self.membership_id = membership_id

    async def _async_update_data(self) -> list[ScheduleInterval]:
        """Read the schedule."""
        # Whole days, so the schedule is only different when something changed in it
        today = dt_util.start_of_local_day()
        try:
            return await self.api.get_schedule(
                self.membership_id,
                today,
                dt_util.start_of_local_day(today.date() + timedelta(days=SCHEDULE_DAYS + 1)),
            )
        except FireServiceRotaAuthenticationError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="auth_failed"
            ) from err
        except FireServiceRotaError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": str(err)},
            ) from err
