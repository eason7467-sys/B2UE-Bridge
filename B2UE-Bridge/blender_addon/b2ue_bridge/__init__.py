from __future__ import annotations

bl_info = {
    "name": "B2UE Bridge",
    "author": "Yi Qu (Each)",
    "version": (3, 1, 2),
    "blender": (4, 0, 0),
    "location": "View3D > Sidebar > B2UE",
    "description": "Blender-to-Unreal Engine 5 asset validation, smart ORM baking, reusable Collection Blueprint & manifest export pipeline",
    "category": "Import-Export",
}

import math
import re
import shutil
import hashlib
from datetime import datetime
from array import array
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, Iterable, List, Optional, Set, Tuple

import bpy
from bpy.props import (
    BoolProperty,
    CollectionProperty,
    EnumProperty,
    FloatProperty,
    IntProperty,
    StringProperty,
)
from mathutils import Matrix, Vector

from .manifest import (
    DEFAULT_UNREAL_DESTINATION,
    collect_unique_strings,
    new_asset_record,
    relative_path,
    sanitize_asset_name,
    write_manifest,
)


LOD_RE = re.compile(r"^(?P<base>.+)_LOD(?P<index>\d+)$", re.IGNORECASE)
COLLISION_RE = re.compile(r"^UCX_(?P<base>.+?)(?:_\d+)?$", re.IGNORECASE)
SCALE_EPSILON = 0.001
BAKE_UV_NAME = "B2UE_BakeUV"
BAKE_ROLES = (
    ("base_color", "BaseColor"),
    ("normal", "Normal"),
    ("roughness", "Roughness"),
    ("metallic", "Metallic"),
    ("ao", "AO"),
)
BAKED_TEXTURE_ROLES = BAKE_ROLES + (("orm", "ORM"),)
BAKE_PRESET_LOW = "LOW"
UV_SOURCE_CURRENT = "CURRENT"
UV_SOURCE_GENERATE = "GENERATE"
BAKE_PRESET_FAST = "FAST"
BAKE_PRESET_BALANCED = "BALANCED"
BAKE_PRESET_HIGH = "HIGH"
STATIC_GROUPING_AUTO = "AUTO"
STATIC_GROUPING_COMBINED = "COMBINED"
STATIC_GROUPING_BLUEPRINT = "BLUEPRINT"
STATIC_GROUPING_MULTI_BLUEPRINT = "MULTI_BLUEPRINT"
STATIC_GROUPING_BP_COLLECTION = "BP_COLLECTION"
REUSE_COLLECTION_PREFIX = "B2UE_Reuse_"
REUSE_ROLE_KEY = "b2ue_role"
REUSE_ROLE_VALUE = "REUSE_GROUP"
REUSE_ASSET_KEY = "b2ue_asset_name"
REUSE_REPRESENTATIVE_KEY = "b2ue_representative"
MATERIAL_MODE_AUTO = "AUTO"
MATERIAL_MODE_DIRECT = "DIRECT"
MATERIAL_MODE_FORCE_BAKE = "FORCE_BAKE"
B2UE_BAKE_QUEUE = None
MATERIAL_PROCESSING_LABELS = {
    "constant": "纯色/数值",
    "texture": "普通贴图",
    "complex": "复杂节点",
}


@dataclass
class AssetGroup:
    name: str
    asset_type: str
    objects: List[bpy.types.Object] = field(default_factory=list)
    meshes: List[bpy.types.Object] = field(default_factory=list)
    armature: Optional[bpy.types.Object] = None
    lods: List[bpy.types.Object] = field(default_factory=list)
    collisions: List[bpy.types.Object] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    source_objects: List[str] = field(default_factory=list)
    material_export_names: Dict[str, str] = field(default_factory=dict)
    export_local_space: bool = False
    blueprint_source_object: str = ""
    blueprint_group_name: str = ""


@dataclass
class BlueprintGroupDefinition:
    name: str
    objects: List[bpy.types.Object]
    root_matrix: Matrix
    pivot_mode: str
    source_name: str


@dataclass
class BPCollectionDefinition:
    collection: bpy.types.Collection
    asset_name: str
    objects: List[bpy.types.Object]
    nested_collections: List[bpy.types.Collection]
    instance_objects: List[bpy.types.Object]
    root_matrix: Matrix
    pivot_mode: str
    reuse_groups: List["ReuseGroupDefinition"] = field(default_factory=list)
    reuse_source: Optional["ReuseGroupDefinition"] = None
    dependency_names: List[str] = field(default_factory=list)
    dependency_depth: int = 0


@dataclass
class BPCollectionPlan:
    definitions: List[BPCollectionDefinition]
    roots: List[str]
    warnings: List[str] = field(default_factory=list)


@dataclass
class ReuseGroupDefinition:
    collection: bpy.types.Collection
    asset_name: str
    representative: bpy.types.Object
    members: List[bpy.types.Object]
    objects: List[bpy.types.Object]


@dataclass
class BakeTask:
    asset_name: str
    material_name: str
    role: str
    role_label: str
    objects: List[bpy.types.Object]
    material: bpy.types.Material
    target_path: Path
    resolution: int
    bake_margin: int
    input_name: str = ""
    fallback: float = 0.0


@dataclass
class BakeQueueState:
    tasks: List[BakeTask]
    groups: List[AssetGroup]
    restore_render: object
    export_after: bool = False
    cancelled: bool = False
    index: int = 0
    generated_count: int = 0
    processed_objects: int = 0
    skipped_objects: int = 0
    lines: List[str] = field(default_factory=list)


def _display_report(context: bpy.types.Context, message: str) -> None:
    context.scene.b2ue_last_report = message


def _resolve_export_root(context: bpy.types.Context) -> Path:
    raw_path = context.scene.b2ue_export_root or "//B2UE_Exports"
    abs_path = bpy.path.abspath(raw_path)
    return Path(abs_path).resolve()


def _active_collection_objects(context: bpy.types.Context) -> List[bpy.types.Object]:
    collection = context.view_layer.active_layer_collection.collection
    result: List[bpy.types.Object] = []

    def walk(col: bpy.types.Collection) -> None:
        result.extend(list(col.objects))
        for child in col.children:
            walk(child)

    walk(collection)
    return result


def _objects_for_scope(context: bpy.types.Context) -> List[bpy.types.Object]:
    mode = context.scene.b2ue_export_scope
    if mode == "SELECTED":
        return list(context.selected_objects)
    if mode == "ACTIVE_COLLECTION":
        return _active_collection_objects(context)
    return list(context.view_layer.objects)


def _view_layer_object_set(context: bpy.types.Context) -> Set[bpy.types.Object]:
    return set(context.view_layer.objects)


def _objects_with_descendants(objects: Iterable[bpy.types.Object]) -> List[bpy.types.Object]:
    result: List[bpy.types.Object] = []
    seen: Set[bpy.types.Object] = set()

    def walk(obj: bpy.types.Object) -> None:
        if obj in seen:
            return
        seen.add(obj)
        result.append(obj)
        for child in obj.children:
            walk(child)

    for obj in objects:
        walk(obj)
    return result


def _combined_asset_name(context: bpy.types.Context) -> str:
    return sanitize_asset_name(context.scene.b2ue_combined_asset_name, "")


def _combined_asset_name_error(context: bpy.types.Context) -> str:
    raw_name = (context.scene.b2ue_combined_asset_name or "").strip()
    if not raw_name:
        return "组合或蓝图导出需要填写资产组名。"
    if not _combined_asset_name(context):
        return "资产组名需要包含英文、数字或下划线。"
    return ""


def _requires_group_name(context: bpy.types.Context) -> bool:
    return context.scene.b2ue_static_grouping_mode in {
        STATIC_GROUPING_COMBINED,
        STATIC_GROUPING_BLUEPRINT,
        STATIC_GROUPING_MULTI_BLUEPRINT,
    }


def _strip_lod_suffix(name: str) -> Tuple[str, Optional[int]]:
    match = LOD_RE.match(name)
    if not match:
        return name, None
    return match.group("base"), int(match.group("index"))


def _collision_base(name: str) -> Optional[str]:
    match = COLLISION_RE.match(name)
    if not match:
        return None
    return match.group("base")


def _is_mesh(obj: bpy.types.Object) -> bool:
    return obj.type == "MESH"


def _is_armature(obj: bpy.types.Object) -> bool:
    return obj.type == "ARMATURE"


def _armature_for_mesh(obj: bpy.types.Object) -> Optional[bpy.types.Object]:
    if obj.parent and obj.parent.type == "ARMATURE":
        return obj.parent
    for modifier in obj.modifiers:
        if modifier.type == "ARMATURE" and getattr(modifier, "object", None):
            return modifier.object
    return None


def _mesh_uses_armature(mesh: bpy.types.Object, armature: bpy.types.Object) -> bool:
    if mesh.parent == armature:
        return True
    return any(
        modifier.type == "ARMATURE" and getattr(modifier, "object", None) == armature
        for modifier in mesh.modifiers
    )


def _sort_objects(objects: Iterable[bpy.types.Object]) -> List[bpy.types.Object]:
    return sorted(objects, key=lambda item: item.name.lower())


def discover_asset_groups(context: bpy.types.Context) -> List[AssetGroup]:
    if context.scene.b2ue_static_grouping_mode == STATIC_GROUPING_COMBINED:
        return discover_combined_static_group(context)
    if context.scene.b2ue_static_grouping_mode == STATIC_GROUPING_BLUEPRINT:
        return discover_blueprint_asset_groups(context)
    if context.scene.b2ue_static_grouping_mode == STATIC_GROUPING_MULTI_BLUEPRINT:
        return discover_multi_blueprint_asset_groups(context)
    if context.scene.b2ue_static_grouping_mode == STATIC_GROUPING_BP_COLLECTION:
        return discover_bp_collection_asset_groups(context)

    scoped_objects = _objects_for_scope(context)
    scoped_set: Set[bpy.types.Object] = set(scoped_objects)
    meshes = [obj for obj in scoped_objects if _is_mesh(obj)]
    armatures = [obj for obj in scoped_objects if _is_armature(obj)]
    used_meshes: Set[bpy.types.Object] = set()
    groups: List[AssetGroup] = []

    for mesh in meshes:
        armature = _armature_for_mesh(mesh)
        if armature and armature not in scoped_set:
            armatures.append(armature)
            scoped_set.add(armature)

    for armature in _sort_objects(set(armatures)):
        bound_meshes = [mesh for mesh in meshes if _mesh_uses_armature(mesh, armature)]
        if not bound_meshes:
            continue
        name = sanitize_asset_name(armature.name)
        group_objects = [armature] + _sort_objects(bound_meshes)
        group = AssetGroup(
            name=name,
            asset_type="skeletal_mesh",
            objects=group_objects,
            meshes=_sort_objects(bound_meshes),
            armature=armature,
        )
        groups.append(group)
        used_meshes.update(bound_meshes)

    static_meshes = [
        mesh
        for mesh in meshes
        if mesh not in used_meshes and _collision_base(mesh.name) is None
    ]
    by_base: Dict[str, List[bpy.types.Object]] = {}
    lod_objects: Dict[str, List[bpy.types.Object]] = {}
    for mesh in static_meshes:
        base_name, lod_index = _strip_lod_suffix(mesh.name)
        key = sanitize_asset_name(base_name)
        if lod_index is None:
            by_base.setdefault(key, []).append(mesh)
        else:
            lod_objects.setdefault(key, []).append(mesh)

    collision_objects: Dict[str, List[bpy.types.Object]] = {}
    for mesh in meshes:
        base = _collision_base(mesh.name)
        if base:
            collision_objects.setdefault(sanitize_asset_name(base), []).append(mesh)

    base_names = set(by_base.keys()) | set(lod_objects.keys())
    for base_name in sorted(base_names, key=str.lower):
        base_meshes = _sort_objects(by_base.get(base_name, []))
        lods = _sort_objects(lod_objects.get(base_name, []))
        collisions = _sort_objects(collision_objects.get(base_name, []))
        primary_meshes = base_meshes or lods[:1]
        all_objects = collect_unique_objects(primary_meshes + lods + collisions)
        group = AssetGroup(
            name=base_name,
            asset_type="static_mesh",
            objects=all_objects,
            meshes=collect_unique_objects(primary_meshes + lods),
            lods=lods,
            collisions=collisions,
        )
        groups.append(group)

    return groups


def discover_combined_static_group(context: bpy.types.Context) -> List[AssetGroup]:
    group_name = _combined_asset_name(context)
    if not group_name:
        return []

    view_layer_objects = _view_layer_object_set(context)
    scoped_objects = [
        obj
        for obj in _objects_with_descendants(_objects_for_scope(context))
        if obj in view_layer_objects
    ]
    meshes = [obj for obj in scoped_objects if _is_mesh(obj)]
    if not meshes:
        return []

    normal_meshes: List[bpy.types.Object] = []
    collisions: List[bpy.types.Object] = []
    skipped_skeletal: List[str] = []
    skipped_collisions: List[str] = []

    for mesh in meshes:
        collision_base = _collision_base(mesh.name)
        if collision_base:
            if sanitize_asset_name(collision_base) == group_name:
                collisions.append(mesh)
            else:
                skipped_collisions.append(mesh.name)
            continue
        if _armature_for_mesh(mesh):
            skipped_skeletal.append(mesh.name)
            continue
        normal_meshes.append(mesh)

    if not normal_meshes:
        return []

    group = AssetGroup(
        name=group_name,
        asset_type="static_mesh",
        objects=collect_unique_objects(normal_meshes + collisions),
        meshes=collect_unique_objects(normal_meshes),
        collisions=_sort_objects(collisions),
        source_objects=[obj.name for obj in _sort_objects(normal_meshes)],
    )
    if skipped_skeletal:
        group.warnings.append("组合导出跳过骨骼网格：" + ", ".join(sorted(skipped_skeletal)))
    if skipped_collisions:
        group.warnings.append(
            "组合导出跳过未匹配组合资产名的碰撞体：" + ", ".join(sorted(skipped_collisions))
        )
    return [group]


def discover_blueprint_asset_groups(context: bpy.types.Context) -> List[AssetGroup]:
    assembly_name = _combined_asset_name(context)
    if not assembly_name:
        return []

    selected = list(context.selected_objects)
    static_meshes = [
        obj
        for obj in selected
        if _is_mesh(obj) and not _armature_for_mesh(obj)
    ]
    normal_meshes = [obj for obj in static_meshes if _collision_base(obj.name) is None]
    if not normal_meshes:
        return []

    base_meshes: Dict[str, List[bpy.types.Object]] = {}
    lod_meshes: Dict[str, List[bpy.types.Object]] = {}
    collision_meshes: Dict[str, List[bpy.types.Object]] = {}
    for mesh in normal_meshes:
        base_name, lod_index = _strip_lod_suffix(mesh.name)
        key = sanitize_asset_name(base_name)
        target = base_meshes if lod_index is None else lod_meshes
        target.setdefault(key, []).append(mesh)
    for mesh in static_meshes:
        collision_base = _collision_base(mesh.name)
        if collision_base:
            collision_meshes.setdefault(sanitize_asset_name(collision_base), []).append(mesh)

    used_asset_names: Set[str] = set()
    groups: List[AssetGroup] = []
    for base_name in sorted(set(base_meshes) | set(lod_meshes), key=str.lower):
        primaries = _sort_objects(base_meshes.get(base_name, []))
        lods = _sort_objects(lod_meshes.get(base_name, []))
        if not primaries and lods:
            primaries = [lods[0]]
            lods = lods[1:]

        for primary_index, primary in enumerate(primaries):
            source_hint = sanitize_asset_name(primary.name, base_name)
            candidate = sanitize_asset_name(f"{assembly_name}_{source_hint}", f"{assembly_name}_Part")
            asset_name = candidate
            suffix = 2
            while asset_name in used_asset_names:
                asset_name = sanitize_asset_name(f"{candidate}_{suffix}", f"{assembly_name}_Part_{suffix}")
                suffix += 1
            used_asset_names.add(asset_name)

            matched_lods = lods if primary_index == 0 else []
            matched_collisions = _sort_objects(collision_meshes.get(base_name, [])) if primary_index == 0 else []
            group = AssetGroup(
                name=asset_name,
                asset_type="static_mesh",
                objects=collect_unique_objects([primary] + matched_lods + matched_collisions),
                meshes=collect_unique_objects([primary] + matched_lods),
                lods=matched_lods,
                collisions=matched_collisions,
                source_objects=[primary.name],
                export_local_space=True,
                blueprint_source_object=primary.name,
            )
            if len(primaries) > 1 and primary_index > 0 and (lods or collision_meshes.get(base_name)):
                group.warnings.append(
                    f"{primary.name}: 名称清理后与其他物体重复，LOD/碰撞体只匹配到第一个同名部件。"
                )
            groups.append(group)

    unsupported = [
        obj.name
        for obj in selected
        if obj.type not in {"MESH", "EMPTY"} or (_is_mesh(obj) and _armature_for_mesh(obj))
    ]
    if unsupported and groups:
        groups[0].warnings.append(
            "蓝图模式跳过不支持的骨骼、灯光或摄像机对象：" + ", ".join(sorted(unsupported))
        )
    return groups


def _collection_tree(collection: bpy.types.Collection) -> List[bpy.types.Collection]:
    result = [collection]
    for child in collection.children:
        result.extend(_collection_tree(child))
    return result


def _collection_group_objects(
    collection: bpy.types.Collection,
    prefix: str,
    is_root: bool = True,
) -> List[bpy.types.Object]:
    result = list(collection.objects)
    for child in collection.children:
        if not is_root and prefix and child.name.lower().startswith(prefix.lower()):
            continue
        if prefix and child.name.lower().startswith(prefix.lower()):
            continue
        result.extend(_collection_group_objects(child, prefix, False))
    return collect_unique_objects(result)


def _object_descendants(root: bpy.types.Object) -> List[bpy.types.Object]:
    result = [root]
    for child in root.children:
        result.extend(_object_descendants(child))
    return result


def _unique_blueprint_name(raw_name: str, used_names: Set[str], fallback: str) -> str:
    base_name = sanitize_asset_name(raw_name, fallback)
    name = base_name
    suffix = 2
    while name in used_names:
        name = sanitize_asset_name(f"{base_name}_{suffix}", f"{fallback}_{suffix}")
        suffix += 1
    used_names.add(name)
    return name


def _blueprint_definition_root_matrix(
    context: bpy.types.Context,
    objects: List[bpy.types.Object],
    preferred_root: Optional[bpy.types.Object] = None,
) -> Tuple[Matrix, str]:
    pivot_empty = next(
        (
            obj
            for obj in objects
            if obj.type == "EMPTY"
            and (obj.name.lower() == "b2ue_pivot" or obj.name.lower().endswith("_pivot"))
        ),
        None,
    )
    if pivot_empty is not None:
        return pivot_empty.matrix_world.copy(), "empty_pivot"
    if preferred_root is not None and preferred_root.type == "EMPTY":
        return preferred_root.matrix_world.copy(), "parent_root"
    meshes = [obj for obj in objects if _is_mesh(obj) and _collision_base(obj.name) is None]
    pivot = _blueprint_pivot_world(context, meshes)
    return Matrix.Translation(pivot), "bounds_bottom_center"


def _multi_blueprint_definitions(context: bpy.types.Context) -> List[BlueprintGroupDefinition]:
    prefix = (getattr(context.scene, "b2ue_blueprint_collection_prefix", "BP_") or "BP_").strip()
    used_names: Set[str] = set()
    claimed_objects: Set[bpy.types.Object] = set()
    definitions: List[BlueprintGroupDefinition] = []
    selected_set = set(context.selected_objects)
    view_layer_objects = _view_layer_object_set(context)

    if context.scene.b2ue_export_scope == "ACTIVE_COLLECTION":
        collection_candidates = _collection_tree(context.view_layer.active_layer_collection.collection)
    else:
        collection_candidates = _collection_tree(context.scene.collection)

    for collection in collection_candidates:
        if collection == context.scene.collection:
            continue
        if prefix and not collection.name.lower().startswith(prefix.lower()):
            continue
        objects = [
            obj
            for obj in _collection_group_objects(collection, prefix)
            if obj in view_layer_objects
        ]
        if context.scene.b2ue_export_scope == "SELECTED" and not selected_set.intersection(objects):
            continue
        objects = [obj for obj in objects if obj not in claimed_objects]
        if not any(_is_mesh(obj) and not _armature_for_mesh(obj) for obj in objects):
            continue
        raw_name = collection.name[len(prefix):] if prefix and collection.name.lower().startswith(prefix.lower()) else collection.name
        name = _unique_blueprint_name(raw_name, used_names, "CollectionBlueprint")
        root_matrix, pivot_mode = _blueprint_definition_root_matrix(context, objects)
        definitions.append(BlueprintGroupDefinition(name, objects, root_matrix, pivot_mode, collection.name))
        claimed_objects.update(objects)

    if context.scene.b2ue_export_scope == "SELECTED":
        candidates = list(selected_set)
    else:
        candidates = _objects_for_scope(context)
    candidate_set = set(candidates) - claimed_objects
    roots = [obj for obj in candidates if obj not in claimed_objects and obj.parent not in candidate_set]
    for root in _sort_objects(roots):
        objects = [
            obj
            for obj in _object_descendants(root)
            if obj not in claimed_objects and obj in view_layer_objects
        ]
        if context.scene.b2ue_export_scope != "SELECTED":
            objects = [obj for obj in objects if obj in candidate_set]
        if not any(_is_mesh(obj) and not _armature_for_mesh(obj) for obj in objects):
            continue
        name = _unique_blueprint_name(root.name, used_names, "HierarchyBlueprint")
        root_matrix, pivot_mode = _blueprint_definition_root_matrix(context, objects, root)
        definitions.append(BlueprintGroupDefinition(name, objects, root_matrix, pivot_mode, root.name))
        claimed_objects.update(objects)

    return definitions


