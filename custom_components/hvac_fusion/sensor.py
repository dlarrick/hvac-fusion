"""Sensor platform for HVAC Fusion advisory and diagnostic sensors."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import date
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_ID,
    CONF_NAME,
    STATE_UNAVAILABLE,
    STATE_UNKNOWN,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity
from homeassistant.util import dt as dt_util
from hvac_crossover import HvacAction, HvacMode, ProducerType, serialize_dataclass

from .const import (
    DEFAULT_HEAT_PUMP_SAFETY_BAND_F,
    DOMAIN,
    UNIT_DEGREE_DAYS_F,
    DegreeDayKind,
    ProducerStatus,
    parse_finite_float,
)

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up HVAC Fusion sensors from a config entry."""
    manager = hass.data[DOMAIN][entry.entry_id]
    entities: list[SensorEntity] = [
        HvacFusionEconomicCrossoverTemperatureSensor(manager),
        HvacFusionDegreeDaysSensor(manager, DegreeDayKind.HEATING),
        HvacFusionDegreeDaysSensor(manager, DegreeDayKind.COOLING),
    ]
    if manager.topology and manager.topology.producers:
        for producer in manager.topology.producers:
            entities.append(HvacFusionProducerSensor(manager, producer))
    if manager.topology and manager.topology.spaces:
        entities.extend(_build_cost_sensors(manager))
        entities.extend(_build_degree_day_and_space_sensors(manager))
    async_add_entities(entities)


def _build_degree_day_and_space_sensors(manager: Any) -> list[SensorEntity]:
    """Build opt-in whole-house indoor DD & per-space HDD/CDD/cost sensors."""
    entities: list[SensorEntity] = [
        HvacFusionIndoorDegreeDaysSensor(manager, DegreeDayKind.HEATING),
        HvacFusionIndoorDegreeDaysSensor(manager, DegreeDayKind.COOLING),
        HvacFusionCumulativeCostMatrixSensor(
            manager,
            key="estimated_weather_baseline_cost",
            name="Weather baseline cost",
            manager_attr="cumulative_weather_baseline_cost",
            state_class=SensorStateClass.TOTAL_INCREASING,
        ),
        HvacFusionCumulativeCostMatrixSensor(
            manager,
            key="estimated_schedule_savings",
            name="Schedule savings",
            manager_attr="cumulative_schedule_savings",
            state_class=SensorStateClass.TOTAL,
        ),
    ]
    for space in manager.topology.spaces:
        space_label = space.name or space.id
        entities.extend(
            [
                HvacFusionSpaceMetricSensor(
                    manager,
                    space_id=space.id,
                    metric_key="indoor_hdd",
                    name=f"{space_label} indoor HDD",
                    store_getter=lambda m: m.degree_days.space_cumulative_indoor_hdd,
                    unit=UNIT_DEGREE_DAYS_F,
                    state_class=SensorStateClass.TOTAL_INCREASING,
                    precision=2,
                    icon="mdi:thermometer-chevron-down",
                ),
                HvacFusionSpaceMetricSensor(
                    manager,
                    space_id=space.id,
                    metric_key="indoor_cdd",
                    name=f"{space_label} indoor CDD",
                    store_getter=lambda m: m.degree_days.space_cumulative_indoor_cdd,
                    unit=UNIT_DEGREE_DAYS_F,
                    state_class=SensorStateClass.TOTAL_INCREASING,
                    precision=2,
                    icon="mdi:thermometer-chevron-up",
                ),
                HvacFusionSpaceMetricSensor(
                    manager,
                    space_id=space.id,
                    metric_key="heating_cost",
                    name=f"{space_label} heating cost",
                    store_getter=lambda m: m.cumulative_space_cost,
                    unit="USD",
                    state_class=SensorStateClass.TOTAL_INCREASING,
                    device_class=SensorDeviceClass.MONETARY,
                    precision=3,
                    icon="mdi:cash-multiple",
                ),
                HvacFusionSpaceMetricSensor(
                    manager,
                    space_id=space.id,
                    metric_key="weather_baseline_cost",
                    name=f"{space_label} weather baseline cost",
                    store_getter=lambda m: m.cumulative_space_weather_baseline_cost,
                    unit="USD",
                    state_class=SensorStateClass.TOTAL_INCREASING,
                    device_class=SensorDeviceClass.MONETARY,
                    precision=3,
                    icon="mdi:thermometer-lines",
                ),
                HvacFusionSpaceMetricSensor(
                    manager,
                    space_id=space.id,
                    metric_key="schedule_savings",
                    name=f"{space_label} schedule savings",
                    store_getter=lambda m: m.cumulative_space_schedule_savings,
                    unit="USD",
                    state_class=SensorStateClass.TOTAL,
                    device_class=SensorDeviceClass.MONETARY,
                    precision=3,
                    icon="mdi:piggy-bank-outline",
                ),
            ]
        )
    return entities


