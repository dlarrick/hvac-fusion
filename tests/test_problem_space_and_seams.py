"""Problem-space invariants, runtime stateful seams, and MCP/service contract tests for hvac-fusion.

Covers:
  1. Dispatcher runtime seams: clamped cycling with emitter_offset, unavailable emitter non-spam,
     furnace & switch.* emitter actuation, and closed-loop compensation multi-step stability
  2. Climate entity seams: manual set_temperature / set_hvac_mode(OFF) vs comfort_boost,
     startup schedule=None race preserving restored state & rapid_recovery
  3. Sensor runtime seams: °C -> °F conversion for outdoor & indoor sensors, accurate
     outdoor_temp_age_minutes reporting
  4. Pure-Python math invariants: CostTracker lockout zero-cost & algebraic conservation,
     DegreeDayTracker clock-skew/diurnal invariants, estimate_space_recovery_rates matrix,
     sensor_synthesis weight-conservation & CI bounds, and calibration_io backup/GUI-only guards
  5. Deterministic MCP & service contract sync: services.yaml <-> services.py parity,
     comfort_boost argument validation, history_io <-> Advisor guide attribute parity, and
     get_space_schedules / update_space_schedule supported_hvac_modes contract
"""

from __future__ import annotations

import pathlib
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
import yaml
from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    ATTR_TARGET_TEMP_HIGH,
    ATTR_TARGET_TEMP_LOW,
    HVACMode,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_TEMPERATURE,
    ATTR_UNIT_OF_MEASUREMENT,
    CONF_ID,
    CONF_NAME,
    STATE_OFF,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import ServiceValidationError
from hvac_crossover import (
    ComfortRange,
    CoordinatorConfig,
    DualFuelCoordinator,
    FurnaceProducer,
    FurnaceRegister,
    HydronicEmitter,
    InverterHeatPumpProducer,
    MiniSplitHead,
    ModulatingBoilerProducer,
    Space,
    SpaceCondition,
    SystemSnapshot,
    SystemTopology,
    TariffSchedule,
)
from hvac_crossover.models.enums import (
    HvacAction,
    HvacMode,
    RecoveryMode,
    SharedBoilerRole,
    SystemPhase,
)
from hvac_crossover.models.plan import (
    Diagnostics,
    DispatchPlan,
    ProducerDirective,
    SpaceDirective,
)

from custom_components.hvac_fusion.calibration_io import (
    async_export_config_backup,
    async_restore_config_backup,
    async_update_calibration,
)
from custom_components.hvac_fusion.climate import (
    HvacFusionSpaceClimate,
)
from custom_components.hvac_fusion.const import (
    CONF_CONTROL_ENABLED,
    CONF_EMITTERS,
    CONF_FREEZE_PROTECTION_TEMP_F,
    CONF_HEAT_PUMP_SAFETY_BAND_F,
    CONF_MAX_COMFORT_BOOST_F,
    CONF_OUTDOOR_TEMPERATURE_ENTITY,
    CONF_PRODUCER,
    CONF_PRODUCERS,
    CONF_SPACES,
    CONF_TEMP_SENSOR,
    CONF_TYPE,
    DOMAIN,
    EmitterConfigType,
    OccupancySensorKind,
    RecoveryRateUnavailableReason,
    RoomOccupancyOverride,
    RoomSelector,
    TempSensorKind,
)
from custom_components.hvac_fusion.cost_tracker import (
    CostTracker,
    DegreeDayTracker,
    estimate_space_recovery_rates,
)
from custom_components.hvac_fusion.dispatcher import (
    _compute_compensated_target,
    async_dispatch_subsidiary_commands,
)
from custom_components.hvac_fusion.history_io import (
    _CLIMATE_ATTRS,
    _SENSOR_ATTRS,
)
from custom_components.hvac_fusion.schedule_io import (
    async_get_space_schedules,
    async_update_space_schedule,
)
from custom_components.hvac_fusion.sensor_runtime import (
    SpaceAndOutdoorSensorRuntime,
)
from custom_components.hvac_fusion.sensor_synthesis import (
    OccupancySensorReading,
    RoomSensingOverride,
    TempSensorReading,
    synthesize_space_temperature,
)
from custom_components.hvac_fusion.services import async_register_services

T0 = datetime(2026, 12, 31, 14, 0, 0, tzinfo=UTC)


def _make_mock_manager(hass: HomeAssistant) -> MagicMock:
    mgr = MagicMock()
    mgr.hass = hass
    mgr.cycling_band = 1.0
    mgr.max_comfort_boost_f = 5.0
    mgr.MINI_SPLIT_OVERSHOOT_OFF_F = 2.0
    mgr.MINI_SPLIT_OVERSHOOT_REARM_F = 1.0
    mgr._cycling_state = {}
    mgr._cycling_logged = set()
    mgr._overshoot_standby = set()
    mgr._emitter_compensation = {}
    mgr._emitter_on_state = {}
    mgr.emitter_entity_map = {}
    mgr.emitter_types = {}
    mgr.emitter_zones = {}
    mgr.emitter_offsets = {}
    mgr.spaces_config = []
    mgr.topology = None
    return mgr


