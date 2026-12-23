"""Physical Home Assistant climate command dispatcher, cycling, and overshoot standby."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from homeassistant.components.climate import (
    ATTR_CURRENT_TEMPERATURE,
    ATTR_HVAC_MODE,
    ATTR_MAX_TEMP,
    ATTR_MIN_TEMP,
    ATTR_TARGET_TEMP_STEP,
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
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
)
from hvac_crossover import HvacMode, RecoveryMode, SharedBoilerRole

from .const import (
    CONF_SENSOR_KIND,
    CONF_TEMP_SENSORS,
    DEFAULT_COOL_TO,
    DEFAULT_HEAT_TO,
    DEFAULT_MAX_COMFORT_BOOST_F,
    DEFAULT_TARGET_TEMP_STEP_F,
    EMITTER_ON_PURGE_DURATION,
    MAX_COMFORT_BOOST_LIMIT_F,
    SENSOR_COMPENSATION_HYSTERESIS_RATIO,
    EmitterConfigType,
    SensorCompensationFallbackReason,
    TempSensorKind,
)

_LOGGER = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class CompensatedTargetResult:
    """Resolved physical setpoint after closed-loop emitter sensor compensation."""

    base_target_f: float
    commanded_temp: float
    compensation_f: float
    emitter_temp_f: float | None
    space_comfort_temp_f: float | None
    fallback_reason: SensorCompensationFallbackReason | None = None


def _parse_finite_float(val: Any) -> float | None:
    """Parse a finite non-boolean numeric value, returning None if invalid."""
    if not isinstance(val, (int, float, str)) or isinstance(val, bool):
        return None
    try:
        parsed = float(val)
    except (ValueError, TypeError, OverflowError):
        return None
    return parsed if math.isfinite(parsed) else None


def _as_utc(dt: datetime) -> datetime:
    """Normalize a datetime to UTC (assuming UTC if naive)."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _mini_split_uses_external_sensor(
    space_conf: dict[str, Any] | None, entity_id: str | None
) -> bool:
    """Return True if a mini-split entity is explicitly configured with a non-onboard sensor kind.

    Mini-splits using remote wall sensors (e.g. MHK2/PAR-40), IR magic-eye, or
    external temperature injection (e.g. ESPHome CN105) report accurate room
    temperature even while off or immediately at turn-on, so they do not need
    the unpurged onboard-thermistor guard.
    """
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
    manager: Any, entity_id: str | None, state: Any
) -> bool:
    """Return True if an ON mini-split turned on within `EMITTER_ON_PURGE_DURATION`."""
    if EMITTER_ON_PURGE_DURATION <= timedelta(0):
        return False
    now_utc = datetime.now(UTC)

    on_map = getattr(manager, "_emitter_on_state", None)
    if isinstance(on_map, dict) and entity_id and entity_id in on_map:
        entry = on_map[entity_id]
        if (
            isinstance(entry, tuple)
            and len(entry) == 2
            and entry[0] is True
            and isinstance(entry[1], datetime)
        ):
            elapsed = now_utc - _as_utc(entry[1])
            return timedelta(0) <= elapsed < EMITTER_ON_PURGE_DURATION

    raw_lc = getattr(state, "last_changed", None)
    if isinstance(raw_lc, datetime):
        elapsed = now_utc - _as_utc(raw_lc)
        return timedelta(0) <= elapsed < EMITTER_ON_PURGE_DURATION
    return False


