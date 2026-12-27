"""Problem-space tests for continuous HDD/CDD tracking & weather-baseline schedule savings."""

from __future__ import annotations

import ast
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.components.sensor import SensorStateClass
from homeassistant.core import HomeAssistant, State
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.restore_state import RestoredExtraData
from hvac_crossover import Space
from pytest_homeassistant.common import MockConfigEntry

from custom_components.hvac_fusion import HvacFusionManager
from custom_components.hvac_fusion.calibration_io import async_build_diagnostic_snapshot
from custom_components.hvac_fusion.const import (
    CONF_CDD_BASE_TEMP_F,
    CONF_CONTROL_ENABLED,
    CONF_EMITTERS,
    CONF_FLOOR_AREA,
    CONF_HDD_BASE_TEMP_F,
    CONF_OFFLINE,
    CONF_OUTDOOR_TEMPERATURE_ENTITY,
    CONF_PRODUCERS,
    CONF_SPACES,
    CONF_TARIFFS,
    CONF_TEMP_SENSOR,
    DOMAIN,
    UNIT_DEGREE_DAYS_F,
    DegreeDayKind,
)
from custom_components.hvac_fusion.cost_tracker import DegreeDayTracker
from custom_components.hvac_fusion.diagnostics import async_get_config_entry_diagnostics
from custom_components.hvac_fusion.sensor import (
    DegreeDaysExtraStoredData,
    HvacFusionDegreeDaysSensor,
    HvacFusionEstimatedSavingsSensor,
    HvacFusionIndoorDegreeDaysSensor,
    HvacFusionSpaceMetricSensor,
    _build_degree_day_and_space_sensors,
)


def test_cost_tracker_has_zero_homeassistant_imports() -> None:
    """cost_tracker.py (including DegreeDayTracker) remains strictly pure-Python."""
    path = (
        Path(__file__).resolve().parent.parent
        / "custom_components"
        / "hvac_fusion"
        / "cost_tracker.py"
    )
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("homeassistant")
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("homeassistant")


