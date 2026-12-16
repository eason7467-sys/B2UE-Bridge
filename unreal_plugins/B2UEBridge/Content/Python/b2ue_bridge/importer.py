from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Dict, Iterable, List, Optional

import unreal

from .rules import (
    build_import_paths,
    material_infos_for_asset,
    order_blueprints,
    preferred_texture_entries,
)


DEFAULT_DESTINATION = "/Game/B2UE"
B2UE_GENERATED_TAG = "B2UE_GENERATED"
B2UE_BLUEPRINT_METADATA = "B2UEGenerated"
B2UE_MATERIAL_METADATA = "B2UE.MaterialSlotData"
B2UE_MATERIAL_METADATA_VERSION = 1


def _set_if_possible(obj, property_name: str, value) -> None:
    try:
        obj.set_editor_property(property_name, value)
    except Exception:
        try:
            setattr(obj, property_name, value)
        except Exception:
            pass


def _normalize_destination(destination: Optional[str]) -> str:
    value = (destination or DEFAULT_DESTINATION).replace("\\", "/").strip()
    if not value:
        return DEFAULT_DESTINATION
    if not value.startswith("/"):
        value = f"/Game/{value.strip('/')}"
    if not value.startswith("/Game"):
        value = f"/Game/{value.strip('/')}"
    return value.rstrip("/") or DEFAULT_DESTINATION


def _join_content_path(*parts: str) -> str:
    cleaned = [str(part).strip("/").replace("\\", "/") for part in parts if str(part).strip("/")]
    if not cleaned:
        return DEFAULT_DESTINATION
    return "/" + "/".join(cleaned)


def _ensure_directory(path: str) -> None:
    if not unreal.EditorAssetLibrary.does_directory_exist(path):
        unreal.EditorAssetLibrary.make_directory(path)


def _asset_name_from_path(path: str) -> str:
    stem = Path(path).stem
    cleaned = "".join(char if char.isalnum() or char == "_" else "_" for char in stem)
    return cleaned.strip("_") or "Asset"


def _manifest_has_textures(assets: Iterable[dict]) -> bool:
    return any(_preferred_texture_entries(asset) for asset in assets)


def _make_import_task(filename: str, destination_path: str, options=None) -> unreal.AssetImportTask:
    task = unreal.AssetImportTask()
    task.filename = filename
    task.destination_path = destination_path
    task.automated = True
    task.save = True
    task.replace_existing = True
    if options is not None:
        task.options = options
    return task


def _fbx_options(asset_type: str):
    options = unreal.FbxImportUI()
    _set_if_possible(options, "import_mesh", True)
    _set_if_possible(options, "import_textures", False)
    _set_if_possible(options, "import_materials", False)
    _set_if_possible(options, "automated_import_should_detect_type", False)
    normal_method = None
    if hasattr(unreal, "FBXNormalImportMethod"):
        normal_method = getattr(
            unreal.FBXNormalImportMethod,
            "FBXNIM_IMPORT_NORMALS_AND_TANGENTS",
            None,
        )
    normal_generation = None
    if hasattr(unreal, "FBXNormalGenerationMethod"):
        normal_generation = getattr(
            unreal.FBXNormalGenerationMethod,
            "MIKK_T_SPACE",
            None,
        )
    if asset_type == "skeletal_mesh":
        _set_if_possible(options, "import_as_skeletal", True)
        _set_if_possible(options, "import_animations", True)
        if hasattr(unreal, "FBXImportType"):
            _set_if_possible(options, "mesh_type_to_import", unreal.FBXImportType.FBXIT_SKELETAL_MESH)
    else:
        _set_if_possible(options, "import_as_skeletal", False)
        _set_if_possible(options, "import_animations", False)
        if hasattr(unreal, "FBXImportType"):
            _set_if_possible(options, "mesh_type_to_import", unreal.FBXImportType.FBXIT_STATIC_MESH)
        static_data = getattr(options, "static_mesh_import_data", None)
        if static_data:
            _set_if_possible(static_data, "combine_meshes", True)
            _set_if_possible(static_data, "generate_lightmap_u_vs", True)
    import_data = (
        getattr(options, "skeletal_mesh_import_data", None)
        if asset_type == "skeletal_mesh"
        else getattr(options, "static_mesh_import_data", None)
    )
    if import_data is not None:
        if normal_method is not None:
            _set_if_possible(import_data, "normal_import_method", normal_method)
        if normal_generation is not None:
            _set_if_possible(import_data, "normal_generation_method", normal_generation)
    return options


def _texture_options():
    factory = unreal.TextureFactory()
    return factory


def _run_import_tasks(tasks: Iterable[unreal.AssetImportTask]) -> List[str]:
    tasks = list(tasks)
    if not tasks:
        return []
    unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks(tasks)
    imported_paths: List[str] = []
    for task in tasks:
        try:
            imported_paths.extend(list(task.imported_object_paths))
        except Exception:
            pass
    return imported_paths


def _load_asset(path: str):
    try:
        if hasattr(unreal, "EditorAssetLibrary") and not unreal.EditorAssetLibrary.does_asset_exist(path):
            return None
        return unreal.EditorAssetLibrary.load_asset(path)
    except Exception:
        return None


def _preferred_texture_entries(asset: dict) -> List[dict]:
    return preferred_texture_entries(asset)


def _import_textures(asset: dict, package_root: Path, textures_dir: str) -> Dict[str, object]:
    tasks = []
    texture_by_manifest_path = {}
    texture_info_by_manifest_path = {}
    for texture in _preferred_texture_entries(asset):
        rel_path = texture.get("path")
        if not rel_path:
            continue
        filename = str((package_root / rel_path).resolve())
        if not Path(filename).exists():
            unreal.log_warning(f"B2UE Bridge: 贴图不存在，跳过: {filename}")
            continue
        task = _make_import_task(filename, textures_dir, _texture_options())
        tasks.append(task)
        texture_by_manifest_path[rel_path] = task
        texture_info_by_manifest_path[rel_path] = texture
    if not tasks:
        return {}
    _ensure_directory(textures_dir)
    _run_import_tasks(tasks)

    loaded = {}
    for rel_path, task in texture_by_manifest_path.items():
        possible_paths = []
        try:
            possible_paths.extend(list(task.imported_object_paths))
        except Exception:
            pass
        if not possible_paths:
            name = _asset_name_from_path(rel_path)
            possible_paths.append(f"{textures_dir}/{name}.{name}")
        for asset_path in possible_paths:
            asset_obj = _load_asset(asset_path)
            if asset_obj:
                _configure_imported_texture(
                    asset_obj,
                    _canonical_texture_role(texture_info_by_manifest_path.get(rel_path, {})),
                )
                loaded[rel_path] = asset_obj
                break
    return loaded