# ---------------------------------------------------------------------------
# 1. Runtime Dispatcher Seams
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_clamped_cycling_uses_space_base_temp_not_emitter_offset_shifted(
    hass: HomeAssistant,
) -> None:
    """Clamped cycling must regulate synthesized room temp around base_temp, not base_temp + emitter_offset."""
    service_calls: list[tuple[str, str, dict]] = []

    async def _rec(call):
        service_calls.append((call.domain, call.service, dict(call.data)))

    hass.services.async_register("climate", "set_hvac_mode", _rec)
    hass.services.async_register("climate", "set_temperature", _rec)

    # Mini-split min_temp=61, base_temp=62, emitter_offset=-3.0 -> ideal_temp=59.0 (clamped to 61.0!)
    # Synthesized room temp is 60.5°F (< base_temp - 1.0 = 61.0°F -> MUST cycle ON!
    # Bug: using ideal_temp=59.0 puts on_threshold=58.0°F so room freezes to 58°F before turning ON!)
    hass.states.async_set(
        "climate.lr_mini",
        HVACMode.OFF,
        {"min_temp": 61.0, "max_temp": 88.0, "current_temperature": 57.5},
    )

    mgr = _make_mock_manager(hass)
    mgr.emitter_entity_map = {"lr_hp_0": "climate.lr_mini"}
    mgr.emitter_types = {"lr_hp_0": EmitterConfigType.MINI_SPLIT.value}
    mgr.emitter_offsets = {"lr_hp_0": -3.0}
    mgr.spaces_config = [{CONF_ID: "lr", CONF_NAME: "LR"}]
    mgr.get_space_temp_synthesis = MagicMock(
        return_value=SimpleNamespace(comfort_temp=60.5, degraded=False)
    )

    plan = DispatchPlan(
        space_directives={
            "lr": SpaceDirective(
                space_id="lr",
                action=HvacAction.HEATING,
                hvac_mode=HvacMode.HEAT,
                target_temp=62.0,
                active_delivery_unit_ids=["lr_hp_0"],
                active_producer_id="odu1",
            )
        },
        producer_directives={
            "odu1": ProducerDirective(
                producer_id="odu1", operational_mode=HvacMode.HEAT, is_active=True
            )
        },
        diagnostics=Diagnostics(
            economic_crossover_temp=35.0,
            system_phase=SystemPhase.PLATEAU_MAINTENANCE,
        ),
    )

    await async_dispatch_subsidiary_commands(mgr, plan, dry_run=False)
    assert mgr._cycling_state.get("lr_hp_0") is True
    assert any(
        svc == "set_hvac_mode" and data.get(ATTR_HVAC_MODE) == HVACMode.HEAT
        for _, svc, data in service_calls
    )


@pytest.mark.asyncio
async def test_unavailable_emitter_not_spammed_off_in_standby_or_clamped_off(
    hass: HomeAssistant,
) -> None:
    """Unavailable emitters parked in overshoot standby or clamped-off must not be spammed with set_hvac_mode(off)."""
    service_calls: list[tuple[str, str, dict]] = []

    async def _rec(call):
        service_calls.append((call.domain, call.service, dict(call.data)))

    hass.services.async_register("climate", "set_hvac_mode", _rec)
    hass.services.async_register("climate", "set_temperature", _rec)

    hass.states.async_set(
        "climate.ms_standby",
        STATE_UNAVAILABLE,
        {"min_temp": 61.0, "max_temp": 88.0},
    )
    hass.states.async_set(
        "climate.ms_clamped",
        STATE_UNKNOWN,
        {"min_temp": 61.0, "max_temp": 88.0},
    )

    mgr = _make_mock_manager(hass)
    mgr.emitter_entity_map = {
        "s1_hp_0": "climate.ms_standby",
        "s2_hp_0": "climate.ms_clamped",
    }
    mgr.emitter_types = {
        "s1_hp_0": EmitterConfigType.MINI_SPLIT.value,
        "s2_hp_0": EmitterConfigType.MINI_SPLIT.value,
    }
    mgr.spaces_config = [
        {CONF_ID: "s1", CONF_NAME: "S1"},
        {CONF_ID: "s2", CONF_NAME: "S2"},
    ]
    # s1 at 71.0°F vs 68.0°F -> overshoot standby; s2 at 60.5°F vs 58.0°F (clamped to 61) -> clamped-off
    mgr.get_space_temp_synthesis = MagicMock(
        side_effect=lambda conf: SimpleNamespace(
            comfort_temp=71.0 if conf[CONF_ID] == "s1" else 60.5, degraded=False
        )
    )

    plan = DispatchPlan(
        space_directives={
            "s1": SpaceDirective(
                space_id="s1",
                action=HvacAction.HEATING,
                hvac_mode=HvacMode.HEAT,
                target_temp=68.0,
                active_delivery_unit_ids=["s1_hp_0"],
                active_producer_id="odu1",
            ),
            "s2": SpaceDirective(
                space_id="s2",
                action=HvacAction.HEATING,
                hvac_mode=HvacMode.HEAT,
                target_temp=58.0,
                active_delivery_unit_ids=["s2_hp_0"],
                active_producer_id="odu1",
            ),
        },
        producer_directives={
            "odu1": ProducerDirective(
                producer_id="odu1", operational_mode=HvacMode.HEAT, is_active=True
            )
        },
        diagnostics=Diagnostics(
            economic_crossover_temp=35.0,
            system_phase=SystemPhase.PLATEAU_MAINTENANCE,
        ),
    )

    await async_dispatch_subsidiary_commands(mgr, plan, dry_run=False)
    assert service_calls == []


