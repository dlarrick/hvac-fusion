"""Scoped Home Assistant Recorder state-history reader for HVAC Fusion MCP tools.

Fills the gap in HA Core `history__get_history` (which queries Long-Term Statistics
only and cannot return discrete state/attribute transitions for `climate.*` or
`binary_sensor.*` entities). Strictly scoped to entities belonging to or configured
by HVAC Fusion.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from homeassistant.const import CONF_ENTITY_ID, Platform
from homeassistant.core import HomeAssistant
from homeassistant.util import dt as dt_util

from .const import (
    CONF_OCCUPANCY_SENSORS,
    CONF_TEMP_SENSOR,
    CONF_TEMP_SENSORS,
    CONF_WINDOW_SENSOR,
    HistoryEntityRole,
    as_utc,
)

_LOGGER = logging.getLogger(__name__)

MAX_HISTORY_WINDOW_DAYS = 14
DEFAULT_MAX_HISTORY_EVENTS = 300
MAX_HISTORY_EVENTS_CAP = 1000

_CLIMATE_ATTRS: tuple[str, ...] = (
    "hvac_action",
    "current_temperature",
    "physical_temperature",
    "temp_sensor_degraded",
    "temperature",
    "target_temp_low",
    "target_temp_high",
    "preset_mode",
    "active_producer",
    "active_producers",
    "active_source_type",
    "cycling_emitters",
    "overshoot_standby_emitters",
    "phase",
    "in_recovery",
    "rapid_recovery",
    "supplemental_active",
    "current_boost",
    "room_overrides",
    "window_open",
    "hp_load_fraction",
)

_SENSOR_ATTRS: tuple[str, ...] = (
    "reset_mode",
    "estimated_supply_temp_f",
    "estimated_return_temp_f",
    "estimated_efficiency",
    "estimated_load_btu",
    "condensing_state",
    "boiler_call_minutes",
    "active_zones",
    "active_spaces",
    "current_cop",
    "capacity_derate_pct",
    "mode_lock",
    "safety_lockout",
    "system_phase",
    "break_even_cop",
    "outdoor_temp",
    "outdoor_temp_source",
    "dispatch_status",
    "dispatch_overhead_reason",
    "comfort_overhead_cost_per_hr",
    "cumulative_comfort_overhead_cost",
    "cumulative_estimated_cost",
    "optimal_cost_per_hr",
    "savings_vs_fossil_fuel_per_hr",
    "savings_vs_heat_pump_per_hr",
    "weather_baseline_cost_per_hr",
    "schedule_savings_per_hr",
    "total_heat_loss_btu_per_hr",
    "base_temp_f",
    "today",
    "yesterday",
    "indoor_hdd",
    "indoor_cdd",
)

_WEATHER_ATTRS: tuple[str, ...] = (
    "temperature",
    "temperature_unit",
    "humidity",
)


def _extract_pool_eids(raw: Any) -> list[str]:
    """Extract entity IDs from a string/dict sensor pool list."""
    items = [raw] if isinstance(raw, str) else (raw or [])
    out: list[str] = []
    for item in items:
        if isinstance(item, str) and item.strip():
            out.append(item.strip())
        elif isinstance(item, dict):
            eid = str(item.get(CONF_ENTITY_ID) or "").strip()
            if eid:
                out.append(eid)
    return out


def get_scoped_history_entities(manager: Any) -> dict[str, HistoryEntityRole]:
    """Return mapping of all allowed entity_ids -> HistoryEntityRole for this manager."""
    scoped: dict[str, HistoryEntityRole] = {}

    for ent in (getattr(manager, "space_entities", None) or {}).values():
        eid = getattr(ent, "entity_id", None)
        if isinstance(eid, str) and eid:
            scoped[eid] = HistoryEntityRole.SPACE_CLIMATE

    for sensor in getattr(manager, "sensor_entities", None) or []:
        eid = getattr(sensor, "entity_id", None)
        if not (isinstance(eid, str) and eid):
            continue
        role = (
            HistoryEntityRole.PRODUCER_SENSOR
            if getattr(sensor, "producer", None) is not None
            else HistoryEntityRole.DIAGNOSTIC_SENSOR
        )
        scoped.setdefault(eid, role)

    for eid in (getattr(manager, "emitter_entity_map", None) or {}).values():
        if isinstance(eid, str) and eid:
            scoped.setdefault(eid, HistoryEntityRole.PHYSICAL_EMITTER)

    for s_conf in manager.spaces_config:
        if not isinstance(s_conf, dict):
            continue
        win = s_conf.get(CONF_WINDOW_SENSOR)
        if isinstance(win, str) and win:
            scoped.setdefault(win, HistoryEntityRole.WINDOW_SENSOR)
        primary_temp = s_conf.get(CONF_TEMP_SENSOR)
        if isinstance(primary_temp, str) and primary_temp:
            scoped.setdefault(primary_temp, HistoryEntityRole.SPACE_TEMP_SENSOR)
        for eid in _extract_pool_eids(s_conf.get(CONF_TEMP_SENSORS)):
            scoped.setdefault(eid, HistoryEntityRole.SPACE_TEMP_SENSOR)
        for eid in _extract_pool_eids(s_conf.get(CONF_OCCUPANCY_SENSORS)):
            scoped.setdefault(eid, HistoryEntityRole.OCCUPANCY_SENSOR)

    for eid in getattr(manager, "outdoor_temperature_entities", None) or []:
        if isinstance(eid, str) and eid:
            scoped.setdefault(eid, HistoryEntityRole.OUTDOOR_SENSOR)

    return scoped


def _parse_utc_timestamp(raw: str, field_name: str) -> datetime:
    """Parse an ISO-8601 timestamp string into a UTC-aware datetime."""
    if not isinstance(raw, str) or not raw.strip():
        raise ValueError(f"'{field_name}' must be a non-empty ISO-8601 timestamp.")
    parsed = dt_util.parse_datetime(raw.strip())
    if parsed is None:
        raise ValueError(f"'{field_name}' is not a valid ISO-8601 timestamp: {raw!r}")
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def _compact_state_row(entity_id: str, state_obj: Any) -> dict[str, Any]:
    """Convert an HA State (or compressed dict) into a compact transition row."""
    domain = entity_id.split(".", 1)[0].lower() if "." in entity_id else ""
    if isinstance(state_obj, dict):
        raw_state = state_obj.get("state")
        raw_attrs = state_obj.get("attributes") or {}
        raw_ts = state_obj.get("last_updated") or state_obj.get("last_changed")
    else:
        raw_state = getattr(state_obj, "state", None)
        raw_attrs = getattr(state_obj, "attributes", None) or {}
        raw_ts = getattr(state_obj, "last_updated", None) or getattr(
            state_obj, "last_changed", None
        )

    if isinstance(raw_ts, datetime):
        ts_str = as_utc(raw_ts).isoformat()
    else:
        ts_str = str(raw_ts) if raw_ts is not None else ""

    keep_keys: tuple[str, ...] = ()
    if domain == Platform.CLIMATE:
        keep_keys = _CLIMATE_ATTRS
    elif domain == Platform.SENSOR:
        keep_keys = _SENSOR_ATTRS
    elif domain == Platform.WEATHER:
        keep_keys = _WEATHER_ATTRS

    compact_attrs: dict[str, Any] = {}
    if isinstance(raw_attrs, dict):
        for key in keep_keys:
            if key in raw_attrs and raw_attrs[key] is not None:
                compact_attrs[key] = raw_attrs[key]

    row: dict[str, Any] = {"ts": ts_str, "state": raw_state}
    if compact_attrs:
        row["attributes"] = compact_attrs
    return row


def _deduplicate_rows(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Drop consecutive identical (state, attributes) rows to maximize signal density."""
    deduped: list[dict[str, Any]] = []
    prev_sig: tuple[Any, Any] | None = None
    for row in rows:
        sig = (row.get("state"), row.get("attributes"))
        if sig == prev_sig:
            continue
        prev_sig = sig
        deduped.append(row)
    return deduped


