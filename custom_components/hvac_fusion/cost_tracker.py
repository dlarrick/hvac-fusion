"""Pure-Python heating cost, baseline savings, and thermal-mass EMA tracker.

Zero Home Assistant dependencies — accepts plain Python telemetry mappings so
the cost & counterfactual baseline math can eventually be lifted into a shared
library or `hvac-crossover` utilities extra.
"""

from __future__ import annotations

import logging
import math
from datetime import date, datetime
from typing import Any

from hvac_crossover import (
    DualFuelCoordinator,
    FurnaceProducer,
    HvacAction,
    HvacMode,
    HydronicEmitter,
    InverterHeatPumpProducer,
    MiniSplitHead,
    ModulatingBoilerProducer,
    RecoveryMode,
    SharedBoilerRole,
    SpaceCondition,
    SystemTopology,
)

from .const import (
    DEFAULT_CDD_BASE_TEMP_F,
    DEFAULT_HDD_BASE_TEMP_F,
    DEFAULT_HEAT_PUMP_SAFETY_BAND_F,
    DispatchEfficiencyStatus,
    RecoveryRateUnavailableReason,
    RecoverySourceKind,
    parse_finite_float,
)

_LOGGER = logging.getLogger(__name__)

# Fallback plateau overshoot margin above heat_to (°F) when coordinator config unavailable
COST_NOT_CALLING_OVERSHOOT_F = 0.6
# Recent heating call window (minutes) during which an idle space inside the plateau band
# continues smooth steady-state billing across normal thermostat hysteresis off-cycles
COST_RECENT_CALL_LATCH_MINUTES = 45.0
# 15-minute RC time constant for smoothed thermal-mass temperature tracking
COST_MASS_EMA_TAU_HOURS = 0.25


def estimate_emitter_capacity_btu(
    emitter: Any,
    producer: Any,
    outdoor_temp: float,
    room_temp: float,
    load_btu: float,
    plan: Any | None,
    call_minutes: float = 0.0,
) -> float:
    """Estimate active emitter heating output (BTU/h) for capacity-weighted cost blending."""
    if isinstance(emitter, MiniSplitHead) and isinstance(
        producer, InverterHeatPumpProducer
    ):
        prod_nom = getattr(producer, "nominal_btu", 0.0) or 0.0
        prod_cap = producer.max_capacity_at(outdoor_temp)
        scale = (prod_cap / prod_nom) if prod_nom > 0 else 1.0
        return max(1.0, emitter.nominal_btu * max(0.1, scale))
    if isinstance(emitter, HydronicEmitter) and isinstance(
        producer, ModulatingBoilerProducer
    ):
        p_dir = (
            plan.producer_directives.get(producer.id)
            if plan and plan.producer_directives
            else None
        )
        supply_temp = (
            p_dir.estimated_supply_temp_f
            if p_dir and p_dir.estimated_supply_temp_f is not None
            else producer.estimate_supply_temperature(
                active_emitters=[emitter],
                outdoor_temp_f=outdoor_temp,
                call_minutes=call_minutes,
            )
        )
        if emitter.elements:
            q_out = sum(
                el.output_btu_per_hr(
                    avg_water_temp_f=max(room_temp, supply_temp - 5.0),
                    room_temp_f=room_temp,
                )
                for el in emitter.elements
            )
            if q_out > 0:
                return q_out
        return max(1.0, load_btu)
    return max(1.0, load_btu)