@pytest.mark.asyncio
async def test_furnace_and_switch_emitters_actuate_properly(
    hass: HomeAssistant,
) -> None:
    """Furnace emitters (climate or switch) and switch.* hydronic relays must dispatch via their real HA domain."""
    service_calls: list[tuple[str, str, dict]] = []

    async def _rec(call):
        service_calls.append((call.domain, call.service, dict(call.data)))

    hass.services.async_register("climate", "set_hvac_mode", _rec)
    hass.services.async_register("climate", "set_temperature", _rec)
    hass.services.async_register("switch", "turn_on", _rec)
    hass.services.async_register("switch", "turn_off", _rec)

    hass.states.async_set(
        "climate.main_furnace", HVACMode.OFF, {"current_temperature": 65.0}
    )
    hass.states.async_set("switch.zone1_relay", STATE_OFF, {})

    furnace = FurnaceProducer(id="f1", name="Furnace", nominal_btu=80000.0)
    boiler = ModulatingBoilerProducer(id="b1", name="Boiler", nominal_btu=100000.0)
    s1 = Space(
        id="s1",
        name="Main",
        emitters=[FurnaceRegister(id="s1_f1_0", producer_id="f1", name="Reg")],
    )
    s2 = Space(
        id="s2",
        name="Basement",
        emitters=[
            HydronicEmitter(id="s2_b1_0", producer_id="b1", name="Z1", zone_id="z1")
        ],
    )

    mgr = _make_mock_manager(hass)
    mgr.topology = SystemTopology(producers=[furnace, boiler], spaces=[s1, s2])
    mgr.emitter_entity_map = {
        "s1_f1_0": "climate.main_furnace",
        "s2_b1_0": "switch.zone1_relay",
    }
    mgr.emitter_types = {
        "s1_f1_0": EmitterConfigType.FURNACE.value,
        "s2_b1_0": EmitterConfigType.HYDRONIC.value,
    }
    mgr.emitter_zones = {"s2_b1_0": "z1"}
    mgr.spaces_config = [
        {CONF_ID: "s1", CONF_NAME: "Main"},
        {CONF_ID: "s2", CONF_NAME: "Basement"},
    ]
    mgr.get_space_temp_synthesis = MagicMock(
        return_value=SimpleNamespace(comfort_temp=65.0, degraded=False)
    )

    plan = DispatchPlan(
        space_directives={
            "s1": SpaceDirective(
                space_id="s1",
                action=HvacAction.HEATING,
                hvac_mode=HvacMode.HEAT,
                target_temp=68.0,
                active_delivery_unit_ids=["s1_f1_0"],
                active_producer_id="f1",
            ),
            "s2": SpaceDirective(
                space_id="s2",
                action=HvacAction.HEATING,
                hvac_mode=HvacMode.HEAT,
                target_temp=68.0,
                active_delivery_unit_ids=["s2_b1_0"],
                active_producer_id="b1",
            ),
        },
        producer_directives={
            "f1": ProducerDirective(
                producer_id="f1", operational_mode=HvacMode.HEAT, is_active=True
            ),
            "b1": ProducerDirective(
                producer_id="b1",
                operational_mode=HvacMode.HEAT,
                is_active=True,
                active_zones=["z1"],
            ),
        },
        diagnostics=Diagnostics(
            economic_crossover_temp=35.0,
            system_phase=SystemPhase.PLATEAU_MAINTENANCE,
        ),
    )

    await async_dispatch_subsidiary_commands(mgr, plan, dry_run=False)
    assert (
        "climate",
        "set_hvac_mode",
        {ATTR_ENTITY_ID: "climate.main_furnace", ATTR_HVAC_MODE: HVACMode.HEAT},
    ) in service_calls
    assert (
        "switch",
        "turn_on",
        {ATTR_ENTITY_ID: "switch.zone1_relay"},
    ) in service_calls
    # Never invoke climate services on a switch.* entity
    assert not any(
        dom == "climate" and data.get(ATTR_ENTITY_ID) == "switch.zone1_relay"
        for dom, _, data in service_calls
    )


def test_closed_loop_compensation_stability_and_cap_invariants_heat_and_cool(
    hass: HomeAssistant,
) -> None:
    """Multi-step closed-loop compensation in HEAT and COOL stays bounded by ±cap without chatter."""
    mgr = _make_mock_manager(hass)
    mgr.max_comfort_boost_f = 4.0
    space_conf = {CONF_ID: "lr", CONF_NAME: "LR"}

    for mode, base_target in [(HVACMode.HEAT, 68.0), (HVACMode.COOL, 74.0)]:
        # Sweep emitter sensor error across small jitter ±0.25°F around steady offset
        last_cmd: float | None = None
        cmd_changes = 0
        for step in range(20):
            jitter = 0.08 if step % 2 == 0 else -0.08
            t_comfort = 66.0 if mode == HVACMode.HEAT else 76.0
            t_emitter = t_comfort + 2.5 + jitter
            st = State(
                "climate.wall_stat",
                mode,
                {
                    "current_temperature": t_emitter,
                    ATTR_TEMPERATURE: last_cmd if last_cmd is not None else base_target,
                    "target_temp_step": 1.0,
                },
            )
            mgr.get_space_temp_synthesis = MagicMock(
                return_value=SimpleNamespace(comfort_temp=t_comfort, degraded=False)
            )
            res = _compute_compensated_target(
                mgr,
                space_conf,
                st,
                base_ideal_temp=base_target,
                desired_mode=mode,
                mn=50.0,
                mx=85.0,
                is_mini_split=False,
                emitter_offset=0.0,
                entity_id="climate.wall_stat",
            )
            assert abs(res.commanded_temp - base_target) <= 4.0 + 1e-6
            if last_cmd is not None and res.commanded_temp != last_cmd:
                cmd_changes += 1
            last_cmd = res.commanded_temp
        # Anti-chatter hysteresis (0.6 * step = 0.6°F) must absorb ±0.25°F sensor jitter completely
        assert cmd_changes <= 1, f"Command chattered {cmd_changes} times in {mode}"


