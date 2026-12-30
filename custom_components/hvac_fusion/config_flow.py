"""Config flow for HVAC Fusion integration."""

from __future__ import annotations

import copy
import json
import logging
import os
import re
from collections.abc import Sequence
from typing import Any, Literal

import voluptuous as vol
from homeassistant import config_entries
from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import (
    CONF_ENTITY_ID,
    CONF_ID,
    CONF_NAME,
    Platform,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.data_entry_flow import Optional, section
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import selector
from hvac_crossover import (
    BoilerResetMode,
    EmitterType,
    FuelType,
    ProducerType,
    SharedBoilerRole,
)

from .const import (
    CONF_CDD_BASE_TEMP_F,
    CONF_CEILING_HEIGHT,
    CONF_CONTROL_ENABLED,
    CONF_CYCLING_BAND,
    CONF_DEMAND_RAMP_BASE_TEMP_F,
    CONF_DEMAND_RAMP_MAX_TEMP_F,
    CONF_DEMAND_RAMP_RATE_F_PER_MIN,
    CONF_DESIGN_GPM,
    CONF_ELECTRIC_COST_PER_KWH,
    CONF_ELECTRIC_RATE_SENSOR,
    CONF_EMITTERS,
    CONF_ENVELOPE_SCORE,
    CONF_EVALUATION_INTERVAL_MINUTES,
    CONF_FLOOR_AREA,
    CONF_FREEZE_PROTECTION_TEMP_F,
    CONF_FUEL_TYPE,
    CONF_GAS_COST_PER_THERM,
    CONF_GAS_RATE_SENSOR,
    CONF_HAS_OUTDOOR_RESET,
    CONF_HDD_BASE_TEMP_F,
    CONF_HEAT_PUMP_SAFETY_BAND_F,
    CONF_HYDRONIC_ELEMENTS,
    CONF_HYDRONIC_TYPE,
    CONF_LOAD_FACTOR,
    CONF_MAX_COMFORT_BOOST_F,
    CONF_MAX_OVERRIDE_SPACE_DRIFT_F,
    CONF_NOMINAL_BTU,
    CONF_OCCUPANCY_SENSORS,
    CONF_OFFLINE,
    CONF_OFFSET,
    CONF_OIL_COST_PER_GAL,
    CONF_OIL_RATE_SENSOR,
    CONF_OUTDOOR_TEMPERATURE_ENTITY,
    CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES,
    CONF_PRESETS,
    CONF_PRIMARY_FLOW_GPM,
    CONF_PRIORITY,
    CONF_PRODUCER,
    CONF_PRODUCERS,
    CONF_PROFILE,
    CONF_PROPANE_COST_PER_GAL,
    CONF_PROPANE_RATE_SENSOR,
    CONF_RESET_MODE,
    CONF_SHARED_BOILER_ROLE,
    CONF_SPACES,
    CONF_TARIFFS,
    CONF_TEMP_SENSOR,
    CONF_TEMP_SENSORS,
    CONF_THERMAL_MASS,
    CONF_TYPE,
    CONF_WINDOW_SENSOR,
    CONF_ZONE_ID,
    DEFAULT_CDD_BASE_TEMP_F,
    DEFAULT_CYCLING_BAND,
    DEFAULT_DEMAND_RAMP_BASE_TEMP_F,
    DEFAULT_DEMAND_RAMP_MAX_TEMP_F,
    DEFAULT_ENVELOPE_SCORE,
    DEFAULT_EVALUATION_INTERVAL_MINUTES,
    DEFAULT_FREEZE_PROTECTION_TEMP_F,
    DEFAULT_HDD_BASE_TEMP_F,
    DEFAULT_HEAT_PUMP_SAFETY_BAND_F,
    DEFAULT_MAX_COMFORT_BOOST_F,
    DEFAULT_MAX_OVERRIDE_SPACE_DRIFT_F,
    DEFAULT_THERMAL_MASS,
    DOMAIN,
    MAX_CDD_BASE_TEMP_F,
    MAX_COMFORT_BOOST_LIMIT_F,
    MAX_FREEZE_PROTECTION_TEMP_F,
    MAX_HDD_BASE_TEMP_F,
    MAX_OVERRIDE_SPACE_DRIFT_LIMIT_F,
    MIN_CDD_BASE_TEMP_F,
    MIN_FREEZE_PROTECTION_TEMP_F,
    MIN_HDD_BASE_TEMP_F,
    EmitterConfigType,
)
from .profile_store import (
    async_fetch_remote_index,
    async_list_custom_profiles,
    map_producer_category,
    normalize_profile_id,
)

_LOGGER = logging.getLogger(__name__)


# ------------------------------------------------------------------
# Selector Builders & Static Option Tables
# ------------------------------------------------------------------


def _num_box(
    min_val: float, max_val: float, step: float | Literal["any"] = "any"
) -> selector.NumberSelector:
    """Build a compact box NumberSelector."""
    return selector.NumberSelector(
        selector.NumberSelectorConfig(
            min=min_val,
            max=max_val,
            step=step,
            mode=selector.NumberSelectorMode.BOX,
        )
    )


def _dropdown(
    options: Sequence[selector.SelectOptionDict] | list[dict[str, str]],
) -> selector.SelectSelector:
    """Build a dropdown SelectSelector."""
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=list(options),  # type: ignore[arg-type]
            mode=selector.SelectSelectorMode.DROPDOWN,
        )
    )


def _list_select(options: list[dict[str, str]]) -> selector.SelectSelector:
    """Build a list-mode SelectSelector."""
    return selector.SelectSelector(
        selector.SelectSelectorConfig(
            options=options,  # type: ignore[arg-type]
            mode=selector.SelectSelectorMode.LIST,
        )
    )


def _bool() -> selector.BooleanSelector:
    """Build a BooleanSelector."""
    return selector.BooleanSelector()


_TEMP_SENSOR_FILTERS: list[selector.EntityFilterSelectorConfig] = [
    selector.EntityFilterSelectorConfig(
        domain=Platform.SENSOR,
        device_class=SensorDeviceClass.TEMPERATURE,
    ),
    selector.EntityFilterSelectorConfig(
        domain=Platform.SENSOR,
        unit_of_measurement=[UnitOfTemperature.FAHRENHEIT, UnitOfTemperature.CELSIUS],
    ),
]
_INDOOR_TEMP_ENTITY_FILTERS: list[selector.EntityFilterSelectorConfig] = [
    *_TEMP_SENSOR_FILTERS,
    selector.EntityFilterSelectorConfig(domain=Platform.CLIMATE),
]
_OUTDOOR_TEMP_ENTITY_FILTERS: list[selector.EntityFilterSelectorConfig] = [
    *_TEMP_SENSOR_FILTERS,
    selector.EntityFilterSelectorConfig(domain=Platform.WEATHER),
]
_OCCUPANCY_ENTITY_FILTERS: list[selector.EntityFilterSelectorConfig] = [
    selector.EntityFilterSelectorConfig(
        domain=Platform.BINARY_SENSOR,
        device_class=[
            BinarySensorDeviceClass.OCCUPANCY,
            BinarySensorDeviceClass.PRESENCE,
            BinarySensorDeviceClass.MOTION,
        ],
    ),
    selector.EntityFilterSelectorConfig(
        domain=[Platform.LIGHT, Platform.SWITCH, Platform.MEDIA_PLAYER]
    ),
]

_HEAT_PUMP_CONFIG_TYPE = "heat_pump"

_PROD_TYPE_OPTIONS: list[selector.SelectOptionDict] = [
    {"value": _HEAT_PUMP_CONFIG_TYPE, "label": "Heat Pump / Mini-Split"},
    {
        "value": ProducerType.MODULATING_BOILER.value,
        "label": "Modulating Condensing Boiler",
    },
    {
        "value": ProducerType.ATMOSPHERIC_BOILER.value,
        "label": "Standard Atmospheric Boiler (Cast Iron)",
    },
    {"value": ProducerType.STEAM_BOILER.value, "label": "Steam Boiler"},
    {"value": ProducerType.FURNACE.value, "label": "Warm-Air Furnace"},
]

_FUEL_OPTIONS: list[selector.SelectOptionDict] = [
    {"value": FuelType.NATURAL_GAS.value, "label": "Natural Gas"},
    {"value": FuelType.PROPANE.value, "label": "Propane"},
    {"value": FuelType.OIL.value, "label": "Heating Oil (#2)"},
]

_RESET_MODE_OPTIONS: list[selector.SelectOptionDict] = [
    {"value": "auto", "label": "Default (Outdoor Reset if enabled, else Fixed)"},
    {"value": BoilerResetMode.FIXED.value, "label": "Fixed Supply Temperature"},
    {"value": BoilerResetMode.OUTDOOR_RESET.value, "label": "Outdoor Reset Curve"},
    {
        "value": BoilerResetMode.DEMAND_RAMP.value,
        "label": "Demand-Based Ramp (Time-on-Call)",
    },
]

_SHARED_BOILER_ROLE_OPTIONS: list[selector.SelectOptionDict] = [
    {
        "value": SharedBoilerRole.INDEPENDENT.value,
        "label": "Independent (Dedicated or non-shared zone)",
    },
    {
        "value": SharedBoilerRole.PRIMARY.value,
        "label": "Primary (Drives the shared boiler loop)",
    },
    {
        "value": SharedBoilerRole.SECONDARY.value,
        "label": "Secondary (Passively follows shared boiler loop)",
    },
]

_EMITTER_TYPE_OPTIONS: list[selector.SelectOptionDict] = [
    {"value": EmitterConfigType.MINI_SPLIT.value, "label": "Mini-Split Head"},
    {"value": EmitterConfigType.HYDRONIC.value, "label": "Hydronic Emitter"},
    {"value": EmitterConfigType.FURNACE.value, "label": "Warm-Air Furnace Register"},
]

_HYDRONIC_TYPE_OPTIONS: list[selector.SelectOptionDict] = [
    {"value": EmitterType.FIN_TUBE_BASEBOARD.value, "label": "Fin-Tube Baseboard"},
    {"value": EmitterType.CAST_IRON_RADIATOR.value, "label": "Cast-Iron Radiator"},
    {"value": EmitterType.IN_FLOOR_RADIANT.value, "label": "Radiant Floor"},
    {"value": EmitterType.KICKSPACE.value, "label": "Kickspace Fan-Coil"},
    {
        "value": EmitterType.HYDRO_AIR.value,
        "label": "Hydro-Air (Hydronic Air Handler)",
    },
]