def _asset_groups_for_blueprint_definition(
    assembly_name: str,
    definition: BlueprintGroupDefinition,
    used_asset_names: Set[str],
) -> List[AssetGroup]:
    static_meshes = [
        obj for obj in definition.objects if _is_mesh(obj) and not _armature_for_mesh(obj)
    ]
    normal_meshes = [obj for obj in static_meshes if _collision_base(obj.name) is None]
    base_meshes: Dict[str, List[bpy.types.Object]] = {}
    lod_meshes: Dict[str, List[bpy.types.Object]] = {}
    collision_meshes: Dict[str, List[bpy.types.Object]] = {}
    for mesh in normal_meshes:
        base_name, lod_index = _strip_lod_suffix(mesh.name)
        target = base_meshes if lod_index is None else lod_meshes
        target.setdefault(sanitize_asset_name(base_name), []).append(mesh)
    for mesh in static_meshes:
        collision_base = _collision_base(mesh.name)
        if collision_base:
            collision_meshes.setdefault(sanitize_asset_name(collision_base), []).append(mesh)

    groups: List[AssetGroup] = []
    for base_name in sorted(set(base_meshes) | set(lod_meshes), key=str.lower):
        primaries = _sort_objects(base_meshes.get(base_name, []))
        lods = _sort_objects(lod_meshes.get(base_name, []))
        if not primaries and lods:
            primaries = [lods[0]]
            lods = lods[1:]
        for primary_index, primary in enumerate(primaries):
            source_hint = sanitize_asset_name(primary.name, base_name)
            candidate = sanitize_asset_name(
                f"{assembly_name}_{definition.name}_{source_hint}",
                f"{assembly_name}_{definition.name}_Part",
            )
            asset_name = candidate
            suffix = 2
            while asset_name in used_asset_names:
                asset_name = sanitize_asset_name(f"{candidate}_{suffix}", f"{candidate}_Part_{suffix}")
                suffix += 1
            used_asset_names.add(asset_name)
            matched_lods = lods if primary_index == 0 else []
            matched_collisions = _sort_objects(collision_meshes.get(base_name, [])) if primary_index == 0 else []
            groups.append(
                AssetGroup(
                    name=asset_name,
                    asset_type="static_mesh",
                    objects=collect_unique_objects([primary] + matched_lods + matched_collisions),
                    meshes=collect_unique_objects([primary] + matched_lods),
                    lods=matched_lods,
                    collisions=matched_collisions,
                    source_objects=[primary.name],
                    export_local_space=True,
                    blueprint_source_object=primary.name,
                    blueprint_group_name=definition.name,
                )
            )
    return groups


def discover_multi_blueprint_asset_groups(context: bpy.types.Context) -> List[AssetGroup]:
    assembly_name = _combined_asset_name(context)
    if not assembly_name:
        return []
    used_asset_names: Set[str] = set()
    groups: List[AssetGroup] = []
    for definition in _multi_blueprint_definitions(context):
        groups.extend(_asset_groups_for_blueprint_definition(assembly_name, definition, used_asset_names))
    return groups


def _mesh_data_signature(obj: bpy.types.Object) -> tuple:
    if obj.type != "MESH" or obj.data is None:
        return (obj.type,)
    vertices = list(obj.data.vertices)
    if vertices:
        minimum = [min(vertex.co[axis] for vertex in vertices) for axis in range(3)]
        maximum = [max(vertex.co[axis] for vertex in vertices) for axis in range(3)]
        bounds = tuple(round(maximum[axis] - minimum[axis], 5) for axis in range(3))
    else:
        bounds = (0.0, 0.0, 0.0)
    material_names = tuple(
        _repeat_normalized_name(slot.material.name) if slot.material else ""
        for slot in obj.material_slots
    )
    material_use: Dict[int, int] = {}
    digest = hashlib.sha1()
    coordinates = array("f", [0.0]) * (len(obj.data.vertices) * 3)
    if coordinates:
        obj.data.vertices.foreach_get("co", coordinates)
        digest.update(coordinates.tobytes())
    for polygon in obj.data.polygons:
        material_use[polygon.material_index] = material_use.get(polygon.material_index, 0) + 1
        digest.update(
            (",".join(str(index) for index in polygon.vertices) + f"/{int(polygon.use_smooth)};").encode("ascii")
        )
    return (
        obj.type,
        len(obj.data.vertices),
        len(obj.data.polygons),
        bounds,
        material_names,
        tuple(sorted(material_use.items())),
        digest.hexdigest(),
    )


class B2UECollectionError(RuntimeError):
    """A structural BP Collection error that must stop export."""


def _is_bp_collection(collection: Optional[bpy.types.Collection]) -> bool:
    return bool(collection and collection.name.lower().startswith("bp_"))


def _bp_asset_name(collection: bpy.types.Collection) -> str:
    return sanitize_asset_name(collection.name, "")


def _is_reuse_group_collection(collection: Optional[bpy.types.Collection]) -> bool:
    return bool(collection and collection.get(REUSE_ROLE_KEY) == REUSE_ROLE_VALUE)


def _reuse_group_definition(collection: bpy.types.Collection) -> ReuseGroupDefinition:
    raw_asset_name = str(collection.get(REUSE_ASSET_KEY) or "")
    asset_name = sanitize_asset_name(raw_asset_name, "")
    if not asset_name:
        raise B2UECollectionError(f"复用组 {collection.name} 缺少目标蓝图名称。")
    if not asset_name.lower().startswith("bp_"):
        asset_name = sanitize_asset_name(f"BP_{asset_name}", "")

    objects = collect_unique_objects(list(collection.all_objects))
    object_set = set(objects)
    roots = _sort_objects(
        obj
        for obj in objects
        if obj.parent not in object_set and obj.name.lower() != "b2ue_pivot"
    )
    if not roots:
        raise B2UECollectionError(f"复用组 {collection.name} 没有可用的顶层 Mesh/Empty 层级。")
    for root in roots:
        problem = _repeat_hierarchy_problem(root)
        if problem:
            raise B2UECollectionError(f"复用组 {collection.name}/{root.name}: {problem}")
        missing = [obj.name for obj in _object_descendants(root) if obj not in object_set]
        if missing:
            raise B2UECollectionError(
                f"复用组 {collection.name}/{root.name} 的子级没有全部放在复用组中："
                + ", ".join(missing[:8])
            )

    representative_name = str(collection.get(REUSE_REPRESENTATIVE_KEY) or "")
    representative = next((root for root in roots if root.name == representative_name), None)
    if representative is None:
        raise B2UECollectionError(
            f"复用组 {collection.name} 找不到代表层级 {representative_name or '(未设置)'}。"
        )
    expected_signature = _repeat_structure_signature(representative)
    mismatches = [root.name for root in roots if _repeat_structure_signature(root) != expected_signature]
    if mismatches:
        raise B2UECollectionError(
            f"复用组 {collection.name} 与代表层级 {representative.name} 结构不一致："
            + ", ".join(mismatches[:8])
            + "。请拆成新原型组或恢复一致后再导出。"
        )
    return ReuseGroupDefinition(
        collection=collection,
        asset_name=asset_name,
        representative=representative,
        members=roots,
        objects=_object_descendants(representative),
    )


def _reuse_member_pivot_matrix(
    reuse_group: ReuseGroupDefinition,
    member: bpy.types.Object,
) -> Tuple[Matrix, str]:
    pivot = next(
        (
            obj
            for obj in _object_descendants(reuse_group.representative)
            if obj.type == "EMPTY" and obj.name.lower() == "b2ue_pivot"
        ),
        None,
    )
    if pivot is None:
        return member.matrix_world.copy(), "reuse_root"
    relative = reuse_group.representative.matrix_world.inverted_safe() @ pivot.matrix_world
    return member.matrix_world @ relative, "B2UE_Pivot"


def _collection_parent_map(context: bpy.types.Context) -> Dict[bpy.types.Collection, Set[bpy.types.Collection]]:
    parents: Dict[bpy.types.Collection, Set[bpy.types.Collection]] = {}
    seen: Set[bpy.types.Collection] = set()

    def walk(parent: bpy.types.Collection) -> None:
        if parent in seen:
            return
        seen.add(parent)
        for child in parent.children:
            parents.setdefault(child, set()).add(parent)
            walk(child)

    walk(context.scene.collection)
    return parents


def _top_bp_ancestors(
    collection: bpy.types.Collection,
    parent_map: Dict[bpy.types.Collection, Set[bpy.types.Collection]],
) -> Set[bpy.types.Collection]:
    found: Set[bpy.types.Collection] = set()
    visiting: Set[bpy.types.Collection] = set()

    def walk(current: bpy.types.Collection, nearest: Optional[bpy.types.Collection]) -> None:
        if current in visiting:
            return
        visiting.add(current)
        if _is_bp_collection(current):
            nearest = current
        parents = parent_map.get(current, set())
        if not parents:
            if nearest is not None:
                found.add(nearest)
        else:
            for parent in parents:
                walk(parent, nearest)
        visiting.remove(current)

    walk(collection, None)
    return found


def _bp_scope_roots(
    context: bpy.types.Context,
    parent_map: Dict[bpy.types.Collection, Set[bpy.types.Collection]],
) -> List[bpy.types.Collection]:
    mode = context.scene.b2ue_export_scope
    roots: Set[bpy.types.Collection] = set()
    if mode == "SCENE":
        for collection in _collection_tree(context.scene.collection):
            if not _is_bp_collection(collection):
                continue
            ancestors = parent_map.get(collection, set())
            has_bp_ancestor = False
            queue = list(ancestors)
            visited: Set[bpy.types.Collection] = set()
            under_prototypes = False
            while queue:
                parent = queue.pop()
                if parent in visited:
                    continue
                visited.add(parent)
                if parent.name == "B2UE_Prototypes":
                    under_prototypes = True
                if _is_bp_collection(parent):
                    has_bp_ancestor = True
                queue.extend(parent_map.get(parent, set()))
            if not has_bp_ancestor and not under_prototypes:
                roots.add(collection)
    elif mode == "ACTIVE_COLLECTION":
        active = context.view_layer.active_layer_collection.collection
        roots.update(_top_bp_ancestors(active, parent_map))
    else:
        for obj in context.selected_objects:
            for collection in obj.users_collection:
                roots.update(_top_bp_ancestors(collection, parent_map))
        if not roots:
            active = context.view_layer.active_layer_collection.collection
            roots.update(_top_bp_ancestors(active, parent_map))
    return sorted(roots, key=lambda item: item.name.lower())


def _collection_owned_content(
    collection: bpy.types.Collection,
) -> Tuple[
    List[bpy.types.Object],
    List[bpy.types.Collection],
    List[bpy.types.Object],
    List[ReuseGroupDefinition],
]:
    objects: List[bpy.types.Object] = []
    nested: List[bpy.types.Collection] = []
    reuse_groups: List[ReuseGroupDefinition] = []

    def walk(current: bpy.types.Collection, is_root: bool = False) -> None:
        objects.extend(list(current.objects))
        for child in current.children:
            if _is_bp_collection(child):
                nested.append(child)
            elif _is_reuse_group_collection(child):
                reuse_groups.append(_reuse_group_definition(child))
            else:
                walk(child)

    walk(collection, True)
    unique_objects = collect_unique_objects(objects)
    instances = [
        obj
        for obj in unique_objects
        if obj.type == "EMPTY" and getattr(obj, "instance_type", "") == "COLLECTION"
    ]
    return unique_objects, list(dict.fromkeys(nested)), instances, reuse_groups


def _mesh_world_bound_points(obj: bpy.types.Object, matrix: Optional[Matrix] = None) -> List[Vector]:
    if obj.type != "MESH":
        return []
    transform = matrix if matrix is not None else obj.matrix_world
    return [transform @ Vector(corner) for corner in obj.bound_box]


def _collection_bound_points(
    collection: bpy.types.Collection,
    transform: Optional[Matrix] = None,
    stack: Optional[List[bpy.types.Collection]] = None,
) -> List[Vector]:
    stack = list(stack or [])
    if collection in stack:
        return []
    stack.append(collection)
    objects, nested, instances, reuse_groups = _collection_owned_content(collection)
    instance_set = set(instances)
    points: List[Vector] = []
    base_transform = transform
    for obj in objects:
        if obj in instance_set:
            target = getattr(obj, "instance_collection", None)
            if target is None:
                continue
            offset = Matrix.Translation(-Vector(target.instance_offset))
            instance_transform = obj.matrix_world @ offset
            if base_transform is not None:
                instance_transform = base_transform @ instance_transform
            points.extend(_collection_bound_points(target, instance_transform, stack))
        elif obj.type == "MESH" and _collision_base(obj.name) is None:
            matrix = obj.matrix_world if base_transform is None else base_transform @ obj.matrix_world
            points.extend(_mesh_world_bound_points(obj, matrix))
    for child in nested:
        points.extend(_collection_bound_points(child, base_transform, stack))
    for reuse_group in reuse_groups:
        for member in reuse_group.members:
            for obj in _object_descendants(member):
                if obj.type != "MESH" or _collision_base(obj.name) is not None:
                    continue
                matrix = obj.matrix_world if base_transform is None else base_transform @ obj.matrix_world
                points.extend(_mesh_world_bound_points(obj, matrix))
    return points


def _bp_collection_root_matrix(
    collection: bpy.types.Collection,
    objects: List[bpy.types.Object],
) -> Tuple[Matrix, str]:
    pivot = next(
        (
            obj
            for obj in objects
            if obj.type == "EMPTY"
            and obj.name.lower() == "b2ue_pivot"
            and getattr(obj, "instance_type", "NONE") != "COLLECTION"
        ),
        None,
    )
    if pivot is not None:
        return pivot.matrix_world.copy(), "B2UE_Pivot"
    points = _collection_bound_points(collection)
    if not points:
        return Matrix.Identity(4), "world_origin"
    minimum = Vector((min(point.x for point in points), min(point.y for point in points), min(point.z for point in points)))
    maximum = Vector((max(point.x for point in points), max(point.y for point in points), max(point.z for point in points)))
    return Matrix.Translation(((minimum.x + maximum.x) * 0.5, (minimum.y + maximum.y) * 0.5, minimum.z)), "bounds_bottom_center"


def _bp_collection_plan(context: bpy.types.Context) -> BPCollectionPlan:
    parent_map = _collection_parent_map(context)
    roots = _bp_scope_roots(context, parent_map)
    if not roots:
        raise B2UECollectionError("当前范围没有找到所属的顶层 BP_ Collection。")

    definitions_by_collection: Dict[bpy.types.Collection, BPCollectionDefinition] = {}

    def ensure(collection: bpy.types.Collection) -> BPCollectionDefinition:
        if collection in definitions_by_collection:
            return definitions_by_collection[collection]
        if not _is_bp_collection(collection):
            raise B2UECollectionError(f"Collection {collection.name} 不是 BP_ Collection，不能作为蓝图实例目标。")
        asset_name = _bp_asset_name(collection)
        if not asset_name:
            raise B2UECollectionError(f"Collection {collection.name} 清理后没有可用的 UE 蓝图名称。")
        objects, nested, instances, reuse_groups = _collection_owned_content(collection)
        root_matrix, pivot_mode = _bp_collection_root_matrix(collection, objects)
        definition = BPCollectionDefinition(
            collection=collection,
            asset_name=asset_name,
            objects=objects,
            nested_collections=nested,
            instance_objects=instances,
            root_matrix=root_matrix,
            pivot_mode=pivot_mode,
            reuse_groups=reuse_groups,
        )
        definitions_by_collection[collection] = definition
        dependencies: List[BPCollectionDefinition] = [ensure(child) for child in nested]
        for instance in instances:
            target = getattr(instance, "instance_collection", None)
            if target is None:
                raise B2UECollectionError(
                    f"{collection.name}/{instance.name}: Collection Instance 缺少实例目标。"
                )
            if not _is_bp_collection(target):
                raise B2UECollectionError(
                    f"{collection.name}/{instance.name}: 实例目标 {target.name} 不是 BP_ Collection。"
                )
            dependencies.append(ensure(target))
        for reuse_group in reuse_groups:
            existing = definitions_by_collection.get(reuse_group.collection)
            if existing is None:
                reuse_root_matrix, pivot_mode = _reuse_member_pivot_matrix(
                    reuse_group,
                    reuse_group.representative,
                )
                existing = BPCollectionDefinition(
                    collection=reuse_group.collection,
                    asset_name=reuse_group.asset_name,
                    objects=reuse_group.objects,
                    nested_collections=[],
                    instance_objects=[],
                    root_matrix=reuse_root_matrix,
                    pivot_mode=pivot_mode,
                    reuse_source=reuse_group,
                )
                definitions_by_collection[reuse_group.collection] = existing
            dependencies.append(existing)
        definition.dependency_names = list(
            dict.fromkeys(item.asset_name for item in dependencies)
        )
        return definition

    for root in roots:
        ensure(root)

    by_asset: Dict[str, List[bpy.types.Collection]] = {}
    for collection, definition in definitions_by_collection.items():
        by_asset.setdefault(definition.asset_name.lower(), []).append(collection)
    duplicates = [values for values in by_asset.values() if len(values) > 1]
    if duplicates:
        details = "; ".join(", ".join(item.name for item in values) for values in duplicates)
        raise B2UECollectionError(f"发现清理后重名的蓝图 Collection：{details}")

    by_name = {definition.asset_name: definition for definition in definitions_by_collection.values()}
    visiting: List[str] = []
    visited: Set[str] = set()

    def visit(name: str) -> int:
        if name in visiting:
            cycle = " -> ".join(visiting[visiting.index(name):] + [name])
            raise B2UECollectionError(f"发现 BP Collection 循环引用：{cycle}")
        if name in visited:
            return by_name[name].dependency_depth
        visiting.append(name)
        dependency_depths = [visit(dependency) for dependency in by_name[name].dependency_names]
        visiting.pop()
        visited.add(name)
        by_name[name].dependency_depth = (max(dependency_depths) + 1) if dependency_depths else 0
        return by_name[name].dependency_depth

    for name in sorted(by_name, key=str.lower):
        visit(name)
    definitions = sorted(
        by_name.values(),
        key=lambda item: (item.dependency_depth, item.asset_name.lower()),
    )
    return BPCollectionPlan(definitions, [_bp_asset_name(root) for root in roots])


def discover_bp_collection_asset_groups(context: bpy.types.Context) -> List[AssetGroup]:
    plan = _bp_collection_plan(context)
    used_asset_names: Set[str] = set()
    groups: List[AssetGroup] = []
    for definition in plan.definitions:
        source = BlueprintGroupDefinition(
            name=definition.collection.name,
            objects=definition.objects,
            root_matrix=definition.root_matrix,
            pivot_mode=definition.pivot_mode,
            source_name=definition.collection.name,
        )
        collection_base = definition.asset_name[3:] if definition.asset_name.lower().startswith("bp_") else definition.asset_name
        groups.extend(_asset_groups_for_blueprint_definition(collection_base, source, used_asset_names))
    return groups


def collect_unique_objects(objects: Iterable[bpy.types.Object]) -> List[bpy.types.Object]:
    seen: Set[bpy.types.Object] = set()
    result: List[bpy.types.Object] = []
    for obj in objects:
        if obj in seen:
            continue
        seen.add(obj)
        result.append(obj)
    return result


def _group_materials(group: AssetGroup) -> List[bpy.types.Material]:
    materials: List[bpy.types.Material] = []
    seen: Set[str] = set()
    for mesh in group.meshes:
        for slot in mesh.material_slots:
            material = slot.material
            if not material or material.name in seen:
                continue
            seen.add(material.name)
            materials.append(material)
    return materials


def _ensure_material_export_names(group: AssetGroup) -> Dict[str, str]:
    if group.material_export_names:
        return group.material_export_names

    used_names = {material.name for material in bpy.data.materials}
    generated: Dict[str, str] = {}
    for index, material in enumerate(_group_materials(group)):
        source_hint = sanitize_asset_name(material.name, "")
        if not source_hint:
            source_hint = f"Slot{index:02d}"
        base_name = sanitize_asset_name(f"B2UE_{group.name}_{index:02d}_{source_hint}", f"B2UE_{index:02d}")
        candidate = base_name
        counter = 1
        while candidate in used_names and candidate != material.name:
            candidate = sanitize_asset_name(f"{base_name}_{counter}", f"B2UE_{index:02d}_{counter}")
            counter += 1
        used_names.add(candidate)
        generated[material.name] = candidate
    group.material_export_names = generated
    return generated


def _warn_for_object(obj: bpy.types.Object) -> List[str]:
    warnings: List[str] = []
    if " " in obj.name:
        warnings.append(f"{obj.name}: 名称含空格，建议改为下划线。")
    if any(abs(value - 1.0) > SCALE_EPSILON for value in obj.scale):
        warnings.append(f"{obj.name}: 缩放不是 1,1,1，建议导出前 Apply Scale。")
    if obj.type == "MESH":
        if not obj.data.uv_layers:
            warnings.append(f"{obj.name}: 未发现 UV。")
        if not obj.material_slots:
            warnings.append(f"{obj.name}: 未绑定材质。")
    return warnings


