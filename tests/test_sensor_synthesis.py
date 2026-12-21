"""Unit and invariant tests for pure-Python two-stage space temperature synthesis."""

from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta

import pytest

from custom_components.hvac_fusion.const import (
    EMITTER_OFF_COAST_DURATION,
    EMITTER_ON_PURGE_DURATION,
    OCCUPANCY_RAMP_DOWN_OCCUPANCY,
    ROOM_SPATIAL_SIGMA_FLOOR_F,
    SENSOR_MAX_STALE_AGE,
    SENSOR_STALE_AFTER,
    OccupancySensorKind,
    TempSensorKind,
)
from custom_components.hvac_fusion.sensor_synthesis import (
    OccupancySensorReading,
    TempSensorReading,
    compute_occupancy_relevance_factor,
    compute_room_occupancy_certainty,
    synthesize_space_temperature,
)


def test_boiler_season_off_mini_split_yields_to_ambient_and_rejoins_when_running() -> (
    None
):
    """Off mini-split in winter drops to tiny precision vs ambient, then rejoins when on."""
    t0 = datetime(2026, 12, 20, 14, 0, 0, tzinfo=UTC)

    # Boiler season: 15°F outside, mini-split off for 1h (cold-soaked to 61°F), Ecobee reads 68°F
    res_off = synthesize_space_temperature(
        [
            TempSensorReading(
                entity_id="sensor.living_ecobee_temp",
                room_id="living_room",
                room_name="Living Room",
                temp_f=68.0,
                kind=TempSensorKind.AMBIENT,
                last_reported_utc=t0 - timedelta(minutes=2),
            ),
            TempSensorReading(
                entity_id="climate.living_minisplit",
                room_id="living_room",
                room_name="Living Room",
                temp_f=61.0,
                kind=TempSensorKind.EMITTER_ONBOARD,
                last_reported_utc=t0 - timedelta(minutes=2),
                emitter_is_on=False,
                emitter_state_changed_utc=t0 - timedelta(hours=1),
            ),
        ],
        outdoor_temp_f=15.0,
        now_utc=t0,
    )

    assert res_off.comfort_temp == pytest.approx(67.96, abs=0.1)
    assert res_off.physical_temp == pytest.approx(67.96, abs=0.1)
    assert res_off.is_degraded is False
    room = res_off.rooms["living_room"]
    by_eid = {s.entity_id: s for s in room.sensors}
    assert by_eid["sensor.living_ecobee_temp"].room_weight_share > 0.98
    assert by_eid["climate.living_minisplit"].room_weight_share < 0.02
    assert by_eid["climate.living_minisplit"].pos_err_f > 6.0
    assert by_eid["climate.living_minisplit"].neg_err_f == pytest.approx(1.25, abs=0.05)

    # Shoulder/HP season: mini-split ON past purge (reads 66°F), Ecobee reads 68°F -> rejoins blend
    res_on = synthesize_space_temperature(
        [
            TempSensorReading(
                entity_id="sensor.living_ecobee_temp",
                room_id="living_room",
                temp_f=68.0,
                kind=TempSensorKind.AMBIENT,
            ),
            TempSensorReading(
                entity_id="climate.living_minisplit",
                room_id="living_room",
                temp_f=66.0,
                kind=TempSensorKind.EMITTER_ONBOARD,
                emitter_is_on=True,
                emitter_state_changed_utc=t0 - timedelta(minutes=15),
            ),
        ],
        outdoor_temp_f=45.0,
        now_utc=t0,
    )
    by_eid_on = {s.entity_id: s for s in res_on.rooms["living_room"].sensors}
    assert by_eid_on["climate.living_minisplit"].sigma_f == pytest.approx(1.25)
    assert by_eid_on["climate.living_minisplit"].room_weight_share > 0.12
    assert res_on.comfort_temp is not None
    assert 67.5 <= res_on.comfort_temp <= 67.9


def test_emitter_purge_and_coast_ramps_are_monotonic_and_continuous() -> None:
    """Mini-split sigma transitions smoothly across purge-on and coast-off ramps."""
    t0 = datetime(2026, 12, 20, 14, 0, 0, tzinfo=UTC)

    # Coast off: 0m -> 10m sigma increases monotonically
    coast_sigmas = []
    for mins in (0, 2, 5, 8, 10, 20):
        res = synthesize_space_temperature(
            [
                TempSensorReading(
                    entity_id="climate.ms",
                    room_id="r1",
                    temp_f=62.0,
                    kind=TempSensorKind.EMITTER_ONBOARD,
                    emitter_is_on=False,
                    emitter_state_changed_utc=t0 - timedelta(minutes=mins),
                )
            ],
            outdoor_temp_f=15.0,
            now_utc=t0,
        )
        coast_sigmas.append(res.rooms["r1"].sensors[0].sigma_f)
    assert coast_sigmas[0] == pytest.approx(1.25)
    for a, b in itertools.pairwise(coast_sigmas):
        assert b >= a - 1e-9
    assert coast_sigmas[-1] == pytest.approx(coast_sigmas[-2])
    assert EMITTER_OFF_COAST_DURATION == timedelta(minutes=10)

    # Purge on: 0s -> 60s sigma decreases monotonically back to 1.25°F
    purge_sigmas = []
    for secs in (0, 15, 30, 45, 60, 120):
        res = synthesize_space_temperature(
            [
                TempSensorReading(
                    entity_id="climate.ms",
                    room_id="r1",
                    temp_f=62.0,
                    kind=TempSensorKind.EMITTER_ONBOARD,
                    emitter_is_on=True,
                    emitter_state_changed_utc=t0 - timedelta(seconds=secs),
                )
            ],
            outdoor_temp_f=15.0,
            now_utc=t0,
        )
        purge_sigmas.append(res.rooms["r1"].sensors[0].sigma_f)
    for a, b in itertools.pairwise(purge_sigmas):
        assert b <= a + 1e-9
    assert purge_sigmas[-1] == pytest.approx(1.25)
    assert EMITTER_ON_PURGE_DURATION == timedelta(minutes=1)


def test_single_off_mini_split_directional_error_bars_and_crossover_contract() -> None:
    """Single off mini-split produces directional confidence range compatible with hvac-crossover."""
    from hvac_crossover import ComfortRange, SpaceCondition

    t0 = datetime(2026, 12, 20, 14, 0, 0, tzinfo=UTC)

    # Winter cold-soak: sensor reads 62°F at 15°F outdoor -> upper bound covers 68°F setpoint
    winter = synthesize_space_temperature(
        [
            TempSensorReading(
                entity_id="climate.guest_ms",
                room_id="guest_room",
                temp_f=62.0,
                kind=TempSensorKind.EMITTER_ONBOARD,
                emitter_is_on=False,
                emitter_state_changed_utc=t0 - timedelta(hours=1),
            )
        ],
        outdoor_temp_f=15.0,
        now_utc=t0,
    )
    assert winter.is_degraded is True
    assert winter.comfort_temp == pytest.approx(62.0)
    assert winter.temp_confidence_range is not None
    t_low, t_high = winter.temp_confidence_range
    assert t_low == pytest.approx(60.75, abs=0.05)
    assert t_high > 68.0

    # Directly verify Tier-1 SpaceCondition contract suppresses spurious deficit
    cond = SpaceCondition(
        current_temp=winter.comfort_temp,
        comfort=ComfortRange(heat_to=68.0, cool_to=74.0),
        temp_confidence_range=winter.temp_confidence_range,
    )
    assert cond.verified_demands_heat() is False
    assert cond.verified_heat_deficit() == 0.0

    # Summer warm-soak: sensor reads 78°F at 98°F outdoor -> lower bound extends down toward room air
    summer = synthesize_space_temperature(
        [
            TempSensorReading(
                entity_id="climate.guest_ms",
                room_id="guest_room",
                temp_f=78.0,
                kind=TempSensorKind.EMITTER_ONBOARD,
                emitter_is_on=False,
                emitter_state_changed_utc=t0 - timedelta(hours=1),
            )
        ],
        outdoor_temp_f=98.0,
        now_utc=t0,
    )
    assert summer.temp_confidence_range is not None
    s_low, s_high = summer.temp_confidence_range
    assert s_high == pytest.approx(79.25, abs=0.05)
    assert s_low < 75.5

    # Outdoor temp unavailable -> conservative symmetric widening
    no_out = synthesize_space_temperature(
        [
            TempSensorReading(
                entity_id="climate.guest_ms",
                room_id="guest_room",
                temp_f=62.0,
                kind=TempSensorKind.EMITTER_ONBOARD,
                emitter_is_on=False,
            )
        ],
        outdoor_temp_f=None,
        now_utc=t0,
    )
    assert no_out.is_degraded is True
    assert no_out.temp_confidence_range is not None
    assert no_out.temp_confidence_range[0] < 57.5
    assert no_out.temp_confidence_range[1] > 66.5


