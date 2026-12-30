"""Home Assistant Custom Component for HVAC Fusion Coordination."""

from __future__ import annotations

import logging
import math
import time
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

import homeassistant.helpers.config_validation as cv
from homeassistant import config_entries
from homeassistant.components.climate import ATTR_HVAC_ACTION, HVACAction, HVACMode
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_ID,
    EVENT_HOMEASSISTANT_STARTED,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    Platform,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.util import dt as dt_util
from hvac_crossover import (
    ComfortRange,
    CoordinatorConfig,
    DualFuelCoordinator,
    FuelType,
    HvacAction,
    HvacMode,
    ProducerType,
    RecoveryMode,
    SpaceCondition,
    SystemSnapshot,
    SystemTopology,
    TariffSchedule,
)

from .boiler_tracker import BoilerCallTracker
from .const import (
    CONF_CDD_BASE_TEMP_F,
    CONF_CONTROL_ENABLED,
    CONF_CYCLING_BAND,
    CONF_ELECTRIC_COST_PER_KWH,
    CONF_ELECTRIC_RATE_SENSOR,
    CONF_EVALUATION_INTERVAL_MINUTES,
    CONF_FREEZE_PROTECTION_TEMP_F,
    CONF_GAS_COST_PER_THERM,
    CONF_GAS_RATE_SENSOR,
    CONF_HDD_BASE_TEMP_F,
    CONF_HEAT_PUMP_SAFETY_BAND_F,
    CONF_MAX_COMFORT_BOOST_F,
    CONF_MAX_OVERRIDE_SPACE_DRIFT_F,
    CONF_OIL_COST_PER_GAL,
    CONF_OIL_RATE_SENSOR,
    CONF_PRESETS,
    CONF_PRODUCERS,
    CONF_PROFILE,
    CONF_PROFILES_BASE_URL,
    CONF_PROPANE_COST_PER_GAL,
    CONF_PROPANE_RATE_SENSOR,
    CONF_SPACES,
    CONF_TARIFFS,
    CONF_WINDOW_SENSOR,
    DEFAULT_CDD_BASE_TEMP_F,
    DEFAULT_COOL_TO,
    DEFAULT_CYCLING_BAND,
    DEFAULT_EVALUATION_INTERVAL_MINUTES,
    DEFAULT_FREEZE_PROTECTION_TEMP_F,
    DEFAULT_HDD_BASE_TEMP_F,
    DEFAULT_HEAT_PUMP_SAFETY_BAND_F,
    DEFAULT_HEAT_TO,
    DEFAULT_MAX_COMFORT_BOOST_F,
    DEFAULT_MAX_OVERRIDE_SPACE_DRIFT_F,
    DEFAULT_PROFILES_BASE_URL,
    DOMAIN,
    MAX_CDD_BASE_TEMP_F,
    MAX_COMFORT_BOOST_LIMIT_F,
    MAX_FREEZE_PROTECTION_TEMP_F,
    MAX_HDD_BASE_TEMP_F,
    MAX_OVERRIDE_SPACE_DRIFT_LIMIT_F,
    MIN_CDD_BASE_TEMP_F,
    MIN_FREEZE_PROTECTION_TEMP_F,
    MIN_HDD_BASE_TEMP_F,
    PROFILE_REVALIDATE_INTERVAL_SECONDS,
    OccupancySensorKind,
    OutdoorTempSource,
)
from .cost_tracker import CostTracker, DegreeDayTracker, estimate_emitter_capacity_btu
from .dispatcher import async_dispatch_subsidiary_commands
from .profile_store import async_ensure_profiles, resolve_profile_path
from .sensor_runtime import _UNSET, SpaceAndOutdoorSensorRuntime
from .sensor_synthesis import SpaceTempSynthesis
from .services import async_register_services as _register_services_impl
from .topology_builder import build_topology, safe_float

_LOGGER = logging.getLogger(__name__)

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


