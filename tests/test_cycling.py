"""Tests for setpoint-limit cycling and subsidiary actuation in HVAC Fusion."""

from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.const import CONF_ENTITY_ID, CONF_ID, CONF_NAME
from homeassistant.core import HomeAssistant
from hvac_crossover import (
    HvacAction as LibHvacAction,
)
from hvac_crossover import (
    HvacMode as LibHvacMode,
)
from hvac_crossover import (
    SpaceDirective,
)

from custom_components.hvac_fusion import HvacFusionManager
from custom_components.hvac_fusion.const import (
    CONF_CYCLING_BAND,
    CONF_ELECTRIC_COST_PER_KWH,
    CONF_EMITTERS,
    CONF_GAS_COST_PER_THERM,
    CONF_NOMINAL_BTU,
    CONF_OUTDOOR_TEMPERATURE_ENTITY,
    CONF_PRODUCER,
    CONF_PRODUCERS,
    CONF_SPACES,
    CONF_TARIFFS,
    CONF_TEMP_SENSOR,
    CONF_TYPE,
    CONF_ZONE_ID,
)


@pytest.fixture
def mock_hass():
    """Create a mock HomeAssistant instance."""
    hass = MagicMock(spec=HomeAssistant)
    hass.states = MagicMock()
    hass.services = MagicMock()
    hass.services.async_call = AsyncMock()
    return hass


@pytest.fixture
def basic_config():
    """Return standard test configuration with one space and two emitters (mini_split + hydronic)."""
    return {
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_CYCLING_BAND: 2.0,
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
                CONF_TEMP_SENSOR: "sensor.lr_temp",
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "heatpump",
                        CONF_ENTITY_ID: "climate.lr_minisplit",
                        CONF_NOMINAL_BTU: 12000.0,
                    },
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "boiler",
                        CONF_ENTITY_ID: "climate.lr_hydronic",
                        CONF_ZONE_ID: "z1",
                    },
                ],
            }
        ],
    }


def make_state(state="heat", attributes=None):
    """Helper to create a mock HA state object."""
    mock = MagicMock()
    mock.state = state
    mock.attributes = attributes or {}
    return mock


@pytest.mark.asyncio
async def test_normal_unclamped_operation(mock_hass, basic_config):
    """When target temp is within emitter limits, setpoint is applied directly without cycling."""
    manager = HvacFusionManager(mock_hass, basic_config)
    # Emitter entity map & setup
    ms_e_id = "living_room_heatpump_0"
    manager.emitter_entity_map[ms_e_id] = "climate.lr_minisplit"
    manager.emitter_types[ms_e_id] = "mini_split"

    # Mini split limits: min=61, max=86. Target=68 -> within limits
    mock_hass.states.get.return_value = make_state(
        "heat", {"min_temp": 61.0, "max_temp": 86.0, "temperature": 65.0}
    )

    plan = MagicMock()
    plan.producer_directives = {}
    plan.space_directives = {
        "living_room": SpaceDirective(
            space_id="living_room",
            action=LibHvacAction.HEATING,
            hvac_mode=LibHvacMode.HEAT,
            target_temp=68.0,
            active_delivery_unit_ids=[ms_e_id],
        )
    }

    await manager._dispatch_subsidiary_commands(plan, dry_run=False)

    # Should not be in cycling state
    assert ms_e_id not in manager._cycling_state

    # Should call set_temperature with 68.0
    mock_hass.services.async_call.assert_any_call(
        "climate",
        "set_temperature",
        {"entity_id": "climate.lr_minisplit", "temperature": 68.0},
        blocking=True,
    )


@pytest.mark.asyncio
async def test_mini_split_heat_clamped_cycles_on_when_cold(mock_hass, basic_config):
    """When target (e.g. 58) is clamped to min_temp (61), turn ON when space temp < ideal - band."""
    manager = HvacFusionManager(mock_hass, basic_config)
    ms_e_id = "living_room_heatpump_0"
    manager.emitter_entity_map[ms_e_id] = "climate.lr_minisplit"
    manager.emitter_types[ms_e_id] = "mini_split"

    # Space temp = 55 (below ideal 58 - band 2 = 56)
    def states_get(entity_id):
        if entity_id == "sensor.lr_temp":
            return make_state("55.0", {"current_temperature": 55.0})
        if entity_id == "climate.lr_minisplit":
            return make_state(
                "off", {"min_temp": 61.0, "max_temp": 86.0, "temperature": 61.0}
            )
        return None

    mock_hass.states.get.side_effect = states_get

    plan = MagicMock()
    plan.producer_directives = {}
    plan.space_directives = {
        "living_room": SpaceDirective(
            space_id="living_room",
            action=LibHvacAction.HEATING,
            hvac_mode=LibHvacMode.HEAT,
            target_temp=58.0,  # Clamped because min is 61.0
            active_delivery_unit_ids=[ms_e_id],
        )
    }

    await manager._dispatch_subsidiary_commands(plan, dry_run=False)

    # Cycling state should now be True (ON)
    assert manager._cycling_state.get(ms_e_id) is True

    # off_threshold = 58 + 2 = 60. min_temp = 61. cycle_on_temp = max(60, 61) = 61.0
    mock_hass.services.async_call.assert_any_call(
        "climate",
        "set_hvac_mode",
        {"entity_id": "climate.lr_minisplit", "hvac_mode": "heat"},
        blocking=True,
    )
    mock_hass.services.async_call.assert_any_call(
        "climate",
        "set_temperature",
        {"entity_id": "climate.lr_minisplit", "temperature": 61.0},
        blocking=True,
    )


