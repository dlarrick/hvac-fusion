"""Sensor platform for HVAC Fusion advisory and diagnostic sensors."""

from __future__ import annotations

import logging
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
from homeassistant.helpers.restore_state import RestoreEntity
from homeassistant.helpers.typing import ConfigType, DiscoveryInfoType

from . import get_manager
from .const import DOMAIN, ProducerStatus

_LOGGER = logging.getLogger(__name__)


async def async_setup_platform(
    hass: HomeAssistant,
    config: ConfigType,
    async_add_entities: AddEntitiesCallback,
    discovery_info: DiscoveryInfoType | None = None,
) -> None:
    """Set up HVAC Fusion sensors from YAML or discovery."""
    if DOMAIN not in hass.data:
        return

    manager = get_manager(hass)
    if not manager:
        return

    entities: list[SensorEntity] = [
        HvacFusionEconomicCrossoverTemperatureSensor(manager),
    ]
    if manager.topology and manager.topology.producers:
        for producer in manager.topology.producers:
            entities.append(HvacFusionProducerSensor(manager, producer))
    if manager.topology and manager.topology.spaces:
        entities.extend(_build_cost_sensors(manager))
    async_add_entities(entities)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up HVAC Fusion sensors from a config entry."""
    manager = hass.data[DOMAIN][entry.entry_id]
    entities: list[SensorEntity] = [
        HvacFusionEconomicCrossoverTemperatureSensor(manager),
    ]
    if manager.topology and manager.topology.producers:
        for producer in manager.topology.producers:
            entities.append(HvacFusionProducerSensor(manager, producer))
    if manager.topology and manager.topology.spaces:
        entities.extend(_build_cost_sensors(manager))
    async_add_entities(entities)


def _build_cost_sensors(manager: Any) -> list[SensorEntity]:
    """Build the cost/savings matrix sensors (2 enabled by default, 10 opt-in)."""
    return [
        HvacFusionEstimatedCostRateSensor(manager),
        HvacFusionEstimatedSavingsSensor(manager),
        HvacFusionCumulativeCostMatrixSensor(
            manager,
            key="estimated_savings_vs_heat_pump",
            name="Estimated savings vs heat pump",
            manager_attr="cumulative_savings_vs_heat_pump",
        ),
        HvacFusionCumulativeCostMatrixSensor(
            manager,
            key="estimated_heating_cost",
            name="Estimated heating cost",
            manager_attr="cumulative_estimated_cost",
        ),
        HvacFusionCumulativeCostMatrixSensor(
            manager,
            key="estimated_fossil_fuel_baseline_cost",
            name="Estimated fossil fuel baseline cost",
            manager_attr="cumulative_fossil_fuel_baseline_cost",
        ),
        HvacFusionCumulativeCostMatrixSensor(
            manager,
            key="estimated_heat_pump_baseline_cost",
            name="Estimated heat pump baseline cost",
            manager_attr="cumulative_heat_pump_baseline_cost",
        ),
        HvacFusionCumulativeCostMatrixSensor(
            manager,
            key="estimated_optimal_heating_cost",
            name="Estimated optimal heating cost",
            manager_attr="cumulative_optimal_heating_cost",
            state_class=SensorStateClass.TOTAL_INCREASING,
        ),
        HvacFusionCumulativeCostMatrixSensor(
            manager,
            key="estimated_comfort_overhead_cost",
            name="Estimated comfort overhead cost",
            manager_attr="cumulative_comfort_overhead_cost",
            state_class=SensorStateClass.TOTAL_INCREASING,
        ),
        HvacFusionCumulativeCostMatrixSensor(
            manager,
            key="estimated_positive_savings_vs_fossil_fuel",
            name="Estimated positive savings vs fossil fuel",
            manager_attr="cumulative_gross_savings_vs_fossil_fuel",
            state_class=SensorStateClass.TOTAL_INCREASING,
        ),
        HvacFusionCumulativeCostMatrixSensor(
            manager,
            key="estimated_positive_savings_vs_heat_pump",
            name="Estimated positive savings vs heat pump",
            manager_attr="cumulative_gross_savings_vs_heat_pump",
            state_class=SensorStateClass.TOTAL_INCREASING,
        ),
        HvacFusionRateMatrixSensor(
            manager,
            key="estimated_fossil_fuel_baseline_cost_rate",
            name="Estimated fossil fuel baseline cost rate",
            estimate_key="fossil_fuel_baseline_cost_per_hr",
        ),
        HvacFusionRateMatrixSensor(
            manager,
            key="estimated_heat_pump_baseline_cost_rate",
            name="Estimated heat pump baseline cost rate",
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
        coord_id = getattr(manager, "entry_id", None) or manager.conf.get(
            CONF_ID, DOMAIN
        )
        coord_name = manager.conf.get(CONF_NAME, "HVAC Fusion")
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coord_id)},
            name=coord_name,
            manufacturer="HVAC Fusion",
            model="Dual Fuel Coordinator",
        )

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
        coord_id = getattr(manager, "entry_id", None) or manager.conf.get(
            CONF_ID, DOMAIN
        )
        self._attr_unique_id = f"{coord_id}_economic_crossover_temperature"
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
        coord_id = getattr(manager, "entry_id", None) or manager.conf.get(
            CONF_ID, DOMAIN
        )
        self._attr_unique_id = f"{coord_id}_{producer.id}"
        self._attr_name = producer.name if producer.name else producer.id
        self._setup_icon()

    def _setup_icon(self) -> None:
        from hvac_crossover import ProducerType

        p_type = getattr(self.producer, "producer_type", None)
        if p_type == ProducerType.INVERTER_HEAT_PUMP:
            self._attr_icon = "mdi:heat-pump"
        elif p_type == ProducerType.FURNACE:
            self._attr_icon = "mdi:fire"
        else:
            self._attr_icon = "mdi:water-boiler"

    @property
    def native_value(self) -> str:
        """Return operational state: idle, heating, cooling, or locked_out."""
        from hvac_crossover import HvacMode, ProducerType

        outdoor_temp = self.manager.get_outdoor_temp()
        p_type = getattr(self.producer, "producer_type", None)

        if p_type == ProducerType.INVERTER_HEAT_PUMP and outdoor_temp is not None:
            min_temp = getattr(self.producer, "min_operational_temp_f", -15.0)
            safety = 5.0
            if self.manager.coordinator and hasattr(self.manager.coordinator, "config"):
                safety = getattr(
                    self.manager.coordinator.config,
                    "heat_pump_min_temp_safety_band_f",
                    5.0,
                )
            if outdoor_temp < (min_temp + safety):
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

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return producer operational and thermodynamic attributes."""
        from hvac_crossover import HvacAction, HvacMode, ProducerType

        attrs: dict[str, Any] = {
            "producer_id": self.producer.id,
            "producer_type": (
                self.producer.producer_type.value
                if hasattr(self.producer.producer_type, "value")
                else str(self.producer.producer_type)
            ),
            "nominal_capacity_btu": self.producer.nominal_btu,
        }

        # Determine active spaces (strictly space_ids), active zones, and delivery units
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
            min_temp = getattr(self.producer, "min_operational_temp_f", -15.0)
            safety = 5.0
            if self.manager.coordinator and hasattr(self.manager.coordinator, "config"):
                safety = getattr(
                    self.manager.coordinator.config,
                    "heat_pump_min_temp_safety_band_f",
                    5.0,
                )
            is_locked_out = bool(
                outdoor_temp is not None and outdoor_temp < (min_temp + safety)
            )
            attrs["safety_lockout"] = is_locked_out

            is_cooling = bool(
                p_dir and p_dir.is_active and p_dir.operational_mode == HvacMode.COOL
            )

            # Weight load fraction over actively HEATING spaces on this ODU and pull whole-ODU
            # load fraction so reported COP matches the economics engine (including low-load cycling).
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
                mode_lock = self.manager.last_plan.diagnostics.odu_modes.get(
                    self.producer.id
                )
            attrs["mode_lock"] = mode_lock

        else:
            attrs["active_zones"] = (
                sorted(p_dir.active_zones) if (p_dir and p_dir.active_zones) else []
            )
            fuel_type = getattr(self.producer, "fuel_type", None)
            attrs["fuel_type"] = (
                fuel_type.value if hasattr(fuel_type, "value") else str(fuel_type)
            )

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
                attrs["estimated_load_btu"] = (
                    p_dir.estimated_load_btu if p_dir else None
                )
                attrs["boiler_call_minutes"] = (
                    p_dir.boiler_call_minutes if p_dir else None
                )
                attrs["estimated_efficiency"] = (
                    p_dir.estimated_efficiency if p_dir else None
                )
                cond_state = p_dir.condensing_state if p_dir else None
                attrs["condensing_state"] = (
                    cond_state.value if hasattr(cond_state, "value") else cond_state
                )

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
        coord_id = getattr(manager, "entry_id", None) or manager.conf.get(
            CONF_ID, DOMAIN
        )
        self._attr_unique_id = f"{coord_id}_estimated_heating_cost_rate"
        self._attr_name = "Estimated heating cost rate"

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
        coord_id = getattr(manager, "entry_id", None) or manager.conf.get(
            CONF_ID, DOMAIN
        )
        self._attr_unique_id = f"{coord_id}_estimated_savings_vs_fossil_fuel"
        self._attr_name = "Estimated savings vs fossil fuel"

    async def async_added_to_hass(self) -> None:
        """Restore cumulative savings and baseline totals across restarts."""
        last_state = await self.async_get_last_state()
        if last_state is not None:
            if last_state.state not in (STATE_UNKNOWN, STATE_UNAVAILABLE, None):
                try:
                    self.manager.cumulative_savings_vs_fossil_fuel = float(
                        last_state.state
                    )
                except (ValueError, TypeError):
                    pass
            monotonic_attrs = {
                "cumulative_estimated_cost",
                "cumulative_optimal_heating_cost",
                "cumulative_comfort_overhead_cost",
                "cumulative_fossil_fuel_baseline_cost",
                "cumulative_heat_pump_baseline_cost",
                "cumulative_gross_savings_vs_fossil_fuel",
                "cumulative_gross_savings_vs_heat_pump",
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
            }
            for attr_key, mgr_attr in attr_map.items():
                val = last_state.attributes.get(attr_key)
                if val is not None:
                    try:
                        restored = float(val)
                        current = float(getattr(self.manager, mgr_attr, 0.0))
                        if mgr_attr in monotonic_attrs:
                            merged = max(current, max(0.0, restored))
                        else:
                            merged = current if current != 0.0 else restored
                        setattr(self.manager, mgr_attr, merged)
                    except (ValueError, TypeError):
                        pass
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
        coord_id = getattr(manager, "entry_id", None) or manager.conf.get(
            CONF_ID, DOMAIN
        )
        self._attr_translation_key = key
        self._attr_unique_id = f"{coord_id}_{key}"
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
        coord_id = getattr(manager, "entry_id", None) or manager.conf.get(
            CONF_ID, DOMAIN
        )
        self._attr_translation_key = key
        self._attr_unique_id = f"{coord_id}_{key}"
        self._attr_name = name
        self._estimate_key = estimate_key

    @property
    def native_value(self) -> float | None:
        """Return hourly USD/h rate from manager cost estimates."""
        return self.manager.cost_estimates.get(self._estimate_key)
