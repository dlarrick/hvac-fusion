"""Pure-Python two-stage space temperature synthesis engine (zero HA dependencies).

Synthesizes multiple curated temperature and occupancy sensors inside a Space
into a trusted comfort temperature (with directional uncertainty bounds) and an
occupancy-independent physical temperature for thermal-mass / cost tracking:

  Stage 1 (Within-Room):
    - Applies static calibration offsets (`offset_f`).
    - Computes dynamic error bars (`sigma_f`) and directional uncertainty
      intervals, including outdoor-coupled exterior-wall bias for `off`
      mini-split onboard thermistors with smooth purge/coast transitions.
    - Applies staleness widening and a 3+ healthy-sensor median outlier guard.
    - Fuses within-room sensors via precision weighting (`p_i = 1 / sigma_i^2`)
      and computes a room-level dual-axis occupancy certainty `(O_r, U_r)`.

  Stage 2 (Across-Room):
    - Enforces strictly one vote per physical room via a spatial precision floor
      (`sigma_eff = max(ROOM_SPATIAL_SIGMA_FLOOR_F, sigma_r)`).
    - Applies inverted dual-axis comfort relevance ("which rooms are safe to
      float away?"): proven-occupied rooms boost up, proven-unoccupied rooms
      attenuate toward a low floor, unmonitored or contradictory rooms stay at
      baseline weight `1.0x`, and all-empty spaces normalize back to base weights.
    - Emits decoupled `comfort_temp` (occupancy-weighted) and `physical_temp`
      (static-weighted) so room-to-room movement never causes phantom BTU spikes.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from statistics import median
from typing import Any

from .const import (
    EMITTER_OFF_COAST_DURATION,
    EMITTER_OFF_MAX_BIAS_F,
    EMITTER_OFF_OUTDOOR_COUPLING_K,
    EMITTER_OFF_UNKNOWN_OUTDOOR_BIAS_F,
    EMITTER_ON_PURGE_DURATION,
    MAX_PLAUSIBLE_INDOOR_TEMP_F,
    MAX_ROOM_OVERRIDE_WEIGHT,
    MIN_PLAUSIBLE_INDOOR_TEMP_F,
    MIN_ROOM_OVERRIDE_WEIGHT,
    OCCUPANCY_CONTRADICTION_THRESHOLD,
    OCCUPANCY_DECAY_DURATION,
    OCCUPANCY_GRACE_OFF_DURATION,
    OCCUPANCY_RAMP_DOWN_MOTION,
    OCCUPANCY_RAMP_DOWN_OCCUPANCY,
    OCCUPANCY_RAMP_DOWN_PRESENCE,
    OCCUPANCY_RAMP_UP_MOTION,
    OCCUPANCY_RAMP_UP_OCCUPANCY,
    OCCUPANCY_RAMP_UP_PRESENCE,
    OCCUPANCY_SUPPLEMENTAL_CAP,
    OCCUPIED_SELECTOR_THRESHOLD,
    OUTLIER_MEDIAN_DEVIATION_F,
    OVERRIDE_SPACE_DRIFT_OPPOSITE_MARGIN_F,
    OVERRIDE_SPACE_DRIFT_TAPER_F,
    ROOM_SPATIAL_SIGMA_FLOOR_F,
    SENSOR_MAX_STALE_AGE,
    SENSOR_STALE_AFTER,
    SYNTHESIS_DEGRADED_UNCERTAINTY_F,
    OccupancySensorKind,
    RoomOccupancyOverride,
    RoomSelector,
    TempSensorKind,
    as_utc,
    parse_finite_float,
)

# Base symmetric sensor accuracy (sigma in °F) when fresh and actively reading room air
BASE_SIGMA_BY_KIND: dict[TempSensorKind, float] = {
    TempSensorKind.AMBIENT: 0.5,
    TempSensorKind.WALL_BOX: 1.5,
    TempSensorKind.EMITTER_ONBOARD: 1.25,
}

# Comfort relevance scaling bounds:
# - Proven occupied (O=100, U=0): 1.0 + OCCUPIED_BOOST_SPAN = 3.0x
# - Proven unoccupied (O=0, U=100): UNOCCUPIED_FLOOR_FACTOR = 0.15x ("safe to float")
# - Unknown / unmonitored (O=0, U=0) or Contradiction: 1.0x
OCCUPIED_BOOST_SPAN = 2.0
UNOCCUPIED_FLOOR_FACTOR = 0.15
STALE_SIGMA_RATE_F_PER_HR = 1.0
STALE_SIGMA_MAX_EXTRA_F = 6.0


@dataclass(frozen=True, slots=True)
class TempSensorReading:
    """Normalized snapshot of a single curated temperature sensor."""

    entity_id: str
    room_id: str
    temp_f: float | None
    room_name: str | None = None
    kind: TempSensorKind = TempSensorKind.AMBIENT
    offset_f: float = 0.0
    last_reported_utc: datetime | None = None
    emitter_is_on: bool | None = None
    emitter_state_changed_utc: datetime | None = None


@dataclass(frozen=True, slots=True)
class OccupancySensorReading:
    """Normalized snapshot of a single curated occupancy/presence sensor."""

    entity_id: str
    room_id: str
    is_active: bool | None
    kind: OccupancySensorKind = OccupancySensorKind.OCCUPANCY
    state_changed_utc: datetime | None = None


@dataclass(frozen=True, slots=True)
class EvaluatedTempSensor:
    """Stage-1 per-sensor evaluated reading, uncertainty, and weight share."""

    entity_id: str
    kind: TempSensorKind
    calibrated_temp_f: float
    sigma_f: float
    neg_err_f: float
    pos_err_f: float
    confidence_range: tuple[float, float]
    room_weight_share: float
    stale_extra_sigma_f: float = 0.0
    outlier_flagged: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Serialize for diagnostics and Tier-4 MCP inspection."""
        return {
            "entity_id": self.entity_id,
            "kind": self.kind.value,
            "calibrated_temp_f": round(self.calibrated_temp_f, 2),
            "sigma_f": round(self.sigma_f, 2),
            "confidence_range": [
                round(self.confidence_range[0], 2),
                round(self.confidence_range[1], 2),
            ],
            "room_weight_share": round(self.room_weight_share, 3),
            "stale_extra_sigma_f": round(self.stale_extra_sigma_f, 2),
            "outlier_flagged": self.outlier_flagged,
        }


