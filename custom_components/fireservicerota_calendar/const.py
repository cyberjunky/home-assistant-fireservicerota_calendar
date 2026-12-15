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

# The sign-in to Google or Microsoft, in the entry's data under its source type
CONF_CLIENT_ID: Final = "client_id"
CONF_CLIENT_SECRET: Final = "client_secret"
CONF_OAUTH_TOKEN: Final = "token"

CONF_SOURCE_TYPE: Final = "source_type"
CONF_SOURCE_CALENDAR: Final = "source_calendar"
CONF_ACCOUNT_CALENDAR: Final = "account_calendar"
CONF_ICS_URL: Final = "ics_url"
CONF_CALDAV_URL: Final = "caldav_url"
CONF_CALDAV_USERNAME: Final = "caldav_username"
CONF_CALDAV_PASSWORD: Final = "caldav_password"
CONF_CALDAV_CALENDAR: Final = "caldav_calendar"
CONF_BOTH_WAYS: Final = "both_ways"
# A second calendar for standby duty; none puts it in the first calendar
CONF_DUTY_CALENDAR: Final = "duty_calendar"
CONF_SHOW_UNAVAILABLE: Final = "show_unavailable"
CONF_MEMBERSHIP: Final = "membership"
CONF_LOOKAHEAD_DAYS: Final = "lookahead_days"
CONF_DEFAULT_AVAILABILITY: Final = "default_availability"
CONF_IGNORE_WARNINGS: Final = "ignore_schedule_warnings"

# Where the sync reads events from
SOURCE_GOOGLE_ACCOUNT: Final = "google_account"
SOURCE_OUTLOOK_ACCOUNT: Final = "outlook_account"
# Calendar links, which can only be read
SOURCE_GOOGLE: Final = "google"
SOURCE_OUTLOOK: Final = "outlook"
SOURCE_ICLOUD: Final = "icloud"
SOURCE_CALDAV: Final = "caldav"
SOURCE_ENTITY: Final = "entity"
SOURCE_NONE: Final = "none"

ICLOUD_CALDAV_URL: Final = "https://caldav.icloud.com"

AVAILABLE: Final = "available"
UNAVAILABLE: Final = "unavailable"
# Events that don't say anything about availability change nothing
IGNORE: Final = "ignore"

DEFAULT_LOOKAHEAD_DAYS: Final = 60
DEFAULT_DEFAULT_AVAILABILITY: Final = UNAVAILABLE
DEFAULT_IGNORE_WARNINGS: Final = False
DEFAULT_SHOW_UNAVAILABLE: Final = True

# How far ahead the coordinator reads the schedule, for the current and next event
SCHEDULE_DAYS: Final = 14
UPDATE_INTERVAL: Final = timedelta(minutes=1)
SYNC_INTERVAL: Final = timedelta(minutes=5)
# In between, a two-way calendar is read to see if anything changed in it
CHECK_INTERVAL_ACCOUNT: Final = timedelta(seconds=30)
CHECK_INTERVAL_DAV: Final = timedelta(minutes=2)
