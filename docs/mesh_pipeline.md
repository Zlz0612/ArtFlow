# P3 图生 3D → Blender → UE 入库

> meshgen 服务本身（选型、显存、远程部署）见 [meshgen.md](meshgen.md)；演示脚本见 [demo/mesh_pipeline.md](demo/mesh_pipeline.md)。

## 1. 解决美术的什么问题

- **建模**：道具从概念图到引擎可用，通常要经过以下步骤：
  - 建模师在 Max / Blender 里搭高模，再拓扑低模。
  - 展 UV，烘法线 / AO，画贴图。
  - 摆 Pivot、做碰撞、做 LOD，按规范命名后导入 UE，建材质实例。
  - 一个中等复杂度的道具，熟练的人要半天到两天。
- **痛点**：
  - 原型和白盒阶段要的是「形体对、尺寸对、能放进关卡试玩」的道具，但流程里重复劳动最多的偏偏是后半段：减面、UV、碰撞、LOD、导入设置、命名、建 MI。这些步骤规则固定、容易漏。漏了碰撞或 LOD，到性能检查时才会发现。
  - AI 出模工具能给一个 20 万面的高模，但这离「引擎可用」还差得远：尺寸随机、Pivot 在中心、没有 UV、没有碰撞。

这一阶段要做到：一张概念图 → 1.5 分钟左右 → 在 Content Browser 里得到可以直接摆放的道具。要求带碰撞、三级 LOD，尺寸符合目标，按母版建好 MI，并且自动通过 P1 的规范检查。全链路每一步都有耗时记录。

## 2. 为什么这样设计

### 数据流

```
UE 面板 / P2 概念图任务                orchestrator :8765（队列串行）
  选中概念图 → POST /mesh ──────→  preflight         检查 meshgen / blender 可达；让 ComfyUI 释放显存
                                   meshgen_generate ──→ meshgen :8190（GPU）  抠图 → Hunyuan3D-2mini → 去浮块 → 20 万面 GLB
                                   meshgen_download
                                   blender_process ───→ blender :8191（CPU，无头 Blender 4.2.9）
                                                         import → clean → scale_pivot → decimate → uv → bake
                                                         → collision → lods → export（FBX + UCX + LOD 文件 + 烘焙图）
                                   texture_pack        Pillow：法线 OpenGL → DirectX，打包 ORM，BaseColor 转存
                                   write_exchange ───→ E:\ArtFlow\exchange\jobs\<id>\（manifest.json 带 mesh 段）
slate tick 轮询 ←── GET /jobs/{id}
导入（代码里写死导入设置，不弹窗）：贴图 → FBX（含 UCX）→ LOD1..n → MikkTSpace
事务内：贴图设置 / metadata / 按 M_ArtFlow_Prop 建 MI / 挂到材质槽 0
→ P1 规范检查（HTML / CSV / JSON 报告）→ 回报 ue_* 耗时
```

### 关键取舍