def _build_cost_sensors(manager: Any) -> list[SensorEntity]:
    """Build the cost/savings matrix sensors (2 enabled by default, 10 opt-in)."""
    return [
        HvacFusionEstimatedCostRateSensor(manager),
        HvacFusionEstimatedSavingsSensor(manager),
        HvacFusionCumulativeCostMatrixSensor(
            manager,
            key="estimated_savings_vs_heat_pump",
            name="Savings vs HP",
            manager_attr="cumulative_savings_vs_heat_pump",
        ),
        HvacFusionCumulativeCostMatrixSensor(
            manager,
            key="estimated_heating_cost",
            name="Heating cost",
            manager_attr="cumulative_estimated_cost",
        ),
        HvacFusionCumulativeCostMatrixSensor(
            manager,
            key="estimated_fossil_fuel_baseline_cost",
            name="Fossil baseline",
            manager_attr="cumulative_fossil_fuel_baseline_cost",
        ),
        HvacFusionCumulativeCostMatrixSensor(
            manager,
            key="estimated_heat_pump_baseline_cost",
            name="HP baseline",
            manager_attr="cumulative_heat_pump_baseline_cost",
        ),
        HvacFusionCumulativeCostMatrixSensor(
            manager,
            key="estimated_optimal_heating_cost",
            name="Optimal cost",
            manager_attr="cumulative_optimal_heating_cost",
            state_class=SensorStateClass.TOTAL_INCREASING,
        ),
        HvacFusionCumulativeCostMatrixSensor(
            manager,
            key="estimated_comfort_overhead_cost",
            name="Comfort overhead",
            manager_attr="cumulative_comfort_overhead_cost",
            state_class=SensorStateClass.TOTAL_INCREASING,
        ),
        HvacFusionCumulativeCostMatrixSensor(
            manager,
            key="estimated_positive_savings_vs_fossil_fuel",
            name="Saved vs fossil",
            manager_attr="cumulative_gross_savings_vs_fossil_fuel",
            state_class=SensorStateClass.TOTAL_INCREASING,
        ),
        HvacFusionCumulativeCostMatrixSensor(
            manager,
            key="estimated_positive_savings_vs_heat_pump",
            name="Saved vs HP",
            manager_attr="cumulative_gross_savings_vs_heat_pump",
            state_class=SensorStateClass.TOTAL_INCREASING,
        ),
        HvacFusionRateMatrixSensor(
            manager,
            key="estimated_fossil_fuel_baseline_cost_rate",
            name="Fossil baseline rate",
            estimate_key="fossil_fuel_baseline_cost_per_hr",
        ),
        HvacFusionRateMatrixSensor(
            manager,
            key="estimated_heat_pump_baseline_cost_rate",
            name="HP baseline rate",
            estimate_key="heat_pump_baseline_cost_per_hr",
        ),
    ]


class HvacFusionSensorBase(SensorEntity):
    """Base class for HVAC Fusion diagnostic sensors."""

    _attr_has_entity_name = True
    _attr_should_poll = False

    def __init__(self, manager: Any) -> None:
        """Initialize the sensor."""
        self.manager = manager
        self._coord_id = getattr(manager, "entry_id", None) or manager.conf.get(
            CONF_ID, DOMAIN
        )
        coord_name = manager.conf.get(CONF_NAME, "HVAC Fusion")
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, self._coord_id)},
            name=coord_name,
            manufacturer="HVAC Fusion",
            model="Dual Fuel Coordinator",
        )

    @property
    def suggested_object_id(self) -> str | None:
        """Keep stable entity_id slug independent of concise display names."""
        if self.translation_key:
            return self.translation_key
        return super().suggested_object_id

    async def async_added_to_hass(self) -> None:
        """Register with coordinator manager when added."""
        self.manager.register_sensor_entity(self)
        if self.hass is not None:
            self.async_write_ha_state()

    async def async_will_remove_from_hass(self) -> None:
        """Unregister from coordinator manager when removed."""
        self.manager.unregister_sensor_entity(self)


