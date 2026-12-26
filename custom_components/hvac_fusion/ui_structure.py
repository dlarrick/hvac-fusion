"""Structured Options Flow UI tree generated directly from strings.json for MCP guidance."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from homeassistant.core import HomeAssistant

_STRINGS_PATH = Path(__file__).resolve().parent / "strings.json"
_STRINGS_CACHE: dict[str, Any] | None = None

_PRODUCER_PROFILE_ALIASES = frozenset(
    {
        "heat_pump_profile",
        "boiler_profile",
        "modulating_boiler_profile",
        "atmospheric_boiler_profile",
        "steam_boiler_profile",
        "furnace_profile",
    }
)
_EMITTER_PRODUCER_FALLBACK = frozenset({"producer"})


def _read_strings_sync() -> dict[str, Any]:
    """Synchronously load strings.json from the integration package."""
    return json.loads(_STRINGS_PATH.read_text(encoding="utf-8"))


async def _async_load_strings(hass: HomeAssistant) -> dict[str, Any]:
    """Load and cache strings.json off the Home Assistant event loop."""
    global _STRINGS_CACHE
    if _STRINGS_CACHE is None:
        _STRINGS_CACHE = await hass.async_add_executor_job(_read_strings_sync)
    return _STRINGS_CACHE


def _step_from_strings(
    options_steps: dict[str, Any],
    step_id: str,
    *,
    exclude_fields: frozenset[str] = frozenset(),
    collapsed_sections: frozenset[str] = frozenset(),
    dynamic_actions: list[str] | None = None,
    children: dict[str, Any] | None = None,
    notes: list[str] | None = None,
) -> dict[str, Any]:
    """Build a compact UI step node using verbatim labels from strings.json."""
    raw = options_steps[step_id]
    node: dict[str, Any] = {
        "title": raw["title"],
    }
    if raw.get("description"):
        node["description"] = raw["description"]
    if dynamic_actions:
        node["actions"] = dynamic_actions

    section_field_keys: set[str] = set()
    raw_sections = raw.get("sections")
    if isinstance(raw_sections, dict) and raw_sections:
        sections_out: dict[str, Any] = {}
        for sec_id, sec in raw_sections.items():
            sec_data = sec.get("data", {})
            section_field_keys.update(sec_data.keys())
            sec_node: dict[str, Any] = {"name": sec["name"]}
            if sec.get("description"):
                sec_node["description"] = sec["description"]
            if sec_id in collapsed_sections:
                sec_node["collapsed_by_default"] = True
            sec_node["fields"] = {
                k: v for k, v in sec_data.items() if k not in exclude_fields
            }
            sections_out[sec_id] = sec_node
        node["sections"] = sections_out

    raw_data = raw.get("data")
    if isinstance(raw_data, dict):
        fields_out = {
            k: v
            for k, v in raw_data.items()
            if k not in exclude_fields and k not in section_field_keys
        }
        if fields_out:
            node["fields"] = fields_out

    if notes:
        node["notes"] = notes
    if children:
        node["children"] = children
    return node


def build_ui_structure(strings_data: dict[str, Any]) -> dict[str, Any]:
    """Assemble the full Options Flow navigation tree from parsed strings.json."""
    options_steps: dict[str, Any] = strings_data["options"]["step"]
    menu_opts: dict[str, str] = options_steps["init"]["menu_options"]

    entry_path = "Settings -> Devices & Services -> HVAC Fusion -> Configure"
    finish_label = menu_opts["finish"]
    producers_label = menu_opts["producers_menu"]
    spaces_label = menu_opts["spaces_menu"]
    policies_label = menu_opts["policies_menu"]
    global_label = menu_opts["global_settings"]

    producer_delete_label = options_steps["producer_edit"]["data"]["delete_producer"]
    space_delete_label = options_steps["space_edit"]["data"]["delete_space"]
    preset_delete_label = options_steps["preset_edit"]["data"]["delete_preset"]
    emitter_delete_label = options_steps["emitter_edit"]["data"]["delete_emitter"]
    emitter_entity_label = options_steps["emitter_edit"]["data"]["entity_id"]
    control_label = options_steps["policies_menu"]["sections"]["policies_section"][
        "data"
    ]["control_enabled"]
    policies_sec_name = options_steps["policies_menu"]["sections"]["policies_section"][
        "name"
    ]
    limits_sec_name = options_steps["policies_menu"]["sections"]["limits_section"][
        "name"
    ]
    safety_band_label = options_steps["policies_menu"]["sections"]["limits_section"][
        "data"
    ]["heat_pump_safety_band_f"]
    freeze_prot_label = options_steps["policies_menu"]["sections"]["limits_section"][
        "data"
    ]["freeze_protection_temp_f"]

    menus: dict[str, Any] = {
        "global_settings": {
            "menu_label": global_label,
            **_step_from_strings(options_steps, "global_settings"),
        },
        "producers_menu": {
            "menu_label": producers_label,
            **_step_from_strings(
                options_steps,
                "producers_menu",
                dynamic_actions=[
                    "+ Add a new producer",
                    "<Producer Name> (<producer_id>) -> opens Edit Producer directly",
                    "Back to Main Menu",
                ],
                children={
                    "producer_add": _step_from_strings(
                        options_steps,
                        "producer_add",
                        exclude_fields=_PRODUCER_PROFILE_ALIASES,
                        notes=[
                            "Equipment Profile list filters dynamically by Producer Type and includes local custom profiles.",
                            "Fuel Type is shown only for boilers and furnaces; Has Outdoor Reset Sensor Connected is shown only for modulating boilers.",
                            "Toggle 'Cancel Add' to exit without creating a producer.",
                        ],
                    ),
                    "producer_edit": _step_from_strings(
                        options_steps,
                        "producer_edit",
                        exclude_fields=_PRODUCER_PROFILE_ALIASES,
                        collapsed_sections=frozenset({"advanced_section"}),
                        notes=[
                            "Advanced / Calibrated Parameters section is shown (collapsed) for all producers (containing the offline maintenance toggle, plus boiler supply-reset fields for modulating boilers).",
                            f"Deletion is a checkbox at the bottom of this form ('{producer_delete_label}'); deleting a producer also removes emitters bound to it.",
                        ],
                    ),
                },
            ),
        },
        "spaces_menu": {
            "menu_label": spaces_label,
            **_step_from_strings(
                options_steps,
                "spaces_menu",
                dynamic_actions=[
                    "+ Add a new space",
                    "<Space Name> (<space_id>) -> opens Manage Space",
                    "Back to Main Menu",
                ],
                children={
                    "space_add": _step_from_strings(
                        options_steps,
                        "space_add",
                        notes=[
                            "Shared Boiler Role is shown only if at least one boiler producer exists.",
                            "Checking 'Configure primary emitter now' reveals inline primary emitter fields (requires at least one producer to exist first).",
                            "Toggle 'Cancel Add' to exit without creating a space.",
                        ],
                    ),
                    "space_manage": _step_from_strings(
                        options_steps,
                        "space_manage",
                        dynamic_actions=[
                            "Edit <Space Name> Settings",
                            "Manage Schedule Presets (<count>)",
                            "Manage Emitters (<count>)",
                            "Delete <Space Name>",
                            "Back to Spaces List",
                        ],
                        children={
                            "space_edit": _step_from_strings(
                                options_steps,
                                "space_edit",
                                collapsed_sections=frozenset({"advanced_section"}),
                                notes=[
                                    "Insulation & Air Sealing (1.0-10.0) and Thermal Mass (1.0-5.0) accept decimal values.",
                                    f"Deletion can be done either via '{space_delete_label}' at the bottom of this form or 'Delete <Space Name>' in Manage Space.",
                                ],
                            ),
                            "presets_menu": _step_from_strings(
                                options_steps,
                                "presets_menu",
                                dynamic_actions=[
                                    "+ Add a schedule preset",
                                    "<preset_name> (<schedule_entity>) -> opens Edit Preset directly",
                                    "Back to <Space Name>",
                                ],
                                children={
                                    "preset_add": _step_from_strings(
                                        options_steps, "preset_add"
                                    ),
                                    "preset_edit": _step_from_strings(
                                        options_steps,
                                        "preset_edit",
                                        notes=[
                                            f"Deletion is a checkbox at the bottom of this form ('{preset_delete_label}').",
                                        ],
                                    ),
                                },
                            ),
                            "emitters_menu": _step_from_strings(
                                options_steps,
                                "emitters_menu",
                                dynamic_actions=[
                                    "+ Add an emitter",
                                    "[<1-based index>] <type> (<producer> -> <entity_id> | advisory-only) -> opens Edit Emitter directly",
                                    "Back to <Space Name>",
                                ],
                                notes=[
                                    "UI emitter list numbers are 1-based ([1], [2], ...), whereas MCP get_diagnostic_snapshot / update_calibration emitter indices are 0-based ('0', '1', ...).",
                                    "At least one producer must be configured under Manage Producers before adding an emitter.",
                                ],
                                children={
                                    "emitter_add": _step_from_strings(
                                        options_steps,
                                        "emitter_add",
                                        exclude_fields=_EMITTER_PRODUCER_FALLBACK,
                                        notes=[
                                            "Visible producer and detail fields depend on Emitter Type: mini_split shows Bound Heat Pump Producer + Nominal BTU; hydronic shows Bound Boiler Producer + Hydronic Emitter Type + Zone ID; furnace shows Bound Furnace Producer.",
                                            "Physical Actuation Entity is optional (leave blank for advisory-only modeling).",
                                        ],
                                    ),
                                    "emitter_edit": _step_from_strings(
                                        options_steps,
                                        "emitter_edit",
                                        exclude_fields=_EMITTER_PRODUCER_FALLBACK,
                                        collapsed_sections=frozenset(
                                            {"advanced_section"}
                                        ),
                                        notes=[
                                            "Advanced / Calibrated Parameters section is shown (collapsed) only for hydronic emitters and preserves MCP-configured hydronic_elements unless reset is checked.",
                                            f"Deletion is a checkbox at the bottom of this form ('{emitter_delete_label}').",
                                        ],
                                    ),
                                },
                            ),
                            "space_delete": _step_from_strings(
                                options_steps, "space_delete"
                            ),
                        },
                    ),
                },
            ),
        },
        "policies_menu": {
            "menu_label": policies_label,
            **_step_from_strings(
                options_steps,
                "policies_menu",
                notes=[
                    "Tariff sections are shown dynamically based on configured producer types and fuels (e.g., Gas/Propane/Oil sections appear only when a producer uses that fuel). Operating & Safety Limits is always shown (Heat Pump Low Ambient Safety Band appears inside it only when a heat pump is configured).",
                ],
            ),
        },
    }

    return {
        "entry_path": entry_path,
        "commit_required": (
            f"All sub-menu edits are staged until you return to the root Options menu "
            f"and click '{finish_label}', which saves the configuration and reloads HVAC Fusion."
        ),
        "root_menu": dict(menu_opts),
        "gui_only_tasks": {
            "add_producer": (
                f"{entry_path} -> {producers_label} -> '+ Add a new producer' -> "
                f"submit -> 'Back to Main Menu' -> '{finish_label}'"
            ),
            "delete_producer": (
                f"{entry_path} -> {producers_label} -> select producer -> check "
                f"'{producer_delete_label}' -> submit -> 'Back to Main Menu' -> '{finish_label}'"
            ),
            "add_space": (
                f"{entry_path} -> {spaces_label} -> '+ Add a new space' -> "
                f"submit -> 'Back to Main Menu' -> '{finish_label}'"
            ),
            "delete_space": (
                f"{entry_path} -> {spaces_label} -> select space -> 'Delete <Space Name>' "
                f"(or 'Edit <Space Name> Settings' -> check '{space_delete_label}') -> "
                f"confirm/submit -> 'Back to Main Menu' -> '{finish_label}'"
            ),
            "add_emitter": (
                f"{entry_path} -> {spaces_label} -> select space -> 'Manage Emitters' -> "
                f"'+ Add an emitter' (requires producer added first) -> submit -> "
                f"return to main menu -> '{finish_label}'"
            ),
            "delete_emitter": (
                f"{entry_path} -> {spaces_label} -> select space -> 'Manage Emitters' -> "
                f"select emitter ([1-based index]) -> check '{emitter_delete_label}' -> "
                f"submit -> return to main menu -> '{finish_label}'"
            ),
            "change_physical_entity_id": (
                f"{entry_path} -> {spaces_label} -> select space -> 'Manage Emitters' -> "
                f"select emitter -> update '{emitter_entity_label}' -> submit -> "
                f"return to main menu -> '{finish_label}'"
            ),
            "toggle_control_enabled": (
                f"{entry_path} -> {policies_label} -> '{policies_sec_name}' -> "
                f"'{control_label}' -> submit -> '{finish_label}'"
            ),
            "change_heat_pump_safety_band": (
                f"{entry_path} -> {policies_label} -> '{limits_sec_name}' -> "
                f"'{safety_band_label}' -> submit -> '{finish_label}'"
            ),
            "change_freeze_protection_threshold": (
                f"{entry_path} -> {policies_label} -> '{limits_sec_name}' -> "
                f"'{freeze_prot_label}' -> submit -> '{finish_label}'"
            ),
        },
        "menus": menus,
    }


async def async_get_ui_structure(hass: HomeAssistant) -> dict[str, Any]:
    """Return the structured Options Flow UI navigation tree for MCP guidance."""
    strings_data = await _async_load_strings(hass)
    return build_ui_structure(strings_data)
