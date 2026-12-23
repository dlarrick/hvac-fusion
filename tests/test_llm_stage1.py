"""Tests for Stage 1 Tier-4 MCP tools: profile_validator, advisor_store, custom profiles, and llm.py."""

from __future__ import annotations

import ast
import copy
import hashlib
import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import aiohttp
import pytest
from homeassistant.const import CONF_ID, CONF_NAME
from homeassistant.core import Context, HomeAssistant
from homeassistant.helpers.llm import (
    LLM_API_ASSIST,
    LLM_API_HOME_ASSISTANT,
    LLMContext,
    ToolInput,
)

from custom_components.hvac_fusion import HvacFusionManager
from custom_components.hvac_fusion.advisor_store import (
    async_get_advisor_guide,
    async_list_advisor_guides,
)
from custom_components.hvac_fusion.config_flow import (
    async_get_available_producer_profiles,
)
from custom_components.hvac_fusion.const import (
    CONF_EMITTERS,
    CONF_OUTDOOR_TEMPERATURE_ENTITY,
    CONF_PRODUCERS,
    CONF_PROFILE,
    CONF_SPACES,
    CONF_TARIFFS,
    CONF_TYPE,
    AdvisorGuideSource,
)
from custom_components.hvac_fusion.llm import async_get_tools
from custom_components.hvac_fusion.profile_store import (
    async_ensure_profiles,
    async_list_custom_profiles,
    resolve_profile_path,
)
from custom_components.hvac_fusion.profile_validator import validate_producer_profile

VALID_HP_PROFILE: dict[str, Any] = {
    "make": "Mitsubishi Electric",
    "series": "MXZ-SM",
    "model": "MXZ-SMxxNAMHZ",
    "producer_type": "inverter_heat_pump",
    "min_operational_temp_f": -13.0,
    "heating_performance": {
        "full_load_cop": {"47": 3.4, "17": 2.1, "5": 1.9, "-13": 1.6},
        "part_load_cop": {"47": 4.2, "17": 2.7, "5": 2.2},
        "capacity_percentage": {"47": 100.0, "17": 100.0, "5": 100.0, "-13": 76.0},
    },
}

VALID_BOILER_PROFILE: dict[str, Any] = {
    "make": "Acme",
    "model": "Condense-100",
    "producer_type": "modulating_boiler",
    "fuel_type": "natural_gas",
    "rated_afue": 0.95,
    "turndown_ratio": 10.0,
}


class _FakeResponse:
    def __init__(
        self, status: int, text: str = "", headers: dict[str, str] | None = None
    ) -> None:
        self.status = status
        self._text = text
        self.headers = headers or {}

    async def text(self) -> str:
        return self._text

    async def __aenter__(self) -> _FakeResponse:
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None


class _FakeSession:
    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls: list[tuple[str, dict[str, str]]] = []

    def get(
        self, url: str, headers: dict[str, str] | None = None, **kwargs: Any
    ) -> _FakeResponse:
        hdrs = dict(headers or {})
        self.calls.append((url, hdrs))
        return self._handler(url, hdrs)


def _make_llm_context() -> LLMContext:
    return LLMContext(
        platform="mcp_server",
        context=Context(),
        language="en",
        assistant=None,
        device_id=None,
    )


def test_profile_validator_has_zero_homeassistant_imports() -> None:
    """Pure-Python module boundary: profile_validator.py must not import homeassistant."""
    path = (
        Path(__file__).resolve().parent.parent
        / "custom_components"
        / "hvac_fusion"
        / "profile_validator.py"
    )
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith("homeassistant")
        elif isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith("homeassistant")