def test_degree_day_tracker_continuous_non_cancelling_and_rollover() -> None:
    """Continuous HDD/CDD integration handles diurnal swings, simultaneous heat/cool, outages, and midnight rollover."""
    t0 = datetime(2026, 7, 15, 0, 0, tzinfo=UTC)
    day1 = date(2026, 7, 15)
    day2 = date(2026, 7, 16)
    day4 = date(2026, 7, 18)

    # Two real hvac_crossover.Space instances with identical envelope_score (5)
    # and 3:1 floor area ratio -> Space.ua_factor already includes floor_area_sqft,
    # so true UA ratio must be exactly 3:1 (NOT 9:1!).
    space_a = Space(
        id="living",
        name="Living",
        floor_area_sqft=600.0,
        envelope_score=5.0,
        load_factor=1.0,
    )
    space_b = Space(
        id="study",
        name="Study",
        floor_area_sqft=200.0,
        envelope_score=5.0,
        load_factor=1.0,
    )
    assert space_a.ua_factor == pytest.approx(3.0 * space_b.ua_factor)
    topo = SimpleNamespace(spaces=[space_a, space_b])

    tracker = DegreeDayTracker(hdd_base_temp_f=65.0, cdd_base_temp_f=65.0)

    # First call seeds last_eval_utc (dt=0 -> zero accumulation, live rate populated)
    tracker.update(
        outdoor_temp=41.0,
        now_utc=t0,
        local_day=day1,
        topology=topo,
        physical_temps={"living": 68.0, "study": 64.0},
    )
    assert tracker.cumulative_hdd == 0.0
    assert tracker.current_hdd_rate_per_day == 24.0
    assert tracker.current_cdd_rate_per_day == 0.0

    # 1 hour at 41F -> exactly (65 - 41) * (1/24) = 1.0 HDD, 0.0 CDD
    t1 = t0 + timedelta(hours=1)
    tracker.update(
        outdoor_temp=41.0,
        now_utc=t1,
        local_day=day1,
        topology=topo,
        physical_temps={"living": 65.0, "study": 65.0},
    )
    assert tracker.cumulative_hdd == pytest.approx(1.0)
    assert tracker.today_hdd == pytest.approx(1.0)
    assert tracker.cumulative_cdd == 0.0
    assert tracker.space_cumulative_indoor_hdd["living"] == pytest.approx(1.0)
    assert tracker.cumulative_indoor_hdd == pytest.approx(1.0)

    # Simultaneous heating & cooling across spaces (outdoor=69F; living=73F heating, study=61F cooling)
    # Neither weather nor indoor channels should cancel!
    t2 = t1 + timedelta(hours=1)
    tracker.update(
        outdoor_temp=69.0,
        now_utc=t2,
        local_day=day1,
        topology=topo,
        physical_temps={"living": 73.0, "study": 61.0},
    )
    # Weather: 69F vs 65F -> +4/24 CDD, 0 HDD (HDD stays at 1.0!)
    assert tracker.cumulative_hdd == pytest.approx(1.0)
    assert tracker.cumulative_cdd == pytest.approx(4.0 / 24.0)
    # Indoor per-space: living +4/24 HDD & 0 CDD; study 0 HDD & +8/24 CDD
    assert tracker.space_cumulative_indoor_hdd["living"] == pytest.approx(
        1.0 + 4.0 / 24.0
    )
    assert tracker.space_cumulative_indoor_cdd["living"] == 0.0
    assert tracker.space_cumulative_indoor_hdd["study"] == pytest.approx(1.0)
    assert tracker.space_cumulative_indoor_cdd["study"] == pytest.approx(8.0 / 24.0)
    # Whole-house UA-weighted (weights 3:1):
    # indoor_hdd += (3*4 + 1*0)/4 / 24 = 3/24; indoor_cdd += (3*0 + 1*8)/4 / 24 = 2/24
    assert tracker.cumulative_indoor_hdd == pytest.approx(1.0 + 3.0 / 24.0)
    assert tracker.cumulative_indoor_cdd == pytest.approx(2.0 / 24.0)

    # Outdoor outage pauses integration and advances clock (no back-fill upon recovery!)
    t3 = t2 + timedelta(minutes=30)
    tracker.update(
        outdoor_temp=None,
        now_utc=t3,
        local_day=day1,
        topology=topo,
        physical_temps={"living": 70.0, "study": 70.0},
    )
    assert tracker.current_hdd_rate_per_day is None
    assert tracker.current_cdd_rate_per_day is None
    assert tracker.cumulative_hdd == pytest.approx(1.0)
    assert tracker.cumulative_cdd == pytest.approx(4.0 / 24.0)

    # Separate base temperatures deadband (hdd_base=60, cdd_base=72, outdoor=66 -> 0 both)
    # Also verify >1h gap is clamped to 1.0h max
    t4 = t3 + timedelta(hours=5)
    tracker.update(
        outdoor_temp=66.0,
        now_utc=t4,
        local_day=day1,
        topology=topo,
        physical_temps={"living": 66.0, "study": 66.0},
        hdd_base_temp_f=60.0,
        cdd_base_temp_f=72.0,
    )
    assert tracker.cumulative_hdd == pytest.approx(1.0)
    assert tracker.cumulative_cdd == pytest.approx(4.0 / 24.0)

    # 3-hour jump at 48F with hdd_base=60F -> clamped to 1.0h = (60-48)/24 = 0.5 HDD
    t5 = t4 + timedelta(hours=3)
    tracker.update(
        outdoor_temp=48.0,
        now_utc=t5,
        local_day=day1,
        topology=topo,
        physical_temps={"living": 68.0, "study": 68.0},
    )
    assert tracker.cumulative_hdd == pytest.approx(1.5)
    assert tracker.today_hdd == pytest.approx(1.5)

    # Local midnight rollover (day1 -> day2): today moves into yesterday
    t6 = t5 + timedelta(minutes=30)
    tracker.update(
        outdoor_temp=60.0,
        now_utc=t6,
        local_day=day2,
        topology=topo,
        physical_temps={"living": 68.0, "study": 68.0},
    )
    assert tracker.yesterday_hdd == pytest.approx(1.5)
    assert tracker.today_hdd == pytest.approx(0.0)
    assert tracker.yesterday_cdd == pytest.approx(4.0 / 24.0)
    assert tracker.today_cdd == pytest.approx(0.0)

    # Multi-day gap rollover (day2 -> day4): stale yesterday cleared to 0.0
    t7 = t6 + timedelta(hours=48)
    tracker.update(
        outdoor_temp=60.0,
        now_utc=t7,
        local_day=day4,
        topology=topo,
        physical_temps={"living": 68.0, "study": 68.0},
    )
    assert tracker.yesterday_hdd == 0.0
    assert tracker.yesterday_cdd == 0.0

    # Boolean / non-numeric outdoor_temp is treated as invalid (paused, not 1.0°F!)
    t8 = t7 + timedelta(hours=1)
    tracker.update(
        outdoor_temp=True,  # type: ignore[arg-type]
        now_utc=t8,
        local_day=day4,
        topology=topo,
        physical_temps={"living": 68.0, "study": 68.0},
    )
    assert tracker.current_hdd_rate_per_day is None
    assert tracker.cumulative_hdd == pytest.approx(1.5)

    # Removing a space from topology prunes its stale per-space accumulators
    topo_pruned = SimpleNamespace(spaces=[space_a])
    t9 = t8 + timedelta(minutes=15)
    tracker.update(
        outdoor_temp=55.0,
        now_utc=t9,
        local_day=day4,
        topology=topo_pruned,
        physical_temps={"living": 68.0},
    )
    assert "study" not in tracker.space_cumulative_indoor_hdd
    assert "study" not in tracker.space_cumulative_indoor_cdd
    assert "living" in tracker.space_cumulative_indoor_hdd


