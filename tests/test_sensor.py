"""Tests for HVAC Fusion diagnostic sensors."""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.const import (
    CONF_ID,
    CONF_NAME,
)
from homeassistant.core import HomeAssistant, State
from pytest_homeassistant.common import MockConfigEntry

from custom_components.hvac_fusion import (
    DOMAIN,
    HvacFusionManager,
)
from custom_components.hvac_fusion.const import (
    CONF_CONTROL_ENABLED,
    CONF_ELECTRIC_COST_PER_KWH,
    CONF_EMITTERS,
    CONF_FUEL_TYPE,
    CONF_GAS_COST_PER_THERM,
    CONF_NOMINAL_BTU,
    CONF_OUTDOOR_TEMPERATURE_ENTITY,
    CONF_PRODUCER,
    CONF_PRODUCERS,
    CONF_PROFILE,
    CONF_PROPANE_COST_PER_GAL,
    CONF_SPACES,
    CONF_TARIFFS,
    CONF_TEMP_SENSOR,
    CONF_TYPE,
)
from custom_components.hvac_fusion.sensor import (
    HvacFusionEconomicCrossoverTemperatureSensor,
    HvacFusionEstimatedCostRateSensor,
    HvacFusionEstimatedSavingsSensor,
    HvacFusionProducerSensor,
    _build_cost_sensors,
)


@pytest.mark.asyncio
async def test_sensors_without_producers(hass: HomeAssistant) -> None:
    """Test sensors report None when no producers are configured."""
    conf = {
        CONF_NAME: "HVAC Fusion Coordinator",
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temperature",
        CONF_TARIFFS: {
            CONF_ELECTRIC_COST_PER_KWH: 0.25,
            CONF_GAS_COST_PER_THERM: 1.80,
        },
    }
    manager = HvacFusionManager(hass, conf, entry_id="test_coordinator")
    await manager.async_init()

    xover_sensor = HvacFusionEconomicCrossoverTemperatureSensor(manager)

    assert xover_sensor.native_value is None
    assert xover_sensor.extra_state_attributes["heat_pump"] is None
    assert xover_sensor.extra_state_attributes["auxiliary_producer"] is None
    assert xover_sensor.extra_state_attributes["break_even_cop"] is None


@pytest.mark.asyncio
async def test_sensors_with_gas_boiler_and_heat_pump(hass: HomeAssistant) -> None:
    """Test crossover temperature, break-even COP attribute, and producer status sensors."""
    conf = {
        CONF_NAME: "Victorian Coordinator",
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_TARIFFS: {
            CONF_ELECTRIC_COST_PER_KWH: 0.25,
            CONF_GAS_COST_PER_THERM: 1.88,
        },
        CONF_PRODUCERS: {
            "boiler": {
                CONF_TYPE: "modulating_boiler",
                CONF_NOMINAL_BTU: 150000.0,
                CONF_FUEL_TYPE: "natural_gas",
            },
            "hp": {
                CONF_TYPE: "inverter_heat_pump",
                CONF_PROFILE: "generic/cold_climate_heat_pump.json",
            },
        },
    }
    manager = HvacFusionManager(hass, conf, entry_id="test_coordinator")
    await manager.async_init()

    xover_sensor = HvacFusionEconomicCrossoverTemperatureSensor(manager)
    producers_by_id = {p.id: p for p in manager.topology.producers}
    hp_sensor = HvacFusionProducerSensor(manager, producers_by_id["hp"])
    boiler_sensor = HvacFusionProducerSensor(manager, producers_by_id["boiler"])

    xover = xover_sensor.native_value
    assert xover is not None
    assert isinstance(xover, float)
    assert 20.0 < xover < 60.0

    cop = xover_sensor.extra_state_attributes["break_even_cop"]
    assert cop is not None
    assert isinstance(cop, float)
    assert 2.0 < cop < 5.0
    assert xover_sensor.extra_state_attributes["heat_pump"] == "hp"
    assert xover_sensor.extra_state_attributes["auxiliary_producer"] == "boiler"

    # Producer status sensors
    assert hp_sensor.native_value == "idle"
    assert hp_sensor.extra_state_attributes["producer_type"] == "inverter_heat_pump"
    assert hp_sensor.extra_state_attributes["nominal_capacity_btu"] == 24000.0

    assert boiler_sensor.native_value == "idle"
    assert boiler_sensor.extra_state_attributes["producer_type"] == "modulating_boiler"
    assert boiler_sensor.extra_state_attributes["fuel_type"] == "natural_gas"
    assert boiler_sensor.extra_state_attributes["nominal_capacity_btu"] == 150000.0


@pytest.mark.asyncio
async def test_sensors_with_propane_boiler(hass: HomeAssistant) -> None:
    """Test break-even COP attribute calculation and producer sensor with propane tariff."""
    conf = {
        CONF_NAME: "Propane Home",
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_TARIFFS: {
            CONF_ELECTRIC_COST_PER_KWH: 0.28,
            CONF_PROPANE_COST_PER_GAL: 3.60,
        },
        CONF_PRODUCERS: {
            "boiler": {
                CONF_TYPE: "modulating_boiler",
                CONF_NOMINAL_BTU: 140000.0,
                CONF_FUEL_TYPE: "propane",
            },
            "hp": {
                CONF_TYPE: "inverter_heat_pump",
                CONF_PROFILE: "generic/cold_climate_heat_pump.json",
            },
        },
    }
    manager = HvacFusionManager(hass, conf, entry_id="test_propane")
    await manager.async_init()

    xover_sensor = HvacFusionEconomicCrossoverTemperatureSensor(manager)
    cop = xover_sensor.extra_state_attributes["break_even_cop"]
    assert cop is not None
    assert 1.5 < cop < 4.0

    producers_by_id = {p.id: p for p in manager.topology.producers}
    boiler_sensor = HvacFusionProducerSensor(manager, producers_by_id["boiler"])
    assert boiler_sensor.extra_state_attributes["fuel_type"] == "propane"