def _scene_warnings(context: bpy.types.Context) -> List[str]:
    settings = context.scene.unit_settings
    warnings: List[str] = []
    if settings.system != "METRIC":
        warnings.append("场景单位不是 Metric，UE 通常建议使用米制单位。")
    if not math.isclose(settings.scale_length, 1.0, abs_tol=SCALE_EPSILON):
        warnings.append("场景 Unit Scale 不是 1.0，可能导致 UE 比例异常。")
    return warnings


def _collect_group_warnings(context: bpy.types.Context, group: AssetGroup) -> List[str]:
    warnings = list(group.warnings)
    warnings.extend(_scene_warnings(context))
    for obj in group.objects:
        warnings.extend(_warn_for_object(obj))
    if group.asset_type == "static_mesh" and not group.collisions:
        warnings.append(f"{group.name}: 未发现 UCX_ 碰撞体，将由 UE 自动碰撞或无碰撞处理。")
    if group.asset_type == "skeletal_mesh":
        if not bpy.data.actions:
            warnings.append(f"{group.name}: 当前文件没有 Action 动画。")
    if context.scene.b2ue_material_mode == MATERIAL_MODE_AUTO:
        complex_materials = []
        for material in _group_materials(group):
            if _material_has_complex_nodes(material):
                complex_materials.append(material.name)
        if complex_materials:
            warnings.append(
                f"{group.name}: 发现复杂节点材质，自动模式导出时会先选择 UV 并烘焙："
                + ", ".join(sorted(complex_materials)[:8])
            )
    return collect_unique_strings(warnings)


def _image_source_path(image: bpy.types.Image) -> Optional[Path]:
    if not image:
        return None
    if image.packed_file:
        return None
    filepath = bpy.path.abspath(image.filepath)
    if not filepath:
        return None
    path = Path(filepath)
    if path.exists() and path.is_file():
        return path
    return None


def _image_extension(image: bpy.types.Image) -> str:
    fmt = (getattr(image, "file_format", "") or "").upper()
    mapping = {
        "PNG": ".png",
        "JPEG": ".jpg",
        "JPG": ".jpg",
        "TARGA": ".tga",
        "TARGA_RAW": ".tga",
        "BMP": ".bmp",
        "TIFF": ".tif",
        "OPEN_EXR": ".exr",
        "OPEN_EXR_MULTILAYER": ".exr",
        "HDR": ".hdr",
    }
    return mapping.get(fmt, ".png")


def _export_image_copy(image: bpy.types.Image, texture_dir: Path) -> Optional[Path]:
    """Return a usable file copy for an image texture.

    For file-backed images, this returns the original source path. For packed or
    generated images, the image is written into the export texture folder.
    """

    source = _image_source_path(image)
    if source:
        return source

    if not image:
        return None

    texture_dir.mkdir(parents=True, exist_ok=True)
    target_name = sanitize_asset_name(image.name, "Texture") + _image_extension(image)
    target_path = texture_dir / target_name

    try:
        if image.packed_file:
            image.save_render(filepath=str(target_path))
        else:
            image.save_render(filepath=str(target_path))
        if target_path.exists():
            return target_path
    except Exception:
        pass

    try:
        if getattr(image, "filepath_raw", ""):
            image.filepath_raw = str(target_path)
            image.save()
            if target_path.exists():
                return target_path
    except Exception:
        pass

    return None


def _role_from_link(node: bpy.types.Node, material: bpy.types.Material) -> str:
    role = "unknown"
    for output in node.outputs:
        for link in output.links:
            socket_name = link.to_socket.name.lower()
            dest_node = link.to_node
            if dest_node.type == "NORMAL_MAP":
                return "normal"
            if "base color" in socket_name:
                return "base_color"
            if "metallic" in socket_name:
                return "metallic"
            if "roughness" in socket_name:
                return "roughness"
            if "alpha" in socket_name:
                return "alpha"
            if "ambient occlusion" in socket_name or socket_name == "ao":
                return "ao"
    name_hint = f"{node.name} {getattr(node, 'label', '')} {material.name}".lower()
    if "normal" in name_hint:
        role = "normal"
    elif "base" in name_hint or "albedo" in name_hint or "diffuse" in name_hint:
        role = "base_color"
    elif "metal" in name_hint:
        role = "metallic"
    elif "rough" in name_hint:
        role = "roughness"
    elif "orm" in name_hint or "occlusionroughnessmetallic" in name_hint:
        role = "orm"
    elif "ao" in name_hint or "occlusion" in name_hint:
        role = "ao"
    return role


def _principled_node(material: bpy.types.Material) -> Optional[bpy.types.Node]:
    if not material.use_nodes or not material.node_tree:
        return None
    for node in material.node_tree.nodes:
        if node.type == "BSDF_PRINCIPLED":
            return node
    return None


def _node_input_default(node: Optional[bpy.types.Node], input_name: str, fallback):
    if not node:
        return fallback
    socket = node.inputs.get(input_name)
    if not socket or not hasattr(socket, "default_value"):
        return fallback
    value = socket.default_value
    if hasattr(value, "__iter__") and not isinstance(value, (str, bytes)):
        return [float(item) for item in value]
    return float(value)


def _material_has_linked_input(material: bpy.types.Material, input_name: str) -> bool:
    node = _principled_node(material)
    if not node:
        return False
    socket = node.inputs.get(input_name)
    return bool(socket and socket.is_linked)


def _material_has_complex_nodes(material: bpy.types.Material) -> bool:
    if not material.use_nodes or not material.node_tree:
        return False
    simple_types = {
        "OUTPUT_MATERIAL",
        "BSDF_PRINCIPLED",
        "TEX_IMAGE",
        "NORMAL_MAP",
        "BUMP",
    }
    return any(node.type not in simple_types for node in material.node_tree.nodes)


def _material_has_image_texture(material: bpy.types.Material) -> bool:
    if not material.use_nodes or not material.node_tree:
        return False
    return any(node.type == "TEX_IMAGE" and getattr(node, "image", None) for node in material.node_tree.nodes)


def _material_processing_kind(material: bpy.types.Material) -> str:
    if _material_has_complex_nodes(material):
        return "complex"
    if _material_has_image_texture(material):
        return "texture"
    return "constant"


def _material_requires_auto_bake(material: bpy.types.Material) -> bool:
    return _material_processing_kind(material) == "complex"


def _material_constant_parameters(material: bpy.types.Material) -> dict:
    diffuse = [float(value) for value in getattr(material, "diffuse_color", (0.8, 0.8, 0.8, 1.0))]
    while len(diffuse) < 4:
        diffuse.append(1.0)

    node = _principled_node(material)
    base_color = _node_input_default(node, "Base Color", diffuse)
    if not isinstance(base_color, list):
        base_color = diffuse
    while len(base_color) < 4:
        base_color.append(1.0)

    roughness = _node_input_default(node, "Roughness", getattr(material, "roughness", 0.5))
    metallic = _node_input_default(node, "Metallic", 0.0)
    alpha = _node_input_default(node, "Alpha", base_color[3])
    blend_method = getattr(material, "blend_method", "OPAQUE")

    return {
        "base_color": [float(value) for value in base_color[:4]],
        "roughness": float(roughness),
        "metallic": float(metallic),
        "alpha": float(alpha),
        "use_alpha": bool(float(alpha) < 0.999),
        "constant_inputs": {
            "base_color": not _material_has_linked_input(material, "Base Color"),
            "roughness": not _material_has_linked_input(material, "Roughness"),
            "metallic": not _material_has_linked_input(material, "Metallic"),
            "alpha": not _material_has_linked_input(material, "Alpha"),
        },
        "complex_nodes": _material_has_complex_nodes(material),
        "processing": _material_processing_kind(material),
    }


def _stable_short_name(value: str, max_length: int) -> str:
    safe_value = sanitize_asset_name(value)
    if len(safe_value) <= max_length:
        return safe_value
    digest = hashlib.sha1(safe_value.encode("utf-8")).hexdigest()[:10]
    prefix_length = max(1, max_length - len(digest) - 1)
    prefix = safe_value[:prefix_length].rstrip("_") or safe_value[:prefix_length]
    return f"{prefix}_{digest}"


def _baked_asset_dir_name(asset_name: str) -> str:
    return _stable_short_name(asset_name, 24)


def _baked_material_name(asset_name: str, material_name: str, slot_index: int) -> str:
    safe_material = sanitize_asset_name(material_name, f"Slot{slot_index}")
    return _stable_short_name(f"{asset_name}_{slot_index:02d}_{safe_material}", 36)


def _baked_texture_dir(export_root: Path, asset_name: str, baked_material_name: str) -> Path:
    return export_root / "BakedTextures" / _baked_asset_dir_name(asset_name) / baked_material_name


def _baked_texture_path(export_root: Path, asset_name: str, baked_material_name: str, role_label: str) -> Path:
    return _baked_texture_dir(export_root, asset_name, baked_material_name) / f"T_{baked_material_name}_{role_label}.png"


def _baked_texture_record(
    export_root: Path,
    path: Path,
    role: str,
    resolution: int,
    slot_index: int,
    material_name: str,
    baked_material_name: str,
    uv_layer_name: str,
    uv_channel_index: int,
) -> dict:
    return {
        "name": path.stem,
        "path": relative_path(path, export_root),
        "role": role,
        "resolution": resolution,
        "uv_layer": uv_layer_name,
        "uv_channel_index": uv_channel_index,
        "slot_index": slot_index,
        "material": material_name,
        "baked_material": baked_material_name,
    }


def _collect_baked_textures(
    group: AssetGroup,
    export_root: Path,
    resolution: int,
    material_mode: str,
) -> List[dict]:
    records: List[dict] = []
    if material_mode == MATERIAL_MODE_DIRECT:
        return records
    bake_dir = export_root / "BakedTextures" / _baked_asset_dir_name(group.name)
    if not bake_dir.exists():
        return records
    material_export_names = _ensure_material_export_names(group)
    seen_materials: Set[str] = set()
    for mesh in group.meshes:
        for slot_index, slot in enumerate(mesh.material_slots):
            if not slot.material:
                continue
            if material_mode == MATERIAL_MODE_AUTO and not _material_requires_auto_bake(slot.material):
                continue
            material_key = slot.material.name
            if material_key in seen_materials:
                continue
            seen_materials.add(material_key)
            uv_layer_name = mesh.data.uv_layers.active.name if mesh.data.uv_layers.active else ""
            uv_channel_index = 0
            if uv_layer_name:
                for layer_index, uv_layer in enumerate(mesh.data.uv_layers):
                    if uv_layer.name == uv_layer_name:
                        uv_channel_index = layer_index
                        break
            material_name = material_export_names.get(slot.material.name, sanitize_asset_name(slot.material.name, f"Slot{slot_index}"))
            baked_material_name = _baked_material_name(group.name, material_name, slot_index)
            for role, role_label in BAKED_TEXTURE_ROLES:
                path = _baked_texture_path(export_root, group.name, baked_material_name, role_label)
                if not path.exists():
                    continue
                records.append(
                    _baked_texture_record(
                        export_root,
                        path,
                        role,
                        resolution,
                        slot_index,
                        material_name,
                        baked_material_name,
                        uv_layer_name,
                        uv_channel_index,
                    )
                )
    return records


def _is_static_bake_candidate(obj: bpy.types.Object) -> bool:
    if obj.type != "MESH":
        return False
    if _collision_base(obj.name) is not None:
        return False
    if _strip_lod_suffix(obj.name)[1] is not None:
        return False
    return _armature_for_mesh(obj) is None


def _active_uv_name(obj: bpy.types.Object) -> str:
    active = obj.data.uv_layers.active
    if active:
        return active.name
    layer = obj.data.uv_layers.new(name="UVMap")
    obj.data.uv_layers.active = layer
    return layer.name


def _ensure_bake_uv(context: bpy.types.Context, obj: bpy.types.Object) -> str:
    if context.scene.b2ue_uv_source == UV_SOURCE_CURRENT:
        return _active_uv_name(obj)

    uv_layer = obj.data.uv_layers.get(BAKE_UV_NAME) or obj.data.uv_layers.new(name=BAKE_UV_NAME)
    obj.data.uv_layers.active = uv_layer

    restore_selection = _preserve_selection(context)
    previous_mode = context.object.mode if context.object else "OBJECT"
    try:
        if context.object and context.object.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        context.view_layer.objects.active = obj
        bpy.ops.object.mode_set(mode="EDIT")
        bpy.ops.mesh.select_all(action="SELECT")
        kwargs = {
            "angle_limit": math.radians(float(context.scene.b2ue_smart_uv_angle_limit)),
            "island_margin": float(context.scene.b2ue_smart_uv_island_margin),
            "area_weight": float(context.scene.b2ue_smart_uv_area_weight),
            "correct_aspect": bool(context.scene.b2ue_smart_uv_correct_aspect),
            "scale_to_bounds": bool(context.scene.b2ue_smart_uv_scale_to_bounds),
        }
        try:
            bpy.ops.uv.smart_project(**kwargs)
        except TypeError:
            supported_kwargs = {
                key: value
                for key, value in kwargs.items()
                if key in {"angle_limit", "island_margin", "area_weight", "correct_aspect"}
            }
            bpy.ops.uv.smart_project(**supported_kwargs)
        bpy.ops.object.mode_set(mode="OBJECT")
    finally:
        if context.object and context.object.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        if previous_mode != "OBJECT" and context.view_layer.objects.active:
            try:
                bpy.ops.object.mode_set(mode=previous_mode)
            except Exception:
                pass
        restore_selection()
    return uv_layer.name


def _set_image_color_space(image: bpy.types.Image, role: str) -> None:
    try:
        image.colorspace_settings.name = "sRGB" if role == "base_color" else "Non-Color"
    except Exception:
        pass


def _create_bake_image(name: str, resolution: int, role: str) -> bpy.types.Image:
    image = bpy.data.images.new(name=name, width=resolution, height=resolution, alpha=True)
    image.file_format = "PNG"
    _set_image_color_space(image, role)
    return image


def _principled_input(material: bpy.types.Material, input_name: str):
    if not material or not material.use_nodes or not material.node_tree:
        return None
    for node in material.node_tree.nodes:
        if node.type == "BSDF_PRINCIPLED" and input_name in node.inputs:
            return node.inputs[input_name]
    return None


def _linked_image_node(socket) -> Optional[bpy.types.Node]:
    if not socket or not socket.is_linked:
        return None
    for link in socket.links:
        node = link.from_node
        if node.type == "TEX_IMAGE" and getattr(node, "image", None):
            return node
    return None


def _material_has_normal_detail(material: bpy.types.Material) -> bool:
    if not material or not material.use_nodes or not material.node_tree:
        return False
    for node in material.node_tree.nodes:
        name_hint = f"{node.name} {getattr(node, 'label', '')}".lower()
        if node.type in {"NORMAL_MAP", "BUMP"}:
            return True
        if node.type == "TEX_IMAGE" and ("normal" in name_hint or "bump" in name_hint):
            return True
    normal_socket = _principled_input(material, "Normal")
    return bool(normal_socket and normal_socket.is_linked)


def _material_scalar_default(material: bpy.types.Material, input_name: str, fallback: float) -> float:
    socket = _principled_input(material, input_name)
    if socket is not None:
        value = getattr(socket, "default_value", fallback)
        if isinstance(value, (float, int)):
            return float(value)
    return fallback


def _material_needs_bake(material: bpy.types.Material, role: str) -> bool:
    if role == "ao":
        return True
    if role == "normal":
        return _material_has_normal_detail(material)
    if _material_has_complex_nodes(material):
        return True
    input_map = {
        "base_color": "Base Color",
        "roughness": "Roughness",
        "metallic": "Metallic",
    }
    input_name = input_map.get(role)
    if not input_name:
        return False
    return _material_has_linked_input(material, input_name)


def _objects_need_bake(objects: Iterable[bpy.types.Object], enabled_roles: Dict[str, bool]) -> bool:
    for obj in objects:
        for slot in obj.material_slots:
            if not slot.material:
                continue
            for role, enabled in enabled_roles.items():
                if enabled and _material_needs_bake(slot.material, role):
                    return True
    return False


def _copy_linked_channel_texture(
    material: bpy.types.Material,
    input_name: str,
    target_path: Path,
) -> bool:
    socket = _principled_input(material, input_name)
    node = _linked_image_node(socket)
    if node is None:
        return False
    source = _export_image_copy(node.image, target_path.parent)
    if source and source.exists():
        if source.resolve() != target_path.resolve():
            shutil.copy2(source, target_path)
        return True
    return False


def _write_solid_texture(path: Path, resolution: int, value: float) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    clamped = max(0.0, min(1.0, float(value)))
    image = bpy.data.images.new(name=path.stem, width=resolution, height=resolution, alpha=True)
    image.file_format = "PNG"
    _set_image_color_space(image, "roughness")
    pixel_count = resolution * resolution
    pixels = array("f", [clamped, clamped, clamped, 1.0]) * pixel_count
    image.pixels.foreach_set(pixels)
    image.filepath_raw = str(path)
    image.save()
    bpy.data.images.remove(image)


def _pack_orm_texture(bake_dir: Path, resolution: int) -> bool:
    """Pack AO, Roughness and Metallic PNGs into R, G and B channels."""
    baked_material_name = bake_dir.name
    channel_paths = {
        0: bake_dir / f"T_{baked_material_name}_AO.png",
        1: bake_dir / f"T_{baked_material_name}_Roughness.png",
        2: bake_dir / f"T_{baked_material_name}_Metallic.png",
    }
    if not any(path.exists() for path in channel_paths.values()):
        return False

    try:
        import numpy as np

        pixel_count = resolution * resolution
        packed = np.empty((pixel_count, 4), dtype=np.float32)
        packed[:, 0] = 1.0
        packed[:, 1] = 0.5
        packed[:, 2] = 0.0
        packed[:, 3] = 1.0
        source_pixels = np.empty(pixel_count * 4, dtype=np.float32)
        for channel_index, source_path in channel_paths.items():
            if not source_path.exists():
                continue
            source_image = bpy.data.images.load(str(source_path), check_existing=False)
            try:
                _set_image_color_space(source_image, "orm")
                if tuple(source_image.size) != (resolution, resolution):
                    source_image.scale(resolution, resolution)
                source_image.pixels.foreach_get(source_pixels)
                packed[:, channel_index] = source_pixels[channel_index::4]
            finally:
                bpy.data.images.remove(source_image)

        target_path = bake_dir / f"T_{baked_material_name}_ORM.png"
        target_image = _create_bake_image(target_path.stem, resolution, "orm")
        try:
            target_image.filepath_raw = str(target_path)
            target_image.pixels.foreach_set(packed.reshape(-1))
            target_image.save()
        finally:
            bpy.data.images.remove(target_image)
        return target_path.exists()
    except Exception:
        return False


def _pack_task_orm_textures(context: bpy.types.Context, tasks: Iterable[BakeTask]) -> Tuple[int, List[str]]:
    if not bool(getattr(context.scene, "b2ue_pack_orm", True)):
        return 0, []
    packed_count = 0
    warnings: List[str] = []
    seen: Set[Tuple[str, int]] = set()
    for task in tasks:
        key = (str(task.target_path.parent), task.resolution)
        if key in seen:
            continue
        seen.add(key)
        try:
            if _pack_orm_texture(task.target_path.parent, task.resolution):
                packed_count += 1
        except Exception as exc:
            warnings.append(f"{task.asset_name}/{task.material_name}/ORM 合并失败：{exc}")
    return packed_count, warnings


def _ensure_default_material(obj: bpy.types.Object, asset_name: str) -> None:
    if obj.material_slots:
        return
    material = bpy.data.materials.new(name=f"M_{asset_name}")
    material.use_nodes = True
    obj.data.materials.append(material)


def _group_material_entries(group: AssetGroup) -> List[Tuple[bpy.types.Object, int, bpy.types.Material]]:
    entries: List[Tuple[bpy.types.Object, int, bpy.types.Material]] = []
    seen: Set[str] = set()
    for mesh in group.meshes:
        for slot_index, slot in enumerate(mesh.material_slots):
            material = slot.material
            if not material or material.name in seen:
                continue
            seen.add(material.name)
            entries.append((mesh, slot_index, material))
    return entries


def _objects_using_material(objects: Iterable[bpy.types.Object], material: bpy.types.Material) -> List[bpy.types.Object]:
    result: List[bpy.types.Object] = []
    for obj in objects:
        if any(slot.material == material for slot in obj.material_slots):
            result.append(obj)
    return result


def _prepare_material_targets(obj: bpy.types.Object, image: bpy.types.Image) -> List[Tuple[bpy.types.Material, bpy.types.Node]]:
    targets: List[Tuple[bpy.types.Material, bpy.types.Node]] = []
    if not obj.material_slots:
        material = bpy.data.materials.new(name=f"M_{sanitize_asset_name(obj.name)}")
        material.use_nodes = True
        obj.data.materials.append(material)
    for slot in obj.material_slots:
        material = slot.material
        if material is None:
            material = bpy.data.materials.new(name=f"M_{sanitize_asset_name(obj.name)}")
            material.use_nodes = True
            slot.material = material
        elif not material.use_nodes:
            material.use_nodes = True
        if not material.node_tree:
            continue
        node = material.node_tree.nodes.new(type="ShaderNodeTexImage")
        node.name = "B2UE_BakeTarget"
        node.label = "B2UE Bake Target"
        node.image = image
        material.node_tree.nodes.active = node
        node.select = True
        targets.append((material, node))
    return targets


