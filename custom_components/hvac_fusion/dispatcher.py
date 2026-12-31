"""Home Assistant physical thermostat actuation adapter for HVAC Fusion.

Translates `hvac_crossover.DispatchPlan` directives into physical `climate.*` service
calls, with:
- Closed-loop emitter sensor compensation (`T_emitter - T_comfort`), bounded by
  `max_comfort_boost_f`, quantized to `target_temp_step` with anti-chatter hysteresis,
  mini-split `off -> on` unpurged-thermistor guard (bypassed when configured with
  non-onboard `TempSensorKind`), and fail-safe revert on unavailable inputs.
- Setpoint-limit clamping detection & hysteresis cycling for hydronic zones and
  mini-split heads.
- Mini-split heating overshoot standby (`base_temp + 2.0°F` off / `+ 1.0°F` re-arm,
  skipped during `RAPID_ALL_SOURCES`).
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.climate import (
    ATTR_CURRENT_TEMPERATURE,
    ATTR_HVAC_MODE,
    ATTR_MAX_TEMP,
    ATTR_MIN_TEMP,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_TEMPERATURE,
    HVACMode,
)
from homeassistant.components.climate import (
    DOMAIN as CLIMATE_DOMAIN,
)
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_TEMPERATURE,
    CONF_ENTITY_ID,
    CONF_ID,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from homeassistant.util import dt as dt_util
from hvac_crossover import HvacMode, RecoveryMode, SharedBoilerRole, serialize_dataclass

from .const import (
    CONF_SENSOR_KIND,
    CONF_TEMP_SENSORS,
    DEFAULT_COOL_TO,
    DEFAULT_HEAT_TO,
    DEFAULT_TARGET_TEMP_STEP_F,
    EMITTER_ON_PURGE_DURATION,
    SENSOR_COMPENSATION_HYSTERESIS_RATIO,
    EmitterConfigType,
    SensorCompensationFallbackReason,
    TempSensorKind,
    as_utc,
    parse_finite_float,
)

_LOGGER = logging.getLogger(__name__)
_UNAVAILABLE_STATES = frozenset({STATE_UNAVAILABLE, STATE_UNKNOWN, "none", ""})


def _round2(val: float | None) -> float | None:
    return round(val, 2) if val is not None else None


@dataclass(frozen=True, slots=True)
class CompensatedTargetResult:
    """Resolved physical setpoint after closed-loop emitter sensor compensation."""

    base_target_f: float
    commanded_temp: float
    compensation_f: float
    emitter_temp_f: float | None
    space_comfort_temp_f: float | None
    fallback_reason: SensorCompensationFallbackReason | None = None

    def to_dict(self, entity_id: str) -> dict[str, Any]:
        """Serialize compensation telemetry to the diagnostics dict shape."""
        return {
            "entity_id": entity_id,
            **serialize_dataclass(
                self,
                rename={"commanded_temp": "commanded_temp_f"},
                transforms={
                    "base_target_f": _round2,
                    "commanded_temp": _round2,
                    "compensation_f": _round2,
                    "emitter_temp_f": _round2,
                    "space_comfort_temp_f": _round2,
                },
            ),
        }


def _extract_hw_bounds(state: Any) -> tuple[float | None, float | None]:
    """Return `(min_temp, max_temp)` hardware bounds from an HA climate state."""
    if not state:
        return None, None
    attrs = getattr(state, "attributes", None) or {}
    return parse_finite_float(attrs.get(ATTR_MIN_TEMP)), parse_finite_float(
        attrs.get(ATTR_MAX_TEMP)
    )


def _clamp_hw(val: float, mn: float | None, mx: float | None) -> float:
    """Clamp a temperature to optional hardware min/max bounds."""
    out = val
    if mn is not None:
        out = max(out, mn)
    if mx is not None:
        out = min(out, mx)
    return out


def _get_space_mini_split_ids(
    manager: Any, s_id: str, topo_space: Any | None
) -> list[str]:
    """Return all configured mini-split emitter IDs belonging to `s_id`."""
    if topo_space is not None:
        return [
            em.id
            for em in topo_space.emitters
            if manager.emitter_types.get(em.id) == EmitterConfigType.MINI_SPLIT.value
        ]
    return [
        e_id
        for e_id, e_type in manager.emitter_types.items()
        if e_type == EmitterConfigType.MINI_SPLIT.value and e_id.startswith(f"{s_id}_")
    ]


async def _async_set_hvac_mode(
    manager: Any, entity_id: str, hvac_mode: str, *, dry_run: bool
) -> None:
    if dry_run:
        return
    if entity_id.startswith("switch."):
        svc = "turn_off" if hvac_mode == HVACMode.OFF else "turn_on"
        await manager.hass.services.async_call(
            "switch",
            svc,
            {ATTR_ENTITY_ID: entity_id},
            blocking=True,
        )
        return
    await manager.hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: entity_id, ATTR_HVAC_MODE: hvac_mode},
        blocking=True,
    )


async def _async_set_temperature(
    manager: Any,
    entity_id: str,
    temperature: float,
    *,
    dry_run: bool,
    hvac_mode: str | None = None,
) -> None:
    if dry_run or entity_id.startswith("switch."):
        return
    payload: dict[str, Any] = {
        ATTR_ENTITY_ID: entity_id,
        ATTR_TEMPERATURE: temperature,
    }
    if hvac_mode is not None:
        payload[ATTR_HVAC_MODE] = hvac_mode
    await manager.hass.services.async_call(
        CLIMATE_DOMAIN,
        SERVICE_SET_TEMPERATURE,
        payload,
        blocking=True,
    )


def _mini_split_uses_external_sensor(
    space_conf: dict[str, Any] | None, entity_id: str | None
) -> bool:
    """Return True if a mini-split entity is explicitly configured with a non-onboard sensor kind."""
    if not isinstance(space_conf, dict) or not entity_id:
        return False
    raw_pool = space_conf.get(CONF_TEMP_SENSORS)
    if not isinstance(raw_pool, list):
        return False
    valid_non_onboard = {
        k.value for k in TempSensorKind if k != TempSensorKind.EMITTER_ONBOARD
    }
    for entry in raw_pool:
        if not isinstance(entry, dict):
            continue
        if str(entry.get(CONF_ENTITY_ID) or "").strip() != entity_id:
            continue
        raw_kind = str(entry.get(CONF_SENSOR_KIND) or "").strip().lower()
        if raw_kind in valid_non_onboard:
            return True
    return False


def _is_mini_split_in_purge_window(
    manager: Any,
    entity_id: str | None,
    state: Any,
    now_utc: datetime | None = None,
) -> bool:
    """Return True if an ON mini-split turned on within `EMITTER_ON_PURGE_DURATION`."""
    if EMITTER_ON_PURGE_DURATION <= timedelta(0):
        return False
    now_ref = as_utc(now_utc) if now_utc is not None else as_utc(dt_util.utcnow())

    on_map = getattr(manager, "_emitter_on_state", None)
    if isinstance(on_map, dict) and entity_id and entity_id in on_map:
        entry = on_map[entity_id]
        if (
            isinstance(entry, tuple)
            and len(entry) == 2
            and entry[0] is True
            and isinstance(entry[1], datetime)
        ):
            elapsed = now_ref - as_utc(entry[1])
            return timedelta(0) <= elapsed < EMITTER_ON_PURGE_DURATION

    raw_lc = getattr(state, "last_changed", None)
    if isinstance(raw_lc, datetime):
        elapsed = now_ref - as_utc(raw_lc)
        return timedelta(0) <= elapsed < EMITTER_ON_PURGE_DURATION
    return False


def _compute_compensated_target(
    manager: Any,
    space_conf: dict[str, Any] | None,
    state: Any,
    *,
    base_ideal_temp: float,
    desired_mode: str,
    mn: float | None,
    mx: float | None,
    is_mini_split: bool,
    emitter_offset: float = 0.0,
    entity_id: str | None = None,
) -> CompensatedTargetResult:
    """Compute a physical setpoint translated into the emitter's own sensor frame."""
    fallback_cmd = _clamp_hw(base_ideal_temp, mn, mx)

    def _revert(
        reason: SensorCompensationFallbackReason,
        *,
        emitter_temp: float | None = None,
        comfort_temp: float | None = None,
    ) -> CompensatedTargetResult:
        return CompensatedTargetResult(
            base_target_f=fallback_cmd,
            commanded_temp=fallback_cmd,
            compensation_f=0.0,
            emitter_temp_f=emitter_temp,
            space_comfort_temp_f=comfort_temp,
            fallback_reason=reason,
        )

    try:
        if not space_conf:
            return _revert(SensorCompensationFallbackReason.NO_SPACE_CONFIG)

        synthesis = manager.get_space_temp_synthesis(space_conf)
        comfort_temp = parse_finite_float(getattr(synthesis, "comfort_temp", None))
        if synthesis is None or comfort_temp is None:
            return _revert(SensorCompensationFallbackReason.SYNTHESIS_UNAVAILABLE)

        if bool(getattr(synthesis, "is_degraded", False)):
            return _revert(
                SensorCompensationFallbackReason.DEGRADED_SYNTHESIS,
                comfort_temp=comfort_temp,
            )

        if state is None:
            return _revert(
                SensorCompensationFallbackReason.EMITTER_STATE_UNAVAILABLE,
                comfort_temp=comfort_temp,
            )

        raw_mode = str(getattr(state, "state", "") or "").strip().lower()
        if raw_mode in _UNAVAILABLE_STATES:
            return _revert(
                SensorCompensationFallbackReason.EMITTER_STATE_UNAVAILABLE,
                comfort_temp=comfort_temp,
            )

        attrs = getattr(state, "attributes", None) or {}
        emitter_temp = parse_finite_float(attrs.get(ATTR_CURRENT_TEMPERATURE))
        if emitter_temp is None:
            return _revert(
                SensorCompensationFallbackReason.EMITTER_TEMP_UNAVAILABLE,
                comfort_temp=comfort_temp,
            )

        if is_mini_split:
            has_external_sensor = _mini_split_uses_external_sensor(
                space_conf, entity_id
            )
            if not has_external_sensor and (
                raw_mode == HVACMode.OFF
                or _is_mini_split_in_purge_window(manager, entity_id, state)
            ):
                return _revert(
                    SensorCompensationFallbackReason.MINI_SPLIT_OFF_UNPURGED,
                    emitter_temp=emitter_temp,
                    comfort_temp=comfort_temp,
                )

        cap_val = parse_finite_float(getattr(manager, "max_comfort_boost_f", 0.0))
        cap = max(0.0, cap_val) if cap_val is not None else 0.0
        raw_delta = (emitter_temp - emitter_offset) - comfort_temp
        clamped_delta = max(-cap, min(cap, raw_delta))

        parsed_step = parse_finite_float(attrs.get("target_temp_step"))
        step = (
            parsed_step
            if parsed_step is not None and 0.1 <= parsed_step <= 5.0
            else DEFAULT_TARGET_TEMP_STEP_F
        )

        raw_compensated = base_ideal_temp + clamped_delta
        quantized = _clamp_hw(round(round(raw_compensated / step) * step, 2), mn, mx)
        hw_raw_compensated = _clamp_hw(raw_compensated, mn, mx)

        commanded = quantized
        curr_target = parse_finite_float(attrs.get(ATTR_TEMPERATURE))
        hysteresis = step * SENSOR_COMPENSATION_HYSTERESIS_RATIO
        if (
            curr_target is not None
            and raw_mode == desired_mode
            and _clamp_hw(curr_target, mn, mx) == curr_target
            and abs(curr_target - round(curr_target / step) * step) < 1e-4
            and abs(hw_raw_compensated - curr_target) < hysteresis
        ):
            commanded = curr_target

        return CompensatedTargetResult(
            base_target_f=fallback_cmd,
            commanded_temp=commanded,
            compensation_f=round(commanded - fallback_cmd, 2),
            emitter_temp_f=emitter_temp,
            space_comfort_temp_f=comfort_temp,
            fallback_reason=None,
        )
    except Exception as err:  # noqa: BLE001 - fail-safe revert to whole-space setpoint
        _LOGGER.debug(
            "Sensor compensation failed; reverting to base setpoint %.1f: %s",
            fallback_cmd,
            err,
        )
        return _revert(SensorCompensationFallbackReason.COMPENSATION_ERROR)