@dataclass(frozen=True, slots=True)
class RoomSensingOverride:
    """Ephemeral, TTL-bounded room occupancy/weight override rule for comfort synthesis."""

    rooms: tuple[str, ...]
    expires_at_utc: datetime
    occupancy: RoomOccupancyOverride | None = None
    weight: float | None = None
    override_id: str | None = None
    reason: str | None = None
    created_at_utc: datetime | None = None

    def is_active_at(self, now_utc: datetime) -> bool:
        """Return True if this override has not expired at `now_utc`."""
        return as_utc(now_utc) < as_utc(self.expires_at_utc)

    def remaining_minutes_at(self, now_utc: datetime) -> int:
        """Return ceiling minutes remaining until expiry (0 when expired)."""
        rem_sec = (as_utc(self.expires_at_utc) - as_utc(now_utc)).total_seconds()
        return max(0, math.ceil(rem_sec / 60.0))

    def to_dict(self, now_utc: datetime | None = None) -> dict[str, Any]:
        """Serialize for entity attributes, diagnostics, and RestoreEntity persistence."""
        out: dict[str, Any] = {
            "override_id": self.override_id,
            "rooms": list(self.rooms),
            "occupancy": self.occupancy.value if self.occupancy is not None else None,
            "weight": round(self.weight, 3) if self.weight is not None else None,
            "expires_at": as_utc(self.expires_at_utc).isoformat(),
            "reason": self.reason,
        }
        if self.created_at_utc is not None:
            out["created_at"] = as_utc(self.created_at_utc).isoformat()
        if now_utc is not None:
            out["remaining_minutes"] = self.remaining_minutes_at(now_utc)
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> RoomSensingOverride | None:
        """Deserialize from persisted RestoreEntity dict, returning None if malformed."""
        if not isinstance(data, dict):
            return None
        raw_rooms = data.get("rooms")
        if not isinstance(raw_rooms, (list, tuple)) or not raw_rooms:
            return None
        rooms = tuple(str(r).strip() for r in raw_rooms if str(r).strip())
        if not rooms:
            return None

        raw_exp = data.get("expires_at")
        if not isinstance(raw_exp, str) or not raw_exp.strip():
            return None
        try:
            exp_dt = as_utc(datetime.fromisoformat(raw_exp))
        except ValueError:
            return None

        occ: RoomOccupancyOverride | None = None
        raw_occ = data.get("occupancy")
        if raw_occ is not None:
            try:
                occ = RoomOccupancyOverride(str(raw_occ).strip().lower())
            except ValueError:
                return None

        weight: float | None = None
        raw_weight = data.get("weight")
        if raw_weight is not None:
            parsed_w = parse_finite_float(raw_weight)
            if parsed_w is None or not (
                MIN_ROOM_OVERRIDE_WEIGHT <= parsed_w <= MAX_ROOM_OVERRIDE_WEIGHT
            ):
                return None
            weight = float(parsed_w)

        created_dt: datetime | None = None
        raw_created = data.get("created_at")
        if isinstance(raw_created, str) and raw_created.strip():
            try:
                created_dt = as_utc(datetime.fromisoformat(raw_created))
            except ValueError:
                created_dt = None

        raw_oid = data.get("override_id")
        oid = (
            str(raw_oid).strip()
            if isinstance(raw_oid, str) and raw_oid.strip()
            else None
        )
        raw_reason = data.get("reason")
        reason = (
            str(raw_reason).strip()
            if isinstance(raw_reason, str) and raw_reason.strip()
            else None
        )
        return cls(
            rooms=rooms,
            expires_at_utc=exp_dt,
            occupancy=occ,
            weight=weight,
            override_id=oid,
            reason=reason,
            created_at_utc=created_dt,
        )


_FLOATING_SELECTOR_VALUES = frozenset(s.value for s in RoomSelector)
_OCCUPANCY_STATE_SELECTORS = frozenset(
    {RoomSelector.OCCUPIED.value, RoomSelector.UNOCCUPIED.value}
)


def validate_room_override_spec(
    raw_rooms: str | Sequence[str],
    *,
    occupancy: RoomOccupancyOverride | str | None = None,
    weight: float | None = None,
    valid_room_ids: set[str] | None = None,
    standby_room_ids: set[str] | None = None,
) -> tuple[tuple[str, ...], RoomOccupancyOverride | None, float | None]:
    """Validate and normalize `(rooms, occupancy, weight)` for a room sensing override.

    Raises `ValueError` on any invalid selector, cyclic occupancy override on
    `occupied`/`unoccupied`, unknown explicit room_id, out-of-range weight, or no-op.
    """
    if isinstance(raw_rooms, str):
        items = [raw_rooms]
    elif isinstance(raw_rooms, Sequence):
        items = list(raw_rooms)
    else:
        raise ValueError(
            "'rooms' must be a room ID, selector, or list of room IDs/selectors."
        )

    rooms_list: list[str] = []
    seen: set[str] = set()
    for raw in items:
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError("Every entry in 'rooms' must be a non-empty string.")
        token = raw.strip()
        lower_tok = token.lower()
        normalized = lower_tok if lower_tok in _FLOATING_SELECTOR_VALUES else token
        if normalized not in seen:
            seen.add(normalized)
            rooms_list.append(normalized)

    if not rooms_list:
        raise ValueError("'rooms' must specify at least one room ID or selector.")

    if valid_room_ids is not None:
        unknown = [
            r
            for r in rooms_list
            if r not in _FLOATING_SELECTOR_VALUES and r not in valid_room_ids
        ]
        if unknown:
            raise ValueError(
                f"Unknown room_id(s) {unknown}; valid rooms: {sorted(valid_room_ids)}, "
                f"selectors: {sorted(_FLOATING_SELECTOR_VALUES)}."
            )

    parsed_occ: RoomOccupancyOverride | None = None
    if occupancy is not None:
        if isinstance(occupancy, RoomOccupancyOverride):
            parsed_occ = occupancy
        elif isinstance(occupancy, str) and occupancy.strip():
            try:
                parsed_occ = RoomOccupancyOverride(occupancy.strip().lower())
            except ValueError as err:
                raise ValueError(
                    f"Invalid occupancy override {occupancy!r}; must be one of "
                    f"{[o.value for o in RoomOccupancyOverride]}."
                ) from err
        else:
            raise ValueError(
                f"Invalid occupancy override {occupancy!r}; must be one of "
                f"{[o.value for o in RoomOccupancyOverride]}."
            )

    if parsed_occ is not None and any(
        r in _OCCUPANCY_STATE_SELECTORS for r in rooms_list
    ):
        raise ValueError(
            "Cannot override 'occupancy' when targeting floating 'occupied' or 'unoccupied' "
            "selectors; those selectors accept 'weight' overrides only."
        )

    parsed_weight: float | None = None
    if weight is not None:
        w = parse_finite_float(weight)
        if w is None or not (MIN_ROOM_OVERRIDE_WEIGHT <= w <= MAX_ROOM_OVERRIDE_WEIGHT):
            raise ValueError(
                f"'weight' ({weight!r}) must be a finite number within "
                f"[{MIN_ROOM_OVERRIDE_WEIGHT}, {MAX_ROOM_OVERRIDE_WEIGHT}]."
            )
        parsed_weight = float(w)

    targets_standby = RoomSelector.STANDBY.value in rooms_list or (
        standby_room_ids is not None and any(r in standby_room_ids for r in rooms_list)
    )
    if parsed_occ is None and parsed_weight is None and not targets_standby:
        raise ValueError(
            "Room override must specify 'occupancy', 'weight', or target a standby room."
        )

    return tuple(rooms_list), parsed_occ, parsed_weight


