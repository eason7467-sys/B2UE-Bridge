<div align="center">

# B2UE Bridge

**Blender → Unreal Engine 5 双端资产桥接、嵌套蓝图自动总装与智能 ORM 烘焙管线**

[![Version](https://img.shields.io/badge/version-3.1.2-A68446?style=flat-square)](docs/CHANGELOG.md)
[![Blender](https://img.shields.io/badge/Blender-4.0%2B-E87D0D?style=flat-square&logo=blender&logoColor=white)](https://www.blender.org/)
[![Unreal Engine](https://img.shields.io/badge/Unreal%20Engine-5.5%2B-0E1128?style=flat-square&logo=unrealengine&logoColor=white)](https://www.unrealengine.com/)
[![Language](https://img.shields.io/badge/Python%20%7C%20C%2B%2B-Pipeline%20Tools-3776AB?style=flat-square)](docs/ARCHITECTURE.md)
[![License](https://img.shields.io/badge/License-MIT-2ea44f?style=flat-square)](LICENSE)

简体中文 | [English](README_EN.md) | [技术架构文档](docs/ARCHITECTURE.md) | [版本演进](docs/CHANGELOG.md)

</div>

---

## 为什么做 B2UE Bridge？

在从 **Blender** 向 **Unreal Engine 5** 导入多部件场景或模块化建筑资产时，常规 FBX 导出常遇到四个高频痛点：

1. **坐标与原点错位**：多物体导出为组件时，不同局部原点或手性差异导致导入 UE 后部件漂移。
2. **层级丢失与资产难复用**：门框/门板/把手、模块化房间等父子层级无法保留，相同结构的物体在 UE 中重复生成海量冗余资产。
3. **复杂节点材质难以迁移**：纯色、直连贴图与复杂程序化节点混在一起；无脑全烘耗时长，直接导又丢失效果，且浅色金属烘焙容易发黑。
4. **嵌套蓝图关卡刷新滞后**：更新子蓝图后，UE 关卡里已摆放的总装 Actor 往往保留陈旧的 `ChildActor` 组件位置缓存。

**B2UE Bridge 3.1.2** 联合配套 C++ 插件 **ChildActorRefreshTools 1.0.0**，提供了一套端到端的自动化解决方案。

---

## 全链路管线架构

```mermaid
flowchart LR
    subgraph BL["Blender 4.0+ (blender_addon/b2ue_bridge)"]
        A1["资产合规预检<br/>缩放 / UV / 材质 / UCX 碰撞 / LOD"]
        A2["结构签名复用分析<br/>BP_ Collection & B2UE_Reuse_*"]
        A3["智能材质三级分流<br/>纯色常数 / 直连贴图 / 复杂节点低卡顿烘焙"]
        A4["ORM 通道打包 & FBX 导出<br/>生成 manifest.json (Schema 0.5.0)"]
        A1 --> A2 --> A3 --> A4
    end

    subgraph UE["Unreal Engine 5.5+ (unreal_plugins/B2UEBridge)"]
        B1["Manifest 读取与校验<br/>依赖图拓扑排序 & 环路检测"]
        B2["分类目录自动入库<br/>Meshes / Materials / Textures"]
        B3["多 UV 材质重建<br/>保留 B2UE.MaterialSlotData 元数据"]
        B4["多级 ChildActor 蓝图总装<br/>Blender(X,Y,Z) -> UE(X,-Y,Z)"]
        B1 --> B2 --> B3 --> B4
    end

    subgraph CTOOLS["配套 UE5 C++ 插件 (ChildActorRefreshTools)"]
        C1["安全刷新 SafeRefresh<br/>深度优先重跑构造脚本"]
        C2["强制重建 ForceRebuild<br/>单次 Ctrl+Z 撤销 + 外部挂接保护"]
    end

    A4 -- "manifest.json + FBX + ORM" --> B1
    B4 -- "关卡嵌套总装迭代" --> C1
    C1 -. "存在陈旧实例缓存时" .-> C2
```

---

## 核心特性

| 模块 | 核心能力 |
| :--- | :--- |
| **合规预检与命名规范** | 导出前自动检测非统一缩放、缺失 UV、材质槽、`_LOD0/1/2`、`UCX_` 碰撞体与骨骼动画；导出期间临时使用稳定英文材质槽名避免错位并自动还原。 |
| **多级蓝图与拓扑总装** | 支持单资产组合、多物体蓝图、父子层级多蓝图，以及 `BP_<Name>` Collection 递归嵌套蓝图；UE 端按依赖图严格拓扑顺序创建原型、子总装与最终总装蓝图。 |
| **名称无关的结构复用组** | `分析重复物体` 基于实际几何、材质槽、修改器、局部变换与父子拓扑生成结构签名（**不依赖物体显示名称**），组织为可编辑的 `B2UE_Reuse_*` 复用组，导出时在 UE 自动复用同一原型 `ChildActor`。 |
| **智能材质分级与低卡顿 ORM 烘焙** | 默认 `自动` 模式精准分流：纯色/数值直写参数、普通贴图直接复制、**仅对复杂节点**按单张贴图分步烘焙（支持随时取消）并自动打包 `ORM (R=AO / G=Roughness / B=Metallic)`；攻克浅色金属 BaseColor 烘焙发黑，并自动写入 `uv_channel_index` 供 UE `TextureCoordinate` 对齐采样。 |
| **精确元数据保留** | UE 端为每个源材质槽写入 `B2UE.MaterialSlotData` 元数据，保留通道数值、贴图路径与 UV 索引，支持后续无损重导入与下游母材质转换管线对接。 |
| **配套 C++ 关卡刷新工具** | `ChildActorRefreshTools` 提供关卡选中 Actor 的 `安全刷新` 与 `强制重建`，内置自定义撤销事务（一次 `Ctrl+Z` 恢复子 Actor 实例状态）及外部挂接 Actor 误操作拦截，附带 UE Automation 单元测试。 |

---

## 目录结构

```text
B2UE-Bridge/
├── blender_addon/
│   └── b2ue_bridge/                # Blender 4.0+ 导出插件源码 (v3.1.2)
│       ├── __init__.py             # 预检、签名复用组、智能分级烘焙、FBX 与蓝图导出
│       ├── manifest.py             # 无 bpy 依赖的 Manifest 0.5.0 构建与静态校验
│       └── README.md               # Blender 端详细面板说明
├── unreal_plugins/
│   ├── B2UEBridge/                 # UE5 Python 自动化导入与蓝图总装插件 (v3.1.2)
│   │   ├── B2UEBridge.uplugin
│   │   └── Content/Python/
│   │       ├── init_unreal.py      # 编辑器启动自动注册菜单
│   │       └── b2ue_bridge/
│   │           ├── importer.py     # FBX/MikkTSpace/材质/嵌套蓝图自动重建
│   │           ├── rules.py        # 无 unreal 依赖的拓扑排序与材质合并规则
│   │           └── menu.py         # Tools > B2UE Bridge 菜单集成
│   └── ChildActorRefreshTools/     # UE5 C++ 嵌套 ChildActor 关卡刷新插件 (v1.0.0)
│       ├── ChildActorRefreshTools.uplugin
│       ├── Config/FilterPlugin.ini
│       └── Source/ChildActorRefreshTools/
│           ├── Public/             # 刷新服务接口
│           └── Private/            # SafeRefresh / ForceRebuild / UndoRecord / Automation Tests
├── docs/
│   ├── ARCHITECTURE.md             # 深度技术架构、坐标数学与 Manifest Schema 规范
│   └── CHANGELOG.md                # v2.0 → v3.1.2 演进日志
├── tests/                          # 纯 Python 自动化单元测试（无 Blender/UE 依赖）
├── scripts/
│   └── package.ps1                 # 一键生成三端 Release 压缩包
└── .github/workflows/ci.yml        # GitHub Actions 自动化单元测试与语法检查
```

---

## 快速开始

### 1. 构建发布包（或直接下载 Release）

在仓库根目录执行 PowerShell 脚本，自动在 `dist/` 生成干净的插件安装包：

```powershell
.\scripts\package.ps1
```

将生成三个独立安装包：
- `dist/b2ue_bridge_blender_3.1.2.zip`（Blender 插件）
- `dist/B2UEBridge_UE5_Plugin_3.1.2.zip`（UE5 桥接导入插件）
- `dist/ChildActorRefreshTools_UE5_Plugin_1.0.0.zip`（UE5 嵌套蓝图刷新 C++ 插件）

### 2. Blender 端安装与导出

1. 打开 Blender（4.0+），进入 `Edit > Preferences > Add-ons > Install...`，选择 `b2ue_bridge_blender_3.1.2.zip` 并启用 **B2UE Bridge**。
2. 在 3D 视口右侧边栏打开 `B2UE > UE导出`。
3. 选择静态网格分组模式（推荐模块化场景使用 `按 BP Collection/复用组生成蓝图`）。
4. 材质模式保持默认 `自动`（仅对复杂节点材质触发分步烘焙与 ORM 打包）。
5. 点击 **检查资产** → **导出 UE 包**，在输出目录生成 `Meshes/`、`Textures/`、`BakedTextures/` 与 `manifest.json`。

### 3. Unreal Engine 5 端安装与导入

1. 确认 UE 项目已启用内置插件 `Python Editor Script Plugin` 与 `Editor Scripting Utilities`。
2. 将 `unreal_plugins/B2UEBridge` 复制到 UE 项目的 `Plugins/B2UEBridge` 目录并重启编辑器启用。
3. 通过顶部菜单 `Tools > B2UE Bridge > 导入清单...` 选择 `manifest.json` 和目标 Content 目录即可完成一键导入与蓝图装配。

如需在无头脚本或 UE Python 控制台批处理导入，可直接调用：

```python
from b2ue_bridge.importer import import_manifest

import_manifest(r"D:/Path/To/Export/manifest.json", destination="/Game/MyAssets")
```

### 4. （可选）安装配套 C++ 刷新插件 `ChildActorRefreshTools`

1. 将 `unreal_plugins/ChildActorRefreshTools` 复制到 UE 项目的 `Plugins/ChildActorRefreshTools` 并编译启用。
2. 关卡中选中嵌套总装 Actor 后，在工具栏 / `Tools` 菜单 / 世界大纲右键菜单中选择：
   - **安全刷新**：深度优先重跑构造脚本，保留实例覆写数据。
   - **强制重建**：重建陈旧 ChildActor 实例缓存（不替换顶层 Actor，支持一次 `Ctrl+Z` 撤销，自动拦截外部挂接 Actor）。

---

## 本地测试验证

核心 Manifest 契约、依赖图拓扑排序、循环依赖检测与材质槽元数据逻辑均与宿主引擎解耦，可在任意 Python 3.9+ 环境中直接运行回归测试：

```bash
python -m unittest discover -s tests -v
```

`ChildActorRefreshTools` 的 C++ 自动化测试用例位于 `unreal_plugins/ChildActorRefreshTools/Source/ChildActorRefreshTools/Private/Tests/`，可在 UE Session Frontend（Automation 面板）中运行。

---

## 适用环境与当前边界

- **测试环境**：Blender 4.0 / 4.5 / 5.1，Unreal Engine 5.5+（Windows Win64）。
- **明确边界**：采用离线 `FBX + Manifest` 资产包模式（非实时 LiveLink 推流）；静态网格支持自动 UV 与 ORM 烘焙，骨骼网格暂不自动烘焙材质，不做 Control Rig / IK 重定向。

## License

本项目基于 [MIT License](LICENSE) 开源。