class HvacFusionEconomicCrossoverTemperatureSensor(HvacFusionSensorBase):
    """Sensor reporting the economic crossover temperature between heat pump and boiler."""

    _attr_translation_key = "economic_crossover_temperature"
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTemperature.FAHRENHEIT

    def __init__(self, manager: Any) -> None:
        """Initialize sensor."""
        super().__init__(manager)
        self._attr_unique_id = f"{self._coord_id}_economic_crossover_temperature"
        self._attr_name = "Economic crossover temperature"

    @property
    def native_value(self) -> float | None:
        """Return the economic crossover temperature."""
        return self.manager.economic_crossover_temperature

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return central plant economic and coordination attributes."""
        attrs: dict[str, Any] = {}
        hp = self.manager.primary_heat_pump
        boiler = self.manager.primary_boiler
        attrs["heat_pump"] = hp.id if hp else None
        attrs["auxiliary_producer"] = boiler.id if boiler else None
        attrs["break_even_cop"] = self.manager.break_even_cop
        attrs["system_phase"] = self.manager.system_phase
        attrs["control_enabled"] = self.manager.control_enabled
        attrs["advisory_only"] = not bool(
            getattr(self.manager, "emitter_entity_map", None)
        )
        source = getattr(self.manager, "outdoor_temp_source", None)
        outdoor_temp = self.manager.get_outdoor_temp()
        attrs["outdoor_temp"] = (
            round(float(outdoor_temp), 1)
            if isinstance(outdoor_temp, (int, float))
            and not isinstance(outdoor_temp, bool)
            else None
        )
        attrs["outdoor_temp_source"] = (
            source.value if hasattr(source, "value") else source
        )
        attrs["outdoor_temp_entity"] = getattr(
            self.manager, "outdoor_temp_active_entity", None
        )
        attrs["outdoor_temp_age_minutes"] = getattr(
            self.manager, "outdoor_temp_age_minutes", None
        )
        return attrs


class HvacFusionProducerSensor(HvacFusionSensorBase):
    """Sensor reporting operational state and attributes for an energy producer."""

    def __init__(self, manager: Any, producer: Any) -> None:
        """Initialize producer sensor."""
        super().__init__(manager)
        self.producer = producer
        self._attr_unique_id = f"{self._coord_id}_{producer.id}"
        self._attr_name = producer.name if producer.name else producer.id
        self._setup_icon()

    def _setup_icon(self) -> None:
        p_type = getattr(self.producer, "producer_type", None)
        if p_type == ProducerType.INVERTER_HEAT_PUMP:
            self._attr_icon = "mdi:heat-pump"
        elif p_type == ProducerType.FURNACE:
            self._attr_icon = "mdi:fire"
        else:
            self._attr_icon = "mdi:water-boiler"

    def _is_hp_locked_out(self, outdoor_temp: float | None) -> bool:
        """Return True if this heat pump producer is below its safe ambient envelope."""
        if outdoor_temp is None:
            return False
        min_temp = getattr(self.producer, "min_operational_temp_f", -15.0)
        safety = DEFAULT_HEAT_PUMP_SAFETY_BAND_F
        if self.manager.coordinator and hasattr(self.manager.coordinator, "config"):
            safety = getattr(
                self.manager.coordinator.config,
                "heat_pump_min_temp_safety_band_f",
                DEFAULT_HEAT_PUMP_SAFETY_BAND_F,
            )
        return outdoor_temp < (min_temp + safety)

    @property
    def native_value(self) -> str:
        """Return operational state: offline, idle, heating, cooling, or locked_out."""
        if getattr(self.producer, "offline", False):
            return ProducerStatus.OFFLINE.value

        outdoor_temp = self.manager.get_outdoor_temp()
        p_type = getattr(self.producer, "producer_type", None)

        if p_type == ProducerType.INVERTER_HEAT_PUMP and self._is_hp_locked_out(
            outdoor_temp
        ):
            return ProducerStatus.LOCKED_OUT.value

        if self.manager.last_plan:
            p_dir = self.manager.last_plan.producer_directives.get(self.producer.id)
            if p_dir and p_dir.is_active:
                if p_dir.operational_mode == HvacMode.HEAT:
                    return ProducerStatus.HEATING.value
                if p_dir.operational_mode == HvacMode.COOL:
                    return ProducerStatus.COOLING.value
                return ProducerStatus.ACTIVE.value

        return ProducerStatus.IDLE.value

    def _build_heat_pump_attrs(
        self,
        outdoor_temp: float | None,
        p_dir: Any,
        actively_heating_spaces: set[str],
    ) -> dict[str, Any]:
        """Build heat-pump-specific diagnostic attributes."""
        is_locked_out = self._is_hp_locked_out(outdoor_temp)
        attrs: dict[str, Any] = {"safety_lockout": is_locked_out}

        is_cooling = bool(
            p_dir and p_dir.is_active and p_dir.operational_mode == HvacMode.COOL
        )

        odu_load_fraction: float | None = None
        whole_odu_lf: float | None = None
        if (
            not is_locked_out
            and not is_cooling
            and self.manager.last_plan
            and self.manager.last_plan.diagnostics
            and self.manager.topology
        ):
            odu_lfs = getattr(
                self.manager.last_plan.diagnostics, "odu_load_fractions", None
            )
            if isinstance(odu_lfs, dict) and self.producer.id in odu_lfs:
                whole_odu_lf = float(odu_lfs[self.producer.id])
            lfs = getattr(
                self.manager.last_plan.diagnostics, "space_hp_load_fractions", None
            )
            if isinstance(lfs, dict) and actively_heating_spaces:
                weighted_lf = 0.0
                total_w = 0.0
                for space in self.manager.topology.get_spaces_for_producer(
                    self.producer.id
                ):
                    if space.id in actively_heating_spaces and space.id in lfs:
                        w = sum(
                            float(getattr(em, "nominal_btu", 12000.0) or 12000.0)
                            for em in space.emitters
                            if getattr(em, "producer_id", None) == self.producer.id
                        )
                        w = max(1.0, w)
                        weighted_lf += float(lfs[space.id]) * w
                        total_w += w
                if total_w > 0:
                    odu_load_fraction = round(weighted_lf / total_w, 3)

        if outdoor_temp is not None:
            if is_locked_out or is_cooling:
                attrs["current_cop"] = None
            else:
                try:
                    if hasattr(self.producer, "cop_at_load"):
                        cop = self.producer.cop_at_load(
                            outdoor_temp,
                            load_fraction=odu_load_fraction,
                            part_load=True,
                            odu_load_fraction=whole_odu_lf
                            if actively_heating_spaces
                            else None,
                        )
                    else:
                        cop = self.producer.cop_at(outdoor_temp, part_load=True)
                    attrs["current_cop"] = round(float(cop), 2)
                except Exception:
                    attrs["current_cop"] = None
            try:
                derate = self.producer.derate_at(outdoor_temp)
                attrs["capacity_derate_pct"] = round(float(derate) * 100.0, 1)
            except Exception:
                attrs["capacity_derate_pct"] = None
        else:
            attrs["current_cop"] = None
            attrs["capacity_derate_pct"] = None

        mode_lock = None
        if self.manager.last_plan and self.manager.last_plan.diagnostics:
            raw_lock = self.manager.last_plan.diagnostics.odu_modes.get(
                self.producer.id
            )
            mode_lock = raw_lock.value if hasattr(raw_lock, "value") else raw_lock
        attrs["mode_lock"] = mode_lock
        return attrs

    def _build_fossil_attrs(self, p_type: Any, p_dir: Any) -> dict[str, Any]:
        """Build boiler/furnace-specific diagnostic attributes."""
        fuel_type = getattr(self.producer, "fuel_type", None)
        attrs: dict[str, Any] = {
            "active_zones": (
                sorted(p_dir.active_zones) if (p_dir and p_dir.active_zones) else []
            ),
            "fuel_type": (
                fuel_type.value if hasattr(fuel_type, "value") else str(fuel_type)
            ),
        }
        rated_afue = getattr(self.producer, "rated_afue", None)
        if rated_afue is not None:
            attrs["rated_afue"] = rated_afue

        if p_type == ProducerType.MODULATING_BOILER:
            reset_mode = getattr(self.producer, "effective_reset_mode", None)
            attrs["reset_mode"] = (
                reset_mode.value
                if hasattr(reset_mode, "value")
                else str(reset_mode)
                if reset_mode is not None
                else None
            )
            attrs["has_outdoor_reset"] = getattr(
                self.producer, "has_outdoor_reset", False
            )
            attrs["estimated_supply_temp_f"] = (
                p_dir.estimated_supply_temp_f if p_dir else None
            )
            attrs["estimated_return_temp_f"] = (
                p_dir.estimated_return_temp_f if p_dir else None
            )
            attrs["estimated_load_btu"] = p_dir.estimated_load_btu if p_dir else None
            attrs["boiler_call_minutes"] = p_dir.boiler_call_minutes if p_dir else None
            attrs["estimated_efficiency"] = (
                p_dir.estimated_efficiency if p_dir else None
            )
            cond_state = p_dir.condensing_state if p_dir else None
            attrs["condensing_state"] = (
                cond_state.value if hasattr(cond_state, "value") else cond_state
            )
        return attrs

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return producer operational and thermodynamic attributes."""
        attrs: dict[str, Any] = {
            "producer_id": self.producer.id,
            "producer_type": (
                self.producer.producer_type.value
                if hasattr(self.producer.producer_type, "value")
                else str(self.producer.producer_type)
            ),
            "nominal_capacity_btu": self.producer.nominal_btu,
            "offline": bool(getattr(self.producer, "offline", False)),
        }

        active_spaces: list[str] = []
        actively_heating_spaces: set[str] = set()
        active_delivery_units: list[str] = []

        producer_delivery_unit_ids: set[str] = set()
        if self.manager.topology:
            for space in self.manager.topology.spaces:
                for emitter in space.emitters:
                    if getattr(emitter, "producer_id", None) == self.producer.id:
                        producer_delivery_unit_ids.add(emitter.id)

        p_dir = None
        if self.manager.last_plan:
            p_dir = self.manager.last_plan.producer_directives.get(self.producer.id)
            for s_id, s_dir in self.manager.last_plan.space_directives.items():
                matching_units = [
                    u_id
                    for u_id in s_dir.active_delivery_unit_ids
                    if u_id in producer_delivery_unit_ids
                ]
                if s_dir.active_producer_id == self.producer.id or (
                    p_dir is not None and p_dir.is_active and matching_units
                ):
                    if s_id not in active_spaces:
                        active_spaces.append(s_id)
                    if getattr(s_dir, "action", None) == HvacAction.HEATING:
                        actively_heating_spaces.add(s_id)
                    active_delivery_units.extend(matching_units)

        attrs["active_spaces"] = sorted(active_spaces)
        attrs["active_delivery_units"] = sorted(set(active_delivery_units))

        outdoor_temp = self.manager.get_outdoor_temp()
        p_type = getattr(self.producer, "producer_type", None)
        if p_type == ProducerType.INVERTER_HEAT_PUMP:
            attrs.update(
                self._build_heat_pump_attrs(
                    outdoor_temp, p_dir, actively_heating_spaces
                )
            )
        else:
            attrs.update(self._build_fossil_attrs(p_type, p_dir))
        return attrs