def _prepare_single_material_target(material: bpy.types.Material, image: bpy.types.Image) -> List[Tuple[bpy.types.Material, bpy.types.Node]]:
    if material is None:
        return []
    if not material.use_nodes:
        material.use_nodes = True
    if not material.node_tree:
        return []
    node = material.node_tree.nodes.new(type="ShaderNodeTexImage")
    node.name = "B2UE_BakeTarget"
    node.label = "B2UE Bake Target"
    node.image = image
    material.node_tree.nodes.active = node
    node.select = True
    return [(material, node)]


def _cleanup_material_targets(targets: List[Tuple[bpy.types.Material, bpy.types.Node]]) -> None:
    for material, node in targets:
        try:
            if material.node_tree and node.name in material.node_tree.nodes:
                material.node_tree.nodes.remove(node)
        except Exception:
            pass


def _neutralize_principled_metallic(material: bpy.types.Material):
    """Temporarily remove metallic attenuation from a Diffuse Color bake."""
    if not material or not material.use_nodes or not material.node_tree:
        return lambda: None

    node_tree = material.node_tree
    records = []
    for node in node_tree.nodes:
        if node.type != "BSDF_PRINCIPLED":
            continue
        socket = node.inputs.get("Metallic")
        if socket is None:
            continue
        links = [(link.from_socket, link.to_socket) for link in list(socket.links)]
        records.append((socket, float(socket.default_value), links))
        for link in list(socket.links):
            node_tree.links.remove(link)
        socket.default_value = 0.0

    def restore() -> None:
        for socket, default_value, links in records:
            socket.default_value = default_value
            for from_socket, to_socket in links:
                try:
                    node_tree.links.new(from_socket, to_socket)
                except Exception:
                    pass

    return restore


def _bake_object_image(
    context: bpy.types.Context,
    obj: bpy.types.Object,
    material: bpy.types.Material,
    role: str,
    target_path: Path,
    resolution: int,
    bake_margin: int,
) -> bool:
    image = _create_bake_image(target_path.stem, resolution, role)
    image.filepath_raw = str(target_path)
    targets = _prepare_single_material_target(material, image)
    if not targets:
        bpy.data.images.remove(image)
        return False

    restore_selection = _preserve_selection(context)
    restore_metallic = _neutralize_principled_metallic(material) if role == "base_color" else lambda: None
    try:
        bpy.ops.object.select_all(action="DESELECT")
        obj.select_set(True)
        context.view_layer.objects.active = obj
        bake_kwargs = {"type": "DIFFUSE", "margin": bake_margin}
        if role == "base_color":
            bake_kwargs["pass_filter"] = {"COLOR"}
        elif role == "normal":
            bake_kwargs["type"] = "NORMAL"
        elif role == "ao":
            bake_kwargs["type"] = "AO"
        else:
            return False
        bpy.ops.object.bake(**bake_kwargs)
        image.save()
        return target_path.exists()
    finally:
        restore_metallic()
        restore_selection()
        _cleanup_material_targets(targets)
        if image.name in bpy.data.images:
            bpy.data.images.remove(image)


def _bake_group_material_image(
    context: bpy.types.Context,
    objects: List[bpy.types.Object],
    material: bpy.types.Material,
    role: str,
    target_path: Path,
    resolution: int,
    bake_margin: int,
) -> bool:
    if not objects:
        return False
    image = _create_bake_image(target_path.stem, resolution, role)
    image.filepath_raw = str(target_path)
    targets = _prepare_single_material_target(material, image)
    if not targets:
        bpy.data.images.remove(image)
        return False

    restore_selection = _preserve_selection(context)
    restore_metallic = _neutralize_principled_metallic(material) if role == "base_color" else lambda: None
    try:
        if context.object and context.object.mode != "OBJECT":
            bpy.ops.object.mode_set(mode="OBJECT")
        bpy.ops.object.select_all(action="DESELECT")
        for obj in objects:
            obj.select_set(True)
        context.view_layer.objects.active = objects[0]
        bake_kwargs = {"type": "DIFFUSE", "margin": bake_margin}
        if role == "base_color":
            bake_kwargs["pass_filter"] = {"COLOR"}
        elif role == "normal":
            bake_kwargs["type"] = "NORMAL"
        elif role == "ao":
            bake_kwargs["type"] = "AO"
        else:
            return False
        bpy.ops.object.bake(**bake_kwargs)
        image.save()
        return target_path.exists()
    finally:
        restore_metallic()
        restore_selection()
        _cleanup_material_targets(targets)
        if image.name in bpy.data.images:
            bpy.data.images.remove(image)


def _bake_scalar_or_texture(
    material: bpy.types.Material,
    input_name: str,
    target_path: Path,
    resolution: int,
    fallback: float,
) -> str:
    if _copy_linked_channel_texture(material, input_name, target_path):
        return "copied"
    _write_solid_texture(target_path, resolution, _material_scalar_default(material, input_name, fallback))
    return "solid"


def _preserve_render_settings(context: bpy.types.Context):
    scene = context.scene
    engine = scene.render.engine
    samples = getattr(getattr(scene, "cycles", None), "samples", None)

    def restore() -> None:
        scene.render.engine = engine
        if samples is not None and hasattr(scene, "cycles"):
            scene.cycles.samples = samples

    return restore


def _groups_have_auto_bake_materials(groups: Iterable[AssetGroup]) -> bool:
    for group in groups:
        if group.asset_type != "static_mesh":
            continue
        for material in _group_materials(group):
            if _material_requires_auto_bake(material):
                return True
    return False


def _export_bake_only_auto_required(
    context: bpy.types.Context,
    groups: Iterable[AssetGroup],
) -> Optional[bool]:
    """Return the bake scope used by one-click export, or None when no bake is needed."""
    material_mode = context.scene.b2ue_material_mode
    if material_mode == MATERIAL_MODE_FORCE_BAKE:
        return False
    if material_mode == MATERIAL_MODE_AUTO and _groups_have_auto_bake_materials(groups):
        return True
    return None


def _enabled_bake_roles(context: bpy.types.Context) -> Dict[str, bool]:
    return {
        "base_color": bool(context.scene.b2ue_bake_base_color),
        "normal": bool(context.scene.b2ue_bake_normal),
        "roughness": bool(context.scene.b2ue_bake_roughness),
        "metallic": bool(context.scene.b2ue_bake_metallic),
        "ao": bool(context.scene.b2ue_bake_ao),
    }


def _set_bake_render_settings(context: bpy.types.Context, samples: int, lines: List[str]) -> None:
    try:
        context.scene.render.engine = "CYCLES"
        if hasattr(context.scene, "cycles"):
            context.scene.cycles.samples = samples
    except Exception:
        lines.append("无法切换到 Cycles，烘焙可能失败。")


def _prepare_bake_tasks(
    context: bpy.types.Context,
    groups: Iterable[AssetGroup],
    only_auto_required: bool,
) -> Tuple[List[BakeTask], int, int, List[str]]:
    export_root = _resolve_export_root(context)
    resolution = int(context.scene.b2ue_bake_resolution)
    bake_margin = int(context.scene.b2ue_bake_pixel_margin)
    enabled_roles = _enabled_bake_roles(context)
    tasks: List[BakeTask] = []
    processed = 0
    skipped = 0
    lines: List[str] = []

    for group in groups:
        if group.asset_type != "static_mesh":
            skipped += len(group.objects)
            continue
        candidates = [obj for obj in group.meshes if _is_static_bake_candidate(obj)]
        skipped += len(group.meshes) - len(candidates)
        if not candidates:
            continue
        asset_name = group.name
        if not only_auto_required:
            for obj in candidates:
                _ensure_default_material(obj, asset_name)
        material_export_names = _ensure_material_export_names(group)

        material_entries = [
            (mesh, slot_index, material)
            for mesh, slot_index, material in _group_material_entries(group)
            if not only_auto_required or _material_requires_auto_bake(material)
        ]
        bake_candidates = {
            obj
            for _mesh, _slot_index, material in material_entries
            for obj in _objects_using_material(candidates, material)
        }
        if not bake_candidates:
            if only_auto_required:
                skipped += len(candidates)
                lines.append(f"{asset_name}: 无复杂节点材质，按直接导出处理")
            continue
        ordered_bake_candidates = [obj for obj in candidates if obj in bake_candidates]
        skipped += len(candidates) - len(ordered_bake_candidates)
        for obj in ordered_bake_candidates:
            _ensure_bake_uv(context, obj)

        for mesh, slot_index, material in material_entries:
            material_name = material_export_names.get(material.name, sanitize_asset_name(material.name, f"Slot{slot_index}"))
            baked_material_name = _baked_material_name(asset_name, material_name, slot_index)
            bake_dir = _baked_texture_dir(export_root, asset_name, baked_material_name)
            bake_dir.mkdir(parents=True, exist_ok=True)
            bake_objects = _objects_using_material(candidates, material) or [mesh]
            for role, role_label in BAKE_ROLES:
                if not enabled_roles.get(role, False):
                    continue
                if role == "normal" and not _material_has_normal_detail(material):
                    continue
                path = _baked_texture_path(export_root, asset_name, baked_material_name, role_label)
                input_name = ""
                fallback = 0.0
                if role == "roughness":
                    input_name = "Roughness"
                    fallback = 0.5
                elif role == "metallic":
                    input_name = "Metallic"
                    fallback = 0.0
                tasks.append(
                    BakeTask(
                        asset_name=asset_name,
                        material_name=material_name,
                        role=role,
                        role_label=role_label,
                        objects=list(bake_objects),
                        material=material,
                        target_path=path,
                        resolution=resolution,
                        bake_margin=bake_margin,
                        input_name=input_name,
                        fallback=fallback,
                    )
                )
        processed += len(ordered_bake_candidates)
        uv_names = collect_unique_strings(
            [obj.data.uv_layers.active.name for obj in ordered_bake_candidates if obj.data.uv_layers.active]
        )
        uv_label = ", ".join(uv_names) if uv_names else ""
        lines.append(f"{asset_name}: UV={uv_label}")

    return tasks, processed, skipped, lines


def _run_bake_task(context: bpy.types.Context, task: BakeTask) -> bool:
    if task.role in {"base_color", "normal", "ao"}:
        return _bake_group_material_image(
            context,
            task.objects,
            task.material,
            task.role,
            task.target_path,
            task.resolution,
            task.bake_margin,
        )
    if task.role in {"roughness", "metallic"}:
        _bake_scalar_or_texture(task.material, task.input_name, task.target_path, task.resolution, task.fallback)
        return task.target_path.exists()
    return False


def _bake_progress_message(state: BakeQueueState, status: str) -> str:
    total = len(state.tasks)
    done = min(state.index, total)
    lines = [
        f"{status}：{done}/{total} 张贴图，已生成 {state.generated_count} 张。",
    ]
    if state.index < total:
        task = state.tasks[state.index]
        lines.append(f"当前：{task.asset_name} / {task.material_name} / {task.role_label}")
    lines.extend(state.lines[:6])
    return "\n".join(lines)


def _finish_bake_queue(context: bpy.types.Context, state: BakeQueueState, status: str) -> None:
    global B2UE_BAKE_QUEUE
    if status == "完成":
        packed_count, pack_warnings = _pack_task_orm_textures(context, state.tasks)
        state.generated_count += packed_count
        state.lines.extend(pack_warnings)
        if packed_count:
            state.lines.append(f"已生成 {packed_count} 张 ORM 合并贴图（R=AO，G=Roughness，B=Metallic）。")
    try:
        state.restore_render()
    except Exception:
        pass
    context.scene.b2ue_bake_in_progress = False
    B2UE_BAKE_QUEUE = None
    if status == "完成" and state.export_after:
        bake_report_lines = [
            f"自动烘焙：处理 {state.processed_objects} 个对象，生成 {state.generated_count} 张贴图，跳过 {state.skipped_objects} 个对象。",
            *state.lines[:6],
        ]
        message = _export_groups_to_package(context, state.groups, bake_report_lines)
        _display_report(context, message)
        return
    message = _bake_progress_message(state, f"烘焙{status}")
    if status == "取消":
        message += "\n已取消：当前贴图完成后停止，未继续导出。"
    _display_report(context, message)


def _bake_queue_timer():
    global B2UE_BAKE_QUEUE
    state = B2UE_BAKE_QUEUE
    if state is None:
        return None
    context = bpy.context
    if getattr(context.scene, "b2ue_cancel_bake", False):
        context.scene.b2ue_cancel_bake = False
        _finish_bake_queue(context, state, "取消")
        return None
    if state.index >= len(state.tasks):
        _finish_bake_queue(context, state, "完成")
        return None
    task = state.tasks[state.index]
    _display_report(context, _bake_progress_message(state, "烘焙中"))
    try:
        if _run_bake_task(context, task):
            state.generated_count += 1
    except Exception as exc:
        state.lines.append(f"{task.asset_name}/{task.material_name}/{task.role_label} 失败：{exc}")
    state.index += 1
    _display_report(context, _bake_progress_message(state, "烘焙中"))
    return 0.2


def _start_bake_queue(
    context: bpy.types.Context,
    groups: Iterable[AssetGroup],
    only_auto_required: bool,
    export_after: bool,
) -> Tuple[bool, str]:
    global B2UE_BAKE_QUEUE
    if B2UE_BAKE_QUEUE is not None:
        return False, "已有烘焙任务正在运行。"
    groups = list(groups)
    lines: List[str] = []
    restore_render = _preserve_render_settings(context)
    _set_bake_render_settings(context, int(context.scene.b2ue_bake_samples), lines)
    tasks, processed, skipped, task_lines = _prepare_bake_tasks(context, groups, only_auto_required)
    lines.extend(task_lines)
    if not tasks:
        restore_render()
        return False, "没有需要烘焙的贴图。"
    context.scene.b2ue_cancel_bake = False
    context.scene.b2ue_bake_in_progress = True
    B2UE_BAKE_QUEUE = BakeQueueState(
        tasks=tasks,
        groups=groups,
        restore_render=restore_render,
        export_after=export_after,
        processed_objects=processed,
        skipped_objects=skipped,
        lines=lines,
    )
    _display_report(context, f"烘焙队列已开始：共 {len(tasks)} 张贴图。")
    bpy.app.timers.register(_bake_queue_timer, first_interval=0.1)
    return True, f"烘焙队列已开始：共 {len(tasks)} 张贴图。"


def _bake_asset_groups(
    context: bpy.types.Context,
    groups: Iterable[AssetGroup],
    only_auto_required: bool,
) -> Tuple[int, int, int, List[str]]:
    export_root = _resolve_export_root(context)
    resolution = int(context.scene.b2ue_bake_resolution)
    bake_margin = int(context.scene.b2ue_bake_pixel_margin)
    samples = int(context.scene.b2ue_bake_samples)
    enabled_roles = {
        "base_color": bool(context.scene.b2ue_bake_base_color),
        "normal": bool(context.scene.b2ue_bake_normal),
        "roughness": bool(context.scene.b2ue_bake_roughness),
        "metallic": bool(context.scene.b2ue_bake_metallic),
        "ao": bool(context.scene.b2ue_bake_ao),
    }
    processed = 0
    skipped = 0
    generated_count = 0
    lines: List[str] = []
    restore_render = _preserve_render_settings(context)
    try:
        try:
            context.scene.render.engine = "CYCLES"
            if hasattr(context.scene, "cycles"):
                context.scene.cycles.samples = samples
        except Exception:
            lines.append("无法切换到 Cycles，烘焙可能失败。")

        for group in groups:
            if group.asset_type != "static_mesh":
                skipped += len(group.objects)
                continue
            candidates = [obj for obj in group.meshes if _is_static_bake_candidate(obj)]
            skipped += len(group.meshes) - len(candidates)
            if not candidates:
                continue
            asset_name = group.name
            if not only_auto_required:
                for obj in candidates:
                    _ensure_default_material(obj, asset_name)
            material_export_names = _ensure_material_export_names(group)

            material_entries = [
                (mesh, slot_index, material)
                for mesh, slot_index, material in _group_material_entries(group)
                if not only_auto_required or _material_requires_auto_bake(material)
            ]
            bake_candidates = {
                obj
                for _mesh, _slot_index, material in material_entries
                for obj in _objects_using_material(candidates, material)
            }
            if not bake_candidates:
                if only_auto_required:
                    skipped += len(candidates)
                    lines.append(f"{asset_name}: 无复杂节点材质，按直接导出处理")
                continue
            ordered_bake_candidates = [obj for obj in candidates if obj in bake_candidates]
            skipped += len(candidates) - len(ordered_bake_candidates)
            for obj in ordered_bake_candidates:
                _ensure_bake_uv(context, obj)

            generated = []
            for mesh, slot_index, material in material_entries:
                material_name = material_export_names.get(material.name, sanitize_asset_name(material.name, f"Slot{slot_index}"))
                baked_material_name = _baked_material_name(asset_name, material_name, slot_index)
                bake_dir = _baked_texture_dir(export_root, asset_name, baked_material_name)
                bake_dir.mkdir(parents=True, exist_ok=True)
                slot_generated = []
                bake_objects = _objects_using_material(candidates, material) or [mesh]
                for role, role_label in BAKE_ROLES:
                    if not enabled_roles.get(role, False):
                        continue
                    path = _baked_texture_path(export_root, asset_name, baked_material_name, role_label)
                    if role in {"base_color", "normal", "ao"}:
                        if role == "normal" and not _material_has_normal_detail(material):
                            slot_generated.append("Normal(跳过)")
                            continue
                        ok = _bake_group_material_image(context, bake_objects, material, role, path, resolution, bake_margin)
                        if ok:
                            generated_count += 1
                            slot_generated.append(role_label)
                    elif role == "roughness":
                        mode = _bake_scalar_or_texture(material, "Roughness", path, resolution, 0.5)
                        generated_count += 1
                        slot_generated.append(f"{role_label}({mode})")
                    elif role == "metallic":
                        mode = _bake_scalar_or_texture(material, "Metallic", path, resolution, 0.0)
                        generated_count += 1
                        slot_generated.append(f"{role_label}({mode})")
                if bool(getattr(context.scene, "b2ue_pack_orm", True)) and _pack_orm_texture(bake_dir, resolution):
                    generated_count += 1
                    slot_generated.append("ORM(R=AO,G=Roughness,B=Metallic)")
                if slot_generated:
                    generated.append(f"Slot {slot_index} {material_name}: {len(slot_generated)} 张")
            processed += len(ordered_bake_candidates)
            uv_names = collect_unique_strings(
                [obj.data.uv_layers.active.name for obj in ordered_bake_candidates if obj.data.uv_layers.active]
            )
            uv_label = ", ".join(uv_names) if uv_names else ""
            lines.append(f"{asset_name}: UV={uv_label}; {'; '.join(generated) if generated else '未生成贴图'}")
    finally:
        restore_render()

    return processed, skipped, generated_count, lines


def bake_selected_static_meshes(context: bpy.types.Context) -> Tuple[int, int, List[str]]:
    groups = discover_asset_groups(context)
    processed, skipped, _generated_count, lines = _bake_asset_groups(
        context,
        groups,
        only_auto_required=False,
    )
    return processed, skipped, lines

    export_root = _resolve_export_root(context)
    resolution = int(context.scene.b2ue_bake_resolution)
    bake_margin = int(context.scene.b2ue_bake_pixel_margin)
    samples = int(context.scene.b2ue_bake_samples)
    enabled_roles = {
        "base_color": bool(context.scene.b2ue_bake_base_color),
        "normal": bool(context.scene.b2ue_bake_normal),
        "roughness": bool(context.scene.b2ue_bake_roughness),
        "metallic": bool(context.scene.b2ue_bake_metallic),
        "ao": bool(context.scene.b2ue_bake_ao),
    }
    processed = 0
    skipped = 0
    lines: List[str] = []

    candidates = [obj for obj in context.selected_objects if _is_static_bake_candidate(obj)]
    skipped = len(context.selected_objects) - len(candidates)
    needs_cycles = _objects_need_bake(candidates, enabled_roles)
    restore_render = _preserve_render_settings(context)
    try:
        if needs_cycles:
            try:
                context.scene.render.engine = "CYCLES"
                if hasattr(context.scene, "cycles"):
                    context.scene.cycles.samples = samples
            except Exception:
                lines.append("无法切换到 Cycles，烘焙可能失败。")
        else:
            lines.append("未发现需要 Cycles 烘焙的复杂材质，纯色/数值材质将直接写入 manifest。")

        for obj in candidates:
            asset_name = sanitize_asset_name(obj.name)
            uv_layer_name = _ensure_bake_uv(context, obj)
            generated = []
            if context.scene.b2ue_material_mode == MATERIAL_MODE_FORCE_BAKE:
                if not obj.material_slots:
                    material = bpy.data.materials.new(name=f"M_{asset_name}")
                    material.use_nodes = True
                    obj.data.materials.append(material)
                for slot_index, slot in enumerate(obj.material_slots):
                    if not slot.material:
                        continue
                    material_name = sanitize_asset_name(slot.material.name, f"Slot{slot_index}")
                    baked_material_name = _baked_material_name(asset_name, material_name, slot_index)
                    bake_dir = _baked_texture_dir(export_root, asset_name, baked_material_name)
                    bake_dir.mkdir(parents=True, exist_ok=True)
                    slot_generated = []
                    for role, role_label in BAKE_ROLES:
                        if not enabled_roles.get(role, False):
                            continue
                        if not _material_needs_bake(slot.material, role):
                            slot_generated.append(f"{role_label}(常数)")
                            continue
                        path = _baked_texture_path(export_root, asset_name, baked_material_name, role_label)
                        if role in {"base_color", "normal", "ao"}:
                            if role == "normal" and not _material_has_normal_detail(slot.material):
                                slot_generated.append("Normal(跳过)")
                                continue
                            ok = _bake_object_image(context, obj, slot.material, role, path, resolution, bake_margin)
                            if ok:
                                slot_generated.append(role_label)
                        elif role == "roughness":
                            mode = _bake_scalar_or_texture(slot.material, "Roughness", path, resolution, 0.5)
                            slot_generated.append(f"{role_label}({mode})")
                        elif role == "metallic":
                            mode = _bake_scalar_or_texture(slot.material, "Metallic", path, resolution, 0.0)
                            slot_generated.append(f"{role_label}({mode})")
                    generated.append(f"Slot {slot_index} {material_name}: {len(slot_generated)} 张")
            processed += 1
            lines.append(f"{asset_name}: UV={uv_layer_name}; {'; '.join(generated) if generated else '未生成贴图'}")
    finally:
        restore_render()

    return processed, skipped, lines