def test_one_vote_per_room_spatial_floor_prevents_sensor_stacking_inflation() -> None:
    """A heavily instrumented room (3 sensors) gets strictly 1 vote vs a 1-sensor room."""
    t0 = datetime(2026, 12, 20, 14, 0, 0, tzinfo=UTC)
    res = synthesize_space_temperature(
        [
            # Study: Ecobee SmartSensor + mmWave wall switch + active mini-split
            TempSensorReading(
                entity_id="sensor.study_ecobee",
                room_id="study",
                room_name="Study",
                temp_f=66.0,
                kind=TempSensorKind.AMBIENT,
            ),
            TempSensorReading(
                entity_id="sensor.study_mmwave_switch",
                room_id="study",
                room_name="Study",
                temp_f=66.0,
                kind=TempSensorKind.WALL_BOX,
            ),
            TempSensorReading(
                entity_id="climate.study_ms",
                room_id="study",
                room_name="Study",
                temp_f=66.0,
                kind=TempSensorKind.EMITTER_ONBOARD,
                emitter_is_on=True,
                emitter_state_changed_utc=t0 - timedelta(minutes=20),
            ),
            # Living Room: 1 Ecobee
            TempSensorReading(
                entity_id="sensor.living_ecobee",
                room_id="living_room",
                room_name="Living Room",
                temp_f=70.0,
                kind=TempSensorKind.AMBIENT,
            ),
        ],
        outdoor_temp_f=35.0,
        now_utc=t0,
    )

    study = res.rooms["study"]
    living = res.rooms["living_room"]
    assert study.effective_sigma_f == pytest.approx(ROOM_SPATIAL_SIGMA_FLOOR_F)
    assert living.effective_sigma_f == pytest.approx(ROOM_SPATIAL_SIGMA_FLOOR_F)
    assert study.comfort_weight_share == pytest.approx(0.5, abs=0.001)
    assert living.comfort_weight_share == pytest.approx(0.5, abs=0.001)
    assert res.comfort_temp == pytest.approx(68.0, abs=0.01)

    # Inside Study, Ecobee dominates wall-box switch (~9:1)
    study_by_eid = {s.entity_id: s for s in study.sensors}
    assert (
        study_by_eid["sensor.study_ecobee"].room_weight_share
        > study_by_eid["sensor.study_mmwave_switch"].room_weight_share * 8.0
    )

    # If Study Ecobee dies, wall-box switch + active mini-split seamlessly carry Study
    res_failover = synthesize_space_temperature(
        [
            TempSensorReading(
                entity_id="sensor.study_ecobee",
                room_id="study",
                temp_f=None,
                kind=TempSensorKind.AMBIENT,
            ),
            TempSensorReading(
                entity_id="sensor.study_mmwave_switch",
                room_id="study",
                temp_f=66.0,
                kind=TempSensorKind.WALL_BOX,
            ),
            TempSensorReading(
                entity_id="sensor.living_ecobee",
                room_id="living_room",
                temp_f=70.0,
                kind=TempSensorKind.AMBIENT,
            ),
        ],
        outdoor_temp_f=35.0,
        now_utc=t0,
    )
    assert "study" in res_failover.rooms
    assert res_failover.rooms["study"].temp_f == pytest.approx(66.0)


def test_inverted_safe_to_float_occupancy_and_physical_temp_invariance() -> None:
    """
    - Occupied room boosts up (3x).
    - Proven-empty room floats away (0.15x).
    - Unmonitored room stays at 1.0x (never abandoned).
    - physical_temp stays completely invariant as occupancy moves between rooms.
    - All-empty space normalizes back to base weights.
    """
    t0 = datetime(2026, 12, 20, 14, 0, 0, tzinfo=UTC)
    temps = [
        TempSensorReading("sensor.study_t", "study", 65.0),
        TempSensorReading("sensor.dining_t", "dining", 71.0),
        TempSensorReading("sensor.living_t", "living", 68.0),  # Unmonitored
    ]

    # Scenario A: Study occupied, Dining proven empty (30m), Living unmonitored
    res_a = synthesize_space_temperature(
        temps,
        occupancy_readings=[
            OccupancySensorReading(
                "binary_sensor.study_occ",
                "study",
                is_active=True,
                kind=OccupancySensorKind.PRESENCE,
                state_changed_utc=t0 - timedelta(minutes=10),
            ),
            OccupancySensorReading(
                "binary_sensor.dining_occ",
                "dining",
                is_active=False,
                kind=OccupancySensorKind.OCCUPANCY,
                state_changed_utc=t0 - timedelta(minutes=30),
            ),
        ],
        now_utc=t0,
    )
    assert res_a.rooms["study"].occupancy_factor == pytest.approx(3.0)
    assert res_a.rooms["dining"].occupancy_factor == pytest.approx(0.15)
    assert res_a.rooms["living"].occupancy_factor == pytest.approx(1.0)
    # Physical temp is pure unweighted mean (65 + 71 + 68) / 3 = 68.0
    assert res_a.physical_temp == pytest.approx(68.0)
    # Comfort temp shifts strongly toward occupied 65°F Study while keeping unmonitored Living Room
    assert res_a.comfort_temp is not None
    assert res_a.comfort_temp < 66.2

    # Scenario B: Person walks into Dining Room (Study now empty 30m, Dining occupied 10m)
    res_b = synthesize_space_temperature(
        temps,
        occupancy_readings=[
            OccupancySensorReading(
                "binary_sensor.study_occ",
                "study",
                is_active=False,
                kind=OccupancySensorKind.PRESENCE,
                state_changed_utc=t0 - timedelta(minutes=30),
            ),
            OccupancySensorReading(
                "binary_sensor.dining_occ",
                "dining",
                is_active=True,
                kind=OccupancySensorKind.OCCUPANCY,
                state_changed_utc=t0 - timedelta(minutes=10),
            ),
        ],
        now_utc=t0,
    )
    # physical_temp is 100% invariant under room-to-room movement!
    assert res_b.physical_temp == pytest.approx(res_a.physical_temp)
    assert res_b.comfort_temp is not None
    assert res_b.comfort_temp > 69.8

    # Scenario C: All rooms proven empty -> normalization restores exact base weights
    res_empty = synthesize_space_temperature(
        temps,
        occupancy_readings=[
            OccupancySensorReading(
                "binary_sensor.study_occ",
                "study",
                is_active=False,
                kind=OccupancySensorKind.PRESENCE,
                state_changed_utc=t0 - timedelta(minutes=30),
            ),
            OccupancySensorReading(
                "binary_sensor.dining_occ",
                "dining",
                is_active=False,
                kind=OccupancySensorKind.OCCUPANCY,
                state_changed_utc=t0 - timedelta(minutes=30),
            ),
            OccupancySensorReading(
                "binary_sensor.living_occ",
                "living",
                is_active=False,
                kind=OccupancySensorKind.OCCUPANCY,
                state_changed_utc=t0 - timedelta(minutes=30),
            ),
        ],
        now_utc=t0,
    )
    assert res_empty.comfort_temp == pytest.approx(res_empty.physical_temp)


