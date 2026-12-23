"""Diagnostic snapshot, bounded calibration updates, and version-gated config backups.

Enforces strict safety & hardware-membership boundaries for MCP/LLM callers:
- Calibration updates may ONLY modify whitelisted calibration fields on existing
  producers, spaces, emitters, and outdoor fallback sensors.
- Adding/deleting producers/spaces/emitters, changing physical actuation `entity_id`s,
  flipping `control_enabled`, or changing `heat_pump_safety_band_f` remain strictly
  GUI-only.
- Config backups carry the manifest integration version and refuse cross-version
  restores; restoring preserves current GUI-only safety & hardware membership fields.
"""

from __future__ import annotations

import copy
import json
import logging
import math
import re
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import CONF_ENTITY_ID, CONF_ID, CONF_NAME, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from hvac_crossover import (
    BoilerResetMode,
    EmitterType,
    ModulatingBoilerProducer,
    ProducerType,
)

from .const import (
    CONF_BASE_WEIGHT,
    CONF_CALIBRATION_NOTES,
    CONF_CEILING_HEIGHT,
    CONF_CONTROL_ENABLED,
    CONF_CYCLING_BAND,
    CONF_DEMAND_RAMP_BASE_TEMP_F,
    CONF_DEMAND_RAMP_MAX_TEMP_F,
    CONF_DEMAND_RAMP_RATE_F_PER_MIN,
    CONF_DESIGN_GPM,
    CONF_EMITTERS,
    CONF_ENVELOPE_SCORE,
    CONF_EVALUATION_INTERVAL_MINUTES,
    CONF_FLOOR_AREA,
    CONF_FUEL_TYPE,
    CONF_HAS_OUTDOOR_RESET,
    CONF_HEAT_PUMP_SAFETY_BAND_F,
    CONF_HYDRONIC_ELEMENTS,
    CONF_HYDRONIC_TYPE,
    CONF_LOAD_FACTOR,
    CONF_MAX_COMFORT_BOOST_F,
    CONF_NOMINAL_BTU,
    CONF_OCCUPANCY_SENSORS,
    CONF_OFFSET,
    CONF_OUTDOOR_TEMPERATURE_ENTITY,
    CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES,
    CONF_PRIMARY_FLOW_GPM,
    CONF_PRIORITY,
    CONF_PRODUCER,
    CONF_PRODUCERS,
    CONF_PROFILE,
    CONF_RESET_MODE,
    CONF_ROOM_ID,
    CONF_SENSOR_KIND,
    CONF_SENSOR_OFFSET_F,
    CONF_SHARED_BOILER_ROLE,
    CONF_SPACES,
    CONF_TARIFFS,
    CONF_TEMP_SENSOR,
    CONF_TEMP_SENSORS,
    CONF_THERMAL_MASS,
    CONF_TYPE,
    CONF_WINDOW_SENSOR,
    CONF_ZONE_ID,
    CONFIG_BACKUP_SCHEMA_VERSION,
    DEFAULT_CYCLING_BAND,
    DEFAULT_DEMAND_RAMP_BASE_TEMP_F,
    DEFAULT_DEMAND_RAMP_MAX_TEMP_F,
    DEFAULT_ENVELOPE_SCORE,
    DEFAULT_EVALUATION_INTERVAL_MINUTES,
    DEFAULT_HEAT_PUMP_SAFETY_BAND_F,
    DEFAULT_MAX_COMFORT_BOOST_F,
    DEFAULT_THERMAL_MASS,
    DOMAIN,
    MAX_CALIBRATION_NOTES,
    EmitterConfigType,
    OccupancySensorKind,
    TempSensorKind,
)
from .cost_tracker import estimate_space_recovery_rates
from .history_io import get_scoped_history_entities
from .profile_store import (
    CUSTOM_PROFILE_PREFIX,
    _map_producer_category,
    async_fetch_remote_index,
    async_list_custom_profiles,
    normalize_profile_id,
    resolve_profile_path,
)

_LOGGER = logging.getLogger(__name__)

_MANIFEST_PATH = Path(__file__).resolve().parent / "manifest.json"
_CACHED_MANIFEST_VERSION: str | None = None
MAX_CALIBRATION_NOTE_LENGTH = 800
_ENTITY_ID_RE = re.compile(r"^[a-z0-9_]+\.[a-z0-9_]+\Z")
_PROFILE_REF_RE = re.compile(r"^(?:custom/)?[a-z0-9][a-z0-9_-]*/[a-z0-9][a-z0-9_-]*\Z")
_EMITTER_INDEX_RE = re.compile(r"^(?:0|[1-9][0-9]*)\Z")

_MODULATING_BOILER_TYPES = frozenset({"boiler", ProducerType.MODULATING_BOILER.value})
_HEAT_PUMP_TYPES = frozenset({"heat_pump", ProducerType.INVERTER_HEAT_PUMP.value})
_PRODUCER_CATEGORY_MATCHERS: dict[str, frozenset[str]] = {
    "heat_pump": frozenset({"heat_pump"}),
    ProducerType.INVERTER_HEAT_PUMP.value: frozenset({"heat_pump"}),
    "boiler": frozenset({ProducerType.MODULATING_BOILER.value, "boiler"}),
    ProducerType.MODULATING_BOILER.value: frozenset(
        {ProducerType.MODULATING_BOILER.value, "boiler"}
    ),
    ProducerType.ATMOSPHERIC_BOILER.value: frozenset(
        {ProducerType.ATMOSPHERIC_BOILER.value}
    ),
    ProducerType.STEAM_BOILER.value: frozenset(
        {ProducerType.STEAM_BOILER.value, ProducerType.ATMOSPHERIC_BOILER.value}
    ),
    ProducerType.FURNACE.value: frozenset({ProducerType.FURNACE.value}),
}

_BOILER_NUMERIC_SPECS: tuple[tuple[str, float, float, int], ...] = (
    (CONF_DEMAND_RAMP_BASE_TEMP_F, 80.0, 180.0, 1),
    (CONF_DEMAND_RAMP_RATE_F_PER_MIN, 0.05, 5.0, 3),
    (CONF_DEMAND_RAMP_MAX_TEMP_F, 100.0, 200.0, 1),
    (CONF_PRIMARY_FLOW_GPM, 1.0, 50.0, 2),
)
_BOILER_ONLY_KEYS = frozenset(
    {CONF_RESET_MODE, *(spec[0] for spec in _BOILER_NUMERIC_SPECS)}
)
_HYDRONIC_ELEMENT_FLOAT_SPECS: tuple[tuple[str, float, float, int], ...] = (
    ("length_ft", 0.5, 500.0, 2),
    ("rated_btu_at_180f", 500.0, 200000.0, 1),
    ("fan_speed_factor", 0.2, 1.5, 3),
    ("aquastat_cutin_f", 70.0, 160.0, 1),
    ("exponent", 0.8, 2.0, 3),
)