def _configure_imported_texture(texture, role: str) -> None:
    if texture is None:
        return
    role = str(role or "").lower()
    if role == "normal":
        _set_if_possible(texture, "srgb", False)
        compression = getattr(getattr(unreal, "TextureCompressionSettings", None), "TC_NORMALMAP", None)
        if compression is not None:
            _set_if_possible(texture, "compression_settings", compression)
    elif role in {"roughness", "metallic", "ao", "orm"}:
        _set_if_possible(texture, "srgb", False)
        compression = getattr(getattr(unreal, "TextureCompressionSettings", None), "TC_MASKS", None)
        if compression is not None:
            _set_if_possible(texture, "compression_settings", compression)
    else:
        _set_if_possible(texture, "srgb", True)
    try:
        texture.update_resource()
    except Exception:
        pass
    try:
        unreal.EditorAssetLibrary.save_loaded_asset(texture)
    except Exception:
        pass


def _material_property_for_role(role: str):
    mapping = {
        "base_color": "MP_BASE_COLOR",
        "normal": "MP_NORMAL",
        "roughness": "MP_ROUGHNESS",
        "metallic": "MP_METALLIC",
        "ao": "MP_AMBIENT_OCCLUSION",
        "alpha": "MP_OPACITY",
    }
    prop_name = mapping.get(role)
    if not prop_name or not hasattr(unreal, "MaterialProperty"):
        return None
    return getattr(unreal.MaterialProperty, prop_name, None)


def _texture_uv_channel(texture_info: dict) -> int:
    try:
        return int(texture_info.get("uv_channel_index", 0))
    except Exception:
        return 0


def _reset_material_graph(material) -> None:
    if not hasattr(unreal, "MaterialEditingLibrary"):
        return
    try:
        unreal.MaterialEditingLibrary.delete_all_material_expressions(material)
    except Exception as exc:
        unreal.log_warning(f"B2UE Bridge: 清理旧材质节点失败，将继续追加新节点: {exc}")


def _get_texture_coordinate(material, coordinate_nodes: Dict[int, object], uv_channel_index: int):
    if uv_channel_index in coordinate_nodes:
        return coordinate_nodes[uv_channel_index]
    if not hasattr(unreal, "MaterialExpressionTextureCoordinate"):
        return None
    try:
        node = unreal.MaterialEditingLibrary.create_material_expression(
            material,
            unreal.MaterialExpressionTextureCoordinate,
            -760,
            uv_channel_index * 160,
        )
        _set_if_possible(node, "coordinate_index", uv_channel_index)
        _set_if_possible(node, "CoordinateIndex", uv_channel_index)
        coordinate_nodes[uv_channel_index] = node
        return node
    except Exception as exc:
        unreal.log_warning(f"B2UE Bridge: TextureCoordinate 创建失败: {exc}")
        return None


def _connect_texture_coordinate(texture_sample, coordinate_node) -> None:
    if coordinate_node is None or not hasattr(unreal, "MaterialEditingLibrary"):
        return
    for output_name in ("", "Coordinates", "Coordinate", "UV"):
        for input_name in ("UVs", "Coordinates", "Coordinate", "UV"):
            try:
                unreal.MaterialEditingLibrary.connect_material_expressions(
                    coordinate_node,
                    output_name,
                    texture_sample,
                    input_name,
                )
                return
            except Exception:
                continue
    unreal.log_warning("B2UE Bridge: TextureCoordinate 未能连接到贴图采样器，材质可能仍会使用 UV Channel 0。")


def _connect_texture(material, texture_asset, texture_info: dict, index: int, coordinate_nodes: Dict[int, object]) -> set:
    if not texture_asset or not hasattr(unreal, "MaterialEditingLibrary"):
        return set()
    role = _canonical_texture_role(texture_info)
    prop = _material_property_for_role(role)
    if prop is None and role != "orm":
        return set()
    try:
        expression = unreal.MaterialEditingLibrary.create_material_expression(
            material,
            unreal.MaterialExpressionTextureSample,
            -420,
            index * 180,
        )
        _set_if_possible(expression, "texture", texture_asset)
        uv_channel_index = _texture_uv_channel(texture_info)
        coordinate_node = _get_texture_coordinate(material, coordinate_nodes, uv_channel_index)
        _connect_texture_coordinate(expression, coordinate_node)
        if role == "normal" and hasattr(unreal, "MaterialSamplerType"):
            _set_if_possible(expression, "sampler_type", unreal.MaterialSamplerType.SAMPLERTYPE_NORMAL)
        if role == "orm":
            connected = set()
            for output_name, packed_role in (("R", "ao"), ("G", "roughness"), ("B", "metallic")):
                packed_property = _material_property_for_role(packed_role)
                if packed_property is not None:
                    unreal.MaterialEditingLibrary.connect_material_property(
                        expression, output_name, packed_property
                    )
                    connected.add(packed_role)
            unreal.log(
                f"B2UE Bridge: {texture_info.get('name', 'ORM')} 使用 UV Channel {uv_channel_index}，"
                "R=AO / G=Roughness / B=Metallic"
            )
            return connected | {"orm"}
        output_name = "RGB"
        if role in {"roughness", "metallic", "ao"}:
            output_name = "R"
        unreal.MaterialEditingLibrary.connect_material_property(expression, output_name, prop)
        unreal.log(f"B2UE Bridge: {texture_info.get('name', 'Texture')} 使用 UV Channel {uv_channel_index}")
        return {role}
    except Exception as exc:
        unreal.log_warning(f"B2UE Bridge: 材质贴图连接失败: {exc}")
        return set()


def _connect_property_with_outputs(expression, output_names: Iterable[str], prop) -> bool:
    for output_name in output_names:
        try:
            unreal.MaterialEditingLibrary.connect_material_property(expression, output_name, prop)
            return True
        except Exception:
            continue
    return False


def _has_constant_parameters(material_info: dict) -> bool:
    return any(key in material_info for key in ("base_color", "roughness", "metallic", "alpha"))