_FOSSIL_PRODUCER_TYPES = (
    "boiler",
    ProducerType.MODULATING_BOILER.value,
    ProducerType.ATMOSPHERIC_BOILER.value,
    ProducerType.STEAM_BOILER.value,
    ProducerType.FURNACE.value,
)
_BOILER_PRODUCER_TYPES = (
    "boiler",
    ProducerType.MODULATING_BOILER.value,
    ProducerType.ATMOSPHERIC_BOILER.value,
    ProducerType.STEAM_BOILER.value,
)
_HP_PRODUCER_TYPES = (_HEAT_PUMP_CONFIG_TYPE, ProducerType.INVERTER_HEAT_PUMP.value)
_MOD_BOILER_PRODUCER_TYPES = ("boiler", ProducerType.MODULATING_BOILER.value)
_DIRECT_FOSSIL_PRODUCER_TYPES = (
    ProducerType.ATMOSPHERIC_BOILER.value,
    ProducerType.STEAM_BOILER.value,
    ProducerType.FURNACE.value,
)

_PRODUCER_PROFILE_FIELDS: tuple[tuple[str, str, str], ...] = (
    (
        _HEAT_PUMP_CONFIG_TYPE,
        "heat_pump_profile",
        "generic/cold_climate_heat_pump.json",
    ),
    (
        ProducerType.MODULATING_BOILER.value,
        "modulating_boiler_profile",
        "generic/modulating_condensing_boiler.json",
    ),
    (
        ProducerType.ATMOSPHERIC_BOILER.value,
        "atmospheric_boiler_profile",
        "generic/atmospheric_cast_iron_boiler_gas.json",
    ),
    (
        ProducerType.STEAM_BOILER.value,
        "steam_boiler_profile",
        "generic/steam_boiler_gas.json",
    ),
    (
        ProducerType.FURNACE.value,
        "furnace_profile",
        "generic/furnace_gas_standard.json",
    ),
)

_TARIFF_SECTIONS: tuple[tuple[str, str, str, float], ...] = (
    (
        "electricity_section",
        CONF_ELECTRIC_COST_PER_KWH,
        CONF_ELECTRIC_RATE_SENSOR,
        2.0,
    ),
    ("gas_section", CONF_GAS_COST_PER_THERM, CONF_GAS_RATE_SENSOR, 10.0),
    ("propane_section", CONF_PROPANE_COST_PER_GAL, CONF_PROPANE_RATE_SENSOR, 15.0),
    ("oil_section", CONF_OIL_COST_PER_GAL, CONF_OIL_RATE_SENSOR, 15.0),
)

_BOILER_ADV_FLOAT_SPECS: tuple[tuple[str, float, float], ...] = (
    (CONF_DEMAND_RAMP_BASE_TEMP_F, 80.0, 180.0),
    (CONF_DEMAND_RAMP_RATE_F_PER_MIN, 0.05, 5.0),
    (CONF_DEMAND_RAMP_MAX_TEMP_F, 100.0, 200.0),
    (CONF_PRIMARY_FLOW_GPM, 1.0, 50.0),
)
_BOILER_ADV_KEYS: tuple[str, ...] = (
    CONF_RESET_MODE,
    *(k for k, _, _ in _BOILER_ADV_FLOAT_SPECS),
)

_CATEGORY_MATCHERS: dict[str, tuple[str, ...]] = {
    _HEAT_PUMP_CONFIG_TYPE: (_HEAT_PUMP_CONFIG_TYPE,),
    ProducerType.MODULATING_BOILER.value: (
        ProducerType.MODULATING_BOILER.value,
        "boiler",
    ),
    ProducerType.ATMOSPHERIC_BOILER.value: (ProducerType.ATMOSPHERIC_BOILER.value,),
    ProducerType.STEAM_BOILER.value: (
        ProducerType.STEAM_BOILER.value,
        ProducerType.ATMOSPHERIC_BOILER.value,
    ),
    ProducerType.FURNACE.value: (ProducerType.FURNACE.value,),
    "boiler": _BOILER_PRODUCER_TYPES,
}

_PROFILES_CACHE: list[dict[str, Any]] | None = None


# ------------------------------------------------------------------
# Shared Helpers (Profiles, Entities, Slugs & Schema Builders)
# ------------------------------------------------------------------


def _get_own_entity_ids(hass: HomeAssistant | None) -> list[str]:
    """Return sorted entity IDs owned by `hvac_fusion` (excluded from pickers)."""
    if hass is None:
        return []
    try:
        ent_reg = er.async_get(hass)
        if not ent_reg or not hasattr(ent_reg, "entities"):
            return []
        return sorted(
            entry.entity_id
            for entry in ent_reg.entities.values()
            if getattr(entry, "platform", None) == DOMAIN
        )
    except Exception:  # noqa: BLE001 - safe under lightweight mocked hass
        return []


def _scan_profiles_sync() -> list[dict[str, Any]]:
    """Scan and read bundled producer profile metadata from hvac_crossover."""
    profiles: list[dict[str, Any]] = []
    try:
        import hvac_crossover

        pkg_profiles_dir = os.path.join(
            os.path.dirname(hvac_crossover.__file__), "profiles", "producers"
        )
        if not os.path.isdir(pkg_profiles_dir):
            return profiles
        for root, _, files in os.walk(pkg_profiles_dir):
            for fname in sorted(files):
                if not fname.endswith(".json") or fname.endswith(".orig"):
                    continue
                full_path = os.path.join(root, fname)
                rel_path = os.path.relpath(full_path, pkg_profiles_dir)
                try:
                    with open(full_path, encoding="utf-8") as fp:
                        data = json.load(fp)
                    category = map_producer_category(str(data.get("producer_type", "")))
                    make, model, series = (
                        data.get("make"),
                        data.get("model"),
                        data.get("series"),
                    )
                    detail = model or series
                    if make and detail:
                        label = (
                            detail
                            if detail.lower().startswith(make.lower())
                            else f"{make} {detail}"
                        )
                    else:
                        label = make or detail or rel_path
                    extra: list[str] = []
                    if fuel := data.get("fuel_type"):
                        extra.append(fuel.replace("_", " ").title())
                    if turndown := data.get("turndown_ratio"):
                        extra.append(f"{turndown}:1 Turndown")
                    if btu := (
                        data.get("nominal_heating_btu")
                        or data.get("nominal_cooling_btu")
                    ):
                        extra.append(
                            f"{int(btu) // 1000}k BTU"
                            if int(btu) >= 1000
                            else f"{btu} BTU"
                        )
                    if extra:
                        label += f" ({', '.join(extra)})"
                    profiles.append(
                        {"value": rel_path, "label": label, "category": category}
                    )
                except (OSError, json.JSONDecodeError, KeyError, ValueError):
                    cat = "heat_pump" if "heat_pump" in rel_path else "boiler"
                    profiles.append(
                        {"value": rel_path, "label": rel_path, "category": cat}
                    )
    except OSError as err:
        _LOGGER.debug("Could not scan profiles: %s", err)
    return profiles


def _filter_profiles(
    raw_profiles: list[dict[str, Any]], category: str | None = None
) -> list[dict[str, str]]:
    """Filter scanned profiles by category."""
    allowed = _CATEGORY_MATCHERS.get(category) if category else None
    return [
        {"value": p["value"], "label": p["label"]}
        for p in raw_profiles
        if allowed is None or p.get("category") in allowed
    ]


async def async_get_available_producer_profiles(
    hass: HomeAssistant,
    category: str | None = None,
) -> list[dict[str, str]]:
    """Asynchronously return bundled generic + custom + remote producer profile choices."""
    global _PROFILES_CACHE
    if _PROFILES_CACHE is None:
        _PROFILES_CACHE = await hass.async_add_executor_job(_scan_profiles_sync)

    custom_profiles = await async_list_custom_profiles(hass)
    remote_profiles = await async_fetch_remote_index(hass)
    if not custom_profiles and not remote_profiles:
        return _filter_profiles(_PROFILES_CACHE, category)

    merged: list[dict[str, Any]] = []
    seen: set[str] = set()
    for p in [*_PROFILES_CACHE, *custom_profiles, *remote_profiles]:
        norm_id = normalize_profile_id(str(p.get("value", "")))
        if norm_id and norm_id not in seen:
            seen.add(norm_id)
            merged.append(p)
    return _filter_profiles(merged, category)


def _normalize_bounded_score(raw: Any, lo: float, hi: float) -> int | float:
    """Parse a score to a clean int (when whole) or 2-decimal float in [lo, hi]."""
    val = max(lo, min(hi, round(float(raw), 2)))
    return int(val) if val.is_integer() else val


def _extract_sensor_entity_ids(raw_items: Any) -> list[str]:
    """Extract ordered, deduplicated entity IDs from string or dict sensor pool entries."""
    items = [raw_items] if isinstance(raw_items, str) else (raw_items or [])
    result: list[str] = []
    for item in items:
        eid = (
            item.strip()
            if isinstance(item, str)
            else str(item.get(CONF_ENTITY_ID) or "").strip()
            if isinstance(item, dict)
            else ""
        )
        if eid and eid not in result:
            result.append(eid)
    return result


def _merge_sensor_pool_entries(
    existing_items: Any,
    selected_entity_ids: list[str] | str,
    *,
    exclude_entity_id: str | None = None,
) -> list[Any]:
    """Merge GUI-selected entity IDs while preserving rich dict metadata on retained items."""
    existing_seq = (
        [existing_items] if isinstance(existing_items, str) else (existing_items or [])
    )
    selected_seq = (
        [selected_entity_ids]
        if isinstance(selected_entity_ids, str)
        else (selected_entity_ids or [])
    )
    excluded = (
        str(exclude_entity_id).strip()
        if isinstance(exclude_entity_id, str) and exclude_entity_id.strip()
        else None
    )

    existing_by_eid: dict[str, Any] = {}
    for item in existing_seq:
        if isinstance(item, dict):
            eid = str(item.get(CONF_ENTITY_ID) or "").strip()
            if eid:
                existing_by_eid[eid] = copy.deepcopy(item)
        elif isinstance(item, str) and item.strip():
            existing_by_eid.setdefault(item.strip(), item.strip())

    merged: list[Any] = []
    seen: set[str] = set()
    if excluded:
        primary_existing = existing_by_eid.get(excluded)
        if isinstance(primary_existing, dict) and any(
            k != CONF_ENTITY_ID for k in primary_existing
        ):
            merged.append(primary_existing)
            seen.add(excluded)

    for raw_eid in selected_seq:
        eid = str(raw_eid or "").strip()
        if not eid or eid in seen or (excluded and eid == excluded):
            continue
        seen.add(eid)
        merged.append(existing_by_eid.get(eid, eid))
    return merged