_ALLOWED_TOP_LEVEL_UPDATE_KEYS = frozenset(
    {
        CONF_OUTDOOR_TEMPERATURE_ENTITY,
        CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES,
        CONF_PRODUCERS,
        CONF_SPACES,
    }
)
_ALLOWED_PRODUCER_UPDATE_KEYS = frozenset({CONF_PROFILE, *_BOILER_ONLY_KEYS})
_SPACE_SCALAR_AND_SENSOR_KEYS = (
    CONF_ENVELOPE_SCORE,
    CONF_THERMAL_MASS,
    CONF_LOAD_FACTOR,
    CONF_TEMP_SENSOR,
    CONF_TEMP_SENSORS,
    CONF_OCCUPANCY_SENSORS,
)
_ALLOWED_SPACE_UPDATE_KEYS = frozenset({*_SPACE_SCALAR_AND_SENSOR_KEYS, CONF_EMITTERS})
_ALLOWED_EMITTER_UPDATE_KEYS = frozenset(
    {CONF_OFFSET, CONF_DESIGN_GPM, CONF_HYDRONIC_ELEMENTS}
)
_ALLOWED_TEMP_SENSOR_DICT_KEYS = frozenset(
    {
        CONF_ENTITY_ID,
        CONF_SENSOR_KIND,
        CONF_SENSOR_OFFSET_F,
        CONF_ROOM_ID,
        CONF_BASE_WEIGHT,
    }
)
_ALLOWED_OCC_SENSOR_DICT_KEYS = frozenset(
    {CONF_ENTITY_ID, CONF_SENSOR_KIND, CONF_ROOM_ID}
)
_ALLOWED_HYDRONIC_ELEMENT_KEYS = frozenset(
    {"emitter_type", *(spec[0] for spec in _HYDRONIC_ELEMENT_FLOAT_SPECS)}
)
_TEMP_SENSOR_DOMAINS = frozenset({Platform.SENSOR.value, Platform.CLIMATE.value})
_OCC_SENSOR_DOMAINS = frozenset(
    {
        Platform.BINARY_SENSOR.value,
        Platform.LIGHT.value,
        Platform.SWITCH.value,
        Platform.MEDIA_PLAYER.value,
    }
)
_OUTDOOR_FALLBACK_DOMAINS = frozenset({Platform.SENSOR.value, Platform.WEATHER.value})

_RecordFn = Callable[[str, Any, Any], None]


# ------------------------------------------------------------------
# Manifest Version & Config Entry Resolution
# ------------------------------------------------------------------


def _read_manifest_version_sync() -> str:
    """Synchronously read the integration version from manifest.json."""
    try:
        data = json.loads(_MANIFEST_PATH.read_text(encoding="utf-8"))
        version = data.get("version")
        if isinstance(version, str) and version.strip():
            return version.strip()
    except (OSError, json.JSONDecodeError) as err:
        _LOGGER.debug("Could not read manifest version: %s", err)
    return "0.0.0"


async def async_get_integration_version(hass: HomeAssistant) -> str:
    """Return the installed HVAC Fusion version from manifest.json without blocking loop."""
    global _CACHED_MANIFEST_VERSION
    if _CACHED_MANIFEST_VERSION is None:
        _CACHED_MANIFEST_VERSION = await hass.async_add_executor_job(
            _read_manifest_version_sync
        )
    return _CACHED_MANIFEST_VERSION


def get_active_config_entry(
    hass: HomeAssistant, manager: Any | None = None
) -> ConfigEntry | None:
    """Resolve the active HVAC Fusion ConfigEntry."""
    config_entries = getattr(hass, "config_entries", None)
    if config_entries is None:
        return None
    entry_id = getattr(manager, "entry_id", None) if manager is not None else None
    if entry_id:
        entry = config_entries.async_get_entry(entry_id)
        if entry is not None:
            return entry
    entries = config_entries.async_entries(DOMAIN)
    return entries[0] if entries else None


# ------------------------------------------------------------------
# Primitive & Shared Field Validators
# ------------------------------------------------------------------


def _parse_bounded_float(
    val: Any, *, field: str, lo: float, hi: float, allow_none: bool = False
) -> float | None:
    """Validate a finite non-boolean numeric value within [lo, hi]."""
    if val is None:
        if allow_none:
            return None
        raise ValueError(f"'{field}' cannot be null.")
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise ValueError(f"'{field}' must be a number.")
    try:
        parsed = float(val)
    except (ValueError, TypeError, OverflowError) as err:
        raise ValueError(f"'{field}' is out of representable numeric range.") from err
    if not math.isfinite(parsed):
        raise ValueError(f"'{field}' must be finite.")
    if not (lo <= parsed <= hi):
        raise ValueError(f"'{field}' ({parsed}) must be within [{lo}, {hi}].")
    return parsed


def _apply_bounded_float_field(
    target: dict[str, Any],
    key: str,
    raw_val: Any,
    *,
    field: str,
    path: str,
    lo: float,
    hi: float,
    digits: int,
    allow_none: bool,
    record: _RecordFn,
    int_if_whole: bool = False,
) -> None:
    """Parse a bounded float, store or pop on `target[key]`, and record diff."""
    before = target.get(key)
    parsed = _parse_bounded_float(
        raw_val, field=field, lo=lo, hi=hi, allow_none=allow_none
    )
    if parsed is None:
        target.pop(key, None)
        after: Any = None
    else:
        rounded = round(parsed, digits)
        after = int(rounded) if (int_if_whole and rounded.is_integer()) else rounded
        target[key] = after
    record(path, before, after)


def _is_own_hvac_fusion_entity(
    hass: HomeAssistant, manager: Any | None, entity_id: str
) -> bool:
    """Return True if entity_id belongs to HVAC Fusion (works even when manager is None)."""
    sensor_runtime = getattr(manager, "_sensor_runtime", None)
    if sensor_runtime is not None and sensor_runtime.is_own_entity(entity_id):
        return True
    try:
        ent_reg = er.async_get(hass)
        ent_entry = ent_reg.async_get(entity_id) if ent_reg else None
        if ent_entry is not None and getattr(ent_entry, "platform", None) == DOMAIN:
            return True
    except Exception:  # noqa: BLE001 - safe under lightweight mocked hass
        pass
    return False


def _validate_entity_id(
    hass: HomeAssistant,
    raw: Any,
    *,
    field: str,
    manager: Any | None,
    allowed_domains: frozenset[str] | None = None,
) -> str:
    """Validate HA entity_id format, optional domain allow-list, and reject own entities."""
    if not isinstance(raw, str) or not _ENTITY_ID_RE.match(raw.strip()):
        raise ValueError(f"'{field}' must be a valid Home Assistant entity_id.")
    eid = raw.strip()
    if allowed_domains is not None:
        dom = eid.split(".", 1)[0]
        if dom not in allowed_domains:
            raise ValueError(
                f"'{field}' entity '{eid}' must use one of domains {sorted(allowed_domains)}."
            )
    if _is_own_hvac_fusion_entity(hass, manager, eid):
        raise ValueError(
            f"'{field}' cannot reference HVAC Fusion's own entity '{eid}'."
        )
    return eid


