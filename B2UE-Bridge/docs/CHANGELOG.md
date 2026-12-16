# Changelog

All notable changes to **B2UE Bridge** and **ChildActorRefreshTools** are documented in this file.

## [3.1.2] - B2UE Bridge
### Added
- **名称无关的结构签名复用**：物体显示名称不再参与复用结构判定；带有不同编号或方向词的同构资产均可自动归入同一 `B2UE_Reuse_*` 复用组。
- **静态清单校验工具**：在纯 Python 模块 `manifest.py` 中新增 `validate_manifest()`，支持独立检查字段完整性、资产重名与蓝图依赖环路。
- **开源工程化包装**：补充 GitHub Actions CI、标准化三端发布脚本 `scripts/package.ps1` 与架构文档。

## [3.1.1]
### Added
- 支持通过弹窗将外部模型根对象“加入现有复用组”，严格校验同一 `BP_` Collection 归属与结构签名一致性。

## [3.1.0]
### Added
- 推出可编辑复用组（`B2UE_Reuse_*`）与通用 `BP_` Collection 嵌套蓝图拓扑装配工作流，Manifest 升级至 Schema `0.5.0`。
- 新增 `分析重复物体` 自动化归组工具（操作前自动备份 `.blend`）及“拆成新原型组 / 移出复用组”异常处理操作。

## [2.6.0]
### Changed
- 规范 UE5 导入目录结构：蓝图位于目标目录第一级，`Meshes / Materials / Textures` 同级分类存放（无贴图时不创建空 `Textures` 目录）。
- 为每个导入源材质写入 `B2UE.MaterialSlotData` 元数据，解耦下游母材质转换流程。

## [2.5.0]
### Added
- 支持按父子层级与 `BP_` Collection 自动生成多子蓝图与 `ChildActorComponent` 总装蓝图，并支持 `B2UE_Pivot` / `*_Pivot` 自定义原点。

## [2.4.1 - 2.4.2]
### Fixed
- 统一蓝图组件与 FBX 的坐标映射 `Blender (X, Y, Z) -> UE (X, -Y, Z)`，消除多物体局部原点错位。
- 修复复杂金属材质在 Cycles 烘焙 BaseColor 时因金属度漫反射衰减导致的发黑问题；混合材质未烘焙槽独立保留。

## [2.1.0 - 2.3.0]
### Added
- 新增多物体蓝图导出、智能材质三级分流（`自动 / 直接导出 / 强制烘焙`）、低卡顿单贴图分步烘焙与 `ORM` 通道自动打包。
- 导出 FBX 期间临时使用稳定英文材质槽名，解决多材质槽错位问题。

## [2.0.0]
### Added
- 支持多静态部件组合导出为单个 UE Static Mesh。

---

## [1.0.0] - ChildActorRefreshTools (UE5 C++ Companion Plugin)
### Added
- 实现 `SafeRefresh`（深度优先构造脚本刷新）与 `ForceRebuild`（清除陈旧 ChildActor 实例缓存并保留顶层 Actor）。
- 实现自定义单次 `Ctrl+Z` 撤销记录（`ChildActorRefreshUndoRecord`）、外部挂接 Actor 保护与 UE Automation 单元测试套件。