def test_occupancy_ramps_supplemental_contradiction_and_unavailable() -> None:
    """Verify PIR walk-through filtering, smooth off-decay, supplemental caps & contradiction."""
    t0 = datetime(2026, 12, 20, 14, 0, 0, tzinfo=UTC)

    # Brief 30s PIR walk-through barely moves occupied certainty
    occ_30s, unocc_30s, contr_30s = compute_room_occupancy_certainty(
        [
            OccupancySensorReading(
                "binary_sensor.hall_pir",
                "hall",
                is_active=True,
                kind=OccupancySensorKind.MOTION,
                state_changed_utc=t0 - timedelta(seconds=30),
            )
        ],
        now_utc=t0,
    )
    assert occ_30s == pytest.approx(16.7, abs=0.5)
    assert unocc_30s == 0.0
    assert contr_30s is False

    # Off-decay is smooth across 0 -> 25m (no sudden step jump at t=0)
    factors = []
    for mins in (0, 3, 5, 10, 15, 20, 25, 35):
        o, u, c = compute_room_occupancy_certainty(
            [
                OccupancySensorReading(
                    "binary_sensor.study_occ",
                    "study",
                    is_active=False,
                    kind=OccupancySensorKind.OCCUPANCY,
                    state_changed_utc=t0 - timedelta(minutes=mins),
                )
            ],
            now_utc=t0,
        )
        factors.append(compute_occupancy_relevance_factor(o, u, contradiction=c))
    assert factors[0] == pytest.approx(3.0)
    for a, b in itertools.pairwise(factors):
        assert b <= a + 1e-9
    assert factors[-1] == pytest.approx(0.15)
    assert OCCUPANCY_RAMP_DOWN_OCCUPANCY == timedelta(minutes=25)

    # Supplemental OFF alone never proves vacancy
    o_sup_off, u_sup_off, _ = compute_room_occupancy_certainty(
        [
            OccupancySensorReading(
                "light.lamp",
                "living",
                is_active=False,
                kind=OccupancySensorKind.SUPPLEMENTAL,
                state_changed_utc=t0 - timedelta(hours=3),
            )
        ],
        now_utc=t0,
    )
    assert o_sup_off == 0.0
    assert u_sup_off == 0.0

    # Supplemental ON (70) + PIR off 30m (100) -> contradiction -> conservative 1.0x
    o_c, u_c, is_contr = compute_room_occupancy_certainty(
        [
            OccupancySensorReading(
                "light.lamp",
                "living",
                is_active=True,
                kind=OccupancySensorKind.SUPPLEMENTAL,
            ),
            OccupancySensorReading(
                "binary_sensor.living_pir",
                "living",
                is_active=False,
                kind=OccupancySensorKind.MOTION,
                state_changed_utc=t0 - timedelta(minutes=30),
            ),
        ],
        now_utc=t0,
    )
    assert o_c == pytest.approx(70.0)
    assert u_c == pytest.approx(100.0)
    assert is_contr is True
    assert compute_occupancy_relevance_factor(o_c, u_c, contradiction=is_contr) == 1.0

    # Unavailable occupancy sensor -> (0, 0) never lets room float away
    o_unav, u_unav, _ = compute_room_occupancy_certainty(
        [
            OccupancySensorReading(
                "binary_sensor.dead_battery",
                "bedroom",
                is_active=None,
                kind=OccupancySensorKind.OCCUPANCY,
            )
        ],
        now_utc=t0,
    )
    assert o_unav == 0.0
    assert u_unav == 0.0


def test_occupied_cold_soaked_minisplit_never_overrides_accurate_ambient_room() -> None:
    """Even when a room with only an off mini-split is occupied, an ambient room dominates."""
    t0 = datetime(2026, 12, 20, 14, 0, 0, tzinfo=UTC)
    res = synthesize_space_temperature(
        [
            TempSensorReading(
                entity_id="climate.living_ms",
                room_id="living",
                temp_f=60.0,
                kind=TempSensorKind.EMITTER_ONBOARD,
                emitter_is_on=False,
                emitter_state_changed_utc=t0 - timedelta(hours=1),
            ),
            TempSensorReading(
                entity_id="sensor.dining_ecobee",
                room_id="dining",
                temp_f=68.0,
                kind=TempSensorKind.AMBIENT,
            ),
        ],
        occupancy_readings=[
            OccupancySensorReading(
                "binary_sensor.living_occ",
                "living",
                is_active=True,
                kind=OccupancySensorKind.OCCUPANCY,
            ),
            OccupancySensorReading(
                "binary_sensor.dining_occ",
                "dining",
                is_active=False,
                kind=OccupancySensorKind.OCCUPANCY,
                state_changed_utc=t0 - timedelta(minutes=30),
            ),
        ],
        outdoor_temp_f=15.0,
        now_utc=t0,
    )
    # Even with 20x occupancy boost (3.0 vs 0.15), precision ratio (~45x) keeps Dining dominant
    assert res.rooms["dining"].comfort_weight_share > 0.65
    assert res.comfort_temp is not None
    assert res.comfort_temp > 65.5


def test_offset_staleness_outlier_guard_and_all_unavailable() -> None:
    """Verify calibration offset, staleness widening/expiry, 3-sensor outlier guard & empty result."""
    t0 = datetime(2026, 12, 20, 14, 0, 0, tzinfo=UTC)

    # 1. Offset + stale widening + hard expiry past SENSOR_MAX_STALE_AGE
    res_stale = synthesize_space_temperature(
        [
            TempSensorReading(
                entity_id="sensor.fresh",
                room_id="r1",
                temp_f=66.5,
                offset_f=1.5,  # calibrated = 68.0
                last_reported_utc=t0 - timedelta(minutes=5),
            ),
            TempSensorReading(
                entity_id="sensor.aging",
                room_id="r1",
                temp_f=62.0,
                last_reported_utc=t0 - SENSOR_STALE_AFTER - timedelta(hours=2),
            ),
            TempSensorReading(
                entity_id="sensor.dead",
                room_id="r1",
                temp_f=40.0,
                last_reported_utc=t0 - SENSOR_MAX_STALE_AGE - timedelta(minutes=1),
            ),
        ],
        now_utc=t0,
    )
    s_by_eid = {s.entity_id: s for s in res_stale.rooms["r1"].sensors}
    assert "sensor.dead" not in s_by_eid
    assert s_by_eid["sensor.fresh"].calibrated_temp_f == pytest.approx(68.0)
    assert s_by_eid["sensor.aging"].stale_extra_sigma_f == pytest.approx(2.0)
    assert s_by_eid["sensor.fresh"].room_weight_share > 0.90

    # 2. 3+ healthy sensors median outlier guard (sun-baked 79°F sensor flagged & dampened)
    res_outlier = synthesize_space_temperature(
        [
            TempSensorReading("sensor.a", "r1", 68.0),
            TempSensorReading("sensor.b", "r1", 68.2),
            TempSensorReading("sensor.sunbaked", "r1", 79.0),
        ],
        now_utc=t0,
    )
    out_by_eid = {s.entity_id: s for s in res_outlier.rooms["r1"].sensors}
    assert out_by_eid["sensor.sunbaked"].outlier_flagged is True
    assert out_by_eid["sensor.sunbaked"].room_weight_share < 0.01
    assert res_outlier.comfort_temp == pytest.approx(68.1, abs=0.1)

    # 3. All sensors unavailable -> None + is_degraded=True + valid diagnostics dict
    res_none = synthesize_space_temperature(
        [TempSensorReading("sensor.a", "r1", None)],
        now_utc=t0,
    )
    assert res_none.comfort_temp is None
    assert res_none.physical_temp is None
    assert res_none.temp_confidence_range is None
    assert res_none.is_degraded is True
    diag = res_none.to_diagnostics_dict()
    assert diag["comfort_temp"] is None
    assert diag["is_degraded"] is True


