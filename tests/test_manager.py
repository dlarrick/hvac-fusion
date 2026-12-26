"""Foundational integration tests for HVAC Fusion."""

from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.components.climate import HVACAction
from homeassistant.const import CONF_ENTITY_ID, CONF_ID, CONF_NAME
from homeassistant.core import HomeAssistant
from hvac_crossover import (
    HvacAction as LibHvacAction,
)
from hvac_crossover import (
    HvacMode as LibHvacMode,
)
from hvac_crossover import (
    SharedBoilerRole,
    SpaceDirective,
)

from custom_components.hvac_fusion import HvacFusionManager
from custom_components.hvac_fusion.climate import HvacFusionSpaceClimate
from custom_components.hvac_fusion.const import (
    CONF_CONTROL_ENABLED,
    CONF_ELECTRIC_COST_PER_KWH,
    CONF_EMITTERS,
    CONF_FUEL_TYPE,
    CONF_GAS_COST_PER_THERM,
    CONF_NOMINAL_BTU,
    CONF_OUTDOOR_TEMPERATURE_ENTITY,
    CONF_PRESETS,
    CONF_PRODUCER,
    CONF_PRODUCERS,
    CONF_PROFILE,
    CONF_SHARED_BOILER_ROLE,
    CONF_SPACES,
    CONF_TARIFFS,
    CONF_TEMP_SENSOR,
    CONF_TYPE,
)


def test_manager_build_topology():
    """Verify HvacFusionManager builds topology and tariffs from config."""
    hass = MagicMock(spec=HomeAssistant)
    hass.states = MagicMock()
    hass.services = MagicMock()
    conf = {
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_TARIFFS: {
            CONF_ELECTRIC_COST_PER_KWH: 0.25,
            CONF_GAS_COST_PER_THERM: 1.50,
        },
        CONF_PRODUCERS: {
            "boiler": {
                CONF_TYPE: "modulating_boiler",
                CONF_NOMINAL_BTU: 100000.0,
            }
        },
        CONF_SPACES: [
            {
                CONF_ID: "living_room",
                CONF_NAME: "Living Room",
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "boiler",
                        CONF_ENTITY_ID: "climate.lr_unit",
                        CONF_NOMINAL_BTU: 12000.0,
                    }
                ],
            }
        ],
    }
    manager = HvacFusionManager(hass, conf)
    topology = manager._build_topology()

    assert len(topology.producers) == 1
    assert topology.producers[0].id == "boiler"
    assert len(topology.spaces) == 1
    assert topology.spaces[0].id == "living_room"
    assert "living_room_boiler_0" in manager.emitter_entity_map


def test_space_climate_entity_action_mapping():
    """Verify that HvacFusionSpaceClimate maps underlying emitter actions and shows cycling attrs."""
    hass = MagicMock(spec=HomeAssistant)
    hass.states = MagicMock()
    hass.services = MagicMock()
    manager = MagicMock()
    manager.hass = hass
    manager.emitter_entity_map = {"living_room_hp_0": "climate.lr_mini"}
    manager._cycling_state = {"living_room_hp_0": True}
    manager.get_space_window_open.return_value = False

    space_conf = {
        CONF_ID: "living_room",
        CONF_NAME: "Living Room",
        CONF_EMITTERS: [],
    }

    entity = HvacFusionSpaceClimate(manager, space_conf)
    s_dir = SpaceDirective(
        space_id="living_room",
        action=LibHvacAction.HEATING,
        hvac_mode=LibHvacMode.HEAT,
        target_temp=68.0,
        active_delivery_unit_ids=["living_room_hp_0"],
    )
    entity.update_from_directive(s_dir, None)

    # Underlying physical climate is currently heating
    mock_state = MagicMock()
    mock_state.attributes = {"hvac_action": "heating"}
    hass.states.get.return_value = mock_state

    assert entity.hvac_action == HVACAction.HEATING
    assert "living_room_hp_0" in entity.extra_state_attributes["cycling_emitters"]
    assert entity.extra_state_attributes["phase"] == "plateau_maintenance"
    assert entity.extra_state_attributes["in_recovery"] is False


