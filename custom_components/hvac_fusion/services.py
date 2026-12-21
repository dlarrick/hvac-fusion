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
from homeassistant.helpers.service import async_extract_entity_ids

from .const import DEFAULT_RAPID_RECOVERY_DURATION_MINUTES, DOMAIN

_LOGGER = logging.getLogger(__name__)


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

    if not hass.services.has_service(DOMAIN, "acquire_schedule_lock"):

        async def handle_acquire_lock(call: ServiceCall) -> None:
            schedule_id = call.data.get("schedule_id", "")
            duration = int(call.data.get("duration", 300))
            if manager := resolve_manager(hass):
                manager.acquire_schedule_lock(schedule_id, duration)

        hass.services.async_register(
            DOMAIN,
            "acquire_schedule_lock",
            handle_acquire_lock,
        )

    if not hass.services.has_service(DOMAIN, "release_schedule_lock"):

        async def handle_release_lock(call: ServiceCall) -> None:
            schedule_id = call.data.get("schedule_id", "")
            if manager := resolve_manager(hass):
                manager.release_schedule_lock(schedule_id)

        hass.services.async_register(
            DOMAIN,
            "release_schedule_lock",
            handle_release_lock,
        )

    if not hass.services.has_service(DOMAIN, "comfort_boost"):

        async def handle_comfort_boost(call: ServiceCall) -> None:
            feeling = str(call.data.get("feeling", "too_cold")).lower()
            delta_f = float(call.data.get("delta_f", 2.0))
            duration_minutes = int(call.data.get("duration_minutes", 120))
            decay = bool(call.data.get("decay", True))

            target_entities = call.data.get(ATTR_ENTITY_ID)
            if isinstance(target_entities, str):
                target_entities = [target_entities]
            elif target_entities is None:
                target_entities = []

            manager = resolve_manager(hass)
            if not manager:
                return

            for space_id, climate_entity in manager.space_entities.items():
                c_id = getattr(climate_entity, "entity_id", None)
                if (
                    not target_entities
                    or (c_id and c_id in target_entities)
                    or space_id in target_entities
                ):
                    await climate_entity.async_comfort_boost(
                        feeling=feeling,
                        delta_f=delta_f,
                        duration_minutes=duration_minutes,
                        decay=decay,
                    )

        hass.services.async_register(
            DOMAIN,
            "comfort_boost",
            handle_comfort_boost,
        )

    if not hass.services.has_service(DOMAIN, "clear_comfort_boost"):

        async def handle_clear_boost(call: ServiceCall) -> None:
            target_entities = call.data.get(ATTR_ENTITY_ID)
            if isinstance(target_entities, str):
                target_entities = [target_entities]
            elif target_entities is None:
                target_entities = []

            manager = resolve_manager(hass)
            if not manager:
                return

            for space_id, climate_entity in manager.space_entities.items():
                c_id = getattr(climate_entity, "entity_id", None)
                if (
                    not target_entities
                    or (c_id and c_id in target_entities)
                    or space_id in target_entities
                ):
                    await climate_entity.async_clear_comfort_boost()

        hass.services.async_register(
            DOMAIN,
            "clear_comfort_boost",
            handle_clear_boost,
        )

    if not hass.services.has_service(DOMAIN, "register_space_preset"):

        async def handle_register_space_preset(call: ServiceCall) -> None:
            preset_name = str(call.data.get("preset_name", "")).strip()
            schedule_entity = str(call.data.get("schedule_entity", "")).strip()
            target_entities = call.data.get(ATTR_ENTITY_ID)
            if isinstance(target_entities, str):
                target_entities = [target_entities]
            elif target_entities is None:
                target_entities = []

            manager = resolve_manager(hass)
            if not manager or not preset_name or not schedule_entity:
                return

            for target in target_entities:
                await manager.async_register_space_preset(
                    str(target), preset_name, schedule_entity
                )

        hass.services.async_register(
            DOMAIN,
            "register_space_preset",
            handle_register_space_preset,
        )

    if not hass.services.has_service(DOMAIN, "unregister_space_preset"):

        async def handle_unregister_space_preset(call: ServiceCall) -> None:
            preset_name = str(call.data.get("preset_name", "")).strip()
            target_entities = call.data.get(ATTR_ENTITY_ID)
            if isinstance(target_entities, str):
                target_entities = [target_entities]
            elif target_entities is None:
                target_entities = []

            manager = resolve_manager(hass)
            if not manager or not preset_name:
                return

            for target in target_entities:
                await manager.async_unregister_space_preset(str(target), preset_name)

        hass.services.async_register(
            DOMAIN,
            "unregister_space_preset",
            handle_unregister_space_preset,
        )

    if not hass.services.has_service(DOMAIN, "rapid_recovery"):

        async def handle_rapid_recovery(call: ServiceCall) -> None:
            try:
                enabled = cv.boolean(call.data.get("enabled", True))
            except vol.Invalid:
                enabled = True
            raw_dur = call.data.get(
                "duration_minutes", DEFAULT_RAPID_RECOVERY_DURATION_MINUTES
            )
            if raw_dur is None:
                duration_minutes: int | None = None
            elif isinstance(raw_dur, bool):
                _LOGGER.warning(
                    "Invalid boolean duration_minutes %r for rapid_recovery; using default %s",
                    raw_dur,
                    DEFAULT_RAPID_RECOVERY_DURATION_MINUTES,
                )
                duration_minutes = DEFAULT_RAPID_RECOVERY_DURATION_MINUTES
            else:
                try:
                    duration_minutes = int(float(raw_dur))
                except (ValueError, TypeError):
                    _LOGGER.warning(
                        "Invalid duration_minutes %r for rapid_recovery; using default %s",
                        raw_dur,
                        DEFAULT_RAPID_RECOVERY_DURATION_MINUTES,
                    )
                    duration_minutes = DEFAULT_RAPID_RECOVERY_DURATION_MINUTES
            try:
                until_satisfied = cv.boolean(call.data.get("until_satisfied", True))
            except vol.Invalid:
                until_satisfied = True

            manager = resolve_manager(hass)
            if not manager:
                return

            target_keys = (
                ATTR_ENTITY_ID,
                ATTR_AREA_ID,
                ATTR_DEVICE_ID,
                ATTR_FLOOR_ID,
                ATTR_LABEL_ID,
            )
            has_explicit_target = any(call.data.get(k) is not None for k in target_keys)

            resolved_entity_ids: set[str] = set()
            raw_entity_ids: set[str] = set()
            target_all = not has_explicit_target

            if has_explicit_target:
                raw_eid = call.data.get(ATTR_ENTITY_ID)
                if raw_eid == ENTITY_MATCH_ALL or (
                    isinstance(raw_eid, list) and ENTITY_MATCH_ALL in raw_eid
                ):
                    target_all = True
                else:
                    try:
                        resolved_entity_ids = set(await async_extract_entity_ids(call))
                    except Exception as err:  # noqa: BLE001 - safe under mocked hass
                        _LOGGER.debug(
                            "Could not extract target entity_ids for rapid_recovery: %s",
                            err,
                        )
                    if isinstance(raw_eid, str):
                        raw_entity_ids.add(raw_eid)
                    elif isinstance(raw_eid, list):
                        raw_entity_ids.update(str(x) for x in raw_eid)

            matched_any = False
            for space_id, climate_entity in manager.space_entities.items():
                c_id = getattr(climate_entity, "entity_id", None)
                if (
                    target_all
                    or (
                        c_id and (c_id in resolved_entity_ids or c_id in raw_entity_ids)
                    )
                    or space_id in raw_entity_ids
                ):
                    await climate_entity.async_set_rapid_recovery(
                        enabled=enabled,
                        duration_minutes=duration_minutes,
                        until_satisfied=until_satisfied,
                        trigger_evaluate=False,
                    )
                    matched_any = True

            if matched_any:
                await manager.async_evaluate()

        hass.services.async_register(
            DOMAIN,
            "rapid_recovery",
            handle_rapid_recovery,
        )