def _apply_bake_preset(scene: bpy.types.Scene, preset: str) -> None:
    if preset in {BAKE_PRESET_LOW, BAKE_PRESET_FAST}:
        scene.b2ue_bake_resolution = 1024
        scene.b2ue_bake_samples = 8
        scene.b2ue_bake_base_color = True
        scene.b2ue_bake_normal = False
        scene.b2ue_bake_roughness = False
        scene.b2ue_bake_metallic = False
        scene.b2ue_bake_ao = False
    elif preset == BAKE_PRESET_HIGH:
        scene.b2ue_bake_resolution = 4096
        scene.b2ue_bake_samples = 64
        scene.b2ue_bake_base_color = True
        scene.b2ue_bake_normal = True
        scene.b2ue_bake_roughness = True
        scene.b2ue_bake_metallic = True
        scene.b2ue_bake_ao = True
    else:
        scene.b2ue_bake_resolution = 2048
        scene.b2ue_bake_samples = 32
        scene.b2ue_bake_base_color = True
        scene.b2ue_bake_normal = True
        scene.b2ue_bake_roughness = True
        scene.b2ue_bake_metallic = True
        scene.b2ue_bake_ao = False


def _on_bake_preset_changed(self, context: bpy.types.Context) -> None:
    _apply_bake_preset(context.scene, context.scene.b2ue_bake_preset)


def _collect_materials_and_textures(
    context: bpy.types.Context,
    group: AssetGroup,
    export_root: Path,
) -> Tuple[List[dict], List[dict]]:
    materials: List[dict] = []
    textures: List[dict] = []
    seen_materials: Set[str] = set()
    copied_sources: Dict[Path, str] = {}
    material_export_names = _ensure_material_export_names(group)
    texture_dir = export_root / "Textures" / group.name
    texture_dir.mkdir(parents=True, exist_ok=True)

    for mesh in group.meshes:
        for slot_index, slot in enumerate(mesh.material_slots):
            material = slot.material
            if not material:
                continue
            material_name = material_export_names.get(material.name, sanitize_asset_name(material.name, "Material"))
            material_record = {
                "name": material_name,
                "source_name": material.name,
                "slot_index": slot_index,
                "mesh": mesh.name,
                "textures": [],
            }
            material_record.update(_material_constant_parameters(material))
            if (
                material_record.get("processing") == "complex"
                and context.scene.b2ue_material_mode == MATERIAL_MODE_AUTO
            ):
                material_record["warnings"] = ["复杂节点材质已按自动模式尝试烘焙贴图。"]
            if material_name not in seen_materials:
                materials.append(material_record)
                seen_materials.add(material_name)
            else:
                material_record = next(item for item in materials if item["name"] == material_name)

            if not material.use_nodes or not material.node_tree:
                continue
            image_nodes = [node for node in material.node_tree.nodes if node.type == "TEX_IMAGE"]
            for node in image_nodes:
                image = getattr(node, "image", None)
                if not image:
                    continue
                source = _export_image_copy(image, texture_dir)
                if not source:
                    continue
                if source not in copied_sources:
                    target_path = texture_dir / source.name
                    counter = 1
                    while target_path.exists() and target_path.resolve() != source.resolve():
                        target_path = texture_dir / f"{sanitize_asset_name(source.stem)}_{counter}{source.suffix.lower()}"
                        counter += 1
                    if source.resolve() != target_path.resolve():
                        shutil.copy2(source, target_path)
                    copied_sources[source] = relative_path(target_path, export_root)
                texture_record = {
                    "name": sanitize_asset_name(image.name, "Texture"),
                    "source": str(source),
                    "path": copied_sources[source],
                    "role": _role_from_link(node, material),
                    "material": material_name,
                }
                if texture_record not in textures:
                    textures.append(texture_record)
                if texture_record["path"] not in material_record["textures"]:
                    material_record["textures"].append(texture_record["path"])
    return materials, textures


def _collect_animations(group: AssetGroup) -> List[dict]:
    if group.asset_type != "skeletal_mesh":
        return []
    animations = []
    for action in bpy.data.actions:
        start, end = action.frame_range
        animations.append(
            {
                "name": sanitize_asset_name(action.name, "Action"),
                "source_name": action.name,
                "frame_start": int(start),
                "frame_end": int(end),
            }
        )
    return animations


def _asset_record_for_group(
    context: bpy.types.Context,
    group: AssetGroup,
    export_root: Path,
    fbx_path: Optional[Path] = None,
) -> dict:
    record = new_asset_record(group.name, group.asset_type)
    if fbx_path:
        record["fbx"] = relative_path(fbx_path, export_root)
    materials, textures = _collect_materials_and_textures(context, group, export_root)
    record["materials"] = materials
    record["textures"] = textures
    record["baked_textures"] = _collect_baked_textures(
        group,
        export_root,
        int(context.scene.b2ue_bake_resolution),
        context.scene.b2ue_material_mode,
    )
    record["lods"] = [obj.name for obj in group.lods]
    record["collisions"] = [obj.name for obj in group.collisions]
    record["animations"] = _collect_animations(group)
    record["warnings"] = _collect_group_warnings(context, group)
    record["source_objects"] = list(group.source_objects or [obj.name for obj in group.meshes])
    return record


def _blueprint_pivot_world(
    context: bpy.types.Context,
    mesh_objects: Iterable[bpy.types.Object],
) -> Vector:
    depsgraph = context.evaluated_depsgraph_get()
    points: List[Vector] = []
    for obj in mesh_objects:
        evaluated = obj.evaluated_get(depsgraph)
        points.extend(evaluated.matrix_world @ Vector(corner) for corner in evaluated.bound_box)
    if not points:
        return Vector((0.0, 0.0, 0.0))
    min_x = min(point.x for point in points)
    max_x = max(point.x for point in points)
    min_y = min(point.y for point in points)
    max_y = max(point.y for point in points)
    min_z = min(point.z for point in points)
    return Vector(((min_x + max_x) * 0.5, (min_y + max_y) * 0.5, min_z))


def _ue_transform_record(context: bpy.types.Context, relative_matrix: Matrix) -> dict:
    # Blender's -Z forward / Y up FBX export arrives in UE as X, -Y, Z.
    # Use the same basis here so Blueprint component transforms match the mesh data.
    blender_to_ue = Matrix(
        (
            (1.0, 0.0, 0.0, 0.0),
            (0.0, -1.0, 0.0, 0.0),
            (0.0, 0.0, 1.0, 0.0),
            (0.0, 0.0, 0.0, 1.0),
        )
    )
    ue_matrix = blender_to_ue @ relative_matrix @ blender_to_ue
    location, rotation, scale = ue_matrix.decompose()
    unit_scale = float(getattr(context.scene.unit_settings, "scale_length", 1.0) or 1.0)
    centimeters = unit_scale * 100.0
    rotation.normalize()
    return {
        "location": {
            "x": float(location.x * centimeters),
            "y": float(location.y * centimeters),
            "z": float(location.z * centimeters),
        },
        "rotation": {
            "x": float(rotation.x),
            "y": float(rotation.y),
            "z": float(rotation.z),
            "w": float(rotation.w),
        },
        "scale": {
            "x": float(scale.x),
            "y": float(scale.y),
            "z": float(scale.z),
        },
    }


def _topological_blueprint_objects(objects: Iterable[bpy.types.Object]) -> List[bpy.types.Object]:
    object_set = set(objects)
    ordered: List[bpy.types.Object] = []
    visiting: Set[bpy.types.Object] = set()
    visited: Set[bpy.types.Object] = set()

    def visit(obj: bpy.types.Object) -> None:
        if obj in visited:
            return
        if obj in visiting:
            return
        visiting.add(obj)
        if obj.parent in object_set:
            visit(obj.parent)
        visiting.remove(obj)
        visited.add(obj)
        ordered.append(obj)

    for obj in _sort_objects(object_set):
        visit(obj)
    return ordered


def _blueprint_record_for_definition(
    context: bpy.types.Context,
    definition: BlueprintGroupDefinition,
    groups: List[AssetGroup],
) -> Optional[dict]:
    source_to_group = {
        group.blueprint_source_object: group
        for group in groups
        if group.blueprint_source_object
        and (not group.blueprint_group_name or group.blueprint_group_name == definition.name)
    }
    definition_set = set(definition.objects)
    selected_empties = [obj for obj in definition.objects if obj.type == "EMPTY"]
    source_meshes = [
        context.scene.objects[name]
        for name in source_to_group
        if name in context.scene.objects and context.scene.objects[name] in definition_set
    ]
    component_objects = _topological_blueprint_objects(selected_empties + source_meshes)
    if not source_meshes:
        return None

    root_matrix = definition.root_matrix
    used_component_names: Set[str] = set()
    component_names: Dict[bpy.types.Object, str] = {}
    for obj in component_objects:
        base_name = sanitize_asset_name(obj.name, "Component")
        component_name = base_name
        suffix = 2
        while component_name in used_component_names:
            component_name = sanitize_asset_name(f"{base_name}_{suffix}", f"Component_{suffix}")
            suffix += 1
        used_component_names.add(component_name)
        component_names[obj] = component_name

    components = []
    warnings: List[str] = []
    component_set = set(component_objects)
    for obj in component_objects:
        parent = obj.parent if obj.parent in component_set else None
        parent_matrix = parent.matrix_world if parent else root_matrix
        relative_matrix = parent_matrix.inverted_safe() @ obj.matrix_world
        group = source_to_group.get(obj.name)
        components.append(
            {
                "component_name": component_names[obj],
                "component_type": "static_mesh" if group else "scene",
                "source_object": obj.name,
                "asset_name": group.name if group else "",
                "parent_component": component_names.get(parent, ""),
                "relative_transform": _ue_transform_record(context, relative_matrix),
            }
        )
        if any(value < 0.0 for value in obj.scale):
            warnings.append(f"{obj.name}: 使用了负缩放，UE 中可能需要检查法线和碰撞方向。")

    pivot_transform = _ue_transform_record(context, root_matrix)
    return {
        "name": definition.name,
        "asset_name": sanitize_asset_name(f"BP_{definition.name}", "BP_B2UE"),
        "pivot_mode": definition.pivot_mode,
        "pivot_world": pivot_transform["location"],
        "pivot_world_transform": pivot_transform,
        "source_group": definition.source_name,
        "source_objects": [obj.name for obj in component_objects],
        "components": components,
        "warnings": warnings,
    }


def _assembly_blueprint_record(
    context: bpy.types.Context,
    assembly_name: str,
    child_blueprints: List[dict],
) -> dict:
    components = []
    used_names: Set[str] = set()
    for blueprint in child_blueprints:
        component_name = _unique_blueprint_name(
            blueprint.get("asset_name") or blueprint.get("name") or "ChildBlueprint",
            used_names,
            "ChildBlueprint",
        )
        components.append(
            {
                "component_name": component_name,
                "component_type": "child_actor",
                "source_object": blueprint.get("source_group") or blueprint.get("name") or "",
                "asset_name": blueprint.get("asset_name") or "",
                "parent_component": "",
                "relative_transform": blueprint.get("pivot_world_transform")
                or _ue_transform_record(context, Matrix.Identity(4)),
            }
        )
    identity = _ue_transform_record(context, Matrix.Identity(4))
    return {
        "name": assembly_name,
        "asset_name": sanitize_asset_name(f"BP_{assembly_name}", "BP_B2UE_Assembly"),
        "pivot_mode": "world_origin",
        "pivot_world": identity["location"],
        "pivot_world_transform": identity,
        "source_group": "SceneAssembly",
        "source_objects": [blueprint.get("source_group") or blueprint.get("name") for blueprint in child_blueprints],
        "components": components,
        "warnings": [],
        "is_assembly": True,
        "assembly_level": 1,
    }


def _bp_collection_blueprint_records(
    context: bpy.types.Context,
    groups: List[AssetGroup],
) -> List[dict]:
    plan = _bp_collection_plan(context)
    definition_by_collection = {item.collection: item for item in plan.definitions}
    source_to_group = {
        (group.blueprint_group_name, group.blueprint_source_object): group
        for group in groups
        if group.blueprint_group_name and group.blueprint_source_object
    }
    records: List[dict] = []
    for definition in plan.definitions:
        collection_name = definition.collection.name
        root_matrix = definition.root_matrix
        instance_set = set(definition.instance_objects)
        ordinary_empties = [
            obj
            for obj in definition.objects
            if obj.type == "EMPTY"
            and obj not in instance_set
            and obj.name.lower() != "b2ue_pivot"
        ]
        source_meshes = [
            obj
            for obj in definition.objects
            if (collection_name, obj.name) in source_to_group
        ]
        component_objects = _topological_blueprint_objects(
            ordinary_empties + source_meshes + definition.instance_objects
        )
        used_names: Set[str] = set()
        component_names: Dict[bpy.types.Object, str] = {}
        for obj in component_objects:
            component_names[obj] = _unique_blueprint_name(
                obj.name,
                used_names,
                "Component",
            )

        components: List[dict] = []
        warnings: List[str] = []
        component_set = set(component_objects)
        for obj in component_objects:
            parent = obj.parent if obj.parent in component_set else None
            parent_matrix = parent.matrix_world if parent else root_matrix
            group = source_to_group.get((collection_name, obj.name))
            if obj in instance_set:
                target_collection = obj.instance_collection
                target = definition_by_collection[target_collection]
                offset = Matrix.Translation(-Vector(target_collection.instance_offset))
                child_world = obj.matrix_world @ offset @ target.root_matrix
                component_type = "child_actor"
                asset_name = target.asset_name
                relative_matrix = parent_matrix.inverted_safe() @ child_world
            else:
                component_type = "static_mesh" if group else "scene"
                asset_name = group.name if group else ""
                relative_matrix = parent_matrix.inverted_safe() @ obj.matrix_world
            component = {
                "component_name": component_names[obj],
                "component_type": component_type,
                "source_object": obj.name,
                "asset_name": asset_name,
                "parent_component": component_names.get(parent, ""),
                "relative_transform": _ue_transform_record(context, relative_matrix),
            }
            if obj in instance_set:
                component.update(
                    {
                        "instance_source": obj.name,
                        "instance_collection": obj.instance_collection.name,
                        "collection_source": obj.instance_collection.name,
                    }
                )
            components.append(component)
            if any(value < 0.0 for value in obj.scale):
                warnings.append(f"{obj.name}: 使用了负缩放，UE 中可能需要检查法线和碰撞方向。")

        for child_collection in definition.nested_collections:
            child = definition_by_collection[child_collection]
            component_name = _unique_blueprint_name(
                child.asset_name,
                used_names,
                "ChildBlueprint",
            )
            components.append(
                {
                    "component_name": component_name,
                    "component_type": "child_actor",
                    "source_object": child_collection.name,
                    "asset_name": child.asset_name,
                    "parent_component": "",
                    "relative_transform": _ue_transform_record(
                        context,
                        root_matrix.inverted_safe() @ child.root_matrix,
                    ),
                    "collection_source": child_collection.name,
                    "nested_collection": True,
                }
            )

        for reuse_group in definition.reuse_groups:
            target = definition_by_collection[reuse_group.collection]
            for member in reuse_group.members:
                component_name = _unique_blueprint_name(
                    member.name,
                    used_names,
                    "ReusableChild",
                )
                child_world, _pivot_mode = _reuse_member_pivot_matrix(reuse_group, member)
                components.append(
                    {
                        "component_name": component_name,
                        "component_type": "child_actor",
                        "source_object": member.name,
                        "asset_name": target.asset_name,
                        "parent_component": "",
                        "relative_transform": _ue_transform_record(
                            context,
                            root_matrix.inverted_safe() @ child_world,
                        ),
                        "collection_source": reuse_group.collection.name,
                        "reuse_group": reuse_group.collection.name,
                        "reuse_representative": reuse_group.representative.name,
                    }
                )
                if any(value < 0.0 for value in member.scale):
                    warnings.append(f"{member.name}: 使用了负缩放，UE 中可能需要检查法线和碰撞方向。")

        pivot_transform = _ue_transform_record(context, root_matrix)
        records.append(
            {
                "name": definition.asset_name[3:] if definition.asset_name.lower().startswith("bp_") else definition.asset_name,
                "asset_name": definition.asset_name,
                "source_collection": collection_name,
                "collection_source": collection_name,
                "pivot_mode": definition.pivot_mode,
                "pivot_world": pivot_transform["location"],
                "pivot_world_transform": pivot_transform,
                "source_group": collection_name,
                "source_objects": [obj.name for obj in component_objects]
                + [
                    member.name
                    for reuse_group in definition.reuse_groups
                    for member in reuse_group.members
                ],
                "components": components,
                "child_actor_instances": [
                    {
                        "source_object": component["source_object"],
                        "target_blueprint": component["asset_name"],
                        "target_collection": component.get("collection_source", ""),
                    }
                    for component in components
                    if component.get("component_type") == "child_actor"
                ],
                "dependencies": list(definition.dependency_names),
                "dependency_depth": definition.dependency_depth,
                "export_root": definition.asset_name in plan.roots,
                "is_assembly": bool(definition.dependency_names),
                "assembly_level": definition.dependency_depth,
                "warnings": warnings,
                "source_kind": "editable_reuse_group" if definition.reuse_source else "bp_collection",
                "reuse_group": (
                    {
                        "source_collection": definition.reuse_source.collection.name,
                        "representative_root": definition.reuse_source.representative.name,
                        "member_roots": [item.name for item in definition.reuse_source.members],
                    }
                    if definition.reuse_source
                    else None
                ),
            }
        )
    return records


def _blueprint_records(context: bpy.types.Context, groups: List[AssetGroup]) -> List[dict]:
    mode = context.scene.b2ue_static_grouping_mode
    if mode == STATIC_GROUPING_BLUEPRINT:
        assembly_name = _combined_asset_name(context)
        source_to_group = {
            group.blueprint_source_object: group
            for group in groups
            if group.blueprint_source_object
        }
        source_meshes = [
            context.scene.objects[name]
            for name in source_to_group
            if name in context.scene.objects
        ]
        objects = [obj for obj in context.selected_objects if obj.type == "EMPTY"] + source_meshes
        root_matrix = Matrix.Translation(_blueprint_pivot_world(context, source_meshes))
        definition = BlueprintGroupDefinition(
            assembly_name,
            collect_unique_objects(objects),
            root_matrix,
            "bounds_bottom_center",
            "SelectedObjects",
        )
        record = _blueprint_record_for_definition(context, definition, groups)
        return [record] if record else []

    if mode == STATIC_GROUPING_BP_COLLECTION:
        return _bp_collection_blueprint_records(context, groups)

    if mode != STATIC_GROUPING_MULTI_BLUEPRINT:
        return []

    records = []
    definitions = _multi_blueprint_definitions(context)
    for definition in definitions:
        record = _blueprint_record_for_definition(context, definition, groups)
        if record:
            records.append(record)
    if records:
        records.append(_assembly_blueprint_record(context, _combined_asset_name(context), records))
    return records


def _export_feedback_lines(context: bpy.types.Context, assets: List[dict]) -> List[str]:
    lines: List[str] = []
    if context.scene.b2ue_material_mode == MATERIAL_MODE_AUTO:
        counts = {"constant": 0, "texture": 0, "complex": 0}
        complex_materials: List[str] = []
        for asset in assets:
            for material in asset.get("materials", []):
                processing = material.get("processing") or ("complex" if material.get("complex_nodes") else "constant")
                if processing not in counts:
                    processing = "constant"
                counts[processing] += 1
                if processing == "complex":
                    complex_materials.append(material.get("source_name") or material.get("name") or "Material")
        total = sum(counts.values())
        if total:
            parts = [
                f"{MATERIAL_PROCESSING_LABELS[key]} {counts[key]} 个"
                for key in ("constant", "texture", "complex")
            ]
            lines.append("材质自动识别：" + "，".join(parts))
        if complex_materials:
            names = ", ".join(sorted(collect_unique_strings(complex_materials))[:8])
            lines.append("复杂节点已按自动模式尝试烘焙：" + names)

    warning_lines: List[str] = []
    for asset in assets:
        for warning in asset.get("warnings", [])[:4]:
            warning_lines.append(warning)
        for material in asset.get("materials", []):
            for warning in material.get("warnings", [])[:2]:
                name = material.get("source_name") or material.get("name") or "Material"
                warning_lines.append(f"{name}: {warning}")
    if warning_lines:
        lines.append("提示：")
        lines.extend(f"· {warning}" for warning in collect_unique_strings(warning_lines)[:8])
    return lines