@pytest.mark.asyncio
async def test_space_climate_state_restoration():
    """Verify that HvacFusionSpaceClimate restores active preset and setpoints on restart."""
    hass = MagicMock(spec=HomeAssistant)
    hass.states = MagicMock()
    hass.services = MagicMock()
    manager = MagicMock()
    manager.hass = hass

    space_conf = {
        CONF_ID: "living_room",
        CONF_NAME: "Living Room",
        CONF_PRESETS: {
            "home": "schedule.lr_home",
            "away": "schedule.lr_away",
        },
        CONF_EMITTERS: [],
    }

    # Case 1: Restoring 'away' preset instead of defaulting to first preset ('home')
    entity = HvacFusionSpaceClimate(manager, space_conf)
    assert entity.preset_mode == "home"  # Initial before restore

    mock_last_state = MagicMock()
    mock_last_state.state = "heat_cool"
    mock_last_state.attributes = {
        "preset_mode": "away",
        "target_temp_low": 62.0,
        "target_temp_high": 78.0,
    }
    with (
        patch.object(entity, "async_get_last_state", return_value=mock_last_state),
        patch.object(entity, "async_update_from_schedule") as mock_update_sched,
    ):
        await entity.async_added_to_hass()
        assert entity.preset_mode == "away"
        assert entity.hvac_mode == "heat_cool"
        assert entity.native_target_temperature_low == 62.0
        assert entity.native_target_temperature_high == 78.0
        assert entity.native_target_temperature is None
        mock_update_sched.assert_called_once()

    # Case 2: Restoring 'manual' mode preserves custom setpoints without schedule override
    entity_manual = HvacFusionSpaceClimate(manager, space_conf)
    mock_last_manual = MagicMock()
    mock_last_manual.state = "heat"
    mock_last_manual.attributes = {
        "preset_mode": "manual",
        "target_temp_low": 65.0,
        "target_temp_high": 75.0,
        "temperature": 65.0,
    }
    with (
        patch.object(
            entity_manual, "async_get_last_state", return_value=mock_last_manual
        ),
        patch.object(
            entity_manual, "async_update_from_schedule"
        ) as mock_update_sched_manual,
    ):
        await entity_manual.async_added_to_hass()
        assert entity_manual.preset_mode == "manual"
        assert entity_manual.hvac_mode == "heat"
        assert entity_manual.native_target_temperature == 65.0
        assert entity_manual.native_target_temperature_low is None
        assert entity_manual.native_target_temperature_high is None
        # Schedule update should NOT be called for manual preset
        mock_update_sched_manual.assert_not_called()


def test_tariffs_sensor_with_static_fallback():
    """Verify that dynamic rate entity takes precedence, falling back to static rate if unavailable."""
    hass = MagicMock(spec=HomeAssistant)
    hass.states = MagicMock()
    hass.services = MagicMock()
    conf = {
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_TARIFFS: {
            CONF_ELECTRIC_COST_PER_KWH: 0.25,
            "electric_rate_sensor": "sensor.electric_rate",
            CONF_GAS_COST_PER_THERM: 1.50,
            "gas_rate_sensor": "input_number.gas_rate",
        },
        CONF_PRODUCERS: {},
        CONF_SPACES: [],
    }
    manager = HvacFusionManager(hass, conf)

    # 1. When sensors are available and numeric
    def mock_states_online(entity_id):
        s = MagicMock()
        if entity_id == "sensor.electric_rate":
            s.state = "0.38"
            return s
        if entity_id == "input_number.gas_rate":
            s.state = "1.95"
            return s
        return None

    hass.states.get = mock_states_online
    tariffs = manager.get_current_tariffs()
    assert tariffs.elec_cost_per_kwh == 0.38
    assert tariffs.gas_cost_per_therm == 1.95

    # 2. When electric sensor is unavailable and input_number is unknown -> fall back to static
    def mock_states_offline(entity_id):
        s = MagicMock()
        if entity_id == "sensor.electric_rate":
            s.state = "unavailable"
            return s
        if entity_id == "input_number.gas_rate":
            s.state = "unknown"
            return s
        return None

    hass.states.get = mock_states_offline
    tariffs_fallback = manager.get_current_tariffs()
    assert tariffs_fallback.elec_cost_per_kwh == 0.25
    assert tariffs_fallback.gas_cost_per_therm == 1.50

    # 3. When sensor returns None (not found) -> fall back to static
    hass.states.get = lambda _: None
    tariffs_missing = manager.get_current_tariffs()
    assert tariffs_missing.elec_cost_per_kwh == 0.25
    assert tariffs_missing.gas_cost_per_therm == 1.50


def test_manager_build_topology_shared_boiler_roles():
    """Verify primary and secondary shared boiler roles are parsed correctly."""
    hass = MagicMock(spec=HomeAssistant)
    hass.states = MagicMock()
    hass.services = MagicMock()
    conf = {
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_TARIFFS: {CONF_ELECTRIC_COST_PER_KWH: 0.25, CONF_GAS_COST_PER_THERM: 1.50},
        CONF_PRODUCERS: {
            "alta": {CONF_TYPE: "modulating_boiler", CONF_NOMINAL_BTU: 100000.0}
        },
        CONF_SPACES: [
            {
                CONF_ID: "primary_br",
                CONF_NAME: "Primary Bedroom",
                CONF_SHARED_BOILER_ROLE: "primary",
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "alta",
                        CONF_ENTITY_ID: "climate.second_floor",
                        "zone_id": "z2",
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
                        CONF_PRODUCER: "alta",
                        CONF_ENTITY_ID: "climate.second_floor",
                        "zone_id": "z2",
                    }
                ],
            },
        ],
    }
    manager = HvacFusionManager(hass, conf)
    topology = manager._build_topology()

    spaces = {s.id: s for s in topology.spaces}
    assert spaces["primary_br"].shared_boiler_role == SharedBoilerRole.PRIMARY
    assert spaces["guest_room"].shared_boiler_role == SharedBoilerRole.SECONDARY


