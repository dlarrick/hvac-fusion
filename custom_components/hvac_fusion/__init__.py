"""Home Assistant Custom Component for HVAC Fusion Coordination."""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.components.climate import ATTR_HVAC_ACTION, HVACAction, HVACMode
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_ENTITY_ID,
    CONF_ID,
    CONF_NAME,
    CONF_UNIQUE_ID,
    EVENT_HOMEASSISTANT_STARTED,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.helpers import discovery
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util
from hvac_crossover import (
    ComfortRange,
    CoordinatorConfig,
    DualFuelCoordinator,
    FuelType,
    HvacAction,
    HydronicEmitter,
    ModulatingBoilerProducer,
    ProducerType,
    RecoveryMode,
    SharedBoilerRole,
    SpaceCondition,
    SystemSnapshot,
    SystemTopology,
    TariffSchedule,
)

from .const import (
    CONF_BASE_WEIGHT,
    CONF_CEILING_HEIGHT,
    CONF_CONTROL_ENABLED,
    CONF_CYCLING_BAND,
    CONF_ELECTRIC_COST_PER_KWH,
    CONF_ELECTRIC_RATE_SENSOR,
    CONF_EMITTERS,
    CONF_EVALUATION_INTERVAL_MINUTES,
    CONF_FLOOR_AREA,
    CONF_FUEL_TYPE,
    CONF_GAS_COST_PER_THERM,
    CONF_GAS_RATE_SENSOR,
    CONF_MAX_COMFORT_BOOST_F,
    CONF_MIN_FIRE_BTU,
    CONF_NOMINAL_BTU,
    CONF_OCCUPANCY_SENSORS,
    CONF_OFFSET,
    CONF_OIL_COST_PER_GAL,
    CONF_OIL_RATE_SENSOR,
    CONF_OUTDOOR_TEMPERATURE_ENTITY,
    CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES,
    CONF_PRESETS,
    CONF_PRIORITY,
    CONF_PRODUCER,
    CONF_PRODUCERS,
    CONF_PROFILE,
    CONF_PROFILES_BASE_URL,
    CONF_PROPANE_COST_PER_GAL,
    CONF_PROPANE_RATE_SENSOR,
    CONF_RATED_AFUE,
    CONF_ROOM_ID,
    CONF_SENSOR_KIND,
    CONF_SENSOR_OFFSET_F,
    CONF_SHARED_BOILER_ROLE,
    CONF_SOLAR_EXPORT_ENTITY,
    CONF_SPACES,
    CONF_TARIFFS,
    CONF_TEMP_SENSOR,
    CONF_TEMP_SENSORS,
    CONF_TYPE,
    CONF_WINDOW_SENSOR,
    CONF_ZONE_ID,
    DEFAULT_COOL_TO,
    DEFAULT_CYCLING_BAND,
    DEFAULT_EVALUATION_INTERVAL_MINUTES,
    DEFAULT_HEAT_TO,
    DEFAULT_MAX_COMFORT_BOOST_F,
    DEFAULT_PROFILES_BASE_URL,
    DOMAIN,
    MAX_COMFORT_BOOST_LIMIT_F,
    PROFILE_REVALIDATE_INTERVAL_SECONDS,
    EmitterConfigType,
    OccupancySensorKind,
    OutdoorTempSource,
)
from .cost_tracker import (
    COST_MASS_EMA_TAU_HOURS,
    COST_NOT_CALLING_OVERSHOOT_F,
    COST_RECENT_CALL_LATCH_MINUTES,
    CostTracker,
    estimate_emitter_capacity_btu,
)
from .dispatcher import async_dispatch_subsidiary_commands
from .profile_store import async_ensure_profiles, resolve_profile_path
from .sensor_runtime import _UNSET, SpaceAndOutdoorSensorRuntime
from .sensor_synthesis import SpaceTempSynthesis
from .services import async_register_services as _register_services_impl
from .topology_builder import build_topology, safe_float

_LOGGER = logging.getLogger(__name__)
_safe_float = safe_float

PLATFORMS = [Platform.CLIMATE, Platform.SENSOR]

EMITTER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_TYPE): vol.In([e.value for e in EmitterConfigType]),
        vol.Required(CONF_PRODUCER): cv.string,
        vol.Optional(CONF_ENTITY_ID): vol.Any(cv.entity_id, None),
        vol.Optional(CONF_NOMINAL_BTU, default=12000.0): vol.Coerce(float),
        vol.Optional(CONF_ZONE_ID, default="z1"): cv.string,
        vol.Optional(CONF_OFFSET, default=0.0): vol.Coerce(float),
    }
)

SPACE_SENSOR_ENTRY_SCHEMA = vol.Any(
    cv.entity_id,
    vol.Schema(
        {
            vol.Required(CONF_ENTITY_ID): cv.entity_id,
            vol.Optional(CONF_SENSOR_KIND): cv.string,
            vol.Optional(CONF_SENSOR_OFFSET_F): vol.Coerce(float),
            vol.Optional(CONF_ROOM_ID): cv.string,
            vol.Optional(CONF_BASE_WEIGHT): vol.Coerce(float),
        },
        extra=vol.ALLOW_EXTRA,
    ),
)

SPACE_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_ID): cv.string,
        vol.Required(CONF_NAME): cv.string,
        vol.Optional(CONF_UNIQUE_ID): cv.string,
        vol.Optional(CONF_TEMP_SENSOR): cv.entity_id,
        vol.Optional(CONF_TEMP_SENSORS): vol.All(
            cv.ensure_list, [SPACE_SENSOR_ENTRY_SCHEMA]
        ),
        vol.Optional(CONF_OCCUPANCY_SENSORS): vol.All(
            cv.ensure_list, [SPACE_SENSOR_ENTRY_SCHEMA]
        ),
        vol.Optional(CONF_WINDOW_SENSOR): cv.entity_id,
        vol.Optional(CONF_PRIORITY, default=5): cv.positive_int,
        vol.Optional(
            CONF_SHARED_BOILER_ROLE, default=SharedBoilerRole.INDEPENDENT.value
        ): vol.In([r.value for r in SharedBoilerRole]),
        vol.Optional(CONF_FLOOR_AREA, default=300.0): vol.Coerce(float),
        vol.Optional(CONF_CEILING_HEIGHT, default=9.0): vol.Coerce(float),
        vol.Optional(CONF_PRESETS, default={}): vol.Schema({cv.string: cv.entity_id}),
        vol.Required(CONF_EMITTERS): vol.All(cv.ensure_list, [EMITTER_SCHEMA]),
    }
)