| 决定 | 备选方案 | 为什么 |
|---|---|---|
| **Hunyuan3D-2mini-turbo，只用形体模型** | Hunyuan3D-2.1 + Paint；TRELLIS；云 API | 8 GB 卡只放得下 mini 的形体模型（加上自写 offload，峰值 2.45 GB）。Paint 要 16 GB 以上。作者决定全部本地，不接云 API。大显存机器换模型只需改档位配置，或用远程 meshgen |
| **贴图：概念图正面投影（只投朝向且可见的面）→ 烘焙到低模** | Hunyuan Paint 多视角贴图；ComfyUI 再画一遍 | **2026-12-25 起面板默认改用多角度贴图**（见 [multiview_texture.md](multiview_texture.md)），正面投影保留为「快」的选项和接口默认值。零显存、确定性强，正面效果好；背面和侧面只有平均色，见第 5 节。接口留好了，以后换 Paint 只替换 `bake` 里 BaseColor 的来源（`basecolor_source` 字段已经区分了 mesh_texture / concept_projection / flat_grey） |
| Blender **无头容器 + 标准库 HTTP worker** | 在 orchestrator 镜像里装 Blender；用 bpy 模块（pip） | Blender 官方 tarball 版本固定（4.2.9 LTS），和 orchestrator 依赖互不干扰。worker 只用标准库，不需要 FastAPI，镜像 1.7 GB |
| **减面用 Collapse（Decimate 修改器）**，减到目标面数 | Quadric 外部库；QuadriFlow 重拓扑 | Blender 自带、稳定、速度快（20 万 → 5000 面约 3 s）。QuadriFlow 出四边面更好看，但在生成模型的非流形网格上经常失败 |
| UV：**Smart UV Project + Pack Islands** | xatlas；保留生成模型的 UV | 生成的网格没有 UV；Smart UV 自带，2500–5000 面只要 0.05 s。代价是岛多、利用率低（实测覆盖率 26–38%），见第 5 节 |
| 烘焙：Cycles CPU，**高模 → 低模**（BaseColor / 法线 / AO） | GPU 烘焙；不烘法线 | 容器里不占 GPU（GPU 留给生成）；法线从 20 万面的高模烘下来，低模细节保留得多。1024² 约 5 s |
| 碰撞三种：**box / convex / decomp（CoACD）** | UE 导入时自动生成 | 碰撞在 DCC 里生成并以 UCX_ 导出，可以审查、可复现，跟手工流程一致。凸包顶点限制在 64，物理更便宜。带开孔的物体用 CoACD 凸分解（最多 8 块，满足 P1 的 max_convex_hulls） |
| **每级 LOD 单独导出 FBX**，UE 里 `import_lod` 逐级导入 | FBX LOD Group | Blender 的 FBX 导出不支持 LOD Group |
| 法线：**Blender 烘 OpenGL，服务端一次性转 DirectX，UE 里不翻转** | 导入时让 UE 翻 G 通道（`flip_green_channel=True`） | 只在一个地方转换，manifest 里写 `normal_convention=directx`，贴图 metadata 写 `ArtFlow.NormalConvention`。导出到别的引擎时只看这一个字段 |
| 导入用旧版 **FBX 管线**，临时关闭 `Interchange.FeatureFlags.Import.FBX` | Interchange | UE 5.8 默认走 Interchange，会忽略 `FbxImportUI` 里的选项（UCX 处理、法线导入方式、单位换算）。用上下文管理器临时关掉，结束后恢复 |
| 母版 **M_ArtFlow_Prop v2**：新增 `Tint`、`RoughnessOffset` | 每个道具一个独立材质 | P1 规则要求用母版实例。v1 母版如果是代码生成且没被手改，会自动升级；美术手改过的不动，只打日志提醒 |
| 导入后**自动跑 P1** 并写报告（`Saved/ArtFlow/Reports/p3_<job_id>.html`） | 让美术手动跑 | 生成的东西进库就合规。P1 发现的问题会反过来修正管线参数（见第 4 节） |

### 法线约定（写清楚，避免最常见的错误）

| 环节 | 约定 | 说明 |
|---|---|---|
| Blender 烘焙输出 `bake_normal_gl.png` | **OpenGL（Y+，绿色朝上）** | Blender 切线空间法线的固定约定 |
| orchestrator `texture_pack` → `T_<Asset>_N.png` | **DirectX（Y−）** | Pillow 处理：G' = 255 − G，R / B 不变 |
| manifest / metadata | `normal_convention=directx` / `ArtFlow.NormalConvention=directx` | 下游只看这个字段 |
| UE 导入 | `TC_NORMALMAP`、sRGB 关、`flip_green_channel=False` | 已经是 DirectX，不要再翻 |

判断方法：在 UE 里把灯光从上往下打。凸起的边缘应该上亮下暗；如果反过来，就是绿色通道翻了两次，或者一次都没翻。

### ORM 打包（Pillow）

| 通道 | 内容 | 来源 |
|---|---|---|
| R | AO | Blender 从高模烘焙（线性） |
| G | Roughness | 常量（默认 0.6，参数 `roughness`），母版里还能用 `RoughnessOffset` 整体偏移 |
| B | Metallic | 常量（默认 0，参数 `metallic`） |

