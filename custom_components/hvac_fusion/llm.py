"""Native Home Assistant LLM / MCP tools for HVAC Fusion (LLM_API_HOME_ASSISTANT)."""

from __future__ import annotations

from typing import Any, override

import probatio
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
from .schedule_io import async_get_space_schedules, async_update_space_schedule
from .ui_structure import async_get_ui_structure

_NON_EMPTY_STRING = probatio.All(str, probatio.Strip, probatio.NonEmpty())

_ADVISOR_PROMPT = (
    "HVAC Fusion advisor tools are available on this API. Call "
    "hvac_fusion__get_advisor_guide(topic='index') to fetch relevant workflow "
    "guides before building custom equipment profiles or calibrating spaces, "
    "boilers, or schedules. Call hvac_fusion__get_ui_structure when guiding "
    "the user through GUI-only configuration menus (such as adding/deleting "
    "producers, spaces, or emitters, or toggling live control). Before writing "
    "calibration changes, consider calling hvac_fusion__export_config_backup "
    "so the user can restore if needed."
)


def _resolve_advisor_base_url(hass: HomeAssistant) -> str:
    """Resolve optional configured advisor_base_url or fall back to default."""
    domain_data = hass.data.get(DOMAIN)
    if isinstance(domain_data, dict):
        for val in domain_data.values():
            conf = getattr(val, "conf", None)
            if isinstance(conf, dict) and conf.get(CONF_ADVISOR_BASE_URL):
                return str(conf[CONF_ADVISOR_BASE_URL])
    return DEFAULT_ADVISOR_BASE_URL


def _resolve_profiles_base_url(hass: HomeAssistant) -> str:
    """Resolve optional configured profiles_base_url or fall back to default."""
    domain_data = hass.data.get(DOMAIN)
    if isinstance(domain_data, dict):
        for val in domain_data.values():
            conf = getattr(val, "conf", None)
            if isinstance(conf, dict) and conf.get(CONF_PROFILES_BASE_URL):
                return str(conf[CONF_PROFILES_BASE_URL])
    return DEFAULT_PROFILES_BASE_URL


class GetAdvisorGuideTool(Tool):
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
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Optional(
                "topic",
                default="index",
                description=(
                    "Guide slug to fetch (e.g. 'equipment_profile_builder'), "
                    "or 'index' to list all compatible guides."
                ),
            ): _NON_EMPTY_STRING,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Fetch the Advisor guide index or a specific guide."""
        args = self.parameters(tool_input.tool_args)
        topic: str = args["topic"]
        base_url = _resolve_advisor_base_url(hass)
        result = await async_get_advisor_guide(hass, topic=topic, base_url=base_url)
        return ToolResult(data=result, error="error" in result)


class GetProfileCatalogTool(Tool):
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
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Optional(
                "category",
                description=(
                    "Optional category filter: 'heat_pump', 'modulating_boiler', "
                    "'atmospheric_boiler', 'steam_boiler', or 'furnace'."
                ),
            ): _NON_EMPTY_STRING,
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
        args = self.parameters(tool_input.tool_args)
        result = await async_get_profile_catalog(
            hass,
            base_url=_resolve_profiles_base_url(hass),
            category=args.get("category"),
            query=args.get("query"),
        )
        return ToolResult(data=result, error="error" in result)


class GetProfileTool(Tool):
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
    integration = DOMAIN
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
        args = self.parameters(tool_input.tool_args)
        result = await async_get_profile_document(
            hass,
            profile_id=args["profile_id"],
            base_url=_resolve_profiles_base_url(hass),
        )
        return ToolResult(data=result, error="error" in result)


class SaveCustomProfileTool(Tool):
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
    integration = DOMAIN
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
        args = self.parameters(tool_input.tool_args)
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
                hass, manufacturer_slug, model_slug, profile
            )
        except (OSError, RuntimeError, ValueError) as err:
            return ToolResult(data={"error": str(err)}, error=True)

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


class DeleteCustomProfileTool(Tool):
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
    integration = DOMAIN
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
        args = self.parameters(tool_input.tool_args)
        manager = get_manager(hass)
        result = await async_delete_custom_profile(hass, manager, args["profile_id"])
        return ToolResult(data=result, error="error" in result)


class GetUiStructureTool(Tool):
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
    integration = DOMAIN
    parameters = probatio.Schema({})

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return live Options Flow UI navigation tree."""
        self.parameters(tool_input.tool_args)
        structure = await async_get_ui_structure(hass)
        return ToolResult(data=structure)


