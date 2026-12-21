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
    OUTLIER_MEDIAN_DEVIATION_F,
    ROOM_SPATIAL_SIGMA_FLOOR_F,
    SENSOR_MAX_STALE_AGE,
    SENSOR_STALE_AFTER,
    SYNTHESIS_DEGRADED_UNCERTAINTY_F,
    OccupancySensorKind,
    TempSensorKind,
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
            "rooms": {rid: r.to_dict() for rid, r in self.rooms.items()},
        }

    def to_ui_contributions(self) -> list[dict[str, Any]]:
        """Return grouped-by-room sensor contribution rows for dashboard display."""
        rooms_sorted = sorted(
            self.rooms.values(),
            key=lambda r: (-r.comfort_weight_share, r.room_name.lower()),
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


def _as_utc(dt: datetime) -> datetime:
    """Normalize a datetime to UTC (assuming UTC if naive)."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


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
    outdoor_temp_f: float | None = None,
    now_utc: datetime | None = None,
) -> SpaceTempSynthesis:
    """Execute two-stage `Sensors -> Room -> Space` deterministic temperature synthesis."""
    now_ref = _as_utc(now_utc) if now_utc is not None else datetime.now(UTC)
    weights_map = room_base_weights or {}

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
            "occupied_certainty": occ_cert,
            "unoccupied_certainty": unocc_cert,
            "contradiction": contradiction,
            "occupancy_factor": occ_factor,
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

    # Stage 2: Across-room space synthesis (strict 1-vote precision cap per room)
    comfort_weights: dict[str, float] = {}
    physical_weights: dict[str, float] = {}
    for room_id, info in stage1_rooms.items():
        eff_p = 1.0 / (info["effective_sigma_f"] ** 2)
        physical_weights[room_id] = info["base_weight"] * eff_p
        comfort_weights[room_id] = (
            info["base_weight"] * info["occupancy_factor"] * eff_p
        )

    total_comfort_w = sum(comfort_weights.values())
    total_physical_w = sum(physical_weights.values())

    comfort_temp = (
        sum(comfort_weights[rid] * stage1_rooms[rid]["temp_f"] for rid in stage1_rooms)
        / total_comfort_w
    )
    physical_temp = (
        sum(physical_weights[rid] * stage1_rooms[rid]["temp_f"] for rid in stage1_rooms)
        / total_physical_w
    )
    space_neg_err = (
        sum(
            comfort_weights[rid] * stage1_rooms[rid]["neg_err_f"]
            for rid in stage1_rooms
        )
        / total_comfort_w
    )
    space_pos_err = (
        sum(
            comfort_weights[rid] * stage1_rooms[rid]["pos_err_f"]
            for rid in stage1_rooms
        )
        / total_comfort_w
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
            comfort_weight_share=comfort_weights[room_id] / total_comfort_w,
            physical_weight_share=physical_weights[room_id] / total_physical_w,
            degraded=info["degraded"],
            has_occupancy_sensors=info["has_occupancy_sensors"],
            sensors=info["sensors"],
        )

    return SpaceTempSynthesis(
        comfort_temp=round(comfort_temp, 2),
        physical_temp=round(physical_temp, 2),
        temp_confidence_range=temp_confidence_range,
        temp_uncertainty_f=temp_uncertainty_f,
        is_degraded=is_degraded,
        rooms=rooms_out,
    )
