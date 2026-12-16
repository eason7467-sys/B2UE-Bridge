# B2UE Bridge Blender Add-on 3.1.2

Blender 端插件负责检查资产、导出 FBX、复制贴图，并生成给 UE5 插件读取的 `manifest.json`。

3.1 使用通用 `BP_ Collection + 可编辑复用组` 规范。重复物件保持普通 Mesh 层级，只在导出时复用为 UE Child Actor。

## 安装

1. 在 Blender 中打开 `Edit > Preferences > Add-ons`。
2. 点击 `Install...`，选择 `dist/b2ue_bridge_blender_3.1.2.zip`。
3. 启用 `B2UE Bridge`。

## 使用

1. 在 3D View 右侧边栏打开 `B2UE` 标签。
2. 选择导出范围、输出目录和 UE 路径。
3. 自动模式只在遇到复杂节点材质时弹出 UV 选择，并只烘焙相关对象和材质槽。
4. 点击 `检查资产` 查看命名、缩放、UV、碰撞和动画提示。
5. 点击 `导出 UE 包`，生成 `Meshes`、`Textures`、`BakedTextures` 和 `manifest.json`。

## 组合导出

- `静态网格分组方式` 默认是 `按对象自动分组`，保持旧版行为。
- 选择 `组合选中/父子为一个资产` 后，需要填写 `组合资产名`，建议使用英文、数字和下划线。
- 选中父物体会自动包含子级 Mesh；也可以直接选中多个独立 Mesh。
- 导出后 UE 会得到一个 Static Mesh，部件相对位置保留，但不会还原 UE Actor 父子层级。
- 组合导出只处理静态 Mesh；Armature 和骨骼网格会跳过。

## UE 蓝图导出

### B2UE 3.1 BP Collection 规范

- `BP_<名称>` Collection 生成同名 UE 蓝图；非 `BP_` Collection 只是整理文件夹，内容合并进最近的 `BP_` 蓝图。
- Collection 内普通 Mesh/Empty 生成自身组件；`B2UE_Reuse_<名称>` 复用组里的普通层级生成引用目标蓝图的 Child Actor，并保留位置、旋转和缩放。
- 嵌套 `BP_` Collection 生成嵌套总装蓝图；选择任意成员后会自动包含顶层 `BP_` Collection 的完整依赖闭包。
- `B2UE_Pivot` 可明确指定蓝图原点；旧 `B2UE_Prototypes` 和 Collection Instance 仍可兼容读取。
- 循环引用、缺失实例目标、非 `BP_` 实例目标和清理后重名会停止导出并明确报告。

### 重复物件转换

1. 选择多个顶层静态 Mesh/Empty 层级，点击 `分析重复物体`。
2. 检查每组数量、代表物体并编辑原型名称。
3. 点击 `确认建立复用组`。插件先在原 `.blend` 旁创建时间戳备份，再把完整普通层级整理进 `B2UE_Reuse_<名称>`；不会删除对象或创建实例。
4. 每个成员的 Mesh 数据保持独立，可在原位置直接选择和编辑；结构不一致会停止导出并列出成员。
5. 选择外部模型根对象后，“加入现有复用组”会弹出同一 `BP_` Collection 下的目标组列表；只有与代表层级结构一致的对象才会加入。
6. “拆成新原型组”可从一个或多个旧复用组中选择结构一致的成员并建立新原型；“移出复用组”支持一次处理多个组并恢复普通组件导出。旧 Collection Instance 和旧 Manifest 仍兼容读取，但面板不再显示旧实例转换按钮。
7. 3.1.2 起，物体显示名称不参与复用结构判断；`Left/Right`、编号或普通命名不同不会单独导致失败，几何、材质槽、修改器、局部变换和父子拓扑仍严格比较。

- 选择 `选中物体组装为UE蓝图` 后填写 `蓝图资产组名`。
- 只处理明确选中的 Mesh 和 Empty，不会自动包含未选中的子物体。
- 每个 Mesh 会独立导出为 Static Mesh，Empty 会在 UE 蓝图中成为 SceneComponent。
- 选中对象之间的父子层级、位置、旋转和缩放会保留。
- 蓝图原点按全部选中网格计算为整体底部中心。
- UE 生成的蓝图名为 `BP_<资产组名>`；重复导入会刷新 B2UE 生成的组件，并保留用户添加的其他组件和蓝图逻辑。
- 2.4.1 使用与 FBX 一致的坐标转换，不要求多个 Blender 物体共用同一个原点。