# ---------------------------------------------------------------------------
# Phase 3 Home Assistant Runtime Integration Tests
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ha_area_grouping_occupancy_weighting_and_mass_ema_isolation(
    hass,
) -> None:
    """
    Verify HA Area registry groups co-located sensors into 1 room vote,
    occupancy shifts comfort_temp while physical_temp & _space_mass_temps stay invariant,
    and climate entity + diagnostics expose full synthesis metadata.
    """
    from unittest.mock import patch

    from homeassistant.const import CONF_ENTITY_ID, CONF_ID, CONF_NAME
    from homeassistant.helpers import area_registry as ar
    from homeassistant.helpers import entity_registry as er
    from pytest_homeassistant.common import MockConfigEntry

    from custom_components.hvac_fusion import HvacFusionManager
    from custom_components.hvac_fusion.climate import HvacFusionSpaceClimate
    from custom_components.hvac_fusion.const import (
        CONF_CONTROL_ENABLED,
        CONF_ELECTRIC_COST_PER_KWH,
        CONF_EMITTERS,
        CONF_GAS_COST_PER_THERM,
        CONF_NOMINAL_BTU,
        CONF_OCCUPANCY_SENSORS,
        CONF_OUTDOOR_TEMPERATURE_ENTITY,
        CONF_PRODUCER,
        CONF_PRODUCERS,
        CONF_PROFILE,
        CONF_SENSOR_KIND,
        CONF_SPACES,
        CONF_TARIFFS,
        CONF_TEMP_SENSOR,
        CONF_TEMP_SENSORS,
        CONF_TYPE,
        DOMAIN,
    )
    from custom_components.hvac_fusion.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    area_reg = ar.async_get(hass)
    ent_reg = er.async_get(hass)
    study_area = area_reg.async_create("Study")
    living_area = area_reg.async_create("Living Room")

    e_study_t1 = ent_reg.async_get_or_create("sensor", "test", "study_ecobee")
    ent_reg.async_update_entity(e_study_t1.entity_id, area_id=study_area.id)
    e_study_t2 = ent_reg.async_get_or_create("sensor", "test", "study_switch")
    ent_reg.async_update_entity(e_study_t2.entity_id, area_id=study_area.id)
    e_study_occ = ent_reg.async_get_or_create("binary_sensor", "test", "study_mmwave")
    ent_reg.async_update_entity(e_study_occ.entity_id, area_id=study_area.id)

    e_living_t = ent_reg.async_get_or_create("sensor", "test", "living_ecobee")
    ent_reg.async_update_entity(e_living_t.entity_id, area_id=living_area.id)
    e_living_occ = ent_reg.async_get_or_create("binary_sensor", "test", "living_occ")
    ent_reg.async_update_entity(e_living_occ.entity_id, area_id=living_area.id)

    from homeassistant.util import dt as dt_util

    t0 = dt_util.utcnow()
    hass.states.async_set("sensor.outdoor_temp", "32.0")
    hass.states.async_set(e_study_t1.entity_id, "65.0")
    hass.states.async_set(e_study_t2.entity_id, "65.0")
    hass.states.async_set(e_living_t.entity_id, "71.0")
    hass.states.async_set(e_study_occ.entity_id, "on", {"device_class": "presence"})
    hass.states.async_set(e_living_occ.entity_id, "off", {"device_class": "occupancy"})
    object.__setattr__(
        hass.states.get(e_study_occ.entity_id),
        "last_changed",
        t0 - timedelta(minutes=15),
    )
    object.__setattr__(
        hass.states.get(e_living_occ.entity_id),
        "last_changed",
        t0 - timedelta(minutes=30),
    )

    conf = {
        CONF_NAME: "Test Fusion",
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
                CONF_NOMINAL_BTU: 24000.0,
            }
        },
        CONF_SPACES: [
            {
                CONF_ID: "first_floor",
                CONF_NAME: "First Floor",
                CONF_TEMP_SENSOR: e_living_t.entity_id,
                CONF_TEMP_SENSORS: [
                    e_study_t1.entity_id,
                    {
                        CONF_ENTITY_ID: e_study_t2.entity_id,
                        CONF_SENSOR_KIND: TempSensorKind.WALL_BOX.value,
                    },
                ],
                CONF_OCCUPANCY_SENSORS: [
                    e_study_occ.entity_id,
                    e_living_occ.entity_id,
                ],
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "hp",
                        CONF_NOMINAL_BTU: 12000.0,
                    }
                ],
            }
        ],
    }

    entry = MockConfigEntry(domain=DOMAIN, title="Test Fusion", data=conf)
    entry.add_to_hass(hass)
    manager = HvacFusionManager(hass, conf, entry_id=entry.entry_id)
    await manager.async_init()
    climate = HvacFusionSpaceClimate(manager, conf[CONF_SPACES][0])
    manager.register_space_entity("first_floor", climate)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = manager

    with patch("homeassistant.util.dt.utcnow", return_value=t0):
        await manager.async_evaluate()

    syn = manager.get_space_temp_synthesis(conf[CONF_SPACES][0])
    # Strictly 2 rooms (Study + Living Room), equal physical weight (50/50 -> physical_temp=68.0)
    assert set(syn.rooms.keys()) == {study_area.id, living_area.id}
    assert syn.rooms[study_area.id].physical_weight_share == pytest.approx(
        0.5, abs=0.01
    )
    assert syn.physical_temp == pytest.approx(68.0, abs=0.05)
    # Study occupied (3x) vs Living Room proven empty (0.15x) -> comfort_temp pulls strongly toward 65°F
    assert syn.comfort_temp is not None
    assert syn.comfort_temp < 65.5
    # Thermal-mass EMA tracked physical_temp (68.0), NOT comfort_temp (~65.3)
    assert manager._space_mass_temps["first_floor"] == pytest.approx(68.0, abs=0.05)

    attrs = climate.extra_state_attributes
    assert attrs["physical_temperature"] == pytest.approx(68.0, abs=0.05)
    assert attrs["temp_sensor_degraded"] is False
    assert attrs["temp_confidence_range"] is not None
    assert "temp_sensor_contributions" in HvacFusionSpaceClimate._unrecorded_attributes
    contribs = attrs["temp_sensor_contributions"]
    assert len(contribs) == 2
    # Sorted descending by room weight: occupied Study first, empty Living Room second
    assert contribs[0]["room_id"] == study_area.id
    assert contribs[0]["weight_pct"] > 90.0
    assert len(contribs[0]["sensors"]) == 2
    assert sum(
        s["weight_pct"] for r in contribs for s in r["sensors"]
    ) == pytest.approx(100.0, abs=0.3)

    # Diagnostics exposes outdoor provenance and per-room synthesis breakdown
    diag = await async_get_config_entry_diagnostics(hass, entry)
    assert diag["runtime"]["outdoor_temperature"]["source"] == "primary"
    assert "first_floor" in diag["space_temperature_synthesis"]
    diag_rooms = diag["space_temperature_synthesis"]["first_floor"]["rooms"]
    assert len(diag_rooms) == 2
    assert sum(
        s["space_weight_share"] for r in diag_rooms.values() for s in r["sensors"]
    ) == pytest.approx(1.0, abs=0.01)