@pytest.mark.asyncio
async def test_sensor_setup_entry_and_unload(hass: HomeAssistant) -> None:
    """Test async_setup_entry loads sensor entities and unloads cleanly."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="My Coordinator",
        data={
            CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
            CONF_TARIFFS: {
                CONF_ELECTRIC_COST_PER_KWH: 0.25,
                CONF_GAS_COST_PER_THERM: 1.88,
            },
        },
        options={},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Check entities registered in HA state machine
    xover_state = hass.states.get("sensor.hvac_fusion_economic_crossover_temperature")
    assert xover_state is not None
    assert xover_state.state == "unknown"  # No producers configured yet

    # Unload entry
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    # Check manager popped
    assert entry.entry_id not in hass.data.get(DOMAIN, {})


@pytest.mark.asyncio
async def test_sensor_immediate_update_on_options_flow_reload(
    hass: HomeAssistant,
) -> None:
    """Test that sensors update immediately after options flow adds producers and tariffs."""
    hass.states.async_set("sensor.outdoor_temp", "35.0")
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="HVAC Fusion",
        data={
            CONF_NAME: "HVAC Fusion",
            CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
            CONF_TARIFFS: {},
            CONF_PRODUCERS: {},
        },
        options={},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    manager = hass.data[DOMAIN][entry.entry_id]
    await manager.async_evaluate()
    await hass.async_block_till_done()

    # Initially unknown because no producers or tariffs configured
    xover_state = hass.states.get("sensor.hvac_fusion_economic_crossover_temperature")
    assert xover_state is not None
    assert xover_state.state == "unknown"

    # Start options flow and add Heat Pump
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "producers_menu"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"producer_action": "add"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Living Room Mini-Split",
            CONF_TYPE: "heat_pump",
            "heat_pump_profile": "generic/cold_climate_heat_pump.json",
        },
    )

    # Add Boiler
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"producer_action": "add"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            CONF_NAME: "Basement Boiler",
            CONF_TYPE: "modulating_boiler",
            "modulating_boiler_profile": "generic/modulating_condensing_boiler.json",
            CONF_FUEL_TYPE: "natural_gas",
        },
    )

    # Return to menu and go to Policies/Tariffs
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"producer_action": "back"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "policies_menu"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {
            "electricity_section": {
                CONF_ELECTRIC_COST_PER_KWH: 0.25077,
            },
            "gas_section": {
                CONF_GAS_COST_PER_THERM: 1.50,
            },
            "limits_section": {
                "heat_pump_safety_band_f": 5.0,
            },
            "policies_section": {
                "control_enabled": False,
                "cycling_band_deg": 2.0,
                "evaluation_interval_minutes": 15,
            },
        },
    )

    # Finish options flow
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "finish"}
    )
    await hass.async_block_till_done()

    # Verify sensors updated IMMEDIATELY without waiting for periodic timer
    xover_state = hass.states.get("sensor.hvac_fusion_economic_crossover_temperature")
    assert xover_state is not None
    assert xover_state.state != "unknown"
    xover_val = float(xover_state.state)
    assert 10.0 <= xover_val <= 60.0

    cop_val = float(xover_state.attributes["break_even_cop"])
    assert 1.0 <= cop_val <= 10.0
    assert xover_state.attributes["system_phase"] in (
        "away_coast",
        "plateau_maintenance",
        "setback_recovery",
        "passive_ventilation",
    )

    # Verify producer status sensors exist and are tracked
    hp_state = hass.states.get("sensor.hvac_fusion_living_room_mini_split")
    boiler_state = hass.states.get("sensor.hvac_fusion_basement_boiler")
    assert hp_state is not None
    assert boiler_state is not None
    assert hp_state.state in ("idle", "heating", "cooling", "locked_out")
    assert boiler_state.state in ("idle", "heating")


@pytest.mark.asyncio
async def test_producer_sensor_active_delivery_units_no_cross_contamination(
    hass: HomeAssistant,
) -> None:
    """Test that producer status sensors strictly isolate their own delivery units across multiple producer types."""
    from unittest.mock import MagicMock

    from homeassistant.const import CONF_ENTITY_ID, CONF_ID

    from custom_components.hvac_fusion.const import (
        CONF_EMITTERS,
        CONF_PRODUCER,
        CONF_SPACES,
        CONF_TEMP_SENSOR,
        CONF_ZONE_ID,
    )

    conf = {
        CONF_NAME: "Multi-Producer Multi-Emitter System",
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_TARIFFS: {
            CONF_ELECTRIC_COST_PER_KWH: 0.25,
            CONF_GAS_COST_PER_THERM: 1.50,
        },
        CONF_PRODUCERS: {
            "hp1": {
                CONF_TYPE: "inverter_heat_pump",
                CONF_PROFILE: "generic/cold_climate_heat_pump.json",
            },
            "hp2": {
                CONF_TYPE: "inverter_heat_pump",
                CONF_PROFILE: "generic/cold_climate_heat_pump.json",
            },
            "boiler": {
                CONF_TYPE: "modulating_boiler",
                CONF_NOMINAL_BTU: 100000.0,
                CONF_FUEL_TYPE: "natural_gas",
            },
        },
        CONF_SPACES: [
            {
                CONF_ID: "great_room",
                CONF_NAME: "Great Room",
                CONF_TEMP_SENSOR: "sensor.great_room_temp",
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "hp1",
                        CONF_ENTITY_ID: "climate.great_room_hp1_a",
                        CONF_NOMINAL_BTU: 12000.0,
                    },
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "hp1",
                        CONF_ENTITY_ID: "climate.great_room_hp1_b",
                        CONF_NOMINAL_BTU: 9000.0,
                    },
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "hp2",
                        CONF_ENTITY_ID: "climate.great_room_hp2_a",
                        CONF_NOMINAL_BTU: 12000.0,
                    },
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "hp2",
                        CONF_ENTITY_ID: "climate.great_room_hp2_b",
                        CONF_NOMINAL_BTU: 9000.0,
                    },
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "boiler",
                        CONF_ENTITY_ID: "climate.great_room_rad_a",
                        CONF_ZONE_ID: "z1",
                    },
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "boiler",
                        CONF_ENTITY_ID: "climate.great_room_rad_b",
                        CONF_ZONE_ID: "z2",
                    },
                ],
            },
            {
                CONF_ID: "bedroom",
                CONF_NAME: "Bedroom",
                CONF_TEMP_SENSOR: "sensor.bedroom_temp",
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "hp1",
                        CONF_ENTITY_ID: "climate.bedroom_hp1",
                        CONF_NOMINAL_BTU: 9000.0,
                    },
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "boiler",
                        CONF_ENTITY_ID: "climate.bedroom_rad",
                        CONF_ZONE_ID: "z3",
                    },
                ],
            },
        ],
    }

    manager = HvacFusionManager(hass, conf, entry_id="test_multi_prod")
    await manager.async_init()

    producers_by_id = {p.id: p for p in manager.topology.producers}
    hp1_sensor = HvacFusionProducerSensor(manager, producers_by_id["hp1"])
    hp2_sensor = HvacFusionProducerSensor(manager, producers_by_id["hp2"])
    boiler_sensor = HvacFusionProducerSensor(manager, producers_by_id["boiler"])

    # Mock a dispatch plan where great_room calls hp1, but has foreign emitters in active_delivery_unit_ids
    # and bedroom calls boiler, but also has foreign emitters in active_delivery_unit_ids
    great_room_dir = MagicMock()
    great_room_dir.active_producer_id = "hp1"
    great_room_dir.active_delivery_unit_ids = [
        "great_room_hp1_0",
        "great_room_hp1_1",
        "great_room_hp2_2",
        "great_room_boiler_4",
    ]

    bedroom_dir = MagicMock()
    bedroom_dir.active_producer_id = "boiler"
    bedroom_dir.active_delivery_unit_ids = [
        "bedroom_hp1_0",
        "bedroom_boiler_1",
    ]

    mock_plan = MagicMock()
    mock_plan.producer_directives = {}
    mock_plan.space_directives = {
        "great_room": great_room_dir,
        "bedroom": bedroom_dir,
    }

    manager.last_plan = mock_plan

    # Verify hp1 attributes
    hp1_attrs = hp1_sensor.extra_state_attributes
    assert hp1_attrs["active_spaces"] == ["great_room"]
    assert hp1_attrs["active_delivery_units"] == [
        "great_room_hp1_0",
        "great_room_hp1_1",
    ]

    # Verify hp2 attributes (not called by any space)
    hp2_attrs = hp2_sensor.extra_state_attributes
    assert hp2_attrs["active_spaces"] == []
    assert hp2_attrs["active_delivery_units"] == []

    # Verify boiler attributes
    boiler_attrs = boiler_sensor.extra_state_attributes
    assert boiler_attrs["active_spaces"] == ["bedroom"]
    assert boiler_attrs["active_delivery_units"] == ["bedroom_boiler_1"]


@pytest.mark.asyncio
async def test_cost_matrix_estimates_and_sensors(hass: HomeAssistant) -> None:
    """Test hourly cost/savings matrix, HP lockout resistive fallback, and sensor defaults."""
    hass.states.async_set("sensor.outdoor_temp", "45.0")
    hass.states.async_set("sensor.room_temp", "67.0")

    conf = {
        CONF_NAME: "HVAC Fusion",
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_TARIFFS: {
            CONF_ELECTRIC_COST_PER_KWH: 0.20,
            CONF_GAS_COST_PER_THERM: 2.00,
        },
        CONF_PRODUCERS: {
            "hp": {
                CONF_NAME: "Heat Pump",
                CONF_TYPE: "heat_pump",
                CONF_PROFILE: "generic/cold_climate_heat_pump.json",
            },
            "boiler": {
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
                CONF_TEMP_SENSOR: "sensor.room_temp",
                "floor_area_sqft": 400.0,
                "ceiling_height_ft": 8.0,
                "envelope_score": 5,
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "hp",
                        CONF_NOMINAL_BTU: 12000.0,
                    },
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "boiler",
                    },
                ],
            }
        ],
    }

    manager = HvacFusionManager(hass, conf, entry_id="test_entry")
    await manager.async_init()

    # Build cost sensors and verify enabled-by-default vs opt-in matrix
    sensors = _build_cost_sensors(manager)
    assert len(sensors) == 12
    enabled_default = [s for s in sensors if s.entity_registry_enabled_default]
    disabled_default = [s for s in sensors if not s.entity_registry_enabled_default]
    assert len(enabled_default) == 2
    assert len(disabled_default) == 10

    # Evaluate at mild temp (45°F): HP should be cheaper than gas boiler
    await manager.async_evaluate()
    est = manager.cost_estimates
    assert est["chosen_cost_per_hr"] is not None
    assert est["fossil_fuel_baseline_cost_per_hr"] is not None
    assert est["heat_pump_baseline_cost_per_hr"] is not None
    assert est["savings_vs_fossil_fuel_per_hr"] > 0.0
    assert est["total_heat_loss_btu_per_hr"] > 0.0

    # Simulate 30 minutes elapsed and evaluate at extreme cold (-30°F) where HP locks out
    manager._last_cost_eval_utc = datetime.now(UTC) - timedelta(minutes=30)
    hass.states.async_set("sensor.outdoor_temp", "-30.0")
    await manager.async_evaluate()

    est_cold = manager.cost_estimates
    # At -30°F HP locks out: chosen uses boiler, HP baseline falls back to COP=1 resistive
    assert est_cold["heat_pump_baseline_cost_per_hr"] is not None
    assert est_cold["heat_pump_baseline_cost_per_hr"] > est_cold["chosen_cost_per_hr"]
    assert est_cold["savings_vs_heat_pump_per_hr"] > 0.0
    assert manager.cumulative_estimated_cost > 0.0
    assert manager.cumulative_heat_pump_baseline_cost > 0.0

    rate_sensor = next(
        s for s in sensors if isinstance(s, HvacFusionEstimatedCostRateSensor)
    )
    assert rate_sensor.native_value == est_cold["chosen_cost_per_hr"]
    assert (
        rate_sensor.extra_state_attributes["heat_pump_baseline_cost_per_hr"]
        == est_cold["heat_pump_baseline_cost_per_hr"]
    )


@pytest.mark.asyncio
async def test_estimated_savings_sensor_restore(hass: HomeAssistant) -> None:
    """Test HvacFusionEstimatedSavingsSensor restores cumulative totals on startup."""
    manager = MagicMock(spec=HvacFusionManager)
    manager.entry_id = "test_entry"
    manager.conf = {CONF_NAME: "HVAC Fusion"}
    manager.cost_estimates = {
        "savings_vs_fossil_fuel_per_hr": 0.15,
        "savings_vs_heat_pump_per_hr": 0.0,
    }
    manager.cumulative_savings_vs_fossil_fuel = 0.0
    manager.cumulative_savings_vs_heat_pump = 0.0
    manager.cumulative_estimated_cost = 0.0
    manager.cumulative_fossil_fuel_baseline_cost = 0.0
    manager.cumulative_heat_pump_baseline_cost = 0.0
    manager.register_sensor_entity = MagicMock()

    sensor = HvacFusionEstimatedSavingsSensor(manager)
    sensor.hass = hass
    sensor.async_write_ha_state = MagicMock()

    last_state = State(
        "sensor.hvac_fusion_estimated_savings_vs_fossil_fuel",
        "12.34",
        attributes={
            "savings_vs_heat_pump_total": 5.67,
            "cumulative_estimated_cost": 45.67,
            "cumulative_fossil_fuel_baseline_cost": 58.01,
            "cumulative_heat_pump_baseline_cost": 51.34,
        },
    )
    sensor.async_get_last_state = AsyncMock(return_value=last_state)

    await sensor.async_added_to_hass()

    assert manager.cumulative_savings_vs_fossil_fuel == 12.34
    assert manager.cumulative_savings_vs_heat_pump == 5.67
    assert manager.cumulative_estimated_cost == 45.67
    assert manager.cumulative_fossil_fuel_baseline_cost == 58.01
    assert manager.cumulative_heat_pump_baseline_cost == 51.34
    assert sensor.native_value == 12.34


@pytest.mark.asyncio
async def test_advisory_only_dry_run_all_sensors_populated(hass: HomeAssistant) -> None:
    """Test no-entity (advisory-only) dry-run setup populates crossover, cost, savings, and producer sensors."""
    hass.states.async_set("sensor.outdoor_temp", "32.0")
    hass.states.async_set("sensor.living_room_temp", "68.0")

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Dry Run Coordinator",
        data={
            CONF_CONTROL_ENABLED: False,
            CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
            CONF_TARIFFS: {
                CONF_ELECTRIC_COST_PER_KWH: 0.25,
                CONF_GAS_COST_PER_THERM: 1.88,
            },
            CONF_PRODUCERS: {
                "hp": {
                    CONF_NAME: "Heat Pump",
                    CONF_TYPE: "heat_pump",
                    CONF_PROFILE: "generic/cold_climate_heat_pump.json",
                },
                "boiler": {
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
                    "floor_area_sqft": 400.0,
                    "ceiling_height_ft": 8.0,
                    "envelope_score": 5,
                    CONF_EMITTERS: [
                        {
                            CONF_ID: "lr_hp",
                            CONF_NAME: "LR Mini Split",
                            CONF_TYPE: "mini_split",
                            CONF_PRODUCER: "hp",
                            CONF_NOMINAL_BTU: 18000,
                        },
                        {
                            CONF_ID: "lr_rad",
                            CONF_NAME: "LR Radiator",
                            CONF_TYPE: "hydronic",
                            CONF_PRODUCER: "boiler",
                            CONF_NOMINAL_BTU: 15000,
                        },
                    ],
                }
            ],
        },
        options={},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    manager = hass.data[DOMAIN][entry.entry_id]
    await manager.async_evaluate()
    await hass.async_block_till_done()

    xover_state = hass.states.get("sensor.hvac_fusion_economic_crossover_temperature")
    assert xover_state is not None
    assert xover_state.state not in ("unknown", "unavailable")
    assert xover_state.attributes["control_enabled"] is False
    assert xover_state.attributes["advisory_only"] is True
    assert xover_state.attributes["break_even_cop"] is not None

    cost_state = hass.states.get("sensor.hvac_fusion_estimated_heating_cost_rate")
    assert cost_state is not None
    assert cost_state.state not in ("unknown", "unavailable")
    assert float(cost_state.state) > 0
    assert cost_state.attributes["total_heat_loss_btu_per_hr"] > 0
    assert cost_state.attributes["fossil_fuel_baseline_cost_per_hr"] is not None
    assert cost_state.attributes["heat_pump_baseline_cost_per_hr"] is not None

    savings_state = hass.states.get(
        "sensor.hvac_fusion_estimated_savings_vs_fossil_fuel"
    )
    assert savings_state is not None
    assert savings_state.state not in ("unknown", "unavailable")

    assert hass.states.get("sensor.hvac_fusion_heat_pump") is not None
    assert hass.states.get("sensor.hvac_fusion_boiler") is not None

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_controllable_emitter_sets_advisory_only_false(
    hass: HomeAssistant,
) -> None:
    """Test crossover sensor reports advisory_only=False when an emitter has an entity_id."""
    hass.states.async_set("sensor.outdoor_temp", "32.0")
    hass.states.async_set("sensor.living_room_temp", "68.0")
    hass.states.async_set(
        "climate.lr_mini_split", "heat", {"current_temperature": 68.0}
    )

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Autonomous Coordinator",
        data={
            CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
            CONF_TARIFFS: {
                CONF_ELECTRIC_COST_PER_KWH: 0.25,
                CONF_GAS_COST_PER_THERM: 1.88,
            },
            CONF_PRODUCERS: {
                "hp": {
                    CONF_NAME: "Heat Pump",
                    CONF_TYPE: "heat_pump",
                    CONF_PROFILE: "generic/cold_climate_heat_pump.json",
                },
            },
            CONF_SPACES: [
                {
                    CONF_ID: "living_room",
                    CONF_NAME: "Living Room",
                    CONF_TEMP_SENSOR: "sensor.living_room_temp",
                    CONF_EMITTERS: [
                        {
                            CONF_ID: "lr_hp",
                            CONF_NAME: "LR Mini Split",
                            CONF_TYPE: "mini_split",
                            CONF_PRODUCER: "hp",
                            "entity_id": "climate.lr_mini_split",
                            CONF_NOMINAL_BTU: 18000,
                        },
                    ],
                }
            ],
        },
        options={},
    )
    entry.add_to_hass(hass)

    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    xover_state = hass.states.get("sensor.hvac_fusion_economic_crossover_temperature")
    assert xover_state is not None
    assert xover_state.attributes["advisory_only"] is False

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_cost_estimates_not_calling_overshoot_and_thermal_mass_pullup(
    hass: HomeAssistant,
) -> None:
    """Verify +2°F overshoot zeroes load, balance point zeroes load, and recovery pull-up adds mass load."""
    hass.states.async_set("sensor.outdoor_temp", "40.0")
    hass.states.async_set("sensor.room_temp", "64.0")

    conf = {
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_TARIFFS: {
            CONF_ELECTRIC_COST_PER_KWH: 0.25,
            CONF_GAS_COST_PER_THERM: 1.88,
        },
        CONF_PRODUCERS: {
            "hp": {
                CONF_NAME: "Heat Pump",
                CONF_TYPE: "heat_pump",
                CONF_PROFILE: "generic/cold_climate_heat_pump.json",
            },
            "boiler": {
                CONF_NAME: "Boiler",
                CONF_TYPE: "boiler",
                CONF_FUEL_TYPE: "natural_gas",
                CONF_PROFILE: "generic/modulating_condensing_boiler.json",
            },
        },
        CONF_SPACES: [
            {
                CONF_ID: "loft",
                CONF_NAME: "Loft",
                CONF_TEMP_SENSOR: "sensor.room_temp",
                "floor_area_sqft": 500.0,
                "ceiling_height_ft": 8.0,
                "envelope_score": 5,
                "thermal_mass": 3,
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "hp",
                        CONF_NOMINAL_BTU: 12000.0,
                    },
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "boiler",
                    },
                ],
            }
        ],
    }

    manager = HvacFusionManager(hass, conf, entry_id="test_mass_entry")
    await manager.async_init()

    # 1. Baseline steady-state evaluation at 64°F (DEFAULT_HEAT_TO = 68°F, outdoor = 40°F)
    await manager.async_evaluate()
    base_btu = manager.cost_estimates["total_heat_loss_btu_per_hr"]
    base_cost = manager.cost_estimates["chosen_cost_per_hr"]
    # UA = 500 * 0.26 = 130, ΔT = 28°F -> gross 3640 - 500 internal gains = 3140 BTU/hr
    assert abs(base_btu - 3140.0) < 1.0
    assert base_cost > 0.0

    # 2. Simulate 15 minutes elapsed with room warming 64°F -> 66°F (active recovery pull-up)
    manager._last_cost_eval_utc = datetime.now(UTC) - timedelta(minutes=15)
    hass.states.async_set("sensor.room_temp", "66.0")
    await manager.async_evaluate()
    pullup_btu = manager.cost_estimates["total_heat_loss_btu_per_hr"]
    pullup_cost = manager.cost_estimates["chosen_cost_per_hr"]
    assert pullup_btu > base_btu
    assert pullup_cost > base_cost

    # 3. Room exceeds heat_to (68°F) by >= 0.6°F (69.0°F, e.g. passive warmth) -> $0.00/hr
    manager._last_cost_eval_utc = datetime.now(UTC) - timedelta(minutes=15)
    hass.states.async_set("sensor.room_temp", "69.0")
    await manager.async_evaluate()
    assert manager.cost_estimates["total_heat_loss_btu_per_hr"] == 0.0
    assert manager.cost_estimates["chosen_cost_per_hr"] == 0.0
    assert manager.cost_estimates["fossil_fuel_baseline_cost_per_hr"] == 0.0
    assert manager.cost_estimates["heat_pump_baseline_cost_per_hr"] == 0.0

    # 3b. Normal daytime plateau off-cycle (68.3°F, within +0.6°F, last call < 45 min ago)
    #     continues smooth steady-state billing.
    manager._last_cost_eval_utc = datetime.now(UTC) - timedelta(minutes=10)
    manager._last_heating_call_utc["loft"] = datetime.now(UTC) - timedelta(minutes=20)
    hass.states.async_set("sensor.room_temp", "68.3")
    await manager.async_evaluate()
    assert manager.cost_estimates["total_heat_loss_btu_per_hr"] > 0.0
    assert manager.cost_estimates["chosen_cost_per_hr"] > 0.0

    # 3c. Overnight setback coast-down (68.3°F, IDLE, last call > 45 min ago) -> $0.00/hr
    manager._last_cost_eval_utc = datetime.now(UTC) - timedelta(minutes=10)
    manager._last_heating_call_utc["loft"] = datetime.now(UTC) - timedelta(minutes=90)
    hass.states.async_set("sensor.room_temp", "68.3")
    await manager.async_evaluate()
    assert manager.cost_estimates["total_heat_loss_btu_per_hr"] == 0.0
    assert manager.cost_estimates["chosen_cost_per_hr"] == 0.0

    # 4. Mild outdoor temp above balance point (66°F outdoor vs 68°F setpoint) -> $0.00/hr
    manager._last_cost_eval_utc = datetime.now(UTC) - timedelta(minutes=15)
    hass.states.async_set("sensor.room_temp", "68.0")
    hass.states.async_set("sensor.outdoor_temp", "66.0")
    await manager.async_evaluate()
    assert manager.cost_estimates["total_heat_loss_btu_per_hr"] == 0.0
    assert manager.cost_estimates["chosen_cost_per_hr"] == 0.0


@pytest.mark.asyncio
async def test_cumulative_cost_sensors_tenth_cent_rounding(hass: HomeAssistant) -> None:
    """Verify cumulative cost and savings sensors round to 1/10 cent (3 decimal places)."""
    manager = MagicMock(spec=HvacFusionManager)
    manager.entry_id = "test_precision"
    manager.conf = {CONF_NAME: "HVAC Fusion"}
    manager.cost_estimates = {
        "chosen_cost_per_hr": 0.0425,
        "savings_vs_fossil_fuel_per_hr": 0.0135,
        "savings_vs_heat_pump_per_hr": 0.0,
    }
    manager.cumulative_estimated_cost = 1.2346
    manager.cumulative_savings_vs_fossil_fuel = 0.0567
    manager.cumulative_savings_vs_heat_pump = 0.0123
    manager.cumulative_fossil_fuel_baseline_cost = 1.2913
    manager.cumulative_heat_pump_baseline_cost = 1.2469
    manager.register_sensor_entity = MagicMock()

    sensors = _build_cost_sensors(manager)
    rate_sensor = next(
        s for s in sensors if isinstance(s, HvacFusionEstimatedCostRateSensor)
    )
    savings_sensor = next(
        s for s in sensors if isinstance(s, HvacFusionEstimatedSavingsSensor)
    )
    heating_cost_sensor = next(
        s for s in sensors if s.unique_id == "test_precision_estimated_heating_cost"
    )

    assert rate_sensor.extra_state_attributes["cumulative_estimated_cost"] == 1.235
    assert savings_sensor.native_value == 0.057
    assert savings_sensor.suggested_display_precision == 3
    assert savings_sensor.extra_state_attributes["cumulative_estimated_cost"] == 1.235
    assert savings_sensor.extra_state_attributes["savings_vs_heat_pump_total"] == 0.012
    assert heating_cost_sensor.native_value == 1.235
    assert heating_cost_sensor.suggested_display_precision == 3


@pytest.mark.asyncio
async def test_multi_producer_space_climate_and_producer_sensors(
    hass: HomeAssistant,
) -> None:
    """Verify spaces supplied by multiple heat pumps expose all active producers."""
    from custom_components.hvac_fusion.climate import HvacFusionSpaceClimate

    hass.states.async_set("sensor.outdoor_temp", "45.0")
    hass.states.async_set("sensor.great_room_temp", "65.0")

    conf = {
        CONF_NAME: "Dual HP System",
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_TARIFFS: {
            CONF_ELECTRIC_COST_PER_KWH: 0.20,
            CONF_GAS_COST_PER_THERM: 2.00,
        },
        CONF_PRODUCERS: {
            "hp1": {
                CONF_NAME: "ODU 1",
                CONF_TYPE: "inverter_heat_pump",
                CONF_PROFILE: "generic/cold_climate_heat_pump.json",
            },
            "hp2": {
                CONF_NAME: "ODU 2",
                CONF_TYPE: "inverter_heat_pump",
                CONF_PROFILE: "generic/cold_climate_heat_pump.json",
            },
        },
        CONF_SPACES: [
            {
                CONF_ID: "great_room",
                CONF_NAME: "Great Room",
                CONF_TEMP_SENSOR: "sensor.great_room_temp",
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "hp1",
                        CONF_NOMINAL_BTU: 12000.0,
                    },
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "hp2",
                        CONF_NOMINAL_BTU: 12000.0,
                    },
                ],
            }
        ],
    }

    manager = HvacFusionManager(hass, conf, entry_id="test_dual_hp")
    await manager.async_init()

    space_entity = HvacFusionSpaceClimate(manager, conf[CONF_SPACES][0])
    manager.register_space_entity("great_room", space_entity)

    await manager.async_evaluate()

    attrs = space_entity.extra_state_attributes
    assert attrs["active_producers"] == ["hp1", "hp2"]
    assert attrs["active_producer"] == "hp1, hp2"

    producers_by_id = {p.id: p for p in manager.topology.producers}
    hp1_sensor = HvacFusionProducerSensor(manager, producers_by_id["hp1"])
    hp2_sensor = HvacFusionProducerSensor(manager, producers_by_id["hp2"])

    assert hp1_sensor.extra_state_attributes["active_spaces"] == ["great_room"]
    assert hp1_sensor.extra_state_attributes["active_delivery_units"] == [
        "great_room_hp1_0"
    ]
    assert hp2_sensor.extra_state_attributes["active_spaces"] == ["great_room"]
    assert hp2_sensor.extra_state_attributes["active_delivery_units"] == [
        "great_room_hp2_1"
    ]


@pytest.mark.asyncio
async def test_like_for_like_cop_and_stacked_cost_decomposition(
    hass: HomeAssistant,
) -> None:
    """Verify live break_even_cop, load-aware ODU current_cop, safety_lockout, and 4-way stacked cost sensors."""
    from homeassistant.components.sensor import SensorStateClass

    from custom_components.hvac_fusion.climate import HvacFusionSpaceClimate
    from custom_components.hvac_fusion.const import (
        CONF_ZONE_ID,
        DispatchEfficiencyStatus,
    )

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

    manager = HvacFusionManager(hass, conf, entry_id="test_stacked")
    await manager.async_init()
    space_entity = HvacFusionSpaceClimate(manager, conf[CONF_SPACES][0])
    space_entity.hass = hass
    space_entity.async_write_ha_state = MagicMock()
    manager.register_space_entity("first_floor", space_entity)

    # 1. Normal optimized evaluation -> overhead == 0, live break_even_cop scales with boiler efficiency,
    #    and ODU current_cop uses part-load / load-aware COP (higher than full-load cop_at).
    await manager.async_evaluate()

    producers_by_id = {p.id: p for p in manager.topology.producers}
    hp = producers_by_id["hp"]
    boiler = producers_by_id["alta150"]
    hp_sensor = HvacFusionProducerSensor(manager, hp)

    full_load_cop = hp.cop_at(38.0, part_load=False)
    reported_cop = hp_sensor.extra_state_attributes["current_cop"]
    assert reported_cop is not None
    assert reported_cop >= full_load_cop

    rated_xover_cop = manager.coordinator.economics.compute_crossover_cop(
        manager.tariffs, boiler
    )
    est_eff = manager.estimated_boiler_efficiency
    assert est_eff is not None
    assert est_eff < boiler.rated_afue
    assert manager.break_even_cop < round(rated_xover_cop, 2)

    est = manager.cost_estimates
    assert est["dispatch_status"] == DispatchEfficiencyStatus.OPTIMIZED.value
    assert est["dispatch_overhead_reason"] is None
    assert est["comfort_overhead_cost_per_hr"] == 0.0
    assert est["optimal_cost_per_hr"] == est["chosen_cost_per_hr"]

    # 2. Rapid recovery -> overhead > 0, optimal + overhead == chosen, dispatch_status == rapid_recovery
    manager._last_cost_eval_utc = datetime.now(UTC) - timedelta(minutes=30)
    await space_entity.async_set_rapid_recovery(
        enabled=True, duration_minutes=60, until_satisfied=True
    )

    est_rr = manager.cost_estimates
    assert est_rr["dispatch_status"] == DispatchEfficiencyStatus.RAPID_RECOVERY.value
    assert "Rapid recovery (First Floor)" in (est_rr["dispatch_overhead_reason"] or "")
    assert est_rr["comfort_overhead_cost_per_hr"] > 0.0
    assert est_rr["optimal_cost_per_hr"] + est_rr[
        "comfort_overhead_cost_per_hr"
    ] == pytest.approx(est_rr["chosen_cost_per_hr"], abs=0.0005)

    # L3: boiler active_spaces contains only space_ids (not zone_ids), active_zones holds zone_ids
    boiler_sensor = HvacFusionProducerSensor(manager, boiler)
    assert boiler_sensor.extra_state_attributes["active_spaces"] == ["first_floor"]
    assert boiler_sensor.extra_state_attributes["active_zones"] == ["z1"]

    # Verify all 4 opt-in stacked sensors are TOTAL_INCREASING and strictly non-negative
    sensors = _build_cost_sensors(manager)
    stacked_keys = {
        "test_stacked_estimated_optimal_heating_cost",
        "test_stacked_estimated_comfort_overhead_cost",
        "test_stacked_estimated_positive_savings_vs_fossil_fuel",
        "test_stacked_estimated_positive_savings_vs_heat_pump",
    }
    stacked_sensors = {s.unique_id: s for s in sensors if s.unique_id in stacked_keys}
    assert len(stacked_sensors) == 4
    for s in stacked_sensors.values():
        assert s.state_class == SensorStateClass.TOTAL_INCREASING
        assert s.entity_registry_enabled_default is False
        assert s.native_value >= 0.0
    assert (
        stacked_sensors["test_stacked_estimated_comfort_overhead_cost"].native_value
        > 0.0
    )

    # M6: during safety_lockout, current_cop must be None (no extrapolated heating COP)
    # generic/cold_climate_heat_pump has min_operational_temp_f = -4.0, safety band = 5.0 -> cutoff +1.0°F
    hass.states.async_set("sensor.outdoor_temp", "0.0")
    assert hp_sensor.native_value == "locked_out"
    assert hp_sensor.extra_state_attributes["safety_lockout"] is True
    assert hp_sensor.extra_state_attributes["current_cop"] is None

    # M6: during cooling mode, current_cop must also be None
    hass.states.async_set("sensor.outdoor_temp", "85.0")
    hass.states.async_set("sensor.ff_temp", "78.0")
    await space_entity.async_set_rapid_recovery(enabled=False, trigger_evaluate=False)
    await manager.async_evaluate()
    assert hp_sensor.native_value == "cooling"
    assert hp_sensor.extra_state_attributes["current_cop"] is None


@pytest.mark.asyncio
async def test_h2_total_increasing_restore_prevents_restart_reset(
    hass: HomeAssistant,
) -> None:
    """Verify H2: opt-in TOTAL_INCREASING sensors restore their own state before writing initial state."""
    from unittest.mock import AsyncMock

    from homeassistant.components.sensor import SensorStateClass

    from custom_components.hvac_fusion.sensor import (
        HvacFusionCumulativeCostMatrixSensor,
    )

    manager = MagicMock(spec=HvacFusionManager)
    manager.entry_id = "test_restore"
    manager.conf = {CONF_NAME: "HVAC Fusion"}
    manager.cumulative_optimal_heating_cost = 0.0
    manager.register_sensor_entity = MagicMock()

    sensor = HvacFusionCumulativeCostMatrixSensor(
        manager,
        key="estimated_optimal_heating_cost",
        name="Estimated optimal heating cost",
        manager_attr="cumulative_optimal_heating_cost",
        state_class=SensorStateClass.TOTAL_INCREASING,
    )
    sensor.hass = hass
    written_values: list[float] = []
    sensor.async_write_ha_state = MagicMock(
        side_effect=lambda: written_values.append(sensor.native_value)
    )
    sensor.async_get_last_state = AsyncMock(
        return_value=MagicMock(state="42.500", attributes={})
    )

    await sensor.async_added_to_hass()

    # Initial write MUST be 42.500 (never 0.0 -> 42.500 meter reset)
    assert manager.cumulative_optimal_heating_cost == 42.5
    assert written_values == [42.5]


@pytest.mark.asyncio
async def test_h4_oil_boiler_break_even_cop_with_zero_gas_tariff(
    hass: HomeAssistant,
) -> None:
    """Verify H4: FuelType.OIL computes break_even_cop and crossover temp even when gas tariff is 0."""
    from custom_components.hvac_fusion.const import CONF_OIL_COST_PER_GAL

    hass.states.async_set("sensor.outdoor_temp", "35.0")
    conf = {
        CONF_NAME: "Oil Home",
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_TARIFFS: {
            CONF_ELECTRIC_COST_PER_KWH: 0.28,
            CONF_GAS_COST_PER_THERM: 0.0,
            CONF_OIL_COST_PER_GAL: 3.80,
        },
        CONF_PRODUCERS: {
            "oil_boiler": {
                CONF_TYPE: "atmospheric_boiler",
                CONF_NOMINAL_BTU: 120000.0,
                CONF_FUEL_TYPE: "oil",
            },
            "hp": {
                CONF_TYPE: "inverter_heat_pump",
                CONF_PROFILE: "generic/cold_climate_heat_pump.json",
            },
        },
    }
    manager = HvacFusionManager(hass, conf, entry_id="test_oil")
    await manager.async_init()

    assert manager.break_even_cop is not None
    assert 1.5 < manager.break_even_cop < 4.0
    assert manager.economic_crossover_temperature is not None


@pytest.mark.asyncio
async def test_h1_m1_m2_partial_telemetry_steady_plateau_and_preheating(
    hass: HomeAssistant,
) -> None:
    """Verify H1 (inactive boiler 'off' never zeroes active Kumo HP), M1 (steady non-telemetry plateau),
    and M2 (PREHEATING counts as heating + window_open clears latch).
    """
    from homeassistant.const import CONF_ENTITY_ID, CONF_ID

    from custom_components.hvac_fusion.const import (
        CONF_ENVELOPE_SCORE,
        CONF_FLOOR_AREA,
        CONF_WINDOW_SENSOR,
    )

    hass.states.async_set("sensor.outdoor_temp", "45.0")
    hass.states.async_set("sensor.lr_temp", "66.5")
    hass.states.async_set("binary_sensor.lr_window", "off")
    # Inactive boiler thermostat reports hvac_action="off"; active hass-kumo HP reports NO hvac_action
    hass.states.async_set("climate.lr_boiler", "off", {"hvac_action": "off"})
    hass.states.async_set("climate.lr_hp", "heat", {})

    conf = {
        CONF_NAME: "Dual Fuel Partial Telemetry",
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_CONTROL_ENABLED: False,
        CONF_TARIFFS: {
            CONF_ELECTRIC_COST_PER_KWH: 0.25,
            CONF_GAS_COST_PER_THERM: 1.88,
        },
        CONF_PRODUCERS: {
            "hp1": {
                CONF_TYPE: "inverter_heat_pump",
                CONF_PROFILE: "generic/cold_climate_heat_pump.json",
                CONF_NOMINAL_BTU: 30000.0,
            },
            "boiler1": {
                CONF_TYPE: "modulating_boiler",
                CONF_PROFILE: "generic/modulating_condensing_boiler.json",
                CONF_NOMINAL_BTU: 100000.0,
            },
        },
        CONF_SPACES: [
            {
                CONF_ID: "living_room",
                CONF_NAME: "Living Room",
                CONF_TEMP_SENSOR: "sensor.lr_temp",
                CONF_FLOOR_AREA: 800.0,
                CONF_ENVELOPE_SCORE: 4.0,
                CONF_WINDOW_SENSOR: "binary_sensor.lr_window",
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "hp1",
                        CONF_ENTITY_ID: "climate.lr_hp",
                        CONF_NOMINAL_BTU: 15000.0,
                    },
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "boiler1",
                        CONF_ENTITY_ID: "climate.lr_boiler",
                    },
                ],
            }
        ],
    }
    manager = HvacFusionManager(hass, conf, entry_id="test_h1_m1_m2")
    await manager.async_init()

    # H1: Stale 90-min latch + inactive boiler hvac_action="off" while HP actively heats 66.5->68.0
    manager._last_heating_call_utc["living_room"] = datetime.now(UTC) - timedelta(
        minutes=90
    )
    manager._last_cost_eval_utc = datetime.now(UTC) - timedelta(minutes=10)
    await manager.async_evaluate()
    assert manager.cost_estimates["total_heat_loss_btu_per_hr"] > 0.0
    assert manager.cost_estimates["chosen_cost_per_hr"] > 0.0
    # Latch must have been refreshed by active HP call
    assert (
        datetime.now(UTC) - manager._last_heating_call_utc["living_room"]
    ).total_seconds() < 10.0

    # M1: Non-telemetry mini-split holding steady at 68.2°F (heat_to=68.0) > 45 min after call
    # keeps billing cleanly because dt_mass == 0.0 >= -0.05 (not cooling coast-down)
    manager._space_mass_temps["living_room"] = 68.2
    manager._last_heating_call_utc["living_room"] = datetime.now(UTC) - timedelta(
        minutes=90
    )
    manager._last_cost_eval_utc = datetime.now(UTC) - timedelta(minutes=10)
    hass.states.async_set("sensor.lr_temp", "68.2")
    await manager.async_evaluate()
    assert manager.cost_estimates["total_heat_loss_btu_per_hr"] > 0.0
    assert manager.cost_estimates["chosen_cost_per_hr"] > 0.0

    # M2a: HVACAction.PREHEATING counts as actively calling even if room is slightly above setpoint
    hass.states.async_set("climate.lr_boiler", "heat", {"hvac_action": "preheating"})
    hass.states.async_set("sensor.lr_temp", "69.5")
    manager._last_heating_call_utc.pop("living_room", None)
    await manager.async_evaluate()
    assert "living_room" in manager._last_heating_call_utc
    assert manager.cost_estimates["chosen_cost_per_hr"] > 0.0

    # M2b: Window open clears _last_heating_call_utc latch
    hass.states.async_set("binary_sensor.lr_window", "on")
    await manager.async_evaluate()
    assert "living_room" not in manager._last_heating_call_utc


@pytest.mark.asyncio
async def test_h2_h3_counterfactual_baselines_and_odu_sensor_cop(
    hass: HomeAssistant,
) -> None:
    """Verify H2 (counterfactual HP baseline uses whole-house ODU load, not post-dispatch),
    H3 (non-modulating fossil producers aggregate whole-house load & use active efficiency),
    and ODU sensor current_cop applies low-load cycling derate when active.
    """
    from homeassistant.const import CONF_ID

    from custom_components.hvac_fusion.const import (
        CONF_ENVELOPE_SCORE,
        CONF_FLOOR_AREA,
    )

    # 3 rooms sharing a 36k ODU and a 100k atmospheric gas boiler at 15°F (boiler wins cold weather)
    hass.states.async_set("sensor.outdoor_temp", "15.0")
    for idx in (1, 2, 3):
        hass.states.async_set(f"sensor.r{idx}_temp", "66.0")

    conf = {
        CONF_NAME: "H2 H3 Home",
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_CONTROL_ENABLED: False,
        CONF_TARIFFS: {
            CONF_ELECTRIC_COST_PER_KWH: 0.25,
            CONF_GAS_COST_PER_THERM: 1.88,
        },
        CONF_PRODUCERS: {
            "odu1": {
                CONF_TYPE: "inverter_heat_pump",
                CONF_PROFILE: "generic/cold_climate_heat_pump.json",
                CONF_NOMINAL_BTU: 36000.0,
            },
            "atm_boiler": {
                CONF_TYPE: "atmospheric_boiler",
                CONF_PROFILE: "generic/atmospheric_cast_iron_boiler_gas.json",
                CONF_NOMINAL_BTU: 100000.0,
            },
        },
        CONF_SPACES: [
            {
                CONF_ID: f"room_{idx}",
                CONF_NAME: f"Room {idx}",
                CONF_TEMP_SENSOR: f"sensor.r{idx}_temp",
                CONF_FLOOR_AREA: 600.0,
                CONF_ENVELOPE_SCORE: 4.0,
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "odu1",
                        CONF_NOMINAL_BTU: 12000.0,
                    },
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "atm_boiler",
                    },
                ],
            }
            for idx in (1, 2, 3)
        ],
    }
    manager = HvacFusionManager(hass, conf, entry_id="test_h2_h3")
    await manager.async_init()
    await manager.async_evaluate()

    # H3: Each room is ~9.5k BTU/hr; 3 rooms combined = ~28.5k BTU/hr (> 25% of 83k ref -> 0% duty penalty, eff = 0.83).
    # Chosen and fossil baseline cost MUST reflect 0.83 AFUE (~$22.65/MMBtu), NOT per-room penalized ~$27/MMBtu!
    tot_btu = manager.cost_estimates["total_heat_loss_btu_per_hr"]
    assert tot_btu > 21000.0
    expected_steady_boiler_hr = (tot_btu / 1_000_000.0) * (1.88 / (0.83 * 0.100))
    assert (
        abs(
            manager.cost_estimates["fossil_fuel_baseline_cost_per_hr"]
            - expected_steady_boiler_hr
        )
        < 0.01
    )
    assert (
        abs(manager.cost_estimates["chosen_cost_per_hr"] - expected_steady_boiler_hr)
        < 0.01
    )

    # H2: Even if post-dispatch odu_load_fractions is tiny (e.g. only 1 small room on HP = 0.04),
    # counterfactual heat_pump_baseline_cost_per_hr must use whole-house baseline_odu_load_fractions!
    from hvac_crossover import ComfortRange, SpaceCondition

    hp_base_whole = manager.cost_estimates["heat_pump_baseline_cost_per_hr"]
    assert manager.last_plan is not None
    manager.last_plan.diagnostics.odu_load_fractions = {"odu1": 0.04}
    conds_15 = {
        f"room_{idx}": SpaceCondition(
            current_temp=66.0, comfort=ComfortRange(heat_to=68.0, cool_to=74.0)
        )
        for idx in (1, 2, 3)
    }
    manager._update_cost_estimates(
        manager.last_plan,
        outdoor_temp=15.0,
        space_conditions=conds_15,
    )
    assert (
        abs(manager.cost_estimates["heat_pump_baseline_cost_per_hr"] - hp_base_whole)
        < 1e-4
    )

    # Sensor ODU current_cop applies low-load cycling derate when ODU is active at low whole_odu_lf
    hass.states.async_set("sensor.outdoor_temp", "52.0")
    hass.states.async_set("sensor.r1_temp", "67.6")
    hass.states.async_set("sensor.r2_temp", "72.0")
    hass.states.async_set("sensor.r3_temp", "72.0")
    await manager.async_evaluate()
    odu_prod = manager.topology.get_producer("odu1")
    odu_sensor = HvacFusionProducerSensor(manager, odu_prod)
    sweet_cop = odu_prod.cop_at(52.0, part_load=True)
    live_cop = odu_sensor.extra_state_attributes["current_cop"]
    assert live_cop is not None
    assert live_cop < sweet_cop


@pytest.mark.asyncio
async def test_m_new_1_2_3_coast_down_rate_dry_run_telemetry_and_hp_cost_identity(
    hass: HomeAssistant,
) -> None:
    """Verify M-NEW-1 (5-min -0.5°F/hr overnight coast-down gates to $0/hr),
    M-NEW-2 (co-active unavailable emitter & dry-run shadow mode keep billing),
    and M-NEW-3 (4-room 100% HP plan has exact $0/hr savings-vs-HP & OPTIMIZED status).
    """
    from homeassistant.const import CONF_ENTITY_ID, CONF_ID

    from custom_components.hvac_fusion.const import (
        CONF_ENVELOPE_SCORE,
        CONF_FLOOR_AREA,
        DispatchEfficiencyStatus,
    )

    # M-NEW-1 + M-NEW-2: Dual-fuel space in dry-run (control_enabled=False) with an idle boiler
    # and a non-telemetry Kumo head.
    hass.states.async_set("sensor.outdoor_temp", "35.0")
    hass.states.async_set("sensor.lr_temp", "68.5")
    hass.states.async_set("climate.lr_boiler", "off", {"hvac_action": "off"})
    hass.states.async_set("climate.lr_hp", "heat", {})

    conf_m12 = {
        CONF_NAME: "M1 M2 Test",
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_CONTROL_ENABLED: False,
        CONF_TARIFFS: {
            CONF_ELECTRIC_COST_PER_KWH: 0.25,
            CONF_GAS_COST_PER_THERM: 1.88,
        },
        CONF_PRODUCERS: {
            "hp1": {
                CONF_TYPE: "inverter_heat_pump",
                CONF_PROFILE: "generic/cold_climate_heat_pump.json",
                CONF_NOMINAL_BTU: 30000.0,
            },
            "boiler1": {
                CONF_TYPE: "modulating_boiler",
                CONF_PROFILE: "generic/modulating_condensing_boiler.json",
                CONF_NOMINAL_BTU: 100000.0,
            },
        },
        CONF_SPACES: [
            {
                CONF_ID: "living_room",
                CONF_NAME: "Living Room",
                CONF_TEMP_SENSOR: "sensor.lr_temp",
                CONF_FLOOR_AREA: 800.0,
                CONF_ENVELOPE_SCORE: 4.0,
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "hp1",
                        CONF_ENTITY_ID: "climate.lr_hp",
                        CONF_NOMINAL_BTU: 15000.0,
                    },
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "boiler1",
                        CONF_ENTITY_ID: "climate.lr_boiler",
                    },
                ],
            }
        ],
    }
    mgr = HvacFusionManager(hass, conf_m12, entry_id="test_m_new_12")
    await mgr.async_init()

    # M-NEW-1: Multi-step 5-minute -0.5°F/hr overnight coast-down inside [68.0, 68.6) > 45 min after call
    # MUST gate to $0.00/hr once EMA cooling rate settles to -0.5°F/hr (< -0.25°F/hr).
    mgr._space_mass_temps["living_room"] = 68.58
    mgr._last_heating_call_utc["living_room"] = datetime.now(UTC) - timedelta(
        minutes=90
    )
    for temp_val in (68.50, 68.46, 68.42, 68.38, 68.34):
        mgr._last_cost_eval_utc = datetime.now(UTC) - timedelta(minutes=5)
        hass.states.async_set("sensor.lr_temp", str(temp_val))
        await mgr.async_evaluate()
    assert mgr.cost_estimates["total_heat_loss_btu_per_hr"] == 0.0
    assert mgr.cost_estimates["chosen_cost_per_hr"] == 0.0

    # M-NEW-2 (dry-run shadow mode): Even at 10°F where plan selects boiler (hvac_action="off"),
    # dry-run mode checks all space emitters so non-telemetry Kumo head prevents false $0/hr when curr < heat_to.
    hass.states.async_set("sensor.outdoor_temp", "10.0")
    hass.states.async_set("sensor.lr_temp", "66.0")
    mgr._last_heating_call_utc["living_room"] = datetime.now(UTC) - timedelta(
        minutes=90
    )
    await mgr.async_evaluate()
    assert mgr.cost_estimates["chosen_cost_per_hr"] > 0.0

    # Register stub climate services so control_enabled=True dispatch succeeds in test hass
    hass.services.async_register("climate", "set_hvac_mode", lambda call: None)
    hass.services.async_register("climate", "set_temperature", lambda call: None)

    # M-NEW-2 (co-active unavailable emitter in autonomous mode):
    mgr.control_enabled = True
    hass.states.async_set("climate.lr_hp", "unavailable")
    hass.states.async_set("sensor.outdoor_temp", "45.0")
    hass.states.async_set("sensor.lr_temp", "66.0")
    mgr._last_heating_call_utc["living_room"] = datetime.now(UTC) - timedelta(
        minutes=90
    )
    await mgr.async_evaluate()
    assert mgr.cost_estimates["chosen_cost_per_hr"] > 0.0

    # M-NEW-3: 4 rooms on a 36k ODU at 45°F (3 rooms steady at 68.2°F, 1 room calling at 67.9°F),
    # 100% HP dispatch MUST have chosen == heat_pump_baseline (savings_vs_hp == 0.0) & OPTIMIZED status!
    hass.states.async_set("sensor.outdoor_temp", "45.0")
    hass.states.async_set("sensor.rm1_temp", "67.9")
    for idx in (2, 3, 4):
        hass.states.async_set(f"sensor.rm{idx}_temp", "68.2")

    conf_m3 = {
        CONF_NAME: "M-NEW-3 HP Identity",
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_CONTROL_ENABLED: True,
        CONF_TARIFFS: {
            CONF_ELECTRIC_COST_PER_KWH: 0.25,
            CONF_GAS_COST_PER_THERM: 1.88,
        },
        CONF_PRODUCERS: {
            "odu1": {
                CONF_TYPE: "inverter_heat_pump",
                CONF_PROFILE: "generic/cold_climate_heat_pump.json",
                CONF_NOMINAL_BTU: 36000.0,
            },
            "boiler1": {
                CONF_TYPE: "modulating_boiler",
                CONF_PROFILE: "generic/modulating_condensing_boiler.json",
                CONF_NOMINAL_BTU: 100000.0,
            },
        },
        CONF_SPACES: [
            {
                CONF_ID: f"rm_{idx}",
                CONF_NAME: f"Room {idx}",
                CONF_TEMP_SENSOR: f"sensor.rm{idx}_temp",
                CONF_FLOOR_AREA: 400.0,
                CONF_ENVELOPE_SCORE: 4.0,
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "odu1",
                        CONF_NOMINAL_BTU: 9000.0,
                    },
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "boiler1",
                    },
                ],
            }
            for idx in (1, 2, 3, 4)
        ],
    }
    mgr3 = HvacFusionManager(hass, conf_m3, entry_id="test_m_new_3")
    await mgr3.async_init()
    await mgr3.async_evaluate()

    assert mgr3.cost_estimates["chosen_cost_per_hr"] > 0.0
    assert (
        abs(
            mgr3.cost_estimates["chosen_cost_per_hr"]
            - mgr3.cost_estimates["heat_pump_baseline_cost_per_hr"]
        )
        < 1e-6
    )
    assert mgr3.cost_estimates["savings_vs_heat_pump_per_hr"] == 0.0
    assert (
        mgr3.cost_estimates["dispatch_status"]
        == DispatchEfficiencyStatus.OPTIMIZED.value
    )


async def test_multi_odu_space_source_group_blending_no_phantom_overhead(
    hass: HomeAssistant,
) -> None:
    """Verify a 100% HP plan spanning 2 ODUs with different load fractions/COPs reports
    OPTIMIZED and $0.00/hr overhead, while RAPID_ALL_SOURCES still isolates true overhead."""
    from custom_components.hvac_fusion.climate import HvacFusionSpaceClimate
    from custom_components.hvac_fusion.const import (
        CONF_ENVELOPE_SCORE,
        CONF_FLOOR_AREA,
        DispatchEfficiencyStatus,
    )

    hass.services.async_register("climate", "set_hvac_mode", lambda call: None)
    hass.services.async_register("climate", "set_temperature", lambda call: None)
    hass.states.async_set("sensor.outdoor_temp", "45.0")
    hass.states.async_set("sensor.f1_temp", "67.5")
    hass.states.async_set("sensor.loft_temp", "67.5")

    conf = {
        CONF_NAME: "Multi-ODU Source Group Test",
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_CONTROL_ENABLED: True,
        CONF_TARIFFS: {
            CONF_ELECTRIC_COST_PER_KWH: 0.25,
            CONF_GAS_COST_PER_THERM: 2.00,
        },
        CONF_PRODUCERS: {
            "odu1": {
                CONF_TYPE: "inverter_heat_pump",
                CONF_PROFILE: "generic/cold_climate_heat_pump.json",
                CONF_NOMINAL_BTU: 28600.0,
            },
            "odu2": {
                CONF_TYPE: "inverter_heat_pump",
                CONF_PROFILE: "generic/cold_climate_heat_pump.json",
                CONF_NOMINAL_BTU: 22000.0,
            },
            "boiler": {
                CONF_TYPE: "modulating_boiler",
                CONF_PROFILE: "generic/modulating_condensing_boiler.json",
                CONF_NOMINAL_BTU: 150000.0,
            },
        },
        CONF_SPACES: [
            {
                CONF_ID: "first_floor",
                CONF_NAME: "First Floor",
                CONF_TEMP_SENSOR: "sensor.f1_temp",
                CONF_FLOOR_AREA: 800.0,
                CONF_ENVELOPE_SCORE: 6.25,
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "boiler",
                    },
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "odu1",
                        CONF_NOMINAL_BTU: 15000.0,
                    },
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "odu2",
                        CONF_NOMINAL_BTU: 12000.0,
                    },
                ],
            },
            {
                CONF_ID: "loft",
                CONF_NAME: "Loft",
                CONF_TEMP_SENSOR: "sensor.loft_temp",
                CONF_FLOOR_AREA: 600.0,
                CONF_ENVELOPE_SCORE: 6.25,
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "odu1",
                        CONF_NOMINAL_BTU: 12000.0,
                    },
                ],
            },
        ],
    }

    mgr = HvacFusionManager(hass, conf, entry_id="test_multi_odu_blend")
    await mgr.async_init()
    f1_ent = HvacFusionSpaceClimate(mgr, conf[CONF_SPACES][0])
    f1_ent.hass = hass
    f1_ent.async_write_ha_state = lambda *a, **kw: None
    mgr.register_space_entity("first_floor", f1_ent)
    loft_ent = HvacFusionSpaceClimate(mgr, conf[CONF_SPACES][1])
    loft_ent.hass = hass
    loft_ent.async_write_ha_state = lambda *a, **kw: None
    mgr.register_space_entity("loft", loft_ent)

    await mgr.async_evaluate()

    # 1. ODU1 (First Floor + Loft) has higher load fraction than ODU2 (First Floor only),
    # creating different COPs across the two heads — yet 100% HP plan must have 0 overhead.
    assert mgr.cost_estimates["chosen_cost_per_hr"] > 0.0
    assert (
        mgr.cost_estimates["dispatch_status"]
        == DispatchEfficiencyStatus.OPTIMIZED.value
    )
    assert mgr.cost_estimates["comfort_overhead_cost_per_hr"] == 0.0
    assert mgr.cost_estimates["dispatch_overhead_reason"] is None
    assert mgr.cost_estimates["savings_vs_heat_pump_per_hr"] == 0.0

    # 2. Engaging rapid_recovery (HP + Boiler simultaneously) still isolates true overhead.
    await f1_ent.async_set_rapid_recovery(enabled=True, duration_minutes=60)
    assert (
        mgr.cost_estimates["dispatch_status"]
        == DispatchEfficiencyStatus.RAPID_RECOVERY.value
    )
    assert mgr.cost_estimates["comfort_overhead_cost_per_hr"] > 0.0
    assert "Rapid recovery (First Floor)" in (
        mgr.cost_estimates["dispatch_overhead_reason"] or ""
    )


@pytest.mark.asyncio
async def test_multizone_boiler_plus_loft_no_phantom_dispatch_constraint(
    hass: HomeAssistant,
) -> None:
    """Verify First Floor + Loft at 32°F reports OPTIMIZED and $0.00/hr overhead with
    no phantom 'Dispatch constraint (Loft)' from CostTracker/coordinator divergence."""
    from custom_components.hvac_fusion.const import (
        CONF_ENVELOPE_SCORE,
        CONF_FLOOR_AREA,
        CONF_HYDRONIC_ELEMENTS,
        CONF_ZONE_ID,
        DispatchEfficiencyStatus,
    )

    hass.services.async_register("climate", "set_hvac_mode", lambda call: None)
    hass.services.async_register("climate", "set_temperature", lambda call: None)
    hass.states.async_set("sensor.outdoor_temp", "32.0")
    hass.states.async_set("sensor.f1_temp", "68.1")
    hass.states.async_set("sensor.loft_temp", "64.97")

    conf = {
        CONF_NAME: "Loft Dispatch Constraint Regression",
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_CONTROL_ENABLED: True,
        CONF_TARIFFS: {
            CONF_ELECTRIC_COST_PER_KWH: 0.26,
            CONF_GAS_COST_PER_THERM: 1.88,
        },
        CONF_PRODUCERS: {
            "boiler": {
                CONF_TYPE: "modulating_boiler",
                CONF_PROFILE: "generic/modulating_condensing_boiler.json",
                CONF_NOMINAL_BTU: 150000.0,
            },
            "odu1": {
                CONF_TYPE: "inverter_heat_pump",
                CONF_PROFILE: "generic/cold_climate_heat_pump.json",
                CONF_NOMINAL_BTU: 28600.0,
            },
            "odu2": {
                CONF_TYPE: "inverter_heat_pump",
                CONF_PROFILE: "generic/cold_climate_heat_pump.json",
                CONF_NOMINAL_BTU: 22000.0,
            },
        },
        CONF_SPACES: [
            {
                CONF_ID: "first_floor",
                CONF_NAME: "First Floor",
                CONF_TEMP_SENSOR: "sensor.f1_temp",
                CONF_FLOOR_AREA: 800.0,
                CONF_ENVELOPE_SCORE: 6.25,
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "boiler",
                        CONF_ZONE_ID: "z1",
                        CONF_HYDRONIC_ELEMENTS: [
                            {"emitter_type": "fin_tube_baseboard", "length_ft": 31.0},
                            {
                                "emitter_type": "kickspace",
                                "rated_btu_at_180f": 12045.0,
                                "fan_speed_factor": 0.85,
                                "aquastat_cutin_f": 110.0,
                            },
                        ],
                    },
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "odu1",
                        CONF_NOMINAL_BTU: 15000.0,
                    },
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "odu2",
                        CONF_NOMINAL_BTU: 12000.0,
                    },
                ],
            },
            {
                CONF_ID: "loft",
                CONF_NAME: "Loft",
                CONF_TEMP_SENSOR: "sensor.loft_temp",
                CONF_FLOOR_AREA: 600.0,
                CONF_ENVELOPE_SCORE: 6.25,
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "boiler",
                        CONF_ZONE_ID: "z3",
                        CONF_HYDRONIC_ELEMENTS: [
                            {"emitter_type": "fin_tube_baseboard", "length_ft": 46.0},
                        ],
                    },
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "odu1",
                        CONF_NOMINAL_BTU: 12000.0,
                    },
                ],
            },
        ],
    }

    mgr = HvacFusionManager(hass, conf, entry_id="test_loft_no_phantom")
    await mgr.async_init()
    await mgr.async_evaluate()

    assert mgr.cost_estimates["chosen_cost_per_hr"] > 0.0
    assert (
        mgr.cost_estimates["dispatch_status"]
        == DispatchEfficiencyStatus.OPTIMIZED.value
    )
    assert mgr.cost_estimates["comfort_overhead_cost_per_hr"] == 0.0
    assert mgr.cost_estimates["dispatch_overhead_reason"] is None
    assert (
        mgr.cost_estimates["chosen_cost_per_hr"]
        == mgr.cost_estimates["optimal_cost_per_hr"]
    )


@pytest.mark.asyncio
async def test_freeze_protection_and_producer_offline_end_to_end(
    hass: HomeAssistant,
) -> None:
    """Verify freeze-protection actuation (even when space is OFF), dry-run suppression,
    all-offline safety guard, producer sensor OFFLINE state, and unavailable-entity silence."""
    from homeassistant.components.climate import HVACAction, HVACMode

    from custom_components.hvac_fusion.climate import HvacFusionSpaceClimate
    from custom_components.hvac_fusion.const import (
        CONF_FREEZE_PROTECTION_TEMP_F,
        CONF_OFFLINE,
        CONF_ZONE_ID,
        ProducerStatus,
        RecoveryRateUnavailableReason,
    )
    from custom_components.hvac_fusion.cost_tracker import (
        estimate_space_recovery_rates,
    )
    from custom_components.hvac_fusion.sensor import HvacFusionProducerSensor

    service_calls: list[tuple[str, dict]] = []
    hass.services.async_register(
        "climate",
        "set_hvac_mode",
        lambda call: service_calls.append(("set_hvac_mode", dict(call.data))),
    )
    hass.services.async_register(
        "climate",
        "set_temperature",
        lambda call: service_calls.append(("set_temperature", dict(call.data))),
    )
    hass.states.async_set("sensor.outdoor_temp", "20.0")
    hass.states.async_set("sensor.room_temp", "43.0")
    hass.states.async_set(
        "climate.room_boiler", "off", {"min_temp": 45, "max_temp": 85}
    )
    hass.states.async_set("climate.room_hp", "unavailable")

    base_conf = {
        CONF_NAME: "Freeze & Offline Test",
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_CONTROL_ENABLED: True,
        CONF_FREEZE_PROTECTION_TEMP_F: 45.0,
        CONF_TARIFFS: {
            CONF_ELECTRIC_COST_PER_KWH: 0.25,
            CONF_GAS_COST_PER_THERM: 1.80,
        },
        CONF_PRODUCERS: {
            "boiler": {
                CONF_NAME: "Boiler",
                CONF_TYPE: "modulating_boiler",
                CONF_PROFILE: "generic/modulating_condensing_boiler.json",
                CONF_NOMINAL_BTU: 150000.0,
            },
            "odu1": {
                CONF_NAME: "ODU 1",
                CONF_TYPE: "heat_pump",
                CONF_PROFILE: "generic/cold_climate_heat_pump.json",
                CONF_NOMINAL_BTU: 24000.0,
                CONF_OFFLINE: True,
            },
        },
        CONF_SPACES: [
            {
                CONF_ID: "room",
                CONF_NAME: "Room",
                CONF_TEMP_SENSOR: "sensor.room_temp",
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "boiler",
                        CONF_ZONE_ID: "z1",
                        "entity_id": "climate.room_boiler",
                    },
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "odu1",
                        CONF_NOMINAL_BTU: 12000.0,
                        "entity_id": "climate.room_hp",
                    },
                ],
            }
        ],
    }

    # 1. Live mode, space scheduled OFF, room at 43F (< 45F), ODU1 offline ->
    #    fires online boiler, does NOT touch offline/unavailable HP, reports OFFLINE sensor!
    mgr = HvacFusionManager(hass, base_conf, entry_id="test_fp_live")
    await mgr.async_init()
    space_ent = HvacFusionSpaceClimate(mgr, base_conf[CONF_SPACES][0])
    space_ent._attr_hvac_mode = HVACMode.OFF
    mgr.register_space_entity("room", space_ent)

    odu_prod = mgr.topology.get_producer("odu1")
    odu_sensor = HvacFusionProducerSensor(mgr, odu_prod)
    assert odu_sensor.native_value == ProducerStatus.OFFLINE.value
    assert odu_sensor.extra_state_attributes["offline"] is True

    rates = estimate_space_recovery_rates(mgr.topology, 20.0, {"room": 43.0})
    assert (
        rates["room"]["sources"]["heat_pump"]["note"]
        == RecoveryRateUnavailableReason.PRODUCER_OFFLINE.value
    )

    await mgr.async_evaluate()
    assert any(
        svc == "set_hvac_mode"
        and data.get("entity_id") == "climate.room_boiler"
        and data.get("hvac_mode") == "heat"
        for svc, data in service_calls
    )
    assert not any(
        data.get("entity_id") == "climate.room_hp" for _, data in service_calls
    )
    assert space_ent.hvac_action == HVACAction.HEATING

    # 2. Dry-run mode (control_enabled=False): ZERO physical service calls sent even at 43F
    service_calls.clear()
    dry_conf = {**base_conf, CONF_CONTROL_ENABLED: False}
    mgr_dry = HvacFusionManager(hass, dry_conf, entry_id="test_fp_dry")
    await mgr_dry.async_init()
    space_ent_dry = HvacFusionSpaceClimate(mgr_dry, dry_conf[CONF_SPACES][0])
    space_ent_dry._attr_hvac_mode = HVACMode.OFF
    mgr_dry.register_space_entity("room", space_ent_dry)
    await mgr_dry.async_evaluate()
    assert service_calls == []

    # 3. All producers offline: freeze protection sends ZERO heating calls and leaves space OFF
    service_calls.clear()
    all_off_conf = {
        **base_conf,
        CONF_PRODUCERS: {
            "boiler": {**base_conf[CONF_PRODUCERS]["boiler"], CONF_OFFLINE: True},
            "odu1": {**base_conf[CONF_PRODUCERS]["odu1"], CONF_OFFLINE: True},
        },
    }
    mgr_off = HvacFusionManager(hass, all_off_conf, entry_id="test_fp_all_off")
    await mgr_off.async_init()
    space_ent_off = HvacFusionSpaceClimate(mgr_off, all_off_conf[CONF_SPACES][0])
    space_ent_off._attr_hvac_mode = HVACMode.OFF
    mgr_off.register_space_entity("room", space_ent_off)
    await mgr_off.async_evaluate()
    assert service_calls == []
    assert space_ent_off.hvac_action == HVACAction.OFF


@pytest.mark.asyncio
async def test_space_active_source_type_from_topology_producer_types(
    hass: HomeAssistant,
) -> None:
    """active_source_type derives heat_pump/fossil/hybrid strictly from topology producer types."""
    from types import SimpleNamespace

    from hvac_crossover import HvacAction, HvacMode, ProducerType, SpaceDirective

    from custom_components.hvac_fusion.climate import HvacFusionSpaceClimate
    from custom_components.hvac_fusion.const import ActiveSourceType

    # Use non-descriptive producer IDs to prove zero string-guessing
    topology = SimpleNamespace(
        producers=[
            SimpleNamespace(
                id="alpha_unit", producer_type=ProducerType.INVERTER_HEAT_PUMP
            ),
            SimpleNamespace(
                id="beta_unit", producer_type=ProducerType.MODULATING_BOILER
            ),
            SimpleNamespace(id="gamma_unit", producer_type=ProducerType.FURNACE),
        ],
        spaces=[
            SimpleNamespace(
                id="den",
                emitters=[
                    SimpleNamespace(id="den_alpha_0", producer_id="alpha_unit"),
                    SimpleNamespace(id="den_beta_0", producer_id="beta_unit"),
                    SimpleNamespace(id="den_gamma_0", producer_id="gamma_unit"),
                ],
            )
        ],
    )
    mgr = MagicMock()
    mgr.hass = hass
    mgr.topology = topology
    mgr.last_plan = None
    mgr.get_space_temp_synthesis = MagicMock(return_value=None)
    mgr.get_space_current_temp = MagicMock(return_value=68.0)
    mgr.get_space_window_open = MagicMock(return_value=False)
    mgr.is_schedule_locked = MagicMock(return_value=False)

    space_ent = HvacFusionSpaceClimate(
        mgr,
        {
            CONF_ID: "den",
            CONF_NAME: "Den",
            CONF_EMITTERS: [
                {"type": "mini_split", "producer_id": "alpha_unit"},
                {"type": "hydronic", "producer_id": "beta_unit"},
            ],
        },
    )

    # Initial / idle
    assert space_ent.extra_state_attributes["active_source_type"] is None

    # Heat pump only
    space_ent.update_from_directive(
        SpaceDirective(
            space_id="den",
            hvac_mode=HvacMode.HEAT,
            target_temp=70.0,
            action=HvacAction.HEATING,
            active_producer_id="alpha_unit",
            active_delivery_unit_ids=["den_alpha_0"],
        ),
        None,
    )
    assert (
        space_ent.extra_state_attributes["active_source_type"]
        == ActiveSourceType.HEAT_PUMP.value
    )

    # Boiler (fossil) only
    space_ent.update_from_directive(
        SpaceDirective(
            space_id="den",
            hvac_mode=HvacMode.HEAT,
            target_temp=70.0,
            action=HvacAction.HEATING,
            active_producer_id="beta_unit",
            active_delivery_unit_ids=["den_beta_0"],
        ),
        None,
    )
    assert (
        space_ent.extra_state_attributes["active_source_type"]
        == ActiveSourceType.FOSSIL.value
    )

    # Furnace (fossil) only
    space_ent.update_from_directive(
        SpaceDirective(
            space_id="den",
            hvac_mode=HvacMode.HEAT,
            target_temp=70.0,
            action=HvacAction.HEATING,
            active_producer_id="gamma_unit",
            active_delivery_unit_ids=["den_gamma_0"],
        ),
        None,
    )
    assert (
        space_ent.extra_state_attributes["active_source_type"]
        == ActiveSourceType.FOSSIL.value
    )

    # Heat pump + Boiler -> hybrid
    space_ent.update_from_directive(
        SpaceDirective(
            space_id="den",
            hvac_mode=HvacMode.HEAT,
            target_temp=70.0,
            action=HvacAction.HEATING,
            active_producer_id="alpha_unit",
            active_delivery_unit_ids=["den_alpha_0", "den_beta_0"],
        ),
        None,
    )
    assert (
        space_ent.extra_state_attributes["active_source_type"]
        == ActiveSourceType.HYBRID.value
    )

    # Cleared on None directive
    space_ent.update_from_directive(None, None)
    assert space_ent.extra_state_attributes["active_source_type"] is None


@pytest.mark.asyncio
async def test_shortened_cost_sensor_names_preserve_stable_entity_ids(
    hass: HomeAssistant,
) -> None:
    """Shortened cost/savings sensor display names keep stable estimated_* entity_ids."""
    hass.states.async_set("sensor.outdoor_temp", "32.0")
    hass.states.async_set("sensor.living_room_temp", "68.0")

    entry = MockConfigEntry(
        domain=DOMAIN,
        title="HVAC Fusion",
        data={
            "name": "HVAC Fusion",
            "outdoor_temperature_entity": "sensor.outdoor_temp",
            "control_enabled": False,
            "producers": {
                "hp": {
                    "name": "Heat Pump",
                    "type": "heat_pump",
                    "profile": "generic/cold_climate_heat_pump.json",
                },
                "boiler": {
                    "name": "Boiler",
                    "type": "boiler",
                    "profile": "generic/modulating_condensing_boiler.json",
                },
            },
            "spaces": [
                {
                    "id": "living_room",
                    "name": "Living Room",
                    "temp_sensor": "sensor.living_room_temp",
                    "floor_area_sqft": 400,
                    "emitters": [
                        {"type": "mini_split", "producer": "hp"},
                        {"type": "hydronic", "producer": "boiler"},
                    ],
                }
            ],
        },
        options={},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    # Enabled-by-default cost & savings sensors keep stable estimated_* entity_ids
    # while displaying concise friendly names.
    rate_state = hass.states.get("sensor.hvac_fusion_estimated_heating_cost_rate")
    assert rate_state is not None
    assert rate_state.attributes["friendly_name"] == "HVAC Fusion Heating cost rate"

    savings_state = hass.states.get(
        "sensor.hvac_fusion_estimated_savings_vs_fossil_fuel"
    )
    assert savings_state is not None
    assert savings_state.attributes["friendly_name"] == "HVAC Fusion Savings vs fossil"

    # Opt-in stacked cost sensors also expose concise display names and stable object IDs.
    from custom_components.hvac_fusion.sensor import _build_cost_sensors

    manager = hass.data[DOMAIN][entry.entry_id]
    by_key = {s._attr_translation_key: s for s in _build_cost_sensors(manager)}
    assert by_key["estimated_optimal_heating_cost"].name == "Optimal cost"
    assert (
        by_key["estimated_optimal_heating_cost"].suggested_object_id
        == "estimated_optimal_heating_cost"
    )
    assert by_key["estimated_comfort_overhead_cost"].name == "Comfort overhead"
    assert by_key["estimated_positive_savings_vs_fossil_fuel"].name == "Saved vs fossil"
    assert by_key["estimated_positive_savings_vs_heat_pump"].name == "Saved vs HP"

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