def _blueprint_export_message(context: bpy.types.Context, manifest: dict, manifest_path: Path) -> str:
    mode = context.scene.b2ue_static_grouping_mode
    if mode == STATIC_GROUPING_BLUEPRINT:
        component_count = len((manifest.get("blueprints") or [{}])[0].get("components", []))
        return f"导出完成：1 个蓝图，包含 {component_count} 个组件\n{manifest_path}"
    if mode == STATIC_GROUPING_BP_COLLECTION:
        blueprints = manifest.get("blueprints") or []
        instance_count = sum(
            1
            for blueprint in blueprints
            for component in blueprint.get("components") or []
            if component.get("component_type") == "child_actor"
        )
        return f"导出完成：{len(blueprints)} 个 BP Collection 蓝图，{instance_count} 个 Child Actor\n{manifest_path}"
    if mode == STATIC_GROUPING_MULTI_BLUEPRINT:
        blueprint_count = len(manifest.get("blueprints") or [])
        child_count = max(0, blueprint_count - 1)
        return f"导出完成：{child_count} 个子蓝图 + 1 个总装蓝图\n{manifest_path}"
    return ""


def _preserve_selection(context: bpy.types.Context):
    selected = list(context.selected_objects)
    active = context.view_layer.objects.active

    def restore() -> None:
        bpy.ops.object.select_all(action="DESELECT")
        view_layer_objects = _view_layer_object_set(context)
        for obj in selected:
            if obj in view_layer_objects:
                obj.select_set(True)
        if active and active in view_layer_objects:
            context.view_layer.objects.active = active

    return restore


def _export_group_to_fbx(context: bpy.types.Context, group: AssetGroup, export_root: Path) -> Path:
    mesh_dir = export_root / "Meshes"
    mesh_dir.mkdir(parents=True, exist_ok=True)
    fbx_path = mesh_dir / f"{group.name}.fbx"
    restore_selection = _preserve_selection(context)
    material_export_names = _ensure_material_export_names(group)
    renamed_materials: List[Tuple[bpy.types.Material, str]] = []
    original_matrices: Dict[bpy.types.Object, Matrix] = {}
    view_layer_objects = _view_layer_object_set(context)
    export_objects = [obj for obj in group.objects if obj in view_layer_objects]
    export_meshes = [obj for obj in group.meshes if obj in view_layer_objects]
    export_armature = group.armature if group.armature in view_layer_objects else None
    if not export_meshes:
        raise RuntimeError(f"{group.name}: 没有位于当前 ViewLayer 的可导出网格。")
    try:
        for material in _group_materials(group):
            export_name = material_export_names.get(material.name)
            if export_name and material.name != export_name:
                renamed_materials.append((material, material.name))
                material.name = export_name
        if group.export_local_space and export_meshes:
            original_matrices = {obj: obj.matrix_world.copy() for obj in export_objects}
            primary_matrix_inverse = export_meshes[0].matrix_world.inverted_safe()
            local_matrices = {
                obj: primary_matrix_inverse @ original_matrices[obj]
                for obj in export_objects
            }
            export_meshes[0].matrix_world = local_matrices[export_meshes[0]]
            for obj in export_objects:
                if obj != export_meshes[0]:
                    obj.matrix_world = local_matrices[obj]
            context.view_layer.update()
        bpy.ops.object.select_all(action="DESELECT")
        for obj in export_objects:
            obj.select_set(True)
        context.view_layer.objects.active = export_armature or export_meshes[0]
        use_anim = group.asset_type == "skeletal_mesh" and bool(bpy.data.actions)
        bpy.ops.export_scene.fbx(
            filepath=str(fbx_path),
            use_selection=True,
            object_types={"ARMATURE", "MESH"},
            apply_scale_options="FBX_SCALE_ALL",
            axis_forward="-Z",
            axis_up="Y",
            add_leaf_bones=False,
            bake_anim=use_anim,
            bake_anim_use_all_actions=use_anim,
            bake_anim_use_nla_strips=use_anim,
            use_mesh_modifiers=True,
            mesh_smooth_type="FACE",
            use_tspace=True,
            path_mode="COPY",
            embed_textures=False,
        )
    finally:
        if original_matrices:
            export_meshes[0].matrix_world = original_matrices[export_meshes[0]]
            for obj in export_objects:
                if obj != export_meshes[0]:
                    obj.matrix_world = original_matrices[obj]
            context.view_layer.update()
        for material, original_name in reversed(renamed_materials):
            material.name = original_name
        restore_selection()
    return fbx_path


def _export_groups_to_package(
    context: bpy.types.Context,
    groups: List[AssetGroup],
    bake_report_lines: Optional[List[str]] = None,
) -> str:
    export_root = _resolve_export_root(context)
    export_root.mkdir(parents=True, exist_ok=True)
    assets = []
    for group in groups:
        fbx_path = _export_group_to_fbx(context, group, export_root)
        assets.append(_asset_record_for_group(context, group, export_root, fbx_path))

    manifest_path = export_root / "manifest.json"
    source_blend = bpy.data.filepath or ""
    manifest = write_manifest(
        manifest_path,
        source_blend,
        str(export_root),
        context.scene.b2ue_unreal_destination,
        assets,
        _blueprint_records(context, groups),
    )
    blueprint_message = _blueprint_export_message(context, manifest, manifest_path)
    if blueprint_message:
        message = blueprint_message
    elif context.scene.b2ue_static_grouping_mode == STATIC_GROUPING_COMBINED and len(manifest["assets"]) == 1:
        object_count = len(groups[0].meshes)
        message = f"导出完成：1 个组合资产，包含 {object_count} 个对象\n{manifest_path}"
    else:
        message = f"导出完成：{len(manifest['assets'])} 个资产\n{manifest_path}"
    feedback_lines = _export_feedback_lines(context, manifest["assets"])
    if feedback_lines:
        message = message + "\n" + "\n".join(feedback_lines)
    if bake_report_lines:
        message = message + "\n" + "\n".join(bake_report_lines)
    return message


class B2UE_OT_bake_selected_assets(bpy.types.Operator):
    bl_idname = "b2ue.bake_selected_assets"
    bl_label = "展UV并烘焙选中对象"
    bl_description = "对选中的静态网格执行 Smart UV Project 并生成基础 PBR 烘焙贴图"

    def execute(self, context: bpy.types.Context):
        if context.scene.b2ue_material_mode != MATERIAL_MODE_FORCE_BAKE:
            message = "当前材质处理模式不会执行烘焙。需要烘焙复杂节点时，请切换到“强制烘焙”。"
            _display_report(context, message)
            self.report({"WARNING"}, message)
            return {"CANCELLED"}
        if not context.selected_objects:
            self.report({"WARNING"}, "请先选择要处理的静态网格对象。")
            return {"CANCELLED"}

        try:
            groups = discover_asset_groups(context)
        except B2UECollectionError as exc:
            message = f"BP Collection 检查失败：{exc}"
            _display_report(context, message)
            self.report({"ERROR"}, message)
            return {"CANCELLED"}
        if context.scene.b2ue_low_stutter_bake:
            started, message = _start_bake_queue(
                context,
                groups,
                only_auto_required=False,
                export_after=False,
            )
            if not started:
                _display_report(context, message)
                self.report({"WARNING"}, message)
                return {"CANCELLED"}
            self.report({"INFO"}, message)
            return {"FINISHED"}

        try:
            processed, skipped, lines = bake_selected_static_meshes(context)
        except Exception as exc:
            message = f"烘焙失败：{exc}"
            _display_report(context, message)
            self.report({"ERROR"}, message)
            return {"CANCELLED"}

        message_lines = [
            f"烘焙完成：处理 {processed} 个对象，跳过 {skipped} 个对象。",
            *lines,
        ]
        message = "\n".join(message_lines)
        _display_report(context, message)
        self.report({"INFO"}, f"烘焙完成：处理 {processed} 个对象。")
        return {"FINISHED"}


class B2UE_OT_cancel_bake(bpy.types.Operator):
    bl_idname = "b2ue.cancel_bake"
    bl_label = "取消烘焙"
    bl_description = "当前贴图完成后停止后续烘焙任务"

    def execute(self, context: bpy.types.Context):
        if B2UE_BAKE_QUEUE is None:
            message = "当前没有正在运行的烘焙任务。"
            _display_report(context, message)
            self.report({"WARNING"}, message)
            return {"CANCELLED"}
        context.scene.b2ue_cancel_bake = True
        message = "已请求取消烘焙，当前贴图完成后会停止。"
        _display_report(context, message)
        self.report({"INFO"}, message)
        return {"FINISHED"}


class B2UE_OT_validate_assets(bpy.types.Operator):
    bl_idname = "b2ue.validate_assets"
    bl_label = "检查资产"
    bl_description = "检查当前范围内的 UE 导出资产"

    def execute(self, context: bpy.types.Context):
        name_error = _combined_asset_name_error(context) if _requires_group_name(context) else ""
        if name_error:
            message = name_error
            self.report({"WARNING"}, message)
            _display_report(context, message)
            return {"CANCELLED"}

        try:
            groups = discover_asset_groups(context)
        except B2UECollectionError as exc:
            message = f"BP Collection 检查失败：{exc}"
            _display_report(context, message)
            self.report({"ERROR"}, message)
            return {"CANCELLED"}
        if not groups:
            self.report({"WARNING"}, "未发现可导出的 Mesh 或 Armature。")
            _display_report(context, "未发现可导出的资产。")
            return {"CANCELLED"}

        lines = [f"发现 {len(groups)} 个资产："]
        warning_count = 0
        for group in groups:
            group.warnings = _collect_group_warnings(context, group)
            warning_count += len(group.warnings)
            lines.append(f"- {group.name} ({group.asset_type})：{len(group.warnings)} 条提示")
            for warning in group.warnings[:5]:
                lines.append(f"  · {warning}")
            if len(group.warnings) > 5:
                lines.append("  · ...")
        message = "\n".join(lines)
        _display_report(context, message)
        self.report({"INFO"}, f"检查完成：{len(groups)} 个资产，{warning_count} 条提示。")
        return {"FINISHED"}


class B2UE_OT_export_package(bpy.types.Operator):
    bl_idname = "b2ue.export_package"
    bl_label = "导出 UE 包"
    bl_description = "导出 FBX、复制贴图并生成 manifest.json"

    auto_bake_uv_source: EnumProperty(
        name="UV来源",
        description="自动烘焙时使用当前 UV 或生成 B2UE 烘焙 UV",
        items=(
            (UV_SOURCE_CURRENT, "使用当前UV", "不重新展开，直接使用当前激活 UV"),
            (UV_SOURCE_GENERATE, "生成B2UE烘焙UV", "调用 Smart UV Project 生成 B2UE_BakeUV"),
        ),
        default=UV_SOURCE_CURRENT,
    )
    auto_bake_confirmed: BoolProperty(default=False, options={"HIDDEN"})

    def invoke(self, context: bpy.types.Context, event):
        name_error = _combined_asset_name_error(context) if _requires_group_name(context) else ""
        if name_error:
            message = name_error
            self.report({"WARNING"}, message)
            _display_report(context, message)
            return {"CANCELLED"}
        try:
            groups = discover_asset_groups(context)
        except B2UECollectionError as exc:
            message = f"BP Collection 检查失败：{exc}"
            _display_report(context, message)
            self.report({"ERROR"}, message)
            return {"CANCELLED"}
        if (
            context.scene.b2ue_material_mode == MATERIAL_MODE_AUTO
            and _groups_have_auto_bake_materials(groups)
        ):
            self.auto_bake_uv_source = context.scene.b2ue_uv_source
            self.auto_bake_confirmed = True
            return context.window_manager.invoke_props_dialog(self, width=460)
        return self.execute(context)

    def draw(self, context: bpy.types.Context) -> None:
        layout = self.layout
        layout.label(text="检测到复杂节点材质，只烘焙相关对象和材质槽。")
        layout.prop(self, "auto_bake_uv_source", text="UV来源")
        layout.label(text="贴图尺寸、采样数和扩边使用面板当前设置。")

    def execute(self, context: bpy.types.Context):
        name_error = _combined_asset_name_error(context) if _requires_group_name(context) else ""
        if name_error:
            message = name_error
            self.report({"WARNING"}, message)
            _display_report(context, message)
            return {"CANCELLED"}

        try:
            groups = discover_asset_groups(context)
        except B2UECollectionError as exc:
            message = f"BP Collection 检查失败：{exc}"
            _display_report(context, message)
            self.report({"ERROR"}, message)
            return {"CANCELLED"}
        if not groups:
            self.report({"WARNING"}, "未发现可导出的 Mesh 或 Armature。")
            return {"CANCELLED"}

        export_root = _resolve_export_root(context)
        export_root.mkdir(parents=True, exist_ok=True)
        bake_report_lines: List[str] = []
        bake_scope = _export_bake_only_auto_required(context, groups)
        should_bake = bake_scope is not None
        only_auto_required = bool(bake_scope)
        if should_bake:
            previous_uv_source = context.scene.b2ue_uv_source
            if only_auto_required:
                context.scene.b2ue_uv_source = (
                    self.auto_bake_uv_source
                    if self.auto_bake_confirmed
                    else previous_uv_source
                )
            if context.scene.b2ue_low_stutter_bake:
                try:
                    started, message = _start_bake_queue(
                        context,
                        groups,
                        only_auto_required=only_auto_required,
                        export_after=True,
                    )
                finally:
                    context.scene.b2ue_uv_source = previous_uv_source
                if not started:
                    _display_report(context, message)
                    self.report({"WARNING"}, message)
                    return {"CANCELLED"}
                self.report({"INFO"}, message)
                return {"FINISHED"}
            else:
                try:
                    processed, skipped, generated_count, bake_lines = _bake_asset_groups(
                        context,
                        groups,
                        only_auto_required=only_auto_required,
                    )
                finally:
                    context.scene.b2ue_uv_source = previous_uv_source
                bake_report_lines = [
                    f"材质烘焙：处理 {processed} 个对象，生成 {generated_count} 张贴图，跳过 {skipped} 个对象。",
                    *bake_lines[:6],
                ]
        message = _export_groups_to_package(context, groups, bake_report_lines)
        _display_report(context, message)
        self.report({"INFO"}, message)
        return {"FINISHED"}

        if should_bake:
            previous_uv_source = context.scene.b2ue_uv_source
            context.scene.b2ue_uv_source = self.auto_bake_uv_source if self.auto_bake_confirmed else previous_uv_source
            try:
                processed, skipped, generated_count, bake_lines = _bake_asset_groups(
                    context,
                    groups,
                    only_auto_required=only_auto_required,
                )
            finally:
                context.scene.b2ue_uv_source = previous_uv_source
            bake_report_lines = [
                f"材质烘焙：处理 {processed} 个对象，生成 {generated_count} 张贴图，跳过 {skipped} 个对象。",
                *bake_lines[:6],
            ]
        assets = []
        for group in groups:
            fbx_path = _export_group_to_fbx(context, group, export_root)
            assets.append(_asset_record_for_group(context, group, export_root, fbx_path))

        manifest_path = export_root / "manifest.json"
        source_blend = bpy.data.filepath or ""
        manifest = write_manifest(
            manifest_path,
            source_blend,
            str(export_root),
            context.scene.b2ue_unreal_destination,
            assets,
            _blueprint_records(context, groups),
        )
        blueprint_message = _blueprint_export_message(context, manifest, manifest_path)
        if blueprint_message:
            message = blueprint_message
        elif context.scene.b2ue_static_grouping_mode == STATIC_GROUPING_COMBINED and len(manifest["assets"]) == 1:
            object_count = len(groups[0].meshes)
            message = f"导出完成：1 个组合资产，包含 {object_count} 个对象\n{manifest_path}"
        else:
            message = f"导出完成：{len(manifest['assets'])} 个资产\n{manifest_path}"
        feedback_lines = _export_feedback_lines(context, manifest["assets"])
        if feedback_lines:
            message = message + "\n" + "\n".join(feedback_lines)
        if bake_report_lines:
            message = message + "\n" + "\n".join(bake_report_lines)
        _display_report(context, message)
        self.report({"INFO"}, message)
        return {"FINISHED"}


class B2UE_OT_open_export_folder(bpy.types.Operator):
    bl_idname = "b2ue.open_export_folder"
    bl_label = "打开输出目录"
    bl_description = "在文件管理器中打开当前导出目录"

    def execute(self, context: bpy.types.Context):
        export_root = _resolve_export_root(context)
        export_root.mkdir(parents=True, exist_ok=True)
        bpy.ops.wm.path_open(filepath=str(export_root))
        return {"FINISHED"}


def _repeat_normalized_name(name: str) -> str:
    value = re.sub(r"\d+", "#", name or "")
    return re.sub(r"[._\- ]+", "_", value).strip("_").lower()


def _signature_value(value):
    if isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return round(value, 6)
    if hasattr(value, "__len__") and not isinstance(value, (str, bytes)):
        try:
            return tuple(round(float(item), 6) for item in value)
        except (TypeError, ValueError):
            return None
    if isinstance(value, bpy.types.ID):
        return (value.__class__.__name__, _repeat_normalized_name(value.name))
    return None


def _modifier_signature(modifier) -> tuple:
    values = []
    for prop in modifier.bl_rna.properties:
        identifier = prop.identifier
        if identifier in {"rna_type", "name", "type"} or prop.is_readonly:
            continue
        try:
            value = _signature_value(getattr(modifier, identifier))
        except Exception:
            continue
        if value is not None:
            values.append((identifier, value))
    return (modifier.type, tuple(values))


def _animation_problem(owner, label: str) -> str:
    animation_data = getattr(owner, "animation_data", None)
    if animation_data is None:
        return ""
    if getattr(animation_data, "action", None):
        return f"{label} 含动画 Action"
    if list(getattr(animation_data, "drivers", []) or []):
        return f"{label} 含驱动器"
    if list(getattr(animation_data, "nla_tracks", []) or []):
        return f"{label} 含 NLA 动画"
    return ""


def _repeat_hierarchy_problem(root: bpy.types.Object) -> str:
    for obj in _object_descendants(root):
        if obj.type not in {"MESH", "EMPTY"}:
            return f"{obj.name} 类型为 {obj.type}，第一版只支持静态 Mesh/Empty"
        if obj.type == "EMPTY" and getattr(obj, "instance_type", "NONE") == "COLLECTION":
            return f"{obj.name} 已经是 Collection Instance"
        problem = _animation_problem(obj, obj.name)
        if problem:
            return problem
        if obj.constraints:
            return f"{obj.name} 含约束"
        if obj.type == "MESH":
            if getattr(obj.data, "shape_keys", None):
                return f"{obj.name} 含形态键"
            problem = _animation_problem(obj.data, obj.data.name)
            if problem:
                return problem
            if any(modifier.type == "ARMATURE" for modifier in obj.modifiers):
                return f"{obj.name} 含骨骼修改器"
    return ""


def _repeat_structure_signature(root: bpy.types.Object) -> tuple:
    def walk(obj: bpy.types.Object, is_root: bool = False) -> tuple:
        if is_root:
            transform = ("root_instance_transform_ignored",)
        else:
            location, rotation, scale = obj.matrix_local.decompose()
            transform = (
                "local_trs",
                tuple(round(round(float(value) / 0.05) * 0.05, 4) for value in location),
                tuple(round(float(value), 3) for row in rotation.to_matrix() for value in row),
                tuple(round(float(value), 4) for value in scale),
            )
        mesh_signature = _mesh_data_signature(obj)
        modifiers = tuple(_modifier_signature(modifier) for modifier in obj.modifiers)
        child_signatures = [walk(child) for child in obj.children]
        child_signatures.sort(key=repr)
        return (
            obj.type,
            transform,
            mesh_signature,
            modifiers,
            tuple(_repeat_normalized_name(slot.name) for slot in obj.material_slots),
            tuple(child_signatures),
        )

    return walk(root, True)


def _default_prototype_name(names: List[str]) -> str:
    prefixes = []
    for name in names:
        match = re.search(r"\d+", name)
        prefixes.append((name[: match.start()] if match else name).rstrip("._- "))
    if prefixes:
        common = prefixes[0]
        for value in prefixes[1:]:
            limit = min(len(common), len(value))
            index = 0
            while index < limit and common[index].lower() == value[index].lower():
                index += 1
            common = common[:index]
        common = common.rstrip("._- ")
        if common:
            return sanitize_asset_name(common, "Prototype")
    return sanitize_asset_name(names[0] if names else "Prototype", "Prototype")


