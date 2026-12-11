"""Constants for FireServiceRota Calendar."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "fireservicerota_calendar"

# The hosts the user can sign in to, with their brand
URL_LIST: Final = {
    "www.brandweerrooster.nl": "BrandweerRooster",
    "www.fireservicerota.co.uk": "FireServiceRota",
}
DEFAULT_URL: Final = "www.brandweerrooster.nl"

CONF_SOURCE_CALENDAR: Final = "source_calendar"
CONF_MEMBERSHIP: Final = "membership"
CONF_LOOKAHEAD_DAYS: Final = "lookahead_days"
CONF_DEFAULT_AVAILABILITY: Final = "default_availability"
CONF_IGNORE_WARNINGS: Final = "ignore_schedule_warnings"

AVAILABLE: Final = "available"
UNAVAILABLE: Final = "unavailable"

DEFAULT_LOOKAHEAD_DAYS: Final = 60
DEFAULT_DEFAULT_AVAILABILITY: Final = UNAVAILABLE
DEFAULT_IGNORE_WARNINGS: Final = False

# How far ahead the coordinator reads the schedule, for the current and next event
SCHEDULE_DAYS: Final = 14
UPDATE_INTERVAL: Final = timedelta(minutes=5)
SYNC_INTERVAL: Final = timedelta(minutes=5)