def _make_unique_slug(
    raw_id: str, name: str, existing_ids: set[str], fallback: str
) -> str:
    """Slugify an explicit ID or generate a collision-free slug from name."""
    if raw_id:
        return re.sub(r"[^a-z0-9_]+", "_", raw_id.lower()).strip("_")
    base = re.sub(r"[^a-z0-9_]+", "_", name.lower()).strip("_") or fallback
    slug = base
    counter = 2
    while slug in existing_ids:
        slug = f"{base}_{counter}"
        counter += 1
    return slug


def _extract_producer_profile(p_type: str, user_input: dict[str, Any]) -> str | None:
    """Extract the profile selection matching `p_type` from producer_add/edit input."""
    if p_type in _HP_PRODUCER_TYPES:
        profile = user_input.get("heat_pump_profile") or user_input.get(CONF_PROFILE)
    elif p_type in _MOD_BOILER_PRODUCER_TYPES:
        profile = (
            user_input.get("modulating_boiler_profile")
            or user_input.get("boiler_profile")
            or user_input.get(CONF_PROFILE)
        )
    elif p_type in _DIRECT_FOSSIL_PRODUCER_TYPES:
        profile = user_input.get(f"{p_type}_profile") or user_input.get(CONF_PROFILE)
    else:
        profile = user_input.get(CONF_PROFILE)
    return None if profile == "none" else profile


def _normalize_producer_type(raw_type: str) -> str:
    """Normalize legacy producer type strings to canonical Options Flow values."""
    if raw_type in _HP_PRODUCER_TYPES:
        return _HEAT_PUMP_CONFIG_TYPE
    if raw_type in _MOD_BOILER_PRODUCER_TYPES:
        return ProducerType.MODULATING_BOILER.value
    if raw_type in _DIRECT_FOSSIL_PRODUCER_TYPES:
        return raw_type
    return ProducerType.MODULATING_BOILER.value


def _build_emitter_producer_options(
    producers: dict[str, Any],
) -> tuple[list[dict[str, str]], list[dict[str, str]], list[dict[str, str]], str]:
    """Return `(hp_opts, boiler_opts, furnace_opts, default_emitter_type)` for pickers."""
    all_opts = [
        {"value": p_id, "label": f"{p_conf.get(CONF_NAME, p_id)} ({p_id})"}
        for p_id, p_conf in producers.items()
    ]
    hp_opts = [
        {"value": p_id, "label": f"{p_conf.get(CONF_NAME, p_id)} ({p_id})"}
        for p_id, p_conf in producers.items()
        if p_conf.get(CONF_TYPE) in _HP_PRODUCER_TYPES
    ]
    boiler_opts = [
        {"value": p_id, "label": f"{p_conf.get(CONF_NAME, p_id)} ({p_id})"}
        for p_id, p_conf in producers.items()
        if p_conf.get(CONF_TYPE) in _BOILER_PRODUCER_TYPES
    ]
    furnace_opts = [
        {"value": p_id, "label": f"{p_conf.get(CONF_NAME, p_id)} ({p_id})"}
        for p_id, p_conf in producers.items()
        if p_conf.get(CONF_TYPE) == ProducerType.FURNACE.value
    ]
    has_hp = bool(hp_opts)
    default_type = (
        EmitterConfigType.HYDRONIC.value
        if (not has_hp and boiler_opts)
        else EmitterConfigType.MINI_SPLIT.value
    )
    return (
        hp_opts or all_opts,
        boiler_opts or all_opts,
        furnace_opts or all_opts,
        default_type,
    )


def _extract_emitter_producer(
    emitter_type: str,
    user_input: dict[str, Any],
    default_hp: str | None = None,
    default_boiler: str | None = None,
    default_furnace: str | None = None,
) -> str | None:
    """Resolve the bound producer ID from emitter form input by emitter type."""
    if emitter_type == EmitterConfigType.MINI_SPLIT.value:
        return user_input.get("hp_emitter_producer") or user_input.get(
            CONF_PRODUCER, default_hp
        )
    if emitter_type == EmitterConfigType.FURNACE.value:
        return user_input.get("furnace_emitter_producer") or user_input.get(
            CONF_PRODUCER, default_furnace
        )
    return user_input.get("boiler_emitter_producer") or user_input.get(
        CONF_PRODUCER, default_boiler
    )


# ------------------------------------------------------------------
# Config Flow (Initial Setup)
# ------------------------------------------------------------------


class HvacFusionConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    """Handle a config flow for HVAC Fusion."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: config_entries.ConfigEntry,
    ) -> config_entries.OptionsFlow:
        """Get the options flow for this handler."""
        return HvacFusionOptionsFlowHandler()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Handle the initial coordinator configuration step."""
        if self._async_current_entries():
            return self.async_abort(reason="already_configured")

        if user_input is not None:
            title = user_input.get(CONF_NAME, "HVAC Fusion")
            entry_data: dict[str, Any] = {
                CONF_NAME: title,
                CONF_OUTDOOR_TEMPERATURE_ENTITY: user_input[
                    CONF_OUTDOOR_TEMPERATURE_ENTITY
                ],
                CONF_CONTROL_ENABLED: user_input.get(CONF_CONTROL_ENABLED, False),
                CONF_TARIFFS: {},
                CONF_PRODUCERS: {},
                CONF_SPACES: [],
            }
            return self.async_create_entry(title=title, data=entry_data)

        schema = vol.Schema(
            {
                vol.Optional(CONF_NAME, default="HVAC Fusion"): str,
                vol.Required(CONF_OUTDOOR_TEMPERATURE_ENTITY): selector.EntitySelector(
                    selector.EntitySelectorConfig(
                        filter=_OUTDOOR_TEMP_ENTITY_FILTERS,
                        exclude_entities=_get_own_entity_ids(self.hass),
                    )
                ),
                vol.Optional(CONF_CONTROL_ENABLED, default=False): _bool(),
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema, errors={})


# ------------------------------------------------------------------
# Options Flow (4-Menu Configuration Hub)
# ------------------------------------------------------------------


class HvacFusionOptionsFlowHandler(config_entries.OptionsFlowWithReload):
    """Handle options flow for HVAC Fusion."""

    def __init__(self) -> None:
        """Initialize options flow."""
        self._working_options: dict[str, Any] | None = None
        self._selected_producer_id: str | None = None
        self._selected_space_id: str | None = None
        self._selected_emitter_idx: int | None = None
        self._selected_preset_name: str | None = None

    @property
    def _options(self) -> dict[str, Any]:
        """Return or lazily initialize working options copy."""
        if self._working_options is None:
            opts = copy.deepcopy(dict(self.config_entry.options))
            if not opts:
                opts = copy.deepcopy(dict(self.config_entry.data))
            opts.setdefault(CONF_TARIFFS, {})
            opts.setdefault(CONF_PRODUCERS, {})
            opts.setdefault(CONF_SPACES, [])
            self._working_options = opts
        return self._working_options

    def _get_selected_space(self) -> dict[str, Any] | None:
        """Return the currently selected space dict, or None."""
        s_id = self._selected_space_id or ""
        return next(
            (s for s in self._options.get(CONF_SPACES, []) if s.get(CONF_ID) == s_id),
            None,
        )

    def _has_modulating_boilers(self) -> bool:
        """Return True if any configured producer is a modulating boiler."""
        return any(
            p.get(CONF_TYPE) in _MOD_BOILER_PRODUCER_TYPES
            for p in self._options.get(CONF_PRODUCERS, {}).values()
        )

    def _show_list_menu(
        self,
        *,
        step_id: str,
        field_name: str,
        add_label: str,
        items: list[dict[str, str]],
        back_label: str,
        default_action: str,
        description_placeholders: dict[str, str] | None = None,
    ) -> config_entries.ConfigFlowResult:
        """Render a uniform Add / Items... / Back list-selection menu form."""
        options = [
            {"value": "add", "label": add_label},
            *items,
            {"value": "back", "label": back_label},
        ]
        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema(
                {
                    vol.Required(field_name, default=default_action): _list_select(
                        options
                    )
                }
            ),
            description_placeholders=description_placeholders,
        )

    # ------------------------------------------------------------------
    # Main Menu, Environmental Sensors & Policies/Tariffs
    # ------------------------------------------------------------------

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Show main options menu."""
        return self.async_show_menu(
            step_id="init",
            menu_options=[
                "global_settings",
                "producers_menu",
                "spaces_menu",
                "policies_menu",
                "finish",
            ],
        )

    async def async_step_finish(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Save options and finish flow."""
        return self.async_create_entry(title="", data=self._options)

    async def async_step_global_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Configure environmental sensors."""
        if user_input is not None:
            primary_out = user_input[CONF_OUTDOOR_TEMPERATURE_ENTITY]
            self._options[CONF_OUTDOOR_TEMPERATURE_ENTITY] = primary_out
            fallbacks = [
                str(eid).strip()
                for eid in (
                    user_input.get(CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES) or []
                )
                if eid and str(eid).strip() != primary_out
            ]
            if fallbacks:
                self._options[CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES] = list(
                    dict.fromkeys(fallbacks)
                )
            else:
                self._options.pop(CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES, None)
            return await self.async_step_init()

        own_entities = _get_own_entity_ids(self.hass)
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_OUTDOOR_TEMPERATURE_ENTITY,
                    default=self._options.get(CONF_OUTDOOR_TEMPERATURE_ENTITY, ""),
                ): selector.EntitySelector(
                    selector.EntitySelectorConfig(
                        filter=_OUTDOOR_TEMP_ENTITY_FILTERS,
                        exclude_entities=own_entities,
                    )
                ),
                vol.Optional(
                    CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES,
                    default=list(
                        self._options.get(
                            CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES, []
                        )
                    ),
                ): selector.EntitySelector(
                    selector.EntitySelectorConfig(
                        filter=_OUTDOOR_TEMP_ENTITY_FILTERS,
                        exclude_entities=own_entities,
                        multiple=True,
                        reorder=True,
                    )
                ),
            }
        )
        return self.async_show_form(step_id="global_settings", data_schema=schema)

    async def async_step_policies_menu(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Configure tariffs, safety limits, and operational policies."""
        if user_input is not None:
            tariffs = self._options.setdefault(CONF_TARIFFS, {})
            for sec_name, cost_key, sensor_key, _ in _TARIFF_SECTIONS:
                sec_data = user_input.get(sec_name) or user_input
                if cost_key in sec_data:
                    if sec_data[cost_key] is not None:
                        tariffs[cost_key] = float(sec_data[cost_key])
                    else:
                        tariffs.pop(cost_key, None)
                if sensor_key in sec_data:
                    if sec_data[sensor_key]:
                        tariffs[sensor_key] = sec_data[sensor_key]
                    else:
                        tariffs.pop(sensor_key, None)

            limits_sec = user_input.get("limits_section") or user_input
            if CONF_HEAT_PUMP_SAFETY_BAND_F in limits_sec:
                self._options[CONF_HEAT_PUMP_SAFETY_BAND_F] = float(
                    limits_sec[CONF_HEAT_PUMP_SAFETY_BAND_F]
                )
            if (
                CONF_FREEZE_PROTECTION_TEMP_F in limits_sec
                and limits_sec[CONF_FREEZE_PROTECTION_TEMP_F] is not None
            ):
                self._options[CONF_FREEZE_PROTECTION_TEMP_F] = float(
                    limits_sec[CONF_FREEZE_PROTECTION_TEMP_F]
                )

            pol_sec = user_input.get("policies_section") or user_input
            if CONF_CONTROL_ENABLED in pol_sec:
                self._options[CONF_CONTROL_ENABLED] = pol_sec[CONF_CONTROL_ENABLED]
            if CONF_CYCLING_BAND in pol_sec:
                self._options[CONF_CYCLING_BAND] = float(pol_sec[CONF_CYCLING_BAND])
            if CONF_MAX_COMFORT_BOOST_F in pol_sec:
                self._options[CONF_MAX_COMFORT_BOOST_F] = float(
                    pol_sec[CONF_MAX_COMFORT_BOOST_F]
                )
            if CONF_MAX_OVERRIDE_SPACE_DRIFT_F in pol_sec:
                self._options[CONF_MAX_OVERRIDE_SPACE_DRIFT_F] = float(
                    pol_sec[CONF_MAX_OVERRIDE_SPACE_DRIFT_F]
                )
            if CONF_EVALUATION_INTERVAL_MINUTES in pol_sec:
                self._options[CONF_EVALUATION_INTERVAL_MINUTES] = int(
                    pol_sec[CONF_EVALUATION_INTERVAL_MINUTES]
                )
            if CONF_HDD_BASE_TEMP_F in pol_sec:
                self._options[CONF_HDD_BASE_TEMP_F] = float(
                    pol_sec[CONF_HDD_BASE_TEMP_F]
                )
            if CONF_CDD_BASE_TEMP_F in pol_sec:
                self._options[CONF_CDD_BASE_TEMP_F] = float(
                    pol_sec[CONF_CDD_BASE_TEMP_F]
                )
            return await self.async_step_init()

        producers = self._options.get(CONF_PRODUCERS, {})
        has_heat_pumps = any(
            p.get(CONF_TYPE) in _HP_PRODUCER_TYPES for p in producers.values()
        )
        show_tariff = {
            "electricity_section": has_heat_pumps or not producers,
            "gas_section": (
                any(
                    p.get(CONF_TYPE) in _FOSSIL_PRODUCER_TYPES
                    and p.get(CONF_FUEL_TYPE, "natural_gas") in ("natural_gas", "ng")
                    for p in producers.values()
                )
                or not producers
            ),
            "propane_section": any(
                p.get(CONF_TYPE) in _FOSSIL_PRODUCER_TYPES
                and p.get(CONF_FUEL_TYPE) in ("propane", "lp")
                for p in producers.values()
            ),
            "oil_section": any(
                p.get(CONF_TYPE) in _FOSSIL_PRODUCER_TYPES
                and p.get(CONF_FUEL_TYPE) in ("oil", "fuel_oil", "oil_no2")
                for p in producers.values()
            ),
        }

        tariffs = self._options.get(CONF_TARIFFS, {})
        rate_sensor_sel = selector.EntitySelector(
            selector.EntitySelectorConfig(domain=["sensor", "input_number", "number"])
        )
        schema_dict: dict[Any, Any] = {}
        for sec_name, cost_key, sensor_key, max_rate in _TARIFF_SECTIONS:
            if not show_tariff[sec_name]:
                continue
            schema_dict[vol.Optional(sec_name)] = section(
                vol.Schema(
                    {
                        vol.Optional(
                            cost_key,
                            description={"suggested_value": tariffs.get(cost_key)},
                        ): _num_box(0.0, max_rate),
                        vol.Optional(
                            sensor_key,
                            description={"suggested_value": tariffs.get(sensor_key)},
                        ): rate_sensor_sel,
                    }
                )
            )

        limits_fields: dict[Any, Any] = {}
        if has_heat_pumps:
            limits_fields[
                vol.Optional(
                    CONF_HEAT_PUMP_SAFETY_BAND_F,
                    default=self._options.get(
                        CONF_HEAT_PUMP_SAFETY_BAND_F,
                        DEFAULT_HEAT_PUMP_SAFETY_BAND_F,
                    ),
                )
            ] = _num_box(0.0, 20.0, 0.5)
        limits_fields[
            vol.Optional(
                CONF_FREEZE_PROTECTION_TEMP_F,
                default=self._options.get(
                    CONF_FREEZE_PROTECTION_TEMP_F,
                    DEFAULT_FREEZE_PROTECTION_TEMP_F,
                ),
            )
        ] = _num_box(
            MIN_FREEZE_PROTECTION_TEMP_F,
            MAX_FREEZE_PROTECTION_TEMP_F,
            1.0,
        )
        schema_dict[vol.Optional("limits_section")] = section(vol.Schema(limits_fields))

        schema_dict[vol.Optional("policies_section")] = section(
            vol.Schema(
                {
                    vol.Optional(
                        CONF_CONTROL_ENABLED,
                        default=self._options.get(CONF_CONTROL_ENABLED, False),
                    ): _bool(),
                    vol.Optional(
                        CONF_CYCLING_BAND,
                        default=self._options.get(
                            CONF_CYCLING_BAND, DEFAULT_CYCLING_BAND
                        ),
                    ): _num_box(0.5, 10.0, 0.5),
                    vol.Optional(
                        CONF_MAX_COMFORT_BOOST_F,
                        default=self._options.get(
                            CONF_MAX_COMFORT_BOOST_F, DEFAULT_MAX_COMFORT_BOOST_F
                        ),
                    ): _num_box(0.0, MAX_COMFORT_BOOST_LIMIT_F, 0.5),
                    vol.Optional(
                        CONF_MAX_OVERRIDE_SPACE_DRIFT_F,
                        default=self._options.get(
                            CONF_MAX_OVERRIDE_SPACE_DRIFT_F,
                            DEFAULT_MAX_OVERRIDE_SPACE_DRIFT_F,
                        ),
                    ): _num_box(0.0, MAX_OVERRIDE_SPACE_DRIFT_LIMIT_F, 0.5),
                    vol.Optional(
                        CONF_EVALUATION_INTERVAL_MINUTES,
                        default=self._options.get(
                            CONF_EVALUATION_INTERVAL_MINUTES,
                            DEFAULT_EVALUATION_INTERVAL_MINUTES,
                        ),
                    ): _num_box(1, 60, 1),
                    vol.Optional(
                        CONF_HDD_BASE_TEMP_F,
                        default=self._options.get(
                            CONF_HDD_BASE_TEMP_F, DEFAULT_HDD_BASE_TEMP_F
                        ),
                    ): _num_box(MIN_HDD_BASE_TEMP_F, MAX_HDD_BASE_TEMP_F, 0.5),
                    vol.Optional(
                        CONF_CDD_BASE_TEMP_F,
                        default=self._options.get(
                            CONF_CDD_BASE_TEMP_F, DEFAULT_CDD_BASE_TEMP_F
                        ),
                    ): _num_box(MIN_CDD_BASE_TEMP_F, MAX_CDD_BASE_TEMP_F, 0.5),
                }
            )
        )
        return self.async_show_form(
            step_id="policies_menu", data_schema=vol.Schema(schema_dict)
        )

    # ------------------------------------------------------------------
    # Producers CRUD
    # ------------------------------------------------------------------

    async def _async_build_producer_schema(
        self, *, is_edit: bool, p_conf: dict[str, Any] | None = None, p_id: str = ""
    ) -> vol.Schema:
        """Build shared schema for producer_add and producer_edit."""
        conf = p_conf or {}
        norm_type = (
            _normalize_producer_type(conf.get(CONF_TYPE, "heat_pump"))
            if is_edit
            else "heat_pump"
        )
        current_profile = (conf.get(CONF_PROFILE) or "none") if is_edit else None

        schema_dict: dict[Any, Any] = {}
        if is_edit:
            schema_dict[vol.Required(CONF_NAME, default=conf.get(CONF_NAME, p_id))] = (
                str
            )
            schema_dict[vol.Required(CONF_TYPE, default=norm_type)] = _dropdown(
                _PROD_TYPE_OPTIONS
            )
        else:
            schema_dict[vol.Optional(CONF_NAME)] = str
            schema_dict[vol.Optional(CONF_ID)] = str
            schema_dict[vol.Optional(CONF_TYPE, default="heat_pump")] = _dropdown(
                _PROD_TYPE_OPTIONS
            )

        for cat, field_name, default_prof in _PRODUCER_PROFILE_FIELDS:
            choices = await async_get_available_producer_profiles(
                self.hass, category=cat
            )
            if current_profile and any(p["value"] == current_profile for p in choices):
                selected = current_profile
            elif any(p["value"] == default_prof for p in choices):
                selected = default_prof
            else:
                selected = choices[0]["value"] if choices else "none"
            schema_dict[
                Optional(
                    field_name,
                    default=selected,
                    visible={"field": CONF_TYPE, "value": cat},
                )
            ] = _dropdown(choices)

        default_btu = (
            conf.get(
                CONF_NOMINAL_BTU,
                24000.0 if norm_type in _HP_PRODUCER_TYPES else 100000.0,
            )
            if is_edit
            else 24000.0
        )
        schema_dict[
            Optional(
                CONF_FUEL_TYPE,
                default=conf.get(CONF_FUEL_TYPE, "natural_gas"),
                visible={
                    "field": CONF_TYPE,
                    "operator": "not_eq",
                    "value": "heat_pump",
                },
            )
        ] = _dropdown(_FUEL_OPTIONS)
        schema_dict[Optional(CONF_NOMINAL_BTU, default=default_btu)] = _num_box(
            6000.0, 500000.0, 1000.0
        )
        schema_dict[
            Optional(
                CONF_HAS_OUTDOOR_RESET,
                default=conf.get(CONF_HAS_OUTDOOR_RESET, False),
                visible={"field": CONF_TYPE, "value": "modulating_boiler"},
            )
        ] = _bool()

        if is_edit:
            adv_fields: dict[Any, Any] = {
                vol.Optional(
                    CONF_OFFLINE, default=bool(conf.get(CONF_OFFLINE, False))
                ): _bool(),
            }
            if norm_type == "modulating_boiler":
                curr_rm = conf.get(CONF_RESET_MODE)
                rm_default = (
                    curr_rm if curr_rm in {m.value for m in BoilerResetMode} else "auto"
                )
                adv_fields[vol.Optional(CONF_RESET_MODE, default=rm_default)] = (
                    _dropdown(_RESET_MODE_OPTIONS)
                )
                for key, lo, hi in _BOILER_ADV_FLOAT_SPECS:
                    adv_fields[
                        vol.Optional(
                            key, description={"suggested_value": conf.get(key)}
                        )
                    ] = _num_box(lo, hi)
                adv_fields[vol.Optional("reset_advanced_defaults", default=False)] = (
                    _bool()
                )
            schema_dict[vol.Optional("advanced_section")] = section(
                vol.Schema(adv_fields), {"collapsed": True}
            )

        schema_dict[vol.Optional("cancel", default=False)] = _bool()
        if is_edit:
            schema_dict[vol.Optional("delete_producer", default=False)] = _bool()
        return vol.Schema(schema_dict)

    async def async_step_producers_menu(
        self,
        user_input: dict[str, Any] | None = None,
        default_action: str = "add",
    ) -> config_entries.ConfigFlowResult:
        """Show producers list or action menu."""
        if user_input is not None:
            choice = user_input["producer_action"]
            if choice == "add":
                return await self.async_step_producer_add()
            if choice == "back":
                return await self.async_step_init()
            self._selected_producer_id = choice
            return await self.async_step_producer_edit()

        producers = self._options.setdefault(CONF_PRODUCERS, {})
        items = [
            {
                "value": p_id,
                "label": (
                    f"{p_conf.get(CONF_NAME, p_id)} ({p_id})"
                    + (" [Offline]" if p_conf.get(CONF_OFFLINE) else "")
                ),
            }
            for p_id, p_conf in producers.items()
        ]
        return self._show_list_menu(
            step_id="producers_menu",
            field_name="producer_action",
            add_label="+ Add a new producer",
            items=items,
            back_label="Back to Main Menu",
            default_action=default_action,
        )

    async def async_step_producer_add(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Add a new producer."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if user_input.get("cancel"):
                return await self.async_step_producers_menu(default_action="back")

            name = (user_input.get(CONF_NAME) or "").strip()
            if not name:
                errors[CONF_NAME] = "name_required"
            else:
                raw_id = (user_input.get(CONF_ID) or "").strip()
                existing_prods = self._options.setdefault(CONF_PRODUCERS, {})
                p_id = _make_unique_slug(
                    raw_id, name, set(existing_prods.keys()), "producer"
                )
                if raw_id and p_id in existing_prods:
                    errors["base"] = "producer_id_exists"
                else:
                    p_type = user_input.get(CONF_TYPE, "heat_pump")
                    producer_entry: dict[str, Any] = {
                        CONF_NAME: name,
                        CONF_TYPE: p_type,
                        CONF_PROFILE: _extract_producer_profile(p_type, user_input),
                    }
                    if user_input.get(CONF_NOMINAL_BTU):
                        producer_entry[CONF_NOMINAL_BTU] = float(
                            user_input[CONF_NOMINAL_BTU]
                        )
                    if p_type in _FOSSIL_PRODUCER_TYPES:
                        producer_entry[CONF_FUEL_TYPE] = user_input.get(
                            CONF_FUEL_TYPE, "natural_gas"
                        )
                    if p_type in _MOD_BOILER_PRODUCER_TYPES:
                        producer_entry[CONF_HAS_OUTDOOR_RESET] = bool(
                            user_input.get(CONF_HAS_OUTDOOR_RESET, False)
                        )
                    existing_prods[p_id] = producer_entry
                    return await self.async_step_producers_menu(default_action="back")

        schema = await self._async_build_producer_schema(is_edit=False)
        return self.async_show_form(
            step_id="producer_add", data_schema=schema, errors=errors
        )

    async def async_step_producer_edit(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Edit an existing producer."""
        errors: dict[str, str] = {}
        p_id = self._selected_producer_id or ""
        p_conf = self._options.get(CONF_PRODUCERS, {}).get(p_id, {})

        if user_input is not None:
            if user_input.get("cancel"):
                return await self.async_step_producers_menu(default_action="back")
            if user_input.get("delete_producer"):
                self._options.get(CONF_PRODUCERS, {}).pop(p_id, None)
                for sp in self._options.get(CONF_SPACES, []):
                    sp[CONF_EMITTERS] = [
                        e
                        for e in sp.get(CONF_EMITTERS, [])
                        if e.get(CONF_PRODUCER) != p_id
                    ]
                return await self.async_step_producers_menu(default_action="back")

            p_type = user_input[CONF_TYPE]
            adv_raw = user_input.get("advanced_section")
            if (
                p_type in _MOD_BOILER_PRODUCER_TYPES
                and isinstance(adv_raw, dict)
                and adv_raw
                and not adv_raw.get("reset_advanced_defaults")
            ):
                raw_base = adv_raw.get(CONF_DEMAND_RAMP_BASE_TEMP_F)
                raw_max = adv_raw.get(CONF_DEMAND_RAMP_MAX_TEMP_F)
                eff_base = (
                    float(raw_base)
                    if raw_base not in (None, "")
                    else DEFAULT_DEMAND_RAMP_BASE_TEMP_F
                )
                eff_max = (
                    float(raw_max)
                    if raw_max not in (None, "")
                    else DEFAULT_DEMAND_RAMP_MAX_TEMP_F
                )
                if eff_base > eff_max:
                    errors["base"] = "invalid_ramp_range"

            if not errors:
                p_conf[CONF_NAME] = user_input.get(CONF_NAME, p_id)
                p_conf[CONF_TYPE] = p_type
                p_conf[CONF_PROFILE] = _extract_producer_profile(p_type, user_input)
                if user_input.get(CONF_NOMINAL_BTU):
                    p_conf[CONF_NOMINAL_BTU] = float(user_input[CONF_NOMINAL_BTU])

                if p_type in _FOSSIL_PRODUCER_TYPES:
                    p_conf[CONF_FUEL_TYPE] = user_input.get(
                        CONF_FUEL_TYPE, "natural_gas"
                    )
                else:
                    p_conf.pop(CONF_FUEL_TYPE, None)

                if isinstance(adv_raw, dict) and CONF_OFFLINE in adv_raw:
                    if bool(adv_raw[CONF_OFFLINE]):
                        p_conf[CONF_OFFLINE] = True
                    else:
                        p_conf.pop(CONF_OFFLINE, None)

                if p_type in _MOD_BOILER_PRODUCER_TYPES:
                    p_conf[CONF_HAS_OUTDOOR_RESET] = bool(
                        user_input.get(CONF_HAS_OUTDOOR_RESET, False)
                    )
                    if isinstance(adv_raw, dict) and adv_raw:
                        if adv_raw.get("reset_advanced_defaults"):
                            for key in _BOILER_ADV_KEYS:
                                p_conf.pop(key, None)
                        else:
                            raw_rm = adv_raw.get(CONF_RESET_MODE)
                            if raw_rm in {m.value for m in BoilerResetMode}:
                                p_conf[CONF_RESET_MODE] = raw_rm
                            else:
                                p_conf.pop(CONF_RESET_MODE, None)
                            for key, _, _ in _BOILER_ADV_FLOAT_SPECS:
                                val = adv_raw.get(key)
                                if val not in (None, ""):
                                    p_conf[key] = float(val)
                                else:
                                    p_conf.pop(key, None)
                else:
                    for key in (CONF_HAS_OUTDOOR_RESET, *_BOILER_ADV_KEYS):
                        p_conf.pop(key, None)

                return await self.async_step_producers_menu(default_action="back")

        schema = await self._async_build_producer_schema(
            is_edit=True, p_conf=p_conf, p_id=p_id
        )
        return self.async_show_form(
            step_id="producer_edit",
            data_schema=schema,
            errors=errors,
            description_placeholders={"producer_name": p_conf.get(CONF_NAME, p_id)},
        )

    # ------------------------------------------------------------------
    # Spaces CRUD
    # ------------------------------------------------------------------

    def _build_space_base_fields(
        self, *, is_edit: bool, space: dict[str, Any] | None = None
    ) -> dict[Any, Any]:
        """Build shared schema fields for space_add and space_edit."""
        sp = space or {}
        s_id = str(sp.get(CONF_ID) or "")
        own_entities = _get_own_entity_ids(self.hass)
        temp_sel = selector.EntitySelector(
            selector.EntitySelectorConfig(
                filter=_INDOOR_TEMP_ENTITY_FILTERS, exclude_entities=own_entities
            )
        )
        extra_temp_sel = selector.EntitySelector(
            selector.EntitySelectorConfig(
                filter=_INDOOR_TEMP_ENTITY_FILTERS,
                exclude_entities=own_entities,
                multiple=True,
            )
        )
        occ_sel = selector.EntitySelector(
            selector.EntitySelectorConfig(
                filter=_OCCUPANCY_ENTITY_FILTERS, multiple=True
            )
        )
        win_sel = selector.EntitySelector(
            selector.EntitySelectorConfig(domain="binary_sensor")
        )

        fields: dict[Any, Any] = {}
        if is_edit:
            fields[vol.Required(CONF_NAME, default=sp.get(CONF_NAME, s_id))] = str
            fields[
                vol.Required(CONF_TEMP_SENSOR, default=sp.get(CONF_TEMP_SENSOR, ""))
            ] = temp_sel
            extra_default = [
                eid
                for eid in _extract_sensor_entity_ids(sp.get(CONF_TEMP_SENSORS))
                if eid != sp.get(CONF_TEMP_SENSOR)
            ]
            occ_default = _extract_sensor_entity_ids(sp.get(CONF_OCCUPANCY_SENSORS))
            env_default = _normalize_bounded_score(
                sp.get(CONF_ENVELOPE_SCORE, DEFAULT_ENVELOPE_SCORE), 1.0, 10.0
            )
            win_key: Any = vol.Optional(
                CONF_WINDOW_SENSOR,
                description={"suggested_value": sp.get(CONF_WINDOW_SENSOR)},
            )
        else:
            fields[vol.Optional(CONF_NAME)] = str
            fields[vol.Optional(CONF_ID)] = str
            fields[vol.Optional(CONF_TEMP_SENSOR)] = temp_sel
            extra_default = []
            occ_default = []
            env_default = DEFAULT_ENVELOPE_SCORE
            win_key = vol.Optional(CONF_WINDOW_SENSOR)

        fields.update(
            {
                vol.Optional(CONF_TEMP_SENSORS, default=extra_default): extra_temp_sel,
                vol.Optional(CONF_OCCUPANCY_SENSORS, default=occ_default): occ_sel,
                vol.Optional(
                    CONF_FLOOR_AREA, default=sp.get(CONF_FLOOR_AREA, 300.0)
                ): _num_box(10.0, 10000.0, 10.0),
                vol.Optional(
                    CONF_CEILING_HEIGHT, default=sp.get(CONF_CEILING_HEIGHT, 8.0)
                ): _num_box(5.0, 30.0, 0.5),
                vol.Optional(CONF_ENVELOPE_SCORE, default=env_default): _num_box(
                    1.0, 10.0
                ),
                vol.Optional(
                    CONF_THERMAL_MASS,
                    default=_normalize_bounded_score(
                        sp.get(CONF_THERMAL_MASS, DEFAULT_THERMAL_MASS), 1.0, 5.0
                    ),
                ): _num_box(1.0, 5.0),
                vol.Optional(CONF_PRIORITY, default=sp.get(CONF_PRIORITY, 5)): _num_box(
                    1, 10, 1
                ),
                win_key: win_sel,
                Optional(
                    CONF_SHARED_BOILER_ROLE,
                    default=sp.get(CONF_SHARED_BOILER_ROLE, "independent"),
                    visible=self._has_modulating_boilers(),
                ): _dropdown(_SHARED_BOILER_ROLE_OPTIONS),
            }
        )
        return fields

    async def async_step_spaces_menu(
        self,
        user_input: dict[str, Any] | None = None,
        default_action: str = "add",
    ) -> config_entries.ConfigFlowResult:
        """Show spaces list or action menu."""
        if user_input is not None:
            choice = user_input["space_action"]
            if choice == "add":
                return await self.async_step_space_add()
            if choice == "back":
                return await self.async_step_init()
            self._selected_space_id = choice
            return await self.async_step_space_manage()

        spaces = self._options.setdefault(CONF_SPACES, [])
        items = [
            {
                "value": s.get(CONF_ID, ""),
                "label": f"{s.get(CONF_NAME, s.get(CONF_ID, ''))} ({s.get(CONF_ID, '')})",
            }
            for s in spaces
        ]
        return self._show_list_menu(
            step_id="spaces_menu",
            field_name="space_action",
            add_label="+ Add a new space",
            items=items,
            back_label="Back to Main Menu",
            default_action=default_action,
        )

    async def async_step_space_manage(
        self,
        user_input: dict[str, Any] | None = None,
        default_action: str = "edit",
    ) -> config_entries.ConfigFlowResult:
        """Manage selected space."""
        if user_input is not None:
            act = user_input["action"]
            if act == "edit":
                return await self.async_step_space_edit()
            if act == "presets":
                return await self.async_step_presets_menu()
            if act == "emitters":
                return await self.async_step_emitters_menu()
            if act == "delete":
                return await self.async_step_space_delete()
            return await self.async_step_spaces_menu(default_action="back")

        space = self._get_selected_space() or {}
        s_name = space.get(CONF_NAME, self._selected_space_id or "")
        options = [
            {"value": "edit", "label": f"Edit {s_name} Settings"},
            {
                "value": "presets",
                "label": f"Manage Schedule Presets ({len(space.get(CONF_PRESETS, {}))})",
            },
            {
                "value": "emitters",
                "label": f"Manage Emitters ({len(space.get(CONF_EMITTERS, []))})",
            },
            {"value": "delete", "label": f"Delete {s_name}"},
            {"value": "back", "label": "Back to Spaces List"},
        ]
        return self.async_show_form(
            step_id="space_manage",
            data_schema=vol.Schema(
                {vol.Required("action", default=default_action): _list_select(options)}
            ),
            description_placeholders={"space_name": s_name},
        )

    async def async_step_space_add(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Add a new space."""
        errors: dict[str, str] = {}
        producers = self._options.get(CONF_PRODUCERS, {})

        if user_input is not None:
            if user_input.get("cancel"):
                return await self.async_step_spaces_menu(default_action="back")

            name = (user_input.get(CONF_NAME) or "").strip()
            temp_sensor = user_input.get(CONF_TEMP_SENSOR)
            if not name:
                errors[CONF_NAME] = "name_required"
            if not temp_sensor:
                errors[CONF_TEMP_SENSOR] = "temp_sensor_required"

            if not errors:
                raw_id = (user_input.get(CONF_ID) or "").strip()
                existing_ids = {
                    s.get(CONF_ID, "") for s in self._options.get(CONF_SPACES, [])
                }
                s_id = _make_unique_slug(raw_id, name, existing_ids, "space")
                if raw_id and s_id in existing_ids:
                    errors["base"] = "space_id_exists"
                else:
                    emitters: list[dict[str, Any]] = []
                    if user_input.get("configure_primary_emitter"):
                        e_type = user_input.get("emitter_type", "mini_split")
                        e_prod = _extract_emitter_producer(
                            e_type,
                            {
                                **user_input,
                                CONF_PRODUCER: user_input.get("emitter_producer"),
                            },
                        )
                        if e_prod:
                            em_entry: dict[str, Any] = {
                                CONF_TYPE: e_type,
                                CONF_PRODUCER: e_prod,
                                CONF_OFFSET: 0.0,
                            }
                            if e_ent := user_input.get("emitter_entity_id"):
                                em_entry[CONF_ENTITY_ID] = e_ent
                            if e_type == "mini_split":
                                em_entry[CONF_NOMINAL_BTU] = float(
                                    user_input.get("emitter_nominal_btu", 12000.0)
                                )
                            elif e_type == "hydronic":
                                em_entry[CONF_ZONE_ID] = user_input.get(
                                    "emitter_zone_id", "z1"
                                )
                            emitters.append(em_entry)

                    space_entry: dict[str, Any] = {
                        CONF_ID: s_id,
                        CONF_NAME: name,
                        CONF_TEMP_SENSOR: temp_sensor,
                        CONF_FLOOR_AREA: float(user_input.get(CONF_FLOOR_AREA, 300.0)),
                        CONF_CEILING_HEIGHT: float(
                            user_input.get(CONF_CEILING_HEIGHT, 8.0)
                        ),
                        CONF_ENVELOPE_SCORE: _normalize_bounded_score(
                            user_input.get(CONF_ENVELOPE_SCORE, DEFAULT_ENVELOPE_SCORE),
                            1.0,
                            10.0,
                        ),
                        CONF_THERMAL_MASS: _normalize_bounded_score(
                            user_input.get(CONF_THERMAL_MASS, DEFAULT_THERMAL_MASS),
                            1.0,
                            5.0,
                        ),
                        CONF_PRIORITY: int(user_input.get(CONF_PRIORITY, 5)),
                        CONF_SHARED_BOILER_ROLE: user_input.get(
                            CONF_SHARED_BOILER_ROLE, "independent"
                        ),
                        CONF_PRESETS: {},
                        CONF_EMITTERS: emitters,
                    }
                    if user_input.get(CONF_WINDOW_SENSOR):
                        space_entry[CONF_WINDOW_SENSOR] = user_input[CONF_WINDOW_SENSOR]
                    if extra_temps := _merge_sensor_pool_entries(
                        [],
                        user_input.get(CONF_TEMP_SENSORS) or [],
                        exclude_entity_id=temp_sensor,
                    ):
                        space_entry[CONF_TEMP_SENSORS] = extra_temps
                    if occ_sensors := _merge_sensor_pool_entries(
                        [], user_input.get(CONF_OCCUPANCY_SENSORS) or []
                    ):
                        space_entry[CONF_OCCUPANCY_SENSORS] = occ_sensors

                    self._options.setdefault(CONF_SPACES, []).append(space_entry)
                    self._selected_space_id = s_id
                    return await self.async_step_space_manage(default_action="back")

        schema_dict = self._build_space_base_fields(is_edit=False)
        if producers:
            hp_opts, boiler_opts, _, default_e_type = _build_emitter_producer_options(
                producers
            )
            schema_dict.update(
                {
                    vol.Optional("configure_primary_emitter", default=False): _bool(),
                    Optional(
                        "emitter_type",
                        default=default_e_type,
                        visible={"field": "configure_primary_emitter", "value": True},
                    ): _dropdown(
                        [
                            {"value": "mini_split", "label": "Mini-Split Head"},
                            {
                                "value": "hydronic",
                                "label": "Hydronic Baseboard / Radiator",
                            },
                        ]
                    ),
                    Optional(
                        "hp_emitter_producer",
                        default=hp_opts[0]["value"],
                        visible=[
                            {"field": "configure_primary_emitter", "value": True},
                            {"field": "emitter_type", "value": "mini_split"},
                        ],
                    ): _dropdown(hp_opts),
                    Optional(
                        "boiler_emitter_producer",
                        default=boiler_opts[0]["value"],
                        visible=[
                            {"field": "configure_primary_emitter", "value": True},
                            {"field": "emitter_type", "value": "hydronic"},
                        ],
                    ): _dropdown(boiler_opts),
                    Optional(
                        "emitter_entity_id",
                        visible={"field": "configure_primary_emitter", "value": True},
                    ): selector.EntitySelector(
                        selector.EntitySelectorConfig(domain=["climate", "switch"])
                    ),
                    Optional(
                        "emitter_nominal_btu",
                        default=12000.0,
                        visible=[
                            {"field": "configure_primary_emitter", "value": True},
                            {"field": "emitter_type", "value": "mini_split"},
                        ],
                    ): _num_box(1000.0, 60000.0, 1000.0),
                    Optional(
                        "emitter_zone_id",
                        default="z1",
                        visible=[
                            {"field": "configure_primary_emitter", "value": True},
                            {"field": "emitter_type", "value": "hydronic"},
                        ],
                    ): str,
                }
            )
        schema_dict[vol.Optional("cancel", default=False)] = _bool()
        return self.async_show_form(
            step_id="space_add", data_schema=vol.Schema(schema_dict), errors=errors
        )

    async def async_step_space_edit(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Edit an existing space."""
        space = self._get_selected_space()
        if not space:
            return await self.async_step_spaces_menu()
        s_id = str(space[CONF_ID])

        if user_input is not None:
            if user_input.get("cancel"):
                return await self.async_step_space_manage(default_action="back")
            if user_input.get("delete_space"):
                self._options[CONF_SPACES] = [
                    s
                    for s in self._options.get(CONF_SPACES, [])
                    if s.get(CONF_ID) != s_id
                ]
                return await self.async_step_spaces_menu(default_action="back")

            space[CONF_NAME] = user_input[CONF_NAME]
            space[CONF_TEMP_SENSOR] = user_input[CONF_TEMP_SENSOR]
            if merged_temps := _merge_sensor_pool_entries(
                space.get(CONF_TEMP_SENSORS),
                user_input.get(CONF_TEMP_SENSORS) or [],
                exclude_entity_id=space[CONF_TEMP_SENSOR],
            ):
                space[CONF_TEMP_SENSORS] = merged_temps
            else:
                space.pop(CONF_TEMP_SENSORS, None)
            if merged_occ := _merge_sensor_pool_entries(
                space.get(CONF_OCCUPANCY_SENSORS),
                user_input.get(CONF_OCCUPANCY_SENSORS) or [],
            ):
                space[CONF_OCCUPANCY_SENSORS] = merged_occ
            else:
                space.pop(CONF_OCCUPANCY_SENSORS, None)
            if user_input.get(CONF_WINDOW_SENSOR):
                space[CONF_WINDOW_SENSOR] = user_input[CONF_WINDOW_SENSOR]
            else:
                space.pop(CONF_WINDOW_SENSOR, None)

            space[CONF_FLOOR_AREA] = float(user_input.get(CONF_FLOOR_AREA, 300.0))
            space[CONF_CEILING_HEIGHT] = float(user_input.get(CONF_CEILING_HEIGHT, 8.0))
            space[CONF_ENVELOPE_SCORE] = _normalize_bounded_score(
                user_input.get(
                    CONF_ENVELOPE_SCORE,
                    space.get(CONF_ENVELOPE_SCORE, DEFAULT_ENVELOPE_SCORE),
                ),
                1.0,
                10.0,
            )
            adv_space = user_input.get("advanced_section")
            if isinstance(adv_space, dict) and adv_space:
                if adv_space.get("reset_advanced_defaults"):
                    space.pop(CONF_LOAD_FACTOR, None)
                else:
                    lf_val = adv_space.get(CONF_LOAD_FACTOR)
                    if lf_val not in (None, ""):
                        space[CONF_LOAD_FACTOR] = round(float(lf_val), 3)
                    else:
                        space.pop(CONF_LOAD_FACTOR, None)
            space[CONF_THERMAL_MASS] = _normalize_bounded_score(
                user_input.get(
                    CONF_THERMAL_MASS,
                    space.get(CONF_THERMAL_MASS, DEFAULT_THERMAL_MASS),
                ),
                1.0,
                5.0,
            )
            space[CONF_PRIORITY] = int(user_input.get(CONF_PRIORITY, 5))
            space[CONF_SHARED_BOILER_ROLE] = user_input.get(
                CONF_SHARED_BOILER_ROLE,
                space.get(CONF_SHARED_BOILER_ROLE, "independent"),
            )
            return await self.async_step_space_manage(default_action="back")

        schema_dict = self._build_space_base_fields(is_edit=True, space=space)
        schema_dict[vol.Optional("advanced_section")] = section(
            vol.Schema(
                {
                    vol.Optional(
                        CONF_LOAD_FACTOR,
                        description={"suggested_value": space.get(CONF_LOAD_FACTOR)},
                    ): _num_box(0.2, 3.0),
                    vol.Optional("reset_advanced_defaults", default=False): _bool(),
                }
            ),
            {"collapsed": True},
        )
        schema_dict[vol.Optional("cancel", default=False)] = _bool()
        schema_dict[vol.Optional("delete_space", default=False)] = _bool()
        return self.async_show_form(
            step_id="space_edit",
            data_schema=vol.Schema(schema_dict),
            description_placeholders={"space_name": space.get(CONF_NAME, s_id)},
        )

    async def async_step_space_delete(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Delete a space."""
        space = self._get_selected_space()
        s_id = self._selected_space_id or ""
        s_name = space.get(CONF_NAME, s_id) if space else s_id

        if user_input is not None:
            if user_input.get("confirm", False):
                self._options[CONF_SPACES] = [
                    s
                    for s in self._options.get(CONF_SPACES, [])
                    if s.get(CONF_ID) != s_id
                ]
            return await self.async_step_spaces_menu()

        return self.async_show_form(
            step_id="space_delete",
            data_schema=vol.Schema({vol.Required("confirm", default=True): _bool()}),
            description_placeholders={"space_name": s_name},
        )

    # ------------------------------------------------------------------
    # Schedule Presets CRUD
    # ------------------------------------------------------------------

    async def async_step_presets_menu(
        self,
        user_input: dict[str, Any] | None = None,
        default_action: str = "add",
    ) -> config_entries.ConfigFlowResult:
        """Show schedule presets list for selected space."""
        space = self._get_selected_space()
        if not space:
            return await self.async_step_spaces_menu(default_action="back")
        s_name = space.get(CONF_NAME, space.get(CONF_ID, ""))

        if user_input is not None:
            choice = user_input["preset_action"]
            if choice == "add":
                return await self.async_step_preset_add()
            if choice == "back":
                return await self.async_step_space_manage(default_action="back")
            self._selected_preset_name = choice
            return await self.async_step_preset_edit()

        presets = space.setdefault(CONF_PRESETS, {})
        items = [
            {"value": p_name, "label": f"{p_name} ({sched_entity})"}
            for p_name, sched_entity in presets.items()
        ]
        return self._show_list_menu(
            step_id="presets_menu",
            field_name="preset_action",
            add_label="+ Add a schedule preset",
            items=items,
            back_label=f"Back to {s_name}",
            default_action=default_action,
            description_placeholders={"space_name": s_name},
        )

    def _derive_preset_name_from_schedule(
        self, sched_entity: str, custom_name: str | None
    ) -> str:
        """Derive preset name from custom name or schedule entity attributes."""
        if custom_name and custom_name.strip():
            return custom_name.strip()
        state = self.hass.states.get(sched_entity)
        if state and state.attributes.get("friendly_name"):
            return str(state.attributes["friendly_name"]).strip()
        if state and state.name:
            return str(state.name).strip()
        return sched_entity.split(".", 1)[-1].replace("_", " ").title()

    async def async_step_preset_add(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Add a schedule preset to the space."""
        errors: dict[str, str] = {}
        space = self._get_selected_space()
        if not space:
            return await self.async_step_spaces_menu()

        if user_input is not None:
            if user_input.get("cancel"):
                return await self.async_step_presets_menu(default_action="back")
            sched_entity = user_input.get("schedule_entity")
            if not sched_entity:
                errors["schedule_entity"] = "schedule_required"
            else:
                p_name = self._derive_preset_name_from_schedule(
                    sched_entity, user_input.get("preset_name")
                )
                presets = space.setdefault(CONF_PRESETS, {})
                if p_name in presets:
                    errors["base"] = "preset_exists"
                else:
                    presets[p_name] = sched_entity
                    return await self.async_step_presets_menu(default_action="back")

        schema = vol.Schema(
            {
                vol.Optional("schedule_entity"): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain="schedule")
                ),
                vol.Optional("custom_name_toggle", default=False): _bool(),
                Optional(
                    "preset_name",
                    visible={"field": "custom_name_toggle", "value": True},
                ): selector.TextSelector(),
                vol.Optional("cancel", default=False): _bool(),
            }
        )
        return self.async_show_form(
            step_id="preset_add",
            data_schema=schema,
            errors=errors,
            description_placeholders={
                "space_name": space.get(CONF_NAME, space.get(CONF_ID, ""))
            },
        )

    async def async_step_preset_edit(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Edit an existing schedule preset."""
        errors: dict[str, str] = {}
        space = self._get_selected_space()
        if not space:
            return await self.async_step_spaces_menu()

        presets = space.setdefault(CONF_PRESETS, {})
        old_name = self._selected_preset_name or ""
        old_entity = presets.get(old_name, "")

        if user_input is not None:
            if user_input.get("cancel"):
                return await self.async_step_presets_menu(default_action="back")
            if user_input.get("delete_preset"):
                presets.pop(old_name, None)
                return await self.async_step_presets_menu(default_action="back")

            sched_entity = user_input["schedule_entity"]
            new_name = self._derive_preset_name_from_schedule(
                sched_entity, user_input.get("preset_name")
            )
            if new_name != old_name and new_name in presets:
                errors["base"] = "preset_exists"
            else:
                presets.pop(old_name, None)
                presets[new_name] = sched_entity
                self._selected_preset_name = new_name
                return await self.async_step_presets_menu(default_action="back")

        schema = vol.Schema(
            {
                vol.Required(
                    "schedule_entity", default=old_entity
                ): selector.EntitySelector(
                    selector.EntitySelectorConfig(domain="schedule")
                ),
                vol.Optional(
                    "preset_name", description={"suggested_value": old_name}
                ): selector.TextSelector(),
                vol.Optional("cancel", default=False): _bool(),
                vol.Optional("delete_preset", default=False): _bool(),
            }
        )
        return self.async_show_form(
            step_id="preset_edit",
            data_schema=schema,
            errors=errors,
            description_placeholders={"preset_name": old_name},
        )

    # ------------------------------------------------------------------
    # Emitters CRUD
    # ------------------------------------------------------------------

    def _build_emitter_schema(
        self,
        producers: dict[str, Any],
        *,
        emitter_data: dict[str, Any] | None = None,
    ) -> vol.Schema:
        """Build shared schema for emitter_add and emitter_edit."""
        is_edit = emitter_data is not None
        em = emitter_data or {}
        hp_opts, boiler_opts, furnace_opts, default_e_type = (
            _build_emitter_producer_options(producers)
        )

        def _pick_default(opts: list[dict[str, str]]) -> str:
            curr = em.get(CONF_PRODUCER, "")
            if is_edit and any(p["value"] == curr for p in opts):
                return curr
            return opts[0]["value"]

        entity_key: Any = (
            vol.Optional(
                CONF_ENTITY_ID,
                description={"suggested_value": em.get(CONF_ENTITY_ID)},
            )
            if is_edit and em.get(CONF_ENTITY_ID)
            else vol.Optional(CONF_ENTITY_ID)
        )
        schema_dict: dict[Any, Any] = {
            vol.Required(
                CONF_TYPE,
                default=em.get(CONF_TYPE, "mini_split") if is_edit else default_e_type,
            ): _dropdown(_EMITTER_TYPE_OPTIONS),
            Optional(
                "hp_emitter_producer",
                default=_pick_default(hp_opts),
                visible={"field": CONF_TYPE, "value": "mini_split"},
            ): _dropdown(hp_opts),
            Optional(
                "boiler_emitter_producer",
                default=_pick_default(boiler_opts),
                visible={"field": CONF_TYPE, "value": "hydronic"},
            ): _dropdown(boiler_opts),
            Optional(
                "furnace_emitter_producer",
                default=_pick_default(furnace_opts),
                visible={"field": CONF_TYPE, "value": "furnace"},
            ): _dropdown(furnace_opts),
            entity_key: selector.EntitySelector(
                selector.EntitySelectorConfig(
                    domain=[Platform.CLIMATE, Platform.SWITCH],
                    exclude_entities=_get_own_entity_ids(self.hass),
                )
            ),
            vol.Optional(CONF_OFFSET, default=em.get(CONF_OFFSET, 0.0)): _num_box(
                -10.0, 10.0, 0.5
            ),
            Optional(
                CONF_NOMINAL_BTU,
                default=em.get(CONF_NOMINAL_BTU, 12000.0),
                visible={"field": CONF_TYPE, "value": "mini_split"},
            ): _num_box(1000.0, 100000.0, 1000.0),
            Optional(
                CONF_HYDRONIC_TYPE,
                default=em.get(CONF_HYDRONIC_TYPE, "fin_tube_baseboard"),
                visible={"field": CONF_TYPE, "value": "hydronic"},
            ): _dropdown(_HYDRONIC_TYPE_OPTIONS),
            Optional(
                CONF_ZONE_ID,
                default=em.get(CONF_ZONE_ID, "z1"),
                visible={"field": CONF_TYPE, "value": "hydronic"},
            ): str,
        }
        if is_edit and em.get(CONF_TYPE) == "hydronic":
            schema_dict[vol.Optional("advanced_section")] = section(
                vol.Schema(
                    {
                        vol.Optional(
                            CONF_DESIGN_GPM,
                            description={"suggested_value": em.get(CONF_DESIGN_GPM)},
                        ): _num_box(0.5, 30.0),
                        vol.Optional("reset_advanced_defaults", default=False): _bool(),
                    }
                ),
                {"collapsed": True},
            )
        schema_dict[vol.Optional("cancel", default=False)] = _bool()
        if is_edit:
            schema_dict[vol.Optional("delete_emitter", default=False)] = _bool()
        return vol.Schema(schema_dict)

    async def async_step_emitters_menu(
        self,
        user_input: dict[str, Any] | None = None,
        default_action: str = "add",
    ) -> config_entries.ConfigFlowResult:
        """Show emitters list for selected space."""
        space = self._get_selected_space()
        if not space:
            return await self.async_step_spaces_menu(default_action="back")
        s_name = space.get(CONF_NAME, space.get(CONF_ID, ""))

        if user_input is not None:
            choice = user_input["emitter_action"]
            if choice == "add":
                return await self.async_step_emitter_add()
            if choice == "back":
                return await self.async_step_space_manage(default_action="back")
            self._selected_emitter_idx = int(choice)
            return await self.async_step_emitter_edit()

        emitters = space.setdefault(CONF_EMITTERS, [])
        items: list[dict[str, str]] = []
        for idx, em in enumerate(emitters):
            e_prod = em.get(CONF_PRODUCER, "")
            target_label = (
                f"{e_prod} -> {em[CONF_ENTITY_ID]}"
                if em.get(CONF_ENTITY_ID)
                else f"{e_prod}, advisory-only"
            )
            items.append(
                {
                    "value": str(idx),
                    "label": f"[{idx + 1}] {em.get(CONF_TYPE, 'emitter')} ({target_label})",
                }
            )
        return self._show_list_menu(
            step_id="emitters_menu",
            field_name="emitter_action",
            add_label="+ Add an emitter",
            items=items,
            back_label=f"Back to {s_name}",
            default_action=default_action,
            description_placeholders={"space_name": s_name},
        )

    async def async_step_emitter_add(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Add an emitter to space."""
        space = self._get_selected_space()
        if not space:
            return await self.async_step_spaces_menu()
        s_name = space.get(CONF_NAME, space.get(CONF_ID, ""))
        producers = self._options.get(CONF_PRODUCERS, {})

        if not producers:
            return self.async_show_form(
                step_id="emitter_add",
                data_schema=vol.Schema({}),
                errors={"base": "no_producers"},
                description_placeholders={"space_name": s_name},
            )

        hp_opts, boiler_opts, furnace_opts, default_e_type = (
            _build_emitter_producer_options(producers)
        )
        if user_input is not None:
            if user_input.get("cancel"):
                return await self.async_step_emitters_menu(default_action="back")
            e_type = user_input.get(CONF_TYPE, default_e_type)
            emitter_data: dict[str, Any] = {
                CONF_TYPE: e_type,
                CONF_PRODUCER: _extract_emitter_producer(
                    e_type,
                    user_input,
                    hp_opts[0]["value"],
                    boiler_opts[0]["value"],
                    furnace_opts[0]["value"],
                ),
                CONF_OFFSET: float(user_input.get(CONF_OFFSET, 0.0)),
            }
            if user_input.get(CONF_ENTITY_ID):
                emitter_data[CONF_ENTITY_ID] = user_input[CONF_ENTITY_ID]
            if e_type == "mini_split":
                emitter_data[CONF_NOMINAL_BTU] = float(
                    user_input.get(CONF_NOMINAL_BTU, 12000.0)
                )
            elif e_type == "hydronic":
                emitter_data[CONF_ZONE_ID] = user_input.get(CONF_ZONE_ID, "z1")
                emitter_data[CONF_HYDRONIC_TYPE] = user_input.get(
                    CONF_HYDRONIC_TYPE, "fin_tube_baseboard"
                )
            space.setdefault(CONF_EMITTERS, []).append(emitter_data)
            return await self.async_step_emitters_menu(default_action="back")

        return self.async_show_form(
            step_id="emitter_add",
            data_schema=self._build_emitter_schema(producers),
            errors={},
            description_placeholders={"space_name": s_name},
        )

    async def async_step_emitter_edit(
        self, user_input: dict[str, Any] | None = None
    ) -> config_entries.ConfigFlowResult:
        """Edit selected emitter."""
        space = self._get_selected_space()
        if not space or self._selected_emitter_idx is None:
            return await self.async_step_emitters_menu()
        emitters = space.get(CONF_EMITTERS, [])
        if self._selected_emitter_idx >= len(emitters):
            return await self.async_step_emitters_menu()
        emitter_data = emitters[self._selected_emitter_idx]

        if user_input is not None:
            if user_input.get("cancel"):
                return await self.async_step_emitters_menu(default_action="back")
            if user_input.get("delete_emitter"):
                emitters.pop(self._selected_emitter_idx)
                return await self.async_step_emitters_menu(default_action="back")

            e_type = user_input.get(
                CONF_TYPE, emitter_data.get(CONF_TYPE, "mini_split")
            )
            curr_prod = emitter_data.get(CONF_PRODUCER)
            emitter_data[CONF_TYPE] = e_type
            emitter_data[CONF_PRODUCER] = _extract_emitter_producer(
                e_type, user_input, curr_prod, curr_prod, curr_prod
            )
            if user_input.get(CONF_ENTITY_ID):
                emitter_data[CONF_ENTITY_ID] = user_input[CONF_ENTITY_ID]
            else:
                emitter_data.pop(CONF_ENTITY_ID, None)
            emitter_data[CONF_OFFSET] = float(user_input.get(CONF_OFFSET, 0.0))

            if e_type == "mini_split":
                emitter_data[CONF_NOMINAL_BTU] = float(
                    user_input.get(CONF_NOMINAL_BTU, 12000.0)
                )
                for key in (
                    CONF_ZONE_ID,
                    CONF_HYDRONIC_TYPE,
                    CONF_DESIGN_GPM,
                    CONF_HYDRONIC_ELEMENTS,
                ):
                    emitter_data.pop(key, None)
            elif e_type == "hydronic":
                emitter_data[CONF_ZONE_ID] = user_input.get(CONF_ZONE_ID, "z1")
                emitter_data[CONF_HYDRONIC_TYPE] = user_input.get(
                    CONF_HYDRONIC_TYPE, "fin_tube_baseboard"
                )
                emitter_data.pop(CONF_NOMINAL_BTU, None)
                adv_em = user_input.get("advanced_section")
                if isinstance(adv_em, dict) and adv_em:
                    if adv_em.get("reset_advanced_defaults"):
                        emitter_data.pop(CONF_DESIGN_GPM, None)
                        emitter_data.pop(CONF_HYDRONIC_ELEMENTS, None)
                    else:
                        gpm_val = adv_em.get(CONF_DESIGN_GPM)
                        if gpm_val not in (None, ""):
                            emitter_data[CONF_DESIGN_GPM] = float(gpm_val)
                        else:
                            emitter_data.pop(CONF_DESIGN_GPM, None)
            elif e_type == "furnace":
                for key in (
                    CONF_NOMINAL_BTU,
                    CONF_ZONE_ID,
                    CONF_HYDRONIC_TYPE,
                    CONF_DESIGN_GPM,
                    CONF_HYDRONIC_ELEMENTS,
                ):
                    emitter_data.pop(key, None)
            return await self.async_step_emitters_menu(default_action="back")

        producers = self._options.get(CONF_PRODUCERS, {})
        return self.async_show_form(
            step_id="emitter_edit",
            data_schema=self._build_emitter_schema(
                producers, emitter_data=emitter_data
            ),
        )