@pytest.mark.asyncio
async def test_weather_baseline_and_schedule_savings_physics(
    hass: HomeAssistant,
) -> None:
    """Weather-baseline cost reflects pure outdoor weather while schedule_savings captures warm holds, setbacks & OFF spaces."""
    hass.states.async_set("sensor.outdoor_temp", "30.0")
    hass.states.async_set("sensor.living_temp", "70.0")
    hass.states.async_set("sensor.guest_temp", "55.0")
    hass.states.async_set(
        "climate.living_hp",
        "heat",
        {"current_temperature": 70.0, "hvac_action": "heating"},
    )
    hass.states.async_set(
        "climate.guest_hp",
        "off",
        {"current_temperature": 55.0, "hvac_action": "off"},
    )

    conf = {
        "name": "HVAC Fusion",
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_CONTROL_ENABLED: False,
        CONF_HDD_BASE_TEMP_F: 65.0,
        CONF_CDD_BASE_TEMP_F: 65.0,
        CONF_TARIFFS: {
            "electric_cost_per_kwh": 0.20,
            "gas_cost_per_therm": 1.50,
        },
        CONF_PRODUCERS: {
            "hp": {
                "name": "Heat Pump",
                "type": "heat_pump",
                "profile": "generic/cold_climate_heat_pump.json",
            },
            "boiler": {
                "name": "Boiler",
                "type": "modulating_boiler",
                "profile": "generic/modulating_condensing_boiler.json",
            },
        },
        CONF_SPACES: [
            {
                "id": "living",
                "name": "Living Room",
                CONF_TEMP_SENSOR: "sensor.living_temp",
                CONF_FLOOR_AREA: 500,
                CONF_EMITTERS: [
                    {
                        "type": "mini_split",
                        "producer": "hp",
                        "entity_id": "climate.living_hp",
                    },
                    {"type": "hydronic", "producer": "boiler"},
                ],
            },
            {
                "id": "guest",
                "name": "Guest Room",
                CONF_TEMP_SENSOR: "sensor.guest_temp",
                CONF_FLOOR_AREA: 300,
                CONF_EMITTERS: [
                    {
                        "type": "mini_split",
                        "producer": "hp",
                        "entity_id": "climate.guest_hp",
                    },
                ],
            },
        ],
    }

    mgr = HvacFusionManager(hass, conf, entry_id="test_wb")
    await mgr.async_init()

    from homeassistant.components.climate import HVACMode

    from custom_components.hvac_fusion.climate import HvacFusionSpaceClimate

    living_ent = HvacFusionSpaceClimate(mgr, conf[CONF_SPACES][0])
    living_ent._attr_hvac_mode = HVACMode.HEAT
    living_ent._target_temp_low = 70.0  # Warmer than 65F base -> negative savings
    mgr.register_space_entity("living", living_ent)

    guest_ent = HvacFusionSpaceClimate(mgr, conf[CONF_SPACES][1])
    guest_ent._attr_hvac_mode = HVACMode.OFF  # Turned OFF -> positive savings
    mgr.register_space_entity("guest", guest_ent)

    # Seed evaluation clocks at t0, then advance 1 hour to t1
    t0 = datetime(2026, 12, 27, 10, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=1)
    mgr._last_cost_eval_utc = t0
    mgr.degree_days.last_eval_utc = t0

    from unittest.mock import patch

    with patch("custom_components.hvac_fusion.dt_util.utcnow", return_value=t1):
        await mgr.async_evaluate()

    est = mgr.cost_estimates
    assert est["weather_baseline_cost_per_hr"] is not None
    assert est["weather_baseline_cost_per_hr"] > 0.0
    assert est["schedule_savings_per_hr"] is not None

    # Living room held at 70F (> 65F base) costs MORE than weather baseline -> negative savings
    living_rates = est["spaces"]["living"]
    assert living_rates["cost_per_hr"] > living_rates["weather_baseline_cost_per_hr"]
    assert living_rates["schedule_savings_per_hr"] < 0.0
    assert mgr.cumulative_space_schedule_savings["living"] < 0.0

    # Guest room OFF costs $0/hr while weather baseline > $0/hr -> positive savings!
    guest_rates = est["spaces"]["guest"]
    assert guest_rates["cost_per_hr"] == 0.0
    assert guest_rates["weather_baseline_cost_per_hr"] > 0.0
    assert guest_rates["schedule_savings_per_hr"] == pytest.approx(
        guest_rates["weather_baseline_cost_per_hr"], abs=1e-4
    )
    assert mgr.cumulative_space_schedule_savings["guest"] > 0.0

    # Whole-house cumulative sums match sum of per-space cumulatives
    assert mgr.cumulative_weather_baseline_cost == pytest.approx(
        mgr.cumulative_space_weather_baseline_cost["living"]
        + mgr.cumulative_space_weather_baseline_cost["guest"]
    )
    assert mgr.cumulative_schedule_savings == pytest.approx(
        mgr.cumulative_space_schedule_savings["living"]
        + mgr.cumulative_space_schedule_savings["guest"]
    )

    # Degree days integrated 1 hour at 30F vs 65F base -> 35/24 HDD
    assert mgr.degree_days.cumulative_hdd == pytest.approx(35.0 / 24.0)
    assert mgr.degree_days.cumulative_cdd == 0.0
    assert mgr.degree_days.space_cumulative_indoor_hdd["living"] == pytest.approx(
        40.0 / 24.0
    )
    assert mgr.degree_days.space_cumulative_indoor_hdd["guest"] == pytest.approx(
        25.0 / 24.0
    )

    # Outdoor >= hdd_base_temp_f -> weather baseline is $0.00/hr
    hass.states.async_set("sensor.outdoor_temp", "70.0")
    t2 = t1 + timedelta(hours=1)
    with patch("custom_components.hvac_fusion.dt_util.utcnow", return_value=t2):
        await mgr.async_evaluate()
    assert mgr.cost_estimates["weather_baseline_cost_per_hr"] == 0.0
    assert mgr.degree_days.cumulative_cdd == pytest.approx(5.0 / 24.0)


