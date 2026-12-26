"""Tests for Stage 2 MCP tools, prototype generalization, recovery rates, and Advanced UI."""

from __future__ import annotations

import ast
import copy
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import probatio
import pytest
from homeassistant.components.climate import HVACMode
from homeassistant.const import CONF_ENTITY_ID, CONF_ID, CONF_NAME
from homeassistant.core import Context, HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.llm import (
    LLM_API_ASSIST,
    LLM_API_HOME_ASSISTANT,
    LLMContext,
    ToolInput,
    selector_serializer,
)
from hvac_crossover import BoilerResetMode, EmitterType
from pytest_homeassistant.common import MockConfigEntry

from custom_components.hvac_fusion import HvacFusionManager
from custom_components.hvac_fusion.advisor_store import (
    async_get_advisor_guide,
    async_list_advisor_guides,
)
from custom_components.hvac_fusion.calibration_io import async_get_integration_version
from custom_components.hvac_fusion.climate import HvacFusionSpaceClimate
from custom_components.hvac_fusion.config_flow import HvacFusionOptionsFlowHandler
from custom_components.hvac_fusion.const import (
    CONF_CALIBRATION_NOTES,
    CONF_CONTROL_ENABLED,
    CONF_DEMAND_RAMP_BASE_TEMP_F,
    CONF_DEMAND_RAMP_MAX_TEMP_F,
    CONF_DEMAND_RAMP_RATE_F_PER_MIN,
    CONF_DESIGN_GPM,
    CONF_ELECTRIC_COST_PER_KWH,
    CONF_EMITTERS,
    CONF_ENVELOPE_SCORE,
    CONF_FLOOR_AREA,
    CONF_FUEL_TYPE,
    CONF_GAS_COST_PER_THERM,
    CONF_HEAT_PUMP_SAFETY_BAND_F,
    CONF_HYDRONIC_ELEMENTS,
    CONF_HYDRONIC_TYPE,
    CONF_LOAD_FACTOR,
    CONF_NOMINAL_BTU,
    CONF_OFFSET,
    CONF_OUTDOOR_TEMPERATURE_ENTITY,
    CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES,
    CONF_PRESETS,
    CONF_PRIMARY_FLOW_GPM,
    CONF_PRODUCER,
    CONF_PRODUCERS,
    CONF_PROFILE,
    CONF_RESET_MODE,
    CONF_SENSOR_KIND,
    CONF_SPACES,
    CONF_TARIFFS,
    CONF_TEMP_SENSOR,
    CONF_TEMP_SENSORS,
    CONF_THERMAL_MASS,
    CONF_TYPE,
    CONF_WINDOW_SENSOR,
    CONF_ZONE_ID,
    DOMAIN,
    MAX_CALIBRATION_NOTES,
    AdvisorGuideSource,
    HistoryEntityRole,
    RecoveryRateUnavailableReason,
    RecoverySourceKind,
    SensorCompensationFallbackReason,
    TempSensorKind,
)
from custom_components.hvac_fusion.cost_tracker import estimate_space_recovery_rates
from custom_components.hvac_fusion.diagnostics import async_get_config_entry_diagnostics
from custom_components.hvac_fusion.dispatcher import _compute_compensated_target
from custom_components.hvac_fusion.history_io import async_get_hvac_state_history
from custom_components.hvac_fusion.llm import async_get_tools
from custom_components.hvac_fusion.profile_store import async_save_custom_profile
from custom_components.hvac_fusion.sensor import HvacFusionProducerSensor


def _make_llm_context() -> LLMContext:
    return LLMContext(
        platform="mcp_server",
        context=Context(),
        language="en",
        assistant=None,
        device_id=None,
    )


def _base_options() -> dict[str, Any]:
    return {
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_CONTROL_ENABLED: True,
        CONF_HEAT_PUMP_SAFETY_BAND_F: 5.0,
        CONF_TARIFFS: {
            CONF_ELECTRIC_COST_PER_KWH: 0.25,
            CONF_GAS_COST_PER_THERM: 1.88,
        },
        CONF_PRODUCERS: {
            "hp": {
                CONF_NAME: "Heat Pump",
                CONF_TYPE: "heat_pump",
                CONF_PROFILE: "generic/cold_climate_heat_pump.json",
                CONF_NOMINAL_BTU: 30000.0,
            },
            "boiler": {
                CONF_NAME: "Main Boiler",
                CONF_TYPE: "modulating_boiler",
                CONF_PROFILE: "generic/modulating_condensing_boiler.json",
                CONF_FUEL_TYPE: "natural_gas",
                CONF_NOMINAL_BTU: 150000.0,
            },
        },
        CONF_SPACES: [
            {
                CONF_ID: "first_floor",
                CONF_NAME: "First Floor",
                CONF_TEMP_SENSOR: "sensor.ff_temp",
                CONF_FLOOR_AREA: 900.0,
                CONF_ENVELOPE_SCORE: 4,
                CONF_THERMAL_MASS: 3,
                CONF_WINDOW_SENSOR: "binary_sensor.ff_window",
                CONF_PRESETS: {
                    "Winter": "schedule.ff_winter",
                    "YAML Preset": "schedule.ff_yaml",
                    "Foreign Preset": "schedule.ff_foreign",
                    "Blank Preset": "schedule.ff_blank",
                },
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "hp",
                        CONF_ENTITY_ID: "climate.ff_hp",
                        CONF_NOMINAL_BTU: 15000.0,
                        CONF_OFFSET: 0.0,
                    },
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "boiler",
                        CONF_ENTITY_ID: "climate.ff_boiler",
                        CONF_ZONE_ID: "z1",
                        CONF_HYDRONIC_TYPE: "fin_tube_baseboard",
                        CONF_OFFSET: 0.0,
                    },
                ],
            }
        ],
    }


async def _setup_loaded_manager(
    hass: HomeAssistant, options: dict[str, Any] | None = None
) -> tuple[MockConfigEntry, HvacFusionManager, HvacFusionSpaceClimate]:
    opts = options if options is not None else _base_options()
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="HVAC Fusion",
        data={CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp"},
        options=opts,
        entry_id="test_stage2_entry",
    )
    entry.add_to_hass(hass)

    hass.states.async_set("sensor.outdoor_temp", "30.0")
    hass.states.async_set("sensor.ff_temp", "64.0")
    hass.states.async_set("binary_sensor.ff_window", "off")
    hass.states.async_set(
        "climate.ff_hp", "heat", {"current_temperature": 65.0, "temperature": 68.0}
    )
    hass.states.async_set(
        "climate.ff_boiler",
        "off",
        {"current_temperature": 64.0, "temperature": 68.0},
    )

    async def _noop_service(_call: Any) -> None:
        return None

    if not hass.services.has_service("climate", "set_hvac_mode"):
        hass.services.async_register("climate", "set_hvac_mode", _noop_service)
    if not hass.services.has_service("climate", "set_temperature"):
        hass.services.async_register("climate", "set_temperature", _noop_service)

    conf = dict(entry.data)
    conf.update(entry.options)
    manager = HvacFusionManager(hass, conf, entry_id=entry.entry_id)
    await manager.async_init()
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = manager
    hass.data[DOMAIN]["manager"] = manager

    space_ent = HvacFusionSpaceClimate(manager, conf[CONF_SPACES][0])
    space_ent.hass = hass
    space_ent.entity_id = "climate.first_floor_space"
    space_ent.async_write_ha_state = MagicMock()
    manager.register_space_entity("first_floor", space_ent)
    await manager.async_evaluate()
    return entry, manager, space_ent


