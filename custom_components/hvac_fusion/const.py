"""Constants, enums, bounds, and pure-Python utility helpers for HVAC Fusion."""

from __future__ import annotations

import math
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Any

DOMAIN = "hvac_fusion"


class DispatchEfficiencyStatus(StrEnum):
    """Economic efficiency classification of the current dispatch plan."""

    OPTIMIZED = "optimized"
    RAPID_RECOVERY = "rapid_recovery"
    SUBOPTIMAL = "suboptimal"


class ProducerStatus(StrEnum):
    """Operational state reported by HvacFusionProducerSensor."""

    IDLE = "idle"
    HEATING = "heating"
    COOLING = "cooling"
    ACTIVE = "active"
    LOCKED_OUT = "locked_out"
    OFFLINE = "offline"


class ActiveSourceType(StrEnum):
    """Canonical active energy source category for a living space."""

    HEAT_PUMP = "heat_pump"
    FOSSIL = "fossil"
    HYBRID = "hybrid"


class DegreeDayKind(StrEnum):
    """Canonical heating vs. cooling degree-day direction."""

    HEATING = "heating"
    COOLING = "cooling"


class EmitterConfigType(StrEnum):
    """Configured emitter hardware category in space config."""

    MINI_SPLIT = "mini_split"
    HYDRONIC = "hydronic"
    FURNACE = "furnace"


class ComfortBoostFeeling(StrEnum):
    """Direction of a temporary space comfort boost request."""

    TOO_COLD = "too_cold"
    TOO_HOT = "too_hot"


class OutdoorTempSource(StrEnum):
    """Provenance of the currently resolved outdoor temperature reading."""

    PRIMARY = "primary"
    FALLBACK = "fallback"
    CACHED = "cached"
    UNAVAILABLE = "unavailable"


class TempSensorKind(StrEnum):
    """Physical mounting / airflow archetype for a space temperature sensor."""

    AMBIENT = "ambient"
    WALL_BOX = "wall_box"
    EMITTER_ONBOARD = "emitter_onboard"


class OccupancySensorKind(StrEnum):
    """Archetype governing ramp-up, vacancy dwell, and vacancy-proof ability."""

    OCCUPANCY = "occupancy"
    PRESENCE = "presence"
    MOTION = "motion"
    SUPPLEMENTAL = "supplemental"


class RoomSelector(StrEnum):
    """Dynamic (floating) room target selectors for space sensing overrides."""

    ALL = "all"
    STANDBY = "standby"
    COLDEST = "coldest"
    OCCUPIED = "occupied"
    UNOCCUPIED = "unoccupied"


class RoomOccupancyOverride(StrEnum):
    """Forced room occupancy certainty state for a space sensing override."""

    OCCUPIED = "occupied"
    UNOCCUPIED = "unoccupied"
    NEUTRAL = "neutral"


class RoomOverrideEventKind(StrEnum):
    """Lifecycle and tight-deadband event kinds recorded in room override history."""

    SET = "set"
    REPLACED = "replaced"
    CLEARED = "cleared"
    EXPIRED = "expired"
    DEADBAND_CLIPPED = "deadband_clipped"


class SensorCompensationFallbackReason(StrEnum):
    """Reason closed-loop emitter sensor compensation reverted to base setpoint."""

    NO_SPACE_CONFIG = "no_space_config"
    SYNTHESIS_UNAVAILABLE = "synthesis_unavailable"
    DEGRADED_SYNTHESIS = "degraded_synthesis"
    EMITTER_STATE_UNAVAILABLE = "emitter_state_unavailable"
    EMITTER_TEMP_UNAVAILABLE = "emitter_temp_unavailable"
    MINI_SPLIT_OFF_UNPURGED = "mini_split_off_unpurged"
    COMPENSATION_ERROR = "compensation_error"


class AdvisorGuideSource(StrEnum):
    """Provenance of a loaded Advisor guide Markdown document."""

    REMOTE = "remote"
    CACHED = "cached"
    BUNDLED = "bundled"


class ProfileCatalogSource(StrEnum):
    """Provenance of a producer profile or schema returned over MCP."""

    REMOTE = "remote"
    CUSTOM = "custom"
    BUNDLED = "bundled"
    CACHED = "cached"