def test_space_climate_naming():
    """Verify that climate entities are named with 'Space' suffix without duplication."""
    hass = MagicMock(spec=HomeAssistant)
    manager = MagicMock()
    manager.hass = hass

    # 1. Standard name gets 'Space' appended
    entity1 = HvacFusionSpaceClimate(
        manager,
        {CONF_ID: "living_room", CONF_NAME: "Living Room", CONF_EMITTERS: []},
    )
    assert entity1.name == "Living Room Space"
    assert entity1.unique_id == "hvac_fusion_living_room_space"

    # 2. Name already ending with 'space' does not get duplicate suffix
    entity2 = HvacFusionSpaceClimate(
        manager,
        {CONF_ID: "office_space", CONF_NAME: "Office Space", CONF_EMITTERS: []},
    )
    assert entity2.name == "Office Space"
    assert entity2.unique_id == "hvac_fusion_office_space_space"


def test_boiler_capacity_and_min_fire():
    """Verify boiler turndown ratio computes min_fire_btu from boiler nominal_btu."""
    from hvac_crossover.models.producers import ModulatingBoilerProducer

    hass = MagicMock(spec=HomeAssistant)
    conf = {
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_TARIFFS: {CONF_GAS_COST_PER_THERM: 1.50},
        CONF_PRODUCERS: {
            "boiler1": {
                CONF_TYPE: "modulating_boiler",
                CONF_PROFILE: "generic/modulating_condensing_boiler.json",
                CONF_NOMINAL_BTU: 120000.0,
            }
        },
        CONF_SPACES: [
            {
                CONF_ID: "living_room",
                CONF_NAME: "Living Room",
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "boiler1",
                        CONF_ENTITY_ID: "switch.lr_valve",
                    }
                ],
            },
        ],
    }
    manager = HvacFusionManager(hass, conf)
    topology = manager._build_topology()
    boiler = topology.producers[0]
    assert isinstance(boiler, ModulatingBoilerProducer)
    assert boiler.nominal_btu == 120000.0
    assert boiler.turndown_ratio == 4.0
    # Boiler physical min fire: 120,000 / 4.0 = 30,000 BTU
    assert boiler.min_fire_btu == 30000.0
    # Hydronic emitter does not have nominal_btu
    emitter = topology.spaces[0].emitters[0]
    assert not hasattr(emitter, "nominal_btu")


def test_heat_pump_capacity_and_derating():
    """Verify heat pump outdoor unit nominal_btu config and derate curve scaling."""
    from hvac_crossover.models.producers import InverterHeatPumpProducer

    hass = MagicMock(spec=HomeAssistant)
    conf = {
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_TARIFFS: {CONF_ELECTRIC_COST_PER_KWH: 0.25},
        CONF_PRODUCERS: {
            "hp1": {
                CONF_TYPE: "heat_pump",
                CONF_PROFILE: "generic/cold_climate_heat_pump.json",
                CONF_NOMINAL_BTU: 36000.0,
            }
        },
        CONF_SPACES: [
            {
                CONF_ID: "living_room",
                CONF_NAME: "Living Room",
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "hp1",
                        CONF_ENTITY_ID: "climate.lr_minisplit",
                        CONF_NOMINAL_BTU: 18000.0,
                    }
                ],
            },
        ],
    }
    manager = HvacFusionManager(hass, conf)
    topology = manager._build_topology()
    hp = topology.producers[0]
    assert isinstance(hp, InverterHeatPumpProducer)
    assert hp.nominal_btu == 36000.0
    assert hp.max_capacity_at(47.0) == 36000.0
    assert hp.max_capacity_at(17.0) == 27000.0  # 75% derate at 17°F
    assert hp.max_capacity_at(-4.0) == 18000.0  # 50% derate at -4°F
    assert hp.max_capacity_at(-10.0) == 0.0  # Below min operational temp
    # Mini-split head emitter retains its own head rating
    emitter = topology.spaces[0].emitters[0]
    assert emitter.nominal_btu == 18000.0


