"""Scenario-based TDD suite for room sensing overrides, standby rooms & guardrails.

Covers Scenarios 1–10:
  1. Windy-day Living Room PIR timeout (Ecobee occupancy override + physical_temp invariance)
  2. Orthogonal coexistence: Reading in Living Room (occupancy) + Cookie Day in Kitchen (weight=0)
  3. Explicit `standby: true` room activation (configured base_weight preserved, `all` isolation)
  4. Floating `coldest` selector, degraded-room immunity & implausible temp sensor rejection
  5. Floating `occupied` / `unoccupied` selectors & two-pass acyclic composition
  6. Specificity precedence (`explicit` > floating subset > `all`) & field-level merge
  7. Adversarial invariants: all-excluded fallback, degraded-room mix, symmetric overshoot cap
  8. HA service `override_id` isolation, collision rejection, `replace=True`, anonymous & safe clear
  9. Strict `ServiceValidationError` input validation (cyclic occupancy, unknown room, bounds)
 10. Expiry, HA reboot (`RestoreEntity`) persistence, polling invariant, closed-loop actuation & config/MCP
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.components.climate import HVACMode
from homeassistant.const import CONF_ENTITY_ID, CONF_ID, CONF_NAME, STATE_OFF, STATE_ON
from homeassistant.core import HomeAssistant, ServiceCall, State
from homeassistant.exceptions import ServiceValidationError
from hvac_crossover import DualFuelCoordinator

from custom_components.hvac_fusion import HvacFusionManager
from custom_components.hvac_fusion.calibration_io import async_update_calibration
from custom_components.hvac_fusion.climate import (
    ComfortBoostExtraStoredData,
    HvacFusionSpaceClimate,
)
from custom_components.hvac_fusion.const import (
    CONF_BASE_WEIGHT,
    CONF_EMITTERS,
    CONF_MAX_OVERRIDE_SPACE_DRIFT_F,
    CONF_OCCUPANCY_SENSORS,
    CONF_OUTDOOR_TEMPERATURE_ENTITY,
    CONF_PRODUCER,
    CONF_PRODUCERS,
    CONF_ROOM_ID,
    CONF_SENSOR_KIND,
    CONF_SPACES,
    CONF_STANDBY,
    CONF_TEMP_SENSOR,
    CONF_TEMP_SENSORS,
    CONF_TYPE,
    DEFAULT_MAX_OVERRIDE_SPACE_DRIFT_F,
    DOMAIN,
    MAX_PLAUSIBLE_INDOOR_TEMP_F,
    MAX_ROOM_OVERRIDES_PER_SPACE,
    MIN_PLAUSIBLE_INDOOR_TEMP_F,
    OccupancySensorKind,
    RoomOccupancyOverride,
    RoomSelector,
    TempSensorKind,
)
from custom_components.hvac_fusion.sensor_synthesis import (
    OccupancySensorReading,
    RoomSensingOverride,
    TempSensorReading,
    synthesize_space_temperature,
)
from custom_components.hvac_fusion.services import async_register_services

T0 = datetime(2026, 12, 28, 20, 0, 0, tzinfo=UTC)


def _fresh_reading(
    entity_id: str,
    room_id: str,
    temp_f: float,
    *,
    room_name: str | None = None,
    kind: TempSensorKind = TempSensorKind.AMBIENT,
    emitter_is_on: bool | None = None,
    emitter_changed_mins_ago: int | None = None,
    reported_mins_ago: int = 1,
) -> TempSensorReading:
    return TempSensorReading(
        entity_id=entity_id,
        room_id=room_id,
        room_name=room_name or room_id.replace("_", " ").title(),
        temp_f=temp_f,
        kind=kind,
        last_reported_utc=T0 - timedelta(minutes=reported_mins_ago),
        emitter_is_on=emitter_is_on,
        emitter_state_changed_utc=(
            T0 - timedelta(minutes=emitter_changed_mins_ago)
            if emitter_changed_mins_ago is not None
            else None
        ),
    )


def _occ_reading(
    entity_id: str,
    room_id: str,
    is_active: bool,
    *,
    mins_ago: int = 35,
    kind: OccupancySensorKind = OccupancySensorKind.OCCUPANCY,
) -> OccupancySensorReading:
    return OccupancySensorReading(
        entity_id=entity_id,
        room_id=room_id,
        is_active=is_active,
        kind=kind,
        state_changed_utc=T0 - timedelta(minutes=mins_ago),
    )


# ---------------------------------------------------------------------------
# Scenario 1: Windy-day Living Room PIR Timeout (Ecobee occupancy override)
# ---------------------------------------------------------------------------


def test_scenario_1_windy_day_living_room_pir_timeout() -> None:
    """Overriding timed-out Living Room to occupied shifts comfort_temp without touching physical_temp."""
    temps = [
        _fresh_reading("sensor.lr_temp", "living_room", 64.0),
        _fresh_reading("sensor.dr_temp", "dining_room", 69.0),
        _fresh_reading("sensor.kt_temp", "kitchen", 69.5),
    ]
    # Living Room Ecobee PIR timed out 35m ago (O=0, U=100 -> 0.15x);
    # Dining Room unmonitored (1.0x); Kitchen unoccupied (0.15x).
    occs = [
        _occ_reading("binary_sensor.lr_occ", "living_room", False, mins_ago=35),
        _occ_reading("binary_sensor.kt_occ", "kitchen", False, mins_ago=35),
    ]

    baseline = synthesize_space_temperature(temps, occupancy_readings=occs, now_utc=T0)
    # Oracle: (0.15*64 + 1.0*69 + 0.15*69.5) / 1.30 = 68.48°F (would miss 68°F heat_to!)
    assert baseline.comfort_temp == pytest.approx(68.48, abs=0.05)
    assert baseline.rooms["living_room"].comfort_weight_share == pytest.approx(
        0.15 / 1.30, abs=0.01
    )
    # Static physical_temp: (64 + 69 + 69.5) / 3 = 67.50°F
    assert baseline.physical_temp == pytest.approx(67.50, abs=0.02)

    override = RoomSensingOverride(
        override_id="reading_living_room",
        rooms=("living_room",),
        occupancy=RoomOccupancyOverride.OCCUPIED,
        expires_at_utc=T0 + timedelta(hours=2),
        created_at_utc=T0,
        reason="Reading in drafty living room",
    )
    with_override = synthesize_space_temperature(
        temps, occupancy_readings=occs, room_overrides=(override,), now_utc=T0
    )

    # Oracle: (3.0*64 + 1.0*69 + 0.15*69.5) / 4.15 = 65.40°F
    assert with_override.comfort_temp == pytest.approx(65.40, abs=0.05)
    assert with_override.rooms["living_room"].comfort_weight_share == pytest.approx(
        3.0 / 4.15, abs=0.01
    )
    assert with_override.rooms["living_room"].occupied_certainty == 100.0
    assert with_override.rooms["living_room"].unoccupied_certainty == 0.0
    assert (
        with_override.rooms["living_room"].occupancy_override
        == RoomOccupancyOverride.OCCUPIED
    )
    # Invariant: physical_temp is 100% invariant (zero phantom dT/dt BTU spike)
    assert with_override.physical_temp == baseline.physical_temp


# ---------------------------------------------------------------------------
# Scenario 2: Orthogonal Coexistence — Reading in Living Room + Cookie Day
# ---------------------------------------------------------------------------


def test_scenario_2_orthogonal_reading_and_cookie_day_coexistence() -> None:
    """Occupancy and weight multiply orthogonally; clearing one preserves the other."""
    temps = [
        _fresh_reading("sensor.lr_temp", "living_room", 65.0),
        _fresh_reading("sensor.kt_temp", "kitchen", 78.0),  # Oven blasting!
        _fresh_reading("sensor.dr_temp", "dining_room", 68.0),
    ]
    # Baker is actively standing in the Kitchen (O=100 -> 3.0x); Living Room PIR timed out.
    occs = [
        _occ_reading("binary_sensor.lr_occ", "living_room", False, mins_ago=40),
        _occ_reading("binary_sensor.kt_occ", "kitchen", True, mins_ago=10),
    ]

    reading = RoomSensingOverride(
        override_id="reading",
        rooms=("living_room",),
        occupancy=RoomOccupancyOverride.OCCUPIED,
        expires_at_utc=T0 + timedelta(hours=2),
        created_at_utc=T0,
    )
    cookie_day = RoomSensingOverride(
        override_id="cookie_day",
        rooms=("kitchen",),
        weight=0.0,
        expires_at_utc=T0 + timedelta(hours=5),
        created_at_utc=T0 + timedelta(seconds=1),
    )

    both = synthesize_space_temperature(
        temps,
        occupancy_readings=occs,
        room_overrides=(reading, cookie_day),
        now_utc=T0,
    )
    # Kitchen weight=0.0 * 3.0x = 0.0 even while baker triggers motion sensor!
    assert both.rooms["kitchen"].comfort_weight_share == 0.0
    assert both.rooms["kitchen"].weight_override == 0.0
    # Oracle: (3.0*65 + 1.0*68) / 4.0 = 65.75°F
    assert both.comfort_temp == pytest.approx(65.75, abs=0.05)
    # Physical temp still uses static weights: (65 + 78 + 68) / 3 = 70.33°F
    assert both.physical_temp == pytest.approx(70.33, abs=0.05)

    # Reading ends early -> remove ONLY `reading`, `cookie_day` remains active
    only_cookie = synthesize_space_temperature(
        temps,
        occupancy_readings=occs,
        room_overrides=(cookie_day,),
        now_utc=T0,
    )
    assert only_cookie.rooms["kitchen"].comfort_weight_share == 0.0
    # Living room reverts to unoccupied (0.15x) vs dining (1.0x): (0.15*65 + 1.0*68)/1.15 = 67.61°F
    assert only_cookie.comfort_temp == pytest.approx(67.61, abs=0.05)


# ---------------------------------------------------------------------------
# Scenario 3: Explicit `standby: true` Rooms (Not base_weight == 0)
# ---------------------------------------------------------------------------


def test_scenario_3_explicit_standby_rooms_and_all_isolation() -> None:
    """Standby rooms stay dormant by default & on `all`, activating at configured base_weight."""
    temps = [
        _fresh_reading("sensor.lr_temp", "living_room", 69.0),
        _fresh_reading("sensor.mb_temp", "master_bedroom", 63.0),
    ]
    occs = [
        _occ_reading("binary_sensor.mb_occ", "master_bedroom", True, mins_ago=15),
    ]
    base_weights = {"living_room": 1.0, "master_bedroom": 1.5}
    standby_map = {"living_room": False, "master_bedroom": True}

    # Dormant: Stage-1 evaluates master_bedroom, but both comfort & physical ignore it
    dormant = synthesize_space_temperature(
        temps,
        occupancy_readings=occs,
        room_base_weights=base_weights,
        room_standby=standby_map,
        now_utc=T0,
    )
    assert dormant.comfort_temp == pytest.approx(69.0, abs=0.02)
    assert dormant.physical_temp == pytest.approx(69.0, abs=0.02)
    assert dormant.rooms["master_bedroom"].is_standby is True
    assert dormant.rooms["master_bedroom"].standby_activated is False
    assert dormant.rooms["master_bedroom"].temp_f == pytest.approx(63.0, abs=0.02)
    assert dormant.rooms["master_bedroom"].occupied_certainty == 100.0
    assert dormant.rooms["master_bedroom"].comfort_weight_share == 0.0
    assert dormant.rooms["master_bedroom"].physical_weight_share == 0.0

    # `all` does NOT wake dormant standby rooms
    all_neutral = RoomSensingOverride(
        rooms=(RoomSelector.ALL.value,),
        occupancy=RoomOccupancyOverride.NEUTRAL,
        expires_at_utc=T0 + timedelta(hours=2),
        created_at_utc=T0,
    )
    with_all = synthesize_space_temperature(
        temps,
        occupancy_readings=occs,
        room_base_weights=base_weights,
        room_standby=standby_map,
        room_overrides=(all_neutral,),
        now_utc=T0,
    )
    assert with_all.rooms["master_bedroom"].standby_activated is False
    assert with_all.comfort_temp == pytest.approx(69.0, abs=0.02)

    # Targeting `standby` (with weight=None) activates master_bedroom at configured base_weight=1.5!
    wake_standby = RoomSensingOverride(
        rooms=(RoomSelector.STANDBY.value,),
        expires_at_utc=T0 + timedelta(hours=4),
        created_at_utc=T0,
    )
    activated = synthesize_space_temperature(
        temps,
        occupancy_readings=occs,
        room_base_weights=base_weights,
        room_standby=standby_map,
        room_overrides=(wake_standby,),
        now_utc=T0,
    )
    assert activated.rooms["master_bedroom"].standby_activated is True
    # Living room: 1.0 * 1.0 = 1.0; Master bedroom: 1.5 * 3.0 (occupied) = 4.5
    # Oracle: (1.0*69 + 4.5*63) / 5.5 = 64.09°F
    assert activated.comfort_temp == pytest.approx(64.09, abs=0.05)
    # Physical temp remains anchored strictly to non-standby rooms (69.0°F)
    assert activated.physical_temp == pytest.approx(69.0, abs=0.02)

    # Misconfig fail-safe: all rooms standby -> falls back rather than dividing by zero
    all_standby = synthesize_space_temperature(
        temps,
        room_base_weights=base_weights,
        room_standby={"living_room": True, "master_bedroom": True},
        now_utc=T0,
    )
    assert all_standby.comfort_temp is not None
    assert all_standby.physical_temp is not None


# ---------------------------------------------------------------------------
# Scenario 4: Floating `coldest`, Degraded-Room Immunity & Implausible Temps
# ---------------------------------------------------------------------------


def test_scenario_4_floating_coldest_degraded_immunity_and_implausible_temps() -> None:
    """`coldest` floats dynamically across healthy participating rooms, ignoring degraded/implausible/dormant."""
    # Room C is a cold-soaked OFF exterior-wall mini-split (degraded);
    # Room E is a DS18B20 power-on reset fault at 185°F (implausible);
    # Room F is a dead thermistor at -40°F (implausible);
    # Room D is a dormant standby room at 58°F.
    temps_t1 = [
        _fresh_reading("sensor.a", "room_a", 65.0),
        _fresh_reading("sensor.b", "room_b", 66.0),
        _fresh_reading(
            "climate.c_ms",
            "room_c",
            60.0,
            kind=TempSensorKind.EMITTER_ONBOARD,
            emitter_is_on=False,
            emitter_changed_mins_ago=60,
        ),
        _fresh_reading("sensor.d", "room_d", 58.0),
        _fresh_reading(
            "sensor.e", "room_e", MAX_PLAUSIBLE_INDOOR_TEMP_F + 55.0
        ),  # 185F
        _fresh_reading(
            "sensor.f", "room_f", MIN_PLAUSIBLE_INDOOR_TEMP_F - 60.0
        ),  # -40F
    ]
    standby_map = {"room_d": True}
    coldest_rule = RoomSensingOverride(
        override_id="boost_coldest",
        rooms=(RoomSelector.COLDEST.value,),
        weight=3.0,
        occupancy=RoomOccupancyOverride.OCCUPIED,
        expires_at_utc=T0 + timedelta(hours=3),
        created_at_utc=T0,
    )

    res_t1 = synthesize_space_temperature(
        temps_t1,
        room_standby=standby_map,
        room_overrides=(coldest_rule,),
        outdoor_temp_f=15.0,
        now_utc=T0,
    )
    # Implausible sensors (-40°F, 185°F) dropped completely (never poison temp or coldest!)
    assert "room_e" not in res_t1.rooms
    assert "room_f" not in res_t1.rooms
    # Degraded room_c is present & marked degraded, and does NOT win coldest
    assert res_t1.rooms["room_c"].degraded is True
    assert res_t1.coldest_room_id == "room_a"
    assert res_t1.rooms["room_a"].weight_override == 3.0
    assert res_t1.rooms["room_a"].occupancy_override == RoomOccupancyOverride.OCCUPIED
    assert res_t1.rooms["room_b"].weight_override is None
    assert res_t1.rooms["room_c"].weight_override is None
    assert res_t1.rooms["room_d"].standby_activated is False

    # Tick 2: room_a warms to 67.0°F, room_b cools to 64.5°F -> `coldest` floats to room_b
    temps_t2 = [
        _fresh_reading("sensor.a", "room_a", 67.0),
        _fresh_reading("sensor.b", "room_b", 64.5),
        temps_t1[2],
        temps_t1[3],
    ]
    res_t2 = synthesize_space_temperature(
        temps_t2,
        room_standby=standby_map,
        room_overrides=(coldest_rule,),
        outdoor_temp_f=15.0,
        now_utc=T0,
    )
    assert res_t2.coldest_room_id == "room_b"
    assert res_t2.rooms["room_b"].weight_override == 3.0
    assert res_t2.rooms["room_a"].weight_override is None

    # Tick 3: second rule activates standby room_d (58°F, healthy) -> coldest floats to room_d!
    wake_d = RoomSensingOverride(
        override_id="wake_d",
        rooms=("room_d",),
        expires_at_utc=T0 + timedelta(hours=3),
        created_at_utc=T0,
    )
    res_t3 = synthesize_space_temperature(
        temps_t2,
        room_standby=standby_map,
        room_overrides=(wake_d, coldest_rule),
        outdoor_temp_f=15.0,
        now_utc=T0,
    )
    assert res_t3.rooms["room_d"].standby_activated is True
    assert res_t3.coldest_room_id == "room_d"
    assert res_t3.rooms["room_d"].weight_override == 3.0

    # Single-sensor space with implausible reading degrades cleanly to comfort_temp=None
    broken_only = synthesize_space_temperature(
        [_fresh_reading("sensor.bad", "solo", 185.0)],
        now_utc=T0,
    )
    assert broken_only.comfort_temp is None
    assert broken_only.physical_temp is None
    assert broken_only.is_degraded is True


# ---------------------------------------------------------------------------
# Scenario 5: Floating `occupied` / `unoccupied` Selectors & Two-Pass Acyclicity
# ---------------------------------------------------------------------------


def test_scenario_5_floating_occupied_unoccupied_two_pass_acyclic() -> None:
    """Pass 2 sees Pass-1 occupancy overrides; unmonitored & contradictory match neither."""
    temps = [
        _fresh_reading("sensor.lr", "living_room", 64.0),
        _fresh_reading("sensor.kt", "kitchen", 70.0),
        _fresh_reading("sensor.dr", "dining_room", 68.0),
        _fresh_reading("sensor.sr", "sunroom", 72.0),
    ]
    occs = [
        # Living room PIR timed out -> Pass 1 overrides to occupied
        _occ_reading("binary_sensor.lr_occ", "living_room", False, mins_ago=40),
        # Kitchen genuinely unoccupied (U=100)
        _occ_reading("binary_sensor.kt_occ", "kitchen", False, mins_ago=40),
        # Sunroom contradictory: supplemental light ON (O=70) + PIR off 40m (U=100) -> contradiction!
        _occ_reading(
            "light.sr_lamp",
            "sunroom",
            True,
            mins_ago=10,
            kind=OccupancySensorKind.SUPPLEMENTAL,
        ),
        _occ_reading("binary_sensor.sr_occ", "sunroom", False, mins_ago=40),
        # Dining room unmonitored (O=0, U=0)
    ]

    overrides = (
        RoomSensingOverride(
            override_id="lr_reading",
            rooms=("living_room",),
            occupancy=RoomOccupancyOverride.OCCUPIED,
            expires_at_utc=T0 + timedelta(hours=2),
            created_at_utc=T0,
        ),
        RoomSensingOverride(
            override_id="mute_unocc",
            rooms=(RoomSelector.UNOCCUPIED.value,),
            weight=0.0,
            expires_at_utc=T0 + timedelta(hours=2),
            created_at_utc=T0 + timedelta(seconds=1),
        ),
        RoomSensingOverride(
            override_id="boost_occ",
            rooms=(RoomSelector.OCCUPIED.value,),
            weight=2.0,
            expires_at_utc=T0 + timedelta(hours=2),
            created_at_utc=T0 + timedelta(seconds=2),
        ),
    )

    res = synthesize_space_temperature(
        temps, occupancy_readings=occs, room_overrides=overrides, now_utc=T0
    )
    # Living room: Pass-1 occupied -> matched by `occupied` (weight=2.0), NOT `unoccupied`
    assert res.rooms["living_room"].weight_override == 2.0
    assert res.rooms["living_room"].occupancy_override == RoomOccupancyOverride.OCCUPIED
    # Kitchen: matched by `unoccupied` -> weight=0.0
    assert res.rooms["kitchen"].weight_override == 0.0
    assert res.rooms["kitchen"].comfort_weight_share == 0.0
    # Dining (unmonitored) & Sunroom (contradiction): matched by neither!
    assert res.rooms["dining_room"].weight_override is None
    assert res.rooms["sunroom"].contradiction is True
    assert res.rooms["sunroom"].weight_override is None


# ---------------------------------------------------------------------------
# Scenario 6: Specificity Precedence & Field-Level Merge
# ---------------------------------------------------------------------------


def test_scenario_6_specificity_precedence_and_field_level_merge() -> None:
    """Explicit room_id > floating subset > all, merged independently per field."""
    temps = [
        _fresh_reading("sensor.lr", "living_room", 64.0),  # coldest!
        _fresh_reading("sensor.dr", "dining_room", 68.0),
    ]
    occs = [
        _occ_reading("binary_sensor.lr_occ", "living_room", False, mins_ago=40),
        _occ_reading("binary_sensor.dr_occ", "dining_room", False, mins_ago=40),
    ]

    overrides = (
        # Broadest tier: sets both occupancy=neutral and weight=1.0
        RoomSensingOverride(
            override_id="r_all",
            rooms=(RoomSelector.ALL.value,),
            occupancy=RoomOccupancyOverride.NEUTRAL,
            weight=1.0,
            expires_at_utc=T0 + timedelta(hours=2),
            created_at_utc=T0,
        ),
        # Middle tier: overrides weight only on coldest (living_room)
        RoomSensingOverride(
            override_id="r_cold",
            rooms=(RoomSelector.COLDEST.value,),
            weight=2.5,
            expires_at_utc=T0 + timedelta(hours=2),
            created_at_utc=T0 + timedelta(seconds=1),
        ),
        # Highest tier: overrides occupancy only on living_room
        RoomSensingOverride(
            override_id="r_lr",
            rooms=("living_room",),
            occupancy=RoomOccupancyOverride.OCCUPIED,
            expires_at_utc=T0 + timedelta(hours=2),
            created_at_utc=T0 + timedelta(seconds=2),
        ),
    )

    res = synthesize_space_temperature(
        temps, occupancy_readings=occs, room_overrides=overrides, now_utc=T0
    )
    # Living room merges field-by-field: occupancy from explicit (occupied=3.0x), weight from coldest (2.5)
    assert res.rooms["living_room"].occupancy_override == RoomOccupancyOverride.OCCUPIED
    assert res.rooms["living_room"].weight_override == 2.5
    # Dining room gets both from `all`: neutral (1.0x), weight=1.0
    assert res.rooms["dining_room"].occupancy_override == RoomOccupancyOverride.NEUTRAL
    assert res.rooms["dining_room"].weight_override == 1.0
    # Oracle: lr=2.5*3.0=7.5, dr=1.0*1.0=1.0 -> (7.5*64 + 1.0*68)/8.5 = 64.47°F
    assert res.comfort_temp == pytest.approx(64.47, abs=0.05)


# ---------------------------------------------------------------------------
# Scenario 7: Adversarial Invariants (All-Excluded, Degraded Mix, Overshoot Cap)
# ---------------------------------------------------------------------------


def test_scenario_7_adversarial_all_excluded_degraded_mix_and_overshoot_cap() -> None:
    """All-excluded falls back safely; degraded occupied room is damped; symmetric overshoot clamps."""
    # 7A: All rooms excluded via weight=0.0 -> fail-safe revert to static weights
    temps_a = [
        _fresh_reading("sensor.lr", "living_room", 65.0),
        _fresh_reading("sensor.dr", "dining_room", 69.0),
    ]
    exclude_all = RoomSensingOverride(
        rooms=(RoomSelector.ALL.value,),
        weight=0.0,
        expires_at_utc=T0 + timedelta(hours=1),
        created_at_utc=T0,
    )
    res_excl = synthesize_space_temperature(
        temps_a, room_overrides=(exclude_all,), now_utc=T0
    )
    assert res_excl.all_excluded_fallback is True
    assert res_excl.comfort_temp == pytest.approx(67.0, abs=0.05)
    assert res_excl.physical_temp == pytest.approx(67.0, abs=0.05)

    # 7B: Degraded room in the mix with explicit occupancy="occupied" -> damped by measurement_quality
    temps_b = [
        _fresh_reading("sensor.dr", "dining_room", 68.0),
        _fresh_reading(
            "climate.lr_ms",
            "living_room",
            58.0,
            kind=TempSensorKind.EMITTER_ONBOARD,
            emitter_is_on=False,
            emitter_changed_mins_ago=60,
        ),
    ]
    lr_occ = RoomSensingOverride(
        rooms=("living_room",),
        occupancy=RoomOccupancyOverride.OCCUPIED,
        expires_at_utc=T0 + timedelta(hours=1),
        created_at_utc=T0,
    )
    res_deg = synthesize_space_temperature(
        temps_b, room_overrides=(lr_occ,), outdoor_temp_f=15.0, now_utc=T0
    )
    # Degraded room has large sigma (~6.1°F) -> tiny eff_p & damped quality -> dining still dominates (>95%)
    assert res_deg.rooms["living_room"].degraded is True
    assert res_deg.rooms["living_room"].comfort_weight_share < 0.05
    assert res_deg.comfort_temp > 67.5

    # 7C: Heating overshoot taper & hard cap + tight deadband cool protection
    # Living room (native) vs standby master bedroom (62°F) pulling comfort_temp down
    def _eval_heat_overshoot(
        primary_temp: float,
        *,
        heat_to: float = 68.0,
        cool_to: float | None = 76.0,
        cap: float = 3.0,
    ):
        return synthesize_space_temperature(
            [
                _fresh_reading("sensor.lr", "living_room", primary_temp),
                _fresh_reading("sensor.mb", "master_bedroom", 62.0),
            ],
            room_standby={"master_bedroom": True},
            room_overrides=(
                RoomSensingOverride(
                    rooms=("master_bedroom",),
                    weight=3.0,
                    expires_at_utc=T0 + timedelta(hours=2),
                    created_at_utc=T0,
                ),
            ),
            heat_to=heat_to,
            cool_to=cool_to,
            max_override_space_drift_f=cap,
            now_utc=T0,
        )

    # Ceiling = 68 + 3 = 71.0; taper band = [70.5, 71.0]
    r_below = _eval_heat_overshoot(70.0)
    assert r_below.deadband_clip_note is None
    # Unclamped: (1*70 + 3*62)/4 = 64.0
    assert r_below.comfort_temp == pytest.approx(64.0, abs=0.05)

    r_mid = _eval_heat_overshoot(
        70.75
    )  # alpha = 0.5 between unclamped 64.1875 and 70.75 -> 67.47
    assert r_mid.deadband_clip_note is None
    assert r_mid.comfort_temp == pytest.approx(67.47, abs=0.05)

    r_high = _eval_heat_overshoot(
        71.2
    )  # >= 71.0 -> fully clamped to primary_temp (71.2); normal drift cap needs no deadband note
    assert r_high.deadband_clip_note is None
    assert r_high.comfort_temp == pytest.approx(71.2, abs=0.05)

    # Tight deadband (heat_to=68, cool_to=70, cap=3.0) -> ceiling & clamp target capped to cool_to - 1.0 = 69.0!
    r_tight = _eval_heat_overshoot(69.1, heat_to=68.0, cool_to=70.0, cap=3.0)
    assert r_tight.deadband_clip_note is not None
    assert r_tight.comfort_temp == pytest.approx(69.0, abs=0.05)

    # Disabled when max_override_space_drift_f == 0.0
    r_disabled = _eval_heat_overshoot(72.0, cap=0.0)
    assert r_disabled.deadband_clip_note is None
    assert r_disabled.comfort_temp == pytest.approx(64.5, abs=0.05)

    # 7D: Cooling symmetry (standby warm room pulling comfort_temp UP while primary cools)
    r_cool = synthesize_space_temperature(
        [
            _fresh_reading("sensor.lr", "living_room", 70.8),
            _fresh_reading("sensor.sr", "sunroom", 82.0),
        ],
        room_standby={"sunroom": True},
        room_overrides=(
            RoomSensingOverride(
                rooms=("sunroom",),
                weight=3.0,
                expires_at_utc=T0 + timedelta(hours=2),
                created_at_utc=T0,
            ),
        ),
        heat_to=68.0,
        cool_to=74.0,
        max_override_space_drift_f=3.0,  # floor = 71.0
        now_utc=T0,
    )
    assert r_cool.deadband_clip_note is None
    assert r_cool.comfort_temp == pytest.approx(70.8, abs=0.05)


# ---------------------------------------------------------------------------
# Helpers for HA Service / Climate / Reboot Tests (Scenarios 8–10)
# ---------------------------------------------------------------------------


def _build_multiroom_manager(
    now_utc: datetime = T0,
) -> tuple[MagicMock, HvacFusionManager, HvacFusionSpaceClimate]:
    """Create a mocked HA instance, HvacFusionManager, and multi-room Space climate entity."""
    hass = MagicMock(spec=HomeAssistant)
    hass.states = MagicMock()
    hass.services = MagicMock()
    hass.services.async_call = AsyncMock()
    hass.services.has_service = MagicMock(return_value=False)
    hass.async_add_executor_job = AsyncMock(side_effect=lambda fn, *args: fn(*args))
    registered_services: dict[str, object] = {}

    def _register(domain: str, name: str, handler: object) -> None:
        registered_services[f"{domain}.{name}"] = handler

    hass.services.async_register = MagicMock(side_effect=_register)
    hass.data = {}
    hass._registered_services = registered_services  # test helper access

    states_map: dict[str, State] = {
        "sensor.outdoor": State("sensor.outdoor", "20.0"),
        "sensor.lr_temp": State("sensor.lr_temp", "64.0"),
        "sensor.kt_temp": State("sensor.kt_temp", "70.0"),
        "sensor.mb_temp": State("sensor.mb_temp", "62.0"),
        "binary_sensor.lr_occ": State(
            "binary_sensor.lr_occ",
            STATE_OFF,
            last_changed=now_utc - timedelta(minutes=40),
        ),
        "binary_sensor.kt_occ": State(
            "binary_sensor.kt_occ",
            STATE_ON,
            last_changed=now_utc - timedelta(minutes=10),
        ),
        "climate.z1_boiler": State(
            "climate.z1_boiler",
            HVACMode.HEAT,
            {"current_temperature": 68.0, "temperature": 68.0, "target_temp_step": 0.5},
        ),
    }
    hass.states.get = lambda eid: states_map.get(eid)

    space_conf = {
        CONF_ID: "first_floor",
        CONF_NAME: "First Floor",
        CONF_TEMP_SENSOR: "sensor.lr_temp",
        CONF_TEMP_SENSORS: [
            {
                CONF_ENTITY_ID: "sensor.lr_temp",
                CONF_ROOM_ID: "living_room",
                CONF_SENSOR_KIND: TempSensorKind.AMBIENT.value,
                CONF_BASE_WEIGHT: 1.0,
            },
            {
                CONF_ENTITY_ID: "sensor.kt_temp",
                CONF_ROOM_ID: "kitchen",
                CONF_SENSOR_KIND: TempSensorKind.AMBIENT.value,
                CONF_BASE_WEIGHT: 1.0,
            },
            {
                CONF_ENTITY_ID: "sensor.mb_temp",
                CONF_ROOM_ID: "master_bedroom",
                CONF_SENSOR_KIND: TempSensorKind.AMBIENT.value,
                CONF_BASE_WEIGHT: 1.5,
                CONF_STANDBY: True,
            },
        ],
        CONF_OCCUPANCY_SENSORS: [
            {CONF_ENTITY_ID: "binary_sensor.lr_occ", CONF_ROOM_ID: "living_room"},
            {CONF_ENTITY_ID: "binary_sensor.kt_occ", CONF_ROOM_ID: "kitchen"},
        ],
        CONF_EMITTERS: [
            {
                CONF_PRODUCER: "boiler",
                CONF_TYPE: "hydronic",
                CONF_ENTITY_ID: "climate.z1_boiler",
            }
        ],
    }
    conf = {
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor",
        CONF_MAX_OVERRIDE_SPACE_DRIFT_F: DEFAULT_MAX_OVERRIDE_SPACE_DRIFT_F,
        "tariffs": {"electric_cost_per_kwh": 0.25, "gas_cost_per_therm": 1.5},
        CONF_PRODUCERS: {
            "boiler": {"name": "Boiler", "type": "boiler", "fuel_type": "natural_gas"}
        },
        CONF_SPACES: [space_conf],
    }
    manager = HvacFusionManager(hass, conf)
    manager.topology = manager._build_topology()
    manager.coordinator = DualFuelCoordinator(
        manager.topology, manager._build_coordinator_config()
    )
    entity = HvacFusionSpaceClimate(manager, space_conf)
    entity.hass = hass
    entity.entity_id = "climate.first_floor_space"
    entity.async_write_ha_state = MagicMock()
    manager.register_space_entity("first_floor", entity)
    hass.data[DOMAIN] = {"manager": manager}
    async_register_services(hass)
    return hass, manager, entity


# ---------------------------------------------------------------------------
# Scenario 8: override_id Lifecycle, Collision, replace=True, Anonymous & Clear
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_scenario_8_override_id_isolation_collision_replace_and_safe_clear() -> (
    None
):
    """Caller-supplied override_id enforces collision protection, isolated clear & safe no-op."""
    hass, _manager, entity = _build_multiroom_manager(T0)
    set_handler = hass._registered_services[f"{DOMAIN}.set_room_override"]
    clear_handler = hass._registered_services[f"{DOMAIN}.clear_room_override"]

    with patch("homeassistant.util.dt.utcnow", return_value=T0):
        # 1. Establish `cookie_day` & `reading`
        await set_handler(
            ServiceCall(
                hass,
                DOMAIN,
                "set_room_override",
                {
                    CONF_ENTITY_ID: "climate.first_floor_space",
                    "rooms": ["kitchen"],
                    "weight": 0.0,
                    "duration_minutes": 300,
                    "override_id": "cookie_day",
                    "reason": "Cookie day oven on",
                },
            )
        )
        await set_handler(
            ServiceCall(
                hass,
                DOMAIN,
                "set_room_override",
                {
                    CONF_ENTITY_ID: "climate.first_floor_space",
                    "rooms": ["living_room"],
                    "occupancy": "occupied",
                    "duration_minutes": 120,
                    "override_id": "reading",
                    "reason": "Reading in living room",
                },
            )
        )
        # 2. Duplicate override_id with replace=False (default) MUST fail!
        with pytest.raises(ServiceValidationError, match="cookie_day"):
            await set_handler(
                ServiceCall(
                    hass,
                    DOMAIN,
                    "set_room_override",
                    {
                        CONF_ENTITY_ID: "climate.first_floor_space",
                        "rooms": ["kitchen"],
                        "weight": 0.5,
                        "duration_minutes": 60,
                        "override_id": "cookie_day",
                    },
                )
            )
        # Original cookie_day weight=0.0 untouched
        by_id = {
            o["override_id"]: o for o in entity.extra_state_attributes["room_overrides"]
        }
        assert by_id["cookie_day"]["weight"] == 0.0

        # 3. Duplicate override_id with replace=True updates in place without touching `reading`
        await set_handler(
            ServiceCall(
                hass,
                DOMAIN,
                "set_room_override",
                {
                    CONF_ENTITY_ID: "climate.first_floor_space",
                    "rooms": ["kitchen"],
                    "weight": 0.0,
                    "duration_minutes": 180,
                    "override_id": "cookie_day",
                    "replace": True,
                },
            )
        )
        by_id = {
            o["override_id"]: o for o in entity.extra_state_attributes["room_overrides"]
        }
        assert by_id["cookie_day"]["remaining_minutes"] == 180
        assert "reading" in by_id

        # 4. Anonymous (omitted override_id) override creates TTL-only entry with override_id=None
        await set_handler(
            ServiceCall(
                hass,
                DOMAIN,
                "set_room_override",
                {
                    CONF_ENTITY_ID: "climate.first_floor_space",
                    "rooms": ["coldest"],
                    "weight": 2.0,
                    "duration_minutes": 45,
                },
            )
        )
        assert len(entity.extra_state_attributes["room_overrides"]) == 3
        assert any(
            o["override_id"] is None and o["rooms"] == ["coldest"]
            for o in entity.extra_state_attributes["room_overrides"]
        )

        # 5. clear_room_override with no override_id and clear_all=False is a SAFE NO-OP
        await clear_handler(
            ServiceCall(
                hass,
                DOMAIN,
                "clear_room_override",
                {CONF_ENTITY_ID: "climate.first_floor_space"},
            )
        )
        assert len(entity.extra_state_attributes["room_overrides"]) == 3

        # 6. clear_room_override(override_id="reading") clears ONLY `reading`
        await clear_handler(
            ServiceCall(
                hass,
                DOMAIN,
                "clear_room_override",
                {CONF_ENTITY_ID: "climate.first_floor_space", "override_id": "reading"},
            )
        )
        remaining_ids = [
            o["override_id"] for o in entity.extra_state_attributes["room_overrides"]
        ]
        assert remaining_ids == ["cookie_day", None]

        # 7. clear_room_override(clear_all=True) wipes everything including anonymous
        await clear_handler(
            ServiceCall(
                hass,
                DOMAIN,
                "clear_room_override",
                {CONF_ENTITY_ID: "climate.first_floor_space", "clear_all": True},
            )
        )
        assert entity.extra_state_attributes["room_overrides"] == []

        # 8. Per-space override cap rejects runaway anonymous flood
        for _ in range(MAX_ROOM_OVERRIDES_PER_SPACE):
            await set_handler(
                ServiceCall(
                    hass,
                    DOMAIN,
                    "set_room_override",
                    {
                        CONF_ENTITY_ID: "climate.first_floor_space",
                        "rooms": ["coldest"],
                        "weight": 2.0,
                        "duration_minutes": 30,
                    },
                )
            )
        with pytest.raises(ServiceValidationError, match="maximum"):
            await set_handler(
                ServiceCall(
                    hass,
                    DOMAIN,
                    "set_room_override",
                    {
                        CONF_ENTITY_ID: "climate.first_floor_space",
                        "rooms": ["coldest"],
                        "weight": 2.0,
                        "duration_minutes": 30,
                    },
                )
            )


# ---------------------------------------------------------------------------
# Scenario 9: Strict ServiceValidationError Input Validation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_payload",
    [
        # Cyclic occupancy override on occupied/unoccupied selectors
        {"rooms": ["occupied"], "occupancy": "unoccupied", "duration_minutes": 60},
        {"rooms": ["unoccupied"], "occupancy": "occupied", "duration_minutes": 60},
        {"rooms": ["occupied"], "occupancy": "neutral", "duration_minutes": 60},
        # Unknown explicit room_id
        {
            "rooms": ["nonexistent_attic"],
            "occupancy": "occupied",
            "duration_minutes": 60,
        },
        # No-op on non-standby room (neither occupancy nor weight)
        {"rooms": ["living_room"], "duration_minutes": 60},
        # Missing BOTH duration_minutes and expires_at (explicit TTL required for everyone!)
        {"rooms": ["living_room"], "occupancy": "occupied"},
        # Boolean duration_minutes or weight rejected
        {"rooms": ["living_room"], "occupancy": "occupied", "duration_minutes": True},
        {"rooms": ["kitchen"], "weight": True, "duration_minutes": 60},
        # expires_at > 24h rejected
        {
            "rooms": ["living_room"],
            "occupancy": "occupied",
            "expires_at": (T0 + timedelta(hours=25)).isoformat(),
        },
        # Mutually exclusive duration_minutes AND expires_at
        {
            "rooms": ["living_room"],
            "occupancy": "occupied",
            "duration_minutes": 60,
            "expires_at": (T0 + timedelta(hours=1)).isoformat(),
        },
        # Past expires_at
        {
            "rooms": ["living_room"],
            "occupancy": "occupied",
            "expires_at": (T0 - timedelta(minutes=5)).isoformat(),
        },
        # Out-of-bounds duration_minutes
        {"rooms": ["living_room"], "occupancy": "occupied", "duration_minutes": 0},
        {"rooms": ["living_room"], "occupancy": "occupied", "duration_minutes": 1500},
        # Out-of-bounds weight
        {"rooms": ["kitchen"], "weight": -0.5, "duration_minutes": 60},
        {"rooms": ["kitchen"], "weight": 6.0, "duration_minutes": 60},
    ],
)
async def test_scenario_9_strict_service_validation_rejections(
    bad_payload: dict[str, object],
) -> None:
    """Invalid room override calls raise ServiceValidationError with zero state mutation."""
    hass, _manager, entity = _build_multiroom_manager(T0)
    set_handler = hass._registered_services[f"{DOMAIN}.set_room_override"]

    with (
        patch("homeassistant.util.dt.utcnow", return_value=T0),
        pytest.raises(ServiceValidationError),
    ):
        await set_handler(
            ServiceCall(
                hass,
                DOMAIN,
                "set_room_override",
                {CONF_ENTITY_ID: "climate.first_floor_space", **bad_payload},
            )
        )
    assert entity.extra_state_attributes["room_overrides"] == []


# ---------------------------------------------------------------------------
# Scenario 10: HA Reboot Persistence, Expiry, Polling Invariant, Actuation & MCP
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_scenario_10_ha_reboot_persistence_actuation_and_calibration() -> None:
    """Overrides survive HA reboot alongside boost/rapid_recovery, drive closed-loop actuation & MCP."""
    hass, manager, entity = _build_multiroom_manager(T0)
    assert entity.should_poll is False

    # Establish boost + rapid_recovery + 3 overrides (1 short that expires before reboot, 1 named, 1 anon)
    with patch("homeassistant.util.dt.utcnow", return_value=T0):
        await entity.async_comfort_boost(
            feeling="too_cold", delta_f=1.0, duration_minutes=120
        )
        await entity.async_set_rapid_recovery(
            enabled=True, duration_minutes=90, trigger_evaluate=False
        )
        await entity.async_set_room_override(
            rooms=["living_room"],
            occupancy=RoomOccupancyOverride.OCCUPIED,
            duration_minutes=120,
            override_id="reading",
            reason="Windy living room",
            trigger_evaluate=False,
        )
        await entity.async_set_room_override(
            rooms=["kitchen"],
            weight=0.0,
            duration_minutes=20,  # Will expire before T0 + 30m reboot!
            override_id="short_bake",
            trigger_evaluate=False,
        )
        await entity.async_set_room_override(
            rooms=["master_bedroom"],
            duration_minutes=180,  # Anonymous standby activation
            trigger_evaluate=False,
        )

        # Verify closed-loop temperature synthesis reflects overrides immediately
        synth = manager.synthesize_space_temp(manager.conf[CONF_SPACES][0], now_utc=T0)
        assert synth.rooms["kitchen"].comfort_weight_share == 0.0
        assert synth.rooms["master_bedroom"].standby_activated is True
        assert synth.comfort_temp < 64.0
        # Physical temp anchored to living_room (64) + kitchen (70) = 67.0
        assert synth.physical_temp == pytest.approx(67.0, abs=0.05)

        # Verify closed-loop actuation shifts physical boiler thermostat upward to warm cold Living Room
        hass.services.async_call.reset_mock()
        await manager.async_evaluate()
        set_temp_calls = [
            call.args[2]
            for call in hass.services.async_call.call_args_list
            if call.args[:2] == ("climate", "set_temperature")
        ]
        assert set_temp_calls, "Expected closed-loop climate.set_temperature dispatch"
        # Emitter reads 68°F while comfort_temp < 64°F -> compensated setpoint pushed above target (69°F)
        assert set_temp_calls[-1]["temperature"] > 70.0

        saved_extra = entity.extra_restore_state_data
        assert isinstance(saved_extra, ComfortBoostExtraStoredData)
        saved_dict = saved_extra.as_dict()

    # Simulate HA Reboot 30 minutes later!
    t_reboot = T0 + timedelta(minutes=30)
    restarted = HvacFusionSpaceClimate(manager, manager.conf[CONF_SPACES][0])
    restarted.hass = hass
    restarted.entity_id = "climate.first_floor_space"
    restarted.async_write_ha_state = MagicMock()
    restarted.async_get_last_state = AsyncMock(
        return_value=State(
            "climate.first_floor_space",
            HVACMode.HEAT,
            {"temperature": 68.0, "preset_mode": "Manual"},
        )
    )
    restarted.async_get_last_extra_data = AsyncMock(
        return_value=ComfortBoostExtraStoredData.from_dict(saved_dict)
    )

    with patch("homeassistant.util.dt.utcnow", return_value=t_reboot):
        await restarted.async_added_to_hass()

        assert restarted.should_poll is False
        assert restarted.boost_active is True
        assert restarted.rapid_recovery_active is True

        restored_overrides = restarted.extra_state_attributes["room_overrides"]
        # `short_bake` (20m) expired cleanly during reboot; `reading` (90m left) and anon (150m left) survived!
        assert len(restored_overrides) == 2
        ids = [o["override_id"] for o in restored_overrides]
        assert ids == ["reading", None]
        assert restored_overrides[0]["remaining_minutes"] == 90
        assert restored_overrides[0]["reason"] == "Windy living room"
        assert restored_overrides[1]["remaining_minutes"] == 150
        assert restored_overrides[1]["rooms"] == ["master_bedroom"]

        # Collision protection STILL enforced after HA reboot!
        with pytest.raises(ServiceValidationError, match="reading"):
            await restarted.async_set_room_override(
                rooms=["living_room"],
                occupancy=RoomOccupancyOverride.NEUTRAL,
                duration_minutes=60,
                override_id="reading",
                replace=False,
                trigger_evaluate=False,
            )

    # Legacy pre-room_overrides ExtraStoredData restores cleanly with zero errors
    legacy_restored = ComfortBoostExtraStoredData.from_dict(
        {
            "start_time": None,
            "end_time": None,
            "delta_f": 0.0,
            "duration_minutes": 120,
            "decay": True,
        }
    )
    assert legacy_restored.room_overrides == ()

    # MCP calibration accepts standby: true and rejects all-standby space
    mock_entry = SimpleNamespace(
        entry_id="entry_1",
        data={},
        options=manager.conf,
    )
    hass.config_entries = MagicMock()
    hass.config_entries.async_get_entry.return_value = mock_entry
    hass.config_entries.async_entries.return_value = [mock_entry]
    hass.config_entries.async_update_entry = MagicMock()

    err_res = await async_update_calibration(
        hass,
        mock_entry,
        manager,
        {
            "spaces": {
                "first_floor": {
                    "temp_sensors": [
                        {
                            "entity_id": "sensor.lr_temp",
                            "room_id": "living_room",
                            "standby": True,
                        },
                        {
                            "entity_id": "sensor.kt_temp",
                            "room_id": "kitchen",
                            "standby": True,
                        },
                    ]
                }
            }
        },
        note="invalid all standby",
    )
    assert "error" in err_res
    assert "standby" in err_res["error"].lower()

    ok_res = await async_update_calibration(
        hass,
        mock_entry,
        manager,
        {
            "spaces": {
                "first_floor": {
                    "temp_sensors": [
                        {
                            "entity_id": "sensor.lr_temp",
                            "room_id": "living_room",
                        },
                        {
                            "entity_id": "sensor.mb_temp",
                            "room_id": "master_bedroom",
                            "base_weight": 1.5,
                            "standby": True,
                        },
                    ]
                }
            }
        },
        note="add standby master bedroom",
    )
    assert "error" not in ok_res
    assert ok_res["updated"] is True


# ---------------------------------------------------------------------------
# Scenario 11: Normal Occupancy Sensors Toggling ON <-> OFF Across Override Modes
# ---------------------------------------------------------------------------


def test_scenario_11_normal_occupancy_sensor_toggles_with_overrides() -> None:
    """Normal occupancy sensors toggling ON/OFF have zero effect where overridden/dormant and blend naturally elsewhere."""
    temps = [
        _fresh_reading("sensor.lr_temp", "living_room", 64.0),
        _fresh_reading("sensor.kt_temp", "kitchen", 70.0),
        _fresh_reading("sensor.mb_temp", "master_bedroom", 62.0),
    ]
    standby_map = {"master_bedroom": True}

    def _run(
        *,
        lr_on: bool,
        kt_on: bool,
        mb_on: bool,
        overrides: tuple[RoomSensingOverride, ...],
    ):
        occs = [
            _occ_reading("binary_sensor.lr_occ", "living_room", lr_on, mins_ago=40),
            _occ_reading("binary_sensor.kt_occ", "kitchen", kt_on, mins_ago=40),
            _occ_reading("binary_sensor.mb_occ", "master_bedroom", mb_on, mins_ago=40),
        ]
        return synthesize_space_temperature(
            temps,
            occupancy_readings=occs,
            room_standby=standby_map,
            room_overrides=overrides,
            now_utc=T0,
        )

    # 1. Living Room overridden to `occupied`:
    #    - LR's own sensor going OFF <-> ON has ZERO effect
    #    - Dormant standby MB's sensor going OFF <-> ON has ZERO effect
    #    - Non-overridden Kitchen going OFF -> ON adds cleanly into the mix (~50/50), and ON -> OFF drops back!
    lr_occ = (
        RoomSensingOverride(
            override_id="reading",
            rooms=("living_room",),
            occupancy=RoomOccupancyOverride.OCCUPIED,
            expires_at_utc=T0 + timedelta(hours=2),
            created_at_utc=T0,
        ),
    )
    a_off = _run(lr_on=False, kt_on=False, mb_on=False, overrides=lr_occ)
    a_lr_on = _run(lr_on=True, kt_on=False, mb_on=True, overrides=lr_occ)
    # Neither LR's own sensor nor dormant MB's sensor shifts comfort_temp at all!
    assert a_off.comfort_temp == a_lr_on.comfort_temp
    assert a_off.rooms["living_room"].comfort_weight_share == pytest.approx(
        3.0 / 3.15, abs=0.01
    )
    # Kitchen sensor turns ON -> joins mix 50/50 with overridden Living Room: (64 + 70)/2 = 67.0°F
    a_kt_on = _run(lr_on=False, kt_on=True, mb_on=False, overrides=lr_occ)
    assert a_kt_on.rooms["kitchen"].comfort_weight_share == pytest.approx(0.5, abs=0.01)
    assert a_kt_on.comfort_temp == pytest.approx(67.0, abs=0.05)
    # Kitchen sensor turns back OFF -> drops back out of mix to a_off exactly
    a_kt_back_off = _run(lr_on=False, kt_on=False, mb_on=False, overrides=lr_occ)
    assert a_kt_back_off.comfort_temp == a_off.comfort_temp

    # 2. Kitchen muted via weight=0.0 (Cookie Day): Kitchen sensor ON <-> OFF has ZERO effect
    lr_plus_mute_kt = (
        *lr_occ,
        RoomSensingOverride(
            override_id="cookie_day",
            rooms=("kitchen",),
            weight=0.0,
            expires_at_utc=T0 + timedelta(hours=4),
            created_at_utc=T0 + timedelta(seconds=1),
        ),
    )
    b_kt_off = _run(lr_on=False, kt_on=False, mb_on=False, overrides=lr_plus_mute_kt)
    b_kt_on = _run(lr_on=False, kt_on=True, mb_on=False, overrides=lr_plus_mute_kt)
    assert (
        b_kt_off.comfort_temp == b_kt_on.comfort_temp == pytest.approx(64.0, abs=0.02)
    )
    assert b_kt_on.rooms["kitchen"].comfort_weight_share == 0.0

    # 3. `all` -> `neutral`: toggling ANY normal room's occupancy sensor ON <-> OFF has ZERO effect
    all_neutral = (
        RoomSensingOverride(
            rooms=(RoomSelector.ALL.value,),
            occupancy=RoomOccupancyOverride.NEUTRAL,
            expires_at_utc=T0 + timedelta(hours=2),
            created_at_utc=T0,
        ),
    )
    c_both_off = _run(lr_on=False, kt_on=False, mb_on=False, overrides=all_neutral)
    c_kt_on = _run(lr_on=False, kt_on=True, mb_on=True, overrides=all_neutral)
    c_lr_on = _run(lr_on=True, kt_on=False, mb_on=False, overrides=all_neutral)
    assert (
        c_both_off.comfort_temp
        == c_kt_on.comfort_temp
        == c_lr_on.comfort_temp
        == pytest.approx(67.0, abs=0.02)
    )

    # 4. Activated standby room (occupancy=None -> follows live sensor): MB going OFF -> ON adds strongly to mix!
    wake_mb = (
        RoomSensingOverride(
            rooms=("master_bedroom",),
            expires_at_utc=T0 + timedelta(hours=2),
            created_at_utc=T0,
        ),
    )
    d_mb_off = _run(lr_on=True, kt_on=False, mb_on=False, overrides=wake_mb)
    d_mb_on = _run(lr_on=True, kt_on=False, mb_on=True, overrides=wake_mb)
    assert d_mb_off.rooms["master_bedroom"].comfort_weight_share < 0.10
    assert d_mb_on.rooms["master_bedroom"].comfort_weight_share > 0.45
    assert d_mb_on.comfort_temp < d_mb_off.comfort_temp

    # 5. Floating `unoccupied` -> weight=0.0: Kitchen dynamically rejoins mix on ON and mutes on OFF
    mute_unocc = (
        RoomSensingOverride(
            rooms=(RoomSelector.UNOCCUPIED.value,),
            weight=0.0,
            expires_at_utc=T0 + timedelta(hours=2),
            created_at_utc=T0,
        ),
    )
    e_kt_off = _run(lr_on=True, kt_on=False, mb_on=False, overrides=mute_unocc)
    e_kt_on = _run(lr_on=True, kt_on=True, mb_on=False, overrides=mute_unocc)
    assert e_kt_off.rooms["kitchen"].comfort_weight_share == 0.0
    assert e_kt_off.comfort_temp == pytest.approx(64.0, abs=0.02)
    assert e_kt_on.rooms["kitchen"].comfort_weight_share == pytest.approx(0.5, abs=0.01)
    assert e_kt_on.comfort_temp == pytest.approx(67.0, abs=0.05)

    # 6. Space isolation: overriding first_floor has ZERO effect on a separate space (`loft`)
    loft_temps = [
        _fresh_reading("sensor.loft_main", "loft_main", 66.0),
        _fresh_reading("sensor.loft_nook", "loft_nook", 70.0),
    ]
    loft_nook_off = synthesize_space_temperature(
        loft_temps,
        occupancy_readings=[
            _occ_reading("binary_sensor.loft_main_occ", "loft_main", True, mins_ago=20),
            _occ_reading(
                "binary_sensor.loft_nook_occ", "loft_nook", False, mins_ago=40
            ),
        ],
        now_utc=T0,
    )
    loft_nook_on = synthesize_space_temperature(
        loft_temps,
        occupancy_readings=[
            _occ_reading("binary_sensor.loft_main_occ", "loft_main", True, mins_ago=20),
            _occ_reading("binary_sensor.loft_nook_occ", "loft_nook", True, mins_ago=20),
        ],
        now_utc=T0,
    )
    assert loft_nook_off.comfort_temp == pytest.approx(66.19, abs=0.05)
    assert loft_nook_on.comfort_temp == pytest.approx(68.0, abs=0.05)


# ---------------------------------------------------------------------------
# Regression Scenarios for Adversarial Review Findings (Fusion #1–#10)
# ---------------------------------------------------------------------------


def test_regression_heat_cool_opposite_season_tight_deadband_and_advisor_note() -> None:
    """Finding #1 & #7: Opposite-season HEAT_COOL never false-clamps; tight deadband logs Advisor note & blends error bars."""
    # 1A. Winter HEAT_COOL (68–74°F): LR=64, Kitchen=70 (phys=67). Override Kitchen occupied -> comfort=68.5.
    # MUST NOT trigger cooling clamp down to 67.0°F!
    winter = synthesize_space_temperature(
        [
            _fresh_reading("sensor.lr", "living_room", 64.0),
            _fresh_reading("sensor.kt", "kitchen", 70.0),
        ],
        occupancy_readings=[
            _occ_reading("binary_sensor.lr_occ", "living_room", False, mins_ago=40),
            _occ_reading("binary_sensor.kt_occ", "kitchen", False, mins_ago=40),
        ],
        room_overrides=(
            RoomSensingOverride(
                rooms=("kitchen",),
                occupancy=RoomOccupancyOverride.OCCUPIED,
                expires_at_utc=T0 + timedelta(hours=2),
                created_at_utc=T0,
            ),
        ),
        heat_to=68.0,
        cool_to=74.0,
        max_override_space_drift_f=3.0,
        now_utc=T0,
    )
    assert winter.deadband_clip_note is None
    assert winter.comfort_temp > 69.0

    # 1B. Summer HEAT_COOL (68–74°F): Room A=77, Room B=72 (phys=74.5). Override Room B occupied -> comfort=72.2.
    # MUST NOT trigger heating clamp up to 74.5°F!
    summer = synthesize_space_temperature(
        [
            _fresh_reading("sensor.a", "room_a", 77.0),
            _fresh_reading("sensor.b", "room_b", 72.0),
        ],
        occupancy_readings=[
            _occ_reading("binary_sensor.a_occ", "room_a", False, mins_ago=40),
            _occ_reading("binary_sensor.b_occ", "room_b", False, mins_ago=40),
        ],
        room_overrides=(
            RoomSensingOverride(
                rooms=("room_b",),
                occupancy=RoomOccupancyOverride.OCCUPIED,
                expires_at_utc=T0 + timedelta(hours=2),
                created_at_utc=T0,
            ),
        ),
        heat_to=68.0,
        cool_to=74.0,
        max_override_space_drift_f=3.0,
        now_utc=T0,
    )
    assert summer.deadband_clip_note is None
    assert summer.comfort_temp < 73.0

    # 1C. Tight deadband (68–69°F) or tiny cap (0.25°F): NEVER clamps when physical_temp < heat_to!
    # Also surfaces an Advisor diagnostic complaint when deadband clips max_override_space_drift_f!
    below_sp = synthesize_space_temperature(
        [
            _fresh_reading("sensor.lr", "living_room", 67.8),
            _fresh_reading("sensor.mb", "master_bedroom", 62.0),
        ],
        room_standby={"master_bedroom": True},
        room_overrides=(
            RoomSensingOverride(
                rooms=("master_bedroom",),
                weight=3.0,
                expires_at_utc=T0 + timedelta(hours=2),
                created_at_utc=T0,
            ),
        ),
        heat_to=68.0,
        cool_to=69.0,
        max_override_space_drift_f=3.0,
        now_utc=T0,
    )
    assert below_sp.comfort_temp < 64.0
    diag = below_sp.to_diagnostics_dict()
    assert diag.get("deadband_clip_note") is not None
    assert "deadband" in diag["deadband_clip_note"].lower()

    # 1D. Finding #7: At alpha=1.0 full clamp to healthy physical_temp, error bars & weights blend cleanly
    # (stale degraded standby room pulling comfort_temp < heat_to no longer poisons is_degraded!)
    clamped_deg = synthesize_space_temperature(
        [
            _fresh_reading("sensor.lr", "living_room", 71.5),
            _fresh_reading(
                "sensor.mb_stale",
                "master_bedroom",
                50.0,
                reported_mins_ago=240,  # 3.25h past stale -> sigma ~3.3°F (>2.5 degraded)
            ),
        ],
        room_standby={"master_bedroom": True},
        room_overrides=(
            RoomSensingOverride(
                rooms=("master_bedroom",),
                weight=5.0,
                expires_at_utc=T0 + timedelta(hours=2),
                created_at_utc=T0,
            ),
        ),
        heat_to=68.0,
        cool_to=76.0,
        max_override_space_drift_f=3.0,
        now_utc=T0,
    )
    assert clamped_deg.rooms["master_bedroom"].degraded is True
    assert clamped_deg.comfort_temp == pytest.approx(71.5, abs=0.05)
    assert clamped_deg.is_degraded is False
    assert clamped_deg.rooms["living_room"].comfort_weight_share == pytest.approx(
        1.0, abs=0.01
    )
    assert clamped_deg.deadband_clip_note is None