### 参数（`POST /mesh` 的 `params`，UE 面板与 `generate.start_mesh(...)` 共用）

| 参数 | 默认 | 说明 |
|---|---|---|
| `target_tris` | 5000 | LOD0 三角面预算（P1：小道具 ≤ 3000、中型 ≤ 10000） |
| `target_height_m` | 1.0 | 按高度等比缩放；Pivot 放在底面中心 |
| `lods` | `[0.5, 0.25]` | LOD1.. 相对 LOD0 的比例，必须递减，取值在 (0, 1) |
| `collision` | convex | box / convex / decomp / none |
| `max_hulls` | 8 | decomp 的最大凸包数 |
| `texture_size` | 1024 | 烘焙尺寸（2 的幂） |
| `texture_mode` | single | `single` 正面单图 / `multiview` 多角度（面板默认 multiview），见 [multiview_texture.md](multiview_texture.md) |
| `texture_style` / `texture_prompt` / `texture_style_weight` | concept / 空 / 0.5 | 只影响多角度贴图：风格参考、画风补充、参考权重 |
| `bake_samples` | 16 | Cycles 采样 |
| `roughness` / `metallic` | 0.6 / 0 | ORM 的 G / B 常量 |
| `seed` / `steps` / `octree_resolution` / `bg_mode` | — | 透传给 meshgen |

## 3. 用法

**启动服务**（PowerShell（Windows））：

```powershell
.\scripts\Run-ArtFlow.ps1 -Mode Build     # 新增 meshgen / blender 两个镜像
.\scripts\Run-ArtFlow.ps1 -Mode Models    # 下载 Hunyuan3D-2mini-turbo（low 档约 4.2 GB）
.\scripts\Run-ArtFlow.ps1 -Mode Run
```

**UE 面板**：Tools → ArtFlow → 图生 3D → 入库（`EUW_ArtFlow_Mesh`）。

- 「概念图」填 P2 任务号（`concept_...`）或本地 PNG / JPG 路径。也可以在 Content Browser 选中概念图后点「用选中贴图」自动填入。
- 填高度、三角面、碰撞、LOD 比例，点「生成并导入」。
- 完成后状态栏显示 LOD 面数、尺寸、碰撞数和规范检查结果。「打开检查报告」打开 HTML 报告。

**Python**（UE 编辑器的 Python 控制台）：

```python
from artflow import generate
generate.start_mesh_from_selection(target_height_m=0.8, collision="decomp")
generate.start_mesh(image_path="E:/ArtFlow/refs/crate.png", asset="Crate", target_tris=3000)
```

**测试：**

```powershell
.\scripts\Run-ArtFlow.ps1 -Mode Smoke               # 含 meshgen 单测、可达性、ComfyUI 出图 → 图生 3D 真实任务
.\scripts\Run-ArtFlow.ps1 -Mode UETest -Phase P3    # 编辑器开着：概念图 → 生成 → 导入 → 校验 16 项
```

- `-Phase P3` 的校验项包括：
  - 目录、命名
  - LOD 数和面数递减、LOD0 面数预算
  - UCX 碰撞
  - 高度 ±3%、Pivot 在底部中心
  - MI 父材质和贴图参数、材质槽
  - 法线约定
  - P1 0 Error 0 Warning
  - 服务端和 UE 的耗时记录
  - Undo / Redo
- 结果写入 `Saved/ArtFlow/p3_selftest.json`。

三类验收脚本（容器内）：

```bash
docker exec artflow-orchestrator-1 python -m app.p3_acceptance
```

结果写入 `/exchange/p3_acceptance/results.json`，仓库里留了一份 `benchmarks/results/p3/`。

## 4. 实测结果

测试条件：2026-12-08，办公室 RTX 2080 SUPER 8 GB，UE 5.8.4 编辑器同时开着，low 档（Hunyuan3D-2mini-turbo，module offload，每个任务结束卸载模型），贴图 1024²，Cycles CPU 16 采样。
概念图都由 P2 的 SDXL 按 prompt 出图，seed 固定为 7。原始数据见 `benchmarks/results/p3/`，下表取修复后的第 3 轮。