def test_pure_python_modules_have_zero_homeassistant_imports() -> None:
    """Pure-Python boundary check for all pure-Python modules in hvac_fusion."""
    base = Path(__file__).resolve().parent.parent / "custom_components" / "hvac_fusion"
    for fname in (
        "const.py",
        "cost_tracker.py",
        "topology_builder.py",
        "sensor_synthesis.py",
        "profile_validator.py",
    ):
        tree = ast.parse((base / fname).read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith("homeassistant"), fname
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith("homeassistant"), fname


@pytest.mark.asyncio
async def test_stage2_llm_tools_registration_and_openapi_31(
    hass: HomeAssistant,
) -> None:
    """All 10 tools register strictly on LLM_API_HOME_ASSISTANT and serialize to OpenAPI 3.1."""
    ctx = _make_llm_context()
    assert async_get_tools(hass, ctx, LLM_API_ASSIST) is None

    llm_tools = async_get_tools(hass, ctx, LLM_API_HOME_ASSISTANT)
    assert llm_tools is not None
    by_name = {t.name: t for t in llm_tools.tools}
    expected_names = {
        "hvac_fusion__get_advisor_guide",
        "hvac_fusion__get_ui_structure",
        "hvac_fusion__get_profile_catalog",
        "hvac_fusion__get_profile",
        "hvac_fusion__save_custom_profile",
        "hvac_fusion__delete_custom_profile",
        "hvac_fusion__get_diagnostic_snapshot",
        "hvac_fusion__get_state_history",
        "hvac_fusion__get_space_schedules",
        "hvac_fusion__update_space_schedule",
        "hvac_fusion__update_calibration",
        "hvac_fusion__export_config_backup",
        "hvac_fusion__restore_config_backup",
    }
    assert set(by_name) == expected_names

    assert by_name["hvac_fusion__get_ui_structure"].annotations.read_only is True
    assert by_name["hvac_fusion__get_profile_catalog"].annotations.read_only is True
    assert by_name["hvac_fusion__get_profile"].annotations.read_only is True
    assert by_name["hvac_fusion__get_diagnostic_snapshot"].annotations.read_only is True
    assert by_name["hvac_fusion__get_state_history"].annotations.read_only is True
    assert by_name["hvac_fusion__get_space_schedules"].annotations.read_only is True
    assert by_name["hvac_fusion__export_config_backup"].annotations.read_only is True
    assert (
        by_name["hvac_fusion__update_space_schedule"].annotations.destructive is False
    )
    assert by_name["hvac_fusion__update_calibration"].annotations.destructive is False
    assert by_name["hvac_fusion__delete_custom_profile"].annotations.destructive is True
    assert by_name["hvac_fusion__restore_config_backup"].annotations.destructive is True

    schemas_by_name: dict[str, dict[str, Any]] = {}
    for tool in llm_tools.tools:
        schema = probatio.to_openapi(
            tool.parameters,
            custom_serializer=selector_serializer,
            openapi_version="3.1.0",
        )
        assert schema["type"] == "object"
        assert isinstance(schema["properties"], dict)
        schemas_by_name[tool.name] = schema

    sched_days = schemas_by_name["hvac_fusion__update_space_schedule"]["properties"][
        "days"
    ]
    assert "monday" in sched_days["properties"]
    assert (
        "hvac_mode"
        in sched_days["properties"]["monday"]["items"]["properties"]["data"][
            "properties"
        ]
    )
    cal_updates = schemas_by_name["hvac_fusion__update_calibration"]["properties"][
        "updates"
    ]["properties"]
    assert {
        "outdoor_temperature_entity",
        "outdoor_temperature_fallback_entities",
        "producers",
        "spaces",
    } <= set(cal_updates)
    space_props = cal_updates["spaces"]["additionalProperties"]["properties"]
    assert (
        "hydronic_elements"
        in (space_props["emitters"]["additionalProperties"]["properties"])
    )
    assert (
        "enum"
        in schemas_by_name["hvac_fusion__get_profile_catalog"]["properties"]["category"]
    )


@pytest.mark.asyncio
async def test_modeled_recovery_rates_and_diagnostics(hass: HomeAssistant) -> None:
    """estimate_space_recovery_rates computes per-source warm-up rates and appears in diagnostics."""
    opts = _base_options()
    opts[CONF_SPACES][0][CONF_EMITTERS][1][CONF_HYDRONIC_ELEMENTS] = [
        {"emitter_type": EmitterType.FIN_TUBE_BASEBOARD.value, "length_ft": 40.0}
    ]
    entry, manager, _ = await _setup_loaded_manager(hass, opts)

    rates = estimate_space_recovery_rates(
        topology=manager.topology,
        outdoor_temp=30.0,
        space_temps={"first_floor": 64.0},
        plan=manager.last_plan,
        boiler_call_minutes={"boiler": 15.0},
    )
    ff = rates["first_floor"]
    assert ff["heat_loss_btu_per_hr"] > 0
    assert ff["thermal_capacitance_btu_per_f"] > 0
    sources = ff["sources"]
    assert RecoverySourceKind.HEAT_PUMP.value in sources
    assert RecoverySourceKind.BOILER.value in sources
    assert RecoverySourceKind.ALL_SOURCES.value in sources
    assert (
        sources[RecoverySourceKind.ALL_SOURCES.value]["rate_f_per_hr"]
        > sources[RecoverySourceKind.HEAT_PUMP.value]["rate_f_per_hr"]
    )

    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert "modeled_recovery_rates" in diag["runtime"]
    assert "first_floor" in diag["runtime"]["modeled_recovery_rates"]

    # Without hydronic_elements, boiler reports note instead of fake 0 net capacity
    opts_uncal = _base_options()
    _, mgr_uncal, _ = await _setup_loaded_manager(hass, opts_uncal)
    uncal_rates = estimate_space_recovery_rates(
        topology=mgr_uncal.topology,
        outdoor_temp=30.0,
        space_temps={"first_floor": 64.0},
    )
    boiler_src = uncal_rates["first_floor"]["sources"][RecoverySourceKind.BOILER.value]
    assert boiler_src["capacity_btu_per_hr"] is None
    assert boiler_src["note"] == "hydronic_elements_not_configured"


def test_option2_mini_split_external_sensor_bypasses_purge_guard() -> None:
    """Mini-split with explicit non-onboard TempSensorKind bypasses off/purge fallback."""
    manager = MagicMock()
    manager.max_comfort_boost_f = 5.0
    manager.get_space_temp_synthesis.return_value = MagicMock(
        comfort_temp=66.0,
        physical_temp=66.0,
        is_degraded=False,
    )
    off_state = State(
        "climate.ff_hp",
        HVACMode.OFF,
        {"current_temperature": 69.0, "temperature": 68.0},
    )

    # Default onboard mini-split reverts when off
    space_default = {CONF_ID: "ff", CONF_TEMP_SENSORS: ["climate.ff_hp"]}
    res_default = _compute_compensated_target(
        manager,
        space_default,
        off_state,
        base_ideal_temp=68.0,
        desired_mode=HVACMode.HEAT,
        mn=50.0,
        mx=85.0,
        is_mini_split=True,
        entity_id="climate.ff_hp",
    )
    assert (
        res_default.fallback_reason
        == SensorCompensationFallbackReason.MINI_SPLIT_OFF_UNPURGED
    )
    assert res_default.commanded_temp == 68.0

    # Mini-split explicitly configured with kind="ambient" (e.g. MHK2 / CN105 / IR eye)
    # compensates immediately (+3.0°F -> 71.0°F) even on the off->on turn-on cycle!
    space_ext = {
        CONF_ID: "ff",
        CONF_TEMP_SENSORS: [
            {
                CONF_ENTITY_ID: "climate.ff_hp",
                CONF_SENSOR_KIND: TempSensorKind.AMBIENT.value,
            }
        ],
    }
    res_ext = _compute_compensated_target(
        manager,
        space_ext,
        off_state,
        base_ideal_temp=68.0,
        desired_mode=HVACMode.HEAT,
        mn=50.0,
        mx=85.0,
        is_mini_split=True,
        entity_id="climate.ff_hp",
    )
    assert res_ext.fallback_reason is None
    assert res_ext.commanded_temp == 71.0
    assert res_ext.compensation_f == 3.0


@pytest.mark.asyncio
async def test_diagnostic_snapshot_and_custom_profile_lifecycle(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    """Snapshot reports local custom profiles, remote matches, and delete_custom_profile enforces usage guard."""
    hass.config.config_dir = str(tmp_path)
    custom_profile = {
        "make": "Acme",
        "model": "MiniSplit-12",
        "producer_type": "inverter_heat_pump",
        "min_operational_temp_f": -5.0,
        "heating_performance": {
            "full_load_cop": {"47": 3.5, "17": 2.2, "5": 1.8},
            "part_load_cop": {"47": 4.2, "17": 2.8, "5": 2.1},
            "capacity_percentage": {"47": 100.0, "17": 100.0, "5": 90.0},
        },
    }
    prof_id, saved_path, _ = await async_save_custom_profile(
        hass, "acme", "minisplit_12", custom_profile
    )
    assert saved_path.is_file()

    opts = _base_options()
    opts[CONF_PRODUCERS]["hp"][CONF_PROFILE] = prof_id
    entry, manager, _ = await _setup_loaded_manager(hass, opts)

    ctx = _make_llm_context()
    tools = {
        t.name: t for t in async_get_tools(hass, ctx, LLM_API_HOME_ASSISTANT).tools
    }

    fake_remote_index = [
        {
            "value": "acme/minisplit_12.json",
            "label": "Acme MiniSplit-12",
            "category": "heat_pump",
        }
    ]
    with patch(
        "custom_components.hvac_fusion.calibration_io.async_fetch_remote_index",
        new=AsyncMock(return_value=fake_remote_index),
    ):
        snap_res = await tools["hvac_fusion__get_diagnostic_snapshot"].async_call(
            hass,
            ToolInput(tool_name="hvac_fusion__get_diagnostic_snapshot", tool_args={}),
            ctx,
        )
    assert not snap_res.error
    data = snap_res.data
    assert data["integration_version"] == await async_get_integration_version(hass)
    assert data["spaces"][0]["emitters"][0]["index"] == 0
    assert "modeled_recovery_rates" in data["runtime"]
    assert len(data["custom_profiles"]) == 1
    cp_info = data["custom_profiles"][0]
    assert cp_info["profile_id"] == prof_id
    assert cp_info["in_use_by_producers"] == ["hp"]
    assert cp_info["matching_remote_profile_id"] == "acme/minisplit_12.json"

    # Deleting while still referenced must fail
    del_busy = await tools["hvac_fusion__delete_custom_profile"].async_call(
        hass,
        ToolInput(
            tool_name="hvac_fusion__delete_custom_profile",
            tool_args={"profile_id": prof_id},
        ),
        ctx,
    )
    assert del_busy.error is True
    assert "hp" in del_busy.data["error"]
    assert saved_path.is_file()

    # Switch producer back to generic profile via update_calibration
    upd_res = await tools["hvac_fusion__update_calibration"].async_call(
        hass,
        ToolInput(
            tool_name="hvac_fusion__update_calibration",
            tool_args={
                "updates": {
                    "producers": {
                        "hp": {"profile": "generic/cold_climate_heat_pump.json"}
                    }
                },
                "note": "Migrated HP from custom to generic profile",
            },
        ),
        ctx,
    )
    assert not upd_res.error

    # Now deletion succeeds and cleans up empty manufacturer folder
    del_ok = await tools["hvac_fusion__delete_custom_profile"].async_call(
        hass,
        ToolInput(
            tool_name="hvac_fusion__delete_custom_profile",
            tool_args={"profile_id": prof_id},
        ),
        ctx,
    )
    assert not del_ok.error
    assert del_ok.data["deleted"] is True
    assert not saved_path.exists()

    # Deleting non-custom profile is always rejected
    del_generic = await tools["hvac_fusion__delete_custom_profile"].async_call(
        hass,
        ToolInput(
            tool_name="hvac_fusion__delete_custom_profile",
            tool_args={"profile_id": "generic/cold_climate_heat_pump.json"},
        ),
        ctx,
    )
    assert del_generic.error is True


@pytest.mark.asyncio
async def test_state_history_scoping_compaction_and_truncation(
    hass: HomeAssistant,
) -> None:
    """get_state_history enforces strict entity scoping, compacts attributes, and caps events."""
    _, _, _ = await _setup_loaded_manager(hass)
    ctx = _make_llm_context()
    tools = {
        t.name: t for t in async_get_tools(hass, ctx, LLM_API_HOME_ASSISTANT).tools
    }
    hist_tool = tools["hvac_fusion__get_state_history"]

    t0 = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=2)

    # 1. Out-of-scope entity rejected
    bad_scope = await hist_tool.async_call(
        hass,
        ToolInput(
            tool_name=hist_tool.name,
            tool_args={
                "start_time": t0.isoformat(),
                "end_time": t1.isoformat(),
                "entity_ids": ["lock.front_door"],
            },
        ),
        ctx,
    )
    assert bad_scope.error is True
    assert "outside HVAC Fusion scope" in bad_scope.data["error"]

    # 2. >14 day window rejected
    bad_window = await hist_tool.async_call(
        hass,
        ToolInput(
            tool_name=hist_tool.name,
            tool_args={
                "start_time": (t0 - timedelta(days=20)).isoformat(),
                "end_time": t0.isoformat(),
            },
        ),
        ctx,
    )
    assert bad_window.error is True

    # 3. Valid query compacts attributes, deduplicates repeats, and enforces max_events
    s1 = State(
        "climate.first_floor_space",
        "heat",
        {
            "hvac_action": "heating",
            "current_temperature": 65.0,
            "active_producer": "hp",
            "noisy_unused_attr": "drop_me",
        },
        last_updated=t0,
    )
    s2_dup = State(
        "climate.first_floor_space",
        "heat",
        {
            "hvac_action": "heating",
            "current_temperature": 65.0,
            "active_producer": "hp",
            "noisy_unused_attr": "changed_but_dropped",
        },
        last_updated=t0 + timedelta(minutes=5),
    )
    s3 = State(
        "climate.first_floor_space",
        "heat",
        {
            "hvac_action": "idle",
            "current_temperature": 68.0,
            "active_producer": "hp",
        },
        last_updated=t0 + timedelta(minutes=30),
    )
    s_win = State("binary_sensor.ff_window", "off", {}, last_updated=t0)

    fake_recorder = MagicMock()
    fake_recorder.async_add_executor_job = AsyncMock(
        return_value={
            "climate.first_floor_space": [s1, s2_dup, s3],
            "binary_sensor.ff_window": [s_win],
        }
    )

    with patch(
        "homeassistant.components.recorder.get_instance", return_value=fake_recorder
    ):
        ok_res = await hist_tool.async_call(
            hass,
            ToolInput(
                tool_name=hist_tool.name,
                tool_args={
                    "start_time": t0.isoformat(),
                    "end_time": t1.isoformat(),
                    "entity_ids": [
                        "climate.first_floor_space",
                        "binary_sensor.ff_window",
                    ],
                    "max_events": 10,
                },
            ),
            ctx,
        )
    assert not ok_res.error
    ff_events = ok_res.data["entities"]["climate.first_floor_space"]["events"]
    # s2_dup was dropped because compacted state+attributes matched s1
    assert len(ff_events) == 2
    assert "noisy_unused_attr" not in ff_events[0]["attributes"]
    assert ff_events[0]["attributes"]["active_producer"] == "hp"
    assert ok_res.data["truncated"] is False

    # Test truncation cap preserving 1 baseline row per entity
    with patch(
        "homeassistant.components.recorder.get_instance", return_value=fake_recorder
    ):
        trunc_res = await hist_tool.async_call(
            hass,
            ToolInput(
                tool_name=hist_tool.name,
                tool_args={
                    "start_time": t0.isoformat(),
                    "end_time": t1.isoformat(),
                    "entity_ids": [
                        "climate.first_floor_space",
                        "binary_sensor.ff_window",
                    ],
                    "max_events": 2,
                },
            ),
            ctx,
        )
    assert not trunc_res.error
    assert trunc_res.data["truncated"] is True
    assert trunc_res.data["total_events_found"] == 3
    assert trunc_res.data["total_events_returned"] == 2
    assert len(trunc_res.data["entities"]["climate.first_floor_space"]["events"]) == 1
    assert len(trunc_res.data["entities"]["binary_sensor.ff_window"]["events"]) == 1


@pytest.mark.asyncio
async def test_space_schedules_read_write_and_guardrails(hass: HomeAssistant) -> None:
    """Schedule tools resolve via unique_id and enforce Butler, YAML, foreign, and lock guards."""
    _, manager, space_ent = await _setup_loaded_manager(hass)
    # Register a dynamic Butler preset on the space entity
    await space_ent.async_register_preset("Butler", "schedule.first_floor_butler")
    space_ent._attr_preset_mode = "Winter"
    space_ent.async_update_from_schedule = AsyncMock()
    manager.async_evaluate = AsyncMock()

    # Register storage schedules in Entity Registry with DISTINCT unique_ids (not equal to slug!)
    ent_reg = er.async_get(hass)
    ent_reg.async_get_or_create(
        "schedule", "schedule", "uuid_winter_999", suggested_object_id="ff_winter"
    )
    ent_reg.async_get_or_create(
        "schedule", "schedule", "uuid_foreign_888", suggested_object_id="ff_foreign"
    )
    ent_reg.async_get_or_create(
        "schedule", "schedule", "uuid_blank_777", suggested_object_id="ff_blank"
    )
    ent_reg.async_get_or_create(
        "schedule",
        "schedule",
        "uuid_butler_666",
        suggested_object_id="first_floor_butler",
    )
    # YAML schedule exists in state machine only, NOT in storage collection
    hass.states.async_set("schedule.ff_yaml", "on", {"friendly_name": "YAML Sched"})

    fake_collection = MagicMock()
    fake_collection.data = {
        "uuid_winter_999": {
            "name": "FF Winter",
            "monday": [
                {
                    "from": "06:00:00",
                    "to": "22:00:00",
                    "data": {"hvac_mode": "heat", "heat_to": 68.0},
                }
            ],
            "tuesday": [
                {
                    "from": "07:00:00",
                    "to": "21:00:00",
                    "data": {"hvac_mode": "heat", "heat_to": 67.0},
                }
            ],
        },
        "uuid_foreign_888": {
            "name": "Porch Lights",
            "monday": [
                {
                    "from": "18:00:00",
                    "to": "23:00:00",
                    "data": {"brightness": 128},
                }
            ],
        },
        "uuid_blank_777": {"name": "New Blank Schedule"},
        "uuid_butler_666": {
            "name": "First Floor Butler",
            "icon": "mdi:robot-outline",
            "monday": [],
        },
    }
    fake_collection.async_update_item = AsyncMock()

    fake_ws_owner = MagicMock()
    fake_ws_owner.storage_collection = fake_collection

    class _FakeHandler:
        __self__ = fake_ws_owner

    hass.data["websocket_api"] = {"schedule/update": (_FakeHandler(), None)}

    ctx = _make_llm_context()
    tools = {
        t.name: t for t in async_get_tools(hass, ctx, LLM_API_HOME_ASSISTANT).tools
    }
    get_tool = tools["hvac_fusion__get_space_schedules"]
    upd_tool = tools["hvac_fusion__update_space_schedule"]

    # 1. Read schedules -> verify editability flags
    read_res = await get_tool.async_call(
        hass, ToolInput(tool_name=get_tool.name, tool_args={}), ctx
    )
    assert not read_res.error
    scheds = {s["preset_name"]: s for s in read_res.data["spaces"][0]["schedules"]}
    assert scheds["Winter"]["editable"] is True
    assert scheds["Blank Preset"]["editable"] is True
    assert scheds["YAML Preset"]["is_yaml"] is True
    assert scheds["YAML Preset"]["editable"] is False
    assert scheds["Foreign Preset"]["is_foreign"] is True
    assert scheds["Foreign Preset"]["editable"] is False
    assert scheds["Butler"]["is_butler_owned"] is True
    assert scheds["Butler"]["editable"] is False

    # 2. Valid partial update on Winter (monday only) preserves tuesday and resolves unique_id
    ok_upd = await upd_tool.async_call(
        hass,
        ToolInput(
            tool_name=upd_tool.name,
            tool_args={
                "entity_id": "schedule.ff_winter",
                "days": {
                    "monday": [
                        {
                            "from": "06:30",
                            "to": "24:00",
                            "data": {"hvac_mode": "heat", "heat_to": 69.5},
                        }
                    ]
                },
            },
        ),
        ctx,
    )
    assert not ok_upd.error
    assert ok_upd.data["storage_id"] == "uuid_winter_999"
    fake_collection.async_update_item.assert_awaited_once()
    written_id, written_payload = fake_collection.async_update_item.call_args.args
    assert written_id == "uuid_winter_999"
    assert written_payload["monday"][0]["from"] == "06:30:00"
    assert written_payload["monday"][0]["to"] == "24:00:00"
    assert written_payload["tuesday"][0]["data"]["heat_to"] == 67.0
    space_ent.async_update_from_schedule.assert_awaited_once()
    manager.async_evaluate.assert_awaited_once()

    # 3. Blank (0-block) storage schedule IS editable
    fake_collection.async_update_item.reset_mock()
    blank_ok = await upd_tool.async_call(
        hass,
        ToolInput(
            tool_name=upd_tool.name,
            tool_args={
                "entity_id": "schedule.ff_blank",
                "days": {
                    "friday": [
                        {
                            "from": "08:00",
                            "to": "17:00",
                            "data": {
                                "hvac_mode": "heat_cool",
                                "heat_to": 66,
                                "cool_to": 75,
                            },
                        }
                    ]
                },
            },
        ),
        ctx,
    )
    assert not blank_ok.error

    # 4. Guardrail rejections: Butler, YAML, foreign, locked, overlap, inverted setpoints
    for bad_eid in (
        "schedule.first_floor_butler",
        "schedule.ff_yaml",
        "schedule.ff_foreign",
        "schedule.unattached",
    ):
        res = await upd_tool.async_call(
            hass,
            ToolInput(
                tool_name=upd_tool.name,
                tool_args={
                    "entity_id": bad_eid,
                    "days": {
                        "monday": [
                            {
                                "from": "08:00",
                                "to": "10:00",
                                "data": {"hvac_mode": "heat", "heat_to": 68},
                            }
                        ]
                    },
                },
            ),
            ctx,
        )
        assert res.error is True, bad_eid

    # UI edit lock blocks update
    manager.acquire_schedule_lock("schedule.ff_winter", duration=60)
    locked_res = await upd_tool.async_call(
        hass,
        ToolInput(
            tool_name=upd_tool.name,
            tool_args={
                "entity_id": "schedule.ff_winter",
                "days": {"monday": []},
            },
        ),
        ctx,
    )
    assert locked_res.error is True
    assert "locked" in locked_res.data["error"]
    manager.release_schedule_lock("schedule.ff_winter")

    # Overlapping blocks & inverted heat_to > cool_to rejected
    overlap_res = await upd_tool.async_call(
        hass,
        ToolInput(
            tool_name=upd_tool.name,
            tool_args={
                "entity_id": "schedule.ff_winter",
                "days": {
                    "monday": [
                        {
                            "from": "06:00",
                            "to": "12:00",
                            "data": {"hvac_mode": "heat", "heat_to": 68},
                        },
                        {
                            "from": "11:00",
                            "to": "18:00",
                            "data": {"hvac_mode": "heat", "heat_to": 69},
                        },
                    ]
                },
            },
        ),
        ctx,
    )
    assert overlap_res.error is True

    inv_res = await upd_tool.async_call(
        hass,
        ToolInput(
            tool_name=upd_tool.name,
            tool_args={
                "entity_id": "schedule.ff_winter",
                "days": {
                    "monday": [
                        {
                            "from": "06:00",
                            "to": "12:00",
                            "data": {
                                "hvac_mode": "heat_cool",
                                "heat_to": 76,
                                "cool_to": 70,
                            },
                        }
                    ]
                },
            },
        ),
        ctx,
    )
    assert inv_res.error is True


@pytest.mark.asyncio
async def test_update_calibration_bounds_gui_only_guards_and_notes(
    hass: HomeAssistant,
) -> None:
    """update_calibration validates bounds, rejects GUI-only fields, and caps rolling notes."""
    entry, manager, _ = await _setup_loaded_manager(hass)
    ctx = _make_llm_context()
    tools = {
        t.name: t for t in async_get_tools(hass, ctx, LLM_API_HOME_ASSISTANT).tools
    }
    cal_tool = tools["hvac_fusion__update_calibration"]

    # 1. Valid multi-section calibration update
    res = await cal_tool.async_call(
        hass,
        ToolInput(
            tool_name=cal_tool.name,
            tool_args={
                "updates": {
                    "outdoor_temperature_fallback_entities": ["weather.home"],
                    "producers": {
                        "boiler": {
                            "reset_mode": BoilerResetMode.DEMAND_RAMP.value,
                            "demand_ramp_base_temp_f": 135.0,
                            "demand_ramp_rate_f_per_min": 0.5,
                            "demand_ramp_max_temp_f": 180.0,
                            "primary_flow_gpm": 14.0,
                        }
                    },
                    "spaces": {
                        "first_floor": {
                            "envelope_score": 4.25,
                            "thermal_mass": 3.5,
                            "load_factor": 1.35,
                            "temp_sensors": [
                                {
                                    "entity_id": "climate.ff_hp",
                                    "kind": TempSensorKind.AMBIENT.value,
                                    "offset_f": -0.5,
                                }
                            ],
                            "occupancy_sensors": ["binary_sensor.living_occ"],
                            "emitters": {
                                "0": {"offset": -1.0},
                                "1": {
                                    "design_gpm": 4.2,
                                    "hydronic_elements": [
                                        {
                                            "emitter_type": "fin_tube_baseboard",
                                            "length_ft": 31.0,
                                        },
                                        {
                                            "emitter_type": "kickspace",
                                            "rated_btu_at_180f": 12045.0,
                                            "fan_speed_factor": 0.85,
                                            "aquastat_cutin_f": 110.0,
                                        },
                                    ],
                                },
                            },
                        }
                    },
                },
                "note": "Initial Victorian commissioning calibration",
            },
        ),
        ctx,
    )
    assert not res.error
    assert entry.options[CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES] == ["weather.home"]
    assert entry.options[CONF_PRODUCERS]["boiler"][CONF_RESET_MODE] == "demand_ramp"
    assert entry.options[CONF_PRODUCERS]["boiler"][CONF_PRIMARY_FLOW_GPM] == 14.0
    sp = entry.options[CONF_SPACES][0]
    assert sp[CONF_ENVELOPE_SCORE] == 4.25
    assert sp[CONF_LOAD_FACTOR] == 1.35
    assert sp[CONF_EMITTERS][0][CONF_OFFSET] == -1.0
    assert sp[CONF_EMITTERS][1][CONF_DESIGN_GPM] == 4.2
    assert len(sp[CONF_EMITTERS][1][CONF_HYDRONIC_ELEMENTS]) == 2
    assert len(entry.options[CONF_CALIBRATION_NOTES]) == 1

    # 2. GUI-only and safety rejections
    for bad_updates in (
        {"control_enabled": False},
        {"heat_pump_safety_band_f": 0.0},
        {"producers": {"new_boiler": {"reset_mode": "fixed"}}},
        {"producers": {"hp": {"reset_mode": "fixed"}}},
        {"spaces": {"new_space": {"envelope_score": 5}}},
        {
            "spaces": {
                "first_floor": {"emitters": {"0": {"entity_id": "climate.other"}}}
            }
        },
        {"spaces": {"first_floor": {"emitters": {"0": {"design_gpm": 3.0}}}}},
        {"spaces": {"first_floor": {"temp_sensors": ["climate.first_floor_space"]}}},
        {"spaces": {"first_floor": {"envelope_score": 15.0}}},
        {"spaces": {"first_floor": {"thermal_mass": True}}},
    ):
        bad_res = await cal_tool.async_call(
            hass,
            ToolInput(
                tool_name=cal_tool.name,
                tool_args={"updates": bad_updates, "note": "Should fail"},
            ),
            ctx,
        )
        assert bad_res.error is True, bad_updates

    # 3. Rolling notes cap at MAX_CALIBRATION_NOTES
    for i in range(MAX_CALIBRATION_NOTES + 5):
        await cal_tool.async_call(
            hass,
            ToolInput(
                tool_name=cal_tool.name,
                tool_args={
                    "updates": {"spaces": {"first_floor": {"load_factor": 1.1}}},
                    "note": f"Iteration {i}",
                },
            ),
            ctx,
        )
    assert len(entry.options[CONF_CALIBRATION_NOTES]) == MAX_CALIBRATION_NOTES
    assert (
        entry.options[CONF_CALIBRATION_NOTES][-1]["note"]
        == f"Iteration {MAX_CALIBRATION_NOTES + 4}"
    )


@pytest.mark.asyncio
async def test_export_and_restore_config_backup_version_and_safety_guards(
    hass: HomeAssistant,
) -> None:
    """Backup restore refuses version mismatches, validates payloads, and preserves GUI-only fields."""
    entry, manager, _ = await _setup_loaded_manager(hass)
    ctx = _make_llm_context()
    tools = {
        t.name: t for t in async_get_tools(hass, ctx, LLM_API_HOME_ASSISTANT).tools
    }
    exp_tool = tools["hvac_fusion__export_config_backup"]
    res_tool = tools["hvac_fusion__restore_config_backup"]
    cal_tool = tools["hvac_fusion__update_calibration"]

    # 1. Export baseline backup
    exp_res = await exp_tool.async_call(
        hass, ToolInput(tool_name=exp_tool.name, tool_args={}), ctx
    )
    assert not exp_res.error
    backup = exp_res.data
    assert backup["integration"] == DOMAIN
    assert backup["version"] == await async_get_integration_version(hass)

    # 2. Mutate calibration AND mutate GUI-only control_enabled & safety band
    await cal_tool.async_call(
        hass,
        ToolInput(
            tool_name=cal_tool.name,
            tool_args={
                "updates": {
                    "spaces": {
                        "first_floor": {"envelope_score": 7.5, "load_factor": 1.8}
                    }
                },
                "note": "Test mutation",
            },
        ),
        ctx,
    )
    mutated_opts = copy.deepcopy(dict(entry.options))
    mutated_opts[CONF_CONTROL_ENABLED] = False
    mutated_opts[CONF_HEAT_PUMP_SAFETY_BAND_F] = 8.0
    hass.config_entries.async_update_entry(entry, options=mutated_opts)

    # 3. Version mismatch must be strictly refused
    bad_ver = copy.deepcopy(backup)
    bad_ver["version"] = "0.0.1"
    ver_res = await res_tool.async_call(
        hass, ToolInput(tool_name=res_tool.name, tool_args={"backup": bad_ver}), ctx
    )
    assert ver_res.error is True
    assert "version mismatch" in ver_res.data["error"]
    assert entry.options[CONF_SPACES][0][CONF_ENVELOPE_SCORE] == 7.5

    # 4. Tampered backup with invalid bounds must be refused
    bad_bounds = copy.deepcopy(backup)
    bad_bounds["options"][CONF_SPACES][0][CONF_ENVELOPE_SCORE] = 99.0
    tamper_res = await res_tool.async_call(
        hass, ToolInput(tool_name=res_tool.name, tool_args={"backup": bad_bounds}), ctx
    )
    assert tamper_res.error is True

    # 5. Valid restore reverts calibration fields while preserving GUI-only safety fields
    ok_restore = await res_tool.async_call(
        hass, ToolInput(tool_name=res_tool.name, tool_args={"backup": backup}), ctx
    )
    assert not ok_restore.error
    assert entry.options[CONF_SPACES][0][CONF_ENVELOPE_SCORE] == 4
    assert CONF_LOAD_FACTOR not in entry.options[CONF_SPACES][0]
    # GUI-only safety fields preserved from pre-restore state (NOT overwritten by backup's True/5.0)
    assert entry.options[CONF_CONTROL_ENABLED] is False
    assert entry.options[CONF_HEAT_PUMP_SAFETY_BAND_F] == 8.0


@pytest.mark.asyncio
async def test_config_flow_advanced_sections_and_fine_envelope_preservation(
    hass: HomeAssistant,
) -> None:
    """Options Flow collapsed Advanced sections preserve fine floats & hydronic_elements cleanly."""
    opts = _base_options()
    opts[CONF_SPACES][0][CONF_ENVELOPE_SCORE] = 4.25
    opts[CONF_SPACES][0][CONF_EMITTERS][1][CONF_HYDRONIC_ELEMENTS] = [
        {"emitter_type": "fin_tube_baseboard", "length_ft": 31.0}
    ]
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="HVAC Fusion",
        data={CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp"},
        options=opts,
    )
    entry.add_to_hass(hass)

    flow = HvacFusionOptionsFlowHandler()
    flow.hass = hass
    flow.handler = entry.entry_id
    # Access config_entry via internal property override
    with patch.object(HvacFusionOptionsFlowHandler, "config_entry", new=entry):
        # 1. space_edit directly accepts float envelope_score (4.25), thermal_mass (3.5) & load_factor
        flow._selected_space_id = "first_floor"
        form = await flow.async_step_space_edit()
        assert form["step_id"] == "space_edit"
        await flow.async_step_space_edit(
            {
                CONF_NAME: "First Floor",
                CONF_TEMP_SENSOR: "sensor.ff_temp",
                CONF_ENVELOPE_SCORE: 4.25,
                CONF_THERMAL_MASS: 3.5,
                "advanced_section": {
                    CONF_LOAD_FACTOR: 1.35,
                    "reset_advanced_defaults": False,
                },
            }
        )
        sp = flow._options[CONF_SPACES][0]
        assert sp[CONF_ENVELOPE_SCORE] == 4.25
        assert sp[CONF_THERMAL_MASS] == 3.5
        assert sp[CONF_LOAD_FACTOR] == 1.35

        # Updating directly to another float works cleanly
        await flow.async_step_space_edit(
            {
                CONF_NAME: "First Floor",
                CONF_TEMP_SENSOR: "sensor.ff_temp",
                CONF_ENVELOPE_SCORE: 4.75,
                CONF_THERMAL_MASS: 4.25,
                "advanced_section": {
                    CONF_LOAD_FACTOR: 1.35,
                    "reset_advanced_defaults": False,
                },
            }
        )
        assert sp[CONF_ENVELOPE_SCORE] == 4.75
        assert sp[CONF_THERMAL_MASS] == 4.25

        # Reset advanced defaults clears load_factor while normalizing whole scores
        await flow.async_step_space_edit(
            {
                CONF_NAME: "First Floor",
                CONF_TEMP_SENSOR: "sensor.ff_temp",
                CONF_ENVELOPE_SCORE: 5.0,
                CONF_THERMAL_MASS: 3.0,
                "advanced_section": {
                    "reset_advanced_defaults": True,
                },
            }
        )
        assert sp[CONF_ENVELOPE_SCORE] == 5
        assert sp[CONF_THERMAL_MASS] == 3
        assert CONF_LOAD_FACTOR not in sp

        # 2. producer_edit saves and resets modulating boiler advanced params
        flow._selected_producer_id = "boiler"
        await flow.async_step_producer_edit(
            {
                CONF_NAME: "Main Boiler",
                CONF_TYPE: "modulating_boiler",
                "modulating_boiler_profile": "generic/modulating_condensing_boiler.json",
                CONF_FUEL_TYPE: "natural_gas",
                CONF_NOMINAL_BTU: 150000.0,
                "advanced_section": {
                    CONF_RESET_MODE: BoilerResetMode.DEMAND_RAMP.value,
                    CONF_DEMAND_RAMP_BASE_TEMP_F: 135.0,
                    CONF_DEMAND_RAMP_RATE_F_PER_MIN: 0.5,
                    CONF_DEMAND_RAMP_MAX_TEMP_F: 180.0,
                    CONF_PRIMARY_FLOW_GPM: 14.0,
                    "reset_advanced_defaults": False,
                },
            }
        )
        b_conf = flow._options[CONF_PRODUCERS]["boiler"]
        assert b_conf[CONF_RESET_MODE] == "demand_ramp"
        assert b_conf[CONF_PRIMARY_FLOW_GPM] == 14.0

        await flow.async_step_producer_edit(
            {
                CONF_NAME: "Main Boiler",
                CONF_TYPE: "modulating_boiler",
                "modulating_boiler_profile": "generic/modulating_condensing_boiler.json",
                CONF_FUEL_TYPE: "natural_gas",
                CONF_NOMINAL_BTU: 150000.0,
                "advanced_section": {"reset_advanced_defaults": True},
            }
        )
        assert CONF_RESET_MODE not in b_conf
        assert CONF_PRIMARY_FLOW_GPM not in b_conf

        # 3. emitter_edit saves design_gpm and preserves hydronic_elements, reset clears both
        flow._selected_emitter_idx = 1
        await flow.async_step_emitter_edit(
            {
                CONF_TYPE: "hydronic",
                "boiler_emitter_producer": "boiler",
                CONF_ENTITY_ID: "climate.ff_boiler",
                CONF_ZONE_ID: "z1",
                CONF_HYDRONIC_TYPE: "fin_tube_baseboard",
                CONF_OFFSET: 0.0,
                "advanced_section": {
                    CONF_DESIGN_GPM: 4.2,
                    "reset_advanced_defaults": False,
                },
            }
        )
        em = flow._options[CONF_SPACES][0][CONF_EMITTERS][1]
        assert em[CONF_DESIGN_GPM] == 4.2
        assert len(em[CONF_HYDRONIC_ELEMENTS]) == 1

        await flow.async_step_emitter_edit(
            {
                CONF_TYPE: "hydronic",
                "boiler_emitter_producer": "boiler",
                CONF_ENTITY_ID: "climate.ff_boiler",
                CONF_ZONE_ID: "z1",
                CONF_HYDRONIC_TYPE: "fin_tube_baseboard",
                CONF_OFFSET: 0.0,
                "advanced_section": {"reset_advanced_defaults": True},
            }
        )
        assert CONF_DESIGN_GPM not in em
        assert CONF_HYDRONIC_ELEMENTS not in em


@pytest.mark.asyncio
async def test_adversarial_regression_guards(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    """Regression suite covering adversarial review findings (traversal, cross-type, producer sensors, foreign fallback, overflow, manager=None)."""
    hass.config.config_dir = str(tmp_path)
    entry, manager, _ = await _setup_loaded_manager(hass)

    # Register a real HvacFusionProducerSensor so history scoping classifies it properly
    hp_prod = manager.topology.get_producer("hp")
    prod_sensor = HvacFusionProducerSensor(manager, hp_prod)
    prod_sensor.entity_id = "sensor.heat_pump_producer"
    manager.register_sensor_entity(prod_sensor)

    ctx = _make_llm_context()
    tools = {
        t.name: t for t in async_get_tools(hass, ctx, LLM_API_HOME_ASSISTANT).tools
    }
    cal_tool = tools["hvac_fusion__update_calibration"]
    hist_tool = tools["hvac_fusion__get_state_history"]
    snap_tool = tools["hvac_fusion__get_diagnostic_snapshot"]
    exp_tool = tools["hvac_fusion__export_config_backup"]
    res_tool = tools["hvac_fusion__restore_config_backup"]
    del_tool = tools["hvac_fusion__delete_custom_profile"]

    # 1. Path traversal & cross-category profile hijack rejected
    for bad_profile in (
        "../../../../etc/passwd",
        "../manifest.json",
        "generic/modulating_condensing_boiler.json",
    ):
        r = await cal_tool.async_call(
            hass,
            ToolInput(
                tool_name=cal_tool.name,
                tool_args={
                    "updates": {"producers": {"hp": {"profile": bad_profile}}},
                    "note": "Bad profile test",
                },
            ),
            ctx,
        )
        assert r.error is True, bad_profile

    # 2. Implicit demand-ramp base (135) > max (115) rejected
    r_ramp = await cal_tool.async_call(
        hass,
        ToolInput(
            tool_name=cal_tool.name,
            tool_args={
                "updates": {"producers": {"boiler": {"demand_ramp_max_temp_f": 115.0}}},
                "note": "Invalid ramp max below default base",
            },
        ),
        ctx,
    )
    assert r_ramp.error is True

    # 3. Huge JSON integer (10**400) rejected cleanly instead of raising OverflowError
    r_ovf = await cal_tool.async_call(
        hass,
        ToolInput(
            tool_name=cal_tool.name,
            tool_args={
                "updates": {"spaces": {"first_floor": {"envelope_score": 10**400}}},
                "note": "Overflow test",
            },
        ),
        ctx,
    )
    assert r_ovf.error is True

    # 4. Non-canonical emitter index keys ('00', '+0') rejected
    for bad_idx in ("00", "+0", " 0 "):
        r_idx = await cal_tool.async_call(
            hass,
            ToolInput(
                tool_name=cal_tool.name,
                tool_args={
                    "updates": {
                        "spaces": {
                            "first_floor": {"emitters": {bad_idx: {"offset": 1.0}}}
                        }
                    },
                    "note": "Bad emitter index",
                },
            ),
            ctx,
        )
        assert r_idx.error is True, bad_idx

    # 5. Producer sensor classified as PRODUCER_SENSOR and included in default history query
    snap = await snap_tool.async_call(
        hass, ToolInput(tool_name=snap_tool.name, tool_args={}), ctx
    )
    assert (
        snap.data["scoped_history_entities"]["sensor.heat_pump_producer"]
        == HistoryEntityRole.PRODUCER_SENSOR.value
    )

    t0 = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=1)
    fake_rec = MagicMock()
    fake_rec.async_add_executor_job = AsyncMock(
        return_value={
            "climate.first_floor_space": [
                State(
                    "climate.first_floor_space",
                    "heat",
                    {
                        "phase": "dual_fuel",
                        "current_boost": 2.0,
                        "hvac_action": "heating",
                    },
                    last_updated=t0,
                )
            ],
            "sensor.heat_pump_producer": [
                State(
                    "sensor.heat_pump_producer",
                    "heating",
                    {"current_cop": 3.2, "capacity_derate_pct": 95.0},
                    last_updated=t0,
                )
            ],
        }
    )
    with patch("homeassistant.components.recorder.get_instance", return_value=fake_rec):
        h_res = await hist_tool.async_call(
            hass,
            ToolInput(
                tool_name=hist_tool.name,
                tool_args={"start_time": t0.isoformat(), "end_time": t1.isoformat()},
            ),
            ctx,
        )
    assert not h_res.error
    assert "sensor.heat_pump_producer" in h_res.data["entities"]
    hp_attrs = h_res.data["entities"]["sensor.heat_pump_producer"]["events"][0][
        "attributes"
    ]
    assert hp_attrs["current_cop"] == 3.2
    ff_attrs = h_res.data["entities"]["climate.first_floor_space"]["events"][0][
        "attributes"
    ]
    assert ff_attrs["phase"] == "dual_fuel"
    assert ff_attrs["current_boost"] == 2.0

    # Whitespace-only entity_ids rejected both at tool schema (ToolResult error) and history_io helper layer
    h_ws_tool = await hist_tool.async_call(
        hass,
        ToolInput(
            tool_name=hist_tool.name,
            tool_args={
                "start_time": t0.isoformat(),
                "end_time": t1.isoformat(),
                "entity_ids": ["   "],
            },
        ),
        ctx,
    )
    assert h_ws_tool.error is True
    assert "error" in h_ws_tool.data
    h_ws_direct = await async_get_hvac_state_history(
        hass,
        manager,
        start_time=t0.isoformat(),
        end_time=t1.isoformat(),
        entity_ids=["   "],
    )
    assert "error" in h_ws_direct

    # 6. Tampered backup: invalid calibration_notes & wrong container type rejected
    backup = (
        await exp_tool.async_call(
            hass, ToolInput(tool_name=exp_tool.name, tool_args={}), ctx
        )
    ).data
    for mutate in (
        lambda b: b["options"].__setitem__(CONF_CALIBRATION_NOTES, 123),
        lambda b: b["options"].__setitem__(CONF_CALIBRATION_NOTES, "abc"),
        lambda b: b["options"].__setitem__(CONF_PRODUCERS, []),
        lambda b: b["options"].__setitem__(CONF_SPACES, {}),
    ):
        bad_b = copy.deepcopy(backup)
        mutate(bad_b)
        rr = await res_tool.async_call(
            hass, ToolInput(tool_name=res_tool.name, tool_args={"backup": bad_b}), ctx
        )
        assert rr.error is True

    # 7. Own-entity guard & custom-profile usage guard still enforce when manager is None
    ent_reg = er.async_get(hass)
    ent_reg.async_get_or_create(
        "climate",
        DOMAIN,
        "hvac_fusion_first_floor_space",
        suggested_object_id="first_floor_space",
    )
    custom_hp = {
        "make": "Acme",
        "model": "Guard-12",
        "producer_type": "inverter_heat_pump",
        "min_operational_temp_f": -5.0,
        "heating_performance": {
            "full_load_cop": {"47": 3.5, "17": 2.2},
            "part_load_cop": {"47": 4.2, "17": 2.8},
            "capacity_percentage": {"47": 100.0, "17": 95.0},
        },
    }
    cp_id, _, _ = await async_save_custom_profile(hass, "acme", "guard_12", custom_hp)
    opts_with_cp = copy.deepcopy(dict(entry.options))
    opts_with_cp[CONF_PRODUCERS]["hp"][CONF_PROFILE] = cp_id
    hass.config_entries.async_update_entry(entry, options=opts_with_cp)

    # Unload manager from hass.data so get_manager(hass) returns None
    hass.data[DOMAIN].clear()
    own_res = await cal_tool.async_call(
        hass,
        ToolInput(
            tool_name=cal_tool.name,
            tool_args={
                "updates": {
                    "spaces": {
                        "first_floor": {"temp_sensors": ["climate.first_floor_space"]}
                    }
                },
                "note": "Own entity when unloaded",
            },
        ),
        ctx,
    )
    assert own_res.error is True

    del_unloaded = await del_tool.async_call(
        hass,
        ToolInput(tool_name=del_tool.name, tool_args={"profile_id": cp_id}),
        ctx,
    )
    assert del_unloaded.error is True
    assert "hp" in del_unloaded.data["error"]

    # 8. Shared-boiler SECONDARY space reports SHARED_BOILER_SECONDARY in recovery rates
    opts_sec = _base_options()
    opts_sec[CONF_SPACES][0]["shared_boiler_role"] = "secondary"
    _, mgr_sec, _ = await _setup_loaded_manager(hass, opts_sec)
    sec_rates = estimate_space_recovery_rates(
        topology=mgr_sec.topology,
        outdoor_temp=30.0,
        space_temps={"first_floor": 64.0},
    )
    assert (
        sec_rates["first_floor"]["sources"][RecoverySourceKind.BOILER.value]["note"]
        == RecoveryRateUnavailableReason.SHARED_BOILER_SECONDARY.value
    )


@pytest.mark.asyncio
async def test_all_bundled_advisor_guides_load_offline_without_internal_jargon(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    """All 4 bundled Advisor guides list and load cleanly offline with zero internal tier jargon."""
    hass.config.config_dir = str(tmp_path)
    expected_ids = {
        "equipment_profile_builder",
        "fusion_commissioning_and_sensors",
        "fusion_physics_calibration",
        "schedule_efficiency_audit",
    }
    with patch(
        "custom_components.hvac_fusion.advisor_store._get_clientsession_safe",
        return_value=None,
    ):
        listed = await async_list_advisor_guides(hass)
        assert {g["id"] for g in listed["guides"]} == expected_ids
        for guide_id in sorted(expected_ids):
            doc = await async_get_advisor_guide(hass, guide_id)
            assert "error" not in doc, guide_id
            assert doc["source"] == AdvisorGuideSource.BUNDLED.value
            content = doc["content"]
            assert len(content.strip()) > 200
            assert not re.search(r"\btier[\s_-]?[1-4]\b", content, re.I), guide_id


@pytest.mark.asyncio
async def test_get_ui_structure_tool_matches_strings_json(hass: HomeAssistant) -> None:
    """hvac_fusion__get_ui_structure mirrors strings.json verbatim with zero drift."""
    import json

    ctx = _make_llm_context()
    llm_tools = async_get_tools(hass, ctx, LLM_API_HOME_ASSISTANT)
    assert llm_tools is not None
    assert "hvac_fusion__get_ui_structure" in (llm_tools.prompt or "")
    tool = next(t for t in llm_tools.tools if t.name == "hvac_fusion__get_ui_structure")
    res = await tool.async_call(hass, ToolInput(tool_name=tool.name, tool_args={}), ctx)
    assert res.error is False
    data = res.data

    strings_path = (
        Path(__file__).resolve().parent.parent
        / "custom_components"
        / "hvac_fusion"
        / "strings.json"
    )
    strings_data = json.loads(strings_path.read_text(encoding="utf-8"))
    options_steps = strings_data["options"]["step"]

    assert data["root_menu"] == options_steps["init"]["menu_options"]
    assert options_steps["init"]["menu_options"]["finish"] in data["commit_required"]
    assert {
        "add_producer",
        "delete_producer",
        "add_space",
        "delete_space",
        "add_emitter",
        "delete_emitter",
        "change_physical_entity_id",
        "toggle_control_enabled",
        "change_heat_pump_safety_band",
    }.issubset(set(data["gui_only_tasks"]))
    assert "Delete this emitter" in data["gui_only_tasks"]["delete_emitter"]
    assert "Save & Exit" in data["gui_only_tasks"]["toggle_control_enabled"]

    # Recursively verify every step, section, and field label matches strings.json verbatim
    visited_steps: set[str] = set()

    def _verify_tree(nodes: dict[str, Any]) -> None:
        for step_id, node in nodes.items():
            assert step_id in options_steps, f"Unknown step_id {step_id}"
            visited_steps.add(step_id)
            raw = options_steps[step_id]
            assert node["title"] == raw["title"]

            sec_keys: set[str] = set()
            for sec_id, sec in node.get("sections", {}).items():
                raw_sec = raw["sections"][sec_id]
                assert sec["name"] == raw_sec["name"]
                for fk, flabel in sec["fields"].items():
                    assert flabel == raw_sec["data"][fk]
                    sec_keys.add(fk)

            for fk, flabel in node.get("fields", {}).items():
                assert fk not in sec_keys, f"Duplicate section field {fk} in {step_id}"
                assert flabel == raw["data"][fk]

            if "children" in node:
                _verify_tree(node["children"])

    _verify_tree(data["menus"])
    assert {
        "global_settings",
        "producers_menu",
        "producer_add",
        "producer_edit",
        "spaces_menu",
        "space_add",
        "space_manage",
        "space_edit",
        "presets_menu",
        "preset_add",
        "preset_edit",
        "emitters_menu",
        "emitter_add",
        "emitter_edit",
        "space_delete",
        "policies_menu",
    }.issubset(visited_steps)

    # Confirm 1-based vs 0-based emitter index guidance is present
    emitters_notes = " ".join(
        data["menus"]["spaces_menu"]["children"]["space_manage"]["children"][
            "emitters_menu"
        ]["notes"]
    )
    assert "1-based" in emitters_notes and "0-based" in emitters_notes


@pytest.mark.asyncio
async def test_update_calibration_allows_note_only_commissioning_record(
    hass: HomeAssistant,
) -> None:
    """updates={} records a commissioning verification note without reloading or mutating params."""
    entry, mgr, _ = await _setup_loaded_manager(hass, _base_options())
    ctx = _make_llm_context()
    llm_tools = async_get_tools(hass, ctx, LLM_API_HOME_ASSISTANT)
    assert llm_tools is not None
    cal_tool = next(
        t for t in llm_tools.tools if t.name == "hvac_fusion__update_calibration"
    )

    with patch.object(
        hass.config_entries, "async_reload", new_callable=AsyncMock
    ) as mock_reload:
        res = await cal_tool.async_call(
            hass,
            ToolInput(
                tool_name=cal_tool.name,
                tool_args={
                    "updates": {},
                    "note": "Commissioning verified: ODU grouping and shared boiler zones confirmed.",
                },
            ),
            ctx,
        )

    assert res.error is False
    assert res.data["updated"] is True
    assert res.data["changes"] == []
    assert res.data["note_recorded"]["changed_paths"] == []
    assert "ODU grouping" in res.data["note_recorded"]["note"]
    mock_reload.assert_not_called()
    assert len(entry.options[CONF_CALIBRATION_NOTES]) == 1
    assert len(mgr.conf[CONF_CALIBRATION_NOTES]) == 1


@pytest.mark.asyncio
async def test_primary_outdoor_and_space_temp_sensor_calibration_and_snapshot_fields(
    hass: HomeAssistant,
) -> None:
    """Primary outdoor/space sensors calibrate & restore cleanly; snapshot includes priority & resolved_afue."""
    opts = _base_options()
    opts[CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES] = [
        "weather.nws_backup",
        "sensor.pws_outdoor",
    ]
    opts[CONF_PRODUCERS]["steam"] = {
        CONF_NAME: "Steam Boiler",
        CONF_TYPE: "steam_boiler",
        CONF_FUEL_TYPE: "natural_gas",
        CONF_NOMINAL_BTU: 90000.0,
    }
    hass.states.async_set("weather.nws_backup", "31.0", {"temperature": 31.0})
    hass.states.async_set("sensor.pws_outdoor", "30.5")
    hass.states.async_set("sensor.living_room_ambient", "67.5")
    entry, _, _ = await _setup_loaded_manager(hass, opts)
    ctx = _make_llm_context()
    llm_tools = async_get_tools(hass, ctx, LLM_API_HOME_ASSISTANT)
    assert llm_tools is not None
    by_name = {t.name: t for t in llm_tools.tools}

    # 1. Snapshot exposes spaces[].priority and producers.*.resolved_afue
    snap_res = await by_name["hvac_fusion__get_diagnostic_snapshot"].async_call(
        hass,
        ToolInput(tool_name="hvac_fusion__get_diagnostic_snapshot", tool_args={}),
        ctx,
    )
    assert snap_res.error is False
    assert snap_res.data["spaces"][0]["priority"] == 5
    assert snap_res.data["producers"]["boiler"]["resolved_afue"] == pytest.approx(0.95)
    assert snap_res.data["producers"]["steam"]["resolved_afue"] == pytest.approx(0.81)

    # 2. Export backup before updating primary outdoor & space temp_sensor
    exp_res = await by_name["hvac_fusion__export_config_backup"].async_call(
        hass,
        ToolInput(tool_name="hvac_fusion__export_config_backup", tool_args={}),
        ctx,
    )
    assert exp_res.error is False
    backup = exp_res.data

    # 3. Promote sensor.pws_outdoor to primary (auto-dedupes from fallbacks) & swap space temp_sensor
    cal_res = await by_name["hvac_fusion__update_calibration"].async_call(
        hass,
        ToolInput(
            tool_name="hvac_fusion__update_calibration",
            tool_args={
                "updates": {
                    CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.pws_outdoor",
                    CONF_SPACES: {
                        "first_floor": {
                            CONF_TEMP_SENSOR: "sensor.living_room_ambient",
                        }
                    },
                },
                "note": "Promoted local PWS and replaced blended primary space sensor.",
            },
        ),
        ctx,
    )
    assert cal_res.error is False
    assert entry.options[CONF_OUTDOOR_TEMPERATURE_ENTITY] == "sensor.pws_outdoor"
    assert entry.options[CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES] == [
        "weather.nws_backup"
    ]
    assert (
        entry.options[CONF_SPACES][0][CONF_TEMP_SENSOR] == "sensor.living_room_ambient"
    )

    # 4. Reject invalid domain or null on primary outdoor / space temp_sensor
    bad_out = await by_name["hvac_fusion__update_calibration"].async_call(
        hass,
        ToolInput(
            tool_name="hvac_fusion__update_calibration",
            tool_args={
                "updates": {CONF_OUTDOOR_TEMPERATURE_ENTITY: "light.porch"},
                "note": "Invalid outdoor domain",
            },
        ),
        ctx,
    )
    assert bad_out.error is True

    bad_space = await by_name["hvac_fusion__update_calibration"].async_call(
        hass,
        ToolInput(
            tool_name="hvac_fusion__update_calibration",
            tool_args={
                "updates": {CONF_SPACES: {"first_floor": {CONF_TEMP_SENSOR: None}}},
                "note": "Null primary space temp_sensor",
            },
        ),
        ctx,
    )
    assert bad_space.error is True

    # 5. Backup restore reverts both primary outdoor & space temp_sensor
    res_restore = await by_name["hvac_fusion__restore_config_backup"].async_call(
        hass,
        ToolInput(
            tool_name="hvac_fusion__restore_config_backup",
            tool_args={"backup": backup},
        ),
        ctx,
    )
    assert res_restore.error is False
    assert entry.options[CONF_OUTDOOR_TEMPERATURE_ENTITY] == "sensor.outdoor_temp"
    assert entry.options[CONF_SPACES][0][CONF_TEMP_SENSOR] == "sensor.ff_temp"


@pytest.mark.asyncio
async def test_history_preserves_weather_temp_and_cost_overhead_attrs(
    hass: HomeAssistant,
):
    """Verify get_state_history retains weather.temperature and cost/crossover diagnostic attrs."""
    from custom_components.hvac_fusion.history_io import _compact_state_row

    w_row = _compact_state_row(
        "weather.nws",
        {
            "state": "cloudy",
            "attributes": {
                "temperature": 36.0,
                "temperature_unit": "°F",
                "humidity": 65,
                "wind_speed": 10,
            },
            "last_updated": "2026-12-23T15:00:00+00:00",
        },
    )
    assert w_row["state"] == "cloudy"
    assert w_row["attributes"] == {
        "temperature": 36.0,
        "temperature_unit": "°F",
        "humidity": 65,
    }

    xover_row = _compact_state_row(
        "sensor.hvac_fusion_economic_crossover_temperature",
        {
            "state": "28.1",
            "attributes": {
                "outdoor_temp": 36.0,
                "outdoor_temp_source": "primary",
                "break_even_cop": 2.95,
            },
            "last_updated": "2026-12-23T15:00:00+00:00",
        },
    )
    assert xover_row["attributes"]["outdoor_temp"] == 36.0

    cost_row = _compact_state_row(
        "sensor.hvac_fusion_estimated_heating_cost_rate",
        {
            "state": "0.189",
            "attributes": {
                "dispatch_status": "suboptimal",
                "dispatch_overhead_reason": "Dispatch constraint (Primary Bedroom)",
                "comfort_overhead_cost_per_hr": 0.0086,
                "optimal_cost_per_hr": 0.1803,
                "total_heat_loss_btu_per_hr": 8278.9,
            },
            "last_updated": "2026-12-23T15:00:00+00:00",
        },
    )
    assert cost_row["attributes"]["comfort_overhead_cost_per_hr"] == 0.0086
    assert (
        cost_row["attributes"]["dispatch_overhead_reason"]
        == "Dispatch constraint (Primary Bedroom)"
    )
    assert cost_row["attributes"]["total_heat_loss_btu_per_hr"] == 8278.9


@pytest.mark.asyncio
async def test_update_calibration_note_limit_and_truncation_warning(
    hass: HomeAssistant,
):
    """Verify calibration notes allow up to 800 chars and warn explicitly if truncated."""
    entry, _, _ = await _setup_loaded_manager(hass, _base_options())
    ctx = _make_llm_context()
    llm_tools = async_get_tools(hass, ctx, LLM_API_HOME_ASSISTANT)
    assert llm_tools is not None
    cal_tool = next(
        t for t in llm_tools.tools if t.name == "hvac_fusion__update_calibration"
    )

    note_500 = "A" * 500
    res_ok = await cal_tool.async_call(
        hass,
        ToolInput(
            tool_name="hvac_fusion__update_calibration",
            tool_args={"updates": {}, "note": note_500},
        ),
        ctx,
    )
    assert res_ok.error is False
    assert res_ok.data["note_recorded"]["note"] == note_500
    assert "note_truncated" not in res_ok.data

    note_950 = "B" * 950
    res_trunc = await cal_tool.async_call(
        hass,
        ToolInput(
            tool_name="hvac_fusion__update_calibration",
            tool_args={"updates": {}, "note": note_950},
        ),
        ctx,
    )
    assert res_trunc.error is False
    assert len(res_trunc.data["note_recorded"]["note"]) == 800
    assert res_trunc.data["note_truncated"] is True
    assert res_trunc.data["original_note_length"] == 950
    assert res_trunc.data["max_note_length"] == 800
    assert entry.options["calibration_notes"][-1]["note"] == "B" * 800


@pytest.mark.asyncio
async def test_mcp_profile_catalog_and_get_profile_tools(
    hass: HomeAssistant, tmp_path: Path
):
    """Verify get_profile_catalog and get_profile return bundled, custom, remote, and schema JSON."""
    import json

    hass.config.config_dir = str(tmp_path)
    ctx = _make_llm_context()
    llm_tools = async_get_tools(hass, ctx, LLM_API_HOME_ASSISTANT)
    assert llm_tools is not None
    by_name = {t.name: t for t in llm_tools.tools}

    # Save a custom profile so it appears in catalog and can be read back
    sample_boiler = {
        "make": "TestCo",
        "model": "CondensMax",
        "series": "CondensMax",
        "producer_type": "modulating_boiler",
        "fuel_type": "natural_gas",
        "rated_afue": 0.95,
        "turndown_ratio": 10.0,
    }
    save_res = await by_name["hvac_fusion__save_custom_profile"].async_call(
        hass,
        ToolInput(
            tool_name="hvac_fusion__save_custom_profile",
            tool_args={
                "manufacturer_slug": "testco",
                "model_slug": "condensmax",
                "profile": sample_boiler,
            },
        ),
        ctx,
    )
    assert save_res.error is False

    # Seed a cached remote profile and cached v1 schema for offline-safe MCP testing
    remote_dir = tmp_path / ".storage" / DOMAIN / "profiles" / "producers" / "burnham"
    remote_dir.mkdir(parents=True, exist_ok=True)
    (remote_dir / "alta.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "make": "Burnham",
                "series": "Alta",
                "producer_type": "modulating_boiler",
                "rated_afue": 0.95,
                "turndown_ratio": 7.5,
            }
        ),
        encoding="utf-8",
    )
    schema_path = tmp_path / ".storage" / DOMAIN / "profiles" / "producer.schema.json"
    schema_path.write_text(
        json.dumps({"$schema": "https://json-schema.org/draft/2020-12/schema"}),
        encoding="utf-8",
    )

    with (
        patch(
            "custom_components.hvac_fusion.profile_store.async_fetch_remote_index",
            AsyncMock(
                return_value=[
                    {
                        "value": "burnham/alta.json",
                        "label": "Burnham Alta (Natural Gas)",
                        "category": "modulating_boiler",
                        "make": "Burnham",
                        "series": "Alta",
                        "model": "",
                        "fuel": "natural_gas",
                    }
                ]
            ),
        ),
        patch(
            "custom_components.hvac_fusion.profile_store.async_ensure_profiles",
            AsyncMock(return_value=False),
        ),
        patch(
            "custom_components.hvac_fusion.profile_store._get_clientsession_safe",
            return_value=None,
        ),
    ):
        cat_all = await by_name["hvac_fusion__get_profile_catalog"].async_call(
            hass,
            ToolInput(tool_name="hvac_fusion__get_profile_catalog", tool_args={}),
            ctx,
        )
        assert cat_all.error is False
        ids = {p["profile_id"] for p in cat_all.data["profiles"]}
        assert "burnham/alta.json" in ids
        assert "custom/testco/condensmax.json" in ids
        assert "generic/cold_climate_heat_pump.json" in ids

        cat_filtered = await by_name["hvac_fusion__get_profile_catalog"].async_call(
            hass,
            ToolInput(
                tool_name="hvac_fusion__get_profile_catalog",
                tool_args={"category": "modulating_boiler", "query": "condensmax"},
            ),
            ctx,
        )
        assert cat_filtered.error is False
        assert [p["profile_id"] for p in cat_filtered.data["profiles"]] == [
            "custom/testco/condensmax.json"
        ]

        p_custom = await by_name["hvac_fusion__get_profile"].async_call(
            hass,
            ToolInput(
                tool_name="hvac_fusion__get_profile",
                tool_args={"profile_id": "custom/testco/condensmax.json"},
            ),
            ctx,
        )
        assert p_custom.error is False
        assert p_custom.data["source"] == "custom"
        assert p_custom.data["profile"]["rated_afue"] == 0.95

        p_remote = await by_name["hvac_fusion__get_profile"].async_call(
            hass,
            ToolInput(
                tool_name="hvac_fusion__get_profile",
                tool_args={"profile_id": "burnham/alta"},
            ),
            ctx,
        )
        assert p_remote.error is False
        assert p_remote.data["profile_id"] == "burnham/alta.json"
        assert p_remote.data["profile"]["turndown_ratio"] == 7.5

        p_generic = await by_name["hvac_fusion__get_profile"].async_call(
            hass,
            ToolInput(
                tool_name="hvac_fusion__get_profile",
                tool_args={"profile_id": "generic/cold_climate_heat_pump.json"},
            ),
            ctx,
        )
        assert p_generic.error is False
        assert p_generic.data["source"] == "bundled"
        assert p_generic.data["profile"]["producer_type"] == "inverter_heat_pump"

        p_schema = await by_name["hvac_fusion__get_profile"].async_call(
            hass,
            ToolInput(
                tool_name="hvac_fusion__get_profile",
                tool_args={"profile_id": "schema"},
            ),
            ctx,
        )
        assert p_schema.error is False
        assert "$schema" in p_schema.data["schema"]

        p_bad = await by_name["hvac_fusion__get_profile"].async_call(
            hass,
            ToolInput(
                tool_name="hvac_fusion__get_profile",
                tool_args={"profile_id": "../secrets/passwords.json"},
            ),
            ctx,
        )
        assert p_bad.error is True


