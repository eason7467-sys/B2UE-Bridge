# B2UE Bridge 技术架构与设计说明

本文档面向技术美术（TA）与工具链开发者，系统说明 **B2UE Bridge 3.1.2** 与配套 C++ 插件 **ChildActorRefreshTools 1.0.0** 的核心架构、数据契约与关键工程决策。

---

## 1. 设计目标与解耦原则

为保证双端插件在高频迭代下依然可测试、可维护，项目刻意采用 **“宿主 API 壳层 + 纯 Python 规则内核”** 的分层架构：

- **Blender 端**：`manifest.py` 完全不导入 `bpy`，负责名称清洗、UE 路径规范化、Manifest `0.5.0` 构建与静态依赖校验；`__init__.py` 负责 Blender 场景遍历、预检、签名计算、分步烘焙与 FBX 导出。
- **UE5 端**：`rules.py` 完全不导入 `unreal`，负责蓝图依赖图拓扑排序（含循环依赖检测）、分类目录计算、烘焙贴图与直连贴图按材质槽优先级合并；`importer.py` 负责 UE 编辑器资产导入与蓝图重建。
- **独立单元测试**：`tests/` 目录下的所有单元测试无需启动 Blender 或 UE5，可在 CI 环境中秒级运行。

---

## 2. 坐标对齐与多级蓝图总装

### 2.1 坐标系转换约定

Blender 使用右手坐标系（Z-Up, Y-Forward），Unreal Engine 使用左手坐标系（Z-Up, X-Forward）。为彻底消除不同物体局部原点导致的部件错位，自 `v2.4.1` 起蓝图相对变换与 FBX 导出统一采用严格一致的坐标映射：

- 位置映射：$\text{Blender}(X, Y, Z) \rightarrow \text{UE}(X, -Y, Z)$（米转厘米 $\times 100$）。
- 原点策略：支持默认底部包围盒中心、顶层 Empty 局部原点，或在组内放置 `B2UE_Pivot` / `*_Pivot` Empty 显式指定蓝图枢轴。

### 2.2 嵌套 `BP_` Collection 拓扑装配

当场景中存在多级模块化结构（例如 `BP_Door` 嵌套在 `BP_Doors`，`BP_Doors` 与 `BP_Walls` 嵌套在 `BP_Room`）时：

```mermaid
graph TD
    A["BP_Door (原型蓝图)"] --> B["BP_Doors (子总装)"]
    B --> D["BP_Room (总装蓝图)"]
    C["BP_Walls (静态蓝图)"] --> D
```

1. **导出阶段**：Blender 端将每个 `BP_<Name>` Collection 解析为蓝图定义，并记录显式 `dependencies` 列表与 `dependency_depth`，写入 `manifest.json` 的 `blueprint_dependency_graph`。
2. **导入阶段**：UE 端 `rules.order_blueprints()` 通过 DFS 拓扑排序确保所有被依赖的原型蓝图先编译生成 `GeneratedClass`，再由父蓝图通过 `ChildActorComponent` 挂载引用；一旦检测到循环依赖立即报错中止。

---

## 3. 名称无关的结构签名复用（v3.1.2）

在大型关卡中，同一款门、灯具或柜子往往存在大量副本，且命名可能带有方向词或编号（如 `Door_Left_01`、`Door_Right_02`）。

- **签名计算规则**：忽略物体显示名称，基于网格实际几何数据、材质槽列表、修改器栈、局部变换及父子拓扑树计算确定性哈希签名。
- **非破坏性复用组**：分析确认后自动备份 `.blend`，将结构一致的物体整理到 `B2UE_Reuse_<Name>` Collection 中；各成员保持独立可编辑 Mesh，导出时自动折叠为对同一 UE 原型蓝图的 `ChildActor` 引用。
- **一致性护栏**：若美术中途修改了某个成员的结构导致签名不再匹配，导出会自动拦截并提供“拆成新原型组”或“移出复用组”操作，避免静默生成错误资产。

---

## 4. 智能材质三级分流与 ORM 烘焙管线

### 4.1 材质分类决策