### 三类验收

| | 硬表面：弹药箱 AmmoCrate | 有机物：树桩 TreeStump | 带开孔：板条椅 SlatChair |
|---|---|---|---|
| 参数 | 高 0.6 m，2500 面，box 碰撞 | 高 0.7 m，5000 面，convex | 高 1.0 m，5000 面，decomp（≤ 8 块） |
| ComfyUI 出概念图 | 33.5 s | 36.3 s | 30.2 s |
| meshgen（加载 / 生成 / 后处理） | 45.0 s（25.7 / 6.3 / 11.0） | 44.9 s（25.0 / 5.3 / 12.0） | 30.6 s（22.1 / 4.7 / 1.2） |
| Blender 无头处理 | 14.3 s（减面 3.4，烘焙 6.4） | 14.4 s（减面 3.4，烘焙 6.4） | 20.4 s（CoACD 凸分解 6.5） |
| Pillow 贴图打包 | 0.6 s | 0.7 s | 0.5 s |
| 服务端合计（不含概念图） | 60.2 s | 60.2 s | 51.7 s |
| UE 导入 + 建 MI + P1 检查 | 1.35 s | 1.40 s | 1.43 s |
| 概念图 → 引擎可用（墙钟） | **约 95 s** | **约 100 s** | **约 84 s** |
| LOD 三角面 | 2500 / 1250 / 624 | 5000 / 2500 / 1250 | 5000 / 2500 / 1250 |
| 碰撞（UE 里的凸包数） | 1（UCX 盒子） | 1（64 顶点凸包） | 8（CoACD） |
| 尺寸（cm） | 64.6 × 88.0 × 59.9 | 78.5 × 79.3 × 69.9 | 52.3 × 57.1 × 100.0 |
| UV 覆盖率 / 重叠率 | 38% / 0.13% | 26% / 0.13% | 37% / 0.03% |
| 概念图投影 IoU | 0.70 | 0.80 | **0.43（告警）** |
| BaseColor 近黑像素 | 0.1% | 0.0% | 1.4% |
| 导入后 P1 检查 | **0 Error / 0 Warning / 0 Info** | **0 / 0 / 0** | **0 / 0 / 0** |

![P3 验收：概念图 / 首轮 / 修复后](img/p3_acceptance.png)

### 结论

- **三类都跑通了。** 每一类都在 1.5 分钟左右得到带三级 LOD、UCX 碰撞、尺寸正确、按母版挂好 MI 的道具，P1 规范检查 0 问题。
- **瓶颈是 GPU 生成。** 其中模型加载（22–26 s）占了 meshgen 一半：8 GB 卡要把显存让给 ComfyUI，每次都得重新加载。GPU 独占或用远程 meshgen 时，这部分可以省掉。
- **UE 侧开销可以忽略。** 导入、建 MI 和检查合计 1.4 s。
- **可复现。** 同一台机器、同一 seed 跑三轮，三类的面数和包围盒完全一致。
- **这还不是「概念 → 引擎可用」的完整人工对比。** 美术检查和修整的时间（`manual_fix_s`）要到 P7 的 20 个道具基准里，由作者亲手计时后才有。

## 5. 已知限制与失败案例

### 失败案例 1（已修复）：BaseColor 大片黑斑

- **现象**：首轮验收导入 UE 后，弹药箱上有大片黑色污块（见上图第二行）。法线和 ORM 都正常，只有 `T_AmmoCrate_D` 有 **54%** 的像素接近纯黑，而且很多黑块落在有效的 UV 岛内部。
- **原因**：
  - 投影用的概念图是 meshgen 抠图后的 `input.png`，背景是 RGBA(0,0,0,0)。
  - 概念图是三分之四视角，投影却是正面平行投影，模型剪影和概念图对不齐（IoU 0.70），落在 alpha 之外的面就采到了黑色。
