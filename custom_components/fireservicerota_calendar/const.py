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

CONF_SOURCE_TYPE: Final = "source_type"
CONF_SOURCE_CALENDAR: Final = "source_calendar"
CONF_ICS_URL: Final = "ics_url"
CONF_CALDAV_URL: Final = "caldav_url"
CONF_CALDAV_USERNAME: Final = "caldav_username"
CONF_CALDAV_PASSWORD: Final = "caldav_password"
CONF_CALDAV_CALENDAR: Final = "caldav_calendar"
CONF_MEMBERSHIP: Final = "membership"
CONF_LOOKAHEAD_DAYS: Final = "lookahead_days"
CONF_DEFAULT_AVAILABILITY: Final = "default_availability"
CONF_IGNORE_WARNINGS: Final = "ignore_schedule_warnings"

# Where the sync reads events from
SOURCE_GOOGLE: Final = "google"
SOURCE_OUTLOOK: Final = "outlook"
SOURCE_ICLOUD: Final = "icloud"
SOURCE_CALDAV: Final = "caldav"
SOURCE_ENTITY: Final = "entity"
SOURCE_NONE: Final = "none"

ICLOUD_CALDAV_URL: Final = "https://caldav.icloud.com"

AVAILABLE: Final = "available"
UNAVAILABLE: Final = "unavailable"

DEFAULT_LOOKAHEAD_DAYS: Final = 60
DEFAULT_DEFAULT_AVAILABILITY: Final = UNAVAILABLE
DEFAULT_IGNORE_WARNINGS: Final = False

# How far ahead the coordinator reads the schedule, for the current and next event
SCHEDULE_DAYS: Final = 14
UPDATE_INTERVAL: Final = timedelta(minutes=5)
SYNC_INTERVAL: Final = timedelta(minutes=5)