```mermaid
flowchart TD
    M["遍历模型材质槽"] --> Q1{"包含复杂程序化/混合节点?"}
    Q1 -- "否，仅 Principled 常数" --> T1["纯色/数值材质<br/>直接写入 Manifest 常数"]
    Q1 -- "否，直连 Image Texture" --> T2["普通贴图材质<br/>直接复制源贴图至 Textures/"]
    Q1 -- "是" --> T3["复杂节点材质<br/>按单张贴图分步烘焙至 BakedTextures/"]
    T3 --> ORM["自动打包 ORM 贴图<br/>R=AO(未启用置白) / G=Roughness / B=Metallic"]
    T1 & T2 & ORM --> META["UE 重建源材质并写入 B2UE.MaterialSlotData 元数据"]
```

### 4.2 关键渲染与工程坑点解决

- **浅色金属烘焙发黑修复（v2.4.2）**：金属材质在 Cycles Diffuse/Color 通道烘焙时受金属度漫反射衰减影响容易发黑，插件在烘焙 `BaseColor` 阶段临时解耦金属漫反射衰减，确保输出真实的线性反照率。
- **多材质槽混合保留**：同一 Static Mesh 上若同时存在复杂槽与纯色/直连贴图槽，仅复杂槽走烘焙管线，其余槽独立保留原始参数或直连贴图，互不覆盖。
- **多 UV Channel 精确采样**：自动烘焙生成或复用 `B2UE_BakeUV` 时会记录准确的 `uv_channel_index`，UE 导入时自动为对应采样器连接 `TextureCoordinate(CoordinateIndex)`，避免与模型 UV0 或 UE Lightmap UV 冲突。
- **材质槽名防错位（v2.1.3）**：FBX 导出瞬间临时赋予稳定 ASCII 材质槽名，导出结束后立即恢复 Blender 原材质名，彻底解决中文材质名或组合导出时的槽位乱序。

---

## 5. Manifest Schema `0.5.0` 核心结构

```json
{
  "schema_version": "0.5.0",
  "source_blend": "scene.blend",
  "export_root": "D:/Exports/RoomPack",
  "unreal_destination": "/Game/Environment/RoomPack",
  "assets": [
    {
      "name": "Door_Leaf",
      "type": "static_mesh",
      "fbx": "Meshes/Door_Leaf.fbx",
      "materials": [
        {
          "name": "M_DoorPaint",
          "slot_index": 0,
          "base_color": [0.2, 0.4, 0.8, 1.0],
          "roughness": 0.45,
          "metallic": 0.0
        }
      ],
      "textures": [],
      "baked_textures": [
        {
          "name": "T_Door_ORM",
          "path": "BakedTextures/Door_Leaf/T_Door_ORM.png",
          "role": "orm",
          "slot_index": 0,
          "uv_channel_index": 1
        }
      ],
      "lods": [],
      "collisions": ["UCX_Door_Leaf_01"]
    }
  ],
  "blueprints": [],
  "blueprint_dependency_graph": []
}
```

---

## 6. 配套 C++ 插件：`ChildActorRefreshTools`

在 UE 5.5 中，当多级嵌套蓝图被重新导入或修改子蓝图组件偏移后，关卡中已放置的总装 Actor 往往出现“蓝图视口位置正确、关卡视口仍停留在旧缓存”的问题。

`ChildActorRefreshTools` 针对该引擎痛点提供两级处理能力：

1. **`FChildActorRefreshService::SafeRefresh`**
   - 仅处理用户当前选中的顶层编辑器 Actor，按深度优先递归重跑构造脚本，保留合理的子 Actor 实例数据。
2. **`FChildActorRefreshService::ForceRebuild`**
   - 重建选中 Actor 的 `ChildActorComponent` 边界并清除陈旧实例缓存，但**绝不替换顶层 Actor 本身**（完整保留关卡坐标、旋转、缩放、Tag、Folder 归属与外部引用）。
   - **单次撤销事务（`ChildActorRefreshUndoRecord`）**：强制重建前快照记录子 Actor 实例状态，支持一键 `Ctrl+Z` 完整回退。
   - **外部挂接安全保护**：修改前检测是否有外部 Actor 挂接在待重建子 Actor 上，一旦发现立即中止并上报对象名；同时禁止在 PIE / Simulate 模式下误触发。