def test_regression_coldest_skips_muted_rooms_and_zero_weight_standby() -> None:
    """Finding #5: Floating `coldest` ignores explicitly muted (weight=0) rooms; weight=0 standby stays dormant."""
    temps = [
        _fresh_reading("sensor.mud", "mudroom", 60.0),  # explicitly muted!
        _fresh_reading("sensor.lr", "living_room", 64.0),  # coldest unmuted!
        _fresh_reading("sensor.kt", "kitchen", 70.0),
        _fresh_reading("sensor.mb", "master_bedroom", 59.0),  # standby muted!
    ]
    res = synthesize_space_temperature(
        temps,
        room_standby={"master_bedroom": True},
        room_overrides=(
            RoomSensingOverride(
                override_id="mute_mud",
                rooms=("mudroom",),
                weight=0.0,
                expires_at_utc=T0 + timedelta(hours=2),
                created_at_utc=T0,
            ),
            RoomSensingOverride(
                override_id="mute_mb",
                rooms=("master_bedroom",),
                weight=0.0,
                expires_at_utc=T0 + timedelta(hours=2),
                created_at_utc=T0,
            ),
            RoomSensingOverride(
                override_id="boost_coldest",
                rooms=(RoomSelector.COLDEST.value,),
                weight=3.0,
                expires_at_utc=T0 + timedelta(hours=2),
                created_at_utc=T0 + timedelta(seconds=1),
            ),
        ),
        now_utc=T0,
    )
    assert res.rooms["master_bedroom"].standby_activated is False
    assert res.coldest_room_id == "living_room"
    assert res.rooms["living_room"].weight_override == 3.0
    assert res.rooms["mudroom"].weight_override == 0.0
    assert res.rooms["mudroom"].comfort_weight_share == 0.0


