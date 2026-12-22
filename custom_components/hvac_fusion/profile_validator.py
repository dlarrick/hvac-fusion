"""Pure-Python v1 HVAC producer profile validator (zero Home Assistant dependencies).

Mirrors `hvac-profiles/schema/v1/producer.schema.json` and
`hvac-profiles/scripts/validate_profiles.py` so locally saved custom profiles are
guaranteed to satisfy both downstream `hvac-crossover` physics and community PR CI.
"""

from __future__ import annotations

import math
import re
from typing import Any

from hvac_crossover import FuelType, ProducerType

SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*\Z")
NUMBER_KEY_RE = re.compile(r"^-?[0-9]+(?:\.[0-9]+)?\Z")
RESERVED_MANUFACTURER_SLUGS = frozenset({"generic", "custom"})

VALID_PRODUCER_TYPES = frozenset(
    {
        ProducerType.INVERTER_HEAT_PUMP.value,
        ProducerType.MODULATING_BOILER.value,
        ProducerType.ATMOSPHERIC_BOILER.value,
        ProducerType.STEAM_BOILER.value,
        ProducerType.FURNACE.value,
    }
)
VALID_FUEL_TYPES = frozenset(
    {
        FuelType.NATURAL_GAS.value,
        FuelType.PROPANE.value,
        FuelType.OIL.value,
    }
)

_HP_ALLOWED_KEYS = frozenset(
    {
        "make",
        "series",
        "model",
        "producer_type",
        "min_operational_temp_f",
        "heating_performance",
    }
)
_HP_PERF_ALLOWED_KEYS = frozenset(
    {"full_load_cop", "part_load_cop", "capacity_percentage"}
)
_MOD_BOILER_ALLOWED_KEYS = frozenset(
    {
        "make",
        "series",
        "model",
        "producer_type",
        "fuel_type",
        "rated_afue",
        "turndown_ratio",
    }
)
_OTHER_FOSSIL_ALLOWED_KEYS = frozenset(
    {
        "make",
        "series",
        "model",
        "producer_type",
        "fuel_type",
        "rated_afue",
    }
)


def _is_finite_number(val: Any) -> bool:
    """Return True if val is a finite int/float (excluding bool and huge ints)."""
    if not isinstance(val, (int, float)) or isinstance(val, bool):
        return False
    try:
        return math.isfinite(float(val))
    except OverflowError:
        return False


def validate_profile_slugs(manufacturer_slug: Any, model_slug: Any) -> list[str]:
    """Validate manufacturer and model slugs for custom profile storage."""
    errors: list[str] = []
    if not isinstance(manufacturer_slug, str) or not SLUG_RE.fullmatch(
        manufacturer_slug
    ):
        errors.append(
            "manufacturer_slug must match ^[a-z0-9][a-z0-9_-]*$ "
            f"(got {manufacturer_slug!r})"
        )
    elif manufacturer_slug in RESERVED_MANUFACTURER_SLUGS:
        errors.append(
            f"manufacturer_slug {manufacturer_slug!r} is reserved "
            f"(cannot be one of {sorted(RESERVED_MANUFACTURER_SLUGS)})"
        )

    if not isinstance(model_slug, str) or not SLUG_RE.fullmatch(model_slug):
        errors.append(
            f"model_slug must match ^[a-z0-9][a-z0-9_-]*$ (got {model_slug!r})"
        )
    return errors


def _validate_curve(
    raw: Any,
    name: str,
    *,
    min_val: float,
    max_val: float,
    errors: list[str],
) -> dict[float, float]:
    """Validate a temperature-indexed heat pump performance curve."""
    if not isinstance(raw, dict):
        errors.append(f"heating_performance.{name} must be an object")
        return {}
    if len(raw) < 2:
        errors.append(f"heating_performance.{name} must have at least 2 data points")

    parsed: dict[float, float] = {}
    for raw_key, raw_val in raw.items():
        if not isinstance(raw_key, str) or not NUMBER_KEY_RE.fullmatch(raw_key):
            errors.append(
                f"heating_performance.{name}: key {raw_key!r} must be a numeric °F string"
            )
            continue
        temp_f = float(raw_key)
        if temp_f in parsed:
            errors.append(
                f"heating_performance.{name}: duplicate numeric temperature key {temp_f}"
            )
        if temp_f < -50.0 or temp_f > 80.0:
            errors.append(
                f"heating_performance.{name}: temperature {temp_f}°F is outside [-50, 80]°F"
            )
        if not _is_finite_number(raw_val):
            errors.append(
                f"heating_performance.{name}[{raw_key!r}] must be a finite number"
            )
            continue
        fval = float(raw_val)
        if fval < min_val or fval > max_val:
            errors.append(
                f"heating_performance.{name}[{raw_key!r}] ({fval}) must be within "
                f"[{min_val}, {max_val}]"
            )
        parsed[temp_f] = fval

    if parsed and max(parsed) < 30.0:
        errors.append(
            f"heating_performance.{name}: max temperature ({max(parsed)}°F) is below 30°F "
            "(temperatures must be in °F, not °C)"
        )
    return parsed