def _validate_sensor_pool(
    hass: HomeAssistant,
    raw_list: Any,
    *,
    field_prefix: str,
    manager: Any | None,
    allowed_domains: frozenset[str],
    valid_kinds: set[str],
    allowed_dict_keys: frozenset[str],
    allow_calibration_fields: bool,
) -> list[Any]:
    """Validate a space temperature or occupancy sensor pool (strings or rich dicts)."""
    if not isinstance(raw_list, list):
        raise ValueError(f"{field_prefix} must be a list.")
    out: list[Any] = []
    seen: set[str] = set()
    for idx, item in enumerate(raw_list):
        prefix = f"{field_prefix}[{idx}]"
        if isinstance(item, str):
            eid = _validate_entity_id(
                hass,
                item,
                field=prefix,
                manager=manager,
                allowed_domains=allowed_domains,
            )
            if eid not in seen:
                seen.add(eid)
                out.append(eid)
            continue
        if not isinstance(item, dict):
            raise ValueError(f"{prefix} must be an entity_id string or object.")
        unknown = set(item.keys()) - allowed_dict_keys
        if unknown:
            raise ValueError(
                f"{prefix} has unsupported keys: {', '.join(sorted(unknown))}."
            )
        eid = _validate_entity_id(
            hass,
            item.get(CONF_ENTITY_ID),
            field=f"{prefix}.entity_id",
            manager=manager,
            allowed_domains=allowed_domains,
        )
        if eid in seen:
            continue
        seen.add(eid)
        clean: dict[str, Any] = {CONF_ENTITY_ID: eid}
        if item.get(CONF_SENSOR_KIND) is not None:
            raw_kind = str(item[CONF_SENSOR_KIND]).strip().lower()
            if raw_kind not in valid_kinds:
                raise ValueError(f"{prefix}.kind must be one of {sorted(valid_kinds)}.")
            clean[CONF_SENSOR_KIND] = raw_kind
        if item.get(CONF_ROOM_ID) is not None:
            rid = str(item[CONF_ROOM_ID]).strip()
            if not rid or len(rid) > 64:
                raise ValueError(
                    f"{prefix}.room_id must be a non-empty string (<= 64 chars)."
                )
            clean[CONF_ROOM_ID] = rid
        if allow_calibration_fields:
            if item.get(CONF_SENSOR_OFFSET_F) is not None:
                clean[CONF_SENSOR_OFFSET_F] = round(
                    float(
                        _parse_bounded_float(
                            item[CONF_SENSOR_OFFSET_F],
                            field=f"{prefix}.offset_f",
                            lo=-15.0,
                            hi=15.0,
                        )
                    ),
                    2,
                )
            if item.get(CONF_BASE_WEIGHT) is not None:
                clean[CONF_BASE_WEIGHT] = round(
                    float(
                        _parse_bounded_float(
                            item[CONF_BASE_WEIGHT],
                            field=f"{prefix}.base_weight",
                            lo=0.05,
                            hi=5.0,
                        )
                    ),
                    2,
                )
        out.append(clean if len(clean) > 1 else eid)
    return out


def _validate_hydronic_elements(
    raw_list: Any, *, field_prefix: str
) -> list[dict[str, Any]]:
    """Validate a list of passive hydronic radiation sub-element dicts."""
    if not isinstance(raw_list, list):
        raise ValueError(f"{field_prefix} must be a list of element objects.")
    if len(raw_list) > 20:
        raise ValueError(f"{field_prefix} cannot contain more than 20 elements.")
    valid_types = {et.value for et in EmitterType}
    parsed: list[dict[str, Any]] = []
    for idx, el in enumerate(raw_list):
        p = f"{field_prefix}[{idx}]"
        if not isinstance(el, dict):
            raise ValueError(f"{p} must be an object.")
        unknown = set(el.keys()) - _ALLOWED_HYDRONIC_ELEMENT_KEYS
        if unknown:
            raise ValueError(f"{p} has unsupported keys: {', '.join(sorted(unknown))}.")
        raw_et = str(el.get("emitter_type") or "").strip().lower()
        if raw_et not in valid_types:
            raise ValueError(f"{p}.emitter_type must be one of {sorted(valid_types)}.")
        clean: dict[str, Any] = {"emitter_type": raw_et}
        for key, lo, hi, digits in _HYDRONIC_ELEMENT_FLOAT_SPECS:
            if el.get(key) is not None:
                clean[key] = round(
                    float(
                        _parse_bounded_float(el[key], field=f"{p}.{key}", lo=lo, hi=hi)
                    ),
                    digits,
                )
        if "length_ft" not in clean and "rated_btu_at_180f" not in clean:
            raise ValueError(
                f"{p} must specify at least 'length_ft' or 'rated_btu_at_180f'."
            )
        parsed.append(clean)
    return parsed


def _read_local_profile_category_sync(
    hass: HomeAssistant, canonical_profile_id: str
) -> str | None:
    """Resolve a validated canonical profile ID locally and return its category, or None."""
    resolved = resolve_profile_path(canonical_profile_id, hass)
    path = Path(resolved)
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict):
        return None
    return _map_producer_category(str(data.get("producer_type") or ""))


async def _async_validate_profile_reference(
    hass: HomeAssistant,
    profile_id: str,
    expected_producer_type: str | None = None,
) -> str:
    """Validate profile slug format, existence, and producer-type compatibility."""
    if not isinstance(profile_id, str) or not profile_id.strip():
        raise ValueError("'profile' must be a non-empty profile identifier.")
    norm = normalize_profile_id(profile_id)
    if not _PROFILE_REF_RE.match(norm):
        raise ValueError(
            f"Invalid profile identifier {profile_id!r}; expected "
            "'<make>/<model>.json' or 'custom/<make>/<model>.json'."
        )
    canonical = f"{norm}.json"
    profile_category = await hass.async_add_executor_job(
        _read_local_profile_category_sync, hass, canonical
    )
    if profile_category is None:
        for item in await async_fetch_remote_index(hass):
            if (
                isinstance(item, dict)
                and normalize_profile_id(str(item.get("value") or "")) == norm
            ):
                profile_category = str(item.get("category") or "")
                break

    if not profile_category:
        raise ValueError(
            f"Profile '{profile_id}' was not found in bundled, custom, or remote profiles."
        )

    if expected_producer_type:
        allowed_cats = _PRODUCER_CATEGORY_MATCHERS.get(expected_producer_type)
        if allowed_cats is not None and profile_category not in allowed_cats:
            raise ValueError(
                f"Profile '{canonical}' (category '{profile_category}') is incompatible "
                f"with producer type '{expected_producer_type}'."
            )
    return canonical


def _validate_calibration_notes_list(raw_notes: Any) -> list[dict[str, Any]]:
    """Validate backed-up calibration_notes list before restoring."""
    if raw_notes is None:
        return []
    if not isinstance(raw_notes, list):
        raise ValueError("backup.options.calibration_notes must be a list.")
    cleaned: list[dict[str, Any]] = []
    for idx, item in enumerate(raw_notes[-MAX_CALIBRATION_NOTES:]):
        if not isinstance(item, dict):
            raise ValueError(
                f"backup.options.calibration_notes[{idx}] must be an object."
            )
        ts = item.get("timestamp")
        note_txt = item.get("note")
        if not isinstance(ts, str) or not ts.strip() or len(ts) > 64:
            raise ValueError(
                f"backup.options.calibration_notes[{idx}].timestamp must be a valid string."
            )
        if not isinstance(note_txt, str) or not note_txt.strip():
            raise ValueError(
                f"backup.options.calibration_notes[{idx}].note must be a non-empty string."
            )
        raw_paths = item.get("changed_paths", [])
        if not isinstance(raw_paths, list) or not all(
            isinstance(p, str) and len(p) <= 128 for p in raw_paths
        ):
            raise ValueError(
                f"backup.options.calibration_notes[{idx}].changed_paths must be a list of strings."
            )
        cleaned.append(
            {
                "timestamp": ts.strip(),
                "note": note_txt.strip()[:MAX_CALIBRATION_NOTE_LENGTH],
                "changed_paths": list(raw_paths),
            }
        )
    return cleaned


# ------------------------------------------------------------------
# Shared Patch Applicators (reused by update_calibration & restore_config_backup)
# ------------------------------------------------------------------


def _apply_outdoor_primary(
    hass: HomeAssistant,
    manager: Any | None,
    target_opts: dict[str, Any],
    raw_primary: Any,
    *,
    fallback_default: Any,
    allow_none_skip: bool,
    field_prefix: str,
    record: _RecordFn,
) -> Any:
    """Validate and apply primary outdoor_temperature_entity onto `target_opts`."""
    current = target_opts.get(CONF_OUTDOOR_TEMPERATURE_ENTITY) or fallback_default
    if raw_primary is None:
        if allow_none_skip:
            return current
        raise ValueError(f"{field_prefix} must be a valid sensor or weather entity_id.")
    eid = _validate_entity_id(
        hass,
        raw_primary,
        field=field_prefix,
        manager=manager,
        allowed_domains=_OUTDOOR_FALLBACK_DOMAINS,
    )
    target_opts[CONF_OUTDOOR_TEMPERATURE_ENTITY] = eid
    record(CONF_OUTDOOR_TEMPERATURE_ENTITY, current, eid)
    return eid