@pytest.mark.asyncio
async def test_regression_naive_local_expires_at_atomicity_expiry_cache_and_isolation() -> (
    None
):
    """Findings #2, #3, #4, #6, #9, #10: Local expires_at, atomic multi-target, cache invalidation, calibration & isolation."""
    from zoneinfo import ZoneInfo

    hass, manager, ff_entity = _build_multiroom_manager(T0)
    # Add a second space (`loft`) to the same manager for multi-target atomicity & true isolation!
    loft_conf = {
        CONF_ID: "loft",
        CONF_NAME: "Loft",
        CONF_TEMP_SENSOR: "sensor.loft_temp",
        CONF_TEMP_SENSORS: [
            {CONF_ENTITY_ID: "sensor.loft_temp", CONF_ROOM_ID: "loft_main"}
        ],
    }
    manager.conf[CONF_SPACES].append(loft_conf)
    old_get = hass.states.get
    loft_state = State("sensor.loft_temp", "67.0")
    hass.states.get = lambda eid: (
        loft_state if eid == "sensor.loft_temp" else old_get(eid)
    )
    loft_entity = HvacFusionSpaceClimate(manager, loft_conf)
    loft_entity.hass = hass
    loft_entity.entity_id = "climate.loft_space"
    loft_entity.async_write_ha_state = MagicMock()
    manager.register_space_entity("loft", loft_entity)

    set_handler = hass._registered_services[f"{DOMAIN}.set_room_override"]

    # Finding #2: Naive local datetime from HA `datetime:` selector (America/New_York = UTC-5)
    # T0 = 20:00 UTC = 15:00 local -> "2026-12-28 17:00:00" local = 22:00 UTC (120 min ahead!)
    ny_tz = ZoneInfo("America/New_York")
    with (
        patch("homeassistant.util.dt.utcnow", return_value=T0),
        patch("homeassistant.util.dt.get_default_time_zone", return_value=ny_tz),
    ):
        await set_handler(
            ServiceCall(
                hass,
                DOMAIN,
                "set_room_override",
                {
                    CONF_ENTITY_ID: "climate.first_floor_space",
                    "rooms": ["living_room"],
                    "occupancy": "occupied",
                    "expires_at": "2026-12-28 17:00:00",
                    "override_id": "local_dt",
                },
            )
        )
        ovs = ff_entity.extra_state_attributes["room_overrides"]
        assert len(ovs) == 1
        assert ovs[0]["remaining_minutes"] == 120

        # True multi-space isolation on HvacFusionManager: loft is completely unaffected!
        assert loft_entity.extra_state_attributes["room_overrides"] == []
        assert loft_entity.native_current_temperature == pytest.approx(67.0, abs=0.05)

        # Finding #3A: Unmatched explicit entity_id raises ServiceValidationError (no silent no-op)
        with pytest.raises(ServiceValidationError, match="No matching"):
            await set_handler(
                ServiceCall(
                    hass,
                    DOMAIN,
                    "set_room_override",
                    {
                        CONF_ENTITY_ID: "climate.does_not_exist",
                        "rooms": ["all"],
                        "occupancy": "neutral",
                        "duration_minutes": 60,
                    },
                )
            )

        # Finding #3B: Multi-target failure is ATOMIC (first_floor not mutated if loft fails!)
        with pytest.raises(ServiceValidationError):
            await set_handler(
                ServiceCall(
                    hass,
                    DOMAIN,
                    "set_room_override",
                    {
                        CONF_ENTITY_ID: [
                            "climate.first_floor_space",
                            "climate.loft_space",
                        ],
                        "rooms": [
                            "living_room"
                        ],  # valid on first_floor, unknown on loft!
                        "weight": 2.0,
                        "duration_minutes": 60,
                        "override_id": "atomic_test",
                    },
                )
            )
        assert not any(
            o["override_id"] == "atomic_test"
            for o in ff_entity.extra_state_attributes["room_overrides"]
        )

        # Finding #9: replace=True wins same-timestamp tie-breaker
        await ff_entity.async_set_room_override(
            rooms=["all"],
            weight=2.0,
            duration_minutes=60,
            override_id="tie_a",
            trigger_evaluate=False,
        )
        await ff_entity.async_set_room_override(
            rooms=["all"],
            weight=3.0,
            duration_minutes=60,
            override_id="tie_b",
            trigger_evaluate=False,
        )
        await ff_entity.async_set_room_override(
            rooms=["all"],
            weight=4.0,
            duration_minutes=60,
            override_id="tie_a",
            replace=True,
            trigger_evaluate=False,
        )
        synth_tie = manager.synthesize_space_temp(
            manager.conf[CONF_SPACES][0], now_utc=T0
        )
        assert synth_tie.rooms["kitchen"].weight_override == 4.0

    # Finding #4: Natural expiry between async_evaluate() cycles invalidates cached synthesis!
    # Populate cache at T0 while `local_dt` (120m) is active, then read at T0 + 130m WITHOUT async_evaluate()
    with patch("homeassistant.util.dt.utcnow", return_value=T0):
        await ff_entity.async_clear_room_override(
            clear_all=True, trigger_evaluate=False
        )
        await ff_entity.async_set_room_override(
            rooms=["kitchen"],
            weight=0.0,
            duration_minutes=30,
            override_id="short_mute",
            trigger_evaluate=False,
        )
        manager._space_temp_syntheses["first_floor"] = manager.synthesize_space_temp(
            manager.conf[CONF_SPACES][0], now_utc=T0
        )
        assert ff_entity.native_current_temperature == pytest.approx(64.0, abs=0.05)

    t_expired = T0 + timedelta(minutes=45)
    with patch("homeassistant.util.dt.utcnow", return_value=t_expired):
        # Without calling async_evaluate(), natural expiry MUST invalidate stale cache!
        attrs_after = ff_entity.extra_state_attributes
        assert attrs_after["room_overrides"] == []
        assert ff_entity.native_current_temperature > 68.0

    # Finding #6: update_calibration changing ONLY primary temp_sensor to a standby sensor is rejected
    only_standby_conf = {
        **manager.conf,
        CONF_SPACES: [
            {
                CONF_ID: "first_floor",
                CONF_NAME: "First Floor",
                CONF_TEMP_SENSOR: "sensor.lr_temp",
                CONF_TEMP_SENSORS: [
                    {
                        CONF_ENTITY_ID: "sensor.mb_temp",
                        CONF_ROOM_ID: "master_bedroom",
                        CONF_STANDBY: True,
                    }
                ],
            }
        ],
    }
    mock_entry = SimpleNamespace(entry_id="entry_1", data={}, options=only_standby_conf)
    hass.config_entries = MagicMock()
    hass.config_entries.async_get_entry.return_value = mock_entry
    hass.config_entries.async_entries.return_value = [mock_entry]
    hass.config_entries.async_update_entry = MagicMock()
    err_primary_only = await async_update_calibration(
        hass,
        mock_entry,
        manager,
        {"spaces": {"first_floor": {"temp_sensor": "sensor.mb_temp"}}},
        note="attempt primary swap to standby",
    )
    assert "error" in err_primary_only
    assert "standby" in err_primary_only["error"].lower()


