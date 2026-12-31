"""Switch entities: the ioniser (Set_Ion) and the simulated mould-proof."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import DaikinConfigEntry
from .const import CONF_THING_NAME
from .coordinator import DaikinLocalCoordinator
from .entity import DaikinLocalEntity
from .mould_proof import MouldProof
from .protocol import F_ION, to_int

# Coordinator-based platform: entity updates are serialised by the coordinator.
PARALLEL_UPDATES = 0


async def async_setup_entry(hass: HomeAssistant, entry: DaikinConfigEntry, add: AddEntitiesCallback) -> None:
    data = entry.runtime_data
    thing_name = entry.data[CONF_THING_NAME]
    add(
        [
            DaikinIonSwitch(data.local, thing_name),
            DaikinMouldProofSwitch(data.local, thing_name, data.mould_proof),
        ]
    )


class DaikinIonSwitch(DaikinLocalEntity, SwitchEntity):
    _attr_translation_key = "ioniser"
    _attr_device_class = SwitchDeviceClass.SWITCH
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: DaikinLocalCoordinator, thing_name: str) -> None:
        super().__init__(coordinator, thing_name, "ion")

    @property
    def available(self) -> bool:
        return super().available and F_ION in self.state_doc

    @property
    def is_on(self) -> bool | None:
        value = to_int(self.state_doc.get(F_ION))
        return None if value is None else value == 1

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set({F_ION: 1})

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set({F_ION: 0})


class DaikinMouldProofSwitch(DaikinLocalEntity, SwitchEntity):
    """Whether to dry the coil with the fan after cooling.  On means enabled, not running."""

    _attr_translation_key = "mould_proof"
    _attr_device_class = SwitchDeviceClass.SWITCH
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator: DaikinLocalCoordinator, thing_name: str, mould_proof: MouldProof) -> None:
        super().__init__(coordinator, thing_name, "mould_proof")
        self._mould_proof = mould_proof

    @property
    def is_on(self) -> bool:
        return self._mould_proof.enabled

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        cycle = self._mould_proof.cycle
        return {"running": cycle is not None, "ends_at": cycle.ends_at.isoformat() if cycle else None}

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._mould_proof.async_set_enabled(True)
        self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._mould_proof.async_set_enabled(False)
        self.async_write_ha_state()
