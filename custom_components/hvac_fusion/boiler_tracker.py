"""Continuous modulating-boiler call-duration tracker & physical telemetry reconciler."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.climate import ATTR_HVAC_ACTION, HVACAction, HVACMode
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import HomeAssistant
from hvac_crossover import (
    HvacAction,
    HydronicEmitter,
    ModulatingBoilerProducer,
    SystemTopology,
)

from .const import as_utc

_MAX_SEED_AGE_SECONDS = 7200.0


class BoilerCallTracker:
    """Tracks continuous call duration per modulating boiler using physical or plan telemetry."""

    def __init__(self, hass: HomeAssistant) -> None:
        self._hass = hass
        self.call_start_utc: dict[str, datetime] = {}
        self.phys_seen: set[str] = set()

    def get_call_minutes(self, now_utc: datetime) -> dict[str, float]:
        """Compute elapsed continuous call minutes per modulating boiler."""
        now_ref = as_utc(now_utc)
        return {
            p_id: max(0.0, (now_ref - as_utc(start_dt)).total_seconds() / 60.0)
            for p_id, start_dt in self.call_start_utc.items()
        }

    def inspect_physical_telemetry(
        self,
        topology: SystemTopology | None,
        emitter_entity_map: dict[str, str],
        prod_id: str,
        now_utc: datetime,
    ) -> tuple[bool, bool, datetime | None]:
        """Inspect mapped physical hydronic thermostat states for live heating telemetry."""
        if not topology:
            return False, False, None

        now_ref = as_utc(now_utc)
        total_valid_entities = 0
        definitive_entities = 0
        phys_heating = False
        earliest_since: datetime | None = None
        seen_entity_ids: set[str] = set()

        for space in topology.get_spaces_for_producer(prod_id):
            for emitter in space.emitters:
                if not (
                    isinstance(emitter, HydronicEmitter)
                    and emitter.producer_id == prod_id
                ):
                    continue
                ent_id = emitter_entity_map.get(emitter.id)
                if not ent_id or ent_id in seen_entity_ids:
                    continue
                seen_entity_ids.add(ent_id)
                st = self._hass.states.get(ent_id)
                if not st or st.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                    continue

                total_valid_entities += 1
                raw_action = st.attributes.get(ATTR_HVAC_ACTION)
                if raw_action is not None and str(raw_action).strip() != "":
                    definitive_entities += 1
                    if str(raw_action).lower() in (
                        HVACAction.HEATING,
                        HVACAction.PREHEATING,
                    ):
                        phys_heating = True
                        lc = getattr(st, "last_changed", None)
                        if isinstance(lc, datetime):
                            lc_utc = as_utc(lc)
                            age = (now_ref - lc_utc).total_seconds()
                            if 0.0 <= age <= _MAX_SEED_AGE_SECONDS and (
                                earliest_since is None or lc_utc < earliest_since
                            ):
                                earliest_since = lc_utc
                elif st.state == HVACMode.OFF:
                    definitive_entities += 1

        has_phys_telemetry = phys_heating or (
            total_valid_entities > 0 and definitive_entities == total_valid_entities
        )
        return has_phys_telemetry, phys_heating, earliest_since

    def reconcile_from_physical(
        self,
        topology: SystemTopology | None,
        emitter_entity_map: dict[str, str],
        now_utc: datetime,
    ) -> dict[str, tuple[bool, bool]]:
        """Reconcile boiler call timers with live physical thermostat telemetry before evaluation."""
        telemetry: dict[str, tuple[bool, bool]] = {}
        if not topology:
            return telemetry

        now_ref = as_utc(now_utc)
        for prod in topology.producers:
            if not isinstance(prod, ModulatingBoilerProducer):
                continue
            has_phys, phys_heating, earliest_since = self.inspect_physical_telemetry(
                topology, emitter_entity_map, prod.id, now_ref
            )
            telemetry[prod.id] = (has_phys, phys_heating)
            if has_phys:
                first_observation = prod.id not in self.phys_seen
                self.phys_seen.add(prod.id)
                if phys_heating:
                    if prod.id not in self.call_start_utc:
                        self.call_start_utc[prod.id] = (
                            earliest_since
                            if (first_observation and earliest_since is not None)
                            else now_ref
                        )
                else:
                    self.call_start_utc.pop(prod.id, None)
        return telemetry

    def update_from_plan(
        self,
        topology: SystemTopology | None,
        plan: Any,
        now_utc: datetime,
        phys_telemetry: dict[str, tuple[bool, bool]] | None = None,
        outdoor_temp: float | None = None,
    ) -> None:
        """Update call timers for boilers without physical telemetry after dispatch evaluation."""
        if not topology:
            return

        now_ref = as_utc(now_utc)
        for prod in topology.producers:
            if not isinstance(prod, ModulatingBoilerProducer):
                continue
            p_dir = plan.producer_directives.get(prod.id) if plan else None
            has_phys, _phys_heating = (
                phys_telemetry.get(prod.id, (False, False))
                if phys_telemetry is not None
                else (False, False)
            )

            was_running = prod.id in self.call_start_utc
            if not has_phys:
                plan_heating = False
                if p_dir and p_dir.is_active and plan:
                    for space in topology.get_spaces_for_producer(prod.id):
                        s_dir = plan.space_directives.get(space.id)
                        if not s_dir or s_dir.action != HvacAction.HEATING:
                            continue
                        boiler_e_ids = {
                            em.id
                            for em in space.emitters
                            if isinstance(em, HydronicEmitter)
                            and em.producer_id == prod.id
                        }
                        if boiler_e_ids.intersection(s_dir.active_delivery_unit_ids):
                            plan_heating = True
                            break

                if plan_heating:
                    self.call_start_utc.setdefault(prod.id, now_ref)
                else:
                    self.call_start_utc.pop(prod.id, None)

            if prod.id not in self.call_start_utc and p_dir is not None:
                p_dir.boiler_call_minutes = 0.0
                if not has_phys and was_running and outdoor_temp is not None:
                    fresh = prod.estimate_hydronic_state(
                        active_emitters=None,
                        outdoor_temp_f=outdoor_temp,
                        call_minutes=0.0,
                        load_btu=None,
                    )
                    p_dir.estimated_supply_temp_f = fresh.supply_temp_f
                    p_dir.estimated_return_temp_f = fresh.return_temp_f
                    p_dir.estimated_efficiency = fresh.efficiency
                    p_dir.condensing_state = fresh.condensing_state
                    if plan and plan.diagnostics:
                        plan.diagnostics.boiler_supply_temps[prod.id] = (
                            fresh.supply_temp_f
                        )
                        plan.diagnostics.boiler_return_temps[prod.id] = (
                            fresh.return_temp_f
                        )
                        plan.diagnostics.boiler_efficiencies[prod.id] = fresh.efficiency
                        plan.diagnostics.boiler_condensing_states[prod.id] = (
                            fresh.condensing_state
                        )