@dataclass(frozen=True, slots=True)
class RoomTempSynthesis:
    """Stage-1 synthesized room temperature, directional bounds, and occupancy."""

    room_id: str
    room_name: str
    temp_f: float
    sigma_f: float
    effective_sigma_f: float
    neg_err_f: float
    pos_err_f: float
    confidence_range: tuple[float, float]
    base_weight: float
    occupied_certainty: float
    unoccupied_certainty: float
    contradiction: bool
    occupancy_factor: float
    comfort_weight_share: float
    physical_weight_share: float
    degraded: bool
    has_occupancy_sensors: bool = False
    is_standby: bool = False
    standby_activated: bool = False
    occupancy_override: RoomOccupancyOverride | None = None
    weight_override: float | None = None
    sensors: tuple[EvaluatedTempSensor, ...] = field(default_factory=tuple)

    def to_dict(self) -> dict[str, Any]:
        """Serialize for diagnostics and Tier-4 MCP inspection."""
        return {
            "room_id": self.room_id,
            "room_name": self.room_name,
            "temp_f": round(self.temp_f, 2),
            "sigma_f": round(self.sigma_f, 2),
            "effective_sigma_f": round(self.effective_sigma_f, 2),
            "confidence_range": [
                round(self.confidence_range[0], 2),
                round(self.confidence_range[1], 2),
            ],
            "base_weight": round(self.base_weight, 3),
            "occupied_certainty": round(self.occupied_certainty, 1),
            "unoccupied_certainty": round(self.unoccupied_certainty, 1),
            "contradiction": self.contradiction,
            "occupancy_factor": round(self.occupancy_factor, 3),
            "comfort_weight_share": round(self.comfort_weight_share, 3),
            "physical_weight_share": round(self.physical_weight_share, 3),
            "degraded": self.degraded,
            "has_occupancy_sensors": self.has_occupancy_sensors,
            "is_standby": self.is_standby,
            "standby_activated": self.standby_activated,
            "occupancy_override": (
                self.occupancy_override.value
                if self.occupancy_override is not None
                else None
            ),
            "weight_override": (
                round(self.weight_override, 3)
                if self.weight_override is not None
                else None
            ),
            "sensors": [
                {
                    **s.to_dict(),
                    "space_weight_share": round(
                        self.comfort_weight_share * s.room_weight_share, 3
                    ),
                }
                for s in self.sensors
            ],
        }


@dataclass(frozen=True, slots=True)
class SpaceTempSynthesis:
    """Stage-2 synthesized space temperatures and uncertainty metadata."""

    comfort_temp: float | None
    physical_temp: float | None
    temp_confidence_range: tuple[float, float] | None
    temp_uncertainty_f: float | None
    is_degraded: bool
    rooms: dict[str, RoomTempSynthesis] = field(default_factory=dict)
    deadband_clip_note: str | None = None
    all_excluded_fallback: bool = False
    coldest_room_id: str | None = None

    def to_diagnostics_dict(self) -> dict[str, Any]:
        """Serialize for HA Diagnostics and Tier-4 MCP snapshots."""
        return {
            "comfort_temp": (
                round(self.comfort_temp, 2) if self.comfort_temp is not None else None
            ),
            "physical_temp": (
                round(self.physical_temp, 2) if self.physical_temp is not None else None
            ),
            "temp_confidence_range": (
                [
                    round(self.temp_confidence_range[0], 2),
                    round(self.temp_confidence_range[1], 2),
                ]
                if self.temp_confidence_range is not None
                else None
            ),
            "temp_uncertainty_f": (
                round(self.temp_uncertainty_f, 2)
                if self.temp_uncertainty_f is not None
                else None
            ),
            "is_degraded": self.is_degraded,
            "deadband_clip_note": self.deadband_clip_note,
            "all_excluded_fallback": self.all_excluded_fallback,
            "coldest_room_id": self.coldest_room_id,
            "rooms": {rid: r.to_dict() for rid, r in self.rooms.items()},
        }

    def to_ui_contributions(self) -> list[dict[str, Any]]:
        """Return grouped-by-room sensor contribution rows for dashboard display."""
        rooms_sorted = sorted(
            self.rooms.values(),
            key=lambda r: (-r.comfort_weight_share, r.is_standby, r.room_name.lower()),
        )
        result: list[dict[str, Any]] = []
        for room in rooms_sorted:
            sensors_sorted = sorted(
                room.sensors,
                key=lambda s: (-s.room_weight_share, s.entity_id),
            )
            result.append(
                {
                    "room_id": room.room_id,
                    "room_name": room.room_name,
                    "temp_f": round(room.temp_f, 1),
                    "confidence_range": [
                        round(room.confidence_range[0], 1),
                        round(room.confidence_range[1], 1),
                    ],
                    "weight_pct": round(room.comfort_weight_share * 100.0, 1),
                    "occupied_certainty": round(room.occupied_certainty, 0),
                    "unoccupied_certainty": round(room.unoccupied_certainty, 0),
                    "contradiction": room.contradiction,
                    "degraded": room.degraded,
                    "has_occupancy_sensors": room.has_occupancy_sensors,
                    "is_standby": room.is_standby,
                    "standby_activated": room.standby_activated,
                    "occupancy_override": (
                        room.occupancy_override.value
                        if room.occupancy_override is not None
                        else None
                    ),
                    "weight_override": (
                        round(room.weight_override, 2)
                        if room.weight_override is not None
                        else None
                    ),
                    "sensors": [
                        {
                            "entity_id": s.entity_id,
                            "kind": s.kind.value,
                            "temp_f": round(s.calibrated_temp_f, 1),
                            "sigma_f": round(s.sigma_f, 1),
                            "confidence_range": [
                                round(s.confidence_range[0], 1),
                                round(s.confidence_range[1], 1),
                            ],
                            "weight_pct": round(
                                room.comfort_weight_share * s.room_weight_share * 100.0,
                                1,
                            ),
                            "room_weight_pct": round(s.room_weight_share * 100.0, 1),
                            "stale_extra_sigma_f": round(s.stale_extra_sigma_f, 1),
                            "outlier_flagged": s.outlier_flagged,
                        }
                        for s in sensors_sorted
                    ],
                }
            )
        return result