class HvacFusionEstimatedCostRateSensor(HvacFusionSensorBase):
    """Sensor reporting estimated hourly heating cost rate and baseline comparisons."""

    _attr_translation_key = "estimated_heating_cost_rate"
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "USD/h"
    _attr_suggested_display_precision = 3

    def __init__(self, manager: Any) -> None:
        """Initialize sensor."""
        super().__init__(manager)
        self._attr_unique_id = f"{self._coord_id}_estimated_heating_cost_rate"
        self._attr_name = "Heating cost rate"

    @property
    def native_value(self) -> float | None:
        """Return the estimated current heating cost rate in USD/h."""
        return self.manager.cost_estimates.get("chosen_cost_per_hr")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return baseline cost rates and hourly savings comparisons."""
        est = self.manager.cost_estimates
        return {
            "optimal_cost_per_hr": est.get("optimal_cost_per_hr"),
            "comfort_overhead_cost_per_hr": est.get("comfort_overhead_cost_per_hr"),
            "dispatch_status": est.get("dispatch_status"),
            "dispatch_overhead_reason": est.get("dispatch_overhead_reason"),
            "fossil_fuel_baseline_cost_per_hr": est.get(
                "fossil_fuel_baseline_cost_per_hr"
            ),
            "heat_pump_baseline_cost_per_hr": est.get("heat_pump_baseline_cost_per_hr"),
            "savings_vs_fossil_fuel_per_hr": est.get("savings_vs_fossil_fuel_per_hr"),
            "savings_vs_heat_pump_per_hr": est.get("savings_vs_heat_pump_per_hr"),
            "weather_baseline_cost_per_hr": est.get("weather_baseline_cost_per_hr"),
            "schedule_savings_per_hr": est.get("schedule_savings_per_hr"),
            "spaces": est.get("spaces", {}),
            "total_heat_loss_btu_per_hr": est.get("total_heat_loss_btu_per_hr"),
            "cumulative_estimated_cost": round(
                self.manager.cumulative_estimated_cost, 3
            ),
        }


class HvacFusionEstimatedSavingsSensor(HvacFusionSensorBase, RestoreEntity):
    """Sensor reporting cumulative estimated cost savings vs running fossil fuel alone."""

    _attr_translation_key = "estimated_savings_vs_fossil_fuel"
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = "USD"
    _attr_suggested_display_precision = 3

    def __init__(self, manager: Any) -> None:
        """Initialize sensor."""
        super().__init__(manager)
        self._attr_unique_id = f"{self._coord_id}_estimated_savings_vs_fossil_fuel"
        self._attr_name = "Savings vs fossil"

    async def async_added_to_hass(self) -> None:
        """Restore cumulative savings and baseline totals across restarts."""
        last_state = await self.async_get_last_state()
        if last_state is not None:
            if last_state.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE, None):
                parsed_state = parse_finite_float(last_state.state)
                if parsed_state is not None:
                    self.manager.cumulative_savings_vs_fossil_fuel = parsed_state
            monotonic_attrs = {
                "cumulative_estimated_cost",
                "cumulative_optimal_heating_cost",
                "cumulative_comfort_overhead_cost",
                "cumulative_fossil_fuel_baseline_cost",
                "cumulative_heat_pump_baseline_cost",
                "cumulative_gross_savings_vs_fossil_fuel",
                "cumulative_gross_savings_vs_heat_pump",
                "cumulative_weather_baseline_cost",
            }
            attr_map = {
                "savings_vs_heat_pump_total": "cumulative_savings_vs_heat_pump",
                "cumulative_estimated_cost": "cumulative_estimated_cost",
                "cumulative_optimal_heating_cost": "cumulative_optimal_heating_cost",
                "cumulative_comfort_overhead_cost": "cumulative_comfort_overhead_cost",
                "cumulative_fossil_fuel_baseline_cost": "cumulative_fossil_fuel_baseline_cost",
                "cumulative_heat_pump_baseline_cost": "cumulative_heat_pump_baseline_cost",
                "cumulative_gross_savings_vs_fossil_fuel": "cumulative_gross_savings_vs_fossil_fuel",
                "cumulative_gross_savings_vs_heat_pump": "cumulative_gross_savings_vs_heat_pump",
                "cumulative_weather_baseline_cost": "cumulative_weather_baseline_cost",
                "cumulative_schedule_savings": "cumulative_schedule_savings",
            }
            for attr_key, mgr_attr in attr_map.items():
                val = last_state.attributes.get(attr_key)
                restored = parse_finite_float(val)
                if restored is not None:
                    current = float(getattr(self.manager, mgr_attr, 0.0))
                    if mgr_attr in monotonic_attrs:
                        merged = max(current, max(0.0, restored))
                    else:
                        merged = current if current != 0.0 else restored
                    setattr(self.manager, mgr_attr, merged)
        await super().async_added_to_hass()

    @property
    def native_value(self) -> float:
        """Return cumulative estimated savings vs fossil-fuel-only baseline in USD."""
        return round(self.manager.cumulative_savings_vs_fossil_fuel, 3)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return cumulative and hourly savings vs both baselines."""
        est = self.manager.cost_estimates
        return {
            "savings_vs_fossil_fuel_total": round(
                self.manager.cumulative_savings_vs_fossil_fuel, 3
            ),
            "savings_vs_heat_pump_total": round(
                self.manager.cumulative_savings_vs_heat_pump, 3
            ),
            "savings_vs_fossil_fuel_per_hr": est.get("savings_vs_fossil_fuel_per_hr"),
            "savings_vs_heat_pump_per_hr": est.get("savings_vs_heat_pump_per_hr"),
            "cumulative_estimated_cost": round(
                self.manager.cumulative_estimated_cost, 3
            ),
            "cumulative_optimal_heating_cost": round(
                float(getattr(self.manager, "cumulative_optimal_heating_cost", 0.0)), 3
            ),
            "cumulative_comfort_overhead_cost": round(
                float(getattr(self.manager, "cumulative_comfort_overhead_cost", 0.0)), 3
            ),
            "cumulative_fossil_fuel_baseline_cost": round(
                self.manager.cumulative_fossil_fuel_baseline_cost, 3
            ),
            "cumulative_heat_pump_baseline_cost": round(
                self.manager.cumulative_heat_pump_baseline_cost, 3
            ),
            "cumulative_gross_savings_vs_fossil_fuel": round(
                float(
                    getattr(
                        self.manager, "cumulative_gross_savings_vs_fossil_fuel", 0.0
                    )
                ),
                3,
            ),
            "cumulative_gross_savings_vs_heat_pump": round(
                float(
                    getattr(self.manager, "cumulative_gross_savings_vs_heat_pump", 0.0)
                ),
                3,
            ),
            "cumulative_weather_baseline_cost": round(
                float(getattr(self.manager, "cumulative_weather_baseline_cost", 0.0)), 3
            ),
            "cumulative_schedule_savings": round(
                float(getattr(self.manager, "cumulative_schedule_savings", 0.0)), 3
            ),
            "note": "Estimate based on space envelope heat-loss model and equipment profiles",
        }