def test_space_climate_hvac_action_deadband_buffer_fallback(mock_hass):
    """Verify fallback hvac_action applies 0.5°F maintenance buffer when physical entity cannot report action."""
    from homeassistant.components.climate import HVACMode

    hass = mock_hass
    manager = MagicMock(spec=HvacFusionManager)
    manager.hass = hass
    manager.emitter_entity_map = {"emitter1": "climate.kumo_unit"}

    # Mock underlying state: state exists, but has NO hvac_action attribute (like hass-kumo)
    underlying_state = MagicMock()
    underlying_state.attributes = {}  # No hvac_action!
    hass.states.get.return_value = underlying_state

    space_conf = {CONF_ID: "living_room", CONF_NAME: "Living Room"}
    entity = HvacFusionSpaceClimate(manager, space_conf)
    entity._active_delivery_units = ["emitter1"]

    # 1. Heating mode with heat_to = 66.0
    entity._attr_hvac_mode = HVACMode.HEAT
    entity.get_comfort_bounds = MagicMock(return_value=(66.0, None))

    # At 66.2°F (< 66.0 + 0.5): plateau maintenance -> HEATING
    manager.get_space_current_temp.return_value = 66.2
    assert entity.hvac_action == HVACAction.HEATING

    # At 66.5°F (>= 66.0 + 0.5): satisfied inside deadband -> IDLE
    manager.get_space_current_temp.return_value = 66.5
    assert entity.hvac_action == HVACAction.IDLE

    # 2. Cooling mode with cool_to = 77.0
    entity._attr_hvac_mode = HVACMode.COOL
    entity.get_comfort_bounds = MagicMock(return_value=(None, 77.0))

    # At 76.8°F (> 77.0 - 0.5): plateau maintenance -> COOLING
    manager.get_space_current_temp.return_value = 76.8
    assert entity.hvac_action == HVACAction.COOLING

    # At 76.5°F (<= 77.0 - 0.5): satisfied inside deadband -> IDLE
    manager.get_space_current_temp.return_value = 76.5
    assert entity.hvac_action == HVACAction.IDLE

    # 3. No active delivery units (e.g., vetoed shared zone / lockout / OFF directive):
    # must NEVER fabricate HEATING via the sensor-buffer fallback.
    entity._attr_hvac_mode = HVACMode.HEAT_COOL
    entity.get_comfort_bounds = MagicMock(return_value=(64.0, 77.0))
    manager.get_space_current_temp.return_value = 64.1
    entity._active_delivery_units = []
    entity._attr_hvac_action = HVACAction.OFF
    assert entity.hvac_action == HVACAction.OFF

    # 4. Physical emitter explicitly reports hvac_action="off" -> IDLE, not HEATING
    entity._active_delivery_units = ["emitter1"]
    underlying_state.attributes = {"hvac_action": "off"}
    assert entity.hvac_action == HVACAction.IDLE


def test_space_climate_economic_crossover_temp_attribute():
    """Verify HvacFusionSpaceClimate exposes per-space economic_crossover_temp from diagnostics."""
    hass = MagicMock(spec=HomeAssistant)
    manager = MagicMock(spec=HvacFusionManager)
    manager.hass = hass
    manager.coordinator = None
    manager.get_space_current_temp.return_value = 68.0
    manager.get_space_window_open.return_value = False
    manager.is_schedule_locked.return_value = False

    plan = MagicMock()
    plan.diagnostics = MagicMock()
    plan.diagnostics.space_crossover_temps = {"living_room": 32.3}
    manager.last_plan = plan

    space_conf = {CONF_ID: "living_room", CONF_NAME: "Living Room"}
    entity = HvacFusionSpaceClimate(manager, space_conf)
    assert entity.extra_state_attributes["economic_crossover_temp"] == 32.3

    # Space without dual-fuel crossover returns None
    other_entity = HvacFusionSpaceClimate(
        manager, {CONF_ID: "guest_room", CONF_NAME: "Guest Room"}
    )
    assert other_entity.extra_state_attributes["economic_crossover_temp"] is None


def test_build_topology_envelope_score_and_thermal_mass():
    """Verify _build_topology propagates envelope_score and thermal_mass into Space."""
    hass = MagicMock(spec=HomeAssistant)
    conf = {
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_TARIFFS: {},
        CONF_PRODUCERS: {},
        CONF_SPACES: [
            {
                CONF_ID: "passive_room",
                CONF_NAME: "Passive Room",
                "floor_area_sqft": 100.0,
                "ceiling_height_ft": 10.0,
                "envelope_score": 10,
                "thermal_mass": 5,
                CONF_EMITTERS: [],
            },
        ],
    }
    manager = HvacFusionManager(hass, conf)
    topology = manager._build_topology()
    space = topology.spaces[0]
    assert space.envelope_score == 10.0
    assert space.thermal_mass == 5
    assert abs(space.ua_factor - 6.0) < 0.01
    assert abs(space.thermal_capacitance_btu_per_f - (1000.0 * 0.018 * 48.0)) < 0.01