_as_utc = as_utc


def _clamp(val: float, low: float, high: float) -> float:
    return max(low, min(high, val))


def _evaluate_single_temp_sensor(
    reading: TempSensorReading,
    *,
    outdoor_temp_f: float | None,
    now_utc: datetime,
) -> tuple[float, float, float, float, float] | None:
    """Evaluate a single temperature sensor reading.

    Returns `(t_cal, sigma, neg_err, pos_err, stale_extra)` or `None` if unusable.
    """
    if reading.temp_f is None or not math.isfinite(reading.temp_f):
        return None
    offset = reading.offset_f if math.isfinite(reading.offset_f) else 0.0
    t_cal = float(reading.temp_f) + float(offset)
    if not (
        MIN_PLAUSIBLE_INDOOR_TEMP_F <= reading.temp_f <= MAX_PLAUSIBLE_INDOOR_TEMP_F
        and MIN_PLAUSIBLE_INDOOR_TEMP_F <= t_cal <= MAX_PLAUSIBLE_INDOOR_TEMP_F
    ):
        # Reject physically implausible sensor faults (e.g. DS18B20 185°F or -40°F)
        return None

    stale_extra = 0.0
    if reading.last_reported_utc is not None:
        age = max(timedelta(0), now_utc - _as_utc(reading.last_reported_utc))
        if age > SENSOR_MAX_STALE_AGE:
            return None
        if age > SENSOR_STALE_AFTER:
            over_hours = (age - SENSOR_STALE_AFTER).total_seconds() / 3600.0
            stale_extra = min(
                STALE_SIGMA_MAX_EXTRA_F, over_hours * STALE_SIGMA_RATE_F_PER_HR
            )

    base_sigma = BASE_SIGMA_BY_KIND.get(reading.kind, 0.5)

    if reading.kind != TempSensorKind.EMITTER_ONBOARD:
        sigma = math.hypot(base_sigma, stale_extra)
        return t_cal, sigma, sigma, sigma, stale_extra

    # EMITTER_ONBOARD (mini-split thermistor): airflow-gated + outdoor-coupled bias
    if reading.emitter_is_on is True:
        if reading.emitter_state_changed_utc is not None:
            elapsed = max(
                timedelta(0), now_utc - _as_utc(reading.emitter_state_changed_utc)
            )
            if EMITTER_ON_PURGE_DURATION > timedelta(0):
                off_fraction = _clamp(
                    1.0 - (elapsed / EMITTER_ON_PURGE_DURATION), 0.0, 1.0
                )
            else:
                off_fraction = 0.0
        else:
            off_fraction = 0.0
    elif reading.emitter_is_on is False:
        if reading.emitter_state_changed_utc is not None:
            elapsed = max(
                timedelta(0), now_utc - _as_utc(reading.emitter_state_changed_utc)
            )
            if EMITTER_OFF_COAST_DURATION > timedelta(0):
                off_fraction = _clamp(elapsed / EMITTER_OFF_COAST_DURATION, 0.0, 1.0)
            else:
                off_fraction = 1.0
        else:
            off_fraction = 1.0
    else:
        off_fraction = 0.5

    neg_bias = 0.0
    pos_bias = 0.0
    if off_fraction > 0.0:
        if outdoor_temp_f is not None and math.isfinite(outdoor_temp_f):
            delta_out = t_cal - float(outdoor_temp_f)
            full_bias = min(
                EMITTER_OFF_MAX_BIAS_F,
                EMITTER_OFF_OUTDOOR_COUPLING_K * abs(delta_out),
            )
            bias = off_fraction * full_bias
            if delta_out > 0.0:
                # Winter / exterior colder than sensor -> biased cold -> true air is warmer
                pos_bias = bias
            elif delta_out < 0.0:
                # Summer / exterior warmer than sensor -> biased warm -> true air is cooler
                neg_bias = bias
        else:
            # Unknown outdoor temperature -> conservative symmetric widening
            sym_bias = off_fraction * EMITTER_OFF_UNKNOWN_OUTDOOR_BIAS_F
            neg_bias = sym_bias
            pos_bias = sym_bias

    neg_err = math.hypot(base_sigma, neg_bias, stale_extra)
    pos_err = math.hypot(base_sigma, pos_bias, stale_extra)
    sigma = max(neg_err, pos_err)
    return t_cal, sigma, neg_err, pos_err, stale_extra