class HvacFusionCumulativeCostMatrixSensor(HvacFusionSensorBase, RestoreEntity):
    """Opt-in cumulative cost/savings matrix sensor (disabled by default)."""

    _attr_entity_registry_enabled_default = False
    _attr_device_class = SensorDeviceClass.MONETARY
    _attr_state_class = SensorStateClass.TOTAL
    _attr_native_unit_of_measurement = "USD"
    _attr_suggested_display_precision = 3

    def __init__(
        self,
        manager: Any,
        key: str,
        name: str,
        manager_attr: str,
        state_class: SensorStateClass = SensorStateClass.TOTAL,
    ) -> None:
        """Initialize opt-in cumulative matrix sensor."""
        super().__init__(manager)
        self._attr_translation_key = key
        self._attr_unique_id = f"{self._coord_id}_{key}"
        self._attr_name = name
        self._manager_attr = manager_attr
        self._attr_state_class = state_class

    async def async_added_to_hass(self) -> None:
        """Restore cumulative value before writing initial state (prevents TOTAL_INCREASING reset)."""
        last_state = await self.async_get_last_state()
        if last_state is not None and last_state.state not in (
            STATE_UNKNOWN,
            STATE_UNAVAILABLE,
            None,
        ):
            try:
                restored = float(last_state.state)
                current = float(getattr(self.manager, self._manager_attr, 0.0))
                if self._attr_state_class == SensorStateClass.TOTAL_INCREASING:
                    merged = max(current, max(0.0, restored))
                else:
                    merged = current if current != 0.0 else restored
                setattr(self.manager, self._manager_attr, merged)
            except (ValueError, TypeError):
                pass
        await super().async_added_to_hass()

    @property
    def native_value(self) -> float:
        """Return cumulative USD value from manager."""
        val = float(getattr(self.manager, self._manager_attr, 0.0))
        if self._attr_state_class == SensorStateClass.TOTAL_INCREASING:
            val = max(0.0, val)
        return round(val, 3)