class B2UERepeatGroupItem(bpy.types.PropertyGroup):
    prototype_name: StringProperty(name="原型名称", default="Prototype")
    representative: StringProperty(name="代表物体", default="")
    members: StringProperty(name="成员", default="", options={"HIDDEN"})
    signature: StringProperty(name="结构签名", default="", options={"HIDDEN"})
    count: IntProperty(name="数量", default=0)


class B2UE_OT_analyze_repeated_objects(bpy.types.Operator):
    bl_idname = "b2ue.analyze_repeated_objects"
    bl_label = "分析重复物体"
    bl_description = "按静态层级、局部变换、网格、材质槽和修改器分析选中的顶层层级"

    def execute(self, context: bpy.types.Context):
        scene = context.scene
        scene.b2ue_repeat_groups.clear()
        selected = set(context.selected_objects)
        roots = _sort_objects(obj for obj in selected if obj.parent not in selected)
        if len(roots) < 2:
            message = "请至少选择两个顶层 Mesh/Empty 层级。"
            _display_report(context, message)
            self.report({"WARNING"}, message)
            return {"CANCELLED"}
        grouped: Dict[tuple, List[bpy.types.Object]] = {}
        incompatible: List[str] = []
        for root in roots:
            problem = _repeat_hierarchy_problem(root)
            if problem:
                incompatible.append(f"{root.name}: {problem}")
                continue
            signature = _repeat_structure_signature(root)
            grouped.setdefault(signature, []).append(root)
        repeated = [members for members in grouped.values() if len(members) >= 2]
        repeated.sort(key=lambda members: (-len(members), members[0].name.lower()))
        for members in repeated:
            item = scene.b2ue_repeat_groups.add()
            item.prototype_name = _default_prototype_name([member.name for member in members])
            item.representative = members[0].name
            item.members = "\n".join(member.name for member in members)
            item.signature = repr(_repeat_structure_signature(members[0]))
            item.count = len(members)
        scene.b2ue_repeat_analysis_ready = bool(repeated)
        lines = [f"发现 {len(repeated)} 组可转换重复层级："]
        for item in scene.b2ue_repeat_groups:
            lines.append(f"- {item.prototype_name}: {item.count} 个，代表 {item.representative}")
        if incompatible:
            lines.append("不兼容层级（未纳入转换）：")
            lines.extend(f"- {value}" for value in incompatible[:8])
        if not repeated:
            lines[0] = "没有发现两个以上结构完全一致的兼容层级。"
        message = "\n".join(lines)
        _display_report(context, message)
        self.report({"INFO"}, f"重复物体分析完成：{len(repeated)} 组。")
        return {"FINISHED"}


def _unlink_object_from_all_collections(obj: bpy.types.Object) -> None:
    for collection in list(obj.users_collection):
        collection.objects.unlink(obj)


def _timestamp_backup() -> Path:
    if not bpy.data.filepath:
        raise B2UECollectionError("当前 .blend 尚未保存。请先保存文件，再执行整理。")
    source_path = Path(bpy.data.filepath)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = source_path.with_name(f"{source_path.stem}_B2UE_backup_{timestamp}{source_path.suffix}")
    shutil.copy2(source_path, backup_path)
    if not backup_path.exists() or backup_path.stat().st_size != source_path.stat().st_size:
        raise B2UECollectionError("时间戳备份校验失败，已停止整理。")
    return backup_path


def _nearest_bp_collections(
    context: bpy.types.Context,
    collection: bpy.types.Collection,
) -> Set[bpy.types.Collection]:
    if _is_bp_collection(collection):
        return {collection}
    parent_map = _collection_parent_map(context)
    queue = list(parent_map.get(collection, set()))
    visited: Set[bpy.types.Collection] = set()
    result: Set[bpy.types.Collection] = set()
    while queue:
        current = queue.pop(0)
        if current in visited:
            continue
        visited.add(current)
        if _is_bp_collection(current):
            result.add(current)
            continue
        queue.extend(parent_map.get(current, set()))
    return result


def _common_bp_owner(
    context: bpy.types.Context,
    roots: List[bpy.types.Object],
) -> bpy.types.Collection:
    owner_sets: List[Set[bpy.types.Collection]] = []
    for root in roots:
        owners: Set[bpy.types.Collection] = set()
        for collection in root.users_collection:
            owners.update(_nearest_bp_collections(context, collection))
        owner_sets.append(owners)
    common = set.intersection(*owner_sets) if owner_sets else set()
    if len(common) != 1:
        names = ", ".join(sorted(item.name for item in set.union(*owner_sets))) if owner_sets else "无"
        raise B2UECollectionError(
            "重复层级必须共同属于一个最近的 BP_ Collection；当前候选：" + names
        )
    return next(iter(common))


def _reuse_collection_name(asset_name: str) -> str:
    base = asset_name[3:] if asset_name.lower().startswith("bp_") else asset_name
    return sanitize_asset_name(f"{REUSE_COLLECTION_PREFIX}{base}", REUSE_COLLECTION_PREFIX + "Group")


def _create_reuse_collection(
    owner: bpy.types.Collection,
    asset_name: str,
    representative: bpy.types.Object,
) -> bpy.types.Collection:
    name = _reuse_collection_name(asset_name)
    if bpy.data.collections.get(name) is not None:
        raise B2UECollectionError(f"复用组 Collection 已存在：{name}")
    collection = bpy.data.collections.new(name)
    owner.children.link(collection)
    collection[REUSE_ROLE_KEY] = REUSE_ROLE_VALUE
    collection[REUSE_ASSET_KEY] = asset_name
    collection[REUSE_REPRESENTATIVE_KEY] = representative.name
    return collection


def _move_hierarchy_to_collection(
    root: bpy.types.Object,
    collection: bpy.types.Collection,
) -> None:
    for obj in _object_descendants(root):
        _unlink_object_from_all_collections(obj)
        collection.objects.link(obj)


def _selected_external_reuse_roots(context: bpy.types.Context) -> List[bpy.types.Object]:
    selected = set(context.selected_objects)
    roots = _sort_objects(obj for obj in selected if obj.parent not in selected)
    if not roots:
        raise B2UECollectionError("请先选择一个或多个外部模型根对象。")
    reuse_members = []
    for root in roots:
        for obj in _object_descendants(root):
            if any(_is_reuse_group_collection(collection) for collection in obj.users_collection):
                reuse_members.append(root.name)
                break
    if reuse_members:
        raise B2UECollectionError(
            "所选层级已经属于复用组：" + ", ".join(sorted(set(reuse_members))[:8])
        )
    for root in roots:
        problem = _repeat_hierarchy_problem(root)
        if problem:
            raise B2UECollectionError(f"{root.name}: {problem}")
    return roots


def _reuse_join_candidates(
    context: bpy.types.Context,
    roots: List[bpy.types.Object],
) -> Tuple[bpy.types.Collection, List[bpy.types.Collection]]:
    owner = _common_bp_owner(context, roots)
    candidates = []
    for collection in bpy.data.collections:
        if not _is_reuse_group_collection(collection):
            continue
        owners = _nearest_bp_collections(context, collection)
        if owners != {owner}:
            continue
        try:
            _reuse_group_definition(collection)
        except B2UECollectionError:
            continue
        candidates.append(collection)
    candidates.sort(key=lambda collection: collection.name.lower())
    return owner, candidates


B2UE_REUSE_TARGET_ITEMS: List[Tuple[str, str, str]] = []


def _reuse_target_items(_self, context):
    global B2UE_REUSE_TARGET_ITEMS
    if context is None:
        B2UE_REUSE_TARGET_ITEMS = []
        return B2UE_REUSE_TARGET_ITEMS
    try:
        roots = _selected_external_reuse_roots(context)
        _owner, candidates = _reuse_join_candidates(context, roots)
    except B2UECollectionError:
        B2UE_REUSE_TARGET_ITEMS = []
        return B2UE_REUSE_TARGET_ITEMS
    B2UE_REUSE_TARGET_ITEMS = [
        (
            collection.name,
            collection.name,
            f"加入 {collection.get(REUSE_ASSET_KEY, collection.name)}",
        )
        for collection in candidates
    ]
    return B2UE_REUSE_TARGET_ITEMS


def _reuse_group_for_object(obj: bpy.types.Object) -> Optional[Tuple[bpy.types.Collection, bpy.types.Object]]:
    current = obj
    found: Optional[Tuple[bpy.types.Collection, bpy.types.Object]] = None
    while current is not None:
        for collection in current.users_collection:
            if _is_reuse_group_collection(collection):
                # Every object in an editable member hierarchy is linked to the
                # reuse collection. Keep walking upward and retain the highest
                # ancestor that still belongs to it. A member may intentionally
                # keep a parent outside the reuse collection, so walking all the
                # way to the scene root before checking loses the member.
                found = (collection, current)
                break
        current = current.parent
    return found


def _refresh_or_remove_reuse_collection(
    collection: bpy.types.Collection,
    owner: bpy.types.Collection,
) -> None:
    objects = set(collection.all_objects)
    roots = _sort_objects(obj for obj in objects if obj.parent not in objects)
    if roots:
        representative = str(collection.get(REUSE_REPRESENTATIVE_KEY) or "")
        if not any(root.name == representative for root in roots):
            collection[REUSE_REPRESENTATIVE_KEY] = roots[0].name
        return
    # Blender's CollectionChildren membership test expects a collection name,
    # not a Collection datablock. Using the datablock raises TypeError when the
    # last member is removed and this empty-group cleanup path is reached.
    if owner.children.get(collection.name) is collection:
        owner.children.unlink(collection)
    bpy.data.collections.remove(collection)


def _remove_empty_reuse_collections() -> int:
    removed = 0
    for collection in list(bpy.data.collections):
        if _is_reuse_group_collection(collection) and not collection.all_objects:
            bpy.data.collections.remove(collection)
            removed += 1
    return removed


class B2UE_OT_confirm_repeat_conversion(bpy.types.Operator):
    bl_idname = "b2ue.confirm_repeat_conversion"
    bl_label = "确认建立复用组"
    bl_description = "备份当前 .blend 后，将普通可编辑层级整理进 B2UE 复用组；不会删除或实例化对象"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context: bpy.types.Context):
        scene = context.scene
        if not scene.b2ue_repeat_analysis_ready or not scene.b2ue_repeat_groups:
            message = "请先执行“分析重复物体”，确认预览后再转换。"
            _display_report(context, message)
            self.report({"WARNING"}, message)
            return {"CANCELLED"}

        conversions = []
        used_names: Set[str] = set()
        for item in scene.b2ue_repeat_groups:
            prototype_base = sanitize_asset_name(item.prototype_name, "")
            if not prototype_base:
                message = f"代表物体 {item.representative} 的原型名称无效。"
                _display_report(context, message)
                self.report({"ERROR"}, message)
                return {"CANCELLED"}
            asset_name = sanitize_asset_name(f"BP_{prototype_base}", "")
            reuse_name = _reuse_collection_name(asset_name)
            if asset_name.lower() in used_names or bpy.data.collections.get(reuse_name):
                message = f"复用组重名：{reuse_name}"
                _display_report(context, message)
                self.report({"ERROR"}, message)
                return {"CANCELLED"}
            used_names.add(asset_name.lower())
            members = []
            for name in item.members.splitlines():
                obj = bpy.data.objects.get(name)
                if obj is None:
                    message = f"分析结果已过期：找不到 {name}，请重新分析。"
                    _display_report(context, message)
                    self.report({"ERROR"}, message)
                    return {"CANCELLED"}
                if _repeat_hierarchy_problem(obj):
                    message = f"分析后层级 {name} 变为不兼容结构，请重新分析。"
                    _display_report(context, message)
                    self.report({"ERROR"}, message)
                    return {"CANCELLED"}
                members.append(obj)
            try:
                owner = _common_bp_owner(context, members)
            except B2UECollectionError as exc:
                _display_report(context, str(exc))
                self.report({"ERROR"}, str(exc))
                return {"CANCELLED"}
            conversions.append((asset_name, owner, members))

        try:
            backup_path = _timestamp_backup()
        except B2UECollectionError as exc:
            _display_report(context, str(exc))
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}

        grouped_count = 0
        for asset_name, owner, members in conversions:
            reuse = _create_reuse_collection(owner, asset_name, members[0])
            for member in members:
                _move_hierarchy_to_collection(member, reuse)
                grouped_count += 1

        scene.b2ue_repeat_groups.clear()
        scene.b2ue_repeat_analysis_ready = False
        context.view_layer.update()
        message = f"整理完成：{len(conversions)} 个可编辑复用组，{grouped_count} 个普通层级。\n备份：{backup_path}"
        _display_report(context, message)
        self.report({"INFO"}, f"复用组已建立，备份已保存：{backup_path.name}")
        return {"FINISHED"}


def _member_family_stem(name: str) -> str:
    match = re.match(r"^(.*?_\d+)(?:_[^_]*)?$", name or "")
    return match.group(1) if match else sanitize_asset_name(name, "Member")


def _expanded_object_name(
    source_name: str,
    representative_instance_name: str,
    target_instance_name: str,
) -> str:
    source_stem = _member_family_stem(representative_instance_name)
    target_stem = _member_family_stem(target_instance_name)
    if source_stem and source_stem in source_name:
        return source_name.replace(source_stem, target_stem, 1)
    return sanitize_asset_name(f"{target_stem}_{source_name}", source_name)


def _clone_prototype_hierarchy(
    source_root: bpy.types.Object,
    instance: bpy.types.Object,
    representative_instance: bpy.types.Object,
    target_collection: bpy.types.Collection,
) -> Tuple[bpy.types.Object, List[Tuple[bpy.types.Object, str]]]:
    source_objects = _object_descendants(source_root)
    copies: Dict[bpy.types.Object, bpy.types.Object] = {}
    for source in source_objects:
        clone = source.copy()
        if source.type == "MESH" and source.data is not None:
            clone.data = source.data.copy()
        target_collection.objects.link(clone)
        copies[source] = clone
    desired_names: List[Tuple[bpy.types.Object, str]] = []
    for source, clone in copies.items():
        clone.parent = copies.get(source.parent)
        clone.matrix_parent_inverse = source.matrix_parent_inverse.copy()
        clone.matrix_local = source.matrix_local.copy()
        if source == source_root:
            desired_names.append((clone, instance.name))
        else:
            desired_names.append(
                (
                    clone,
                    _expanded_object_name(
                        source.name,
                        representative_instance.name,
                        instance.name,
                    ),
                )
            )
        for modifier in clone.modifiers:
            for attribute in ("object", "mirror_object", "offset_object", "target"):
                try:
                    value = getattr(modifier, attribute)
                except Exception:
                    continue
                if value in copies:
                    try:
                        setattr(modifier, attribute, copies[value])
                    except Exception:
                        pass
    offset = Matrix.Translation(-Vector(instance.instance_collection.instance_offset))
    copies[source_root].matrix_world = instance.matrix_world @ offset @ source_root.matrix_world
    return copies[source_root], desired_names


class B2UE_OT_expand_collection_instances(bpy.types.Operator):
    bl_idname = "b2ue.expand_collection_instances"
    bl_label = "展开旧实例为可编辑复用组"
    bl_description = "备份后把选中的旧 Collection Instance 展开成独立、可直接编辑的普通 Mesh 层级"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context: bpy.types.Context):
        instances = _sort_objects(
            obj
            for obj in context.selected_objects
            if obj.type == "EMPTY"
            and getattr(obj, "instance_type", "NONE") == "COLLECTION"
            and getattr(obj, "instance_collection", None) is not None
        )
        if not instances:
            message = "请先选择需要展开的 Collection Instance Empty。"
            _display_report(context, message)
            self.report({"WARNING"}, message)
            return {"CANCELLED"}
        grouped: Dict[bpy.types.Collection, List[bpy.types.Object]] = {}
        for instance in instances:
            grouped.setdefault(instance.instance_collection, []).append(instance)
        prepared = []
        try:
            for target, members in grouped.items():
                owner = _common_bp_owner(context, members)
                target_objects = set(target.all_objects)
                roots = _sort_objects(
                    obj
                    for obj in target_objects
                    if obj.parent not in target_objects and obj.name.lower() != "b2ue_pivot"
                )
                if len(roots) != 1:
                    raise B2UECollectionError(
                        f"旧原型 {target.name} 必须恰好有一个顶层层级，当前为 {len(roots)} 个。"
                    )
                problem = _repeat_hierarchy_problem(roots[0])
                if problem:
                    raise B2UECollectionError(f"旧原型 {target.name}: {problem}")
                reuse_name = _reuse_collection_name(_bp_asset_name(target))
                if bpy.data.collections.get(reuse_name):
                    raise B2UECollectionError(f"复用组已存在：{reuse_name}")
                prepared.append((target, owner, members, roots[0]))
            backup_path = _timestamp_backup()
        except B2UECollectionError as exc:
            _display_report(context, str(exc))
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}

        expanded_count = 0
        new_roots: List[bpy.types.Object] = []
        for target, owner, members, source_root in prepared:
            representative_instance = members[0]
            reuse = _create_reuse_collection(owner, _bp_asset_name(target), representative_instance)
            group_roots = []
            desired_names: List[Tuple[bpy.types.Object, str]] = []
            for instance in members:
                root, clone_names = _clone_prototype_hierarchy(
                    source_root,
                    instance,
                    representative_instance,
                    reuse,
                )
                group_roots.append(root)
                desired_names.extend(clone_names)
                new_roots.append(root)
                expanded_count += 1
            for instance in members:
                bpy.data.objects.remove(instance, do_unlink=True)

            still_used = any(
                obj.type == "EMPTY"
                and getattr(obj, "instance_type", "NONE") == "COLLECTION"
                and getattr(obj, "instance_collection", None) == target
                for obj in bpy.data.objects
            )
            if not still_used:
                old_objects = list(target.all_objects)
                bpy.data.collections.remove(target)
                for obj in reversed(old_objects):
                    if obj.name in bpy.data.objects and not obj.users_collection:
                        bpy.data.objects.remove(obj, do_unlink=True)
                container = bpy.data.collections.get("B2UE_Prototypes")
                if container is not None and not container.children and not container.objects:
                    bpy.data.collections.remove(container)
            for clone, desired_name in desired_names:
                clone.name = desired_name
                if clone.type == "MESH" and clone.data is not None:
                    clone.data.name = sanitize_asset_name(f"{clone.name}_Mesh", clone.data.name)
            reuse[REUSE_REPRESENTATIVE_KEY] = group_roots[0].name

        bpy.ops.object.select_all(action="DESELECT")
        for root in new_roots:
            root.select_set(True)
        if new_roots:
            context.view_layer.objects.active = new_roots[0]
        context.view_layer.update()
        message = f"展开完成：{expanded_count} 个普通可编辑层级。\n备份：{backup_path}"
        _display_report(context, message)
        self.report({"INFO"}, message)
        return {"FINISHED"}


class B2UE_OT_add_to_reuse_group(bpy.types.Operator):
    bl_idname = "b2ue.add_to_reuse_group"
    bl_label = "加入现有复用组"
    bl_description = "把选中的外部普通 Mesh/Empty 完整层级加入同一 BP Collection 下的现有复用组"
    bl_options = {"REGISTER", "UNDO"}

    target_collection: EnumProperty(
        name="目标复用组",
        description="选择同一 BP Collection 下要加入的现有复用组",
        items=_reuse_target_items,
    )

    def invoke(self, context, event):
        try:
            roots = _selected_external_reuse_roots(context)
            _owner, candidates = _reuse_join_candidates(context, roots)
        except B2UECollectionError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        if not candidates:
            self.report({"ERROR"}, "所选模型所属 BP Collection 下没有可用的现有复用组。")
            return {"CANCELLED"}
        self.target_collection = candidates[0].name
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        layout = self.layout
        layout.label(text=f"当前选中对象：{len(context.selected_objects)} 个")
        layout.prop(self, "target_collection", text="目标组")

    def execute(self, context: bpy.types.Context):
        try:
            roots = _selected_external_reuse_roots(context)
            _owner, candidates = _reuse_join_candidates(context, roots)
        except B2UECollectionError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}

        target = bpy.data.collections.get(self.target_collection)
        if target is None or target not in candidates:
            self.report({"ERROR"}, "目标复用组已失效、结构异常或不属于所选模型的 BP Collection。")
            return {"CANCELLED"}
        try:
            target_definition = _reuse_group_definition(target)
        except B2UECollectionError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}

        expected = _repeat_structure_signature(target_definition.representative)
        mismatches = [root.name for root in roots if _repeat_structure_signature(root) != expected]
        if mismatches:
            self.report(
                {"ERROR"},
                "所选成员与目标代表层级结构不一致，不能加入：" + ", ".join(mismatches[:8]),
            )
            return {"CANCELLED"}

        hierarchy_objects = collect_unique_objects(
            obj for root in roots for obj in _object_descendants(root)
        )
        original_links = {obj: list(obj.users_collection) for obj in hierarchy_objects}
        try:
            for root in roots:
                _move_hierarchy_to_collection(root, target)
        except Exception as exc:
            for obj, collections in original_links.items():
                _unlink_object_from_all_collections(obj)
                for collection in collections:
                    if bpy.data.collections.get(collection.name) is collection:
                        collection.objects.link(obj)
            context.view_layer.update()
            self.report({"ERROR"}, f"加入复用组失败，已恢复原集合关系：{exc}")
            return {"CANCELLED"}

        context.view_layer.update()
        self.report({"INFO"}, f"已将 {len(roots)} 个普通层级加入 {target.name}。")
        return {"FINISHED"}