def _connect_vector_constant(material, role: str, color_values: List[float], y_pos: int) -> None:
    prop = _material_property_for_role(role)
    if prop is None or not hasattr(unreal, "MaterialExpressionConstant3Vector"):
        return
    values = list(color_values or [0.8, 0.8, 0.8, 1.0])
    while len(values) < 4:
        values.append(1.0)
    try:
        expression = unreal.MaterialEditingLibrary.create_material_expression(
            material,
            unreal.MaterialExpressionConstant3Vector,
            -300,
            y_pos,
        )
        linear_color = unreal.LinearColor(float(values[0]), float(values[1]), float(values[2]), float(values[3]))
        _set_if_possible(expression, "constant", linear_color)
        if not _connect_property_with_outputs(expression, ("", "RGB"), prop):
            unreal.log_warning(f"B2UE Bridge: {role} 常数颜色连接失败。")
    except Exception as exc:
        unreal.log_warning(f"B2UE Bridge: {role} 常数颜色创建失败: {exc}")


def _connect_scalar_constant(material, role: str, value, y_pos: int) -> None:
    prop = _material_property_for_role(role)
    if prop is None or not hasattr(unreal, "MaterialExpressionConstant"):
        return
    try:
        expression = unreal.MaterialEditingLibrary.create_material_expression(
            material,
            unreal.MaterialExpressionConstant,
            -300,
            y_pos,
        )
        _set_if_possible(expression, "r", float(value))
        if not _connect_property_with_outputs(expression, ("",), prop):
            unreal.log_warning(f"B2UE Bridge: {role} 常数连接失败。")
    except Exception as exc:
        unreal.log_warning(f"B2UE Bridge: {role} 常数创建失败: {exc}")


def _set_alpha_blend_mode(material) -> None:
    if not hasattr(unreal, "BlendMode"):
        return
    blend_mode = getattr(unreal.BlendMode, "BLEND_TRANSLUCENT", None)
    if blend_mode is not None:
        _set_if_possible(material, "blend_mode", blend_mode)


def _set_opaque_blend_mode(material) -> None:
    if not hasattr(unreal, "BlendMode"):
        return
    blend_mode = getattr(unreal.BlendMode, "BLEND_OPAQUE", None)
    if blend_mode is not None:
        _set_if_possible(material, "blend_mode", blend_mode)


def _connect_material_constants(material, material_info: dict, connected_roles: set) -> None:
    if not hasattr(unreal, "MaterialEditingLibrary"):
        return
    try:
        use_alpha = bool(float(material_info.get("alpha", 1.0)) < 0.999)
    except Exception:
        use_alpha = bool(material_info.get("use_alpha"))
    y_pos = 760
    if "base_color" in material_info and "base_color" not in connected_roles:
        _connect_vector_constant(material, "base_color", material_info.get("base_color"), y_pos)
        y_pos += 160
    if "roughness" in material_info and "roughness" not in connected_roles:
        _connect_scalar_constant(material, "roughness", material_info.get("roughness", 0.5), y_pos)
        y_pos += 160
    if "metallic" in material_info and "metallic" not in connected_roles:
        _connect_scalar_constant(material, "metallic", material_info.get("metallic", 0.0), y_pos)
        y_pos += 160
    if use_alpha and "alpha" not in connected_roles:
        _set_alpha_blend_mode(material)
        _connect_scalar_constant(material, "alpha", material_info.get("alpha", 1.0), y_pos)
    else:
        _set_opaque_blend_mode(material)


def _material_infos_for_asset(asset: dict) -> List[dict]:
    return material_infos_for_asset(asset)


def _textures_by_material(asset: dict) -> Dict[str, List[dict]]:
    result: Dict[str, List[dict]] = {}
    for texture in _preferred_texture_entries(asset):
        result.setdefault(texture.get("material", ""), []).append(texture)
    return result


def _ue_asset_path(asset) -> str:
    if asset is None:
        return ""
    try:
        return str(asset.get_path_name()).split(".", 1)[0]
    except Exception:
        return ""


def _build_material_slot_metadata(
    material_info: dict,
    texture_infos: Iterable[dict],
    texture_assets: Dict[str, object],
) -> dict:
    texture_paths: Dict[str, str] = {}
    uv_channel_index = 0
    found_uv = False
    for texture_info in texture_infos:
        role = _canonical_texture_role(texture_info)
        texture_path = _ue_asset_path(texture_assets.get(texture_info.get("path")))
        if role not in texture_paths and texture_path:
            texture_paths[role] = texture_path
        if not found_uv:
            uv_channel_index = _texture_uv_channel(texture_info)
            found_uv = True

    base_color = list(material_info.get("base_color") or [0.8, 0.8, 0.8, 1.0])
    while len(base_color) < 4:
        base_color.append(1.0)
    return {
        "schema_version": B2UE_MATERIAL_METADATA_VERSION,
        "source_material": material_info.get("source_name") or material_info.get("name") or "Material",
        "slot_index": int(material_info.get("slot_index", 0)),
        "base_color": [float(value) for value in base_color[:4]],
        "roughness": float(material_info.get("roughness", 0.5)),
        "metallic": float(material_info.get("metallic", 0.0)),
        "alpha": float(material_info.get("alpha", 1.0)),
        "textures": texture_paths,
        "uv_channel_index": int(uv_channel_index),
    }


def _set_material_slot_metadata(
    material,
    material_info: dict,
    texture_infos: Iterable[dict],
    texture_assets: Dict[str, object],
) -> None:
    payload = _build_material_slot_metadata(material_info, texture_infos, texture_assets)
    try:
        unreal.EditorAssetLibrary.set_metadata_tag(
            material,
            B2UE_MATERIAL_METADATA,
            json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")),
        )
    except Exception as exc:
        unreal.log_warning(f"B2UE Bridge: 材质元数据写入失败 [{payload['source_material']}]: {exc}")


def _create_materials(asset: dict, materials_dir: str, texture_assets: Dict[str, object]) -> Dict[str, object]:
    _ensure_directory(materials_dir)
    factory = unreal.MaterialFactoryNew()
    asset_tools = unreal.AssetToolsHelpers.get_asset_tools()
    created = {}
    textures_by_material = _textures_by_material(asset)
    material_infos = _material_infos_for_asset(asset)

    for material_info in material_infos:
        material_name = material_info.get("name") or "M_B2UE"
        material_path = f"{materials_dir}/{material_name}.{material_name}"
        material = _load_asset(material_path)
        if material is None:
            material = asset_tools.create_asset(material_name, materials_dir, unreal.Material, factory)
        if material is None:
            continue
        if textures_by_material.get(material_name) or _has_constant_parameters(material_info):
            _reset_material_graph(material)
        coordinate_nodes: Dict[int, object] = {}
        connected_roles = set()
        material_textures = textures_by_material.get(material_name, [])
        has_orm = any(_canonical_texture_role(texture) == "orm" for texture in material_textures)
        for index, texture in enumerate(material_textures):
            role = _canonical_texture_role(texture)
            if has_orm and role in {"roughness", "metallic", "ao"}:
                continue
            texture_asset = texture_assets.get(texture.get("path"))
            connected_roles.update(
                _connect_texture(material, texture_asset, texture, index, coordinate_nodes)
            )
        _connect_material_constants(material, material_info, connected_roles)
        _set_material_slot_metadata(material, material_info, material_textures, texture_assets)
        for warning in material_info.get("warnings", []) or []:
            unreal.log_warning(f"B2UE Bridge material warning [{material_name}]: {warning}")
        try:
            unreal.MaterialEditingLibrary.layout_material_expressions(material)
            unreal.MaterialEditingLibrary.recompile_material(material)
        except Exception:
            pass
        try:
            unreal.EditorAssetLibrary.save_loaded_asset(material)
        except Exception:
            pass
        created[material_name] = material
    return created