def _apply_outdoor_fallbacks(
    hass: HomeAssistant,
    manager: Any | None,
    target_opts: dict[str, Any],
    raw_fb: Any,
    *,
    primary_out: Any,
    field_prefix: str,
    record: _RecordFn,
) -> None:
    """Validate and apply outdoor_temperature_fallback_entities onto `target_opts`."""
    before = list(target_opts.get(CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES) or [])
    if raw_fb is None:
        target_opts.pop(CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES, None)
        record(CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES, before, [])
        return
    if not isinstance(raw_fb, list):
        raise ValueError(f"{field_prefix} must be a list of entity_ids.")
    cleaned: list[str] = []
    for idx, item in enumerate(raw_fb):
        eid = _validate_entity_id(
            hass,
            item,
            field=f"{field_prefix}[{idx}]",
            manager=manager,
            allowed_domains=_OUTDOOR_FALLBACK_DOMAINS,
        )
        if eid != primary_out and eid not in cleaned:
            cleaned.append(eid)
    if cleaned:
        target_opts[CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES] = cleaned
    else:
        target_opts.pop(CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES, None)
    record(CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES, before, cleaned)


async def _async_apply_producer_patch(
    hass: HomeAssistant,
    p_id: str,
    p_conf: dict[str, Any],
    patch: dict[str, Any],
    *,
    field_prefix: str,
    allow_none_profile: bool,
    record: _RecordFn,
) -> None:
    """Validate and apply a calibration patch onto an existing producer dict."""
    p_type_str = str(p_conf.get(CONF_TYPE) or "")
    is_mod_boiler = p_type_str in _MODULATING_BOILER_TYPES
    is_heat_pump = p_type_str in _HEAT_PUMP_TYPES

    if CONF_PROFILE in patch:
        raw_prof = patch[CONF_PROFILE]
        before_prof = p_conf.get(CONF_PROFILE)
        if raw_prof is None:
            if not allow_none_profile or is_heat_pump:
                raise ValueError(f"{field_prefix}.profile cannot be null.")
            p_conf.pop(CONF_PROFILE, None)
            record(f"producers.{p_id}.{CONF_PROFILE}", before_prof, None)
        else:
            canonical = await _async_validate_profile_reference(
                hass, raw_prof, expected_producer_type=p_type_str
            )
            p_conf[CONF_PROFILE] = canonical
            record(f"producers.{p_id}.{CONF_PROFILE}", before_prof, canonical)

    if any(k in patch for k in _BOILER_ONLY_KEYS) and not is_mod_boiler:
        raise ValueError(
            f"Producer '{p_id}' is type '{p_type_str}'; boiler reset/flow "
            "parameters apply only to modulating boilers."
        )

    if CONF_RESET_MODE in patch:
        before_rm = p_conf.get(CONF_RESET_MODE)
        raw_rm = patch[CONF_RESET_MODE]
        if raw_rm is None:
            p_conf.pop(CONF_RESET_MODE, None)
            after_rm: str | None = None
        else:
            rm_str = str(raw_rm).strip().lower()
            valid_modes = {m.value for m in BoilerResetMode}
            if rm_str not in valid_modes:
                raise ValueError(
                    f"{field_prefix}.reset_mode must be one of {sorted(valid_modes)} or null."
                )
            p_conf[CONF_RESET_MODE] = rm_str
            after_rm = rm_str
        record(f"producers.{p_id}.{CONF_RESET_MODE}", before_rm, after_rm)

    for key, lo, hi, digits in _BOILER_NUMERIC_SPECS:
        if key in patch:
            _apply_bounded_float_field(
                p_conf,
                key,
                patch[key],
                field=f"{field_prefix}.{key}",
                path=f"producers.{p_id}.{key}",
                lo=lo,
                hi=hi,
                digits=digits,
                allow_none=True,
                record=record,
            )

    if is_mod_boiler:
        eff_base = p_conf.get(
            CONF_DEMAND_RAMP_BASE_TEMP_F, DEFAULT_DEMAND_RAMP_BASE_TEMP_F
        )
        eff_max = p_conf.get(
            CONF_DEMAND_RAMP_MAX_TEMP_F, DEFAULT_DEMAND_RAMP_MAX_TEMP_F
        )
        if (
            isinstance(eff_base, (int, float))
            and isinstance(eff_max, (int, float))
            and eff_base > eff_max
        ):
            raise ValueError(
                f"{field_prefix}: effective demand_ramp_base_temp_f ({eff_base}) "
                f"cannot exceed demand_ramp_max_temp_f ({eff_max})."
            )


def _apply_space_patch(
    hass: HomeAssistant,
    manager: Any | None,
    s_id: str,
    s_conf: dict[str, Any],
    patch: dict[str, Any],
    *,
    field_prefix: str,
    allow_none_core: bool,
    record: _RecordFn,
) -> None:
    """Validate and apply scalar and sensor-pool calibration fields onto a space dict."""
    if CONF_ENVELOPE_SCORE in patch:
        _apply_bounded_float_field(
            s_conf,
            CONF_ENVELOPE_SCORE,
            patch[CONF_ENVELOPE_SCORE],
            field=f"{field_prefix}.{CONF_ENVELOPE_SCORE}",
            path=f"spaces.{s_id}.{CONF_ENVELOPE_SCORE}",
            lo=1.0,
            hi=10.0,
            digits=2,
            allow_none=allow_none_core,
            record=record,
            int_if_whole=True,
        )

    if CONF_THERMAL_MASS in patch:
        _apply_bounded_float_field(
            s_conf,
            CONF_THERMAL_MASS,
            patch[CONF_THERMAL_MASS],
            field=f"{field_prefix}.{CONF_THERMAL_MASS}",
            path=f"spaces.{s_id}.{CONF_THERMAL_MASS}",
            lo=1.0,
            hi=5.0,
            digits=2,
            allow_none=allow_none_core,
            record=record,
            int_if_whole=True,
        )

    if CONF_LOAD_FACTOR in patch:
        _apply_bounded_float_field(
            s_conf,
            CONF_LOAD_FACTOR,
            patch[CONF_LOAD_FACTOR],
            field=f"{field_prefix}.{CONF_LOAD_FACTOR}",
            path=f"spaces.{s_id}.{CONF_LOAD_FACTOR}",
            lo=0.2,
            hi=3.0,
            digits=3,
            allow_none=True,
            record=record,
        )

    if CONF_TEMP_SENSOR in patch:
        raw_primary = patch[CONF_TEMP_SENSOR]
        if raw_primary is None:
            if not allow_none_core:
                raise ValueError(
                    f"{field_prefix}.{CONF_TEMP_SENSOR} must be a valid sensor or climate entity_id."
                )
        else:
            before_primary = s_conf.get(CONF_TEMP_SENSOR)
            after_primary = _validate_entity_id(
                hass,
                raw_primary,
                field=f"{field_prefix}.{CONF_TEMP_SENSOR}",
                manager=manager,
                allowed_domains=_TEMP_SENSOR_DOMAINS,
            )
            s_conf[CONF_TEMP_SENSOR] = after_primary
            record(f"spaces.{s_id}.{CONF_TEMP_SENSOR}", before_primary, after_primary)

    sensor_pool_specs = (
        (
            CONF_TEMP_SENSORS,
            _TEMP_SENSOR_DOMAINS,
            {k.value for k in TempSensorKind},
            _ALLOWED_TEMP_SENSOR_DICT_KEYS,
            True,
        ),
        (
            CONF_OCCUPANCY_SENSORS,
            _OCC_SENSOR_DOMAINS,
            {k.value for k in OccupancySensorKind},
            _ALLOWED_OCC_SENSOR_DICT_KEYS,
            False,
        ),
    )
    for key, domains, kinds, dict_keys, allow_cal in sensor_pool_specs:
        if key not in patch:
            continue
        before_pool = s_conf.get(key, [])
        raw_pool = patch[key]
        if raw_pool is None:
            after_pool: list[Any] = []
        else:
            after_pool = _validate_sensor_pool(
                hass,
                raw_pool,
                field_prefix=f"{field_prefix}.{key}",
                manager=manager,
                allowed_domains=domains,
                valid_kinds=kinds,
                allowed_dict_keys=dict_keys,
                allow_calibration_fields=allow_cal,
            )
        if after_pool:
            s_conf[key] = after_pool
        else:
            s_conf.pop(key, None)
        record(f"spaces.{s_id}.{key}", before_pool, after_pool)