class B2UE_OT_remove_from_reuse_group(bpy.types.Operator):
    bl_idname = "b2ue.remove_from_reuse_group"
    bl_label = "移出复用组"
    bl_description = "把选中的普通层级移回复用组所属 BP Collection，之后按普通组件导出"
    bl_options = {"REGISTER", "UNDO"}

    def execute(self, context: bpy.types.Context):
        cleaned = _remove_empty_reuse_collections()
        selected: Dict[bpy.types.Collection, Set[bpy.types.Object]] = {}
        for obj in context.selected_objects:
            found = _reuse_group_for_object(obj)
            if found:
                selected.setdefault(found[0], set()).add(found[1])
        if not selected:
            if cleaned:
                self.report({"INFO"}, f"已清理 {cleaned} 个空复用组。")
                return {"FINISHED"}
            self.report({"WARNING"}, "请先选择复用组中的一个或多个物体。")
            return {"CANCELLED"}
        moved = 0
        for collection, roots in selected.items():
            owners = _nearest_bp_collections(context, collection)
            if len(owners) != 1:
                self.report({"ERROR"}, f"{collection.name} 找不到唯一所属 BP Collection。")
                return {"CANCELLED"}
            owner = next(iter(owners))
            for root in roots:
                _move_hierarchy_to_collection(root, owner)
                moved += 1
            _refresh_or_remove_reuse_collection(collection, owner)
        context.view_layer.update()
        suffix = f"，并清理 {cleaned} 个此前遗留的空复用组" if cleaned else ""
        self.report({"INFO"}, f"已移出 {moved} 个普通层级{suffix}。")
        return {"FINISHED"}


class B2UE_OT_split_reuse_group(bpy.types.Operator):
    bl_idname = "b2ue.split_reuse_group"
    bl_label = "拆成新原型组"
    bl_description = "把一个或多个旧复用组中选出的同结构成员拆到一个新的蓝图原型组"
    bl_options = {"REGISTER", "UNDO"}

    prototype_name: StringProperty(name="新原型名称", default="NewPrototype")

    def invoke(self, context, event):
        if context.active_object:
            self.prototype_name = _default_prototype_name([context.active_object.name])
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context: bpy.types.Context):
        found_items = [_reuse_group_for_object(obj) for obj in context.selected_objects]
        found_items = [item for item in found_items if item]
        collections = {item[0] for item in found_items}
        if not collections:
            self.report({"ERROR"}, "请至少选择一个复用组中的成员。")
            return {"CANCELLED"}
        roots = _sort_objects({item[1] for item in found_items})
        owners: Set[bpy.types.Collection] = set()
        for source in collections:
            source_owners = _nearest_bp_collections(context, source)
            if len(source_owners) != 1:
                self.report({"ERROR"}, f"{source.name} 找不到唯一所属 BP Collection。")
                return {"CANCELLED"}
            owners.update(source_owners)
        if len(owners) != 1:
            names = ", ".join(sorted(owner.name for owner in owners))
            self.report({"ERROR"}, f"所选复用组不属于同一个 BP Collection：{names}")
            return {"CANCELLED"}
        owner = next(iter(owners))

        expected = _repeat_structure_signature(roots[0])
        mismatches = [root.name for root in roots[1:] if _repeat_structure_signature(root) != expected]
        if mismatches:
            names = ", ".join(mismatches[:8])
            self.report({"ERROR"}, f"所选成员结构不一致，不能合并为同一原型：{names}")
            return {"CANCELLED"}

        asset_name = sanitize_asset_name(f"BP_{self.prototype_name}", "")
        try:
            target = _create_reuse_collection(owner, asset_name, roots[0])
        except B2UECollectionError as exc:
            self.report({"ERROR"}, str(exc))
            return {"CANCELLED"}
        for root in roots:
            _move_hierarchy_to_collection(root, target)
        for source in collections:
            _refresh_or_remove_reuse_collection(source, owner)
        context.view_layer.update()
        self.report(
            {"INFO"},
            f"已从 {len(collections)} 个旧复用组创建 {target.name}，包含 {len(roots)} 个成员。",
        )
        return {"FINISHED"}


class B2UE_PT_export_panel(bpy.types.Panel):
    bl_label = "UE导出"
    bl_idname = "B2UE_PT_export_panel"
    bl_space_type = "VIEW_3D"
    bl_region_type = "UI"
    bl_category = "B2UE"

    def draw(self, context: bpy.types.Context) -> None:
        layout = self.layout
        scene = context.scene

        layout.prop(scene, "b2ue_export_scope", text="导出范围")
        layout.prop(scene, "b2ue_static_grouping_mode", text="静态网格分组方式")
        if scene.b2ue_static_grouping_mode in {
            STATIC_GROUPING_COMBINED,
            STATIC_GROUPING_BLUEPRINT,
            STATIC_GROUPING_MULTI_BLUEPRINT,
        }:
            if scene.b2ue_static_grouping_mode == STATIC_GROUPING_MULTI_BLUEPRINT:
                label = "总装蓝图名"
            else:
                label = "蓝图资产组名" if scene.b2ue_static_grouping_mode == STATIC_GROUPING_BLUEPRINT else "组合资产名"
            layout.prop(scene, "b2ue_combined_asset_name", text=label)
        if scene.b2ue_static_grouping_mode == STATIC_GROUPING_BLUEPRINT:
            layout.label(text="蓝图模式只处理明确选中的 Mesh / Empty。")
        elif scene.b2ue_static_grouping_mode == STATIC_GROUPING_MULTI_BLUEPRINT:
            layout.prop(scene, "b2ue_blueprint_collection_prefix", text="蓝图Collection前缀")
            layout.label(text="同一父级层级或同一前缀Collection视为一个蓝图。")
            layout.label(text="将额外生成一个保持场景位置的总装蓝图。")
        elif scene.b2ue_static_grouping_mode == STATIC_GROUPING_BP_COLLECTION:
            layout.label(text="BP_ Collection 生成同名蓝图。")
            layout.label(text="可编辑复用组或旧 Collection Instance 生成 Child Actor。")
            layout.label(text="当前选择会自动包含全部蓝图依赖。")
        layout.prop(scene, "b2ue_export_root", text="输出目录")
        layout.prop(scene, "b2ue_unreal_destination", text="UE路径")

        repeat_box = layout.box()
        repeat_box.label(text="普通物体蓝图复用组")
        repeat_box.operator("b2ue.analyze_repeated_objects", icon="VIEWZOOM")
        if scene.b2ue_repeat_analysis_ready:
            for item in scene.b2ue_repeat_groups:
                row = repeat_box.row(align=True)
                row.prop(item, "prototype_name", text="")
                row.label(text=f"{item.count} 个 / {item.representative}")
            repeat_box.operator("b2ue.confirm_repeat_conversion", icon="CHECKMARK")
            repeat_box.label(text="确认时会先在原文件旁创建时间戳备份。")
        repeat_box.operator("b2ue.add_to_reuse_group", icon="ADD")
        repeat_box.label(text="选择外部模型根对象后，可加入同一 BP 下的现有复用组。")
        row = repeat_box.row(align=True)
        row.operator("b2ue.split_reuse_group", icon="DUPLICATE")
        row.operator("b2ue.remove_from_reuse_group", icon="UNLINKED")
        repeat_box.label(text="复用组里的 Mesh 始终可以直接选择和编辑。")

        material_box = layout.box()
        material_box.label(text="材质处理")
        material_box.prop(scene, "b2ue_material_mode", text="材质处理模式")
        if scene.b2ue_material_mode != MATERIAL_MODE_DIRECT:
            material_box.prop(scene, "b2ue_low_stutter_bake", text="低卡顿烘焙")
            material_box.prop(scene, "b2ue_bake_preset", text="烘焙性能预设")
            if scene.b2ue_bake_in_progress:
                material_box.operator("b2ue.cancel_bake", icon="CANCEL")
        if scene.b2ue_material_mode == MATERIAL_MODE_AUTO:
            material_box.label(text="纯色和普通贴图直接导出，仅复杂节点自动烘焙。")
        elif scene.b2ue_material_mode == MATERIAL_MODE_DIRECT:
            material_box.label(text="不烘焙，只导出可识别材质。")
        else:
            material_box.label(text="导出 UE 包时会先烘焙当前范围内的全部材质。")
            material_box.prop(scene, "b2ue_uv_source", text="UV来源")
            material_box.prop(scene, "b2ue_bake_resolution", text="贴图尺寸")
            if scene.b2ue_uv_source == UV_SOURCE_GENERATE:
                material_box.prop(scene, "b2ue_smart_uv_angle_limit", text="角度限制")
                material_box.prop(scene, "b2ue_smart_uv_island_margin", text="岛间距")
                material_box.prop(scene, "b2ue_smart_uv_area_weight", text="区域权重")
                material_box.prop(scene, "b2ue_smart_uv_correct_aspect", text="纠正纵横比")
                material_box.prop(scene, "b2ue_smart_uv_scale_to_bounds", text="缩放到边界")
            material_box.prop(scene, "b2ue_bake_pixel_margin", text="烘焙扩边(px)")
            material_box.prop(scene, "b2ue_bake_samples", text="采样数")
            row = material_box.row(align=True)
            row.prop(scene, "b2ue_bake_base_color", text="BaseColor")
            row.prop(scene, "b2ue_bake_normal", text="Normal")
            row = material_box.row(align=True)
            row.prop(scene, "b2ue_bake_roughness", text="Roughness")
            row.prop(scene, "b2ue_bake_metallic", text="Metallic")
            material_box.prop(scene, "b2ue_bake_ao", text="AO")
            material_box.prop(scene, "b2ue_pack_orm", text="生成ORM合并贴图")
            material_box.operator("b2ue.bake_selected_assets", icon="RENDER_RESULT")

        row = layout.row(align=True)
        row.operator("b2ue.validate_assets", icon="CHECKMARK")
        row.operator("b2ue.export_package", icon="EXPORT")
        layout.operator("b2ue.open_export_folder", icon="FILE_FOLDER")

        if scene.b2ue_last_report:
            box = layout.box()
            for line in scene.b2ue_last_report.splitlines()[:12]:
                box.label(text=line)


classes = (
    B2UERepeatGroupItem,
    B2UE_OT_bake_selected_assets,
    B2UE_OT_cancel_bake,
    B2UE_OT_validate_assets,
    B2UE_OT_export_package,
    B2UE_OT_open_export_folder,
    B2UE_OT_analyze_repeated_objects,
    B2UE_OT_confirm_repeat_conversion,
    B2UE_OT_expand_collection_instances,
    B2UE_OT_add_to_reuse_group,
    B2UE_OT_split_reuse_group,
    B2UE_OT_remove_from_reuse_group,
    B2UE_PT_export_panel,
)


def register() -> None:
    for cls in classes:
        bpy.utils.register_class(cls)
    bpy.types.Scene.b2ue_export_scope = EnumProperty(
        name="导出范围",
        description="选择 B2UE Bridge 处理哪些对象",
        items=(
            ("SELECTED", "选中对象", "只导出当前选中的对象"),
            ("ACTIVE_COLLECTION", "当前集合", "导出当前激活集合及其子集合"),
            ("SCENE", "整个场景", "导出场景内所有可识别资产"),
        ),
        default="SELECTED",
    )
    bpy.types.Scene.b2ue_static_grouping_mode = EnumProperty(
        name="静态网格分组方式",
        description="选择静态 Mesh 是按对象自动分组，还是组合为一个资产",
        items=(
            (STATIC_GROUPING_AUTO, "按对象自动分组", "使用名称、LOD、碰撞体和骨骼关系自动识别资产"),
            (STATIC_GROUPING_COMBINED, "组合选中/父子为一个资产", "把当前范围内的静态 Mesh 和子级 Mesh 导出为一个 Static Mesh"),
            (STATIC_GROUPING_BLUEPRINT, "选中物体组装为UE蓝图", "仅处理明确选中的物体，分别导出 Static Mesh 并在 UE 中组装为蓝图"),
            (STATIC_GROUPING_MULTI_BLUEPRINT, "按父级/Collection生成多蓝图", "同一父级层级或 BP_ Collection 生成一个子蓝图，并创建保持场景布局的总装蓝图"),
            (STATIC_GROUPING_BP_COLLECTION, "按 BP Collection/复用组生成蓝图", "BP_ Collection 生成同名蓝图，可编辑复用组或旧实例生成 Child Actor，并自动包含依赖"),
        ),
        default=STATIC_GROUPING_AUTO,
    )
    bpy.types.Scene.b2ue_combined_asset_name = StringProperty(
        name="资产组名",
        description="组合或蓝图模式使用的资产组名称；建议使用英文、数字和下划线",
        default="",
    )
    bpy.types.Scene.b2ue_blueprint_collection_prefix = StringProperty(
        name="蓝图Collection前缀",
        description="此前缀开头的 Collection 会整体视为一个蓝图，例如 BP_Walls",
        default="BP_",
    )
    bpy.types.Scene.b2ue_export_root = StringProperty(
        name="输出目录",
        description="FBX、贴图和 manifest.json 的输出目录",
        subtype="DIR_PATH",
        default="//B2UE_Exports",
    )
    bpy.types.Scene.b2ue_unreal_destination = StringProperty(
        name="UE路径",
        description="Unreal Content Browser 导入路径",
        default=DEFAULT_UNREAL_DESTINATION,
    )
    bpy.types.Scene.b2ue_uv_source = EnumProperty(
        name="UV来源",
        description="选择烘焙使用当前 UV，或生成专用 B2UE 烘焙 UV",
        items=(
            (UV_SOURCE_CURRENT, "使用当前UV", "不重新展开，直接使用当前激活 UV"),
            (UV_SOURCE_GENERATE, "生成B2UE烘焙UV", "调用 Smart UV Project 生成 B2UE_BakeUV"),
        ),
        default=UV_SOURCE_CURRENT,
    )
    bpy.types.Scene.b2ue_material_mode = EnumProperty(
        name="材质处理模式",
        description="选择材质导出策略",
        items=(
            (MATERIAL_MODE_AUTO, "自动", "纯色/数值和普通贴图直接导出，仅复杂节点材质自动烘焙"),
            (MATERIAL_MODE_DIRECT, "直接导出", "不烘焙，只导出 FBX、贴图、材质常数和 manifest"),
            (MATERIAL_MODE_FORCE_BAKE, "强制烘焙", "用户明确需要时才运行 Cycles 烘焙"),
        ),
        default=MATERIAL_MODE_AUTO,
    )
    bpy.types.Scene.b2ue_enable_bake = BoolProperty(
        name="烘焙贴图",
        description="兼容旧版本字段；2.2 起由材质处理模式控制",
        default=True,
    )
    bpy.types.Scene.b2ue_bake_resolution = IntProperty(
        name="贴图尺寸",
        description="烘焙贴图宽高，单位为像素",
        default=2048,
        min=128,
        max=8192,
        subtype="PIXEL",
    )
    bpy.types.Scene.b2ue_bake_base_color = BoolProperty(
        name="BaseColor",
        description="烘焙 BaseColor 通道",
        default=True,
    )
    bpy.types.Scene.b2ue_bake_normal = BoolProperty(
        name="Normal",
        description="烘焙 Normal 通道；没有法线/Bump 节点时会自动跳过",
        default=True,
    )
    bpy.types.Scene.b2ue_bake_roughness = BoolProperty(
        name="Roughness",
        description="复制 Roughness 贴图或生成灰度图",
        default=True,
    )
    bpy.types.Scene.b2ue_bake_metallic = BoolProperty(
        name="Metallic",
        description="复制 Metallic 贴图或生成灰度图",
        default=True,
    )
    bpy.types.Scene.b2ue_bake_ao = BoolProperty(
        name="AO",
        description="烘焙 AO；速度较慢，默认关闭",
        default=False,
    )
    bpy.types.Scene.b2ue_pack_orm = BoolProperty(
        name="生成ORM合并贴图",
        description="将 AO、Roughness、Metallic 自动打包到 R、G、B 通道；缺少 AO 时使用白色",
        default=True,
    )
    bpy.types.Scene.b2ue_bake_preset = EnumProperty(
        name="烘焙性能预设",
        description="快速设置贴图尺寸、采样数和烘焙通道",
        items=(
            (BAKE_PRESET_LOW, "低负载", "1024 / 8 samples / BaseColor"),
            (BAKE_PRESET_BALANCED, "普通", "2048 / 32 samples / BaseColor + Normal + Roughness + Metallic"),
            (BAKE_PRESET_HIGH, "高质量", "4096 / 64 samples / 全 PBR + AO"),
        ),
        default=BAKE_PRESET_BALANCED,
        update=_on_bake_preset_changed,
    )
    bpy.types.Scene.b2ue_smart_uv_angle_limit = FloatProperty(
        name="角度限制",
        description="Smart UV Project 的角度限制，单位为度",
        default=66.0,
        min=1.0,
        max=89.0,
        precision=1,
    )
    bpy.types.Scene.b2ue_smart_uv_island_margin = FloatProperty(
        name="岛间距",
        description="Smart UV Project 的岛间距",
        default=0.03,
        min=0.0,
        max=0.5,
        precision=3,
    )
    bpy.types.Scene.b2ue_smart_uv_area_weight = FloatProperty(
        name="区域权重",
        description="Smart UV Project 的区域权重",
        default=0.0,
        min=0.0,
        max=1.0,
        precision=3,
    )
    bpy.types.Scene.b2ue_smart_uv_correct_aspect = BoolProperty(
        name="纠正纵横比",
        description="Smart UV Project 是否纠正贴图纵横比",
        default=True,
    )
    bpy.types.Scene.b2ue_smart_uv_scale_to_bounds = BoolProperty(
        name="缩放到边界",
        description="Smart UV Project 是否缩放 UV 岛到 0-1 边界",
        default=False,
    )
    bpy.types.Scene.b2ue_bake_pixel_margin = IntProperty(
        name="烘焙扩边",
        description="烘焙贴图的像素扩边，用于减少 UV 缝和 mipmap 漏色",
        default=32,
        min=0,
        max=256,
        subtype="PIXEL",
    )
    bpy.types.Scene.b2ue_bake_samples = IntProperty(
        name="采样数",
        description="Cycles 烘焙采样数",
        default=32,
        min=1,
        max=4096,
    )
    bpy.types.Scene.b2ue_low_stutter_bake = BoolProperty(
        name="低卡顿烘焙",
        description="按贴图分步烘焙，让 Blender 在每张贴图之间刷新界面",
        default=True,
    )
    bpy.types.Scene.b2ue_cancel_bake = BoolProperty(
        name="取消烘焙",
        description="请求当前贴图完成后停止烘焙队列",
        default=False,
        options={"HIDDEN"},
    )
    bpy.types.Scene.b2ue_bake_in_progress = BoolProperty(
        name="烘焙进行中",
        description="B2UE Bridge 是否正在执行分步烘焙队列",
        default=False,
        options={"HIDDEN"},
    )
    bpy.types.Scene.b2ue_last_report = StringProperty(
        name="最近报告",
        description="最近一次检查或导出的摘要",
        default="",
    )
    bpy.types.Scene.b2ue_repeat_groups = CollectionProperty(type=B2UERepeatGroupItem)
    bpy.types.Scene.b2ue_repeat_analysis_ready = BoolProperty(
        name="重复物件分析已就绪",
        default=False,
        options={"HIDDEN"},
    )


def unregister() -> None:
    del bpy.types.Scene.b2ue_repeat_analysis_ready
    del bpy.types.Scene.b2ue_repeat_groups
    del bpy.types.Scene.b2ue_export_scope
    del bpy.types.Scene.b2ue_static_grouping_mode
    del bpy.types.Scene.b2ue_combined_asset_name
    del bpy.types.Scene.b2ue_blueprint_collection_prefix
    del bpy.types.Scene.b2ue_export_root
    del bpy.types.Scene.b2ue_unreal_destination
    del bpy.types.Scene.b2ue_uv_source
    del bpy.types.Scene.b2ue_material_mode
    del bpy.types.Scene.b2ue_enable_bake
    del bpy.types.Scene.b2ue_bake_preset
    del bpy.types.Scene.b2ue_bake_resolution
    del bpy.types.Scene.b2ue_bake_base_color
    del bpy.types.Scene.b2ue_bake_normal
    del bpy.types.Scene.b2ue_bake_roughness
    del bpy.types.Scene.b2ue_bake_metallic
    del bpy.types.Scene.b2ue_bake_ao
    del bpy.types.Scene.b2ue_pack_orm
    del bpy.types.Scene.b2ue_smart_uv_angle_limit
    del bpy.types.Scene.b2ue_smart_uv_island_margin
    del bpy.types.Scene.b2ue_smart_uv_area_weight
    del bpy.types.Scene.b2ue_smart_uv_correct_aspect
    del bpy.types.Scene.b2ue_smart_uv_scale_to_bounds
    del bpy.types.Scene.b2ue_bake_pixel_margin
    del bpy.types.Scene.b2ue_bake_samples
    del bpy.types.Scene.b2ue_low_stutter_bake
    del bpy.types.Scene.b2ue_cancel_bake
    del bpy.types.Scene.b2ue_bake_in_progress
    del bpy.types.Scene.b2ue_last_report
    for cls in reversed(classes):
        bpy.utils.unregister_class(cls)


if __name__ == "__main__":
    register()
