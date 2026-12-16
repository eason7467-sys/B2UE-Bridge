"""Shared manifest helpers for B2UE Bridge.

This module intentionally avoids importing ``bpy`` so it can be tested with a
regular Python interpreter outside Blender.
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List


SCHEMA_VERSION = "0.5.0"
DEFAULT_UNREAL_DESTINATION = "/Game/B2UE"


def sanitize_asset_name(name: str, fallback: str = "Asset") -> str:
    """Return an Unreal-friendly ASCII asset name."""

    cleaned = re.sub(r"[^A-Za-z0-9_]+", "_", (name or "").strip())
    cleaned = re.sub(r"_+", "_", cleaned).strip("_")
    if not cleaned:
        cleaned = fallback
    if not cleaned:
        return ""
    if cleaned[0].isdigit():
        cleaned = f"A_{cleaned}"
    return cleaned


def normalize_unreal_destination(destination: str | None) -> str:
    """Normalize a Content Browser destination path."""

    value = (destination or DEFAULT_UNREAL_DESTINATION).replace("\\", "/").strip()
    if not value:
        return DEFAULT_UNREAL_DESTINATION
    if not value.startswith("/"):
        value = f"/Game/{value.strip('/')}"
    if not value.startswith("/Game"):
        value = f"/Game/{value.strip('/')}"
    return value.rstrip("/") or DEFAULT_UNREAL_DESTINATION


def relative_path(path: str | os.PathLike[str], export_root: str | os.PathLike[str]) -> str:
    """Return a manifest-safe relative path with forward slashes."""

    path_obj = Path(path).resolve()
    root_obj = Path(export_root).resolve()
    try:
        rel = path_obj.relative_to(root_obj)
    except ValueError:
        rel = path_obj
    return rel.as_posix()


def new_asset_record(name: str, asset_type: str) -> Dict[str, Any]:
    """Create a stable empty asset record."""

    return {
        "name": sanitize_asset_name(name),
        "type": asset_type,
        "fbx": "",
        "materials": [],
        "textures": [],
        "baked_textures": [],
        "lods": [],
        "collisions": [],
        "animations": [],
        "warnings": [],
        "source_objects": [],
    }


def build_manifest(
    source_blend: str,
    export_root: str,
    unreal_destination: str | None,
    assets: Iterable[Dict[str, Any]],
    blueprints: Iterable[Dict[str, Any]] | None = None,
) -> Dict[str, Any]:
    """Build the top-level B2UE manifest dictionary."""

    blueprint_list = list(blueprints or [])
    dependency_graph = [
        {
            "asset_name": blueprint.get("asset_name", ""),
            "source_collection": blueprint.get("source_collection", ""),
            "dependencies": list(blueprint.get("dependencies") or []),
            "dependency_depth": int(blueprint.get("dependency_depth", 0)),
        }
        for blueprint in blueprint_list
    ]
    return {
        "schema_version": SCHEMA_VERSION,
        "source_blend": source_blend,
        "export_root": str(Path(export_root).resolve()),
        "unreal_destination": normalize_unreal_destination(unreal_destination),
        "assets": list(assets),
        "blueprints": blueprint_list,
        "blueprint_dependency_graph": dependency_graph,
    }


def write_manifest(
    path: str | os.PathLike[str],
    source_blend: str,
    export_root: str,
    unreal_destination: str | None,
    assets: Iterable[Dict[str, Any]],
    blueprints: Iterable[Dict[str, Any]] | None = None,
) -> Dict[str, Any]:
    """Write a manifest file and return the data that was written."""

    manifest = build_manifest(source_blend, export_root, unreal_destination, assets, blueprints)
    path_obj = Path(path)
    path_obj.parent.mkdir(parents=True, exist_ok=True)
    path_obj.write_text(json.dumps(manifest, indent=2, ensure_ascii=False), encoding="utf-8")
    return manifest


def collect_unique_strings(values: Iterable[str]) -> List[str]:
    """Return non-empty strings while preserving order."""

    seen = set()
    result: List[str] = []
    for value in values:
        if not value or value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result


def validate_manifest(manifest: Dict[str, Any]) -> List[str]:
    """Validate a B2UE manifest dictionary and return a list of error messages.

    An empty list indicates the manifest satisfies schema, asset, and blueprint
    dependency graph integrity requirements.
    """

    errors: List[str] = []
    if not isinstance(manifest, dict):
        return ["Manifest root must be a JSON object."]

    for key in ("schema_version", "unreal_destination", "assets"):
        if key not in manifest:
            errors.append(f"Missing required top-level field: {key}")

    assets = manifest.get("assets")
    if assets is not None and not isinstance(assets, list):
        errors.append("Field 'assets' must be a list.")
    elif isinstance(assets, list):
        seen_assets = set()
        for idx, asset in enumerate(assets):
            if not isinstance(asset, dict):
                errors.append(f"Asset entry #{idx} must be an object.")
                continue
            name = str(asset.get("name") or "").strip()
            if not name:
                errors.append(f"Asset entry #{idx} is missing 'name'.")
            elif name.lower() in seen_assets:
                errors.append(f"Duplicate asset name detected: {name}")
            else:
                seen_assets.add(name.lower())

    blueprints = manifest.get("blueprints") or []
    if not isinstance(blueprints, list):
        errors.append("Field 'blueprints' must be a list.")
        return errors

    bp_by_key: Dict[str, Dict[str, Any]] = {}
    for idx, bp in enumerate(blueprints):
        if not isinstance(bp, dict):
            errors.append(f"Blueprint entry #{idx} must be an object.")
            continue
        bp_name = str(bp.get("asset_name") or "").strip()
        if not bp_name:
            errors.append(f"Blueprint entry #{idx} is missing 'asset_name'.")
            continue
        key = bp_name.lower()
        if key in bp_by_key:
            errors.append(f"Duplicate blueprint asset_name: {bp_name}")
        else:
            bp_by_key[key] = bp

    # Validate dependency existence and acyclicity.
    visiting: List[str] = []
    visited = set()

    def _dfs(key: str) -> None:
        if key in visiting:
            cycle = " -> ".join(visiting[visiting.index(key):] + [key])
            errors.append(f"Circular blueprint dependency detected: {cycle}")
            return
        if key in visited:
            return
        visiting.append(key)
        bp = bp_by_key[key]
        for dep in bp.get("dependencies") or []:
            dep_key = str(dep).lower()
            if dep_key not in bp_by_key:
                errors.append(
                    f"Blueprint '{bp.get('asset_name')}' references missing dependency '{dep}'."
                )
            else:
                _dfs(dep_key)
        visiting.pop()
        visited.add(key)

    for key in sorted(bp_by_key):
        _dfs(key)

    return errors