@pytest.mark.asyncio
async def test_combo_device_pairing_without_area_and_auto_off_minisplit_suppression(
    hass,
) -> None:
    """
    1. Un-area'd combo device (temp + occupancy sharing device_id) pairs automatically.
    2. Space with sole off mini-split auto-classifies EMITTER_ONBOARD and suppresses false recovery.
    """
    from unittest.mock import patch

    from homeassistant.const import CONF_ENTITY_ID, CONF_ID, CONF_NAME
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er
    from pytest_homeassistant.common import MockConfigEntry

    from custom_components.hvac_fusion import HvacFusionManager
    from custom_components.hvac_fusion.climate import HvacFusionSpaceClimate
    from custom_components.hvac_fusion.const import (
        CONF_CONTROL_ENABLED,
        CONF_ELECTRIC_COST_PER_KWH,
        CONF_EMITTERS,
        CONF_GAS_COST_PER_THERM,
        CONF_NOMINAL_BTU,
        CONF_OCCUPANCY_SENSORS,
        CONF_OUTDOOR_TEMPERATURE_ENTITY,
        CONF_PRODUCER,
        CONF_PRODUCERS,
        CONF_PROFILE,
        CONF_SHARED_BOILER_ROLE,
        CONF_SPACES,
        CONF_TARIFFS,
        CONF_TEMP_SENSOR,
        CONF_TEMP_SENSORS,
        CONF_TYPE,
        CONF_ZONE_ID,
        DOMAIN,
    )

    entry = MockConfigEntry(domain=DOMAIN, title="Combo Test", data={})
    entry.add_to_hass(hass)
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)
    combo_dev = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={("ecobee", "smartsensor_1")},
        name="Office SmartSensor",
    )
    e_combo_t = ent_reg.async_get_or_create(
        "sensor", "ecobee", "ss1_temp", device_id=combo_dev.id
    )
    e_combo_o = ent_reg.async_get_or_create(
        "binary_sensor", "ecobee", "ss1_occ", device_id=combo_dev.id
    )

    from homeassistant.util import dt as dt_util

    t0 = dt_util.utcnow()
    hass.states.async_set("sensor.outdoor_temp", "15.0")
    hass.states.async_set(e_combo_t.entity_id, "66.0")
    hass.states.async_set(e_combo_o.entity_id, "on", {"device_class": "occupancy"})
    hass.states.async_set("sensor.hall_temp", "70.0")
    hass.states.async_set("sensor.primary_br_temp", "68.5")
    hass.states.async_set("climate.guest_ms", "off", {"current_temperature": 62.0})
    object.__setattr__(
        hass.states.get("climate.guest_ms"),
        "last_changed",
        t0 - timedelta(hours=1),
    )

    conf = {
        CONF_NAME: "Combo & Off MS",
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
                CONF_NOMINAL_BTU: 24000.0,
            },
            "boiler": {
                CONF_TYPE: "modulating_boiler",
                CONF_NOMINAL_BTU: 120000.0,
            },
        },
        CONF_SPACES: [
            {
                CONF_ID: "primary_br",
                CONF_NAME: "Primary BR",
                CONF_TEMP_SENSOR: "sensor.primary_br_temp",
                CONF_SHARED_BOILER_ROLE: "primary",
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "boiler",
                        CONF_ZONE_ID: "z2",
                    }
                ],
            },
            {
                CONF_ID: "guest_room",
                CONF_NAME: "Guest Room",
                CONF_TEMP_SENSOR: "climate.guest_ms",
                CONF_SHARED_BOILER_ROLE: "secondary",
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "hp",
                        CONF_ENTITY_ID: "climate.guest_ms",
                        CONF_NOMINAL_BTU: 9000.0,
                    },
                    {
                        CONF_TYPE: "hydronic",
                        CONF_PRODUCER: "boiler",
                        CONF_ZONE_ID: "z2",
                    },
                ],
            },
            {
                CONF_ID: "combo_space",
                CONF_NAME: "Combo Space",
                CONF_TEMP_SENSOR: e_combo_t.entity_id,
                CONF_TEMP_SENSORS: ["sensor.hall_temp"],
                CONF_OCCUPANCY_SENSORS: [e_combo_o.entity_id],
                CONF_EMITTERS: [
                    {
                        CONF_TYPE: "mini_split",
                        CONF_PRODUCER: "hp",
                        CONF_NOMINAL_BTU: 12000.0,
                    }
                ],
            },
        ],
    }

    manager = HvacFusionManager(hass, conf, entry_id=entry.entry_id)
    await manager.async_init()
    guest_climate = HvacFusionSpaceClimate(manager, conf[CONF_SPACES][1])
    manager.register_space_entity("guest_room", guest_climate)

    with patch("homeassistant.util.dt.utcnow", return_value=t0):
        await manager.async_evaluate()

    # 1. Combo device paired without HA Area: occupied combo sensor (3x) dominates unmonitored hall (1x)
    combo_syn = manager.get_space_temp_synthesis(conf[CONF_SPACES][2])
    assert f"device:{combo_dev.id}" in combo_syn.rooms
    assert combo_syn.rooms[f"device:{combo_dev.id}"].occupied_certainty == 100.0
    assert combo_syn.comfort_temp == pytest.approx(67.0, abs=0.1)

    # 2. Guest Room sole off mini-split auto-detected -> degraded -> suppresses false recovery & fallback
    guest_syn = manager.get_space_temp_synthesis(conf[CONF_SPACES][1])
    assert guest_syn.is_degraded is True
    assert guest_climate.extra_state_attributes["in_recovery"] is False
    assert guest_climate.extra_state_attributes["temp_sensor_degraded"] is True
    assert manager.last_plan is not None
    assert (
        manager.last_plan.space_directives["guest_room"].active_delivery_unit_ids == []
    )


@pytest.mark.asyncio
async def test_options_flow_space_edit_preserves_rich_sensor_pool_metadata(
    hass,
) -> None:
    """Editing a space in Options Flow preserves Tier-4 dict metadata on retained sensors."""
    from homeassistant import data_entry_flow
    from homeassistant.const import CONF_ENTITY_ID, CONF_ID, CONF_NAME
    from pytest_homeassistant.common import MockConfigEntry

    from custom_components.hvac_fusion.const import (
        CONF_BASE_WEIGHT,
        CONF_EMITTERS,
        CONF_OCCUPANCY_SENSORS,
        CONF_OUTDOOR_TEMPERATURE_ENTITY,
        CONF_PRODUCERS,
        CONF_ROOM_ID,
        CONF_SENSOR_KIND,
        CONF_SENSOR_OFFSET_F,
        CONF_SPACES,
        CONF_TARIFFS,
        CONF_TEMP_SENSOR,
        CONF_TEMP_SENSORS,
        DOMAIN,
    )

    primary_rich_entry = {
        CONF_ENTITY_ID: "sensor.living_temp",
        CONF_SENSOR_OFFSET_F: 0.75,
    }
    rich_entry = {
        CONF_ENTITY_ID: "sensor.study_temp",
        CONF_SENSOR_KIND: TempSensorKind.WALL_BOX.value,
        CONF_SENSOR_OFFSET_F: -1.5,
        CONF_ROOM_ID: "study",
        CONF_BASE_WEIGHT: 1.2,
    }
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="HVAC Fusion",
        data={
            CONF_NAME: "HVAC Fusion",
            CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
            CONF_TARIFFS: {},
            CONF_PRODUCERS: {},
            CONF_SPACES: [
                {
                    CONF_ID: "first_floor",
                    CONF_NAME: "First Floor",
                    CONF_TEMP_SENSOR: "sensor.living_temp",
                    CONF_TEMP_SENSORS: [primary_rich_entry, rich_entry],
                    CONF_EMITTERS: [],
                }
            ],
        },
    )
    entry.add_to_hass(hass)

    res = await hass.config_entries.options.async_init(entry.entry_id)
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "spaces_menu"}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"space_action": "first_floor"}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"action": "edit"}
    )
    assert res["step_id"] == "space_edit"

    res = await hass.config_entries.options.async_configure(
        res["flow_id"],
        {
            CONF_NAME: "First Floor",
            CONF_TEMP_SENSOR: "sensor.living_temp",
            CONF_TEMP_SENSORS: ["sensor.study_temp", "sensor.kitchen_temp"],
            CONF_OCCUPANCY_SENSORS: ["binary_sensor.study_occ"],
        },
    )
    assert res["step_id"] == "space_manage"

    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"action": "back"}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"space_action": "back"}
    )
    res = await hass.config_entries.options.async_configure(
        res["flow_id"], {"next_step_id": "finish"}
    )
    await hass.async_block_till_done()
    assert res["type"] is data_entry_flow.FlowResultType.CREATE_ENTRY

    saved_space = res["data"][CONF_SPACES][0]
    assert saved_space[CONF_TEMP_SENSORS] == [
        primary_rich_entry,
        rich_entry,
        "sensor.kitchen_temp",
    ]
    assert saved_space[CONF_OCCUPANCY_SENSORS] == ["binary_sensor.study_occ"]