class HvacFusionManager:
    """Manages coordinator lifecycle, sensor synthesis, cost tracking, and actuation."""

    MINI_SPLIT_OVERSHOOT_OFF_F = 2.0
    MINI_SPLIT_OVERSHOOT_REARM_F = 1.0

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
        raw_max_drift = safe_float(
            conf.get(CONF_MAX_OVERRIDE_SPACE_DRIFT_F),
            DEFAULT_MAX_OVERRIDE_SPACE_DRIFT_F,
            CONF_MAX_OVERRIDE_SPACE_DRIFT_F,
        )
        self.max_override_space_drift_f: float = (
            max(0.0, min(MAX_OVERRIDE_SPACE_DRIFT_LIMIT_F, raw_max_drift))
            if raw_max_drift is not None and math.isfinite(raw_max_drift)
            else DEFAULT_MAX_OVERRIDE_SPACE_DRIFT_F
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

        raw_hdd_base = safe_float(
            conf.get(CONF_HDD_BASE_TEMP_F),
            DEFAULT_HDD_BASE_TEMP_F,
            CONF_HDD_BASE_TEMP_F,
        )
        self.hdd_base_temp_f: float = (
            max(MIN_HDD_BASE_TEMP_F, min(MAX_HDD_BASE_TEMP_F, raw_hdd_base))
            if raw_hdd_base is not None and math.isfinite(raw_hdd_base)
            else DEFAULT_HDD_BASE_TEMP_F
        )
        raw_cdd_base = safe_float(
            conf.get(CONF_CDD_BASE_TEMP_F),
            DEFAULT_CDD_BASE_TEMP_F,
            CONF_CDD_BASE_TEMP_F,
        )
        self.cdd_base_temp_f: float = (
            max(MIN_CDD_BASE_TEMP_F, min(MAX_CDD_BASE_TEMP_F, raw_cdd_base))
            if raw_cdd_base is not None and math.isfinite(raw_cdd_base)
            else DEFAULT_CDD_BASE_TEMP_F
        )
        # Composed subsystem engines
        self._boiler_tracker = BoilerCallTracker(hass)
        self._cost_tracker = CostTracker()
        self._degree_day_tracker = DegreeDayTracker(
            hdd_base_temp_f=self.hdd_base_temp_f,
            cdd_base_temp_f=self.cdd_base_temp_f,
        )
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
    def _boiler_call_start_utc(self) -> dict[str, datetime]:
        return self._boiler_tracker.call_start_utc

    @_boiler_call_start_utc.setter
    def _boiler_call_start_utc(self, value: dict[str, datetime]) -> None:
        self._boiler_tracker.call_start_utc = value

    @property
    def _boiler_phys_seen(self) -> set[str]:
        return self._boiler_tracker.phys_seen

    @_boiler_phys_seen.setter
    def _boiler_phys_seen(self, value: set[str]) -> None:
        self._boiler_tracker.phys_seen = value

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
    def cumulative_weather_baseline_cost(self) -> float:
        return self._cost_tracker.cumulative_weather_baseline_cost

    @cumulative_weather_baseline_cost.setter
    def cumulative_weather_baseline_cost(self, value: float) -> None:
        self._cost_tracker.cumulative_weather_baseline_cost = value

    @property
    def cumulative_schedule_savings(self) -> float:
        return self._cost_tracker.cumulative_schedule_savings

    @cumulative_schedule_savings.setter
    def cumulative_schedule_savings(self, value: float) -> None:
        self._cost_tracker.cumulative_schedule_savings = value

    @property
    def cumulative_space_cost(self) -> dict[str, float]:
        return self._cost_tracker.cumulative_space_cost

    @property
    def cumulative_space_weather_baseline_cost(self) -> dict[str, float]:
        return self._cost_tracker.cumulative_space_weather_baseline_cost

    @property
    def cumulative_space_schedule_savings(self) -> dict[str, float]:
        return self._cost_tracker.cumulative_space_schedule_savings

    @property
    def degree_days(self) -> DegreeDayTracker:
        """Pure-Python continuous HDD/CDD tracker."""
        return self._degree_day_tracker

    @property
    def degree_days_summary(self) -> dict[str, Any]:
        """Return JSON-serializable HDD/CDD summary for diagnostics & MCP."""
        return self._degree_day_tracker.to_summary_dict()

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

    def _get_primary_boiler_diag(self, attr_name: str) -> Any | None:
        """Return a per-boiler diagnostic value for the primary boiler (or first available)."""
        if not self.last_plan or not self.last_plan.diagnostics:
            return None
        mapping = getattr(self.last_plan.diagnostics, attr_name, None)
        if not mapping:
            return None
        primary = self.primary_boiler
        if primary and primary.id in mapping:
            return mapping[primary.id]
        return next(iter(mapping.values()))

    @property
    def estimated_boiler_supply_temp_f(self) -> float | None:
        """Estimated supply water temperature for the primary boiler."""
        return self._get_primary_boiler_diag("boiler_supply_temps")

    @property
    def estimated_boiler_return_temp_f(self) -> float | None:
        """Estimated return water temperature for the primary boiler."""
        return self._get_primary_boiler_diag("boiler_return_temps")

    @property
    def estimated_boiler_efficiency(self) -> float | None:
        """Estimated in-situ efficiency for the primary boiler."""
        return self._get_primary_boiler_diag("boiler_efficiencies")

    @property
    def boiler_condensing_state(self) -> str | None:
        """Condensing operational state (condensing, marginal, dry)."""
        raw = self._get_primary_boiler_diag("boiler_condensing_states")
        if raw is None:
            return None
        return raw.value if hasattr(raw, "value") else str(raw)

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

    def _build_coordinator_config(self) -> CoordinatorConfig:
        """Build CoordinatorConfig from current integration options."""
        safety_band = safe_float(
            self.conf.get(CONF_HEAT_PUMP_SAFETY_BAND_F),
            DEFAULT_HEAT_PUMP_SAFETY_BAND_F,
            CONF_HEAT_PUMP_SAFETY_BAND_F,
        )
        eff_safety = (
            max(0.0, safety_band)
            if safety_band is not None
            else DEFAULT_HEAT_PUMP_SAFETY_BAND_F
        )
        raw_fp = safe_float(
            self.conf.get(CONF_FREEZE_PROTECTION_TEMP_F),
            DEFAULT_FREEZE_PROTECTION_TEMP_F,
            CONF_FREEZE_PROTECTION_TEMP_F,
        )
        if raw_fp is None:
            eff_fp: float | None = DEFAULT_FREEZE_PROTECTION_TEMP_F
        elif raw_fp <= MIN_FREEZE_PROTECTION_TEMP_F:
            eff_fp = None
        else:
            eff_fp = min(MAX_FREEZE_PROTECTION_TEMP_F, raw_fp)
        return CoordinatorConfig(
            heat_pump_min_temp_safety_band_f=eff_safety,
            freeze_protection_temp_f=eff_fp,
        )

    async def async_init(self) -> None:
        """Asynchronously load topology profiles and build coordinator."""
        await self._async_refresh_profiles(force=True)
        self.topology = await self.hass.async_add_executor_job(self._build_topology)
        self.tariffs = self.get_current_tariffs()
        self.coordinator = DualFuelCoordinator(
            self.topology, self._build_coordinator_config()
        )

    def _build_topology(self) -> SystemTopology:
        """Build SystemTopology via pure-Python topology_builder and refresh emitter maps."""
        built = build_topology(
            self.conf,
            self.spaces_config,
            lambda profile_name: resolve_profile_path(profile_name, self.hass),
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
        exp = time.monotonic() + duration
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
        now = time.monotonic()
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

    def get_space_room_metadata(
        self, space_conf: dict[str, Any]
    ) -> tuple[set[str], set[str]]:
        """Return `(valid_room_ids, standby_room_ids)` configured for a space."""
        return self._sensor_runtime.get_space_room_metadata(space_conf)

    def synthesize_space_temp(
        self,
        space_conf: dict[str, Any],
        *,
        outdoor_temp: float | None = _UNSET,
        now_utc: datetime | None = None,
        update_state: bool = False,
    ) -> SpaceTempSynthesis:
        """Synthesize a space's comfort & physical temperatures from its curated sensor pool."""
        s_id = space_conf.get(CONF_ID)
        entity = self.space_entities.get(s_id) if isinstance(s_id, str) else None
        active_overrides: tuple[Any, ...] = ()
        heat_to: float | None = None
        cool_to: float | None = None
        if entity is not None:
            if hasattr(entity, "get_active_room_overrides"):
                active_overrides = entity.get_active_room_overrides(now_utc=now_utc)
            if hasattr(entity, "get_comfort_bounds"):
                heat_to, cool_to = entity.get_comfort_bounds()
        syn = self._sensor_runtime.synthesize_space_temp(
            space_conf,
            outdoor_temp=outdoor_temp,
            now_utc=now_utc,
            update_state=update_state,
            room_overrides=active_overrides,
            heat_to=heat_to,
            cool_to=cool_to,
            max_override_space_drift_f=self.max_override_space_drift_f,
        )
        if (
            update_state
            and entity is not None
            and hasattr(entity, "record_deadband_clip_note")
        ):
            entity.record_deadband_clip_note(syn.deadband_clip_note, now_utc=now_utc)
        return syn

    def get_space_temp_synthesis(
        self, space_conf: dict[str, Any]
    ) -> SpaceTempSynthesis:
        """Return the latest cached synthesis for a space, or evaluate read-only on demand."""
        s_id = space_conf.get(CONF_ID)
        if isinstance(s_id, str) and s_id in self._space_temp_syntheses:
            return self._space_temp_syntheses[s_id]
        return self.synthesize_space_temp(space_conf, update_state=False)

    def get_space_current_temp(self, space_conf: dict[str, Any]) -> float | None:
        """Return the synthesized comfort temperature (°F) for a space, or None."""
        return self.synthesize_space_temp(space_conf, update_state=False).comfort_temp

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
                and not (
                    plan is not None
                    and (sd := plan.space_directives.get(space.id)) is not None
                    and sd.hvac_mode == HvacMode.HEAT
                    and sd.action == HvacAction.HEATING
                )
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
            plan=plan,
            outdoor_temp=outdoor_temp,
            space_conditions=space_conditions,
            now_utc=now_ref,
            control_enabled=self.control_enabled,
            space_disabled_for_heating=space_disabled_for_heating,
            emitter_heating_telemetry=emitter_heating_telemetry,
            physical_temps=physical_temps,
            tariffs=self.tariffs,
            hdd_base_temp_f=self.hdd_base_temp_f,
        )

    def _get_boiler_call_minutes(self, now_utc: datetime) -> dict[str, float]:
        """Compute elapsed continuous call minutes per modulating boiler."""
        return self._boiler_tracker.get_call_minutes(now_utc)

    def _reconcile_boiler_call_timers_from_physical(
        self, now_utc: datetime
    ) -> dict[str, tuple[bool, bool]]:
        """Reconcile boiler call timers with live physical thermostat telemetry."""
        return self._boiler_tracker.reconcile_from_physical(
            self.topology, self.emitter_entity_map, now_utc
        )

    def _update_boiler_call_timers(
        self,
        plan: Any,
        now_utc: datetime,
        phys_telemetry: dict[str, tuple[bool, bool]] | None = None,
        outdoor_temp: float | None = None,
    ) -> None:
        """Update boiler call timers from dispatch plan when physical telemetry is absent."""
        self._boiler_tracker.update_from_plan(
            self.topology,
            plan,
            now_utc,
            phys_telemetry=phys_telemetry,
            outdoor_temp=outdoor_temp,
        )

    # ------------------------------------------------------------------
    # Evaluation Cycle & Actuation
    # ------------------------------------------------------------------

    async def async_evaluate(self, now: Any | None = None) -> None:
        """Run the coordination cycle and dispatch commands to physical thermostats."""
        if await self._async_refresh_profiles(force=False):
            self.topology = await self.hass.async_add_executor_job(self._build_topology)
            self.coordinator = DualFuelCoordinator(
                self.topology, self._build_coordinator_config()
            )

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

        self._degree_day_tracker.update(
            outdoor_temp=outdoor_temp,
            now_utc=now_utc,
            local_day=dt_util.as_local(now_utc).date(),
            topology=self.topology,
            physical_temps=physical_temps,
            hdd_base_temp_f=self.hdd_base_temp_f,
            cdd_base_temp_f=self.cdd_base_temp_f,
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
            for sensor in self.sensor_entities:
                if getattr(sensor, "hass", None) is not None:
                    sensor.async_write_ha_state()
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
        for space_conf in self.spaces_config:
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
    """Register HVAC Fusion frontend assets on startup (config-entry only)."""
    from .frontend_loader import async_register_frontend

    await async_register_frontend(hass)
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