def test_zero_occupancy_sensors_space_and_raw_celsius_guard() -> None:
    """Spaces with zero occupancy sensors support overrides cleanly; raw indoor °C (<32°F) is rejected."""
    # 1. Raw Celsius 22.0°C is dropped (< 32.0°F), while 35.0°F (freeze protection!) is preserved
    res_bounds = synthesize_space_temperature(
        [
            _fresh_reading("sensor.bad_c", "room_bad_c", 22.0),
            _fresh_reading("sensor.cold_ok", "room_cold", 35.0),
        ],
        now_utc=T0,
    )
    assert "room_bad_c" not in res_bounds.rooms
    assert res_bounds.rooms["room_cold"].temp_f == pytest.approx(35.0, abs=0.01)

    # 2. Multi-room space with ZERO occupancy sensors at all (occupancy_readings=())
    temps = [
        _fresh_reading("sensor.lr", "living_room", 64.0),
        _fresh_reading("sensor.kt", "kitchen", 70.0),
    ]
    base = synthesize_space_temperature(temps, now_utc=T0)
    assert base.rooms["living_room"].has_occupancy_sensors is False
    assert base.rooms["kitchen"].has_occupancy_sensors is False
    assert base.comfort_temp == pytest.approx(67.0, abs=0.05)

    # Occupancy override on an unmonitored room shifts 50/50 -> 75/25 (3.0x vs 1.0x)
    occ_ov = RoomSensingOverride(
        rooms=("living_room",),
        occupancy=RoomOccupancyOverride.OCCUPIED,
        expires_at_utc=T0 + timedelta(hours=2),
        created_at_utc=T0,
    )
    boosted = synthesize_space_temperature(temps, room_overrides=(occ_ov,), now_utc=T0)
    assert boosted.rooms["living_room"].comfort_weight_share == pytest.approx(
        0.75, abs=0.01
    )
    assert boosted.comfort_temp == pytest.approx(65.5, abs=0.05)

    # Unoccupied override attenuates to 0.15x vs 1.0x (~13% / 87%)
    unocc_ov = RoomSensingOverride(
        rooms=("living_room",),
        occupancy=RoomOccupancyOverride.UNOCCUPIED,
        expires_at_utc=T0 + timedelta(hours=2),
        created_at_utc=T0,
    )
    attenuated = synthesize_space_temperature(
        temps, room_overrides=(unocc_ov,), now_utc=T0
    )
    assert attenuated.rooms["living_room"].comfort_weight_share == pytest.approx(
        0.15 / 1.15, abs=0.01
    )

    # Floating `occupied` / `unoccupied` selectors safely match 0 rooms (clean no-op)
    floating_occ = RoomSensingOverride(
        rooms=("occupied",),
        weight=4.0,
        expires_at_utc=T0 + timedelta(hours=2),
        created_at_utc=T0,
    )
    noop = synthesize_space_temperature(
        temps, room_overrides=(floating_occ,), now_utc=T0
    )
    assert noop.comfort_temp == pytest.approx(67.0, abs=0.05)