def _canonical_texture_role(texture_info: dict) -> str:
    role = str(texture_info.get("role") or "").strip().lower()
    aliases = {
        "basecolor": "base_color",
        "albedo": "base_color",
        "diffuse": "base_color",
        "ambient_occlusion": "ao",
        "occlusion": "ao",
        "metalness": "metallic",
        "opacity": "alpha",
    }
    role = aliases.get(role, role)
    if role in {"base_color", "normal", "roughness", "metallic", "ao", "orm", "alpha"}:
        return role

    hint = " ".join(
        str(texture_info.get(key) or "").lower()
        for key in ("name", "path", "material")
    )
    for token, inferred in (
        ("basecolor", "base_color"),
        ("base_color", "base_color"),
        ("albedo", "base_color"),
        ("diffuse", "base_color"),
        ("normal", "normal"),
        ("roughness", "roughness"),
        ("metallic", "metallic"),
        ("metalness", "metallic"),
        ("orm", "orm"),
        ("ambientocclusion", "ao"),
        ("ambient_occlusion", "ao"),
        ("opacity", "alpha"),
        ("alpha", "alpha"),
    ):
        if token in hint:
            return inferred
    return role or "unknown"


def _clean_material_key(value) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    cleaned = "".join(char if char.isalnum() or char == "_" else "_" for char in text)
    while "__" in cleaned:
        cleaned = cleaned.replace("__", "_")
    return cleaned.strip("_")


def _unique_material_list(materials: Dict[str, object]) -> List[object]:
    result = []
    seen = set()
    for material in materials.values():
        if not material:
            continue
        key = str(material.get_path_name()) if hasattr(material, "get_path_name") else str(id(material))
        if key in seen:
            continue
        seen.add(key)
        result.append(material)
    return result


def _material_lookup(materials: Dict[str, object], asset_manifest: Optional[dict] = None) -> Dict[str, object]:
    lookup: Dict[str, object] = {}
    for key, material in materials.items():
        for alias in (key, _clean_material_key(key)):
            if alias:
                lookup[alias] = material

    for info in (asset_manifest or {}).get("materials", []) or []:
        primary = info.get("name") or ""
        material = materials.get(primary)
        if not material:
            continue
        aliases = {
            primary,
            info.get("source_name") or "",
            _clean_material_key(primary),
            _clean_material_key(info.get("source_name") or ""),
            f"M_{primary}",
            f"M_{_clean_material_key(primary)}",
        }
        for alias in aliases:
            if alias:
                lookup[alias] = material
    return lookup


def _asset_material_slot_names(asset) -> List[str]:
    try:
        return [str(name) for name in asset.get_material_slot_names()]
    except Exception:
        return []


def _assign_materials(imported_asset_paths: Iterable[str], materials: Dict[str, object], asset_manifest: Optional[dict] = None) -> None:
    if not materials:
        return
    material_list = _unique_material_list(materials)
    lookup = _material_lookup(materials, asset_manifest)
    for asset_path in imported_asset_paths:
        asset = _load_asset(asset_path)
        if asset is None or not hasattr(asset, "set_material"):
            continue
        matched_any = False
        slot_names = _asset_material_slot_names(asset)
        for index, slot_name in enumerate(slot_names):
            material = lookup.get(slot_name) or lookup.get(_clean_material_key(slot_name))
            if not material:
                continue
            try:
                asset.set_material(index, material)
                matched_any = True
            except Exception as exc:
                unreal.log_warning(f"B2UE Bridge: 按槽名赋材质失败 [{slot_name}]: {exc}")
        if matched_any:
            unreal.log(f"B2UE Bridge: {asset.get_name()} 已按材质槽名匹配材质。")
            continue
        for index, material in enumerate(material_list):
            try:
                asset.set_material(index, material)
            except Exception:
                break


def _assign_baked_materials(imported_asset_paths: Iterable[str], asset_manifest: dict, materials: Dict[str, object]) -> None:
    if not materials:
        return
    slot_to_material = {}
    for material_info in _material_infos_for_asset(asset_manifest):
        try:
            slot_index = int(material_info.get("slot_index", 0))
        except Exception:
            slot_index = 0
        material = materials.get(material_info.get("name") or "")
        if material:
            slot_to_material[slot_index] = material

    for texture in asset_manifest.get("baked_textures") or []:
        try:
            slot_index = int(texture.get("slot_index", 0))
        except Exception:
            slot_index = 0
        if slot_index in slot_to_material:
            continue
        baked_material = texture.get("baked_material") or f"{asset_manifest.get('name', 'Asset')}_Baked"
        material = materials.get(texture.get("material") or "") or materials.get(f"M_{baked_material}")
        if material:
            slot_to_material[slot_index] = material

    if not slot_to_material:
        _assign_materials(imported_asset_paths, materials, asset_manifest)
        return

    for asset_path in imported_asset_paths:
        asset = _load_asset(asset_path)
        if asset is None or not hasattr(asset, "set_material"):
            continue
        for slot_index, material in sorted(slot_to_material.items()):
            try:
                asset.set_material(slot_index, material)
            except Exception as exc:
                unreal.log_warning(f"B2UE Bridge: Slot {slot_index} 材质赋值失败: {exc}")


def _import_mesh(asset: dict, package_root: Path, meshes_dir: str, animations_dir: str) -> List[str]:
    fbx_rel = asset.get("fbx")
    if not fbx_rel:
        return []
    fbx_path = str((package_root / fbx_rel).resolve())
    if not Path(fbx_path).exists():
        unreal.log_warning(f"B2UE Bridge: FBX 不存在，跳过: {fbx_path}")
        return []
    destination = animations_dir if asset.get("type") == "animation" else meshes_dir
    _ensure_directory(destination)
    task = _make_import_task(fbx_path, destination, _fbx_options(asset.get("type", "static_mesh")))
    return _run_import_tasks([task])


