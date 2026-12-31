"""Native Home Assistant LLM / MCP tools for HVAC Fusion (LLM_API_HOME_ASSISTANT)."""

from __future__ import annotations

from typing import Any, override

import probatio
from homeassistant.components.climate import HVACMode
from homeassistant.components.llm import LLMTools
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.llm import (
    LLM_API_HOME_ASSISTANT,
    LLMContext,
    Tool,
    ToolAnnotations,
    ToolInput,
    ToolResult,
)
from hvac_crossover import BoilerResetMode, EmitterType, ProducerType

from . import get_manager
from .advisor_store import async_get_advisor_guide
from .calibration_io import (
    async_build_diagnostic_snapshot,
    async_export_config_backup,
    async_restore_config_backup,
    async_update_calibration,
    get_active_config_entry,
)
from .const import (
    CONF_ADVISOR_BASE_URL,
    CONF_PROFILES_BASE_URL,
    DEFAULT_ADVISOR_BASE_URL,
    DEFAULT_PROFILES_BASE_URL,
    DOMAIN,
    OccupancySensorKind,
    TempSensorKind,
)
from .history_io import (
    DEFAULT_MAX_HISTORY_EVENTS,
    MAX_HISTORY_EVENTS_CAP,
    async_get_hvac_state_history,
)
from .profile_store import (
    async_delete_custom_profile,
    async_get_profile_catalog,
    async_get_profile_document,
    async_save_custom_profile,
)
from .profile_validator import validate_producer_profile
from .schedule_io import (
    DAYS_OF_WEEK,
    async_get_space_schedules,
    async_update_space_schedule,
)
from .ui_structure import async_get_ui_structure

_NON_EMPTY_STRING = probatio.All(str, probatio.Strip, probatio.NonEmpty())

_PROFILE_CATALOG_CATEGORIES: tuple[str, ...] = (
    "heat_pump",
    ProducerType.MODULATING_BOILER.value,
    ProducerType.ATMOSPHERIC_BOILER.value,
    ProducerType.STEAM_BOILER.value,
    ProducerType.FURNACE.value,
)

_SCHEDULE_HVAC_MODES: tuple[str, ...] = (
    HVACMode.HEAT.value,
    HVACMode.COOL.value,
    HVACMode.HEAT_COOL.value,
    HVACMode.OFF.value,
)

_SCHEDULE_BLOCK_SCHEMA = probatio.Schema(
    {
        probatio.Required(
            "from",
            description="Block start time in HH:MM or HH:MM:SS (e.g. '00:00:00').",
        ): _NON_EMPTY_STRING,
        probatio.Required(
            "to",
            description=(
                "Block end time in HH:MM or HH:MM:SS (up to '24:00:00'; "
                "must satisfy from < to with no overlaps)."
            ),
        ): _NON_EMPTY_STRING,
        probatio.Required(
            "data",
            description=(
                "HVAC payload matching the thermostat's supported hvac_mode from "
                "hvac_fusion__get_space_schedules (omit cool_to on heat-only or "
                "heat_to on cool-only systems)."
            ),
        ): probatio.Schema(
            {
                probatio.Required(
                    "hvac_mode",
                    description="Target HVAC mode for this block.",
                ): probatio.In(_SCHEDULE_HVAC_MODES),
                probatio.Optional(
                    "heat_to",
                    description="Heating target in °F (45.0-90.0; must satisfy heat_to <= cool_to in heat_cool).",
                ): probatio.All(float, probatio.Range(min=45.0, max=90.0)),
                probatio.Optional(
                    "cool_to",
                    description="Cooling target in °F (45.0-90.0; must satisfy heat_to <= cool_to in heat_cool).",
                ): probatio.All(float, probatio.Range(min=45.0, max=90.0)),
            }
        ),
    }
)

_SCHEDULE_DAYS_SCHEMA = probatio.Schema(
    {
        probatio.Optional(
            day,
            description=f"Complete ordered block list for {day} (omit day to preserve unchanged).",
        ): [_SCHEDULE_BLOCK_SCHEMA]
        for day in DAYS_OF_WEEK
    }
)