def _record_emitter_compensation(
    manager: Any,
    e_id: str,
    entity_id: str,
    result: CompensatedTargetResult,
) -> None:
    """Record live per-emitter compensation telemetry for Diagnostics."""
    store = getattr(manager, "_emitter_compensation", None)
    if isinstance(store, dict):
        store[e_id] = result.to_dict(entity_id)


def _clear_emitter_compensation(manager: Any, e_id: str) -> None:
    """Clear per-emitter compensation telemetry when inactive or parked off."""
    store = getattr(manager, "_emitter_compensation", None)
    if isinstance(store, dict):
        store.pop(e_id, None)


async def _async_dispatch_clamped_cycle(
    manager: Any,
    *,
    e_id: str,
    entity_id: str,
    state: Any,
    space_conf: dict[str, Any] | None,
    ideal_temp: float,
    clamped_temp: float,
    desired_mode: str,
    mn: float | None,
    mx: float | None,
    emitter_offset: float,
    is_mini_split: bool,
    dry_run: bool,
    sibling_e_ids: list[str] | None = None,
    base_temp: float | None = None,
) -> None:
    """Shared setpoint-clamping hysteresis state machine for hydronic and mini-split emitters."""
    label = "Mini-split" if is_mini_split else "Hydronic"
    label_lo = label.lower()
    pass_mode_on_temp = desired_mode if not is_mini_split else None
    all_e_ids = sibling_e_ids if sibling_e_ids is not None else [e_id]

    if e_id not in manager._cycling_logged:
        _LOGGER.warning(
            "%s %s: ideal_temp %.1f clamped to %.1f (min=%s, max=%s). Engaging setpoint cycling.",
            label,
            entity_id,
            ideal_temp,
            clamped_temp,
            mn,
            mx,
        )
        manager._cycling_logged.add(e_id)

    curr_space_temp = (
        manager.get_space_temp_synthesis(space_conf).comfort_temp
        if space_conf
        else None
    )
    if curr_space_temp is None:
        _LOGGER.warning(
            "%s %s: space temp sensor unavailable; falling back to direct clamped setpoint %.1f",
            label,
            entity_id,
            clamped_temp,
        )
        for cand_id in all_e_ids:
            manager._cycling_state.pop(cand_id, None)
            if not is_mini_split:
                manager._cycling_logged.discard(cand_id)
            _clear_emitter_compensation(manager, cand_id)
        curr_mode = state.state if state else None
        curr_temp = state.attributes.get(ATTR_TEMPERATURE) if state else None
        if curr_mode != desired_mode:
            _LOGGER.info("Set %s %s mode to %s", label_lo, entity_id, desired_mode)
            await _async_set_hvac_mode(
                manager, entity_id, desired_mode, dry_run=dry_run
            )
        if curr_temp != clamped_temp:
            _LOGGER.info(
                "Set %s %s target temp to %s", label_lo, entity_id, clamped_temp
            )
            await _async_set_temperature(
                manager,
                entity_id,
                clamped_temp,
                dry_run=dry_run,
                hvac_mode=pass_mode_on_temp,
            )
        return

    for cand_id in all_e_ids:
        if cand_id != e_id:
            manager._cycling_state.pop(cand_id, None)
            manager._cycling_logged.discard(cand_id)
            _clear_emitter_compensation(manager, cand_id)

    space_target = base_temp if base_temp is not None else ideal_temp
    is_heating = desired_mode == HVACMode.HEAT
    if is_heating:
        on_threshold = space_target - manager.cycling_band
        off_threshold = space_target + manager.cycling_band
        should_turn_on = curr_space_temp < on_threshold
        should_turn_off = curr_space_temp >= off_threshold
    else:
        on_threshold = space_target + manager.cycling_band
        off_threshold = space_target - manager.cycling_band
        should_turn_on = curr_space_temp > on_threshold
        should_turn_off = curr_space_temp <= off_threshold

    comp_cycle = _compute_compensated_target(
        manager,
        space_conf,
        state,
        base_ideal_temp=off_threshold + emitter_offset,
        desired_mode=desired_mode,
        mn=mn,
        mx=mx,
        is_mini_split=is_mini_split,
        emitter_offset=emitter_offset,
        entity_id=entity_id,
    )
    cycle_on_temp = comp_cycle.commanded_temp
    currently_on = manager._cycling_state.setdefault(e_id, False)

    if not currently_on and should_turn_on:
        manager._cycling_state[e_id] = True
        _record_emitter_compensation(manager, e_id, entity_id, comp_cycle)
        cmp_op = "<" if is_heating else ">"
        _LOGGER.info(
            "Cycling ON %s %s: space_temp %.1f %s on_thresh %.1f (%s setpoint=%.1f)",
            label_lo,
            entity_id,
            curr_space_temp,
            cmp_op,
            on_threshold,
            desired_mode,
            cycle_on_temp,
        )
        await _async_set_hvac_mode(manager, entity_id, desired_mode, dry_run=dry_run)
        await _async_set_temperature(
            manager,
            entity_id,
            cycle_on_temp,
            dry_run=dry_run,
            hvac_mode=pass_mode_on_temp,
        )
    elif currently_on and should_turn_off:
        manager._cycling_state[e_id] = False
        _clear_emitter_compensation(manager, e_id)
        cmp_op = ">=" if is_heating else "<="
        _LOGGER.info(
            "Cycling OFF %s %s: space_temp %.1f %s off_thresh %.1f",
            label_lo,
            entity_id,
            curr_space_temp,
            cmp_op,
            off_threshold,
        )
        await _async_set_hvac_mode(manager, entity_id, HVACMode.OFF, dry_run=dry_run)
    elif currently_on:
        _record_emitter_compensation(manager, e_id, entity_id, comp_cycle)
        curr_mode = state.state if state else None
        curr_temp = state.attributes.get(ATTR_TEMPERATURE) if state else None
        if curr_mode != desired_mode:
            await _async_set_hvac_mode(
                manager, entity_id, desired_mode, dry_run=dry_run
            )
        if curr_temp != cycle_on_temp:
            await _async_set_temperature(
                manager,
                entity_id,
                cycle_on_temp,
                dry_run=dry_run,
                hvac_mode=pass_mode_on_temp,
            )
    else:
        _clear_emitter_compensation(manager, e_id)
        if (
            state
            and state.state != HVACMode.OFF
            and str(state.state or "").strip().lower() not in _UNAVAILABLE_STATES
        ):
            await _async_set_hvac_mode(
                manager, entity_id, HVACMode.OFF, dry_run=dry_run
            )