# ---------------------------------------------------------------------------
# 2. Climate Entity Seams (Comfort Boost + Manual Drag, Startup Schedule Race)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_manual_set_temperature_clears_comfort_boost_no_double_stack(
    hass: HomeAssistant,
) -> None:
    """Dragging manual setpoint while comfort_boost is active must not double-stack the boost offset."""
    mgr = MagicMock()
    mgr.hass = hass
    mgr.conf = {CONF_ID: "coord", CONF_NAME: "Coord", CONF_MAX_COMFORT_BOOST_F: 5.0}
    mgr.entry_id = "entry1"
    mgr.max_comfort_boost_f = 5.0
    mgr.async_evaluate = AsyncMock()
    mgr.get_space_temp_synthesis = MagicMock(
        return_value=SimpleNamespace(
            comfort_temp=68.0,
            physical_temp=68.0,
            uncertainty_f=0.5,
            confidence_range=(67.5, 68.5),
            degraded=False,
            room_contributions=[],
            override_active=False,
            override_clamped=False,
            deadband_clip_note=None,
        )
    )
    mgr.get_space_window_open = MagicMock(return_value=False)
    mgr.is_schedule_locked = MagicMock(return_value=False)

    ent = HvacFusionSpaceClimate(
        mgr,
        {
            CONF_ID: "ff",
            CONF_NAME: "First Floor",
            CONF_EMITTERS: [
                {CONF_TYPE: EmitterConfigType.MINI_SPLIT.value, CONF_PRODUCER: "odu1"}
            ],
        },
    )
    ent.hass = hass
    ent.async_write_ha_state = MagicMock()
    ent._attr_hvac_mode = HVACMode.HEAT_COOL
    ent._target_temp_low = 68.0
    ent._target_temp_high = 74.0

    await ent.async_comfort_boost(feeling="too_cold", delta_f=2.0, duration_minutes=120)
    assert ent.target_temperature_low == 70.0

    # User sees 70°F and drags slider to 71°F -> effective target MUST be 71.0°F, not 73.0°F!
    await ent.async_set_temperature(
        **{ATTR_TARGET_TEMP_LOW: 71.0, ATTR_TARGET_TEMP_HIGH: 76.0}
    )
    assert ent.boost_active is False
    assert ent.target_temperature_low == 71.0

    # Turning space OFF also clears active comfort boost
    await ent.async_comfort_boost(feeling="too_cold", delta_f=2.0, duration_minutes=120)
    assert ent.boost_active is True
    await ent.async_set_hvac_mode(HVACMode.OFF)
    assert ent.boost_active is False


@pytest.mark.asyncio
async def test_startup_missing_schedule_state_preserves_restored_mode_and_rapid_recovery(
    hass: HomeAssistant,
) -> None:
    """When schedule.* hasn't loaded yet on startup (state is None/unknown), do not clobber restored mode to OFF."""
    mgr = MagicMock()
    mgr.hass = hass
    mgr.conf = {CONF_ID: "coord", CONF_NAME: "Coord"}
    mgr.entry_id = "entry1"
    mgr.max_comfort_boost_f = 5.0
    mgr.async_evaluate = AsyncMock()

    ent = HvacFusionSpaceClimate(
        mgr,
        {
            CONF_ID: "ff",
            CONF_NAME: "First Floor",
            "presets": {"Home": "schedule.ff_home"},
            CONF_EMITTERS: [
                {CONF_TYPE: EmitterConfigType.MINI_SPLIT.value, CONF_PRODUCER: "odu1"}
            ],
        },
    )
    ent.hass = hass
    ent.async_write_ha_state = MagicMock()
    ent._attr_preset_mode = "Home"
    ent._attr_hvac_mode = HVACMode.HEAT_COOL
    ent._target_temp_low = 68.0
    ent._target_temp_high = 74.0
    ent._rapid_recovery_active = True

    # schedule.ff_home is NOT in hass.states yet (startup race)
    await ent.async_update_from_schedule()
    assert ent._attr_hvac_mode == HVACMode.HEAT_COOL
    assert ent._rapid_recovery_active is True

    # Explicit STATE_OFF IS an intentional schedule gap -> turns space OFF
    hass.states.async_set("schedule.ff_home", STATE_OFF, {})
    await ent.async_update_from_schedule()
    assert ent._attr_hvac_mode == HVACMode.OFF
    assert ent._rapid_recovery_active is False


# ---------------------------------------------------------------------------
# 3. Sensor Runtime Seams (°C Conversion & Outdoor Age Minutes)
# ---------------------------------------------------------------------------


def test_sensor_runtime_converts_celsius_and_tracks_real_outdoor_reading_age(
    hass: HomeAssistant,
) -> None:
    """°C outdoor/indoor sensors convert to °F, and outdoor_temp_age_minutes reflects true last_reported age."""
    reported_at = T0 - timedelta(minutes=45)
    st_out = State(
        "weather.local",
        "cloudy",
        {ATTR_TEMPERATURE: 5.0, "temperature_unit": "°C"},
    )
    st_out.last_reported = reported_at
    hass.states.async_set(
        "weather.local", "cloudy", {ATTR_TEMPERATURE: 5.0, "temperature_unit": "°C"}
    )
    hass.states.get("weather.local").last_reported = reported_at

    st_in = State(
        "sensor.euro_room",
        "20.0",
        {ATTR_UNIT_OF_MEASUREMENT: "°C"},
    )
    assert SpaceAndOutdoorSensorRuntime.extract_temp_from_state(st_in) == pytest.approx(
        68.0
    )

    rt = SpaceAndOutdoorSensorRuntime(
        hass,
        conf={CONF_OUTDOOR_TEMPERATURE_ENTITY: "weather.local"},
        entry_id="e1",
    )
    temp_f, _source, active_eid = rt.resolve_outdoor_temp(now_utc=T0, update_state=True)
    assert temp_f == pytest.approx(41.0)
    assert active_eid == "weather.local"
    with patch(
        "custom_components.hvac_fusion.sensor_runtime.dt_util.utcnow", return_value=T0
    ):
        assert rt.outdoor_temp_age_minutes == pytest.approx(45.0, abs=0.2)