_TEMP_SENSOR_ITEM_SCHEMA = probatio.Any(
    _NON_EMPTY_STRING,
    probatio.Schema(
        {
            probatio.Required(
                "entity_id",
                description="Space temperature sensor.* or climate.* entity_id.",
            ): _NON_EMPTY_STRING,
            probatio.Optional(
                "kind",
                description="Sensor placement kind ('ambient', 'wall_box', or 'emitter_onboard').",
            ): probatio.In([k.value for k in TempSensorKind]),
            probatio.Optional(
                "offset_f",
                description=(
                    "Synthesis temperature calibration offset in °F (-15.0 to 15.0; "
                    "t_cal = raw + offset_f, opposite sign of emitters[].offset)."
                ),
            ): probatio.All(float, probatio.Range(min=-15.0, max=15.0)),
            probatio.Optional(
                "base_weight",
                description="Base room-synthesis weight multiplier (0.05-5.0, default 1.0).",
            ): probatio.All(float, probatio.Range(min=0.05, max=5.0)),
            probatio.Optional(
                "room_id",
                description="Optional explicit room/area ID override (<= 64 chars).",
            ): _NON_EMPTY_STRING,
            probatio.Optional(
                "standby",
                description=(
                    "Optional boolean (default false): mark room as pre-curated standby "
                    "(dormant until activated by set_room_override; at least one non-standby "
                    "sensor must remain in the space)."
                ),
            ): bool,
        }
    ),
)

_OCC_SENSOR_ITEM_SCHEMA = probatio.Any(
    _NON_EMPTY_STRING,
    probatio.Schema(
        {
            probatio.Required(
                "entity_id",
                description="Intra-space occupancy sensor (binary_sensor.*, light.*, switch.*, or media_player.*).",
            ): _NON_EMPTY_STRING,
            probatio.Optional(
                "kind",
                description="Occupancy sensor kind ('occupancy', 'presence', 'motion', or 'supplemental').",
            ): probatio.In([k.value for k in OccupancySensorKind]),
            probatio.Optional(
                "room_id",
                description="Optional explicit room/area ID override (<= 64 chars).",
            ): _NON_EMPTY_STRING,
        }
    ),
)

_HYDRONIC_ELEMENT_SCHEMA = probatio.Schema(
    {
        probatio.Required(
            "emitter_type",
            description="Passive hydronic radiation type.",
        ): probatio.In([e.value for e in EmitterType]),
        probatio.Optional(
            "length_ft",
            description=(
                "Active finned element length in feet (0.5-500.0). "
                "Provide length_ft or rated_btu_at_180f (on fin_tube_baseboard, length_ft takes precedence)."
            ),
        ): probatio.All(float, probatio.Range(min=0.5, max=500.0)),
        probatio.Optional(
            "rated_btu_at_180f",
            description="Rated output at 180°F average water temperature in BTU/hr (500-200000).",
        ): probatio.All(float, probatio.Range(min=500.0, max=200000.0)),
        probatio.Optional(
            "fan_speed_factor",
            description="Blower speed output multiplier for kickspace/hydro_air (0.2-1.5; 1.0 = High).",
        ): probatio.All(float, probatio.Range(min=0.2, max=1.5)),
        probatio.Optional(
            "aquastat_cutin_f",
            description="Snap-disc blower cut-in water temperature in °F for kickspace/hydro_air (70-160).",
        ): probatio.All(float, probatio.Range(min=70.0, max=160.0)),
        probatio.Optional(
            "exponent",
            description="Custom heat-emission delta-T exponent (0.8-2.0).",
        ): probatio.All(float, probatio.Range(min=0.8, max=2.0)),
    }
)

_PRODUCER_UPDATE_SCHEMA = probatio.Schema(
    {
        probatio.Optional(
            "profile",
            description="Producer profile ID ('<make>/<model>.json', 'custom/<make>/<model>.json', or 'generic/<model>.json') matching producer category.",
        ): _NON_EMPTY_STRING,
        probatio.Optional(
            "offline",
            description=(
                "All producers: set true to exclude this producer and its emitters from all dispatch "
                "during equipment failure, maintenance, or seasonal shutdown (preserves emitter "
                "calibration; never delete a producer for temporary or seasonal outages). "
                "Set false to bring it back online."
            ),
        ): bool,
        probatio.Optional(
            "reset_mode",
            description="Modulating boiler only: 'fixed', 'outdoor_reset', or 'demand_ramp' (or null to reset).",
        ): probatio.Any(None, probatio.In([m.value for m in BoilerResetMode])),
        probatio.Optional(
            "demand_ramp_base_temp_f",
            description="Modulating boiler only: initial CH supply temp in °F (80-180, <= max, or null to reset).",
        ): probatio.Any(None, probatio.All(float, probatio.Range(min=80.0, max=180.0))),
        probatio.Optional(
            "demand_ramp_rate_f_per_min",
            description="Modulating boiler only: CH supply ramp rate in °F/min (0.05-5.0, or null to reset).",
        ): probatio.Any(None, probatio.All(float, probatio.Range(min=0.05, max=5.0))),
        probatio.Optional(
            "demand_ramp_max_temp_f",
            description="Modulating boiler only: max CH supply temp in °F (100-200, >= base, or null to reset).",
        ): probatio.Any(
            None, probatio.All(float, probatio.Range(min=100.0, max=200.0))
        ),
        probatio.Optional(
            "primary_flow_gpm",
            description="Modulating boiler only: primary loop flow rate in GPM (1.0-50.0, or null to reset).",
        ): probatio.Any(None, probatio.All(float, probatio.Range(min=1.0, max=50.0))),
    }
)

