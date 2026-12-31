"""Home Assistant service registration for HVAC Fusion."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from homeassistant.const import (
    ATTR_AREA_ID,
    ATTR_DEVICE_ID,
    ATTR_ENTITY_ID,
    ATTR_FLOOR_ID,
    ATTR_LABEL_ID,
    ENTITY_MATCH_ALL,
)
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.service import async_extract_entity_ids

from .const import (
    DEFAULT_RAPID_RECOVERY_DURATION_MINUTES,
    DOMAIN,
    ComfortBoostFeeling,
)

_LOGGER = logging.getLogger(__name__)

_TARGET_KEYS = (
    ATTR_ENTITY_ID,
    ATTR_AREA_ID,
    ATTR_DEVICE_ID,
    ATTR_FLOOR_ID,
    ATTR_LABEL_ID,
)


def parse_rapid_recovery_duration(
    raw_dur: Any,
    *,
    default: int = DEFAULT_RAPID_RECOVERY_DURATION_MINUTES,
    allow_none: bool = True,
) -> int | None:
    """Parse `duration_minutes` for rapid recovery, rejecting booleans and invalid strings."""
    if raw_dur is None:
        return None if allow_none else default
    if isinstance(raw_dur, bool):
        _LOGGER.warning(
            "Invalid boolean duration_minutes %r for rapid_recovery; using default %s",
            raw_dur,
            default,
        )
        return default
    try:
        return int(float(raw_dur))
    except (ValueError, TypeError):
        _LOGGER.warning(
            "Invalid duration_minutes %r for rapid_recovery; using default %s",
            raw_dur,
            default,
        )
        return default


def _parse_bool(raw: Any, default: bool = True) -> bool:
    try:
        return bool(cv.boolean(raw))
    except vol.Invalid:
        return default


def _extract_raw_targets(call: ServiceCall) -> list[str]:
    """Normalize `ATTR_ENTITY_ID` from a ServiceCall to a list of strings."""
    raw = call.data.get(ATTR_ENTITY_ID)
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, list):
        return [str(x) for x in raw]
    return []


def _matching_space_entities(
    manager: Any,
    *,
    target_all: bool,
    entity_ids: set[str],
    raw_ids: set[str],
) -> list[Any]:
    """Return space climate entities matching explicit target IDs (or all spaces)."""
    matched: list[Any] = []
    for space_id, climate_entity in manager.space_entities.items():
        c_id = getattr(climate_entity, "entity_id", None)
        if (
            target_all
            or (c_id and (c_id in entity_ids or c_id in raw_ids))
            or space_id in raw_ids
        ):
            matched.append(climate_entity)
    return matched


async def _resolve_rapid_recovery_targets(call: ServiceCall, manager: Any) -> list[Any]:
    """Resolve full HA target selector (entity/area/device/floor/label) to space entities."""
    has_explicit_target = any(call.data.get(k) is not None for k in _TARGET_KEYS)
    if not has_explicit_target:
        return list(manager.space_entities.values())

    raw_eid = call.data.get(ATTR_ENTITY_ID)
    if raw_eid == ENTITY_MATCH_ALL or (
        isinstance(raw_eid, list) and ENTITY_MATCH_ALL in raw_eid
    ):
        return list(manager.space_entities.values())

    resolved_entity_ids: set[str] = set()
    try:
        resolved_entity_ids = set(await async_extract_entity_ids(call))
    except Exception as err:  # noqa: BLE001 - safe under mocked hass
        _LOGGER.debug(
            "Could not extract target entity_ids for rapid_recovery: %s",
            err,
        )
    raw_entity_ids = set(_extract_raw_targets(call))
    return _matching_space_entities(
        manager,
        target_all=False,
        entity_ids=resolved_entity_ids,
        raw_ids=raw_entity_ids,
    )


def _default_get_manager(hass: HomeAssistant) -> Any | None:
    """Resolve the active HvacFusionManager from `hass.data`."""
    data = hass.data.get(DOMAIN)
    if hasattr(data, "async_evaluate"):
        return data
    if not isinstance(data, dict):
        return None
    if hasattr(data.get("manager"), "async_evaluate"):
        return data["manager"]
    for val in data.values():
        if hasattr(val, "async_evaluate"):
            return val
    return None


def async_register_services(
    hass: HomeAssistant,
    get_manager_fn: Callable[[HomeAssistant], Any | None] | None = None,
) -> None:
    """Register hvac_fusion integration services."""
    resolve_manager = get_manager_fn or _default_get_manager

    async def handle_acquire_lock(call: ServiceCall) -> None:
        schedule_id = call.data.get("schedule_id", "")
        duration = int(call.data.get("duration", 300))
        if manager := resolve_manager(hass):
            manager.acquire_schedule_lock(schedule_id, duration)

    async def handle_release_lock(call: ServiceCall) -> None:
        schedule_id = call.data.get("schedule_id", "")
        if manager := resolve_manager(hass):
            manager.release_schedule_lock(schedule_id)

    async def handle_comfort_boost(call: ServiceCall) -> None:
        feeling = str(
            call.data.get("feeling", ComfortBoostFeeling.TOO_COLD.value)
        ).lower()
        raw_delta = call.data.get("delta_f", 2.0)
        raw_duration = call.data.get("duration_minutes", 120)
        if isinstance(raw_delta, bool):
            raise ServiceValidationError("delta_f must be a number.")
        try:
            delta_f = float(raw_delta)
        except (ValueError, TypeError) as err:
            raise ServiceValidationError(f"Invalid delta_f: {raw_delta!r}") from err
        if isinstance(raw_duration, bool):
            raise ServiceValidationError("duration_minutes must be an integer.")
        try:
            duration_minutes = int(raw_duration)
        except (ValueError, TypeError) as err:
            raise ServiceValidationError(
                f"Invalid duration_minutes: {raw_duration!r}"
            ) from err
        decay = _parse_bool(call.data.get("decay", True), default=True)
        manager = resolve_manager(hass)
        if not manager:
            return
        raw_targets = set(_extract_raw_targets(call))
        for climate_entity in _matching_space_entities(
            manager,
            target_all=not raw_targets,
            entity_ids=raw_targets,
            raw_ids=raw_targets,
        ):
            await climate_entity.async_comfort_boost(
                feeling=feeling,
                delta_f=delta_f,
                duration_minutes=duration_minutes,
                decay=decay,
            )

    async def handle_clear_boost(call: ServiceCall) -> None:
        manager = resolve_manager(hass)
        if not manager:
            return
        raw_targets = set(_extract_raw_targets(call))
        for climate_entity in _matching_space_entities(
            manager,
            target_all=not raw_targets,
            entity_ids=raw_targets,
            raw_ids=raw_targets,
        ):
            await climate_entity.async_clear_comfort_boost()

    async def handle_register_space_preset(call: ServiceCall) -> None:
        preset_name = str(call.data.get("preset_name", "")).strip()
        schedule_entity = str(call.data.get("schedule_entity", "")).strip()
        manager = resolve_manager(hass)
        if not manager or not preset_name or not schedule_entity:
            return
        for target in _extract_raw_targets(call):
            await manager.async_register_space_preset(
                target, preset_name, schedule_entity
            )

    async def handle_unregister_space_preset(call: ServiceCall) -> None:
        preset_name = str(call.data.get("preset_name", "")).strip()
        manager = resolve_manager(hass)
        if not manager or not preset_name:
            return
        for target in _extract_raw_targets(call):
            await manager.async_unregister_space_preset(target, preset_name)

    async def handle_rapid_recovery(call: ServiceCall) -> None:
        enabled = _parse_bool(call.data.get("enabled", True), default=True)
        duration_minutes = parse_rapid_recovery_duration(
            call.data.get("duration_minutes", DEFAULT_RAPID_RECOVERY_DURATION_MINUTES)
        )
        until_satisfied = _parse_bool(
            call.data.get("until_satisfied", True), default=True
        )
        manager = resolve_manager(hass)
        if not manager:
            return
        targets = await _resolve_rapid_recovery_targets(call, manager)
        for climate_entity in targets:
            await climate_entity.async_set_rapid_recovery(
                enabled=enabled,
                duration_minutes=duration_minutes,
                until_satisfied=until_satisfied,
                trigger_evaluate=False,
            )
        if targets:
            await manager.async_evaluate()

    async def handle_set_room_override(call: ServiceCall) -> None:
        manager = resolve_manager(hass)
        if not manager:
            return
        targets = await _resolve_rapid_recovery_targets(call, manager)
        has_explicit_target = any(call.data.get(k) is not None for k in _TARGET_KEYS)
        if not targets:
            if has_explicit_target:
                raise ServiceValidationError(
                    "No matching HVAC Fusion space climate entities found for target."
                )
            return
        rooms = call.data.get("rooms")
        occupancy = call.data.get("occupancy")
        weight = call.data.get("weight")
        duration_minutes = call.data.get("duration_minutes")
        expires_at = call.data.get("expires_at")
        override_id = call.data.get("override_id")
        replace = _parse_bool(call.data.get("replace", False), default=False)
        reason = call.data.get("reason")
        # Atomic two-phase prepare -> commit so a failure on one space never mutates another
        prepared = [
            (
                climate_entity,
                *climate_entity.prepare_room_override(
                    rooms=rooms,
                    occupancy=occupancy,
                    weight=weight,
                    duration_minutes=duration_minutes,
                    expires_at=expires_at,
                    override_id=override_id,
                    replace=replace,
                    reason=reason,
                ),
            )
            for climate_entity in targets
        ]
        for climate_entity, new_ov, existing_idx in prepared:
            await climate_entity.commit_room_override(
                new_ov, existing_idx, trigger_evaluate=False
            )
        await manager.async_evaluate()

    async def handle_clear_room_override(call: ServiceCall) -> None:
        manager = resolve_manager(hass)
        if not manager:
            return
        targets = await _resolve_rapid_recovery_targets(call, manager)
        override_id = call.data.get("override_id")
        clear_all = _parse_bool(call.data.get("clear_all", False), default=False)
        any_removed = 0
        for climate_entity in targets:
            any_removed += await climate_entity.async_clear_room_override(
                override_id=override_id,
                clear_all=clear_all,
                trigger_evaluate=False,
            )
        if any_removed > 0:
            await manager.async_evaluate()

    handlers = (
        ("acquire_schedule_lock", handle_acquire_lock),
        ("release_schedule_lock", handle_release_lock),
        ("comfort_boost", handle_comfort_boost),
        ("clear_comfort_boost", handle_clear_boost),
        ("register_space_preset", handle_register_space_preset),
        ("unregister_space_preset", handle_unregister_space_preset),
        ("rapid_recovery", handle_rapid_recovery),
        ("set_room_override", handle_set_room_override),
        ("clear_room_override", handle_clear_room_override),
    )
    for name, handler in handlers:
        if not hass.services.has_service(DOMAIN, name):
            hass.services.async_register(DOMAIN, name, handler)
