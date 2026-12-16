import importlib
import sys
import types
import unittest
from pathlib import Path


PLUGIN_PYTHON = (
    Path(__file__).resolve().parents[1]
    / "unreal_plugins"
    / "B2UEBridge"
    / "Content"
    / "Python"
)
sys.path.insert(0, str(PLUGIN_PYTHON))


class FakeAsset:
    def __init__(self, path):
        self.path = path

    def get_path_name(self):
        return self.path


class UEMaterialMetadataTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.previous_unreal = sys.modules.get("unreal")
        sys.modules["unreal"] = types.ModuleType("unreal")
        for module_name in list(sys.modules):
            if module_name == "b2ue_bridge" or module_name.startswith("b2ue_bridge."):
                del sys.modules[module_name]
        cls.importer = importlib.import_module("b2ue_bridge.importer")

    @classmethod
    def tearDownClass(cls):
        if cls.previous_unreal is None:
            sys.modules.pop("unreal", None)
        else:
            sys.modules["unreal"] = cls.previous_unreal

    def test_material_slot_metadata_preserves_exact_roles_and_constants(self):
        metadata = self.importer._build_material_slot_metadata(
            {
                "name": "M_Door",
                "source_name": "Door Paint",
                "slot_index": 2,
                "base_color": [0.1, 0.2, 0.3, 1.0],
                "roughness": 0.37,
                "metallic": 0.82,
                "alpha": 0.95,
            },
            [
                {"path": "Base.png", "role": "base_color", "uv_channel_index": 1},
                {"path": "OddName.png", "role": "orm", "uv_channel_index": 1},
                {"path": "N.png", "role": "normal", "uv_channel_index": 1},
            ],
            {
                "Base.png": FakeAsset("/Game/Test/Textures/T_A.T_A"),
                "OddName.png": FakeAsset("/Game/Test/Textures/T_B.T_B"),
                "N.png": FakeAsset("/Game/Test/Textures/T_C.T_C"),
            },
        )
        self.assertEqual(metadata["schema_version"], 1)
        self.assertEqual(metadata["source_material"], "Door Paint")
        self.assertEqual(metadata["slot_index"], 2)
        self.assertEqual(metadata["uv_channel_index"], 1)
        self.assertEqual(metadata["roughness"], 0.37)
        self.assertEqual(metadata["metallic"], 0.82)
        self.assertEqual(
            metadata["textures"],
            {
                "base_color": "/Game/Test/Textures/T_A",
                "orm": "/Game/Test/Textures/T_B",
                "normal": "/Game/Test/Textures/T_C",
            },
        )

    def test_material_slot_metadata_has_stable_defaults(self):
        metadata = self.importer._build_material_slot_metadata(
            {"name": "Plain", "slot_index": 0}, [], {}
        )
        self.assertEqual(metadata["base_color"], [0.8, 0.8, 0.8, 1.0])
        self.assertEqual(metadata["roughness"], 0.5)
        self.assertEqual(metadata["metallic"], 0.0)
        self.assertEqual(metadata["textures"], {})


if __name__ == "__main__":
    unittest.main()