class RecoverySourceKind(StrEnum):
    """Heating source category reported in modeled space recovery rates."""

    HEAT_PUMP = "heat_pump"
    BOILER = "boiler"
    FURNACE = "furnace"
    ALL_SOURCES = "all_sources"


class RecoveryRateUnavailableReason(StrEnum):
    """Reason a modeled space recovery rate could not be computed for a source."""

    LOCKED_OUT_BELOW_OPERATING_ENVELOPE = "locked_out_below_operating_envelope"
    PRODUCER_OFFLINE = "producer_offline"
    HYDRONIC_ELEMENTS_NOT_CONFIGURED = "hydronic_elements_not_configured"
    SHARED_BOILER_SECONDARY = "shared_boiler_secondary"
    NON_MODULATING_BOILER = "non_modulating_boiler"


class ScheduleOrigin(StrEnum):
    """Storage backend origin of a Home Assistant schedule.* entity."""

    STORAGE = "storage"
    YAML = "yaml"
    UNKNOWN = "unknown"


class HistoryEntityRole(StrEnum):
    """Scoped role of an entity exposed by hvac_fusion__get_state_history."""

    SPACE_CLIMATE = "space_climate"
    PRODUCER_SENSOR = "producer_sensor"
    DIAGNOSTIC_SENSOR = "diagnostic_sensor"
    PHYSICAL_EMITTER = "physical_emitter"
    SPACE_TEMP_SENSOR = "space_temp_sensor"
    OCCUPANCY_SENSOR = "occupancy_sensor"
    WINDOW_SENSOR = "window_sensor"
    OUTDOOR_SENSOR = "outdoor_sensor"


def as_utc(dt: datetime) -> datetime:
    """Normalize a datetime to timezone-aware UTC (assuming UTC if naive)."""
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def parse_finite_float(val: Any) -> float | None:
    """Parse a finite non-boolean numeric value, returning None if invalid."""
    if isinstance(val, bool) or not isinstance(val, (int, float, str)):
        return None
    try:
        parsed = float(val)
    except (ValueError, TypeError, OverflowError):
        return None
    return parsed if math.isfinite(parsed) else None


CONF_OUTDOOR_TEMPERATURE_ENTITY = "outdoor_temperature_entity"
CONF_OUTDOOR_TEMPERATURE_FALLBACK_ENTITIES = "outdoor_temperature_fallback_entities"

OUTDOOR_TEMP_STALE_AFTER = timedelta(hours=2)
OUTDOOR_TEMP_READING_TTL = timedelta(minutes=90)
OUTDOOR_TEMP_REPAIR_THRESHOLD = timedelta(minutes=30)
OUTDOOR_TEMP_UNAVAILABLE_ISSUE_ID = "outdoor_temp_unavailable"

# Space temperature synthesis timing & uncertainty constants
SENSOR_STALE_AFTER = timedelta(minutes=45)
SENSOR_MAX_STALE_AGE = timedelta(hours=6)
EMITTER_ON_PURGE_DURATION = timedelta(minutes=1)
EMITTER_OFF_COAST_DURATION = timedelta(minutes=10)
OCCUPANCY_RAMP_UP_OCCUPANCY = timedelta(minutes=0)
OCCUPANCY_RAMP_UP_PRESENCE = timedelta(minutes=1)
OCCUPANCY_RAMP_UP_MOTION = timedelta(minutes=3)
OCCUPANCY_GRACE_OFF_DURATION = timedelta(minutes=5)
OCCUPANCY_DECAY_DURATION = timedelta(minutes=10)
OCCUPANCY_RAMP_DOWN_OCCUPANCY = timedelta(minutes=25)
OCCUPANCY_RAMP_DOWN_PRESENCE = timedelta(minutes=20)
OCCUPANCY_RAMP_DOWN_MOTION = timedelta(minutes=25)
OCCUPANCY_SUPPLEMENTAL_CAP = 70.0
OCCUPANCY_CONTRADICTION_THRESHOLD = 50.0
ROOM_SPATIAL_SIGMA_FLOOR_F = 1.0
EMITTER_OFF_OUTDOOR_COUPLING_K = 0.14
EMITTER_OFF_MAX_BIAS_F = 10.0
EMITTER_OFF_UNKNOWN_OUTDOOR_BIAS_F = 5.0
OUTLIER_MEDIAN_DEVIATION_F = 4.0
SYNTHESIS_DEGRADED_UNCERTAINTY_F = 2.5
MIN_PLAUSIBLE_INDOOR_TEMP_F = 32.0
MAX_PLAUSIBLE_INDOOR_TEMP_F = 130.0
OCCUPIED_SELECTOR_THRESHOLD = 50.0