- **排查过程**：先怀疑是烘焙 margin 太小（8 px），低 mip 下岛间黑边会渗进来。把 margin 改成 size/8 后重跑，几乎没有变化，说明不是主因。逐张检查三张贴图后，才定位到 BaseColor 本身。（margin 的改动保留，作为预防。）
- **修复**：投影前用 push-pull 金字塔把透明区域填成最近的前景色（`process_mesh.py::_push_pull_fill`）。修复后近黑像素降到 0.1% / 0.0% / 1.4%。
- **防回归**：orchestrator 的 `texture_pack` 步骤会把 BaseColor 的近黑占比写进耗时 note，超过 20% 时标注「偏高」。

### 失败案例 2（已缓解）：底色错位

- **现象**：
  - 板条椅的剪影和概念图 IoU 只有 0.39–0.43，Blender 打出告警；椅腿和靠背侧面采到了相邻的颜色或背景填充色。
  - 2026-12-09 把全部生成资产摆进演示地图后，作者发现大多数模型都有「贴图偏移」：宝箱盖子拉成条纹、弹药箱背面是正面的镜像、武器架后排的剑拿到了前排的颜色。
- **原因**：一张三分之四视角的概念图，正面平行**穿透**投影到整个模型上。
  - 背面得到镜像的正面颜色，侧面（掠射角）被拉成条纹。
  - 被前面部件挡住的部分拿到的是前面那个部件的颜色。
  - 视角本身对不上：细长部件在两个视角下的位置偏差比部件本身还宽。
- **排查**：先怀疑投影方向选错了（现在只在 ±X / ±Y 四个方向里按剪影 IoU 选）。在 blender 容器里对 6 个模型做了 yaw 0–360°、俯仰 0–45° 的全搜索：最佳角度每个模型都不一样（220°、290°、50°、110°……），4 个模型的最佳结果反而低于现在的四选一。结论：Hunyuan3D 输出没有统一的「概念图相机」约定，靠调投影角度修不好。
- **修复（两处一起做）**：
  - **B：只投朝向观察者且可见的面**（`process_mesh.py::projection_weights`）。顶点法线与观察方向的夹角余弦在 0.2–0.55 之间平滑过渡；朝向观察者的顶点再向观察者打一条射线（BVHTree），被自身挡住的权重为 0。其余部分用概念图前景的平均色，细节靠法线 / AO。IoU 低于 `--min-proj-iou`（默认 0.5）时整件只用平均色（`projection_mode=fallback_only`），不投错位的色块。
  - **A：概念图改成正视图**：所有给图生 3D 用的提示词（P6 `PROP_HINT`、基准 `style_suffix`、P3 验收 / 冒烟）把 `three-quarter view` 换成 `front view, straight-on orthographic, eye level`，P6 负面词加 `three-quarter view, angled view, isometric, top-down view`。
- **复测**（`benchmarks/results/p7/p7_frontview_ab`，s01 / m02 / c01 / c04，同 seed，office 机器）：

  | 道具 | 旧 IoU（三分之四视角） | 新 IoU（正视图） | 新投影模式 | 投到概念图颜色的顶点占比 | 被遮挡剔除 |
  |---|---|---|---|---|---|
  | AmmoCrate | 0.773 | 0.730 | facing_visible | 19.1% | 6.9% |
  | TreasureChest | 0.750 | 0.834 | facing_visible | 19.5% | 6.8% |
  | SlatChair | 0.389 | 0.403 | fallback_only | 0% | — |
  | WeaponRack | 0.677 | 0.526 | facing_visible | 30.2% | 0.5% |

  - 4 个都一次通过，没有重试（旧基准里 SlatChair 重试 2 次仍失败）。
  - 目视：背面镜像、侧面条纹、遮挡串色都消失了；正面细节保留。代价是背面和侧面变成单色，看起来「素」。
  - **A 只部分奏效**：SDXL 不总听视角提示词，弹药箱的概念图仍然是三分之四视角；IoU 有升有降（WeaponRack 新概念图里的剑向两侧张开，模型没完全复现）。B 是主要改进。
  - TreasureChest 新模型最长边 ≤ 60 cm，被 P1 归为 prop_small，5000 面超了 3000 面预算（MESH-001 报错）。这是基准参数的问题，不是投影的问题：m02 的 `target_tris` 应按小件给 3000。