@pytest.mark.asyncio
async def test_mini_split_heat_clamped_cycles_off_when_warm(mock_hass, basic_config):
    """When cycling is active and space warms above off_threshold (ideal + band), turn OFF."""
    manager = HvacFusionManager(mock_hass, basic_config)
    ms_e_id = "living_room_heatpump_0"
    manager.emitter_entity_map[ms_e_id] = "climate.lr_minisplit"
    manager.emitter_types[ms_e_id] = "mini_split"
    # Pre-condition: currently in ON phase of cycling
    manager._cycling_state[ms_e_id] = True

    # Space temp = 60.5 (above ideal 58 + band 2 = 60.0)
    def states_get(entity_id):
        if entity_id == "sensor.lr_temp":
            return make_state("60.5", {"current_temperature": 60.5})
        if entity_id == "climate.lr_minisplit":
            return make_state(
                "heat", {"min_temp": 61.0, "max_temp": 86.0, "temperature": 61.0}
            )
        return None

    mock_hass.states.get.side_effect = states_get

    plan = MagicMock()
    plan.producer_directives = {}
    plan.space_directives = {
        "living_room": SpaceDirective(
            space_id="living_room",
            action=LibHvacAction.HEATING,
            hvac_mode=LibHvacMode.HEAT,
            target_temp=58.0,
            active_delivery_unit_ids=[ms_e_id],
        )
    }

    await manager._dispatch_subsidiary_commands(plan, dry_run=False)

    # Cycling state should transition to False (OFF)
    assert manager._cycling_state.get(ms_e_id) is False

    # Commanded to off
    mock_hass.services.async_call.assert_any_call(
        "climate",
        "set_hvac_mode",
        {"entity_id": "climate.lr_minisplit", "hvac_mode": "off"},
        blocking=True,
    )


@pytest.mark.asyncio
async def test_cooling_clamped_cycles_correctly(mock_hass, basic_config):
    """Test symmetric cooling hysteresis: turn ON above ideal+band, OFF below ideal-band."""
    manager = HvacFusionManager(mock_hass, basic_config)
    ms_e_id = "living_room_heatpump_0"
    manager.emitter_entity_map[ms_e_id] = "climate.lr_minisplit"
    manager.emitter_types[ms_e_id] = "mini_split"

    # Ideal = 88, max_temp = 86 -> clamped to 86
    # on_threshold = 88 + 2 = 90. Space temp = 91 -> should turn ON
    def states_get(entity_id):
        if entity_id == "sensor.lr_temp":
            return make_state("91.0", {"current_temperature": 91.0})
        if entity_id == "climate.lr_minisplit":
            return make_state(
                "off", {"min_temp": 61.0, "max_temp": 86.0, "temperature": 86.0}
            )
        return None

    mock_hass.states.get.side_effect = states_get

    plan = MagicMock()
    plan.producer_directives = {}
    plan.space_directives = {
        "living_room": SpaceDirective(
            space_id="living_room",
            action=LibHvacAction.COOLING,
            hvac_mode=LibHvacMode.COOL,
            target_temp=88.0,
            active_delivery_unit_ids=[ms_e_id],
        )
    }

    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    assert manager._cycling_state.get(ms_e_id) is True

    # Now space cools down to 85.0 (below off_threshold 88 - 2 = 86)
    def states_get_cooled(entity_id):
        if entity_id == "sensor.lr_temp":
            return make_state("85.0", {"current_temperature": 85.0})
        if entity_id == "climate.lr_minisplit":
            return make_state(
                "cool", {"min_temp": 61.0, "max_temp": 86.0, "temperature": 86.0}
            )
        return None

    mock_hass.states.get.side_effect = states_get_cooled
    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    assert manager._cycling_state.get(ms_e_id) is False


@pytest.mark.asyncio
async def test_sensor_unavailable_fallback(mock_hass, basic_config):
    """If space temp sensor is unavailable, fall back gracefully to clamped setpoint."""
    manager = HvacFusionManager(mock_hass, basic_config)
    ms_e_id = "living_room_heatpump_0"
    manager.emitter_entity_map[ms_e_id] = "climate.lr_minisplit"
    manager.emitter_types[ms_e_id] = "mini_split"

    # Sensor unavailable
    def states_get(entity_id):
        if entity_id == "sensor.lr_temp":
            return make_state("unavailable")
        if entity_id == "climate.lr_minisplit":
            return make_state(
                "off", {"min_temp": 61.0, "max_temp": 86.0, "temperature": 65.0}
            )
        return None

    mock_hass.states.get.side_effect = states_get

    plan = MagicMock()
    plan.producer_directives = {}
    plan.space_directives = {
        "living_room": SpaceDirective(
            space_id="living_room",
            action=LibHvacAction.HEATING,
            hvac_mode=LibHvacMode.HEAT,
            target_temp=58.0,
            active_delivery_unit_ids=[ms_e_id],
        )
    }

    await manager._dispatch_subsidiary_commands(plan, dry_run=False)

    # Should not stay in cycling state
    assert ms_e_id not in manager._cycling_state
    # Direct clamped fallback call: min_temp is 61.0
    mock_hass.services.async_call.assert_any_call(
        "climate",
        "set_temperature",
        {"entity_id": "climate.lr_minisplit", "temperature": 61.0},
        blocking=True,
    )


@pytest.mark.asyncio
async def test_clearing_cycling_when_unclamped_or_inactive(mock_hass, basic_config):
    """Cycling state is removed once the emitter is no longer clamped or is switched off."""
    manager = HvacFusionManager(mock_hass, basic_config)
    ms_e_id = "living_room_heatpump_0"
    manager.emitter_entity_map[ms_e_id] = "climate.lr_minisplit"
    manager.emitter_types[ms_e_id] = "mini_split"
    manager._cycling_state[ms_e_id] = True

    mock_hass.states.get.return_value = make_state(
        "off", {"min_temp": 61.0, "max_temp": 86.0}
    )

    # Plan sets space to OFF
    plan = MagicMock()
    plan.producer_directives = {}
    plan.space_directives = {
        "living_room": SpaceDirective(
            space_id="living_room",
            action=LibHvacAction.OFF,
            hvac_mode=LibHvacMode.OFF,
            target_temp=None,
            active_delivery_unit_ids=[],
        )
    }

    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    assert ms_e_id not in manager._cycling_state