def validate_producer_profile(
    data: Any,
    manufacturer_slug: str | None = None,
    model_slug: str | None = None,
) -> list[str]:
    """Validate a v1 producer profile dict (and optional slugs), returning error strings."""
    errors: list[str] = []
    if manufacturer_slug is not None or model_slug is not None:
        errors.extend(validate_profile_slugs(manufacturer_slug, model_slug))

    if not isinstance(data, dict):
        errors.append("profile must be a JSON object")
        return errors

    prod_type = data.get("producer_type")
    if not isinstance(prod_type, str) or prod_type not in VALID_PRODUCER_TYPES:
        errors.append(
            f"producer_type must be one of {sorted(VALID_PRODUCER_TYPES)} "
            f"(got {prod_type!r})"
        )
        return errors

    if prod_type == ProducerType.INVERTER_HEAT_PUMP.value:
        allowed_keys = _HP_ALLOWED_KEYS
    elif prod_type == ProducerType.MODULATING_BOILER.value:
        allowed_keys = _MOD_BOILER_ALLOWED_KEYS
    else:
        allowed_keys = _OTHER_FOSSIL_ALLOWED_KEYS

    extra_keys = sorted(set(data) - allowed_keys)
    if extra_keys:
        errors.append(
            f"profile contains unsupported properties for {prod_type}: {extra_keys}"
        )

    for req_str in ("make", "model"):
        val = data.get(req_str)
        if not isinstance(val, str) or not val.strip():
            errors.append(f"{req_str} must be a non-empty string")
    if "series" in data:
        series_val = data["series"]
        if not isinstance(series_val, str) or not series_val.strip():
            errors.append("series must be a non-empty string when provided")

    if prod_type == ProducerType.INVERTER_HEAT_PUMP.value:
        min_op: float | None = None
        if "min_operational_temp_f" in data:
            raw_min = data["min_operational_temp_f"]
            if not _is_finite_number(raw_min) or not (-60.0 <= float(raw_min) <= 70.0):
                errors.append(
                    "min_operational_temp_f must be a number within [-60, 70]°F"
                )
            else:
                min_op = float(raw_min)

        perf = data.get("heating_performance")
        if not isinstance(perf, dict):
            errors.append("heating_performance is required and must be an object")
            return errors

        extra_perf = sorted(set(perf) - _HP_PERF_ALLOWED_KEYS)
        if extra_perf:
            errors.append(
                f"heating_performance contains unsupported properties: {extra_perf}"
            )

        if "full_load_cop" not in perf:
            errors.append("heating_performance.full_load_cop is required")
            full_cop: dict[float, float] = {}
        else:
            full_cop = _validate_curve(
                perf["full_load_cop"],
                "full_load_cop",
                min_val=0.8,
                max_val=10.0,
                errors=errors,
            )

        if "capacity_percentage" not in perf:
            errors.append("heating_performance.capacity_percentage is required")
            cap_pct: dict[float, float] = {}
        else:
            cap_pct = _validate_curve(
                perf["capacity_percentage"],
                "capacity_percentage",
                min_val=5.0,
                max_val=150.0,
                errors=errors,
            )

        part_cop: dict[float, float] = {}
        if "part_load_cop" in perf:
            part_cop = _validate_curve(
                perf["part_load_cop"],
                "part_load_cop",
                min_val=0.8,
                max_val=10.0,
                errors=errors,
            )

        if cap_pct and max(cap_pct.values()) < 50.0:
            errors.append(
                f"heating_performance.capacity_percentage max ({max(cap_pct.values())}) "
                "is < 50; must be 100-based (e.g. 100.0 at 47°F, not 1.0)"
            )

        for temp_f in sorted(set(full_cop) & set(part_cop)):
            if part_cop[temp_f] < full_cop[temp_f]:
                errors.append(
                    f"part_load_cop ({part_cop[temp_f]}) < full_load_cop "
                    f"({full_cop[temp_f]}) at {temp_f}°F (curves may be swapped)"
                )

        if min_op is not None:
            for curve_name, curve in (
                ("full_load_cop", full_cop),
                ("part_load_cop", part_cop),
                ("capacity_percentage", cap_pct),
            ):
                if curve and min(curve) < min_op:
                    errors.append(
                        f"heating_performance.{curve_name} has temp {min(curve)}°F "
                        f"below min_operational_temp_f ({min_op}°F)"
                    )
    else:
        raw_afue = data.get("rated_afue")
        if not _is_finite_number(raw_afue) or not (0.5 <= float(raw_afue) <= 1.0):
            errors.append(
                "rated_afue is required and must be a decimal within [0.5, 1.0] "
                "(e.g. 0.95, not 95)"
            )

        if "fuel_type" in data:
            fuel_val = data["fuel_type"]
            if not isinstance(fuel_val, str) or fuel_val not in VALID_FUEL_TYPES:
                errors.append(
                    f"fuel_type must be one of {sorted(VALID_FUEL_TYPES)} "
                    f"(got {fuel_val!r})"
                )

        if "turndown_ratio" in data:
            raw_td = data["turndown_ratio"]
            if not _is_finite_number(raw_td) or not (1.0 <= float(raw_td) <= 30.0):
                errors.append("turndown_ratio must be a number within [1.0, 30.0]")

    return errors