def _import_one_asset(
    asset: dict,
    package_root: Path,
    import_paths: Dict[str, str],
    counters: Optional[Dict[str, int]] = None,
) -> List[str]:
    asset_name = asset.get("name", "Asset")
    imported_mesh_paths = _import_mesh(
        asset,
        package_root,
        import_paths["meshes"],
        import_paths["meshes"],
    )
    texture_assets = _import_textures(asset, package_root, import_paths.get("textures") or import_paths["root"])
    material_assets = _create_materials(asset, import_paths["materials"], texture_assets)
    if asset.get("baked_textures"):
        _assign_baked_materials(imported_mesh_paths, asset, material_assets)
    else:
        _assign_materials(imported_mesh_paths, material_assets, asset)

    for warning in asset.get("warnings", []):
        unreal.log_warning(f"B2UE Bridge manifest warning [{asset_name}]: {warning}")
    if counters is not None:
        counters["textures"] = counters.get("textures", 0) + len(texture_assets)
        counters["materials"] = counters.get("materials", 0) + len(material_assets)
        counters["warnings"] = counters.get("warnings", 0) + len(asset.get("warnings", []) or [])
        counters["warnings"] += sum(
            len(material.get("warnings", []) or [])
            for material in asset.get("materials", []) or []
        )
    return imported_mesh_paths


def _load_imported_static_mesh(asset: dict, destination: str, imported_paths: Iterable[str]):
    candidates = list(imported_paths)
    asset_name = asset.get("name") or "Asset"
    candidates.append(f"{destination}/{asset_name}.{asset_name}")
    for path in candidates:
        loaded = _load_asset(path)
        if loaded is None:
            continue
        if hasattr(unreal, "StaticMesh") and isinstance(loaded, unreal.StaticMesh):
            return loaded
    return None


def _blueprint_metadata(blueprint) -> str:
    try:
        return str(unreal.EditorAssetLibrary.get_metadata_tag(blueprint, B2UE_BLUEPRINT_METADATA) or "")
    except Exception:
        return ""


def _set_blueprint_metadata(blueprint) -> None:
    try:
        unreal.EditorAssetLibrary.set_metadata_tag(blueprint, B2UE_BLUEPRINT_METADATA, "true")
    except Exception as exc:
        unreal.log_warning(f"B2UE Bridge: 蓝图来源标记写入失败: {exc}")


def _create_or_load_blueprint(blueprint_info: dict, destination: str):
    asset_name = blueprint_info.get("asset_name") or f"BP_{blueprint_info.get('name', 'B2UE')}"
    asset_name = _asset_name_from_path(asset_name)
    asset_path = f"{destination}/{asset_name}.{asset_name}"
    blueprint = _load_asset(asset_path)
    if blueprint is not None:
        if _blueprint_metadata(blueprint).lower() != "true":
            unreal.log_error(
                f"B2UE Bridge: {asset_path} 已存在但不是 B2UE 生成的蓝图，为保护用户资产已跳过覆盖。"
            )
            return None
        return blueprint

    try:
        factory = unreal.BlueprintFactory()
        _set_if_possible(factory, "parent_class", unreal.Actor)
        blueprint = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            asset_name,
            destination,
            unreal.Blueprint,
            factory,
        )
    except Exception as exc:
        unreal.log_error(f"B2UE Bridge: 创建蓝图 {asset_name} 失败: {exc}")
        return None
    if blueprint is not None:
        _set_blueprint_metadata(blueprint)
    return blueprint


def _gather_blueprint_handles(subsystem, blueprint) -> List[object]:
    for method_name in (
        "k2_gather_subobject_data_for_blueprint",
        "gather_subobject_data_for_blueprint",
    ):
        method = getattr(subsystem, method_name, None)
        if method is None:
            continue
        try:
            result = method(blueprint)
            if isinstance(result, tuple):
                for item in result:
                    if isinstance(item, (list, tuple)):
                        return list(item)
            return list(result or [])
        except Exception:
            continue
    return []


def _subobject_data(handle):
    library = getattr(unreal, "SubobjectDataBlueprintFunctionLibrary", None)
    if library is None:
        return None
    try:
        return library.get_data(handle)
    except Exception:
        return None


def _subobject_object(handle, blueprint):
    library = getattr(unreal, "SubobjectDataBlueprintFunctionLibrary", None)
    data = _subobject_data(handle)
    if library is None or data is None:
        return None
    for method_name, args in (
        ("get_object_for_blueprint", (data, blueprint)),
        ("get_object", (data,)),
    ):
        method = getattr(library, method_name, None)
        if method is None:
            continue
        try:
            return method(*args)
        except Exception:
            continue
    return None


def _is_default_scene_root(handle) -> bool:
    library = getattr(unreal, "SubobjectDataBlueprintFunctionLibrary", None)
    data = _subobject_data(handle)
    if library is None or data is None:
        return False
    try:
        return bool(library.is_default_scene_root(data))
    except Exception:
        return False


def _component_has_generated_tag(component) -> bool:
    if component is None:
        return False
    try:
        tags = component.get_editor_property("component_tags") or []
        return any(str(tag) == B2UE_GENERATED_TAG for tag in tags)
    except Exception:
        return False


def _remove_generated_components(subsystem, blueprint) -> object:
    handles = _gather_blueprint_handles(subsystem, blueprint)
    if not handles:
        return None
    context_handle = handles[0]
    root_handle = next((handle for handle in handles if _is_default_scene_root(handle)), context_handle)
    generated = []
    seen_generated_objects = set()
    for handle in handles:
        if _is_default_scene_root(handle):
            continue
        component = _subobject_object(handle, blueprint)
        if not _component_has_generated_tag(component):
            continue
        try:
            object_key = component.get_path_name()
        except Exception:
            object_key = str(component)
        if object_key in seen_generated_objects:
            continue
        seen_generated_objects.add(object_key)
        generated.append(handle)
    if generated:
        try:
            library = getattr(unreal, "SubobjectDataBlueprintFunctionLibrary", None)
            top_level_generated = generated
            if library is not None:
                top_level_generated = []
                for handle in generated:
                    data = _subobject_data(handle)
                    try:
                        parent = library.get_parent_handle(data) if data is not None else None
                    except Exception:
                        parent = None
                    if parent is None or not any(parent == candidate for candidate in generated):
                        top_level_generated.append(handle)
            subsystem.delete_subobjects(context_handle, top_level_generated, blueprint)
        except Exception as exc:
            unreal.log_warning(f"B2UE Bridge: 清理旧蓝图组件失败: {exc}")
    refreshed = _gather_blueprint_handles(subsystem, blueprint)
    return next((handle for handle in refreshed if _is_default_scene_root(handle)), refreshed[0] if refreshed else root_handle)