@pytest.mark.asyncio
async def test_clamped_starting_in_off_phase_tracks_cycling_state(
    mock_hass, basic_config
):
    """A newly clamped emitter starting above on_threshold still records cycling state (OFF)."""
    manager = HvacFusionManager(mock_hass, basic_config)
    ms_e_id = "living_room_heatpump_0"
    manager.emitter_entity_map[ms_e_id] = "climate.lr_minisplit"
    manager.emitter_types[ms_e_id] = "mini_split"

    # Ideal = 62 (below min_temp = 64 -> clamped), space is 69 (well above on_threshold = 60)
    def states_get(entity_id):
        if entity_id == "sensor.lr_temp":
            return make_state("69.0", {"current_temperature": 69.0})
        if entity_id == "climate.lr_minisplit":
            return make_state(
                "heat", {"min_temp": 64.0, "max_temp": 86.0, "temperature": 69.0}
            )
        return None

    mock_hass.states.get.side_effect = states_get

    plan = MagicMock()
    plan.producer_directives = {}
    plan.space_directives = {
        "living_room": SpaceDirective(
            space_id="living_room",
            action=LibHvacAction.IDLE,
            hvac_mode=LibHvacMode.HEAT,
            target_temp=62.0,
            active_delivery_unit_ids=[ms_e_id],
        )
    }

    await manager._dispatch_subsidiary_commands(plan, dry_run=False)

    assert ms_e_id in manager._cycling_state
    assert manager._cycling_state[ms_e_id] is False
    mock_hass.services.async_call.assert_any_call(
        "climate",
        "set_hvac_mode",
        {"entity_id": "climate.lr_minisplit", "hvac_mode": "off"},
        blocking=True,
    )


@pytest.mark.asyncio
async def test_mini_split_overshoot_standby_hysteresis_and_offset_safety(
    mock_hass, basic_config
):
    """Verify overshoot standby parks unclamped HEAT mini-split OFF at >= target+2°F,
    holds until <= target+1°F, and compares against base_temp rather than offset ideal_temp.
    """
    from hvac_crossover import RecoveryMode

    manager = HvacFusionManager(mock_hass, basic_config)
    ms_e_id = "living_room_heatpump_0"
    manager.emitter_entity_map[ms_e_id] = "climate.lr_minisplit"
    manager.emitter_types[ms_e_id] = "mini_split"
    # Negative offset (like Kitchen Cassette -6°F): base_temp=68 -> ideal_temp=62 (unclamped at min_temp=61)
    manager.emitter_offsets[ms_e_id] = -6.0

    current_room = {"temp": 68.5, "mode": "heat", "setpoint": 62.0}

    def states_get(entity_id):
        if entity_id == "sensor.lr_temp":
            return make_state(str(current_room["temp"]))
        if entity_id == "climate.lr_minisplit":
            return make_state(
                current_room["mode"],
                {
                    "min_temp": 61.0,
                    "max_temp": 86.0,
                    "temperature": current_room["setpoint"],
                },
            )
        return None

    mock_hass.states.get.side_effect = states_get

    plan = MagicMock()
    plan.producer_directives = {}
    plan.space_directives = {
        "living_room": SpaceDirective(
            space_id="living_room",
            action=LibHvacAction.IDLE,
            hvac_mode=LibHvacMode.HEAT,
            target_temp=68.0,
            active_delivery_unit_ids=[ms_e_id],
        )
    }

    # 1. Room at 68.5°F vs base_temp 68.0°F (despite ideal_temp 62.0°F from -6°F offset):
    #    MUST NOT enter overshoot standby because 68.5 < 68.0 + 2.0!
    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    assert ms_e_id not in manager._overshoot_standby
    assert ms_e_id not in manager._cycling_state

    # 2. Setback drops target to 64.0°F while room is 67.7°F (>= 64.0 + 2.0 = 66.0°F):
    #    MUST park OFF to stop thermo-off fan bleed.
    manager.emitter_offsets[ms_e_id] = 0.0
    plan.space_directives["living_room"].target_temp = 64.0
    current_room["temp"] = 67.7
    mock_hass.services.async_call.reset_mock()
    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    assert ms_e_id in manager._overshoot_standby
    mock_hass.services.async_call.assert_called_once_with(
        "climate",
        "set_hvac_mode",
        {"entity_id": "climate.lr_minisplit", "hvac_mode": "off"},
        blocking=True,
    )

    # 3. Room cools to 65.5°F (inside hysteresis band 65.0 < 65.5 < 66.0): stays OFF
    current_room["temp"] = 65.5
    current_room["mode"] = "off"
    mock_hass.services.async_call.reset_mock()
    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    assert ms_e_id in manager._overshoot_standby
    mock_hass.services.async_call.assert_not_called()

    # 4. Room cools to 65.0°F (<= 64.0 + 1.0 re-arm threshold): exits standby and re-arms HEAT
    current_room["temp"] = 65.0
    mock_hass.services.async_call.reset_mock()
    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    assert ms_e_id not in manager._overshoot_standby
    mock_hass.services.async_call.assert_any_call(
        "climate",
        "set_hvac_mode",
        {"entity_id": "climate.lr_minisplit", "hvac_mode": "heat"},
        blocking=True,
    )
    mock_hass.services.async_call.assert_any_call(
        "climate",
        "set_temperature",
        {"entity_id": "climate.lr_minisplit", "temperature": 64.0},
        blocking=True,
    )

    # 5. RAPID_ALL_SOURCES bypasses overshoot standby even if room >= target + 2.0°F
    current_room["temp"] = 67.7
    current_room["mode"] = "off"
    plan.space_directives["living_room"].recovery_mode = RecoveryMode.RAPID_ALL_SOURCES
    mock_hass.services.async_call.reset_mock()
    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    assert ms_e_id not in manager._overshoot_standby
    mock_hass.services.async_call.assert_any_call(
        "climate",
        "set_hvac_mode",
        {"entity_id": "climate.lr_minisplit", "hvac_mode": "heat"},
        blocking=True,
    )