CONFIG_SCHEMA = vol.Schema(
    {
        DOMAIN: vol.Schema(
            {
                vol.Required(CONF_OUTDOOR_TEMPERATURE_ENTITY): cv.entity_id,
                vol.Optional(CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES): vol.All(
                    cv.ensure_list, [cv.entity_id]
                ),
                vol.Optional(CONF_SOLAR_EXPORT_ENTITY): cv.entity_id,
                vol.Optional(CONF_CONTROL_ENABLED): vol.Coerce(bool),
                vol.Required(CONF_TARIFFS): vol.Schema(
                    {
                        vol.Optional(CONF_GAS_COST_PER_THERM, default=0.0): vol.Coerce(
                            float
                        ),
                        vol.Optional(
                            CONF_PROPANE_COST_PER_GAL, default=0.0
                        ): vol.Coerce(float),
                        vol.Required(CONF_ELECTRIC_COST_PER_KWH): vol.Coerce(float),
                    }
                ),
                vol.Required(CONF_PRODUCERS): vol.Schema(
                    {
                        cv.string: vol.Schema(
                            {
                                vol.Optional(CONF_NAME): cv.string,
                                vol.Optional(CONF_TYPE): cv.string,
                                vol.Optional(CONF_FUEL_TYPE): vol.In(
                                    [f.value for f in FuelType] + ["lp"]
                                ),
                                vol.Optional(CONF_PROFILE): cv.string,
                                vol.Optional(CONF_NOMINAL_BTU): vol.Coerce(float),
                                vol.Optional(CONF_RATED_AFUE, default=0.95): vol.Coerce(
                                    float
                                ),
                                vol.Optional(CONF_MIN_FIRE_BTU): vol.Coerce(float),
                            }
                        )
                    }
                ),
                vol.Required(CONF_SPACES): vol.All(cv.ensure_list, [SPACE_SCHEMA]),
                vol.Optional(
                    CONF_CYCLING_BAND,
                    default=DEFAULT_CYCLING_BAND,
                ): vol.Coerce(float),
                vol.Optional(
                    CONF_MAX_COMFORT_BOOST_F,
                    default=DEFAULT_MAX_COMFORT_BOOST_F,
                ): vol.All(
                    vol.Coerce(float),
                    vol.Range(min=0.0, max=MAX_COMFORT_BOOST_LIMIT_F),
                ),
                vol.Optional(
                    CONF_EVALUATION_INTERVAL_MINUTES,
                    default=DEFAULT_EVALUATION_INTERVAL_MINUTES,
                ): cv.positive_int,
            }
        )
    },
    extra=vol.ALLOW_EXTRA,
)


def _resolve_profile_path(profile_str: str, hass: HomeAssistant | None = None) -> str:
    """Find profile JSON in installed hvac_crossover, local cache, or user path."""
    return resolve_profile_path(profile_str, hass)