# ---------------------------------------------------------------------------
# Adversarial Review Regression & Coverage Tests
# ---------------------------------------------------------------------------


def test_multi_sensor_room_occupancy_min_unoccupied_no_false_contradiction() -> None:
    """In a room with complementary PIR + mmWave/Ecobee sensors, a stale-off PIR
    must not trigger an immediate false contradiction or bypass ramp-down when the
    desk presence sensor just turned off.
    """
    t0 = datetime(2026, 12, 20, 14, 0, 0, tzinfo=UTC)

    # PIR has been off for 35m (unocc=100), mmWave just turned off 0s ago (occ=100, unocc=0)
    occ_0, unocc_0, contra_0 = compute_room_occupancy_certainty(
        [
            OccupancySensorReading(
                entity_id="binary_sensor.study_pir",
                room_id="study",
                is_active=False,
                kind=OccupancySensorKind.MOTION,
                state_changed_utc=t0 - timedelta(minutes=35),
            ),
            OccupancySensorReading(
                entity_id="binary_sensor.study_mmwave",
                room_id="study",
                is_active=False,
                kind=OccupancySensorKind.PRESENCE,
                state_changed_utc=t0,
            ),
        ],
        now_utc=t0,
    )
    assert occ_0 == 100.0
    assert unocc_0 == 0.0
    assert contra_0 is False
    assert compute_occupancy_relevance_factor(
        occ_0, unocc_0, contradiction=contra_0
    ) == pytest.approx(3.0)

    # 5 minutes later: still in grace/decay, NOT snapped to 0.15x
    occ_5, unocc_5, contra_5 = compute_room_occupancy_certainty(
        [
            OccupancySensorReading(
                entity_id="binary_sensor.study_pir",
                room_id="study",
                is_active=False,
                kind=OccupancySensorKind.MOTION,
                state_changed_utc=t0 - timedelta(minutes=40),
            ),
            OccupancySensorReading(
                entity_id="binary_sensor.study_mmwave",
                room_id="study",
                is_active=False,
                kind=OccupancySensorKind.PRESENCE,
                state_changed_utc=t0 - timedelta(minutes=5),
            ),
        ],
        now_utc=t0,
    )
    assert contra_5 is False
    assert unocc_5 == 0.0
    assert compute_occupancy_relevance_factor(occ_5, unocc_5) > 1.5

    # Supplemental ON while ALL vacancy-capable sensors are off 35m -> true contradiction
    occ_c, unocc_c, contra_c = compute_room_occupancy_certainty(
        [
            OccupancySensorReading(
                entity_id="binary_sensor.study_pir",
                room_id="study",
                is_active=False,
                kind=OccupancySensorKind.MOTION,
                state_changed_utc=t0 - timedelta(minutes=35),
            ),
            OccupancySensorReading(
                entity_id="binary_sensor.study_mmwave",
                room_id="study",
                is_active=False,
                kind=OccupancySensorKind.PRESENCE,
                state_changed_utc=t0 - timedelta(minutes=35),
            ),
            OccupancySensorReading(
                entity_id="light.study_desk",
                room_id="study",
                is_active=True,
                kind=OccupancySensorKind.SUPPLEMENTAL,
                state_changed_utc=t0 - timedelta(minutes=35),
            ),
        ],
        now_utc=t0,
    )
    assert occ_c == 70.0
    assert unocc_c == 100.0
    assert contra_c is True