@pytest.mark.asyncio
async def test_m3_l3_prefix_space_isolation_standby_clearing_and_climate_action(
    mock_hass,
):
    """Verify M3 (prefix-overlapping spaces 'bed' and 'bed_master' do not clobber standby),
    standby clearing on inactive/COOL/unavailable, and L3 (climate.py reports IDLE & attribute).
    """
    from homeassistant.components.climate import HVACAction, HVACMode
    from hvac_crossover import (
        InverterHeatPumpProducer,
        MiniSplitHead,
        Space,
        SystemTopology,
    )

    from custom_components.hvac_fusion.climate import HvacFusionSpaceClimate
    from custom_components.hvac_fusion.const import CONF_CONTROL_ENABLED

    bed_master_conf = {
        CONF_ID: "bed_master",
        CONF_NAME: "Bed Master",
        CONF_TEMP_SENSOR: "sensor.bed_master_temp",
    }
    conf = {
        CONF_NAME: "Prefix Test",
        CONF_CONTROL_ENABLED: True,
        CONF_SPACES: [
            {
                CONF_ID: "bed",
                CONF_NAME: "Bed",
                CONF_TEMP_SENSOR: "sensor.bed_temp",
            },
            bed_master_conf,
        ],
    }
    manager = HvacFusionManager(mock_hass, conf)
    e_bed = "bed_hp1_0"
    e_master = "bed_master_hp1_0"
    manager.emitter_entity_map = {
        e_bed: "climate.bed_hp",
        e_master: "climate.master_hp",
    }
    manager.emitter_types = {e_bed: "mini_split", e_master: "mini_split"}
    hp = InverterHeatPumpProducer(id="hp1", name="HP1", nominal_btu=24000.0)
    sp_bed = Space(
        id="bed",
        name="Bed",
        emitters=[MiniSplitHead(id=e_bed, producer_id="hp1", nominal_btu=6000.0)],
    )
    sp_master = Space(
        id="bed_master",
        name="Bed Master",
        emitters=[MiniSplitHead(id=e_master, producer_id="hp1", nominal_btu=9000.0)],
    )
    manager.topology = SystemTopology(producers=[hp], spaces=[sp_bed, sp_master])

    temps = {"bed": "67.5", "bed_master": "67.5"}
    modes = {"bed": "heat", "bed_master": "heat"}

    def states_get(entity_id):
        if entity_id == "sensor.bed_temp":
            return make_state(temps["bed"]) if temps["bed"] is not None else None
        if entity_id == "sensor.bed_master_temp":
            return (
                make_state(temps["bed_master"])
                if temps["bed_master"] is not None
                else None
            )
        if entity_id == "climate.bed_hp":
            return make_state(
                modes["bed"], {"min_temp": 61.0, "max_temp": 86.0, "temperature": 68.0}
            )
        if entity_id == "climate.master_hp":
            return make_state(
                modes["bed_master"],
                {
                    "min_temp": 61.0,
                    "max_temp": 86.0,
                    "temperature": 64.0,
                    "hvac_action": "off",
                },
            )
        return None

    mock_hass.states.get.side_effect = states_get

    # M3: bed_master enters overshoot standby (67.5 >= 64+2) while bed is active at 68.0;
    # visiting 'bed' MUST NOT discard 'bed_master_hp1_0' from _overshoot_standby!
    plan = MagicMock()
    plan.producer_directives = {}
    plan.space_directives = {
        "bed": SpaceDirective(
            space_id="bed",
            action=LibHvacAction.HEATING,
            hvac_mode=LibHvacMode.HEAT,
            target_temp=68.0,
            active_delivery_unit_ids=[e_bed],
        ),
        "bed_master": SpaceDirective(
            space_id="bed_master",
            action=LibHvacAction.IDLE,
            hvac_mode=LibHvacMode.HEAT,
            target_temp=64.0,
            active_delivery_unit_ids=[e_master],
        ),
    }
    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    assert e_master in manager._overshoot_standby
    assert e_bed not in manager._overshoot_standby

    # Second cycle with bed_master already off: 'bed' loop must NOT touch climate.master_hp
    modes["bed_master"] = "off"
    mock_hass.services.async_call.reset_mock()
    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    assert e_master in manager._overshoot_standby
    for call in mock_hass.services.async_call.call_args_list:
        assert call.args[2].get("entity_id") != "climate.master_hp"

    # L3: Climate entity exposes overshoot_standby_emitters and reports IDLE (not COOLING)
    # even in a tight HEAT_COOL deadband (heat_to=64, cool_to=68, curr=67.6)
    climate_ent = HvacFusionSpaceClimate(
        manager,
        bed_master_conf,
    )
    climate_ent._attr_hvac_mode = HVACMode.HEAT_COOL
    climate_ent._attr_target_temperature_low = 64.0
    climate_ent._attr_target_temperature_high = 68.0
    climate_ent._active_delivery_units = [e_master]
    temps["bed_master"] = "67.6"
    assert climate_ent.extra_state_attributes["overshoot_standby_emitters"] == [
        e_master
    ]
    assert climate_ent.hvac_action == HVACAction.IDLE

    # Standby clears when temp sensor becomes unavailable or emitter switches off/to boiler
    temps["bed_master"] = None
    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    assert e_master not in manager._overshoot_standby

    # Re-enter standby then verify COOL mode clears it
    temps["bed_master"] = "67.6"
    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    assert e_master in manager._overshoot_standby
    plan.space_directives["bed_master"] = SpaceDirective(
        space_id="bed_master",
        action=LibHvacAction.COOLING,
        hvac_mode=LibHvacMode.COOL,
        target_temp=72.0,
        active_delivery_unit_ids=[e_master],
    )
    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    assert e_master not in manager._overshoot_standby


