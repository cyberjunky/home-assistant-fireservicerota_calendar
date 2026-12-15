"""Diagnostics for FireServiceRota Calendar."""

from __future__ import annotations

from dataclasses import asdict
from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_TOKEN, CONF_USERNAME
from homeassistant.core import HomeAssistant

from . import FireServiceRotaCalendarConfigEntry
from .const import (
    CONF_ACCOUNT_CALENDAR,
    CONF_CALDAV_CALENDAR,
    CONF_CALDAV_PASSWORD,
    CONF_CALDAV_USERNAME,
    CONF_DUTY_CALENDAR,
    CONF_ICS_URL,
    SOURCE_GOOGLE_ACCOUNT,
    SOURCE_OUTLOOK_ACCOUNT,
)

TO_REDACT = {
    CONF_TOKEN,
    CONF_USERNAME,
    # Both contain the email address
    "title",
    "unique_id",
    SOURCE_GOOGLE_ACCOUNT,
    SOURCE_OUTLOOK_ACCOUNT,
    CONF_ACCOUNT_CALENDAR,
    "comments",
    CONF_ICS_URL,
    CONF_CALDAV_USERNAME,
    CONF_CALDAV_PASSWORD,
    CONF_CALDAV_CALENDAR,
    CONF_DUTY_CALENDAR,
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: FireServiceRotaCalendarConfigEntry
) -> dict[str, Any]:
    """The settings, stations, coming schedule and sync state; no tokens or comments."""
    data = entry.runtime_data
    sync = data.sync
    return {
        "entry": async_redact_data(entry.as_dict(), TO_REDACT),
        "stations": [asdict(station) for station in data.stations],
        "availability_codes": [asdict(code) for code in data.codes],
        "schedules": {
            str(membership_id): {
                "last_update_success": coordinator.last_update_success,
                "intervals": [
                    async_redact_data(asdict(interval), TO_REDACT)
                    for interval in coordinator.data or []
                ],
            }
            for membership_id, coordinator in data.coordinators.items()
        },
        "sync": None
        if sync is None
        else {
            "source": sync.source.name,
            "membership_id": sync.membership_id,
            "last_sync": sync.last_sync,
            "last_error": sync.last_error,
            "sent": list(sync.data["sent"].values()),
            "events_in_calendar": sync.mirror.count if sync.mirror else None,
            "events_in_duty_calendar": sync.duty_mirror.count if sync.duty_mirror else None,
            "failed": len(sync.data["failed"]),
        },
    }
