"""Remote profile index, ETag caching, and local resolution for HVAC Fusion."""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .const import (
    CONF_PRODUCERS,
    CONF_PROFILE,
    DEFAULT_PROFILES_BASE_URL,
    DOMAIN,
    ProfileCatalogSource,
)
from .profile_validator import validate_producer_profile

_LOGGER = logging.getLogger(__name__)

_HTTP_TIMEOUT = aiohttp.ClientTimeout(total=10)
_DEFAULT_URL_TEMPLATE = "producers/{id}.json"
CUSTOM_PROFILE_PREFIX = "custom/"
_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*\Z")
_PROFILE_ID_RE = re.compile(r"^(?:custom/)?[a-z0-9][a-z0-9_-]*/[a-z0-9][a-z0-9_-]*\Z")
_PRODUCER_SCHEMA_REL_URL = "../schema/v1/producer.schema.json"


def normalize_profile_id(profile_str: str) -> str:
    """Normalize a profile identifier to '<make>/<model>' without .json suffix."""
    cleaned = profile_str.strip().strip("/")
    if cleaned.startswith("producers/"):
        cleaned = cleaned[len("producers/") :]
    if cleaned.endswith(".json"):
        cleaned = cleaned[:-5]
    return cleaned


def is_bundled_generic_profile(profile_str: str) -> bool:
    """Return True if the profile refers to a built-in generic/ fallback."""
    return normalize_profile_id(profile_str).startswith("generic/")


def is_custom_profile(profile_str: str) -> bool:
    """Return True if the profile refers to a locally saved custom/ profile."""
    return normalize_profile_id(profile_str).startswith(CUSTOM_PROFILE_PREFIX)


def get_profile_cache_dir(hass: HomeAssistant | None) -> Path | None:
    """Return the local .storage cache directory for downloaded profiles."""
    if hass is None:
        return None
    config = getattr(hass, "config", None)
    path_fn = getattr(config, "path", None)
    if not callable(path_fn):
        return None
    try:
        candidate = path_fn(".storage", DOMAIN, "profiles")
    except Exception:
        return None
    if isinstance(candidate, (str, os.PathLike)):
        return Path(candidate)
    return None


def safe_contained_path(root: Path, *rel_parts: str) -> Path | None:
    """Resolve `root / rel_parts` strictly inside `root`, rejecting symlinks or traversal."""
    try:
        resolved_root = root.resolve()
        candidate = root.joinpath(*rel_parts)
        curr = candidate
        while curr != root and curr != curr.parent:
            if curr.is_symlink():
                return None
            curr = curr.parent
        if not candidate.resolve().is_relative_to(resolved_root):
            return None
        return candidate
    except (OSError, ValueError):
        return None


def resolve_profile_path(profile_str: str, hass: HomeAssistant | None = None) -> str:
    """Find profile JSON in bundled hvac_crossover, local cache, or user path."""
    if os.path.isabs(profile_str) and os.path.exists(profile_str):
        return profile_str

    try:
        import hvac_crossover

        pkg_profiles_root = (
            Path(os.path.dirname(hvac_crossover.__file__)) / "profiles" / "producers"
        )
        rel_name = (
            profile_str if profile_str.endswith(".json") else f"{profile_str}.json"
        )
        candidate = safe_contained_path(pkg_profiles_root, rel_name)
        if candidate is not None and candidate.is_file():
            return str(candidate)
    except ImportError:
        pass

    cache_dir = get_profile_cache_dir(hass)
    if cache_dir is not None:
        profile_id = normalize_profile_id(profile_str)
        if profile_id.startswith(CUSTOM_PROFILE_PREFIX):
            rel_custom = profile_id[len(CUSTOM_PROFILE_PREFIX) :]
            custom_path = safe_contained_path(
                cache_dir / "custom", f"{rel_custom}.json"
            )
            if custom_path is not None and custom_path.is_file():
                return str(custom_path)
        else:
            cached_path = safe_contained_path(
                cache_dir / "producers", f"{profile_id}.json"
            )
            if cached_path is not None and cached_path.is_file():
                return str(cached_path)

    if ".." not in Path(profile_str).parts:
        if os.path.exists(profile_str):
            return profile_str
        if os.path.exists(profile_str + ".json"):
            return profile_str + ".json"

    return profile_str