class HvacFusionManager:
    """Manages coordinator lifecycle, sensor synthesis, cost tracking, and actuation."""

    COST_NOT_CALLING_OVERSHOOT_F = COST_NOT_CALLING_OVERSHOOT_F
    MINI_SPLIT_OVERSHOOT_OFF_F = 2.0
    MINI_SPLIT_OVERSHOOT_REARM_F = 1.0
    COST_RECENT_CALL_LATCH_MINUTES = COST_RECENT_CALL_LATCH_MINUTES
    COST_MASS_EMA_TAU_HOURS = COST_MASS_EMA_TAU_HOURS

    def __init__(
        self,
        hass: HomeAssistant,
        conf: dict[str, Any],
        entry_id: str | None = None,
    ) -> None:
        self.hass = hass
        self._conf = conf
        self.entry_id = entry_id
        self.space_entities: dict[str, Any] = {}
        self.sensor_entities: list[Any] = []
        self.emitter_entity_map: dict[str, str] = {}
        self.emitter_types: dict[str, str] = {}
        self.emitter_zones: dict[str, str] = {}
        self.emitter_offsets: dict[str, float] = {}
        self.last_plan: Any | None = None
        self.control_enabled: bool = conf.get(CONF_CONTROL_ENABLED, True)
        self.cycling_band: float = float(
            conf.get(CONF_CYCLING_BAND, DEFAULT_CYCLING_BAND)
        )
        raw_max_boost = safe_float(
            conf.get(CONF_MAX_COMFORT_BOOST_F),
            DEFAULT_MAX_COMFORT_BOOST_F,
            CONF_MAX_COMFORT_BOOST_F,
        )
        self.max_comfort_boost_f: float = (
            max(0.0, min(MAX_COMFORT_BOOST_LIMIT_F, raw_max_boost))
            if raw_max_boost is not None and math.isfinite(raw_max_boost)
            else DEFAULT_MAX_COMFORT_BOOST_F
        )
        self._cycling_state: dict[str, bool] = {}
        self._cycling_logged: set[str] = set()
        self._overshoot_standby: set[str] = set()
        self._emitter_compensation: dict[str, dict[str, Any]] = {}

        self.topology: SystemTopology | None = None
        self.tariffs: TariffSchedule | None = None
        self.coordinator: DualFuelCoordinator | None = None

        self.schedule_entities: set[str] = set()
        for s_conf in self.spaces_config:
            for sched_id in s_conf.get(CONF_PRESETS, {}).values():
                self.schedule_entities.add(sched_id)

        self._schedule_locks: dict[str, float] = {}
        self._dynamic_schedule_unsubs: dict[str, Any] = {}
        self._last_profile_check: datetime | None = None
        self._boiler_call_start_utc: dict[str, datetime] = {}
        self._boiler_phys_seen: set[str] = set()

        # Composed subsystem engines
        self._cost_tracker = CostTracker()
        self._sensor_runtime = SpaceAndOutdoorSensorRuntime(
            hass,
            conf,
            entry_id=entry_id,
            own_entity_ids_fn=lambda: {
                eid
                for ent in self.space_entities.values()
                if (eid := getattr(ent, "entity_id", None))
            },
        )

    @property
    def conf(self) -> dict[str, Any]:
        """Active configuration mapping (kept synchronized with sensor runtime)."""
        return self._conf

    @conf.setter
    def conf(self, value: dict[str, Any]) -> None:
        self._conf = value
        self._sensor_runtime.conf = value

    @property
    def _space_mass_temps(self) -> dict[str, float]:
        return self._cost_tracker.space_mass_temps

    @_space_mass_temps.setter
    def _space_mass_temps(self, value: dict[str, float]) -> None:
        self._cost_tracker.space_mass_temps = value

    @property
    def _last_heating_call_utc(self) -> dict[str, datetime]:
        return self._cost_tracker.last_heating_call_utc

    @_last_heating_call_utc.setter
    def _last_heating_call_utc(self, value: dict[str, datetime]) -> None:
        self._cost_tracker.last_heating_call_utc = value

    @property
    def _space_temp_syntheses(self) -> dict[str, SpaceTempSynthesis]:
        return self._sensor_runtime.space_temp_syntheses

    @_space_temp_syntheses.setter
    def _space_temp_syntheses(self, value: dict[str, SpaceTempSynthesis]) -> None:
        self._sensor_runtime.space_temp_syntheses = value

    @property
    def _emitter_on_state(self) -> dict[str, tuple[bool, datetime]]:
        return self._sensor_runtime.emitter_on_state

    @_emitter_on_state.setter
    def _emitter_on_state(self, value: dict[str, tuple[bool, datetime]]) -> None:
        self._sensor_runtime.emitter_on_state = value

    # ------------------------------------------------------------------
    # Cost Tracker Delegated Properties (preserve direct attribute API)
    # ------------------------------------------------------------------

    @property
    def cost_estimates(self) -> dict[str, Any]:
        return self._cost_tracker.cost_estimates

    @cost_estimates.setter
    def cost_estimates(self, value: dict[str, Any]) -> None:
        self._cost_tracker.cost_estimates = value

    @property
    def cumulative_estimated_cost(self) -> float:
        return self._cost_tracker.cumulative_estimated_cost

    @cumulative_estimated_cost.setter
    def cumulative_estimated_cost(self, value: float) -> None:
        self._cost_tracker.cumulative_estimated_cost = value

    @property
    def cumulative_optimal_heating_cost(self) -> float:
        return self._cost_tracker.cumulative_optimal_heating_cost

    @cumulative_optimal_heating_cost.setter
    def cumulative_optimal_heating_cost(self, value: float) -> None:
        self._cost_tracker.cumulative_optimal_heating_cost = value

    @property
    def cumulative_comfort_overhead_cost(self) -> float:
        return self._cost_tracker.cumulative_comfort_overhead_cost

    @cumulative_comfort_overhead_cost.setter
    def cumulative_comfort_overhead_cost(self, value: float) -> None:
        self._cost_tracker.cumulative_comfort_overhead_cost = value

    @property
    def cumulative_fossil_fuel_baseline_cost(self) -> float:
        return self._cost_tracker.cumulative_fossil_fuel_baseline_cost

    @cumulative_fossil_fuel_baseline_cost.setter
    def cumulative_fossil_fuel_baseline_cost(self, value: float) -> None:
        self._cost_tracker.cumulative_fossil_fuel_baseline_cost = value

    @property
    def cumulative_heat_pump_baseline_cost(self) -> float:
        return self._cost_tracker.cumulative_heat_pump_baseline_cost

    @cumulative_heat_pump_baseline_cost.setter
    def cumulative_heat_pump_baseline_cost(self, value: float) -> None:
        self._cost_tracker.cumulative_heat_pump_baseline_cost = value

    @property
    def cumulative_savings_vs_fossil_fuel(self) -> float:
        return self._cost_tracker.cumulative_savings_vs_fossil_fuel

    @cumulative_savings_vs_fossil_fuel.setter
    def cumulative_savings_vs_fossil_fuel(self, value: float) -> None:
        self._cost_tracker.cumulative_savings_vs_fossil_fuel = value

    @property
    def cumulative_savings_vs_heat_pump(self) -> float:
        return self._cost_tracker.cumulative_savings_vs_heat_pump

    @cumulative_savings_vs_heat_pump.setter
    def cumulative_savings_vs_heat_pump(self, value: float) -> None:
        self._cost_tracker.cumulative_savings_vs_heat_pump = value

    @property
    def cumulative_gross_savings_vs_fossil_fuel(self) -> float:
        return self._cost_tracker.cumulative_gross_savings_vs_fossil_fuel

    @cumulative_gross_savings_vs_fossil_fuel.setter
    def cumulative_gross_savings_vs_fossil_fuel(self, value: float) -> None:
        self._cost_tracker.cumulative_gross_savings_vs_fossil_fuel = value

    @property
    def cumulative_gross_savings_vs_heat_pump(self) -> float:
        return self._cost_tracker.cumulative_gross_savings_vs_heat_pump

    @cumulative_gross_savings_vs_heat_pump.setter
    def cumulative_gross_savings_vs_heat_pump(self, value: float) -> None:
        self._cost_tracker.cumulative_gross_savings_vs_heat_pump = value

    @property
    def _last_cost_eval_utc(self) -> datetime | None:
        return self._cost_tracker.last_cost_eval_utc

    @_last_cost_eval_utc.setter
    def _last_cost_eval_utc(self, value: datetime | None) -> None:
        self._cost_tracker.last_cost_eval_utc = value

    # ------------------------------------------------------------------
    # Configuration, Tariffs & Topology
    # ------------------------------------------------------------------

    @property
    def spaces_config(self) -> list[dict[str, Any]]:
        """Return spaces configuration normalized as a list."""
        raw = self.conf.get(CONF_SPACES, [])
        return list(raw.values()) if isinstance(raw, dict) else list(raw)

    def _resolve_sensor_or_float(
        self, sensor_entity: str | None, default_val: float
    ) -> float:
        """Resolve a rate from a sensor entity or fallback to float."""
        if sensor_entity:
            state = self.hass.states.get(sensor_entity)
            if state and state.state not in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                try:
                    return float(state.state)
                except (ValueError, TypeError):
                    _LOGGER.warning(
                        "Tariff entity %s state %r cannot be parsed as a float; falling back to static rate %.4f",
                        sensor_entity,
                        state.state,
                        default_val,
                    )
            else:
                _LOGGER.debug(
                    "Tariff entity %s is %s; falling back to static rate %.4f",
                    sensor_entity,
                    state.state if state else "not found",
                    default_val,
                )
        try:
            return float(default_val)
        except (ValueError, TypeError):
            return 0.0

    def get_current_tariffs(self) -> TariffSchedule:
        """Resolve current tariff rates (static or dynamic sensors)."""
        tariffs_conf = self.conf.get(CONF_TARIFFS, {})
        elec_cost = self._resolve_sensor_or_float(
            tariffs_conf.get(CONF_ELECTRIC_RATE_SENSOR),
            tariffs_conf.get(CONF_ELECTRIC_COST_PER_KWH, 0.0),
        )
        gas_cost = self._resolve_sensor_or_float(
            tariffs_conf.get(CONF_GAS_RATE_SENSOR),
            tariffs_conf.get(CONF_GAS_COST_PER_THERM, 0.0),
        )
        propane_cost = self._resolve_sensor_or_float(
            tariffs_conf.get(CONF_PROPANE_RATE_SENSOR),
            tariffs_conf.get(CONF_PROPANE_COST_PER_GAL, 0.0),
        )
        oil_cost = self._resolve_sensor_or_float(
            tariffs_conf.get(CONF_OIL_RATE_SENSOR),
            tariffs_conf.get(CONF_OIL_COST_PER_GAL, 0.0),
        )
        return TariffSchedule(
            gas_cost_per_therm=gas_cost,
            propane_cost_per_gal=propane_cost,
            oil_cost_per_gal=oil_cost,
            elec_cost_per_kwh=elec_cost,
        )

    def register_sensor_entity(self, entity: Any) -> None:
        """Register a diagnostic sensor entity."""
        if entity not in self.sensor_entities:
            self.sensor_entities.append(entity)

    def unregister_sensor_entity(self, entity: Any) -> None:
        """Unregister a diagnostic sensor entity."""
        if entity in self.sensor_entities:
            self.sensor_entities.remove(entity)

    @property
    def primary_boiler(self) -> Any | None:
        """Return the primary boiler producer if configured."""
        if not self.topology:
            return None
        boiler_types = (
            ProducerType.MODULATING_BOILER,
            ProducerType.ATMOSPHERIC_BOILER,
            ProducerType.STEAM_BOILER,
            ProducerType.FURNACE,
        )
        boilers = [
            p for p in self.topology.producers if p.producer_type in boiler_types
        ]
        return boilers[0] if boilers else None

    @property
    def estimated_boiler_supply_temp_f(self) -> float | None:
        """Estimated supply water temperature for the primary boiler."""
        if self.last_plan:
            diag = self.last_plan.diagnostics
            if diag and getattr(diag, "boiler_supply_temps", None):
                primary = self.primary_boiler
                if primary and primary.id in diag.boiler_supply_temps:
                    return diag.boiler_supply_temps[primary.id]
                return next(iter(diag.boiler_supply_temps.values()))
        return None

    @property
    def estimated_boiler_return_temp_f(self) -> float | None:
        """Estimated return water temperature for the primary boiler."""
        if self.last_plan:
            diag = self.last_plan.diagnostics
            if diag and diag.boiler_return_temps:
                primary = self.primary_boiler
                if primary and primary.id in diag.boiler_return_temps:
                    return diag.boiler_return_temps[primary.id]
                return next(iter(diag.boiler_return_temps.values()))
        return None

    @property
    def estimated_boiler_efficiency(self) -> float | None:
        """Estimated in-situ efficiency for the primary boiler."""
        if self.last_plan:
            diag = self.last_plan.diagnostics
            if diag and diag.boiler_efficiencies:
                primary = self.primary_boiler
                if primary and primary.id in diag.boiler_efficiencies:
                    return diag.boiler_efficiencies[primary.id]
                return next(iter(diag.boiler_efficiencies.values()))
        return None

    @property
    def boiler_condensing_state(self) -> str | None:
        """Condensing operational state (condensing, marginal, dry)."""
        if self.last_plan:
            diag = self.last_plan.diagnostics
            if diag and diag.boiler_condensing_states:
                primary = self.primary_boiler
                if primary and primary.id in diag.boiler_condensing_states:
                    raw = diag.boiler_condensing_states[primary.id]
                else:
                    raw = next(iter(diag.boiler_condensing_states.values()))
                return raw.value if hasattr(raw, "value") else str(raw)
        return None

    @property
    def primary_heat_pump(self) -> Any | None:
        """Return the primary heat pump producer if configured."""
        if not self.topology:
            return None
        hps = [
            p
            for p in self.topology.producers
            if p.producer_type == ProducerType.INVERTER_HEAT_PUMP
        ]
        return hps[0] if hps else None

    def _has_valid_fuel_tariff(self, boiler: Any) -> bool:
        """Verify electricity and fuel tariffs are positive for the boiler's fuel type."""
        if not self.tariffs or self.tariffs.elec_cost_per_kwh <= 0:
            return False
        fuel_type = getattr(boiler, "fuel_type", FuelType.NATURAL_GAS)
        if fuel_type == FuelType.PROPANE:
            return self.tariffs.propane_cost_per_gal > 0
        if fuel_type == FuelType.OIL:
            return self.tariffs.oil_cost_per_gal > 0
        return self.tariffs.gas_cost_per_therm > 0

    @property
    def break_even_cop(self) -> float | None:
        """Derive critical break-even COP where Cost_HP ($/MMBtu) == Cost_Boiler ($/MMBtu)."""
        boiler = self.primary_boiler
        if not boiler or not self.coordinator:
            return None
        self.tariffs = self.get_current_tariffs()
        if not self._has_valid_fuel_tariff(boiler):
            return None
        try:
            cop = self.coordinator.economics.compute_crossover_cop(self.tariffs, boiler)
            rated_afue = getattr(boiler, "rated_afue", None)
            live_eff = self.estimated_boiler_efficiency
            if (
                isinstance(live_eff, (int, float))
                and live_eff > 0
                and isinstance(rated_afue, (int, float))
                and rated_afue > 0
            ):
                cop = cop * (float(live_eff) / float(rated_afue))
            return round(cop, 2)
        except (ValueError, TypeError, ZeroDivisionError, AttributeError) as err:
            _LOGGER.debug("Could not compute break-even COP: %s", err)
            return None

    @property
    def economic_crossover_temperature(self) -> float | None:
        """Outdoor temperature where heat pump and boiler costs are equal."""
        boiler = self.primary_boiler
        hp = self.primary_heat_pump
        if not boiler or not hp or not self.coordinator:
            return None
        self.tariffs = self.get_current_tariffs()
        if not self._has_valid_fuel_tariff(boiler):
            return None
        if (
            self.last_plan
            and self.last_plan.diagnostics
            and self.last_plan.diagnostics.economic_crossover_temp is not None
        ):
            return round(self.last_plan.diagnostics.economic_crossover_temp, 1)
        try:
            temp = self.coordinator.economics.compute_crossover_temperature(
                tariffs=self.tariffs,
                odu=hp,
                boiler=boiler,
            )
            return round(temp, 1) if temp is not None else None
        except (ValueError, TypeError, ZeroDivisionError, AttributeError) as err:
            _LOGGER.debug("Could not compute crossover temperature: %s", err)
            return None

    @property
    def system_phase(self) -> str | None:
        """Return the current macro system operational phase."""
        if self.last_plan and self.last_plan.diagnostics:
            phase = self.last_plan.diagnostics.system_phase
            return phase.value if hasattr(phase, "value") else str(phase)
        return None

    def _get_configured_profile_names(self) -> list[str]:
        """Return all configured non-empty producer profile identifiers."""
        return [
            str(p_conf[CONF_PROFILE])
            for p_conf in self.conf.get(CONF_PRODUCERS, {}).values()
            if p_conf.get(CONF_PROFILE)
        ]

    async def _async_refresh_profiles(self, force: bool = False) -> bool:
        """Ensure configured remote profiles are downloaded and periodically revalidated."""
        now_utc = dt_util.utcnow()
        if (
            not force
            and self._last_profile_check is not None
            and (now_utc - self._last_profile_check).total_seconds()
            < PROFILE_REVALIDATE_INTERVAL_SECONDS
        ):
            return False

        base_url = str(self.conf.get(CONF_PROFILES_BASE_URL, DEFAULT_PROFILES_BASE_URL))
        changed = await async_ensure_profiles(
            self.hass,
            self._get_configured_profile_names(),
            base_url=base_url,
            revalidate=True,
        )
        self._last_profile_check = now_utc
        return changed

    async def async_init(self) -> None:
        """Asynchronously load topology profiles and build coordinator."""
        await self._async_refresh_profiles(force=True)
        self.topology = await self.hass.async_add_executor_job(self._build_topology)
        self.tariffs = self.get_current_tariffs()
        self.coordinator = DualFuelCoordinator(self.topology, CoordinatorConfig())

    def _build_topology(self) -> SystemTopology:
        """Build SystemTopology via pure-Python topology_builder and refresh emitter maps."""
        built = build_topology(
            self.conf,
            self.spaces_config,
            lambda profile_name: _resolve_profile_path(profile_name, self.hass),
        )
        self.emitter_entity_map.clear()
        self.emitter_entity_map.update(built.emitter_entity_map)
        self.emitter_types.clear()
        self.emitter_types.update(built.emitter_types)
        self.emitter_zones.clear()
        self.emitter_zones.update(built.emitter_zones)
        self.emitter_offsets.clear()
        self.emitter_offsets.update(built.emitter_offsets)
        return built.topology

    # ------------------------------------------------------------------
    # Space Entity Registration & Schedule Edit Locks
    # ------------------------------------------------------------------

    def register_space_entity(self, space_id: str, entity: Any) -> None:
        self.space_entities[space_id] = entity

    def _resolve_schedule_keys(self, schedule_id: str) -> set[str]:
        """Resolve all aliases (entity_id slug and unique_id) for a schedule."""
        keys = {schedule_id, schedule_id.removeprefix("schedule.")}
        try:
            ent_reg = er.async_get(self.hass)
            entry = ent_reg.async_get(
                f"schedule.{schedule_id.removeprefix('schedule.')}"
            )
            if entry and entry.unique_id:
                keys.add(entry.unique_id)
            else:
                e_id = ent_reg.async_get_entity_id("schedule", "schedule", schedule_id)
                if e_id:
                    keys.add(e_id)
                    keys.add(e_id.removeprefix("schedule."))
        except Exception as err:  # noqa: BLE001 - safe under mocked hass
            _LOGGER.debug(
                "Could not resolve schedule registry aliases for %s: %s",
                schedule_id,
                err,
            )
        return keys

    def acquire_schedule_lock(self, schedule_id: str, duration: int = 300) -> None:
        """Acquire a temporary edit lock on a schedule for human editing."""
        exp = time.time() + duration
        for key in self._resolve_schedule_keys(schedule_id):
            self._schedule_locks[key] = exp

        schedule_key = schedule_id.removeprefix("schedule.")
        self._notify_schedule_lock_change()
        self.hass.bus.async_fire(
            "hvac_fusion_schedule_lock_acquired",
            {"schedule_id": schedule_key, "duration": duration},
        )

    def release_schedule_lock(self, schedule_id: str) -> None:
        """Release a human edit lock on a schedule."""
        for key in self._resolve_schedule_keys(schedule_id):
            self._schedule_locks.pop(key, None)

        schedule_key = schedule_id.removeprefix("schedule.")
        self._notify_schedule_lock_change()
        self.hass.bus.async_fire(
            "hvac_fusion_schedule_lock_released",
            {"schedule_id": schedule_key},
        )

    def is_schedule_locked(self, schedule_id: str) -> bool:
        """Check if a schedule is currently locked by a human editor."""
        now = time.time()
        for key in self._resolve_schedule_keys(schedule_id):
            exp = self._schedule_locks.get(key)
            if exp is not None:
                if now <= exp:
                    return True
                self._schedule_locks.pop(key, None)
        return False

    def _notify_schedule_lock_change(self) -> None:
        """Notify registered space entities to update their state attributes."""
        for entity in self.space_entities.values():
            if hasattr(entity, "async_write_ha_state"):
                entity.async_write_ha_state()

    # ------------------------------------------------------------------
    # Sensor Runtime Delegation (Outdoor Failover & Space Temp Synthesis)
    # ------------------------------------------------------------------

    @staticmethod
    def _classify_occupancy_sensor(
        entity_id: str,
        state: Any,
        explicit_kind: str | None = None,
    ) -> tuple[OccupancySensorKind, bool | None]:
        """Classify an occupancy sensor entity and its active state."""
        return SpaceAndOutdoorSensorRuntime.classify_occupancy_sensor(
            entity_id, state, explicit_kind=explicit_kind
        )

    def synthesize_space_temp(
        self,
        space_conf: dict[str, Any],
        *,
        outdoor_temp: float | None = _UNSET,
        now_utc: datetime | None = None,
        update_state: bool = False,
    ) -> SpaceTempSynthesis:
        """Synthesize a space's comfort & physical temperatures from its curated sensor pool."""
        return self._sensor_runtime.synthesize_space_temp(
            space_conf,
            outdoor_temp=outdoor_temp,
            now_utc=now_utc,
            update_state=update_state,
        )

    def get_space_temp_synthesis(
        self, space_conf: dict[str, Any]
    ) -> SpaceTempSynthesis:
        """Return the latest cached synthesis for a space, or evaluate read-only on demand."""
        return self._sensor_runtime.get_space_temp_synthesis(space_conf)

    def get_space_current_temp(self, space_conf: dict[str, Any]) -> float | None:
        """Return the synthesized comfort temperature (°F) for a space, or None."""
        return self._sensor_runtime.get_space_current_temp(space_conf)

    def get_space_window_open(self, space_conf: dict[str, Any]) -> bool:
        """Return True if the space's window/door sensor is open."""
        return self._sensor_runtime.get_space_window_open(space_conf)

    @property
    def outdoor_temperature_entities(self) -> list[str]:
        return self._sensor_runtime.outdoor_temperature_entities

    @property
    def outdoor_temp_source(self) -> OutdoorTempSource:
        return self._sensor_runtime.outdoor_temp_source

    @property
    def outdoor_temp_active_entity(self) -> str | None:
        return self._sensor_runtime.outdoor_temp_active_entity

    @property
    def outdoor_temp_age_minutes(self) -> float | None:
        return self._sensor_runtime.outdoor_temp_age_minutes

    def resolve_outdoor_temp(
        self,
        now_utc: datetime | None = None,
        *,
        update_state: bool = False,
    ) -> tuple[float | None, OutdoorTempSource, str | None]:
        return self._sensor_runtime.resolve_outdoor_temp(
            now_utc=now_utc, update_state=update_state
        )

    def get_outdoor_temp(self) -> float | None:
        return self._sensor_runtime.get_outdoor_temp()

    # ------------------------------------------------------------------
    # Cost Estimation & Boiler Call Timers
    # ------------------------------------------------------------------

    @staticmethod
    def _estimate_emitter_capacity_btu(
        emitter: Any,
        producer: Any,
        outdoor_temp: float,
        room_temp: float,
        load_btu: float,
        plan: Any | None,
        call_minutes: float = 0.0,
    ) -> float:
        return estimate_emitter_capacity_btu(
            emitter=emitter,
            producer=producer,
            outdoor_temp=outdoor_temp,
            room_temp=room_temp,
            load_btu=load_btu,
            plan=plan,
            call_minutes=call_minutes,
        )

    def _update_cost_estimates(
        self,
        plan: Any,
        outdoor_temp: float | None,
        space_conditions: dict[str, SpaceCondition],
        now_utc: datetime | None = None,
        physical_temps: dict[str, float] | None = None,
    ) -> None:
        """Gather HA entity telemetry and update pure-Python CostTracker."""
        if not self.topology or not self.coordinator or not self.tariffs:
            return
        if not self.topology.spaces:
            return

        now_ref = now_utc or dt_util.utcnow()
        space_disabled_for_heating: set[str] = set()
        emitter_heating_telemetry: dict[str, bool | None] = {}
        if outdoor_temp is not None:
            space_disabled_for_heating = {
                space.id
                for space in self.topology.spaces
                if (ent := self.space_entities.get(space.id)) is not None
                and getattr(ent, "hvac_mode", None) in (HVACMode.OFF, HVACMode.COOL)
            }
            for space in self.topology.spaces:
                for emitter in space.emitters:
                    ent_id = self.emitter_entity_map.get(emitter.id)
                    if not ent_id:
                        continue
                    st = self.hass.states.get(ent_id)
                    if not st or st.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                        continue
                    raw_action = st.attributes.get(ATTR_HVAC_ACTION)
                    if raw_action is not None and str(raw_action).strip() != "":
                        emitter_heating_telemetry[emitter.id] = str(
                            raw_action
                        ).lower() in (
                            HVACAction.HEATING,
                            HVACAction.PREHEATING,
                        )

        self._cost_tracker.update(
            topology=self.topology,
            coordinator=self.coordinator,
            tariffs=self.tariffs,
            plan=plan,
            outdoor_temp=outdoor_temp,
            space_conditions=space_conditions,
            now_utc=now_ref,
            control_enabled=self.control_enabled,
            boiler_call_minutes=self._get_boiler_call_minutes(now_ref),
            space_disabled_for_heating=space_disabled_for_heating,
            emitter_heating_telemetry=emitter_heating_telemetry,
            physical_temps=physical_temps,
        )

    def _get_boiler_call_minutes(self, now_utc: datetime) -> dict[str, float]:
        """Compute elapsed continuous call minutes per modulating boiler."""
        minutes: dict[str, float] = {}
        for p_id, start_dt in self._boiler_call_start_utc.items():
            elapsed = max(0.0, (now_utc - start_dt).total_seconds() / 60.0)
            minutes[p_id] = elapsed
        return minutes

    def _inspect_physical_boiler_telemetry(
        self, prod_id: str, now_utc: datetime
    ) -> tuple[bool, bool, datetime | None]:
        """Inspect mapped physical hydronic thermostat states for live heating telemetry."""
        if not self.topology:
            return False, False, None

        total_valid_entities = 0
        definitive_entities = 0
        phys_heating = False
        earliest_since: datetime | None = None
        max_seed_age_seconds = 7200.0
        seen_entity_ids: set[str] = set()

        for space in self.topology.get_spaces_for_producer(prod_id):
            for emitter in space.emitters:
                if not (
                    isinstance(emitter, HydronicEmitter)
                    and emitter.producer_id == prod_id
                ):
                    continue
                ent_id = self.emitter_entity_map.get(emitter.id)
                if not ent_id or ent_id in seen_entity_ids:
                    continue
                seen_entity_ids.add(ent_id)
                st = self.hass.states.get(ent_id)
                if not st or st.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                    continue

                total_valid_entities += 1
                raw_action = st.attributes.get(ATTR_HVAC_ACTION)
                if raw_action is not None and str(raw_action).strip() != "":
                    definitive_entities += 1
                    if str(raw_action).lower() in (
                        HVACAction.HEATING,
                        HVACAction.PREHEATING,
                    ):
                        phys_heating = True
                        lc = getattr(st, "last_changed", None)
                        if isinstance(lc, datetime):
                            lc_utc = (
                                dt_util.as_utc(lc)
                                if lc.tzinfo is not None
                                else lc.replace(tzinfo=now_utc.tzinfo)
                            )
                            age = (now_utc - lc_utc).total_seconds()
                            if 0.0 <= age <= max_seed_age_seconds and (
                                earliest_since is None or lc_utc < earliest_since
                            ):
                                earliest_since = lc_utc
                elif st.state == HVACMode.OFF:
                    definitive_entities += 1

        has_phys_telemetry = phys_heating or (
            total_valid_entities > 0 and definitive_entities == total_valid_entities
        )
        return has_phys_telemetry, phys_heating, earliest_since

    def _reconcile_boiler_call_timers_from_physical(
        self, now_utc: datetime
    ) -> dict[str, tuple[bool, bool]]:
        """Reconcile boiler call timers with live physical thermostat telemetry before evaluation."""
        telemetry: dict[str, tuple[bool, bool]] = {}
        if not self.topology:
            return telemetry

        for prod in self.topology.producers:
            if not isinstance(prod, ModulatingBoilerProducer):
                continue
            has_phys, phys_heating, earliest_since = (
                self._inspect_physical_boiler_telemetry(prod.id, now_utc)
            )
            telemetry[prod.id] = (has_phys, phys_heating)
            if has_phys:
                first_observation = prod.id not in self._boiler_phys_seen
                self._boiler_phys_seen.add(prod.id)
                if phys_heating:
                    if prod.id not in self._boiler_call_start_utc:
                        self._boiler_call_start_utc[prod.id] = (
                            earliest_since
                            if (first_observation and earliest_since is not None)
                            else now_utc
                        )
                else:
                    self._boiler_call_start_utc.pop(prod.id, None)
        return telemetry

    def _update_boiler_call_timers(
        self,
        plan: Any,
        now_utc: datetime,
        phys_telemetry: dict[str, tuple[bool, bool]] | None = None,
        outdoor_temp: float | None = None,
    ) -> None:
        """Update continuous boiler call start timestamps for boilers without live physical telemetry."""
        if not self.topology:
            return

        for prod in self.topology.producers:
            if not isinstance(prod, ModulatingBoilerProducer):
                continue
            p_dir = plan.producer_directives.get(prod.id) if plan else None
            has_phys, _phys_heating = (
                phys_telemetry.get(prod.id, (False, False))
                if phys_telemetry is not None
                else (False, False)
            )

            was_running = prod.id in self._boiler_call_start_utc
            if not has_phys:
                plan_heating = False
                if p_dir and p_dir.is_active and plan:
                    for space in self.topology.get_spaces_for_producer(prod.id):
                        s_dir = plan.space_directives.get(space.id)
                        if not s_dir or s_dir.action != HvacAction.HEATING:
                            continue
                        boiler_e_ids = {
                            em.id
                            for em in space.emitters
                            if isinstance(em, HydronicEmitter)
                            and em.producer_id == prod.id
                        }
                        if boiler_e_ids.intersection(s_dir.active_delivery_unit_ids):
                            plan_heating = True
                            break

                if plan_heating:
                    self._boiler_call_start_utc.setdefault(prod.id, now_utc)
                else:
                    self._boiler_call_start_utc.pop(prod.id, None)

            if prod.id not in self._boiler_call_start_utc and p_dir is not None:
                p_dir.boiler_call_minutes = 0.0
                if not has_phys and was_running and outdoor_temp is not None:
                    fresh = prod.estimate_hydronic_state(
                        active_emitters=None,
                        outdoor_temp_f=outdoor_temp,
                        call_minutes=0.0,
                        load_btu=None,
                    )
                    p_dir.estimated_supply_temp_f = fresh.supply_temp_f
                    p_dir.estimated_return_temp_f = fresh.return_temp_f
                    p_dir.estimated_efficiency = fresh.efficiency
                    p_dir.condensing_state = fresh.condensing_state
                    if plan and plan.diagnostics:
                        plan.diagnostics.boiler_supply_temps[prod.id] = (
                            fresh.supply_temp_f
                        )
                        plan.diagnostics.boiler_return_temps[prod.id] = (
                            fresh.return_temp_f
                        )
                        plan.diagnostics.boiler_efficiencies[prod.id] = fresh.efficiency
                        plan.diagnostics.boiler_condensing_states[prod.id] = (
                            fresh.condensing_state
                        )

    # ------------------------------------------------------------------
    # Evaluation Cycle & Actuation
    # ------------------------------------------------------------------

    async def async_evaluate(self, now: Any | None = None) -> None:
        """Run the coordination cycle and dispatch commands to physical thermostats."""
        if await self._async_refresh_profiles(force=False):
            self.topology = await self.hass.async_add_executor_job(self._build_topology)
            self.coordinator = DualFuelCoordinator(self.topology, CoordinatorConfig())

        now_utc = dt_util.utcnow()
        outdoor_temp, _source, _eid = self.resolve_outdoor_temp(
            now_utc=now_utc, update_state=True
        )
        self.tariffs = self.get_current_tariffs()

        phys_telemetry = self._reconcile_boiler_call_timers_from_physical(now_utc)

        space_conditions: dict[str, SpaceCondition] = {}
        physical_temps: dict[str, float] = {}
        for s_conf in self.spaces_config:
            s_id = s_conf[CONF_ID]
            synthesis = self.synthesize_space_temp(
                s_conf,
                outdoor_temp=outdoor_temp,
                now_utc=now_utc,
                update_state=True,
            )
            self._space_temp_syntheses[s_id] = synthesis
            curr_temp = synthesis.comfort_temp
            if curr_temp is None:
                _LOGGER.debug(
                    "Space %s: temperature sensor unavailable, skipping this cycle",
                    s_id,
                )
                continue
            if synthesis.physical_temp is not None:
                physical_temps[s_id] = synthesis.physical_temp
            window_open = self.get_space_window_open(s_conf)

            entity = self.space_entities.get(s_id)
            if entity:
                heat_to, cool_to = entity.get_comfort_bounds()
                recovery_mode = entity.get_recovery_mode(curr_temp)
            else:
                heat_to, cool_to = DEFAULT_HEAT_TO, DEFAULT_COOL_TO
                recovery_mode = RecoveryMode.AUTO

            space_conditions[s_id] = SpaceCondition(
                current_temp=curr_temp,
                comfort=ComfortRange(heat_to=heat_to, cool_to=cool_to),
                window_open=window_open,
                occupied=True,
                recovery_mode=recovery_mode,
                temp_confidence_range=(
                    synthesis.temp_confidence_range if synthesis.is_degraded else None
                ),
            )

        snapshot = SystemSnapshot(
            outdoor_temp=outdoor_temp,
            tariffs=self.tariffs,
            spaces=space_conditions,
            boiler_call_minutes=self._get_boiler_call_minutes(now_utc),
        )

        try:
            plan = self.coordinator.evaluate(snapshot)
            self.last_plan = plan
        except ZeroDivisionError as err:
            _LOGGER.warning(
                "Cannot evaluate crossover plan due to missing or zero tariffs: %s",
                err,
            )
            return

        self._update_boiler_call_timers(plan, now_utc, phys_telemetry, outdoor_temp)
        self._update_cost_estimates(
            plan,
            outdoor_temp,
            space_conditions,
            now_utc,
            physical_temps=physical_temps,
        )

        _LOGGER.debug(
            "Evaluate, outdoor %s, conditions %s, plan %s",
            str(outdoor_temp),
            str(space_conditions),
            str(plan),
        )

        await self._dispatch_subsidiary_commands(plan, not self.control_enabled)

        for s_id, entity in self.space_entities.items():
            s_dir = plan.space_directives.get(s_id)
            entity.update_from_directive(s_dir, plan.diagnostics)
            if getattr(entity, "hass", None) is not None:
                entity.async_write_ha_state()

        for sensor in self.sensor_entities:
            if getattr(sensor, "hass", None) is not None:
                sensor.async_write_ha_state()

    async def _dispatch_subsidiary_commands(self, plan: Any, dry_run: bool) -> None:
        """Actuate physical climate entities according to plan directives."""
        await async_dispatch_subsidiary_commands(self, plan, dry_run)

    # ------------------------------------------------------------------
    # Dynamic Presets, Schedule & Window Listeners
    # ------------------------------------------------------------------

    async def async_register_space_preset(
        self, target: str, preset_name: str, schedule_entity: str
    ) -> bool:
        """Dynamically attach a schedule-backed preset to a managed space."""
        if not preset_name or not schedule_entity:
            return False

        dynamic_presets: dict[str, dict[str, str]] = self.hass.data.setdefault(
            DOMAIN, {}
        ).setdefault("dynamic_presets", {})
        dynamic_presets.setdefault(target, {})[preset_name] = schedule_entity

        matched = False
        for space_id, climate_entity in self.space_entities.items():
            c_id = getattr(climate_entity, "entity_id", None)
            if target in (space_id, c_id):
                await climate_entity.async_register_preset(preset_name, schedule_entity)
                matched = True

        if matched and schedule_entity not in self.schedule_entities:
            self.schedule_entities.add(schedule_entity)
            from homeassistant.helpers.event import async_track_state_change_event

            self._dynamic_schedule_unsubs[schedule_entity] = (
                async_track_state_change_event(
                    self.hass, [schedule_entity], self.async_handle_schedule_change
                )
            )
        return matched

    async def async_unregister_space_preset(
        self, target: str, preset_name: str
    ) -> bool:
        """Dynamically detach a schedule-backed preset from a managed space."""
        if not preset_name:
            return False

        matched = False
        removed_schedules: set[str] = set()
        keys_to_clean: set[str] = {target}
        for space_id, climate_entity in self.space_entities.items():
            c_id = getattr(climate_entity, "entity_id", None)
            if target in (space_id, c_id):
                keys_to_clean.add(space_id)
                if c_id:
                    keys_to_clean.add(c_id)
                removed = await climate_entity.async_unregister_preset(preset_name)
                if removed is not None:
                    matched = True
                    removed_schedules.add(removed)

        dynamic_presets: dict[str, dict[str, str]] = self.hass.data.get(DOMAIN, {}).get(
            "dynamic_presets", {}
        )
        for key in keys_to_clean:
            if key in dynamic_presets:
                dynamic_presets[key].pop(preset_name, None)
                if not dynamic_presets[key]:
                    dynamic_presets.pop(key, None)

        for sched_eid in removed_schedules:
            still_used = any(
                sched_eid in getattr(ent, "_presets", {}).values()
                for ent in self.space_entities.values()
            )
            if not still_used:
                self.schedule_entities.discard(sched_eid)
                if unsub := self._dynamic_schedule_unsubs.pop(sched_eid, None):
                    unsub()

        return matched

    async def async_handle_schedule_change(self, event: Any) -> None:
        """Handle schedule block transitions."""
        entity_id = event.data.get(ATTR_ENTITY_ID)
        for entity in self.space_entities.values():
            if getattr(entity, "active_schedule_entity", None) == entity_id:
                await entity.async_update_from_schedule()
        await self.async_evaluate()

    @property
    def window_sensor_entities(self) -> list[str]:
        """Return deduplicated list of configured window/door sensor entity IDs."""
        sensors: list[str] = []
        seen: set[str] = set()
        for space_conf in self.conf.get(CONF_SPACES, []):
            if not isinstance(space_conf, dict):
                continue
            eid = space_conf.get(CONF_WINDOW_SENSOR)
            if isinstance(eid, str) and eid and eid not in seen:
                seen.add(eid)
                sensors.append(eid)
        return sensors

    async def async_handle_window_sensor_change(self, event: Any) -> None:
        """Trigger immediate re-evaluation when a window/door sensor opens or closes."""
        old_state = event.data.get("old_state")
        new_state = event.data.get("new_state")
        if new_state is None:
            return
        new_val = str(new_state.state).lower()
        old_val = str(old_state.state).lower() if old_state is not None else ""
        if new_val not in (STATE_ON, STATE_OFF) or new_val == old_val:
            return
        await self.async_evaluate()


