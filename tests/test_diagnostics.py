"""Tests for the diagnostics."""

from __future__ import annotations

from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.fireservicerota_calendar.diagnostics import (
    async_get_config_entry_diagnostics,
)


async def test_diagnostics_redact_tokens(
    hass: HomeAssistant, loaded_entry: MockConfigEntry
) -> None:
    """Tokens, the user name and comments are left out."""
    result = await async_get_config_entry_diagnostics(hass, loaded_entry)

    assert result["entry"]["data"]["token"] == "**REDACTED**"
    assert result["entry"]["data"]["username"] == "**REDACTED**"
    assert "access-1" not in str(result)
    assert "Werk" not in str(result)
    assert result["stations"] == [{"membership_id": 7, "name": "Kazerne Noord"}]
    assert len(result["schedules"]["7"]["intervals"]) == 4
    assert result["sync"] is None
