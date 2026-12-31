"""Simulated mould-proof: the fan run after a shutdown, and everything that can interrupt it."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from unittest.mock import MagicMock

import pytest
from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry, async_fire_time_changed

from custom_components.godaikin_local.const import (
    CONF_CLOUD_REFRESH_TOKEN,
    CONF_CLOUD_SUBJECT,
    OPT_CLOUD,
    OPT_MOULD_PROOF_MINUTES,
    OPT_MOULD_PROOF_REMOTE,
)
from custom_components.godaikin_local.mould_proof import RETRY_SECONDS
from custom_components.godaikin_local.protocol import DaikinLocalError

from .conftest import CLOUD_SHADOW, SUBJECT, THING

CLIMATE = "climate.office_ac"
SWITCH = "switch.office_ac_mould_proof"
DRYING = {"Set_OnOff": 1, "Set_Mode": 2, "Set_Fan": 2}
RESTORED_OFF = {"Set_OnOff": 0, "Set_Mode": 1, "Set_Fan": 4}


async def _call(hass: HomeAssistant, entity_id: str, service: str, **data: Any) -> None:
    domain = entity_id.split(".", maxsplit=1)[0]
    await hass.services.async_call(domain, service, {"entity_id": entity_id, **data}, blocking=True)
    await hass.async_block_till_done()


async def _advance(hass: HomeAssistant, freezer: FrozenDateTimeFactory, seconds: float) -> None:
    freezer.tick(timedelta(seconds=seconds))
    async_fire_time_changed(hass)
    await hass.async_block_till_done()


def _running(hass: HomeAssistant) -> bool:
    return bool(hass.states.get(SWITCH).attributes["running"])


@pytest.fixture
async def drying(
    hass: HomeAssistant, freezer: FrozenDateTimeFactory, setup_entry: MockConfigEntry, mock_unit: MagicMock
) -> MagicMock:
    """A unit that was cooling and is now in its fan run.

    The clock is frozen first: a timer started on the real clock would be overdue on the frozen one.
    """
    await _call(hass, SWITCH, "turn_on")
    await _call(hass, CLIMATE, "turn_off")
    mock_unit.async_set_status.assert_awaited_once_with(DRYING)
    mock_unit.async_set_status.reset_mock()
    return mock_unit


async def test_disabled_by_default(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_unit: MagicMock
) -> None:
    assert hass.states.get(SWITCH).state == "off"
    await _call(hass, CLIMATE, "turn_off")
    mock_unit.async_set_status.assert_awaited_once_with({"Set_OnOff": 0})


@pytest.mark.parametrize("change", [{"Set_Mode": 2}, {"Set_OnOff": 0}, {"Set_Fan": None}])
async def test_no_run_when_not_applicable(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_unit: MagicMock,
    status: dict[str, Any],
    change: dict[str, Any],
) -> None:
    status.update(change)
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    await _call(hass, SWITCH, "turn_on")
    await _call(hass, CLIMATE, "turn_off")
    mock_unit.async_set_status.assert_awaited_once_with({"Set_OnOff": 0})
    assert not _running(hass)


async def test_full_run(hass: HomeAssistant, drying: MagicMock, freezer: FrozenDateTimeFactory) -> None:
    state = hass.states.get(CLIMATE)
    assert state.state == "off"
    assert state.attributes["fan_mode"] == "medium"  # the speed that will be restored
    assert _running(hass)
    await _advance(hass, freezer, 59 * 60)
    drying.async_set_status.assert_not_awaited()
    await _advance(hass, freezer, 61)
    drying.async_set_status.assert_awaited_once_with(RESTORED_OFF)
    assert not _running(hass)
    assert hass.states.get(CLIMATE).state == "off"


async def test_set_temperature_off_starts_run(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_unit: MagicMock
) -> None:
    await _call(hass, SWITCH, "turn_on")
    await _call(hass, CLIMATE, "set_temperature", temperature=24, hvac_mode="off")
    mock_unit.async_set_status.assert_awaited_once_with({**DRYING, "Set_Temp": 24})


async def test_ambiguous_fan_speed_is_restored_by_code(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_unit: MagicMock, status: dict[str, Any]
) -> None:
    hass.config_entries.async_update_entry(config_entry, data={**config_entry.data, "five_speed_fan": True})
    status["Set_Fan"] = 8  # level 4 or 5: the adapter does not say
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    await _call(hass, SWITCH, "turn_on")
    await _call(hass, CLIMATE, "turn_off")
    mock_unit.async_set_status.assert_awaited_with({**DRYING, "Set_FanExtend": 0})
    await _call(hass, CLIMATE, "turn_off")
    mock_unit.async_set_status.assert_awaited_with({"Set_OnOff": 0, "Set_Mode": 1, "Set_Fan": 8})


@pytest.mark.parametrize(
    ("entity_id", "service", "data", "expected"),
    [
        (CLIMATE, "turn_on", {}, {"Set_OnOff": 1, "Set_Mode": 1, "Set_Fan": 4}),
        (CLIMATE, "set_hvac_mode", {"hvac_mode": "dry"}, {"Set_OnOff": 1, "Set_Mode": 4, "Set_Fan": 4}),
        (
            CLIMATE,
            "set_temperature",
            {"hvac_mode": "cool", "temperature": 23},
            {"Set_OnOff": 1, "Set_Mode": 1, "Set_Fan": 4, "Set_Temp": 23},
        ),
        (CLIMATE, "turn_off", {}, RESTORED_OFF),  # off during the run is really off
        (SWITCH, "turn_off", {}, RESTORED_OFF),
    ],
)
async def test_interrupted_from_home_assistant(
    hass: HomeAssistant,
    drying: MagicMock,
    freezer: FrozenDateTimeFactory,
    entity_id: str,
    service: str,
    data: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    await _call(hass, entity_id, service, **data)
    drying.async_set_status.assert_awaited_once_with(expected)
    assert not _running(hass)
    await _advance(hass, freezer, 2 * 3600)
    drying.async_set_status.assert_awaited_once()  # the timer is gone


async def test_fan_speed_chosen_during_run(hass: HomeAssistant, drying: MagicMock) -> None:
    await _call(hass, CLIMATE, "set_fan_mode", fan_mode="high")
    drying.async_set_status.assert_not_awaited()
    assert hass.states.get(CLIMATE).attributes["fan_mode"] == "high"
    await _call(hass, CLIMATE, "turn_on")
    drying.async_set_status.assert_awaited_once_with({"Set_OnOff": 1, "Set_Mode": 1, "Set_Fan": 8})


async def test_remote_takes_over(
    hass: HomeAssistant, drying: MagicMock, freezer: FrozenDateTimeFactory, status: dict[str, Any]
) -> None:
    await _advance(hass, freezer, 40)
    status.update({"Set_Mode": 1, "Set_Fan": 8})  # cooling again, from the remote
    for _ in range(4):
        await _advance(hass, freezer, 31)
    assert not _running(hass)
    assert hass.states.get(CLIMATE).state == "cool"
    await _advance(hass, freezer, 2 * 3600)
    drying.async_set_status.assert_not_awaited()  # never switched off behind the user's back


async def test_remote_turns_off(
    hass: HomeAssistant, drying: MagicMock, freezer: FrozenDateTimeFactory, status: dict[str, Any]
) -> None:
    await _advance(hass, freezer, 40)
    status["Set_OnOff"] = 0
    for _ in range(4):
        await _advance(hass, freezer, 31)
    drying.async_set_status.assert_awaited_once_with(RESTORED_OFF)
    assert not _running(hass)


async def test_unit_ignores_fan_mode(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    mock_unit: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    """The user asked for off, so a unit that keeps cooling must be switched off."""
    mock_unit.async_set_status.side_effect = None
    await _call(hass, SWITCH, "turn_on")
    await _call(hass, CLIMATE, "turn_off")
    for _ in range(4):
        await _advance(hass, freezer, 31)
    mock_unit.async_set_status.assert_awaited_with(RESTORED_OFF)
    assert not _running(hass)


async def test_start_failure_turns_off(
    hass: HomeAssistant, setup_entry: MockConfigEntry, mock_unit: MagicMock
) -> None:
    await _call(hass, SWITCH, "turn_on")
    mock_unit.async_set_status.side_effect = [DaikinLocalError("no data"), {}]
    await _call(hass, CLIMATE, "turn_off")
    mock_unit.async_set_status.assert_awaited_with(RESTORED_OFF)
    assert not _running(hass)


async def test_failures_are_retried(
    hass: HomeAssistant, drying: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    apply = drying.async_set_status.side_effect
    drying.async_set_status.side_effect = DaikinLocalError("no data")
    with pytest.raises(HomeAssistantError):
        await _call(hass, CLIMATE, "turn_off")
    assert _running(hass)
    await _advance(hass, freezer, RETRY_SECONDS + 1)  # command fails again
    assert _running(hass)

    drying.async_get_status.side_effect = OSError("unreachable")
    await _advance(hass, freezer, RETRY_SECONDS + 1)  # now the status read fails too
    drying.async_get_status.side_effect = None
    drying.async_set_status.side_effect = apply
    await _advance(hass, freezer, RETRY_SECONDS + 1)
    drying.async_set_status.assert_awaited_with(RESTORED_OFF)
    assert not _running(hass)


async def test_survives_reload(
    hass: HomeAssistant, setup_entry: MockConfigEntry, drying: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    assert await hass.config_entries.async_unload(setup_entry.entry_id)
    await _advance(hass, freezer, 2 * 3600)
    drying.async_set_status.assert_not_awaited()
    assert await hass.config_entries.async_setup(setup_entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get(SWITCH).state == "on"
    await _advance(hass, freezer, 1)
    drying.async_set_status.assert_awaited_once_with(RESTORED_OFF)


async def test_duration_option(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_unit: MagicMock,
    freezer: FrozenDateTimeFactory,
) -> None:
    hass.config_entries.async_update_entry(config_entry, options={OPT_MOULD_PROOF_MINUTES: 5})
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    await _call(hass, SWITCH, "turn_on")
    await _call(hass, CLIMATE, "turn_off")
    await _advance(hass, freezer, 5 * 60 + 1)
    mock_unit.async_set_status.assert_awaited_with(RESTORED_OFF)


async def test_removing_the_entry_removes_its_storage(
    hass: HomeAssistant, setup_entry: MockConfigEntry, hass_storage: dict[str, Any]
) -> None:
    await _call(hass, SWITCH, "turn_on")
    key = f"godaikin_local.mould_proof.{setup_entry.entry_id}"
    assert hass_storage[key]["data"]["enabled"] is True
    assert await hass.config_entries.async_remove(setup_entry.entry_id)
    await hass.async_block_till_done()
    assert key not in hass_storage


@pytest.fixture
async def remote_entry(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_unit: MagicMock, freezer: FrozenDateTimeFactory
) -> MockConfigEntry:
    """A cooling unit with drying after a remote shutdown enabled, polled once."""
    hass.config_entries.async_update_entry(config_entry, options={OPT_MOULD_PROOF_REMOTE: True})
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    await _call(hass, SWITCH, "turn_on")
    await _advance(hass, freezer, 31)
    return config_entry


async def _poll(hass: HomeAssistant, freezer: FrozenDateTimeFactory) -> None:
    await _advance(hass, freezer, 31)
    await _advance(hass, freezer, 1)


@pytest.mark.usefixtures("remote_entry")
async def test_remote_off_starts_run(
    hass: HomeAssistant, mock_unit: MagicMock, freezer: FrozenDateTimeFactory, status: dict[str, Any]
) -> None:
    status["Set_OnOff"] = 0
    await _poll(hass, freezer)
    mock_unit.async_set_status.assert_awaited_once_with(DRYING)
    assert _running(hass)
    assert hass.states.get(CLIMATE).state == "off"

    status["Set_OnOff"] = 0  # off again: this time it stays off
    for _ in range(6):
        await _poll(hass, freezer)
    assert mock_unit.async_set_status.await_count == 2
    mock_unit.async_set_status.assert_awaited_with(RESTORED_OFF)
    assert not _running(hass)


@pytest.mark.usefixtures("remote_entry")
async def test_remote_off_after_full_run_does_not_loop(
    hass: HomeAssistant, mock_unit: MagicMock, freezer: FrozenDateTimeFactory, status: dict[str, Any]
) -> None:
    status["Set_OnOff"] = 0
    await _poll(hass, freezer)
    await _advance(hass, freezer, 3601)
    for _ in range(4):
        await _poll(hass, freezer)
    assert [c.args[0] for c in mock_unit.async_set_status.await_args_list] == [DRYING, RESTORED_OFF]


@pytest.mark.usefixtures("remote_entry")
async def test_remote_off_from_fan_mode_or_when_disabled(
    hass: HomeAssistant, mock_unit: MagicMock, freezer: FrozenDateTimeFactory, status: dict[str, Any]
) -> None:
    status["Set_Mode"] = 2
    await _poll(hass, freezer)
    status["Set_OnOff"] = 0
    await _poll(hass, freezer)
    status.update({"Set_OnOff": 1, "Set_Mode": 1})
    await _poll(hass, freezer)
    await _call(hass, SWITCH, "turn_off")
    await _poll(hass, freezer)
    status["Set_OnOff"] = 0
    await _poll(hass, freezer)
    mock_unit.async_set_status.assert_not_awaited()


@pytest.mark.usefixtures("remote_entry")
async def test_shutdown_noticed_too_late(
    hass: HomeAssistant, mock_unit: MagicMock, freezer: FrozenDateTimeFactory, status: dict[str, Any]
) -> None:
    mock_unit.async_get_status.side_effect = OSError("unreachable")
    for _ in range(8):
        await _poll(hass, freezer)
    mock_unit.async_get_status.side_effect = None
    status["Set_OnOff"] = 0
    for _ in range(2):
        await _poll(hass, freezer)
    mock_unit.async_set_status.assert_not_awaited()


@pytest.mark.usefixtures("remote_entry")
async def test_remote_start_failure(
    hass: HomeAssistant, mock_unit: MagicMock, freezer: FrozenDateTimeFactory, status: dict[str, Any]
) -> None:
    apply = mock_unit.async_set_status.side_effect
    mock_unit.async_set_status.side_effect = DaikinLocalError("no data")
    status["Set_OnOff"] = 0
    await _poll(hass, freezer)
    mock_unit.async_set_status.side_effect = apply
    for _ in range(4):
        await _poll(hass, freezer)
    mock_unit.async_set_status.assert_awaited_with(RESTORED_OFF)
    assert not _running(hass)


async def test_remote_off_ignored_by_default(
    hass: HomeAssistant,
    setup_entry: MockConfigEntry,
    mock_unit: MagicMock,
    freezer: FrozenDateTimeFactory,
    status: dict[str, Any],
) -> None:
    await _call(hass, SWITCH, "turn_on")
    await _poll(hass, freezer)
    status["Set_OnOff"] = 0
    await _poll(hass, freezer)
    mock_unit.async_set_status.assert_not_awaited()


@pytest.fixture
async def coil_clean_entry(
    hass: HomeAssistant,
    freezer: FrozenDateTimeFactory,
    config_entry: MockConfigEntry,
    mock_unit: MagicMock,
    mock_cloud_api: MagicMock,
) -> MockConfigEntry:
    """A unit in Coil clean, with cloud sensors and drying after a remote shutdown enabled."""
    _set_shadow(mock_cloud_api, Set_OnOff=1, Set_CoilCln=1)
    hass.config_entries.async_update_entry(
        config_entry,
        data={**config_entry.data, CONF_CLOUD_REFRESH_TOKEN: "rt-1", CONF_CLOUD_SUBJECT: SUBJECT},
        options={OPT_CLOUD: True, OPT_MOULD_PROOF_REMOTE: True},
    )
    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()
    await _call(hass, SWITCH, "turn_on")
    await _poll(hass, freezer)
    return config_entry


def _set_shadow(api: MagicMock, **fields: int) -> None:
    api.async_get_shadows.return_value = {THING: {**CLOUD_SHADOW, **fields}}


@pytest.mark.usefixtures("coil_clean_entry")
async def test_end_of_coil_clean_does_not_start_run(
    hass: HomeAssistant, mock_unit: MagicMock, freezer: FrozenDateTimeFactory, status: dict[str, Any]
) -> None:
    status["Set_OnOff"] = 0
    await _poll(hass, freezer)
    mock_unit.async_set_status.assert_not_awaited()

    # Normal cooling before the next cloud poll: the old shadow no longer counts.
    status["Set_OnOff"] = 1
    await _poll(hass, freezer)
    status["Set_OnOff"] = 0
    await _poll(hass, freezer)
    mock_unit.async_set_status.assert_awaited_once_with(DRYING)


@pytest.mark.usefixtures("coil_clean_entry")
async def test_turning_off_coil_clean_from_home_assistant(hass: HomeAssistant, mock_unit: MagicMock) -> None:
    await _call(hass, CLIMATE, "turn_off")
    mock_unit.async_set_status.assert_awaited_once_with({"Set_OnOff": 0})
    assert not _running(hass)


@pytest.mark.usefixtures("coil_clean_entry")
async def test_cooling_after_coil_clean_without_a_stop(
    hass: HomeAssistant, mock_unit: MagicMock, mock_cloud_api: MagicMock, freezer: FrozenDateTimeFactory
) -> None:
    _set_shadow(mock_cloud_api, Set_OnOff=1, Set_CoilCln=0)
    await _advance(hass, freezer, 11 * 60)
    await _poll(hass, freezer)
    await _call(hass, CLIMATE, "turn_off")
    mock_unit.async_set_status.assert_awaited_once_with(DRYING)