async def _async_dispatch_furnaces(
    manager: Any,
    plan: Any,
    spaces_by_id: dict[str, dict[str, Any]],
    dry_run: bool,
) -> None:
    """Dispatch physical furnace climate/switch entities according to plan directives."""
    furnace_by_entity: dict[str, list[str]] = {}
    for e_id, e_type in manager.emitter_types.items():
        if e_type != EmitterConfigType.FURNACE.value:
            continue
        entity_id = manager.emitter_entity_map.get(e_id)
        if entity_id:
            furnace_by_entity.setdefault(entity_id, []).append(e_id)

    for entity_id, e_ids in furnace_by_entity.items():
        state = manager.hass.states.get(entity_id)
        active_dir = None
        active_s_conf = None
        active_e_id = e_ids[0]
        for cand_id in e_ids:
            for s_id, s_dir in plan.space_directives.items():
                if (
                    s_dir.hvac_mode == HvacMode.HEAT
                    and cand_id in s_dir.active_delivery_unit_ids
                ):
                    active_e_id = cand_id
                    active_dir = s_dir
                    active_s_conf = spaces_by_id.get(s_id)
                    break
            if active_dir is not None:
                break

        if active_dir is None:
            for cand_id in e_ids:
                _clear_emitter_compensation(manager, cand_id)
            if (
                state
                and state.state != HVACMode.OFF
                and str(state.state or "").strip().lower() not in _UNAVAILABLE_STATES
            ):
                await _async_set_hvac_mode(
                    manager, entity_id, HVACMode.OFF, dry_run=dry_run
                )
            continue

        target_temp = active_dir.target_temp or DEFAULT_HEAT_TO
        emitter_offset = manager.emitter_offsets.get(active_e_id, 0.0)
        ideal_temp = target_temp + emitter_offset
        mn, mx = _extract_hw_bounds(state)
        comp_res = _compute_compensated_target(
            manager,
            active_s_conf,
            state,
            base_ideal_temp=ideal_temp,
            desired_mode=HVACMode.HEAT,
            mn=mn,
            mx=mx,
            is_mini_split=False,
            emitter_offset=emitter_offset,
            entity_id=entity_id,
        )
        _record_emitter_compensation(manager, active_e_id, entity_id, comp_res)
        curr_mode = state.state if state else None
        curr_temp = state.attributes.get(ATTR_TEMPERATURE) if state else None
        desired_state = STATE_ON if entity_id.startswith("switch.") else HVACMode.HEAT
        if curr_mode != desired_state:
            await _async_set_hvac_mode(
                manager, entity_id, HVACMode.HEAT, dry_run=dry_run
            )
        if not entity_id.startswith("switch.") and curr_temp != comp_res.commanded_temp:
            await _async_set_temperature(
                manager,
                entity_id,
                comp_res.commanded_temp,
                dry_run=dry_run,
                hvac_mode=HVACMode.HEAT,
            )