def _add_generated_tag(component) -> None:
    try:
        tags = list(component.get_editor_property("component_tags") or [])
        if not any(str(tag) == B2UE_GENERATED_TAG for tag in tags):
            tags.append(unreal.Name(B2UE_GENERATED_TAG))
        component.set_editor_property("component_tags", tags)
    except Exception as exc:
        unreal.log_warning(f"B2UE Bridge: 组件标记写入失败: {exc}")


def _add_blueprint_component(subsystem, blueprint, parent_handle, component_info: dict):
    component_type = component_info.get("component_type")
    if component_type == "static_mesh":
        component_class = unreal.StaticMeshComponent
    elif component_type == "child_actor":
        component_class = getattr(unreal, "ChildActorComponent", unreal.SceneComponent)
    else:
        component_class = unreal.SceneComponent
    try:
        params = unreal.AddNewSubobjectParams()
        _set_if_possible(params, "parent_handle", parent_handle)
        _set_if_possible(params, "new_class", component_class)
        _set_if_possible(params, "blueprint_context", blueprint)
        _set_if_possible(params, "conform_transform_to_parent", True)
        result = subsystem.add_new_subobject(params)
        handle = result[0] if isinstance(result, tuple) else result
    except Exception as exc:
        unreal.log_error(
            f"B2UE Bridge: 创建组件 {component_info.get('component_name', 'Component')} 失败: {exc}"
        )
        return None, None

    component_name = component_info.get("component_name") or "B2UE_Component"
    try:
        subsystem.rename_subobject(handle, component_name)
    except Exception as exc:
        unreal.log_warning(f"B2UE Bridge: 组件重命名失败 [{component_name}]: {exc}")
    component = _subobject_object(handle, blueprint)
    if component is not None:
        _add_generated_tag(component)
        if hasattr(unreal, "ComponentMobility"):
            _set_if_possible(component, "mobility", unreal.ComponentMobility.STATIC)
    return handle, component


def _dict_float(values: dict, key: str, default: float) -> float:
    try:
        return float((values or {}).get(key, default))
    except Exception:
        return default


def _quat_to_rotator(quaternion):
    method = getattr(quaternion, "rotator", None)
    if method is not None:
        try:
            return method()
        except Exception:
            pass
    for library_name in ("MathLibrary", "KismetMathLibrary"):
        library = getattr(unreal, library_name, None)
        method = getattr(library, "quat_rotator", None) if library else None
        if method is not None:
            try:
                return method(quaternion)
            except Exception:
                continue
    return unreal.Rotator(0.0, 0.0, 0.0)


def _apply_component_transform(component, transform_info: dict) -> None:
    if component is None:
        return
    location_info = transform_info.get("location") or {}
    rotation_info = transform_info.get("rotation") or {}
    scale_info = transform_info.get("scale") or {}
    location = unreal.Vector(
        _dict_float(location_info, "x", 0.0),
        _dict_float(location_info, "y", 0.0),
        _dict_float(location_info, "z", 0.0),
    )
    quaternion = unreal.Quat(
        _dict_float(rotation_info, "x", 0.0),
        _dict_float(rotation_info, "y", 0.0),
        _dict_float(rotation_info, "z", 0.0),
        _dict_float(rotation_info, "w", 1.0),
    )
    scale = unreal.Vector(
        _dict_float(scale_info, "x", 1.0),
        _dict_float(scale_info, "y", 1.0),
        _dict_float(scale_info, "z", 1.0),
    )
    _set_if_possible(component, "relative_location", location)
    _set_if_possible(component, "relative_rotation", _quat_to_rotator(quaternion))
    _set_if_possible(component, "relative_scale3d", scale)


def _compile_blueprint(blueprint) -> None:
    try:
        if hasattr(unreal, "BlueprintEditorLibrary"):
            unreal.BlueprintEditorLibrary.compile_blueprint(blueprint)
        elif hasattr(unreal, "KismetEditorUtilities"):
            unreal.KismetEditorUtilities.compile_blueprint(blueprint)
    except Exception as exc:
        unreal.log_warning(f"B2UE Bridge: 蓝图编译失败: {exc}")


def _generated_class_for_blueprint(blueprint):
    if blueprint is None:
        return None
    method = getattr(blueprint, "generated_class", None)
    if method is not None:
        try:
            return method()
        except Exception:
            pass
    try:
        return blueprint.get_editor_property("generated_class")
    except Exception:
        return None


def _create_blueprint(
    blueprint_info: dict,
    destination: str,
    imported_meshes: Dict[str, object],
    imported_blueprints: Optional[Dict[str, object]] = None,
) -> bool:
    if not hasattr(unreal, "SubobjectDataSubsystem"):
        unreal.log_error("B2UE Bridge: 当前 UE 版本没有 SubobjectDataSubsystem，无法创建组件蓝图。")
        return False
    blueprint = _create_or_load_blueprint(blueprint_info, destination)
    if blueprint is None:
        return False
    subsystem = unreal.get_engine_subsystem(unreal.SubobjectDataSubsystem)
    root_handle = _remove_generated_components(subsystem, blueprint)
    if root_handle is None:
        unreal.log_error(f"B2UE Bridge: 无法取得 {blueprint_info.get('asset_name')} 的蓝图根组件。")
        return False

    component_handles: Dict[str, object] = {}
    for component_info in blueprint_info.get("components") or []:
        component_name = component_info.get("component_name") or "B2UE_Component"
        parent_name = component_info.get("parent_component") or ""
        parent_handle = component_handles.get(parent_name, root_handle)
        handle, component = _add_blueprint_component(
            subsystem,
            blueprint,
            parent_handle,
            component_info,
        )
        if handle is None:
            continue
        component_handles[component_name] = handle
        if component_info.get("component_type") == "static_mesh":
            mesh_asset = imported_meshes.get(component_info.get("asset_name") or "")
            if mesh_asset is None:
                unreal.log_warning(
                    f"B2UE Bridge: 组件 {component_name} 找不到 Static Mesh "
                    f"{component_info.get('asset_name', '')}。"
                )
            else:
                if hasattr(component, "set_static_mesh"):
                    try:
                        component.set_static_mesh(mesh_asset)
                    except Exception:
                        _set_if_possible(component, "static_mesh", mesh_asset)
                else:
                    _set_if_possible(component, "static_mesh", mesh_asset)
        elif component_info.get("component_type") == "child_actor":
            child_asset_name = component_info.get("asset_name") or ""
            child_blueprint = (imported_blueprints or {}).get(child_asset_name)
            if child_blueprint is None and child_asset_name:
                child_blueprint = _load_asset(
                    f"{destination}/{child_asset_name}.{child_asset_name}"
                )
            child_class = _generated_class_for_blueprint(child_blueprint)
            if child_class is None:
                unreal.log_warning(
                    f"B2UE Bridge: 总装组件 {component_name} 找不到子蓝图 {child_asset_name}。"
                )
            else:
                _set_if_possible(component, "child_actor_class", child_class)
        _apply_component_transform(component, component_info.get("relative_transform") or {})

    for warning in blueprint_info.get("warnings") or []:
        unreal.log_warning(f"B2UE Bridge blueprint warning: {warning}")
    _compile_blueprint(blueprint)
    try:
        unreal.EditorAssetLibrary.save_loaded_asset(blueprint)
    except Exception:
        pass
    unreal.log(
        f"B2UE Bridge: 蓝图 {blueprint_info.get('asset_name')} 已生成，"
        f"包含 {len(component_handles)} 个组件。"
    )
    return True