def test_profile_validator_accepts_valid_and_rejects_bad_profiles() -> None:
    """Validator enforces full v1 schema + physics rules."""
    assert validate_producer_profile(VALID_HP_PROFILE, "mitsubishi", "mxz_sm") == []
    assert validate_producer_profile(VALID_BOILER_PROFILE, "acme", "condense_100") == []

    # Reserved & invalid slugs
    assert any(
        "reserved" in e
        for e in validate_producer_profile(VALID_HP_PROFILE, "generic", "unit")
    )
    assert any(
        "reserved" in e
        for e in validate_producer_profile(VALID_HP_PROFILE, "custom", "unit")
    )
    assert validate_producer_profile(VALID_HP_PROFILE, "BadSlug", "unit")
    assert validate_producer_profile(VALID_HP_PROFILE, "mitsubishi", "unit\n")

    # Extraneous house-specific properties
    bad_extra = copy.deepcopy(VALID_HP_PROFILE)
    bad_extra["nominal_btu"] = 36000
    assert any(
        "unsupported properties" in e for e in validate_producer_profile(bad_extra)
    )

    # Bool masquerading as number
    bad_bool = copy.deepcopy(VALID_BOILER_PROFILE)
    bad_bool["rated_afue"] = True
    assert any("rated_afue" in e for e in validate_producer_profile(bad_bool))

    # Wrong-base AFUE & invalid fuel/turndown
    bad_afue = copy.deepcopy(VALID_BOILER_PROFILE)
    bad_afue["rated_afue"] = 95
    assert any("rated_afue" in e for e in validate_producer_profile(bad_afue))

    # Swapped COP curves
    bad_swap = copy.deepcopy(VALID_HP_PROFILE)
    bad_swap["heating_performance"]["part_load_cop"]["47"] = 2.0
    assert any("swapped" in e for e in validate_producer_profile(bad_swap))

    # 1-based capacity_percentage
    bad_cap = copy.deepcopy(VALID_HP_PROFILE)
    bad_cap["heating_performance"]["capacity_percentage"] = {"47": 1.0, "17": 0.85}
    assert any("100-based" in e for e in validate_producer_profile(bad_cap))

    # Celsius keys & below min_operational_temp_f
    bad_c = copy.deepcopy(VALID_HP_PROFILE)
    bad_c["min_operational_temp_f"] = -30.0
    bad_c["heating_performance"]["full_load_cop"] = {"7": 3.4, "-8": 2.1}
    bad_c["heating_performance"]["part_load_cop"] = {"7": 4.2, "-8": 2.7}
    bad_c["heating_performance"]["capacity_percentage"] = {"7": 100.0, "-8": 90.0}
    assert any("not °C" in e for e in validate_producer_profile(bad_c))

    bad_min = copy.deepcopy(VALID_HP_PROFILE)
    bad_min["min_operational_temp_f"] = 0.0
    assert any(
        "below min_operational_temp_f" in e for e in validate_producer_profile(bad_min)
    )

    # Duplicate numeric keys
    bad_dup = copy.deepcopy(VALID_HP_PROFILE)
    bad_dup["heating_performance"]["full_load_cop"]["47.0"] = 3.4
    assert any("duplicate numeric" in e for e in validate_producer_profile(bad_dup))

    # Huge JSON integer (10**400), NaN, Inf, non-modulating turndown_ratio, invalid fuel/series
    bad_huge = copy.deepcopy(VALID_BOILER_PROFILE)
    bad_huge["rated_afue"] = 10**400
    assert any("rated_afue" in e for e in validate_producer_profile(bad_huge))

    bad_nan = copy.deepcopy(VALID_BOILER_PROFILE)
    bad_nan["rated_afue"] = float("nan")
    assert any("rated_afue" in e for e in validate_producer_profile(bad_nan))

    for ptype in ("atmospheric_boiler", "steam_boiler", "furnace"):
        fossil = {
            "make": "Acme",
            "model": "Classic",
            "producer_type": ptype,
            "fuel_type": "oil",
            "rated_afue": 0.84,
        }
        assert validate_producer_profile(fossil, "acme", "classic") == []
        fossil_td = {**fossil, "turndown_ratio": 5.0}
        assert any(
            "unsupported properties" in e for e in validate_producer_profile(fossil_td)
        )

    bad_fuel = {**VALID_BOILER_PROFILE, "fuel_type": "wood"}
    assert any("fuel_type" in e for e in validate_producer_profile(bad_fuel))
    bad_series = {**VALID_HP_PROFILE, "series": "   "}
    assert any("series" in e for e in validate_producer_profile(bad_series))
    bad_empty_perf = {**VALID_HP_PROFILE, "heating_performance": {}}
    assert any("full_load_cop" in e for e in validate_producer_profile(bad_empty_perf))