def _apply_emitter_patch(
    s_id: str,
    idx: int,
    em_conf: dict[str, Any],
    patch: dict[str, Any],
    *,
    field_prefix: str,
    allow_none_offset: bool,
    record: _RecordFn,
) -> None:
    """Validate and apply calibration fields onto an existing emitter dict."""
    is_hydronic = em_conf.get(CONF_TYPE) == EmitterConfigType.HYDRONIC.value
    if (
        CONF_DESIGN_GPM in patch or CONF_HYDRONIC_ELEMENTS in patch
    ) and not is_hydronic:
        raise ValueError(
            f"{field_prefix} is type '{em_conf.get(CONF_TYPE)}'; "
            "design_gpm and hydronic_elements apply only to hydronic emitters."
        )

    if CONF_OFFSET in patch:
        _apply_bounded_float_field(
            em_conf,
            CONF_OFFSET,
            patch[CONF_OFFSET],
            field=f"{field_prefix}.{CONF_OFFSET}",
            path=f"spaces.{s_id}.emitters[{idx}].{CONF_OFFSET}",
            lo=-10.0,
            hi=10.0,
            digits=2,
            allow_none=allow_none_offset,
            record=record,
        )

    if CONF_DESIGN_GPM in patch:
        _apply_bounded_float_field(
            em_conf,
            CONF_DESIGN_GPM,
            patch[CONF_DESIGN_GPM],
            field=f"{field_prefix}.{CONF_DESIGN_GPM}",
            path=f"spaces.{s_id}.emitters[{idx}].{CONF_DESIGN_GPM}",
            lo=0.5,
            hi=30.0,
            digits=2,
            allow_none=True,
            record=record,
        )

    if CONF_HYDRONIC_ELEMENTS in patch:
        before_els = em_conf.get(CONF_HYDRONIC_ELEMENTS)
        raw_els = patch[CONF_HYDRONIC_ELEMENTS]
        if raw_els is None or raw_els == []:
            em_conf.pop(CONF_HYDRONIC_ELEMENTS, None)
            after_els: list[dict[str, Any]] | None = None
        else:
            after_els = _validate_hydronic_elements(
                raw_els, field_prefix=f"{field_prefix}.{CONF_HYDRONIC_ELEMENTS}"
            )
            em_conf[CONF_HYDRONIC_ELEMENTS] = after_els
        record(
            f"spaces.{s_id}.emitters[{idx}].{CONF_HYDRONIC_ELEMENTS}",
            before_els,
            after_els,
        )


def _parse_canonical_emitter_index(raw_key: Any, *, space_id: str) -> int:
    """Parse a canonical non-negative emitter index (rejects bool, '00', '+0', whitespace)."""
    if isinstance(raw_key, bool):
        raise ValueError(
            f"spaces.{space_id}.emitters key {raw_key!r} must be a non-negative integer index."
        )
    if isinstance(raw_key, int):
        if raw_key < 0:
            raise ValueError(
                f"spaces.{space_id}.emitters key {raw_key!r} must be non-negative."
            )
        return raw_key
    if isinstance(raw_key, str) and _EMITTER_INDEX_RE.match(raw_key):
        return int(raw_key)
    raise ValueError(
        f"spaces.{space_id}.emitters key {raw_key!r} must be a canonical "
        "non-negative integer index (e.g. '0')."
    )


async def _async_apply_updated_options(
    hass: HomeAssistant,
    entry: ConfigEntry,
    manager: Any | None,
    new_options: dict[str, Any],
    *,
    reload: bool = True,
) -> None:
    """Persist new options on the ConfigEntry and reload/refresh runtime state."""
    hass.config_entries.async_update_entry(entry, options=new_options)
    if (
        reload
        and getattr(entry, "state", None) == ConfigEntryState.LOADED
        and hasattr(hass.config_entries, "async_reload")
    ):
        try:
            await hass.config_entries.async_reload(entry.entry_id)
            return
        except Exception as err:  # noqa: BLE001 - fall back to in-place refresh
            _LOGGER.debug("Config entry reload fell back to in-place refresh: %s", err)

    if manager is not None:
        if not reload:
            manager.conf[CONF_CALIBRATION_NOTES] = list(
                new_options.get(CONF_CALIBRATION_NOTES) or []
            )
            return
        merged = dict(entry.data)
        merged.update(new_options)
        manager.conf = merged
        if hasattr(manager, "async_init"):
            await manager.async_init()
        if hasattr(manager, "async_evaluate"):
            await manager.async_evaluate()


# ------------------------------------------------------------------
# Public MCP Operations
# ------------------------------------------------------------------