@pytest.mark.asyncio
async def test_hydronic_closed_loop_compensation_positive_negative_and_off_turn_on(
    mock_hass, basic_config
):
    """Hydronic thermostat compensates immediately (even from off) for occupied-room mismatch."""
    from hvac_crossover import (
        HydronicEmitter,
        ModulatingBoilerProducer,
        ProducerDirective,
        Space,
        SystemTopology,
    )

    from custom_components.hvac_fusion.const import CONF_MAX_COMFORT_BOOST_F

    conf = {**basic_config, CONF_MAX_COMFORT_BOOST_F: 5.0}
    manager = HvacFusionManager(mock_hass, conf)
    hyd_id = "living_room_boiler_1"
    manager.emitter_entity_map[hyd_id] = "climate.lr_hydronic"
    manager.emitter_types[hyd_id] = "hydronic"
    manager.emitter_zones[hyd_id] = "z1"
    boiler = ModulatingBoilerProducer(id="boiler", name="Boiler", nominal_btu=100000.0)
    sp = Space(
        id="living_room",
        name="Living Room",
        emitters=[HydronicEmitter(id=hyd_id, producer_id="boiler", zone_id="z1")],
    )
    manager.topology = SystemTopology(producers=[boiler], spaces=[sp])

    # Occupied room drives comfort_temp = 66.5°F, target = 69.0°F, Ecobee in dining room reads 71.0°F (and is currently OFF)
    state_box = {
        "space": "66.5",
        "hyd_mode": "off",
        "hyd_curr_temp": 71.0,
        "hyd_target": 65.0,
    }

    def states_get(entity_id):
        if entity_id == "sensor.lr_temp":
            return make_state(state_box["space"])
        if entity_id == "climate.lr_hydronic":
            return make_state(
                state_box["hyd_mode"],
                {
                    "min_temp": 45.0,
                    "max_temp": 85.0,
                    "current_temperature": state_box["hyd_curr_temp"],
                    "temperature": state_box["hyd_target"],
                    "target_temp_step": 1.0,
                },
            )
        return None

    mock_hass.states.get.side_effect = states_get

    plan = MagicMock()
    plan.producer_directives = {
        "boiler": ProducerDirective(
            producer_id="boiler",
            operational_mode=LibHvacMode.HEAT,
            is_active=True,
            active_zones=["z1"],
        )
    }
    plan.space_directives = {
        "living_room": SpaceDirective(
            space_id="living_room",
            action=LibHvacAction.HEATING,
            hvac_mode=LibHvacMode.HEAT,
            target_temp=69.0,
            active_delivery_unit_ids=[hyd_id],
        )
    }

    # 1. Positive compensation from OFF: 69.0 + (71.0 - 66.5) = 73.5 -> quantized 74.0
    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    mock_hass.services.async_call.assert_any_call(
        "climate",
        "set_temperature",
        {
            "entity_id": "climate.lr_hydronic",
            "temperature": 74.0,
            "hvac_mode": "heat",
        },
        blocking=True,
    )
    assert manager._emitter_compensation[hyd_id]["commanded_temp_f"] == 74.0
    assert manager._emitter_compensation[hyd_id]["compensation_f"] == 5.0
    assert manager._emitter_compensation[hyd_id]["fallback_reason"] is None

    # 2. Negative compensation when occupied room is warm (70.0°F) and hallway thermostat is cold (66.0°F):
    #    69.0 + (66.0 - 70.0) = 65.0 -> thermostat stays idle instead of overheating occupied room
    state_box.update(
        {"space": "70.0", "hyd_mode": "heat", "hyd_curr_temp": 66.0, "hyd_target": 74.0}
    )
    mock_hass.services.async_call.reset_mock()
    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    mock_hass.services.async_call.assert_any_call(
        "climate",
        "set_temperature",
        {
            "entity_id": "climate.lr_hydronic",
            "temperature": 65.0,
            "hvac_mode": "heat",
        },
        blocking=True,
    )
    assert manager._emitter_compensation[hyd_id]["compensation_f"] == -4.0

    # 3. Cap enforcement: emitter 77.0 vs space 66.0 (+11°F raw delta) clamps to +5.0°F -> 74.0
    state_box.update({"space": "66.0", "hyd_curr_temp": 77.0, "hyd_target": 65.0})
    mock_hass.services.async_call.reset_mock()
    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    mock_hass.services.async_call.assert_any_call(
        "climate",
        "set_temperature",
        {
            "entity_id": "climate.lr_hydronic",
            "temperature": 74.0,
            "hvac_mode": "heat",
        },
        blocking=True,
    )
    assert manager._emitter_compensation[hyd_id]["compensation_f"] == 5.0

    # 4. Turning OFF clears compensation telemetry
    plan.producer_directives["boiler"].active_zones = []
    mock_hass.services.async_call.reset_mock()
    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    assert hyd_id not in manager._emitter_compensation


@pytest.mark.asyncio
async def test_mini_split_compensation_turn_on_guard_hysteresis_and_custom_cap(
    mock_hass, basic_config
):
    """Mini-split skips compensation on off->on turn-on, applies hysteresis & step, and honors custom cap."""
    from custom_components.hvac_fusion.const import (
        CONF_MAX_COMFORT_BOOST_F,
        SensorCompensationFallbackReason,
    )

    conf = {**basic_config, CONF_MAX_COMFORT_BOOST_F: 3.0}
    manager = HvacFusionManager(mock_hass, conf)
    ms_id = "living_room_heatpump_0"
    manager.emitter_entity_map[ms_id] = "climate.lr_minisplit"
    manager.emitter_types[ms_id] = "mini_split"

    state_box = {
        "space": "67.0",
        "mode": "off",
        "curr_temp": 60.0,  # Cold-soaked while OFF
        "target": 68.0,
        "step": 1.0,
    }

    def states_get(entity_id):
        if entity_id == "sensor.lr_temp":
            return make_state(state_box["space"])
        if entity_id == "climate.lr_minisplit":
            return make_state(
                state_box["mode"],
                {
                    "min_temp": 61.0,
                    "max_temp": 86.0,
                    "current_temperature": state_box["curr_temp"],
                    "temperature": state_box["target"],
                    "target_temp_step": state_box["step"],
                },
            )
        return None

    mock_hass.states.get.side_effect = states_get

    plan = MagicMock()
    plan.producer_directives = {}
    plan.space_directives = {
        "living_room": SpaceDirective(
            space_id="living_room",
            action=LibHvacAction.HEATING,
            hvac_mode=LibHvacMode.HEAT,
            target_temp=68.0,
            active_delivery_unit_ids=[ms_id],
        )
    }

    # 1. OFF -> HEAT turn-on guard: reverts to base 68.0°F despite cold-soaked 60.0°F thermistor
    state_box["target"] = 65.0
    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    mock_hass.services.async_call.assert_any_call(
        "climate",
        "set_temperature",
        {"entity_id": "climate.lr_minisplit", "temperature": 68.0},
        blocking=True,
    )
    assert (
        manager._emitter_compensation[ms_id]["fallback_reason"]
        == SensorCompensationFallbackReason.MINI_SPLIT_OFF_UNPURGED.value
    )

    # 2. Now running in HEAT with purged thermistor at 73.0°F (+6°F raw delta) -> capped at custom ±3.0°F -> 71.0°F
    state_box.update({"mode": "heat", "curr_temp": 73.0, "target": 68.0})
    mock_hass.services.async_call.reset_mock()
    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    mock_hass.services.async_call.assert_any_call(
        "climate",
        "set_temperature",
        {"entity_id": "climate.lr_minisplit", "temperature": 71.0},
        blocking=True,
    )
    assert manager._emitter_compensation[ms_id]["compensation_f"] == 3.0

    # 3. Anti-chatter hysteresis (step=1.0 -> hysteresis=0.6):
    #    curr_target=71.0, raw_compensated=70.45 (diff 0.55 < 0.6) -> holds 71.0, zero service calls
    state_box.update({"space": "67.0", "curr_temp": 69.45, "target": 71.0})
    mock_hass.services.async_call.reset_mock()
    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    mock_hass.services.async_call.assert_not_called()
    assert manager._emitter_compensation[ms_id]["commanded_temp_f"] == 71.0

    #    raw_compensated=70.35 (diff 0.65 >= 0.6) -> steps down cleanly to 70.0
    state_box.update({"curr_temp": 69.35})
    mock_hass.services.async_call.reset_mock()
    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    mock_hass.services.async_call.assert_any_call(
        "climate",
        "set_temperature",
        {"entity_id": "climate.lr_minisplit", "temperature": 70.0},
        blocking=True,
    )

    # 4. Half-degree target_temp_step support (step=0.5 -> hysteresis=0.3)
    state_box.update({"step": 0.5, "space": "67.0", "curr_temp": 69.4, "target": 70.0})
    # raw_compensated = 68.0 + 2.4 = 70.4 (diff 0.4 >= 0.3) -> 70.5
    mock_hass.services.async_call.reset_mock()
    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    mock_hass.services.async_call.assert_any_call(
        "climate",
        "set_temperature",
        {"entity_id": "climate.lr_minisplit", "temperature": 70.5},
        blocking=True,
    )


