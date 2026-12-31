"""Native Home Assistant 7-day schedule reader and validated writer for HVAC Fusion.

Strictly honors HVAC Fusion schedule guardrails:
- Always resolves `schedule.<id>` via Entity Registry `unique_id` -> `ScheduleStorageCollection`
  (never assumes `storage_id == entity_id.removeprefix("schedule.")`).
- Refuses writes to Butler-owned schedules, locked schedules, YAML schedules, and foreign
  (non-HVAC payload) schedules. Blank (0-block) storage schedules remain editable.
"""

from __future__ import annotations

import logging
import re
from datetime import time as dt_time
from typing import Any

from homeassistant.components.climate import HVACMode
from homeassistant.components.schedule.const import (
    CONF_ALL_DAYS,
    CONF_DATA,
    CONF_FROM,
    CONF_TO,
)
from homeassistant.components.schedule.const import (
    DOMAIN as SCHEDULE_DOMAIN,
)
from homeassistant.const import CONF_ICON, CONF_ID, CONF_NAME
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er

from .const import (
    CONF_PRESETS,
    MAX_SETPOINT_F,
    MIN_SETPOINT_F,
    ScheduleOrigin,
    parse_finite_float,
)

_LOGGER = logging.getLogger(__name__)

DAYS_OF_WEEK: tuple[str, ...] = tuple(CONF_ALL_DAYS)
_BUTLER_SCHEDULE_ICON = "mdi:robot-outline"
_TIME_RE = re.compile(r"^(\d{1,2}):(\d{2})(?::(\d{2}))?\Z")
_MIN_SETPOINT_F = MIN_SETPOINT_F
_MAX_SETPOINT_F = MAX_SETPOINT_F
_ALLOWED_HVAC_MODES: frozenset[str] = frozenset(
    {
        HVACMode.HEAT.value,
        HVACMode.COOL.value,
        HVACMode.HEAT_COOL.value,
        HVACMode.OFF.value,
    }
)
_KNOWN_HVAC_DATA_KEYS: frozenset[str] = frozenset(
    {
        "hvac_mode",
        "heat_to",
        "cool_to",
        "temperature",
        "target_temp_low",
        "target_temp_high",
    }
)


def get_schedule_storage_collection(hass: HomeAssistant) -> Any | None:
    """Return HA's native ScheduleStorageCollection from registered WebSocket handlers."""
    ws_handlers = hass.data.get("websocket_api")
    if not isinstance(ws_handlers, dict):
        return None

    for cmd in ("schedule/update", "schedule/create", "schedule/list"):
        entry = ws_handlers.get(cmd)
        if not entry:
            continue
        handler = entry[0] if isinstance(entry, tuple) else entry
        ws_owner = getattr(handler, "__self__", None)
        collection = getattr(ws_owner, "storage_collection", None)
        if collection is not None:
            return collection
    return None


def _resolve_storage_id(
    hass: HomeAssistant, collection: Any | None, entity_id: str
) -> str | None:
    """Resolve `schedule.<id>` strictly via entity registry `unique_id`."""
    if collection is None:
        return None
    data = getattr(collection, "data", None)
    if not isinstance(data, dict):
        return None
    try:
        ent_reg = er.async_get(hass)
        reg_entry = ent_reg.async_get(entity_id) if ent_reg else None
    except Exception:  # noqa: BLE001 - safe under lightweight mock hass
        return None
    if reg_entry and reg_entry.unique_id and reg_entry.unique_id in data:
        return str(reg_entry.unique_id)
    return None


def _format_time_value(raw: Any, *, is_end: bool = False) -> str:
    """Format a time value from HA schedule blocks as HH:MM:SS (normalizing 23:59:59 end to 24:00:00)."""
    if isinstance(raw, dt_time):
        if is_end and raw.hour == 23 and raw.minute == 59 and raw.second == 59:
            return "24:00:00"
        return raw.strftime("%H:%M:%S")
    text = str(raw)
    if is_end and text.startswith("23:59:59"):
        return "24:00:00"
    return text