async def async_dispatch_subsidiary_commands(
    manager: Any, plan: Any, dry_run: bool
) -> None:
    """Actuate physical Home Assistant climate/switch entities according to plan directives."""
    spaces_by_id = {s[CONF_ID]: s for s in manager.spaces_config}
    await _async_dispatch_hydronic_zones(manager, plan, spaces_by_id, dry_run)
    await _async_dispatch_furnaces(manager, plan, spaces_by_id, dry_run)
    await _async_dispatch_mini_splits(manager, plan, spaces_by_id, dry_run)


async def _async_dispatch_hydronic_zones(
    manager: Any,
    plan: Any,
    spaces_by_id: dict[str, dict[str, Any]],
    dry_run: bool,
) -> None:
    """Dispatch hydronic boiler zone thermostats with clamping-cycling hysteresis."""
    active_boiler_zones = {
        (p_id, z_id)
        for p_id, prod_dir in plan.producer_directives.items()
        if prod_dir.active_zones
        for z_id in prod_dir.active_zones
    }

    emitter_producer_map: dict[str, str] = {}
    emitter_space_role: dict[str, tuple[str, SharedBoilerRole]] = {}
    if manager.topology:
        for space in manager.topology.spaces:
            for em in space.emitters:
                emitter_producer_map[em.id] = em.producer_id
                emitter_space_role[em.id] = (space.id, space.shared_boiler_role)

    role_priority = {
        SharedBoilerRole.PRIMARY: 0,
        SharedBoilerRole.INDEPENDENT: 1,
        SharedBoilerRole.SECONDARY: 2,
    }

    hydronic_by_entity: dict[str, list[str]] = {}
    for e_id, e_type in manager.emitter_types.items():
        if e_type != EmitterConfigType.HYDRONIC.value:
            continue
        entity_id = manager.emitter_entity_map.get(e_id)
        if entity_id:
            hydronic_by_entity.setdefault(entity_id, []).append(e_id)

    for entity_id, e_ids in hydronic_by_entity.items():
        state = manager.hass.states.get(entity_id)
        active_e_ids = [
            cand_id
            for cand_id in e_ids
            if (
                emitter_producer_map.get(cand_id),
                manager.emitter_zones.get(cand_id, "z1"),
            )
            in active_boiler_zones
        ]

        if not active_e_ids:
            for cand_id in e_ids:
                manager._cycling_state.pop(cand_id, None)
                manager._cycling_logged.discard(cand_id)
                _clear_emitter_compensation(manager, cand_id)
            if (
                state
                and state.state != HVACMode.OFF
                and str(state.state or "").strip().lower() not in _UNAVAILABLE_STATES
            ):
                _LOGGER.info("Set hydronic %s to off", entity_id)
                await _async_set_hvac_mode(
                    manager, entity_id, HVACMode.OFF, dry_run=dry_run
                )
            continue

        active_e_ids.sort(
            key=lambda cid: role_priority.get(
                emitter_space_role.get(cid, ("", SharedBoilerRole.INDEPENDENT))[1],
                1,
            )
        )
        e_id = active_e_ids[0]
        target_temp = DEFAULT_HEAT_TO
        calling_s_conf = None
        for cand_id in active_e_ids:
            for s_id, s_dir in plan.space_directives.items():
                if (
                    cand_id in s_dir.active_delivery_unit_ids
                    and s_dir.target_temp is not None
                ):
                    e_id = cand_id
                    target_temp = s_dir.target_temp
                    calling_s_conf = spaces_by_id.get(s_id)
                    break
            if calling_s_conf is not None:
                break

        emitter_offset = manager.emitter_offsets.get(e_id, 0.0)
        ideal_temp = target_temp + emitter_offset
        mn, mx = _extract_hw_bounds(state)
        clamped_temp = _clamp_hw(ideal_temp, mn, mx)

        if clamped_temp != ideal_temp:
            await _async_dispatch_clamped_cycle(
                manager,
                e_id=e_id,
                entity_id=entity_id,
                state=state,
                space_conf=calling_s_conf,
                ideal_temp=ideal_temp,
                clamped_temp=clamped_temp,
                desired_mode=HVACMode.HEAT,
                mn=mn,
                mx=mx,
                emitter_offset=emitter_offset,
                is_mini_split=False,
                dry_run=dry_run,
                sibling_e_ids=e_ids,
                base_temp=target_temp,
            )
            continue

        for cand_id in e_ids:
            manager._cycling_state.pop(cand_id, None)
            manager._cycling_logged.discard(cand_id)
            if cand_id != e_id:
                _clear_emitter_compensation(manager, cand_id)

        comp_res = _compute_compensated_target(
            manager,
            calling_s_conf,
            state,
            base_ideal_temp=ideal_temp,
            desired_mode=HVACMode.HEAT,
            mn=mn,
            mx=mx,
            is_mini_split=False,
            emitter_offset=emitter_offset,
            entity_id=entity_id,
        )
        _record_emitter_compensation(manager, e_id, entity_id, comp_res)
        commanded_temp = comp_res.commanded_temp

        curr_mode = state.state if state else None
        curr_temp = state.attributes.get(ATTR_TEMPERATURE) if state else None

        desired_state = STATE_ON if entity_id.startswith("switch.") else HVACMode.HEAT
        if curr_mode != desired_state:
            _LOGGER.info("Set hydronic %s to hvac_mode heat", entity_id)
            await _async_set_hvac_mode(
                manager, entity_id, HVACMode.HEAT, dry_run=dry_run
            )
        if not entity_id.startswith("switch.") and curr_temp != commanded_temp:
            if abs(comp_res.compensation_f) >= 0.05:
                _LOGGER.info(
                    "Set hydronic %s to heat target %s (base %.1f, comp %+.1f°F)",
                    entity_id,
                    commanded_temp,
                    ideal_temp,
                    comp_res.compensation_f,
                )
            else:
                _LOGGER.info(
                    "Set hydronic %s to heat target %s", entity_id, commanded_temp
                )
            await _async_set_temperature(
                manager,
                entity_id,
                commanded_temp,
                dry_run=dry_run,
                hvac_mode=HVACMode.HEAT,
            )