@pytest.mark.asyncio
async def test_offline_producer_excluded_from_weather_baseline(
    hass: HomeAssistant,
) -> None:
    """When all producers on a space are marked offline, weather baseline omits it cleanly."""
    hass.states.async_set("sensor.outdoor_temp", "25.0")
    hass.states.async_set("sensor.room_temp", "68.0")
    conf = {
        "name": "HVAC Fusion",
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_CONTROL_ENABLED: False,
        CONF_TARIFFS: {"electric_cost_per_kwh": 0.20},
        CONF_PRODUCERS: {
            "hp": {
                "name": "HP",
                "type": "heat_pump",
                "profile": "generic/cold_climate_heat_pump.json",
                CONF_OFFLINE: True,
            }
        },
        CONF_SPACES: [
            {
                "id": "room",
                "name": "Room",
                CONF_TEMP_SENSOR: "sensor.room_temp",
                CONF_FLOOR_AREA: 400,
                CONF_EMITTERS: [{"type": "mini_split", "producer": "hp"}],
            }
        ],
    }
    mgr = HvacFusionManager(hass, conf, entry_id="test_off_wb")
    await mgr.async_init()
    await mgr.async_evaluate()
    assert mgr.cost_estimates["weather_baseline_cost_per_hr"] is None
    assert mgr.cost_estimates["schedule_savings_per_hr"] is None