def get_manager(hass: HomeAssistant) -> HvacFusionManager | None:
    """Retrieve the active HvacFusionManager instance."""
    data = hass.data.get(DOMAIN)
    if isinstance(data, HvacFusionManager):
        return data
    if isinstance(data, dict):
        if "manager" in data and isinstance(data["manager"], HvacFusionManager):
            return data["manager"]
        for val in data.values():
            if isinstance(val, HvacFusionManager):
                return val
    return None


def async_register_services(hass: HomeAssistant) -> None:
    """Register hvac_fusion integration services."""
    _register_services_impl(hass, get_manager)


async def async_setup(hass: HomeAssistant, config: dict[str, Any]) -> bool:
    """Set up the HVAC Fusion integration from YAML configuration."""
    from .frontend_loader import async_register_frontend

    await async_register_frontend(hass)

    if DOMAIN not in config:
        return True

    conf = config[DOMAIN]
    manager = HvacFusionManager(hass, conf)
    await manager.async_init()

    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN]["manager"] = manager

    hass.async_create_task(
        discovery.async_load_platform(hass, Platform.CLIMATE, DOMAIN, {}, config)
    )
    hass.async_create_task(
        discovery.async_load_platform(hass, Platform.SENSOR, DOMAIN, {}, config)
    )

    if manager.schedule_entities:
        from homeassistant.helpers.event import async_track_state_change_event

        async_track_state_change_event(
            hass, list(manager.schedule_entities), manager.async_handle_schedule_change
        )

    async def _on_started(_event: Any) -> None:
        await manager.async_evaluate()

    hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STARTED, _on_started)

    interval_minutes = conf.get(
        CONF_EVALUATION_INTERVAL_MINUTES, DEFAULT_EVALUATION_INTERVAL_MINUTES
    )
    async_track_time_interval(
        hass, manager.async_evaluate, timedelta(minutes=interval_minutes)
    )

    async def handle_get_report(call: ServiceCall) -> ServiceResponse:
        resp = {"directives": "", "diagnostics": ""}
        manager = get_manager(hass)
        if not manager or not manager.last_plan:
            return resp
        plan = manager.last_plan
        topology = manager.topology

        if topology.spaces:
            spaces = []
            for space in topology.spaces:
                s_id = space.id
                s_dir = plan.space_directives[s_id]

                target_str = "Off"
                if s_dir.target_temp is not None:
                    target_str = f"{s_dir.target_temp:.1f} °F"

                action_str = s_dir.action.value
                active_unit = (
                    ", ".join([u_id for u_id in s_dir.active_delivery_unit_ids])
                    or "None"
                )
                active_unit = active_unit.replace(s_id, "")

                space_plan = f"{s_id}: {action_str} to {target_str} via {active_unit}"
                spaces.append(space_plan)
            resp["dir"] = "; ".join(spaces)
        if plan.diagnostics:
            phase = plan.diagnostics.system_phase.value
            crossover = round(plan.diagnostics.economic_crossover_temp, 2)
            xp = plan.diagnostics.explanations
            explanations = "; ".join(xp) if xp else ""
            resp["diag"] = f"Phase: {phase} Xover: {crossover}: {explanations}"
        return resp

    hass.services.async_register(
        DOMAIN,
        "get_report",
        handle_get_report,
        supports_response=SupportsResponse.ONLY,
    )
    async_register_services(hass)
    return True


