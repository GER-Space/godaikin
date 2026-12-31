"""Button entity: start the running hours again, for example after cleaning the filter."""

from __future__ import annotations

from homeassistant.components.button import ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import DaikinConfigEntry
from .const import CONF_THING_NAME
from .coordinator import DaikinLocalCoordinator
from .entity import DaikinLocalEntity
from .running_hours import RunningHours

# Coordinator-based platform: entity updates are serialised by the coordinator.
PARALLEL_UPDATES = 0


async def async_setup_entry(hass: HomeAssistant, entry: DaikinConfigEntry, add: AddEntitiesCallback) -> None:
    data = entry.runtime_data
    add([DaikinResetRunningHoursButton(data.local, entry.data[CONF_THING_NAME], data.running_hours)])


class DaikinResetRunningHoursButton(DaikinLocalEntity, ButtonEntity):
    _attr_translation_key = "reset_running_hours"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(
        self, coordinator: DaikinLocalCoordinator, thing_name: str, running_hours: RunningHours
    ) -> None:
        super().__init__(coordinator, thing_name, "reset_running_hours")
        self._running_hours = running_hours

    @property
    def available(self) -> bool:
        return True  # the counter lives in Home Assistant, not in the unit

    async def async_press(self) -> None:
        await self._running_hours.async_reset()