def _clamp_hw(val: float, mn: float | None, mx: float | None) -> float:
    """Clamp a temperature to optional hardware min/max bounds."""
    out = val
    if mn is not None:
        out = max(out, mn)
    if mx is not None:
        out = min(out, mx)
    return out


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
    """Translate space target into the emitter's sensor frame (`(T_emitter - offset) - T_comfort`).

    `emitter_offset` represents static built-in sensor calibration bias, so subtracting
    it from `T_emitter` prevents double-counting and clamps `±max_comfort_boost_f`
    symmetrically from reality. Reverts cleanly to the standard whole-space setpoint
    whenever any input is missing, invalid, degraded, or an off/just-started mini-split
    has not yet purged its onboard thermistor.
    """
    fallback_cmd = _clamp_hw(base_ideal_temp, mn, mx)

    def _revert(
        reason: SensorCompensationFallbackReason,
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
        if space_conf is None:
            return _revert(SensorCompensationFallbackReason.NO_SPACE_CONFIG)

        synthesis = manager.get_space_temp_synthesis(space_conf)
        comfort_temp = _parse_finite_float(getattr(synthesis, "comfort_temp", None))
        if comfort_temp is None:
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
        if raw_mode in (STATE_UNAVAILABLE, STATE_UNKNOWN, "none", ""):
            return _revert(
                SensorCompensationFallbackReason.EMITTER_STATE_UNAVAILABLE,
                comfort_temp=comfort_temp,
            )

        if (
            is_mini_split
            and not _mini_split_uses_external_sensor(space_conf, entity_id)
            and (
                raw_mode == HVACMode.OFF
                or _is_mini_split_in_purge_window(manager, entity_id, state)
            )
        ):
            return _revert(
                SensorCompensationFallbackReason.MINI_SPLIT_OFF_UNPURGED,
                comfort_temp=comfort_temp,
            )

        attrs = getattr(state, "attributes", None) or {}
        emitter_temp = _parse_finite_float(attrs.get(ATTR_CURRENT_TEMPERATURE))
        if emitter_temp is None or not (-20.0 <= emitter_temp <= 140.0):
            return _revert(
                SensorCompensationFallbackReason.EMITTER_TEMP_UNAVAILABLE,
                comfort_temp=comfort_temp,
            )

        raw_cap = _parse_finite_float(
            getattr(manager, "max_comfort_boost_f", DEFAULT_MAX_COMFORT_BOOST_F)
        )
        max_comp = (
            max(0.0, min(MAX_COMFORT_BOOST_LIMIT_F, raw_cap))
            if raw_cap is not None
            else DEFAULT_MAX_COMFORT_BOOST_F
        )

        if max_comp < 1e-6:
            return CompensatedTargetResult(
                base_target_f=fallback_cmd,
                commanded_temp=fallback_cmd,
                compensation_f=0.0,
                emitter_temp_f=emitter_temp,
                space_comfort_temp_f=comfort_temp,
                fallback_reason=None,
            )

        calibrated_emitter_temp = emitter_temp - emitter_offset
        raw_delta = calibrated_emitter_temp - comfort_temp
        clamped_delta = max(-max_comp, min(max_comp, raw_delta))

        parsed_step = _parse_finite_float(attrs.get(ATTR_TARGET_TEMP_STEP))
        step = (
            parsed_step
            if parsed_step is not None and 0.1 <= parsed_step <= 5.0
            else DEFAULT_TARGET_TEMP_STEP_F
        )

        raw_compensated = base_ideal_temp + clamped_delta
        quantized = _clamp_hw(round(round(raw_compensated / step) * step, 2), mn, mx)
        hw_raw_compensated = _clamp_hw(raw_compensated, mn, mx)

        commanded = quantized
        curr_target = _parse_finite_float(attrs.get(ATTR_TEMPERATURE))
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
        store[e_id] = {
            "entity_id": entity_id,
            "base_target_f": round(result.base_target_f, 2),
            "commanded_temp_f": round(result.commanded_temp, 2),
            "compensation_f": round(result.compensation_f, 2),
            "emitter_temp_f": (
                round(result.emitter_temp_f, 2)
                if result.emitter_temp_f is not None
                else None
            ),
            "space_comfort_temp_f": (
                round(result.space_comfort_temp_f, 2)
                if result.space_comfort_temp_f is not None
                else None
            ),
            "fallback_reason": (
                result.fallback_reason.value
                if result.fallback_reason is not None
                else None
            ),
        }


def _clear_emitter_compensation(manager: Any, e_id: str) -> None:
    """Clear per-emitter compensation telemetry when inactive or parked off."""
    store = getattr(manager, "_emitter_compensation", None)
    if isinstance(store, dict):
        store.pop(e_id, None)


async def async_dispatch_subsidiary_commands(
    manager: Any, plan: Any, dry_run: bool
) -> None:
    """Actuate physical Home Assistant climate entities according to plan directives."""
    spaces_by_id = {s[CONF_ID]: s for s in manager.spaces_config}
    await _async_dispatch_hydronic_zones(manager, plan, spaces_by_id, dry_run)
    await _async_dispatch_mini_splits(manager, plan, spaces_by_id, dry_run)


async def _async_dispatch_hydronic_zones(
    manager: Any,
    plan: Any,
    spaces_by_id: dict[str, dict[str, Any]],
    dry_run: bool,
) -> None:
    """Dispatch hydronic boiler zone thermostats with clamping-cycling hysteresis."""
    active_boiler_zones: set[tuple[str, str]] = set()
    for p_id, prod_dir in plan.producer_directives.items():
        if prod_dir.active_zones:
            for z_id in prod_dir.active_zones:
                active_boiler_zones.add((p_id, z_id))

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
        if not entity_id:
            continue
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

        if active_e_ids:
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
                found = False
                for s_id, s_dir in plan.space_directives.items():
                    if (
                        cand_id in s_dir.active_delivery_unit_ids
                        and s_dir.target_temp is not None
                    ):
                        e_id = cand_id
                        target_temp = s_dir.target_temp
                        calling_s_conf = spaces_by_id.get(s_id)
                        found = True
                        break
                if found:
                    break
            emitter_offset = manager.emitter_offsets.get(e_id, 0.0)
            ideal_temp = target_temp + emitter_offset

            mn = None
            mx = None
            if state:
                raw_mn = state.attributes.get(ATTR_MIN_TEMP)
                raw_mx = state.attributes.get(ATTR_MAX_TEMP)
                if raw_mn is not None:
                    mn = float(raw_mn)
                if raw_mx is not None:
                    mx = float(raw_mx)

            clamped_temp = ideal_temp
            if mn is not None:
                clamped_temp = max(clamped_temp, mn)
            if mx is not None:
                clamped_temp = min(clamped_temp, mx)

            is_clamped = clamped_temp != ideal_temp

            if is_clamped:
                if e_id not in manager._cycling_logged:
                    _LOGGER.warning(
                        "Hydronic %s: ideal_temp %.1f clamped to %.1f (min=%s, max=%s). Engaging setpoint cycling.",
                        entity_id,
                        ideal_temp,
                        clamped_temp,
                        mn,
                        mx,
                    )
                    manager._cycling_logged.add(e_id)

                curr_space_temp = (
                    manager.get_space_temp_synthesis(calling_s_conf).comfort_temp
                    if calling_s_conf
                    else None
                )
                if curr_space_temp is None:
                    _LOGGER.warning(
                        "Hydronic %s: space temp sensor unavailable; falling back to direct clamped setpoint %.1f",
                        entity_id,
                        clamped_temp,
                    )
                    for cand_id in e_ids:
                        manager._cycling_state.pop(cand_id, None)
                        manager._cycling_logged.discard(cand_id)
                        _clear_emitter_compensation(manager, cand_id)
                    curr_mode = state.state if state else None
                    curr_temp = (
                        state.attributes.get(ATTR_TEMPERATURE) if state else None
                    )
                    if curr_mode != HVACMode.HEAT:
                        _LOGGER.info("Set hydronic %s to hvac_mode heat", entity_id)
                        if not dry_run:
                            await manager.hass.services.async_call(
                                CLIMATE_DOMAIN,
                                SERVICE_SET_HVAC_MODE,
                                {
                                    ATTR_ENTITY_ID: entity_id,
                                    ATTR_HVAC_MODE: HVACMode.HEAT,
                                },
                                blocking=True,
                            )
                    if curr_temp != clamped_temp:
                        _LOGGER.info(
                            "Set hydronic %s to heat target %s",
                            entity_id,
                            clamped_temp,
                        )
                        if not dry_run:
                            await manager.hass.services.async_call(
                                CLIMATE_DOMAIN,
                                SERVICE_SET_TEMPERATURE,
                                {
                                    ATTR_ENTITY_ID: entity_id,
                                    ATTR_TEMPERATURE: clamped_temp,
                                    ATTR_HVAC_MODE: HVACMode.HEAT,
                                },
                                blocking=True,
                            )
                else:
                    on_threshold = ideal_temp - manager.cycling_band
                    off_threshold = ideal_temp + manager.cycling_band
                    comp_cycle = _compute_compensated_target(
                        manager,
                        calling_s_conf,
                        state,
                        base_ideal_temp=off_threshold,
                        desired_mode=HVACMode.HEAT,
                        mn=mn,
                        mx=mx,
                        is_mini_split=False,
                        emitter_offset=emitter_offset,
                        entity_id=entity_id,
                    )
                    cycle_on_temp = comp_cycle.commanded_temp
                    for cand_id in e_ids:
                        if cand_id != e_id:
                            manager._cycling_state.pop(cand_id, None)
                            manager._cycling_logged.discard(cand_id)
                            _clear_emitter_compensation(manager, cand_id)
                    currently_on = manager._cycling_state.setdefault(e_id, False)

                    if not currently_on and curr_space_temp < on_threshold:
                        manager._cycling_state[e_id] = True
                        _record_emitter_compensation(
                            manager, e_id, entity_id, comp_cycle
                        )
                        _LOGGER.info(
                            "Cycling ON hydronic %s: space_temp %.1f < on_thresh %.1f (setpoint=%.1f)",
                            entity_id,
                            curr_space_temp,
                            on_threshold,
                            cycle_on_temp,
                        )
                        if not dry_run:
                            await manager.hass.services.async_call(
                                CLIMATE_DOMAIN,
                                SERVICE_SET_HVAC_MODE,
                                {
                                    ATTR_ENTITY_ID: entity_id,
                                    ATTR_HVAC_MODE: HVACMode.HEAT,
                                },
                                blocking=True,
                            )
                            await manager.hass.services.async_call(
                                CLIMATE_DOMAIN,
                                SERVICE_SET_TEMPERATURE,
                                {
                                    ATTR_ENTITY_ID: entity_id,
                                    ATTR_TEMPERATURE: cycle_on_temp,
                                    ATTR_HVAC_MODE: HVACMode.HEAT,
                                },
                                blocking=True,
                            )
                    elif currently_on and curr_space_temp >= off_threshold:
                        manager._cycling_state[e_id] = False
                        _clear_emitter_compensation(manager, e_id)
                        _LOGGER.info(
                            "Cycling OFF hydronic %s: space_temp %.1f >= off_thresh %.1f",
                            entity_id,
                            curr_space_temp,
                            off_threshold,
                        )
                        if not dry_run:
                            await manager.hass.services.async_call(
                                CLIMATE_DOMAIN,
                                SERVICE_SET_HVAC_MODE,
                                {
                                    ATTR_ENTITY_ID: entity_id,
                                    ATTR_HVAC_MODE: HVACMode.OFF,
                                },
                                blocking=True,
                            )
                    elif currently_on:
                        _record_emitter_compensation(
                            manager, e_id, entity_id, comp_cycle
                        )
                        curr_mode = state.state if state else None
                        curr_temp = (
                            state.attributes.get(ATTR_TEMPERATURE) if state else None
                        )
                        if curr_mode != HVACMode.HEAT and not dry_run:
                            await manager.hass.services.async_call(
                                CLIMATE_DOMAIN,
                                SERVICE_SET_HVAC_MODE,
                                {
                                    ATTR_ENTITY_ID: entity_id,
                                    ATTR_HVAC_MODE: HVACMode.HEAT,
                                },
                                blocking=True,
                            )
                        if curr_temp != cycle_on_temp and not dry_run:
                            await manager.hass.services.async_call(
                                CLIMATE_DOMAIN,
                                SERVICE_SET_TEMPERATURE,
                                {
                                    ATTR_ENTITY_ID: entity_id,
                                    ATTR_TEMPERATURE: cycle_on_temp,
                                    ATTR_HVAC_MODE: HVACMode.HEAT,
                                },
                                blocking=True,
                            )
                    else:
                        _clear_emitter_compensation(manager, e_id)
                        if state and state.state != HVACMode.OFF and not dry_run:
                            await manager.hass.services.async_call(
                                CLIMATE_DOMAIN,
                                SERVICE_SET_HVAC_MODE,
                                {
                                    ATTR_ENTITY_ID: entity_id,
                                    ATTR_HVAC_MODE: HVACMode.OFF,
                                },
                                blocking=True,
                            )
            else:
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

                if curr_mode != HVACMode.HEAT:
                    _LOGGER.info("Set hydronic %s to hvac_mode heat", entity_id)
                    if not dry_run:
                        await manager.hass.services.async_call(
                            CLIMATE_DOMAIN,
                            SERVICE_SET_HVAC_MODE,
                            {ATTR_ENTITY_ID: entity_id, ATTR_HVAC_MODE: HVACMode.HEAT},
                            blocking=True,
                        )
                if curr_temp != commanded_temp:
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
                            "Set hydronic %s to heat target %s",
                            entity_id,
                            commanded_temp,
                        )
                    if not dry_run:
                        await manager.hass.services.async_call(
                            CLIMATE_DOMAIN,
                            SERVICE_SET_TEMPERATURE,
                            {
                                ATTR_ENTITY_ID: entity_id,
                                ATTR_TEMPERATURE: commanded_temp,
                                ATTR_HVAC_MODE: HVACMode.HEAT,
                            },
                            blocking=True,
                        )
        else:
            for cand_id in e_ids:
                manager._cycling_state.pop(cand_id, None)
                manager._cycling_logged.discard(cand_id)
                _clear_emitter_compensation(manager, cand_id)
            if state and state.state != HVACMode.OFF:
                _LOGGER.info("Set hydronic %s to off", entity_id)
                if not dry_run:
                    await manager.hass.services.async_call(
                        CLIMATE_DOMAIN,
                        SERVICE_SET_HVAC_MODE,
                        {ATTR_ENTITY_ID: entity_id, ATTR_HVAC_MODE: HVACMode.OFF},
                        blocking=True,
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
        topo_space = spaces_topo_by_id.get(s_id)
        if topo_space is not None:
            space_mini_split_ids = [
                em.id
                for em in topo_space.emitters
                if manager.emitter_types.get(em.id)
                == EmitterConfigType.MINI_SPLIT.value
            ]
        else:
            space_mini_split_ids = [
                e_id
                for e_id, e_type in manager.emitter_types.items()
                if e_type == EmitterConfigType.MINI_SPLIT.value
                and e_id.startswith(f"{s_id}_")
            ]
        for e_id in space_mini_split_ids:
            entity_id = manager.emitter_entity_map.get(e_id)
            if not entity_id:
                continue
            state = manager.hass.states.get(entity_id)

            if (
                e_id in s_dir.active_delivery_unit_ids
                and s_dir.hvac_mode != HvacMode.OFF
            ):
                desired_mode = s_dir.hvac_mode.value
                base_temp = s_dir.target_temp or (
                    DEFAULT_HEAT_TO
                    if desired_mode == HVACMode.HEAT
                    else DEFAULT_COOL_TO
                )
                emitter_offset = manager.emitter_offsets.get(e_id, 0.0)
                ideal_temp = base_temp + emitter_offset

                mn = None
                mx = None
                if state:
                    raw_mn = state.attributes.get(ATTR_MIN_TEMP)
                    raw_mx = state.attributes.get(ATTR_MAX_TEMP)
                    if raw_mn is not None:
                        mn = float(raw_mn)
                    if raw_mx is not None:
                        mx = float(raw_mx)

                clamped_temp = ideal_temp
                if mn is not None:
                    clamped_temp = max(clamped_temp, mn)
                if mx is not None:
                    clamped_temp = min(clamped_temp, mx)

                is_clamped = clamped_temp != ideal_temp

                if is_clamped:
                    manager._overshoot_standby.discard(e_id)
                    if e_id not in manager._cycling_logged:
                        _LOGGER.warning(
                            "Mini-split %s: ideal_temp %.1f clamped to %.1f (min=%s, max=%s)."
                            " Engaging setpoint cycling.",
                            entity_id,
                            ideal_temp,
                            clamped_temp,
                            mn,
                            mx,
                        )
                        manager._cycling_logged.add(e_id)

                    curr_space_temp = (
                        manager.get_space_temp_synthesis(s_conf).comfort_temp
                        if s_conf
                        else None
                    )
                    if curr_space_temp is None:
                        _LOGGER.warning(
                            "Mini-split %s: space temp sensor unavailable; "
                            "falling back to direct clamped setpoint %.1f",
                            entity_id,
                            clamped_temp,
                        )
                        manager._cycling_state.pop(e_id, None)
                        _clear_emitter_compensation(manager, e_id)
                        curr_mode = state.state if state else None
                        curr_temp = (
                            state.attributes.get(ATTR_TEMPERATURE) if state else None
                        )
                        if curr_mode != desired_mode:
                            _LOGGER.info(
                                "Set mini-split %s mode to %s",
                                entity_id,
                                desired_mode,
                            )
                            if not dry_run:
                                await manager.hass.services.async_call(
                                    CLIMATE_DOMAIN,
                                    SERVICE_SET_HVAC_MODE,
                                    {
                                        ATTR_ENTITY_ID: entity_id,
                                        ATTR_HVAC_MODE: desired_mode,
                                    },
                                    blocking=True,
                                )
                        if curr_temp != clamped_temp:
                            _LOGGER.info(
                                "Set mini-split %s target temp to %s",
                                entity_id,
                                clamped_temp,
                            )
                            if not dry_run:
                                await manager.hass.services.async_call(
                                    CLIMATE_DOMAIN,
                                    SERVICE_SET_TEMPERATURE,
                                    {
                                        ATTR_ENTITY_ID: entity_id,
                                        ATTR_TEMPERATURE: clamped_temp,
                                    },
                                    blocking=True,
                                )
                    else:
                        currently_on = manager._cycling_state.setdefault(e_id, False)

                        if desired_mode == HVACMode.HEAT:
                            on_threshold = ideal_temp - manager.cycling_band
                            off_threshold = ideal_temp + manager.cycling_band
                            comp_cycle = _compute_compensated_target(
                                manager,
                                s_conf,
                                state,
                                base_ideal_temp=off_threshold,
                                desired_mode=HVACMode.HEAT,
                                mn=mn,
                                mx=mx,
                                is_mini_split=True,
                                emitter_offset=emitter_offset,
                                entity_id=entity_id,
                            )
                            cycle_on_temp = comp_cycle.commanded_temp

                            if not currently_on and curr_space_temp < on_threshold:
                                manager._cycling_state[e_id] = True
                                _record_emitter_compensation(
                                    manager, e_id, entity_id, comp_cycle
                                )
                                _LOGGER.info(
                                    "Cycling ON mini-split %s: space_temp %.1f < on_thresh %.1f "
                                    "(heat setpoint=%.1f)",
                                    entity_id,
                                    curr_space_temp,
                                    on_threshold,
                                    cycle_on_temp,
                                )
                                if not dry_run:
                                    await manager.hass.services.async_call(
                                        CLIMATE_DOMAIN,
                                        SERVICE_SET_HVAC_MODE,
                                        {
                                            ATTR_ENTITY_ID: entity_id,
                                            ATTR_HVAC_MODE: HVACMode.HEAT,
                                        },
                                        blocking=True,
                                    )
                                    await manager.hass.services.async_call(
                                        CLIMATE_DOMAIN,
                                        SERVICE_SET_TEMPERATURE,
                                        {
                                            ATTR_ENTITY_ID: entity_id,
                                            ATTR_TEMPERATURE: cycle_on_temp,
                                        },
                                        blocking=True,
                                    )
                            elif currently_on and curr_space_temp >= off_threshold:
                                manager._cycling_state[e_id] = False
                                _clear_emitter_compensation(manager, e_id)
                                _LOGGER.info(
                                    "Cycling OFF mini-split %s: space_temp %.1f >= off_thresh %.1f",
                                    entity_id,
                                    curr_space_temp,
                                    off_threshold,
                                )
                                if not dry_run:
                                    await manager.hass.services.async_call(
                                        CLIMATE_DOMAIN,
                                        SERVICE_SET_HVAC_MODE,
                                        {
                                            ATTR_ENTITY_ID: entity_id,
                                            ATTR_HVAC_MODE: HVACMode.OFF,
                                        },
                                        blocking=True,
                                    )
                            elif currently_on:
                                _record_emitter_compensation(
                                    manager, e_id, entity_id, comp_cycle
                                )
                                curr_mode = state.state if state else None
                                curr_temp = (
                                    state.attributes.get(ATTR_TEMPERATURE)
                                    if state
                                    else None
                                )
                                if curr_mode != HVACMode.HEAT and not dry_run:
                                    await manager.hass.services.async_call(
                                        CLIMATE_DOMAIN,
                                        SERVICE_SET_HVAC_MODE,
                                        {
                                            ATTR_ENTITY_ID: entity_id,
                                            ATTR_HVAC_MODE: HVACMode.HEAT,
                                        },
                                        blocking=True,
                                    )
                                if curr_temp != cycle_on_temp and not dry_run:
                                    await manager.hass.services.async_call(
                                        CLIMATE_DOMAIN,
                                        SERVICE_SET_TEMPERATURE,
                                        {
                                            ATTR_ENTITY_ID: entity_id,
                                            ATTR_TEMPERATURE: cycle_on_temp,
                                        },
                                        blocking=True,
                                    )
                            else:
                                _clear_emitter_compensation(manager, e_id)
                                if (
                                    state
                                    and state.state != HVACMode.OFF
                                    and not dry_run
                                ):
                                    await manager.hass.services.async_call(
                                        CLIMATE_DOMAIN,
                                        SERVICE_SET_HVAC_MODE,
                                        {
                                            ATTR_ENTITY_ID: entity_id,
                                            ATTR_HVAC_MODE: HVACMode.OFF,
                                        },
                                        blocking=True,
                                    )
                        else:
                            on_threshold = ideal_temp + manager.cycling_band
                            off_threshold = ideal_temp - manager.cycling_band
                            comp_cycle = _compute_compensated_target(
                                manager,
                                s_conf,
                                state,
                                base_ideal_temp=off_threshold,
                                desired_mode=HVACMode.COOL,
                                mn=mn,
                                mx=mx,
                                is_mini_split=True,
                                emitter_offset=emitter_offset,
                                entity_id=entity_id,
                            )
                            cycle_on_temp = comp_cycle.commanded_temp

                            if not currently_on and curr_space_temp > on_threshold:
                                manager._cycling_state[e_id] = True
                                _record_emitter_compensation(
                                    manager, e_id, entity_id, comp_cycle
                                )
                                _LOGGER.info(
                                    "Cycling ON mini-split %s: space_temp %.1f > on_thresh %.1f "
                                    "(cool setpoint=%.1f)",
                                    entity_id,
                                    curr_space_temp,
                                    on_threshold,
                                    cycle_on_temp,
                                )
                                if not dry_run:
                                    await manager.hass.services.async_call(
                                        CLIMATE_DOMAIN,
                                        SERVICE_SET_HVAC_MODE,
                                        {
                                            ATTR_ENTITY_ID: entity_id,
                                            ATTR_HVAC_MODE: HVACMode.COOL,
                                        },
                                        blocking=True,
                                    )
                                    await manager.hass.services.async_call(
                                        CLIMATE_DOMAIN,
                                        SERVICE_SET_TEMPERATURE,
                                        {
                                            ATTR_ENTITY_ID: entity_id,
                                            ATTR_TEMPERATURE: cycle_on_temp,
                                        },
                                        blocking=True,
                                    )
                            elif currently_on and curr_space_temp <= off_threshold:
                                manager._cycling_state[e_id] = False
                                _clear_emitter_compensation(manager, e_id)
                                _LOGGER.info(
                                    "Cycling OFF mini-split %s: space_temp %.1f <= off_thresh %.1f",
                                    entity_id,
                                    curr_space_temp,
                                    off_threshold,
                                )
                                if not dry_run:
                                    await manager.hass.services.async_call(
                                        CLIMATE_DOMAIN,
                                        SERVICE_SET_HVAC_MODE,
                                        {
                                            ATTR_ENTITY_ID: entity_id,
                                            ATTR_HVAC_MODE: HVACMode.OFF,
                                        },
                                        blocking=True,
                                    )
                            elif currently_on:
                                _record_emitter_compensation(
                                    manager, e_id, entity_id, comp_cycle
                                )
                                curr_mode = state.state if state else None
                                curr_temp = (
                                    state.attributes.get(ATTR_TEMPERATURE)
                                    if state
                                    else None
                                )
                                if curr_mode != HVACMode.COOL and not dry_run:
                                    await manager.hass.services.async_call(
                                        CLIMATE_DOMAIN,
                                        SERVICE_SET_HVAC_MODE,
                                        {
                                            ATTR_ENTITY_ID: entity_id,
                                            ATTR_HVAC_MODE: HVACMode.COOL,
                                        },
                                        blocking=True,
                                    )
                                if curr_temp != cycle_on_temp and not dry_run:
                                    await manager.hass.services.async_call(
                                        CLIMATE_DOMAIN,
                                        SERVICE_SET_TEMPERATURE,
                                        {
                                            ATTR_ENTITY_ID: entity_id,
                                            ATTR_TEMPERATURE: cycle_on_temp,
                                        },
                                        blocking=True,
                                    )
                            else:
                                _clear_emitter_compensation(manager, e_id)
                                if (
                                    state
                                    and state.state != HVACMode.OFF
                                    and not dry_run
                                ):
                                    await manager.hass.services.async_call(
                                        CLIMATE_DOMAIN,
                                        SERVICE_SET_HVAC_MODE,
                                        {
                                            ATTR_ENTITY_ID: entity_id,
                                            ATTR_HVAC_MODE: HVACMode.OFF,
                                        },
                                        blocking=True,
                                    )
                else:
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
                    if (
                        desired_mode == HVACMode.HEAT
                        and curr_space_temp is not None
                        and not is_rapid
                    ):
                        off_thresh = base_temp + manager.MINI_SPLIT_OVERSHOOT_OFF_F
                        rearm_thresh = base_temp + manager.MINI_SPLIT_OVERSHOOT_REARM_F
                        if (
                            e_id not in manager._overshoot_standby
                            and curr_space_temp >= off_thresh
                        ):
                            manager._overshoot_standby.add(e_id)
                            _LOGGER.info(
                                "Overshoot standby OFF mini-split %s: "
                                "space_temp %.1f >= %.1f (target=%.1f)",
                                entity_id,
                                curr_space_temp,
                                off_thresh,
                                base_temp,
                            )
                        elif (
                            e_id in manager._overshoot_standby
                            and curr_space_temp <= rearm_thresh
                        ):
                            manager._overshoot_standby.discard(e_id)
                            _LOGGER.info(
                                "Overshoot standby re-arming mini-split %s: "
                                "space_temp %.1f <= %.1f (target=%.1f)",
                                entity_id,
                                curr_space_temp,
                                rearm_thresh,
                                base_temp,
                            )
                    else:
                        manager._overshoot_standby.discard(e_id)

                    if e_id in manager._overshoot_standby:
                        _clear_emitter_compensation(manager, e_id)
                        if state and state.state != HVACMode.OFF and not dry_run:
                            await manager.hass.services.async_call(
                                CLIMATE_DOMAIN,
                                SERVICE_SET_HVAC_MODE,
                                {
                                    ATTR_ENTITY_ID: entity_id,
                                    ATTR_HVAC_MODE: HVACMode.OFF,
                                },
                                blocking=True,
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
                    curr_temp = (
                        state.attributes.get(ATTR_TEMPERATURE) if state else None
                    )

                    if curr_mode != desired_mode:
                        _LOGGER.info(
                            "Set mini-split %s mode to %s", entity_id, desired_mode
                        )
                        if not dry_run:
                            await manager.hass.services.async_call(
                                CLIMATE_DOMAIN,
                                SERVICE_SET_HVAC_MODE,
                                {
                                    ATTR_ENTITY_ID: entity_id,
                                    ATTR_HVAC_MODE: desired_mode,
                                },
                                blocking=True,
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
                                "Set mini-split %s target temp to %s",
                                entity_id,
                                commanded_temp,
                            )
                        if not dry_run:
                            await manager.hass.services.async_call(
                                CLIMATE_DOMAIN,
                                SERVICE_SET_TEMPERATURE,
                                {
                                    ATTR_ENTITY_ID: entity_id,
                                    ATTR_TEMPERATURE: commanded_temp,
                                },
                                blocking=True,
                            )
            else:
                manager._cycling_state.pop(e_id, None)
                manager._cycling_logged.discard(e_id)
                manager._overshoot_standby.discard(e_id)
                _clear_emitter_compensation(manager, e_id)
                if state and state.state != HVACMode.OFF:
                    _LOGGER.info("Set mini-split %s mode to off", entity_id)
                    if not dry_run:
                        await manager.hass.services.async_call(
                            CLIMATE_DOMAIN,
                            SERVICE_SET_HVAC_MODE,
                            {ATTR_ENTITY_ID: entity_id, ATTR_HVAC_MODE: HVACMode.OFF},
                            blocking=True,
                        )

    # Fail-safe revert for spaces omitted from plan.space_directives (e.g. sensor offline):
    # revert any previously compensated active mini-split to its uncompensated base setpoint.
    comp_store = getattr(manager, "_emitter_compensation", None)
    for s_id in spaces_by_id:
        if s_id in plan.space_directives:
            continue
        topo_space = spaces_topo_by_id.get(s_id)
        if topo_space is not None:
            omitted_ms_ids = [
                em.id
                for em in topo_space.emitters
                if manager.emitter_types.get(em.id)
                == EmitterConfigType.MINI_SPLIT.value
            ]
        else:
            omitted_ms_ids = [
                e_id
                for e_id, e_type in manager.emitter_types.items()
                if e_type == EmitterConfigType.MINI_SPLIT.value
                and e_id.startswith(f"{s_id}_")
            ]
        for e_id in omitted_ms_ids:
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
            if raw_mode in (HVACMode.OFF, STATE_UNAVAILABLE, STATE_UNKNOWN, "none", ""):
                _clear_emitter_compensation(manager, e_id)
                continue

            attrs = getattr(state, "attributes", None) or {}
            mn = _parse_finite_float(attrs.get(ATTR_MIN_TEMP))
            mx = _parse_finite_float(attrs.get(ATTR_MAX_TEMP))
            revert_temp = _parse_finite_float(prev_rec.get("base_target_f"))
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
            curr_temp = _parse_finite_float(attrs.get(ATTR_TEMPERATURE))
            if curr_temp != revert_temp:
                _LOGGER.info(
                    "Reverting mini-split %s to base target %.1f (space temperature unavailable)",
                    entity_id,
                    revert_temp,
                )
                if not dry_run:
                    await manager.hass.services.async_call(
                        CLIMATE_DOMAIN,
                        SERVICE_SET_TEMPERATURE,
                        {
                            ATTR_ENTITY_ID: entity_id,
                            ATTR_TEMPERATURE: revert_temp,
                        },
                        blocking=True,
                    )
            _record_emitter_compensation(
                manager,
                e_id,
                entity_id,
                CompensatedTargetResult(
                    base_target_f=revert_temp,
                    commanded_temp=revert_temp,
                    compensation_f=0.0,
                    emitter_temp_f=_parse_finite_float(
                        attrs.get(ATTR_CURRENT_TEMPERATURE)
                    ),
                    space_comfort_temp_f=None,
                    fallback_reason=SensorCompensationFallbackReason.SYNTHESIS_UNAVAILABLE,
                ),
            )