@pytest.mark.asyncio
async def test_compensation_failsafe_reverts_and_hardware_clamp_does_not_false_cycle(
    mock_hass, basic_config
):
    """Degraded synthesis reverts to base target; compensated hit on min_temp clamps without false cycling."""
    from custom_components.hvac_fusion.const import SensorCompensationFallbackReason
    from custom_components.hvac_fusion.sensor_synthesis import SpaceTempSynthesis

    manager = HvacFusionManager(mock_hass, basic_config)
    ms_id = "living_room_heatpump_0"
    manager.emitter_entity_map[ms_id] = "climate.lr_minisplit"
    manager.emitter_types[ms_id] = "mini_split"

    # Base target 63.0 is NOT clamped (min_temp=61.0), but emitter reads 60.0 vs space 63.5 (-3.5°F) ->
    # raw_compensated = 59.5 -> clamps to min_temp=61.0 WITHOUT entering clamping-cycling!
    state_box = {"target": 63.0}

    def states_get(entity_id):
        if entity_id == "sensor.lr_temp":
            return make_state("63.5")
        if entity_id == "climate.lr_minisplit":
            return make_state(
                "heat",
                {
                    "min_temp": 61.0,
                    "max_temp": 86.0,
                    "current_temperature": 60.0,
                    "temperature": state_box["target"],
                },
            )
        return None

    mock_hass.states.get.side_effect = states_get

    plan = MagicMock()
    plan.producer_directives = {}
    plan.space_directives = {
        "living_room": SpaceDirective(
            space_id="living_room",
            action=LibHvacAction.HEATING,
            hvac_mode=LibHvacMode.HEAT,
            target_temp=63.0,
            active_delivery_unit_ids=[ms_id],
        )
    }

    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    assert ms_id not in manager._cycling_state
    mock_hass.services.async_call.assert_any_call(
        "climate",
        "set_temperature",
        {"entity_id": "climate.lr_minisplit", "temperature": 61.0},
        blocking=True,
    )

    # Degraded synthesis -> actively reverts physical emitter from 61.0 back to base 63.0°F
    state_box["target"] = 61.0
    manager._space_temp_syntheses["living_room"] = SpaceTempSynthesis(
        comfort_temp=63.5,
        physical_temp=63.5,
        temp_confidence_range=(60.0, 68.0),
        temp_uncertainty_f=4.5,
        is_degraded=True,
        rooms={},
    )
    mock_hass.services.async_call.reset_mock()
    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    mock_hass.services.async_call.assert_any_call(
        "climate",
        "set_temperature",
        {"entity_id": "climate.lr_minisplit", "temperature": 63.0},
        blocking=True,
    )
    assert (
        manager._emitter_compensation[ms_id]["fallback_reason"]
        == SensorCompensationFallbackReason.DEGRADED_SYNTHESIS.value
    )
    assert manager._emitter_compensation[ms_id]["commanded_temp_f"] == 63.0
    assert manager._emitter_compensation[ms_id]["compensation_f"] == 0.0

    # Zero cap (max_comfort_boost_f = 0.0) cleanly disables compensation
    state_box["target"] = 61.0
    manager._space_temp_syntheses.clear()
    manager.max_comfort_boost_f = 0.0
    mock_hass.services.async_call.reset_mock()
    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    mock_hass.services.async_call.assert_any_call(
        "climate",
        "set_temperature",
        {"entity_id": "climate.lr_minisplit", "temperature": 63.0},
        blocking=True,
    )
    assert manager._emitter_compensation[ms_id]["commanded_temp_f"] == 63.0
    assert manager._emitter_compensation[ms_id]["compensation_f"] == 0.0


@pytest.mark.asyncio
async def test_clamped_cycling_anchors_thresholds_to_base_while_compensating_on_setpoint(
    mock_hass, basic_config
):
    """Clamped cycling uses unshifted base thresholds vs comfort_temp, but compensates cycle_on_temp."""
    manager = HvacFusionManager(mock_hass, basic_config)
    ms_id = "living_room_heatpump_0"
    manager.emitter_entity_map[ms_id] = "climate.lr_minisplit"
    manager.emitter_types[ms_id] = "mini_split"
    # Already cycling ON (running in heat mode, purged thermistor reads 64.0 while occupied room is 57.0)
    manager._cycling_state[ms_id] = True

    def states_get(entity_id):
        if entity_id == "sensor.lr_temp":
            return make_state("57.0")
        if entity_id == "climate.lr_minisplit":
            return make_state(
                "heat",
                {
                    "min_temp": 61.0,
                    "max_temp": 86.0,
                    "current_temperature": 64.0,
                    "temperature": 61.0,
                },
            )
        return None

    mock_hass.states.get.side_effect = states_get

    # Base ideal=58.0 (< min_temp 61 -> clamped), off_threshold=60.0.
    # Space 57.0 < 60.0 -> stays ON, and cycle_on_temp = 60.0 + clamp(64 - 57, -5, +5) = 65.0
    plan = MagicMock()
    plan.producer_directives = {}
    plan.space_directives = {
        "living_room": SpaceDirective(
            space_id="living_room",
            action=LibHvacAction.HEATING,
            hvac_mode=LibHvacMode.HEAT,
            target_temp=58.0,
            active_delivery_unit_ids=[ms_id],
        )
    }

    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    assert manager._cycling_state[ms_id] is True
    mock_hass.services.async_call.assert_any_call(
        "climate",
        "set_temperature",
        {"entity_id": "climate.lr_minisplit", "temperature": 65.0},
        blocking=True,
    )
    # Diagnostics math consistency: base_target_f (clamped to mn=61) + compensation_f == commanded_temp_f
    rec = manager._emitter_compensation[ms_id]
    assert rec["base_target_f"] == 61.0
    assert rec["compensation_f"] == 4.0
    assert rec["base_target_f"] + rec["compensation_f"] == rec["commanded_temp_f"]