async def async_build_diagnostic_snapshot(
    hass: HomeAssistant,
    entry: ConfigEntry | None,
    manager: Any,
) -> dict[str, Any]:
    """Build a compact diagnostic snapshot for MCP advisor inspection and calibration."""
    version = await async_get_integration_version(hass)
    conf = dict(getattr(manager, "conf", {}) or {})
    options = dict(entry.options) if entry is not None else conf

    outdoor_val, outdoor_src, outdoor_active_eid = manager.resolve_outdoor_temp(
        update_state=False
    )

    spaces_synthesis: dict[str, Any] = {}
    space_temps: dict[str, float] = {}
    for s_conf in manager.spaces_config:
        s_id = s_conf.get(CONF_ID)
        if not s_id:
            continue
        syn = manager.get_space_temp_synthesis(s_conf)
        spaces_synthesis[s_id] = syn.to_diagnostics_dict()
        if syn.comfort_temp is not None:
            space_temps[s_id] = syn.comfort_temp

    last_plan = getattr(manager, "last_plan", None)
    coord_cfg = getattr(getattr(manager, "coordinator", None), "config", None)
    safety_band = getattr(
        coord_cfg, "heat_pump_min_temp_safety_band_f", DEFAULT_HEAT_PUMP_SAFETY_BAND_F
    )
    get_call_mins = getattr(manager, "_get_boiler_call_minutes", None)
    modeled_recovery_rates = estimate_space_recovery_rates(
        topology=getattr(manager, "topology", None),
        outdoor_temp=outdoor_val,
        space_temps=space_temps,
        plan=last_plan,
        boiler_call_minutes=get_call_mins(datetime.now(UTC))
        if callable(get_call_mins)
        else {},
        safety_band_f=float(safety_band)
        if isinstance(safety_band, (int, float)) and not isinstance(safety_band, bool)
        else DEFAULT_HEAT_PUMP_SAFETY_BAND_F,
    )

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

    topo = getattr(manager, "topology", None)
    producers_out: dict[str, Any] = {}
    producer_profiles_by_norm: dict[str, list[str]] = {}
    for p_id, p_conf in (conf.get(CONF_PRODUCERS) or {}).items():
        if not isinstance(p_conf, dict):
            continue
        if p_conf.get(CONF_PROFILE):
            producer_profiles_by_norm.setdefault(
                normalize_profile_id(str(p_conf[CONF_PROFILE])), []
            ).append(p_id)
        p_info: dict[str, Any] = {
            "name": p_conf.get(CONF_NAME, p_id),
            "type": p_conf.get(CONF_TYPE),
            "profile": p_conf.get(CONF_PROFILE),
            "fuel_type": p_conf.get(CONF_FUEL_TYPE),
            "nominal_btu": p_conf.get(CONF_NOMINAL_BTU),
            "has_outdoor_reset": p_conf.get(CONF_HAS_OUTDOOR_RESET),
        }
        p_topo = topo.get_producer(p_id) if topo is not None else None
        if p_topo is not None and hasattr(p_topo, "rated_afue"):
            p_info["resolved_afue"] = p_topo.rated_afue
        if isinstance(p_topo, ModulatingBoilerProducer):
            p_info["resolved_boiler"] = {
                "reset_mode": (
                    p_topo.reset_mode.value
                    if hasattr(p_topo.reset_mode, "value")
                    else str(p_topo.reset_mode)
                ),
                "demand_ramp_base_temp_f": p_topo.demand_ramp_base_temp_f,
                "demand_ramp_rate_f_per_min": p_topo.demand_ramp_rate_f_per_min,
                "demand_ramp_max_temp_f": p_topo.demand_ramp_max_temp_f,
                "primary_flow_gpm": p_topo.primary_flow_gpm,
                "rated_afue": p_topo.rated_afue,
            }
            p_dir = (
                last_plan.producer_directives.get(p_id)
                if (last_plan and last_plan.producer_directives)
                else None
            )
            if p_dir is not None:
                p_info["live_boiler"] = {
                    "is_active": p_dir.is_active,
                    "boiler_call_minutes": p_dir.boiler_call_minutes,
                    "estimated_supply_temp_f": p_dir.estimated_supply_temp_f,
                    "estimated_return_temp_f": p_dir.estimated_return_temp_f,
                    "estimated_efficiency": p_dir.estimated_efficiency,
                    "condensing_state": (
                        p_dir.condensing_state.value
                        if hasattr(p_dir.condensing_state, "value")
                        else p_dir.condensing_state
                    ),
                }
        producers_out[p_id] = p_info

    space_entities = getattr(manager, "space_entities", {}) or {}
    spaces_out = [
        {
            "id": s_id,
            "name": s_conf.get(CONF_NAME, s_id),
            "climate_entity_id": (
                getattr(space_entities[s_id], "entity_id", None)
                if s_id in space_entities
                else None
            ),
            "floor_area_sqft": s_conf.get(CONF_FLOOR_AREA),
            "ceiling_height_ft": s_conf.get(CONF_CEILING_HEIGHT),
            "envelope_score": s_conf.get(CONF_ENVELOPE_SCORE, DEFAULT_ENVELOPE_SCORE),
            "thermal_mass": s_conf.get(CONF_THERMAL_MASS, DEFAULT_THERMAL_MASS),
            "load_factor": s_conf.get(CONF_LOAD_FACTOR, 1.0),
            "priority": s_conf.get(CONF_PRIORITY, 5),
            "shared_boiler_role": s_conf.get(CONF_SHARED_BOILER_ROLE),
            "temp_sensor": s_conf.get(CONF_TEMP_SENSOR),
            "temp_sensors": s_conf.get(CONF_TEMP_SENSORS, []),
            "occupancy_sensors": s_conf.get(CONF_OCCUPANCY_SENSORS, []),
            "window_sensor": s_conf.get(CONF_WINDOW_SENSOR),
            "emitters": [
                {
                    "index": idx,
                    "type": em.get(CONF_TYPE),
                    "producer": em.get(CONF_PRODUCER),
                    "entity_id": em.get(CONF_ENTITY_ID),
                    "offset": em.get(CONF_OFFSET, 0.0),
                    "nominal_btu": em.get(CONF_NOMINAL_BTU),
                    "zone_id": em.get(CONF_ZONE_ID),
                    "hydronic_type": em.get(CONF_HYDRONIC_TYPE),
                    "design_gpm": em.get(CONF_DESIGN_GPM),
                    "hydronic_elements": em.get(CONF_HYDRONIC_ELEMENTS),
                }
                for idx, em in enumerate(s_conf.get(CONF_EMITTERS) or [])
                if isinstance(em, dict)
            ],
            "synthesis": spaces_synthesis.get(s_id),
        }
        for s_conf in manager.spaces_config
        if (s_id := str(s_conf.get(CONF_ID) or ""))
    ]

    remote_by_norm = {
        normalize_profile_id(str(item["value"])): str(item["value"])
        for item in await async_fetch_remote_index(hass)
        if isinstance(item, dict) and item.get("value")
    }
    custom_profiles_out = [
        {
            "profile_id": (cp_val := str(cp.get("value") or "")),
            "label": cp.get("label"),
            "category": cp.get("category"),
            "in_use_by_producers": sorted(
                producer_profiles_by_norm.get(
                    (cp_norm := normalize_profile_id(cp_val)), []
                )
            ),
            "matching_remote_profile_id": remote_by_norm.get(
                cp_norm.removeprefix(CUSTOM_PROFILE_PREFIX)
            ),
        }
        for cp in await async_list_custom_profiles(hass)
    ]

    tariffs = manager.get_current_tariffs()
    return {
        "integration_version": version,
        "policies": {
            "control_enabled": manager.control_enabled,
            "cycling_band_deg": conf.get(CONF_CYCLING_BAND, DEFAULT_CYCLING_BAND),
            "max_comfort_boost_f": conf.get(
                CONF_MAX_COMFORT_BOOST_F, DEFAULT_MAX_COMFORT_BOOST_F
            ),
            "evaluation_interval_minutes": conf.get(
                CONF_EVALUATION_INTERVAL_MINUTES, DEFAULT_EVALUATION_INTERVAL_MINUTES
            ),
            "heat_pump_safety_band_f": conf.get(
                CONF_HEAT_PUMP_SAFETY_BAND_F, DEFAULT_HEAT_PUMP_SAFETY_BAND_F
            ),
        },
        "outdoor_temperature": {
            "value": outdoor_val,
            "source": outdoor_src.value,
            "active_entity": outdoor_active_eid,
            "age_minutes": manager.outdoor_temp_age_minutes,
            "primary_entity": conf.get(CONF_OUTDOOR_TEMPERATURE_ENTITY),
            "fallback_entities": list(
                conf.get(CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES) or []
            ),
        },
        "tariffs": {
            "electric_cost_per_kwh": tariffs.elec_cost_per_kwh,
            "gas_cost_per_therm": tariffs.gas_cost_per_therm,
            "propane_cost_per_gal": tariffs.propane_cost_per_gal,
            "oil_cost_per_gal": tariffs.oil_cost_per_gal,
            "configured": dict(conf.get(CONF_TARIFFS) or {}),
        },
        "producers": producers_out,
        "spaces": spaces_out,
        "runtime": {
            "cost_estimates": dict(manager.cost_estimates),
            "emitter_compensation": dict(getattr(manager, "_emitter_compensation", {})),
            "modeled_recovery_rates": modeled_recovery_rates,
            "plan_diagnostics": plan_diag,
        },
        "custom_profiles": custom_profiles_out,
        "calibration_notes": list(options.get(CONF_CALIBRATION_NOTES) or []),
        "scoped_history_entities": {
            eid: role.value
            for eid, role in sorted(get_scoped_history_entities(manager).items())
        },
    }


