# P2 概念图 / 无缝贴图（ComfyUI + UE 面板）

> 节点、模型版本、sha256 见 [comfyui.md](comfyui.md)；演示脚本见 [demo/concept_texture.md](demo/concept_texture.md)。

## 1. 解决美术的什么问题

- **原画**：给白模 / 灰盒出概念图。原来要截图贴进 PS，原画师对着透视描线上色，一张 2–4 小时；改造型又得重来。
- **贴图**：道具和场景需要大量「够用」的地表、墙面、木纹无缝贴图。原来去素材库找，或在 Substance 里调。找不到合适的就从照片做，去接缝、推法线、调粗糙度，一张半小时到几小时。
- **痛点**：概念阶段的产出大多是试错，要的是「快、多、能对上白模的形体」，而不是第一张就精修。

这一阶段要做到：在 UE 里选中白模，点一次按钮，一分钟左右在 Content Browser 里拿到和白模透视、轮廓一致的概念图；或者一句描述拿到能直接平铺的 D / N / ORM 三张贴图和一个 MI。每一步耗时都记下来，给 P7 算效率用。

## 2. 为什么这样设计

### 数据流

```
UE（游戏线程）                    后台线程                orchestrator :8765            ComfyUI :8188
选中网格 → SceneCapture 截 ──→ multipart 上传 ─────→ POST /concept ──→ 队列（串行）
  深度 / 法线 / 线稿 PNG                                  preflight（节点/模型齐不齐）
                                                          preprocess（深度自动拉伸）
                                                          upload_inputs ──────────→ /upload/image
                                                          comfyui_generate ───────→ /prompt + 轮询 /history
slate tick 每 2s ←── GET /jobs/{id} ←─────────────────   download_outputs
                                                          pbr_derive（贴图任务）
取回（交换目录 / HTTP）←────────────────────────────── write_exchange → E:\ArtFlow\exchange\jobs\<id>\
导入 + 写 metadata + 建 MI + P1 检查
POST /jobs/{id}/timings、/imported ──────────────────→ SQLite（与服务端步骤同表）
```

### 关键取舍

| 决定 | 备选方案 | 为什么 |
|---|---|---|
| 8 GB 卡用 **SDXL + ControlNet Union promax + IPAdapter Plus** | Flux fp8 + Flux ControlNet | 一个 Union 模型同时吃深度和线稿，比加载两个 ControlNet 省 2.5 GB；Flux 在 8 GB 上跑不动 ControlNet + IPAdapter。Flux 留给 mid/high 档，选到时自动回退并写说明 |
| 截图在 UE 里用 **SceneCapture2D + 自写后处理材质**（一个材质三种模式） | 引擎的 Buffer Visualization 截屏；在 ComfyUI 里用 Depth Anything / Lineart 预处理器从彩图估算 | 引擎里有真深度、真法线，比模型估算准而且零显存；一个 Custom HLSL 材质加 Mode 参数切换，不用维护三个材质。线稿用深度 + 法线不连续检测，对白模比 Canny 干净 |
| 截图只渲染选中的 Actor（ShowOnly），镜头沿当前视口方向自动取景 | 让用户摆专门的相机 | 演示和日常都是「在视口里看着哪就截哪」，少一步操作 |
| 深度自动拉伸放在 orchestrator（`preprocess`） | 在 UE 材质里算 | 白模在画面里深度范围很窄，材质里不知道 min/max；服务端用 numpy 按分位数拉伸，单测可覆盖 |
| 无缝靠 **环形填充（circular padding）补丁 UNet + VAE** | 生成后再做偏移 + 修补；用专门的 tiling LoRA | 不需要额外模型。补丁打在 `ModelPatcher` 的 object patch 上，不改缓存里的原模型，同一个 checkpoint 接着跑概念图不受影响 |
| 法线 / 粗糙度 / AO 用 numpy 从 albedo **推导**（`app/pbr.py`） | 专门的 PBR 生成模型（如 Material Diffusion 类） | 8 GB 卡已经被 SDXL 占满；推导 1.5 s、零显存，结果对「概念阶段够用」的贴图可以接受。高度用 FFT 环形模糊，推出来的法线也无缝 |
| orchestrator **单 worker 串行**执行 | 并发提交给 ComfyUI | ComfyUI 本身就是单 GPU 串行；串行使排队时间可见（`queue_wait` 单独记录），取消也简单（`/interrupt`）。每个任务结束调一次 `/free` 释放显存 |
| UE 网络请求走 **后台线程 + slate post-tick 回调回到游戏线程** | 用 `ScopedSlowTask` 同步等 | 生成要 20–60 秒，同步等编辑器会卡死。改资产（导入）必须在游戏线程，所以只在 tick 回调里做 |
| 取回结果优先读**交换目录**，读不到再走 HTTP 下载 | 只用 HTTP | 同机时直接读文件最快；UE 和服务不在一台机器时自动降级，不用改配置 |
| 导入用旧版 **TextureFactory** | 默认的 Interchange | 实测 UE 5.8 里 Interchange 导入的贴图没有 RF_Transactional，导入后改设置的事务撤不回来 |
| job_id 格式 `concept_20261207_141406_51853d`（无连字符） | UUID | 目录名能看出类型和时间；满足 P1 目录规则 DIR-005（不允许连字符）；UE 侧从 job_id 取日期，同一任务重复导入落在同一目录 |
| 导入后自动跑 **P1 规范检查** | 让美术手动跑 | 生成的东西一进库就合规：贴图设置按 P1 的 usage 写，metadata 满足 GEN-002 |