@pytest.mark.asyncio
async def test_hdd_cdd_sensors_setup_diagnostics_and_restore(
    hass: HomeAssistant,
) -> None:
    """HDD/CDD enabled sensors, opt-in space sensors, diagnostics, and restart restore work end-to-end."""
    hass.states.async_set("sensor.outdoor_temp", "40.0")
    hass.states.async_set("sensor.living_temp", "68.0")

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="HVAC Fusion",
        data={
            "name": "HVAC Fusion",
            CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
            CONF_CONTROL_ENABLED: False,
            CONF_HDD_BASE_TEMP_F: 64.0,
            CONF_CDD_BASE_TEMP_F: 70.0,
            CONF_TARIFFS: {"electric_cost_per_kwh": 0.20, "gas_cost_per_therm": 1.50},
            CONF_PRODUCERS: {
                "hp": {
                    "name": "Heat Pump",
                    "type": "heat_pump",
                    "profile": "generic/cold_climate_heat_pump.json",
                }
            },
            CONF_SPACES: [
                {
                    "id": "living",
                    "name": "Living Room",
                    CONF_TEMP_SENSOR: "sensor.living_temp",
                    CONF_FLOOR_AREA: 400,
                    CONF_EMITTERS: [{"type": "mini_split", "producer": "hp"}],
                }
            ],
        },
        options={},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Enabled-by-default HDD & CDD sensors exist with configured base temps & °F·d unit
    hdd_state = hass.states.get("sensor.hvac_fusion_heating_degree_days")
    cdd_state = hass.states.get("sensor.hvac_fusion_cooling_degree_days")
    assert hdd_state is not None
    assert cdd_state is not None
    assert hdd_state.attributes["unit_of_measurement"] == UNIT_DEGREE_DAYS_F
    assert cdd_state.attributes["unit_of_measurement"] == UNIT_DEGREE_DAYS_F
    assert hdd_state.attributes["base_temp_f"] == 64.0
    assert cdd_state.attributes["base_temp_f"] == 70.0
    assert hdd_state.attributes["current_rate_per_day"] == 24.0
    assert cdd_state.attributes["current_rate_per_day"] == 0.0

    # Opt-in sensors are registered in entity registry as disabled by default
    ent_reg = er.async_get(hass)
    opt_in_keys = (
        f"{entry.entry_id}_indoor_heating_degree_days",
        f"{entry.entry_id}_indoor_cooling_degree_days",
        f"{entry.entry_id}_estimated_weather_baseline_cost",
        f"{entry.entry_id}_estimated_schedule_savings",
        f"{entry.entry_id}_living_indoor_hdd",
        f"{entry.entry_id}_living_indoor_cdd",
        f"{entry.entry_id}_living_heating_cost",
        f"{entry.entry_id}_living_weather_baseline_cost",
        f"{entry.entry_id}_living_schedule_savings",
    )
    for uid in opt_in_keys:
        eid = ent_reg.async_get_entity_id("sensor", DOMAIN, uid)
        assert eid is not None, f"Missing opt-in sensor {uid}"
        reg_entry = ent_reg.async_get(eid)
        assert reg_entry is not None
        assert reg_entry.disabled_by == er.RegistryEntryDisabler.INTEGRATION

    # Diagnostics exposes degree_days summary
    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["runtime"]["degree_days"]["hdd_base_temp_f"] == 64.0
    assert diag["runtime"]["degree_days"]["cdd_base_temp_f"] == 70.0

    # Verify DegreeDaysExtraStoredData restore across same-day and next-day restarts
    manager = hass.data[DOMAIN][entry.entry_id]
    hdd_sensor = HvacFusionDegreeDaysSensor(manager, DegreeDayKind.HEATING)
    assert hdd_sensor.should_poll is False
    hdd_sensor.hass = hass
    hdd_sensor.async_write_ha_state = MagicMock()

    # Overnight downtime restart: saved date = yesterday, tracker already on today
    manager.degree_days.local_date = date(2026, 12, 28)
    manager.degree_days.cumulative_hdd = 1.0
    manager.degree_days.today_hdd = 0.5
    manager.degree_days.yesterday_hdd = 0.0
    hdd_sensor.async_get_last_extra_data = AsyncMock(
        return_value=DegreeDaysExtraStoredData(
            cumulative=120.0,
            today=28.4,
            yesterday=31.0,
            local_date="2026-12-27",
            indoor_cumulative=130.0,
            indoor_today=30.0,
            space_cumulative={"living": 130.0},
            space_today={"living": 30.0},
        )
    )
    await hdd_sensor.async_added_to_hass()
    assert manager.degree_days.cumulative_hdd == 120.0
    assert manager.degree_days.yesterday_hdd == 28.4  # Rolled over from saved_today!
    assert manager.degree_days.today_hdd == 0.5  # Today preserved cleanly!
    assert manager.degree_days.space_cumulative_indoor_hdd["living"] == 130.0

    # Verify per-space signed TOTAL restore (negative schedule savings restored cleanly)
    space_sensors = _build_degree_day_and_space_sensors(manager)
    sched_sav_sensor = next(
        s
        for s in space_sensors
        if isinstance(s, HvacFusionSpaceMetricSensor)
        and s.unique_id.endswith("_living_schedule_savings")
    )
    assert sched_sav_sensor.state_class == SensorStateClass.TOTAL
    assert sched_sav_sensor.should_poll is False
    sched_sav_sensor.hass = hass
    sched_sav_sensor.async_write_ha_state = MagicMock()
    manager.cumulative_space_schedule_savings["living"] = 0.0
    sched_sav_sensor.async_get_last_state = AsyncMock(
        return_value=State("sensor.living_schedule_savings", "-2.345")
    )
    await sched_sav_sensor.async_added_to_hass()
    assert manager.cumulative_space_schedule_savings["living"] == pytest.approx(-2.345)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_setback_coastdown_and_morning_recovery_schedule_savings(
    hass: HomeAssistant,
) -> None:
    """Coast-down banks positive schedule savings while morning thermal-mass recovery subtracts from it."""
    from unittest.mock import patch

    from homeassistant.components.climate import HVACMode

    from custom_components.hvac_fusion.climate import HvacFusionSpaceClimate

    hass.states.async_set("sensor.outdoor_temp", "25.0")
    hass.states.async_set("sensor.living_temp", "65.0")
    hass.states.async_set(
        "climate.living_hp",
        "heat",
        {"current_temperature": 65.0, "hvac_action": "idle"},
    )
    conf = {
        "name": "HVAC Fusion",
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_CONTROL_ENABLED: False,
        CONF_HDD_BASE_TEMP_F: 65.0,
        CONF_TARIFFS: {"electric_cost_per_kwh": 0.20},
        CONF_PRODUCERS: {
            "hp": {
                "name": "HP",
                "type": "heat_pump",
                "profile": "generic/cold_climate_heat_pump.json",
            }
        },
        CONF_SPACES: [
            {
                "id": "living",
                "name": "Living",
                CONF_TEMP_SENSOR: "sensor.living_temp",
                CONF_FLOOR_AREA: 500,
                CONF_EMITTERS: [
                    {
                        "type": "mini_split",
                        "producer": "hp",
                        "entity_id": "climate.living_hp",
                    }
                ],
            }
        ],
    }
    mgr = HvacFusionManager(hass, conf, entry_id="test_setback_cycle")
    await mgr.async_init()
    ent = HvacFusionSpaceClimate(mgr, conf[CONF_SPACES][0])
    ent._attr_hvac_mode = HVACMode.HEAT
    ent._target_temp_low = 60.0  # Overnight setback
    mgr.register_space_entity("living", ent)

    t0 = datetime(2026, 12, 27, 2, 0, tzinfo=UTC)
    mgr._last_cost_eval_utc = t0
    mgr._space_mass_temps["living"] = 65.0

    # Phase 1: Overnight coast-down (room drops 65 -> 62F, idle, above 60F setback)
    hass.states.async_set("sensor.living_temp", "62.0")
    t1 = t0 + timedelta(hours=1)
    with patch("custom_components.hvac_fusion.dt_util.utcnow", return_value=t1):
        await mgr.async_evaluate()

    coast_weather_hr = mgr.cost_estimates["weather_baseline_cost_per_hr"]
    assert coast_weather_hr > 0.0
    assert mgr.cost_estimates["spaces"]["living"]["cost_per_hr"] == 0.0
    savings_after_coast = mgr.cumulative_schedule_savings
    assert savings_after_coast > 0.0

    # Phase 2: Morning recovery (setpoint 65F, room warming 62 -> 64.5F, actively heating)
    ent._target_temp_low = 65.0
    hass.states.async_set("sensor.living_temp", "64.5")
    hass.states.async_set(
        "climate.living_hp",
        "heat",
        {"current_temperature": 64.5, "hvac_action": "heating"},
    )
    t2 = t1 + timedelta(hours=1)
    with patch("custom_components.hvac_fusion.dt_util.utcnow", return_value=t2):
        await mgr.async_evaluate()

    # Weather baseline rate at 25F stays identical to Phase 1 (unaffected by recovery!)
    assert mgr.cost_estimates["weather_baseline_cost_per_hr"] == pytest.approx(
        coast_weather_hr, abs=1e-4
    )
    # Actual recovery rate exceeds weather baseline due to thermal-mass pull-up + load COP
    assert (
        mgr.cost_estimates["spaces"]["living"]["cost_per_hr"]
        > mgr.cost_estimates["weather_baseline_cost_per_hr"]
    )
    assert mgr.cost_estimates["schedule_savings_per_hr"] < 0.0
    assert mgr.cumulative_schedule_savings < savings_after_coast