@pytest.mark.asyncio
async def test_advisory_only_space_and_emitters_without_entity_id():
    """Spaces and emitters without entity_id still compute space-aware crossover without actuation errors."""
    hass = MagicMock(spec=HomeAssistant)
    hass.states = MagicMock()
    hass.services = MagicMock()
    hass.services.async_call = AsyncMock()
    hass.async_add_executor_job = AsyncMock(side_effect=lambda fn, *args: fn(*args))

    def mock_state_get(entity_id):
        state = MagicMock()
        if entity_id == "sensor.outdoor_temp":
            state.state = "35.0"
        elif entity_id == "sensor.living_room_temp":
            state.state = "66.0"
        else:
            return None
        state.attributes = {}
        return state

    hass.states.get = mock_state_get

    conf = {
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_CONTROL_ENABLED: True,  # Even with control enabled, missing entity_id must not error
        CONF_TARIFFS: {
            "electric_cost_per_kwh": 0.25,
            "gas_cost_per_therm": 1.50,
        },
        CONF_PRODUCERS: {
            "hp1": {
                CONF_NAME: "Heat Pump",
                CONF_TYPE: "heat_pump",
                CONF_PROFILE: "generic/cold_climate_heat_pump.json",
            },
            "boiler1": {
                CONF_NAME: "Boiler",
                CONF_TYPE: "boiler",
                CONF_FUEL_TYPE: "natural_gas",
                CONF_PROFILE: "generic/modulating_condensing_boiler.json",
            },
        },
        CONF_SPACES: [
            {
                CONF_ID: "living_room",
                CONF_NAME: "Living Room",
                CONF_TEMP_SENSOR: "sensor.living_room_temp",
                "floor_area_sqft": 450.0,
                "ceiling_height_ft": 9.0,
                "envelope_score": 4,
                "thermal_mass": 3,
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "hp1",
                        "nominal_btu": 12000.0,
                    },
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "boiler1",
                        "zone_id": "z1",
                        "hydronic_type": "fin_tube_baseboard",
                    },
                ],
            }
        ],
    }

    manager = HvacFusionManager(hass, conf)
    await manager.async_init()

    assert manager.emitter_entity_map == {}
    assert len(manager.topology.spaces) == 1
    assert len(manager.topology.spaces[0].emitters) == 2

    await manager.async_evaluate()

    assert manager.last_plan is not None
    assert "living_room" in manager.last_plan.diagnostics.space_crossover_temps
    assert manager.economic_crossover_temperature is not None
    hass.services.async_call.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("producer_id", "producer_conf", "emitter_conf", "entity_id"),
    [
        (
            "hp1",
            {
                CONF_NAME: "Heat Pump",
                CONF_TYPE: "heat_pump",
                CONF_PROFILE: "generic/cold_climate_heat_pump.json",
            },
            {
                CONF_TYPE: "mini_split",
                CONF_PRODUCER: "hp1",
                "entity_id": "climate.lr_head",
                "nominal_btu": 12000.0,
            },
            "climate.lr_head",
        ),
        (
            "boiler1",
            {
                CONF_NAME: "Boiler",
                CONF_TYPE: "boiler",
                CONF_FUEL_TYPE: "natural_gas",
                CONF_PROFILE: "generic/modulating_condensing_boiler.json",
            },
            {
                CONF_TYPE: "hydronic",
                CONF_PRODUCER: "boiler1",
                CONF_ENTITY_ID: "climate.lr_bb",
                "zone_id": "z1",
                "hydronic_type": "fin_tube_baseboard",
            },
            "climate.lr_bb",
        ),
    ],
)
async def test_single_producer_only_evaluation_and_cost_estimates(
    producer_id, producer_conf, emitter_conf, entity_id
):
    """Single-producer setups (HP-only or boiler-only) evaluate, actuate, and estimate cost."""
    hass = MagicMock(spec=HomeAssistant)
    hass.states = MagicMock()
    hass.services = MagicMock()
    hass.services.async_call = AsyncMock()
    hass.async_add_executor_job = AsyncMock(side_effect=lambda fn, *args: fn(*args))

    def mock_state_get(eid):
        state = MagicMock()
        if eid == "sensor.outdoor_temp":
            state.state = "35.0"
            state.attributes = {}
        elif eid == "sensor.living_room_temp":
            state.state = "65.0"
            state.attributes = {}
        elif eid == entity_id:
            state.state = "off"
            state.attributes = {"min_temp": 50.0, "max_temp": 85.0}
        else:
            return None
        return state

    hass.states.get = mock_state_get

    conf = {
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_CONTROL_ENABLED: True,
        CONF_TARIFFS: {
            "electric_cost_per_kwh": 0.25,
            "gas_cost_per_therm": 1.50,
        },
        CONF_PRODUCERS: {producer_id: producer_conf},
        CONF_SPACES: [
            {
                CONF_ID: "living_room",
                CONF_NAME: "Living Room",
                CONF_TEMP_SENSOR: "sensor.living_room_temp",
                "floor_area_sqft": 450.0,
                "ceiling_height_ft": 9.0,
                "envelope_score": 4,
                "thermal_mass": 3,
                CONF_EMITTERS: [emitter_conf],
            }
        ],
    }

    manager = HvacFusionManager(hass, conf)
    await manager.async_init()
    await manager.async_evaluate()

    assert manager.last_plan is not None
    assert manager.economic_crossover_temperature is None
    assert manager.last_plan.space_directives[
        "living_room"
    ].active_delivery_unit_ids == [f"living_room_{producer_id}_0"]
    assert manager.cost_estimates["chosen_cost_per_hr"] is not None
    assert manager.cost_estimates["chosen_cost_per_hr"] > 0
    assert hass.services.async_call.called