@pytest.mark.asyncio
async def test_option_b_emitter_offset_no_double_count_and_symmetric_cap(
    mock_hass, basic_config
):
    """CONF_OFFSET calibrates built-in emitter bias without double-counting and clamps ±cap from reality."""
    manager = HvacFusionManager(mock_hass, basic_config)
    ms_id = "living_room_heatpump_0"
    manager.emitter_entity_map[ms_id] = "climate.lr_minisplit"
    manager.emitter_types[ms_id] = "mini_split"
    # Built-in sensor reads +1.5°F high -> offset=+1.5
    manager.emitter_offsets[ms_id] = 1.5

    state_box = {"space": "68.0", "curr_temp": 69.5, "target": 68.0}

    def states_get(entity_id):
        if entity_id == "sensor.lr_temp":
            return make_state(state_box["space"])
        if entity_id == "climate.lr_minisplit":
            return make_state(
                "heat",
                {
                    "min_temp": 61.0,
                    "max_temp": 86.0,
                    "current_temperature": state_box["curr_temp"],
                    "temperature": state_box["target"],
                    "target_temp_step": 0.5,
                },
            )
        return None

    mock_hass.states.get.side_effect = states_get

    plan = MagicMock()
    plan.producer_directives = {}
    plan.space_directives = {
        "living_room": SpaceDirective(
            space_id="living_room",
            action=LibHvacAction.HEATING,
            hvac_mode=LibHvacMode.HEAT,
            target_temp=68.0,
            active_delivery_unit_ids=[ms_id],
        )
    }

    # 1. Steady state: calibrated emitter = 69.5 - 1.5 = 68.0 == comfort 68.0 -> delta=0 -> 69.5°F (no double-count!)
    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    mock_hass.services.async_call.assert_any_call(
        "climate",
        "set_temperature",
        {"entity_id": "climate.lr_minisplit", "temperature": 69.5},
        blocking=True,
    )
    assert manager._emitter_compensation[ms_id]["compensation_f"] == 0.0

    # 2. Occupied room 5.5°F colder (62.5°F): calibrated emitter 68.0 - 62.5 = +5.5 -> clamped +5.0 from REALITY -> 74.5°F
    state_box.update({"space": "62.5", "target": 69.5})
    mock_hass.services.async_call.reset_mock()
    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    mock_hass.services.async_call.assert_any_call(
        "climate",
        "set_temperature",
        {"entity_id": "climate.lr_minisplit", "temperature": 74.5},
        blocking=True,
    )
    assert manager._emitter_compensation[ms_id]["compensation_f"] == 5.0


@pytest.mark.asyncio
async def test_sensor_dropout_omitted_space_reverts_mini_split_and_updates_diagnostics(
    mock_hass, basic_config
):
    """When space temp sensor drops offline (space omitted from plan), compensated mini-split reverts."""
    from custom_components.hvac_fusion.const import (
        DOMAIN,
        SensorCompensationFallbackReason,
    )
    from custom_components.hvac_fusion.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    manager = HvacFusionManager(mock_hass, basic_config)
    ms_id = "living_room_heatpump_0"
    manager.emitter_entity_map[ms_id] = "climate.lr_minisplit"
    manager.emitter_types[ms_id] = "mini_split"

    state_box = {"space": "65.0", "mode": "heat", "curr_temp": 70.0, "target": 68.0}

    def states_get(entity_id):
        if entity_id == "sensor.lr_temp":
            return (
                make_state(state_box["space"])
                if state_box["space"] is not None
                else make_state("unavailable")
            )
        if entity_id == "climate.lr_minisplit":
            return make_state(
                state_box["mode"],
                {
                    "min_temp": 61.0,
                    "max_temp": 86.0,
                    "current_temperature": state_box["curr_temp"],
                    "temperature": state_box["target"],
                },
            )
        return None

    mock_hass.states.get.side_effect = states_get

    # 1. Active compensated state: 68 + (70 - 65) = 73.0°F
    plan = MagicMock()
    plan.producer_directives = {}
    plan.space_directives = {
        "living_room": SpaceDirective(
            space_id="living_room",
            action=LibHvacAction.HEATING,
            hvac_mode=LibHvacMode.HEAT,
            target_temp=68.0,
            active_delivery_unit_ids=[ms_id],
        )
    }
    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    assert manager._emitter_compensation[ms_id]["commanded_temp_f"] == 73.0

    # 2. Sensor drops offline -> async_evaluate omits living_room from plan.space_directives
    state_box.update({"space": None, "target": 73.0})
    omitted_plan = MagicMock()
    omitted_plan.producer_directives = {}
    omitted_plan.space_directives = {}
    mock_hass.services.async_call.reset_mock()
    await manager._dispatch_subsidiary_commands(omitted_plan, dry_run=False)

    mock_hass.services.async_call.assert_called_once_with(
        "climate",
        "set_temperature",
        {"entity_id": "climate.lr_minisplit", "temperature": 68.0},
        blocking=True,
    )
    assert manager._emitter_compensation[ms_id]["commanded_temp_f"] == 68.0
    assert manager._emitter_compensation[ms_id]["compensation_f"] == 0.0
    assert (
        manager._emitter_compensation[ms_id]["fallback_reason"]
        == SensorCompensationFallbackReason.SYNTHESIS_UNAVAILABLE.value
    )

    # 3. Verify Diagnostics exposes runtime["emitter_compensation"]
    entry = MagicMock()
    entry.entry_id = "entry_1"
    entry.title = "Test"
    entry.data = {}
    entry.options = {}
    mock_hass.data = {DOMAIN: {"entry_1": manager}}
    diag = await async_get_config_entry_diagnostics(mock_hass, entry)
    assert diag["runtime"]["emitter_compensation"][ms_id]["commanded_temp_f"] == 68.0