def _update_mini_split_overshoot_standby(
    manager: Any,
    *,
    e_id: str,
    entity_id: str,
    desired_mode: str,
    base_temp: float,
    curr_space_temp: float | None,
    is_rapid: bool,
) -> bool:
    """Update mini-split heating overshoot standby latch; return True if currently parked OFF."""
    if desired_mode == HVACMode.HEAT and curr_space_temp is not None and not is_rapid:
        off_thresh = base_temp + manager.MINI_SPLIT_OVERSHOOT_OFF_F
        rearm_thresh = base_temp + manager.MINI_SPLIT_OVERSHOOT_REARM_F
        if e_id not in manager._overshoot_standby and curr_space_temp >= off_thresh:
            manager._overshoot_standby.add(e_id)
            _LOGGER.info(
                "Overshoot standby OFF mini-split %s: space_temp %.1f >= %.1f (target=%.1f)",
                entity_id,
                curr_space_temp,
                off_thresh,
                base_temp,
            )
        elif e_id in manager._overshoot_standby and curr_space_temp <= rearm_thresh:
            manager._overshoot_standby.discard(e_id)
            _LOGGER.info(
                "Overshoot standby re-arming mini-split %s: space_temp %.1f <= %.1f (target=%.1f)",
                entity_id,
                curr_space_temp,
                rearm_thresh,
                base_temp,
            )
    else:
        manager._overshoot_standby.discard(e_id)
    return e_id in manager._overshoot_standby


