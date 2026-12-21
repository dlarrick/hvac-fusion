"""Physical Home Assistant climate command dispatcher, cycling, and overshoot standby."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.climate import (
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
from homeassistant.const import ATTR_ENTITY_ID, ATTR_TEMPERATURE, CONF_ID
from hvac_crossover import HvacMode, RecoveryMode, SharedBoilerRole

from .const import DEFAULT_COOL_TO, DEFAULT_HEAT_TO, EmitterConfigType

_LOGGER = logging.getLogger(__name__)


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
            ideal_temp = target_temp + manager.emitter_offsets.get(e_id, 0.0)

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
                    cycle_on_temp = (
                        max(off_threshold, mn) if mn is not None else off_threshold
                    )
                    for cand_id in e_ids:
                        if cand_id != e_id:
                            manager._cycling_state.pop(cand_id, None)
                            manager._cycling_logged.discard(cand_id)
                    currently_on = manager._cycling_state.setdefault(e_id, False)

                    if not currently_on and curr_space_temp < on_threshold:
                        manager._cycling_state[e_id] = True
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
                if curr_temp != clamped_temp:
                    _LOGGER.info(
                        "Set hydronic %s to heat target %s", entity_id, clamped_temp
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
            for cand_id in e_ids:
                manager._cycling_state.pop(cand_id, None)
                manager._cycling_logged.discard(cand_id)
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
                ideal_temp = base_temp + manager.emitter_offsets.get(e_id, 0.0)

                mn = None
                mx = None
                if state:
                    raw_mn = state.attributes.get("min_temp")
                    raw_mx = state.attributes.get("max_temp")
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
                            cycle_on_temp = (
                                max(off_threshold, mn)
                                if mn is not None
                                else off_threshold
                            )

                            if not currently_on and curr_space_temp < on_threshold:
                                manager._cycling_state[e_id] = True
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
                            cycle_on_temp = (
                                min(off_threshold, mx)
                                if mx is not None
                                else off_threshold
                            )

                            if not currently_on and curr_space_temp > on_threshold:
                                manager._cycling_state[e_id] = True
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
                manager._cycling_state.pop(e_id, None)
                manager._cycling_logged.discard(e_id)
                manager._overshoot_standby.discard(e_id)
                if state and state.state != HVACMode.OFF:
                    _LOGGER.info("Set mini-split %s mode to off", entity_id)
                    if not dry_run:
                        await manager.hass.services.async_call(
                            CLIMATE_DOMAIN,
                            SERVICE_SET_HVAC_MODE,
                            {ATTR_ENTITY_ID: entity_id, ATTR_HVAC_MODE: HVACMode.OFF},
                            blocking=True,
                        )