def compute_room_occupancy_certainty(
    readings: Sequence[OccupancySensorReading],
    *,
    now_utc: datetime,
) -> tuple[float, float, bool]:
    """Compute within-room dual-axis `(occupied, unoccupied, contradiction)` certainty.

    - Returns `(0.0, 0.0, False)` when no usable occupancy sensors exist (unmonitored
      rooms are NOT proven empty and never float away).
    - `SUPPLEMENTAL` entities (lights/switches/media players) can raise `occupied` up
      to `OCCUPANCY_SUPPLEMENTAL_CAP` (70.0), and never raise `unoccupied`.
    - Vacancy-capable sensors (`OCCUPANCY`, `PRESENCE`, `MOTION`) ramp up smoothly on
      arrival (filtering brief PIR walk-throughs), hold through a short off-grace
      period, and smoothly ramp `unoccupied` toward 100 over 20–25 minutes.
    """
    occ_scores: list[float] = []
    unocc_scores: list[float] = []
    any_vacancy_capable_active = False

    for rec in readings:
        if rec.is_active is None:
            continue
        elapsed = (
            max(timedelta(0), now_utc - _as_utc(rec.state_changed_utc))
            if rec.state_changed_utc is not None
            else timedelta(hours=1)
        )

        if rec.kind == OccupancySensorKind.SUPPLEMENTAL:
            if rec.is_active:
                occ_scores.append(OCCUPANCY_SUPPLEMENTAL_CAP)
            continue

        if rec.kind == OccupancySensorKind.PRESENCE:
            ramp_up = OCCUPANCY_RAMP_UP_PRESENCE
            ramp_down = OCCUPANCY_RAMP_DOWN_PRESENCE
        elif rec.kind == OccupancySensorKind.MOTION:
            ramp_up = OCCUPANCY_RAMP_UP_MOTION
            ramp_down = OCCUPANCY_RAMP_DOWN_MOTION
        else:
            ramp_up = OCCUPANCY_RAMP_UP_OCCUPANCY
            ramp_down = OCCUPANCY_RAMP_DOWN_OCCUPANCY

        if rec.is_active:
            any_vacancy_capable_active = True
            if ramp_up > timedelta(0):
                occ_scores.append(100.0 * _clamp(elapsed / ramp_up, 0.0, 1.0))
            else:
                occ_scores.append(100.0)
            unocc_scores.append(0.0)
        else:
            # Smooth occupancy decay across the first OCCUPANCY_DECAY_DURATION after off
            if OCCUPANCY_DECAY_DURATION > timedelta(0):
                decay_frac = _clamp(elapsed / OCCUPANCY_DECAY_DURATION, 0.0, 1.0)
                occ_scores.append(100.0 * (1.0 - decay_frac))
            else:
                occ_scores.append(0.0)

            # Ramp unoccupied certainty from OCCUPANCY_GRACE_OFF_DURATION -> ramp_down
            span = ramp_down - OCCUPANCY_GRACE_OFF_DURATION
            if elapsed <= OCCUPANCY_GRACE_OFF_DURATION:
                unocc_scores.append(0.0)
            elif span > timedelta(0):
                unocc_scores.append(
                    100.0
                    * _clamp((elapsed - OCCUPANCY_GRACE_OFF_DURATION) / span, 0.0, 1.0)
                )
            else:
                unocc_scores.append(100.0)

    occupied = max(occ_scores) if occ_scores else 0.0
    if any_vacancy_capable_active or not unocc_scores:
        unoccupied = 0.0
    else:
        unoccupied = min(unocc_scores)

    contradiction = (
        occupied >= OCCUPANCY_CONTRADICTION_THRESHOLD
        and unoccupied >= OCCUPANCY_CONTRADICTION_THRESHOLD
    )
    return round(occupied, 1), round(unoccupied, 1), contradiction


def compute_occupancy_relevance_factor(
    occupied: float,
    unoccupied: float,
    *,
    contradiction: bool = False,
    measurement_quality: float = 1.0,
) -> float:
    """Map dual-axis `(occupied, unoccupied)` certainty to a smooth comfort multiplier.

    - Proven occupied `(100, 0)` on a healthy room (`quality=1.0`) -> `3.0x`.
    - Occupied boost scales smoothly by `measurement_quality` in `(0, 1]` so an
      occupied room with a badly degraded sensor (e.g. cold-soaked `off` mini-split)
      never amplifies a broken thermometer over healthy rooms.
    - Proven unoccupied `(0, 100)` -> `0.15x` (safe to let float away).
    - Unmonitored / uncertain `(0, 0)` or contradiction -> `1.0x` (never abandoned).
    """
    if contradiction or (
        occupied >= OCCUPANCY_CONTRADICTION_THRESHOLD
        and unoccupied >= OCCUPANCY_CONTRADICTION_THRESHOLD
    ):
        return 1.0
    occ_frac = _clamp(occupied / 100.0, 0.0, 1.0)
    unocc_frac = _clamp(unoccupied / 100.0, 0.0, 1.0)
    quality = _clamp(measurement_quality, 0.0, 1.0)
    boost = 1.0 + OCCUPIED_BOOST_SPAN * occ_frac * quality
    attenuation = 1.0 - (1.0 - UNOCCUPIED_FLOOR_FACTOR) * unocc_frac
    return boost * attenuation