class HvacFusionRateMatrixSensor(HvacFusionSensorBase):
    """Opt-in hourly baseline cost rate matrix sensor (disabled by default)."""

    _attr_entity_registry_enabled_default = False
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = "USD/h"
    _attr_suggested_display_precision = 3

    def __init__(self, manager: Any, key: str, name: str, estimate_key: str) -> None:
        """Initialize opt-in hourly rate matrix sensor."""
        super().__init__(manager)
        self._attr_translation_key = key
        self._attr_unique_id = f"{self._coord_id}_{key}"
        self._attr_name = name
        self._estimate_key = estimate_key

    @property
    def native_value(self) -> float | None:
        """Return hourly USD/h rate from manager cost estimates."""
        return self.manager.cost_estimates.get(self._estimate_key)


@dataclass
class DegreeDaysExtraStoredData(ExtraStoredData):
    """Persisted HDD or CDD cumulative, daily, and per-space accumulators."""

    cumulative: float
    today: float
    yesterday: float
    local_date: str | None
    indoor_cumulative: float
    indoor_today: float
    space_cumulative: dict[str, float]
    space_today: dict[str, float]

    def as_dict(self) -> dict[str, Any]:
        """Return JSON-serializable dict for RestoreEntity extra data."""
        return serialize_dataclass(self)


def _merge_monotonic_map(
    target: dict[str, float],
    raw: Any,
    valid_space_ids: set[str] | None = None,
) -> None:
    """Merge restored non-negative float values into a per-space mapping monotonically."""
    if not isinstance(raw, dict):
        return
    for s_id, val in raw.items():
        key = str(s_id)
        if valid_space_ids is not None and key not in valid_space_ids:
            continue
        parsed = parse_finite_float(val)
        if parsed is not None:
            target[key] = max(target.get(key, 0.0), max(0.0, parsed))


