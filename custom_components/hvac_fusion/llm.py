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

from .advisor_store import async_get_advisor_guide
from .const import CONF_ADVISOR_BASE_URL, DEFAULT_ADVISOR_BASE_URL, DOMAIN
from .profile_store import async_save_custom_profile
from .profile_validator import validate_producer_profile

_NON_EMPTY_STRING = probatio.All(str, probatio.Strip, probatio.NonEmpty())

_ADVISOR_PROMPT = (
    "HVAC Fusion advisor guides are available via hvac_fusion__get_advisor_guide "
    "(call with topic='index' to list available guides before building custom "
    "equipment profiles or running calibration workflows)."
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


@callback
def async_get_tools(
    hass: HomeAssistant, llm_context: LLMContext, api_id: str
) -> LLMTools | None:
    """Return HVAC Fusion LLM tools strictly for the admin Home Assistant MCP API."""
    if api_id != LLM_API_HOME_ASSISTANT:
        return None

    return LLMTools(
        tools=[GetAdvisorGuideTool(), SaveCustomProfileTool()],
        prompt=_ADVISOR_PROMPT,
    )