class GetDiagnosticSnapshotTool(Tool):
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
    integration = DOMAIN
    parameters = probatio.Schema({})

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Return live HVAC Fusion diagnostic snapshot."""
        self.parameters(tool_input.tool_args)
        manager = get_manager(hass)
        if manager is None:
            return ToolResult(
                data={"error": "HVAC Fusion is not currently loaded."}, error=True
            )
        entry = get_active_config_entry(hass, manager)
        snapshot = await async_build_diagnostic_snapshot(hass, entry, manager)
        return ToolResult(data=snapshot)


class GetStateHistoryTool(Tool):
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
    integration = DOMAIN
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
                    "(see scoped_history_entities in get_diagnostic_snapshot)."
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
        args = self.parameters(tool_input.tool_args)
        manager = get_manager(hass)
        if manager is None:
            return ToolResult(
                data={"error": "HVAC Fusion is not currently loaded."}, error=True
            )
        result = await async_get_hvac_state_history(
            hass,
            manager,
            start_time=args["start_time"],
            end_time=args.get("end_time"),
            entity_ids=args.get("entity_ids"),
            max_events=args["max_events"],
        )
        return ToolResult(data=result, error="error" in result)


class GetSpaceSchedulesTool(Tool):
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
    integration = DOMAIN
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
        args = self.parameters(tool_input.tool_args)
        manager = get_manager(hass)
        if manager is None:
            return ToolResult(
                data={"error": "HVAC Fusion is not currently loaded."}, error=True
            )
        result = await async_get_space_schedules(
            hass, manager, space_id=args.get("space_id")
        )
        return ToolResult(data=result, error="error" in result)


class UpdateSpaceScheduleTool(Tool):
    """LLM tool updating an editable native Home Assistant storage HVAC schedule."""

    name = "hvac_fusion__update_space_schedule"
    title = "Update HVAC Fusion space schedule"
    description = (
        "Update one or more days of an editable native Home Assistant storage schedule "
        "attached to an HVAC Fusion space preset. Omitted weekdays are preserved. "
        "Refuses edits to Butler-owned schedules, YAML schedules, foreign non-HVAC "
        "schedules, or schedules locked in the UI. Each block requires 'from', 'to' "
        "(HH:MM or HH:MM:SS, non-overlapping, from < to), and 'data': "
        "{hvac_mode, heat_to, cool_to}."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Required(
                "entity_id",
                description="Schedule entity ID (e.g. 'schedule.first_floor_winter').",
            ): _NON_EMPTY_STRING,
            probatio.Required(
                "days",
                description=(
                    "Object keyed by weekday names ('monday'..'sunday') mapping to "
                    "lists of {from, to, data: {hvac_mode, heat_to?, cool_to?}} blocks."
                ),
            ): dict,
        }
    )

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Validate and write updated schedule blocks."""
        args = self.parameters(tool_input.tool_args)
        manager = get_manager(hass)
        if manager is None:
            return ToolResult(
                data={"error": "HVAC Fusion is not currently loaded."}, error=True
            )
        result = await async_update_space_schedule(
            hass, manager, entity_id=args["entity_id"], days=args["days"]
        )
        return ToolResult(data=result, error="error" in result)


class UpdateCalibrationTool(Tool):
    """LLM tool applying bounded calibration updates to existing HVAC Fusion entities."""

    name = "hvac_fusion__update_calibration"
    title = "Update HVAC Fusion calibration parameters"
    description = (
        "Apply validated calibration updates to existing HVAC Fusion producers, spaces, "
        "emitters, and outdoor fallback sensors, recording a timestamped audit note in "
        "calibration_notes. Cannot add/remove producers, spaces, or emitters, change "
        "physical actuation entity_ids, flip control_enabled, or alter "
        "heat_pump_safety_band_f (those remain GUI-only). Emitter updates are keyed by "
        "emitter index string ('0', '1', ...) from get_diagnostic_snapshot."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=False, idempotent=True, open_world=False
    )
    integration = DOMAIN
    parameters = probatio.Schema(
        {
            probatio.Required(
                "updates",
                description=(
                    "Object containing any subset of 'outdoor_temperature_entity', "
                    "'outdoor_temperature_fallback_entities', "
                    "'producers' ({producer_id: {profile?, reset_mode?, demand_ramp_*?, primary_flow_gpm?}}), "
                    "and 'spaces' ({space_id: {envelope_score?, thermal_mass?, load_factor?, "
                    "temp_sensor?, temp_sensors?, occupancy_sensors?, emitters?: {'0': {offset?, design_gpm?, hydronic_elements?}}}}). "
                    "Pass {} to record a commissioning/verification note without changing parameters."
                ),
            ): dict,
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
        args = self.parameters(tool_input.tool_args)
        manager = get_manager(hass)
        entry = get_active_config_entry(hass, manager)
        if entry is None:
            return ToolResult(
                data={"error": "HVAC Fusion config entry is not available."}, error=True
            )
        result = await async_update_calibration(
            hass, entry, manager, updates=args["updates"], note=args["note"]
        )
        return ToolResult(data=result, error="error" in result)


class ExportConfigBackupTool(Tool):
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
    integration = DOMAIN
    parameters = probatio.Schema({})

    @override
    async def async_call(
        self, hass: HomeAssistant, tool_input: ToolInput, llm_context: LLMContext
    ) -> ToolResult:
        """Export current config entry options with version metadata."""
        self.parameters(tool_input.tool_args)
        manager = get_manager(hass)
        entry = get_active_config_entry(hass, manager)
        if entry is None:
            return ToolResult(
                data={"error": "HVAC Fusion config entry is not available."}, error=True
            )
        backup = await async_export_config_backup(hass, entry)
        return ToolResult(data=backup)


class RestoreConfigBackupTool(Tool):
    """LLM tool restoring a version-matched HVAC Fusion configuration backup."""

    name = "hvac_fusion__restore_config_backup"
    title = "Restore HVAC Fusion config backup"
    description = (
        "Restore calibration settings from a backup previously returned by "
        "hvac_fusion__export_config_backup. Strictly refuses restores if the backup's "
        "HVAC Fusion software version does not match the currently installed version, "
        "and preserves current GUI-only safety settings (control_enabled, "
        "heat_pump_safety_band_f, producer/space membership, and physical entity_ids)."
    )
    annotations = ToolAnnotations(
        read_only=False, destructive=True, idempotent=True, open_world=False
    )
    integration = DOMAIN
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
        args = self.parameters(tool_input.tool_args)
        manager = get_manager(hass)
        entry = get_active_config_entry(hass, manager)
        if entry is None:
            return ToolResult(
                data={"error": "HVAC Fusion config entry is not available."}, error=True
            )
        result = await async_restore_config_backup(
            hass, entry, manager, backup=args["backup"]
        )
        return ToolResult(data=result, error="error" in result)


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return HVAC Fusion LLM tools strictly for the admin Home Assistant MCP API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(
        tools=[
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
        ],
        prompt=_ADVISOR_PROMPT,
    )