@pytest.mark.asyncio
async def test_heating_only_space_omits_cool_and_heat_cool_modes():
    """Spaces without cooling emitters omit COOL and HEAT_COOL from hvac_modes."""
    hass = MagicMock(spec=HomeAssistant)
    hass.states = MagicMock()
    hass.services = MagicMock()
    manager = MagicMock()
    manager.hass = hass

    heating_only_conf = {
        CONF_ID: "den",
        CONF_NAME: "Den",
        CONF_PRESETS: {"home": "schedule.den_home"},
        CONF_EMITTERS: [
            {CONF_TYPE: "hydronic", CONF_PRODUCER: "boiler1", "zone_id": "z1"}
        ],
    }
    entity = HvacFusionSpaceClimate(manager, heating_only_conf)
    entity.async_write_ha_state = MagicMock()

    assert entity.hvac_modes == ["heat", "off"]
    assert entity.hvac_mode == "heat"

    # Schedule 'heat_cool' block maps to 'heat'; 'cool' block maps to 'off'
    sched_state = MagicMock()
    sched_state.state = "on"
    sched_state.attributes = {
        "data": {"hvac_mode": "heat_cool", "heat_to": 68, "cool_to": 74}
    }
    hass.states.get = MagicMock(return_value=sched_state)
    await entity.async_update_from_schedule()
    assert entity.hvac_mode == "heat"

    sched_state.attributes = {"data": {"hvac_mode": "cool", "cool_to": 74}}
    await entity.async_update_from_schedule()
    assert entity.hvac_mode == "off"

    # Space with a mini_split emitter keeps all 4 modes
    cooling_conf = {
        CONF_ID: "loft",
        CONF_NAME: "Loft",
        CONF_EMITTERS: [{CONF_TYPE: "mini_split", CONF_PRODUCER: "hp1"}],
    }
    cool_entity = HvacFusionSpaceClimate(manager, cooling_conf)
    assert cool_entity.hvac_modes == ["heat_cool", "heat", "cool", "off"]
    assert cool_entity.hvac_mode == "heat_cool"


@pytest.mark.asyncio
async def test_register_space_preset_and_restart_restore(hass: HomeAssistant) -> None:
    """Verify hvac_fusion.register_space_preset attaches preset and restores pending Butler preset."""
    from homeassistant.core import State

    from custom_components.hvac_fusion import (
        DOMAIN,
        HvacFusionManager,
        async_register_services,
    )
    from custom_components.hvac_fusion.climate import HvacFusionSpaceClimate

    conf = {
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_TARIFFS: {CONF_ELECTRIC_COST_PER_KWH: 0.20},
        CONF_PRODUCERS: {},
        CONF_SPACES: [
            {
                CONF_ID: "living_room",
                CONF_NAME: "Living Room",
                CONF_TEMP_SENSOR: "sensor.living_room_temp",
                CONF_PRESETS: {"Baseline": "schedule.lr_baseline"},
                CONF_EMITTERS: [],
            }
        ],
    }

    manager = HvacFusionManager(hass, conf, entry_id="test_reg_preset")
    await manager.async_init()
    manager.async_evaluate = AsyncMock()
    hass.data.setdefault(DOMAIN, {})["manager"] = manager
    async_register_services(hass)

    entity = HvacFusionSpaceClimate(manager, conf[CONF_SPACES][0])
    entity.hass = hass
    entity.entity_id = "climate.living_room_space"
    entity.async_write_ha_state = MagicMock()
    entity.async_get_last_state = AsyncMock(
        return_value=State(
            "climate.living_room_space",
            "heat_cool",
            {"preset_mode": "Butler"},
        )
    )
    entity.async_get_last_extra_data = AsyncMock(return_value=None)
    manager.register_space_entity("living_room", entity)

    # Simulate startup before hvac_butler registers "Butler"
    await entity.async_added_to_hass()
    assert entity.preset_mode == "Baseline"
    assert "Butler" not in entity.preset_modes

    # Now hvac_butler calls hvac_fusion.register_space_preset
    hass.states.async_set(
        "schedule.living_room_butler",
        "on",
        {"data": {"hvac_mode": "heat_cool", "heat_to": 69, "cool_to": 75}},
    )
    await hass.services.async_call(
        DOMAIN,
        "register_space_preset",
        {
            "entity_id": "climate.living_room_space",
            "preset_name": "Butler",
            "schedule_entity": "schedule.living_room_butler",
        },
        blocking=True,
    )

    assert "Butler" in entity.preset_modes
    assert (
        entity.extra_state_attributes["presets"]["Butler"]
        == "schedule.living_room_butler"
    )
    assert entity.preset_mode == "Butler"
    assert entity.native_target_temperature_low == 69.0
    assert "schedule.living_room_butler" in manager.schedule_entities

    # Now unregister "Butler" -> falls back to "Baseline" and cleans up listener
    await hass.services.async_call(
        DOMAIN,
        "unregister_space_preset",
        {
            "entity_id": "climate.living_room_space",
            "preset_name": "Butler",
        },
        blocking=True,
    )
    assert "Butler" not in entity.preset_modes
    assert "Butler" not in entity.extra_state_attributes["presets"]
    assert entity.preset_mode == "Baseline"
    assert "schedule.living_room_butler" not in manager.schedule_entities
    assert manager._dynamic_schedule_unsubs == {}
    assert hass.data[DOMAIN].get("dynamic_presets", {}) == {}