@pytest.mark.asyncio
async def test_flat_base_temp_schedule_has_near_zero_schedule_savings(
    hass: HomeAssistant,
) -> None:
    """Holding a space flat at hdd_base_temp_f (65F) in cold weather yields ~0 schedule savings."""
    from homeassistant.components.climate import HVACMode

    from custom_components.hvac_fusion.climate import HvacFusionSpaceClimate

    hass.states.async_set("sensor.outdoor_temp", "20.0")
    hass.states.async_set("sensor.living_temp", "65.0")
    hass.states.async_set(
        "climate.living_hp",
        "heat",
        {"current_temperature": 65.0, "hvac_action": "heating"},
    )
    conf = {
        "name": "HVAC Fusion",
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_CONTROL_ENABLED: False,
        CONF_HDD_BASE_TEMP_F: 65.0,
        CONF_TARIFFS: {"electric_cost_per_kwh": 0.20},
        CONF_PRODUCERS: {
            "hp": {
                "name": "HP",
                "type": "heat_pump",
                "profile": "generic/cold_climate_heat_pump.json",
            }
        },
        CONF_SPACES: [
            {
                "id": "living",
                "name": "Living",
                CONF_TEMP_SENSOR: "sensor.living_temp",
                CONF_FLOOR_AREA: 900,
                CONF_EMITTERS: [
                    {
                        "type": "mini_split",
                        "producer": "hp",
                        "entity_id": "climate.living_hp",
                        "nominal_btu": 18000,
                    }
                ],
            }
        ],
    }
    mgr = HvacFusionManager(hass, conf, entry_id="test_flat_65")
    await mgr.async_init()
    ent = HvacFusionSpaceClimate(mgr, conf[CONF_SPACES][0])
    ent._attr_hvac_mode = HVACMode.HEAT
    ent._target_temp_low = 65.0
    mgr.register_space_entity("living", ent)

    t0 = datetime(2026, 12, 27, 8, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=1)
    mgr._last_cost_eval_utc = t0
    mgr._space_mass_temps["living"] = 65.0
    with patch("custom_components.hvac_fusion.dt_util.utcnow", return_value=t1):
        await mgr.async_evaluate()

    assert mgr.cost_estimates["weather_baseline_cost_per_hr"] > 0.0
    assert mgr.cost_estimates["chosen_cost_per_hr"] == pytest.approx(
        mgr.cost_estimates["weather_baseline_cost_per_hr"], abs=0.001
    )
    assert mgr.cost_estimates["schedule_savings_per_hr"] == pytest.approx(
        0.0, abs=0.001
    )