def _load_json_file(path: Path) -> Any:
    """Synchronously read and parse a JSON file, returning None on missing/invalid."""
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as err:
        _LOGGER.debug("Failed reading cached JSON %s: %s", path, err)
        return None


def _write_json_file(path: Path, data: Any) -> None:
    """Synchronously write JSON data to disk, creating parent directories."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, separators=(",", ":")), encoding="utf-8")


def _write_text_file(path: Path, text: str) -> None:
    """Synchronously write text to disk, creating parent directories."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _get_clientsession_safe(
    hass: HomeAssistant | None,
) -> aiohttp.ClientSession | None:
    """Safely obtain HA's aiohttp ClientSession (returns None for mock hass)."""
    if hass is None:
        return None
    try:
        session = async_get_clientsession(hass)
    except Exception:
        return None
    if not hasattr(session, "get") or type(session).__name__ == "MagicMock":
        return None
    return session


async def _fetch_with_etag(
    session: aiohttp.ClientSession,
    url: str,
    etag: str | None,
) -> tuple[int, str | None, str | None]:
    """Fetch URL with optional If-None-Match. Returns (status, text, new_etag)."""
    headers: dict[str, str] = {}
    if etag:
        headers["If-None-Match"] = etag
    async with session.get(url, headers=headers, timeout=_HTTP_TIMEOUT) as resp:
        new_etag = resp.headers.get("ETag")
        if resp.status == 304:
            return 304, None, new_etag or etag
        if resp.status == 200:
            try:
                text = await resp.text(encoding="utf-8")
            except TypeError:
                text = await resp.text()
            return 200, text, new_etag
        return resp.status, None, None


def _map_producer_category(raw_type: str) -> str:
    """Map raw producer_type string to Config Flow filter category."""
    if "heat_pump" in raw_type:
        return "heat_pump"
    if raw_type in (
        "modulating_boiler",
        "atmospheric_boiler",
        "steam_boiler",
        "furnace",
    ):
        return raw_type
    return "boiler"