def estimate_space_recovery_rates(
    topology: SystemTopology | None,
    outdoor_temp: float | None,
    space_temps: dict[str, float],
    plan: Any | None = None,
    boiler_call_minutes: dict[str, float] | None = None,
    safety_band_f: float = DEFAULT_HEAT_PUMP_SAFETY_BAND_F,
) -> dict[str, dict[str, Any]]:
    """Compute per-space modeled warm-up rates (°F/hr and min/°F) per heating source.

    Uses `Space.estimated_heat_loss_btu_per_hr`, `Space.thermal_capacitance_btu_per_f`,
    and physical emitter capacity estimates so an advisor can compare modeled recovery
    against observed Recorder warm-up slopes and tune `envelope_score`, `thermal_mass`,
    `load_factor`, or `hydronic_elements`.
    """
    if (
        topology is None
        or outdoor_temp is None
        or isinstance(outdoor_temp, bool)
        or not isinstance(outdoor_temp, (int, float))
        or not math.isfinite(outdoor_temp)
    ):
        return {}

    call_mins = boiler_call_minutes or {}
    furnace_space_counts: dict[str, int] = {}
    for sp in topology.spaces:
        seen_furnaces: set[str] = set()
        for em in sp.emitters:
            prod = topology.get_producer(em.producer_id)
            if isinstance(prod, FurnaceProducer) and prod.id not in seen_furnaces:
                seen_furnaces.add(prod.id)
                furnace_space_counts[prod.id] = furnace_space_counts.get(prod.id, 0) + 1

    results: dict[str, dict[str, Any]] = {}
    for space in topology.spaces:
        room_temp = space_temps.get(space.id)
        if (
            room_temp is None
            or isinstance(room_temp, bool)
            or not isinstance(room_temp, (int, float))
            or not math.isfinite(room_temp)
        ):
            continue
        capacitance = space.thermal_capacitance_btu_per_f
        if capacitance <= 0 or not math.isfinite(capacitance):
            continue

        heat_loss = space.estimated_heat_loss_btu_per_hr(room_temp, outdoor_temp)
        source_caps: dict[RecoverySourceKind, float] = {}
        hp_caps_by_odu: dict[str, float] = {}
        uncalibrated_sources: dict[
            RecoverySourceKind, RecoveryRateUnavailableReason
        ] = {}

        for emitter in space.emitters:
            producer = topology.get_producer(emitter.producer_id)
            if producer is None:
                continue

            if isinstance(emitter, MiniSplitHead) and isinstance(
                producer, InverterHeatPumpProducer
            ):
                if getattr(producer, "offline", False):
                    uncalibrated_sources.setdefault(
                        RecoverySourceKind.HEAT_PUMP,
                        RecoveryRateUnavailableReason.PRODUCER_OFFLINE,
                    )
                    continue
                if not producer.is_within_envelope(
                    outdoor_temp, safety_band_f=safety_band_f
                ):
                    uncalibrated_sources.setdefault(
                        RecoverySourceKind.HEAT_PUMP,
                        RecoveryRateUnavailableReason.LOCKED_OUT_BELOW_OPERATING_ENVELOPE,
                    )
                    continue
                cap = estimate_emitter_capacity_btu(
                    emitter=emitter,
                    producer=producer,
                    outdoor_temp=outdoor_temp,
                    room_temp=room_temp,
                    load_btu=heat_loss,
                    plan=plan,
                )
                hp_caps_by_odu[producer.id] = hp_caps_by_odu.get(producer.id, 0.0) + cap
            elif isinstance(emitter, HydronicEmitter):
                if getattr(producer, "offline", False):
                    uncalibrated_sources.setdefault(
                        RecoverySourceKind.BOILER,
                        RecoveryRateUnavailableReason.PRODUCER_OFFLINE,
                    )
                elif space.shared_boiler_role == SharedBoilerRole.SECONDARY:
                    uncalibrated_sources.setdefault(
                        RecoverySourceKind.BOILER,
                        RecoveryRateUnavailableReason.SHARED_BOILER_SECONDARY,
                    )
                elif not isinstance(producer, ModulatingBoilerProducer):
                    uncalibrated_sources.setdefault(
                        RecoverySourceKind.BOILER,
                        RecoveryRateUnavailableReason.NON_MODULATING_BOILER,
                    )
                elif emitter.elements:
                    cap = estimate_emitter_capacity_btu(
                        emitter=emitter,
                        producer=producer,
                        outdoor_temp=outdoor_temp,
                        room_temp=room_temp,
                        load_btu=heat_loss,
                        plan=plan,
                        call_minutes=call_mins.get(producer.id, 0.0),
                    )
                    source_caps[RecoverySourceKind.BOILER] = (
                        source_caps.get(RecoverySourceKind.BOILER, 0.0) + cap
                    )
                else:
                    uncalibrated_sources.setdefault(
                        RecoverySourceKind.BOILER,
                        RecoveryRateUnavailableReason.HYDRONIC_ELEMENTS_NOT_CONFIGURED,
                    )
            elif isinstance(producer, FurnaceProducer):
                if getattr(producer, "offline", False):
                    uncalibrated_sources.setdefault(
                        RecoverySourceKind.FURNACE,
                        RecoveryRateUnavailableReason.PRODUCER_OFFLINE,
                    )
                    continue
                nom = getattr(producer, "nominal_btu", 0.0) or 0.0
                afue = getattr(producer, "rated_afue", 0.80) or 0.80
                share = max(1, furnace_space_counts.get(producer.id, 1))
                if nom > 0:
                    source_caps[RecoverySourceKind.FURNACE] = (
                        source_caps.get(RecoverySourceKind.FURNACE, 0.0)
                        + (nom * afue) / share
                    )

        # Cap per-ODU mini-split head sum at the outdoor unit's actual capacity at outdoor_temp
        if hp_caps_by_odu:
            total_hp_cap = 0.0
            for odu_id, head_sum in hp_caps_by_odu.items():
                odu = topology.get_producer(odu_id)
                if isinstance(odu, InverterHeatPumpProducer):
                    odu_max = odu.max_capacity_at(outdoor_temp)
                    total_hp_cap += min(head_sum, odu_max) if odu_max > 0 else head_sum
                else:
                    total_hp_cap += head_sum
            source_caps[RecoverySourceKind.HEAT_PUMP] = total_hp_cap

        sources_out: dict[str, dict[str, Any]] = {}
        for kind, cap in source_caps.items():
            net_btu = cap - heat_loss
            rate_f_hr = net_btu / capacitance
            sources_out[kind.value] = {
                "capacity_btu_per_hr": round(cap, 1),
                "net_btu_per_hr": round(net_btu, 1),
                "rate_f_per_hr": round(rate_f_hr, 2),
                "min_per_f": round(60.0 / rate_f_hr, 1) if rate_f_hr > 0.05 else None,
            }
        for kind, reason in uncalibrated_sources.items():
            if kind.value not in sources_out:
                sources_out[kind.value] = {
                    "capacity_btu_per_hr": None,
                    "net_btu_per_hr": None,
                    "rate_f_per_hr": None,
                    "min_per_f": None,
                    "note": reason.value,
                }

        if len(source_caps) >= 2:
            combined_cap = sum(source_caps.values())
            combined_net = combined_cap - heat_loss
            combined_rate = combined_net / capacitance
            sources_out[RecoverySourceKind.ALL_SOURCES.value] = {
                "capacity_btu_per_hr": round(combined_cap, 1),
                "net_btu_per_hr": round(combined_net, 1),
                "rate_f_per_hr": round(combined_rate, 2),
                "min_per_f": (
                    round(60.0 / combined_rate, 1) if combined_rate > 0.05 else None
                ),
            }

        results[space.id] = {
            "room_temp_f": round(room_temp, 2),
            "outdoor_temp_f": round(outdoor_temp, 2),
            "heat_loss_btu_per_hr": round(heat_loss, 1),
            "thermal_capacitance_btu_per_f": round(capacitance, 1),
            "sources": sources_out,
        }

    return results


def _empty_cost_estimates(
    *,
    status: DispatchEfficiencyStatus = DispatchEfficiencyStatus.OPTIMIZED,
    reason: str | None = None,
) -> dict[str, Any]:
    """Return a clean unpopulated cost-estimates ledger dict."""
    return {
        "chosen_cost_per_hr": None,
        "optimal_cost_per_hr": None,
        "comfort_overhead_cost_per_hr": None,
        "fossil_fuel_baseline_cost_per_hr": None,
        "heat_pump_baseline_cost_per_hr": None,
        "savings_vs_fossil_fuel_per_hr": None,
        "savings_vs_heat_pump_per_hr": None,
        "gross_savings_vs_fossil_fuel_per_hr": None,
        "gross_savings_vs_heat_pump_per_hr": None,
        "weather_baseline_cost_per_hr": None,
        "schedule_savings_per_hr": None,
        "spaces": {},
        "total_heat_loss_btu_per_hr": None,
        "dispatch_status": status.value,
        "dispatch_overhead_reason": reason,
    }


