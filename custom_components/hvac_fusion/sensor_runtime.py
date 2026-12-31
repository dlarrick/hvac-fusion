"""Home Assistant sensor runtime adapter for outdoor temp failover and space synthesis.

Bridges Home Assistant entity/device/area registries, live entity states, and
HA Repair Issues into the pure-Python `sensor_synthesis.py` engine.
"""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.climate import ATTR_CURRENT_TEMPERATURE, HVACMode
from homeassistant.components.media_player import MediaPlayerState
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_FRIENDLY_NAME,
    ATTR_TEMPERATURE,
    CONF_ENTITY_ID,
    CONF_ID,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.util import dt as dt_util

from .const import (
    CONF_BASE_WEIGHT,
    CONF_EMITTERS,
    CONF_OCCUPANCY_SENSORS,
    CONF_OUTDOOR_TEMPERATURE_ENTITY,
    CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES,
    CONF_ROOM_ID,
    CONF_SENSOR_KIND,
    CONF_SENSOR_OFFSET_F,
    CONF_STANDBY,
    CONF_TEMP_SENSOR,
    CONF_TEMP_SENSORS,
    CONF_TYPE,
    CONF_WINDOW_SENSOR,
    DOMAIN,
    EMITTER_OFF_COAST_DURATION,
    OCCUPANCY_DECAY_DURATION,
    OUTDOOR_TEMP_READING_TTL,
    OUTDOOR_TEMP_REPAIR_THRESHOLD,
    OUTDOOR_TEMP_STALE_AFTER,
    OUTDOOR_TEMP_UNAVAILABLE_ISSUE_ID,
    EmitterConfigType,
    OccupancySensorKind,
    OutdoorTempSource,
    TempSensorKind,
    as_utc,
    parse_finite_float,
)
from .sensor_synthesis import (
    OccupancySensorReading,
    RoomSensingOverride,
    SpaceTempSynthesis,
    TempSensorReading,
    synthesize_space_temperature,
)
from .topology_builder import safe_float

_LOGGER = logging.getLogger(__name__)
_UNSET: Any = object()
_STARTUP_OCCUPANCY_AMBIGUITY_WINDOW = timedelta(seconds=60)
_UNAVAILABLE_STATES = frozenset({STATE_UNAVAILABLE, STATE_UNKNOWN, "none", ""})


def _is_unavailable_state(raw_state: Any) -> bool:
    return raw_state is None or str(raw_state).strip().lower() in _UNAVAILABLE_STATES