@pytest.mark.asyncio
async def test_all_spaces_off_reports_zero_cost_not_unknown(
    hass: HomeAssistant,
) -> None:
    """When all spaces are OFF/COOL/window_open, chosen_cost_per_hr is 0.0 (not None)."""
    from homeassistant.components.climate import HVACMode

    from custom_components.hvac_fusion.climate import HvacFusionSpaceClimate

    hass.states.async_set("sensor.outdoor_temp", "30.0")
    hass.states.async_set("sensor.room_temp", "65.0")
    conf = {
        "name": "HVAC Fusion",
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_CONTROL_ENABLED: False,
        CONF_TARIFFS: {"electric_cost_per_kwh": 0.20},
        CONF_PRODUCERS: {
            "hp": {
                "name": "HP",
                "type": "heat_pump",
                "profile": "generic/cold_climate_heat_pump.json",
            }
        },
        CONF_SPACES: [
            {
                "id": "room",
                "name": "Room",
                CONF_TEMP_SENSOR: "sensor.room_temp",
                CONF_FLOOR_AREA: 400,
                CONF_EMITTERS: [{"type": "mini_split", "producer": "hp"}],
            }
        ],
    }
    mgr = HvacFusionManager(hass, conf, entry_id="test_all_off")
    await mgr.async_init()
    ent = HvacFusionSpaceClimate(mgr, conf[CONF_SPACES][0])
    ent._attr_hvac_mode = HVACMode.OFF
    mgr.register_space_entity("room", ent)

    await mgr.async_evaluate()
    assert mgr.cost_estimates["chosen_cost_per_hr"] == 0.0
    assert mgr.cost_estimates["optimal_cost_per_hr"] == 0.0
    assert mgr.cost_estimates["weather_baseline_cost_per_hr"] > 0.0
    assert mgr.cost_estimates["schedule_savings_per_hr"] == pytest.approx(
        mgr.cost_estimates["weather_baseline_cost_per_hr"], abs=1e-4
    )