def _classify_overhead_reason(space: Any, s_dir: Any, plan: Any, is_rapid: bool) -> str:
    """Classify why a space incurred dispatch comfort overhead."""
    if is_rapid:
        return f"Rapid recovery ({space.name})"
    if s_dir and "freeze" in str(getattr(s_dir, "explanation", "") or "").lower():
        return f"Freeze protection ({space.name})"
    if s_dir and s_dir.supplemental_active:
        return f"Capacity shortfall supplementation ({space.name})"
    if space.shared_boiler_role == SharedBoilerRole.SECONDARY:
        return f"Shared boiler zone ({space.name})"
    expl_list = (
        plan.diagnostics.explanations
        if (plan and plan.diagnostics and plan.diagnostics.explanations)
        else []
    )
    space_name_l = space.name.lower()
    space_expls = [ex.lower() for ex in expl_list if space_name_l in ex.lower()]
    if any("shortfall" in ex for ex in space_expls):
        return f"Capacity shortfall ({space.name})"
    if any("shared" in ex and "zone" in ex for ex in space_expls):
        return f"Shared boiler zone ({space.name})"
    if any("mode" in ex and ("lock" in ex or "odu" in ex) for ex in space_expls):
        return f"ODU mode lock ({space.name})"
    return f"Dispatch constraint ({space.name})"


def _compute_steady_weather_baseline_context(
    *,
    topology: SystemTopology,
    outdoor_temp: float,
    hdd_base_temp_f: float,
) -> tuple[dict[str, float], dict[str, float], dict[str, float]]:
    """Compute steady-state per-space loads, ODU load fractions, and zone room temps at `hdd_base_temp_f`."""
    base_loads: dict[str, float] = {}
    odu_loads: dict[str, float] = {}
    room_temps_by_zone: dict[str, float] = {}
    for space in topology.spaces:
        load_btu = space.estimated_heat_loss_btu_per_hr(hdd_base_temp_f, outdoor_temp)
        base_loads[space.id] = max(0.0, float(load_btu))
        hp_emitters = [
            em
            for em in space.emitters
            if isinstance(
                (prod := topology.get_producer(em.producer_id)),
                InverterHeatPumpProducer,
            )
            and not getattr(prod, "offline", False)
        ]
        if hp_emitters and load_btu > 0.0:
            total_nom = sum(
                max(1.0, float(getattr(em, "nominal_btu", 12000.0) or 12000.0))
                for em in hp_emitters
            )
            for em in hp_emitters:
                w = (
                    max(1.0, float(getattr(em, "nominal_btu", 12000.0) or 12000.0))
                    / total_nom
                )
                odu_loads[em.producer_id] = (
                    odu_loads.get(em.producer_id, 0.0) + load_btu * w
                )
        for em in space.emitters:
            z_id = getattr(em, "zone_id", None)
            if z_id:
                room_temps_by_zone[str(z_id)] = hdd_base_temp_f

    odu_load_fractions: dict[str, float] = {}
    for p_id, total_odu_load in odu_loads.items():
        prod = topology.get_producer(p_id)
        if not isinstance(prod, InverterHeatPumpProducer):
            continue
        try:
            cap = float(prod.max_capacity_at(outdoor_temp))
        except Exception:  # noqa: BLE001 - defensive
            cap = float(getattr(prod, "nominal_btu", 0.0) or 0.0)
        if cap > 0.0:
            odu_load_fractions[p_id] = min(1.0, max(0.0, total_odu_load / cap))

    return base_loads, odu_load_fractions, room_temps_by_zone


def _estimate_space_weather_baseline_cost_per_hr(
    *,
    space: Any,
    outdoor_temp: float,
    hdd_base_temp_f: float,
    tariffs: Any,
    topology: SystemTopology,
    coordinator: DualFuelCoordinator,
    steady_odu_load_fractions: dict[str, float] | None = None,
    steady_room_temps_by_zone: dict[str, float] | None = None,
) -> float | None:
    """Estimate steady-state $/hr heating cost for a space held at `hdd_base_temp_f`.

    Uses the space's thermal model (`estimated_heat_loss_btu_per_hr`) and
    `hvac-crossover`'s steady-state part-load `EconomicsEngine` unit costs
    (including steady-state HP load fraction & ODU sharing) so a flat
    `hdd_base_temp_f` schedule tracks `$0.00/h` schedule savings.
    """
    base_load_btu = space.estimated_heat_loss_btu_per_hr(hdd_base_temp_f, outdoor_temp)
    if base_load_btu <= 0.0:
        return 0.0

    economics = getattr(coordinator, "economics", None)
    if economics is None or not hasattr(economics, "rank_space_emitters_by_cost"):
        return None

    coord_cfg = getattr(coordinator, "config", None)
    safety_band = float(
        getattr(
            coord_cfg,
            "heat_pump_min_temp_safety_band_f",
            DEFAULT_HEAT_PUMP_SAFETY_BAND_F,
        )
    )

    # Compute steady-state HP load_fraction for this space at hdd_base_temp_f
    space_hp_cap = 0.0
    for em in space.emitters:
        prod = topology.get_producer(em.producer_id)
        if not isinstance(prod, InverterHeatPumpProducer) or getattr(
            prod, "offline", False
        ):
            continue
        try:
            derate = float(prod.derate_at(outdoor_temp))
            odu_cap = float(prod.max_capacity_at(outdoor_temp))
        except Exception:  # noqa: BLE001 - defensive
            derate = 1.0
            odu_cap = float(getattr(prod, "nominal_btu", 12000.0) or 12000.0)
        head_nom = float(getattr(em, "nominal_btu", 12000.0) or 12000.0)
        space_hp_cap += min(head_nom * max(0.0, derate), max(0.0, odu_cap))
    steady_load_fraction = (
        min(1.0, max(0.0, base_load_btu / space_hp_cap)) if space_hp_cap > 0.0 else None
    )

    telemetry: dict[str, Any] = {}
    if steady_odu_load_fractions:
        telemetry["odu_load_fractions"] = steady_odu_load_fractions
    if steady_room_temps_by_zone:
        telemetry["room_temps_by_zone"] = steady_room_temps_by_zone

    try:
        ranked = economics.rank_space_emitters_by_cost(
            space=space,
            outdoor_temp_f=outdoor_temp,
            tariffs=tariffs,
            topology=topology,
            load_btu=base_load_btu,
            telemetry=telemetry or None,
            part_load=True,
            safety_band_f=safety_band,
            load_fraction=steady_load_fraction,
        )
    except Exception:  # noqa: BLE001 - guard against missing/zero tariffs
        return None

    for emitter, cost_mmbtu, _eff in ranked:
        prod = topology.get_producer(emitter.producer_id)
        if prod is None or getattr(prod, "offline", False):
            continue
        if isinstance(cost_mmbtu, (int, float)) and math.isfinite(float(cost_mmbtu)):
            return (base_load_btu / 1_000_000.0) * float(cost_mmbtu)
    return None