def _parse_time_to_seconds(raw: Any, *, field: str) -> tuple[int, str]:
    """Parse HH:MM or HH:MM:SS (allowing 24:00 / 24:00:00) into (seconds, 'HH:MM:SS')."""
    if isinstance(raw, dt_time):
        secs = raw.hour * 3600 + raw.minute * 60 + raw.second
        return secs, raw.strftime("%H:%M:%S")
    if not isinstance(raw, str):
        raise ValueError(f"'{field}' must be a time string (HH:MM or HH:MM:SS).")
    match = _TIME_RE.match(raw.strip())
    if not match:
        raise ValueError(
            f"'{field}' value {raw!r} is not a valid HH:MM or HH:MM:SS time."
        )
    hour = int(match.group(1))
    minute = int(match.group(2))
    second = int(match.group(3) or 0)
    if hour == 24 and minute == 0 and second == 0:
        return 86400, "24:00:00"
    if not (0 <= hour <= 23 and 0 <= minute <= 59 and 0 <= second <= 59):
        raise ValueError(f"'{field}' time {raw!r} is out of range (00:00:00-24:00:00).")
    return hour * 3600 + minute * 60 + second, f"{hour:02d}:{minute:02d}:{second:02d}"


def _parse_setpoint(raw: Any, field: str) -> float:
    """Parse and range-validate a finite non-boolean setpoint in °F."""
    val = parse_finite_float(raw)
    if val is None:
        raise ValueError(f"'{field}' must be a finite number: {raw!r}")
    if not (_MIN_SETPOINT_F <= val <= _MAX_SETPOINT_F):
        raise ValueError(
            f"'{field}' ({val}) must be between {_MIN_SETPOINT_F} and {_MAX_SETPOINT_F}°F."
        )
    return round(val, 1)


