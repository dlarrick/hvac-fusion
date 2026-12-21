"""Home Assistant Custom Component for HVAC Fusion Coordination."""

from __future__ import annotations

import logging
import math
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.components.binary_sensor import BinarySensorDeviceClass
from homeassistant.components.climate import (
    ATTR_CURRENT_TEMPERATURE,
    HVACAction,
    HVACMode,
)
from homeassistant.components.media_player import MediaPlayerState
from homeassistant.const import (
    ATTR_DEVICE_CLASS,
    ATTR_FRIENDLY_NAME,
    CONF_ENTITY_ID,
    CONF_ID,
    CONF_NAME,
    CONF_UNIQUE_ID,
    ENTITY_MATCH_ALL,
    EVENT_HOMEASSISTANT_STARTED,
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
from homeassistant.helpers import area_registry as ar
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import discovery
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.service import async_extract_entity_ids
from homeassistant.util import dt as dt_util
from hvac_crossover import (
    AtmosphericBoilerProducer,
    BoilerResetMode,
    ComfortRange,
    CoordinatorConfig,
    DualFuelCoordinator,
    EmitterType,
    FuelType,
    FurnaceProducer,
    FurnaceRegister,
    HvacAction,
    HvacMode,
    HydronicElement,
    HydronicEmitter,
    InverterHeatPumpProducer,
    MiniSplitHead,
    ModulatingBoilerProducer,
    ProducerProfileFactory,
    RecoveryMode,
    SharedBoilerRole,
    Space,
    SpaceCondition,
    SteamBoilerProducer,
    SystemSnapshot,
    SystemTopology,
    TariffSchedule,
)

from .const import (
    CONF_BASE_WEIGHT,
    CONF_CEILING_HEIGHT,
    CONF_CONTROL_ENABLED,
    CONF_CYCLING_BAND,
    CONF_DEMAND_RAMP_BASE_TEMP_F,
    CONF_DEMAND_RAMP_MAX_TEMP_F,
    CONF_DEMAND_RAMP_RATE_F_PER_MIN,
    CONF_DESIGN_GPM,
    CONF_ELECTRIC_COST_PER_KWH,
    CONF_ELECTRIC_RATE_SENSOR,
    CONF_EMITTERS,
    CONF_ENVELOPE_SCORE,
    CONF_EVALUATION_INTERVAL_MINUTES,
    CONF_FLOOR_AREA,
    CONF_FUEL_TYPE,
    CONF_GAS_COST_PER_THERM,
    CONF_GAS_RATE_SENSOR,
    CONF_HAS_OUTDOOR_RESET,
    CONF_HYDRONIC_ELEMENTS,
    CONF_HYDRONIC_TYPE,
    CONF_LOAD_FACTOR,
    CONF_MIN_FIRE_BTU,
    CONF_NOMINAL_BTU,
    CONF_OCCUPANCY_SENSORS,
    CONF_OFFSET,
    CONF_OIL_COST_PER_GAL,
    CONF_OIL_RATE_SENSOR,
    CONF_OUTDOOR_TEMPERATURE_ENTITY,
    CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES,
    CONF_PRESETS,
    CONF_PRIMARY_FLOW_GPM,
    CONF_PRIORITY,
    CONF_PRODUCER,
    CONF_PRODUCERS,
    CONF_PROFILE,
    CONF_PROFILES_BASE_URL,
    CONF_PROPANE_COST_PER_GAL,
    CONF_PROPANE_RATE_SENSOR,
    CONF_RATED_AFUE,
    CONF_RESET_MODE,
    CONF_ROOM_ID,
    CONF_SENSOR_KIND,
    CONF_SENSOR_OFFSET_F,
    CONF_SHARED_BOILER_ROLE,
    CONF_SOLAR_EXPORT_ENTITY,
    CONF_SPACES,
    CONF_TARIFFS,
    CONF_TEMP_SENSOR,
    CONF_TEMP_SENSORS,
    CONF_THERMAL_MASS,
    CONF_TYPE,
    CONF_WINDOW_SENSOR,
    CONF_ZONE_ID,
    DEFAULT_BOILER_PRIMARY_FLOW_GPM,
    DEFAULT_COOL_TO,
    DEFAULT_CYCLING_BAND,
    DEFAULT_DEMAND_RAMP_BASE_TEMP_F,
    DEFAULT_DEMAND_RAMP_MAX_TEMP_F,
    DEFAULT_DEMAND_RAMP_RATE_F_PER_MIN,
    DEFAULT_ENVELOPE_SCORE,
    DEFAULT_EVALUATION_INTERVAL_MINUTES,
    DEFAULT_HEAT_TO,
    DEFAULT_PROFILES_BASE_URL,
    DEFAULT_RAPID_RECOVERY_DURATION_MINUTES,
    DEFAULT_THERMAL_MASS,
    DOMAIN,
    EMITTER_OFF_COAST_DURATION,
    OCCUPANCY_DECAY_DURATION,
    OUTDOOR_TEMP_READING_TTL,
    OUTDOOR_TEMP_REPAIR_THRESHOLD,
    OUTDOOR_TEMP_STALE_AFTER,
    OUTDOOR_TEMP_UNAVAILABLE_ISSUE_ID,
    PROFILE_REVALIDATE_INTERVAL_SECONDS,
    DispatchEfficiencyStatus,
    EmitterConfigType,
    OccupancySensorKind,
    OutdoorTempSource,
    TempSensorKind,
)
from .profile_store import async_ensure_profiles, resolve_profile_path
from .sensor_synthesis import (
    OccupancySensorReading,
    SpaceTempSynthesis,
    TempSensorReading,
    synthesize_space_temperature,
)

_LOGGER = logging.getLogger(__name__)
_UNSET: Any = object()
_STARTUP_OCCUPANCY_AMBIGUITY_WINDOW = timedelta(seconds=60)


def _safe_float(val: Any, default: float | None, label: str) -> float | None:
    """Safely coerce a config value to float, logging a warning on malformed input."""
    if val is None:
        return default
    try:
        return float(val)
    except (ValueError, TypeError):
        _LOGGER.warning(
            "Invalid numeric value for %s (%r); using default %s",
            label,
            val,
            default,
        )
        return default


PLATFORMS = [Platform.CLIMATE, Platform.SENSOR]

EMITTER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_TYPE): vol.In(["mini_split", "hydronic", "furnace"]),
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
        vol.Optional(CONF_SHARED_BOILER_ROLE, default="independent"): vol.In(
            ["independent", "primary", "secondary"]
        ),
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
                                    [
                                        "natural_gas",
                                        "propane",
                                        "lp",
                                        "oil",
                                        "electricity",
                                    ]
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
                    CONF_EVALUATION_INTERVAL_MINUTES,
                    default=DEFAULT_EVALUATION_INTERVAL_MINUTES,
                ): cv.positive_int,
            }
        )
    },
    extra=vol.ALLOW_EXTRA,
)


def _resolve_profile_path(profile_str: str, hass: HomeAssistant | None = None) -> str:
    """Finds profile JSON in installed hvac_crossover, local cache, or user path."""
    return resolve_profile_path(profile_str, hass)