# Shared numeric validation bounds (Config Flow, MCP schemas, calibration & schedule I/O)
MIN_SETPOINT_F = 45.0
MAX_SETPOINT_F = 90.0
MIN_ENVELOPE_SCORE = 1.0
MAX_ENVELOPE_SCORE = 10.0
MIN_THERMAL_MASS = 1.0
MAX_THERMAL_MASS = 5.0
MIN_LOAD_FACTOR = 0.2
MAX_LOAD_FACTOR = 3.0
MIN_PRIORITY = 1
MAX_PRIORITY = 10
MIN_BOILER_FLOW_GPM = 1.0
MAX_BOILER_FLOW_GPM = 40.0
MIN_ZONE_FLOW_GPM = 0.5
MAX_ZONE_FLOW_GPM = 25.0
MIN_EMITTER_OFFSET_F = -15.0
MAX_EMITTER_OFFSET_F = 15.0

CONF_TARIFFS = "tariffs"
CONF_GAS_COST_PER_THERM = "gas_cost_per_therm"
CONF_PROPANE_COST_PER_GAL = "propane_cost_per_gal"
CONF_OIL_COST_PER_GAL = "oil_cost_per_gal"
CONF_ELECTRIC_COST_PER_KWH = "electric_cost_per_kwh"
CONF_ELECTRIC_RATE_SENSOR = "electric_rate_sensor"
CONF_GAS_RATE_SENSOR = "gas_rate_sensor"
CONF_PROPANE_RATE_SENSOR = "propane_rate_sensor"
CONF_OIL_RATE_SENSOR = "oil_rate_sensor"
CONF_CONTROL_ENABLED = "control_enabled"
CONF_FUEL_TYPE = "fuel_type"
CONF_HAS_OUTDOOR_RESET = "has_outdoor_reset"
CONF_PRIMARY_FLOW_GPM = "primary_flow_gpm"
CONF_HYDRONIC_TYPE = "hydronic_type"
CONF_RESET_MODE = "reset_mode"
CONF_DEMAND_RAMP_BASE_TEMP_F = "demand_ramp_base_temp_f"
CONF_DEMAND_RAMP_RATE_F_PER_MIN = "demand_ramp_rate_f_per_min"
CONF_DEMAND_RAMP_MAX_TEMP_F = "demand_ramp_max_temp_f"
CONF_LOAD_FACTOR = "load_factor"
CONF_HYDRONIC_ELEMENTS = "hydronic_elements"
CONF_DESIGN_GPM = "design_gpm"
CONF_HEAT_PUMP_SAFETY_BAND_F = "heat_pump_safety_band_f"
DEFAULT_HEAT_PUMP_SAFETY_BAND_F = 5.0
CONF_FREEZE_PROTECTION_TEMP_F = "freeze_protection_temp_f"
DEFAULT_FREEZE_PROTECTION_TEMP_F = 45.0
MIN_FREEZE_PROTECTION_TEMP_F = 0.0
MAX_FREEZE_PROTECTION_TEMP_F = 60.0
CONF_OFFLINE = "offline"

# Generic modulating boiler defaults (matching hvac_crossover.ModulatingBoilerProducer).
DEFAULT_BOILER_PRIMARY_FLOW_GPM = 12.0
DEFAULT_DEMAND_RAMP_BASE_TEMP_F = 135.0
DEFAULT_DEMAND_RAMP_RATE_F_PER_MIN = 0.5  # 10°F per 20 minutes continuous rate
DEFAULT_DEMAND_RAMP_MAX_TEMP_F = 180.0
DEFAULT_RAPID_RECOVERY_DURATION_MINUTES = 90

CONF_CALIBRATION_NOTES = "calibration_notes"
MAX_CALIBRATION_NOTES = 25
CONFIG_BACKUP_SCHEMA_VERSION = 1

