"""Switch entities: the ioniser (Set_Ion), eco+, automatic coil clean and the simulated mould-proof."""

from __future__ import annotations

import time
from typing import Any

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import DaikinConfigEntry
from .cloud_coordinator import DaikinCloudCoordinator
from .const import CONF_THING_NAME
from .coordinator import DaikinLocalCoordinator
from .entity import DaikinCloudEntity, DaikinLocalEntity
from .mould_proof import MouldProof
from .protocol import F_ION, F_ONOFF, to_int

# Coordinator-based platform: entity updates are serialised by the coordinator.
PARALLEL_UPDATES = 0

# Cloud shadow only: the unit accepts these over the LAN, but leaves them out of its local status.
F_AUTO_COIL_CLEAN = "Set_ACoilCln"
F_AUTO_COIL_CLEAN_SUPPORTED = "Ena_ACoilCln"
F_ECO = "Set_Ecoplus"
F_ECO_SUPPORTED = "Ena_Ecoplus"
CLOUD_SETTLE_SECONDS = 15  # time for the unit to report a change to the cloud


async def async_setup_entry(hass: HomeAssistant, entry: DaikinConfigEntry, add: AddEntitiesCallback) -> None:
    data = entry.runtime_data
    thing_name = entry.data[CONF_THING_NAME]
    entities: list[SwitchEntity] = [
        DaikinIonSwitch(data.local, thing_name),
        DaikinMouldProofSwitch(data.local, thing_name, data.mould_proof),
    ]
    if (cloud := data.cloud) is not None:
        shadow = cloud.data or {}
        if to_int(shadow.get(F_AUTO_COIL_CLEAN_SUPPORTED)) == 1:
            entities.append(DaikinAutoCoilCleanSwitch(cloud, data.local, thing_name))
        if to_int(shadow.get(F_ECO_SUPPORTED)) == 1:
            entities.append(DaikinEcoSwitch(cloud, data.local, thing_name))
    add(entities)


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


class DaikinCloudReadSwitch(DaikinCloudEntity, SwitchEntity):
    """A setting that is sent over the LAN and read back from the cloud."""

    _attr_device_class = SwitchDeviceClass.SWITCH
    _field: str

    def __init__(
        self, coordinator: DaikinCloudCoordinator, local: DaikinLocalCoordinator, thing_name: str, key: str
    ) -> None:
        super().__init__(coordinator, thing_name, key)
        self._local = local
        self._commanded: bool | None = None  # shown until a cloud reading newer than the command
        self._trust_cloud_after = 0.0

    @property
    def is_on(self) -> bool | None:
        if self._commanded is not None:
            return self._commanded
        value = to_int(self.shadow.get(self._field))
        return None if value is None else value == 1

    @callback
    def _handle_coordinator_update(self) -> None:
        if self.coordinator.fresh_state(after=self._trust_cloud_after) is not None:
            self._commanded = None
        super()._handle_coordinator_update()

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._async_command(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._async_command(False)

    async def _async_command(self, on: bool) -> None:
        await self._local.async_set({self._field: int(on)})
        self._commanded = on
        self._trust_cloud_after = time.monotonic() + CLOUD_SETTLE_SECONDS
        self.async_write_ha_state()


class DaikinAutoCoilCleanSwitch(DaikinCloudReadSwitch):
    """The unit's own drying run after every shutdown."""

    _attr_translation_key = "auto_coil_clean"
    _attr_entity_category = EntityCategory.CONFIG
    _field = F_AUTO_COIL_CLEAN

    def __init__(
        self, coordinator: DaikinCloudCoordinator, local: DaikinLocalCoordinator, thing_name: str
    ) -> None:
        super().__init__(coordinator, local, thing_name, "auto_coil_clean")


class DaikinEcoSwitch(DaikinCloudReadSwitch):
    """The app's eco+ button.  The app accepts it only while the unit is on."""

    _attr_translation_key = "eco"
    _field = F_ECO

    def __init__(
        self, coordinator: DaikinCloudCoordinator, local: DaikinLocalCoordinator, thing_name: str
    ) -> None:
        super().__init__(coordinator, local, thing_name, "eco")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        # Follow the unit being turned on and off without waiting for the cloud.
        self.async_on_remove(self._local.async_add_listener(self.async_write_ha_state))

    @property
    def available(self) -> bool:
        return (
            super().available
            and self._local.last_update_success
            and to_int((self._local.data or {}).get(F_ONOFF)) == 1
        )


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