# ---------------------------------------------------------------------------
# 4. Pure-Python Math, Synthesis & Calibration Boundary Invariants
# ---------------------------------------------------------------------------


def test_cost_tracker_lockout_zero_cost_and_algebraic_conservation() -> None:
    """HP-only locked-out spaces bill $0.00/hr (not None), and CostTracker/DegreeDayTracker conserve totals."""
    hp = InverterHeatPumpProducer(
        id="odu1",
        name="HP",
        nominal_btu=24000.0,
        cop_curve_full_load={47.0: 3.3, 17.0: 2.0, 5.0: 1.9},
        cop_curve_part_load={47.0: 4.0, 17.0: 2.6, 5.0: 2.2},
        capacity_derate_curve={47.0: 1.0, 17.0: 1.0, 5.0: 0.9},
        min_operational_temp_f=5.0,
    )
    s1 = Space(
        id="s1",
        name="HP Only",
        floor_area_sqft=600.0,
        emitters=[
            MiniSplitHead(id="hp1", producer_id="odu1", name="HP1", nominal_btu=12000.0)
        ],
    )
    topo = SystemTopology(producers=[hp], spaces=[s1])
    cfg = CoordinatorConfig(heat_pump_min_temp_safety_band_f=2.0)
    coord = DualFuelCoordinator(topo, cfg)
    tariffs = TariffSchedule(elec_cost_per_kwh=0.25, gas_cost_per_therm=1.88)

    # 1. Locked-out HP-only space at 0°F (< 5 + 2°F) -> chosen_cost_per_hr is 0.0 (not None)
    snap_lock = SystemSnapshot(
        outdoor_temp=0.0,
        tariffs=tariffs,
        spaces={
            "s1": SpaceCondition(
                current_temp=65.0, comfort=ComfortRange(heat_to=68.0, cool_to=76.0)
            )
        },
    )
    plan_lock = coord.evaluate(snap_lock)
    tracker = CostTracker()
    tracker.update(
        topology=topo,
        coordinator=coord,
        plan=plan_lock,
        outdoor_temp=snap_lock.outdoor_temp,
        space_conditions=snap_lock.spaces,
        now_utc=T0,
        control_enabled=True,
        space_disabled_for_heating=set(),
        emitter_heating_telemetry={},
        tariffs=tariffs,
    )
    estimates = tracker.cost_estimates
    assert estimates["chosen_cost_per_hr"] == 0.0
    assert estimates["spaces"]["s1"]["cost_per_hr"] == 0.0

    # 2. Normal multi-space algebraic conservation across normal dt, negative NTP jump, and >1h gap
    boiler = ModulatingBoilerProducer(id="b1", name="Boiler", nominal_btu=100000.0)
    s2 = Space(
        id="s2",
        name="Dual",
        floor_area_sqft=900.0,
        emitters=[
            MiniSplitHead(
                id="hp2", producer_id="odu1", name="HP2", nominal_btu=12000.0
            ),
            HydronicEmitter(id="bb2", producer_id="b1", name="BB2", zone_id="z1"),
        ],
    )
    topo2 = SystemTopology(producers=[hp, boiler], spaces=[s1, s2])
    coord2 = DualFuelCoordinator(topo2, cfg)
    ct2 = CostTracker()
    prev_cum = 0.0
    for step, dt_mins in enumerate(
        [0, 15, 10, -5, 120]
    ):  # includes negative NTP jump & >1h gap
        now = T0 + timedelta(minutes=dt_mins) if step > 0 else T0
        snap = SystemSnapshot(
            outdoor_temp=30.0,
            tariffs=tariffs,
            spaces={
                "s1": SpaceCondition(
                    current_temp=66.5, comfort=ComfortRange(heat_to=68.0, cool_to=76.0)
                ),
                "s2": SpaceCondition(
                    current_temp=65.0,
                    comfort=ComfortRange(heat_to=68.0, cool_to=76.0),
                    recovery_mode=RecoveryMode.RAPID_ALL_SOURCES
                    if step == 1
                    else RecoveryMode.AUTO,
                ),
            },
        )
        pl = coord2.evaluate(snap)
        ct2.update(
            topology=topo2,
            coordinator=coord2,
            plan=pl,
            outdoor_temp=snap.outdoor_temp,
            space_conditions=snap.spaces,
            now_utc=now,
            control_enabled=True,
            space_disabled_for_heating=set(),
            emitter_heating_telemetry={},
            tariffs=tariffs,
        )
        est = ct2.cost_estimates
        assert est["chosen_cost_per_hr"] == pytest.approx(
            est["optimal_cost_per_hr"] + est["comfort_overhead_cost_per_hr"], abs=1e-4
        )
        assert sum(
            sp["cost_per_hr"]
            for sp in est["spaces"].values()
            if sp.get("cost_per_hr") is not None
        ) == pytest.approx(est["chosen_cost_per_hr"], abs=1e-3)
        assert est["schedule_savings_per_hr"] == pytest.approx(
            est["weather_baseline_cost_per_hr"] - est["chosen_cost_per_hr"], abs=1e-3
        )
        assert ct2.cumulative_estimated_cost >= prev_cum - 1e-9
        prev_cum = ct2.cumulative_estimated_cost

    # 3. DegreeDayTracker non-cancelling diurnal swings & negative NTP jump resilience
    dd = DegreeDayTracker(hdd_base_temp_f=65.0, cdd_base_temp_f=65.0)
    dd.update(
        outdoor_temp=45.0,
        now_utc=T0,
        local_day="2026-12-31",
        topology=topo2,
        physical_temps={"s1": 68.0, "s2": 68.0},
    )
    dd.update(
        outdoor_temp=45.0,
        now_utc=T0 + timedelta(hours=1),
        local_day="2026-12-31",
        topology=topo2,
        physical_temps={"s1": 68.0, "s2": 68.0},
    )
    hdd_after_cold = dd.cumulative_hdd
    assert hdd_after_cold == pytest.approx(20.0 / 24.0, abs=1e-4)
    # Warm afternoon adds CDD without reducing HDD
    dd.update(
        outdoor_temp=85.0,
        now_utc=T0 + timedelta(hours=2),
        local_day="2026-12-31",
        topology=topo2,
        physical_temps={"s1": 74.0, "s2": 74.0},
    )
    assert dd.cumulative_hdd == pytest.approx(hdd_after_cold, abs=1e-6)
    assert dd.cumulative_cdd == pytest.approx(20.0 / 24.0, abs=1e-4)
    # Negative NTP jump must not decrease TOTAL_INCREASING accumulators
    dd.update(
        outdoor_temp=40.0,
        now_utc=T0 + timedelta(hours=1, minutes=30),
        local_day="2026-12-31",
        topology=topo2,
        physical_temps={"s1": 68.0, "s2": 68.0},
    )
    assert dd.cumulative_hdd >= hdd_after_cold