async def _async_revert_omitted_mini_splits(
    manager: Any,
    plan: Any,
    spaces_by_id: dict[str, dict[str, Any]],
    spaces_topo_by_id: dict[str, Any],
    dry_run: bool,
) -> None:
    """Revert compensated mini-splits to base setpoint when their space is omitted from plan."""
    comp_store = getattr(manager, "_emitter_compensation", None)
    for s_id in spaces_by_id:
        if s_id in plan.space_directives:
            continue
        for e_id in _get_space_mini_split_ids(
            manager, s_id, spaces_topo_by_id.get(s_id)
        ):
            entity_id = manager.emitter_entity_map.get(e_id)
            if not entity_id:
                _clear_emitter_compensation(manager, e_id)
                continue
            prev_rec = comp_store.get(e_id) if isinstance(comp_store, dict) else None
            if prev_rec is None:
                continue
            state = manager.hass.states.get(entity_id)
            raw_mode = (
                str(getattr(state, "state", "") or "").strip().lower() if state else ""
            )
            if raw_mode == HVACMode.OFF or raw_mode in _UNAVAILABLE_STATES:
                _clear_emitter_compensation(manager, e_id)
                continue

            attrs = getattr(state, "attributes", None) or {}
            mn, mx = _extract_hw_bounds(state)
            revert_temp = parse_finite_float(prev_rec.get("base_target_f"))
            if revert_temp is None:
                space_ent = getattr(manager, "space_entities", {}).get(s_id)
                if space_ent is not None and hasattr(space_ent, "get_comfort_bounds"):
                    heat_to, cool_to = space_ent.get_comfort_bounds()
                    base = heat_to if raw_mode == HVACMode.HEAT else cool_to
                    if base is not None:
                        revert_temp = float(base) + manager.emitter_offsets.get(
                            e_id, 0.0
                        )
            if revert_temp is None:
                _clear_emitter_compensation(manager, e_id)
                continue

            revert_temp = _clamp_hw(revert_temp, mn, mx)
            curr_temp = parse_finite_float(attrs.get(ATTR_TEMPERATURE))
            if curr_temp != revert_temp:
                _LOGGER.info(
                    "Reverting mini-split %s to base target %.1f (space temperature unavailable)",
                    entity_id,
                    revert_temp,
                )
                await _async_set_temperature(
                    manager, entity_id, revert_temp, dry_run=dry_run
                )
            _record_emitter_compensation(
                manager,
                e_id,
                entity_id,
                CompensatedTargetResult(
                    base_target_f=revert_temp,
                    commanded_temp=revert_temp,
                    compensation_f=0.0,
                    emitter_temp_f=parse_finite_float(
                        attrs.get(ATTR_CURRENT_TEMPERATURE)
                    ),
                    space_comfort_temp_f=None,
                    fallback_reason=SensorCompensationFallbackReason.SYNTHESIS_UNAVAILABLE,
                ),
            )


