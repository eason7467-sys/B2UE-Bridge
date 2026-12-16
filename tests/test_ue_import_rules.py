import importlib.util
import unittest
from pathlib import Path


RULES_PATH = (
    Path(__file__).resolve().parents[1]
    / "unreal_plugins"
    / "B2UEBridge"
    / "Content"
    / "Python"
    / "b2ue_bridge"
    / "rules.py"
)
spec = importlib.util.spec_from_file_location("b2ue_import_rules", RULES_PATH)
rules = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rules)


class UEImportRulesTests(unittest.TestCase):
    def test_collection_blueprints_are_topologically_ordered(self):
        values = [
            {"asset_name": "BP_Washroom", "dependencies": ["BP_Doors", "BP_Static"]},
            {"asset_name": "BP_Doors", "dependencies": ["BP_Door"]},
            {"asset_name": "BP_Static", "dependencies": []},
            {"asset_name": "BP_Door", "dependencies": []},
        ]
        ordered = rules.order_blueprints(values, "0.4.0")
        names = [item["asset_name"] for item in ordered]
        self.assertLess(names.index("BP_Door"), names.index("BP_Doors"))
        self.assertLess(names.index("BP_Doors"), names.index("BP_Washroom"))
        self.assertLess(names.index("BP_Static"), names.index("BP_Washroom"))
        names_05 = [item["asset_name"] for item in rules.order_blueprints(values, "0.5.0")]
        self.assertEqual(names_05, names)

    def test_collection_blueprint_cycle_is_rejected(self):
        values = [
            {"asset_name": "BP_A", "dependencies": ["BP_B"]},
            {"asset_name": "BP_B", "dependencies": ["BP_A"]},
        ]
        with self.assertRaisesRegex(ValueError, "循环"):
            rules.order_blueprints(values, "0.4.0")

    def test_legacy_blueprints_still_use_assembly_level(self):
        values = [
            {"asset_name": "BP_Total", "is_assembly": True, "assembly_level": 1},
            {"asset_name": "BP_Part"},
        ]
        ordered = rules.order_blueprints(values, "0.3.0")
        self.assertEqual([item["asset_name"] for item in ordered], ["BP_Part", "BP_Total"])

    def test_blueprint_root_and_category_folders(self):
        paths = rules.build_import_paths("/Game/Hospital/Door", has_textures=True)
        self.assertEqual(paths["root"], "/Game/Hospital/Door")
        self.assertEqual(paths["meshes"], "/Game/Hospital/Door/Meshes")
        self.assertEqual(paths["materials"], "/Game/Hospital/Door/Materials")
        self.assertEqual(paths["textures"], "/Game/Hospital/Door/Textures")

    def test_texture_folder_is_omitted_without_textures(self):
        paths = rules.build_import_paths("/Game/Hospital/Door/", has_textures=False)
        self.assertEqual(paths["textures"], "")

    def test_mixed_baked_and_constant_slots_are_both_preserved(self):
        asset = {
            "name": "Hinge",
            "materials": [
                {"name": "Rust", "slot_index": 0, "processing": "complex"},
                {"name": "BlackRing", "slot_index": 1, "processing": "constant"},
            ],
            "textures": [],
            "baked_textures": [
                {
                    "path": "BakedTextures/Hinge/T_Rust_BaseColor.png",
                    "role": "base_color",
                    "slot_index": 0,
                    "material": "Rust",
                    "baked_material": "Hinge_00_Rust",
                }
            ],
        }
        infos = rules.material_infos_for_asset(asset)
        self.assertEqual([info["name"] for info in infos], ["Rust", "BlackRing"])
        textures = rules.preferred_texture_entries(asset)
        self.assertEqual(textures[0]["material"], "Rust")

    def test_direct_texture_on_unbaked_slot_is_not_dropped(self):
        asset = {
            "materials": [
                {"name": "Baked", "slot_index": 0},
                {"name": "Direct", "slot_index": 1},
            ],
            "textures": [
                {"path": "Textures/T_Direct.png", "role": "base_color", "material": "Direct"},
                {"path": "Textures/T_Old.png", "role": "base_color", "material": "Baked"},
            ],
            "baked_textures": [
                {
                    "path": "BakedTextures/T_Baked.png",
                    "role": "base_color",
                    "slot_index": 0,
                    "material": "Baked",
                }
            ],
        }
        paths = [entry["path"] for entry in rules.preferred_texture_entries(asset)]
        self.assertEqual(paths, ["BakedTextures/T_Baked.png", "Textures/T_Direct.png"])


if __name__ == "__main__":
    unittest.main()
