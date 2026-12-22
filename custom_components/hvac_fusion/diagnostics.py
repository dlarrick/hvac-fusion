"""Diagnostics support for HVAC Fusion."""

from __future__ import annotations

from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_ID
from homeassistant.core import HomeAssistant

from .const import DOMAIN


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

    spaces_synthesis: dict[str, Any] = {}
    for s_conf in manager.spaces_config:
        s_id = s_conf.get(CONF_ID)
        if not s_id:
            continue
        syn = manager.get_space_temp_synthesis(s_conf)
        spaces_synthesis[s_id] = syn.to_diagnostics_dict()

    last_plan = getattr(manager, "last_plan", None)
    plan_diag: dict[str, Any] | None = None
    if last_plan is not None and getattr(last_plan, "diagnostics", None) is not None:
        diag = last_plan.diagnostics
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

    payload["runtime"] = {
        "loaded": True,
        "control_enabled": manager.control_enabled,
        "outdoor_temperature": {
            "value": outdoor_val,
            "source": outdoor_src.value,
            "active_entity": outdoor_active_eid,
            "age_minutes": manager.outdoor_temp_age_minutes,
            "configured_entities": manager.outdoor_temperature_entities,
        },
        "cost_estimates": dict(manager.cost_estimates),
        "emitter_compensation": dict(getattr(manager, "_emitter_compensation", {})),
        "plan_diagnostics": plan_diag,
    }
    payload["space_temperature_synthesis"] = spaces_synthesis
    return payload
