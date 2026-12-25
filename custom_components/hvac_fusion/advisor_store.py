"""Hosted + bundled Advisor guide catalog with ETag caching and SHA-256 verification."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from homeassistant.core import HomeAssistant

from .const import DEFAULT_ADVISOR_BASE_URL, DOMAIN, AdvisorGuideSource
from .profile_store import (
    _fetch_with_etag,
    _get_clientsession_safe,
    _load_json_file,
    _write_json_file,
    _write_text_file,
    safe_contained_path,
)
from .profile_validator import SLUG_RE

_LOGGER = logging.getLogger(__name__)

_SEMVER_RE = re.compile(r"^(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\Z")
_SHA256_RE = re.compile(r"^[0-9a-f]{64}\Z")
_PACKAGE_DIR = Path(__file__).resolve().parent
_BUNDLED_GUIDES_DIR = _PACKAGE_DIR / "advisor_guides"
_MANIFEST_PATH = _PACKAGE_DIR / "manifest.json"
_INTEGRATION_VERSION_CACHE: tuple[int, int, int] | None = None

_BUNDLED_GUIDES: dict[str, dict[str, str]] = {
    "equipment_profile_builder": {
        "id": "equipment_profile_builder",
        "title": "Equipment Profile Builder",
        "description": (
            "Research authoritative NEEP/AHRI/submittal data to build a schema-valid "
            "v1 HVAC producer profile, install it locally in HVAC Fusion, manage "
            "custom-to-upstream migration, and format a PR for hvac-profiles."
        ),
        "file": "equipment_profile_builder.md",
    },
    "fusion_commissioning_and_sensors": {
        "id": "fusion_commissioning_and_sensors",
        "title": "HVAC Fusion Commissioning & Sensor Curation",
        "description": (
            "Audit outdoor temperature failover, HA Area assignments, space "
            "temperature/occupancy sensors (including remote/external mini-split "
            "sensors), and modulating boiler/hydronic radiation parameters."
        ),
        "file": "fusion_commissioning_and_sensors.md",
    },
    "fusion_physics_calibration": {
        "id": "fusion_physics_calibration",
        "title": "HVAC Fusion Metered Physics Calibration",
        "description": (
            "Calibrate per-space envelope_score, load_factor, and thermal_mass "
            "against Home Assistant utility meters, Recorder state history, and "
            "modeled recovery rates."
        ),
        "file": "fusion_physics_calibration.md",
    },
    "schedule_efficiency_audit": {
        "id": "schedule_efficiency_audit",
        "title": "7-Day Schedule & Efficiency Audit",
        "description": (
            "Audit and optimize 7-day native Home Assistant heating/cooling "
            "schedules across HVAC Fusion and/or HVAC Butler, keeping tractable "
            "plant-physics and metered-cost findings cleanly separated from "
            "refutable observed-behavior hypotheses and Almanac constraints."
        ),
        "file": "schedule_efficiency_audit.md",
    },
}


def _parse_semver(version_str: Any) -> tuple[int, int, int] | None:
    """Parse strict X.Y.Z semver string into a comparable 3-tuple."""
    if not isinstance(version_str, str) or not _SEMVER_RE.fullmatch(version_str):
        return None
    parts = version_str.split(".")
    return int(parts[0]), int(parts[1]), int(parts[2])


def _normalize_sha256(raw_sha: Any) -> str | None:
    """Validate and normalize a 64-character hex SHA-256 digest, or return None."""
    if not isinstance(raw_sha, str):
        return None
    normalized = raw_sha.strip().lower()
    return normalized if _SHA256_RE.fullmatch(normalized) else None


def _resolve_safe_skill_url(base_url: str, rel_url: Any) -> str | None:
    """Resolve a relative skill URL strictly within base_url (anti-SSRF/traversal)."""
    if not isinstance(rel_url, str) or not rel_url or rel_url != rel_url.strip():
        return None
    if any(ch in rel_url for ch in ("\r", "\n", "\t", "\\")) or rel_url.startswith("/"):
        return None

    parsed_rel = urlsplit(rel_url)
    if (
        parsed_rel.scheme
        or parsed_rel.netloc
        or parsed_rel.query
        or parsed_rel.fragment
    ):
        return None
    if ".." in parsed_rel.path.split("/"):
        return None

    normalized_base = base_url if base_url.endswith("/") else f"{base_url}/"
    parsed_base = urlsplit(normalized_base)
    if parsed_base.scheme not in ("http", "https") or not parsed_base.netloc:
        return None

    resolved = urljoin(normalized_base, rel_url)
    parsed_resolved = urlsplit(resolved)
    if (
        parsed_resolved.scheme != parsed_base.scheme
        or parsed_resolved.netloc != parsed_base.netloc
        or not parsed_resolved.path.startswith(parsed_base.path)
    ):
        return None
    return resolved


def _read_installed_fusion_version_sync() -> tuple[int, int, int] | None:
    """Synchronously read the installed hvac_fusion version from manifest.json."""
    try:
        manifest = json.loads(_MANIFEST_PATH.read_text(encoding="utf-8"))
        return _parse_semver(manifest.get("version"))
    except (OSError, json.JSONDecodeError):
        return None


async def _async_get_installed_fusion_version(
    hass: HomeAssistant,
) -> tuple[int, int, int] | None:
    """Resolve and cache the installed hvac_fusion version without blocking the loop."""
    global _INTEGRATION_VERSION_CACHE
    if _INTEGRATION_VERSION_CACHE is not None:
        return _INTEGRATION_VERSION_CACHE
    parsed = await hass.async_add_executor_job(_read_installed_fusion_version_sync)
    if parsed is not None:
        _INTEGRATION_VERSION_CACHE = parsed
    return parsed


def get_advisor_cache_dir(hass: HomeAssistant | None) -> Path | None:
    """Return the local .storage cache directory for hosted Advisor guides."""
    if hass is None:
        return None
    config = getattr(hass, "config", None)
    path_fn = getattr(config, "path", None)
    if not callable(path_fn):
        return None
    try:
        candidate = path_fn(".storage", DOMAIN, "advisor")
    except Exception:  # noqa: BLE001 - safe under lightweight mocked hass
        return None
    if isinstance(candidate, (str, os.PathLike)):
        return Path(candidate)
    return None


def _read_contained_text(root: Path, *rel_parts: str) -> str | None:
    """Synchronously read UTF-8 text strictly within `root`, returning None on failure."""
    path = safe_contained_path(root, *rel_parts)
    if path is None or not path.is_file():
        return None
    try:
        return path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        _LOGGER.debug("Failed reading advisor guide %s: %s", path, err)
        return None


def _is_skill_compatible(
    skill: dict[str, Any], installed_version: tuple[int, int, int] | None
) -> bool:
    """Return True if a hosted Advisor skill targets hvac_fusion, matches version, and has valid SHA-256."""
    integrations = skill.get("integrations")
    if not isinstance(integrations, list) or DOMAIN not in integrations:
        return False
    if _normalize_sha256(skill.get("sha256")) is None:
        return False
    min_ver_raw = skill.get("min_fusion_version")
    if min_ver_raw is None:
        return True
    min_ver = _parse_semver(min_ver_raw)
    if min_ver is None:
        return False
    if installed_version is None:
        return True
    return installed_version >= min_ver


async def _async_fetch_advisor_index(
    hass: HomeAssistant,
    base_url: str = DEFAULT_ADVISOR_BASE_URL,
) -> tuple[dict[str, Any] | None, AdvisorGuideSource]:
    """Fetch hosted advisor/v1/index.json with ETag caching, falling back to cache."""
    cache_dir = get_advisor_cache_dir(hass)
    index_path = cache_dir / "index.json" if cache_dir else None
    etags_path = cache_dir / "etags.json" if cache_dir else None

    etags: dict[str, Any] = {}
    if etags_path is not None:
        loaded_etags = await hass.async_add_executor_job(_load_json_file, etags_path)
        if isinstance(loaded_etags, dict):
            etags = loaded_etags

    cached_index = (
        await hass.async_add_executor_job(_load_json_file, index_path)
        if index_path is not None
        else None
    )
    source = AdvisorGuideSource.CACHED

    session = _get_clientsession_safe(hass)
    if session is not None:
        normalized_base = base_url if base_url.endswith("/") else f"{base_url}/"
        index_url = urljoin(normalized_base, "index.json")
        cached_etag = etags.get("index.json") if cached_index is not None else None
        try:
            status, body, new_etag = await _fetch_with_etag(
                session, index_url, cached_etag
            )
            if status == 200 and body is not None:
                parsed = json.loads(body)
                if isinstance(parsed, dict) and isinstance(parsed.get("skills"), list):
                    cached_index = parsed
                    source = AdvisorGuideSource.REMOTE
                    if index_path is not None:
                        await hass.async_add_executor_job(
                            _write_text_file, index_path, body
                        )
                    if etags_path is not None and new_etag:
                        etags["index.json"] = new_etag
                        await hass.async_add_executor_job(
                            _write_json_file, etags_path, etags
                        )
            elif status == 304:
                source = AdvisorGuideSource.CACHED
                if etags_path is not None and new_etag and new_etag != cached_etag:
                    etags["index.json"] = new_etag
                    await hass.async_add_executor_job(
                        _write_json_file, etags_path, etags
                    )
            else:
                _LOGGER.warning(
                    "Unexpected HTTP %s fetching advisor index %s", status, index_url
                )
        except Exception as err:  # noqa: BLE001 - network errors fall back cleanly
            _LOGGER.debug(
                "Could not refresh hosted advisor index (%s); using cached/bundled fallback",
                err,
            )

    if isinstance(cached_index, dict) and isinstance(cached_index.get("skills"), list):
        return cached_index, source
    return None, AdvisorGuideSource.BUNDLED


async def async_list_advisor_guides(
    hass: HomeAssistant,
    base_url: str = DEFAULT_ADVISOR_BASE_URL,
) -> dict[str, Any]:
    """List compatible Advisor guides from hosted/cached index merged with bundled fallback."""
    installed_version = await _async_get_installed_fusion_version(hass)
    index_data, idx_source = await _async_fetch_advisor_index(hass, base_url=base_url)

    guides_by_id: dict[str, dict[str, Any]] = {}
    if index_data is not None:
        for raw_skill in index_data.get("skills", []):
            if not isinstance(raw_skill, dict):
                continue
            skill_id = raw_skill.get("id")
            if not isinstance(skill_id, str) or not SLUG_RE.fullmatch(skill_id):
                continue
            if not _is_skill_compatible(raw_skill, installed_version):
                continue
            guides_by_id[skill_id] = {
                "id": skill_id,
                "title": str(raw_skill.get("title") or skill_id),
                "description": str(raw_skill.get("description") or ""),
                "source": idx_source.value,
            }

    for skill_id, meta in _BUNDLED_GUIDES.items():
        if skill_id not in guides_by_id:
            guides_by_id[skill_id] = {
                "id": skill_id,
                "title": meta["title"],
                "description": meta["description"],
                "source": AdvisorGuideSource.BUNDLED.value,
            }

    return {
        "index_source": idx_source.value,
        "guides": [guides_by_id[k] for k in sorted(guides_by_id)],
    }


async def _async_load_bundled_guide(
    hass: HomeAssistant, topic: str
) -> dict[str, Any] | None:
    """Load a bundled local Advisor guide Markdown file if available."""
    meta = _BUNDLED_GUIDES.get(topic)
    if meta is None:
        return None
    content = await hass.async_add_executor_job(
        _read_contained_text, _BUNDLED_GUIDES_DIR, meta["file"]
    )
    if content is None:
        return None
    return {
        "id": topic,
        "title": meta["title"],
        "source": AdvisorGuideSource.BUNDLED.value,
        "content": content,
    }


async def async_get_advisor_guide(
    hass: HomeAssistant,
    topic: str = "index",
    base_url: str = DEFAULT_ADVISOR_BASE_URL,
) -> dict[str, Any]:
    """Return the guide index or a specific Advisor guide (hosted ETag-cached -> bundled)."""
    cleaned_topic = topic.strip().lower()
    if not cleaned_topic or cleaned_topic == "index":
        return await async_list_advisor_guides(hass, base_url=base_url)

    if not SLUG_RE.fullmatch(cleaned_topic):
        return {
            "error": (
                f"Invalid advisor guide topic {topic!r}. "
                "Call with topic='index' to list available guides."
            )
        }

    installed_version = await _async_get_installed_fusion_version(hass)
    index_data, _ = await _async_fetch_advisor_index(hass, base_url=base_url)
    hosted_skill: dict[str, Any] | None = None
    if index_data is not None:
        for raw_skill in index_data.get("skills", []):
            if (
                isinstance(raw_skill, dict)
                and raw_skill.get("id") == cleaned_topic
                and _is_skill_compatible(raw_skill, installed_version)
            ):
                hosted_skill = raw_skill
                break

    if hosted_skill is not None:
        expected_sha = _normalize_sha256(hosted_skill.get("sha256"))
        if expected_sha is not None:
            cache_dir = get_advisor_cache_dir(hass)
            skill_path = (
                cache_dir / "skills" / f"{cleaned_topic}.md" if cache_dir else None
            )
            etags_path = cache_dir / "etags.json" if cache_dir else None

            etags: dict[str, Any] = {}
            if etags_path is not None:
                loaded_etags = await hass.async_add_executor_job(
                    _load_json_file, etags_path
                )
                if isinstance(loaded_etags, dict):
                    etags = loaded_etags

            cached_text = (
                await hass.async_add_executor_job(
                    _read_contained_text, cache_dir / "skills", f"{cleaned_topic}.md"
                )
                if cache_dir is not None
                else None
            )
            if (
                cached_text is not None
                and hashlib.sha256(cached_text.encode("utf-8")).hexdigest()
                != expected_sha
            ):
                cached_text = None

            url_template = (
                index_data.get("url_template")
                if isinstance(index_data, dict)
                and isinstance(index_data.get("url_template"), str)
                else "skills/{id}.md"
            )
            raw_rel_url = hosted_skill.get("url")
            if raw_rel_url is None:
                raw_rel_url = url_template.format(id=cleaned_topic)

            skill_url = _resolve_safe_skill_url(base_url, raw_rel_url)
            session = _get_clientsession_safe(hass)
            if session is not None and skill_url is not None:
                etag_key = f"skill:{cleaned_topic}"
                cached_etag = etags.get(etag_key) if cached_text is not None else None
                try:
                    status, body, new_etag = await _fetch_with_etag(
                        session, skill_url, cached_etag
                    )
                    if status == 200 and body is not None:
                        actual_sha = hashlib.sha256(body.encode("utf-8")).hexdigest()
                        if actual_sha != expected_sha:
                            _LOGGER.warning(
                                "SHA-256 mismatch for hosted advisor guide %s; "
                                "falling back to cached/bundled copy",
                                cleaned_topic,
                            )
                        else:
                            if skill_path is not None:
                                await hass.async_add_executor_job(
                                    _write_text_file, skill_path, body
                                )
                            if etags_path is not None and new_etag:
                                etags[etag_key] = new_etag
                                await hass.async_add_executor_job(
                                    _write_json_file, etags_path, etags
                                )
                            return {
                                "id": cleaned_topic,
                                "title": str(
                                    hosted_skill.get("title") or cleaned_topic
                                ),
                                "source": AdvisorGuideSource.REMOTE.value,
                                "content": body,
                            }
                    elif status == 304 and cached_text is not None:
                        if (
                            etags_path is not None
                            and new_etag
                            and new_etag != cached_etag
                        ):
                            etags[etag_key] = new_etag
                            await hass.async_add_executor_job(
                                _write_json_file, etags_path, etags
                            )
                        return {
                            "id": cleaned_topic,
                            "title": str(hosted_skill.get("title") or cleaned_topic),
                            "source": AdvisorGuideSource.CACHED.value,
                            "content": cached_text,
                        }
                except Exception as err:  # noqa: BLE001 - network errors fall back cleanly
                    _LOGGER.debug(
                        "Could not fetch hosted advisor guide %s (%s); using fallback",
                        cleaned_topic,
                        err,
                    )
            elif skill_url is None:
                _LOGGER.warning(
                    "Rejected unsafe hosted advisor guide URL %r for %s",
                    raw_rel_url,
                    cleaned_topic,
                )

            if cached_text is not None:
                return {
                    "id": cleaned_topic,
                    "title": str(hosted_skill.get("title") or cleaned_topic),
                    "source": AdvisorGuideSource.CACHED.value,
                    "content": cached_text,
                }

    bundled = await _async_load_bundled_guide(hass, cleaned_topic)
    if bundled is not None:
        return bundled

    return {
        "error": (
            f"Unknown advisor guide {cleaned_topic!r}. "
            "Call with topic='index' to list available guides."
        )
    }
