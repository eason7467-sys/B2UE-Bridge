import tempfile
import unittest
import importlib.util
from pathlib import Path

MANIFEST_PATH = Path(__file__).resolve().parents[1] / "blender_addon" / "b2ue_bridge" / "manifest.py"
spec = importlib.util.spec_from_file_location("b2ue_manifest", MANIFEST_PATH)
b2ue_manifest = importlib.util.module_from_spec(spec)
spec.loader.exec_module(b2ue_manifest)

SCHEMA_VERSION = b2ue_manifest.SCHEMA_VERSION
build_manifest = b2ue_manifest.build_manifest
new_asset_record = b2ue_manifest.new_asset_record
normalize_unreal_destination = b2ue_manifest.normalize_unreal_destination
sanitize_asset_name = b2ue_manifest.sanitize_asset_name
validate_manifest = b2ue_manifest.validate_manifest
write_manifest = b2ue_manifest.write_manifest


class ManifestTests(unittest.TestCase):
    def test_sanitize_asset_name(self):
        self.assertEqual(sanitize_asset_name("My Chair 01"), "My_Chair_01")
        self.assertEqual(sanitize_asset_name("123"), "A_123")
        self.assertEqual(sanitize_asset_name(""), "Asset")
        self.assertEqual(sanitize_asset_name("中文名", ""), "")

    def test_normalize_unreal_destination(self):
        self.assertEqual(normalize_unreal_destination("Props"), "/Game/Props")
        self.assertEqual(normalize_unreal_destination("/Game/B2UE/"), "/Game/B2UE")

    def test_build_manifest_static_and_skeletal(self):
        static_asset = new_asset_record("Chair", "static_mesh")
        static_asset.update(
            {
                "fbx": "Meshes/Chair.fbx",
                "lods": ["Chair_LOD0", "Chair_LOD1"],
                "collisions": ["UCX_Chair_01"],
                "source_objects": ["ChairBody", "ChairLegs"],
                "materials": [
                    {
                        "name": "Paint",
                        "base_color": [0.2, 0.4, 0.8, 1.0],
                        "roughness": 0.65,
                        "metallic": 0.0,
                        "alpha": 1.0,
                        "use_alpha": False,
                    }
                ],
                "textures": [{"role": "base_color", "path": "Textures/Chair/T_Chair_BaseColor.png"}],
                "baked_textures": [
                    {
                        "name": "T_Chair_BaseColor",
                        "path": "BakedTextures/Chair/T_Chair_BaseColor.png",
                        "role": "base_color",
                        "resolution": 2048,
                        "uv_layer": "B2UE_BakeUV",
                        "uv_channel_index": 1,
                        "slot_index": 0,
                        "material": "Wood",
                        "baked_material": "Chair_00_Wood",
                    }
                ],
            }
        )
        skeletal_asset = new_asset_record("Hero", "skeletal_mesh")
        skeletal_asset.update(
            {
                "fbx": "Meshes/Hero.fbx",
                "animations": [{"name": "Idle", "frame_start": 1, "frame_end": 48}],
            }
        )

        blueprint = {
            "name": "ChairSet",
            "asset_name": "BP_ChairSet",
            "pivot_mode": "bounds_bottom_center",
            "source_objects": ["ChairBody", "ChairLegs"],
            "components": [
                {
                    "component_name": "ChairBody",
                    "component_type": "static_mesh",
                    "source_object": "ChairBody",
                    "asset_name": "ChairSet_ChairBody",
                    "parent_component": "",
                    "relative_transform": {
                        "location": {"x": 0.0, "y": 0.0, "z": 50.0},
                        "rotation": {"x": 0.0, "y": 0.0, "z": 0.0, "w": 1.0},
                        "scale": {"x": 1.0, "y": 1.0, "z": 1.0},
                    },
                }
            ],
        }
        manifest = build_manifest(
            "scene.blend",
            "D:/Exports",
            "B2UE",
            [static_asset, skeletal_asset],
            [blueprint],
        )

        self.assertEqual(manifest["schema_version"], SCHEMA_VERSION)
        self.assertEqual(manifest["unreal_destination"], "/Game/B2UE")
        self.assertEqual(len(manifest["assets"]), 2)
        self.assertEqual(manifest["assets"][0]["type"], "static_mesh")
        self.assertEqual(manifest["assets"][0]["source_objects"], ["ChairBody", "ChairLegs"])
        self.assertEqual(manifest["assets"][0]["materials"][0]["roughness"], 0.65)
        self.assertEqual(manifest["assets"][0]["baked_textures"][0]["role"], "base_color")
        self.assertEqual(manifest["assets"][0]["baked_textures"][0]["uv_channel_index"], 1)
        self.assertEqual(manifest["assets"][1]["animations"][0]["name"], "Idle")
        self.assertEqual(manifest["blueprints"][0]["asset_name"], "BP_ChairSet")
        self.assertEqual(manifest["schema_version"], "0.5.0")
        self.assertEqual(
            manifest["blueprint_dependency_graph"][0]["asset_name"],
            "BP_ChairSet",
        )
        self.assertEqual(
            manifest["blueprints"][0]["components"][0]["relative_transform"]["location"]["z"],
            50.0,
        )

    def test_new_asset_record_includes_baked_textures(self):
        asset = new_asset_record("Rock", "static_mesh")
        self.assertIn("baked_textures", asset)
        self.assertIn("source_objects", asset)
        self.assertEqual(asset["baked_textures"], [])
        self.assertEqual(asset["source_objects"], [])

    def test_write_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "manifest.json"
            asset = new_asset_record("Cube", "static_mesh")
            manifest = write_manifest(path, "scene.blend", tmp, "/Game/B2UE", [asset])
            self.assertTrue(path.exists())
            self.assertEqual(manifest["assets"][0]["name"], "Cube")
            self.assertEqual(manifest["blueprints"], [])
            self.assertEqual(manifest["blueprint_dependency_graph"], [])
            self.assertEqual(validate_manifest(manifest), [])

    def test_validate_manifest_catches_missing_and_cyclic_dependencies(self):
        valid = build_manifest(
            "scene.blend",
            "D:/Exports",
            "/Game/B2UE",
            [new_asset_record("Door", "static_mesh")],
            [
                {"asset_name": "BP_Door", "dependencies": []},
                {"asset_name": "BP_Room", "dependencies": ["BP_Door"]},
            ],
        )
        self.assertEqual(validate_manifest(valid), [])

        missing = build_manifest(
            "scene.blend",
            "D:/Exports",
            "/Game/B2UE",
            [],
            [{"asset_name": "BP_Room", "dependencies": ["BP_Ghost"]}],
        )
        self.assertTrue(any("missing dependency" in err for err in validate_manifest(missing)))

        cyclic = build_manifest(
            "scene.blend",
            "D:/Exports",
            "/Game/B2UE",
            [],
            [
                {"asset_name": "BP_A", "dependencies": ["BP_B"]},
                {"asset_name": "BP_B", "dependencies": ["BP_A"]},
            ],
        )
        self.assertTrue(any("Circular" in err for err in validate_manifest(cyclic)))


if __name__ == "__main__":
    unittest.main()
