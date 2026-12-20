"""Regression test: async_evaluate must not crash when a space temperature sensor
is unavailable (returns None) at startup or during a transient sensor dropout.

Before the fix, SpaceCondition(current_temp=None) was passed to the coordinator,
which then crashed with:
    TypeError: unsupported operand type(s) for -: 'float' and 'NoneType'
inside RecoveryEngine.is_space_in_recovery -> ComfortRange.heat_deficit.
"""

from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.const import CONF_ENTITY_ID, CONF_ID, CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import issue_registry as ir

from custom_components.hvac_fusion import HvacFusionManager
from custom_components.hvac_fusion.const import (
    CONF_CONTROL_ENABLED,
    CONF_ELECTRIC_COST_PER_KWH,
    CONF_EMITTERS,
    CONF_GAS_COST_PER_THERM,
    CONF_NOMINAL_BTU,
    CONF_OUTDOOR_TEMPERATURE_ENTITY,
    CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES,
    CONF_PRODUCER,
    CONF_PRODUCERS,
    CONF_PROFILE,
    CONF_SPACES,
    CONF_TARIFFS,
    CONF_TEMP_SENSOR,
    CONF_TYPE,
    DOMAIN,
    OUTDOOR_TEMP_READING_TTL,
    OUTDOOR_TEMP_REPAIR_THRESHOLD,
    OUTDOOR_TEMP_STALE_AFTER,
    OUTDOOR_TEMP_UNAVAILABLE_ISSUE_ID,
    OutdoorTempSource,
)
from custom_components.hvac_fusion.sensor import (
    HvacFusionEconomicCrossoverTemperatureSensor,
)


def _make_conf():
    return {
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
                CONF_TEMP_SENSOR: "sensor.living_room_temp",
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


def _make_manager(mock_hass):
    from hvac_crossover import CoordinatorConfig, DualFuelCoordinator, TariffSchedule

    manager = HvacFusionManager(mock_hass, _make_conf())
    manager.topology = manager._build_topology()
    manager.tariffs = TariffSchedule(
        gas_cost_per_therm=1.50, propane_cost_per_gal=0.0, elec_cost_per_kwh=0.25
    )
    manager.coordinator = DualFuelCoordinator(manager.topology, CoordinatorConfig())
    return manager


@pytest.fixture
def mock_hass():
    """Create a mock HomeAssistant instance."""
    hass = MagicMock(spec=HomeAssistant)
    hass.states = MagicMock()
    hass.services = MagicMock()
    hass.services.async_call = AsyncMock()
    return hass


@pytest.mark.asyncio
async def test_evaluate_does_not_crash_when_temp_sensor_unavailable(mock_hass) -> None:
    """Regression: async_evaluate must skip spaces whose temp sensor is unavailable."""
    manager = _make_manager(mock_hass)

    def mock_states_get(entity_id):
        if entity_id == "sensor.outdoor_temp":
            s = MagicMock()
            s.state = "35.0"
            s.attributes = {}
            return s
        s = MagicMock()
        s.state = "unavailable"
        s.attributes = {}
        return s

    mock_hass.states.get = mock_states_get

    # Must not raise
    await manager.async_evaluate()

    assert manager.last_plan is not None


@pytest.mark.asyncio
async def test_evaluate_includes_space_when_temp_available(mock_hass) -> None:
    """When temp sensor is available, the space should be included in evaluation."""
    manager = _make_manager(mock_hass)

    def mock_states_get(entity_id):
        s = MagicMock()
        if entity_id == "sensor.outdoor_temp":
            s.state = "25.0"
            s.attributes = {}
        elif entity_id == "sensor.living_room_temp":
            s.state = "62.0"
            s.attributes = {}
        else:
            s.state = "unavailable"
            s.attributes = {}
        return s

    mock_hass.states.get = mock_states_get

    await manager.async_evaluate()

    assert manager.last_plan is not None
    assert "living_room" in manager.last_plan.space_directives


def _make_dual_fuel_conf(fallbacks: list[str] | None = None) -> dict:
    conf = {
        CONF_NAME: "Test Fusion",
        CONF_CONTROL_ENABLED: False,
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.pws_outdoor_temp",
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
            "boiler": {
                CONF_TYPE: "modulating_boiler",
                CONF_NOMINAL_BTU: 150000.0,
            },
        },
        CONF_SPACES: [
            {
                CONF_ID: "living_room",
                CONF_NAME: "Living Room",
                CONF_TEMP_SENSOR: "sensor.living_room_temp",
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "hp",
                        CONF_ENTITY_ID: "climate.lr_hp",
                        CONF_NOMINAL_BTU: 12000.0,
                    },
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "boiler",
                        CONF_ENTITY_ID: "climate.lr_boiler",
                        "zone_id": "z1",
                    },
                ],
            }
        ],
    }
    if fallbacks is not None:
        conf[CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES] = fallbacks
    return conf