## 按父子关系生成多蓝图

- 在 `静态网格分组方式` 选择 `按父级/Collection生成多蓝图`，并填写 `总装蓝图名`。
- 同一个顶层父物体下的全部子级视为一个子蓝图。选中顶层父物体即可，插件会自动包含未选中的后代。
- 没有共同父级的多个物体可以放进 `BP_` 开头的 Collection，例如 `BP_Walls`，整个 Collection 视为一个子蓝图。
- 插件会额外创建一个总装蓝图，通过 Child Actor 引用所有子蓝图，并保留各组在 Blender 场景中的位置、旋转和缩放。
- 父级 Empty 默认作为子蓝图原点；组内的 `B2UE_Pivot` 或 `*_Pivot` Empty 可覆盖默认原点。
- 示例：门的全部配件挂在 `DoorRoot` 下，墙体放入 `BP_Walls`，总装名填写 `HospitalLayout`。UE 会生成 `BP_DoorRoot`、`BP_Walls` 和 `BP_HospitalLayout`。

## 纯色材质参数

- 插件会自动读取 Principled BSDF 的 Base Color、Roughness、Metallic、Alpha 常数。
- UE 导入时贴图优先；没有贴图的通道会用常数节点补上。
- 纯色/数值材质不会再强制烘焙成贴图。
- 复杂节点网络在自动模式下会先烘焙为贴图。
- FBX 导出时会临时使用稳定英文材质槽名，导出完成后恢复 Blender 原材质名，减少 UE 组合导出材质错位。

## 材质处理模式

- `自动`：默认。纯色/数值直接导出，普通贴图直接复制，只有复杂节点会先选择 UV 并自动烘焙。
- `直接导出`：完全不烘焙。
- `强制烘焙`：显示烘焙参数；点击 `导出 UE 包` 时自动先烘焙当前范围，也可单独运行烘焙。
- `低卡顿烘焙` 默认开启，会按单张贴图分步处理；点击 `取消烘焙` 会在当前贴图完成后停止。
- 默认 `烘焙性能预设` 是 `普通`：2048 / 32 samples / BaseColor + Normal + Roughness + Metallic。
- 导出完成报告会显示本次自动识别结果：纯色/数值、普通贴图、复杂节点分别有几个。
- 同一组模型或同一模型有多个材质槽时，只烘焙复杂节点对应的对象和材质槽。
- `导出 UE 包` 在自动模式下可能触发 baking；直接导出模式永远不会触发 baking。

## 材质烘焙

- 默认使用当前激活 UV，不会重新展开或覆盖手动整理好的 UV。
- 需要插件自动展开时，把 `UV来源` 改成 `生成B2UE烘焙UV`，UV 通道名为 `B2UE_BakeUV`。
- 默认预设是 `普通`：`2048`、`32 samples`、BaseColor、Normal、Roughness、Metallic，AO 默认关闭。
- 支持 `低负载`、`普通`、`高质量` 三个预设，也可以单独开关每个烘焙通道。
- 没有 Normal/Bump 节点时会自动跳过 Normal，Roughness/Metallic 优先复制直连贴图或生成灰度图。
- 默认同时生成 `ORM` 合并贴图：R=AO、G=Roughness、B=Metallic；没有 AO 时 R 通道使用白色。
- 2.4.2 起，BaseColor 烘焙会临时排除 Principled 金属度造成的漫反射衰减，浅色金属不会再被错误烘成黑色；烘焙后原材质节点会恢复。
- 默认烘焙扩边为 `32px`，看到 UV 缝线时优先调大扩边或贴图尺寸。
- UE 端会按 `slot_index` 把烘焙材质赋回对应材质槽。
- manifest 会记录烘焙 UV 的 `uv_channel_index`，UE 材质会自动使用对应 UV Channel。
- 第一版只处理静态 Mesh，不处理骨骼网格。

## UE 2.6 材质流程

- B2UE 导入后创建普通 UE 源材质，并完整保留每个材质槽的贴图、Base Color、Roughness、Metallic、Alpha 和 UV Channel。
- B2UE 不再选择或自动绑定母材质，避免和独立转换插件重复处理。
- 需要母材质实例时，在 UE 中手动运行 `工具 > 母材质转换 > 将所选内容转换为母材质实例`。
- Blender 内容更新后先重新导入，再运行一次转换；插件生成的实例会原地更新，蓝图与关卡引用不变。