@pytest.mark.asyncio
async def test_room_override_history_recorder_and_diagnostics_persistence() -> None:
    """Room-override lifecycle + drift-clamp notices persist across reboots and surface in diagnostics & Recorder."""
    from custom_components.hvac_fusion.const import RoomOverrideEventKind
    from custom_components.hvac_fusion.diagnostics import collect_runtime_diagnostics
    from custom_components.hvac_fusion.history_io import _CLIMATE_ATTRS

    # Recorder history_io preserves room_overrides without cluttering state with drift-clamp attrs
    assert "room_overrides" in _CLIMATE_ATTRS
    assert "override_drift_clamped" not in _CLIMATE_ATTRS
    assert "override_drift_clamp_note" not in _CLIMATE_ATTRS

    hass, manager, ff_entity = _build_multiroom_manager(T0)
    with patch("homeassistant.util.dt.utcnow", return_value=T0):
        # 1. SET -> REPLACED -> CLEARED -> SET + EXPIRED
        await ff_entity.async_set_room_override(
            rooms=["living_room"],
            occupancy="occupied",
            duration_minutes=60,
            override_id="hist_a",
            reason="Windy",
            trigger_evaluate=False,
        )
        await ff_entity.async_set_room_override(
            rooms=["living_room"],
            occupancy="occupied",
            duration_minutes=90,
            override_id="hist_a",
            replace=True,
            reason="Still windy",
            trigger_evaluate=False,
        )
        await ff_entity.async_clear_room_override(
            override_id="hist_a", trigger_evaluate=False
        )
        await ff_entity.async_set_room_override(
            rooms=["master_bedroom"],
            weight=3.0,
            duration_minutes=30,
            override_id="hist_b",
            trigger_evaluate=False,
        )

        # 2. Record a tight-deadband clip note (deduped on repeat!)
        ff_entity.record_deadband_clip_note(
            "Tight HEAT_COOL deadband clipped max_override_space_drift_f.", now_utc=T0
        )
        ff_entity.record_deadband_clip_note(
            "Tight HEAT_COOL deadband clipped max_override_space_drift_f.",
            now_utc=T0 + timedelta(minutes=5),
        )

    # Expire hist_b at T0 + 45m
    t_exp = T0 + timedelta(minutes=45)
    with patch("homeassistant.util.dt.utcnow", return_value=t_exp):
        live_diag = collect_runtime_diagnostics(manager)
        assert "first_floor" not in live_diag["space_room_overrides"]
        hist = live_diag["space_room_override_history"]["first_floor"]
        events = [h["event"] for h in hist]
        assert events == [
            RoomOverrideEventKind.SET.value,
            RoomOverrideEventKind.REPLACED.value,
            RoomOverrideEventKind.CLEARED.value,
            RoomOverrideEventKind.SET.value,
            RoomOverrideEventKind.DEADBAND_CLIPPED.value,
            RoomOverrideEventKind.EXPIRED.value,
        ]
        # Verify extra_state_attributes stays lean (room_overrides only, no drift-clamp attrs)
        attrs = ff_entity.extra_state_attributes
        assert "room_overrides" in attrs
        assert "override_drift_clamped" not in attrs
        assert "override_drift_clamp_note" not in attrs

        # 3. Persists across HA reboot even when NO active overrides remain!
        stored = ff_entity.extra_restore_state_data
        assert stored is not None
        ff_reborn = HvacFusionSpaceClimate(manager, manager.conf[CONF_SPACES][0])
        ff_reborn.hass = hass
        ff_reborn.entity_id = "climate.first_floor_space"
        ff_reborn.async_get_last_state = AsyncMock(
            return_value=State("climate.first_floor_space", "heat_cool", {})
        )
        ff_reborn.async_get_last_extra_data = AsyncMock(return_value=stored)
        await ff_reborn.async_added_to_hass()
        assert len(ff_reborn.get_room_override_history()) == 6
        assert any(
            h["event"] == RoomOverrideEventKind.DEADBAND_CLIPPED.value
            for h in ff_reborn.get_room_override_history()
        )