@pytest.mark.asyncio
async def test_mcp_producer_offline_and_gui_only_freeze_protection(
    hass: HomeAssistant,
) -> None:
    """producers.<id>.offline is MCP-writable & backup-restorable; freeze_protection_temp_f is GUI-only."""
    from custom_components.hvac_fusion.const import (
        CONF_FREEZE_PROTECTION_TEMP_F,
        CONF_OFFLINE,
    )

    opts = _base_options()
    opts[CONF_FREEZE_PROTECTION_TEMP_F] = 43.0
    entry, _, _ = await _setup_loaded_manager(hass, opts)
    ctx = _make_llm_context()
    llm_tools = async_get_tools(hass, ctx, LLM_API_HOME_ASSISTANT)
    assert llm_tools is not None
    assert "offline" in (llm_tools.prompt or "").lower()
    by_name = {t.name: t for t in llm_tools.tools}

    # Export backup while boiler is online
    backup_res = await by_name["hvac_fusion__export_config_backup"].async_call(
        hass,
        ToolInput(tool_name="hvac_fusion__export_config_backup", tool_args={}),
        ctx,
    )
    assert backup_res.error is False
    backup = backup_res.data

    # Mark boiler offline via update_calibration (e.g. seasonal shutdown / failure)
    with patch.object(hass.config_entries, "async_reload", new_callable=AsyncMock):
        off_res = await by_name["hvac_fusion__update_calibration"].async_call(
            hass,
            ToolInput(
                tool_name="hvac_fusion__update_calibration",
                tool_args={
                    "updates": {"producers": {"boiler": {"offline": True}}},
                    "note": "Boiler failed; route heating to heat pumps until repaired.",
                },
            ),
            ctx,
        )
    assert off_res.error is False
    assert off_res.data["changes"] == [
        {"path": "producers.boiler.offline", "before": False, "after": True}
    ]
    assert entry.options[CONF_PRODUCERS]["boiler"][CONF_OFFLINE] is True

    # Reject non-boolean offline value
    bad_off = await by_name["hvac_fusion__update_calibration"].async_call(
        hass,
        ToolInput(
            tool_name="hvac_fusion__update_calibration",
            tool_args={
                "updates": {"producers": {"boiler": {"offline": "yes"}}},
                "note": "Invalid offline type",
            },
        ),
        ctx,
    )
    assert bad_off.error is True

    # Reject freeze_protection_temp_f via update_calibration (strictly GUI-only)
    bad_fp = await by_name["hvac_fusion__update_calibration"].async_call(
        hass,
        ToolInput(
            tool_name="hvac_fusion__update_calibration",
            tool_args={
                "updates": {CONF_FREEZE_PROTECTION_TEMP_F: 40.0},
                "note": "Should be rejected",
            },
        ),
        ctx,
    )
    assert bad_fp.error is True

    # Modify GUI-only freeze_protection_temp_f after backup, then restore backup:
    # boiler.offline must revert to False while freeze_protection_temp_f stays preserved
    mutated = copy.deepcopy(dict(entry.options))
    mutated[CONF_FREEZE_PROTECTION_TEMP_F] = 48.0
    hass.config_entries.async_update_entry(entry, options=mutated)

    with patch.object(hass.config_entries, "async_reload", new_callable=AsyncMock):
        restore_res = await by_name["hvac_fusion__restore_config_backup"].async_call(
            hass,
            ToolInput(
                tool_name="hvac_fusion__restore_config_backup",
                tool_args={"backup": backup},
            ),
            ctx,
        )
    assert restore_res.error is False
    assert CONF_OFFLINE not in entry.options[CONF_PRODUCERS]["boiler"]
    assert entry.options[CONF_FREEZE_PROTECTION_TEMP_F] == 48.0
    assert (
        CONF_FREEZE_PROTECTION_TEMP_F in restore_res.data["preserved_gui_only_fields"]
    )

    # Confirm get_ui_structure routes freeze protection through limits_section and drops toggle_producer_offline
    ui_res = await by_name["hvac_fusion__get_ui_structure"].async_call(
        hass, ToolInput(tool_name="hvac_fusion__get_ui_structure", tool_args={}), ctx
    )
    assert ui_res.error is False
    assert "change_freeze_protection_threshold" in ui_res.data["gui_only_tasks"]
    assert (
        "Operating & Safety Limits"
        in ui_res.data["gui_only_tasks"]["change_freeze_protection_threshold"]
    )
    assert "toggle_producer_offline" not in ui_res.data["gui_only_tasks"]