class HvacFusionDegreeDaysSensor(HvacFusionSensorBase, RestoreEntity):
    """Cumulative Heating or Cooling Degree Days sensor (enabled by default)."""

    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UNIT_DEGREE_DAYS_F
    _attr_suggested_display_precision = 2

    def __init__(self, manager: Any, kind: DegreeDayKind) -> None:
        """Initialize HDD or CDD sensor."""
        super().__init__(manager)
        self._kind = kind
        if kind == DegreeDayKind.HEATING:
            key = "heating_degree_days"
            self._attr_name = "Heating degree days"
            self._attr_icon = "mdi:thermometer-chevron-down"
        else:
            key = "cooling_degree_days"
            self._attr_name = "Cooling degree days"
            self._attr_icon = "mdi:thermometer-chevron-up"
        self._attr_translation_key = key
        self._attr_unique_id = f"{self._coord_id}_{key}"

    @property
    def _is_heating(self) -> bool:
        return self._kind == DegreeDayKind.HEATING

    async def async_added_to_hass(self) -> None:
        """Restore cumulative, daily, and per-space degree-day totals across restarts."""
        tracker = self.manager.degree_days
        cum_attr = "cumulative_hdd" if self._is_heating else "cumulative_cdd"
        today_attr = "today_hdd" if self._is_heating else "today_cdd"
        yest_attr = "yesterday_hdd" if self._is_heating else "yesterday_cdd"
        in_cum_attr = (
            "cumulative_indoor_hdd" if self._is_heating else "cumulative_indoor_cdd"
        )
        in_today_attr = "today_indoor_hdd" if self._is_heating else "today_indoor_cdd"
        space_cum = (
            tracker.space_cumulative_indoor_hdd
            if self._is_heating
            else tracker.space_cumulative_indoor_cdd
        )
        space_today = (
            tracker.space_today_indoor_hdd
            if self._is_heating
            else tracker.space_today_indoor_cdd
        )

        topo = getattr(self.manager, "topology", None)
        valid_space_ids = (
            {sp.id for sp in topo.spaces}
            if topo is not None and getattr(topo, "spaces", None)
            else None
        )
        # Anchor daily restore to today's local date so stale restarts never publish
        # multi-day-old `today`/`yesterday` values or poison the sibling HDD/CDD sensor.
        ref_date = tracker.local_date or dt_util.as_local(dt_util.utcnow()).date()
        tracker.local_date = ref_date

        extra = await self.async_get_last_extra_data()
        restored_cum_from_extra = False
        if extra and hasattr(extra, "as_dict"):
            data = extra.as_dict()
            if isinstance(data, dict):
                saved_cum = parse_finite_float(data.get("cumulative"))
                if saved_cum is not None:
                    restored_cum_from_extra = True
                    setattr(
                        tracker,
                        cum_attr,
                        max(
                            float(getattr(tracker, cum_attr, 0.0)), max(0.0, saved_cum)
                        ),
                    )
                saved_in_cum = parse_finite_float(data.get("indoor_cumulative"))
                if saved_in_cum is not None:
                    setattr(
                        tracker,
                        in_cum_attr,
                        max(
                            float(getattr(tracker, in_cum_attr, 0.0)),
                            max(0.0, saved_in_cum),
                        ),
                    )
                _merge_monotonic_map(
                    space_cum, data.get("space_cumulative"), valid_space_ids
                )

                saved_date: date | None = None
                raw_date = data.get("local_date")
                if isinstance(raw_date, str) and raw_date:
                    try:
                        saved_date = date.fromisoformat(raw_date)
                    except ValueError:
                        saved_date = None

                saved_today = max(0.0, parse_finite_float(data.get("today")) or 0.0)
                saved_yest = max(0.0, parse_finite_float(data.get("yesterday")) or 0.0)
                saved_in_today = max(
                    0.0, parse_finite_float(data.get("indoor_today")) or 0.0
                )

                if saved_date is not None:
                    if ref_date == saved_date:
                        setattr(
                            tracker,
                            today_attr,
                            max(float(getattr(tracker, today_attr, 0.0)), saved_today),
                        )
                        setattr(
                            tracker,
                            yest_attr,
                            max(float(getattr(tracker, yest_attr, 0.0)), saved_yest),
                        )
                        setattr(
                            tracker,
                            in_today_attr,
                            max(
                                float(getattr(tracker, in_today_attr, 0.0)),
                                saved_in_today,
                            ),
                        )
                        _merge_monotonic_map(
                            space_today, data.get("space_today"), valid_space_ids
                        )
                    elif (ref_date - saved_date).days == 1:
                        setattr(
                            tracker,
                            yest_attr,
                            max(float(getattr(tracker, yest_attr, 0.0)), saved_today),
                        )

        if not restored_cum_from_extra:
            last_state = await self.async_get_last_state()
            if last_state is not None and last_state.state not in (
                STATE_UNKNOWN,
                STATE_UNAVAILABLE,
                None,
            ):
                saved_cum = parse_finite_float(last_state.state)
                if saved_cum is not None:
                    setattr(
                        tracker,
                        cum_attr,
                        max(
                            float(getattr(tracker, cum_attr, 0.0)), max(0.0, saved_cum)
                        ),
                    )

        await super().async_added_to_hass()

    @property
    def extra_restore_state_data(self) -> DegreeDaysExtraStoredData:
        """Persist cumulative, daily, and per-space degree-day accumulators."""
        tracker = self.manager.degree_days
        if self._is_heating:
            return DegreeDaysExtraStoredData(
                cumulative=tracker.cumulative_hdd,
                today=tracker.today_hdd,
                yesterday=tracker.yesterday_hdd,
                local_date=(
                    tracker.local_date.isoformat() if tracker.local_date else None
                ),
                indoor_cumulative=tracker.cumulative_indoor_hdd,
                indoor_today=tracker.today_indoor_hdd,
                space_cumulative=dict(tracker.space_cumulative_indoor_hdd),
                space_today=dict(tracker.space_today_indoor_hdd),
            )
        return DegreeDaysExtraStoredData(
            cumulative=tracker.cumulative_cdd,
            today=tracker.today_cdd,
            yesterday=tracker.yesterday_cdd,
            local_date=tracker.local_date.isoformat() if tracker.local_date else None,
            indoor_cumulative=tracker.cumulative_indoor_cdd,
            indoor_today=tracker.today_indoor_cdd,
            space_cumulative=dict(tracker.space_cumulative_indoor_cdd),
            space_today=dict(tracker.space_today_indoor_cdd),
        )

    @property
    def native_value(self) -> float:
        """Return cumulative HDD or CDD in °F·d."""
        tracker = self.manager.degree_days
        val = tracker.cumulative_hdd if self._is_heating else tracker.cumulative_cdd
        return round(max(0.0, float(val)), 2)

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return base temp, today/yesterday totals, rate, and indoor breakdown."""
        tracker = self.manager.degree_days
        if self._is_heating:
            spaces = {
                s_id: {
                    "indoor_hdd": round(
                        tracker.space_cumulative_indoor_hdd.get(s_id, 0.0), 2
                    ),
                    "today_indoor_hdd": round(
                        tracker.space_today_indoor_hdd.get(s_id, 0.0), 2
                    ),
                }
                for s_id in sorted(tracker.space_cumulative_indoor_hdd)
            }
            return {
                "base_temp_f": tracker.hdd_base_temp_f,
                "today": round(tracker.today_hdd, 2),
                "yesterday": round(tracker.yesterday_hdd, 2),
                "current_rate_per_day": tracker.current_hdd_rate_per_day,
                "indoor_hdd": round(tracker.cumulative_indoor_hdd, 2),
                "today_indoor_hdd": round(tracker.today_indoor_hdd, 2),
                "spaces": spaces,
            }
        spaces = {
            s_id: {
                "indoor_cdd": round(
                    tracker.space_cumulative_indoor_cdd.get(s_id, 0.0), 2
                ),
                "today_indoor_cdd": round(
                    tracker.space_today_indoor_cdd.get(s_id, 0.0), 2
                ),
            }
            for s_id in sorted(tracker.space_cumulative_indoor_cdd)
        }
        return {
            "base_temp_f": tracker.cdd_base_temp_f,
            "today": round(tracker.today_cdd, 2),
            "yesterday": round(tracker.yesterday_cdd, 2),
            "current_rate_per_day": tracker.current_cdd_rate_per_day,
            "indoor_cdd": round(tracker.cumulative_indoor_cdd, 2),
            "today_indoor_cdd": round(tracker.today_indoor_cdd, 2),
            "spaces": spaces,
        }


class HvacFusionIndoorDegreeDaysSensor(HvacFusionSensorBase, RestoreEntity):
    """Opt-in whole-house UA-weighted measured indoor HDD or CDD sensor."""

    _attr_entity_registry_enabled_default = False
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = UNIT_DEGREE_DAYS_F
    _attr_suggested_display_precision = 2

    def __init__(self, manager: Any, kind: DegreeDayKind) -> None:
        """Initialize whole-house indoor HDD or CDD sensor."""
        super().__init__(manager)
        self._kind = kind
        if kind == DegreeDayKind.HEATING:
            key = "indoor_heating_degree_days"
            self._attr_name = "Indoor HDD"
            self._attr_icon = "mdi:thermometer-chevron-down"
        else:
            key = "indoor_cooling_degree_days"
            self._attr_name = "Indoor CDD"
            self._attr_icon = "mdi:thermometer-chevron-up"
        self._attr_translation_key = key
        self._attr_unique_id = f"{self._coord_id}_{key}"

    @property
    def _tracker_attr(self) -> str:
        return (
            "cumulative_indoor_hdd"
            if self._kind == DegreeDayKind.HEATING
            else "cumulative_indoor_cdd"
        )

    async def async_added_to_hass(self) -> None:
        """Restore cumulative whole-house indoor degree-days monotonically."""
        last_state = await self.async_get_last_state()
        if last_state is not None and last_state.state not in (
            STATE_UNKNOWN,
            STATE_UNAVAILABLE,
            None,
        ):
            restored = parse_finite_float(last_state.state)
            if restored is not None:
                tracker = self.manager.degree_days
                current = float(getattr(tracker, self._tracker_attr, 0.0))
                setattr(tracker, self._tracker_attr, max(current, max(0.0, restored)))
        await super().async_added_to_hass()

    @property
    def native_value(self) -> float:
        """Return cumulative whole-house UA-weighted indoor HDD or CDD."""
        tracker = self.manager.degree_days
        return round(max(0.0, float(getattr(tracker, self._tracker_attr, 0.0))), 2)


class HvacFusionSpaceMetricSensor(HvacFusionSensorBase, RestoreEntity):
    """Opt-in per-space cumulative degree-day or heating cost/savings sensor."""

    _attr_entity_registry_enabled_default = False

    def __init__(
        self,
        manager: Any,
        *,
        space_id: str,
        metric_key: str,
        name: str,
        store_getter: Any,
        unit: str,
        state_class: SensorStateClass,
        precision: int,
        device_class: SensorDeviceClass | None = None,
        icon: str | None = None,
    ) -> None:
        """Initialize opt-in per-space cumulative metric sensor."""
        super().__init__(manager)
        self._space_id = space_id
        self._store_getter = store_getter
        self._precision = precision
        self._attr_unique_id = f"{self._coord_id}_{space_id}_{metric_key}"
        self._attr_name = name
        self._attr_native_unit_of_measurement = unit
        self._attr_state_class = state_class
        self._attr_suggested_display_precision = precision
        if device_class is not None:
            self._attr_device_class = device_class
        if icon is not None:
            self._attr_icon = icon

    async def async_added_to_hass(self) -> None:
        """Restore per-space cumulative total before writing initial state."""
        last_state = await self.async_get_last_state()
        if last_state is not None and last_state.state not in (
            STATE_UNKNOWN,
            STATE_UNAVAILABLE,
            None,
        ):
            restored = parse_finite_float(last_state.state)
            if restored is not None:
                store = self._store_getter(self.manager)
                current = float(store.get(self._space_id, 0.0))
                if self._attr_state_class == SensorStateClass.TOTAL_INCREASING:
                    store[self._space_id] = max(current, max(0.0, restored))
                else:
                    store[self._space_id] = current if current != 0.0 else restored
        await super().async_added_to_hass()

    @property
    def native_value(self) -> float:
        """Return cumulative per-space value."""
        store = self._store_getter(self.manager)
        val = float(store.get(self._space_id, 0.0))
        if self._attr_state_class == SensorStateClass.TOTAL_INCREASING:
            val = max(0.0, val)
        return round(val, self._precision)