@pytest.mark.asyncio
async def test_dynamic_space_preset_survives_config_entry_reload(
    hass: HomeAssistant,
) -> None:
    """Verify runtime-registered presets (e.g. Butler) survive an in-place hvac_fusion reload."""
    from unittest.mock import patch

    from pytest_homeassistant.common import MockConfigEntry

    from custom_components.hvac_fusion import DOMAIN

    hass.states.async_set("sensor.outdoor_temp", "35.0")
    hass.states.async_set("sensor.living_room_temp", "68.0")
    hass.states.async_set(
        "schedule.lr_baseline",
        "on",
        {"data": {"hvac_mode": "heat_cool", "heat_to": 67, "cool_to": 74}},
    )
    hass.states.async_set(
        "schedule.living_room_butler",
        "on",
        {"data": {"hvac_mode": "heat_cool", "heat_to": 69, "cool_to": 75}},
    )

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="HVAC Fusion",
        data={
            CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
            CONF_TARIFFS: {CONF_ELECTRIC_COST_PER_KWH: 0.20},
            CONF_PRODUCERS: {},
            CONF_SPACES: [
                {
                    CONF_ID: "living_room",
                    CONF_NAME: "Living Room",
                    CONF_TEMP_SENSOR: "sensor.living_room_temp",
                    CONF_PRESETS: {"Baseline": "schedule.lr_baseline"},
                    CONF_EMITTERS: [],
                }
            ],
        },
        options={},
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.hvac_fusion.frontend_loader.async_register_frontend",
        new=AsyncMock(),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        # Register "Butler" dynamically via service
        await hass.services.async_call(
            DOMAIN,
            "register_space_preset",
            {
                "entity_id": "climate.living_room_space",
                "preset_name": "Butler",
                "schedule_entity": "schedule.living_room_butler",
            },
            blocking=True,
        )
        manager_before = hass.data[DOMAIN]["manager"]
        entity_before = manager_before.space_entities["living_room"]
        await entity_before.async_set_preset_mode("Butler")
        assert "Butler" in entity_before.preset_modes
        assert entity_before.preset_mode == "Butler"

        # Simulate an in-place Options Flow reload
        assert await hass.config_entries.async_reload(entry.entry_id)
        await hass.async_block_till_done()

        manager_after = hass.data[DOMAIN]["manager"]
        entity_after = manager_after.space_entities["living_room"]
        assert "Butler" in entity_after.preset_modes
        assert (
            entity_after.extra_state_attributes["presets"]["Butler"]
            == "schedule.living_room_butler"
        )
        assert "schedule.living_room_butler" in manager_after.schedule_entities

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_window_sensor_change_triggers_immediate_evaluation(
    hass: HomeAssistant,
) -> None:
    """Verify opening/closing a configured window_sensor immediately triggers evaluation."""
    from unittest.mock import patch

    from pytest_homeassistant.common import MockConfigEntry

    from custom_components.hvac_fusion import DOMAIN
    from custom_components.hvac_fusion.const import CONF_WINDOW_SENSOR

    hass.states.async_set("sensor.outdoor_temp", "35.0")
    hass.states.async_set("sensor.bedroom_temp", "65.0")
    hass.states.async_set("binary_sensor.bedroom_windows", "on")

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="HVAC Fusion",
        data={
            CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
            CONF_TARIFFS: {CONF_ELECTRIC_COST_PER_KWH: 0.20},
            CONF_PRODUCERS: {},
            CONF_SPACES: [
                {
                    CONF_ID: "primary_bedroom",
                    CONF_NAME: "Primary Bedroom",
                    CONF_TEMP_SENSOR: "sensor.bedroom_temp",
                    CONF_WINDOW_SENSOR: "binary_sensor.bedroom_windows",
                    CONF_PRESETS: {},
                    CONF_EMITTERS: [],
                }
            ],
        },
        options={},
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.hvac_fusion.frontend_loader.async_register_frontend",
        new=AsyncMock(),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        manager = hass.data[DOMAIN]["manager"]
        manager.async_evaluate = AsyncMock()

        # Closing the window sensor should trigger immediate evaluation
        hass.states.async_set("binary_sensor.bedroom_windows", "off")
        await hass.async_block_till_done()
        manager.async_evaluate.assert_awaited_once()

        # Unavailable state should be ignored
        manager.async_evaluate.reset_mock()
        hass.states.async_set("binary_sensor.bedroom_windows", "unavailable")
        await hass.async_block_till_done()
        manager.async_evaluate.assert_not_awaited()

        # Re-opening should trigger immediate evaluation again
        hass.states.async_set("binary_sensor.bedroom_windows", "on")
        await hass.async_block_till_done()
        manager.async_evaluate.assert_awaited_once()

        assert await hass.config_entries.async_unload(entry.entry_id)
        await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_unload_after_started_event_logs_no_unknown_listener_error(
    hass: HomeAssistant, caplog: pytest.LogCaptureFixture
) -> None:
    """Unloading after EVENT_HOMEASSISTANT_STARTED must not log unknown listener errors."""
    import logging
    from unittest.mock import patch

    from homeassistant.const import EVENT_HOMEASSISTANT_STARTED
    from homeassistant.core import CoreState
    from pytest_homeassistant.common import MockConfigEntry

    from custom_components.hvac_fusion import DOMAIN

    hass.states.async_set("sensor.outdoor_temp", "35.0")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="HVAC Fusion",
        data={
            CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
            CONF_TARIFFS: {CONF_ELECTRIC_COST_PER_KWH: 0.20},
            CONF_PRODUCERS: {},
            CONF_SPACES: [],
        },
        options={},
    )
    entry.add_to_hass(hass)

    prev_state = hass.state
    try:
        with (
            patch(
                "custom_components.hvac_fusion.frontend_loader.async_register_frontend",
                new=AsyncMock(),
            ),
            caplog.at_level(logging.ERROR, logger="homeassistant.core"),
        ):
            # Case 1: Setup during boot -> EVENT_HOMEASSISTANT_STARTED fires -> unload
            hass.state = CoreState.starting
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()

            hass.state = CoreState.running
            hass.bus.async_fire(EVENT_HOMEASSISTANT_STARTED)
            await hass.async_block_till_done()

            assert await hass.config_entries.async_unload(entry.entry_id)
            await hass.async_block_till_done()

            # Case 2: Setup during boot -> unload BEFORE EVENT_HOMEASSISTANT_STARTED fires
            hass.state = CoreState.starting
            assert await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()
            assert await hass.config_entries.async_unload(entry.entry_id)
            await hass.async_block_till_done()

        assert "Unable to remove unknown job listener" not in caplog.text
    finally:
        hass.state = prev_state