@pytest.mark.asyncio
async def test_outdoor_temp_primary_to_weather_fallback_and_stale_failover(
    hass: HomeAssistant,
) -> None:
    """Primary unavailable or stale fails over to fallback weather.* entity."""
    t0 = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)
    hass.states.async_set("sensor.living_room_temp", "64.0")
    hass.states.async_set("sensor.pws_outdoor_temp", "unavailable")
    hass.states.async_set("weather.home_nws", "cloudy", {"temperature": 22.5})

    manager = HvacFusionManager(
        hass,
        _make_dual_fuel_conf(fallbacks=["weather.home_nws"]),
        entry_id="entry_fallback",
    )
    await manager.async_init()

    with patch("homeassistant.util.dt.utcnow", return_value=t0):
        await manager.async_evaluate()

    assert manager.outdoor_temp_source == OutdoorTempSource.FALLBACK
    assert manager.outdoor_temp_active_entity == "weather.home_nws"
    assert manager.get_outdoor_temp() == pytest.approx(22.5)
    assert manager.last_plan is not None
    assert manager.last_plan.diagnostics.outdoor_temp_unavailable is False

    # Stale primary (last_reported > 2h old) also fails over to fresh fallback
    hass.states.async_set("sensor.pws_outdoor_temp", "45.0")
    st_pws = hass.states.get("sensor.pws_outdoor_temp")
    object.__setattr__(
        st_pws,
        "last_reported",
        t0 - OUTDOOR_TEMP_STALE_AFTER - timedelta(minutes=2),
    )
    st_nws = hass.states.get("weather.home_nws")
    object.__setattr__(st_nws, "last_reported", t0 - timedelta(minutes=5))

    with patch("homeassistant.util.dt.utcnow", return_value=t0):
        await manager.async_evaluate()

    assert manager.outdoor_temp_source == OutdoorTempSource.FALLBACK
    assert manager.outdoor_temp_active_entity == "weather.home_nws"

    # Fresh primary recovers back to PRIMARY
    object.__setattr__(st_pws, "last_reported", t0 - timedelta(minutes=1))
    with patch("homeassistant.util.dt.utcnow", return_value=t0):
        await manager.async_evaluate()
        assert manager.get_outdoor_temp() == pytest.approx(45.0)

    assert manager.outdoor_temp_source == OutdoorTempSource.PRIMARY
    assert manager.outdoor_temp_active_entity == "sensor.pws_outdoor_temp"


