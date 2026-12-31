"""Climate entity platform for HVAC Fusion living spaces."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.climate import (
    ATTR_HVAC_ACTION,
    ATTR_HVAC_MODE,
    ATTR_PRESET_MODE,
    ATTR_TARGET_TEMP_HIGH,
    ATTR_TARGET_TEMP_LOW,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    ATTR_TEMPERATURE,
    CONF_ID,
    CONF_NAME,
    CONF_UNIQUE_ID,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity
from homeassistant.util import dt as dt_util
from hvac_crossover import (
    ComfortRange,
    Diagnostics,
    HvacAction,
    ProducerType,
    RecoveryMode,
    SpaceCondition,
    SpaceDirective,
    SystemPhase,
    serialize_dataclass,
)

from .const import (
    CONF_EMITTERS,
    CONF_PRESETS,
    CONF_SPACES,
    CONF_TYPE,
    DEFAULT_COOL_TO,
    DEFAULT_HEAT_TO,
    DEFAULT_MAX_COMFORT_BOOST_F,
    DEFAULT_RAPID_RECOVERY_DURATION_MINUTES,
    DOMAIN,
    MAX_COMFORT_BOOST_LIMIT_F,
    MAX_ROOM_OVERRIDE_DURATION_MINUTES,
    MAX_ROOM_OVERRIDE_HISTORY,
    MAX_ROOM_OVERRIDES_PER_SPACE,
    PRESET_MANUAL,
    ActiveSourceType,
    ComfortBoostFeeling,
    EmitterConfigType,
    RoomOccupancyOverride,
    RoomOverrideEventKind,
    as_utc,
    parse_finite_float,
)
from .sensor_synthesis import (
    RoomSensingOverride,
    SpaceTempSynthesis,
    validate_room_override_spec,
)
from .services import parse_rapid_recovery_duration

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up climate entities from a config entry."""
    manager = hass.data[DOMAIN][entry.entry_id]
    entities = []

    spaces_conf = getattr(manager, "spaces_config", manager.conf.get(CONF_SPACES, []))
    for s_conf in spaces_conf:
        entity = HvacFusionSpaceClimate(manager, s_conf)
        manager.register_space_entity(s_conf[CONF_ID], entity)
        entities.append(entity)

    async_add_entities(entities)

    # Trigger initial evaluation once entities are added
    hass.async_create_task(manager.async_evaluate())


@dataclass
class ComfortBoostExtraStoredData(ExtraStoredData):
    """Internal comfort boost, rapid recovery & room override state persisted across restarts."""

    start_time: str | None
    end_time: str | None
    delta_f: float
    duration_minutes: int
    decay: bool
    rapid_recovery_active: bool = False
    rapid_recovery_end_time: str | None = None
    rapid_recovery_until_satisfied: bool = True
    room_overrides: tuple[dict[str, Any], ...] = ()
    room_override_history: tuple[dict[str, Any], ...] = ()

    def as_dict(self) -> dict[str, Any]:
        """Return a dict representation of the stored data."""
        out = serialize_dataclass(self)
        out["room_overrides"] = [dict(item) for item in self.room_overrides]
        out["room_override_history"] = [
            dict(item) for item in self.room_override_history
        ]
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ComfortBoostExtraStoredData:
        """Initialize from a dict."""
        raw_overrides = data.get("room_overrides")
        overrides_tuple = (
            tuple(dict(item) for item in raw_overrides if isinstance(item, dict))
            if isinstance(raw_overrides, (list, tuple))
            else ()
        )
        raw_history = data.get("room_override_history")
        history_tuple = (
            tuple(dict(item) for item in raw_history if isinstance(item, dict))[
                -MAX_ROOM_OVERRIDE_HISTORY:
            ]
            if isinstance(raw_history, (list, tuple))
            else ()
        )
        return cls(
            start_time=data.get("start_time"),
            end_time=data.get("end_time"),
            delta_f=float(data.get("delta_f", 0.0)),
            duration_minutes=int(data.get("duration_minutes", 120)),
            decay=bool(data.get("decay", True)),
            rapid_recovery_active=bool(data.get("rapid_recovery_active", False)),
            rapid_recovery_end_time=data.get("rapid_recovery_end_time"),
            rapid_recovery_until_satisfied=bool(
                data.get("rapid_recovery_until_satisfied", True)
            ),
            room_overrides=overrides_tuple,
            room_override_history=history_tuple,
        )