async def async_setup_entry(
    hass: HomeAssistant, entry: config_entries.ConfigEntry
) -> bool:
    """Set up HVAC Fusion from a config entry."""
    from .frontend_loader import async_register_frontend

    await async_register_frontend(hass)

    conf = dict(entry.data)
    conf.update(entry.options)

    manager = HvacFusionManager(hass, conf, entry_id=entry.entry_id)
    await manager.async_init()
    async_register_services(hass)

    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][entry.entry_id] = manager
    hass.data[DOMAIN]["manager"] = manager

    await hass.config_entries.async_forward_entry_setups(entry, [Platform.SENSOR])

    if manager.topology and manager.topology.spaces:
        await hass.config_entries.async_forward_entry_setups(entry, [Platform.CLIMATE])

        for target, presets in list(
            hass.data[DOMAIN].get("dynamic_presets", {}).items()
        ):
            for preset_name, schedule_entity in list(presets.items()):
                await manager.async_register_space_preset(
                    target, preset_name, schedule_entity
                )

    if manager.schedule_entities:
        from homeassistant.helpers.event import async_track_state_change_event

        entry.async_on_unload(
            async_track_state_change_event(
                hass,
                list(manager.schedule_entities),
                manager.async_handle_schedule_change,
            )
        )

    if manager.window_sensor_entities:
        from homeassistant.helpers.event import async_track_state_change_event

        entry.async_on_unload(
            async_track_state_change_event(
                hass,
                manager.window_sensor_entities,
                manager.async_handle_window_sensor_change,
            )
        )

    interval_minutes = conf.get(
        CONF_EVALUATION_INTERVAL_MINUTES, DEFAULT_EVALUATION_INTERVAL_MINUTES
    )
    entry.async_on_unload(
        async_track_time_interval(
            hass, manager.async_evaluate, timedelta(minutes=interval_minutes)
        )
    )

    unsub_started: Callable[[], None] | None = None

    async def _on_started(_event: Any) -> None:
        nonlocal unsub_started
        unsub_started = None
        await manager.async_evaluate()

    if hass.is_running:
        await manager.async_evaluate()
    else:
        unsub_started = hass.bus.async_listen_once(
            EVENT_HOMEASSISTANT_STARTED, _on_started
        )

        def _cleanup_started_listener() -> None:
            nonlocal unsub_started
            if unsub_started is not None:
                cb = unsub_started
                unsub_started = None
                cb()

        entry.async_on_unload(_cleanup_started_listener)

    return True


async def async_unload_entry(
    hass: HomeAssistant, entry: config_entries.ConfigEntry
) -> bool:
    """Unload a config entry."""
    manager = hass.data.get(DOMAIN, {}).get(entry.entry_id)
    unload_platforms = [Platform.SENSOR]
    if Platform.CLIMATE in getattr(entry, "loaded_platforms", set()) or (
        manager and manager.topology and manager.topology.spaces
    ):
        unload_platforms.append(Platform.CLIMATE)

    unload_ok = await hass.config_entries.async_unload_platforms(
        entry, unload_platforms
    )
    if unload_ok and DOMAIN in hass.data:
        if manager is not None:
            for unsub in getattr(manager, "_dynamic_schedule_unsubs", {}).values():
                unsub()
            if hasattr(manager, "_dynamic_schedule_unsubs"):
                manager._dynamic_schedule_unsubs.clear()
        hass.data[DOMAIN].pop(entry.entry_id, None)
        hass.data[DOMAIN].pop("manager", None)
    return unload_ok