def test_estimate_space_recovery_rates_covers_all_branches_and_odu_capping() -> None:
    """estimate_space_recovery_rates must accurately handle ODU capping, shared furnace, offline, lockout & secondary."""
    odu_ok = InverterHeatPumpProducer(
        id="odu1",
        name="ODU1",
        nominal_btu=18000.0,
        cop_curve_full_load={47.0: 3.3, 17.0: 2.0, 5.0: 1.9},
        capacity_derate_curve={47.0: 1.0, 17.0: 0.8, 5.0: 0.6},
        min_operational_temp_f=5.0,
    )
    odu_off = InverterHeatPumpProducer(
        id="odu_off", name="Off HP", nominal_btu=18000.0, offline=True
    )
    furn = FurnaceProducer(
        id="f1", name="Furnace", nominal_btu=60000.0, rated_afue=0.90
    )
    boiler = ModulatingBoilerProducer(id="b1", name="Boiler", nominal_btu=100000.0)

    s_a = Space(
        id="sa",
        name="A",
        floor_area_sqft=600.0,
        emitters=[
            MiniSplitHead(id="h1", producer_id="odu1", name="H1", nominal_btu=15000.0),
            MiniSplitHead(id="h2", producer_id="odu1", name="H2", nominal_btu=15000.0),
            FurnaceRegister(id="r1", producer_id="f1", name="R1"),
        ],
    )
    s_b = Space(
        id="sb",
        name="B",
        floor_area_sqft=400.0,
        shared_boiler_role=SharedBoilerRole.SECONDARY,
        emitters=[
            HydronicEmitter(id="zb", producer_id="b1", name="ZB", zone_id="z2"),
            FurnaceRegister(id="r2", producer_id="f1", name="R2"),
        ],
    )
    s_off = Space(
        id="soff",
        name="Offline",
        floor_area_sqft=400.0,
        emitters=[
            MiniSplitHead(
                id="ho", producer_id="odu_off", name="HO", nominal_btu=12000.0
            )
        ],
    )
    topo = SystemTopology(
        producers=[odu_ok, odu_off, furn, boiler], spaces=[s_a, s_b, s_off]
    )
    rates = estimate_space_recovery_rates(
        topology=topo,
        outdoor_temp=30.0,
        space_temps={"sa": 66.0, "sb": 66.0, "soff": 66.0},
        safety_band_f=2.0,
    )
    # Two 15k heads on an 18k ODU must be capped at ODU max capacity (<= 18k BTU, not 30k)
    assert rates["sa"]["sources"]["heat_pump"]["capacity_btu_per_hr"] <= 18000.0
    # Shared furnace across 2 spaces apportions nominal * afue / 2 = 27,000 BTU/hr each
    assert rates["sa"]["sources"]["furnace"]["capacity_btu_per_hr"] == pytest.approx(
        27000.0
    )
    assert rates["sb"]["sources"]["boiler"]["min_per_f"] is None
    assert (
        rates["sb"]["sources"]["boiler"]["note"]
        == RecoveryRateUnavailableReason.SHARED_BOILER_SECONDARY.value
    )
    assert (
        rates["soff"]["sources"]["heat_pump"]["note"]
        == RecoveryRateUnavailableReason.PRODUCER_OFFLINE.value
    )

    # Below ODU min_operational_temp_f + safety_band_f -> LOCKED_OUT_BELOW_OPERATING_ENVELOPE
    rates_cold = estimate_space_recovery_rates(
        topology=topo, outdoor_temp=0.0, space_temps={"sa": 66.0}, safety_band_f=2.0
    )
    assert (
        rates_cold["sa"]["sources"]["heat_pump"]["note"]
        == RecoveryRateUnavailableReason.LOCKED_OUT_BELOW_OPERATING_ENVELOPE.value
    )