- **剩余问题**：正面投影下，背面和侧面只有平均色。2026-12-25 用[多角度贴图](multiview_texture.md)解决：控制图从模型本身截，四面都有颜色。

### 其他已知限制

- **有机物细节**：5000 面时，树桩的细根被合并，切面感明显。根须这类细长结构，要么提高面数预算（P1 中型道具上限 10000），要么接受它只适合中远景。
- **硬表面倒角**：2500 面下，面板缝和螺栓主要靠法线贴图表现，近看轮廓偏圆。
- **UV 利用率低**：Smart UV 在生成网格上切出几百个小岛，覆盖率只有 26–38%，贴图有效分辨率大约打了对折。
- **背面和侧面只有平均色**：概念图只投到朝向观察者且可见的面（见失败案例 2）；2026-12-09 之前生成的模型仍是旧的穿透投影（背面镜像、侧面拉伸），需要的话按同参数重跑。
- **凸分解上限**：凸包数受 P1 的 `max_convex_hulls=8` 限制。椅子这类物体的细腿和板条会被合并成较粗的块，适合阻挡和放置，不适合精确的穿越碰撞。这一点没有逐个凸包核对过。
- **撤销范围**：
  - 「贴图设置 / MI / 材质槽 / metadata」在一个事务里，Ctrl+Z 能撤销，Redo 能恢复（`-Phase P3` 自测覆盖）。
  - FBX 和 LOD 的导入动作本身不进事务。要撤掉一次生成，删除 `<job_id>` 目录。
- **Interchange**：UE 5.8 默认用 Interchange 导入 FBX，会忽略我们的导入设置。所以导入期间临时关闭 CVar。以后引擎移除旧管线时，需要改成 Interchange 的 pipeline 配置。

### 开发中 P1 检查抓到的管线问题（已修复）

| P1 规则 | 现象 | 原因 → 修复 |
|---|---|---|
| MESH-002 LOD 数量 | 只有 2 级 LOD | 冒烟默认参数只给了一个比例 → 默认改为 `[0.5, 0.25]` |
| MESH-014 尺寸合理性 | 网格只有 1 cm | FBX 单位没换算 → 导入设置加 `convert_scene_unit=True` |
| MESH-016 默认材质 | 材质槽名是 `M_Low` | 导出 LOD 前没换成干净的材质槽 → 导出前统一为 `M_<name>` |
| MESH-017 MikkTSpace | 切线空间不是 MikkTSpace | 导入法线用 `IMPORT_NORMALS`，导入后每级 LOD 打开 `use_mikk_t_space` |

这是「生成管线 + 规范检查」组合的价值：规则写一次，生成的每个资产都自动接受检查，管线本身的 bug 也会被规则抓出来。

## 6. 在团队里推广的下一步

1. **多视角贴图**：「ComfyUI 多视角 + 投影」已完成（[multiview_texture.md](multiview_texture.md)）；显存够的机器还可以接 Hunyuan3D-Paint 对比，替换 `bake` 里 BaseColor 的来源。其余步骤（UV、碰撞、LOD、导入、检查）都不用动。
2. **更好的 UV**：换成 xatlas 或 Blender 4.x 的 UV packer 优化参数，目标是覆盖率 > 60%，并按 texel density 统一尺寸。P1 已经有 UV 规则，可以直接作为验收标准。
3. **参数预设**：按道具类别（小道具 / 家具 / 建筑件）预设高度、面数、碰撞类型、LOD 比例，由 TA 维护，美术只选类别。
4. **共享 GPU**：组里一台大显存服务器跑 meshgen（全尺寸模型、常驻），美术机只装 UE 插件。现在已经能通过 `MESHGEN_URL` + token 做到。
5. **人工修整时间入表**：每个道具记录「生成后美术又修了多久」（`manual_fix_s`）。这才是 P7 算降本增效的依据，不能只看生成耗时。