_EMITTER_UPDATE_SCHEMA = probatio.Schema(
    {
        probatio.Optional(
            "offset",
            description=(
                "Commanded setpoint offset in °F (-10.0 to 10.0; ideal_temp = target + offset, "
                "opposite sign of temp_sensors[].offset_f)."
            ),
        ): probatio.All(float, probatio.Range(min=-10.0, max=10.0)),
        probatio.Optional(
            "design_gpm",
            description="Hydronic emitter only: zone flow rate in GPM (0.5-30.0, or null to reset).",
        ): probatio.Any(None, probatio.All(float, probatio.Range(min=0.5, max=30.0))),
        probatio.Optional(
            "hydronic_elements",
            description=(
                "Hydronic emitter only: complete replacement list of passive radiation elements "
                "(pass all kept elements, or null/[] to clear; configure only on primary space for shared zones)."
            ),
        ): probatio.Any(None, [_HYDRONIC_ELEMENT_SCHEMA]),
    }
)

_SPACE_UPDATE_SCHEMA = probatio.Schema(
    {
        probatio.Optional(
            "envelope_score",
            description="Area-normalized envelope rating (1.0-10.0, supports decimals; lower = leakier).",
        ): probatio.All(float, probatio.Range(min=1.0, max=10.0)),
        probatio.Optional(
            "thermal_mass",
            description="Thermal inertia scale (1.0-5.0, supports decimals; higher = slower coast-down/warm-up).",
        ): probatio.All(float, probatio.Range(min=1.0, max=5.0)),
        probatio.Optional(
            "load_factor",
            description="Gross heat-loss multiplier (0.2-3.0, default 1.0, or null to reset; >1.0 also scales thermal capacitance).",
        ): probatio.Any(None, probatio.All(float, probatio.Range(min=0.2, max=3.0))),
        probatio.Optional(
            "temp_sensor",
            description="Primary space temperature sensor.* or climate.* entity_id.",
        ): _NON_EMPTY_STRING,
        probatio.Optional(
            "temp_sensors",
            description=(
                "Complete replacement list of space temperature sources (bare sensor.*/climate.* strings "
                "or rich metadata objects); pass all kept entries, or null/[] to clear."
            ),
        ): probatio.Any(None, [_TEMP_SENSOR_ITEM_SCHEMA]),
        probatio.Optional(
            "occupancy_sensors",
            description=(
                "Complete replacement list of Stage-2 intra-space comfort-weighting sensors "
                "(bare binary_sensor.*/light.*/switch.*/media_player.* strings or rich objects); "
                "pass all kept entries, or null/[] to clear."
            ),
        ): probatio.Any(None, [_OCC_SENSOR_ITEM_SCHEMA]),
        probatio.Optional(
            "emitters",
            description="Map of 0-based canonical emitter index strings ('0', '1', ...) from get_diagnostic_snapshot to emitter patches.",
        ): {str: _EMITTER_UPDATE_SCHEMA},
    }
)

_CALIBRATION_UPDATES_SCHEMA = probatio.Schema(
    {
        probatio.Optional(
            "outdoor_temperature_entity",
            description="Primary outdoor temperature sensor.* or weather.* entity_id.",
        ): _NON_EMPTY_STRING,
        probatio.Optional(
            "outdoor_temperature_fallback_entities",
            description=(
                "Complete replacement ordered list of fallback outdoor sensor.* or weather.* entity IDs "
                "(pass all kept entries, or null/[] to clear)."
            ),
        ): probatio.Any(None, [_NON_EMPTY_STRING]),
        probatio.Optional(
            "producers",
            description="Map of existing producer_id to producer calibration updates.",
        ): {str: _PRODUCER_UPDATE_SCHEMA},
        probatio.Optional(
            "spaces",
            description="Map of existing space_id to space/emitter calibration updates.",
        ): {str: _SPACE_UPDATE_SCHEMA},
    }
)