async def async_update_calibration(
    hass: HomeAssistant,
    entry: ConfigEntry,
    manager: Any | None,
    updates: dict[str, Any],
    note: str,
) -> dict[str, Any]:
    """Validate and apply bounded calibration updates with rolling calibration_notes."""
    if not isinstance(updates, dict):
        return {
            "error": "'updates' must be a JSON object (may be {} to record a verification note only)."
        }
    raw_note = str(note or "").strip()
    note_truncated = len(raw_note) > MAX_CALIBRATION_NOTE_LENGTH
    clean_note = raw_note[:MAX_CALIBRATION_NOTE_LENGTH]
    if not clean_note:
        return {
            "error": "'note' must be a non-empty explanation of the calibration change."
        }

    disallowed_top = sorted(set(updates.keys()) - _ALLOWED_TOP_LEVEL_UPDATE_KEYS)
    if disallowed_top:
        return {
            "error": (
                "Unsupported or GUI-only top-level keys rejected: "
                f"{', '.join(disallowed_top)}. Only {sorted(_ALLOWED_TOP_LEVEL_UPDATE_KEYS)} "
                "may be updated via MCP calibration."
            )
        }

    new_options = copy.deepcopy(dict(entry.options))
    changes: list[dict[str, Any]] = []

    def _record(path: str, before: Any, after: Any) -> None:
        if before != after:
            changes.append({"path": path, "before": before, "after": after})

    try:
        primary_out = new_options.get(
            CONF_OUTDOOR_TEMPERATURE_ENTITY
        ) or entry.data.get(CONF_OUTDOOR_TEMPERATURE_ENTITY)
        if CONF_OUTDOOR_TEMPERATURE_ENTITY in updates:
            primary_out = _apply_outdoor_primary(
                hass,
                manager,
                new_options,
                updates[CONF_OUTDOOR_TEMPERATURE_ENTITY],
                fallback_default=primary_out,
                allow_none_skip=False,
                field_prefix=CONF_OUTDOOR_TEMPERATURE_ENTITY,
                record=_record,
            )
            if (
                CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES not in updates
                and primary_out
                in (new_options.get(CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES) or [])
            ):
                _apply_outdoor_fallbacks(
                    hass,
                    manager,
                    new_options,
                    list(
                        new_options.get(CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES)
                        or []
                    ),
                    primary_out=primary_out,
                    field_prefix=CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES,
                    record=_record,
                )

        if CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES in updates:
            _apply_outdoor_fallbacks(
                hass,
                manager,
                new_options,
                updates[CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES],
                primary_out=primary_out,
                field_prefix=CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES,
                record=_record,
            )

        if CONF_PRODUCERS in updates:
            raw_prods = updates[CONF_PRODUCERS]
            existing_prods = new_options.get(CONF_PRODUCERS)
            if not isinstance(raw_prods, dict):
                raise ValueError(
                    "'producers' must be an object keyed by existing producer_id."
                )
            if not isinstance(existing_prods, dict):
                raise ValueError("No producers are configured in options.")
            for p_id, patch in raw_prods.items():
                if p_id not in existing_prods or not isinstance(
                    existing_prods[p_id], dict
                ):
                    raise ValueError(
                        f"Producer '{p_id}' does not exist; adding producers is GUI-only."
                    )
                if not isinstance(patch, dict) or not patch:
                    raise ValueError(
                        f"producers.{p_id} update must be a non-empty object."
                    )
                bad_keys = sorted(set(patch.keys()) - _ALLOWED_PRODUCER_UPDATE_KEYS)
                if bad_keys:
                    raise ValueError(
                        f"producers.{p_id} contains disallowed/GUI-only keys: {', '.join(bad_keys)}."
                    )
                await _async_apply_producer_patch(
                    hass,
                    p_id,
                    existing_prods[p_id],
                    patch,
                    field_prefix=f"producers.{p_id}",
                    allow_none_profile=False,
                    record=_record,
                )

        if CONF_SPACES in updates:
            raw_spaces = updates[CONF_SPACES]
            existing_spaces = new_options.get(CONF_SPACES)
            if not isinstance(raw_spaces, dict):
                raise ValueError(
                    "'spaces' must be an object keyed by existing space_id."
                )
            if not isinstance(existing_spaces, list):
                raise ValueError("No spaces are configured in options.")
            spaces_by_id = {
                s[CONF_ID]: s
                for s in existing_spaces
                if isinstance(s, dict) and s.get(CONF_ID)
            }
            for s_id, patch in raw_spaces.items():
                if s_id not in spaces_by_id:
                    raise ValueError(
                        f"Space '{s_id}' does not exist; adding spaces is GUI-only."
                    )
                if not isinstance(patch, dict) or not patch:
                    raise ValueError(
                        f"spaces.{s_id} update must be a non-empty object."
                    )
                bad_keys = sorted(set(patch.keys()) - _ALLOWED_SPACE_UPDATE_KEYS)
                if bad_keys:
                    raise ValueError(
                        f"spaces.{s_id} contains disallowed/GUI-only keys: {', '.join(bad_keys)}."
                    )
                s_conf = spaces_by_id[s_id]
                _apply_space_patch(
                    hass,
                    manager,
                    s_id,
                    s_conf,
                    patch,
                    field_prefix=f"spaces.{s_id}",
                    allow_none_core=False,
                    record=_record,
                )
                if CONF_EMITTERS in patch:
                    raw_em_map = patch[CONF_EMITTERS]
                    if not isinstance(raw_em_map, dict) or not raw_em_map:
                        raise ValueError(
                            f"spaces.{s_id}.emitters must be an object keyed by emitter index (e.g. '0')."
                        )
                    existing_emitters = s_conf.get(CONF_EMITTERS) or []
                    seen_indices: set[int] = set()
                    for idx_key, em_patch in raw_em_map.items():
                        idx_int = _parse_canonical_emitter_index(idx_key, space_id=s_id)
                        if idx_int in seen_indices:
                            raise ValueError(
                                f"spaces.{s_id}.emitters has duplicate index {idx_int}."
                            )
                        seen_indices.add(idx_int)
                        if not (0 <= idx_int < len(existing_emitters)):
                            raise ValueError(
                                f"spaces.{s_id}.emitters[{idx_int}] does not exist; "
                                "adding or removing emitters is GUI-only."
                            )
                        if not isinstance(em_patch, dict) or not em_patch:
                            raise ValueError(
                                f"spaces.{s_id}.emitters[{idx_int}] update must be a non-empty object."
                            )
                        bad_em = sorted(
                            set(em_patch.keys()) - _ALLOWED_EMITTER_UPDATE_KEYS
                        )
                        if bad_em:
                            raise ValueError(
                                f"spaces.{s_id}.emitters[{idx_int}] contains disallowed/GUI-only keys: "
                                f"{', '.join(bad_em)}."
                            )
                        _apply_emitter_patch(
                            s_id,
                            idx_int,
                            existing_emitters[idx_int],
                            em_patch,
                            field_prefix=f"spaces.{s_id}.emitters[{idx_int}]",
                            allow_none_offset=False,
                            record=_record,
                        )
    except ValueError as err:
        return {"error": str(err)}

    notes = list(new_options.get(CONF_CALIBRATION_NOTES) or [])
    notes.append(
        {
            "timestamp": datetime.now(UTC).isoformat(),
            "note": clean_note,
            "changed_paths": [c["path"] for c in changes],
        }
    )
    new_options[CONF_CALIBRATION_NOTES] = notes[-MAX_CALIBRATION_NOTES:]

    await _async_apply_updated_options(
        hass, entry, manager, new_options, reload=bool(changes)
    )
    resp: dict[str, Any] = {
        "updated": True,
        "changes": changes,
        "note_recorded": notes[-1],
    }
    if note_truncated:
        resp["note_truncated"] = True
        resp["original_note_length"] = len(raw_note)
        resp["max_note_length"] = MAX_CALIBRATION_NOTE_LENGTH
    return resp


