"""Pure-Python import layout and manifest material rules."""

from __future__ import annotations

from typing import Dict, List


def order_blueprints(blueprints: List[dict], schema_version: str = "") -> List[dict]:
    """Topologically order 0.4+ Collection blueprints and preserve legacy ordering."""
    values = list(blueprints or [])
    uses_dependencies = str(schema_version or "").startswith(("0.4", "0.5")) or any(
        "dependencies" in blueprint for blueprint in values
    )
    if not uses_dependencies:
        return sorted(
            values,
            key=lambda info: int(info.get("assembly_level", 1 if info.get("is_assembly") else 0)),
        )

    by_name = {}
    for blueprint in values:
        name = blueprint.get("asset_name") or ""
        if not name:
            raise ValueError("蓝图记录缺少 asset_name")
        key = name.lower()
        if key in by_name:
            raise ValueError(f"Manifest 含重名蓝图：{name}")
        by_name[key] = blueprint

    ordered: List[dict] = []
    visiting: List[str] = []
    visited = set()

    def visit(key: str) -> None:
        if key in visiting:
            cycle = " -> ".join(visiting[visiting.index(key):] + [key])
            raise ValueError(f"Manifest 蓝图循环依赖：{cycle}")
        if key in visited:
            return
        visiting.append(key)
        blueprint = by_name[key]
        for dependency in blueprint.get("dependencies") or []:
            dependency_key = str(dependency).lower()
            if dependency_key not in by_name:
                raise ValueError(
                    f"蓝图 {blueprint.get('asset_name')} 缺少依赖记录 {dependency}"
                )
            visit(dependency_key)
        visiting.pop()
        visited.add(key)
        ordered.append(blueprint)

    for key in sorted(by_name):
        visit(key)
    return ordered


def build_import_paths(destination: str, has_textures: bool) -> Dict[str, str]:
    root = str(destination or "/Game/B2UE").replace("\\", "/").rstrip("/") or "/Game/B2UE"
    return {
        "root": root,
        "meshes": f"{root}/Meshes",
        "materials": f"{root}/Materials",
        "textures": f"{root}/Textures" if has_textures else "",
    }


def material_infos_for_asset(asset: dict) -> List[dict]:
    """Keep every source slot, adding a fallback only for legacy baked manifests."""
    result = [dict(info) for info in asset.get("materials", []) or []]
    result.sort(key=lambda info: int(info.get("slot_index", 0)))
    known_slots = {int(info.get("slot_index", index)) for index, info in enumerate(result)}

    for texture in asset.get("baked_textures", []) or []:
        slot_index = int(texture.get("slot_index", 0))
        if slot_index in known_slots:
            continue
        baked_material = texture.get("baked_material") or f"{asset.get('name', 'Asset')}_Baked"
        result.append(
            {
                "name": texture.get("material") or f"M_{baked_material}",
                "slot_index": slot_index,
            }
        )
        known_slots.add(slot_index)

    result.sort(key=lambda info: int(info.get("slot_index", 0)))
    return result


def preferred_texture_entries(asset: dict) -> List[dict]:
    """Use baked maps only for their slots and preserve direct maps on other slots."""
    baked = list(asset.get("baked_textures", []) or [])
    if not baked:
        return [dict(texture) for texture in asset.get("textures", []) or []]

    materials = material_infos_for_asset(asset)
    material_by_slot = {
        int(info.get("slot_index", index)): info.get("name") or ""
        for index, info in enumerate(materials)
    }
    baked_material_names = set()
    entries = []
    for texture in baked:
        item = dict(texture)
        slot_index = int(item.get("slot_index", 0))
        source_material = item.get("material") or material_by_slot.get(slot_index, "")
        item["material"] = material_by_slot.get(slot_index) or source_material
        baked_material_names.add(source_material)
        baked_material_names.add(item["material"])
        entries.append(item)

    for texture in asset.get("textures", []) or []:
        if texture.get("material") in baked_material_names:
            continue
        entries.append(dict(texture))
    return entries