@pytest.mark.asyncio
async def test_mini_split_purge_window_cool_mode_and_fractional_zero_crossing(
    mock_hass, basic_config
):
    """Verify <1m purge guard on event re-evals, COOL sign physics, and no fractional zero-crossing chatter."""
    from datetime import UTC, datetime, timedelta

    from custom_components.hvac_fusion.const import SensorCompensationFallbackReason

    manager = HvacFusionManager(mock_hass, basic_config)
    ms_id = "living_room_heatpump_0"
    manager.emitter_entity_map[ms_id] = "climate.lr_minisplit"
    manager.emitter_types[ms_id] = "mini_split"

    now_utc = datetime.now(UTC)
    state_box = {
        "space": "76.0",
        "mode": "cool",
        "curr_temp": 72.0,
        "target": 74.0,
        "last_changed": now_utc - timedelta(seconds=20),
    }

    def states_get(entity_id):
        if entity_id == "sensor.lr_temp":
            return make_state(state_box["space"])
        if entity_id == "climate.lr_minisplit":
            st = make_state(
                state_box["mode"],
                {
                    "min_temp": 61.0,
                    "max_temp": 86.0,
                    "current_temperature": state_box["curr_temp"],
                    "temperature": state_box["target"],
                    "target_temp_step": 1.0,
                },
            )
            st.last_changed = state_box["last_changed"]
            return st
        return None

    mock_hass.states.get.side_effect = states_get

    plan = MagicMock()
    plan.producer_directives = {}
    plan.space_directives = {
        "living_room": SpaceDirective(
            space_id="living_room",
            action=LibHvacAction.COOLING,
            hvac_mode=LibHvacMode.COOL,
            target_temp=74.0,
            active_delivery_unit_ids=[ms_id],
        )
    }

    # 1. Within 1-minute purge window (20s since turn-on): holds base 74.0°F
    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    assert (
        manager._emitter_compensation[ms_id]["fallback_reason"]
        == SensorCompensationFallbackReason.MINI_SPLIT_OFF_UNPURGED.value
    )
    assert manager._emitter_compensation[ms_id]["commanded_temp_f"] == 74.0

    # 2. Past purge window (2m): COOL mode with warm occupied room (76) & cooler emitter (72) ->
    #    74 + (72 - 76) = 70.0°F (lowers cooling setpoint so emitter actually cools!)
    state_box["last_changed"] = now_utc - timedelta(minutes=2)
    mock_hass.services.async_call.reset_mock()
    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    mock_hass.services.async_call.assert_any_call(
        "climate",
        "set_temperature",
        {"entity_id": "climate.lr_minisplit", "temperature": 70.0},
        blocking=True,
    )
    assert manager._emitter_compensation[ms_id]["compensation_f"] == -4.0

    # 3. Fractional target (e.g. decaying comfort boost 68.6°F) with raw_delta jittering 0.0 <-> +0.05:
    #    stays quantized at 69.0 with zero chatter!
    plan.space_directives["living_room"] = SpaceDirective(
        space_id="living_room",
        action=LibHvacAction.HEATING,
        hvac_mode=LibHvacMode.HEAT,
        target_temp=68.6,
        active_delivery_unit_ids=[ms_id],
    )
    state_box.update(
        {"mode": "heat", "space": "68.0", "curr_temp": 68.0, "target": 69.0}
    )
    mock_hass.services.async_call.reset_mock()
    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    mock_hass.services.async_call.assert_not_called()
    assert manager._emitter_compensation[ms_id]["commanded_temp_f"] == 69.0

    state_box["curr_temp"] = 68.05
    await manager._dispatch_subsidiary_commands(plan, dry_run=False)
    mock_hass.services.async_call.assert_not_called()
    assert manager._emitter_compensation[ms_id]["commanded_temp_f"] == 69.0


def test_parse_finite_float_rejects_mock_and_manager_clamps_max_boost(
    mock_hass, basic_config
):
    """_parse_finite_float rejects MagicMock/bool/inf; HvacFusionManager bounds max_comfort_boost_f."""
    from custom_components.hvac_fusion.const import (
        CONF_MAX_COMFORT_BOOST_F,
        DEFAULT_MAX_COMFORT_BOOST_F,
        MAX_COMFORT_BOOST_LIMIT_F,
        parse_finite_float,
    )

    assert parse_finite_float(MagicMock()) is None
    assert parse_finite_float(True) is None
    assert parse_finite_float("inf") is None
    assert parse_finite_float("72.5") == 72.5

    m_high = HvacFusionManager(
        mock_hass, {**basic_config, CONF_MAX_COMFORT_BOOST_F: 50.0}
    )
    assert m_high.max_comfort_boost_f == MAX_COMFORT_BOOST_LIMIT_F

    m_neg = HvacFusionManager(
        mock_hass, {**basic_config, CONF_MAX_COMFORT_BOOST_F: -3.0}
    )
    assert m_neg.max_comfort_boost_f == 0.0

    m_inf = HvacFusionManager(
        mock_hass, {**basic_config, CONF_MAX_COMFORT_BOOST_F: "inf"}
    )
    assert m_inf.max_comfort_boost_f == DEFAULT_MAX_COMFORT_BOOST_F


def test_compensated_target_result_to_dict_serializes_enum_and_rounds():
    """CompensatedTargetResult.to_dict serializes fields via serialize_dataclass cleanly."""
    from custom_components.hvac_fusion.const import SensorCompensationFallbackReason
    from custom_components.hvac_fusion.dispatcher import CompensatedTargetResult

    res = CompensatedTargetResult(
        base_target_f=68.126,
        commanded_temp=69.504,
        compensation_f=1.378,
        emitter_temp_f=70.111,
        space_comfort_temp_f=68.733,
        fallback_reason=SensorCompensationFallbackReason.DEGRADED_SYNTHESIS,
    )
    out = res.to_dict("climate.lr_ms")
    assert out == {
        "entity_id": "climate.lr_ms",
        "base_target_f": 68.13,
        "commanded_temp_f": 69.5,
        "compensation_f": 1.38,
        "emitter_temp_f": 70.11,
        "space_comfort_temp_f": 68.73,
        "fallback_reason": "degraded_synthesis",
    }