def _normalize_raw_blocks(raw_week: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Normalize a 7-day raw schedule mapping into JSON-serializable day blocks."""
    out: dict[str, list[dict[str, Any]]] = {}
    for day in DAYS_OF_WEEK:
        day_items = raw_week.get(day) or []
        blocks: list[dict[str, Any]] = []
        if isinstance(day_items, list):
            for item in day_items:
                if not isinstance(item, dict):
                    continue
                blk: dict[str, Any] = {
                    CONF_FROM: _format_time_value(item.get(CONF_FROM, "")),
                    CONF_TO: _format_time_value(item.get(CONF_TO, ""), is_end=True),
                }
                if CONF_DATA in item and item[CONF_DATA] is not None:
                    blk[CONF_DATA] = item[CONF_DATA]
                blocks.append(blk)
        out[day] = blocks
    return out


def is_foreign_schedule(days_blocks: dict[str, list[dict[str, Any]]]) -> bool:
    """Return True if a non-empty schedule carries non-HVAC payloads.

    Brand-new blank schedules (0 blocks across all 7 days) return False (editable).
    """
    for day in DAYS_OF_WEEK:
        for blk in days_blocks.get(day) or []:
            data = blk.get(CONF_DATA)
            if not isinstance(data, dict):
                return True
            if not any(k in data for k in _KNOWN_HVAC_DATA_KEYS):
                return True
            raw_mode = data.get("hvac_mode")
            if raw_mode is not None:
                if str(raw_mode).strip().lower() not in _ALLOWED_HVAC_MODES:
                    return True
    return False


def _is_butler_owned_schedule(
    hass: HomeAssistant,
    entity_id: str,
    preset_names: set[str],
    storage_item: dict[str, Any] | None,
) -> bool:
    """Return True if the schedule is owned and managed by HVAC Butler."""
    if any(name.strip().lower() == "butler" for name in preset_names):
        return True
    slug = entity_id.removeprefix(f"{SCHEDULE_DOMAIN}.").lower()
    if isinstance(storage_item, dict):
        if storage_item.get(CONF_ICON) == _BUTLER_SCHEDULE_ICON and "butler" in slug:
            return True
    state = hass.states.get(entity_id)
    if state is not None:
        icon = (state.attributes or {}).get("icon")
        if icon == _BUTLER_SCHEDULE_ICON and "butler" in slug:
            return True
    return False


def _collect_space_presets(manager: Any) -> dict[str, list[tuple[str, str, str]]]:
    """Map schedule_entity_id -> list of (space_id, space_name, preset_name)."""
    by_schedule: dict[str, list[tuple[str, str, str]]] = {}
    space_entities = getattr(manager, "space_entities", {}) or {}
    for s_conf in manager.spaces_config:
        s_id = str(s_conf.get(CONF_ID) or "")
        if not s_id:
            continue
        s_name = str(s_conf.get(CONF_NAME) or s_id)
        merged: dict[str, str] = dict(s_conf.get(CONF_PRESETS) or {})
        ent = space_entities.get(s_id)
        if ent is not None and isinstance(getattr(ent, "_presets", None), dict):
            merged.update(ent._presets)
        for p_name, sched_eid in merged.items():
            if isinstance(sched_eid, str) and sched_eid:
                by_schedule.setdefault(sched_eid, []).append((s_id, s_name, p_name))
    return by_schedule


async def _async_read_schedule_days(
    hass: HomeAssistant,
    entity_id: str,
    storage_item: dict[str, Any] | None,
) -> dict[str, list[dict[str, Any]]]:
    """Read 7-day blocks via `schedule.get_schedule`, falling back to storage item."""
    if hass.services.has_service(SCHEDULE_DOMAIN, "get_schedule"):
        try:
            response = await hass.services.async_call(
                SCHEDULE_DOMAIN,
                "get_schedule",
                {"entity_id": entity_id},
                blocking=True,
                return_response=True,
            )
            if isinstance(response, dict):
                if entity_id in response and isinstance(response[entity_id], dict):
                    return _normalize_raw_blocks(response[entity_id])
                if any(day in response for day in DAYS_OF_WEEK):
                    return _normalize_raw_blocks(response)
        except Exception as err:  # noqa: BLE001 - fall back to storage item
            _LOGGER.debug(
                "schedule.get_schedule failed for %s (%s); checking storage",
                entity_id,
                err,
            )
    if isinstance(storage_item, dict):
        return _normalize_raw_blocks(storage_item)
    return {day: [] for day in DAYS_OF_WEEK}


async def async_get_space_schedules(
    hass: HomeAssistant,
    manager: Any,
    space_id: str | None = None,
) -> dict[str, Any]:
    """Return all configured and dynamically attached 7-day schedules for spaces."""
    spaces_conf = list(manager.spaces_config)
    if space_id is not None:
        spaces_conf = [s for s in spaces_conf if s.get(CONF_ID) == space_id]
        if not spaces_conf:
            return {"error": f"Unknown space_id '{space_id}'."}

    collection = get_schedule_storage_collection(hass)
    space_entities = getattr(manager, "space_entities", {}) or {}
    all_schedule_owners = _collect_space_presets(manager)
    spaces_out: list[dict[str, Any]] = []

    for s_conf in spaces_conf:
        s_id = str(s_conf.get(CONF_ID) or "")
        s_name = str(s_conf.get(CONF_NAME) or s_id)
        ent = space_entities.get(s_id)
        active_preset = getattr(ent, "preset_mode", None) if ent is not None else None
        active_schedule = (
            getattr(ent, "active_schedule_entity", None) if ent is not None else None
        )

        configured_presets: dict[str, str] = dict(s_conf.get(CONF_PRESETS) or {})
        merged_presets: dict[str, str] = dict(configured_presets)
        if ent is not None and isinstance(getattr(ent, "_presets", None), dict):
            merged_presets.update(ent._presets)

        schedules_list: list[dict[str, Any]] = []
        for preset_name, sched_eid in merged_presets.items():
            storage_id = _resolve_storage_id(hass, collection, sched_eid)
            storage_item = (
                collection.data.get(storage_id)
                if (collection is not None and storage_id is not None)
                else None
            )
            if storage_id is not None:
                origin = ScheduleOrigin.STORAGE
            elif hass.states.get(sched_eid) is not None:
                origin = ScheduleOrigin.YAML
            else:
                origin = ScheduleOrigin.UNKNOWN

            days_blocks = await _async_read_schedule_days(hass, sched_eid, storage_item)
            all_preset_names = {
                p_name for _, _, p_name in all_schedule_owners.get(sched_eid, [])
            } | {preset_name}
            butler_owned = _is_butler_owned_schedule(
                hass, sched_eid, all_preset_names, storage_item
            )
            foreign = is_foreign_schedule(days_blocks) or (
                isinstance(storage_item, dict)
                and is_foreign_schedule(_normalize_raw_blocks(storage_item))
            )
            locked = bool(manager.is_schedule_locked(sched_eid))
            editable = (
                origin == ScheduleOrigin.STORAGE
                and not butler_owned
                and not foreign
                and not locked
            )

            schedules_list.append(
                {
                    "preset_name": preset_name,
                    "entity_id": sched_eid,
                    "is_active": sched_eid == active_schedule
                    and preset_name == active_preset,
                    "is_dynamic": preset_name not in configured_presets,
                    "origin": origin.value,
                    "is_yaml": origin == ScheduleOrigin.YAML,
                    "is_butler_owned": butler_owned,
                    "is_foreign": foreign,
                    "locked_for_editing": locked,
                    "editable": editable,
                    "days": days_blocks,
                }
            )

        supports_cooling = bool(
            getattr(ent, "_supports_cooling", True) if ent is not None else True
        )
        raw_hvac_modes = getattr(ent, "hvac_modes", None) if ent is not None else None
        if raw_hvac_modes:
            supported_hvac_modes = [
                m.value if hasattr(m, "value") else str(m) for m in raw_hvac_modes
            ]
        else:
            supported_hvac_modes = (
                [
                    HVACMode.HEAT_COOL.value,
                    HVACMode.HEAT.value,
                    HVACMode.COOL.value,
                    HVACMode.OFF.value,
                ]
                if supports_cooling
                else [HVACMode.HEAT.value, HVACMode.OFF.value]
            )

        spaces_out.append(
            {
                "space_id": s_id,
                "space_name": s_name,
                "supports_cooling": supports_cooling,
                "supported_hvac_modes": supported_hvac_modes,
                "active_preset": active_preset,
                "schedules": schedules_list,
            }
        )

    return {"spaces": spaces_out}


def _validate_and_normalize_days(
    days: Any,
    existing_item: dict[str, Any],
) -> tuple[dict[str, list[dict[str, Any]]], list[str]]:
    """Validate requested day blocks and merge onto existing 7-day storage payload."""
    if not isinstance(days, dict) or not days:
        raise ValueError("'days' must be a non-empty object keyed by weekday names.")

    unknown_keys = [k for k in days if k not in DAYS_OF_WEEK]
    if unknown_keys:
        raise ValueError(
            f"Unknown weekday keys: {', '.join(sorted(str(k) for k in unknown_keys))}. "
            f"Expected subset of {', '.join(DAYS_OF_WEEK)}."
        )

    merged_existing = _normalize_raw_blocks(existing_item)
    updated_days: list[str] = []
    result: dict[str, list[dict[str, Any]]] = dict(merged_existing)

    for day in DAYS_OF_WEEK:
        if day not in days:
            continue
        raw_blocks = days[day]
        if not isinstance(raw_blocks, list):
            raise ValueError(f"Day '{day}' must be a list of schedule blocks.")
        parsed_day: list[tuple[int, int, dict[str, Any]]] = []
        for idx, blk in enumerate(raw_blocks):
            if not isinstance(blk, dict):
                raise ValueError(f"{day}[{idx}] must be an object.")
            start_s, from_str = _parse_time_to_seconds(
                blk.get(CONF_FROM), field=f"{day}[{idx}].from"
            )
            end_s, to_str = _parse_time_to_seconds(
                blk.get(CONF_TO), field=f"{day}[{idx}].to"
            )
            if start_s >= end_s:
                raise ValueError(
                    f"{day}[{idx}] 'from' ({from_str}) must be strictly before 'to' ({to_str})."
                )
            data = blk.get(CONF_DATA)
            if not isinstance(data, dict):
                raise ValueError(
                    f"{day}[{idx}].data must be an object containing hvac_mode and setpoints."
                )
            raw_mode = data.get("hvac_mode")
            if (
                not isinstance(raw_mode, str)
                or raw_mode.strip().lower() not in _ALLOWED_HVAC_MODES
            ):
                raise ValueError(
                    f"{day}[{idx}].data.hvac_mode must be one of {sorted(_ALLOWED_HVAC_MODES)}."
                )
            hvac_mode = raw_mode.strip().lower()
            clean_data: dict[str, Any] = {"hvac_mode": hvac_mode}

            raw_heat = data.get("heat_to")
            raw_cool = data.get("cool_to")
            heat_to: float | None = None
            cool_to: float | None = None

            if hvac_mode in (HVACMode.HEAT.value, HVACMode.HEAT_COOL.value):
                if raw_heat is None:
                    raise ValueError(
                        f"{day}[{idx}].data.heat_to is required for hvac_mode='{hvac_mode}'."
                    )
                heat_to = _parse_setpoint(raw_heat, f"{day}[{idx}].data.heat_to")
                clean_data["heat_to"] = heat_to
            elif raw_heat is not None:
                heat_to = _parse_setpoint(raw_heat, f"{day}[{idx}].data.heat_to")
                clean_data["heat_to"] = heat_to

            if hvac_mode in (HVACMode.COOL.value, HVACMode.HEAT_COOL.value):
                if raw_cool is None:
                    raise ValueError(
                        f"{day}[{idx}].data.cool_to is required for hvac_mode='{hvac_mode}'."
                    )
                cool_to = _parse_setpoint(raw_cool, f"{day}[{idx}].data.cool_to")
                clean_data["cool_to"] = cool_to
            elif raw_cool is not None:
                cool_to = _parse_setpoint(raw_cool, f"{day}[{idx}].data.cool_to")
                clean_data["cool_to"] = cool_to

            if heat_to is not None and cool_to is not None and heat_to > cool_to:
                raise ValueError(
                    f"{day}[{idx}] heat_to ({heat_to}) cannot exceed cool_to ({cool_to})."
                )

            parsed_day.append(
                (
                    start_s,
                    end_s,
                    {
                        CONF_FROM: from_str,
                        CONF_TO: to_str,
                        CONF_DATA: clean_data,
                    },
                )
            )

        parsed_day.sort(key=lambda item: (item[0], item[1]))
        for i in range(1, len(parsed_day)):
            prev_end = parsed_day[i - 1][1]
            curr_start = parsed_day[i][0]
            if curr_start < prev_end:
                raise ValueError(
                    f"{day} has overlapping schedule blocks "
                    f"({parsed_day[i - 1][2][CONF_FROM]}-{parsed_day[i - 1][2][CONF_TO]} and "
                    f"{parsed_day[i][2][CONF_FROM]}-{parsed_day[i][2][CONF_TO]})."
                )
        result[day] = [item[2] for item in parsed_day]
        updated_days.append(day)

    return result, updated_days


async def async_update_space_schedule(
    hass: HomeAssistant,
    manager: Any,
    entity_id: str,
    days: dict[str, Any],
) -> dict[str, Any]:
    """Validate and update an editable HVAC Fusion native storage schedule."""
    clean_eid = str(entity_id or "").strip()
    if not clean_eid.startswith(f"{SCHEDULE_DOMAIN}."):
        return {"error": f"Invalid schedule entity_id '{clean_eid}'."}

    attached = _collect_space_presets(manager)
    owners = attached.get(clean_eid)
    if not owners:
        return {
            "error": (
                f"Schedule '{clean_eid}' is not attached to any HVAC Fusion space preset."
            )
        }

    preset_names = {p_name for _, _, p_name in owners}
    if manager.is_schedule_locked(clean_eid):
        return {
            "error": (
                f"Schedule '{clean_eid}' is currently locked for editing in the UI."
            )
        }

    collection = get_schedule_storage_collection(hass)
    if collection is None:
        return {"error": "Home Assistant ScheduleStorageCollection is unavailable."}

    storage_id = _resolve_storage_id(hass, collection, clean_eid)
    if storage_id is None:
        return {
            "error": (
                f"Schedule '{clean_eid}' is YAML-defined or not registered in Home Assistant "
                "storage and cannot be edited."
            )
        }

    existing_item = collection.data.get(storage_id)
    if not isinstance(existing_item, dict):
        return {"error": f"Storage data missing for schedule '{clean_eid}'."}

    if _is_butler_owned_schedule(hass, clean_eid, preset_names, existing_item):
        return {
            "error": (
                f"Schedule '{clean_eid}' is owned by HVAC Butler and cannot be modified "
                "through HVAC Fusion."
            )
        }

    existing_blocks = await _async_read_schedule_days(hass, clean_eid, existing_item)
    storage_blocks = _normalize_raw_blocks(existing_item)
    if is_foreign_schedule(existing_blocks) or is_foreign_schedule(storage_blocks):
        return {
            "error": (
                f"Schedule '{clean_eid}' contains non-HVAC payloads and is read-only."
            )
        }

    try:
        normalized_week, updated_days = _validate_and_normalize_days(
            days, existing_item
        )
    except ValueError as err:
        return {"error": str(err)}

    # Reject cooling blocks on spaces whose thermostats do not support cooling
    space_entities = getattr(manager, "space_entities", None) or {}
    for owner_space_id, owner_space_name, _ in owners:
        owner_ent = space_entities.get(owner_space_id)
        if owner_ent is not None and not getattr(owner_ent, "_supports_cooling", True):
            for day_name in updated_days:
                for blk in normalized_week.get(day_name, []):
                    blk_mode = (blk.get(CONF_DATA) or {}).get("hvac_mode")
                    if blk_mode == HVACMode.COOL.value:
                        return {
                            "error": (
                                f"Space '{owner_space_name}' ({owner_space_id}) does not support "
                                f"cooling; cannot write hvac_mode='cool' on {day_name}."
                            )
                        }

    update_payload: dict[str, Any] = {
        CONF_NAME: existing_item.get(
            CONF_NAME, clean_eid.removeprefix(f"{SCHEDULE_DOMAIN}.")
        ),
        **{day: normalized_week[day] for day in DAYS_OF_WEEK},
    }
    if existing_item.get(CONF_ICON):
        update_payload[CONF_ICON] = existing_item[CONF_ICON]

    try:
        await collection.async_update_item(storage_id, update_payload)
    except Exception as err:  # noqa: BLE001 - surface storage failure cleanly
        return {"error": f"Failed to update schedule '{clean_eid}': {err}"}

    space_entities = getattr(manager, "space_entities", {}) or {}
    refreshed_spaces: list[str] = []
    for s_id, ent in space_entities.items():
        if getattr(ent, "active_schedule_entity", None) == clean_eid:
            if hasattr(ent, "async_update_from_schedule"):
                await ent.async_update_from_schedule()
            refreshed_spaces.append(s_id)

    if hasattr(manager, "async_evaluate"):
        await manager.async_evaluate()

    return {
        "entity_id": clean_eid,
        "storage_id": storage_id,
        "updated_days": updated_days,
        "refreshed_spaces": refreshed_spaces,
        "days": normalized_week,
    }
