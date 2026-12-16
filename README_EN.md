<div align="center">

# B2UE Bridge

**End-to-End Blender → Unreal Engine 5 Asset Bridge, Nested Blueprint Assembly & Smart ORM Baking Pipeline**

[![Version](https://img.shields.io/badge/version-3.1.2-A68446?style=flat-square)](docs/CHANGELOG.md)
[![Blender](https://img.shields.io/badge/Blender-4.0%2B-E87D0D?style=flat-square&logo=blender&logoColor=white)](https://www.blender.org/)
[![Unreal Engine](https://img.shields.io/badge/Unreal%20Engine-5.5%2B-0E1128?style=flat-square&logo=unrealengine&logoColor=white)](https://www.unrealengine.com/)
[![Language](https://img.shields.io/badge/Python%20%7C%20C%2B%2B-Pipeline%20Tools-3776AB?style=flat-square)](docs/ARCHITECTURE.md)
[![License](https://img.shields.io/badge/License-MIT-2ea44f?style=flat-square)](LICENSE)

[简体中文](README.md) | English | [Architecture](docs/ARCHITECTURE.md) | [Changelog](docs/CHANGELOG.md)

</div>

---

## Overview

**B2UE Bridge (v3.1.2)** paired with **ChildActorRefreshTools (v1.0.0)** solves the most common production pain points when moving modular 3D environments and multi-part assets from **Blender** to **Unreal Engine 5**:

- **Transform & Pivot Alignment**: Matches FBX coordinate conversion `Blender (X, Y, Z) → UE (X, -Y, Z)` across meshes, empties, pivots (`B2UE_Pivot`), and nested Blueprint components without drift.
- **Topological Multi-Level Blueprint Assembly**: Exports `BP_<Name>` Collections and editable reuse groups (`B2UE_Reuse_*`) into UE5 prototype, sub-assembly, and master Actor Blueprints using `ChildActorComponent` in strict topological order (with cycle detection).
- **Name-Independent Structural Reuse**: Detects structurally identical object hierarchies by geometry, material slots, modifiers, local transforms, and parent-child topology—independent of display names—so repeated assets share a single UE prototype.
- **Smart 3-Tier Material Pipeline & Low-Stutter ORM Baking**: Automatically classifies materials into **constant/solid parameters**, **direct image textures**, and **complex procedural shader graphs**. Only complex slots trigger incremental, cancellable PBR baking with automatic **ORM packing (`R=AO, G=Roughness, B=Metallic`)**, metallic albedo darkening prevention, multi-UV channel indexing, and `B2UE.MaterialSlotData` metadata tagging.
- **Companion C++ Level Refresh Tool (`ChildActorRefreshTools`)**: Fixes stale nested `ChildActor` instance caches in UE5 levels via **Safe Refresh** (deepest-first construction script rerun) and **Force Rebuild** (preserving top-level Actor transforms, single-step `Ctrl+Z` undo, and external-attachment safety checks).

---

## Repository Layout

```text
B2UE-Bridge/
├── blender_addon/b2ue_bridge/                  # Blender 4.0+ export add-on (Python)
├── unreal_plugins/
│   ├── B2UEBridge/                             # UE5 manifest importer & BP assembler (Python)
│   └── ChildActorRefreshTools/                 # UE5 nested ChildActor refresh tool (C++ + Automation Tests)
├── docs/
│   ├── ARCHITECTURE.md                         # Detailed architecture, math & schema specs
│   └── CHANGELOG.md                            # Release history (v2.0 – v3.1.2)
├── tests/                                      # Engine-independent Python unit tests
├── scripts/package.ps1                         # One-click Release ZIP packaging script
└── .github/workflows/ci.yml                    # GitHub Actions CI
```

---

## Quick Start

### 1. Package Installable ZIPs

```powershell
.\scripts\package.ps1
```

Outputs clean ZIP archives into `dist/` for Blender, UE5 `B2UEBridge`, and UE5 `ChildActorRefreshTools`.

### 2. Blender Export
1. Install `dist/b2ue_bridge_blender_3.1.2.zip` in `Edit > Preferences > Add-ons` and enable **B2UE Bridge**.
2. Open `3D Viewport > Sidebar (N) > B2UE`.
3. Run **Check Assets** and click **Export UE Package** to generate `Meshes/`, `Textures/`, `BakedTextures/`, and `manifest.json`.

### 3. Unreal Engine 5 Import
1. Enable built-in plugins `Python Editor Script Plugin` and `Editor Scripting Utilities`.
2. Copy `unreal_plugins/B2UEBridge` to `<YourUEProject>/Plugins/B2UEBridge` and enable it.
3. Run `Tools > B2UE Bridge > 导入清单...` (or call `b2ue_bridge.importer.import_manifest(path)` from the UE Python console).

### 4. Run Unit Tests

```bash
python -m unittest discover -s tests -v
```

---

## License

Released under the [MIT License](LICENSE).