async def async_get_hvac_state_history(
    hass: HomeAssistant,
    manager: Any,
    start_time: str,
    end_time: str | None = None,
    entity_ids: list[str] | None = None,
    max_events: int = DEFAULT_MAX_HISTORY_EVENTS,
) -> dict[str, Any]:
    """Query Recorder significant state history strictly for HVAC Fusion-scoped entities."""
    try:
        start_dt = _parse_utc_timestamp(start_time, "start_time")
        end_dt = (
            _parse_utc_timestamp(end_time, "end_time")
            if end_time is not None and str(end_time).strip()
            else datetime.now(UTC)
        )
    except ValueError as err:
        return {"error": str(err)}

    if start_dt >= end_dt:
        return {"error": "'start_time' must be strictly before 'end_time'."}
    if (end_dt - start_dt) > timedelta(days=MAX_HISTORY_WINDOW_DAYS):
        return {
            "error": (
                f"History window cannot exceed {MAX_HISTORY_WINDOW_DAYS} days "
                "(use smaller windows for detailed state transitions)."
            )
        }

    if isinstance(max_events, bool) or not isinstance(max_events, int):
        return {"error": "'max_events' must be an integer."}
    clamped_max = max(1, min(MAX_HISTORY_EVENTS_CAP, max_events))

    scoped_map = get_scoped_history_entities(manager)
    if not scoped_map:
        return {"error": "No HVAC Fusion entities are currently registered."}

    if entity_ids is not None:
        if not isinstance(entity_ids, list) or not entity_ids:
            return {"error": "'entity_ids' must be a non-empty list of entity IDs."}
        cleaned = [str(e).strip() for e in entity_ids if str(e).strip()]
        if not cleaned:
            return {
                "error": "'entity_ids' must contain at least one non-empty entity_id."
            }
        disallowed = [e for e in cleaned if e not in scoped_map]
        if disallowed:
            return {
                "error": (
                    "Requested entity_ids outside HVAC Fusion scope: "
                    f"{', '.join(disallowed)}."
                ),
                "allowed_entities": {
                    eid: role.value for eid, role in sorted(scoped_map.items())
                },
            }
        target_entities = list(dict.fromkeys(cleaned))
    else:
        default_roles = {
            HistoryEntityRole.SPACE_CLIMATE,
            HistoryEntityRole.PRODUCER_SENSOR,
            HistoryEntityRole.PHYSICAL_EMITTER,
            HistoryEntityRole.WINDOW_SENSOR,
        }
        target_entities = sorted(
            eid for eid, role in scoped_map.items() if role in default_roles
        )
        if not target_entities:
            target_entities = sorted(scoped_map.keys())

    try:
        from homeassistant.components.recorder import get_instance, history

        recorder_instance = get_instance(hass)
    except Exception as err:  # noqa: BLE001 - recorder may not be loaded
        return {"error": f"Home Assistant Recorder is unavailable: {err}"}

    try:
        raw_history = await recorder_instance.async_add_executor_job(
            history.get_significant_states,
            hass,
            start_dt,
            end_dt,
            target_entities,
            None,
            True,
            True,
            False,
            False,
        )
    except Exception as err:  # noqa: BLE001 - recorder query error
        _LOGGER.warning("Recorder history query failed: %s", err)
        return {"error": f"Recorder query failed: {err}"}

    # Compact and deduplicate per entity
    per_entity_rows: dict[str, list[dict[str, Any]]] = {}
    all_tagged: list[tuple[str, str, dict[str, Any]]] = []
    for eid in target_entities:
        states = (raw_history or {}).get(eid) or []
        compacted = _deduplicate_rows([_compact_state_row(eid, st) for st in states])
        compacted.sort(key=lambda r: r["ts"])
        per_entity_rows[eid] = compacted
        for row in compacted:
            all_tagged.append((row["ts"], eid, row))

    total_found = len(all_tagged)
    truncated = total_found > clamped_max
    if truncated:
        # Keep the earliest baseline row per entity if possible, then distribute
        # remaining budget chronologically across entities so no entity is starved.
        all_tagged.sort(key=lambda item: item[0])
        kept_per_entity: dict[str, list[dict[str, Any]]] = {
            eid: [] for eid in target_entities
        }
        budget = clamped_max
        if clamped_max >= len(target_entities):
            # Reserve 1 initial baseline row per non-empty entity by object identity
            reserved_ids: set[int] = set()
            for eid in target_entities:
                if per_entity_rows[eid] and budget > 0:
                    first_row = per_entity_rows[eid][0]
                    kept_per_entity[eid].append(first_row)
                    reserved_ids.add(id(first_row))
                    budget -= 1
            for _ts, eid, row in all_tagged:
                if budget <= 0:
                    break
                if id(row) in reserved_ids:
                    continue
                kept_per_entity[eid].append(row)
                budget -= 1
        else:
            for _ts, eid, row in all_tagged[:clamped_max]:
                kept_per_entity[eid].append(row)
        per_entity_rows = kept_per_entity

    total_returned = sum(len(v) for v in per_entity_rows.values())
    return {
        "window": {
            "start_time": start_dt.isoformat(),
            "end_time": end_dt.isoformat(),
        },
        "total_events_found": total_found,
        "total_events_returned": total_returned,
        "truncated": truncated,
        "entities": {
            eid: {
                "role": scoped_map[eid].value,
                "events": per_entity_rows[eid],
            }
            for eid in target_entities
        },
    }
