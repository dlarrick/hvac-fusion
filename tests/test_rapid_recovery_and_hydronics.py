"""Tests for rapid recovery comfort lever, multi-source actuation, boiler demand-ramp
call-duration tracking, and explicit hydronic topology configuration.
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.components.climate import HVACMode
from homeassistant.const import CONF_ENTITY_ID, CONF_ID, CONF_NAME
from homeassistant.core import HomeAssistant
from hvac_crossover import BoilerResetMode, CondensingState, EmitterType, RecoveryMode

from custom_components.hvac_fusion import (
    DOMAIN,
    HvacFusionManager,
    async_register_services,
)
from custom_components.hvac_fusion.climate import (
    ComfortBoostExtraStoredData,
    HvacFusionSpaceClimate,
)
from custom_components.hvac_fusion.const import (
    CONF_CONTROL_ENABLED,
    CONF_DEMAND_RAMP_BASE_TEMP_F,
    CONF_DESIGN_GPM,
    CONF_ELECTRIC_COST_PER_KWH,
    CONF_EMITTERS,
    CONF_FUEL_TYPE,
    CONF_GAS_COST_PER_THERM,
    CONF_HYDRONIC_ELEMENTS,
    CONF_LOAD_FACTOR,
    CONF_NOMINAL_BTU,
    CONF_OUTDOOR_TEMPERATURE_ENTITY,
    CONF_PRIMARY_FLOW_GPM,
    CONF_PRODUCER,
    CONF_PRODUCERS,
    CONF_PROFILE,
    CONF_RESET_MODE,
    CONF_SHARED_BOILER_ROLE,
    CONF_SPACES,
    CONF_TARIFFS,
    CONF_TEMP_SENSOR,
    CONF_TYPE,
    CONF_ZONE_ID,
)
from custom_components.hvac_fusion.sensor import HvacFusionProducerSensor


@pytest.mark.asyncio
async def test_rapid_recovery_lifecycle_and_restart_persistence() -> None:
    """Verify rapid_recovery is orthogonal to setpoints, auto-clears when satisfied, and survives restart."""
    hass = MagicMock(spec=HomeAssistant)
    hass.states = MagicMock()
    manager = MagicMock(spec=HvacFusionManager)
    manager.hass = hass
    manager.async_evaluate = AsyncMock()
    manager.get_space_current_temp.return_value = 64.0
    manager.get_space_window_open.return_value = False
    manager.is_schedule_locked.return_value = False
    manager.emitter_entity_map = {}
    manager.last_plan = None

    space_conf = {
        CONF_ID: "first_floor",
        CONF_NAME: "First Floor",
        CONF_TEMP_SENSOR: "sensor.ff_temp",
    }
    entity = HvacFusionSpaceClimate(manager, space_conf)
    entity.hass = hass
    entity.async_write_ha_state = MagicMock()

    t0 = datetime(2026, 12, 13, 12, 0, 0, tzinfo=UTC)
    with patch("homeassistant.util.dt.utcnow", return_value=t0):
        await entity.async_set_rapid_recovery(
            enabled=True, duration_minutes=90, until_satisfied=True
        )
        assert entity.rapid_recovery_active is True
        assert entity.rapid_recovery_remaining_minutes == 90
        # Target setpoints untouched (orthogonal to comfort_boost)
        assert entity.current_boost == 0.0
        assert entity.native_target_temperature_low == 68.0
        assert entity.extra_state_attributes["rapid_recovery"] is True
        assert (
            entity.get_recovery_mode(current_temp=64.0)
            == RecoveryMode.RAPID_ALL_SOURCES
        )

        # Persisted in extra_restore_state_data even without comfort boost
        stored = entity.extra_restore_state_data
        assert stored is not None
        assert stored.rapid_recovery_active is True
        assert stored.rapid_recovery_until_satisfied is True
        assert (
            stored.rapid_recovery_end_time == (t0 + timedelta(minutes=90)).isoformat()
        )

    # Restore onto a fresh entity 30 minutes later -> still active
    t30 = t0 + timedelta(minutes=30)
    restored = HvacFusionSpaceClimate(manager, space_conf)
    restored.hass = hass
    restored.async_write_ha_state = MagicMock()
    restored.async_get_last_state = AsyncMock(
        return_value=MagicMock(state="heat_cool", attributes={})
    )
    restored.async_get_last_extra_data = AsyncMock(
        return_value=ComfortBoostExtraStoredData.from_dict(stored.as_dict())
    )
    with patch("homeassistant.util.dt.utcnow", return_value=t30):
        await restored.async_added_to_hass()
        assert restored.rapid_recovery_active is True
        assert restored.rapid_recovery_remaining_minutes == 60

        # Auto-clears cleanly once current_temp reaches heat_to (68.0°F)
        assert restored.get_recovery_mode(current_temp=68.0) == RecoveryMode.AUTO
        assert restored.rapid_recovery_active is False

    # Timeout expiration check when until_satisfied=False
    with patch("homeassistant.util.dt.utcnow", return_value=t0):
        await entity.async_set_rapid_recovery(
            enabled=True, duration_minutes=60, until_satisfied=False
        )
        assert (
            entity.get_recovery_mode(current_temp=70.0)
            == RecoveryMode.RAPID_ALL_SOURCES
        )
    with patch("homeassistant.util.dt.utcnow", return_value=t0 + timedelta(minutes=61)):
        assert entity.rapid_recovery_active is False
        assert entity.get_recovery_mode(current_temp=64.0) == RecoveryMode.AUTO


@pytest.mark.asyncio
async def test_rapid_recovery_service_and_multisource_actuation(
    hass: HomeAssistant,
) -> None:
    """Verify hvac_fusion.rapid_recovery actuates BOTH boiler and mini-split simultaneously."""
    hass.states.async_set("sensor.outdoor_temp", "40.0")
    hass.states.async_set("sensor.ff_temp", "65.0")
    hass.states.async_set("climate.ff_hp", "off", {"temperature": 65.0})
    hass.states.async_set("climate.ff_boiler", "off", {"temperature": 65.0})

    conf = {
        CONF_NAME: "Victorian",
        CONF_CONTROL_ENABLED: True,
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_TARIFFS: {
            CONF_ELECTRIC_COST_PER_KWH: 0.25,
            CONF_GAS_COST_PER_THERM: 1.88,
        },
        CONF_PRODUCERS: {
            "hp": {
                CONF_TYPE: "inverter_heat_pump",
                CONF_PROFILE: "generic/cold_climate_heat_pump.json",
                CONF_NOMINAL_BTU: 30000.0,
            },
            "alta150": {
                CONF_TYPE: "modulating_boiler",
                CONF_NOMINAL_BTU: 150000.0,
                CONF_FUEL_TYPE: "natural_gas",
                CONF_RESET_MODE: BoilerResetMode.DEMAND_RAMP.value,
            },
        },
        CONF_SPACES: [
            {
                CONF_ID: "first_floor",
                CONF_NAME: "First Floor",
                CONF_TEMP_SENSOR: "sensor.ff_temp",
                "floor_area_sqft": 900.0,
                "envelope_score": 4.0,
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "hp",
                        CONF_ENTITY_ID: "climate.ff_hp",
                        CONF_NOMINAL_BTU: 15000.0,
                    },
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "alta150",
                        CONF_ENTITY_ID: "climate.ff_boiler",
                        CONF_ZONE_ID: "z1",
                    },
                ],
            }
        ],
    }

    manager = HvacFusionManager(hass, conf, entry_id="test_rr")
    await manager.async_init()
    hass.data.setdefault(DOMAIN, {})["test_rr"] = manager

    space_entity = HvacFusionSpaceClimate(manager, conf[CONF_SPACES][0])
    space_entity.hass = hass
    space_entity.entity_id = "climate.first_floor_space"
    space_entity.async_write_ha_state = MagicMock()
    manager.register_space_entity("first_floor", space_entity)

    async_register_services(hass)

    mode_calls: list[dict] = []
    temp_calls: list[dict] = []

    async def handle_set_mode(call):
        mode_calls.append(dict(call.data))

    async def handle_set_temp(call):
        temp_calls.append(dict(call.data))

    hass.services.async_register("climate", "set_hvac_mode", handle_set_mode)
    hass.services.async_register("climate", "set_temperature", handle_set_temp)

    # Invoke via the real Home Assistant service call
    await hass.services.async_call(
        DOMAIN,
        "rapid_recovery",
        {
            "entity_id": "climate.first_floor_space",
            "enabled": True,
            "duration_minutes": 90,
            "until_satisfied": True,
        },
        blocking=True,
    )

    assert space_entity.extra_state_attributes["rapid_recovery"] is True
    assert space_entity.extra_state_attributes["supplemental_active"] is True
    assert set(space_entity._active_producers) == {"hp", "alta150"}

    # Verify BOTH physical entities were commanded to heat
    heat_targets = {
        data["entity_id"] for data in mode_calls if data.get("hvac_mode") == "heat"
    }
    assert heat_targets == {"climate.ff_hp", "climate.ff_boiler"}
    temp_targets = {data["entity_id"] for data in temp_calls}
    assert temp_targets == {"climate.ff_hp", "climate.ff_boiler"}


@pytest.mark.asyncio
async def test_boiler_call_duration_tracking_and_producer_diagnostics(
    hass: HomeAssistant,
) -> None:
    """Verify continuous boiler call minutes ramp estimated supply temp and reset when idle."""
    hass.states.async_set("sensor.outdoor_temp", "20.0")
    hass.states.async_set("sensor.ff_temp", "62.0")

    conf = {
        CONF_NAME: "Victorian",
        CONF_CONTROL_ENABLED: False,
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_TARIFFS: {
            CONF_ELECTRIC_COST_PER_KWH: 0.25,
            CONF_GAS_COST_PER_THERM: 1.88,
        },
        CONF_PRODUCERS: {
            "hp": {
                CONF_TYPE: "inverter_heat_pump",
                CONF_PROFILE: "generic/cold_climate_heat_pump.json",
                CONF_NOMINAL_BTU: 30000.0,
            },
            "alta150": {
                CONF_TYPE: "modulating_boiler",
                CONF_NOMINAL_BTU: 150000.0,
                CONF_FUEL_TYPE: "natural_gas",
                CONF_RESET_MODE: BoilerResetMode.DEMAND_RAMP.value,
            },
        },
        CONF_SPACES: [
            {
                CONF_ID: "first_floor",
                CONF_NAME: "First Floor",
                CONF_TEMP_SENSOR: "sensor.ff_temp",
                "floor_area_sqft": 900.0,
                "envelope_score": 4.0,
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "hp",
                        CONF_NOMINAL_BTU: 15000.0,
                    },
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "alta150",
                        CONF_ZONE_ID: "z1",
                    },
                ],
            }
        ],
    }

    manager = HvacFusionManager(hass, conf, entry_id="test_ramp")
    await manager.async_init()

    boiler = next(p for p in manager.topology.producers if p.id == "alta150")
    boiler_sensor = HvacFusionProducerSensor(manager, boiler)

    # First evaluation: t=0 -> 135.0°F supply, starts timer
    await manager.async_evaluate()
    assert manager.estimated_boiler_supply_temp_f == 135.0
    assert boiler_sensor.extra_state_attributes["reset_mode"] == "demand_ramp"
    assert boiler_sensor.extra_state_attributes["estimated_supply_temp_f"] == 135.0
    assert boiler_sensor.extra_state_attributes["boiler_call_minutes"] == 0.0
    assert "alta150" in manager._boiler_call_start_utc

    # Simulate 30 minutes of continuous call -> supply ramps by 30 * 0.5 = +15°F -> 150.0°F
    manager._boiler_call_start_utc["alta150"] = datetime.now(UTC) - timedelta(
        minutes=30
    )
    await manager.async_evaluate()
    assert boiler_sensor.extra_state_attributes[
        "estimated_supply_temp_f"
    ] == pytest.approx(150.0, abs=0.2)
    assert boiler_sensor.extra_state_attributes["boiler_call_minutes"] == pytest.approx(
        30.0, abs=0.2
    )

    # Warm outdoor temp + satisfied room -> boiler idles and timer resets
    hass.states.async_set("sensor.outdoor_temp", "50.0")
    hass.states.async_set("sensor.ff_temp", "70.0")
    await manager.async_evaluate()
    assert "alta150" not in manager._boiler_call_start_utc


def test_topology_experimental_defaults_and_explicit_overrides() -> None:
    """Verify clean generic defaults apply when omitted and explicit hydronic config is honored."""
    hass = MagicMock(spec=HomeAssistant)
    conf = {
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_TARIFFS: {CONF_ELECTRIC_COST_PER_KWH: 0.25, CONF_GAS_COST_PER_THERM: 1.88},
        CONF_PRODUCERS: {
            "generic_boiler": {
                CONF_TYPE: "modulating_boiler",
                CONF_NOMINAL_BTU: 150000.0,
            },
            "ramp_boiler": {
                CONF_TYPE: "modulating_boiler",
                CONF_NOMINAL_BTU: 150000.0,
                CONF_RESET_MODE: BoilerResetMode.DEMAND_RAMP.value,
                CONF_PRIMARY_FLOW_GPM: 14.0,
            },
        },
        CONF_SPACES: [
            {
                CONF_ID: "first_floor_leader",
                CONF_NAME: "First Floor",
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "generic_boiler",
                        CONF_ZONE_ID: "z1",
                    }
                ],
            },
            {
                CONF_ID: "primary_br",
                CONF_NAME: "Primary Bedroom",
                CONF_SHARED_BOILER_ROLE: "primary",
                CONF_LOAD_FACTOR: 1.35,
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "ramp_boiler",
                        CONF_ZONE_ID: "z2",
                        CONF_DESIGN_GPM: 3.3,
                        CONF_HYDRONIC_ELEMENTS: [
                            {"emitter_type": "fin_tube_baseboard", "length_ft": 46.0}
                        ],
                    }
                ],
            },
            {
                CONF_ID: "guest_room",
                CONF_NAME: "Guest Room",
                CONF_SHARED_BOILER_ROLE: "secondary",
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "ramp_boiler",
                        CONF_ZONE_ID: "z2",
                        CONF_HYDRONIC_ELEMENTS: [
                            {"emitter_type": "fin_tube_baseboard", "length_ft": 46.0}
                        ],
                    }
                ],
            },
            {
                CONF_ID: "second_floor",
                CONF_NAME: "Second Floor",
                CONF_LOAD_FACTOR: 0.85,
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "generic_boiler",
                        CONF_ZONE_ID: "z2",
                        CONF_HYDRONIC_ELEMENTS: [
                            {"emitter_type": "fin_tube_baseboard", "length_ft": 30.0}
                        ],
                    }
                ],
            },
        ],
    }

    manager = HvacFusionManager(hass, conf)
    topo = manager._build_topology()

    generic = topo.get_producer("generic_boiler")
    ramp = topo.get_producer("ramp_boiler")
    assert generic.reset_mode == BoilerResetMode.FIXED
    assert generic.primary_flow_gpm == 12.0
    assert ramp.reset_mode == BoilerResetMode.DEMAND_RAMP
    assert ramp.primary_flow_gpm == 14.0

    ff = next(s for s in topo.spaces if s.id == "first_floor_leader")
    pbr = next(s for s in topo.spaces if s.id == "primary_br")
    guest = next(s for s in topo.spaces if s.id == "guest_room")
    sf = next(s for s in topo.spaces if s.id == "second_floor")
    # Unconfigured space receives clean generic defaults (no hardcoded Victorian bias)
    assert ff.load_factor == 1.0
    assert ff.emitters[0].elements == ()
    assert ff.emitters[0].design_gpm == 3.5

    # Shared zone z2: PRIMARY owns explicit 46 ft radiation; SECONDARY always gets elements=()
    assert pbr.load_factor == 1.35
    assert len(pbr.emitters[0].elements) == 1
    assert pbr.emitters[0].elements[0].length_ft == 46.0
    assert pbr.emitters[0].design_gpm == 3.3
    assert guest.emitters[0].elements == ()

    assert sf.load_factor == 0.85
    assert len(sf.emitters[0].elements) == 1
    assert sf.emitters[0].elements[0].emitter_type == EmitterType.FIN_TUBE_BASEBOARD
    assert sf.emitters[0].elements[0].length_ft == 30.0


@pytest.mark.asyncio
async def test_boiler_timer_h1_m1_cold_idle_and_physical_telemetry(
    hass: HomeAssistant,
) -> None:
    """Verify H1/M1: cold-day idle clears timer, dry-run trusts physical telemetry, and startup seeds cleanly."""
    hass.states.async_set("sensor.outdoor_temp", "18.0")
    hass.states.async_set("sensor.ff_temp", "62.0")
    hass.states.async_set(
        "climate.ff_boiler", "heat", {"temperature": 68.0, "hvac_action": "idle"}
    )

    conf = {
        CONF_NAME: "Victorian",
        CONF_CONTROL_ENABLED: False,
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_TARIFFS: {
            CONF_ELECTRIC_COST_PER_KWH: 0.25,
            CONF_GAS_COST_PER_THERM: 1.88,
        },
        CONF_PRODUCERS: {
            "hp": {
                CONF_TYPE: "inverter_heat_pump",
                CONF_PROFILE: "generic/cold_climate_heat_pump.json",
                CONF_NOMINAL_BTU: 30000.0,
            },
            "alta150": {
                CONF_TYPE: "modulating_boiler",
                CONF_NOMINAL_BTU: 150000.0,
                CONF_FUEL_TYPE: "natural_gas",
                CONF_RESET_MODE: BoilerResetMode.DEMAND_RAMP.value,
            },
        },
        CONF_SPACES: [
            {
                CONF_ID: "first_floor",
                CONF_NAME: "First Floor",
                CONF_TEMP_SENSOR: "sensor.ff_temp",
                "floor_area_sqft": 900.0,
                "envelope_score": 4.0,
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "hp",
                        CONF_NOMINAL_BTU: 15000.0,
                    },
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "alta150",
                        CONF_ENTITY_ID: "climate.ff_boiler",
                        CONF_ZONE_ID: "z1",
                    },
                ],
            }
        ],
    }

    manager = HvacFusionManager(hass, conf, entry_id="test_h1_m1")
    await manager.async_init()

    t0 = datetime(2026, 12, 13, 12, 0, 0, tzinfo=UTC)
    with patch("homeassistant.util.dt.utcnow", return_value=t0):
        # 1. Startup mid-call seeding: very first observation sees hvac_action=heating
        #    with last_changed 20 mins ago -> seeds timer and ramps immediately (+10°F -> 145°F).
        hass.states.async_set(
            "climate.ff_boiler", "heat", {"temperature": 68.0, "hvac_action": "heating"}
        )
        st = hass.states.get("climate.ff_boiler")
        object.__setattr__(st, "last_changed", t0 - timedelta(minutes=20))

        await manager.async_evaluate()
        assert "alta150" in manager._boiler_call_start_utc
        p_dir = manager.last_plan.producer_directives["alta150"]
        assert p_dir.boiler_call_minutes == pytest.approx(20.0, abs=0.2)
        assert p_dir.estimated_supply_temp_f == pytest.approx(145.0, abs=0.2)

        # 2. Transition physical thermostat to idle -> clears BEFORE snapshot (no 1-cycle lag).
        hass.states.async_set(
            "climate.ff_boiler", "heat", {"temperature": 68.0, "hvac_action": "idle"}
        )
        await manager.async_evaluate()
        assert "alta150" not in manager._boiler_call_start_utc
        assert (
            manager.last_plan.producer_directives["alta150"].boiler_call_minutes == 0.0
        )

    # 3. H3 regression: subsequent idle -> heating transition while state stayed "heat"
    #    (stale last_changed 55 mins ago) MUST start at 0.0 min (135°F), NOT 55 min!
    t_refire = t0 + timedelta(minutes=35)
    with patch("homeassistant.util.dt.utcnow", return_value=t_refire):
        hass.states.async_set(
            "climate.ff_boiler", "heat", {"temperature": 68.0, "hvac_action": "heating"}
        )
        st2 = hass.states.get("climate.ff_boiler")
        object.__setattr__(st2, "last_changed", t_refire - timedelta(minutes=55))
        await manager.async_evaluate()
        p_dir_refire = manager.last_plan.producer_directives["alta150"]
        assert p_dir_refire.boiler_call_minutes == pytest.approx(0.0, abs=0.1)
        assert p_dir_refire.estimated_supply_temp_f == pytest.approx(135.0, abs=0.2)

    # 4. Dry-run with fresh manager seeing physical hvac_action=idle:
    #    timer MUST NOT start even though plan wants boiler active.
    hass.states.async_set(
        "climate.ff_boiler", "heat", {"temperature": 68.0, "hvac_action": "idle"}
    )
    dry_mgr = HvacFusionManager(hass, conf, entry_id="test_dry_idle")
    await dry_mgr.async_init()
    with patch("homeassistant.util.dt.utcnow", return_value=t0):
        await dry_mgr.async_evaluate()
        assert "alta150" not in dry_mgr._boiler_call_start_utc
        assert (
            dry_mgr.last_plan.producer_directives["alta150"].boiler_call_minutes == 0.0
        )

    # 5. Fallback path (no physical entity mapped) + M2:
    #    cold outdoor (18°F) + satisfied room (70°F) clears timer AND refreshes supply temp to 135°F.
    manager.emitter_entity_map.clear()
    manager._boiler_call_start_utc.clear()
    hass.states.async_set("sensor.ff_temp", "62.0")
    with patch("homeassistant.util.dt.utcnow", return_value=t0):
        await manager.async_evaluate()
        assert "alta150" in manager._boiler_call_start_utc

    hass.states.async_set("sensor.ff_temp", "70.0")
    with patch("homeassistant.util.dt.utcnow", return_value=t0 + timedelta(minutes=20)):
        await manager.async_evaluate()
        assert "alta150" not in manager._boiler_call_start_utc
        p_idle = manager.last_plan.producer_directives["alta150"]
        assert p_idle.boiler_call_minutes == 0.0
        assert p_idle.estimated_supply_temp_f == pytest.approx(135.0, abs=0.2)


@pytest.mark.asyncio
async def test_rapid_recovery_service_targeting_and_single_evaluate(
    hass: HomeAssistant,
) -> None:
    """Verify H2: target extraction (entity_id, area_id, 'all') and single async_evaluate()."""
    manager = MagicMock(spec=HvacFusionManager)
    manager.hass = hass
    manager.async_evaluate = AsyncMock()
    manager.get_space_current_temp.return_value = 64.0
    manager.get_space_window_open.return_value = False
    manager.is_schedule_locked.return_value = False
    manager.emitter_entity_map = {}
    manager.last_plan = None

    e_ff = HvacFusionSpaceClimate(
        manager, {CONF_ID: "first_floor", CONF_NAME: "First Floor"}
    )
    e_ff.hass = hass
    e_ff.entity_id = "climate.first_floor_space"
    e_ff.async_write_ha_state = MagicMock()

    e_loft = HvacFusionSpaceClimate(manager, {CONF_ID: "loft", CONF_NAME: "Loft"})
    e_loft.hass = hass
    e_loft.entity_id = "climate.loft_space"
    e_loft.async_write_ha_state = MagicMock()

    manager.space_entities = {"first_floor": e_ff, "loft": e_loft}
    hass.data.setdefault(DOMAIN, {})["manager"] = manager
    async_register_services(hass)

    # 1. Area target resolving only to loft -> must NOT broadcast to first_floor
    with patch(
        "custom_components.hvac_fusion.services.async_extract_entity_ids",
        new=AsyncMock(return_value={"climate.loft_space"}),
    ):
        await hass.services.async_call(
            DOMAIN,
            "rapid_recovery",
            {"area_id": "upstairs", "enabled": True, "duration_minutes": 60},
            blocking=True,
        )
    assert e_loft.rapid_recovery_active is True
    assert e_ff.rapid_recovery_active is False
    assert manager.async_evaluate.await_count == 1

    # 2. entity_id: "all" enables both and evaluates ONLY once
    manager.async_evaluate.reset_mock()
    await hass.services.async_call(
        DOMAIN,
        "rapid_recovery",
        {"entity_id": "all", "enabled": True, "duration_minutes": 45},
        blocking=True,
    )
    assert e_ff.rapid_recovery_active is True
    assert e_loft.rapid_recovery_active is True
    assert manager.async_evaluate.await_count == 1


@pytest.mark.asyncio
async def test_rapid_recovery_m2_safety_timeout_and_mode_clear() -> None:
    """Verify M2: finite timeout enforced when until_satisfied=False and auto-clear on OFF/COOL."""
    hass = MagicMock(spec=HomeAssistant)
    manager = MagicMock(spec=HvacFusionManager)
    manager.hass = hass
    manager.async_evaluate = AsyncMock()
    manager.get_space_current_temp.return_value = 64.0
    manager.get_space_window_open.return_value = False
    manager.is_schedule_locked.return_value = False
    manager.emitter_entity_map = {}
    manager.last_plan = None

    entity = HvacFusionSpaceClimate(
        manager, {CONF_ID: "first_floor", CONF_NAME: "First Floor"}
    )
    entity.hass = hass
    entity.async_write_ha_state = MagicMock()

    t0 = datetime(2026, 12, 13, 12, 0, 0, tzinfo=UTC)
    with patch("homeassistant.util.dt.utcnow", return_value=t0):
        # duration_minutes=0 + until_satisfied=False MUST enforce default 90-min safety timeout
        await entity.async_set_rapid_recovery(
            enabled=True, duration_minutes=0, until_satisfied=False
        )
        assert entity.rapid_recovery_active is True
        assert entity.rapid_recovery_remaining_minutes == 90

        # Switching space to OFF clears rapid_recovery automatically
        await entity.async_set_hvac_mode(HVACMode.OFF)
        assert entity.rapid_recovery_active is False

        # Re-enable in COOL mode -> ignored immediately without sticking True (M5)
        await entity.async_set_hvac_mode(HVACMode.COOL)
        await entity.async_set_rapid_recovery(
            enabled=True, duration_minutes=60, until_satisfied=True
        )
        assert entity.rapid_recovery_active is False
        assert entity.get_recovery_mode(current_temp=72.0) == RecoveryMode.AUTO

        # Float string duration accepted; bool duration falls back safely to default 90 min
        await entity.async_set_hvac_mode(HVACMode.HEAT)
        await entity.async_set_rapid_recovery(
            enabled=True,
            duration_minutes="45.0",
            until_satisfied=True,  # type: ignore[arg-type]
        )
        assert entity.rapid_recovery_remaining_minutes == 45
        await entity.async_set_rapid_recovery(
            enabled=True,
            duration_minutes=True,
            until_satisfied=True,  # type: ignore[arg-type]
        )
        assert entity.rapid_recovery_remaining_minutes == 90

        # Schedule transition to OFF clears rapid_recovery (M5)
        entity._presets = {"home": "schedule.ff_home"}
        entity._attr_preset_mode = "home"
        hass.states = MagicMock()
        hass.states.get.return_value = MagicMock(state="off", attributes={})
        await entity.async_update_from_schedule()
        assert entity.rapid_recovery_active is False


@pytest.mark.asyncio
async def test_cost_estimates_h3_blended_supplemental_cost(
    hass: HomeAssistant,
) -> None:
    """Verify H3: multi-source supplemental cost is capacity-weighted blend, not min(active_costs)."""
    hass.states.async_set("sensor.outdoor_temp", "38.0")
    hass.states.async_set("sensor.ff_temp", "64.0")

    conf = {
        CONF_NAME: "Victorian",
        CONF_CONTROL_ENABLED: False,
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_TARIFFS: {
            CONF_ELECTRIC_COST_PER_KWH: 0.25,
            CONF_GAS_COST_PER_THERM: 1.88,
        },
        CONF_PRODUCERS: {
            "hp": {
                CONF_TYPE: "inverter_heat_pump",
                CONF_PROFILE: "generic/cold_climate_heat_pump.json",
                CONF_NOMINAL_BTU: 30000.0,
            },
            "alta150": {
                CONF_TYPE: "modulating_boiler",
                CONF_NOMINAL_BTU: 150000.0,
                CONF_FUEL_TYPE: "natural_gas",
                CONF_RESET_MODE: BoilerResetMode.DEMAND_RAMP.value,
            },
        },
        CONF_SPACES: [
            {
                CONF_ID: "first_floor",
                CONF_NAME: "First Floor",
                CONF_TEMP_SENSOR: "sensor.ff_temp",
                "floor_area_sqft": 900.0,
                "envelope_score": 4.0,
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "hp",
                        CONF_NOMINAL_BTU: 15000.0,
                    },
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "alta150",
                        CONF_ZONE_ID: "z1",
                    },
                ],
            }
        ],
    }

    manager = HvacFusionManager(hass, conf, entry_id="test_h3")
    await manager.async_init()
    space_entity = HvacFusionSpaceClimate(manager, conf[CONF_SPACES][0])
    space_entity.hass = hass
    space_entity.entity_id = "climate.first_floor_space"
    space_entity.async_write_ha_state = MagicMock()
    manager.register_space_entity("first_floor", space_entity)

    # Enable rapid recovery -> both HP and boiler active simultaneously
    await space_entity.async_set_rapid_recovery(
        enabled=True, duration_minutes=60, until_satisfied=True
    )

    s_dir = manager.last_plan.space_directives["first_floor"]
    assert s_dir.supplemental_active is True
    assert len(s_dir.active_delivery_unit_ids) == 2

    chosen = manager.cost_estimates["chosen_cost_per_hr"]
    fossil = manager.cost_estimates["fossil_fuel_baseline_cost_per_hr"]
    hp = manager.cost_estimates["heat_pump_baseline_cost_per_hr"]
    assert chosen is not None and fossil is not None and hp is not None
    lo, hi = min(fossil, hp), max(fossil, hp)
    # Blended cost must lie strictly between the two single-source baselines (not equal min)
    assert lo < chosen < hi


@pytest.mark.asyncio
async def test_dispatch_m3_shared_zone_primary_target_not_overwritten_by_secondary(
    hass: HomeAssistant,
) -> None:
    """Verify M3: shared hydronic thermostat receives PRIMARY's target once, not SECONDARY's fallback."""
    hass.states.async_set("sensor.outdoor_temp", "10.0")
    hass.states.async_set("sensor.pbr_temp", "65.0")
    hass.states.async_set("sensor.guest_temp", "70.0")
    hass.states.async_set("climate.z2_boiler", "off", {"temperature": 65.0})

    conf = {
        CONF_NAME: "Victorian",
        CONF_CONTROL_ENABLED: True,
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_TARIFFS: {
            CONF_ELECTRIC_COST_PER_KWH: 0.25,
            CONF_GAS_COST_PER_THERM: 1.88,
        },
        CONF_PRODUCERS: {
            "alta150": {
                CONF_TYPE: "modulating_boiler",
                CONF_NOMINAL_BTU: 150000.0,
                CONF_FUEL_TYPE: "natural_gas",
                CONF_RESET_MODE: BoilerResetMode.DEMAND_RAMP.value,
            },
        },
        CONF_SPACES: [
            {
                CONF_ID: "primary_br",
                CONF_NAME: "Primary Bedroom",
                CONF_TEMP_SENSOR: "sensor.pbr_temp",
                CONF_SHARED_BOILER_ROLE: "primary",
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "alta150",
                        CONF_ENTITY_ID: "climate.z2_boiler",
                        CONF_ZONE_ID: "z2",
                    }
                ],
            },
            {
                CONF_ID: "guest_room",
                CONF_NAME: "Guest Room",
                CONF_TEMP_SENSOR: "sensor.guest_temp",
                CONF_SHARED_BOILER_ROLE: "secondary",
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "alta150",
                        CONF_ENTITY_ID: "climate.z2_boiler",
                        CONF_ZONE_ID: "z2",
                    }
                ],
            },
        ],
    }

    manager = HvacFusionManager(hass, conf, entry_id="test_m3")
    await manager.async_init()

    pbr_ent = HvacFusionSpaceClimate(manager, conf[CONF_SPACES][0])
    pbr_ent.hass = hass
    pbr_ent._target_temp_low = 71.0
    pbr_ent.async_write_ha_state = MagicMock()
    manager.register_space_entity("primary_br", pbr_ent)

    guest_ent = HvacFusionSpaceClimate(manager, conf[CONF_SPACES][1])
    guest_ent.hass = hass
    guest_ent._target_temp_low = 66.0
    guest_ent.async_write_ha_state = MagicMock()
    manager.register_space_entity("guest_room", guest_ent)

    temp_calls: list[dict] = []

    async def handle_set_mode(call):
        pass

    async def handle_set_temp(call):
        temp_calls.append(dict(call.data))

    hass.services.async_register("climate", "set_hvac_mode", handle_set_mode)
    hass.services.async_register("climate", "set_temperature", handle_set_temp)

    await manager.async_evaluate()

    z2_temp_calls = [c for c in temp_calls if c.get("entity_id") == "climate.z2_boiler"]
    assert len(z2_temp_calls) == 1
    assert z2_temp_calls[0]["temperature"] == 71.0


def test_topology_m4_defensive_parsing_and_m5_condensing_state_str() -> None:
    """Verify M4 (safe numeric parsing, standalone design_gpm, exponent) and M5 (str condensing state)."""
    hass = MagicMock(spec=HomeAssistant)
    conf = {
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_TARIFFS: {CONF_ELECTRIC_COST_PER_KWH: 0.25, CONF_GAS_COST_PER_THERM: 1.88},
        CONF_PRODUCERS: {
            "alta150": {
                CONF_TYPE: "modulating_boiler",
                CONF_NOMINAL_BTU: 150000.0,
                CONF_PRIMARY_FLOW_GPM: None,
                CONF_DEMAND_RAMP_BASE_TEMP_F: "not_a_number",
                CONF_RESET_MODE: "bogus_mode",
            },
        },
        CONF_SPACES: [
            {
                CONF_ID: "first_floor",
                CONF_NAME: "First Floor",
                CONF_LOAD_FACTOR: None,
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "alta150",
                        CONF_ZONE_ID: "z1",
                        CONF_DESIGN_GPM: 5.5,
                    }
                ],
            },
            {
                CONF_ID: "custom_room",
                CONF_NAME: "Custom Room",
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "alta150",
                        CONF_ZONE_ID: "z4",
                        CONF_HYDRONIC_ELEMENTS: [
                            {
                                "emitter_type": "fin_tube_baseboard",
                                "length_ft": 25.0,
                                "exponent": 1.4,
                            }
                        ],
                    }
                ],
            },
        ],
    }

    manager = HvacFusionManager(hass, conf)
    topo = manager._build_topology()
    alta = topo.get_producer("alta150")
    assert alta.primary_flow_gpm == 12.0
    assert alta.demand_ramp_base_temp_f == 135.0
    assert alta.reset_mode == BoilerResetMode.FIXED

    ff = next(s for s in topo.spaces if s.id == "first_floor")
    assert ff.load_factor == 1.0
    # Standalone CONF_DESIGN_GPM overrides generic default without needing CONF_HYDRONIC_ELEMENTS
    assert ff.emitters[0].design_gpm == 5.5

    custom = next(s for s in topo.spaces if s.id == "custom_room")
    assert custom.emitters[0].elements[0].exponent == 1.4

    # M5: boiler_condensing_state returns plain string value, not "CondensingState.DRY"
    manager.topology = topo
    manager.last_plan = MagicMock()
    manager.last_plan.diagnostics = MagicMock()
    manager.last_plan.diagnostics.boiler_condensing_states = {
        "alta150": CondensingState.DRY
    }
    assert manager.boiler_condensing_state == "dry"
    assert isinstance(manager.boiler_condensing_state, str)


def test_h1_estimate_emitter_capacity_btu_fallback_supply_temperature() -> None:
    """Verify H1: _estimate_emitter_capacity_btu calls estimate_supply_temperature when p_dir is None."""
    hass = MagicMock(spec=HomeAssistant)
    conf = {
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_TARIFFS: {CONF_ELECTRIC_COST_PER_KWH: 0.25, CONF_GAS_COST_PER_THERM: 1.88},
        CONF_PRODUCERS: {
            "alta150": {
                CONF_TYPE: "modulating_boiler",
                CONF_NOMINAL_BTU: 150000.0,
            }
        },
        CONF_SPACES: [
            {
                CONF_ID: "first_floor",
                CONF_NAME: "First Floor",
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "alta150",
                        CONF_ZONE_ID: "z1",
                        CONF_HYDRONIC_ELEMENTS: [
                            {"emitter_type": "fin_tube_baseboard", "length_ft": 31.0}
                        ],
                    }
                ],
            }
        ],
    }
    manager = HvacFusionManager(hass, conf)
    topo = manager._build_topology()
    boiler = topo.get_producer("alta150")
    emitter = topo.spaces[0].emitters[0]

    cap = manager._estimate_emitter_capacity_btu(
        emitter=emitter,
        producer=boiler,
        outdoor_temp=35.0,
        room_temp=65.0,
        load_btu=10000.0,
        plan=None,
        call_minutes=20.0,
    )
    assert cap > 10000.0


@pytest.mark.asyncio
async def test_m1_partial_multizone_physical_telemetry_keeps_fallback(
    hass: HomeAssistant,
) -> None:
    """Verify M1: one OFF zone does not suppress fallback when another zone is heat without hvac_action."""
    hass.states.async_set("sensor.outdoor_temp", "18.0")
    hass.states.async_set("sensor.ff_temp", "62.0")
    hass.states.async_set("sensor.loft_temp", "70.0")
    hass.states.async_set("climate.z1_boiler", "heat", {"temperature": 68.0})
    hass.states.async_set("climate.z3_boiler", "off", {"temperature": 68.0})

    conf = {
        CONF_NAME: "Victorian",
        CONF_CONTROL_ENABLED: False,
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_TARIFFS: {
            CONF_ELECTRIC_COST_PER_KWH: 0.25,
            CONF_GAS_COST_PER_THERM: 1.88,
        },
        CONF_PRODUCERS: {
            "alta150": {
                CONF_TYPE: "modulating_boiler",
                CONF_NOMINAL_BTU: 150000.0,
            }
        },
        CONF_SPACES: [
            {
                CONF_ID: "first_floor",
                CONF_NAME: "First Floor",
                CONF_TEMP_SENSOR: "sensor.ff_temp",
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "alta150",
                        CONF_ENTITY_ID: "climate.z1_boiler",
                        CONF_ZONE_ID: "z1",
                    }
                ],
            },
            {
                CONF_ID: "loft",
                CONF_NAME: "Loft",
                CONF_TEMP_SENSOR: "sensor.loft_temp",
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "alta150",
                        CONF_ENTITY_ID: "climate.z3_boiler",
                        CONF_ZONE_ID: "z3",
                    }
                ],
            },
        ],
    }

    manager = HvacFusionManager(hass, conf, entry_id="test_m1")
    await manager.async_init()
    await manager.async_evaluate()
    assert "alta150" in manager._boiler_call_start_utc


@pytest.mark.asyncio
async def test_m5_rapid_recovery_service_cv_boolean_string_false(
    hass: HomeAssistant,
) -> None:
    """Verify M5: service call enabled='false' disables rapid recovery instead of enabling it."""
    manager = MagicMock(spec=HvacFusionManager)
    manager.hass = hass
    manager.async_evaluate = AsyncMock()
    manager.get_space_current_temp.return_value = 64.0
    manager.get_space_window_open.return_value = False
    manager.is_schedule_locked.return_value = False
    manager.emitter_entity_map = {}
    manager.last_plan = None

    entity = HvacFusionSpaceClimate(
        manager, {CONF_ID: "first_floor", CONF_NAME: "First Floor"}
    )
    entity.hass = hass
    entity.entity_id = "climate.first_floor_space"
    entity.async_write_ha_state = MagicMock()
    manager.space_entities = {"first_floor": entity}
    hass.data.setdefault(DOMAIN, {})["manager"] = manager
    async_register_services(hass)

    await entity.async_set_rapid_recovery(enabled=True, duration_minutes=60)
    assert entity.rapid_recovery_active is True

    await hass.services.async_call(
        DOMAIN,
        "rapid_recovery",
        {"entity_id": "climate.first_floor_space", "enabled": "false"},
        blocking=True,
    )
    assert entity.rapid_recovery_active is False