class HvacFusionManager:
    """Manages coordinator lifecycle, sensor polling, and thermostat actuation."""

    def __init__(
        self,
        hass: HomeAssistant,
        conf: dict[str, Any],
        entry_id: str | None = None,
    ) -> None:
        self.hass = hass
        self.conf = conf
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
        self._cycling_state: dict[str, bool] = {}
        self._cycling_logged: set[str] = set()
        self._overshoot_standby: set[str] = set()

        self.topology: SystemTopology | None = None
        self.tariffs: TariffSchedule | None = None
        self.coordinator: DualFuelCoordinator | None = None

        # Collect schedule entities from configured presets
        self.schedule_entities: set[str] = set()
        for s_conf in self.spaces_config:
            for sched_id in s_conf.get(CONF_PRESETS, {}).values():
                self.schedule_entities.add(sched_id)

        self._schedule_locks: dict[str, float] = {}
        self._dynamic_schedule_unsubs: dict[str, Any] = {}

        self.cost_estimates: dict[str, Any] = {
            "chosen_cost_per_hr": None,
            "optimal_cost_per_hr": None,
            "comfort_overhead_cost_per_hr": None,
            "fossil_fuel_baseline_cost_per_hr": None,
            "heat_pump_baseline_cost_per_hr": None,
            "savings_vs_fossil_fuel_per_hr": None,
            "savings_vs_heat_pump_per_hr": None,
            "gross_savings_vs_fossil_fuel_per_hr": None,
            "gross_savings_vs_heat_pump_per_hr": None,
            "total_heat_loss_btu_per_hr": None,
            "dispatch_status": DispatchEfficiencyStatus.OPTIMIZED.value,
            "dispatch_overhead_reason": None,
        }
        self.cumulative_estimated_cost: float = 0.0
        self.cumulative_optimal_heating_cost: float = 0.0
        self.cumulative_comfort_overhead_cost: float = 0.0
        self.cumulative_fossil_fuel_baseline_cost: float = 0.0
        self.cumulative_heat_pump_baseline_cost: float = 0.0
        self.cumulative_savings_vs_fossil_fuel: float = 0.0
        self.cumulative_savings_vs_heat_pump: float = 0.0
        self.cumulative_gross_savings_vs_fossil_fuel: float = 0.0
        self.cumulative_gross_savings_vs_heat_pump: float = 0.0
        self._last_cost_eval_utc: datetime | None = None
        self._space_mass_temps: dict[str, float] = {}
        self._last_heating_call_utc: dict[str, datetime] = {}
        self._last_profile_check: datetime | None = None
        self._boiler_call_start_utc: dict[str, datetime] = {}
        self._boiler_phys_seen: set[str] = set()
        self._last_outdoor_temp: float | None = None
        self._last_outdoor_temp_utc: datetime | None = None
        self._last_outdoor_temp_entity: str | None = None
        self._outdoor_temp_source: OutdoorTempSource = OutdoorTempSource.UNAVAILABLE
        self._outdoor_temp_active_entity: str | None = None
        self._outdoor_temp_outage_started_utc: datetime | None = None
        self._outdoor_temp_issue_active: bool = False
        self._outdoor_temp_issue_verified_clear: bool = False
        self._space_temp_syntheses: dict[str, SpaceTempSynthesis] = {}
        self._emitter_on_state: dict[str, tuple[bool, datetime]] = {}
        self._init_utc: datetime = dt_util.as_utc(dt_util.utcnow())
        self._occ_seen_active: set[str] = set()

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
            if state and state.state not in ("unavailable", "unknown"):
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
        elec_sensor = tariffs_conf.get(CONF_ELECTRIC_RATE_SENSOR)
        elec_cost = self._resolve_sensor_or_float(
            elec_sensor, tariffs_conf.get(CONF_ELECTRIC_COST_PER_KWH, 0.0)
        )
        gas_sensor = tariffs_conf.get(CONF_GAS_RATE_SENSOR)
        gas_cost = self._resolve_sensor_or_float(
            gas_sensor, tariffs_conf.get(CONF_GAS_COST_PER_THERM, 0.0)
        )
        propane_sensor = tariffs_conf.get(CONF_PROPANE_RATE_SENSOR)
        propane_cost = self._resolve_sensor_or_float(
            propane_sensor, tariffs_conf.get(CONF_PROPANE_COST_PER_GAL, 0.0)
        )
        oil_sensor = tariffs_conf.get(CONF_OIL_RATE_SENSOR)
        oil_cost = self._resolve_sensor_or_float(
            oil_sensor, tariffs_conf.get(CONF_OIL_COST_PER_GAL, 0.0)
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
        """Returns the primary boiler producer if configured."""
        if not self.topology:
            return None
        from hvac_crossover import ProducerType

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
        """Returns the primary heat pump producer if configured."""
        if not self.topology:
            return None
        from hvac_crossover import ProducerType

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
        """Derives critical break-even COP where Cost_HP ($/MMBtu) == Cost_Boiler ($/MMBtu)."""
        boiler = self.primary_boiler
        if not boiler or not self.coordinator:
            return None
        self.tariffs = self.get_current_tariffs()
        if not self._has_valid_fuel_tariff(boiler):
            return None
        try:
            cop = self.coordinator.economics.compute_crossover_cop(self.tariffs, boiler)
            # Adjust from static rated AFUE to live estimated in-situ boiler efficiency
            # when available so COP* matches instantaneous producer telemetry.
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

    def _configure_modulating_boiler(
        self, prod: ModulatingBoilerProducer, p_conf: dict[str, Any]
    ) -> None:
        """Apply boiler reset mode, ramp settings, and primary flow defaults."""
        primary_gpm = _safe_float(
            p_conf.get(CONF_PRIMARY_FLOW_GPM),
            DEFAULT_BOILER_PRIMARY_FLOW_GPM,
            f"{prod.id}.{CONF_PRIMARY_FLOW_GPM}",
        )
        prod.primary_flow_gpm = (
            primary_gpm
            if primary_gpm is not None and primary_gpm > 0
            else DEFAULT_BOILER_PRIMARY_FLOW_GPM
        )

        if p_conf.get(CONF_RESET_MODE) is not None:
            raw_mode = str(p_conf[CONF_RESET_MODE]).lower()
            try:
                prod.reset_mode = BoilerResetMode(raw_mode)
            except ValueError:
                _LOGGER.warning(
                    "Invalid reset_mode %r for boiler %s; falling back to %s",
                    raw_mode,
                    prod.id,
                    BoilerResetMode.DEMAND_RAMP.value,
                )
                prod.reset_mode = BoilerResetMode.DEMAND_RAMP
            prod.has_outdoor_reset = prod.reset_mode == BoilerResetMode.OUTDOOR_RESET
        elif bool(p_conf.get(CONF_HAS_OUTDOOR_RESET, False)):
            prod.has_outdoor_reset = True
            prod.reset_mode = BoilerResetMode.OUTDOOR_RESET
        else:
            # Experimental prototype default (Alta 150 demand-based continuous ramp)
            prod.has_outdoor_reset = False
            prod.reset_mode = BoilerResetMode.DEMAND_RAMP

        base_temp = _safe_float(
            p_conf.get(CONF_DEMAND_RAMP_BASE_TEMP_F),
            DEFAULT_DEMAND_RAMP_BASE_TEMP_F,
            f"{prod.id}.{CONF_DEMAND_RAMP_BASE_TEMP_F}",
        )
        ramp_rate = _safe_float(
            p_conf.get(CONF_DEMAND_RAMP_RATE_F_PER_MIN),
            DEFAULT_DEMAND_RAMP_RATE_F_PER_MIN,
            f"{prod.id}.{CONF_DEMAND_RAMP_RATE_F_PER_MIN}",
        )
        max_temp = _safe_float(
            p_conf.get(CONF_DEMAND_RAMP_MAX_TEMP_F),
            DEFAULT_DEMAND_RAMP_MAX_TEMP_F,
            f"{prod.id}.{CONF_DEMAND_RAMP_MAX_TEMP_F}",
        )
        prod.demand_ramp_base_temp_f = (
            base_temp if base_temp is not None else DEFAULT_DEMAND_RAMP_BASE_TEMP_F
        )
        prod.demand_ramp_rate_f_per_min = (
            ramp_rate if ramp_rate is not None else DEFAULT_DEMAND_RAMP_RATE_F_PER_MIN
        )
        prod.demand_ramp_max_temp_f = (
            max_temp if max_temp is not None else DEFAULT_DEMAND_RAMP_MAX_TEMP_F
        )

    @staticmethod
    def _resolve_hydronic_elements_and_gpm(
        e_conf: dict[str, Any],
        zone_id: str,
        emitter_type_enum: EmitterType,
        shared_role: SharedBoilerRole = SharedBoilerRole.INDEPENDENT,
    ) -> tuple[tuple[HydronicElement, ...], float | None]:
        """
        Resolve passive hydronic sub-elements and zone design flow rate.
        Uses explicit `hydronic_elements` if configured, otherwise supplies experimental
        Victorian prototype defaults for fin-tube zones (see Generalization Roadmap).

        For shared zones, radiation belongs to the physical zone loop (owned by PRIMARY),
        so SECONDARY spaces receive empty `elements=()` to avoid duplicating loop radiation.
        """
        explicit_gpm = _safe_float(
            e_conf.get(CONF_DESIGN_GPM),
            None,
            f"{zone_id}.{CONF_DESIGN_GPM}",
        )
        if explicit_gpm is not None and explicit_gpm <= 0:
            _LOGGER.warning(
                "Non-positive design_gpm (%s) for zone %s; ignoring",
                explicit_gpm,
                zone_id,
            )
            explicit_gpm = None

        raw_elements = e_conf.get(CONF_HYDRONIC_ELEMENTS)
        if isinstance(raw_elements, list) and raw_elements:
            parsed: list[HydronicElement] = []
            for idx, el in enumerate(raw_elements):
                if not isinstance(el, dict):
                    continue
                et_str = str(
                    el.get("emitter_type") or EmitterType.FIN_TUBE_BASEBOARD.value
                ).lower()
                try:
                    et = EmitterType(et_str)
                except ValueError:
                    _LOGGER.warning(
                        "Invalid hydronic element emitter_type %r in zone %s[%d]; "
                        "falling back to %s",
                        et_str,
                        zone_id,
                        idx,
                        EmitterType.FIN_TUBE_BASEBOARD.value,
                    )
                    et = EmitterType.FIN_TUBE_BASEBOARD
                fan_factor = _safe_float(
                    el.get("fan_speed_factor"),
                    1.0,
                    f"{zone_id}.elements[{idx}].fan_speed_factor",
                )
                parsed.append(
                    HydronicElement(
                        emitter_type=et,
                        length_ft=_safe_float(
                            el.get("length_ft"),
                            None,
                            f"{zone_id}.elements[{idx}].length_ft",
                        ),
                        rated_btu_at_180f=_safe_float(
                            el.get("rated_btu_at_180f"),
                            None,
                            f"{zone_id}.elements[{idx}].rated_btu_at_180f",
                        ),
                        fan_speed_factor=fan_factor if fan_factor is not None else 1.0,
                        aquastat_cutin_f=_safe_float(
                            el.get("aquastat_cutin_f"),
                            None,
                            f"{zone_id}.elements[{idx}].aquastat_cutin_f",
                        ),
                        exponent=_safe_float(
                            el.get("exponent"),
                            None,
                            f"{zone_id}.elements[{idx}].exponent",
                        ),
                    )
                )
            return tuple(parsed), explicit_gpm

        if (
            emitter_type_enum != EmitterType.FIN_TUBE_BASEBOARD
            or shared_role == SharedBoilerRole.SECONDARY
        ):
            return (), explicit_gpm

        # Experimental prototype defaults tuned to the Victorian home:
        # - z1 (1st floor): ~31 ft fin-tube + Beacon Morris K120 & K84 (low fan 0.85, 110°F aquastat), UPS15-58FC III (~4.2 GPM)
        # - z2 (2nd floor): ~46 ft fin-tube, UPS15-58FC II (~3.3 GPM)
        # - other zones (e.g. z3 Loft): ~46 ft fin-tube, UPS15-58FC III (~4.0 GPM)
        if zone_id == "z1":
            return (
                HydronicElement(
                    emitter_type=EmitterType.FIN_TUBE_BASEBOARD, length_ft=31.0
                ),
                HydronicElement(
                    emitter_type=EmitterType.KICKSPACE,
                    rated_btu_at_180f=12045.0,
                    fan_speed_factor=0.85,
                    aquastat_cutin_f=110.0,
                ),
                HydronicElement(
                    emitter_type=EmitterType.KICKSPACE,
                    rated_btu_at_180f=8840.0,
                    fan_speed_factor=0.85,
                    aquastat_cutin_f=110.0,
                ),
            ), (explicit_gpm if explicit_gpm is not None else 4.2)
        if zone_id == "z2":
            return (
                HydronicElement(
                    emitter_type=EmitterType.FIN_TUBE_BASEBOARD, length_ft=46.0
                ),
            ), (explicit_gpm if explicit_gpm is not None else 3.3)
        return (
            HydronicElement(
                emitter_type=EmitterType.FIN_TUBE_BASEBOARD, length_ft=46.0
            ),
        ), (explicit_gpm if explicit_gpm is not None else 4.0)

    def _build_topology(self) -> SystemTopology:
        producers = []
        for p_id, p_conf in self.conf.get(CONF_PRODUCERS, {}).items():
            p_name = p_conf.get(CONF_NAME, p_id)
            profile_name = p_conf.get(CONF_PROFILE)
            p_type = p_conf.get(CONF_TYPE, "heat_pump")
            fuel_str = str(p_conf.get(CONF_FUEL_TYPE, "natural_gas")).lower()
            if fuel_str in ("propane", "lp"):
                fuel = FuelType.PROPANE
            elif fuel_str in ("oil", "fuel_oil", "oil_no2"):
                fuel = FuelType.OIL
            else:
                fuel = FuelType.NATURAL_GAS

            if profile_name:
                resolved_path = _resolve_profile_path(profile_name, self.hass)
                nominal_val = p_conf.get(CONF_NOMINAL_BTU)
                prod = ProducerProfileFactory.load_from_json(
                    file_path=resolved_path,
                    producer_id=p_id,
                    name=p_name,
                    fuel_type=fuel,
                    nominal_btu=float(nominal_val) if nominal_val is not None else None,
                )
                if isinstance(prod, ModulatingBoilerProducer):
                    self._configure_modulating_boiler(prod, p_conf)
                producers.append(prod)
            elif p_type in ("boiler", "modulating_boiler"):
                prod = ModulatingBoilerProducer(
                    id=p_id,
                    name=p_name,
                    nominal_btu=float(p_conf.get(CONF_NOMINAL_BTU, 150000.0)),
                    fuel_type=fuel,
                    rated_afue=float(p_conf.get(CONF_RATED_AFUE, 0.95)),
                    min_fire_btu=float(p_conf[CONF_MIN_FIRE_BTU])
                    if CONF_MIN_FIRE_BTU in p_conf
                    else None,
                )
                self._configure_modulating_boiler(prod, p_conf)
                producers.append(prod)
            elif p_type == "atmospheric_boiler":
                prod = AtmosphericBoilerProducer(
                    id=p_id,
                    name=p_name,
                    nominal_btu=float(p_conf.get(CONF_NOMINAL_BTU, 100000.0)),
                    fuel_type=fuel,
                    rated_afue=float(p_conf.get(CONF_RATED_AFUE, 0.83)),
                )
                producers.append(prod)
            elif p_type == "steam_boiler":
                prod = SteamBoilerProducer(
                    id=p_id,
                    name=p_name,
                    nominal_btu=float(p_conf.get(CONF_NOMINAL_BTU, 100000.0)),
                    fuel_type=fuel,
                    rated_afue=float(p_conf.get(CONF_RATED_AFUE, 0.81)),
                )
                producers.append(prod)
            elif p_type == "furnace":
                prod = FurnaceProducer(
                    id=p_id,
                    name=p_name,
                    nominal_btu=float(p_conf.get(CONF_NOMINAL_BTU, 80000.0)),
                    fuel_type=fuel,
                    rated_afue=float(p_conf.get(CONF_RATED_AFUE, 0.80)),
                )
                producers.append(prod)
            else:
                _LOGGER.warning(
                    "Producer %s requires either a profile or known producer type",
                    p_id,
                )

        role_map = {
            "primary": SharedBoilerRole.PRIMARY,
            "secondary": SharedBoilerRole.SECONDARY,
            "independent": SharedBoilerRole.INDEPENDENT,
        }

        spaces = []
        for s_conf in self.spaces_config:
            s_id = s_conf[CONF_ID]
            shared_role = role_map.get(
                s_conf.get(CONF_SHARED_BOILER_ROLE, "independent"),
                SharedBoilerRole.INDEPENDENT,
            )
            emitters = []
            for idx, e_conf in enumerate(s_conf[CONF_EMITTERS]):
                e_type = e_conf[CONF_TYPE]
                p_id = e_conf[CONF_PRODUCER]
                e_entity = e_conf.get(CONF_ENTITY_ID)
                e_id = f"{s_id}_{p_id}_{idx}"

                if e_entity:
                    self.emitter_entity_map[e_id] = e_entity
                self.emitter_types[e_id] = e_type
                self.emitter_offsets[e_id] = float(e_conf.get(CONF_OFFSET, 0.0))

                if e_type == "mini_split":
                    emitters.append(
                        MiniSplitHead(
                            id=e_id,
                            producer_id=p_id,
                            nominal_btu=float(e_conf.get(CONF_NOMINAL_BTU, 12000.0)),
                        )
                    )
                elif e_type == "hydronic":
                    zone_id = e_conf.get(CONF_ZONE_ID, "z1")
                    self.emitter_zones[e_id] = zone_id
                    hydronic_type_str = str(
                        e_conf.get(
                            CONF_HYDRONIC_TYPE, EmitterType.FIN_TUBE_BASEBOARD.value
                        )
                        or EmitterType.FIN_TUBE_BASEBOARD.value
                    ).lower()
                    hydronic_type_map = {
                        EmitterType.FIN_TUBE_BASEBOARD.value: EmitterType.FIN_TUBE_BASEBOARD,
                        EmitterType.CAST_IRON_RADIATOR.value: EmitterType.CAST_IRON_RADIATOR,
                        EmitterType.IN_FLOOR_RADIANT.value: EmitterType.IN_FLOOR_RADIANT,
                        EmitterType.KICKSPACE.value: EmitterType.KICKSPACE,
                        EmitterType.HYDRO_AIR.value: EmitterType.HYDRO_AIR,
                    }
                    emitter_type_enum = hydronic_type_map.get(
                        hydronic_type_str, EmitterType.FIN_TUBE_BASEBOARD
                    )
                    if hydronic_type_str not in hydronic_type_map:
                        _LOGGER.warning(
                            "Invalid hydronic_type %r for emitter %s; falling back to %s",
                            hydronic_type_str,
                            e_id,
                            EmitterType.FIN_TUBE_BASEBOARD.value,
                        )
                    elements, default_gpm = self._resolve_hydronic_elements_and_gpm(
                        e_conf, zone_id, emitter_type_enum, shared_role=shared_role
                    )
                    hydronic_kwargs: dict[str, Any] = {
                        "id": e_id,
                        "producer_id": p_id,
                        "zone_id": zone_id,
                        "emitter_type": emitter_type_enum,
                        "elements": elements,
                    }
                    if default_gpm is not None:
                        hydronic_kwargs["design_gpm"] = default_gpm
                    emitters.append(HydronicEmitter(**hydronic_kwargs))
                elif e_type == "furnace":
                    emitters.append(
                        FurnaceRegister(
                            id=e_id,
                            producer_id=p_id,
                        )
                    )

            raw_env = s_conf.get(CONF_ENVELOPE_SCORE, DEFAULT_ENVELOPE_SCORE)
            raw_mass = s_conf.get(CONF_THERMAL_MASS, DEFAULT_THERMAL_MASS)
            default_load_factor = 1.35 if "first_floor" in s_id.lower() else 1.0
            parsed_lf = _safe_float(
                s_conf.get(CONF_LOAD_FACTOR),
                default_load_factor,
                f"{s_id}.{CONF_LOAD_FACTOR}",
            )
            load_factor = (
                parsed_lf
                if parsed_lf is not None and parsed_lf > 0
                else default_load_factor
            )
            space = Space(
                id=s_id,
                name=s_conf[CONF_NAME],
                floor_area_sqft=float(s_conf.get(CONF_FLOOR_AREA, 300.0)),
                ceiling_height_ft=float(s_conf.get(CONF_CEILING_HEIGHT, 9.0)),
                envelope_score=float(raw_env),
                thermal_mass=int(raw_mass),
                load_factor=load_factor,
                priority=int(s_conf.get(CONF_PRIORITY, 5)),
                shared_boiler_role=shared_role,
                emitters=emitters,
            )
            spaces.append(space)

        return SystemTopology(producers=producers, spaces=spaces)

    def register_space_entity(self, space_id: str, entity: Any) -> None:
        self.space_entities[space_id] = entity

    def _resolve_schedule_keys(self, schedule_id: str) -> set[str]:
        """Resolve all aliases (entity_id slug and unique_id) for a schedule."""
        keys = {schedule_id, schedule_id.removeprefix("schedule.")}
        try:
            from homeassistant.helpers import entity_registry as er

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
        except Exception:
            pass
        return keys

    def acquire_schedule_lock(self, schedule_id: str, duration: int = 300) -> None:
        """Acquire a temporary edit lock on a schedule for human editing."""
        import time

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
        import time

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

    def _resolve_entity_room(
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
    def _extract_temp_from_state(state: Any) -> float | None:
        """Extract a finite temperature float from an HA sensor or climate state."""
        if state is None:
            return None
        raw_state = getattr(state, "state", None)
        if raw_state is None or str(raw_state).strip().lower() in (
            STATE_UNAVAILABLE,
            STATE_UNKNOWN,
            "none",
            "",
        ):
            return None
        attrs = getattr(state, "attributes", None) or {}
        if (
            ATTR_CURRENT_TEMPERATURE in attrs
            and attrs[ATTR_CURRENT_TEMPERATURE] is not None
        ):
            try:
                val = float(attrs[ATTR_CURRENT_TEMPERATURE])
                if math.isfinite(val):
                    return val
            except (ValueError, TypeError):
                pass
        try:
            val = float(raw_state)
            return val if math.isfinite(val) else None
        except (ValueError, TypeError):
            return None

    def _resolve_paired_emitter_climate(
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

    def _resolve_emitter_airflow_state(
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
            paired_eid, paired_state = self._resolve_paired_emitter_climate(
                entity_id, mini_split_entities or set()
            )
            if not paired_eid or paired_state is None:
                return None, None
            entity_id = paired_eid
            state = paired_state

        if state is None:
            return None, None
        raw_state = str(getattr(state, "state", "") or "").strip().lower()
        if raw_state in (STATE_UNAVAILABLE, STATE_UNKNOWN, "none", ""):
            return None, None
        is_on = raw_state != HVACMode.OFF

        raw_lc = getattr(state, "last_changed", None)
        lc_utc: datetime | None = (
            (
                dt_util.as_utc(raw_lc)
                if raw_lc.tzinfo is not None
                else raw_lc.replace(tzinfo=UTC)
            )
            if isinstance(raw_lc, datetime)
            else None
        )

        prev = self._emitter_on_state.get(entity_id)
        if prev is not None:
            prev_on, prev_ts = prev
            if prev_on == is_on:
                return is_on, prev_ts
            if lc_utc is not None and prev_ts <= lc_utc <= now_utc:
                changed_utc = lc_utc
            else:
                changed_utc = now_utc
            if update_state:
                self._emitter_on_state[entity_id] = (is_on, changed_utc)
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
            self._emitter_on_state[entity_id] = (is_on, changed_utc)
        return is_on, changed_utc

    @staticmethod
    def _classify_occupancy_sensor(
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

    def synthesize_space_temp(
        self,
        space_conf: dict[str, Any],
        *,
        outdoor_temp: float | None = _UNSET,
        now_utc: datetime | None = None,
        update_state: bool = False,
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

        # Identify mini-split emitter entity_ids in this space for automatic onboard detection
        mini_split_entities: set[str] = {
            str(e_conf[CONF_ENTITY_ID]).strip()
            for e_conf in space_conf.get(CONF_EMITTERS, [])
            if e_conf.get(CONF_TYPE) == EmitterConfigType.MINI_SPLIT.value
            and e_conf.get(CONF_ENTITY_ID)
        }

        # Normalize curated temperature sensor entries (CONF_TEMP_SENSOR + CONF_TEMP_SENSORS)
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
                    # Rich metadata overrides the bare primary entry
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

        # Legacy fallback when NO temperature sensor is configured on the space at all
        if not raw_temp_entries:
            for e_conf in space_conf.get(CONF_EMITTERS, []):
                e_entity = e_conf.get(CONF_ENTITY_ID)
                if isinstance(e_entity, str) and e_entity.strip():
                    eid = e_entity.strip()
                    if eid not in seen_temp_eids:
                        seen_temp_eids.add(eid)
                        raw_temp_entries.append({CONF_ENTITY_ID: eid})

        temp_readings: list[TempSensorReading] = []
        room_base_weights: dict[str, float] = {}

        for entry in raw_temp_entries:
            eid = str(entry[CONF_ENTITY_ID]).strip()
            state = self.hass.states.get(eid)
            attrs = (getattr(state, "attributes", None) or {}) if state else {}
            friendly = attrs.get(ATTR_FRIENDLY_NAME)
            room_id, room_name = self._resolve_entity_room(
                eid,
                explicit_room_id=entry.get(CONF_ROOM_ID),
                fallback_name=str(friendly) if friendly else None,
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
                _safe_float(
                    entry.get(CONF_SENSOR_OFFSET_F),
                    0.0,
                    f"{eid}.{CONF_SENSOR_OFFSET_F}",
                )
                or 0.0
            )
            raw_bw = entry.get(CONF_BASE_WEIGHT)
            if raw_bw is not None:
                parsed_bw = _safe_float(raw_bw, None, f"{eid}.{CONF_BASE_WEIGHT}")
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

            temp_val = self._extract_temp_from_state(state)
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
                emitter_is_on, emitter_changed_utc = (
                    self._resolve_emitter_airflow_state(
                        eid,
                        state,
                        now_ref,
                        update_state=update_state,
                        mini_split_entities=mini_split_entities,
                    )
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

        # Normalize curated occupancy sensors (CONF_OCCUPANCY_SENSORS)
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
            room_id, _ = self._resolve_entity_room(
                eid, explicit_room_id=occ_entry.get(CONF_ROOM_ID)
            )
            occ_kind, is_active = self._classify_occupancy_sensor(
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
                self._occ_seen_active.add(eid)
            elif (
                is_active is False
                and eid not in self._occ_seen_active
                and lc_utc is not None
                and abs(lc_utc - self._init_utc) <= _STARTUP_OCCUPANCY_AMBIGUITY_WINDOW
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

        return synthesize_space_temperature(
            temp_readings,
            occupancy_readings=occupancy_readings,
            room_base_weights=room_base_weights or None,
            outdoor_temp_f=eff_outdoor,
            now_utc=now_ref,
        )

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
        synthesis = self.synthesize_space_temp(space_conf, update_state=False)
        return synthesis.comfort_temp

    def get_space_window_open(self, space_conf: dict[str, Any]) -> bool:
        sensor_id = space_conf.get(CONF_WINDOW_SENSOR)
        if sensor_id:
            state = self.hass.states.get(sensor_id)
            if state and state.state == "on":
                return True
        return False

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
    def outdoor_temp_source(self) -> OutdoorTempSource:
        """Return provenance of the most recently resolved outdoor temperature."""
        return self._outdoor_temp_source

    @property
    def outdoor_temp_active_entity(self) -> str | None:
        """Return the entity ID supplying the current (or cached) outdoor temperature."""
        return self._outdoor_temp_active_entity

    @property
    def outdoor_temp_age_minutes(self) -> float | None:
        """Return minutes elapsed since the last live outdoor temperature reading."""
        if self._last_outdoor_temp_utc is None:
            return None
        age_sec = max(
            0.0,
            (
                dt_util.as_utc(dt_util.utcnow())
                - dt_util.as_utc(self._last_outdoor_temp_utc)
            ).total_seconds(),
        )
        return round(age_sec / 60.0, 1)

    def _clear_outdoor_temp_issue(self) -> None:
        """Clear any active outdoor-temperature unavailable HA Repair Issue."""
        had_outage = self._outdoor_temp_outage_started_utc is not None
        self._outdoor_temp_outage_started_utc = None
        if not (
            had_outage
            or self._outdoor_temp_issue_active
            or not self._outdoor_temp_issue_verified_clear
        ):
            return
        try:
            ir.async_delete_issue(self.hass, DOMAIN, OUTDOOR_TEMP_UNAVAILABLE_ISSUE_ID)
            self._outdoor_temp_issue_active = False
            self._outdoor_temp_issue_verified_clear = True
        except Exception:  # noqa: BLE001 - safe under lightweight mocked hass
            self._outdoor_temp_issue_active = False

    def _record_outdoor_temp_outage(self, now_utc: datetime) -> None:
        """Track continuous outdoor temperature loss and raise Repair Issue past threshold."""
        if self._outdoor_temp_outage_started_utc is None:
            self._outdoor_temp_outage_started_utc = now_utc
        elapsed = now_utc - self._outdoor_temp_outage_started_utc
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
            self._outdoor_temp_issue_active = True
            self._outdoor_temp_issue_verified_clear = False
        except Exception as err:  # noqa: BLE001 - safe under lightweight mocked hass
            _LOGGER.debug("Skipping outdoor temp repair issue creation: %s", err)

    @staticmethod
    def _extract_outdoor_temp_from_state(state: Any, now_utc: datetime) -> float | None:
        """Extract a fresh, finite outdoor temperature from an HA sensor or weather state."""
        if state is None:
            return None
        raw_state = getattr(state, "state", None)
        if raw_state is None or str(raw_state).strip().lower() in (
            STATE_UNAVAILABLE,
            STATE_UNKNOWN,
            "none",
            "",
        ):
            return None

        # Check last_reported (updates on every integration poll even when temp is flat)
        last_reported = getattr(state, "last_reported", None)
        if isinstance(last_reported, datetime):
            rep_utc = (
                dt_util.as_utc(last_reported)
                if last_reported.tzinfo is not None
                else last_reported.replace(tzinfo=UTC)
            )
            if (now_utc - rep_utc) > OUTDOOR_TEMP_STALE_AFTER:
                return None

        attrs = getattr(state, "attributes", None) or {}
        if "temperature" in attrs and attrs["temperature"] is not None:
            try:
                val = float(attrs["temperature"])
                if math.isfinite(val):
                    return val
            except (ValueError, TypeError):
                return None
        try:
            val = float(raw_state)
            return val if math.isfinite(val) else None
        except (ValueError, TypeError):
            return None

    def resolve_outdoor_temp(
        self,
        now_utc: datetime | None = None,
        *,
        update_state: bool = False,
    ) -> tuple[float | None, OutdoorTempSource, str | None]:
        """Resolve outdoor temperature via primary -> fallbacks -> LKG cache -> unavailable."""
        now_ref = (
            dt_util.as_utc(now_utc)
            if now_utc is not None
            else dt_util.as_utc(dt_util.utcnow())
        )
        entities = self.outdoor_temperature_entities

        for idx, entity_id in enumerate(entities):
            state = self.hass.states.get(entity_id)
            temp = self._extract_outdoor_temp_from_state(state, now_ref)
            if temp is not None:
                source = (
                    OutdoorTempSource.PRIMARY
                    if idx == 0
                    else OutdoorTempSource.FALLBACK
                )
                if update_state:
                    if source == OutdoorTempSource.FALLBACK and (
                        self._outdoor_temp_source != OutdoorTempSource.FALLBACK
                        or self._outdoor_temp_active_entity != entity_id
                    ):
                        _LOGGER.warning(
                            "Primary outdoor temperature sensor %s unavailable/stale; "
                            "failing over to fallback %s (%.1f°F)",
                            entities[0],
                            entity_id,
                            temp,
                        )
                    self._last_outdoor_temp = temp
                    self._last_outdoor_temp_utc = now_ref
                    self._last_outdoor_temp_entity = entity_id
                    self._outdoor_temp_source = source
                    self._outdoor_temp_active_entity = entity_id
                    self._clear_outdoor_temp_issue()
                return temp, source, entity_id

        # All live configured sources failed; check bounded last-known reading cache
        if (
            self._last_outdoor_temp is not None
            and self._last_outdoor_temp_utc is not None
        ):
            age = now_ref - dt_util.as_utc(self._last_outdoor_temp_utc)
            if timedelta(0) <= age <= OUTDOOR_TEMP_READING_TTL:
                if update_state:
                    if self._outdoor_temp_source != OutdoorTempSource.CACHED:
                        _LOGGER.warning(
                            "All outdoor temperature sources unavailable (%s); holding "
                            "last-known %.1f°F from %s (%.0f min old)",
                            ", ".join(entities),
                            self._last_outdoor_temp,
                            self._last_outdoor_temp_entity,
                            age.total_seconds() / 60.0,
                        )
                    self._outdoor_temp_source = OutdoorTempSource.CACHED
                    self._outdoor_temp_active_entity = self._last_outdoor_temp_entity
                    if entities:
                        self._record_outdoor_temp_outage(now_ref)
                return (
                    self._last_outdoor_temp,
                    OutdoorTempSource.CACHED,
                    self._last_outdoor_temp_entity,
                )

        if update_state:
            if self._outdoor_temp_source != OutdoorTempSource.UNAVAILABLE:
                _LOGGER.warning(
                    "All outdoor temperature sources unavailable and cache expired (%s); "
                    "entering degraded fail-safe mode",
                    ", ".join(entities),
                )
            self._outdoor_temp_source = OutdoorTempSource.UNAVAILABLE
            self._outdoor_temp_active_entity = None
            if entities:
                self._record_outdoor_temp_outage(now_ref)
        return None, OutdoorTempSource.UNAVAILABLE, None

    def get_outdoor_temp(self) -> float | None:
        """Return resolved outdoor temperature (°F), or None if unavailable."""
        temp, _source, _eid = self.resolve_outdoor_temp(update_state=False)
        return temp

    # Fallback plateau overshoot margin above heat_to (°F) when coordinator config unavailable
    COST_NOT_CALLING_OVERSHOOT_F = 0.6
    # Mini-split heating overshoot standby hysteresis (mitigates multi-split thermo-off fan bleed)
    MINI_SPLIT_OVERSHOOT_OFF_F = 2.0
    MINI_SPLIT_OVERSHOOT_REARM_F = 1.0
    # Recent heating call window (minutes) during which an idle space inside the plateau band
    # continues smooth steady-state billing across normal thermostat hysteresis off-cycles
    COST_RECENT_CALL_LATCH_MINUTES = 45.0
    # 15-minute RC time constant for smoothed thermal-mass temperature tracking
    COST_MASS_EMA_TAU_HOURS = 0.25

    def _estimate_emitter_capacity_btu(
        self,
        emitter: Any,
        producer: Any,
        outdoor_temp: float,
        room_temp: float,
        load_btu: float,
        plan: Any | None,
        call_minutes: float = 0.0,
    ) -> float:
        """Estimate active emitter heating output (BTU/h) for capacity-weighted cost blending."""
        if isinstance(emitter, MiniSplitHead) and isinstance(
            producer, InverterHeatPumpProducer
        ):
            prod_nom = getattr(producer, "nominal_btu", 0.0) or 0.0
            prod_cap = producer.max_capacity_at(outdoor_temp)
            scale = (prod_cap / prod_nom) if prod_nom > 0 else 1.0
            return max(1.0, emitter.nominal_btu * max(0.1, scale))
        if isinstance(emitter, HydronicEmitter) and isinstance(
            producer, ModulatingBoilerProducer
        ):
            p_dir = (
                plan.producer_directives.get(producer.id)
                if plan and plan.producer_directives
                else None
            )
            supply_temp = (
                p_dir.estimated_supply_temp_f
                if p_dir and p_dir.estimated_supply_temp_f is not None
                else producer.estimate_supply_temperature(
                    active_emitters=[emitter],
                    outdoor_temp_f=outdoor_temp,
                    call_minutes=call_minutes,
                )
            )
            if emitter.elements:
                q_out = sum(
                    el.output_btu_per_hr(
                        avg_water_temp_f=max(room_temp, supply_temp - 5.0),
                        room_temp_f=room_temp,
                    )
                    for el in emitter.elements
                )
                if q_out > 0:
                    return q_out
            return max(1.0, load_btu)
        return max(1.0, load_btu)

    def _update_cost_estimates(
        self,
        plan: Any,
        outdoor_temp: float | None,
        space_conditions: dict[str, SpaceCondition],
        now_utc: datetime | None = None,
        physical_temps: dict[str, float] | None = None,
    ) -> None:
        """Compute instantaneous $/hr heating cost and baseline savings, and integrate totals."""
        if not self.topology or not self.coordinator or not self.tariffs:
            return
        if not self.topology.spaces:
            return

        now_utc = now_utc or dt_util.utcnow()
        if outdoor_temp is None:
            # Pause rate computation and cumulative integration while outdoor temp is unavailable
            # so TOTAL_INCREASING sensors are never polluted with fabricated heat-loss estimates.
            self.cost_estimates = {
                "chosen_cost_per_hr": None,
                "optimal_cost_per_hr": None,
                "comfort_overhead_cost_per_hr": None,
                "fossil_fuel_baseline_cost_per_hr": None,
                "heat_pump_baseline_cost_per_hr": None,
                "savings_vs_fossil_fuel_per_hr": None,
                "savings_vs_heat_pump_per_hr": None,
                "gross_savings_vs_fossil_fuel_per_hr": None,
                "gross_savings_vs_heat_pump_per_hr": None,
                "total_heat_loss_btu_per_hr": None,
                "dispatch_status": DispatchEfficiencyStatus.SUBOPTIMAL.value,
                "dispatch_overhead_reason": "Outdoor temperature unavailable; cost integration paused",
            }
            self._last_cost_eval_utc = now_utc
            return

        dt_hours = (
            min(
                1.0,
                max(
                    0.0,
                    (now_utc - self._last_cost_eval_utc).total_seconds() / 3600.0,
                ),
            )
            if self._last_cost_eval_utc is not None
            else 0.0
        )

        total_heat_loss_btu = 0.0
        total_chosen_hr = 0.0
        total_optimal_hr = 0.0
        total_overhead_hr = 0.0
        has_chosen = False
        total_boiler_hr = 0.0
        total_chosen_with_boiler = 0.0
        has_boiler_baseline = False
        total_hp_hr = 0.0
        total_chosen_with_hp = 0.0
        has_hp_baseline = False
        any_rapid_recovery = False
        overhead_reasons: list[str] = []

        safety_band = self.coordinator.config.heat_pump_min_temp_safety_band_f
        deadband_buf = getattr(
            self.coordinator.config, "deadband_maintenance_buffer_f", 0.5
        )
        overshoot_margin = (
            float(deadband_buf) + 0.1
            if isinstance(deadband_buf, int | float)
            and not isinstance(deadband_buf, bool)
            else self.COST_NOT_CALLING_OVERSHOOT_F
        )
        boiler_call_mins = self._get_boiler_call_minutes(now_utc)
        hp_load_fractions = (
            plan.diagnostics.space_hp_load_fractions
            if (plan and plan.diagnostics and plan.diagnostics.space_hp_load_fractions)
            else {}
        )
        odu_load_fractions = (
            plan.diagnostics.odu_load_fractions
            if (
                plan
                and plan.diagnostics
                and getattr(plan.diagnostics, "odu_load_fractions", None)
            )
            else {}
        )

        # Precompute average room temperature per boiler zone and canonical zone emitters
        zone_temp_samples: dict[str, list[float]] = {}
        zone_primary_emitters: dict[tuple[str, str], list[HydronicEmitter]] = {}
        for space in self.topology.spaces:
            cond = space_conditions.get(space.id)
            phys_sample = (
                physical_temps.get(space.id, cond.current_temp)
                if (cond is not None and physical_temps)
                else (cond.current_temp if cond is not None else None)
            )
            for emitter in space.emitters:
                if isinstance(emitter, HydronicEmitter):
                    if phys_sample is not None:
                        zone_temp_samples.setdefault(emitter.zone_id, []).append(
                            phys_sample
                        )
                    if (
                        emitter.elements
                        or space.shared_boiler_role != SharedBoilerRole.SECONDARY
                    ):
                        zone_primary_emitters.setdefault(
                            (emitter.producer_id, emitter.zone_id), []
                        ).append(emitter)
        room_temps_by_zone: dict[str, float] = {
            z: sum(vals) / len(vals) for z, vals in zone_temp_samples.items() if vals
        }

        # Pass 1: compute per-space heating load and collect counterfactual whole-house loads
        space_loads: list[tuple[Space, SpaceCondition, float, bool, bool]] = []
        calling_zones_by_boiler: dict[str, set[str]] = {}
        baseline_load_by_fuel_producer: dict[str, float] = {}
        baseline_odu_loads_btu: dict[str, float] = {}
        dispatched_odu_loads_btu: dict[str, float] = {}

        for space in self.topology.spaces:
            cond = space_conditions.get(space.id)
            if cond is None:
                continue

            # Continuously track smoothed thermal-mass temperature (15-min EMA)
            # using occupancy-independent `physical_temp` when available so room-to-room
            # occupancy shifts never create phantom thermal-mass BTU spikes.
            phys_temp = (
                physical_temps.get(space.id, cond.current_temp)
                if physical_temps
                else cond.current_temp
            )
            prev_mass_temp = self._space_mass_temps.get(space.id)
            if prev_mass_temp is None or dt_hours <= 0.0:
                new_mass_temp = phys_temp
                dt_mass = 0.0
            else:
                alpha = min(1.0, dt_hours / self.COST_MASS_EMA_TAU_HOURS)
                new_mass_temp = prev_mass_temp + alpha * (phys_temp - prev_mass_temp)
                dt_mass = new_mass_temp - prev_mass_temp
            self._space_mass_temps[space.id] = new_mass_temp

            if cond.window_open or cond.comfort.heat_to is None:
                self._last_heating_call_utc.pop(space.id, None)
                continue

            entity = self.space_entities.get(space.id)
            if entity is not None and getattr(entity, "hvac_mode", None) in (
                HVACMode.OFF,
                HVACMode.COOL,
            ):
                self._last_heating_call_utc.pop(space.id, None)
                continue

            s_dir_check = plan.space_directives.get(space.id) if plan else None
            if s_dir_check is not None and s_dir_check.hvac_mode in (
                HvacMode.COOL,
                HvacMode.OFF,
            ):
                self._last_heating_call_utc.pop(space.id, None)
                continue

            # Classify available producers so zero-load spaces still report $0.00/hr rather than unknown
            space_has_hp = False
            space_has_fuel = False
            for emitter in space.emitters:
                producer = self.topology.get_producer(emitter.producer_id)
                if producer is None:
                    continue
                if isinstance(producer, InverterHeatPumpProducer):
                    space_has_hp = True
                else:
                    space_has_fuel = True

            if not space_has_hp and not space_has_fuel:
                continue

            # Determine whether space is actively calling for heat:
            # - Accept positive physical HEATING/PREHEATING from any emitter in the space.
            # - Only trust a negative (idle/off) physical verdict when ALL active emitters
            #   (or all emitters in dry-run shadow mode) expose live hvac_action telemetry.
            # - Otherwise fall back to plan action == HEATING and current_temp <= heat_to.
            active_ids_check = (
                set(s_dir_check.active_delivery_unit_ids)
                if (
                    self.control_enabled
                    and s_dir_check is not None
                    and s_dir_check.active_delivery_unit_ids
                )
                else {em.id for em in space.emitters}
            )
            active_total_count = 0
            telemetry_active_count = 0
            phys_calling_heat = False
            for emitter in space.emitters:
                is_active_em = emitter.id in active_ids_check
                if is_active_em:
                    active_total_count += 1
                ent_id = self.emitter_entity_map.get(emitter.id)
                if not ent_id:
                    continue
                st = self.hass.states.get(ent_id)
                if not st or st.state in (STATE_UNAVAILABLE, STATE_UNKNOWN):
                    continue
                raw_action = st.attributes.get("hvac_action")
                if raw_action is not None and str(raw_action).strip() != "":
                    if is_active_em:
                        telemetry_active_count += 1
                    if str(raw_action).lower() in (
                        HVACAction.HEATING,
                        HVACAction.PREHEATING,
                    ):
                        phys_calling_heat = True
            all_active_have_telemetry = (
                active_total_count > 0 and telemetry_active_count == active_total_count
            )
            plan_calling_heat = bool(
                s_dir_check is not None
                and s_dir_check.action == HvacAction.HEATING
                and cond.current_temp <= cond.comfort.heat_to
            )
            if phys_calling_heat:
                is_calling_heat = True
            elif all_active_have_telemetry:
                is_calling_heat = False
            else:
                is_calling_heat = plan_calling_heat
            if is_calling_heat:
                self._last_heating_call_utc[space.id] = now_utc

            # Gate passive overnight coast-down and passively overshooting rooms to $0.00/hr,
            # while keeping smooth steady-state plateau billing across normal thermostat off-cycles
            # and non-telemetry modulating inverters holding steady slightly above setpoint.
            within_plateau_band = (
                cond.current_temp < cond.comfort.heat_to + overshoot_margin
            )
            last_call = self._last_heating_call_utc.get(space.id)
            recently_called = last_call is not None and (
                now_utc - last_call
            ).total_seconds() <= (self.COST_RECENT_CALL_LATCH_MINUTES * 60.0)
            mass_rate_f_per_hr = (dt_mass / dt_hours) if dt_hours > 0.0 else 0.0
            is_startup_plateau = (
                last_call is None and within_plateau_band and dt_mass >= 0.0
            )
            is_non_telemetry_holding_plateau = (
                not all_active_have_telemetry
                and within_plateau_band
                and mass_rate_f_per_hr >= -0.25
            )
            should_bill = is_calling_heat or (
                within_plateau_band
                and (
                    recently_called
                    or is_startup_plateau
                    or is_non_telemetry_holding_plateau
                )
            )

            if not should_bill:
                load_btu = 0.0
            else:
                load_btu = space.estimated_heat_loss_btu_per_hr(
                    cond.comfort.heat_to, outdoor_temp
                )
                # Add thermal-mass pull-up energy when actively warming toward setpoint
                if (
                    dt_hours > 0.0
                    and dt_mass > 0.0
                    and cond.current_temp < cond.comfort.heat_to + 1.0
                ):
                    load_btu += space.thermal_capacitance_btu_per_f * (
                        dt_mass / dt_hours
                    )

            if load_btu <= 0.0:
                has_chosen = True
                if space_has_fuel:
                    has_boiler_baseline = True
                if space_has_hp:
                    has_hp_baseline = True
                continue

            space_loads.append((space, cond, load_btu, space_has_hp, space_has_fuel))
            fuel_prods_seen: set[str] = set()
            hp_emitters_in_space: list[Any] = []
            for emitter in space.emitters:
                prod = self.topology.get_producer(emitter.producer_id)
                if prod is None:
                    continue
                if isinstance(prod, InverterHeatPumpProducer):
                    if prod.is_within_envelope(outdoor_temp, safety_band_f=safety_band):
                        hp_emitters_in_space.append(emitter)
                else:
                    if isinstance(emitter, HydronicEmitter):
                        calling_zones_by_boiler.setdefault(
                            emitter.producer_id, set()
                        ).add(emitter.zone_id)
                    if emitter.producer_id not in fuel_prods_seen:
                        fuel_prods_seen.add(emitter.producer_id)
                        baseline_load_by_fuel_producer[emitter.producer_id] = (
                            baseline_load_by_fuel_producer.get(emitter.producer_id, 0.0)
                            + load_btu
                        )
            if hp_emitters_in_space:
                tot_nom = sum(
                    max(1.0, getattr(em, "nominal_btu", 12000.0))
                    for em in hp_emitters_in_space
                )
                for em in hp_emitters_in_space:
                    head_nom = max(1.0, getattr(em, "nominal_btu", 12000.0))
                    head_load = min(load_btu * (head_nom / tot_nom), head_nom)
                    baseline_odu_loads_btu[em.producer_id] = (
                        baseline_odu_loads_btu.get(em.producer_id, 0.0) + head_load
                    )
                if s_dir_check is not None and s_dir_check.active_delivery_unit_ids:
                    active_hp_ems = [
                        em
                        for em in hp_emitters_in_space
                        if em.id in s_dir_check.active_delivery_unit_ids
                    ]
                    if active_hp_ems:
                        act_tot_nom = sum(
                            max(1.0, getattr(em, "nominal_btu", 12000.0))
                            for em in active_hp_ems
                        )
                        for em in active_hp_ems:
                            head_nom = max(1.0, getattr(em, "nominal_btu", 12000.0))
                            head_load = min(
                                load_btu * (head_nom / act_tot_nom), head_nom
                            )
                            dispatched_odu_loads_btu[em.producer_id] = (
                                dispatched_odu_loads_btu.get(em.producer_id, 0.0)
                                + head_load
                            )

        # Whole-house counterfactual & dispatched ODU load fractions on the same space_loads basis
        baseline_odu_load_fractions: dict[str, float] = {}
        for prod_id, tot_odu_load in baseline_odu_loads_btu.items():
            prod = self.topology.get_producer(prod_id)
            if isinstance(prod, InverterHeatPumpProducer):
                odu_cap = prod.max_capacity_at(outdoor_temp)
                if odu_cap > 0:
                    baseline_odu_load_fractions[prod_id] = round(
                        min(1.0, tot_odu_load / odu_cap), 3
                    )

        dispatched_odu_load_fractions: dict[str, float] = {}
        for prod_id, disp_odu_load in dispatched_odu_loads_btu.items():
            prod = self.topology.get_producer(prod_id)
            if isinstance(prod, InverterHeatPumpProducer):
                odu_cap = prod.max_capacity_at(outdoor_temp)
                if odu_cap > 0:
                    dispatched_odu_load_fractions[prod_id] = round(
                        min(1.0, disp_odu_load / odu_cap), 3
                    )
        effective_dispatched_odu_lfs = (
            dispatched_odu_load_fractions
            if dispatched_odu_load_fractions or plan is not None
            else odu_load_fractions
        )

        # Build whole-house counterfactual boiler emitter lists for each modulating boiler
        baseline_emitters_by_boiler: dict[str, list[HydronicEmitter]] = {}
        for prod_id, zone_ids in calling_zones_by_boiler.items():
            ems: list[HydronicEmitter] = []
            for z_id in sorted(zone_ids):
                ems.extend(zone_primary_emitters.get((prod_id, z_id), []))
            if ems:
                baseline_emitters_by_boiler[prod_id] = ems

        # Pass 2: evaluate chosen, fossil-fuel baseline, and heat-pump baseline costs
        for space, cond, load_btu, _space_has_hp, _space_has_fuel in space_loads:
            total_heat_loss_btu += load_btu
            mmbtu_hr = load_btu / 1_000_000.0

            hp_costs: list[float] = []
            fuel_costs: list[float] = []
            unit_costs: dict[str, float] = {}
            active_unit_costs: dict[str, float] = {}
            emitter_by_id: dict[str, Any] = {}
            has_hp_emitter = False

            load_fraction = hp_load_fractions.get(space.id)

            for emitter in space.emitters:
                producer = self.topology.get_producer(emitter.producer_id)
                if producer is None:
                    continue
                emitter_by_id[emitter.id] = (emitter, producer)
                if isinstance(producer, InverterHeatPumpProducer):
                    has_hp_emitter = True

                telemetry: dict[str, Any] | None = None
                eval_load_btu = load_btu
                if isinstance(producer, InverterHeatPumpProducer):
                    if baseline_odu_load_fractions:
                        telemetry = {"odu_load_fractions": baseline_odu_load_fractions}
                elif isinstance(producer, ModulatingBoilerProducer):
                    base_ems = baseline_emitters_by_boiler.get(producer.id)
                    if not base_ems and isinstance(emitter, HydronicEmitter):
                        base_ems = zone_primary_emitters.get(
                            (producer.id, emitter.zone_id)
                        ) or [emitter]
                    eval_load_btu = baseline_load_by_fuel_producer.get(
                        producer.id, load_btu
                    )
                    telemetry = {
                        "active_emitters": base_ems,
                        "boiler_call_minutes": boiler_call_mins,
                        "room_temps_by_zone": room_temps_by_zone,
                    }
                else:
                    eval_load_btu = baseline_load_by_fuel_producer.get(
                        producer.id, load_btu
                    )

                try:
                    cost_mmbtu, _ = (
                        self.coordinator.economics.evaluate_delivery_unit_cost(
                            delivery_unit=emitter,
                            outdoor_temp_f=outdoor_temp,
                            tariffs=self.tariffs,
                            topology=self.topology,
                            load_btu=eval_load_btu,
                            telemetry=telemetry,
                            part_load=True,
                            safety_band_f=safety_band,
                            load_fraction=load_fraction,
                        )
                    )
                except (ZeroDivisionError, ValueError, TypeError):
                    continue
                if cost_mmbtu == float("inf") or cost_mmbtu < 0:
                    continue
                unit_costs[emitter.id] = cost_mmbtu
                active_cost = cost_mmbtu

                # For chosen/active dispatch cost, use actual dispatched ODU load fraction
                # (computed on the same space_loads basis) for heat pumps and actual active
                # efficiency for fossil producers.
                if (
                    isinstance(producer, InverterHeatPumpProducer)
                    and producer.id in effective_dispatched_odu_lfs
                    and effective_dispatched_odu_lfs.get(producer.id)
                    != baseline_odu_load_fractions.get(producer.id)
                ):
                    try:
                        dispatched_cost, _ = (
                            self.coordinator.economics.evaluate_delivery_unit_cost(
                                delivery_unit=emitter,
                                outdoor_temp_f=outdoor_temp,
                                tariffs=self.tariffs,
                                topology=self.topology,
                                load_btu=eval_load_btu,
                                telemetry={
                                    "odu_load_fractions": effective_dispatched_odu_lfs
                                },
                                part_load=True,
                                safety_band_f=safety_band,
                                load_fraction=load_fraction,
                            )
                        )
                        if dispatched_cost != float("inf") and dispatched_cost >= 0.0:
                            active_cost = dispatched_cost
                    except (ZeroDivisionError, ValueError, TypeError) as err:
                        _LOGGER.debug(
                            "Skipping dispatched ODU cost override for %s: %s",
                            emitter.id,
                            err,
                        )
                elif not isinstance(producer, InverterHeatPumpProducer) and plan:
                    p_dir = plan.producer_directives.get(producer.id)
                    if (
                        p_dir
                        and p_dir.is_active
                        and p_dir.estimated_efficiency is not None
                        and p_dir.estimated_efficiency > 0
                    ):
                        if hasattr(producer, "cost_per_mmbtu_at_efficiency"):
                            active_cost = producer.cost_per_mmbtu_at_efficiency(
                                self.tariffs, p_dir.estimated_efficiency
                            )
                        else:
                            f_type = getattr(
                                producer, "fuel_type", FuelType.NATURAL_GAS
                            )
                            if f_type == FuelType.PROPANE:
                                base_f = (
                                    self.tariffs.propane_cost_per_gal / 0.0915
                                    if self.tariffs.propane_cost_per_gal > 0
                                    else 0.0
                                )
                                active_cost = base_f / p_dir.estimated_efficiency
                            elif f_type == FuelType.OIL:
                                base_f = (
                                    self.tariffs.oil_cost_per_gal / 0.1385
                                    if self.tariffs.oil_cost_per_gal > 0
                                    else 0.0
                                )
                                active_cost = base_f / p_dir.estimated_efficiency
                            else:
                                active_cost = self.tariffs.gas_cost_per_therm / (
                                    p_dir.estimated_efficiency * 0.100
                                )
                active_unit_costs[emitter.id] = active_cost

                if isinstance(producer, InverterHeatPumpProducer):
                    hp_costs.append(cost_mmbtu)
                else:
                    fuel_costs.append(cost_mmbtu)

            # When a space has an HP emitter that is locked out by low ambient,
            # the pure-HP baseline falls back to COP=1.0 electric resistance heat.
            if has_hp_emitter and not hp_costs:
                elec_rate = self.tariffs.marginal_electric_cost(0.0)
                if elec_rate > 0:
                    hp_costs.append(elec_rate / 0.0034121416)

            if not unit_costs:
                continue

            s_dir = plan.space_directives.get(space.id) if plan else None
            active_e_ids = [
                e_id
                for e_id in (s_dir.active_delivery_unit_ids if s_dir else [])
                if e_id in active_unit_costs
            ]

            if len(active_e_ids) > 1:
                # Multi-source (e.g. rapid_recovery or capacity shortfall supplementation):
                # compute capacity-weighted blend across active delivery units.
                weighted_sum = 0.0
                weight_total = 0.0
                for e_id in active_e_ids:
                    em_obj, prod_obj = emitter_by_id[e_id]
                    cap_w = self._estimate_emitter_capacity_btu(
                        emitter=em_obj,
                        producer=prod_obj,
                        outdoor_temp=outdoor_temp,
                        room_temp=cond.current_temp,
                        load_btu=load_btu,
                        plan=plan,
                        call_minutes=boiler_call_mins.get(prod_obj.id, 0.0),
                    )
                    weighted_sum += active_unit_costs[e_id] * cap_w
                    weight_total += cap_w
                chosen_mmbtu = (
                    (weighted_sum / weight_total)
                    if weight_total > 0
                    else sum(active_unit_costs[e_id] for e_id in active_e_ids)
                    / len(active_e_ids)
                )
            elif len(active_e_ids) == 1:
                chosen_mmbtu = active_unit_costs[active_e_ids[0]]
            else:
                chosen_mmbtu = min(unit_costs.values())

            chosen_hr = mmbtu_hr * chosen_mmbtu
            optimal_mmbtu = min(active_unit_costs.values())
            optimal_hr = min(chosen_hr, mmbtu_hr * optimal_mmbtu)
            overhead_hr = max(0.0, chosen_hr - optimal_hr)

            total_chosen_hr += chosen_hr
            total_optimal_hr += optimal_hr
            total_overhead_hr += overhead_hr
            has_chosen = True

            is_rapid = bool(
                s_dir and s_dir.recovery_mode == RecoveryMode.RAPID_ALL_SOURCES
            )
            if is_rapid:
                any_rapid_recovery = True

            if overhead_hr >= 0.0005:
                if is_rapid:
                    overhead_reasons.append(f"Rapid recovery ({space.name})")
                elif s_dir and s_dir.supplemental_active:
                    overhead_reasons.append(
                        f"Capacity shortfall supplementation ({space.name})"
                    )
                elif space.shared_boiler_role == SharedBoilerRole.SECONDARY:
                    overhead_reasons.append(f"Shared boiler zone ({space.name})")
                else:
                    expl_list = (
                        plan.diagnostics.explanations
                        if (plan and plan.diagnostics and plan.diagnostics.explanations)
                        else []
                    )
                    space_name_l = space.name.lower()
                    space_expls = [
                        ex.lower() for ex in expl_list if space_name_l in ex.lower()
                    ]
                    if any("shortfall" in ex for ex in space_expls):
                        overhead_reasons.append(f"Capacity shortfall ({space.name})")
                    elif any("shared" in ex and "zone" in ex for ex in space_expls):
                        overhead_reasons.append(f"Shared boiler zone ({space.name})")
                    elif any(
                        "mode" in ex and ("lock" in ex or "odu" in ex)
                        for ex in space_expls
                    ):
                        overhead_reasons.append(f"ODU mode lock ({space.name})")
                    else:
                        overhead_reasons.append(f"Dispatch constraint ({space.name})")
            elif is_rapid:
                overhead_reasons.append(f"Rapid recovery ({space.name})")

            if fuel_costs:
                total_boiler_hr += mmbtu_hr * min(fuel_costs)
                total_chosen_with_boiler += chosen_hr
                has_boiler_baseline = True

            if hp_costs:
                total_hp_hr += mmbtu_hr * min(hp_costs)
                total_chosen_with_hp += chosen_hr
                has_hp_baseline = True

        savings_boiler_hr = (
            (total_boiler_hr - total_chosen_with_boiler)
            if has_boiler_baseline
            else None
        )
        savings_hp_hr = (
            (total_hp_hr - total_chosen_with_hp) if has_hp_baseline else None
        )
        gross_savings_boiler_hr = (
            max(0.0, savings_boiler_hr) if savings_boiler_hr is not None else None
        )
        gross_savings_hp_hr = (
            max(0.0, savings_hp_hr) if savings_hp_hr is not None else None
        )

        if any_rapid_recovery:
            dispatch_status = DispatchEfficiencyStatus.RAPID_RECOVERY
        elif total_overhead_hr >= 0.0005:
            dispatch_status = DispatchEfficiencyStatus.SUBOPTIMAL
            if not overhead_reasons:
                overhead_reasons.append("Dispatch constraint")
        else:
            dispatch_status = DispatchEfficiencyStatus.OPTIMIZED

        dispatch_overhead_reason = (
            "; ".join(dict.fromkeys(overhead_reasons)) if overhead_reasons else None
        )

        self.cost_estimates = {
            "chosen_cost_per_hr": round(total_chosen_hr, 4) if has_chosen else None,
            "optimal_cost_per_hr": round(total_optimal_hr, 4) if has_chosen else None,
            "comfort_overhead_cost_per_hr": (
                round(total_overhead_hr, 4) if has_chosen else None
            ),
            "fossil_fuel_baseline_cost_per_hr": (
                round(total_boiler_hr, 4) if has_boiler_baseline else None
            ),
            "heat_pump_baseline_cost_per_hr": (
                round(total_hp_hr, 4) if has_hp_baseline else None
            ),
            "savings_vs_fossil_fuel_per_hr": (
                round(savings_boiler_hr, 4) if savings_boiler_hr is not None else None
            ),
            "savings_vs_heat_pump_per_hr": (
                round(savings_hp_hr, 4) if savings_hp_hr is not None else None
            ),
            "gross_savings_vs_fossil_fuel_per_hr": (
                round(gross_savings_boiler_hr, 4)
                if gross_savings_boiler_hr is not None
                else None
            ),
            "gross_savings_vs_heat_pump_per_hr": (
                round(gross_savings_hp_hr, 4)
                if gross_savings_hp_hr is not None
                else None
            ),
            "total_heat_loss_btu_per_hr": round(total_heat_loss_btu, 1),
            "dispatch_status": dispatch_status.value,
            "dispatch_overhead_reason": dispatch_overhead_reason,
        }

        if dt_hours > 0.0:
            if has_chosen:
                self.cumulative_estimated_cost += total_chosen_hr * dt_hours
                self.cumulative_optimal_heating_cost += total_optimal_hr * dt_hours
                self.cumulative_comfort_overhead_cost += total_overhead_hr * dt_hours
            if has_boiler_baseline:
                self.cumulative_fossil_fuel_baseline_cost += total_boiler_hr * dt_hours
            if has_hp_baseline:
                self.cumulative_heat_pump_baseline_cost += total_hp_hr * dt_hours
            if savings_boiler_hr is not None:
                self.cumulative_savings_vs_fossil_fuel += savings_boiler_hr * dt_hours
            if savings_hp_hr is not None:
                self.cumulative_savings_vs_heat_pump += savings_hp_hr * dt_hours
            if gross_savings_boiler_hr is not None:
                self.cumulative_gross_savings_vs_fossil_fuel += (
                    gross_savings_boiler_hr * dt_hours
                )
            if gross_savings_hp_hr is not None:
                self.cumulative_gross_savings_vs_heat_pump += (
                    gross_savings_hp_hr * dt_hours
                )
        self._last_cost_eval_utc = now_utc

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
        """Inspect mapped physical hydronic thermostat states for live heating telemetry.

        Returns (has_phys_telemetry, phys_heating, earliest_recent_heating_since_utc).
        """
        if not self.topology:
            return False, False, None

        total_valid_entities = 0
        definitive_entities = 0
        phys_heating = False
        earliest_since: datetime | None = None
        # Only seed from state.last_changed on the first startup observation when recent
        # (within 2 hours), because thermostats left continuously in `heat` mode have stale
        # last_changed timestamps across idle -> heating cycles.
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
                raw_action = st.attributes.get("hvac_action")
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

        # Trust physical telemetry only when heating is directly observed OR every
        # non-unavailable mapped zone entity reported definitive telemetry.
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
                # Fallback when physical hvac_action telemetry is unavailable:
                # require both an active boiler directive AND at least one space
                # actively heating via this boiler (not merely standby on a cold day).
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
                    # Refresh ramped hydronic telemetry immediately so idle transition
                    # does not carry a 1-cycle stale supply temp or efficiency.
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

    async def async_evaluate(self, now: Any | None = None) -> None:
        """Runs the coordination cycle and dispatches commands to physical thermostats."""
        if await self._async_refresh_profiles(force=False):
            self.topology = await self.hass.async_add_executor_job(self._build_topology)
            self.coordinator = DualFuelCoordinator(self.topology, CoordinatorConfig())

        now_utc = dt_util.utcnow()
        outdoor_temp, _source, _eid = self.resolve_outdoor_temp(
            now_utc=now_utc, update_state=True
        )
        self.tariffs = self.get_current_tariffs()

        # Reconcile boiler call timers against live physical telemetry before snapshotting
        # so idle transitions clear immediately (no 1-cycle stale lag) and startup seeds cleanly.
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

        # Dispatch commands to subsidiary thermostats
        await self._dispatch_subsidiary_commands(plan, not self.control_enabled)

        # Update virtual climate entity states
        for s_id, entity in self.space_entities.items():
            s_dir = plan.space_directives.get(s_id)
            entity.update_from_directive(s_dir, plan.diagnostics)
            if getattr(entity, "hass", None) is not None:
                entity.async_write_ha_state()

        # Update diagnostic sensor entities
        for sensor in self.sensor_entities:
            if getattr(sensor, "hass", None) is not None:
                sensor.async_write_ha_state()

    async def _dispatch_subsidiary_commands(self, plan: Any, dry_run: bool) -> None:
        """Actuates physical climate entities according to plan directives."""
        # Index spaces by s_id for quick lookup
        spaces_by_id = {s[CONF_ID]: s for s in self.spaces_config}

        # 1. Hydronic Boiler Zones
        # Key active zones by (producer_id, zone_id) to avoid cross-boiler collisions,
        # and deduplicate by physical thermostat entity_id so shared-zone SECONDARY
        # emitters never overwrite the PRIMARY space's target temperature.
        active_boiler_zones: set[tuple[str, str]] = set()
        for p_id, prod_dir in plan.producer_directives.items():
            if prod_dir.active_zones:
                for z_id in prod_dir.active_zones:
                    active_boiler_zones.add((p_id, z_id))

        emitter_producer_map: dict[str, str] = {}
        emitter_space_role: dict[str, tuple[str, SharedBoilerRole]] = {}
        if self.topology:
            for space in self.topology.spaces:
                for em in space.emitters:
                    emitter_producer_map[em.id] = em.producer_id
                    emitter_space_role[em.id] = (space.id, space.shared_boiler_role)

        role_priority = {
            SharedBoilerRole.PRIMARY: 0,
            SharedBoilerRole.INDEPENDENT: 1,
            SharedBoilerRole.SECONDARY: 2,
        }

        hydronic_by_entity: dict[str, list[str]] = {}
        for e_id, e_type in self.emitter_types.items():
            if e_type != EmitterConfigType.HYDRONIC.value:
                continue
            entity_id = self.emitter_entity_map.get(e_id)
            if not entity_id:
                continue
            hydronic_by_entity.setdefault(entity_id, []).append(e_id)

        for entity_id, e_ids in hydronic_by_entity.items():
            state = self.hass.states.get(entity_id)
            active_e_ids = [
                cand_id
                for cand_id in e_ids
                if (
                    emitter_producer_map.get(cand_id),
                    self.emitter_zones.get(cand_id, "z1"),
                )
                in active_boiler_zones
            ]

            if active_e_ids:
                # Pick canonical calling emitter for this physical thermostat,
                # preferring PRIMARY > INDEPENDENT > SECONDARY.
                active_e_ids.sort(
                    key=lambda cid: role_priority.get(
                        emitter_space_role.get(cid, ("", SharedBoilerRole.INDEPENDENT))[
                            1
                        ],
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
                ideal_temp = target_temp + self.emitter_offsets.get(e_id, 0.0)

                # Check min/max clamping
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
                    if e_id not in self._cycling_logged:
                        _LOGGER.warning(
                            "Hydronic %s: ideal_temp %.1f clamped to %.1f (min=%s, max=%s). Engaging setpoint cycling.",
                            entity_id,
                            ideal_temp,
                            clamped_temp,
                            mn,
                            mx,
                        )
                        self._cycling_logged.add(e_id)

                    curr_space_temp = (
                        self.get_space_temp_synthesis(calling_s_conf).comfort_temp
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
                            self._cycling_state.pop(cand_id, None)
                            self._cycling_logged.discard(cand_id)
                        # Fallback normal actuation
                        curr_mode = state.state if state else None
                        curr_temp = (
                            state.attributes.get("temperature") if state else None
                        )
                        if curr_mode != "heat":
                            _LOGGER.info("Set hydronic %s to hvac_mode heat", entity_id)
                            if not dry_run:
                                await self.hass.services.async_call(
                                    "climate",
                                    "set_hvac_mode",
                                    {"entity_id": entity_id, "hvac_mode": "heat"},
                                    blocking=True,
                                )
                        if curr_temp != clamped_temp:
                            _LOGGER.info(
                                "Set hydronic %s to heat target %s",
                                entity_id,
                                clamped_temp,
                            )
                            if not dry_run:
                                await self.hass.services.async_call(
                                    "climate",
                                    "set_temperature",
                                    {
                                        "entity_id": entity_id,
                                        "temperature": clamped_temp,
                                        "hvac_mode": "heat",
                                    },
                                    blocking=True,
                                )
                    else:
                        # Cycling hysteresis for heating
                        on_threshold = ideal_temp - self.cycling_band
                        off_threshold = ideal_temp + self.cycling_band
                        cycle_on_temp = (
                            max(off_threshold, mn) if mn is not None else off_threshold
                        )
                        for cand_id in e_ids:
                            if cand_id != e_id:
                                self._cycling_state.pop(cand_id, None)
                                self._cycling_logged.discard(cand_id)
                        currently_on = self._cycling_state.setdefault(e_id, False)

                        if not currently_on and curr_space_temp < on_threshold:
                            self._cycling_state[e_id] = True
                            _LOGGER.info(
                                "Cycling ON hydronic %s: space_temp %.1f < on_thresh %.1f (setpoint=%.1f)",
                                entity_id,
                                curr_space_temp,
                                on_threshold,
                                cycle_on_temp,
                            )
                            if not dry_run:
                                await self.hass.services.async_call(
                                    "climate",
                                    "set_hvac_mode",
                                    {"entity_id": entity_id, "hvac_mode": "heat"},
                                    blocking=True,
                                )
                                await self.hass.services.async_call(
                                    "climate",
                                    "set_temperature",
                                    {
                                        "entity_id": entity_id,
                                        "temperature": cycle_on_temp,
                                        "hvac_mode": "heat",
                                    },
                                    blocking=True,
                                )
                        elif currently_on and curr_space_temp >= off_threshold:
                            self._cycling_state[e_id] = False
                            _LOGGER.info(
                                "Cycling OFF hydronic %s: space_temp %.1f >= off_thresh %.1f",
                                entity_id,
                                curr_space_temp,
                                off_threshold,
                            )
                            if not dry_run:
                                await self.hass.services.async_call(
                                    "climate",
                                    "set_hvac_mode",
                                    {"entity_id": entity_id, "hvac_mode": "off"},
                                    blocking=True,
                                )
                        elif currently_on:
                            # Hold ON state: ensure mode is heat and setpoint is cycle_on_temp
                            curr_mode = state.state if state else None
                            curr_temp = (
                                state.attributes.get("temperature") if state else None
                            )
                            if curr_mode != "heat" and not dry_run:
                                await self.hass.services.async_call(
                                    "climate",
                                    "set_hvac_mode",
                                    {"entity_id": entity_id, "hvac_mode": "heat"},
                                    blocking=True,
                                )
                            if curr_temp != cycle_on_temp and not dry_run:
                                await self.hass.services.async_call(
                                    "climate",
                                    "set_temperature",
                                    {
                                        "entity_id": entity_id,
                                        "temperature": cycle_on_temp,
                                        "hvac_mode": "heat",
                                    },
                                    blocking=True,
                                )
                        else:
                            # Hold OFF state
                            if state and state.state != "off" and not dry_run:
                                await self.hass.services.async_call(
                                    "climate",
                                    "set_hvac_mode",
                                    {"entity_id": entity_id, "hvac_mode": "off"},
                                    blocking=True,
                                )
                else:
                    # Not clamped: clear cycling tracking for all emitters on this entity
                    for cand_id in e_ids:
                        self._cycling_state.pop(cand_id, None)
                        self._cycling_logged.discard(cand_id)

                    curr_mode = state.state if state else None
                    curr_temp = state.attributes.get("temperature") if state else None

                    if curr_mode != "heat":
                        _LOGGER.info("Set hydronic %s to hvac_mode heat", entity_id)
                        if not dry_run:
                            await self.hass.services.async_call(
                                "climate",
                                "set_hvac_mode",
                                {"entity_id": entity_id, "hvac_mode": "heat"},
                                blocking=True,
                            )
                    if curr_temp != clamped_temp:
                        _LOGGER.info(
                            "Set hydronic %s to heat target %s", entity_id, clamped_temp
                        )
                        if not dry_run:
                            await self.hass.services.async_call(
                                "climate",
                                "set_temperature",
                                {
                                    "entity_id": entity_id,
                                    "temperature": clamped_temp,
                                    "hvac_mode": "heat",
                                },
                                blocking=True,
                            )
            else:
                # Hydronic zone inactive -> clear cycling and set hvac_mode: "off"
                for cand_id in e_ids:
                    self._cycling_state.pop(cand_id, None)
                    self._cycling_logged.discard(cand_id)
                if state and state.state != "off":
                    _LOGGER.info("Set hydronic %s to off", entity_id)
                    if not dry_run:
                        await self.hass.services.async_call(
                            "climate",
                            "set_hvac_mode",
                            {"entity_id": entity_id, "hvac_mode": "off"},
                            blocking=True,
                        )

        # 2. Mini-Split Indoor Heads
        spaces_topo_by_id = (
            {sp.id: sp for sp in self.topology.spaces} if self.topology else {}
        )
        for s_id, s_dir in plan.space_directives.items():
            s_conf = spaces_by_id.get(s_id)
            topo_space = spaces_topo_by_id.get(s_id)
            if topo_space is not None:
                space_mini_split_ids = [
                    em.id
                    for em in topo_space.emitters
                    if self.emitter_types.get(em.id)
                    == EmitterConfigType.MINI_SPLIT.value
                ]
            else:
                space_mini_split_ids = [
                    e_id
                    for e_id, e_type in self.emitter_types.items()
                    if e_type == EmitterConfigType.MINI_SPLIT.value
                    and e_id.startswith(f"{s_id}_")
                ]
            for e_id in space_mini_split_ids:
                entity_id = self.emitter_entity_map.get(e_id)
                if not entity_id:
                    continue
                state = self.hass.states.get(entity_id)

                if (
                    e_id in s_dir.active_delivery_unit_ids
                    and s_dir.hvac_mode != HvacMode.OFF
                ):
                    desired_mode = s_dir.hvac_mode.value
                    base_temp = s_dir.target_temp or (
                        DEFAULT_HEAT_TO if desired_mode == "heat" else DEFAULT_COOL_TO
                    )
                    ideal_temp = base_temp + self.emitter_offsets.get(e_id, 0.0)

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
                        self._overshoot_standby.discard(e_id)
                        if e_id not in self._cycling_logged:
                            _LOGGER.warning(
                                "Mini-split %s: ideal_temp %.1f clamped to %.1f (min=%s, max=%s)."
                                " Engaging setpoint cycling.",
                                entity_id,
                                ideal_temp,
                                clamped_temp,
                                mn,
                                mx,
                            )
                            self._cycling_logged.add(e_id)

                        curr_space_temp = (
                            self.get_space_temp_synthesis(s_conf).comfort_temp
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
                            if e_id in self._cycling_state:
                                del self._cycling_state[e_id]
                            # Normal fallback actuation
                            curr_mode = state.state if state else None
                            curr_temp = (
                                state.attributes.get("temperature") if state else None
                            )
                            if curr_mode != desired_mode:
                                _LOGGER.info(
                                    "Set mini-split %s mode to %s",
                                    entity_id,
                                    desired_mode,
                                )
                                if not dry_run:
                                    await self.hass.services.async_call(
                                        "climate",
                                        "set_hvac_mode",
                                        {
                                            "entity_id": entity_id,
                                            "hvac_mode": desired_mode,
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
                                    await self.hass.services.async_call(
                                        "climate",
                                        "set_temperature",
                                        {
                                            "entity_id": entity_id,
                                            "temperature": clamped_temp,
                                        },
                                        blocking=True,
                                    )
                        else:
                            currently_on = self._cycling_state.setdefault(e_id, False)

                            if desired_mode == "heat":
                                on_threshold = ideal_temp - self.cycling_band
                                off_threshold = ideal_temp + self.cycling_band
                                cycle_on_temp = (
                                    max(off_threshold, mn)
                                    if mn is not None
                                    else off_threshold
                                )

                                if not currently_on and curr_space_temp < on_threshold:
                                    self._cycling_state[e_id] = True
                                    _LOGGER.info(
                                        "Cycling ON mini-split %s: space_temp %.1f < on_thresh %.1f "
                                        "(heat setpoint=%.1f)",
                                        entity_id,
                                        curr_space_temp,
                                        on_threshold,
                                        cycle_on_temp,
                                    )
                                    if not dry_run:
                                        await self.hass.services.async_call(
                                            "climate",
                                            "set_hvac_mode",
                                            {
                                                "entity_id": entity_id,
                                                "hvac_mode": "heat",
                                            },
                                            blocking=True,
                                        )
                                        await self.hass.services.async_call(
                                            "climate",
                                            "set_temperature",
                                            {
                                                "entity_id": entity_id,
                                                "temperature": cycle_on_temp,
                                            },
                                            blocking=True,
                                        )
                                elif currently_on and curr_space_temp >= off_threshold:
                                    self._cycling_state[e_id] = False
                                    _LOGGER.info(
                                        "Cycling OFF mini-split %s: space_temp %.1f >= off_thresh %.1f",
                                        entity_id,
                                        curr_space_temp,
                                        off_threshold,
                                    )
                                    if not dry_run:
                                        await self.hass.services.async_call(
                                            "climate",
                                            "set_hvac_mode",
                                            {
                                                "entity_id": entity_id,
                                                "hvac_mode": "off",
                                            },
                                            blocking=True,
                                        )
                                elif currently_on:
                                    curr_mode = state.state if state else None
                                    curr_temp = (
                                        state.attributes.get("temperature")
                                        if state
                                        else None
                                    )
                                    if curr_mode != "heat" and not dry_run:
                                        await self.hass.services.async_call(
                                            "climate",
                                            "set_hvac_mode",
                                            {
                                                "entity_id": entity_id,
                                                "hvac_mode": "heat",
                                            },
                                            blocking=True,
                                        )
                                    if curr_temp != cycle_on_temp and not dry_run:
                                        await self.hass.services.async_call(
                                            "climate",
                                            "set_temperature",
                                            {
                                                "entity_id": entity_id,
                                                "temperature": cycle_on_temp,
                                            },
                                            blocking=True,
                                        )
                                else:
                                    if state and state.state != "off" and not dry_run:
                                        await self.hass.services.async_call(
                                            "climate",
                                            "set_hvac_mode",
                                            {
                                                "entity_id": entity_id,
                                                "hvac_mode": "off",
                                            },
                                            blocking=True,
                                        )
                            else:
                                # desired_mode == "cool"
                                on_threshold = ideal_temp + self.cycling_band
                                off_threshold = ideal_temp - self.cycling_band
                                cycle_on_temp = (
                                    min(off_threshold, mx)
                                    if mx is not None
                                    else off_threshold
                                )

                                if not currently_on and curr_space_temp > on_threshold:
                                    self._cycling_state[e_id] = True
                                    _LOGGER.info(
                                        "Cycling ON mini-split %s: space_temp %.1f > on_thresh %.1f "
                                        "(cool setpoint=%.1f)",
                                        entity_id,
                                        curr_space_temp,
                                        on_threshold,
                                        cycle_on_temp,
                                    )
                                    if not dry_run:
                                        await self.hass.services.async_call(
                                            "climate",
                                            "set_hvac_mode",
                                            {
                                                "entity_id": entity_id,
                                                "hvac_mode": "cool",
                                            },
                                            blocking=True,
                                        )
                                        await self.hass.services.async_call(
                                            "climate",
                                            "set_temperature",
                                            {
                                                "entity_id": entity_id,
                                                "temperature": cycle_on_temp,
                                            },
                                            blocking=True,
                                        )
                                elif currently_on and curr_space_temp <= off_threshold:
                                    self._cycling_state[e_id] = False
                                    _LOGGER.info(
                                        "Cycling OFF mini-split %s: space_temp %.1f <= off_thresh %.1f",
                                        entity_id,
                                        curr_space_temp,
                                        off_threshold,
                                    )
                                    if not dry_run:
                                        await self.hass.services.async_call(
                                            "climate",
                                            "set_hvac_mode",
                                            {
                                                "entity_id": entity_id,
                                                "hvac_mode": "off",
                                            },
                                            blocking=True,
                                        )
                                elif currently_on:
                                    curr_mode = state.state if state else None
                                    curr_temp = (
                                        state.attributes.get("temperature")
                                        if state
                                        else None
                                    )
                                    if curr_mode != "cool" and not dry_run:
                                        await self.hass.services.async_call(
                                            "climate",
                                            "set_hvac_mode",
                                            {
                                                "entity_id": entity_id,
                                                "hvac_mode": "cool",
                                            },
                                            blocking=True,
                                        )
                                    if curr_temp != cycle_on_temp and not dry_run:
                                        await self.hass.services.async_call(
                                            "climate",
                                            "set_temperature",
                                            {
                                                "entity_id": entity_id,
                                                "temperature": cycle_on_temp,
                                            },
                                            blocking=True,
                                        )
                                else:
                                    if state and state.state != "off" and not dry_run:
                                        await self.hass.services.async_call(
                                            "climate",
                                            "set_hvac_mode",
                                            {
                                                "entity_id": entity_id,
                                                "hvac_mode": "off",
                                            },
                                            blocking=True,
                                        )
                    else:
                        # Not clamped: clear clamping-cycling tracking
                        if e_id in self._cycling_state:
                            del self._cycling_state[e_id]
                        self._cycling_logged.discard(e_id)

                        # Heating overshoot standby hysteresis: command mini-split OFF
                        # (stopping thermo-off fan & closing louver) when space temp sits
                        # well above space target `base_temp` to mitigate multi-split bleed.
                        curr_space_temp = (
                            self.get_space_temp_synthesis(s_conf).comfort_temp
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
                            off_thresh = base_temp + self.MINI_SPLIT_OVERSHOOT_OFF_F
                            rearm_thresh = base_temp + self.MINI_SPLIT_OVERSHOOT_REARM_F
                            if (
                                e_id not in self._overshoot_standby
                                and curr_space_temp >= off_thresh
                            ):
                                self._overshoot_standby.add(e_id)
                                _LOGGER.info(
                                    "Overshoot standby OFF mini-split %s: "
                                    "space_temp %.1f >= %.1f (target=%.1f)",
                                    entity_id,
                                    curr_space_temp,
                                    off_thresh,
                                    base_temp,
                                )
                            elif (
                                e_id in self._overshoot_standby
                                and curr_space_temp <= rearm_thresh
                            ):
                                self._overshoot_standby.discard(e_id)
                                _LOGGER.info(
                                    "Overshoot standby re-arming mini-split %s: "
                                    "space_temp %.1f <= %.1f (target=%.1f)",
                                    entity_id,
                                    curr_space_temp,
                                    rearm_thresh,
                                    base_temp,
                                )
                        else:
                            self._overshoot_standby.discard(e_id)

                        if e_id in self._overshoot_standby:
                            if state and state.state != HVACMode.OFF and not dry_run:
                                await self.hass.services.async_call(
                                    "climate",
                                    "set_hvac_mode",
                                    {
                                        "entity_id": entity_id,
                                        "hvac_mode": HVACMode.OFF,
                                    },
                                    blocking=True,
                                )
                            continue

                        curr_mode = state.state if state else None
                        curr_temp = (
                            state.attributes.get("temperature") if state else None
                        )

                        if curr_mode != desired_mode:
                            _LOGGER.info(
                                "Set mini-split %s mode to %s", entity_id, desired_mode
                            )
                            if not dry_run:
                                await self.hass.services.async_call(
                                    "climate",
                                    "set_hvac_mode",
                                    {"entity_id": entity_id, "hvac_mode": desired_mode},
                                    blocking=True,
                                )
                        if curr_temp != clamped_temp:
                            _LOGGER.info(
                                "Set mini-split %s target temp to %s",
                                entity_id,
                                clamped_temp,
                            )
                            if not dry_run:
                                await self.hass.services.async_call(
                                    "climate",
                                    "set_temperature",
                                    {
                                        "entity_id": entity_id,
                                        "temperature": clamped_temp,
                                    },
                                    blocking=True,
                                )
                else:
                    # Mini-split head inactive -> clear cycling/standby and set hvac_mode: "off"
                    if e_id in self._cycling_state:
                        del self._cycling_state[e_id]
                    self._cycling_logged.discard(e_id)
                    self._overshoot_standby.discard(e_id)
                    if state and state.state != "off":
                        _LOGGER.info("Set mini-split %s mode to off", entity_id)
                        if not dry_run:
                            await self.hass.services.async_call(
                                "climate",
                                "set_hvac_mode",
                                {"entity_id": entity_id, "hvac_mode": "off"},
                                blocking=True,
                            )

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
        """Handles schedule block transitions."""
        entity_id = event.data.get("entity_id")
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
        if new_val not in ("on", "off") or new_val == old_val:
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

    # Forward platform setup to climate and sensor
    hass.async_create_task(
        discovery.async_load_platform(hass, Platform.CLIMATE, DOMAIN, {}, config)
    )
    hass.async_create_task(
        discovery.async_load_platform(hass, Platform.SENSOR, DOMAIN, {}, config)
    )

    # Listen to schedule transitions
    if manager.schedule_entities:
        from homeassistant.helpers.event import async_track_state_change_event

        async_track_state_change_event(
            hass, list(manager.schedule_entities), manager.async_handle_schedule_change
        )

    # Trigger evaluation once Home Assistant is fully started and entity states are ready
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

        # Summarize the plan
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


def async_register_services(hass: HomeAssistant) -> None:
    """Register hvac_fusion integration services."""
    if not hass.services.has_service(DOMAIN, "acquire_schedule_lock"):

        async def handle_acquire_lock(call: ServiceCall) -> None:
            schedule_id = call.data.get("schedule_id", "")
            duration = int(call.data.get("duration", 300))
            if manager := get_manager(hass):
                manager.acquire_schedule_lock(schedule_id, duration)

        hass.services.async_register(
            DOMAIN,
            "acquire_schedule_lock",
            handle_acquire_lock,
        )

    if not hass.services.has_service(DOMAIN, "release_schedule_lock"):

        async def handle_release_lock(call: ServiceCall) -> None:
            schedule_id = call.data.get("schedule_id", "")
            if manager := get_manager(hass):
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

            target_entities = call.data.get("entity_id")
            if isinstance(target_entities, str):
                target_entities = [target_entities]
            elif target_entities is None:
                target_entities = []

            manager = get_manager(hass)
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
            target_entities = call.data.get("entity_id")
            if isinstance(target_entities, str):
                target_entities = [target_entities]
            elif target_entities is None:
                target_entities = []

            manager = get_manager(hass)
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
            target_entities = call.data.get("entity_id")
            if isinstance(target_entities, str):
                target_entities = [target_entities]
            elif target_entities is None:
                target_entities = []

            manager = get_manager(hass)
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
            target_entities = call.data.get("entity_id")
            if isinstance(target_entities, str):
                target_entities = [target_entities]
            elif target_entities is None:
                target_entities = []

            manager = get_manager(hass)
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

            manager = get_manager(hass)
            if not manager:
                return

            target_keys = ("entity_id", "area_id", "device_id", "floor_id", "label_id")
            has_explicit_target = any(call.data.get(k) is not None for k in target_keys)

            resolved_entity_ids: set[str] = set()
            raw_entity_ids: set[str] = set()
            target_all = not has_explicit_target

            if has_explicit_target:
                raw_eid = call.data.get("entity_id")
                if raw_eid == ENTITY_MATCH_ALL or (
                    isinstance(raw_eid, list) and ENTITY_MATCH_ALL in raw_eid
                ):
                    target_all = True
                else:
                    try:
                        resolved_entity_ids = set(await async_extract_entity_ids(call))
                    except Exception as err:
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

        # Replay any runtime-registered dynamic presets (e.g. from hvac_butler)
        # so in-place config reloads do not drop active companion presets.
        for target, presets in list(
            hass.data[DOMAIN].get("dynamic_presets", {}).items()
        ):
            for preset_name, schedule_entity in list(presets.items()):
                await manager.async_register_space_preset(
                    target, preset_name, schedule_entity
                )

    # Listen to schedule transitions
    if manager.schedule_entities:
        from homeassistant.helpers.event import async_track_state_change_event

        entry.async_on_unload(
            async_track_state_change_event(
                hass,
                list(manager.schedule_entities),
                manager.async_handle_schedule_change,
            )
        )

    # Listen to window/door sensor open/close transitions for immediate interlock response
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