class DegreeDayTracker:
    """Continuous-integration Heating & Cooling Degree Day tracker (weather & indoor).

    Integrates degree-hours / 24 on each evaluation cycle with strictly separate,
    non-negative heating and cooling accumulators (never cancelling simultaneous or
    diurnal heating vs. cooling gradients). Pauses automatically when outdoor
    temperature is unavailable and rolls local-day `today` -> `yesterday` at midnight.
    """

    def __init__(
        self,
        *,
        hdd_base_temp_f: float = DEFAULT_HDD_BASE_TEMP_F,
        cdd_base_temp_f: float = DEFAULT_CDD_BASE_TEMP_F,
    ) -> None:
        self.hdd_base_temp_f: float = float(hdd_base_temp_f)
        self.cdd_base_temp_f: float = float(cdd_base_temp_f)

        self.cumulative_hdd: float = 0.0
        self.cumulative_cdd: float = 0.0
        self.cumulative_indoor_hdd: float = 0.0
        self.cumulative_indoor_cdd: float = 0.0

        self.today_hdd: float = 0.0
        self.today_cdd: float = 0.0
        self.yesterday_hdd: float = 0.0
        self.yesterday_cdd: float = 0.0
        self.today_indoor_hdd: float = 0.0
        self.today_indoor_cdd: float = 0.0
        self.local_date: date | None = None

        self.current_hdd_rate_per_day: float | None = None
        self.current_cdd_rate_per_day: float | None = None
        self.current_indoor_hdd_rate_per_day: float | None = None
        self.current_indoor_cdd_rate_per_day: float | None = None

        self.space_cumulative_indoor_hdd: dict[str, float] = {}
        self.space_cumulative_indoor_cdd: dict[str, float] = {}
        self.space_today_indoor_hdd: dict[str, float] = {}
        self.space_today_indoor_cdd: dict[str, float] = {}
        self.last_eval_utc: datetime | None = None

    def _roll_local_day(self, local_day: date) -> None:
        """Roll today's accumulators into yesterday on local calendar midnight."""
        if self.local_date is None:
            self.local_date = local_day
            return
        if local_day <= self.local_date:
            return
        delta_days = (local_day - self.local_date).days
        if delta_days == 1:
            self.yesterday_hdd = self.today_hdd
            self.yesterday_cdd = self.today_cdd
        else:
            self.yesterday_hdd = 0.0
            self.yesterday_cdd = 0.0
        self.today_hdd = 0.0
        self.today_cdd = 0.0
        self.today_indoor_hdd = 0.0
        self.today_indoor_cdd = 0.0
        self.space_today_indoor_hdd.clear()
        self.space_today_indoor_cdd.clear()
        self.local_date = local_day

    def prune_spaces(self, valid_space_ids: set[str]) -> None:
        """Drop per-space accumulators for removed spaces."""
        for store in (
            self.space_cumulative_indoor_hdd,
            self.space_cumulative_indoor_cdd,
            self.space_today_indoor_hdd,
            self.space_today_indoor_cdd,
        ):
            for s_id in list(store):
                if s_id not in valid_space_ids:
                    store.pop(s_id, None)

    def update(
        self,
        *,
        outdoor_temp: float | None,
        now_utc: datetime,
        local_day: date,
        topology: SystemTopology | None = None,
        physical_temps: dict[str, float] | None = None,
        hdd_base_temp_f: float | None = None,
        cdd_base_temp_f: float | None = None,
    ) -> None:
        """Integrate standard weather and UA-weighted/per-space indoor HDD & CDD."""
        parsed_hdd_base = parse_finite_float(hdd_base_temp_f)
        if parsed_hdd_base is not None:
            self.hdd_base_temp_f = parsed_hdd_base
        parsed_cdd_base = parse_finite_float(cdd_base_temp_f)
        if parsed_cdd_base is not None:
            self.cdd_base_temp_f = parsed_cdd_base

        self._roll_local_day(local_day)

        if topology and topology.spaces:
            self.prune_spaces({sp.id for sp in topology.spaces})

        t_out = parse_finite_float(outdoor_temp)
        if t_out is None:
            self.current_hdd_rate_per_day = None
            self.current_cdd_rate_per_day = None
            self.current_indoor_hdd_rate_per_day = None
            self.current_indoor_cdd_rate_per_day = None
            self.last_eval_utc = now_utc
            return
        dt_hours = (
            min(
                1.0,
                max(
                    0.0,
                    (now_utc - self.last_eval_utc).total_seconds() / 3600.0,
                ),
            )
            if self.last_eval_utc is not None
            else 0.0
        )
        dt_days = dt_hours / 24.0

        hdd_rate = max(0.0, self.hdd_base_temp_f - t_out)
        cdd_rate = max(0.0, t_out - self.cdd_base_temp_f)
        self.current_hdd_rate_per_day = round(hdd_rate, 2)
        self.current_cdd_rate_per_day = round(cdd_rate, 2)

        if dt_days > 0.0:
            d_hdd = hdd_rate * dt_days
            d_cdd = cdd_rate * dt_days
            self.cumulative_hdd += d_hdd
            self.today_hdd += d_hdd
            self.cumulative_cdd += d_cdd
            self.today_cdd += d_cdd

        # Per-space and UA-weighted whole-house measured indoor degree-days.
        # Non-negative clamp is applied per space BEFORE UA weighting so simultaneous
        # heating in one space and cooling in another never cancel out.
        weighted_hdd_sum = 0.0
        weighted_cdd_sum = 0.0
        total_ua = 0.0
        if topology and topology.spaces and physical_temps:
            for space in topology.spaces:
                raw_t_in = physical_temps.get(space.id)
                t_in = parse_finite_float(raw_t_in)
                if t_in is None:
                    continue
                s_hdd_rate = max(0.0, t_in - t_out)
                s_cdd_rate = max(0.0, t_out - t_in)

                # Space.ua_factor already includes floor_area_sqft (BTU/(hr·°F))
                ua_factor = parse_finite_float(getattr(space, "ua_factor", None)) or 0.0
                load_factor = (
                    parse_finite_float(getattr(space, "load_factor", None)) or 1.0
                )
                ua_weight = ua_factor * max(0.0, load_factor)
                if ua_weight <= 0.0:
                    area = (
                        parse_finite_float(getattr(space, "floor_area_sqft", None))
                        or 1.0
                    )
                    ua_weight = max(1.0, area)

                weighted_hdd_sum += s_hdd_rate * ua_weight
                weighted_cdd_sum += s_cdd_rate * ua_weight
                total_ua += ua_weight

                if dt_days > 0.0:
                    self.space_cumulative_indoor_hdd[space.id] = (
                        self.space_cumulative_indoor_hdd.get(space.id, 0.0)
                        + s_hdd_rate * dt_days
                    )
                    self.space_cumulative_indoor_cdd[space.id] = (
                        self.space_cumulative_indoor_cdd.get(space.id, 0.0)
                        + s_cdd_rate * dt_days
                    )
                    self.space_today_indoor_hdd[space.id] = (
                        self.space_today_indoor_hdd.get(space.id, 0.0)
                        + s_hdd_rate * dt_days
                    )
                    self.space_today_indoor_cdd[space.id] = (
                        self.space_today_indoor_cdd.get(space.id, 0.0)
                        + s_cdd_rate * dt_days
                    )

        if total_ua > 0.0:
            house_in_hdd_rate = weighted_hdd_sum / total_ua
            house_in_cdd_rate = weighted_cdd_sum / total_ua
            self.current_indoor_hdd_rate_per_day = round(house_in_hdd_rate, 2)
            self.current_indoor_cdd_rate_per_day = round(house_in_cdd_rate, 2)
            if dt_days > 0.0:
                self.cumulative_indoor_hdd += house_in_hdd_rate * dt_days
                self.today_indoor_hdd += house_in_hdd_rate * dt_days
                self.cumulative_indoor_cdd += house_in_cdd_rate * dt_days
                self.today_indoor_cdd += house_in_cdd_rate * dt_days
        else:
            self.current_indoor_hdd_rate_per_day = None
            self.current_indoor_cdd_rate_per_day = None

        self.last_eval_utc = now_utc

    def to_summary_dict(self) -> dict[str, Any]:
        """Return JSON-serializable summary for HA diagnostics and MCP snapshots."""
        all_spaces = sorted(
            set(self.space_cumulative_indoor_hdd)
            | set(self.space_cumulative_indoor_cdd)
        )
        return {
            "hdd_base_temp_f": self.hdd_base_temp_f,
            "cdd_base_temp_f": self.cdd_base_temp_f,
            "local_date": self.local_date.isoformat() if self.local_date else None,
            "hdd": {
                "cumulative": round(self.cumulative_hdd, 3),
                "today": round(self.today_hdd, 3),
                "yesterday": round(self.yesterday_hdd, 3),
                "current_rate_per_day": self.current_hdd_rate_per_day,
                "indoor_cumulative": round(self.cumulative_indoor_hdd, 3),
                "indoor_today": round(self.today_indoor_hdd, 3),
            },
            "cdd": {
                "cumulative": round(self.cumulative_cdd, 3),
                "today": round(self.today_cdd, 3),
                "yesterday": round(self.yesterday_cdd, 3),
                "current_rate_per_day": self.current_cdd_rate_per_day,
                "indoor_cumulative": round(self.cumulative_indoor_cdd, 3),
                "indoor_today": round(self.today_indoor_cdd, 3),
            },
            "spaces": {
                s_id: {
                    "indoor_hdd": round(
                        self.space_cumulative_indoor_hdd.get(s_id, 0.0), 3
                    ),
                    "today_indoor_hdd": round(
                        self.space_today_indoor_hdd.get(s_id, 0.0), 3
                    ),
                    "indoor_cdd": round(
                        self.space_cumulative_indoor_cdd.get(s_id, 0.0), 3
                    ),
                    "today_indoor_cdd": round(
                        self.space_today_indoor_cdd.get(s_id, 0.0), 3
                    ),
                }
                for s_id in all_spaces
            },
        }