@pytest.mark.asyncio
async def test_llm_api_scoping_and_annotations(hass: HomeAssistant) -> None:
    """llm.py exposes tools strictly on LLM_API_HOME_ASSISTANT (never Assist)."""
    ctx = _make_llm_context()
    assert async_get_tools(hass, ctx, LLM_API_ASSIST) is None

    llm_tools = async_get_tools(hass, ctx, LLM_API_HOME_ASSISTANT)
    assert llm_tools is not None
    assert llm_tools.prompt and "hvac_fusion__get_advisor_guide" in llm_tools.prompt
    by_name = {t.name: t for t in llm_tools.tools}
    assert {
        "hvac_fusion__get_advisor_guide",
        "hvac_fusion__save_custom_profile",
    }.issubset(set(by_name))
    assert by_name["hvac_fusion__get_advisor_guide"].annotations.read_only is True
    assert by_name["hvac_fusion__save_custom_profile"].annotations.read_only is False
    assert by_name["hvac_fusion__save_custom_profile"].annotations.destructive is False

    # Verify OpenAPI 3.1 schema serialization matches HA mcp_server._format_tool
    import probatio
    from homeassistant.helpers.llm import selector_serializer

    for tool in llm_tools.tools:
        schema = probatio.to_openapi(
            tool.parameters,
            custom_serializer=selector_serializer,
            openapi_version="3.1.0",
        )
        assert schema["type"] == "object"
        assert isinstance(schema["properties"], dict)


