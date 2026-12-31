"""Running hours: how long the unit has been on, for a filter cleaning reminder.

The unit does not report this, so Home Assistant adds up the time between polls.  Time while
Home Assistant is stopped or cannot reach the unit is not counted.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import DaikinLocalCoordinator
from .protocol import F_ONOFF, to_int

STORAGE_VERSION = 1
SAVE_DELAY_SECONDS = 600
# A longer time between two good polls is an outage: what the unit did meanwhile is unknown.
MAX_GAP = timedelta(minutes=3)


def _store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.running_hours.{entry_id}")


async def async_remove_store(hass: HomeAssistant, entry_id: str) -> None:
    await _store(hass, entry_id).async_remove()


class RunningHours:
    """Adds up the on time of one unit and keeps it across restarts."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, coordinator: DaikinLocalCoordinator) -> None:
        self._coordinator = coordinator
        self._store = _store(hass, entry.entry_id)
        self._seconds = 0.0
        self._on_since: datetime | None = None  # last good poll, if the unit was on then
        self._save_pending = False
        self.on_reset: Callable[[], None] | None = None  # set by the sensor

    @property
    def hours(self) -> float:
        return self._seconds / 3600

    async def async_load(self) -> None:
        data = await self._store.async_load() or {}
        self._seconds = float(data.get("seconds", 0))

    @callback
    def async_start(self) -> CALLBACK_TYPE:
        """Count from now on; returns the function that stops the counting."""
        self._handle_update()
        return self._coordinator.async_add_listener(self._handle_update)

    async def async_save(self) -> None:
        await self._store.async_save(self._data_to_save())

    async def async_reset(self) -> None:
        self._seconds = 0.0
        if self._on_since is not None:
            self._on_since = dt_util.utcnow()
        await self.async_save()
        if self.on_reset is not None:
            self.on_reset()

    @callback
    def _data_to_save(self) -> dict[str, Any]:
        self._save_pending = False
        return {"seconds": round(self._seconds)}

    @callback
    def _handle_update(self) -> None:
        if not self._coordinator.last_update_success:
            return
        now = dt_util.utcnow()
        if self._on_since is not None and timedelta(0) < (elapsed := now - self._on_since) <= MAX_GAP:
            self._seconds += elapsed.total_seconds()
            # Every delayed save postpones the pending one, so ask for one at a time.
            if not self._save_pending:
                self._save_pending = True
                self._store.async_delay_save(self._data_to_save, SAVE_DELAY_SECONDS)
        running = to_int((self._coordinator.data or {}).get(F_ONOFF)) == 1
        self._on_since = now if running else None