### metadata（每张贴图和 MI 都写）

`ArtFlow.Prompt`、`ArtFlow.Seed`、`ArtFlow.Workflow`（如 `concept_sdxl`）、`ArtFlow.JobId`，另外有 `ArtFlow.Model`、`ArtFlow.Machine`、`ArtFlow.Profile`；概念图加 `ArtFlow.StyleRef`、`ArtFlow.Controls`（各路控制强度）；贴图加 `ArtFlow.SeamScore`、`ArtFlow.PbrMethod`；工作流回退时加 `ArtFlow.Note`。同一个 seed + prompt + 工作流可以复现。

## 3. 用法

### 启动服务（PowerShell（Windows））

```powershell
.\scripts\Run-ArtFlow.ps1 -Mode Build     # 改过 Dockerfile 后
.\scripts\Run-ArtFlow.ps1 -Mode Models    # 下载 ControlNet / IPAdapter / CLIP Vision（约 5.9 GB）
.\scripts\Run-ArtFlow.ps1 -Mode Run
```

风格参考图放到 `E:\ArtFlow\refs\`（`.env` 的 `REFS_DIR`），png / jpg / webp 都行。目录为空时用内置占位图，权重自动降到 0.3。

### UE 面板

Tools → ArtFlow → **概念图 / 贴图生成**（`EUW_ArtFlow_Concept`）：

面板分两块，描述各填各的：**① 概念图**描述一个物体，**② 无缝贴图**描述一种表面材质。把物体（如 `treasure chest`）写进 ②，模型会画很多个小物体铺成墙纸，所以没有共用一个描述框。

1. 通用：资产名留空时，概念图取选中网格的名字，贴图用 `Surface`；Seed 留空表示随机。
2. ① 概念图：视口里选中网格（可多选）、调好视角，填物体描述，选风格参考，点「截图并生成概念图」。
3. ② 无缝贴图：填表面描述，选底模，点「生成无缝贴图」或「多模型对比」，不用选模型。状态栏显示截图 / 上传 / 排队 / 生成 / 导入，编辑器全程可操作。
4. 完成后预览框显示结果，Content Browser 自动定位到 `/Game/ArtFlow/Generated/<日期>/<job_id>/`。历史列表列出每一步耗时。

产物：
- 概念图任务：`T_<Asset>_Concept_D`
- 贴图任务：`T_<Asset>_D` / `_N`（DirectX 法线）/ `_ORM`（R=AO，G=粗糙度，B=金属度 0），外加 `MI_<Asset>`，父材质是 `M_ArtFlow_Prop`

### 多个底模

贴图可以指定底模，清单在 `services/comfyui/workflows/texture_models.yaml`，改完即生效，不用重建镜像。

| key | 画风 | 步数 / CFG / 采样器 |
|---|---|---|
| `sdxl_base` | 中性（不选时的默认值） | 25 / 6.5 / dpmpp_2m |
| `juggernaut` | 写实 | 30 / 5.0 / dpmpp_2m |
| `dreamshaper` | 手绘风格化（turbo），自动附加风格词 | 8 / 2.0 / dpmpp_sde |

`dreamshaper` 配了 `style_prompt`（hand-painted cartoon game texture, cel shaded, vibrant colors…），接在描述后面，并写进 metadata 和对比页。实测只换模型不加词时，`mossy cobblestone` 出来仍偏写实，和 `juggernaut` 拉不开。所以它的手绘感来自「模型 + 风格词」，不全是模型的功劳。

- 面板：「贴图底模」选一个，点「生成无缝贴图」；或点「多模型对比」，所有底模各出一套。
- 指定底模后资产名带后缀，例如 `T_Cobble_Juggernaut_D`、`MI_Cobble_Juggernaut`。
- 「打开对比页」并排显示结果、耗时和参数，可切 1×1 / 2×2 / 3×3 平铺。
- 「场景对比 / 切换材质」第一次点在视口前方摆展台（墙、地各 3×3 块平面 + 球）并把视口对准它，再点换下一套材质，机位不动。摆放和切换都能 Ctrl+Z。
- metadata 记录实际用的 `ArtFlow.Model`、`ArtFlow.ModelName`、`ArtFlow.Sampling`、`ArtFlow.StylePrompt`、`ArtFlow.CompareId`。

为什么只支持 SDXL 系：无缝靠把 UNet / VAE 的 Conv2d 改成环形填充。Flux 的主干是 Transformer，没有这些卷积，套用同一工作流得不到无缝结果，要另做接缝修补。

### Python（Output Log）

```python
from artflow import generate
generate.start_concept("weathered wooden treasure chest, painterly", style_ref="placeholder", seed=42)
generate.start_texture("mossy cobblestone", asset="Cobble")
generate.start_texture("mossy cobblestone", asset="Cobble", model="juggernaut")
generate.start_texture_compare("mossy cobblestone", asset="Cobble", seed=42)
```

### HTTP 接口（orchestrator :8765）

| 接口 | 说明 |
|---|---|
| `POST /concept` | multipart：`params`（JSON）+ `depth` / `lineart` PNG（必填）+ `normal`（可选）；单文件 ≤ 16 MB |
| `POST /texture` | JSON：`prompt`、`asset`、`seed`、`normal_strength`、`roughness_base`… |
| `POST /texture/compare?models=a,b` | 同描述、同 seed，每个底模一个任务；`models` 不传 = 全部。有底模没下载时整组不提交 |
| `GET /texture/models` | 可选底模、推荐参数、是否已下载 |
| `GET /compare/{id}` | 对比页（HTML） |
| `GET /jobs/{id}` | 状态、每步耗时、`total_server_s`、产物 URL、metadata |
| `POST /jobs/{id}/cancel` | 排队中直接取消；运行中调 ComfyUI `/interrupt` |
| `POST /jobs/{id}/timings` | UE 回报 `ue_*` 步骤耗时 |
| `POST /jobs/{id}/imported` | UE 回报已导入（幂等） |
| `GET /imports/pending` | 已完成但还没导入的任务（P6 用） |
| `GET /refs` | 风格参考列表 |

### 测试

```powershell
.\scripts\Run-ArtFlow.ps1 -Mode Smoke            # 单测 + ComfyUI 出图 + P2 真实任务（贴图 + 概念图）
.\scripts\Run-ArtFlow.ps1 -Mode Smoke -Quick     # 不跑 P2 真实任务
.\scripts\Run-ArtFlow.ps1 -Mode UETest -Phase P2 # 需要编辑器开着：截图 → 生成 → 导入 → 校验 20 项
```

`-Phase P2` 的自测会在 (5000, 0, 0) 处摆 3 个测试网格，跑一个概念图任务和一个贴图任务。之后校验以下各项，结果写入 `Saved/ArtFlow/p2_selftest.json`：
- 目录
- metadata
- 贴图设置
- MI 父材质与参数
- 导入后规范检查 0 Error 0 Warning
- 服务端加 UE 的耗时记录
- Undo / Redo

## 4. 实测结果（2026-12-07，办公室 RTX 2080 SUPER 8 GB，`--lowvram`，1024×1024，25 步）

| 场景 | UE 侧总耗时 | 服务端合计 | 其中 ComfyUI 生成 | 备注 |
|---|---|---|---|---|
| 概念图（UE 自测，选中 3 个网格） | 54.5 s | 49.2 s | 48.6 s | 截图 0.11 s，上传 0.17 s，取回 0.34 s，导入 + 检查 0.18 s |
| 贴图（UE 自测，排在概念图后面） | 108.5 s | 105.9 s | 54.6 s | 排队 49.2 s；PBR 推导 1.56 s；导入 + 建 MI + 检查 0.57 s |
| 贴图（Smoke，模型已在显存） | — | 20.9 s | 19.3 s | |
| 概念图（Smoke，合成控制图，切换模型后） | — | 56.2 s | 55.6 s | |

- UE 侧开销（截图 + 上传 + 取回 + 导入）合计不到 1 秒，瓶颈全在 GPU 生成。
- 贴图的 seam score（接缝处与内部的边缘差之比，≈1 表示无缝）实测 0.891。2×2 平铺目视看不到缝。
- 导入后的 P1 规范检查：0 Error / 0 Warning。概念图有 1 条 Info TEX-011「贴图未被引用」，符合预期，概念图本来就不进材质。
- 概念图耗时比贴图长，因为多了 ControlNet 和 IPAdapter。低显存模式下模型在 CPU 和 GPU 之间来回搬，两种任务交替执行时每次都要重新加载。

**这些不是「概念 → 引擎可用」的完整耗时。** 那要等 P3（出模）和 P7（基准集）跑完。简历里的「约 3 小时 → 50 分钟」现在还不能用这一页的数字去支撑。

### 多底模对比（2026-12-24，同一台机器）

`mossy cobblestone`，seed 42，1024×1024，从 UE 面板点「多模型对比」发起（`cmp_20261224_091808_742f43`）。单次测量，不是多次平均。

| 底模 | ComfyUI 生成（含加载模型） | 接缝分 | 导入后规范检查 | 画风 |
|---|---|---|---|---|
| SDXL base | 27.4 s | 0.900 | 0 Error / 0 Warning | 白色圆石、厚苔藓 |
| Juggernaut XL v9 | 29.4 s | 1.020 | 0 Error / 0 Warning | 写实灰石板 |
| DreamShaper XL Turbo + 风格词 | 21.3 s | 1.077 | 0 Error / 0 Warning | 手绘描边、高饱和 |

- 从点按钮到三套材质全部入库：86 s。
- 同一天另外两轮的单模型生成时间在 24–42 s 之间，第一轮最慢（41.9 / 33.4 / 29.5 s）。
- **显存被占时会慢一个数量级。** 另开着一个 UE 5.1 工程时，Juggernaut 跑了 15 分钟只到 23/30 步，只能取消。出图和录屏时只开 ArtFlowDemo。

## 5. 已知限制与失败案例

- **Flux 没做。** mid/high 档现在也跑 SDXL。metadata 里会写 `ArtFlow.Note`，不会悄悄换模型。
- **PBR 是启发式推导，不是生成的。**
  - 法线来自 albedo 的亮度，暗缝会被当成凹槽。这对石砖、木纹基本合理，对「暗色凸起」的图案（比如深色铆钉）方向会反。
  - 粗糙度只是亮度映射，金属度固定为 0。
  - 适合概念阶段和背景资产，不能替代 Substance。
- **Undo 范围（UE 5.8.4 实测）：**
  - 导入后的贴图设置和 MI 的创建 / 参数在同一个事务里，Ctrl+Z 能撤销，Redo 能恢复。
  - 导入动作本身不进事务，Ctrl+Z 不会删掉导入的贴图。
  - metadata tag 不进事务（`set_metadata_tag` 写在包级 MetaData 里），撤销后 tag 还在。我们认为来源记录保留下来反而更安全。
  - 要整体撤掉一次生成，删除 `<job_id>` 目录即可。
- **踩过的坑（已解决，记下来供排查）：**
  - 编辑器启动后第一次截图，截图材质的着色器还没就绪，引擎悄悄换成默认材质，深度 / 线稿 / 法线三张都成了普通光照画面，概念图随之变差，自测也没发现（2026-12-08 和 12-24 各中一次）。现在截图前先让材质输出全白、全黑各一次并读回像素核对，没生效就等编译，等不到就报错。
  - SceneCapture 设了 `capture_every_frame=False` 后，后处理材质不生效，截出来是普通光照画面。要同时设 `always_persist_rendering_state=True`。
  - Interchange 导入的贴图不能撤销，改用 TextureFactory。
  - `ToolsetLibrary.undo_transaction()` 默认 `can_redo=False`，会把这条记录直接丢掉。要传 `True`。Redo 没有 Python API，只能用控制台命令 `TRANSACTION REDO`。
- **截图限制：**
  - 透明材质、植被 masked 材质的线稿不准，因为深度按不透明处理。
  - 选中的物体非常扁（比如地板）时，深度拉伸后噪声明显。
  - 镜头 FOV 固定为 30°。
- **风格参考：**
  - 目前 `E:\ArtFlow\refs\` 是空的，测试都用占位图（权重 0.3），风格迁移的效果还没用真实参考图验证过。
  - IPAdapter 的 style transfer 对强笔触的画风有效，对写实照片参考效果弱。
- **低显存：**
  - 概念图和贴图交替跑时每次都要重新加载模型。
  - 同时开 UE（编辑器本身也占 1–2 GB 显存）时，生成会更慢。
  - 生成过程中不要在 UE 里开 Lumen 高画质预览。
- **生成结果的「美术质量」不稳定。** 同一 prompt 换个 seed 差异很大，实际用法是一次出多张挑一张。批量出图和勾选留给 P6。

## 6. 在团队里推广的下一步

1. **批量与挑选**：一次 4–8 个 seed 出一组缩略图，美术勾选后再导入（P6 的审核页可以直接复用）。
2. **项目风格库**：把每个项目的风格参考图、prompt 前缀、负向词做成预设，由美术组长维护，面板下拉选项目风格。
3. **更好的 PBR**：显存够的机器换 PBR 生成模型，或者接 Substance Sampler 的命令行做 Image-to-Material；接口不变，只换 `pbr_derive` 这一步。
4. **多机共享 GPU**：orchestrator 已经是 HTTP 服务，部署到组里的 GPU 服务器上，美术机只装 UE 插件。交换目录读不到时会自动走 HTTP，不需要改代码。
5. **度量**：每次生成都有耗时记录和「是否被采用」（P6 勾选），能统计出图采用率。这才是「省了多少原画时间」的真实依据。