class SpaceAndOutdoorSensorRuntime:
    """HA adapter managing outdoor temperature failover and space temperature synthesis."""

    def __init__(
        self,
        hass: HomeAssistant,
        conf: dict[str, Any],
        *,
        entry_id: str | None = None,
        own_entity_ids_fn: Callable[[], set[str]] | None = None,
    ) -> None:
        self.hass = hass
        self.conf = conf
        self.entry_id = entry_id
        self._own_entity_ids_fn = own_entity_ids_fn
        self._ignored_own_entities_logged: set[str] = set()

        self.last_outdoor_temp: float | None = None
        self.last_outdoor_temp_utc: datetime | None = None
        self.last_outdoor_temp_entity: str | None = None
        self.outdoor_temp_source: OutdoorTempSource = OutdoorTempSource.UNAVAILABLE
        self.outdoor_temp_active_entity: str | None = None
        self.outdoor_temp_outage_started_utc: datetime | None = None
        self.outdoor_temp_issue_active: bool = False
        self.outdoor_temp_issue_verified_clear: bool = False

        self.space_temp_syntheses: dict[str, SpaceTempSynthesis] = {}
        self.emitter_on_state: dict[str, tuple[bool, datetime]] = {}
        self.init_utc: datetime = as_utc(dt_util.utcnow())
        self.occ_seen_active: set[str] = set()

    def is_own_entity(self, entity_id: str) -> bool:
        """Return True if `entity_id` belongs to `hvac_fusion` (prevents recursive feedback)."""
        if self._own_entity_ids_fn is not None:
            try:
                if entity_id in self._own_entity_ids_fn():
                    return True
            except Exception as err:  # noqa: BLE001 - safe under mocked managers
                _LOGGER.debug(
                    "Could not check own entity IDs for %s: %s", entity_id, err
                )
        try:
            ent_reg = er.async_get(self.hass)
            ent_entry = ent_reg.async_get(entity_id) if ent_reg else None
            if ent_entry is not None and getattr(ent_entry, "platform", None) == DOMAIN:
                return True
        except Exception as err:  # noqa: BLE001 - safe under lightweight mocked hass
            _LOGGER.debug(
                "Could not inspect entity registry for %s: %s", entity_id, err
            )
        return False

    def _skip_if_own_entity(self, entity_id: str, context: str) -> bool:
        """Return True and log a one-time warning when `entity_id` belongs to `hvac_fusion`."""
        if not self.is_own_entity(entity_id):
            return False
        if entity_id not in self._ignored_own_entities_logged:
            self._ignored_own_entities_logged.add(entity_id)
            _LOGGER.warning(
                "Ignoring HVAC Fusion's own entity %s configured as %s to prevent recursive feedback",
                entity_id,
                context,
            )
        return True

    # ------------------------------------------------------------------
    # Space Temperature & Occupancy Sensor Resolution
    # ------------------------------------------------------------------

    def resolve_entity_room(
        self,
        entity_id: str,
        explicit_room_id: str | None = None,
        fallback_name: str | None = None,
    ) -> tuple[str, str]:
        """Resolve canonical `(room_id, room_name)` for a curated sensor.

        Precedence:
        1. Explicit `room_id` override (when configured via Tier-4 MCP / advanced config).
        2. Home Assistant Area (`area_id` on entity registry entry or parent device).
        3. Shared parent `device_id` (`device:<id>`) so un-area'd combo sensors
           (e.g. Ecobee SmartSensor temp + occupancy) still pair as one island.
        4. Fallback single-sensor island keyed by `entity_id`.
        """
        if explicit_room_id and str(explicit_room_id).strip():
            rid = str(explicit_room_id).strip()
            return rid, rid

        try:
            ent_reg = er.async_get(self.hass)
            ent_entry = ent_reg.async_get(entity_id) if ent_reg else None
            area_id = ent_entry.area_id if ent_entry else None
            dev_entry = None
            if ent_entry and ent_entry.device_id:
                dev_reg = dr.async_get(self.hass)
                dev_entry = dev_reg.async_get(ent_entry.device_id) if dev_reg else None
                if not area_id and dev_entry:
                    area_id = dev_entry.area_id
            if area_id:
                area_reg = ar.async_get(self.hass)
                area_entry = area_reg.async_get_area(area_id) if area_reg else None
                area_name = (
                    area_entry.name if area_entry and area_entry.name else area_id
                )
                return str(area_id), str(area_name)
            if ent_entry and ent_entry.device_id:
                dev_name = (
                    (dev_entry.name_by_user or dev_entry.name) if dev_entry else None
                )
                return f"device:{ent_entry.device_id}", str(
                    dev_name or fallback_name or entity_id
                )
        except Exception as err:  # noqa: BLE001 - safe under lightweight mocked hass
            _LOGGER.debug(
                "Could not resolve HA Area/device room for %s: %s", entity_id, err
            )

        return entity_id, str(fallback_name or entity_id)

    @staticmethod
    def _convert_to_fahrenheit(
        value: float | None, attrs: dict[str, Any]
    ) -> float | None:
        """Convert Celsius sensor/weather readings to internal °F when unit declares °C."""
        if value is None:
            return None
        raw_unit = str(
            attrs.get("temperature_unit") or attrs.get("unit_of_measurement") or ""
        ).strip()
        if raw_unit in ("°C", "C", "℃"):
            return round((value * 9.0 / 5.0) + 32.0, 2)
        return value

    @staticmethod
    def extract_temp_from_state(state: Any) -> float | None:
        """Extract a finite temperature float in °F from an HA sensor or climate state."""
        if state is None:
            return None
        raw_state = getattr(state, "state", None)
        if _is_unavailable_state(raw_state):
            return None
        attrs = getattr(state, "attributes", None) or {}
        if ATTR_CURRENT_TEMPERATURE in attrs:
            attr_val = parse_finite_float(attrs.get(ATTR_CURRENT_TEMPERATURE))
            if attr_val is not None:
                return SpaceAndOutdoorSensorRuntime._convert_to_fahrenheit(
                    attr_val, attrs
                )
        return SpaceAndOutdoorSensorRuntime._convert_to_fahrenheit(
            parse_finite_float(raw_state), attrs
        )

    def resolve_paired_emitter_climate(
        self,
        entity_id: str,
        mini_split_entities: set[str],
    ) -> tuple[str | None, Any]:
        """For a non-climate `emitter_onboard` sensor, find a paired mini-split climate entity on the same HA device."""
        if not mini_split_entities:
            return None, None
        try:
            ent_reg = er.async_get(self.hass)
            ent_entry = ent_reg.async_get(entity_id) if ent_reg else None
            dev_id = ent_entry.device_id if ent_entry else None
            if not dev_id:
                return None, None
            for ms_eid in sorted(mini_split_entities):
                ms_entry = ent_reg.async_get(ms_eid)
                if ms_entry and ms_entry.device_id == dev_id:
                    return ms_eid, self.hass.states.get(ms_eid)
        except Exception as err:  # noqa: BLE001 - safe under lightweight mocked hass
            _LOGGER.debug(
                "Could not resolve paired mini-split climate entity for %s: %s",
                entity_id,
                err,
            )
        return None, None

    def resolve_emitter_airflow_state(
        self,
        entity_id: str,
        state: Any,
        now_utc: datetime,
        *,
        update_state: bool,
        mini_split_entities: set[str] | None = None,
    ) -> tuple[bool | None, datetime | None]:
        """Resolve `(emitter_is_on, state_changed_utc)` for an onboard mini-split sensor."""
        domain = entity_id.split(".", 1)[0].lower() if "." in entity_id else ""
        if domain != Platform.CLIMATE:
            paired_eid, paired_state = self.resolve_paired_emitter_climate(
                entity_id, mini_split_entities or set()
            )
            if not paired_eid or paired_state is None:
                return None, None
            entity_id = paired_eid
            state = paired_state

        if state is None:
            return None, None
        raw_state = str(getattr(state, "state", "") or "").strip().lower()
        if raw_state in _UNAVAILABLE_STATES:
            return None, None
        is_on = raw_state != HVACMode.OFF

        raw_lc = getattr(state, "last_changed", None)
        lc_utc: datetime | None = (
            as_utc(raw_lc) if isinstance(raw_lc, datetime) else None
        )

        prev = self.emitter_on_state.get(entity_id)
        if prev is not None:
            prev_on, prev_ts = prev
            if prev_on == is_on:
                return is_on, prev_ts
            if lc_utc is not None and prev_ts <= lc_utc <= now_utc:
                changed_utc = lc_utc
            else:
                changed_utc = now_utc
            if update_state:
                self.emitter_on_state[entity_id] = (is_on, changed_utc)
            return is_on, changed_utc

        # First observation in this process: never trust a boot-reset `last_changed`
        # on an already-OFF mini-split (would falsely treat overnight cold-soak as coasting).
        if not is_on:
            changed_utc = now_utc - EMITTER_OFF_COAST_DURATION
        elif lc_utc is not None and lc_utc <= now_utc:
            changed_utc = lc_utc
        else:
            changed_utc = now_utc - timedelta(hours=1)
        if update_state:
            self.emitter_on_state[entity_id] = (is_on, changed_utc)
        return is_on, changed_utc

    @staticmethod
    def classify_occupancy_sensor(
        entity_id: str,
        state: Any,
        explicit_kind: str | None = None,
    ) -> tuple[OccupancySensorKind, bool | None]:
        """Determine `(OccupancySensorKind, is_active)` using HA canonical enums."""
        domain = entity_id.split(".", 1)[0].lower() if "." in entity_id else ""
        attrs = (getattr(state, "attributes", None) or {}) if state is not None else {}

        kind: OccupancySensorKind | None = None
        if explicit_kind:
            try:
                kind = OccupancySensorKind(str(explicit_kind).strip().lower())
            except ValueError:
                kind = None

        if kind is None:
            if domain in (Platform.LIGHT, Platform.SWITCH, Platform.MEDIA_PLAYER):
                kind = OccupancySensorKind.SUPPLEMENTAL
            else:
                dc = str(attrs.get(ATTR_DEVICE_CLASS) or "").strip().lower()
                if dc == BinarySensorDeviceClass.MOTION:
                    kind = OccupancySensorKind.MOTION
                elif dc == BinarySensorDeviceClass.PRESENCE:
                    kind = OccupancySensorKind.PRESENCE
                else:
                    kind = OccupancySensorKind.OCCUPANCY

        if state is None:
            return kind, None
        raw_state = str(getattr(state, "state", "") or "").strip().lower()
        if raw_state in (STATE_UNAVAILABLE, STATE_UNKNOWN, "none", ""):
            return kind, None

        if domain == Platform.MEDIA_PLAYER:
            return kind, raw_state == MediaPlayerState.PLAYING
        return kind, raw_state == STATE_ON

    def _collect_raw_temp_entries(
        self, space_conf: dict[str, Any]
    ) -> list[dict[str, Any]]:
        """Collect deduplicated curated temperature sensor config dicts for a space."""
        raw_temp_entries: list[dict[str, Any]] = []
        seen_temp_eids: set[str] = set()

        primary_sensor = space_conf.get(CONF_TEMP_SENSOR)
        if isinstance(primary_sensor, str) and primary_sensor.strip():
            eid = primary_sensor.strip()
            seen_temp_eids.add(eid)
            raw_temp_entries.append({CONF_ENTITY_ID: eid})

        raw_extra_temps = space_conf.get(CONF_TEMP_SENSORS) or []
        if isinstance(raw_extra_temps, str):
            raw_extra_temps = [raw_extra_temps]
        for item in raw_extra_temps:
            if isinstance(item, str) and item.strip():
                eid = item.strip()
                if eid not in seen_temp_eids:
                    seen_temp_eids.add(eid)
                    raw_temp_entries.append({CONF_ENTITY_ID: eid})
            elif isinstance(item, dict):
                eid = str(item.get(CONF_ENTITY_ID) or "").strip()
                if not eid:
                    continue
                if eid in seen_temp_eids:
                    raw_temp_entries = [
                        (
                            item
                            if str(entry.get(CONF_ENTITY_ID) or "").strip() == eid
                            else entry
                        )
                        for entry in raw_temp_entries
                    ]
                else:
                    seen_temp_eids.add(eid)
                    raw_temp_entries.append(item)

        if not raw_temp_entries:
            for e_conf in space_conf.get(CONF_EMITTERS, []):
                e_entity = e_conf.get(CONF_ENTITY_ID)
                if isinstance(e_entity, str) and e_entity.strip():
                    eid = e_entity.strip()
                    if eid not in seen_temp_eids:
                        seen_temp_eids.add(eid)
                        raw_temp_entries.append({CONF_ENTITY_ID: eid})
        return raw_temp_entries

    def get_space_room_metadata(
        self, space_conf: dict[str, Any]
    ) -> tuple[set[str], set[str]]:
        """Return `(valid_room_ids, standby_room_ids)` configured for a space."""
        valid_rooms: set[str] = set()
        non_standby_rooms: set[str] = set()
        standby_marked: set[str] = set()

        for entry in self._collect_raw_temp_entries(space_conf):
            eid = str(entry[CONF_ENTITY_ID]).strip()
            if self.is_own_entity(eid):
                continue
            state = self.hass.states.get(eid)
            attrs = (getattr(state, "attributes", None) or {}) if state else {}
            friendly = attrs.get(ATTR_FRIENDLY_NAME)
            room_id, _room_name = self.resolve_entity_room(
                eid,
                explicit_room_id=entry.get(CONF_ROOM_ID),
                fallback_name=str(friendly) if friendly else None,
            )
            valid_rooms.add(room_id)
            if bool(entry.get(CONF_STANDBY, False)):
                standby_marked.add(room_id)
            else:
                non_standby_rooms.add(room_id)

        # A room is standby only if all of its curated sensors are marked standby
        standby_rooms = standby_marked - non_standby_rooms
        return valid_rooms, standby_rooms

    def synthesize_space_temp(
        self,
        space_conf: dict[str, Any],
        *,
        outdoor_temp: float | None = _UNSET,
        now_utc: datetime | None = None,
        update_state: bool = False,
        room_overrides: tuple[RoomSensingOverride, ...]
        | list[RoomSensingOverride] = (),
        heat_to: float | None = None,
        cool_to: float | None = None,
        max_override_space_drift_f: float | None = None,
    ) -> SpaceTempSynthesis:
        """Synthesize a space's comfort & physical temperatures from its curated sensor pool."""
        now_ref = (
            dt_util.as_utc(now_utc)
            if now_utc is not None
            else dt_util.as_utc(dt_util.utcnow())
        )
        if outdoor_temp is _UNSET:
            eff_outdoor = self.resolve_outdoor_temp(
                now_utc=now_ref, update_state=False
            )[0]
        else:
            eff_outdoor = outdoor_temp

        mini_split_entities: set[str] = {
            str(e_conf[CONF_ENTITY_ID]).strip()
            for e_conf in space_conf.get(CONF_EMITTERS, [])
            if e_conf.get(CONF_TYPE) == EmitterConfigType.MINI_SPLIT.value
            and e_conf.get(CONF_ENTITY_ID)
        }

        raw_temp_entries = self._collect_raw_temp_entries(space_conf)

        temp_readings: list[TempSensorReading] = []
        room_base_weights: dict[str, float] = {}
        room_standby_flags: dict[str, list[bool]] = {}

        for entry in raw_temp_entries:
            eid = str(entry[CONF_ENTITY_ID]).strip()
            if self._skip_if_own_entity(eid, "a space temperature sensor"):
                continue
            state = self.hass.states.get(eid)
            attrs = (getattr(state, "attributes", None) or {}) if state else {}
            friendly = attrs.get(ATTR_FRIENDLY_NAME)
            room_id, room_name = self.resolve_entity_room(
                eid,
                explicit_room_id=entry.get(CONF_ROOM_ID),
                fallback_name=str(friendly) if friendly else None,
            )
            room_standby_flags.setdefault(room_id, []).append(
                bool(entry.get(CONF_STANDBY, False))
            )

            raw_kind = entry.get(CONF_SENSOR_KIND)
            kind: TempSensorKind | None = None
            if raw_kind:
                try:
                    kind = TempSensorKind(str(raw_kind).strip().lower())
                except ValueError:
                    kind = None
            if kind is None:
                kind = (
                    TempSensorKind.EMITTER_ONBOARD
                    if eid in mini_split_entities
                    else TempSensorKind.AMBIENT
                )

            offset_f = (
                safe_float(
                    entry.get(CONF_SENSOR_OFFSET_F),
                    0.0,
                    f"{eid}.{CONF_SENSOR_OFFSET_F}",
                )
                or 0.0
            )
            raw_bw = entry.get(CONF_BASE_WEIGHT)
            if raw_bw is not None:
                parsed_bw = safe_float(raw_bw, None, f"{eid}.{CONF_BASE_WEIGHT}")
                if (
                    parsed_bw is not None
                    and math.isfinite(parsed_bw)
                    and parsed_bw > 0.0
                ):
                    if room_id in room_base_weights and not math.isclose(
                        room_base_weights[room_id], parsed_bw, rel_tol=1e-6
                    ):
                        _LOGGER.warning(
                            "Room %s has conflicting base_weight values (%.3f vs %.3f from %s); using %.3f",
                            room_id,
                            room_base_weights[room_id],
                            parsed_bw,
                            eid,
                            parsed_bw,
                        )
                    room_base_weights[room_id] = parsed_bw

            temp_val = self.extract_temp_from_state(state)
            raw_rep = getattr(state, "last_reported", None) if state else None
            last_rep_utc = (
                (
                    dt_util.as_utc(raw_rep)
                    if raw_rep.tzinfo is not None
                    else raw_rep.replace(tzinfo=UTC)
                )
                if isinstance(raw_rep, datetime)
                else None
            )

            emitter_is_on: bool | None = None
            emitter_changed_utc: datetime | None = None
            if kind == TempSensorKind.EMITTER_ONBOARD:
                emitter_is_on, emitter_changed_utc = self.resolve_emitter_airflow_state(
                    eid,
                    state,
                    now_ref,
                    update_state=update_state,
                    mini_split_entities=mini_split_entities,
                )

            temp_readings.append(
                TempSensorReading(
                    entity_id=eid,
                    room_id=room_id,
                    room_name=room_name,
                    temp_f=temp_val,
                    kind=kind,
                    offset_f=offset_f,
                    last_reported_utc=last_rep_utc,
                    emitter_is_on=emitter_is_on,
                    emitter_state_changed_utc=emitter_changed_utc,
                )
            )

        occupancy_readings: list[OccupancySensorReading] = []
        seen_occ_eids: set[str] = set()
        raw_occ_items = space_conf.get(CONF_OCCUPANCY_SENSORS) or []
        if isinstance(raw_occ_items, str):
            raw_occ_items = [raw_occ_items]
        for item in raw_occ_items:
            if isinstance(item, str) and item.strip():
                occ_entry: dict[str, Any] = {CONF_ENTITY_ID: item.strip()}
            elif isinstance(item, dict) and str(item.get(CONF_ENTITY_ID) or "").strip():
                occ_entry = item
            else:
                continue
            eid = str(occ_entry[CONF_ENTITY_ID]).strip()
            if eid in seen_occ_eids:
                continue
            seen_occ_eids.add(eid)
            state = self.hass.states.get(eid)
            room_id, _ = self.resolve_entity_room(
                eid, explicit_room_id=occ_entry.get(CONF_ROOM_ID)
            )
            occ_kind, is_active = self.classify_occupancy_sensor(
                eid, state, explicit_kind=occ_entry.get(CONF_SENSOR_KIND)
            )
            raw_lc = getattr(state, "last_changed", None) if state else None
            lc_utc = (
                (
                    dt_util.as_utc(raw_lc)
                    if raw_lc.tzinfo is not None
                    else raw_lc.replace(tzinfo=UTC)
                )
                if isinstance(raw_lc, datetime)
                else None
            )
            if is_active is True and update_state:
                self.occ_seen_active.add(eid)
            elif (
                is_active is False
                and eid not in self.occ_seen_active
                and lc_utc is not None
                and abs(lc_utc - self.init_utc) <= _STARTUP_OCCUPANCY_AMBIGUITY_WINDOW
                and (now_ref - lc_utc) < OCCUPANCY_DECAY_DURATION
            ):
                # Boot-reset `last_changed` on an already-OFF sensor: stay neutral (1.0x)
                # for the initial decay window instead of granting a phantom 3.0x occupied boost.
                is_active = None
            occupancy_readings.append(
                OccupancySensorReading(
                    entity_id=eid,
                    room_id=room_id,
                    is_active=is_active,
                    kind=occ_kind,
                    state_changed_utc=lc_utc,
                )
            )

        room_standby = {
            rid: all(flags) for rid, flags in room_standby_flags.items() if flags
        }
        return synthesize_space_temperature(
            temp_readings,
            occupancy_readings=occupancy_readings,
            room_base_weights=room_base_weights or None,
            room_standby=room_standby or None,
            room_overrides=room_overrides,
            heat_to=heat_to,
            cool_to=cool_to,
            max_override_space_drift_f=max_override_space_drift_f,
            outdoor_temp_f=eff_outdoor,
            now_utc=now_ref,
        )

    def get_space_temp_synthesis(
        self, space_conf: dict[str, Any]
    ) -> SpaceTempSynthesis:
        """Return the latest cached synthesis for a space, or evaluate read-only on demand."""
        s_id = space_conf.get(CONF_ID)
        if isinstance(s_id, str) and s_id in self.space_temp_syntheses:
            return self.space_temp_syntheses[s_id]
        return self.synthesize_space_temp(space_conf, update_state=False)

    def get_space_current_temp(self, space_conf: dict[str, Any]) -> float | None:
        """Return the synthesized comfort temperature (°F) for a space, or None."""
        return self.synthesize_space_temp(space_conf, update_state=False).comfort_temp

    def get_space_window_open(self, space_conf: dict[str, Any]) -> bool:
        """Return True if the space's configured window/door sensor is open."""
        sensor_id = space_conf.get(CONF_WINDOW_SENSOR)
        if sensor_id:
            state = self.hass.states.get(sensor_id)
            if state and state.state == STATE_ON:
                return True
        return False

    # ------------------------------------------------------------------
    # Outdoor Temperature Failover, Cache & Repair Issue
    # ------------------------------------------------------------------

    @property
    def outdoor_temperature_entities(self) -> list[str]:
        """Return deduplicated ordered list of configured outdoor temperature entities."""
        entities: list[str] = []
        primary = self.conf.get(CONF_OUTDOOR_TEMPERATURE_ENTITY)
        if isinstance(primary, str) and primary.strip():
            entities.append(primary.strip())
        raw_fallbacks = self.conf.get(CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES) or []
        if isinstance(raw_fallbacks, str):
            raw_fallbacks = [raw_fallbacks]
        for eid in raw_fallbacks:
            if isinstance(eid, str) and eid.strip() and eid.strip() not in entities:
                entities.append(eid.strip())
        return entities

    @property
    def outdoor_temp_age_minutes(self) -> float | None:
        """Return minutes elapsed since the last live outdoor temperature reading."""
        if self.last_outdoor_temp_utc is None:
            return None
        age_sec = max(
            0.0,
            (
                as_utc(dt_util.utcnow()) - as_utc(self.last_outdoor_temp_utc)
            ).total_seconds(),
        )
        return round(age_sec / 60.0, 1)

    def _clear_outdoor_temp_issue(self) -> None:
        """Clear any active outdoor-temperature unavailable HA Repair Issue."""
        had_outage = self.outdoor_temp_outage_started_utc is not None
        self.outdoor_temp_outage_started_utc = None
        if not (
            had_outage
            or self.outdoor_temp_issue_active
            or not self.outdoor_temp_issue_verified_clear
        ):
            return
        try:
            ir.async_delete_issue(self.hass, DOMAIN, OUTDOOR_TEMP_UNAVAILABLE_ISSUE_ID)
            self.outdoor_temp_issue_active = False
            self.outdoor_temp_issue_verified_clear = True
        except Exception:  # noqa: BLE001 - safe under lightweight mocked hass
            self.outdoor_temp_issue_active = False

    def _record_outdoor_temp_outage(self, now_utc: datetime) -> None:
        """Track continuous outdoor temperature loss and raise Repair Issue past threshold."""
        if self.outdoor_temp_outage_started_utc is None:
            self.outdoor_temp_outage_started_utc = now_utc
        elapsed = now_utc - self.outdoor_temp_outage_started_utc
        if elapsed < OUTDOOR_TEMP_REPAIR_THRESHOLD:
            return
        minutes = max(1, int(elapsed.total_seconds() // 60))
        entities_str = ", ".join(self.outdoor_temperature_entities) or "none configured"
        linked_entry_id: str | None = None
        if self.entry_id and hasattr(self.hass, "config_entries"):
            try:
                if self.hass.config_entries.async_get_entry(self.entry_id) is not None:
                    linked_entry_id = self.entry_id
            except Exception:  # noqa: BLE001 - safe under lightweight mocked hass
                linked_entry_id = None
        try:
            ir.async_create_issue(
                self.hass,
                DOMAIN,
                OUTDOOR_TEMP_UNAVAILABLE_ISSUE_ID,
                config_entry_id=linked_entry_id,
                is_fixable=False,
                is_persistent=True,
                severity=ir.IssueSeverity.WARNING,
                translation_key="outdoor_temp_unavailable",
                translation_placeholders={
                    "minutes": str(minutes),
                    "entities": entities_str,
                },
            )
            self.outdoor_temp_issue_active = True
            self.outdoor_temp_issue_verified_clear = False
        except Exception as err:  # noqa: BLE001 - safe under lightweight mocked hass
            _LOGGER.debug("Skipping outdoor temp repair issue creation: %s", err)

    @staticmethod
    def extract_outdoor_temp_from_state(state: Any, now_utc: datetime) -> float | None:
        """Extract a fresh, finite outdoor temperature from an HA sensor or weather state."""
        if state is None:
            return None
        raw_state = getattr(state, "state", None)
        if _is_unavailable_state(raw_state):
            return None

        last_reported = getattr(state, "last_reported", None)
        if (
            isinstance(last_reported, datetime)
            and (now_utc - as_utc(last_reported)) > OUTDOOR_TEMP_STALE_AFTER
        ):
            return None

        attrs = getattr(state, "attributes", None) or {}
        if ATTR_TEMPERATURE in attrs and attrs[ATTR_TEMPERATURE] is not None:
            return SpaceAndOutdoorSensorRuntime._convert_to_fahrenheit(
                parse_finite_float(attrs[ATTR_TEMPERATURE]), attrs
            )
        return SpaceAndOutdoorSensorRuntime._convert_to_fahrenheit(
            parse_finite_float(raw_state), attrs
        )

    def resolve_outdoor_temp(
        self,
        now_utc: datetime | None = None,
        *,
        update_state: bool = False,
    ) -> tuple[float | None, OutdoorTempSource, str | None]:
        """Resolve outdoor temperature via primary -> fallbacks -> reading cache -> unavailable."""
        now_ref = as_utc(now_utc) if now_utc is not None else as_utc(dt_util.utcnow())
        entities = self.outdoor_temperature_entities

        for idx, entity_id in enumerate(entities):
            if self._skip_if_own_entity(entity_id, "an outdoor temperature sensor"):
                continue
            state = self.hass.states.get(entity_id)
            temp = self.extract_outdoor_temp_from_state(state, now_ref)
            if temp is not None:
                source = (
                    OutdoorTempSource.PRIMARY
                    if idx == 0
                    else OutdoorTempSource.FALLBACK
                )
                if update_state:
                    if source == OutdoorTempSource.FALLBACK and (
                        self.outdoor_temp_source != OutdoorTempSource.FALLBACK
                        or self.outdoor_temp_active_entity != entity_id
                    ):
                        _LOGGER.warning(
                            "Primary outdoor temperature sensor %s unavailable/stale; "
                            "failing over to fallback %s (%.1f°F)",
                            entities[0],
                            entity_id,
                            temp,
                        )
                    reported_ts = getattr(state, "last_reported", None)
                    reading_utc = (
                        min(now_ref, as_utc(reported_ts))
                        if isinstance(reported_ts, datetime)
                        else now_ref
                    )
                    self.last_outdoor_temp = temp
                    self.last_outdoor_temp_utc = reading_utc
                    self.last_outdoor_temp_entity = entity_id
                    self.outdoor_temp_source = source
                    self.outdoor_temp_active_entity = entity_id
                    self._clear_outdoor_temp_issue()
                return temp, source, entity_id

        if (
            self.last_outdoor_temp is not None
            and self.last_outdoor_temp_utc is not None
        ):
            age = now_ref - dt_util.as_utc(self.last_outdoor_temp_utc)
            if timedelta(0) <= age <= OUTDOOR_TEMP_READING_TTL:
                if update_state:
                    if self.outdoor_temp_source != OutdoorTempSource.CACHED:
                        _LOGGER.warning(
                            "All outdoor temperature sources unavailable (%s); holding "
                            "last-known %.1f°F from %s (%.0f min old)",
                            ", ".join(entities),
                            self.last_outdoor_temp,
                            self.last_outdoor_temp_entity,
                            age.total_seconds() / 60.0,
                        )
                    self.outdoor_temp_source = OutdoorTempSource.CACHED
                    self.outdoor_temp_active_entity = self.last_outdoor_temp_entity
                    if entities:
                        self._record_outdoor_temp_outage(now_ref)
                return (
                    self.last_outdoor_temp,
                    OutdoorTempSource.CACHED,
                    self.last_outdoor_temp_entity,
                )

        if update_state:
            if self.outdoor_temp_source != OutdoorTempSource.UNAVAILABLE:
                _LOGGER.warning(
                    "All outdoor temperature sources unavailable and cache expired (%s); "
                    "entering degraded fail-safe mode",
                    ", ".join(entities),
                )
            self.outdoor_temp_source = OutdoorTempSource.UNAVAILABLE
            self.outdoor_temp_active_entity = None
            if entities:
                self._record_outdoor_temp_outage(now_ref)
        return None, OutdoorTempSource.UNAVAILABLE, None

    def get_outdoor_temp(self) -> float | None:
        """Return resolved outdoor temperature (°F), or None if unavailable."""
        temp, _source, _eid = self.resolve_outdoor_temp(update_state=False)
        return temp