@pytest.mark.asyncio
async def test_esphome_onboard_sensor_device_pairing_transitions_and_boot_safety(
    hass,
) -> None:
    """Verify Option 3A device-paired non-climate EMITTER_ONBOARD airflow lookup,
    real `last_changed` purge/coast timing (no 5-min quantization), HA-boot safety
    for off mini-splits & off occupancy sensors, and explicit `outdoor_temp=None`.
    """
    from unittest.mock import patch

    from homeassistant.const import CONF_ENTITY_ID, CONF_ID, CONF_NAME
    from homeassistant.helpers import device_registry as dr
    from homeassistant.helpers import entity_registry as er
    from homeassistant.util import dt as dt_util
    from pytest_homeassistant.common import MockConfigEntry

    from custom_components.hvac_fusion import HvacFusionManager
    from custom_components.hvac_fusion.const import (
        CONF_CONTROL_ENABLED,
        CONF_ELECTRIC_COST_PER_KWH,
        CONF_EMITTERS,
        CONF_OCCUPANCY_SENSORS,
        CONF_OUTDOOR_TEMPERATURE_ENTITY,
        CONF_PRODUCER,
        CONF_PRODUCERS,
        CONF_PROFILE,
        CONF_SENSOR_KIND,
        CONF_SPACES,
        CONF_TARIFFS,
        CONF_TEMP_SENSOR,
        CONF_TEMP_SENSORS,
        CONF_TYPE,
        DOMAIN,
    )

    entry = MockConfigEntry(domain=DOMAIN, title="ESPHome Test", data={})
    entry.add_to_hass(hass)
    dev_reg = dr.async_get(hass)
    ent_reg = er.async_get(hass)

    esphome_dev = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={("esphome", "living_ms_cn105")},
        name="Living Room Mini-Split",
    )
    e_ms_climate = ent_reg.async_get_or_create(
        "climate", "esphome", "living_ms_climate", device_id=esphome_dev.id
    )
    e_ms_temp = ent_reg.async_get_or_create(
        "sensor", "esphome", "living_ms_temp", device_id=esphome_dev.id
    )
    e_orphan_temp = ent_reg.async_get_or_create(
        "sensor", "esphome", "orphan_onboard_temp"
    )
    hall_dev = dev_reg.async_get_or_create(
        config_entry_id=entry.entry_id,
        identifiers={("ecobee", "hall_ss")},
        name="Hall SmartSensor",
    )
    e_hall_t = ent_reg.async_get_or_create(
        "sensor", "ecobee", "hall_temp", device_id=hall_dev.id
    )
    e_hall_o = ent_reg.async_get_or_create(
        "binary_sensor", "ecobee", "hall_occ", device_id=hall_dev.id
    )

    t0 = dt_util.utcnow()
    # Simulate HA boot: every entity has `last_changed == t0`
    hass.states.async_set("sensor.outdoor_temp", "15.0")
    hass.states.async_set(e_ms_climate.entity_id, "off", {"current_temperature": 62.0})
    hass.states.async_set(e_ms_temp.entity_id, "62.0")
    hass.states.async_set(e_orphan_temp.entity_id, "62.0")
    hass.states.async_set(e_hall_t.entity_id, "70.0")
    hass.states.async_set(e_hall_o.entity_id, "off", {"device_class": "occupancy"})
    for eid in (
        e_ms_climate.entity_id,
        e_ms_temp.entity_id,
        e_orphan_temp.entity_id,
        e_hall_t.entity_id,
        e_hall_o.entity_id,
    ):
        object.__setattr__(hass.states.get(eid), "last_changed", t0)

    space_esphome = {
        CONF_ID: "living",
        CONF_NAME: "Living",
        CONF_TEMP_SENSOR: e_ms_temp.entity_id,
        CONF_TEMP_SENSORS: [
            {
                CONF_ENTITY_ID: e_ms_temp.entity_id,
                CONF_SENSOR_KIND: TempSensorKind.EMITTER_ONBOARD.value,
            }
        ],
        CONF_EMITTERS: [
            {
                CONF_TYPE: "mini_split",
                CONF_PRODUCER: "hp",
                CONF_ENTITY_ID: e_ms_climate.entity_id,
            }
        ],
    }
    space_orphan = {
        CONF_ID: "orphan",
        CONF_NAME: "Orphan",
        CONF_TEMP_SENSOR: e_orphan_temp.entity_id,
        CONF_TEMP_SENSORS: [
            {
                CONF_ENTITY_ID: e_orphan_temp.entity_id,
                CONF_SENSOR_KIND: TempSensorKind.EMITTER_ONBOARD.value,
            }
        ],
        CONF_EMITTERS: [],
    }
    space_boot_occ = {
        CONF_ID: "boot_occ",
        CONF_NAME: "Boot Occ",
        CONF_TEMP_SENSOR: e_hall_t.entity_id,
        CONF_OCCUPANCY_SENSORS: [e_hall_o.entity_id],
        CONF_EMITTERS: [],
    }

    conf = {
        CONF_NAME: "ESPHome Test",
        CONF_CONTROL_ENABLED: False,
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_TARIFFS: {CONF_ELECTRIC_COST_PER_KWH: 0.25},
        CONF_PRODUCERS: {
            "hp": {
                CONF_TYPE: "inverter_heat_pump",
                CONF_PROFILE: "generic/cold_climate_heat_pump.json",
                "nominal_btu": 24000.0,
            }
        },
        CONF_SPACES: [space_esphome, space_orphan, space_boot_occ],
    }

    with patch("homeassistant.util.dt.utcnow", return_value=t0):
        manager = HvacFusionManager(hass, conf, entry_id=entry.entry_id)
        await manager.async_init()

        # 1. Boot-safe OFF mini-split via paired ESPHome sensor.* -> immediately degraded
        syn_boot = manager.synthesize_space_temp(
            space_esphome, outdoor_temp=15.0, now_utc=t0, update_state=True
        )
        assert syn_boot.is_degraded is True
        assert syn_boot.temp_uncertainty_f is not None
        assert syn_boot.temp_uncertainty_f > 5.0

        # 2. Orphan non-climate EMITTER_ONBOARD with no paired climate -> unknown airflow (conservative 0.5)
        syn_orphan = manager.synthesize_space_temp(
            space_orphan, outdoor_temp=15.0, now_utc=t0, update_state=True
        )
        assert syn_orphan.is_degraded is True
        assert syn_orphan.temp_uncertainty_f is not None
        assert 2.5 < syn_orphan.temp_uncertainty_f < syn_boot.temp_uncertainty_f

        # 3. Boot-safe OFF occupancy sensor -> neutral (0.0, 0.0) -> 1.0x, NOT phantom 3.0x,
        # while still reporting `has_occupancy_sensors=True` so UI shows settling instead of unmonitored
        syn_occ = manager.synthesize_space_temp(
            space_boot_occ, outdoor_temp=15.0, now_utc=t0, update_state=True
        )
        hall_room = next(iter(syn_occ.rooms.values()))
        assert hall_room.occupied_certainty == 0.0
        assert hall_room.unoccupied_certainty == 0.0
        assert hall_room.occupancy_factor == pytest.approx(1.0)
        assert hall_room.has_occupancy_sensors is True
        assert syn_occ.to_ui_contributions()[0]["has_occupancy_sensors"] is True
        assert syn_boot.to_ui_contributions()[0]["has_occupancy_sensors"] is False

        # 4. Explicit `outdoor_temp=None` must NOT be silently overridden by hass.states["sensor.outdoor_temp"]
        syn_outage = manager.synthesize_space_temp(
            space_esphome, outdoor_temp=None, now_utc=t0, update_state=False
        )
        assert syn_outage.temp_confidence_range is not None
        lo, hi = syn_outage.temp_confidence_range
        # Symmetric fallback widening around 62.0 when outdoor_temp is genuinely None
        assert (62.0 - lo) == pytest.approx(hi - 62.0, abs=0.05)

    # 5. Transition OFF -> HEAT at t0 + 10s, next eval at t0 + 5m:
    # Real `last_changed` (t0 + 10s) means elapsed = 4m50s > 1m purge -> full trust immediately!
    t1_change = t0 + timedelta(seconds=10)
    t1_eval = t0 + timedelta(minutes=5)
    hass.states.async_set(e_ms_climate.entity_id, "heat", {"current_temperature": 68.0})
    hass.states.async_set(e_ms_temp.entity_id, "68.0")
    object.__setattr__(
        hass.states.get(e_ms_climate.entity_id), "last_changed", t1_change
    )
    object.__setattr__(hass.states.get(e_ms_temp.entity_id), "last_reported", t1_eval)

    syn_running = manager.synthesize_space_temp(
        space_esphome, outdoor_temp=15.0, now_utc=t1_eval, update_state=True
    )
    assert syn_running.is_degraded is False
    assert syn_running.temp_uncertainty_f == pytest.approx(1.25, abs=0.05)


