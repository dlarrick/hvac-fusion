"""Diagnostics support and shared runtime telemetry collector for HVAC Fusion."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ID
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import DEFAULT_HEAT_PUMP_SAFETY_BAND_F, DOMAIN, as_utc
from .cost_tracker import estimate_space_recovery_rates


def collect_runtime_diagnostics(manager: Any) -> dict[str, Any]:
    """Collect live space synthesis, outdoor temp, recovery rates, and plan diagnostics."""
    spaces_synthesis: dict[str, Any] = {}
    space_temps: dict[str, float] = {}
    space_room_overrides: dict[str, list[dict[str, Any]]] = {}
    space_room_override_history: dict[str, list[dict[str, Any]]] = {}
    now_utc = as_utc(dt_util.utcnow())
    for s_conf in manager.spaces_config:
        s_id = s_conf.get(CONF_ID)
        if not s_id:
            continue
        ent = getattr(manager, "space_entities", {}).get(s_id)
        if ent is not None and hasattr(ent, "get_active_room_overrides"):
            active_ovs = ent.get_active_room_overrides(now_utc=now_utc)
            if active_ovs:
                space_room_overrides[s_id] = [
                    ov.to_dict(now_utc=now_utc) for ov in active_ovs
                ]
        if ent is not None and hasattr(ent, "get_room_override_history"):
            ov_hist = ent.get_room_override_history()
            if ov_hist:
                space_room_override_history[s_id] = ov_hist
        syn = manager.get_space_temp_synthesis(s_conf)
        spaces_synthesis[s_id] = syn.to_diagnostics_dict()
        if syn.comfort_temp is not None:
            space_temps[s_id] = syn.comfort_temp

    last_plan = getattr(manager, "last_plan", None)
    plan_diag: dict[str, Any] | None = None
    if last_plan is not None and getattr(last_plan, "diagnostics", None) is not None:
        diag = last_plan.diagnostics
        if hasattr(diag, "to_summary_dict"):
            plan_diag = diag.to_summary_dict()
        else:
            plan_diag = {
                "economic_crossover_temp": diag.economic_crossover_temp,
                "system_phase": (
                    diag.system_phase.value
                    if hasattr(diag.system_phase, "value")
                    else str(diag.system_phase)
                ),
                "outdoor_temp_unavailable": getattr(
                    diag, "outdoor_temp_unavailable", False
                ),
                "odu_modes": dict(diag.odu_modes),
                "odu_load_fractions": dict(getattr(diag, "odu_load_fractions", {})),
                "space_crossover_temps": dict(diag.space_crossover_temps),
                "explanations": list(diag.explanations),
            }

    outdoor_val, outdoor_src, outdoor_active_eid = manager.resolve_outdoor_temp(
        update_state=False
    )

    coordinator = getattr(manager, "coordinator", None)
    coord_cfg = getattr(coordinator, "config", None)
    safety_band = getattr(
        coord_cfg,
        "heat_pump_min_temp_safety_band_f",
        DEFAULT_HEAT_PUMP_SAFETY_BAND_F,
    )
    get_call_mins = getattr(manager, "_get_boiler_call_minutes", None)
    boiler_call_mins = (
        get_call_mins(datetime.now(UTC)) if callable(get_call_mins) else {}
    )
    modeled_recovery_rates = estimate_space_recovery_rates(
        topology=getattr(manager, "topology", None),
        outdoor_temp=outdoor_val,
        space_temps=space_temps,
        plan=last_plan,
        boiler_call_minutes=boiler_call_mins,
        safety_band_f=float(safety_band)
        if isinstance(safety_band, (int, float)) and not isinstance(safety_band, bool)
        else DEFAULT_HEAT_PUMP_SAFETY_BAND_F,
    )

    return {
        "outdoor_val": outdoor_val,
        "outdoor_src": outdoor_src,
        "outdoor_active_eid": outdoor_active_eid,
        "spaces_synthesis": spaces_synthesis,
        "space_room_overrides": space_room_overrides,
        "space_room_override_history": space_room_override_history,
        "plan_diag": plan_diag,
        "modeled_recovery_rates": modeled_recovery_rates,
        "last_plan": last_plan,
    }


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for the HVAC Fusion config entry."""
    domain_data = hass.data.get(DOMAIN, {})
    manager = domain_data.get(entry.entry_id) if isinstance(domain_data, dict) else None

    payload: dict[str, Any] = {
        "entry": {
            "entry_id": entry.entry_id,
            "title": entry.title,
            "data": dict(entry.data),
            "options": dict(entry.options),
        }
    }
    if manager is None:
        payload["runtime"] = {"loaded": False}
        return payload

    live = collect_runtime_diagnostics(manager)
    payload["runtime"] = {
        "loaded": True,
        "control_enabled": manager.control_enabled,
        "outdoor_temperature": {
            "value": live["outdoor_val"],
            "source": live["outdoor_src"].value,
            "active_entity": live["outdoor_active_eid"],
            "age_minutes": manager.outdoor_temp_age_minutes,
            "configured_entities": manager.outdoor_temperature_entities,
        },
        "cost_estimates": dict(manager.cost_estimates),
        "degree_days": manager.degree_days_summary,
        "emitter_compensation": dict(getattr(manager, "_emitter_compensation", {})),
        "modeled_recovery_rates": live["modeled_recovery_rates"],
        "space_room_overrides": live["space_room_overrides"],
        "space_room_override_history": live["space_room_override_history"],
        "plan_diagnostics": live["plan_diag"],
    }
    payload["space_temperature_synthesis"] = live["spaces_synthesis"]
    return payload