class HvacFusionSpaceClimate(ClimateEntity, RestoreEntity):
    """Virtual climate entity representing a managed living space."""

    _attr_should_poll = False
    _attr_native_temperature_unit = UnitOfTemperature.FAHRENHEIT
    _attr_target_temperature_step = 1.0
    _unrecorded_attributes = frozenset({"temp_sensor_contributions"})

    def __init__(self, manager: Any, space_conf: dict[str, Any]) -> None:
        self._manager = manager
        self._space_conf = space_conf
        self._space_id = space_conf[CONF_ID]

        emitters = space_conf.get(CONF_EMITTERS)
        self._supports_cooling = not emitters or any(
            e.get(CONF_TYPE) == EmitterConfigType.MINI_SPLIT.value for e in emitters
        )
        if self._supports_cooling:
            self._attr_hvac_modes = [
                HVACMode.HEAT_COOL,
                HVACMode.HEAT,
                HVACMode.COOL,
                HVACMode.OFF,
            ]
            self._attr_hvac_mode = HVACMode.HEAT_COOL
        else:
            self._attr_hvac_modes = [
                HVACMode.HEAT,
                HVACMode.OFF,
            ]
            self._attr_hvac_mode = HVACMode.HEAT
        raw_name = space_conf[CONF_NAME]
        self._attr_name = (
            raw_name if raw_name.lower().endswith("space") else f"{raw_name} Space"
        )
        self._attr_unique_id = space_conf.get(
            CONF_UNIQUE_ID, f"hvac_fusion_{self._space_id}_space"
        )

        self._attr_hvac_action = HVACAction.IDLE

        # Presets & Schedules
        self._presets: dict[str, str] = dict(space_conf.get(CONF_PRESETS, {}))
        self._attr_preset_modes = [PRESET_MANUAL] + list(self._presets.keys())
        self._attr_preset_mode = (
            next(iter(self._presets.keys())) if self._presets else PRESET_MANUAL
        )
        self._pending_restored_preset: str | None = None

        self._target_temp_low = DEFAULT_HEAT_TO
        self._target_temp_high = DEFAULT_COOL_TO
        self._target_temp = DEFAULT_HEAT_TO

        # Comfort boost state (UTC anchored)
        self._boost_start_time: datetime | None = None
        self._boost_end_time: datetime | None = None
        self._boost_delta_f: float = 0.0
        self._boost_duration_minutes: int = 120
        self._boost_decay: bool = True

        # Rapid recovery comfort lever (orthogonal to setpoint boost; UTC anchored)
        self._rapid_recovery_active: bool = False
        self._rapid_recovery_end_time: datetime | None = None
        self._rapid_recovery_until_satisfied: bool = True
        self._supplemental_active: bool = False
        self._in_recovery: bool | None = None

        # Ephemeral room sensing overrides & bounded rolling history (UTC anchored)
        self._room_overrides: list[RoomSensingOverride] = []
        self._room_override_history: list[dict[str, Any]] = []
        self._last_deadband_clip_note: str | None = None

        self._active_delivery_units: list[str] = []
        self._active_producer: str | None = None
        self._active_producers: list[str] = []
        self._active_source_type: ActiveSourceType | None = None
        self._plan_explanation: str | None = None

    async def async_added_to_hass(self) -> None:
        """Restore previous state on startup."""
        await super().async_added_to_hass()

        last_state = await self.async_get_last_state()
        if last_state is not None:
            last_preset = last_state.attributes.get(ATTR_PRESET_MODE)
            if last_preset and last_preset in self._attr_preset_modes:
                self._attr_preset_mode = last_preset
            elif last_preset and last_preset != PRESET_MANUAL:
                # Preserve externally-registered preset name (e.g. "Butler") until
                # the companion integration registers it after startup.
                self._pending_restored_preset = last_preset

            if last_state.state in self._attr_hvac_modes:
                self._attr_hvac_mode = HVACMode(last_state.state)

            for attr_key, target_attr in (
                (ATTR_TARGET_TEMP_LOW, "_target_temp_low"),
                (ATTR_TARGET_TEMP_HIGH, "_target_temp_high"),
                (ATTR_TEMPERATURE, "_target_temp"),
            ):
                parsed = parse_finite_float(last_state.attributes.get(attr_key))
                if parsed is not None:
                    setattr(self, target_attr, parsed)

            # Restore comfort boost from extra_restore_state_data (or fallback to last_state)
            last_start = None
            last_end = None
            delta_f = 0.0
            duration_minutes = 120
            decay = True

            extra_data = await self.async_get_last_extra_data()
            if extra_data and hasattr(extra_data, "as_dict"):
                data_dict = extra_data.as_dict()
                last_start = data_dict.get("start_time")
                last_end = data_dict.get("end_time")
                delta_f = float(data_dict.get("delta_f", 0.0))
                duration_minutes = int(data_dict.get("duration_minutes", 120))
                decay = bool(data_dict.get("decay", True))
                if data_dict.get("rapid_recovery_active"):
                    rr_end_raw = data_dict.get("rapid_recovery_end_time")
                    rr_until = bool(
                        data_dict.get("rapid_recovery_until_satisfied", True)
                    )
                    now = as_utc(dt_util.utcnow())
                    if rr_end_raw:
                        try:
                            rr_end_dt = dt_util.parse_datetime(rr_end_raw)
                            if rr_end_dt is not None:
                                rr_end_utc = as_utc(rr_end_dt)
                                if now < rr_end_utc:
                                    self._rapid_recovery_active = True
                                    self._rapid_recovery_end_time = rr_end_utc
                                    self._rapid_recovery_until_satisfied = rr_until
                        except (ValueError, TypeError) as err:
                            _LOGGER.warning(
                                "Could not restore rapid recovery for %s: %s",
                                self._attr_name,
                                err,
                            )
                    else:
                        self._rapid_recovery_active = True
                        if rr_until:
                            self._rapid_recovery_end_time = None
                        else:
                            # Enforce finite safety timeout if restored without until_satisfied
                            self._rapid_recovery_end_time = now + timedelta(
                                minutes=DEFAULT_RAPID_RECOVERY_DURATION_MINUTES
                            )
                        self._rapid_recovery_until_satisfied = rr_until
                raw_history = data_dict.get("room_override_history")
                if isinstance(raw_history, (list, tuple)):
                    self._room_override_history = [
                        dict(item) for item in raw_history if isinstance(item, dict)
                    ][-MAX_ROOM_OVERRIDE_HISTORY:]
                raw_overrides = data_dict.get("room_overrides")
                if isinstance(raw_overrides, (list, tuple)):
                    now_restore = as_utc(dt_util.utcnow())
                    restored_ovs: list[RoomSensingOverride] = []
                    for item in raw_overrides:
                        ov = RoomSensingOverride.from_dict(item)
                        if ov is None:
                            continue
                        if ov.is_active_at(now_restore):
                            restored_ovs.append(ov)
                        else:
                            self._append_room_override_history(
                                RoomOverrideEventKind.EXPIRED,
                                now_utc=now_restore,
                                override_id=ov.override_id,
                                rooms=list(ov.rooms),
                                expires_at=as_utc(ov.expires_at_utc).isoformat(),
                                reason=ov.reason,
                            )
                    self._room_overrides = restored_ovs[:MAX_ROOM_OVERRIDES_PER_SPACE]
            elif last_state and "boost_end_time" in last_state.attributes:
                last_start = last_state.attributes.get("boost_start_time")
                last_end = last_state.attributes.get("boost_end_time")
                delta_f = float(last_state.attributes.get("boost_delta_f", 0.0))
                duration_minutes = int(
                    last_state.attributes.get("boost_duration_minutes", 120)
                )
                decay = bool(last_state.attributes.get("boost_decay", True))

            if last_end and last_start:
                try:
                    start_dt = dt_util.parse_datetime(last_start)
                    end_dt = dt_util.parse_datetime(last_end)
                    now = as_utc(dt_util.utcnow())
                    if start_dt is not None and end_dt is not None:
                        start_utc = as_utc(start_dt)
                        end_utc = as_utc(end_dt)
                        if start_utc <= now < end_utc:
                            self._boost_start_time = start_utc
                            self._boost_end_time = end_utc
                            self._boost_delta_f = delta_f
                            self._boost_duration_minutes = duration_minutes
                            self._boost_decay = decay
                except Exception as err:
                    _LOGGER.warning(
                        "Could not restore comfort boost for %s: %s",
                        self._attr_name,
                        err,
                    )

        if self._attr_preset_mode != PRESET_MANUAL:
            await self.async_update_from_schedule()

    @property
    def preset_mode(self) -> str | None:
        return self._attr_preset_mode

    @property
    def active_schedule_entity(self) -> str | None:
        """Returns the active schedule entity ID if currently obeying a schedule preset."""
        if self._attr_preset_mode == PRESET_MANUAL:
            return None
        return self._presets.get(self._attr_preset_mode)

    @property
    def supported_features(self) -> ClimateEntityFeature:
        features = ClimateEntityFeature.PRESET_MODE
        if self._attr_hvac_mode in (HVACMode.HEAT_COOL, HVACMode.OFF):
            features |= ClimateEntityFeature.TARGET_TEMPERATURE_RANGE
        elif self._attr_hvac_mode in (HVACMode.HEAT, HVACMode.COOL):
            features |= ClimateEntityFeature.TARGET_TEMPERATURE
        return features

    @property
    def _max_comfort_boost_f(self) -> float:
        """Return configured ±°F comfort boost cap clamped to [0.0, MAX_COMFORT_BOOST_LIMIT_F]."""
        raw_cap = getattr(
            self._manager, "max_comfort_boost_f", DEFAULT_MAX_COMFORT_BOOST_F
        )
        if (
            isinstance(raw_cap, (int, float))
            and not isinstance(raw_cap, bool)
            and math.isfinite(float(raw_cap))
        ):
            return max(0.0, min(MAX_COMFORT_BOOST_LIMIT_F, float(raw_cap)))
        return DEFAULT_MAX_COMFORT_BOOST_F

    @property
    def boost_active(self) -> bool:
        """Returns True if a comfort boost is currently active."""
        if (
            not self._boost_start_time
            or not self._boost_end_time
            or self._max_comfort_boost_f < 0.1
        ):
            return False
        now = dt_util.utcnow()
        return self._boost_start_time <= now < self._boost_end_time

    def _clear_rapid_recovery_state(self) -> bool:
        """Reset rapid recovery flags; return True if any state was cleared."""
        was_set = (
            self._rapid_recovery_active or self._rapid_recovery_end_time is not None
        )
        self._rapid_recovery_active = False
        self._rapid_recovery_end_time = None
        return was_set

    @property
    def boost_feeling(self) -> str | None:
        """Returns 'too_cold' (warmer), 'too_hot' (cooler), or None if inactive."""
        if not self.boost_active:
            return None
        return (
            ComfortBoostFeeling.TOO_COLD.value
            if self._boost_delta_f > 0
            else ComfortBoostFeeling.TOO_HOT.value
        )

    @property
    def boost_remaining_minutes(self) -> int:
        """Returns remaining active minutes for the current boost."""
        if not self.boost_active or not self._boost_end_time:
            return 0
        now = dt_util.utcnow()
        return max(0, math.ceil((self._boost_end_time - now).total_seconds() / 60))

    @property
    def boost_current_offset(self) -> float:
        """Returns current temperature shift in °F taking linear decay and cap into account."""
        if (
            not self.boost_active
            or not self._boost_start_time
            or not self._boost_end_time
        ):
            return 0.0
        max_boost = self._max_comfort_boost_f
        effective_delta = max(-max_boost, min(max_boost, self._boost_delta_f))
        if not self._boost_decay:
            return round(effective_delta, 1)

        now = dt_util.utcnow()
        total_sec = (self._boost_end_time - self._boost_start_time).total_seconds()
        rem_sec = max(0.0, (self._boost_end_time - now).total_seconds())
        fraction = rem_sec / total_sec if total_sec > 0 else 0.0
        return round(effective_delta * fraction, 1)

    @property
    def current_boost(self) -> float:
        """Current comfort boost offset in °F (alias for boost_current_offset)."""
        return self.boost_current_offset

    def _append_room_override_history(
        self,
        event: RoomOverrideEventKind,
        *,
        now_utc: datetime | None = None,
        **details: Any,
    ) -> None:
        """Append a compact event to the bounded rolling room-override history buffer."""
        ts = as_utc(now_utc) if now_utc is not None else as_utc(dt_util.utcnow())
        rec: dict[str, Any] = {"timestamp": ts.isoformat(), "event": event.value}
        for key, val in details.items():
            if val is not None:
                rec[key] = val
        self._room_override_history.append(rec)
        if len(self._room_override_history) > MAX_ROOM_OVERRIDE_HISTORY:
            self._room_override_history = self._room_override_history[
                -MAX_ROOM_OVERRIDE_HISTORY:
            ]

    def record_deadband_clip_note(
        self, note: str | None, *, now_utc: datetime | None = None
    ) -> None:
        """Record a tight-deadband clipping notice when it activates or changes."""
        clean = note.strip() if isinstance(note, str) and note.strip() else None
        if clean is None:
            self._last_deadband_clip_note = None
            return
        if clean == self._last_deadband_clip_note:
            return
        self._last_deadband_clip_note = clean
        self._append_room_override_history(
            RoomOverrideEventKind.DEADBAND_CLIPPED,
            now_utc=now_utc,
            note=clean,
        )

    def get_room_override_history(self) -> list[dict[str, Any]]:
        """Return recent room-override lifecycle and drift-clamp events (oldest-first)."""
        return [dict(item) for item in self._room_override_history]

    def _prune_expired_room_overrides(
        self, now_utc: datetime | None = None
    ) -> tuple[RoomSensingOverride, ...]:
        """Drop expired room overrides, recording EXPIRED events and invalidating cached synthesis."""
        now_ref = as_utc(now_utc) if now_utc is not None else as_utc(dt_util.utcnow())
        if self._room_overrides:
            kept: list[RoomSensingOverride] = []
            expired: list[RoomSensingOverride] = []
            for ov in self._room_overrides:
                if ov.is_active_at(now_ref):
                    kept.append(ov)
                else:
                    expired.append(ov)
            if expired:
                self._room_overrides = kept
                for ov in expired:
                    self._append_room_override_history(
                        RoomOverrideEventKind.EXPIRED,
                        now_utc=now_ref,
                        override_id=ov.override_id,
                        rooms=list(ov.rooms),
                        expires_at=as_utc(ov.expires_at_utc).isoformat(),
                        reason=ov.reason,
                    )
                if self._manager is not None and hasattr(
                    self._manager, "_space_temp_syntheses"
                ):
                    self._manager._space_temp_syntheses.pop(self._space_id, None)
        return tuple(self._room_overrides)

    def get_active_room_overrides(
        self, now_utc: datetime | None = None
    ) -> tuple[RoomSensingOverride, ...]:
        """Return currently active (unexpired) room sensing overrides."""
        return self._prune_expired_room_overrides(now_utc=now_utc)

    @property
    def active_room_overrides(self) -> tuple[RoomSensingOverride, ...]:
        """Return currently active (unexpired) room sensing overrides."""
        return self._prune_expired_room_overrides()

    @property
    def rapid_recovery_active(self) -> bool:
        """Returns True if rapid multi-source recovery is currently active and unexpired."""
        if not self._rapid_recovery_active:
            return False
        if (
            self._rapid_recovery_end_time is not None
            and dt_util.utcnow() >= self._rapid_recovery_end_time
        ):
            return False
        return True

    @property
    def rapid_recovery_remaining_minutes(self) -> int | None:
        """Returns remaining minutes until rapid recovery timeout, or None if untimed."""
        if not self.rapid_recovery_active:
            return 0
        if self._rapid_recovery_end_time is None:
            return None
        now = dt_util.utcnow()
        return max(
            0, math.ceil((self._rapid_recovery_end_time - now).total_seconds() / 60)
        )

    def get_recovery_mode(self, current_temp: float | None = None) -> RecoveryMode:
        """
        Resolves the space's active RecoveryMode for evaluation.
        Automatically clears expired rapid recovery, clears whenever heating is
        disabled (`heat_to is None`, e.g. OFF/COOL), and clears one-shot rapid
        recovery once `current_temp >= heat_to` when `until_satisfied` is enabled.
        """
        if not self.rapid_recovery_active:
            if self._rapid_recovery_active:
                self._rapid_recovery_active = False
                self._rapid_recovery_end_time = None
            return RecoveryMode.AUTO
        heat_to, _ = self.get_comfort_bounds()
        if heat_to is None:
            self._rapid_recovery_active = False
            self._rapid_recovery_end_time = None
            return RecoveryMode.AUTO
        if (
            self._rapid_recovery_until_satisfied
            and current_temp is not None
            and current_temp >= heat_to
        ):
            self._rapid_recovery_active = False
            self._rapid_recovery_end_time = None
            return RecoveryMode.AUTO
        return RecoveryMode.RAPID_ALL_SOURCES

    @property
    def native_target_temperature_low(self) -> float | None:
        if self._attr_hvac_mode in (HVACMode.HEAT_COOL, HVACMode.OFF):
            if self._target_temp_low is None:
                return None
            return round(self._target_temp_low + self.boost_current_offset, 1)
        return None

    @property
    def native_target_temperature_high(self) -> float | None:
        if self._attr_hvac_mode in (HVACMode.HEAT_COOL, HVACMode.OFF):
            if self._target_temp_high is None:
                return None
            return round(self._target_temp_high + self.boost_current_offset, 1)
        return None

    @property
    def native_target_temperature(self) -> float | None:
        offset = self.boost_current_offset
        if self._attr_hvac_mode == HVACMode.HEAT:
            return (
                round(self._target_temp_low + offset, 1)
                if self._target_temp_low is not None
                else None
            )
        if self._attr_hvac_mode == HVACMode.COOL:
            return (
                round(self._target_temp_high + offset, 1)
                if self._target_temp_high is not None
                else None
            )
        return None

    @property
    def native_current_temperature(self) -> float | None:
        self._prune_expired_room_overrides()
        raw_synthesis = (
            self._manager.get_space_temp_synthesis(self._space_conf)
            if self._manager and hasattr(self._manager, "get_space_temp_synthesis")
            else None
        )
        if isinstance(raw_synthesis, SpaceTempSynthesis):
            return raw_synthesis.comfort_temp
        return self._manager.get_space_current_temp(self._space_conf)

    @property
    def hvac_action(self) -> HVACAction | None:
        """Pass through active calling state from underlying physical climate entities."""
        if self._attr_hvac_mode == HVACMode.OFF and not self._active_delivery_units:
            return HVACAction.OFF

        if not self._active_delivery_units:
            # No delivery units are currently dispatched (e.g., window open, cold
            # lockout, vetoed shared zone, or OFF directive); do not fabricate
            # heating/cooling via the sensor-buffer fallback.
            return self._attr_hvac_action

        actions = []
        standby_set = getattr(self._manager, "_overshoot_standby", set())
        all_active_in_standby = True
        for e_id in self._active_delivery_units:
            if e_id not in standby_set:
                all_active_in_standby = False
            entity_id = self._manager.emitter_entity_map.get(e_id)
            if not entity_id:
                continue
            state = self._manager.hass.states.get(entity_id)
            if state:
                sub_action = state.attributes.get(ATTR_HVAC_ACTION)
                if sub_action:
                    actions.append(str(sub_action).lower())

        if HVACAction.HEATING in actions or HVACAction.PREHEATING in actions:
            return HVACAction.HEATING
        if HVACAction.COOLING in actions:
            return HVACAction.COOLING
        if any(a in (HVACAction.IDLE, HVACAction.FAN) for a in actions):
            return HVACAction.IDLE
        if actions and all(a == HVACAction.OFF for a in actions):
            return HVACAction.IDLE
        if all_active_in_standby:
            return HVACAction.IDLE

        # Fallback when physical entities cannot report hvac_action (e.g. hass-kumo):
        # Inverter units maintain plateau within buffer inside comfort boundary.
        curr = self.native_current_temperature
        if curr is not None:
            heat_to, cool_to = self.get_comfort_bounds()
            buffer = 0.5
            if (
                self._manager
                and hasattr(self._manager, "coordinator")
                and self._manager.coordinator
            ):
                config = getattr(self._manager.coordinator, "config", None)
                buffer = getattr(config, "deadband_maintenance_buffer_f", 0.5)

            if self._attr_hvac_mode == HVACMode.HEAT:
                if heat_to is not None and curr < heat_to + buffer:
                    return HVACAction.HEATING
                return HVACAction.IDLE
            if self._attr_hvac_mode in (HVACMode.COOL, HVACMode.DRY):
                if cool_to is not None and curr > cool_to - buffer:
                    return HVACAction.COOLING
                return HVACAction.IDLE
            if self._attr_hvac_mode == HVACMode.HEAT_COOL:
                if heat_to is not None and curr < heat_to + buffer:
                    return HVACAction.HEATING
                if cool_to is not None and curr > cool_to - buffer:
                    return HVACAction.COOLING
                return HVACAction.IDLE

        return self._attr_hvac_action

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        # Determine any emitters in cycling mode or overshoot standby for this space
        cycling_emitters = [
            e_id
            for e_id in self._active_delivery_units
            if e_id in getattr(self._manager, "_cycling_state", {})
        ]
        overshoot_standby_emitters = [
            e_id
            for e_id in self._active_delivery_units
            if e_id in getattr(self._manager, "_overshoot_standby", set())
        ]
        now_attr_utc = as_utc(dt_util.utcnow())
        active_overrides = self._prune_expired_room_overrides(now_utc=now_attr_utc)
        raw_synthesis = (
            self._manager.get_space_temp_synthesis(self._space_conf)
            if self._manager and hasattr(self._manager, "get_space_temp_synthesis")
            else None
        )
        synthesis = (
            raw_synthesis if isinstance(raw_synthesis, SpaceTempSynthesis) else None
        )
        in_recovery = False
        if self._in_recovery is not None:
            in_recovery = self._in_recovery
        elif (
            self._manager
            and hasattr(self._manager, "coordinator")
            and self._manager.coordinator
        ):
            curr_temp = (
                synthesis.comfort_temp
                if synthesis is not None
                else self._manager.get_space_current_temp(self._space_conf)
            )
            heat_to, cool_to = self.get_comfort_bounds()
            if isinstance(curr_temp, (int, float)) and isinstance(
                heat_to, (int, float)
            ):
                cond = SpaceCondition(
                    current_temp=float(curr_temp),
                    comfort=ComfortRange(heat_to=float(heat_to), cool_to=cool_to),
                    temp_confidence_range=(
                        synthesis.temp_confidence_range
                        if synthesis is not None and synthesis.is_degraded
                        else None
                    ),
                )
                deficit = cond.verified_heat_deficit()
                config = getattr(self._manager.coordinator, "config", None)
                thresh = getattr(config, "recovery_delta_threshold_f", 3.0)
                if isinstance(thresh, (int, float)):
                    in_recovery = deficit >= thresh

        window_open = (
            self._manager.get_space_window_open(self._space_conf)
            if self._manager
            else False
        )
        if window_open:
            phase = SystemPhase.PASSIVE_VENTILATION.value
        elif in_recovery or self.rapid_recovery_active:
            phase = SystemPhase.SETBACK_RECOVERY.value
        else:
            phase = SystemPhase.PLATEAU_MAINTENANCE.value

        is_editing = False
        if self.active_schedule_entity:
            is_editing = self._manager.is_schedule_locked(self.active_schedule_entity)

        space_xover = None
        space_hp_load_fraction = None
        last_plan = getattr(self._manager, "last_plan", None)
        if last_plan and getattr(last_plan, "diagnostics", None):
            xovers = getattr(last_plan.diagnostics, "space_crossover_temps", None)
            if isinstance(xovers, dict):
                space_xover = xovers.get(self._space_id)
            lfs = getattr(last_plan.diagnostics, "space_hp_load_fractions", None)
            if isinstance(lfs, dict):
                space_hp_load_fraction = lfs.get(self._space_id)

        return {
            "space_id": self._space_id,
            "preset_mode": self._attr_preset_mode,
            "active_schedule": self.active_schedule_entity,
            "schedule_editing": is_editing,
            "presets": self._presets,
            "active_delivery_units": self._active_delivery_units,
            "cycling_emitters": cycling_emitters,
            "overshoot_standby_emitters": overshoot_standby_emitters,
            "active_producer": self._active_producer,
            "active_producers": self._active_producers,
            "active_source_type": (
                self._active_source_type.value
                if self._active_source_type is not None
                else None
            ),
            "economic_crossover_temp": space_xover,
            "hp_load_fraction": space_hp_load_fraction,
            "physical_temperature": (
                synthesis.physical_temp if synthesis is not None else None
            ),
            "temp_uncertainty_f": (
                synthesis.temp_uncertainty_f if synthesis is not None else None
            ),
            "temp_confidence_range": (
                list(synthesis.temp_confidence_range)
                if synthesis is not None and synthesis.temp_confidence_range is not None
                else None
            ),
            "temp_sensor_degraded": (
                synthesis.is_degraded if synthesis is not None else False
            ),
            "temp_sensor_contributions": (
                synthesis.to_ui_contributions() if synthesis is not None else []
            ),
            "room_overrides": [
                ov.to_dict(now_utc=now_attr_utc) for ov in active_overrides
            ],
            "window_open": window_open,
            "phase": phase,
            "in_recovery": in_recovery,
            "rapid_recovery": self.rapid_recovery_active,
            "rapid_recovery_until_satisfied": self._rapid_recovery_until_satisfied,
            "rapid_recovery_remaining_minutes": self.rapid_recovery_remaining_minutes,
            "supplemental_active": self._supplemental_active,
            "explanation": self._plan_explanation,
            "current_boost": self.current_boost,
        }

    @property
    def extra_restore_state_data(self) -> ComfortBoostExtraStoredData | None:
        """Return entity specific state data to be restored without polluting public attributes."""
        has_boost = (
            self.boost_active
            and self._boost_start_time is not None
            and self._boost_end_time is not None
        )
        has_rapid = self.rapid_recovery_active
        active_overrides = self._prune_expired_room_overrides()
        if (
            not has_boost
            and not has_rapid
            and not active_overrides
            and not self._room_override_history
        ):
            return None
        return ComfortBoostExtraStoredData(
            start_time=self._boost_start_time.isoformat() if has_boost else None,
            end_time=self._boost_end_time.isoformat() if has_boost else None,
            delta_f=self._boost_delta_f if has_boost else 0.0,
            duration_minutes=self._boost_duration_minutes if has_boost else 120,
            decay=self._boost_decay if has_boost else True,
            rapid_recovery_active=has_rapid,
            rapid_recovery_end_time=(
                self._rapid_recovery_end_time.isoformat()
                if has_rapid and self._rapid_recovery_end_time
                else None
            ),
            rapid_recovery_until_satisfied=self._rapid_recovery_until_satisfied,
            room_overrides=tuple(ov.to_dict() for ov in active_overrides),
            room_override_history=tuple(
                dict(item)
                for item in self._room_override_history[-MAX_ROOM_OVERRIDE_HISTORY:]
            ),
        )

    def get_comfort_bounds(self) -> tuple[float | None, float | None]:
        """Returns (heat_to, cool_to) according to current mode, setpoints, and comfort boost."""
        if self._attr_hvac_mode == HVACMode.OFF:
            return None, None
        offset = self.boost_current_offset
        low = (
            round(self._target_temp_low + offset, 1)
            if self._target_temp_low is not None
            else None
        )
        high = (
            round(self._target_temp_high + offset, 1)
            if self._target_temp_high is not None
            else None
        )
        if self._attr_hvac_mode == HVACMode.HEAT:
            return low, None
        if self._attr_hvac_mode == HVACMode.COOL:
            return None, high
        return low, high

    async def async_update_from_schedule(self) -> None:
        """Reads mode and setpoints from active schedule entity data."""
        if self._attr_preset_mode == PRESET_MANUAL:
            return

        sched_id = self.active_schedule_entity
        if not sched_id:
            return

        state = self._manager.hass.states.get(sched_id)
        if state is None or state.state in (STATE_UNKNOWN, STATE_UNAVAILABLE):
            # Schedule entity not loaded/ready yet (e.g. startup race); preserve restored state.
            return
        if state.state == STATE_OFF:
            # Schedule has an unconfigured gap -> space is turned OFF
            self._attr_hvac_mode = HVACMode.OFF
            self._clear_rapid_recovery_state()
            self.async_write_ha_state()
            return

        if state.state == STATE_ON:
            data_dict = state.attributes.get("data")
            if not isinstance(data_dict, dict):
                data_dict = state.attributes

            mode_str = str(
                data_dict.get("hvac_mode")
                or data_dict.get("mode", HVACMode.HEAT_COOL.value)
            ).lower()
            if mode_str == HVACMode.HEAT.value:
                self._attr_hvac_mode = HVACMode.HEAT
            elif mode_str == HVACMode.COOL.value:
                self._attr_hvac_mode = (
                    HVACMode.COOL if self._supports_cooling else HVACMode.OFF
                )
            elif mode_str == HVACMode.OFF.value:
                self._attr_hvac_mode = HVACMode.OFF
            else:
                self._attr_hvac_mode = (
                    HVACMode.HEAT_COOL if self._supports_cooling else HVACMode.HEAT
                )

            if self._attr_hvac_mode in (HVACMode.OFF, HVACMode.COOL):
                self._clear_rapid_recovery_state()

            heat_to = (
                data_dict.get("heat_to")
                or data_dict.get("target_temp_low")
                or data_dict.get("temperature")
            )
            if heat_to is not None:
                try:
                    self._target_temp_low = float(heat_to)
                    self._target_temp = float(heat_to)
                except (ValueError, TypeError):
                    pass

            cool_to = data_dict.get("cool_to") or data_dict.get("target_temp_high")
            if cool_to is not None:
                try:
                    self._target_temp_high = float(cool_to)
                except (ValueError, TypeError):
                    pass

            self.async_write_ha_state()

    def update_from_directive(
        self, directive: SpaceDirective | None, diagnostics: Diagnostics | None
    ) -> None:
        """Updates internal status from the coordinator evaluation."""
        if not directive:
            self._attr_hvac_action = HVACAction.OFF
            self._active_delivery_units = []
            self._active_producer = None
            self._active_producers = []
            self._active_source_type = None
            self._supplemental_active = False
            return

        if directive.action == HvacAction.HEATING:
            self._attr_hvac_action = HVACAction.HEATING
        elif directive.action == HvacAction.COOLING:
            self._attr_hvac_action = HVACAction.COOLING
        elif directive.action in (HvacAction.OFF, HvacAction.PASSIVE_VENTILATION):
            self._attr_hvac_action = HVACAction.OFF
        else:
            self._attr_hvac_action = HVACAction.IDLE

        self._active_delivery_units = list(directive.active_delivery_unit_ids or [])
        active_producers: list[str] = []
        topology = getattr(self._manager, "topology", None)
        if topology and self._active_delivery_units:
            space = next(
                (s for s in getattr(topology, "spaces", []) if s.id == self._space_id),
                None,
            )
            if space is not None:
                active_unit_set = set(self._active_delivery_units)
                for emitter in space.emitters:
                    if emitter.id in active_unit_set:
                        p_id = getattr(emitter, "producer_id", None)
                        if p_id and p_id not in active_producers:
                            active_producers.append(p_id)
        if not active_producers and directive.active_producer_id:
            active_producers.append(directive.active_producer_id)
        self._active_producers = active_producers
        self._active_producer = (
            ", ".join(active_producers) if active_producers else None
        )
        has_hp = False
        has_fossil = False
        if topology and active_producers:
            producers_by_id = {p.id: p for p in getattr(topology, "producers", [])}
            for p_id in active_producers:
                producer = producers_by_id.get(p_id)
                p_type = (
                    getattr(producer, "producer_type", None)
                    if producer is not None
                    else None
                )
                if p_type == ProducerType.INVERTER_HEAT_PUMP:
                    has_hp = True
                elif p_type in (
                    ProducerType.MODULATING_BOILER,
                    ProducerType.ATMOSPHERIC_BOILER,
                    ProducerType.STEAM_BOILER,
                    ProducerType.FURNACE,
                ):
                    has_fossil = True
        if has_hp and has_fossil:
            self._active_source_type = ActiveSourceType.HYBRID
        elif has_hp:
            self._active_source_type = ActiveSourceType.HEAT_PUMP
        elif has_fossil:
            self._active_source_type = ActiveSourceType.FOSSIL
        else:
            self._active_source_type = None
        self._supplemental_active = bool(
            getattr(directive, "supplemental_active", False)
        )
        self._in_recovery = bool(getattr(directive, "in_recovery", False))
        self._plan_explanation = directive.explanation or None

    async def async_register_preset(
        self, preset_name: str, schedule_entity: str
    ) -> None:
        """Dynamically register or update a schedule-backed preset on this space."""
        self._presets[preset_name] = schedule_entity
        if preset_name not in self._attr_preset_modes:
            self._attr_preset_modes = [PRESET_MANUAL] + list(self._presets.keys())

        if self._pending_restored_preset == preset_name:
            self._attr_preset_mode = preset_name
            self._pending_restored_preset = None
            await self.async_update_from_schedule()
            if getattr(self, "hass", None) is not None:
                self.async_write_ha_state()
            await self._manager.async_evaluate()
            return

        if getattr(self, "hass", None) is not None:
            self.async_write_ha_state()

    async def async_unregister_preset(self, preset_name: str) -> str | None:
        """Dynamically remove a schedule-backed preset from this space."""
        removed_schedule = self._presets.pop(preset_name, None)
        if removed_schedule is None and preset_name not in self._attr_preset_modes:
            return None

        self._attr_preset_modes = [PRESET_MANUAL] + list(self._presets.keys())
        switched = False
        if self._attr_preset_mode == preset_name:
            self._attr_preset_mode = (
                next(iter(self._presets.keys())) if self._presets else PRESET_MANUAL
            )
            switched = True
            await self.async_update_from_schedule()

        if getattr(self, "hass", None) is not None:
            self.async_write_ha_state()
        if switched:
            await self._manager.async_evaluate()
        return removed_schedule

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        """Handle preset selection."""
        if preset_mode not in self._attr_preset_modes:
            _LOGGER.warning(
                "Preset %s is not supported for %s", preset_mode, self._attr_name
            )
            return
        self._attr_preset_mode = preset_mode
        await self.async_update_from_schedule()
        self.async_write_ha_state()
        await self._manager.async_evaluate()

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Handle manual setpoint adjustments (switches to manual preset)."""
        self._attr_preset_mode = PRESET_MANUAL
        # Manual setpoint edits already reflect the displayed (boosted) target; clear active boost
        # so the boost offset does not double-stack on top of the new manual setpoint.
        self._boost_start_time = None
        self._boost_end_time = None
        self._boost_delta_f = 0.0

        if ATTR_TARGET_TEMP_LOW in kwargs:
            self._target_temp_low = float(kwargs[ATTR_TARGET_TEMP_LOW])
        if ATTR_TARGET_TEMP_HIGH in kwargs:
            self._target_temp_high = float(kwargs[ATTR_TARGET_TEMP_HIGH])
        if ATTR_TEMPERATURE in kwargs:
            val = float(kwargs[ATTR_TEMPERATURE])
            self._target_temp = val
            if self._attr_hvac_mode == HVACMode.HEAT:
                self._target_temp_low = val
            elif self._attr_hvac_mode == HVACMode.COOL:
                self._target_temp_high = val
            else:
                if abs(val - self._target_temp_low) <= abs(
                    val - self._target_temp_high
                ):
                    self._target_temp_low = val
                else:
                    self._target_temp_high = val

        if ATTR_HVAC_MODE in kwargs:
            self._attr_hvac_mode = kwargs[ATTR_HVAC_MODE]
            if self._attr_hvac_mode in (HVACMode.OFF, HVACMode.COOL):
                self._clear_rapid_recovery_state()

        self.async_write_ha_state()
        await self._manager.async_evaluate()

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Handle manual HVAC mode change (switches to manual preset)."""
        self._attr_preset_mode = PRESET_MANUAL
        self._attr_hvac_mode = hvac_mode
        if hvac_mode in (HVACMode.OFF, HVACMode.COOL):
            self._clear_rapid_recovery_state()
        if hvac_mode == HVACMode.OFF:
            self._boost_start_time = None
            self._boost_end_time = None
            self._boost_delta_f = 0.0
        self.async_write_ha_state()
        await self._manager.async_evaluate()

    async def async_comfort_boost(
        self,
        feeling: str,
        delta_f: float = 2.0,
        duration_minutes: int = 120,
        decay: bool = True,
    ) -> None:
        """Apply temporary comfort boost with stacking up to ±max_comfort_boost_f."""
        sign = (
            1.0 if str(feeling).lower() == ComfortBoostFeeling.TOO_COLD.value else -1.0
        )
        requested_delta = abs(float(delta_f)) * sign

        # Option B: Add onto currently remaining offset (stacking)
        current = self.boost_current_offset if self.boost_active else 0.0
        new_total_delta = current + requested_delta

        # Cap at ±configured max_comfort_boost_f (default ±5.0°F)
        max_boost = self._max_comfort_boost_f
        clamped_delta = max(-max_boost, min(max_boost, round(new_total_delta, 1)))

        if abs(clamped_delta) < 0.1:
            await self.async_clear_comfort_boost()
            return

        now = dt_util.utcnow()
        self._boost_start_time = now
        self._boost_end_time = now + timedelta(minutes=duration_minutes)
        self._boost_delta_f = clamped_delta
        self._boost_duration_minutes = duration_minutes
        self._boost_decay = decay

        self.async_write_ha_state()
        await self._manager.async_evaluate()

    async def async_clear_comfort_boost(self) -> None:
        """Clear any active comfort boost and restore baseline targets."""
        if not self.boost_active and self._boost_end_time is None:
            return
        self._boost_start_time = None
        self._boost_end_time = None
        self._boost_delta_f = 0.0
        self.async_write_ha_state()
        await self._manager.async_evaluate()

    async def async_set_rapid_recovery(
        self,
        enabled: bool = True,
        duration_minutes: int | None = DEFAULT_RAPID_RECOVERY_DURATION_MINUTES,
        until_satisfied: bool = True,
        trigger_evaluate: bool = True,
    ) -> None:
        """
        Enable or disable rapid all-sources heating recovery for this space.
        Orthogonal to setpoint shifts (`comfort_boost`): leaves target temperature
        unchanged while requesting all viable heating producers until satisfied or timeout.
        """
        if not enabled:
            if not self._clear_rapid_recovery_state():
                return
            self.async_write_ha_state()
            if trigger_evaluate:
                await self._manager.async_evaluate()
            return

        # Do not activate heating rapid recovery when space is OFF or COOL
        heat_to, _ = self.get_comfort_bounds()
        if heat_to is None:
            was_set = self._clear_rapid_recovery_state()
            _LOGGER.debug(
                "Ignoring rapid_recovery enable on %s while hvac_mode=%s",
                self._attr_name,
                self._attr_hvac_mode,
            )
            if was_set:
                self.async_write_ha_state()
            return

        now = dt_util.utcnow()
        until_sat = bool(until_satisfied)
        parsed_dur = parse_rapid_recovery_duration(duration_minutes)
        if parsed_dur is not None and parsed_dur < 0:
            parsed_dur = DEFAULT_RAPID_RECOVERY_DURATION_MINUTES

        # Prevent unbounded permanent rapid recovery when until_satisfied is False
        if not until_sat and (parsed_dur is None or parsed_dur == 0):
            parsed_dur = DEFAULT_RAPID_RECOVERY_DURATION_MINUTES

        self._rapid_recovery_active = True
        self._rapid_recovery_until_satisfied = until_sat
        if parsed_dur is not None and parsed_dur > 0:
            self._rapid_recovery_end_time = now + timedelta(minutes=parsed_dur)
        else:
            self._rapid_recovery_end_time = None

        self.async_write_ha_state()
        if trigger_evaluate:
            await self._manager.async_evaluate()

    def prepare_room_override(
        self,
        rooms: str | list[str] | tuple[str, ...],
        *,
        occupancy: RoomOccupancyOverride | str | None = None,
        weight: float | None = None,
        duration_minutes: int | float | None = None,
        expires_at: str | datetime | None = None,
        override_id: str | None = None,
        replace: bool = False,
        reason: str | None = None,
    ) -> tuple[RoomSensingOverride, int | None]:
        """Validate and construct a room sensing override without mutating entity state."""
        now_utc = as_utc(dt_util.utcnow())
        self._prune_expired_room_overrides(now_utc=now_utc)

        valid_rooms: set[str] | None = None
        standby_rooms: set[str] | None = None
        if self._manager is not None and hasattr(
            self._manager, "get_space_room_metadata"
        ):
            valid_rooms, standby_rooms = self._manager.get_space_room_metadata(
                self._space_conf
            )

        try:
            norm_rooms, parsed_occ, parsed_weight = validate_room_override_spec(
                rooms,
                occupancy=occupancy,
                weight=weight,
                valid_room_ids=valid_rooms,
                standby_room_ids=standby_rooms,
            )
        except ValueError as err:
            raise ServiceValidationError(str(err)) from err

        if duration_minutes is not None and expires_at is not None:
            raise ServiceValidationError(
                "Specify either 'duration_minutes' or 'expires_at', not both."
            )
        if duration_minutes is None and expires_at is None:
            raise ServiceValidationError(
                "Must specify either 'duration_minutes' or 'expires_at'."
            )

        if expires_at is not None:
            if isinstance(expires_at, datetime):
                parsed_dt: datetime | None = expires_at
            elif isinstance(expires_at, str) and expires_at.strip():
                parsed_dt = dt_util.parse_datetime(expires_at.strip())
            else:
                parsed_dt = None
            if parsed_dt is None:
                raise ServiceValidationError(
                    f"Invalid ISO datetime for 'expires_at': {expires_at!r}."
                )
            # HA's `datetime:` selector emits naive local datetimes — attach HA local tz before UTC!
            if parsed_dt.tzinfo is None:
                local_tz = dt_util.get_default_time_zone()
                parsed_dt = parsed_dt.replace(tzinfo=local_tz)
            exp_utc = dt_util.as_utc(parsed_dt)
            if exp_utc <= now_utc:
                raise ServiceValidationError("'expires_at' must be in the future.")
            max_exp = now_utc + timedelta(minutes=MAX_ROOM_OVERRIDE_DURATION_MINUTES)
            if exp_utc > max_exp:
                raise ServiceValidationError(
                    f"'expires_at' cannot exceed {MAX_ROOM_OVERRIDE_DURATION_MINUTES} minutes in the future."
                )
        else:
            parsed_dur = parse_finite_float(duration_minutes)
            if (
                parsed_dur is None
                or parsed_dur < 1
                or parsed_dur > MAX_ROOM_OVERRIDE_DURATION_MINUTES
            ):
                raise ServiceValidationError(
                    f"'duration_minutes' ({duration_minutes!r}) must be within "
                    f"[1, {MAX_ROOM_OVERRIDE_DURATION_MINUTES}]."
                )
            exp_utc = now_utc + timedelta(minutes=int(round(parsed_dur)))

        clean_oid: str | None = None
        if override_id is not None:
            if not isinstance(override_id, str) or not override_id.strip():
                raise ServiceValidationError(
                    "'override_id' must be a non-empty string when provided."
                )
            clean_oid = override_id.strip()
            if len(clean_oid) > 80:
                raise ServiceValidationError(
                    "'override_id' must be 80 characters or fewer."
                )

        clean_reason: str | None = None
        if isinstance(reason, str) and reason.strip():
            clean_reason = reason.strip()[:160]

        existing_idx: int | None = None
        if clean_oid is not None:
            for idx, existing in enumerate(self._room_overrides):
                if existing.override_id == clean_oid:
                    existing_idx = idx
                    break
            if existing_idx is not None and not replace:
                raise ServiceValidationError(
                    f"Override ID '{clean_oid}' already exists on {self._attr_name}; "
                    "pass replace=true to update it or use a distinct override_id."
                )

        if (
            existing_idx is None
            and len(self._room_overrides) >= MAX_ROOM_OVERRIDES_PER_SPACE
        ):
            raise ServiceValidationError(
                f"{self._attr_name} already has the maximum of "
                f"{MAX_ROOM_OVERRIDES_PER_SPACE} active room overrides."
            )

        new_override = RoomSensingOverride(
            rooms=norm_rooms,
            expires_at_utc=exp_utc,
            occupancy=parsed_occ,
            weight=parsed_weight,
            override_id=clean_oid,
            reason=clean_reason,
            created_at_utc=now_utc,
        )
        return new_override, existing_idx

    async def commit_room_override(
        self,
        new_override: RoomSensingOverride,
        existing_idx: int | None,
        *,
        trigger_evaluate: bool = True,
    ) -> RoomSensingOverride:
        """Commit a prepared room sensing override (pop+append on replace so latest write wins ties)."""
        was_replaced = False
        if existing_idx is not None and 0 <= existing_idx < len(self._room_overrides):
            self._room_overrides.pop(existing_idx)
            was_replaced = True
        self._room_overrides.append(new_override)
        self._append_room_override_history(
            RoomOverrideEventKind.REPLACED
            if was_replaced
            else RoomOverrideEventKind.SET,
            now_utc=new_override.created_at_utc,
            override_id=new_override.override_id,
            rooms=list(new_override.rooms),
            occupancy=(
                new_override.occupancy.value
                if new_override.occupancy is not None
                else None
            ),
            weight=new_override.weight,
            expires_at=as_utc(new_override.expires_at_utc).isoformat(),
            reason=new_override.reason,
        )

        if self._manager is not None and hasattr(
            self._manager, "_space_temp_syntheses"
        ):
            self._manager._space_temp_syntheses.pop(self._space_id, None)

        self.async_write_ha_state()
        if trigger_evaluate and self._manager is not None:
            await self._manager.async_evaluate()
        return new_override

    async def async_set_room_override(
        self,
        rooms: str | list[str] | tuple[str, ...],
        *,
        occupancy: RoomOccupancyOverride | str | None = None,
        weight: float | None = None,
        duration_minutes: int | float | None = None,
        expires_at: str | datetime | None = None,
        override_id: str | None = None,
        replace: bool = False,
        reason: str | None = None,
        trigger_evaluate: bool = True,
    ) -> RoomSensingOverride:
        """Establish or update a TTL-bounded room sensing override on this space."""
        new_override, existing_idx = self.prepare_room_override(
            rooms=rooms,
            occupancy=occupancy,
            weight=weight,
            duration_minutes=duration_minutes,
            expires_at=expires_at,
            override_id=override_id,
            replace=replace,
            reason=reason,
        )
        return await self.commit_room_override(
            new_override, existing_idx, trigger_evaluate=trigger_evaluate
        )

    async def async_clear_room_override(
        self,
        *,
        override_id: str | None = None,
        clear_all: bool = False,
        trigger_evaluate: bool = True,
    ) -> int:
        """Remove a matching room override by ID (or all when clear_all=True).

        Omitting both `override_id` and `clear_all=True` is a safe no-op.
        """
        now_utc = as_utc(dt_util.utcnow())
        self._prune_expired_room_overrides(now_utc=now_utc)
        removed_ovs: list[RoomSensingOverride] = []
        if clear_all:
            removed_ovs = list(self._room_overrides)
            self._room_overrides = []
        elif isinstance(override_id, str) and override_id.strip():
            target_id = override_id.strip()
            kept_ovs: list[RoomSensingOverride] = []
            for ov in self._room_overrides:
                if ov.override_id == target_id:
                    removed_ovs.append(ov)
                else:
                    kept_ovs.append(ov)
            self._room_overrides = kept_ovs
        else:
            return 0

        removed = len(removed_ovs)
        if removed > 0:
            self._append_room_override_history(
                RoomOverrideEventKind.CLEARED,
                now_utc=now_utc,
                override_id=(
                    override_id.strip()
                    if isinstance(override_id, str) and override_id.strip()
                    else None
                ),
                clear_all=True if clear_all else None,
                removed_count=removed,
                cleared_ids=[
                    ov.override_id for ov in removed_ovs if ov.override_id is not None
                ]
                or None,
            )
            if self._manager is not None and hasattr(
                self._manager, "_space_temp_syntheses"
            ):
                self._manager._space_temp_syntheses.pop(self._space_id, None)
            self.async_write_ha_state()
            if trigger_evaluate and self._manager is not None:
                await self._manager.async_evaluate()
        return removed
