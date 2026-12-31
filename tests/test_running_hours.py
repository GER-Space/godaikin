"""Running hours: counting between polls, outages, restarts and the reset button."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.godaikin_local.protocol import DaikinLocalError

SENSOR = "sensor.office_ac_running_hours"
BUTTON = "button.office_ac_reset_running_hours"


async def _poll(hass: HomeAssistant, freezer: FrozenDateTimeFactory, times: int, seconds: int = 60) -> None:
    for _ in range(times):
        freezer.tick(timedelta(seconds=seconds))
        async_fire_time_changed(hass)
        await hass.async_block_till_done()


def _hours(hass: HomeAssistant) -> float:
    return float(hass.states.get(SENSOR).state)


async def test_counts_while_on(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    status: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    assert _hours(hass) == 0
    await _poll(hass, freezer, 61)
    assert _hours(hass) == pytest.approx(1.0)
    status["Set_OnOff"] = 0
    await _poll(hass, freezer, 1)
    before = _hours(hass)
    await _poll(hass, freezer, 60)
    assert _hours(hass) == before


async def test_outage_is_not_counted(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    mock_unit: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    mock_unit.async_get_status.side_effect = DaikinLocalError("gone")
    await _poll(hass, freezer, 60)
    assert _hours(hass) == 0  # still shown while the unit is unreachable
    mock_unit.async_get_status.side_effect = None
    await _poll(hass, freezer, 2)
    assert _hours(hass) == 0


async def test_reset_and_reload(
    hass: HomeAssistant, setup_entry: MockConfigEntry, freezer: FrozenDateTimeFactory
) -> None:
    await _poll(hass, freezer, 61)
    assert await hass.config_entries.async_reload(setup_entry.entry_id)
    await hass.async_block_till_done()
    assert _hours(hass) == pytest.approx(1.0)
    await hass.services.async_call("button", "press", {"entity_id": BUTTON}, blocking=True)
    assert _hours(hass) == 0


async def test_total_is_saved_and_removed_with_the_entry(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    hass_storage: dict[str, Any],
    freezer: FrozenDateTimeFactory,
) -> None:
    key = f"godaikin_local.running_hours.{setup_entry.entry_id}"
    await _poll(hass, freezer, 15)
    assert hass_storage[key]["data"]["seconds"] >= 600
    await hass.config_entries.async_remove(setup_entry.entry_id)
    await hass.async_block_till_done()
    assert key not in hass_storage