def test_window_sensor_entities_and_schedule_end_of_day_normalization(mock_hass):
    """window_sensor_entities tracks spaces_config and schedule_io normalizes 23:59:59."""
    from datetime import time as dt_time

    from custom_components.hvac_fusion.boiler_tracker import BoilerCallTracker
    from custom_components.hvac_fusion.schedule_io import _normalize_raw_blocks

    conf = {
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_TARIFFS: {},
        CONF_PRODUCERS: {},
        CONF_SPACES: [
            {
                CONF_ID: "lr",
                CONF_NAME: "Living Room",
                "window_sensor": "binary_sensor.lr_win",
            },
            {CONF_ID: "br", CONF_NAME: "Bedroom"},
        ],
    }
    manager = HvacFusionManager(mock_hass, conf)
    assert manager.window_sensor_entities == ["binary_sensor.lr_win"]

    # Mutating conf[CONF_SPACES] dynamically reflects in window_sensor_entities
    manager.conf[CONF_SPACES].append(
        {CONF_ID: "den", CONF_NAME: "Den", "window_sensor": "binary_sensor.den_win"}
    )
    assert manager.window_sensor_entities == [
        "binary_sensor.lr_win",
        "binary_sensor.den_win",
    ]

    # schedule_io normalizes 23:59:59 / 23:59:59.999999 to "24:00:00"
    raw_week = {
        "monday": [
            {
                "from": dt_time(0, 0, 0),
                "to": dt_time(23, 59, 59, 999999),
                "data": {"hvac_mode": "heat", "heat_to": 68.0},
            }
        ]
    }
    normalized = _normalize_raw_blocks(raw_week)
    assert normalized["monday"][0]["from"] == "00:00:00"
    assert normalized["monday"][0]["to"] == "24:00:00"

    # BoilerCallTracker tracks elapsed call minutes cleanly
    from datetime import UTC, datetime

    tracker = BoilerCallTracker(mock_hass)
    assert tracker.get_call_minutes(datetime.now(UTC)) == {}