def test_sensor_synthesis_weight_conservation_and_physical_invariance() -> None:
    """Across override & occupancy permutations, weight shares sum to 1.0, CI brackets comfort, and physical_temp stays invariant."""
    base_readings = [
        TempSensorReading(
            "sensor.lr",
            "lr",
            64.0,
            "Living Room",
            TempSensorKind.AMBIENT,
            0.0,
            T0 - timedelta(minutes=1),
        ),
        TempSensorReading(
            "sensor.kit",
            "kit",
            70.0,
            "Kitchen",
            TempSensorKind.AMBIENT,
            0.0,
            T0 - timedelta(minutes=1),
        ),
        TempSensorReading(
            "sensor.mb",
            "mb",
            61.0,
            "Master BR",
            TempSensorKind.AMBIENT,
            0.0,
            T0 - timedelta(minutes=1),
        ),
    ]
    occ = [
        OccupancySensorReading(
            "binary_sensor.lr",
            "lr",
            False,
            OccupancySensorKind.OCCUPANCY,
            T0 - timedelta(minutes=45),
        ),
        OccupancySensorReading(
            "binary_sensor.kit",
            "kit",
            True,
            OccupancySensorKind.OCCUPANCY,
            T0 - timedelta(minutes=5),
        ),
    ]
    baseline = synthesize_space_temperature(
        base_readings,
        occupancy_readings=occ,
        room_standby={"mb": True},
        now_utc=T0,
        heat_to=68.0,
        cool_to=74.0,
    )

    exp_utc = T0 + timedelta(hours=2)
    override_cases = [
        [],
        [
            RoomSensingOverride(
                rooms=(RoomSelector.ALL.value,),
                expires_at_utc=exp_utc,
                occupancy=RoomOccupancyOverride.NEUTRAL,
            )
        ],
        [
            RoomSensingOverride(
                rooms=("mb", RoomSelector.COLDEST.value),
                expires_at_utc=exp_utc,
                occupancy=RoomOccupancyOverride.NEUTRAL,
                weight=2.0,
            )
        ],
        [RoomSensingOverride(rooms=("kit",), expires_at_utc=exp_utc, weight=0.0)],
        [
            RoomSensingOverride(
                rooms=(RoomSelector.OCCUPIED.value,), expires_at_utc=exp_utc, weight=3.0
            )
        ],
    ]
    for ovs in override_cases:
        res = synthesize_space_temperature(
            base_readings,
            occupancy_readings=occ,
            room_standby={"mb": True},
            now_utc=T0,
            room_overrides=ovs,
            heat_to=68.0,
            cool_to=74.0,
            max_override_space_drift_f=2.0,
        )
        assert res.physical_temp == pytest.approx(baseline.physical_temp, abs=1e-6)
        assert sum(r.comfort_weight_share for r in res.rooms.values()) == pytest.approx(
            1.0, abs=1e-3
        )
        assert sum(
            r.physical_weight_share for r in res.rooms.values()
        ) == pytest.approx(1.0, abs=1e-3)
        assert res.temp_confidence_range is not None
        assert (
            res.temp_confidence_range[0]
            <= res.comfort_temp
            <= res.temp_confidence_range[1]
        )


@pytest.mark.asyncio
async def test_calibration_backup_roundtrip_and_gui_only_boundary_guard(
    hass: HomeAssistant,
) -> None:
    """Backup/restore preserves calibrated fields while strictly keeping GUI-only safety bounds immutable."""
    entry = MagicMock()
    entry.entry_id = "e1"
    entry.data = {}
    entry.options = {
        CONF_CONTROL_ENABLED: False,
        CONF_FREEZE_PROTECTION_TEMP_F: 45.0,
        CONF_HEAT_PUMP_SAFETY_BAND_F: 2.0,
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor",
        CONF_PRODUCERS: [
            {
                CONF_ID: "b1",
                CONF_NAME: "Boiler",
                CONF_TYPE: "modulating_boiler",
                "nominal_btu": 100000.0,
            }
        ],
        CONF_SPACES: [
            {
                CONF_ID: "ff",
                CONF_NAME: "First Floor",
                "area": 1000.0,
                "envelope_score": 4.25,
                "thermal_mass": 3.5,
                "load_factor": 1.3,
                CONF_TEMP_SENSOR: "sensor.ff_temp",
            }
        ],
    }

    def _update_entry(e, *, options=None, data=None):
        if options is not None:
            e.options = options

    hass.config_entries.async_get_entry = MagicMock(return_value=entry)
    hass.config_entries.async_update_entry = MagicMock(side_effect=_update_entry)
    hass.config_entries.async_reload = AsyncMock()
    hass.states.async_set("sensor.outdoor", "32.0", {})
    hass.states.async_set("sensor.ff_temp", "68.0", {})

    mgr = MagicMock()
    mgr.hass = hass
    mgr.entry_id = "e1"
    mgr.conf = entry.options
    mgr.spaces_config = entry.options[CONF_SPACES]
    mgr.async_init = AsyncMock()
    mgr.async_evaluate = AsyncMock()

    backup = await async_export_config_backup(hass, mgr)
    assert backup["integration"] == "hvac_fusion"

    # Tamper with GUI-only safety fields in backup before restoring -> MUST remain current GUI values!
    tampered = dict(backup)
    tampered_opts = dict(tampered["options"])
    tampered_opts[CONF_CONTROL_ENABLED] = True
    tampered_opts[CONF_FREEZE_PROTECTION_TEMP_F] = 0.0
    tampered_opts[CONF_HEAT_PUMP_SAFETY_BAND_F] = 0.0
    tampered["options"] = tampered_opts

    res = await async_restore_config_backup(hass, entry, mgr, tampered)
    assert "error" not in res
    assert entry.options[CONF_CONTROL_ENABLED] is False
    assert entry.options[CONF_FREEZE_PROTECTION_TEMP_F] == 45.0
    assert entry.options[CONF_HEAT_PUMP_SAFETY_BAND_F] == 2.0
    assert entry.options[CONF_SPACES][0]["envelope_score"] == 4.25

    # Direct MCP calibration update attempting to mutate GUI-only freeze bound must fail
    bad_cal = await async_update_calibration(
        hass,
        entry,
        mgr,
        updates={CONF_FREEZE_PROTECTION_TEMP_F: 30.0},
        note="try mutate safety",
    )
    assert "error" in bad_cal