@pytest.mark.asyncio
async def test_occupancy_classification_unavailable_transition_and_diagnostics_json(
    hass,
) -> None:
    """Verify `_classify_occupancy_sensor` across domains, transition from valid to
    all-unavailable sensors, consistent `diagnostics.py` output & strict JSON safety.
    """
    import json
    from unittest.mock import patch

    from homeassistant.const import CONF_ID, CONF_NAME
    from homeassistant.util import dt as dt_util
    from pytest_homeassistant.common import MockConfigEntry

    from custom_components.hvac_fusion import HvacFusionManager
    from custom_components.hvac_fusion.climate import HvacFusionSpaceClimate
    from custom_components.hvac_fusion.const import (
        CONF_CONTROL_ENABLED,
        CONF_ELECTRIC_COST_PER_KWH,
        CONF_EMITTERS,
        CONF_OUTDOOR_TEMPERATURE_ENTITY,
        CONF_PRODUCERS,
        CONF_SPACES,
        CONF_TARIFFS,
        CONF_TEMP_SENSOR,
        DOMAIN,
    )
    from custom_components.hvac_fusion.diagnostics import (
        async_get_config_entry_diagnostics,
    )

    # Verify `_classify_occupancy_sensor` across all supported domains
    hass.states.async_set("light.den_lamp", "on")
    hass.states.async_set("switch.den_pc", "off")
    hass.states.async_set("media_player.den_tv", "playing")
    hass.states.async_set("media_player.den_speaker", "paused")
    hass.states.async_set("binary_sensor.den_pir", "on", {"device_class": "motion"})
    hass.states.async_set("binary_sensor.den_mmw", "on", {"device_class": "presence"})
    hass.states.async_set(
        "binary_sensor.den_ecobee", "off", {"device_class": "occupancy"}
    )

    assert HvacFusionManager._classify_occupancy_sensor(
        "light.den_lamp", hass.states.get("light.den_lamp")
    ) == (OccupancySensorKind.SUPPLEMENTAL, True)
    assert HvacFusionManager._classify_occupancy_sensor(
        "switch.den_pc", hass.states.get("switch.den_pc")
    ) == (OccupancySensorKind.SUPPLEMENTAL, False)
    assert HvacFusionManager._classify_occupancy_sensor(
        "media_player.den_tv", hass.states.get("media_player.den_tv")
    ) == (OccupancySensorKind.SUPPLEMENTAL, True)
    assert HvacFusionManager._classify_occupancy_sensor(
        "media_player.den_speaker", hass.states.get("media_player.den_speaker")
    ) == (OccupancySensorKind.SUPPLEMENTAL, False)
    assert HvacFusionManager._classify_occupancy_sensor(
        "binary_sensor.den_pir", hass.states.get("binary_sensor.den_pir")
    ) == (OccupancySensorKind.MOTION, True)
    assert HvacFusionManager._classify_occupancy_sensor(
        "binary_sensor.den_mmw", hass.states.get("binary_sensor.den_mmw")
    ) == (OccupancySensorKind.PRESENCE, True)
    assert HvacFusionManager._classify_occupancy_sensor(
        "binary_sensor.den_ecobee", hass.states.get("binary_sensor.den_ecobee")
    ) == (OccupancySensorKind.OCCUPANCY, False)

    # Diagnostics when entry is unloaded (`manager is None`)
    entry = MockConfigEntry(domain=DOMAIN, title="Diag Test", data={})
    entry.add_to_hass(hass)
    unloaded_diag = await async_get_config_entry_diagnostics(hass, entry)
    assert unloaded_diag["runtime"] == {"loaded": False}
    json.dumps(unloaded_diag, allow_nan=False)

    # Transition from valid temperature -> all sensors unavailable; verify climate & diagnostics consistency
    t0 = dt_util.utcnow()
    hass.states.async_set("sensor.outdoor_temp", "35.0")
    hass.states.async_set("sensor.den_temp", "68.0")
    conf = {
        CONF_NAME: "Diag Test",
        CONF_CONTROL_ENABLED: False,
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_TARIFFS: {CONF_ELECTRIC_COST_PER_KWH: 0.25},
        CONF_PRODUCERS: {},
        CONF_SPACES: [
            {
                CONF_ID: "den",
                CONF_NAME: "Den",
                CONF_TEMP_SENSOR: "sensor.den_temp",
                CONF_EMITTERS: [],
            }
        ],
    }
    manager = HvacFusionManager(hass, conf, entry_id=entry.entry_id)
    await manager.async_init()
    den_climate = HvacFusionSpaceClimate(manager, conf[CONF_SPACES][0])
    manager.register_space_entity("den", den_climate)
    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = manager

    # Before first evaluation (`last_plan is None`), diagnostics outdoor value & source must agree
    pre_diag = await async_get_config_entry_diagnostics(hass, entry)
    assert pre_diag["runtime"]["outdoor_temperature"]["value"] == 35.0
    assert pre_diag["runtime"]["outdoor_temperature"]["source"] == "primary"
    assert pre_diag["runtime"]["plan_diagnostics"] is None
    json.dumps(pre_diag, allow_nan=False)

    with patch("homeassistant.util.dt.utcnow", return_value=t0):
        await manager.async_evaluate()
    assert den_climate.native_current_temperature == pytest.approx(68.0)

    # Now both outdoor and space sensors go unavailable
    hass.states.async_set("sensor.outdoor_temp", "unavailable")
    hass.states.async_set("sensor.den_temp", "unavailable")
    with patch("homeassistant.util.dt.utcnow", return_value=t0 + timedelta(hours=2)):
        await manager.async_evaluate()

        assert den_climate.native_current_temperature is None
        assert den_climate.extra_state_attributes["temp_sensor_degraded"] is True
        assert den_climate.extra_state_attributes["physical_temperature"] is None

        post_diag = await async_get_config_entry_diagnostics(hass, entry)
        assert post_diag["runtime"]["outdoor_temperature"]["value"] is None
        assert post_diag["runtime"]["outdoor_temperature"]["source"] == "unavailable"
        assert post_diag["space_temperature_synthesis"]["den"]["comfort_temp"] is None
        json.dumps(post_diag, allow_nan=False)


@pytest.mark.asyncio
async def test_own_hvac_fusion_entities_ignored_at_runtime_and_conf_sync(hass) -> None:
    """Own hvac_fusion entities are ignored in synthesis/outdoor failover, and conf setter syncs runtime."""
    from homeassistant.const import CONF_ID, CONF_NAME
    from homeassistant.helpers import entity_registry as er
    from pytest_homeassistant.common import MockConfigEntry

    from custom_components.hvac_fusion import HvacFusionManager
    from custom_components.hvac_fusion.climate import HvacFusionSpaceClimate
    from custom_components.hvac_fusion.const import (
        CONF_CONTROL_ENABLED,
        CONF_ELECTRIC_COST_PER_KWH,
        CONF_EMITTERS,
        CONF_OUTDOOR_TEMPERATURE_ENTITY,
        CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES,
        CONF_PRODUCERS,
        CONF_SPACES,
        CONF_TARIFFS,
        CONF_TEMP_SENSOR,
        CONF_TEMP_SENSORS,
        DOMAIN,
        OutdoorTempSource,
    )

    entry = MockConfigEntry(domain=DOMAIN, title="Inception Guard", data={})
    entry.add_to_hass(hass)
    ent_reg = er.async_get(hass)
    own_crossover = ent_reg.async_get_or_create(
        "sensor",
        DOMAIN,
        "own_crossover_uid",
        suggested_object_id="hvac_fusion_economic_crossover_temperature",
        config_entry=entry,
    )

    # Space climate entity registered on manager (even without entity registry entry)
    hass.states.async_set("climate.den_space", "heat", {"current_temperature": 99.0})
    hass.states.async_set(own_crossover.entity_id, "41.5")
    hass.states.async_set("sensor.real_den_temp", "68.5")
    hass.states.async_set("sensor.real_outdoor", "33.0")

    conf = {
        CONF_NAME: "Inception Guard",
        CONF_CONTROL_ENABLED: False,
        CONF_OUTDOOR_TEMPERATURE_ENTITY: own_crossover.entity_id,
        CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES: ["sensor.real_outdoor"],
        CONF_TARIFFS: {CONF_ELECTRIC_COST_PER_KWH: 0.25},
        CONF_PRODUCERS: {},
        CONF_SPACES: [
            {
                CONF_ID: "den",
                CONF_NAME: "Den",
                CONF_TEMP_SENSOR: "climate.den_space",
                CONF_TEMP_SENSORS: [own_crossover.entity_id, "sensor.real_den_temp"],
                CONF_EMITTERS: [],
            }
        ],
    }

    manager = HvacFusionManager(hass, conf, entry_id=entry.entry_id)
    den_climate = HvacFusionSpaceClimate(manager, conf[CONF_SPACES][0])
    den_climate.entity_id = "climate.den_space"
    manager.register_space_entity("den", den_climate)

    # 1. Space synthesis ignores both climate.den_space (99°F) and own_crossover (41.5°F)
    syn = manager.get_space_temp_synthesis(conf[CONF_SPACES][0])
    assert syn.comfort_temp == pytest.approx(68.5)
    assert [c.entity_id for room in syn.rooms.values() for c in room.sensors] == [
        "sensor.real_den_temp"
    ]

    # 2. Outdoor temp ignores own_crossover and fails over to real_outdoor
    val, src, eid = manager.resolve_outdoor_temp()
    assert val == pytest.approx(33.0)
    assert src == OutdoorTempSource.FALLBACK
    assert eid == "sensor.real_outdoor"

    # 3. Reassigning manager.conf and aliased dicts stays synchronized with composed engines
    new_conf = dict(conf)
    new_conf[CONF_OUTDOOR_TEMPERATURE_ENTITY] = "sensor.real_outdoor"
    new_conf[CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES] = []
    manager.conf = new_conf
    assert manager._sensor_runtime.conf is new_conf
    val2, src2, eid2 = manager.resolve_outdoor_temp()
    assert val2 == pytest.approx(33.0)
    assert src2 == OutdoorTempSource.PRIMARY
    assert eid2 == "sensor.real_outdoor"

    manager._space_mass_temps = {"den": 67.5}
    assert manager._cost_tracker.space_mass_temps == {"den": 67.5}
    manager._emitter_on_state = {}
    assert manager._sensor_runtime.emitter_on_state == {}