async def _async_dispatch_mini_splits(
    manager: Any,
    plan: Any,
    spaces_by_id: dict[str, dict[str, Any]],
    dry_run: bool,
) -> None:
    """Dispatch mini-split indoor heads with clamping cycling and heating overshoot standby."""
    spaces_topo_by_id = (
        {sp.id: sp for sp in manager.topology.spaces} if manager.topology else {}
    )
    for s_id, s_dir in plan.space_directives.items():
        s_conf = spaces_by_id.get(s_id)
        for e_id in _get_space_mini_split_ids(
            manager, s_id, spaces_topo_by_id.get(s_id)
        ):
            entity_id = manager.emitter_entity_map.get(e_id)
            if not entity_id:
                continue
            state = manager.hass.states.get(entity_id)

            if not (
                e_id in s_dir.active_delivery_unit_ids
                and s_dir.hvac_mode != HvacMode.OFF
            ):
                manager._cycling_state.pop(e_id, None)
                manager._cycling_logged.discard(e_id)
                manager._overshoot_standby.discard(e_id)
                _clear_emitter_compensation(manager, e_id)
                if (
                    state
                    and state.state != HVACMode.OFF
                    and str(state.state or "").strip().lower()
                    not in _UNAVAILABLE_STATES
                ):
                    _LOGGER.info("Set mini-split %s mode to off", entity_id)
                    await _async_set_hvac_mode(
                        manager, entity_id, HVACMode.OFF, dry_run=dry_run
                    )
                continue

            desired_mode = s_dir.hvac_mode.value
            base_temp = s_dir.target_temp or (
                DEFAULT_HEAT_TO if desired_mode == HVACMode.HEAT else DEFAULT_COOL_TO
            )
            emitter_offset = manager.emitter_offsets.get(e_id, 0.0)
            ideal_temp = base_temp + emitter_offset
            mn, mx = _extract_hw_bounds(state)
            clamped_temp = _clamp_hw(ideal_temp, mn, mx)

            if clamped_temp != ideal_temp:
                manager._overshoot_standby.discard(e_id)
                await _async_dispatch_clamped_cycle(
                    manager,
                    e_id=e_id,
                    entity_id=entity_id,
                    state=state,
                    space_conf=s_conf,
                    ideal_temp=ideal_temp,
                    clamped_temp=clamped_temp,
                    desired_mode=desired_mode,
                    mn=mn,
                    mx=mx,
                    emitter_offset=emitter_offset,
                    is_mini_split=True,
                    dry_run=dry_run,
                    base_temp=base_temp,
                )
                continue

            manager._cycling_state.pop(e_id, None)
            manager._cycling_logged.discard(e_id)

            curr_space_temp = (
                manager.get_space_temp_synthesis(s_conf).comfort_temp
                if s_conf
                else None
            )
            is_rapid = (
                getattr(s_dir, "recovery_mode", RecoveryMode.AUTO)
                == RecoveryMode.RAPID_ALL_SOURCES
            )
            if _update_mini_split_overshoot_standby(
                manager,
                e_id=e_id,
                entity_id=entity_id,
                desired_mode=desired_mode,
                base_temp=base_temp,
                curr_space_temp=curr_space_temp,
                is_rapid=is_rapid,
            ):
                _clear_emitter_compensation(manager, e_id)
                if (
                    state
                    and state.state != HVACMode.OFF
                    and str(state.state or "").strip().lower()
                    not in _UNAVAILABLE_STATES
                ):
                    await _async_set_hvac_mode(
                        manager, entity_id, HVACMode.OFF, dry_run=dry_run
                    )
                continue

            comp_res = _compute_compensated_target(
                manager,
                s_conf,
                state,
                base_ideal_temp=ideal_temp,
                desired_mode=desired_mode,
                mn=mn,
                mx=mx,
                is_mini_split=True,
                emitter_offset=emitter_offset,
                entity_id=entity_id,
            )
            _record_emitter_compensation(manager, e_id, entity_id, comp_res)
            commanded_temp = comp_res.commanded_temp

            curr_mode = state.state if state else None
            curr_temp = state.attributes.get(ATTR_TEMPERATURE) if state else None

            if curr_mode != desired_mode:
                _LOGGER.info("Set mini-split %s mode to %s", entity_id, desired_mode)
                await _async_set_hvac_mode(
                    manager, entity_id, desired_mode, dry_run=dry_run
                )
            if curr_temp != commanded_temp:
                if abs(comp_res.compensation_f) >= 0.05:
                    _LOGGER.info(
                        "Set mini-split %s target temp to %s (base %.1f, comp %+.1f°F)",
                        entity_id,
                        commanded_temp,
                        ideal_temp,
                        comp_res.compensation_f,
                    )
                else:
                    _LOGGER.info(
                        "Set mini-split %s target temp to %s", entity_id, commanded_temp
                    )
                await _async_set_temperature(
                    manager, entity_id, commanded_temp, dry_run=dry_run
                )

    await _async_revert_omitted_mini_splits(
        manager, plan, spaces_by_id, spaces_topo_by_id, dry_run
    )