def import_manifest(
    path: str,
    destination: Optional[str] = None,
    master_material=None,
) -> bool:
    manifest_path = Path(path).resolve()
    if not manifest_path.exists():
        unreal.log_error(f"B2UE Bridge: manifest 不存在: {manifest_path}")
        return False

    with manifest_path.open("r", encoding="utf-8") as handle:
        manifest = json.load(handle)

    destination = _normalize_destination(destination or manifest.get("unreal_destination"))
    package_root = Path(manifest.get("export_root") or manifest_path.parent).resolve()
    assets = manifest.get("assets", [])
    blueprints = manifest.get("blueprints") or []
    import_paths = build_import_paths(destination, _manifest_has_textures(assets))
    _ensure_directory(import_paths["root"])
    _ensure_directory(import_paths["meshes"])
    _ensure_directory(import_paths["materials"])
    if import_paths["textures"]:
        _ensure_directory(import_paths["textures"])
    if master_material is not None:
        unreal.log_warning(
            "B2UE Bridge 2.6 不再绑定母材质，master_material 参数已忽略；"
            "请在导入完成后使用 Master Material Converter。"
        )
    unreal.log(f"B2UE Bridge: 开始导入 {manifest_path} -> {destination}")

    imported_meshes: Dict[str, object] = {}
    imported_mesh_paths: List[str] = []
    counters = {"materials": 0, "textures": 0, "warnings": 0}
    for asset in assets:
        imported_paths = _import_one_asset(asset, package_root, import_paths, counters)
        imported_mesh = _load_imported_static_mesh(asset, import_paths["meshes"], imported_paths)
        if imported_mesh is not None:
            imported_meshes[asset.get("name") or "Asset"] = imported_mesh
            path_value = _ue_asset_path(imported_mesh)
            if path_value:
                imported_mesh_paths.append(path_value)

    blueprint_success = 0
    imported_blueprints: Dict[str, object] = {}
    try:
        ordered_blueprints = order_blueprints(
            blueprints,
            str(manifest.get("schema_version") or ""),
        )
    except ValueError as exc:
        unreal.log_error(f"B2UE Bridge: Manifest 蓝图依赖无效：{exc}")
        return False
    for blueprint_info in ordered_blueprints:
        if _create_blueprint(
            blueprint_info,
            import_paths["root"],
            imported_meshes,
            imported_blueprints,
        ):
            blueprint_success += 1
            asset_name = blueprint_info.get("asset_name") or f"BP_{blueprint_info.get('name', 'B2UE')}"
            loaded_blueprint = _load_asset(
                f"{import_paths['root']}/{asset_name}.{asset_name}"
            )
            if loaded_blueprint is not None:
                imported_blueprints[asset_name] = loaded_blueprint

    unreal.EditorAssetLibrary.save_directory(import_paths["root"])
    if imported_mesh_paths and not unreal.SystemLibrary.is_unattended():
        try:
            unreal.EditorAssetLibrary.sync_browser_to_objects(imported_mesh_paths)
        except Exception as exc:
            unreal.log_warning(f"B2UE Bridge: 无法在内容浏览器定位新网格: {exc}")
    instance_count = sum(
        1
        for blueprint in blueprints
        for component in blueprint.get("components") or []
        if component.get("component_type") == "child_actor"
    )
    dependency_text = f" Collection Child Actor {instance_count}。" if instance_count else ""
    unreal.log(
        f"B2UE Bridge: 导入完成：网格 {len(imported_meshes)}、"
        f"材质 {counters['materials']}、贴图 {counters['textures']}、"
        f"蓝图 {blueprint_success}/{len(blueprints)}、警告 {counters['warnings']}。"
        f"{dependency_text}"
    )
    return True


def _manifest_from_tk_dialog() -> Optional[str]:
    try:
        import tkinter as tk
        from tkinter import filedialog

        root = tk.Tk()
        root.withdraw()
        root.attributes("-topmost", True)
        path = filedialog.askopenfilename(
            title="选择 B2UE manifest.json",
            filetypes=[("B2UE Manifest", "manifest.json"), ("JSON", "*.json"), ("All Files", "*.*")],
        )
        root.destroy()
        return path or None
    except Exception as exc:
        unreal.log_warning(f"B2UE Bridge: 文件选择窗口不可用: {exc}")
        return None


def _current_content_browser_folder() -> str:
    subsystem_class = getattr(unreal, "ContentBrowserSubsystem", None)
    if subsystem_class is not None:
        try:
            subsystem = unreal.get_editor_subsystem(subsystem_class)
            folders = list(subsystem.get_selected_path_view_folders())
            if folders:
                return _normalize_destination(str(folders[0]))
        except Exception:
            pass
    library = getattr(unreal, "EditorUtilityLibrary", None)
    method = getattr(library, "get_current_content_browser_path", None) if library else None
    if method is not None:
        try:
            return _normalize_destination(str(method()))
        except Exception:
            pass
    return ""


