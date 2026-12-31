"""GO DAIKIN: LAN control of Daikin Malaysia/Singapore/Indonesia Wi-Fi air conditioners.

Control is LAN-only.  The cloud is contacted during setup to obtain each unit's local key
and, only if the user opts in, polled for sensor values the unit does not expose locally.
See docs/PROTOCOL.md for how the protocol was recovered.
"""

from __future__ import annotations

from dataclasses import dataclass

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.core import HomeAssistant

from .cloud_coordinator import DaikinCloudCoordinator
from .const import (
    CONF_CLOUD_REFRESH_TOKEN,
    CONF_CLOUD_SUBJECT,
    CONF_THING_NAME,
    CONF_UNIT_KEY,
    DEFAULT_CLOUD_INTERVAL,
    DEFAULT_PORT,
    OPT_CLOUD,
    OPT_CLOUD_INTERVAL,
)
from .coordinator import DaikinLocalCoordinator
from .mould_proof import MouldProof
from .mould_proof import async_remove_store as async_remove_mould_proof_store
from .protocol import DaikinLocalUnit
from .running_hours import RunningHours
from .running_hours import async_remove_store as async_remove_running_hours_store

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CLIMATE,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
]


@dataclass(slots=True)
class RuntimeData:
    local: DaikinLocalCoordinator
    mould_proof: MouldProof
    running_hours: RunningHours
    cloud: DaikinCloudCoordinator | None = None


type DaikinConfigEntry = ConfigEntry[RuntimeData]


def cloud_enabled(entry: ConfigEntry) -> bool:
    return bool(entry.options.get(OPT_CLOUD)) and bool(
        entry.data.get(CONF_CLOUD_REFRESH_TOKEN) and entry.data.get(CONF_CLOUD_SUBJECT)
    )


async def async_setup_entry(hass: HomeAssistant, entry: DaikinConfigEntry) -> bool:
    unit = DaikinLocalUnit(
        host=entry.data[CONF_HOST],
        thing_name=entry.data[CONF_THING_NAME],
        unit_key=entry.data[CONF_UNIT_KEY],
        port=entry.data.get(CONF_PORT, DEFAULT_PORT),
    )
    local = DaikinLocalCoordinator(hass, entry, unit)
    await local.async_config_entry_first_refresh()

    cloud: DaikinCloudCoordinator | None = None
    if cloud_enabled(entry):
        cloud = DaikinCloudCoordinator(
            hass, entry, int(entry.options.get(OPT_CLOUD_INTERVAL, DEFAULT_CLOUD_INTERVAL))
        )
        # Cloud is optional: a failure here must not take the local control down.
        await cloud.async_refresh()

    mould_proof = MouldProof(hass, entry, local)
    await mould_proof.async_load()

    running_hours = RunningHours(hass, entry, local)
    await running_hours.async_load()
    # Before the platforms, so that the sensor shows a total that includes the latest poll.
    entry.async_on_unload(running_hours.async_start())

    entry.runtime_data = RuntimeData(
        local=local, mould_proof=mould_proof, running_hours=running_hours, cloud=cloud
    )
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(mould_proof.async_start())
    # Options (features, cloud sensors) change entity shape: reload on change.
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def _async_options_updated(hass: HomeAssistant, entry: DaikinConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: DaikinConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.running_hours.async_save()
    return unloaded


async def async_remove_entry(hass: HomeAssistant, entry: DaikinConfigEntry) -> None:
    await async_remove_mould_proof_store(hass, entry.entry_id)
    await async_remove_running_hours_store(hass, entry.entry_id)
