"""Pure-Python SystemTopology builder and boiler/hydronic configuration resolver.

Zero Home Assistant dependencies — suitable for reuse in standalone tooling or
a future shared pure-Python library.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from hvac_crossover import (
    AtmosphericBoilerProducer,
    BoilerResetMode,
    EmitterType,
    FuelType,
    FurnaceProducer,
    FurnaceRegister,
    HydronicElement,
    HydronicEmitter,
    MiniSplitHead,
    ModulatingBoilerProducer,
    ProducerProfileFactory,
    ProducerType,
    SharedBoilerRole,
    Space,
    SteamBoilerProducer,
    SystemTopology,
)

from .const import (
    CONF_CEILING_HEIGHT,
    CONF_DEMAND_RAMP_BASE_TEMP_F,
    CONF_DEMAND_RAMP_MAX_TEMP_F,
    CONF_DEMAND_RAMP_RATE_F_PER_MIN,
    CONF_DESIGN_GPM,
    CONF_EMITTERS,
    CONF_ENVELOPE_SCORE,
    CONF_FLOOR_AREA,
    CONF_FUEL_TYPE,
    CONF_HAS_OUTDOOR_RESET,
    CONF_HYDRONIC_ELEMENTS,
    CONF_HYDRONIC_TYPE,
    CONF_LOAD_FACTOR,
    CONF_MIN_FIRE_BTU,
    CONF_NOMINAL_BTU,
    CONF_OFFSET,
    CONF_PRIMARY_FLOW_GPM,
    CONF_PRIORITY,
    CONF_PRODUCER,
    CONF_PRODUCERS,
    CONF_PROFILE,
    CONF_RATED_AFUE,
    CONF_RESET_MODE,
    CONF_SHARED_BOILER_ROLE,
    CONF_THERMAL_MASS,
    CONF_TYPE,
    CONF_ZONE_ID,
    DEFAULT_BOILER_PRIMARY_FLOW_GPM,
    DEFAULT_DEMAND_RAMP_BASE_TEMP_F,
    DEFAULT_DEMAND_RAMP_MAX_TEMP_F,
    DEFAULT_DEMAND_RAMP_RATE_F_PER_MIN,
    DEFAULT_ENVELOPE_SCORE,
    DEFAULT_THERMAL_MASS,
    EmitterConfigType,
)

_LOGGER = logging.getLogger(__name__)

# Standard dict keys (matching HA's CONF_ID / CONF_NAME / CONF_ENTITY_ID without importing HA)
_KEY_ID = "id"
_KEY_NAME = "name"
_KEY_ENTITY_ID = "entity_id"


def safe_float(val: Any, default: float | None, field_name: str) -> float | None:
    """Safely parse a finite numeric config value, logging a warning on invalid input."""
    if val is None or val == "":
        return default
    if isinstance(val, bool) or not isinstance(val, (int, float, str)):
        _LOGGER.warning(
            "Invalid non-numeric value %r for %s; using %r", val, field_name, default
        )
        return default
    try:
        parsed = float(val)
    except (ValueError, TypeError, OverflowError):
        _LOGGER.warning(
            "Invalid numeric value %r for %s; using %r", val, field_name, default
        )
        return default
    if not math.isfinite(parsed):
        _LOGGER.warning(
            "Non-finite numeric value %r for %s; using %r", val, field_name, default
        )
        return default
    return parsed


@dataclass(slots=True)
class TopologyBuildResult:
    """Built SystemTopology alongside emitter metadata maps for runtime actuation."""

    topology: SystemTopology
    emitter_entity_map: dict[str, str]
    emitter_types: dict[str, str]
    emitter_zones: dict[str, str]
    emitter_offsets: dict[str, float]


def configure_modulating_boiler(
    prod: ModulatingBoilerProducer, p_conf: dict[str, Any]
) -> None:
    """Apply boiler reset mode, ramp settings, and primary flow defaults."""
    primary_gpm = safe_float(
        p_conf.get(CONF_PRIMARY_FLOW_GPM),
        DEFAULT_BOILER_PRIMARY_FLOW_GPM,
        f"{prod.id}.{CONF_PRIMARY_FLOW_GPM}",
    )
    prod.primary_flow_gpm = (
        primary_gpm
        if primary_gpm is not None and primary_gpm > 0
        else DEFAULT_BOILER_PRIMARY_FLOW_GPM
    )

    has_odr = bool(p_conf.get(CONF_HAS_OUTDOOR_RESET, False))
    fallback_mode = BoilerResetMode.OUTDOOR_RESET if has_odr else BoilerResetMode.FIXED
    if p_conf.get(CONF_RESET_MODE) is not None:
        raw_mode = str(p_conf[CONF_RESET_MODE]).lower()
        try:
            prod.reset_mode = BoilerResetMode(raw_mode)
        except ValueError:
            _LOGGER.warning(
                "Invalid reset_mode %r for boiler %s; falling back to %s",
                raw_mode,
                prod.id,
                fallback_mode.value,
            )
            prod.reset_mode = fallback_mode
        prod.has_outdoor_reset = prod.reset_mode == BoilerResetMode.OUTDOOR_RESET
    else:
        prod.has_outdoor_reset = has_odr
        prod.reset_mode = fallback_mode

    base_temp = safe_float(
        p_conf.get(CONF_DEMAND_RAMP_BASE_TEMP_F),
        DEFAULT_DEMAND_RAMP_BASE_TEMP_F,
        f"{prod.id}.{CONF_DEMAND_RAMP_BASE_TEMP_F}",
    )
    ramp_rate = safe_float(
        p_conf.get(CONF_DEMAND_RAMP_RATE_F_PER_MIN),
        DEFAULT_DEMAND_RAMP_RATE_F_PER_MIN,
        f"{prod.id}.{CONF_DEMAND_RAMP_RATE_F_PER_MIN}",
    )
    max_temp = safe_float(
        p_conf.get(CONF_DEMAND_RAMP_MAX_TEMP_F),
        DEFAULT_DEMAND_RAMP_MAX_TEMP_F,
        f"{prod.id}.{CONF_DEMAND_RAMP_MAX_TEMP_F}",
    )
    prod.demand_ramp_base_temp_f = (
        base_temp if base_temp is not None else DEFAULT_DEMAND_RAMP_BASE_TEMP_F
    )
    prod.demand_ramp_rate_f_per_min = (
        ramp_rate if ramp_rate is not None else DEFAULT_DEMAND_RAMP_RATE_F_PER_MIN
    )
    prod.demand_ramp_max_temp_f = (
        max_temp if max_temp is not None else DEFAULT_DEMAND_RAMP_MAX_TEMP_F
    )


def resolve_hydronic_elements_and_gpm(
    e_conf: dict[str, Any],
    zone_id: str,
    emitter_type_enum: EmitterType,
    shared_role: SharedBoilerRole = SharedBoilerRole.INDEPENDENT,
) -> tuple[tuple[HydronicElement, ...], float | None]:
    """Resolve passive hydronic sub-elements and zone design flow rate.

    Uses explicit `hydronic_elements` and `design_gpm` when configured; otherwise
    returns empty `elements=()` and `None` so `hvac_crossover.HydronicEmitter`
    uses its generic defaults.

    For shared zones, radiation belongs to the physical zone loop (owned by PRIMARY),
    so SECONDARY spaces receive empty `elements=()` to avoid duplicating loop radiation.
    """
    explicit_gpm = safe_float(
        e_conf.get(CONF_DESIGN_GPM),
        None,
        f"{zone_id}.{CONF_DESIGN_GPM}",
    )
    if explicit_gpm is not None and explicit_gpm <= 0:
        _LOGGER.warning(
            "Non-positive design_gpm (%s) for zone %s; ignoring",
            explicit_gpm,
            zone_id,
        )
        explicit_gpm = None

    if shared_role == SharedBoilerRole.SECONDARY:
        return (), explicit_gpm

    raw_elements = e_conf.get(CONF_HYDRONIC_ELEMENTS)
    if isinstance(raw_elements, list) and raw_elements:
        parsed: list[HydronicElement] = []
        for idx, el in enumerate(raw_elements):
            if not isinstance(el, dict):
                continue
            et_str = str(
                el.get("emitter_type") or EmitterType.FIN_TUBE_BASEBOARD.value
            ).lower()
            try:
                et = EmitterType(et_str)
            except ValueError:
                _LOGGER.warning(
                    "Invalid hydronic element emitter_type %r in zone %s[%d]; "
                    "falling back to %s",
                    et_str,
                    zone_id,
                    idx,
                    EmitterType.FIN_TUBE_BASEBOARD.value,
                )
                et = EmitterType.FIN_TUBE_BASEBOARD
            fan_factor = safe_float(
                el.get("fan_speed_factor"),
                1.0,
                f"{zone_id}.elements[{idx}].fan_speed_factor",
            )
            parsed.append(
                HydronicElement(
                    emitter_type=et,
                    length_ft=safe_float(
                        el.get("length_ft"),
                        None,
                        f"{zone_id}.elements[{idx}].length_ft",
                    ),
                    rated_btu_at_180f=safe_float(
                        el.get("rated_btu_at_180f"),
                        None,
                        f"{zone_id}.elements[{idx}].rated_btu_at_180f",
                    ),
                    fan_speed_factor=fan_factor if fan_factor is not None else 1.0,
                    aquastat_cutin_f=safe_float(
                        el.get("aquastat_cutin_f"),
                        None,
                        f"{zone_id}.elements[{idx}].aquastat_cutin_f",
                    ),
                    exponent=safe_float(
                        el.get("exponent"),
                        None,
                        f"{zone_id}.elements[{idx}].exponent",
                    ),
                )
            )
        return tuple(parsed), explicit_gpm

    return (), explicit_gpm


def build_topology(
    conf: dict[str, Any],
    spaces_config: Sequence[dict[str, Any]],
    profile_path_resolver: Callable[[str], str],
) -> TopologyBuildResult:
    """Build an `hvac_crossover.SystemTopology` and emitter maps from raw config."""
    producers = []
    for p_id, p_conf in conf.get(CONF_PRODUCERS, {}).items():
        p_name = p_conf.get(_KEY_NAME, p_id)
        profile_name = p_conf.get(CONF_PROFILE)
        p_type = p_conf.get(CONF_TYPE, "heat_pump")
        fuel_str = str(p_conf.get(CONF_FUEL_TYPE, FuelType.NATURAL_GAS.value)).lower()
        if fuel_str in (FuelType.PROPANE.value, "lp"):
            fuel = FuelType.PROPANE
        elif fuel_str in (FuelType.OIL.value, "fuel_oil", "oil_no2"):
            fuel = FuelType.OIL
        else:
            fuel = FuelType.NATURAL_GAS

        if profile_name:
            resolved_path = profile_path_resolver(profile_name)
            nominal_val = p_conf.get(CONF_NOMINAL_BTU)
            prod = ProducerProfileFactory.load_from_json(
                file_path=resolved_path,
                producer_id=p_id,
                name=p_name,
                fuel_type=fuel,
                nominal_btu=float(nominal_val) if nominal_val is not None else None,
            )
            if isinstance(prod, ModulatingBoilerProducer):
                configure_modulating_boiler(prod, p_conf)
            producers.append(prod)
        elif p_type in ("boiler", ProducerType.MODULATING_BOILER.value):
            prod = ModulatingBoilerProducer(
                id=p_id,
                name=p_name,
                nominal_btu=float(p_conf.get(CONF_NOMINAL_BTU, 150000.0)),
                fuel_type=fuel,
                rated_afue=float(p_conf.get(CONF_RATED_AFUE, 0.95)),
                min_fire_btu=float(p_conf[CONF_MIN_FIRE_BTU])
                if CONF_MIN_FIRE_BTU in p_conf
                else None,
            )
            configure_modulating_boiler(prod, p_conf)
            producers.append(prod)
        elif p_type == ProducerType.ATMOSPHERIC_BOILER.value:
            producers.append(
                AtmosphericBoilerProducer(
                    id=p_id,
                    name=p_name,
                    nominal_btu=float(p_conf.get(CONF_NOMINAL_BTU, 100000.0)),
                    fuel_type=fuel,
                    rated_afue=float(p_conf.get(CONF_RATED_AFUE, 0.83)),
                )
            )
        elif p_type == ProducerType.STEAM_BOILER.value:
            producers.append(
                SteamBoilerProducer(
                    id=p_id,
                    name=p_name,
                    nominal_btu=float(p_conf.get(CONF_NOMINAL_BTU, 100000.0)),
                    fuel_type=fuel,
                    rated_afue=float(p_conf.get(CONF_RATED_AFUE, 0.81)),
                )
            )
        elif p_type == ProducerType.FURNACE.value:
            producers.append(
                FurnaceProducer(
                    id=p_id,
                    name=p_name,
                    nominal_btu=float(p_conf.get(CONF_NOMINAL_BTU, 80000.0)),
                    fuel_type=fuel,
                    rated_afue=float(p_conf.get(CONF_RATED_AFUE, 0.80)),
                )
            )
        else:
            _LOGGER.warning(
                "Producer %s requires either a profile or known producer type",
                p_id,
            )

    role_map = {
        SharedBoilerRole.PRIMARY.value: SharedBoilerRole.PRIMARY,
        SharedBoilerRole.SECONDARY.value: SharedBoilerRole.SECONDARY,
        SharedBoilerRole.INDEPENDENT.value: SharedBoilerRole.INDEPENDENT,
    }
    hydronic_type_map = {
        EmitterType.FIN_TUBE_BASEBOARD.value: EmitterType.FIN_TUBE_BASEBOARD,
        EmitterType.CAST_IRON_RADIATOR.value: EmitterType.CAST_IRON_RADIATOR,
        EmitterType.IN_FLOOR_RADIANT.value: EmitterType.IN_FLOOR_RADIANT,
        EmitterType.KICKSPACE.value: EmitterType.KICKSPACE,
        EmitterType.HYDRO_AIR.value: EmitterType.HYDRO_AIR,
    }

    emitter_entity_map: dict[str, str] = {}
    emitter_types: dict[str, str] = {}
    emitter_zones: dict[str, str] = {}
    emitter_offsets: dict[str, float] = {}

    spaces = []
    for s_conf in spaces_config:
        s_id = s_conf[_KEY_ID]
        shared_role = role_map.get(
            s_conf.get(CONF_SHARED_BOILER_ROLE, SharedBoilerRole.INDEPENDENT.value),
            SharedBoilerRole.INDEPENDENT,
        )
        emitters = []
        for idx, e_conf in enumerate(s_conf[CONF_EMITTERS]):
            e_type = e_conf[CONF_TYPE]
            p_id = e_conf[CONF_PRODUCER]
            e_entity = e_conf.get(_KEY_ENTITY_ID)
            e_id = f"{s_id}_{p_id}_{idx}"

            if e_entity:
                emitter_entity_map[e_id] = e_entity
            emitter_types[e_id] = e_type
            emitter_offsets[e_id] = float(e_conf.get(CONF_OFFSET, 0.0))

            if e_type == EmitterConfigType.MINI_SPLIT.value:
                emitters.append(
                    MiniSplitHead(
                        id=e_id,
                        producer_id=p_id,
                        nominal_btu=float(e_conf.get(CONF_NOMINAL_BTU, 12000.0)),
                    )
                )
            elif e_type == EmitterConfigType.HYDRONIC.value:
                zone_id = e_conf.get(CONF_ZONE_ID, "z1")
                emitter_zones[e_id] = zone_id
                hydronic_type_str = str(
                    e_conf.get(CONF_HYDRONIC_TYPE, EmitterType.FIN_TUBE_BASEBOARD.value)
                    or EmitterType.FIN_TUBE_BASEBOARD.value
                ).lower()
                emitter_type_enum = hydronic_type_map.get(
                    hydronic_type_str, EmitterType.FIN_TUBE_BASEBOARD
                )
                if hydronic_type_str not in hydronic_type_map:
                    _LOGGER.warning(
                        "Invalid hydronic_type %r for emitter %s; falling back to %s",
                        hydronic_type_str,
                        e_id,
                        EmitterType.FIN_TUBE_BASEBOARD.value,
                    )
                elements, default_gpm = resolve_hydronic_elements_and_gpm(
                    e_conf, zone_id, emitter_type_enum, shared_role=shared_role
                )
                hydronic_kwargs: dict[str, Any] = {
                    "id": e_id,
                    "producer_id": p_id,
                    "zone_id": zone_id,
                    "emitter_type": emitter_type_enum,
                    "elements": elements,
                }
                if default_gpm is not None:
                    hydronic_kwargs["design_gpm"] = default_gpm
                emitters.append(HydronicEmitter(**hydronic_kwargs))
            elif e_type == EmitterConfigType.FURNACE.value:
                emitters.append(
                    FurnaceRegister(
                        id=e_id,
                        producer_id=p_id,
                    )
                )

        raw_env = s_conf.get(CONF_ENVELOPE_SCORE, DEFAULT_ENVELOPE_SCORE)
        raw_mass = s_conf.get(CONF_THERMAL_MASS, DEFAULT_THERMAL_MASS)
        default_load_factor = 1.0
        parsed_lf = safe_float(
            s_conf.get(CONF_LOAD_FACTOR),
            default_load_factor,
            f"{s_id}.{CONF_LOAD_FACTOR}",
        )
        load_factor = (
            parsed_lf
            if parsed_lf is not None and parsed_lf > 0
            else default_load_factor
        )
        spaces.append(
            Space(
                id=s_id,
                name=s_conf[_KEY_NAME],
                floor_area_sqft=float(s_conf.get(CONF_FLOOR_AREA, 300.0)),
                ceiling_height_ft=float(s_conf.get(CONF_CEILING_HEIGHT, 9.0)),
                envelope_score=float(raw_env),
                thermal_mass=float(raw_mass),
                load_factor=load_factor,
                priority=int(s_conf.get(CONF_PRIORITY, 5)),
                shared_boiler_role=shared_role,
                emitters=emitters,
            )
        )

    return TopologyBuildResult(
        topology=SystemTopology(producers=producers, spaces=spaces),
        emitter_entity_map=emitter_entity_map,
        emitter_types=emitter_types,
        emitter_zones=emitter_zones,
        emitter_offsets=emitter_offsets,
    )