def parse_index_payload(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Parse table JSON index.json into profile metadata entries."""
    fields = payload.get("fields")
    rows = payload.get("rows")
    if not isinstance(fields, list) or not isinstance(rows, list):
        return []

    idx = {name: i for i, name in enumerate(fields)}
    if "id" not in idx:
        return []

    entries: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, list) or len(row) <= idx["id"]:
            continue
        profile_id = str(row[idx["id"]])
        make = str(row[idx["make"]]) if "make" in idx and idx["make"] < len(row) else ""
        series = (
            str(row[idx["series"]])
            if "series" in idx and idx["series"] < len(row)
            else ""
        )
        model = (
            str(row[idx["model"]]) if "model" in idx and idx["model"] < len(row) else ""
        )
        raw_type = (
            str(row[idx["type"]]) if "type" in idx and idx["type"] < len(row) else ""
        )
        fuel = str(row[idx["fuel"]]) if "fuel" in idx and idx["fuel"] < len(row) else ""

        parts = [p for p in (make, model or series) if p]
        label = " ".join(parts) if parts else profile_id
        if fuel and fuel != "electric":
            label += f" ({fuel.replace('_', ' ').title()})"

        entries.append(
            {
                "value": f"{profile_id}.json",
                "label": label,
                "category": _map_producer_category(raw_type),
                "make": make,
                "series": series,
                "model": model,
                "fuel": fuel,
            }
        )
    return entries


async def async_fetch_remote_index(
    hass: HomeAssistant,
    base_url: str = DEFAULT_PROFILES_BASE_URL,
) -> list[dict[str, Any]]:
    """Fetch remote index.json using ETag caching, falling back to cached copy."""
    cache_dir = get_profile_cache_dir(hass)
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
                if isinstance(parsed, dict) and "rows" in parsed:
                    cached_index = parsed
                    if index_path is not None:
                        await hass.async_add_executor_job(
                            _write_text_file, index_path, body
                        )
                    if etags_path is not None and new_etag:
                        etags["index.json"] = new_etag
                        await hass.async_add_executor_job(
                            _write_json_file, etags_path, etags
                        )
            elif status not in (200, 304):
                _LOGGER.warning(
                    "Unexpected HTTP %s fetching profile index %s", status, index_url
                )
        except Exception as err:  # noqa: BLE001 - network/DNS errors must fall back cleanly
            _LOGGER.warning(
                "Could not refresh remote profile index (%s); using cached index if available",
                err,
            )

    if isinstance(cached_index, dict):
        return parse_index_payload(cached_index)
    return []


def _scan_custom_profiles_sync(custom_dir: Path) -> list[dict[str, Any]]:
    """Synchronously scan locally saved custom/<make>/<model>.json profiles."""
    if not custom_dir.is_dir():
        return []
    entries: list[dict[str, Any]] = []
    for path in sorted(custom_dir.rglob("*.json")):
        try:
            rel = path.relative_to(custom_dir)
            if len(rel.parts) != 2:
                continue
            safe_path = safe_contained_path(custom_dir, *rel.parts)
            if safe_path is None:
                continue
            data = json.loads(safe_path.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                continue
        except (OSError, json.JSONDecodeError, ValueError):
            continue

        profile_rel = rel.with_suffix("").as_posix()
        profile_value = f"{CUSTOM_PROFILE_PREFIX}{profile_rel}.json"
        make = str(data.get("make") or "")
        series = str(data.get("series") or "")
        model = str(data.get("model") or "")
        raw_type = str(data.get("producer_type") or "")
        fuel = str(data.get("fuel_type") or "")

        parts = [p for p in (make, model or series) if p]
        label = " ".join(parts) if parts else profile_rel
        if fuel and fuel != "electric":
            label += f" ({fuel.replace('_', ' ').title()}, Custom)"
        else:
            label += " (Custom)"

        entries.append(
            {
                "value": profile_value,
                "label": label,
                "category": _map_producer_category(raw_type),
                "make": make,
                "series": series,
                "model": model,
                "fuel": fuel,
                "custom": True,
            }
        )
    return entries


async def async_list_custom_profiles(hass: HomeAssistant) -> list[dict[str, Any]]:
    """Return metadata entries for all locally saved custom producer profiles."""
    cache_dir = get_profile_cache_dir(hass)
    if cache_dir is None:
        return []
    return await hass.async_add_executor_job(
        _scan_custom_profiles_sync, cache_dir / "custom"
    )


def _save_custom_profile_sync(
    cache_dir: Path,
    manufacturer_slug: str,
    model_slug: str,
    formatted: str,
) -> tuple[Path, bool]:
    """Atomically verify containment and write a custom profile on the executor."""
    target_path = safe_contained_path(
        cache_dir / "custom", manufacturer_slug, f"{model_slug}.json"
    )
    if target_path is None:
        raise ValueError("Resolved custom profile path escapes storage directory.")
    overwrote = target_path.is_file()
    target_path.parent.mkdir(parents=True, exist_ok=True)
    target_path.write_text(formatted, encoding="utf-8")
    return target_path, overwrote


async def async_save_custom_profile(
    hass: HomeAssistant,
    manufacturer_slug: str,
    model_slug: str,
    profile_data: dict[str, Any],
) -> tuple[str, Path, bool]:
    """Validate and save a custom v1 producer profile under .storage/hvac_fusion/profiles/custom/."""
    errors = validate_producer_profile(profile_data, manufacturer_slug, model_slug)
    if errors:
        raise ValueError("; ".join(errors))

    cache_dir = get_profile_cache_dir(hass)
    if cache_dir is None:
        raise RuntimeError("Home Assistant storage path is unavailable.")

    formatted = json.dumps(profile_data, indent=2, ensure_ascii=False) + "\n"
    target_path, overwrote = await hass.async_add_executor_job(
        _save_custom_profile_sync,
        cache_dir,
        manufacturer_slug,
        model_slug,
        formatted,
    )
    profile_id = f"{CUSTOM_PROFILE_PREFIX}{manufacturer_slug}/{model_slug}.json"
    _LOGGER.info("Saved custom producer profile %s to %s", profile_id, target_path)
    return profile_id, target_path, overwrote


def _delete_custom_profile_sync(
    cache_dir: Path,
    manufacturer_slug: str,
    model_slug: str,
) -> bool:
    """Verify containment and delete a custom profile file on the executor."""
    custom_root = cache_dir / "custom"
    target_path = safe_contained_path(
        custom_root, manufacturer_slug, f"{model_slug}.json"
    )
    if target_path is None:
        raise ValueError("Resolved custom profile path escapes storage directory.")
    if not target_path.is_file():
        return False
    target_path.unlink()
    parent_dir = target_path.parent
    try:
        if (
            parent_dir != custom_root
            and parent_dir.is_dir()
            and not any(parent_dir.iterdir())
        ):
            parent_dir.rmdir()
    except OSError:
        pass
    return True


async def async_delete_custom_profile(
    hass: HomeAssistant,
    manager: Any | None,
    profile_id: str,
) -> dict[str, Any]:
    """Delete an unreferenced local custom producer profile."""
    norm = normalize_profile_id(str(profile_id or ""))
    if not norm.startswith(CUSTOM_PROFILE_PREFIX):
        return {
            "error": (
                f"Only local custom profiles ('{CUSTOM_PROFILE_PREFIX}<make>/<model>.json') "
                f"can be deleted; got {profile_id!r}."
            )
        }
    rel = norm[len(CUSTOM_PROFILE_PREFIX) :]
    parts = rel.split("/")
    if len(parts) != 2 or not all(_SLUG_RE.match(p) for p in parts):
        return {
            "error": (
                f"Invalid custom profile ID {profile_id!r}; expected "
                "'custom/<manufacturer_slug>/<model_slug>.json'."
            )
        }
    manufacturer_slug, model_slug = parts

    referencing_set: set[str] = set()
    producer_sources: list[Mapping[str, Any]] = []
    if manager is not None:
        m_prods = (getattr(manager, "conf", None) or {}).get(CONF_PRODUCERS)
        if isinstance(m_prods, Mapping):
            producer_sources.append(m_prods)
    config_entries = getattr(hass, "config_entries", None)
    if config_entries is not None and hasattr(config_entries, "async_entries"):
        for entry in config_entries.async_entries(DOMAIN):
            for mapping in (entry.data, entry.options):
                e_prods = (
                    mapping.get(CONF_PRODUCERS)
                    if isinstance(mapping, Mapping)
                    else None
                )
                if isinstance(e_prods, Mapping):
                    producer_sources.append(e_prods)
    for producers in producer_sources:
        for p_id, p_conf in producers.items():
            if (
                isinstance(p_conf, Mapping)
                and p_conf.get(CONF_PROFILE)
                and normalize_profile_id(str(p_conf[CONF_PROFILE])) == norm
            ):
                referencing_set.add(str(p_id))

    if referencing_set:
        referencing = sorted(referencing_set)
        return {
            "error": (
                f"Cannot delete custom profile '{norm}.json' while still "
                f"referenced by producer(s): {', '.join(referencing)}. "
                "Switch those producers to another profile via "
                "hvac_fusion__update_calibration first."
            ),
            "referencing_producers": referencing,
        }

    cache_dir = get_profile_cache_dir(hass)
    if cache_dir is None:
        return {"error": "Home Assistant storage path is unavailable."}

    try:
        existed = await hass.async_add_executor_job(
            _delete_custom_profile_sync,
            cache_dir,
            manufacturer_slug,
            model_slug,
        )
    except (OSError, ValueError) as err:
        return {"error": str(err)}

    if not existed:
        return {"error": f"Custom profile '{norm}.json' was not found."}

    canonical_id = f"{norm}.json"
    _LOGGER.info("Deleted custom producer profile %s", canonical_id)
    return {"deleted_profile_id": canonical_id, "deleted": True}


async def async_ensure_profiles(
    hass: HomeAssistant,
    profile_names: list[str],
    base_url: str = DEFAULT_PROFILES_BASE_URL,
    revalidate: bool = True,
) -> bool:
    """Ensure selected non-generic profiles are cached locally and up to date.

    Returns True if any cached profile file was created or updated on disk.
    """
    remote_ids = sorted(
        {
            normalize_profile_id(p)
            for p in profile_names
            if p
            and p != "none"
            and not os.path.isabs(p)
            and not is_bundled_generic_profile(p)
            and not is_custom_profile(p)
        }
    )
    if not remote_ids:
        return False

    cache_dir = get_profile_cache_dir(hass)
    if cache_dir is None:
        return False

    session = _get_clientsession_safe(hass)
    if session is None:
        return False

    etags_path = cache_dir / "etags.json"
    etags: dict[str, Any] = {}
    loaded_etags = await hass.async_add_executor_job(_load_json_file, etags_path)
    if isinstance(loaded_etags, dict):
        etags = loaded_etags

    # Determine URL template from cached index if available
    url_template = _DEFAULT_URL_TEMPLATE
    cached_index = await hass.async_add_executor_job(
        _load_json_file, cache_dir / "index.json"
    )
    if isinstance(cached_index, dict) and isinstance(
        cached_index.get("url_template"), str
    ):
        url_template = cached_index["url_template"]

    normalized_base = base_url if base_url.endswith("/") else f"{base_url}/"
    changed = False
    etags_dirty = False
    now_iso = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    for profile_id in remote_ids:
        local_path = cache_dir / "producers" / f"{profile_id}.json"
        file_exists = await hass.async_add_executor_job(local_path.exists)
        if file_exists and not revalidate:
            continue

        rel_url = url_template.format(id=profile_id)
        profile_url = urljoin(normalized_base, rel_url)
        cached_etag = etags.get(profile_id) if file_exists else None

        try:
            status, body, new_etag = await _fetch_with_etag(
                session, profile_url, cached_etag
            )
            if status == 200 and body is not None:
                # Validate JSON before persisting
                json.loads(body)
                await hass.async_add_executor_job(_write_text_file, local_path, body)
                if new_etag:
                    etags[profile_id] = new_etag
                    etags_dirty = True
                changed = True
                _LOGGER.info("Downloaded updated producer profile: %s", profile_id)
            elif status == 304:
                _LOGGER.debug("Producer profile %s unchanged (304)", profile_id)
                if new_etag and etags.get(profile_id) != new_etag:
                    etags[profile_id] = new_etag
                    etags_dirty = True
            else:
                _LOGGER.warning(
                    "HTTP %s fetching producer profile %s from %s",
                    status,
                    profile_id,
                    profile_url,
                )
        except Exception as err:  # noqa: BLE001 - network/DNS errors must fall back cleanly
            if file_exists:
                _LOGGER.warning(
                    "Failed to revalidate profile %s (%s); keeping cached version",
                    profile_id,
                    err,
                )
            else:
                _LOGGER.error(
                    "Failed to download profile %s (%s) and no local cache exists",
                    profile_id,
                    err,
                )

    if etags_dirty:
        etags["_last_checked_at"] = now_iso
        await hass.async_add_executor_job(_write_json_file, etags_path, etags)

    return changed


def _scan_bundled_generic_profiles_sync() -> list[dict[str, Any]]:
    """Synchronously scan built-in generic/*.json profiles bundled in hvac_crossover."""
    try:
        import hvac_crossover

        generic_dir = (
            Path(os.path.dirname(hvac_crossover.__file__))
            / "profiles"
            / "producers"
            / "generic"
        )
    except ImportError:
        return []
    if not generic_dir.is_dir():
        return []

    entries: list[dict[str, Any]] = []
    for path in sorted(generic_dir.glob("*.json")):
        safe_path = safe_contained_path(generic_dir, path.name)
        if safe_path is None:
            continue
        data = _load_json_file(safe_path)
        if not isinstance(data, dict):
            continue
        make = str(data.get("make") or "Generic")
        series = str(data.get("series") or "")
        model = str(data.get("model") or "")
        raw_type = str(data.get("producer_type") or "")
        fuel = str(data.get("fuel_type") or "")
        parts = [p for p in (make, model or series) if p]
        label = " ".join(parts) if parts else path.stem
        entries.append(
            {
                "value": f"generic/{path.name}",
                "label": label,
                "category": _map_producer_category(raw_type),
                "make": make,
                "series": series,
                "model": model,
                "fuel": fuel,
            }
        )
    return entries


async def async_get_profile_catalog(
    hass: HomeAssistant,
    *,
    base_url: str = DEFAULT_PROFILES_BASE_URL,
    category: str | None = None,
    query: str | None = None,
) -> dict[str, Any]:
    """Return remote, local custom, and bundled generic producer profile metadata."""
    remote_entries = await async_fetch_remote_index(hass, base_url=base_url)
    custom_entries = await async_list_custom_profiles(hass)
    bundled_entries = await hass.async_add_executor_job(
        _scan_bundled_generic_profiles_sync
    )

    combined: list[dict[str, Any]] = []
    for source, items in (
        (ProfileCatalogSource.REMOTE, remote_entries),
        (ProfileCatalogSource.CUSTOM, custom_entries),
        (ProfileCatalogSource.BUNDLED, bundled_entries),
    ):
        for item in items:
            if not isinstance(item, dict) or not item.get("value"):
                continue
            combined.append(
                {
                    "profile_id": str(item["value"]),
                    "label": str(item.get("label") or ""),
                    "category": str(item.get("category") or ""),
                    "make": str(item.get("make") or ""),
                    "series": str(item.get("series") or ""),
                    "model": str(item.get("model") or ""),
                    "fuel": str(item.get("fuel") or ""),
                    "source": source.value,
                }
            )

    filtered = combined
    if category is not None and str(category).strip():
        want_cat = str(category).strip().lower()
        filtered = [p for p in filtered if p["category"].lower() == want_cat]
    if query is not None and str(query).strip():
        needle = str(query).strip().lower()
        filtered = [
            p
            for p in filtered
            if any(
                needle in p[field].lower()
                for field in ("profile_id", "make", "series", "model", "label")
            )
        ]

    return {
        "total_count": len(combined),
        "returned_count": len(filtered),
        "profiles": filtered,
    }


async def _async_get_producer_schema_document(
    hass: HomeAssistant, base_url: str
) -> dict[str, Any]:
    """Fetch (with ETag cache) the v1 producer JSON Schema from hvac-profiles."""
    normalized_base = base_url if base_url.endswith("/") else f"{base_url}/"
    schema_url = urljoin(normalized_base, _PRODUCER_SCHEMA_REL_URL)
    cache_dir = get_profile_cache_dir(hass)
    schema_path = cache_dir / "producer.schema.json" if cache_dir else None
    etags_path = cache_dir / "etags.json" if cache_dir else None

    etags: dict[str, Any] = {}
    if etags_path is not None:
        loaded = await hass.async_add_executor_job(_load_json_file, etags_path)
        if isinstance(loaded, dict):
            etags = loaded

    cached_schema = (
        await hass.async_add_executor_job(_load_json_file, schema_path)
        if schema_path is not None
        else None
    )
    source = ProfileCatalogSource.CACHED

    session = _get_clientsession_safe(hass)
    if session is not None:
        cached_etag = (
            etags.get("_producer_schema") if cached_schema is not None else None
        )
        try:
            status, body, new_etag = await _fetch_with_etag(
                session, schema_url, cached_etag
            )
            if status == 200 and body is not None:
                parsed = json.loads(body)
                if isinstance(parsed, dict):
                    cached_schema = parsed
                    source = ProfileCatalogSource.REMOTE
                    if schema_path is not None:
                        await hass.async_add_executor_job(
                            _write_text_file, schema_path, body
                        )
                    if etags_path is not None and new_etag:
                        etags["_producer_schema"] = new_etag
                        await hass.async_add_executor_job(
                            _write_json_file, etags_path, etags
                        )
            elif status == 304 and cached_schema is not None:
                source = ProfileCatalogSource.CACHED
            elif status not in (200, 304):
                _LOGGER.warning(
                    "Unexpected HTTP %s fetching producer schema %s", status, schema_url
                )
        except Exception as err:  # noqa: BLE001 - network errors fall back to cache
            _LOGGER.warning(
                "Could not refresh producer schema (%s); using cache if available", err
            )

    if isinstance(cached_schema, dict):
        return {
            "profile_id": "schema",
            "source": source.value,
            "schema_url": schema_url,
            "schema": cached_schema,
        }
    return {
        "error": (
            f"Could not fetch v1 producer JSON Schema from {schema_url} and no "
            "cached copy is available. Note: hvac_fusion__save_custom_profile "
            "still enforces the full v1 schema and physics rules locally."
        )
    }


async def async_get_profile_document(
    hass: HomeAssistant,
    profile_id: str,
    *,
    base_url: str = DEFAULT_PROFILES_BASE_URL,
) -> dict[str, Any]:
    """Read a remote, custom, or bundled producer profile JSON (or 'schema' for v1 JSON Schema)."""
    raw = str(profile_id or "").strip()
    if raw.lower() in ("schema", "v1/schema", "producer.schema.json"):
        return await _async_get_producer_schema_document(hass, base_url=base_url)

    norm = normalize_profile_id(raw)
    if not _PROFILE_ID_RE.match(norm):
        return {
            "error": (
                f"Invalid profile_id {profile_id!r}; expected '<make>/<model>[.json]', "
                "'custom/<make>/<model>[.json]', 'generic/<model>[.json]', or 'schema'."
            )
        }
    canonical = f"{norm}.json"

    if is_custom_profile(norm):
        cache_dir = get_profile_cache_dir(hass)
        rel_custom = norm[len(CUSTOM_PROFILE_PREFIX) :]
        target = (
            safe_contained_path(cache_dir / "custom", f"{rel_custom}.json")
            if cache_dir is not None
            else None
        )
        data = (
            await hass.async_add_executor_job(_load_json_file, target)
            if target is not None
            else None
        )
        if not isinstance(data, dict):
            return {"error": f"Custom profile '{canonical}' was not found."}
        return {
            "profile_id": canonical,
            "source": ProfileCatalogSource.CUSTOM.value,
            "profile": data,
        }

    if is_bundled_generic_profile(norm):
        resolved = resolve_profile_path(canonical, hass)
        path = Path(resolved)
        data = (
            await hass.async_add_executor_job(_load_json_file, path)
            if path.is_file()
            else None
        )
        if not isinstance(data, dict):
            return {"error": f"Bundled generic profile '{canonical}' was not found."}
        return {
            "profile_id": canonical,
            "source": ProfileCatalogSource.BUNDLED.value,
            "profile": data,
        }

    # Remote profile: ensure downloaded/fresh via ETag cache, then read from contained cache path
    await async_ensure_profiles(hass, [canonical], base_url=base_url, revalidate=True)
    cache_dir = get_profile_cache_dir(hass)
    target = (
        safe_contained_path(cache_dir / "producers", f"{norm}.json")
        if cache_dir is not None
        else None
    )
    data = (
        await hass.async_add_executor_job(_load_json_file, target)
        if target is not None
        else None
    )
    source = ProfileCatalogSource.REMOTE
    if not isinstance(data, dict):
        # Fall back to bundled hvac_crossover path if present
        resolved = resolve_profile_path(canonical, hass)
        path = Path(resolved)
        data = (
            await hass.async_add_executor_job(_load_json_file, path)
            if path.is_file()
            else None
        )
        source = ProfileCatalogSource.BUNDLED
    if not isinstance(data, dict):
        return {
            "error": (
                f"Producer profile '{canonical}' was not found in remote catalog "
                "or local cache."
            )
        }
    return {
        "profile_id": canonical,
        "source": source.value,
        "profile": data,
    }