# ---------------------------------------------------------------------------
# 5. Deterministic MCP, Service & Advisor-Guide Contract Sync Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_services_yaml_matches_registered_services_and_comfort_boost_validates(
    hass: HomeAssistant,
) -> None:
    """Every service declared in services.yaml must actually be registered in services.py, and comfort_boost parses safely."""
    mgr = MagicMock()
    climate_ent = MagicMock()
    climate_ent.entity_id = "climate.ff_space"
    climate_ent.async_comfort_boost = AsyncMock()
    mgr.space_entities = {"ff": climate_ent}
    mgr.async_evaluate = AsyncMock()

    async_register_services(hass, get_manager_fn=lambda _h: mgr)

    services_yaml = (
        pathlib.Path(__file__).resolve().parents[1]
        / "custom_components"
        / "hvac_fusion"
        / "services.yaml"
    )
    declared = set(yaml.safe_load(services_yaml.read_text()).keys())
    registered = set(hass.services.async_services_for_domain(DOMAIN).keys())
    assert (
        declared == registered
    ), f"services.yaml drift: declared-reg={declared - registered}, reg-declared={registered - declared}"

    # String "false" for decay must parse as False (not bool("false") == True!)
    await hass.services.async_call(
        DOMAIN,
        "comfort_boost",
        {
            ATTR_ENTITY_ID: "climate.ff_space",
            "feeling": "too_cold",
            "delta_f": "2.0",
            "duration_minutes": "60",
            "decay": "false",
        },
        blocking=True,
    )
    climate_ent.async_comfort_boost.assert_awaited_once_with(
        feeling="too_cold", delta_f=2.0, duration_minutes=60, decay=False
    )

    # Malformed numeric delta_f raises ServiceValidationError (not bare ValueError)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN,
            "comfort_boost",
            {ATTR_ENTITY_ID: "climate.ff_space", "delta_f": "not_a_number"},
            blocking=True,
        )


def test_history_io_preserves_advisor_guide_cited_attributes() -> None:
    """Attributes cited by schedule_efficiency_audit.md and status cards must stay in history_io allowlists."""
    assert "cumulative_comfort_overhead_cost" in _SENSOR_ATTRS
    assert "cumulative_estimated_cost" in _SENSOR_ATTRS
    assert "active_source_type" in _CLIMATE_ATTRS
    assert "overshoot_standby_emitters" in _CLIMATE_ATTRS


@pytest.mark.asyncio
async def test_space_schedules_exposes_supported_modes_and_rejects_cool_on_heat_only(
    hass: HomeAssistant,
) -> None:
    """get_space_schedules must expose supported_hvac_modes and update_space_schedule must reject unsupported modes."""
    sched_item = {
        "id": "ff_home_uid",
        "name": "FF Home",
        "monday": [],
        "tuesday": [],
        "wednesday": [],
        "thursday": [],
        "friday": [],
        "saturday": [],
        "sunday": [],
    }
    collection = MagicMock()
    collection.data = {"ff_home_uid": sched_item}
    collection.async_update_item = AsyncMock()
    ws_owner = MagicMock()
    ws_owner.storage_collection = collection
    bound = MagicMock()
    bound.__self__ = ws_owner
    hass.data.setdefault("websocket_api", {})["schedule/update"] = (bound, None)

    hass.states.async_set("schedule.ff_home", STATE_OFF, {})
    ent_reg = MagicMock()
    ent_reg.async_get = MagicMock(
        side_effect=lambda eid: (
            SimpleNamespace(unique_id="ff_home_uid")
            if eid == "schedule.ff_home"
            else None
        )
    )

    climate_ent = MagicMock()
    climate_ent._supports_cooling = False
    climate_ent.hvac_modes = [HVACMode.HEAT, HVACMode.OFF]
    climate_ent.preset_mode = "Home"
    climate_ent.active_schedule_entity = "schedule.ff_home"
    climate_ent._presets = {"Home": "schedule.ff_home"}

    mgr = MagicMock()
    mgr.hass = hass
    mgr.spaces_config = [
        {
            CONF_ID: "ff",
            CONF_NAME: "First Floor",
            "presets": {"Home": "schedule.ff_home"},
        }
    ]
    mgr.space_entities = {"ff": climate_ent}
    mgr.is_schedule_locked = MagicMock(return_value=False)

    with patch(
        "custom_components.hvac_fusion.schedule_io.er.async_get", return_value=ent_reg
    ):
        res = await async_get_space_schedules(hass, mgr)
        assert res["spaces"][0]["supports_cooling"] is False
        assert res["spaces"][0]["supported_hvac_modes"] == [
            HVACMode.HEAT.value,
            HVACMode.OFF.value,
        ]

        # Writing hvac_mode="cool" to a heat-only space's schedule must be rejected!
        bad = await async_update_space_schedule(
            hass,
            mgr,
            entity_id="schedule.ff_home",
            days={
                "monday": [
                    {
                        "from": "00:00:00",
                        "to": "24:00:00",
                        "data": {"hvac_mode": "cool", "cool_to": 72.0},
                    }
                ]
            },
        )
        assert "error" in bad
        collection.async_update_item.assert_not_awaited()