class CostTracker:
    """Tracks instantaneous $/hr heating cost, counterfactual baselines, and cumulative totals."""

    def __init__(self) -> None:
        self.cost_estimates: dict[str, Any] = _empty_cost_estimates()
        self.cumulative_estimated_cost: float = 0.0
        self.cumulative_optimal_heating_cost: float = 0.0
        self.cumulative_comfort_overhead_cost: float = 0.0
        self.cumulative_fossil_fuel_baseline_cost: float = 0.0
        self.cumulative_heat_pump_baseline_cost: float = 0.0
        self.cumulative_savings_vs_fossil_fuel: float = 0.0
        self.cumulative_savings_vs_heat_pump: float = 0.0
        self.cumulative_gross_savings_vs_fossil_fuel: float = 0.0
        self.cumulative_gross_savings_vs_heat_pump: float = 0.0
        self.cumulative_weather_baseline_cost: float = 0.0
        self.cumulative_schedule_savings: float = 0.0
        self.cumulative_space_cost: dict[str, float] = {}
        self.cumulative_space_weather_baseline_cost: dict[str, float] = {}
        self.cumulative_space_schedule_savings: dict[str, float] = {}
        self.last_cost_eval_utc: datetime | None = None
        self.space_mass_temps: dict[str, float] = {}
        self.last_heating_call_utc: dict[str, datetime] = {}

    def update(
        self,
        *,
        topology: SystemTopology,
        coordinator: DualFuelCoordinator,
        plan: Any,
        outdoor_temp: float | None,
        space_conditions: dict[str, SpaceCondition],
        now_utc: datetime,
        control_enabled: bool,
        space_disabled_for_heating: set[str],
        emitter_heating_telemetry: dict[str, bool | None],
        physical_temps: dict[str, float] | None = None,
        tariffs: Any | None = None,
        hdd_base_temp_f: float = DEFAULT_HDD_BASE_TEMP_F,
    ) -> None:
        """Compute instantaneous $/hr heating cost and baseline savings, and integrate totals."""
        if not topology.spaces:
            return

        if outdoor_temp is None:
            # Pause rate computation and cumulative integration while outdoor temp is unavailable
            # so TOTAL_INCREASING sensors are never polluted with fabricated heat-loss estimates.
            self.cost_estimates = _empty_cost_estimates(
                status=DispatchEfficiencyStatus.SUBOPTIMAL,
                reason="Outdoor temperature unavailable; cost integration paused",
            )
            self.last_cost_eval_utc = now_utc
            return

        dt_hours = (
            min(
                1.0,
                max(
                    0.0,
                    (now_utc - self.last_cost_eval_utc).total_seconds() / 3600.0,
                ),
            )
            if self.last_cost_eval_utc is not None
            else 0.0
        )

        total_heat_loss_btu = 0.0
        total_chosen_hr = 0.0
        total_optimal_hr = 0.0
        total_overhead_hr = 0.0
        has_chosen = False
        total_boiler_hr = 0.0
        total_chosen_with_boiler = 0.0
        has_boiler_baseline = False
        total_hp_hr = 0.0
        total_chosen_with_hp = 0.0
        has_hp_baseline = False
        total_weather_base_hr = 0.0
        total_chosen_with_weather_base = 0.0
        has_weather_baseline = False
        per_space_rates: dict[str, dict[str, float | None]] = {}
        any_rapid_recovery = False
        overhead_reasons: list[str] = []

        deadband_buf = getattr(coordinator.config, "deadband_maintenance_buffer_f", 0.5)
        overshoot_margin = (
            float(deadband_buf) + 0.1
            if isinstance(deadband_buf, int | float)
            and not isinstance(deadband_buf, bool)
            else COST_NOT_CALLING_OVERSHOOT_F
        )

        # Authoritative per-space $/MMBtu unit rates emitted by hvac-crossover's joint solver
        diag = plan.diagnostics if plan else None
        space_costs_map: dict[str, float] = (
            diag.space_costs_per_mmbtu
            if (diag and getattr(diag, "space_costs_per_mmbtu", None))
            else {}
        )
        space_optimal_map: dict[str, float] = (
            diag.space_optimal_costs_per_mmbtu
            if (diag and getattr(diag, "space_optimal_costs_per_mmbtu", None))
            else {}
        )
        space_fossil_map: dict[str, float] = (
            diag.space_fossil_baseline_costs_per_mmbtu
            if (diag and getattr(diag, "space_fossil_baseline_costs_per_mmbtu", None))
            else {}
        )
        space_hp_map: dict[str, float] = (
            diag.space_hp_baseline_costs_per_mmbtu
            if (diag and getattr(diag, "space_hp_baseline_costs_per_mmbtu", None))
            else {}
        )

        steady_odu_lfs: dict[str, float] | None = None
        steady_room_temps_by_zone: dict[str, float] | None = None
        if tariffs is not None:
            _, steady_odu_lfs, steady_room_temps_by_zone = (
                _compute_steady_weather_baseline_context(
                    topology=topology,
                    outdoor_temp=outdoor_temp,
                    hdd_base_temp_f=hdd_base_temp_f,
                )
            )

        for space in topology.spaces:
            cond = space_conditions.get(space.id)
            if cond is None:
                continue

            # Continuously track smoothed thermal-mass temperature (15-min EMA)
            # using occupancy-independent `physical_temp` when available so room-to-room
            # occupancy shifts never create phantom thermal-mass BTU spikes.
            phys_temp = (
                physical_temps.get(space.id, cond.current_temp)
                if physical_temps
                else cond.current_temp
            )
            prev_mass_temp = self.space_mass_temps.get(space.id)
            if prev_mass_temp is None or dt_hours <= 0.0:
                new_mass_temp = phys_temp
                dt_mass = 0.0
            else:
                alpha = min(1.0, dt_hours / COST_MASS_EMA_TAU_HOURS)
                new_mass_temp = prev_mass_temp + alpha * (phys_temp - prev_mass_temp)
                dt_mass = new_mass_temp - prev_mass_temp
            self.space_mass_temps[space.id] = new_mass_temp

            s_dir = plan.space_directives.get(space.id) if plan else None
            is_freeze_active = bool(
                s_dir is not None
                and s_dir.hvac_mode == HvacMode.HEAT
                and s_dir.action == HvacAction.HEATING
                and "freeze" in str(getattr(s_dir, "explanation", "") or "").lower()
            )
            effective_heat_to = (
                cond.comfort.heat_to
                if cond.comfort.heat_to is not None
                else (s_dir.target_temp if is_freeze_active and s_dir else None)
            )

            # Classify available online producers so zero-load spaces still report $0.00/hr rather than unknown
            space_has_hp = False
            space_has_fuel = False
            for emitter in space.emitters:
                producer = topology.get_producer(emitter.producer_id)
                if producer is None or getattr(producer, "offline", False):
                    continue
                if isinstance(producer, InverterHeatPumpProducer):
                    space_has_hp = True
                else:
                    space_has_fuel = True

            if not space_has_hp and not space_has_fuel:
                continue

            space_weather_base_hr: float | None = None
            if tariffs is not None:
                space_weather_base_hr = _estimate_space_weather_baseline_cost_per_hr(
                    space=space,
                    outdoor_temp=outdoor_temp,
                    hdd_base_temp_f=hdd_base_temp_f,
                    tariffs=tariffs,
                    topology=topology,
                    coordinator=coordinator,
                    steady_odu_load_fractions=steady_odu_lfs,
                    steady_room_temps_by_zone=steady_room_temps_by_zone,
                )

            space_chosen_hr: float | None = None
            heating_disabled = (
                (cond.window_open and not is_freeze_active)
                or effective_heat_to is None
                or space.id in space_disabled_for_heating
                or (
                    s_dir is not None
                    and s_dir.hvac_mode in (HvacMode.COOL, HvacMode.OFF)
                )
            )
            if heating_disabled:
                self.last_heating_call_utc.pop(space.id, None)
                has_chosen = True
                if space_has_fuel:
                    has_boiler_baseline = True
                if space_has_hp:
                    has_hp_baseline = True
                space_chosen_hr = 0.0
            else:
                # Determine whether space is actively calling for heat:
                # - Accept positive physical HEATING/PREHEATING from any emitter in the space.
                # - Only trust a negative (idle/off) physical verdict when ALL active emitters
                #   (or all emitters in dry-run shadow mode) expose live hvac_action telemetry.
                # - Otherwise fall back to plan action == HEATING and current_temp <= effective_heat_to.
                active_ids_check = (
                    set(s_dir.active_delivery_unit_ids)
                    if (
                        control_enabled
                        and s_dir is not None
                        and s_dir.active_delivery_unit_ids
                    )
                    else {em.id for em in space.emitters}
                )
                active_total_count = 0
                telemetry_active_count = 0
                phys_calling_heat = False
                for emitter in space.emitters:
                    is_active_em = emitter.id in active_ids_check
                    if is_active_em:
                        active_total_count += 1
                    telem = emitter_heating_telemetry.get(emitter.id)
                    if telem is not None:
                        if is_active_em:
                            telemetry_active_count += 1
                        if telem is True:
                            phys_calling_heat = True
                all_active_have_telemetry = (
                    active_total_count > 0
                    and telemetry_active_count == active_total_count
                )
                plan_calling_heat = bool(
                    s_dir is not None
                    and s_dir.action == HvacAction.HEATING
                    and cond.current_temp <= effective_heat_to
                )
                if phys_calling_heat:
                    is_calling_heat = True
                elif all_active_have_telemetry:
                    is_calling_heat = False
                else:
                    is_calling_heat = plan_calling_heat
                if is_calling_heat:
                    self.last_heating_call_utc[space.id] = now_utc

                # Gate passive overnight coast-down and passively overshooting rooms to $0.00/hr,
                # while keeping smooth steady-state plateau billing across normal thermostat off-cycles
                # and non-telemetry modulating inverters holding steady slightly above setpoint.
                within_plateau_band = (
                    cond.current_temp < effective_heat_to + overshoot_margin
                )
                last_call = self.last_heating_call_utc.get(space.id)
                recently_called = last_call is not None and (
                    now_utc - last_call
                ).total_seconds() <= (COST_RECENT_CALL_LATCH_MINUTES * 60.0)
                mass_rate_f_per_hr = (dt_mass / dt_hours) if dt_hours > 0.0 else 0.0
                is_startup_plateau = (
                    last_call is None and within_plateau_band and dt_mass >= 0.0
                )
                is_non_telemetry_holding_plateau = (
                    not all_active_have_telemetry
                    and within_plateau_band
                    and mass_rate_f_per_hr >= -0.25
                )
                should_bill = is_calling_heat or (
                    within_plateau_band
                    and (
                        recently_called
                        or is_startup_plateau
                        or is_non_telemetry_holding_plateau
                    )
                )

                if not should_bill:
                    load_btu = 0.0
                else:
                    load_btu = space.estimated_heat_loss_btu_per_hr(
                        effective_heat_to, outdoor_temp
                    )
                    # Add thermal-mass pull-up energy when actively warming toward setpoint
                    if (
                        dt_hours > 0.0
                        and dt_mass > 0.0
                        and cond.current_temp < effective_heat_to + 1.0
                    ):
                        load_btu += space.thermal_capacitance_btu_per_f * (
                            dt_mass / dt_hours
                        )

                if load_btu <= 0.0:
                    has_chosen = True
                    if space_has_fuel:
                        has_boiler_baseline = True
                    if space_has_hp:
                        has_hp_baseline = True
                    space_chosen_hr = 0.0
                else:
                    chosen_mmbtu = space_costs_map.get(space.id)
                    if chosen_mmbtu is not None:
                        total_heat_loss_btu += load_btu
                        mmbtu_hr = load_btu / 1_000_000.0
                        optimal_mmbtu = space_optimal_map.get(space.id, chosen_mmbtu)

                        chosen_hr = mmbtu_hr * chosen_mmbtu
                        optimal_hr = min(chosen_hr, mmbtu_hr * optimal_mmbtu)
                        overhead_hr = max(0.0, chosen_hr - optimal_hr)

                        total_chosen_hr += chosen_hr
                        total_optimal_hr += optimal_hr
                        total_overhead_hr += overhead_hr
                        has_chosen = True
                        space_chosen_hr = chosen_hr

                        is_rapid = bool(
                            s_dir
                            and s_dir.recovery_mode == RecoveryMode.RAPID_ALL_SOURCES
                        )
                        if is_rapid:
                            any_rapid_recovery = True

                        if overhead_hr >= 0.0005:
                            overhead_reasons.append(
                                _classify_overhead_reason(space, s_dir, plan, is_rapid)
                            )
                        elif is_rapid:
                            overhead_reasons.append(f"Rapid recovery ({space.name})")

                        fuel_baseline_mmbtu = space_fossil_map.get(space.id)
                        if fuel_baseline_mmbtu is not None:
                            total_boiler_hr += mmbtu_hr * fuel_baseline_mmbtu
                            total_chosen_with_boiler += chosen_hr
                            has_boiler_baseline = True

                        hp_baseline_mmbtu = space_hp_map.get(space.id)
                        if hp_baseline_mmbtu is not None:
                            total_hp_hr += mmbtu_hr * hp_baseline_mmbtu
                            total_chosen_with_hp += chosen_hr
                            has_hp_baseline = True
                    elif s_dir is not None and s_dir.action == HvacAction.OFF:
                        # All heating emitters locked out or offline -> $0.00/hr actual spend
                        has_chosen = True
                        space_chosen_hr = 0.0

            if space_chosen_hr is not None:
                space_entry: dict[str, float | None] = {
                    "cost_per_hr": round(space_chosen_hr, 4),
                }
                if dt_hours > 0.0:
                    self.cumulative_space_cost[space.id] = (
                        self.cumulative_space_cost.get(space.id, 0.0)
                        + space_chosen_hr * dt_hours
                    )
                if space_weather_base_hr is not None:
                    space_sched_savings_hr = space_weather_base_hr - space_chosen_hr
                    total_weather_base_hr += space_weather_base_hr
                    total_chosen_with_weather_base += space_chosen_hr
                    has_weather_baseline = True
                    space_entry["weather_baseline_cost_per_hr"] = round(
                        space_weather_base_hr, 4
                    )
                    space_entry["schedule_savings_per_hr"] = round(
                        space_sched_savings_hr, 4
                    )
                    if dt_hours > 0.0:
                        self.cumulative_space_weather_baseline_cost[space.id] = (
                            self.cumulative_space_weather_baseline_cost.get(
                                space.id, 0.0
                            )
                            + space_weather_base_hr * dt_hours
                        )
                        self.cumulative_space_schedule_savings[space.id] = (
                            self.cumulative_space_schedule_savings.get(space.id, 0.0)
                            + space_sched_savings_hr * dt_hours
                        )
                per_space_rates[space.id] = space_entry

        savings_boiler_hr = (
            (total_boiler_hr - total_chosen_with_boiler)
            if has_boiler_baseline
            else None
        )
        savings_hp_hr = (
            (total_hp_hr - total_chosen_with_hp) if has_hp_baseline else None
        )
        gross_savings_boiler_hr = (
            max(0.0, savings_boiler_hr) if savings_boiler_hr is not None else None
        )
        gross_savings_hp_hr = (
            max(0.0, savings_hp_hr) if savings_hp_hr is not None else None
        )
        schedule_savings_hr = (
            (total_weather_base_hr - total_chosen_with_weather_base)
            if has_weather_baseline
            else None
        )

        if any_rapid_recovery:
            dispatch_status = DispatchEfficiencyStatus.RAPID_RECOVERY
        elif total_overhead_hr >= 0.0005:
            dispatch_status = DispatchEfficiencyStatus.SUBOPTIMAL
            if not overhead_reasons:
                overhead_reasons.append("Dispatch constraint")
        else:
            dispatch_status = DispatchEfficiencyStatus.OPTIMIZED

        dispatch_overhead_reason = (
            "; ".join(dict.fromkeys(overhead_reasons)) if overhead_reasons else None
        )

        self.cost_estimates = {
            "chosen_cost_per_hr": round(total_chosen_hr, 4) if has_chosen else None,
            "optimal_cost_per_hr": round(total_optimal_hr, 4) if has_chosen else None,
            "comfort_overhead_cost_per_hr": (
                round(total_overhead_hr, 4) if has_chosen else None
            ),
            "fossil_fuel_baseline_cost_per_hr": (
                round(total_boiler_hr, 4) if has_boiler_baseline else None
            ),
            "heat_pump_baseline_cost_per_hr": (
                round(total_hp_hr, 4) if has_hp_baseline else None
            ),
            "savings_vs_fossil_fuel_per_hr": (
                round(savings_boiler_hr, 4) if savings_boiler_hr is not None else None
            ),
            "savings_vs_heat_pump_per_hr": (
                round(savings_hp_hr, 4) if savings_hp_hr is not None else None
            ),
            "gross_savings_vs_fossil_fuel_per_hr": (
                round(gross_savings_boiler_hr, 4)
                if gross_savings_boiler_hr is not None
                else None
            ),
            "gross_savings_vs_heat_pump_per_hr": (
                round(gross_savings_hp_hr, 4)
                if gross_savings_hp_hr is not None
                else None
            ),
            "weather_baseline_cost_per_hr": (
                round(total_weather_base_hr, 4) if has_weather_baseline else None
            ),
            "schedule_savings_per_hr": (
                round(schedule_savings_hr, 4)
                if schedule_savings_hr is not None
                else None
            ),
            "spaces": per_space_rates,
            "total_heat_loss_btu_per_hr": round(total_heat_loss_btu, 1),
            "dispatch_status": dispatch_status.value,
            "dispatch_overhead_reason": dispatch_overhead_reason,
        }

        if dt_hours > 0.0:
            if has_chosen:
                self.cumulative_estimated_cost += total_chosen_hr * dt_hours
                self.cumulative_optimal_heating_cost += total_optimal_hr * dt_hours
                self.cumulative_comfort_overhead_cost += total_overhead_hr * dt_hours
            if has_boiler_baseline:
                self.cumulative_fossil_fuel_baseline_cost += total_boiler_hr * dt_hours
            if has_hp_baseline:
                self.cumulative_heat_pump_baseline_cost += total_hp_hr * dt_hours
            if savings_boiler_hr is not None:
                self.cumulative_savings_vs_fossil_fuel += savings_boiler_hr * dt_hours
            if savings_hp_hr is not None:
                self.cumulative_savings_vs_heat_pump += savings_hp_hr * dt_hours
            if gross_savings_boiler_hr is not None:
                self.cumulative_gross_savings_vs_fossil_fuel += (
                    gross_savings_boiler_hr * dt_hours
                )
            if gross_savings_hp_hr is not None:
                self.cumulative_gross_savings_vs_heat_pump += (
                    gross_savings_hp_hr * dt_hours
                )
            if has_weather_baseline:
                self.cumulative_weather_baseline_cost += (
                    total_weather_base_hr * dt_hours
                )
            if schedule_savings_hr is not None:
                self.cumulative_schedule_savings += schedule_savings_hr * dt_hours
        self.last_cost_eval_utc = now_utc