CONF_PRODUCERS = "producers"
CONF_SPACES = "spaces"
CONF_TEMP_SENSOR = "temp_sensor"
CONF_TEMP_SENSORS = "temp_sensors"
CONF_OCCUPANCY_SENSORS = "occupancy_sensors"
CONF_SENSOR_KIND = "kind"
CONF_SENSOR_OFFSET_F = "offset_f"
CONF_ROOM_ID = "room_id"
CONF_BASE_WEIGHT = "base_weight"
CONF_STANDBY = "standby"
CONF_WINDOW_SENSOR = "window_sensor"
CONF_EMITTERS = "emitters"
CONF_PRODUCER = "producer"
CONF_TYPE = "type"
CONF_ZONE_ID = "zone_id"
CONF_NOMINAL_BTU = "nominal_btu"
CONF_SHARED_BOILER_ROLE = "shared_boiler_role"
CONF_PRIORITY = "priority"
CONF_FLOOR_AREA = "floor_area_sqft"
CONF_CEILING_HEIGHT = "ceiling_height_ft"
CONF_ENVELOPE_SCORE = "envelope_score"
DEFAULT_ENVELOPE_SCORE = 5
CONF_THERMAL_MASS = "thermal_mass"
DEFAULT_THERMAL_MASS = 3
CONF_PROFILE = "profile"
CONF_RATED_AFUE = "rated_afue"
CONF_MIN_FIRE_BTU = "min_fire_btu"
CONF_OFFSET = "offset"

CONF_EVALUATION_INTERVAL_MINUTES = "evaluation_interval_minutes"
DEFAULT_EVALUATION_INTERVAL_MINUTES = 5

CONF_CYCLING_BAND = "cycling_band_deg"
DEFAULT_CYCLING_BAND = 2.0

CONF_MAX_COMFORT_BOOST_F = "max_comfort_boost_f"
DEFAULT_MAX_COMFORT_BOOST_F = 5.0
MAX_COMFORT_BOOST_LIMIT_F = 10.0
SENSOR_COMPENSATION_HYSTERESIS_RATIO = 0.6
DEFAULT_TARGET_TEMP_STEP_F = 1.0

CONF_MAX_OVERRIDE_SPACE_DRIFT_F = "max_override_space_drift_f"
DEFAULT_MAX_OVERRIDE_SPACE_DRIFT_F = 3.0
MAX_OVERRIDE_SPACE_DRIFT_LIMIT_F = 8.0
OVERRIDE_SPACE_DRIFT_TAPER_F = 0.5
OVERRIDE_SPACE_DRIFT_OPPOSITE_MARGIN_F = 1.0

MIN_ROOM_OVERRIDE_WEIGHT = 0.0
MAX_ROOM_OVERRIDE_WEIGHT = 5.0
DEFAULT_ROOM_OVERRIDE_DURATION_MINUTES = 120
MAX_ROOM_OVERRIDE_DURATION_MINUTES = 1440
MAX_ROOM_OVERRIDES_PER_SPACE = 20
MAX_ROOM_OVERRIDE_HISTORY = 25

CONF_HDD_BASE_TEMP_F = "hdd_base_temp_f"
DEFAULT_HDD_BASE_TEMP_F = 65.0
MIN_HDD_BASE_TEMP_F = 45.0
MAX_HDD_BASE_TEMP_F = 80.0

CONF_CDD_BASE_TEMP_F = "cdd_base_temp_f"
DEFAULT_CDD_BASE_TEMP_F = 65.0
MIN_CDD_BASE_TEMP_F = 50.0
MAX_CDD_BASE_TEMP_F = 90.0

UNIT_DEGREE_DAYS_F = "°F·d"

CONF_PRESETS = "presets"
PRESET_MANUAL = "manual"

DEFAULT_HEAT_TO = 68.0
DEFAULT_COOL_TO = 74.0

CONF_PROFILES_BASE_URL = "profiles_base_url"
DEFAULT_PROFILES_BASE_URL = "https://dlarrick.github.io/hvac-profiles/v1/"
CONF_ADVISOR_BASE_URL = "advisor_base_url"
DEFAULT_ADVISOR_BASE_URL = "https://dlarrick.github.io/hvac-profiles/advisor/v1/"
PROFILE_REVALIDATE_INTERVAL_SECONDS = 3600