@pytest.mark.asyncio
async def test_advisor_store_hosted_etag_sha_version_filter_and_bundled_fallback(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    """Advisor guides fetch via ETag, verify SHA-256, filter min_fusion_version, and fall back bundled."""
    hass.config.config_dir = str(tmp_path)

    remote_md = "# Remote Equipment Builder\n\nUpdated hosted guidance.\n"
    remote_sha = hashlib.sha256(remote_md.encode("utf-8")).hexdigest()
    hosted_index = {
        "version": 1,
        "generated_at": "2026-12-21T20:00:00Z",
        "url_template": "skills/{id}.md",
        "skills": [
            {
                "id": "equipment_profile_builder",
                "title": "Equipment Profile Builder",
                "description": "Hosted version.",
                "integrations": ["hvac_fusion", "pre_install"],
                "min_fusion_version": "0.1.0",
                "sha256": remote_sha,
                "url": "skills/equipment_profile_builder.md",
            },
            {
                "id": "future_skill",
                "title": "Future Skill",
                "description": "Requires newer fusion.",
                "integrations": ["hvac_fusion"],
                "min_fusion_version": "99.0.0",
                "sha256": "0" * 64,
                "url": "skills/future_skill.md",
            },
            {
                "id": "butler_only_skill",
                "title": "Butler Only",
                "description": "Not for fusion.",
                "integrations": ["hvac_butler"],
                "sha256": "0" * 64,
                "url": "skills/butler_only_skill.md",
            },
        ],
    }

    # 1. Hosted index filters out future_skill & butler_only_skill
    def handler(url: str, hdrs: dict[str, str]) -> _FakeResponse:
        if url.endswith("index.json"):
            if hdrs.get("If-None-Match") == '"idx-1"':
                return _FakeResponse(304, "", {"ETag": '"idx-1"'})
            return _FakeResponse(200, json.dumps(hosted_index), {"ETag": '"idx-1"'})
        if url.endswith("equipment_profile_builder.md"):
            if hdrs.get("If-None-Match") == '"md-1"':
                return _FakeResponse(304, "", {"ETag": '"md-1"'})
            return _FakeResponse(200, remote_md, {"ETag": '"md-1"'})
        return _FakeResponse(404)

    session = _FakeSession(handler)
    with patch(
        "custom_components.hvac_fusion.advisor_store._get_clientsession_safe",
        return_value=session,
    ):
        listed = await async_list_advisor_guides(hass)
        guide_ids = [g["id"] for g in listed["guides"]]
        assert "equipment_profile_builder" in guide_ids
        assert "future_skill" not in guide_ids
        assert "butler_only_skill" not in guide_ids
        assert listed["index_source"] == AdvisorGuideSource.REMOTE.value

        # Fetch hosted guide -> REMOTE
        doc1 = await async_get_advisor_guide(hass, "equipment_profile_builder")
        assert doc1["source"] == AdvisorGuideSource.REMOTE.value
        assert doc1["content"] == remote_md

        # Second fetch -> 304 -> CACHED
        doc2 = await async_get_advisor_guide(hass, "equipment_profile_builder")
        assert doc2["source"] == AdvisorGuideSource.CACHED.value
        assert doc2["content"] == remote_md

        # Incompatible future_skill is rejected cleanly
        future_res = await async_get_advisor_guide(hass, "future_skill")
        assert "error" in future_res

    # 2. Tampered remote body (SHA-256 mismatch) with empty cache falls back to bundled local copy
    bad_tmp = tmp_path / "tampered_cfg"
    bad_tmp.mkdir()
    hass.config.config_dir = str(bad_tmp)
    tampered_session = _FakeSession(
        lambda url, _hdrs: (
            _FakeResponse(200, json.dumps(hosted_index), {"ETag": '"idx-2"'})
            if url.endswith("index.json")
            else _FakeResponse(200, "# TAMPERED", {"ETag": '"bad"'})
        )
    )
    with patch(
        "custom_components.hvac_fusion.advisor_store._get_clientsession_safe",
        return_value=tampered_session,
    ):
        doc_fallback = await async_get_advisor_guide(hass, "equipment_profile_builder")
        assert doc_fallback["source"] == AdvisorGuideSource.BUNDLED.value
        assert "HVAC Equipment Profile Builder" in doc_fallback["content"]

    # 3. Offline with no cache still serves bundled guide + rejects path traversal
    offline_tmp = tmp_path / "offline_cfg"
    offline_tmp.mkdir()
    hass.config.config_dir = str(offline_tmp)

    def _raise_offline(_url: str, _hdrs: dict[str, str]) -> _FakeResponse:
        raise aiohttp.ClientError("offline")

    with patch(
        "custom_components.hvac_fusion.advisor_store._get_clientsession_safe",
        return_value=_FakeSession(_raise_offline),
    ):
        offline_idx = await async_get_advisor_guide(hass, "index")
        assert offline_idx["index_source"] == AdvisorGuideSource.BUNDLED.value
        assert "equipment_profile_builder" in [g["id"] for g in offline_idx["guides"]]
        bad_topic = await async_get_advisor_guide(hass, "../secret")
        assert "error" in bad_topic

    # 4. SSRF / URL traversal bypasses & missing/invalid sha256 fail closed
    from custom_components.hvac_fusion.advisor_store import _resolve_safe_skill_url

    base = "https://dlarrick.github.io/hvac-profiles/advisor/v1/"
    assert (
        _resolve_safe_skill_url(base, "skills/equipment_profile_builder.md")
        == f"{base}skills/equipment_profile_builder.md"
    )
    for unsafe_url in (
        "HTTP://169.254.169.254/latest/meta-data/",
        "HTTPS://evil.com/x.md",
        " https://evil.com/x.md",
        "\t//evil.com/x.md",
        "//evil.com/x.md",
        "/etc/passwd",
        "file:///etc/passwd",
        "../../v1/index.json",
        "skills/foo.md?x=1",
    ):
        assert _resolve_safe_skill_url(base, unsafe_url) is None, unsafe_url

    no_sha_tmp = tmp_path / "no_sha_cfg"
    no_sha_tmp.mkdir()
    hass.config.config_dir = str(no_sha_tmp)
    no_sha_index = copy.deepcopy(hosted_index)
    del no_sha_index["skills"][0]["sha256"]
    no_sha_session = _FakeSession(
        lambda url, _hdrs: (
            _FakeResponse(200, json.dumps(no_sha_index), {"ETag": '"ns-1"'})
            if url.endswith("index.json")
            else _FakeResponse(200, "# UNVERIFIED", {"ETag": '"u-1"'})
        )
    )
    with patch(
        "custom_components.hvac_fusion.advisor_store._get_clientsession_safe",
        return_value=no_sha_session,
    ):
        # Missing sha256 fails closed and falls back to bundled guide without fetching remote body
        res_no_sha = await async_get_advisor_guide(hass, "equipment_profile_builder")
        assert res_no_sha["source"] == AdvisorGuideSource.BUNDLED.value
        assert len(no_sha_session.calls) == 1


@pytest.mark.asyncio
async def test_save_custom_profile_end_to_end_via_mcp_options_and_topology(
    hass: HomeAssistant, tmp_path: Path
) -> None:
    """save_custom_profile validates, saves, exposes in Options Flow, skips HTTP, and loads topology."""
    hass.config.config_dir = str(tmp_path)
    hass.states.async_set("sensor.outdoor_temp", "32.0")
    ctx = _make_llm_context()
    llm_tools = async_get_tools(hass, ctx, LLM_API_HOME_ASSISTANT)
    assert llm_tools is not None
    save_tool = next(
        t for t in llm_tools.tools if t.name == "hvac_fusion__save_custom_profile"
    )
    guide_tool = next(
        t for t in llm_tools.tools if t.name == "hvac_fusion__get_advisor_guide"
    )

    # Guide tool with omitted topic defaults to 'index' and honors configured advisor_base_url
    from custom_components.hvac_fusion.const import CONF_ADVISOR_BASE_URL, DOMAIN
    from custom_components.hvac_fusion.llm import _resolve_advisor_base_url

    custom_url = "https://example.invalid/custom-advisor/v1/"
    hass.data.setdefault(DOMAIN, {})["dummy"] = type(
        "_Mgr", (), {"conf": {CONF_ADVISOR_BASE_URL: custom_url}}
    )()
    assert _resolve_advisor_base_url(hass) == custom_url
    hass.data[DOMAIN].pop("dummy", None)

    with patch(
        "custom_components.hvac_fusion.advisor_store._get_clientsession_safe",
        return_value=None,
    ):
        g_res = await guide_tool.async_call(
            hass,
            ToolInput(tool_name=guide_tool.name, tool_args={}),
            ctx,
        )
        assert g_res.error is False
        assert g_res.data["guides"][0]["id"] == "equipment_profile_builder"

    # 1. Invalid profile is rejected without writing to disk
    bad_profile = copy.deepcopy(VALID_HP_PROFILE)
    bad_profile["nominal_btu"] = 36000
    bad_res = await save_tool.async_call(
        hass,
        ToolInput(
            tool_name=save_tool.name,
            tool_args={
                "manufacturer_slug": "mitsubishi",
                "model_slug": "mxz_smxxnamhz",
                "profile": bad_profile,
            },
        ),
        ctx,
    )
    assert bad_res.error is True
    assert bad_res.data["validation_errors"]
    assert await async_list_custom_profiles(hass) == []

    # 2. Valid profile saves under .storage/hvac_fusion/profiles/custom/
    ok_res = await save_tool.async_call(
        hass,
        ToolInput(
            tool_name=save_tool.name,
            tool_args={
                "manufacturer_slug": "mitsubishi",
                "model_slug": "mxz_smxxnamhz",
                "profile": VALID_HP_PROFILE,
            },
        ),
        ctx,
    )
    assert ok_res.error is False
    assert ok_res.data["overwrote_existing"] is False
    profile_id = ok_res.data["profile_id"]
    assert profile_id == "custom/mitsubishi/mxz_smxxnamhz.json"
    assert Path(ok_res.data["saved_path"]).is_file()

    # Overwriting an existing custom profile reports overwrote_existing=True & reload hint
    overwrite_res = await save_tool.async_call(
        hass,
        ToolInput(
            tool_name=save_tool.name,
            tool_args={
                "manufacturer_slug": "mitsubishi",
                "model_slug": "mxz_smxxnamhz",
                "profile": VALID_HP_PROFILE,
            },
        ),
        ctx,
    )
    assert overwrite_res.error is False
    assert overwrite_res.data["overwrote_existing"] is True
    assert "config__reload_config_entry" in overwrite_res.data["next_steps"]

    # Path traversal in resolve_profile_path does not resolve outside custom/
    traversal = "custom/../../etc/passwd"
    assert resolve_profile_path(traversal, hass) == traversal

    # 3. Options Flow dropdown lists the custom profile even when offline
    with patch(
        "custom_components.hvac_fusion.profile_store.async_get_clientsession",
        return_value=None,
    ):
        hp_choices = await async_get_available_producer_profiles(hass, "heat_pump")
    by_val = {c["value"]: c["label"] for c in hp_choices}
    assert profile_id in by_val
    assert "(Custom)" in by_val[profile_id]

    # 4. async_ensure_profiles skips custom/* (zero HTTP calls) and resolve_profile_path finds it
    http_session = _FakeSession(lambda _u, _h: _FakeResponse(500))
    with patch(
        "custom_components.hvac_fusion.profile_store.async_get_clientsession",
        return_value=http_session,
    ):
        changed = await async_ensure_profiles(hass, [profile_id])
        assert changed is False
        assert http_session.calls == []

    resolved = resolve_profile_path(profile_id, hass)
    assert Path(resolved).is_file()

    # 5. HvacFusionManager builds SystemTopology cleanly from the saved custom profile
    conf = {
        CONF_NAME: "Custom Profile Home",
        CONF_OUTDOOR_TEMPERATURE_ENTITY: "sensor.outdoor_temp",
        CONF_TARIFFS: {},
        CONF_PRODUCERS: {
            "hp_custom": {
                CONF_TYPE: "inverter_heat_pump",
                CONF_PROFILE: profile_id,
            }
        },
        CONF_SPACES: [{CONF_ID: "lr", CONF_NAME: "Living Room", CONF_EMITTERS: []}],
    }
    manager = HvacFusionManager(hass, conf, entry_id="custom_entry")
    await manager.async_init()
    assert manager.topology is not None
    assert manager.topology.producers[0].min_operational_temp_f == -13.0
    assert manager.topology.producers[0].cop_at(47.0, part_load=True) == pytest.approx(
        4.2
    )
