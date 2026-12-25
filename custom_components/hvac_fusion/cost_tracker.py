"""Pure-Python heating cost, baseline savings, and thermal-mass EMA tracker.

Zero Home Assistant dependencies — accepts plain Python telemetry mappings so
the cost & counterfactual baseline math can eventually be lifted into a shared
library or `hvac-crossover` utilities extra.
"""

from __future__ import annotations

import logging
import math
from datetime import datetime
from typing import Any

from hvac_crossover import (
    DualFuelCoordinator,
    FuelType,
    FurnaceProducer,
    HvacAction,
    HvacMode,
    HydronicEmitter,
    InverterHeatPumpProducer,
    MiniSplitHead,
    ModulatingBoilerProducer,
    RecoveryMode,
    SharedBoilerRole,
    Space,
    SpaceCondition,
    SystemTopology,
    TariffSchedule,
)

from .const import (
    DEFAULT_HEAT_PUMP_SAFETY_BAND_F,
    DispatchEfficiencyStatus,
    RecoveryRateUnavailableReason,
    RecoverySourceKind,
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
                if space.shared_boiler_role == SharedBoilerRole.SECONDARY:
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


class CostTracker:
    """Tracks instantaneous $/hr heating cost, counterfactual baselines, and cumulative totals."""

    def __init__(self) -> None:
        self.cost_estimates: dict[str, Any] = {
            "chosen_cost_per_hr": None,
            "optimal_cost_per_hr": None,
            "comfort_overhead_cost_per_hr": None,
            "fossil_fuel_baseline_cost_per_hr": None,
            "heat_pump_baseline_cost_per_hr": None,
            "savings_vs_fossil_fuel_per_hr": None,
            "savings_vs_heat_pump_per_hr": None,
            "gross_savings_vs_fossil_fuel_per_hr": None,
            "gross_savings_vs_heat_pump_per_hr": None,
            "total_heat_loss_btu_per_hr": None,
            "dispatch_status": DispatchEfficiencyStatus.OPTIMIZED.value,
            "dispatch_overhead_reason": None,
        }
        self.cumulative_estimated_cost: float = 0.0
        self.cumulative_optimal_heating_cost: float = 0.0
        self.cumulative_comfort_overhead_cost: float = 0.0
        self.cumulative_fossil_fuel_baseline_cost: float = 0.0
        self.cumulative_heat_pump_baseline_cost: float = 0.0
        self.cumulative_savings_vs_fossil_fuel: float = 0.0
        self.cumulative_savings_vs_heat_pump: float = 0.0
        self.cumulative_gross_savings_vs_fossil_fuel: float = 0.0
        self.cumulative_gross_savings_vs_heat_pump: float = 0.0
        self.last_cost_eval_utc: datetime | None = None
        self.space_mass_temps: dict[str, float] = {}
        self.last_heating_call_utc: dict[str, datetime] = {}

    def update(
        self,
        *,
        topology: SystemTopology,
        coordinator: DualFuelCoordinator,
        tariffs: TariffSchedule,
        plan: Any,
        outdoor_temp: float | None,
        space_conditions: dict[str, SpaceCondition],
        now_utc: datetime,
        control_enabled: bool,
        boiler_call_minutes: dict[str, float],
        space_disabled_for_heating: set[str],
        emitter_heating_telemetry: dict[str, bool | None],
        physical_temps: dict[str, float] | None = None,
    ) -> None:
        """Compute instantaneous $/hr heating cost and baseline savings, and integrate totals."""
        if not topology.spaces:
            return

        if outdoor_temp is None:
            # Pause rate computation and cumulative integration while outdoor temp is unavailable
            # so TOTAL_INCREASING sensors are never polluted with fabricated heat-loss estimates.
            self.cost_estimates = {
                "chosen_cost_per_hr": None,
                "optimal_cost_per_hr": None,
                "comfort_overhead_cost_per_hr": None,
                "fossil_fuel_baseline_cost_per_hr": None,
                "heat_pump_baseline_cost_per_hr": None,
                "savings_vs_fossil_fuel_per_hr": None,
                "savings_vs_heat_pump_per_hr": None,
                "gross_savings_vs_fossil_fuel_per_hr": None,
                "gross_savings_vs_heat_pump_per_hr": None,
                "total_heat_loss_btu_per_hr": None,
                "dispatch_status": DispatchEfficiencyStatus.SUBOPTIMAL.value,
                "dispatch_overhead_reason": "Outdoor temperature unavailable; cost integration paused",
            }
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
        any_rapid_recovery = False
        overhead_reasons: list[str] = []

        safety_band = coordinator.config.heat_pump_min_temp_safety_band_f
        deadband_buf = getattr(coordinator.config, "deadband_maintenance_buffer_f", 0.5)
        overshoot_margin = (
            float(deadband_buf) + 0.1
            if isinstance(deadband_buf, int | float)
            and not isinstance(deadband_buf, bool)
            else COST_NOT_CALLING_OVERSHOOT_F
        )
        hp_load_fractions = (
            plan.diagnostics.space_hp_load_fractions
            if (plan and plan.diagnostics and plan.diagnostics.space_hp_load_fractions)
            else {}
        )
        odu_load_fractions = (
            plan.diagnostics.odu_load_fractions
            if (
                plan
                and plan.diagnostics
                and getattr(plan.diagnostics, "odu_load_fractions", None)
            )
            else {}
        )

        # Precompute average room temperature per boiler zone and canonical zone emitters
        zone_temp_samples: dict[str, list[float]] = {}
        zone_primary_emitters: dict[tuple[str, str], list[HydronicEmitter]] = {}
        for space in topology.spaces:
            cond = space_conditions.get(space.id)
            phys_sample = (
                physical_temps.get(space.id, cond.current_temp)
                if (cond is not None and physical_temps)
                else (cond.current_temp if cond is not None else None)
            )
            for emitter in space.emitters:
                if isinstance(emitter, HydronicEmitter):
                    if phys_sample is not None:
                        zone_temp_samples.setdefault(emitter.zone_id, []).append(
                            phys_sample
                        )
                    if (
                        emitter.elements
                        or space.shared_boiler_role != SharedBoilerRole.SECONDARY
                    ):
                        zone_primary_emitters.setdefault(
                            (emitter.producer_id, emitter.zone_id), []
                        ).append(emitter)
        room_temps_by_zone: dict[str, float] = {
            z: sum(vals) / len(vals) for z, vals in zone_temp_samples.items() if vals
        }

        # Pass 1: compute per-space heating load and collect counterfactual whole-house loads
        space_loads: list[tuple[Space, SpaceCondition, float, bool, bool]] = []
        calling_zones_by_boiler: dict[str, set[str]] = {}
        baseline_load_by_fuel_producer: dict[str, float] = {}
        baseline_odu_loads_btu: dict[str, float] = {}
        dispatched_odu_loads_btu: dict[str, float] = {}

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

            if cond.window_open or cond.comfort.heat_to is None:
                self.last_heating_call_utc.pop(space.id, None)
                continue

            if space.id in space_disabled_for_heating:
                self.last_heating_call_utc.pop(space.id, None)
                continue

            s_dir_check = plan.space_directives.get(space.id) if plan else None
            if s_dir_check is not None and s_dir_check.hvac_mode in (
                HvacMode.COOL,
                HvacMode.OFF,
            ):
                self.last_heating_call_utc.pop(space.id, None)
                continue

            # Classify available producers so zero-load spaces still report $0.00/hr rather than unknown
            space_has_hp = False
            space_has_fuel = False
            for emitter in space.emitters:
                producer = topology.get_producer(emitter.producer_id)
                if producer is None:
                    continue
                if isinstance(producer, InverterHeatPumpProducer):
                    space_has_hp = True
                else:
                    space_has_fuel = True

            if not space_has_hp and not space_has_fuel:
                continue

            # Determine whether space is actively calling for heat:
            # - Accept positive physical HEATING/PREHEATING from any emitter in the space.
            # - Only trust a negative (idle/off) physical verdict when ALL active emitters
            #   (or all emitters in dry-run shadow mode) expose live hvac_action telemetry.
            # - Otherwise fall back to plan action == HEATING and current_temp <= heat_to.
            active_ids_check = (
                set(s_dir_check.active_delivery_unit_ids)
                if (
                    control_enabled
                    and s_dir_check is not None
                    and s_dir_check.active_delivery_unit_ids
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
                active_total_count > 0 and telemetry_active_count == active_total_count
            )
            plan_calling_heat = bool(
                s_dir_check is not None
                and s_dir_check.action == HvacAction.HEATING
                and cond.current_temp <= cond.comfort.heat_to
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
                cond.current_temp < cond.comfort.heat_to + overshoot_margin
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
                    cond.comfort.heat_to, outdoor_temp
                )
                # Add thermal-mass pull-up energy when actively warming toward setpoint
                if (
                    dt_hours > 0.0
                    and dt_mass > 0.0
                    and cond.current_temp < cond.comfort.heat_to + 1.0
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
                continue

            space_loads.append((space, cond, load_btu, space_has_hp, space_has_fuel))
            fuel_prods_seen: set[str] = set()
            hp_emitters_in_space: list[Any] = []
            for emitter in space.emitters:
                prod = topology.get_producer(emitter.producer_id)
                if prod is None:
                    continue
                if isinstance(prod, InverterHeatPumpProducer):
                    if prod.is_within_envelope(outdoor_temp, safety_band_f=safety_band):
                        hp_emitters_in_space.append(emitter)
                else:
                    if isinstance(emitter, HydronicEmitter):
                        calling_zones_by_boiler.setdefault(
                            emitter.producer_id, set()
                        ).add(emitter.zone_id)
                    if emitter.producer_id not in fuel_prods_seen:
                        fuel_prods_seen.add(emitter.producer_id)
                        baseline_load_by_fuel_producer[emitter.producer_id] = (
                            baseline_load_by_fuel_producer.get(emitter.producer_id, 0.0)
                            + load_btu
                        )
            if hp_emitters_in_space:
                tot_nom = sum(
                    max(1.0, getattr(em, "nominal_btu", 12000.0))
                    for em in hp_emitters_in_space
                )
                for em in hp_emitters_in_space:
                    head_nom = max(1.0, getattr(em, "nominal_btu", 12000.0))
                    head_load = min(load_btu * (head_nom / tot_nom), head_nom)
                    baseline_odu_loads_btu[em.producer_id] = (
                        baseline_odu_loads_btu.get(em.producer_id, 0.0) + head_load
                    )
                if s_dir_check is not None and s_dir_check.active_delivery_unit_ids:
                    active_hp_ems = [
                        em
                        for em in hp_emitters_in_space
                        if em.id in s_dir_check.active_delivery_unit_ids
                    ]
                    if active_hp_ems:
                        act_tot_nom = sum(
                            max(1.0, getattr(em, "nominal_btu", 12000.0))
                            for em in active_hp_ems
                        )
                        for em in active_hp_ems:
                            head_nom = max(1.0, getattr(em, "nominal_btu", 12000.0))
                            head_load = min(
                                load_btu * (head_nom / act_tot_nom), head_nom
                            )
                            dispatched_odu_loads_btu[em.producer_id] = (
                                dispatched_odu_loads_btu.get(em.producer_id, 0.0)
                                + head_load
                            )

        # Whole-house counterfactual & dispatched ODU load fractions on the same space_loads basis
        baseline_odu_load_fractions: dict[str, float] = {}
        for prod_id, tot_odu_load in baseline_odu_loads_btu.items():
            prod = topology.get_producer(prod_id)
            if isinstance(prod, InverterHeatPumpProducer):
                odu_cap = prod.max_capacity_at(outdoor_temp)
                if odu_cap > 0:
                    baseline_odu_load_fractions[prod_id] = round(
                        min(1.0, tot_odu_load / odu_cap), 3
                    )

        dispatched_odu_load_fractions: dict[str, float] = {}
        for prod_id, disp_odu_load in dispatched_odu_loads_btu.items():
            prod = topology.get_producer(prod_id)
            if isinstance(prod, InverterHeatPumpProducer):
                odu_cap = prod.max_capacity_at(outdoor_temp)
                if odu_cap > 0:
                    dispatched_odu_load_fractions[prod_id] = round(
                        min(1.0, disp_odu_load / odu_cap), 3
                    )
        effective_dispatched_odu_lfs = (
            dispatched_odu_load_fractions
            if dispatched_odu_load_fractions or plan is not None
            else odu_load_fractions
        )

        # Build whole-house counterfactual boiler emitter lists for each modulating boiler
        baseline_emitters_by_boiler: dict[str, list[HydronicEmitter]] = {}
        for prod_id, zone_ids in calling_zones_by_boiler.items():
            ems: list[HydronicEmitter] = []
            for z_id in sorted(zone_ids):
                ems.extend(zone_primary_emitters.get((prod_id, z_id), []))
            if ems:
                baseline_emitters_by_boiler[prod_id] = ems

        # Pass 2: evaluate chosen, fossil-fuel baseline, and heat-pump baseline costs
        for space, cond, load_btu, _space_has_hp, _space_has_fuel in space_loads:
            total_heat_loss_btu += load_btu
            mmbtu_hr = load_btu / 1_000_000.0

            hp_emitter_ids: list[str] = []
            fuel_emitter_ids: list[str] = []
            unit_costs: dict[str, float] = {}
            active_unit_costs: dict[str, float] = {}
            emitter_by_id: dict[str, Any] = {}
            has_hp_emitter = False

            load_fraction = hp_load_fractions.get(space.id)

            for emitter in space.emitters:
                producer = topology.get_producer(emitter.producer_id)
                if producer is None:
                    continue
                emitter_by_id[emitter.id] = (emitter, producer)
                if isinstance(producer, InverterHeatPumpProducer):
                    has_hp_emitter = True

                telemetry: dict[str, Any] | None = None
                eval_load_btu = load_btu
                if isinstance(producer, InverterHeatPumpProducer):
                    if baseline_odu_load_fractions:
                        telemetry = {"odu_load_fractions": baseline_odu_load_fractions}
                elif isinstance(producer, ModulatingBoilerProducer):
                    base_ems = baseline_emitters_by_boiler.get(producer.id)
                    if not base_ems and isinstance(emitter, HydronicEmitter):
                        base_ems = zone_primary_emitters.get(
                            (producer.id, emitter.zone_id)
                        ) or [emitter]
                    eval_load_btu = baseline_load_by_fuel_producer.get(
                        producer.id, load_btu
                    )
                    telemetry = {
                        "active_emitters": base_ems,
                        "boiler_call_minutes": boiler_call_minutes,
                        "room_temps_by_zone": room_temps_by_zone,
                    }
                else:
                    eval_load_btu = baseline_load_by_fuel_producer.get(
                        producer.id, load_btu
                    )

                try:
                    cost_mmbtu, _ = coordinator.economics.evaluate_delivery_unit_cost(
                        delivery_unit=emitter,
                        outdoor_temp_f=outdoor_temp,
                        tariffs=tariffs,
                        topology=topology,
                        load_btu=eval_load_btu,
                        telemetry=telemetry,
                        part_load=True,
                        safety_band_f=safety_band,
                        load_fraction=load_fraction,
                    )
                except (ZeroDivisionError, ValueError, TypeError):
                    continue
                if cost_mmbtu == float("inf") or cost_mmbtu < 0:
                    continue
                unit_costs[emitter.id] = cost_mmbtu
                active_cost = cost_mmbtu

                # For chosen/active dispatch cost, use actual dispatched ODU load fraction
                # (computed on the same space_loads basis) for heat pumps and actual active
                # efficiency for fossil producers.
                if (
                    isinstance(producer, InverterHeatPumpProducer)
                    and producer.id in effective_dispatched_odu_lfs
                    and effective_dispatched_odu_lfs.get(producer.id)
                    != baseline_odu_load_fractions.get(producer.id)
                ):
                    try:
                        dispatched_cost, _ = (
                            coordinator.economics.evaluate_delivery_unit_cost(
                                delivery_unit=emitter,
                                outdoor_temp_f=outdoor_temp,
                                tariffs=tariffs,
                                topology=topology,
                                load_btu=eval_load_btu,
                                telemetry={
                                    "odu_load_fractions": effective_dispatched_odu_lfs
                                },
                                part_load=True,
                                safety_band_f=safety_band,
                                load_fraction=load_fraction,
                            )
                        )
                        if dispatched_cost != float("inf") and dispatched_cost >= 0.0:
                            active_cost = dispatched_cost
                    except (ZeroDivisionError, ValueError, TypeError) as err:
                        _LOGGER.debug(
                            "Skipping dispatched ODU cost override for %s: %s",
                            emitter.id,
                            err,
                        )
                elif not isinstance(producer, InverterHeatPumpProducer) and plan:
                    p_dir = plan.producer_directives.get(producer.id)
                    if (
                        p_dir
                        and p_dir.is_active
                        and p_dir.estimated_efficiency is not None
                        and p_dir.estimated_efficiency > 0
                    ):
                        if hasattr(producer, "cost_per_mmbtu_at_efficiency"):
                            active_cost = producer.cost_per_mmbtu_at_efficiency(
                                tariffs, p_dir.estimated_efficiency
                            )
                        else:
                            f_type = getattr(
                                producer, "fuel_type", FuelType.NATURAL_GAS
                            )
                            if f_type == FuelType.PROPANE:
                                base_f = (
                                    tariffs.propane_cost_per_gal / 0.0915
                                    if tariffs.propane_cost_per_gal > 0
                                    else 0.0
                                )
                                active_cost = base_f / p_dir.estimated_efficiency
                            elif f_type == FuelType.OIL:
                                base_f = (
                                    tariffs.oil_cost_per_gal / 0.1385
                                    if tariffs.oil_cost_per_gal > 0
                                    else 0.0
                                )
                                active_cost = base_f / p_dir.estimated_efficiency
                            else:
                                active_cost = tariffs.gas_cost_per_therm / (
                                    p_dir.estimated_efficiency * 0.100
                                )
                active_unit_costs[emitter.id] = active_cost

                if isinstance(producer, InverterHeatPumpProducer):
                    hp_emitter_ids.append(emitter.id)
                else:
                    fuel_emitter_ids.append(emitter.id)

            def _blend_emitter_costs(
                e_ids: list[str], cost_map: dict[str, float]
            ) -> float:
                if len(e_ids) == 1:
                    return cost_map[e_ids[0]]
                weighted_sum = 0.0
                weight_total = 0.0
                for e_id in e_ids:
                    em_obj, prod_obj = emitter_by_id[e_id]
                    cap_w = estimate_emitter_capacity_btu(
                        emitter=em_obj,
                        producer=prod_obj,
                        outdoor_temp=outdoor_temp,
                        room_temp=cond.current_temp,
                        load_btu=load_btu,
                        plan=plan,
                        call_minutes=boiler_call_minutes.get(prod_obj.id, 0.0),
                    )
                    weighted_sum += cost_map[e_id] * cap_w
                    weight_total += cap_w
                if weight_total > 0:
                    return weighted_sum / weight_total
                return sum(cost_map[e_id] for e_id in e_ids) / len(e_ids)

            # Blend viable emitters by source group (all viable HP heads together, all
            # viable fuel emitters together) to match DualFuelCoordinator's source-type
            # dispatch and avoid phantom overhead on multi-ODU spaces.
            hp_baseline_mmbtu: float | None = (
                _blend_emitter_costs(hp_emitter_ids, unit_costs)
                if hp_emitter_ids
                else None
            )
            # When a space has an HP emitter that is locked out by low ambient,
            # the pure-HP baseline falls back to COP=1.0 electric resistance heat.
            if has_hp_emitter and hp_baseline_mmbtu is None:
                elec_rate = tariffs.marginal_electric_cost(0.0)
                if elec_rate > 0:
                    hp_baseline_mmbtu = elec_rate / 0.0034121416

            fuel_baseline_mmbtu: float | None = (
                _blend_emitter_costs(fuel_emitter_ids, unit_costs)
                if fuel_emitter_ids
                else None
            )

            if not unit_costs:
                continue

            active_group_costs: list[float] = []
            if hp_emitter_ids:
                active_group_costs.append(
                    _blend_emitter_costs(hp_emitter_ids, active_unit_costs)
                )
            if fuel_emitter_ids:
                active_group_costs.append(
                    _blend_emitter_costs(fuel_emitter_ids, active_unit_costs)
                )

            s_dir = plan.space_directives.get(space.id) if plan else None
            active_e_ids = [
                e_id
                for e_id in (s_dir.active_delivery_unit_ids if s_dir else [])
                if e_id in active_unit_costs
            ]

            if active_e_ids:
                chosen_mmbtu = _blend_emitter_costs(active_e_ids, active_unit_costs)
            else:
                chosen_mmbtu = min(active_group_costs)

            chosen_hr = mmbtu_hr * chosen_mmbtu
            optimal_mmbtu = min(active_group_costs)
            optimal_hr = min(chosen_hr, mmbtu_hr * optimal_mmbtu)
            overhead_hr = max(0.0, chosen_hr - optimal_hr)

            total_chosen_hr += chosen_hr
            total_optimal_hr += optimal_hr
            total_overhead_hr += overhead_hr
            has_chosen = True

            is_rapid = bool(
                s_dir and s_dir.recovery_mode == RecoveryMode.RAPID_ALL_SOURCES
            )
            if is_rapid:
                any_rapid_recovery = True

            if overhead_hr >= 0.0005:
                if is_rapid:
                    overhead_reasons.append(f"Rapid recovery ({space.name})")
                elif s_dir and s_dir.supplemental_active:
                    overhead_reasons.append(
                        f"Capacity shortfall supplementation ({space.name})"
                    )
                elif space.shared_boiler_role == SharedBoilerRole.SECONDARY:
                    overhead_reasons.append(f"Shared boiler zone ({space.name})")
                else:
                    expl_list = (
                        plan.diagnostics.explanations
                        if (plan and plan.diagnostics and plan.diagnostics.explanations)
                        else []
                    )
                    space_name_l = space.name.lower()
                    space_expls = [
                        ex.lower() for ex in expl_list if space_name_l in ex.lower()
                    ]
                    if any("shortfall" in ex for ex in space_expls):
                        overhead_reasons.append(f"Capacity shortfall ({space.name})")
                    elif any("shared" in ex and "zone" in ex for ex in space_expls):
                        overhead_reasons.append(f"Shared boiler zone ({space.name})")
                    elif any(
                        "mode" in ex and ("lock" in ex or "odu" in ex)
                        for ex in space_expls
                    ):
                        overhead_reasons.append(f"ODU mode lock ({space.name})")
                    else:
                        overhead_reasons.append(f"Dispatch constraint ({space.name})")
            elif is_rapid:
                overhead_reasons.append(f"Rapid recovery ({space.name})")

            if fuel_baseline_mmbtu is not None:
                total_boiler_hr += mmbtu_hr * fuel_baseline_mmbtu
                total_chosen_with_boiler += chosen_hr
                has_boiler_baseline = True

            if hp_baseline_mmbtu is not None:
                total_hp_hr += mmbtu_hr * hp_baseline_mmbtu
                total_chosen_with_hp += chosen_hr
                has_hp_baseline = True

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
        self.last_cost_eval_utc = now_utc