_ADVISOR_PROMPT = (
    "HVAC Fusion advisor tools are available on this API. Call "
    "hvac_fusion__get_advisor_guide(topic='index') to fetch relevant workflow "
    "guides before building custom equipment profiles or calibrating spaces, "
    "boilers, or schedules. For equipment failure, maintenance, or seasonal "
    "shutdown, mark the producer offline (producers.<id>.offline=true) via "
    "hvac_fusion__update_calibration rather than deleting the producer (which "
    "wipes calibrated emitters) or altering tariffs. Call "
    "hvac_fusion__get_ui_structure when guiding the user through GUI-only "
    "configuration menus (such as adding/deleting producers, spaces, or "
    "emitters, toggling live control, or changing safety/freeze-protection "
    "thresholds). Before writing calibration changes, consider calling "
    "hvac_fusion__export_config_backup so the user can restore if needed."
)


def _resolve_conf_url(hass: HomeAssistant, conf_key: str, default: str) -> str:
    """Resolve an optional configured base URL from loaded managers or fall back to default."""
    domain_data = hass.data.get(DOMAIN)
    if isinstance(domain_data, dict):
        for val in domain_data.values():
            conf = getattr(val, "conf", None)
            if isinstance(conf, dict) and conf.get(conf_key):
                return str(conf[conf_key])
    return default


def _resolve_advisor_base_url(hass: HomeAssistant) -> str:
    """Resolve optional configured advisor_base_url or fall back to default."""
    return _resolve_conf_url(hass, CONF_ADVISOR_BASE_URL, DEFAULT_ADVISOR_BASE_URL)


class _HvacFusionToolBase(Tool):
    """Shared argument-parsing, manager/entry resolution, and error-envelope helpers."""

    integration = DOMAIN

    def _parse_args(
        self, tool_input: ToolInput
    ) -> tuple[dict[str, Any] | None, ToolResult | None]:
        try:
            return self.parameters(tool_input.tool_args), None
        except probatio.Invalid as err:
            return None, ToolResult(data={"error": str(err)}, error=True)

    @staticmethod
    def _require_manager(hass: HomeAssistant) -> tuple[Any | None, ToolResult | None]:
        manager = get_manager(hass)
        if manager is None:
            return None, ToolResult(
                data={"error": "HVAC Fusion is not currently loaded."}, error=True
            )
        return manager, None

    @staticmethod
    def _require_entry(
        hass: HomeAssistant,
    ) -> tuple[Any | None, Any | None, ToolResult | None]:
        manager = get_manager(hass)
        entry = get_active_config_entry(hass, manager)
        if entry is None:
            return (
                manager,
                None,
                ToolResult(
                    data={"error": "HVAC Fusion config entry is not available."},
                    error=True,
                ),
            )
        return manager, entry, None

    @staticmethod
    def _result(payload: dict[str, Any]) -> ToolResult:
        return ToolResult(data=payload, error="error" in payload)