@pytest.mark.asyncio
async def test_outdoor_temp_lkg_ttl_degraded_failsafe_cost_pause_and_repair_issue(
    hass: HomeAssistant,
) -> None:
    """
    When all outdoor sources go offline:
    1. Holds LKG within TTL (CACHED).
    2. Raises HA Repair Issue past threshold.
    3. Expires past TTL -> UNAVAILABLE (None, NOT 35.0°F), pauses cumulative costs,
       fails safe to boiler, and reports provenance on crossover sensor.
    4. Auto-clears HA Repair Issue upon recovery.
    """
    t0 = datetime(2026, 12, 20, 12, 0, 0, tzinfo=UTC)
    hass.states.async_set("sensor.living_room_temp", "64.0")
    hass.states.async_set("sensor.pws_outdoor_temp", "48.0")
    hass.states.async_set("climate.lr_hp", "heat", {"temperature": 68.0})
    hass.states.async_set("climate.lr_boiler", "off", {"temperature": 68.0})

    manager = HvacFusionManager(
        hass,
        _make_dual_fuel_conf(fallbacks=[]),
        entry_id="entry_outage",
    )
    await manager.async_init()
    xover_sensor = HvacFusionEconomicCrossoverTemperatureSensor(manager)

    # Initial healthy reading at t0 (48°F -> HP preferred)
    st_pws = hass.states.get("sensor.pws_outdoor_temp")
    object.__setattr__(st_pws, "last_reported", t0)
    with patch("homeassistant.util.dt.utcnow", return_value=t0):
        await manager.async_evaluate()
    assert manager.outdoor_temp_source == OutdoorTempSource.PRIMARY
    assert manager.cost_estimates["chosen_cost_per_hr"] is not None

    # Advance 10m still healthy so cumulative cost becomes positive
    t1 = t0 + timedelta(minutes=10)
    object.__setattr__(st_pws, "last_reported", t1)
    with patch("homeassistant.util.dt.utcnow", return_value=t1):
        await manager.async_evaluate()
    cost_before_outage = manager.cumulative_estimated_cost
    assert cost_before_outage > 0.0

    # Primary drops offline at t2 -> within LKG TTL -> CACHED (48.0°F), no repair issue yet
    hass.states.async_set("sensor.pws_outdoor_temp", "unavailable")
    t2 = t1 + timedelta(minutes=10)
    with patch("homeassistant.util.dt.utcnow", return_value=t2):
        await manager.async_evaluate()
        assert manager.get_outdoor_temp() == pytest.approx(48.0)
    assert manager.outdoor_temp_source == OutdoorTempSource.CACHED
    assert (
        ir.async_get(hass).async_get_issue(DOMAIN, OUTDOOR_TEMP_UNAVAILABLE_ISSUE_ID)
        is None
    )

    # Past repair threshold (35 min into outage) -> Repair Issue raised
    t3 = t2 + OUTDOOR_TEMP_REPAIR_THRESHOLD + timedelta(minutes=5)
    with patch("homeassistant.util.dt.utcnow", return_value=t3):
        await manager.async_evaluate()
    assert (
        ir.async_get(hass).async_get_issue(DOMAIN, OUTDOOR_TEMP_UNAVAILABLE_ISSUE_ID)
        is not None
    )

    # Past reading TTL -> UNAVAILABLE (None, NEVER 35.0°F), boiler fail-safe, cost integration paused
    cost_at_cache_end = manager.cumulative_estimated_cost
    t4 = t1 + OUTDOOR_TEMP_READING_TTL + timedelta(minutes=5)
    with patch("homeassistant.util.dt.utcnow", return_value=t4):
        await manager.async_evaluate()
        assert manager.get_outdoor_temp() is None
    assert manager.outdoor_temp_source == OutdoorTempSource.UNAVAILABLE
    assert manager.last_plan is not None
    assert manager.last_plan.diagnostics.outdoor_temp_unavailable is True
    assert (
        manager.last_plan.space_directives["living_room"].active_producer_id == "boiler"
    )
    assert manager.cost_estimates["chosen_cost_per_hr"] is None
    assert manager.cumulative_estimated_cost == pytest.approx(cost_at_cache_end)

    attrs = xover_sensor.extra_state_attributes
    assert attrs["outdoor_temp_source"] == OutdoorTempSource.UNAVAILABLE.value
    assert attrs["outdoor_temp_entity"] is None

    # Recovery clears Repair Issue cleanly
    t5 = t4 + timedelta(minutes=10)
    hass.states.async_set("sensor.pws_outdoor_temp", "25.0")
    st_rec = hass.states.get("sensor.pws_outdoor_temp")
    object.__setattr__(st_rec, "last_reported", t5)
    with patch("homeassistant.util.dt.utcnow", return_value=t5):
        await manager.async_evaluate()
    assert manager.outdoor_temp_source == OutdoorTempSource.PRIMARY
    assert (
        ir.async_get(hass).async_get_issue(DOMAIN, OUTDOOR_TEMP_UNAVAILABLE_ISSUE_ID)
        is None
    )