async def async_export_config_backup(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict[str, Any]:
    """Export a version-stamped JSON backup of current HVAC Fusion options."""
    version = await async_get_integration_version(hass)
    return {
        "integration": DOMAIN,
        "version": version,
        "schema_version": CONFIG_BACKUP_SCHEMA_VERSION,
        "exported_at": datetime.now(UTC).isoformat(),
        "options": copy.deepcopy(dict(entry.options)),
    }


async def async_restore_config_backup(
    hass: HomeAssistant,
    entry: ConfigEntry,
    manager: Any | None,
    backup: dict[str, Any],
) -> dict[str, Any]:
    """Restore a version-matched config backup while preserving GUI-only safety & hardware fields."""
    if not isinstance(backup, dict):
        return {
            "error": "'backup' must be a backup object returned by export_config_backup."
        }
    if backup.get("integration") != DOMAIN:
        return {
            "error": f"Backup integration {backup.get('integration')!r} does not match '{DOMAIN}'."
        }
    if backup.get("schema_version") != CONFIG_BACKUP_SCHEMA_VERSION:
        return {
            "error": (
                f"Backup schema_version {backup.get('schema_version')!r} does not match "
                f"supported schema_version {CONFIG_BACKUP_SCHEMA_VERSION}."
            )
        }

    current_version = await async_get_integration_version(hass)
    if backup.get("version") != current_version:
        return {
            "error": (
                f"Refusing restore due to version mismatch: backup is v{backup.get('version')}, "
                f"installed HVAC Fusion is v{current_version}."
            )
        }

    backup_opts = backup.get("options")
    if not isinstance(backup_opts, dict):
        return {"error": "Backup payload is missing a valid 'options' object."}

    restored = copy.deepcopy(dict(entry.options))
    changed_paths: list[str] = []

    def _record(path: str, before: Any, after: Any) -> None:
        if before != after:
            changed_paths.append(path)

    try:
        primary_out = _apply_outdoor_primary(
            hass,
            manager,
            restored,
            backup_opts.get(CONF_OUTDOOR_TEMPERATURE_ENTITY),
            fallback_default=entry.data.get(CONF_OUTDOOR_TEMPERATURE_ENTITY),
            allow_none_skip=True,
            field_prefix=f"backup.{CONF_OUTDOOR_TEMPERATURE_ENTITY}",
            record=_record,
        )
        _apply_outdoor_fallbacks(
            hass,
            manager,
            restored,
            backup_opts.get(CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES),
            primary_out=primary_out,
            field_prefix=f"backup.{CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES}",
            record=_record,
        )

        b_prods = backup_opts.get(CONF_PRODUCERS)
        if b_prods is not None and not isinstance(b_prods, dict):
            raise ValueError("producers must be an object.")
        c_prods = restored.get(CONF_PRODUCERS)
        if isinstance(b_prods, dict) and isinstance(c_prods, dict):
            for p_id, cur_p in c_prods.items():
                src_p = b_prods.get(p_id)
                if not (isinstance(cur_p, dict) and isinstance(src_p, dict)):
                    continue
                p_type_str = str(cur_p.get(CONF_TYPE) or "")
                keys_to_sync: list[str] = []
                if CONF_PROFILE in src_p or p_type_str not in _HEAT_PUMP_TYPES:
                    keys_to_sync.append(CONF_PROFILE)
                if p_type_str in _MODULATING_BOILER_TYPES:
                    keys_to_sync.extend(_BOILER_ONLY_KEYS)
                patch = {k: src_p.get(k) for k in keys_to_sync}
                await _async_apply_producer_patch(
                    hass,
                    p_id,
                    cur_p,
                    patch,
                    field_prefix=f"backup.producers.{p_id}",
                    allow_none_profile=True,
                    record=_record,
                )

        b_spaces = backup_opts.get(CONF_SPACES)
        if b_spaces is not None and not isinstance(b_spaces, list):
            raise ValueError("spaces must be a list.")
        c_spaces = restored.get(CONF_SPACES)
        if isinstance(b_spaces, list) and isinstance(c_spaces, list):
            b_spaces_by_id = {
                s[CONF_ID]: s
                for s in b_spaces
                if isinstance(s, dict) and s.get(CONF_ID)
            }
            for cur_s in c_spaces:
                if not isinstance(cur_s, dict) or not cur_s.get(CONF_ID):
                    continue
                s_id = cur_s[CONF_ID]
                src_s = b_spaces_by_id.get(s_id)
                if src_s is None:
                    continue
                _apply_space_patch(
                    hass,
                    manager,
                    s_id,
                    cur_s,
                    {k: src_s.get(k) for k in _SPACE_SCALAR_AND_SENSOR_KEYS},
                    field_prefix=f"backup.spaces.{s_id}",
                    allow_none_core=True,
                    record=_record,
                )
                cur_ems = cur_s.get(CONF_EMITTERS) or []
                src_ems = src_s.get(CONF_EMITTERS) or []
                for idx, cur_em in enumerate(cur_ems):
                    if idx >= len(src_ems):
                        break
                    src_em = src_ems[idx]
                    if not (isinstance(cur_em, dict) and isinstance(src_em, dict)):
                        continue
                    if (
                        cur_em.get(CONF_TYPE) != src_em.get(CONF_TYPE)
                        or cur_em.get(CONF_PRODUCER) != src_em.get(CONF_PRODUCER)
                        or cur_em.get(CONF_ENTITY_ID) != src_em.get(CONF_ENTITY_ID)
                    ):
                        continue
                    em_keys = [CONF_OFFSET]
                    if cur_em.get(CONF_TYPE) == EmitterConfigType.HYDRONIC.value:
                        em_keys.extend([CONF_DESIGN_GPM, CONF_HYDRONIC_ELEMENTS])
                    _apply_emitter_patch(
                        s_id,
                        idx,
                        cur_em,
                        {k: src_em.get(k) for k in em_keys},
                        field_prefix=f"backup.spaces.{s_id}.emitters[{idx}]",
                        allow_none_offset=True,
                        record=_record,
                    )

        restored_notes = _validate_calibration_notes_list(
            backup_opts.get(CONF_CALIBRATION_NOTES)
        )
    except ValueError as err:
        return {"error": f"Invalid backup content: {err}"}

    restored_notes.append(
        {
            "timestamp": datetime.now(UTC).isoformat(),
            "note": f"Restored configuration backup exported at {backup.get('exported_at', 'unknown')}",
            "changed_paths": changed_paths,
        }
    )
    restored[CONF_CALIBRATION_NOTES] = restored_notes[-MAX_CALIBRATION_NOTES:]

    await _async_apply_updated_options(hass, entry, manager, restored)
    return {
        "restored": True,
        "version": current_version,
        "changed_paths": changed_paths,
        "preserved_gui_only_fields": [
            CONF_CONTROL_ENABLED,
            CONF_HEAT_PUMP_SAFETY_BAND_F,
            "producer_and_space_membership",
            "physical_emitter_entity_ids",
        ],
    }