def _content_folder_choices(initial_destination: str) -> List[str]:
    folders = {DEFAULT_DESTINATION, _normalize_destination(initial_destination)}
    current = _current_content_browser_folder()
    if current:
        folders.add(current)
    try:
        for raw_path in unreal.EditorAssetLibrary.list_assets("/Game", recursive=True, include_folder=True):
            path = str(raw_path).replace("\\", "/").rstrip("/")
            package_path = path.split(".", 1)[0]
            try:
                if unreal.EditorAssetLibrary.does_directory_exist(package_path):
                    folder = package_path
                else:
                    folder = package_path.rsplit("/", 1)[0]
            except Exception:
                folder = package_path.rsplit("/", 1)[0]
            while folder.startswith("/Game"):
                folders.add(folder)
                if folder == "/Game" or "/" not in folder[6:]:
                    break
                folder = folder.rsplit("/", 1)[0]
    except Exception as exc:
        unreal.log_warning(f"B2UE Bridge: 读取 UE 内容文件夹列表失败: {exc}")
    return sorted(folder for folder in folders if folder.startswith("/Game"))


def _choose_tk_value(parent, title: str, values: List[str], current: str = "") -> Optional[str]:
    import tkinter as tk
    from tkinter import ttk

    selected = {"value": None}
    dialog = tk.Toplevel(parent)
    dialog.title(title)
    dialog.geometry("680x460")
    dialog.transient(parent)
    dialog.grab_set()
    search_var = tk.StringVar()
    listbox = tk.Listbox(dialog, activestyle="dotbox")

    def refresh(*_args):
        needle = search_var.get().strip().lower()
        listbox.delete(0, tk.END)
        for value in values:
            if not needle or needle in value.lower():
                listbox.insert(tk.END, value)
        if current:
            for index in range(listbox.size()):
                if listbox.get(index) == current:
                    listbox.selection_set(index)
                    listbox.see(index)
                    break

    def confirm(*_args):
        selection = listbox.curselection()
        if not selection:
            return
        selected["value"] = listbox.get(selection[0])
        dialog.destroy()

    ttk.Label(dialog, text="搜索").pack(anchor="w", padx=12, pady=(12, 4))
    search_entry = ttk.Entry(dialog, textvariable=search_var)
    search_entry.pack(fill="x", padx=12)
    listbox.pack(fill="both", expand=True, padx=12, pady=10)
    button_row = ttk.Frame(dialog)
    button_row.pack(fill="x", padx=12, pady=(0, 12))
    ttk.Button(button_row, text="确定", command=confirm).pack(side="right")
    ttk.Button(button_row, text="取消", command=dialog.destroy).pack(side="right", padx=(0, 8))
    search_var.trace_add("write", refresh)
    listbox.bind("<Double-Button-1>", confirm)
    refresh()
    search_entry.focus_set()
    parent.wait_window(dialog)
    return selected["value"]


def _import_options_from_tk_dialog(manifest_path: str) -> Optional[str]:
    try:
        import tkinter as tk
        from tkinter import messagebox, ttk

        with Path(manifest_path).open("r", encoding="utf-8") as handle:
            manifest = json.load(handle)
        initial_destination = _normalize_destination(manifest.get("unreal_destination"))
        folder_choices = _content_folder_choices(initial_destination)
        root = tk.Tk()
        root.title("B2UE Bridge 导入设置")
        root.geometry("760x280")
        root.resizable(False, False)
        root.attributes("-topmost", True)
        result = {"value": None}
        destination_var = tk.StringVar(value=_current_content_browser_folder() or initial_destination)
        new_folder_var = tk.StringVar()

        frame = ttk.Frame(root, padding=16)
        frame.pack(fill="both", expand=True)
        ttk.Label(frame, text="Manifest").grid(row=0, column=0, sticky="w", pady=6)
        ttk.Label(frame, text=str(manifest_path), wraplength=590).grid(
            row=0, column=1, columnspan=2, sticky="w", pady=6
        )

        ttk.Label(frame, text="UE目标文件夹").grid(row=1, column=0, sticky="w", pady=6)
        destination_combo = ttk.Combobox(frame, textvariable=destination_var, values=folder_choices)
        destination_combo.grid(row=1, column=1, sticky="ew", pady=6)

        def choose_folder():
            value = _choose_tk_value(root, "选择 UE 内容文件夹", folder_choices, destination_var.get())
            if value:
                destination_var.set(value)

        ttk.Button(frame, text="选择文件夹...", command=choose_folder).grid(row=1, column=2, padx=(8, 0), pady=6)

        ttk.Label(frame, text="新建子文件夹").grid(row=2, column=0, sticky="w", pady=6)
        ttk.Entry(frame, textvariable=new_folder_var).grid(row=2, column=1, sticky="ew", pady=6)

        def append_new_folder():
            name = "".join(
                char if char.isalnum() or char == "_" else "_"
                for char in new_folder_var.get().strip()
            ).strip("_")
            if not name:
                messagebox.showwarning("B2UE Bridge", "请输入新文件夹名称。", parent=root)
                return
            destination_var.set(_normalize_destination(destination_var.get()) + "/" + name)
            new_folder_var.set("")

        ttk.Button(frame, text="使用新文件夹", command=append_new_folder).grid(row=2, column=2, padx=(8, 0), pady=6)

        ttk.Label(
            frame,
            text="蓝图会放在目标文件夹第一级；Meshes、Materials、Textures 与蓝图平级。\n"
                 "如需绑定母材质，请在导入后使用 Master Material Converter。"
        ).grid(row=3, column=0, columnspan=3, sticky="w", pady=(12, 6))

        def confirm_import():
            destination = _normalize_destination(destination_var.get())
            result["value"] = destination
            root.destroy()

        button_row = ttk.Frame(frame)
        button_row.grid(row=4, column=0, columnspan=3, sticky="e", pady=(18, 0))
        ttk.Button(button_row, text="取消", command=root.destroy).pack(side="right")
        ttk.Button(button_row, text="开始导入", command=confirm_import).pack(side="right", padx=(0, 8))
        frame.columnconfigure(1, weight=1)
        root.mainloop()
        return result["value"]
    except Exception as exc:
        unreal.log_warning(f"B2UE Bridge: 导入设置窗口不可用: {exc}")
        return None


def prompt_and_import_manifest() -> bool:
    path = os.environ.get("B2UE_MANIFEST") or _manifest_from_tk_dialog()
    if not path:
        unreal.log_warning(
            "B2UE Bridge: 未选择 manifest。也可以在 UE Python 控制台运行 "
            "from b2ue_bridge.importer import import_manifest; import_manifest(r'完整manifest路径')"
        )
        return False
    options = _import_options_from_tk_dialog(path)
    if not options:
        unreal.log_warning("B2UE Bridge: 已取消导入。")
        return False
    return import_manifest(path, destination=options)