@pytest.mark.asyncio
async def test_boot_restore_edge_cases_stale_dates_corrupt_extra_and_all_sensors(
    hass: HomeAssistant,
) -> None:
    """Boot restore anchors to current local date, handles mismatched/stale dates, corrupt extra data, and restores indoor/savings/space sensors."""
    hass.states.async_set("sensor.outdoor_temp", "40.0")
    hass.states.async_set("sensor.living_temp", "68.0")

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="HVAC Fusion",
        data={
            "name": "HVAC Fusion",
            CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
            CONF_CONTROL_ENABLED: False,
            CONF_HDD_BASE_TEMP_F: 63.0,
            CONF_CDD_BASE_TEMP_F: 71.0,
            CONF_TARIFFS: {"electric_cost_per_kwh": 0.20},
            CONF_PRODUCERS: {
                "hp": {
                    "name": "HP",
                    "type": "heat_pump",
                    "profile": "generic/cold_climate_heat_pump.json",
                }
            },
            CONF_SPACES: [
                {
                    "id": "living",
                    "name": "Living",
                    CONF_TEMP_SENSOR: "sensor.living_temp",
                    CONF_FLOOR_AREA: 400,
                    CONF_EMITTERS: [{"type": "mini_split", "producer": "hp"}],
                }
            ],
        },
        options={},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    manager = hass.data[DOMAIN][entry.entry_id]

    # Verify MCP diagnostic snapshot includes hdd_base_temp_f & cdd_base_temp_f in policies
    snap = await async_build_diagnostic_snapshot(hass, entry, manager)
    assert snap["policies"]["hdd_base_temp_f"] == 63.0
    assert snap["policies"]["cdd_base_temp_f"] == 71.0
    assert snap["runtime"]["degree_days"]["hdd_base_temp_f"] == 63.0

    # 1. Boot restore with local_date=None and mismatched saved dates (HDD 3 days stale, CDD today):
    #    - HDD cumulative restores, stale daily totals dropped, deleted space pruned.
    #    - CDD daily totals for today STILL restore (not poisoned by HDD's stale date!).
    boot_now = datetime(2026, 12, 28, 12, 0, tzinfo=UTC)
    manager.degree_days.local_date = None
    manager.degree_days.cumulative_hdd = 0.0
    manager.degree_days.today_hdd = 0.0
    manager.degree_days.yesterday_hdd = 0.0
    manager.degree_days.cumulative_cdd = 0.0
    manager.degree_days.today_cdd = 0.0
    manager.degree_days.yesterday_cdd = 0.0
    manager.degree_days.space_cumulative_indoor_hdd.clear()

    hdd_s = HvacFusionDegreeDaysSensor(manager, DegreeDayKind.HEATING)
    hdd_s.hass = hass
    hdd_s.async_write_ha_state = MagicMock()
    hdd_s.async_get_last_extra_data = AsyncMock(
        return_value=RestoredExtraData(
            {
                "cumulative": 200.0,
                "today": 19.5,
                "yesterday": 22.0,
                "local_date": "2026-12-25",
                "indoor_cumulative": 210.0,
                "indoor_today": 20.0,
                "space_cumulative": {"living": 210.0, "deleted_room": 99.0},
                "space_today": {"living": 20.0},
            }
        )
    )
    cdd_s = HvacFusionDegreeDaysSensor(manager, DegreeDayKind.COOLING)
    cdd_s.hass = hass
    cdd_s.async_write_ha_state = MagicMock()
    cdd_s.async_get_last_extra_data = AsyncMock(
        return_value=RestoredExtraData(
            {
                "cumulative": 50.0,
                "today": 3.5,
                "yesterday": 1.2,
                "local_date": "2026-12-28",
                "indoor_cumulative": 55.0,
                "indoor_today": 4.0,
                "space_cumulative": {"living": 55.0},
                "space_today": {"living": 4.0},
            }
        )
    )

    with patch(
        "custom_components.hvac_fusion.sensor.dt_util.utcnow", return_value=boot_now
    ):
        await hdd_s.async_added_to_hass()
        await cdd_s.async_added_to_hass()

    assert manager.degree_days.local_date == date(2026, 12, 28)
    assert manager.degree_days.cumulative_hdd == 200.0
    assert manager.degree_days.today_hdd == 0.0
    assert manager.degree_days.yesterday_hdd == 0.0
    assert "deleted_room" not in manager.degree_days.space_cumulative_indoor_hdd
    assert manager.degree_days.cumulative_cdd == 50.0
    assert manager.degree_days.today_cdd == 3.5
    assert manager.degree_days.yesterday_cdd == 1.2

    # 2. Corrupt/empty ExtraStoredData falls back monotonically to last_state.state
    manager.degree_days.cumulative_hdd = 0.0
    hdd_corrupt = HvacFusionDegreeDaysSensor(manager, DegreeDayKind.HEATING)
    hdd_corrupt.hass = hass
    hdd_corrupt.async_write_ha_state = MagicMock()
    hdd_corrupt.async_get_last_extra_data = AsyncMock(
        return_value=RestoredExtraData({})
    )
    hdd_corrupt.async_get_last_state = AsyncMock(
        return_value=State("sensor.hvac_fusion_heating_degree_days", "345.67")
    )
    await hdd_corrupt.async_added_to_hass()
    assert manager.degree_days.cumulative_hdd == pytest.approx(345.67)

    # 3. HvacFusionIndoorDegreeDaysSensor & HvacFusionEstimatedSavingsSensor restore + NaN guard
    manager.degree_days.cumulative_indoor_hdd = 0.0
    in_hdd_s = HvacFusionIndoorDegreeDaysSensor(manager, DegreeDayKind.HEATING)
    in_hdd_s.hass = hass
    in_hdd_s.async_write_ha_state = MagicMock()
    in_hdd_s.async_get_last_state = AsyncMock(
        return_value=State("sensor.hvac_fusion_indoor_heating_degree_days", "412.5")
    )
    await in_hdd_s.async_added_to_hass()
    assert manager.degree_days.cumulative_indoor_hdd == pytest.approx(412.5)

    manager.cumulative_weather_baseline_cost = 0.0
    manager.cumulative_schedule_savings = 0.0
    sav_s = HvacFusionEstimatedSavingsSensor(manager)
    sav_s.hass = hass
    sav_s.async_write_ha_state = MagicMock()
    sav_s.async_get_last_state = AsyncMock(
        return_value=State(
            "sensor.hvac_fusion_estimated_savings_vs_fossil_fuel",
            "12.5",
            {
                "cumulative_weather_baseline_cost": 48.25,
                "cumulative_schedule_savings": -3.75,
                "cumulative_estimated_cost": float("nan"),
            },
        )
    )
    await sav_s.async_added_to_hass()
    assert manager.cumulative_weather_baseline_cost == pytest.approx(48.25)
    assert manager.cumulative_schedule_savings == pytest.approx(-3.75)

    # 4. TOTAL_INCREASING per-space sensor restores monotonically (ignores negative)
    space_sensors = _build_degree_day_and_space_sensors(manager)
    heat_cost_s = next(
        s
        for s in space_sensors
        if isinstance(s, HvacFusionSpaceMetricSensor)
        and s.unique_id.endswith("_living_heating_cost")
    )
    heat_cost_s.hass = hass
    heat_cost_s.async_write_ha_state = MagicMock()
    manager.cumulative_space_cost["living"] = 10.0
    heat_cost_s.async_get_last_state = AsyncMock(
        return_value=State("sensor.living_heating_cost", "25.5")
    )
    await heat_cost_s.async_added_to_hass()
    assert manager.cumulative_space_cost["living"] == pytest.approx(25.5)

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_options_flow_persists_hdd_cdd_base_temps(hass: HomeAssistant) -> None:
    """Policies options flow persists custom hdd_base_temp_f and cdd_base_temp_f."""
    hass.states.async_set("sensor.outdoor_temp", "35.0")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="HVAC Fusion",
        data={
            "name": "HVAC Fusion",
            CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
            CONF_CONTROL_ENABLED: False,
        },
        options={},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    res = await hass.config_entries.options.async_init(entry.entry_id)
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "policies_menu"}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"],
        {
            "policies_section": {
                CONF_CONTROL_ENABLED: False,
                CONF_HDD_BASE_TEMP_F: 62.5,
                CONF_CDD_BASE_TEMP_F: 72.0,
            }
        },
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "finish"}
    )
    await hass.async_block_till_done()
    assert entry.options[CONF_HDD_BASE_TEMP_F] == 62.5
    assert entry.options[CONF_CDD_BASE_TEMP_F] == 72.0

    manager = hass.data[DOMAIN][entry.entry_id]
    assert manager.hdd_base_temp_f == 62.5
    assert manager.cdd_base_temp_f == 72.0

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
