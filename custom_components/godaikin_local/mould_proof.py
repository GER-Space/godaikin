"""Simulated mould-proof: dry the indoor coil with the fan after cooling.

When enabled, turning the unit off from Home Assistant while it cools or dries first runs it on
fan-only at the lowest speed for a while.  The previous mode and fan speed are then restored in
the same command that powers the unit off.  This does not use a mould-proof function of the unit.

A shutdown from the remote or the app is only seen by the next poll, when the unit is already off.
Drying it then means switching it back on, so that is a separate option.  Using the remote or the
app during a cycle hands control back to the user.

The unit's own Coil clean program looks like cooling on the LAN; only the cloud tells them apart.  With
cloud sensors enabled, a shutdown that ends Coil clean does not start a run.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Coroutine
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util

from .cloud_coordinator import DaikinCloudCoordinator
from .const import DEFAULT_MOULD_PROOF_MINUTES, DOMAIN, OPT_MOULD_PROOF_MINUTES, OPT_MOULD_PROOF_REMOTE
from .coordinator import DaikinLocalCoordinator
from .protocol import F_MODE, F_ONOFF, MODE_TO_VALUE, to_int

_LOGGER = logging.getLogger(__name__)

STORAGE_VERSION = 1
RETRY_SECONDS = 60
# Scheduled polls that must disagree with a cycle before it is given up; one could be a glitch.
MISMATCHES_BEFORE_END = 2
# A shutdown noticed later than this (unit unreachable, power cut) no longer starts a run.
REMOTE_OFF_MAX_AGE = timedelta(minutes=3)
F_COIL_CLEAN = "Set_CoilCln"  # cloud shadow only
WET_MODES = (MODE_TO_VALUE["cool"], MODE_TO_VALUE["dry"])


def _store(hass: HomeAssistant, entry_id: str) -> Store[dict[str, Any]]:
    return Store(hass, STORAGE_VERSION, f"{DOMAIN}.mould_proof.{entry_id}")


async def async_remove_store(hass: HomeAssistant, entry_id: str) -> None:
    await _store(hass, entry_id).async_remove()


@dataclass(frozen=True, slots=True)
class FanSettings:
    """What the climate entity knows about the fan."""

    restore: dict[str, int] | None  # fields for the current speed; None when unknown
    name: str | None
    drying: dict[str, int]  # fields for the lowest speed


@dataclass(slots=True)
class Cycle:
    """One drying run."""

    ends_at: datetime
    mode: int  # Set_Mode to restore
    fan: dict[str, int]  # fan fields to restore
    fan_mode: str | None  # the same fan speed by name, for display
    # A poll has shown the unit in fan mode.  Until then a mismatch means it ignored the command.
    confirmed: bool = False

    @property
    def restore(self) -> dict[str, int]:
        return {F_MODE: self.mode, **self.fan}


class MouldProof:
    """Owns the enabled flag and the running cycle of one unit."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        coordinator: DaikinLocalCoordinator,
        cloud: DaikinCloudCoordinator | None = None,
    ) -> None:
        self._hass = hass
        self._coordinator = coordinator
        self._cloud = cloud
        self._cloud_seen: dict[str, Any] | None = None  # the last shadow looked at
        self._coil_clean = False
        self._minutes = int(entry.options.get(OPT_MOULD_PROOF_MINUTES, DEFAULT_MOULD_PROOF_MINUTES))
        self._remote = bool(entry.options.get(OPT_MOULD_PROOF_REMOTE, False))
        self._store = _store(hass, entry.entry_id)
        # Serialises power commands with the end of a cycle, so the timer cannot override the user.
        self._lock = asyncio.Lock()
        self._cancel_timer: CALLBACK_TYPE | None = None
        self._mismatches = 0
        self._last_wet: tuple[int, datetime] | None = None  # mode and time of the last wet poll
        self.read_fan: Callable[[], FanSettings] | None = None  # set by the climate entity
        self.enabled = False
        self.cycle: Cycle | None = None

    # ----- lifecycle ------------------------------------------------------------------

    async def async_load(self) -> None:
        """Restore the switch and resume a cycle that was running when Home Assistant stopped."""
        data = await self._store.async_load() or {}
        self.enabled = bool(data.get("enabled"))
        saved = data.get("cycle")
        if saved and (ends_at := dt_util.parse_datetime(saved["ends_at"])) is not None:
            self.cycle = Cycle(
                ends_at=ends_at,
                mode=saved["mode"],
                fan=saved["fan"],
                fan_mode=saved["fan_mode"],
                confirmed=True,  # anything else running by now was started by the user
            )

    @callback
    def async_start(self) -> CALLBACK_TYPE:
        """Watch the unit; returns the function that stops the watching and the timer."""
        remove_listener = self._coordinator.async_add_listener(self._handle_update)
        if self.cycle is not None:
            self._schedule((self.cycle.ends_at - dt_util.utcnow()).total_seconds())

        @callback
        def stop() -> None:
            remove_listener()
            self._clear_timer()

        return stop

    async def _async_save(self) -> None:
        cycle = self.cycle
        await self._store.async_save(
            {
                "enabled": self.enabled,
                "cycle": cycle
                and {
                    "ends_at": cycle.ends_at.isoformat(),
                    "mode": cycle.mode,
                    "fan": cycle.fan,
                    "fan_mode": cycle.fan_mode,
                },
            }
        )

    # ----- commands -------------------------------------------------------------------

    async def async_set_enabled(self, enabled: bool) -> None:
        async with self._lock:
            if not enabled and self.cycle is not None:
                await self._async_power_off(self.cycle, {})
            self.enabled = enabled
            await self._async_save()

    async def async_turn_on(self, payload: dict[str, Any]) -> None:
        """Power on; during a cycle this also puts the previous mode and fan speed back."""
        async with self._lock:
            restore = self.cycle.restore if self.cycle is not None else {}
            await self._coordinator.async_set({**restore, **payload})
            if self.cycle is not None:
                await self._async_end()

    async def async_turn_off(self, payload: dict[str, Any]) -> None:
        """Power off, drying the coil first when enabled.  Off during a cycle is really off."""
        async with self._lock:
            if self.cycle is not None:
                await self._async_power_off(self.cycle, payload)
                return
            state = self._coordinator.data or {}
            mode = to_int(state.get(F_MODE))
            running = to_int(state.get(F_ONOFF)) == 1
            self._track_coil_clean(state)
            dry = self.enabled and running and not self._coil_clean
            if not (dry and mode in WET_MODES and await self._async_begin(mode, payload)):
                await self._coordinator.async_set(payload)

    async def async_set_fan(self, fan: dict[str, int], fan_mode: str) -> bool:
        """Remember a fan speed chosen during a cycle; False when no cycle is running."""
        async with self._lock:
            if self.cycle is None:
                return False
            self.cycle.fan, self.cycle.fan_mode = fan, fan_mode
            await self._async_save()
            return True

    # ----- cycle ------------------------------------------------------------------------

    async def _async_begin(self, mode: int, payload: dict[str, Any]) -> bool:
        """Start drying; False when the fan speed could not be restored afterwards."""
        fan = self.read_fan() if self.read_fan is not None else None
        if fan is None or fan.restore is None:
            return False
        cycle = Cycle(dt_util.utcnow() + timedelta(minutes=self._minutes), mode, fan.restore, fan.name)
        # Saved before sending, so a restart in between cannot leave the fan running for good.
        self.cycle = cycle
        self._mismatches = 0
        await self._async_save()
        command = {**payload, F_ONOFF: 1, F_MODE: MODE_TO_VALUE["fan"], **fan.drying}
        try:
            await self._coordinator.async_set(command)
        except HomeAssistantError:
            # The unit may have applied it even though the reply was lost: make sure it goes off.
            _LOGGER.warning("Could not start the mould-proof run; turning the unit off instead")
            await self._async_power_off(cycle, payload)
            return True
        self._schedule((cycle.ends_at - dt_util.utcnow()).total_seconds())
        return True

    async def _async_remote_off(self, mode: int) -> None:
        """Dry a unit that was switched off from the remote or the app."""
        async with self._lock:
            state = self._coordinator.data or {}
            if not self.enabled or self.cycle is not None or to_int(state.get(F_ONOFF)) != 0:
                return
            try:
                await self._async_begin(mode, {})
            except HomeAssistantError as err:
                _LOGGER.warning("Could not reach the unit after a failed mould-proof start: %s", err)

    async def _async_power_off(self, cycle: Cycle, payload: dict[str, Any]) -> None:
        """Restore the settings and power off in one command, so the unit never cools in between."""
        try:
            await self._coordinator.async_set({**cycle.restore, **payload, F_ONOFF: 0})
        except HomeAssistantError:
            self._schedule(RETRY_SECONDS)
            raise
        await self._async_end()

    async def _async_end(self) -> None:
        self._clear_timer()
        self.cycle = None
        await self._async_save()
        self._coordinator.async_update_listeners()

    @callback
    def _clear_timer(self) -> None:
        if self._cancel_timer is not None:
            self._cancel_timer()
            self._cancel_timer = None

    @callback
    def _schedule(
        self, seconds: float, action: Callable[[datetime], Coroutine[Any, Any, None]] | None = None
    ) -> None:
        self._clear_timer()
        self._cancel_timer = async_call_later(self._hass, max(0.0, seconds), action or self._async_timer)

    async def _async_timer(self, _now: datetime) -> None:
        self._cancel_timer = None
        cycle = self.cycle
        async with self._lock:
            if cycle is None or self.cycle is not cycle:
                return  # the user got there first
            # Look before switching off: someone may have taken over since the last poll.
            await self._coordinator.async_refresh()
            if not self._coordinator.last_update_success:
                self._schedule(RETRY_SECONDS)
                return
            await self._async_finish(cycle)

    async def _async_finish(self, cycle: Cycle) -> None:
        state = self._coordinator.data or {}
        running = to_int(state.get(F_ONOFF)) == 1
        if running and cycle.confirmed and not self._is_drying(state):
            _LOGGER.debug("Unit was put in another mode during the mould-proof run; leaving it alone")
            await self._async_end()
            return
        try:
            await self._async_power_off(cycle, {})
        except HomeAssistantError as err:
            _LOGGER.warning("Could not end the mould-proof run, retrying in %s s: %s", RETRY_SECONDS, err)

    @staticmethod
    def _is_drying(state: dict[str, Any]) -> bool:
        return to_int(state.get(F_ONOFF)) == 1 and to_int(state.get(F_MODE)) == MODE_TO_VALUE["fan"]

    @callback
    def _handle_update(self) -> None:
        """Notice what the remote or the app did, or that the unit ignored the fan command."""
        # Updates while a command is in flight are our own optimistic state or may be stale.
        if self._lock.locked():
            self._last_wet = None  # whatever the unit does next is our doing
            return
        if not self._coordinator.last_update_success:
            return
        self._track_coil_clean(self._coordinator.data or {})
        if self.cycle is None:
            self._watch_for_remote_off(self._coordinator.data or {})
            return
        self._last_wet = None
        if self._is_drying(self._coordinator.data or {}):
            self.cycle.confirmed = True
            self._mismatches = 0
            return
        self._mismatches += 1
        if self._mismatches >= MISMATCHES_BEFORE_END:
            self._mismatches = 0
            self._schedule(0)

    @callback
    def _track_coil_clean(self, state: dict[str, Any]) -> None:
        """Remember that the running unit is in Coil clean until it stops or the cloud says otherwise.

        Each shadow counts once: it can be many minutes old, and must not mark a later cooling session.
        """
        running = to_int(state.get(F_ONOFF)) == 1
        if not running:
            self._coil_clean = False
        shadow = self._cloud.data if self._cloud is not None else None
        if shadow is None or shadow is self._cloud_seen:
            return
        self._cloud_seen = shadow
        if running and to_int(shadow.get(F_ONOFF)) == 1:
            self._coil_clean = to_int(shadow.get(F_COIL_CLEAN)) == 1

    @callback
    def _watch_for_remote_off(self, state: dict[str, Any]) -> None:
        now = dt_util.utcnow()
        last, self._last_wet = self._last_wet, None
        running = to_int(state.get(F_ONOFF))
        mode = to_int(state.get(F_MODE))
        if running == 1 and mode in WET_MODES:
            if not self._coil_clean:
                self._last_wet = (mode, now)
        elif running == 0 and last is not None and self.enabled and self._remote:
            wet_mode, seen = last
            if now - seen > REMOTE_OFF_MAX_AGE:
                return

            async def start(_now: datetime) -> None:
                self._cancel_timer = None
                await self._async_remote_off(wet_mode)

            self._schedule(0, start)