class GetAdvisorGuideTool(_HvacFusionToolBase):
    """LLM tool returning hosted (ETag-cached) or bundled HVAC Fusion Advisor guides."""

    name = "hvac_fusion__get_advisor_guide"
    title = "Get HVAC Fusion advisor guide"
    description = (
        "Retrieve an HVAC Fusion Advisor guide in Markdown (or call with "
        "topic='index' to list available guides). Uses ETag-cached hosted guides "
        "with a bundled local fallback."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=True
    )
    parameters = probatio.Schema(
        {
            probatio.Optional(
                "topic",
                default="index",
                description=(
                    "Guide slug to fetch (e.g. 'equipment_profile_builder', "
                    "'fusion_commissioning_and_sensors', 'fusion_physics_calibration', "
                    "'schedule_efficiency_audit'), or 'index' to list all compatible guides."
                ),
            ): _NON_EMPTY_STRING,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Fetch the Advisor guide index or a specific guide."""
        args, err = self._parse_args(tool_input)
        if err is not None:
            return err
        assert args is not None
        base_url = _resolve_conf_url(
            hass, CONF_ADVISOR_BASE_URL, DEFAULT_ADVISOR_BASE_URL
        )
        return self._result(
            await async_get_advisor_guide(hass, topic=args["topic"], base_url=base_url)
        )


class GetProfileCatalogTool(_HvacFusionToolBase):
    """LLM tool listing remote, custom, and bundled HVAC producer profiles."""

    name = "hvac_fusion__get_profile_catalog"
    title = "List HVAC producer profile catalog"
    description = (
        "List available HVAC producer profiles from the ETag-cached remote catalog, "
        "local custom profiles, and bundled generic fallbacks without requiring "
        "external HTTP access. Supports optional 'category' and 'query' filters."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=True
    )
    parameters = probatio.Schema(
        {
            probatio.Optional(
                "category",
                description="Optional producer category filter.",
            ): probatio.In(_PROFILE_CATALOG_CATEGORIES),
            probatio.Optional(
                "query",
                description=(
                    "Optional case-insensitive substring filter matching profile_id, "
                    "make, series, model, or label (e.g. 'mitsubishi', 'alta')."
                ),
            ): _NON_EMPTY_STRING,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Fetch filtered profile catalog."""
        args, err = self._parse_args(tool_input)
        if err is not None:
            return err
        assert args is not None
        base_url = _resolve_conf_url(
            hass, CONF_PROFILES_BASE_URL, DEFAULT_PROFILES_BASE_URL
        )
        return self._result(
            await async_get_profile_catalog(
                hass,
                base_url=base_url,
                category=args.get("category"),
                query=args.get("query"),
            )
        )


class GetProfileTool(_HvacFusionToolBase):
    """LLM tool fetching a specific producer profile JSON or the v1 JSON Schema."""

    name = "hvac_fusion__get_profile"
    title = "Get HVAC producer profile or v1 schema"
    description = (
        "Retrieve the full JSON of a remote, local custom, or bundled generic "
        "producer profile (e.g. 'burnham/alta.json', 'mitsubishi/mxz_xcxxnahz2.json', "
        "'custom/mitsubishi/my_unit.json'), or pass profile_id='schema' to fetch the "
        "ETag-cached v1 producer JSON Schema."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=True
    )
    parameters = probatio.Schema(
        {
            probatio.Required(
                "profile_id",
                description=(
                    "Profile identifier ('<make>/<model>[.json]', "
                    "'custom/<make>/<model>[.json]', 'generic/<model>[.json]') "
                    "or 'schema' for the v1 JSON Schema."
                ),
            ): _NON_EMPTY_STRING,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return profile JSON or v1 JSON Schema."""
        args, err = self._parse_args(tool_input)
        if err is not None:
            return err
        assert args is not None
        base_url = _resolve_conf_url(
            hass, CONF_PROFILES_BASE_URL, DEFAULT_PROFILES_BASE_URL
        )
        return self._result(
            await async_get_profile_document(
                hass, profile_id=args["profile_id"], base_url=base_url
            )
        )


class SaveCustomProfileTool(_HvacFusionToolBase):
    """LLM tool validating and installing a custom v1 producer profile locally."""

    name = "hvac_fusion__save_custom_profile"
    title = "Save custom HVAC producer profile"
    description = (
        "Validate a v1 HVAC producer profile JSON against the full schema and "
        "physics rules and save it locally under .storage/hvac_fusion/profiles/custom/ "
        "so it can be selected immediately in HVAC Fusion. Call "
        "hvac_fusion__get_advisor_guide(topic='equipment_profile_builder') first "
        "for authoritative data-sourcing and curve-formatting rules."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=False, idempotent=True, open_world=False
    )
    parameters = probatio.Schema(
        {
            probatio.Required(
                "manufacturer_slug",
                description=(
                    "Lowercase manufacturer slug matching ^[a-z0-9][a-z0-9_-]*$ "
                    "(e.g. 'mitsubishi', 'burnham'). Cannot be 'generic' or 'custom'."
                ),
            ): _NON_EMPTY_STRING,
            probatio.Required(
                "model_slug",
                description=(
                    "Lowercase series/model slug matching ^[a-z0-9][a-z0-9_-]*$ "
                    "(e.g. 'mxz_smxxnamhz', 'alta')."
                ),
            ): _NON_EMPTY_STRING,
            probatio.Required(
                "profile",
                description=(
                    "v1 producer profile JSON object conforming to "
                    "https://dlarrick.github.io/hvac-profiles/schema/v1/producer.schema.json."
                ),
            ): dict,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Validate and save a custom producer profile."""
        args, err = self._parse_args(tool_input)
        if err is not None:
            return err
        assert args is not None
        manufacturer_slug: str = args["manufacturer_slug"]
        model_slug: str = args["model_slug"]
        profile: dict[str, Any] = args["profile"]

        errors = validate_producer_profile(profile, manufacturer_slug, model_slug)
        if errors:
            return ToolResult(
                data={
                    "error": "Profile validation failed.",
                    "validation_errors": errors,
                },
                error=True,
            )

        try:
            profile_id, saved_path, overwrote = await async_save_custom_profile(
                hass,
                manufacturer_slug,
                model_slug,
                profile,
                skip_validation=True,
            )
        except (OSError, RuntimeError, ValueError) as exc:
            return ToolResult(data={"error": str(exc)}, error=True)

        reload_hint = (
            " Because an existing custom profile was updated, reload the HVAC Fusion "
            "config entry (e.g. via config__reload_config_entry) if any producer "
            "already references it."
            if overwrote
            else ""
        )
        return ToolResult(
            data={
                "profile_id": profile_id,
                "saved_path": str(saved_path),
                "overwrote_existing": overwrote,
                "next_steps": (
                    "The custom profile is now selectable under HVAC Fusion "
                    f"Options -> Manage Producers.{reload_hint} Consider contributing "
                    "it to https://github.com/dlarrick/hvac-profiles under CC BY-SA 4.0."
                ),
            }
        )


class DeleteCustomProfileTool(_HvacFusionToolBase):
    """LLM tool removing an unreferenced local custom producer profile."""

    name = "hvac_fusion__delete_custom_profile"
    title = "Delete unused custom HVAC producer profile"
    description = (
        "Delete a locally saved custom/<make>/<model>.json producer profile "
        "when it is no longer referenced by any configured producer (for example, "
        "after migrating a producer to an accepted upstream profile via "
        "hvac_fusion__update_calibration)."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=True, idempotent=True, open_world=False
    )
    parameters = probatio.Schema(
        {
            probatio.Required(
                "profile_id",
                description=(
                    "Custom profile identifier such as 'custom/mitsubishi/mxz_smxxnamhz.json'."
                ),
            ): _NON_EMPTY_STRING,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Delete an unreferenced custom producer profile."""
        args, err = self._parse_args(tool_input)
        if err is not None:
            return err
        assert args is not None
        return self._result(
            await async_delete_custom_profile(
                hass, get_manager(hass), args["profile_id"]
            )
        )


class GetUiStructureTool(_HvacFusionToolBase):
    """LLM tool returning the live Options Flow UI menu & field tree from strings.json."""

    name = "hvac_fusion__get_ui_structure"
    title = "Get HVAC Fusion Options Flow UI structure"
    description = (
        "Return a structured JSON map of the installed HVAC Fusion Options Flow UI "
        "(entry path, menus, sub-menus, sections, verbatim field labels, deletion "
        "mechanics, Save & Exit commit requirement, and quick click-paths for "
        "GUI-only tasks). Call this before walking the homeowner through adding or "
        "removing producers, spaces, emitters, or changing GUI-only settings."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    parameters = probatio.Schema({})

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return live Options Flow UI navigation tree."""
        _, err = self._parse_args(tool_input)
        if err is not None:
            return err
        return ToolResult(data=await async_get_ui_structure(hass))


class GetDiagnosticSnapshotTool(_HvacFusionToolBase):
    """LLM tool returning the current HVAC Fusion diagnostic & calibration snapshot."""

    name = "hvac_fusion__get_diagnostic_snapshot"
    title = "Get HVAC Fusion diagnostic snapshot"
    description = (
        "Return a comprehensive JSON snapshot of HVAC Fusion topology, resolved "
        "boiler/heat-pump parameters, spaces, emitter indices, sensor synthesis, "
        "emitter compensation, modeled recovery rates, tariffs, calibration_notes, "
        "local custom profiles (with remote-index matches), and scoped history entities."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    parameters = probatio.Schema({})

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return live HVAC Fusion diagnostic snapshot."""
        _, err = self._parse_args(tool_input)
        if err is not None:
            return err
        manager, mgr_err = self._require_manager(hass)
        if mgr_err is not None:
            return mgr_err
        entry = get_active_config_entry(hass, manager)
        return ToolResult(
            data=await async_build_diagnostic_snapshot(hass, entry, manager)
        )


class GetStateHistoryTool(_HvacFusionToolBase):
    """LLM tool querying Recorder state transitions strictly for HVAC Fusion entities."""

    name = "hvac_fusion__get_state_history"
    title = "Get HVAC Fusion state transition history"
    description = (
        "Query Home Assistant Recorder state and attribute transitions (such as "
        "hvac_action, active_producer, in_recovery, setpoints, and boiler supply "
        "estimates) strictly scoped to HVAC Fusion spaces, producers, physical "
        "emitters, and configured sensors. Window is capped at 14 days."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    parameters = probatio.Schema(
        {
            probatio.Required(
                "start_time",
                description="Start of history window in ISO-8601 format (UTC or with offset).",
            ): _NON_EMPTY_STRING,
            probatio.Optional(
                "end_time",
                description="Optional end of history window in ISO-8601 format (defaults to now UTC).",
            ): _NON_EMPTY_STRING,
            probatio.Optional(
                "entity_ids",
                description=(
                    "Optional subset of HVAC Fusion-scoped entity IDs to query "
                    "(see scoped_history_entities in get_diagnostic_snapshot). "
                    "When omitted, defaults to space climates, producer sensors, physical emitters, "
                    "and window sensors; pass explicit entity_ids to include diagnostic/cost/HDD, "
                    "outdoor, room temp, or occupancy sensors. "
                    "For multi-day calibration windows, query 1 space at a time in 2-3 day chunks "
                    "to stay under the 1,000-event cap."
                ),
            ): [_NON_EMPTY_STRING],
            probatio.Optional(
                "max_events",
                default=DEFAULT_MAX_HISTORY_EVENTS,
                description=(
                    f"Maximum total transition rows to return (1-{MAX_HISTORY_EVENTS_CAP}, "
                    f"default {DEFAULT_MAX_HISTORY_EVENTS})."
                ),
            ): probatio.All(int, probatio.Range(min=1, max=MAX_HISTORY_EVENTS_CAP)),
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Fetch scoped Recorder state transitions."""
        args, err = self._parse_args(tool_input)
        if err is not None:
            return err
        assert args is not None
        manager, mgr_err = self._require_manager(hass)
        if mgr_err is not None:
            return mgr_err
        return self._result(
            await async_get_hvac_state_history(
                hass,
                manager,
                start_time=args["start_time"],
                end_time=args.get("end_time"),
                entity_ids=args.get("entity_ids"),
                max_events=args["max_events"],
            )
        )


class GetSpaceSchedulesTool(_HvacFusionToolBase):
    """LLM tool reading 7-day native Home Assistant schedules attached to HVAC spaces."""

    name = "hvac_fusion__get_space_schedules"
    title = "Get HVAC Fusion space schedules"
    description = (
        "Read all 7-day native Home Assistant schedule presets attached to HVAC Fusion "
        "spaces (including monday-sunday blocks, active preset, and editability flags "
        "for storage vs YAML, Butler-owned, foreign non-HVAC, and UI edit locks)."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    parameters = probatio.Schema(
        {
            probatio.Optional(
                "space_id",
                description="Optional space_id to filter results to a single space.",
            ): _NON_EMPTY_STRING,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Read 7-day space schedule presets."""
        args, err = self._parse_args(tool_input)
        if err is not None:
            return err
        assert args is not None
        manager, mgr_err = self._require_manager(hass)
        if mgr_err is not None:
            return mgr_err
        return self._result(
            await async_get_space_schedules(
                hass, manager, space_id=args.get("space_id")
            )
        )


class UpdateSpaceScheduleTool(_HvacFusionToolBase):
    """LLM tool updating an editable native Home Assistant storage HVAC schedule."""

    name = "hvac_fusion__update_space_schedule"
    title = "Update HVAC Fusion space schedule"
    description = (
        "Update one or more days of an editable native Home Assistant storage schedule "
        "attached to an HVAC Fusion space preset. Omitted weekdays are preserved. "
        "Refuses edits to Butler-owned schedules, YAML schedules, foreign non-HVAC "
        "schedules, or schedules locked in the UI."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=False, idempotent=True, open_world=False
    )
    parameters = probatio.Schema(
        {
            probatio.Required(
                "entity_id",
                description="Schedule entity ID (e.g. 'schedule.first_floor_winter').",
            ): _NON_EMPTY_STRING,
            probatio.Required(
                "days",
                description=(
                    "Weekday updates ('monday'..'sunday'); include only weekdays you are "
                    "changing—omitted weekdays are preserved."
                ),
            ): _SCHEDULE_DAYS_SCHEMA,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Validate and write updated schedule blocks."""
        args, err = self._parse_args(tool_input)
        if err is not None:
            return err
        assert args is not None
        manager, mgr_err = self._require_manager(hass)
        if mgr_err is not None:
            return mgr_err
        return self._result(
            await async_update_space_schedule(
                hass, manager, entity_id=args["entity_id"], days=args["days"]
            )
        )


class UpdateCalibrationTool(_HvacFusionToolBase):
    """LLM tool applying bounded calibration updates to existing HVAC Fusion entities."""

    name = "hvac_fusion__update_calibration"
    title = "Update HVAC Fusion calibration parameters"
    description = (
        "Apply validated calibration updates to existing HVAC Fusion producers (including "
        "marking a producer offline for failure, maintenance, or seasonal shutdown), spaces, "
        "emitters, and outdoor fallback sensors, recording a timestamped audit note in "
        "calibration_notes. Cannot add/remove producers, spaces, or emitters, change "
        "physical actuation entity_ids, flip control_enabled, or alter "
        "heat_pump_safety_band_f / freeze_protection_temp_f (those remain GUI-only). "
        "Emitter updates are keyed by emitter index string ('0', '1', ...) from "
        "get_diagnostic_snapshot."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=False, idempotent=True, open_world=False
    )
    parameters = probatio.Schema(
        {
            probatio.Required(
                "updates",
                description=(
                    "Calibration patch object (pass {} to record a commissioning/verification "
                    "note without changing parameters). List fields replace the full list."
                ),
            ): _CALIBRATION_UPDATES_SCHEMA,
            probatio.Required(
                "note",
                description=(
                    "Concise human-readable reason for this calibration update "
                    "(up to 800 characters; stored in the rolling calibration_notes audit log)."
                ),
            ): _NON_EMPTY_STRING,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Validate and persist bounded calibration changes."""
        args, err = self._parse_args(tool_input)
        if err is not None:
            return err
        assert args is not None
        manager, entry, entry_err = self._require_entry(hass)
        if entry_err is not None:
            return entry_err
        assert entry is not None
        return self._result(
            await async_update_calibration(
                hass, entry, manager, updates=args["updates"], note=args["note"]
            )
        )


class ExportConfigBackupTool(_HvacFusionToolBase):
    """LLM tool exporting a version-stamped backup of current HVAC Fusion options."""

    name = "hvac_fusion__export_config_backup"
    title = "Export HVAC Fusion config backup"
    description = (
        "Export a version-stamped JSON snapshot of current HVAC Fusion options so "
        "calibration changes can be safely undone with hvac_fusion__restore_config_backup."
    )
    annotations = ToolAnnotations(
        read_only=True, destructive=False, idempotent=True, open_world=False
    )
    parameters = probatio.Schema({})

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Export current config entry options with version metadata."""
        _, err = self._parse_args(tool_input)
        if err is not None:
            return err
        _, entry, entry_err = self._require_entry(hass)
        if entry_err is not None:
            return entry_err
        assert entry is not None
        return ToolResult(data=await async_export_config_backup(hass, entry))


class RestoreConfigBackupTool(_HvacFusionToolBase):
    """LLM tool restoring a version-matched HVAC Fusion configuration backup."""

    name = "hvac_fusion__restore_config_backup"
    title = "Restore HVAC Fusion config backup"
    description = (
        "Restore calibration settings from a backup previously returned by "
        "hvac_fusion__export_config_backup. Strictly refuses restores if the backup's "
        "HVAC Fusion software version does not match the currently installed version, "
        "and preserves current GUI-only safety settings (control_enabled, "
        "heat_pump_safety_band_f, freeze_protection_temp_f, producer/space membership, "
        "and physical entity_ids)."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=True, idempotent=True, open_world=False
    )
    parameters = probatio.Schema(
        {
            probatio.Required(
                "backup",
                description="Backup JSON object returned by hvac_fusion__export_config_backup.",
            ): dict,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Validate version match and restore backed-up calibration options."""
        args, err = self._parse_args(tool_input)
        if err is not None:
            return err
        assert args is not None
        manager, entry, entry_err = self._require_entry(hass)
        if entry_err is not None:
            return entry_err
        assert entry is not None
        return self._result(
            await async_restore_config_backup(
                hass, entry, manager, backup=args["backup"]
            )
        )


_ADMIN_TOOLS: tuple[Tool, ...] = (
    GetAdvisorGuideTool(),
    GetUiStructureTool(),
    GetProfileCatalogTool(),
    GetProfileTool(),
    SaveCustomProfileTool(),
    DeleteCustomProfileTool(),
    GetDiagnosticSnapshotTool(),
    GetStateHistoryTool(),
    GetSpaceSchedulesTool(),
    UpdateSpaceScheduleTool(),
    UpdateCalibrationTool(),
    ExportConfigBackupTool(),
    RestoreConfigBackupTool(),
)


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return HVAC Fusion LLM tools strictly for the admin Home Assistant MCP API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(tools=list(_ADMIN_TOOLS), prompt=_ADVISOR_PROMPT)