def synthesize_space_temperature(
    temp_readings: Sequence[TempSensorReading],
    *,
    occupancy_readings: Sequence[OccupancySensorReading] = (),
    room_base_weights: dict[str, float] | None = None,
    room_standby: dict[str, bool] | None = None,
    room_overrides: Sequence[RoomSensingOverride] = (),
    heat_to: float | None = None,
    cool_to: float | None = None,
    max_override_space_drift_f: float | None = None,
    outdoor_temp_f: float | None = None,
    now_utc: datetime | None = None,
) -> SpaceTempSynthesis:
    """Execute two-stage `Sensors -> Room -> Space` deterministic temperature synthesis."""
    now_ref = _as_utc(now_utc) if now_utc is not None else datetime.now(UTC)
    weights_map = room_base_weights or {}
    standby_map = room_standby or {}

    # Group temperature and occupancy readings by room_id (HA Area ID or explicit/implicit island)
    temps_by_room: dict[str, list[TempSensorReading]] = {}
    room_names: dict[str, str] = {}
    for tr in temp_readings:
        temps_by_room.setdefault(tr.room_id, []).append(tr)
        if tr.room_name and tr.room_id not in room_names:
            room_names[tr.room_id] = tr.room_name

    occ_by_room: dict[str, list[OccupancySensorReading]] = {}
    for oc in occupancy_readings:
        occ_by_room.setdefault(oc.room_id, []).append(oc)

    # Stage 1: Within-room synthesis
    stage1_rooms: dict[str, dict[str, Any]] = {}
    for room_id, r_readings in temps_by_room.items():
        evaluated_raw: list[
            tuple[TempSensorReading, float, float, float, float, float]
        ] = []
        for reading in r_readings:
            res = _evaluate_single_temp_sensor(
                reading, outdoor_temp_f=outdoor_temp_f, now_utc=now_ref
            )
            if res is not None:
                evaluated_raw.append((reading, *res))

        if not evaluated_raw:
            continue

        # Median outlier guard when 3+ healthy low-sigma sensors exist in the same room
        healthy_temps = [
            t_cal for _, t_cal, sig, _, _, _ in evaluated_raw if sig <= 2.0
        ]
        room_median: float | None = (
            float(median(healthy_temps)) if len(healthy_temps) >= 3 else None
        )

        adjusted: list[
            tuple[TempSensorReading, float, float, float, float, float, bool]
        ] = []
        for reading, t_cal, sig, neg_e, pos_e, stale_e in evaluated_raw:
            outlier_flagged = False
            if (
                room_median is not None
                and sig <= 2.0
                and abs(t_cal - room_median) > OUTLIER_MEDIAN_DEVIATION_F
            ):
                dev = abs(t_cal - room_median)
                sig = math.hypot(sig, dev)
                neg_e = math.hypot(neg_e, dev)
                pos_e = math.hypot(pos_e, dev)
                outlier_flagged = True
            adjusted.append(
                (reading, t_cal, sig, neg_e, pos_e, stale_e, outlier_flagged)
            )

        precisions = [1.0 / (sig * sig) for _, _, sig, _, _, _, _ in adjusted]
        total_p = sum(precisions)
        if total_p <= 0.0:
            continue

        room_temp = (
            sum(p * t_cal for p, (_, t_cal, _, _, _, _, _) in zip(precisions, adjusted))
            / total_p
        )
        room_sigma = 1.0 / math.sqrt(total_p)
        room_neg_err = (
            sum(p * neg_e for p, (_, _, _, neg_e, _, _, _) in zip(precisions, adjusted))
            / total_p
        )
        room_pos_err = (
            sum(p * pos_e for p, (_, _, _, _, pos_e, _, _) in zip(precisions, adjusted))
            / total_p
        )
        effective_sigma = max(ROOM_SPATIAL_SIGMA_FLOOR_F, room_sigma)

        sensors_out = tuple(
            EvaluatedTempSensor(
                entity_id=reading.entity_id,
                kind=reading.kind,
                calibrated_temp_f=t_cal,
                sigma_f=sig,
                neg_err_f=neg_e,
                pos_err_f=pos_e,
                confidence_range=(t_cal - neg_e, t_cal + pos_e),
                room_weight_share=p / total_p,
                stale_extra_sigma_f=stale_e,
                outlier_flagged=outlier_flagged,
            )
            for p, (reading, t_cal, sig, neg_e, pos_e, stale_e, outlier_flagged) in zip(
                precisions, adjusted
            )
        )

        room_occ_readings = occ_by_room.get(room_id, ())
        occ_cert, unocc_cert, contradiction = compute_room_occupancy_certainty(
            room_occ_readings, now_utc=now_ref
        )
        measurement_quality = (ROOM_SPATIAL_SIGMA_FLOOR_F / effective_sigma) ** 2
        occ_factor = compute_occupancy_relevance_factor(
            occ_cert,
            unocc_cert,
            contradiction=contradiction,
            measurement_quality=measurement_quality,
        )
        raw_base_w = weights_map.get(room_id, 1.0)
        base_weight = (
            float(raw_base_w)
            if isinstance(raw_base_w, int | float)
            and math.isfinite(float(raw_base_w))
            and float(raw_base_w) > 0.0
            else 1.0
        )

        stage1_rooms[room_id] = {
            "room_name": room_names.get(room_id, room_id),
            "temp_f": room_temp,
            "sigma_f": room_sigma,
            "effective_sigma_f": effective_sigma,
            "neg_err_f": room_neg_err,
            "pos_err_f": room_pos_err,
            "base_weight": base_weight,
            "measurement_quality": measurement_quality,
            "is_standby": bool(standby_map.get(room_id, False)),
            "standby_activated": False,
            "occupied_certainty": occ_cert,
            "unoccupied_certainty": unocc_cert,
            "contradiction": contradiction,
            "occupancy_factor": occ_factor,
            "occupancy_override": None,
            "weight_override": None,
            "degraded": round(max(room_neg_err, room_pos_err), 2)
            > SYNTHESIS_DEGRADED_UNCERTAINTY_F,
            "has_occupancy_sensors": bool(room_occ_readings),
            "sensors": sensors_out,
        }

    if not stage1_rooms:
        return SpaceTempSynthesis(
            comfort_temp=None,
            physical_temp=None,
            temp_confidence_range=None,
            temp_uncertainty_f=None,
            is_degraded=True,
            rooms={},
        )

    # Misconfig fail-safe: if every room is flagged standby, treat all as non-standby
    if all(info["is_standby"] for info in stage1_rooms.values()):
        for info in stage1_rooms.values():
            info["is_standby"] = False

    # Filter & chronologically order active (unexpired) room overrides
    epoch_min = datetime.min.replace(tzinfo=UTC)
    active_overrides: list[tuple[int, RoomSensingOverride]] = sorted(
        (
            (idx, ov)
            for idx, ov in enumerate(room_overrides)
            if ov.is_active_at(now_ref)
        ),
        key=lambda pair: (
            _as_utc(pair[1].created_at_utc)
            if pair[1].created_at_utc is not None
            else epoch_min,
            pair[0],
        ),
    )

    # Pass 1A: Determine standby activation (never wake standby if rule sets weight == 0.0)
    # and resolve Tier-2 explicit weight overrides so `coldest` skips explicitly muted rooms.
    explicit_weight_by_room: dict[str, float] = {}
    for _idx, ov in active_overrides:
        targets = set(ov.rooms)
        targets_standby_group = RoomSelector.STANDBY.value in targets
        for rid, info in stage1_rooms.items():
            if info["is_standby"] and (targets_standby_group or rid in targets):
                if ov.weight is None or ov.weight > 0.0:
                    info["standby_activated"] = True
            if rid in targets and ov.weight is not None:
                explicit_weight_by_room[rid] = ov.weight

    # Determine floating `coldest` healthy participating & unmuted room (Stage-1 temp_f only)
    healthy_participating = [
        (info["temp_f"], rid)
        for rid, info in stage1_rooms.items()
        if (not info["is_standby"] or info["standby_activated"])
        and not info["degraded"]
        and explicit_weight_by_room.get(rid, info["base_weight"]) > 0.0
    ]
    coldest_room_id: str | None = (
        min(healthy_participating)[1] if healthy_participating else None
    )

    # Track per-room winning `(tier, order_rank)` independently for occupancy and weight
    occ_winner: dict[str, tuple[int, int]] = {}
    weight_winner: dict[str, tuple[int, int]] = {}

    def _apply_field_override(
        rid: str,
        *,
        tier: int,
        order_rank: int,
        occ: RoomOccupancyOverride | None,
        weight: float | None,
    ) -> None:
        key = (tier, order_rank)
        if occ is not None and key >= occ_winner.get(rid, (-1, -1)):
            occ_winner[rid] = key
            stage1_rooms[rid]["occupancy_override"] = occ
        if weight is not None and key >= weight_winner.get(rid, (-1, -1)):
            weight_winner[rid] = key
            stage1_rooms[rid]["weight_override"] = weight

    # Pass 1B: Apply `all` (tier 0), `standby` / `coldest` (tier 1), and explicit room_id (tier 2)
    for order_rank, (_orig_idx, ov) in enumerate(active_overrides):
        for target in ov.rooms:
            if target == RoomSelector.ALL.value:
                for rid, info in stage1_rooms.items():
                    if not info["is_standby"]:
                        _apply_field_override(
                            rid,
                            tier=0,
                            order_rank=order_rank,
                            occ=ov.occupancy,
                            weight=ov.weight,
                        )
            elif target == RoomSelector.STANDBY.value:
                for rid, info in stage1_rooms.items():
                    if info["is_standby"]:
                        _apply_field_override(
                            rid,
                            tier=1,
                            order_rank=order_rank,
                            occ=ov.occupancy,
                            weight=ov.weight,
                        )
            elif target == RoomSelector.COLDEST.value:
                if coldest_room_id is not None:
                    _apply_field_override(
                        coldest_room_id,
                        tier=1,
                        order_rank=order_rank,
                        occ=ov.occupancy,
                        weight=ov.weight,
                    )
            elif target in stage1_rooms:
                _apply_field_override(
                    target,
                    tier=2,
                    order_rank=order_rank,
                    occ=ov.occupancy,
                    weight=ov.weight,
                )

    # Materialize post-Pass-1 occupancy certainties and occupancy_factor
    for rid, info in stage1_rooms.items():
        occ_ov = info["occupancy_override"]
        if occ_ov == RoomOccupancyOverride.OCCUPIED:
            info["occupied_certainty"] = 100.0
            info["unoccupied_certainty"] = 0.0
            info["contradiction"] = False
        elif occ_ov == RoomOccupancyOverride.UNOCCUPIED:
            info["occupied_certainty"] = 0.0
            info["unoccupied_certainty"] = 100.0
            info["contradiction"] = False
        elif occ_ov == RoomOccupancyOverride.NEUTRAL:
            info["occupied_certainty"] = 0.0
            info["unoccupied_certainty"] = 0.0
            info["contradiction"] = False

        if occ_ov is not None:
            info["occupancy_factor"] = compute_occupancy_relevance_factor(
                info["occupied_certainty"],
                info["unoccupied_certainty"],
                contradiction=info["contradiction"],
                measurement_quality=info["measurement_quality"],
            )

    # Pass 2: Floating `occupied` / `unoccupied` selectors (weight-only, acyclic)
    for order_rank, (_orig_idx, ov) in enumerate(active_overrides):
        if ov.weight is None:
            continue
        for target in ov.rooms:
            if target == RoomSelector.OCCUPIED.value:
                for rid, info in stage1_rooms.items():
                    if (
                        (not info["is_standby"] or info["standby_activated"])
                        and not info["contradiction"]
                        and info["occupied_certainty"] >= OCCUPIED_SELECTOR_THRESHOLD
                    ):
                        _apply_field_override(
                            rid,
                            tier=1,
                            order_rank=order_rank,
                            occ=None,
                            weight=ov.weight,
                        )
            elif target == RoomSelector.UNOCCUPIED.value:
                for rid, info in stage1_rooms.items():
                    if (
                        (not info["is_standby"] or info["standby_activated"])
                        and not info["contradiction"]
                        and info["unoccupied_certainty"] >= OCCUPIED_SELECTOR_THRESHOLD
                    ):
                        _apply_field_override(
                            rid,
                            tier=1,
                            order_rank=order_rank,
                            occ=None,
                            weight=ov.weight,
                        )

    # Stage 2: Across-room space synthesis (strict 1-vote precision cap per room)
    comfort_weights: dict[str, float] = {}
    physical_weights: dict[str, float] = {}
    for room_id, info in stage1_rooms.items():
        eff_p = 1.0 / (info["effective_sigma_f"] ** 2)
        physical_weights[room_id] = (
            0.0 if info["is_standby"] else info["base_weight"] * eff_p
        )
        if info["is_standby"] and not info["standby_activated"]:
            eff_comfort_bw = 0.0
        elif info["weight_override"] is not None:
            eff_comfort_bw = info["weight_override"]
        else:
            eff_comfort_bw = info["base_weight"]
        comfort_weights[room_id] = eff_comfort_bw * info["occupancy_factor"] * eff_p

    total_physical_w = sum(physical_weights.values())
    if total_physical_w <= 0.0:
        for room_id, info in stage1_rooms.items():
            eff_p = 1.0 / (info["effective_sigma_f"] ** 2)
            physical_weights[room_id] = info["base_weight"] * eff_p
        total_physical_w = sum(physical_weights.values())

    all_excluded_fallback = False
    total_comfort_w = sum(comfort_weights.values())
    if total_comfort_w <= 0.0:
        all_excluded_fallback = True
        comfort_weights = dict(physical_weights)
        total_comfort_w = sum(comfort_weights.values())

    comfort_temp = (
        sum(comfort_weights[rid] * stage1_rooms[rid]["temp_f"] for rid in stage1_rooms)
        / total_comfort_w
    )
    physical_temp = (
        sum(physical_weights[rid] * stage1_rooms[rid]["temp_f"] for rid in stage1_rooms)
        / total_physical_w
    )

    # Symmetric space-average drift limit when active overrides pull comfort_temp into heating/cooling demand
    clamp_alpha = 0.0
    deadband_clip_note: str | None = None
    if (
        active_overrides
        and max_override_space_drift_f is not None
        and math.isfinite(max_override_space_drift_f)
        and max_override_space_drift_f > 0.0
    ):
        if (
            heat_to is not None
            and comfort_temp < physical_temp
            and comfort_temp <= heat_to + OVERRIDE_SPACE_DRIFT_TAPER_F
        ):
            raw_ceil = heat_to + max_override_space_drift_f
            t_ceil = raw_ceil
            if cool_to is not None:
                deadband_ceil = max(
                    heat_to, cool_to - OVERRIDE_SPACE_DRIFT_OPPOSITE_MARGIN_F
                )
                if deadband_ceil < raw_ceil:
                    deadband_clip_note = (
                        f"Tight HEAT_COOL deadband ({heat_to:.1f}–{cool_to:.1f}°F) clipped "
                        f"max_override_space_drift_f from {max_override_space_drift_f:.1f}°F to "
                        f"{deadband_ceil - heat_to:.1f}°F."
                    )
                    t_ceil = deadband_ceil
            taper = min(OVERRIDE_SPACE_DRIFT_TAPER_F, max(0.0, t_ceil - heat_to))
            t_taper_start = t_ceil - taper
            if (taper > 0.0 and physical_temp > t_taper_start) or (
                taper == 0.0 and physical_temp >= t_ceil
            ):
                clamp_alpha = (
                    _clamp((physical_temp - t_taper_start) / taper, 0.0, 1.0)
                    if taper > 0.0
                    else 1.0
                )
                clamp_target = (
                    min(physical_temp, cool_to - OVERRIDE_SPACE_DRIFT_OPPOSITE_MARGIN_F)
                    if cool_to is not None
                    else physical_temp
                )
                clamp_target = max(comfort_temp, clamp_target)
                comfort_temp = comfort_temp + clamp_alpha * (
                    clamp_target - comfort_temp
                )
        elif (
            cool_to is not None
            and comfort_temp > physical_temp
            and comfort_temp >= cool_to - OVERRIDE_SPACE_DRIFT_TAPER_F
        ):
            raw_floor = cool_to - max_override_space_drift_f
            t_floor = raw_floor
            if heat_to is not None:
                deadband_floor = min(
                    cool_to, heat_to + OVERRIDE_SPACE_DRIFT_OPPOSITE_MARGIN_F
                )
                if deadband_floor > raw_floor:
                    deadband_clip_note = (
                        f"Tight HEAT_COOL deadband ({heat_to:.1f}–{cool_to:.1f}°F) clipped "
                        f"max_override_space_drift_f from {max_override_space_drift_f:.1f}°F to "
                        f"{cool_to - deadband_floor:.1f}°F."
                    )
                    t_floor = deadband_floor
            taper = min(OVERRIDE_SPACE_DRIFT_TAPER_F, max(0.0, cool_to - t_floor))
            t_taper_start = t_floor + taper
            if (taper > 0.0 and physical_temp < t_taper_start) or (
                taper == 0.0 and physical_temp <= t_floor
            ):
                clamp_alpha = (
                    _clamp((t_taper_start - physical_temp) / taper, 0.0, 1.0)
                    if taper > 0.0
                    else 1.0
                )
                clamp_target = (
                    max(physical_temp, heat_to + OVERRIDE_SPACE_DRIFT_OPPOSITE_MARGIN_F)
                    if heat_to is not None
                    else physical_temp
                )
                clamp_target = min(comfort_temp, clamp_target)
                comfort_temp = comfort_temp + clamp_alpha * (
                    clamp_target - comfort_temp
                )

    # Blend normalized comfort & physical weights by clamp_alpha so error bars & UI shares stay consistent
    eff_comfort_shares: dict[str, float] = {}
    for rid in stage1_rooms:
        c_share = comfort_weights[rid] / total_comfort_w
        p_share = physical_weights[rid] / total_physical_w
        eff_comfort_shares[rid] = (
            (1.0 - clamp_alpha) * c_share + clamp_alpha * p_share
            if clamp_alpha > 0.0
            else c_share
        )

    space_neg_err = sum(
        eff_comfort_shares[rid] * stage1_rooms[rid]["neg_err_f"] for rid in stage1_rooms
    )
    space_pos_err = sum(
        eff_comfort_shares[rid] * stage1_rooms[rid]["pos_err_f"] for rid in stage1_rooms
    )
    temp_confidence_range = (
        round(comfort_temp - space_neg_err, 2),
        round(comfort_temp + space_pos_err, 2),
    )
    temp_uncertainty_f = round(max(space_neg_err, space_pos_err), 2)
    is_degraded = temp_uncertainty_f > SYNTHESIS_DEGRADED_UNCERTAINTY_F

    rooms_out: dict[str, RoomTempSynthesis] = {}
    for room_id, info in stage1_rooms.items():
        rooms_out[room_id] = RoomTempSynthesis(
            room_id=room_id,
            room_name=info["room_name"],
            temp_f=info["temp_f"],
            sigma_f=info["sigma_f"],
            effective_sigma_f=info["effective_sigma_f"],
            neg_err_f=info["neg_err_f"],
            pos_err_f=info["pos_err_f"],
            confidence_range=(
                info["temp_f"] - info["neg_err_f"],
                info["temp_f"] + info["pos_err_f"],
            ),
            base_weight=info["base_weight"],
            occupied_certainty=info["occupied_certainty"],
            unoccupied_certainty=info["unoccupied_certainty"],
            contradiction=info["contradiction"],
            occupancy_factor=info["occupancy_factor"],
            comfort_weight_share=eff_comfort_shares[room_id],
            physical_weight_share=physical_weights[room_id] / total_physical_w,
            degraded=info["degraded"],
            has_occupancy_sensors=info["has_occupancy_sensors"],
            is_standby=info["is_standby"],
            standby_activated=info["standby_activated"],
            occupancy_override=info["occupancy_override"],
            weight_override=info["weight_override"],
            sensors=info["sensors"],
        )

    return SpaceTempSynthesis(
        comfort_temp=round(comfort_temp, 2),
        physical_temp=round(physical_temp, 2),
        temp_confidence_range=temp_confidence_range,
        temp_uncertainty_f=temp_uncertainty_f,
        is_degraded=is_degraded,
        rooms=rooms_out,
        deadband_clip_note=deadband_clip_note,
        all_excluded_fallback=all_excluded_fallback,
        coldest_room_id=coldest_room_id,
    )
