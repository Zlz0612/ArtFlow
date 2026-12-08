# P4 特效 Flipbook：一句描述 → 序列帧 → 图集 → Niagara

> 演示脚本见 [demo/vfx_flipbook.md](demo/vfx_flipbook.md)；Niagara 模板的契约和手动兜底见 [vfx_niagara_template.md](vfx_niagara_template.md)。

## 1. 解决美术的什么问题

- **特效美术**做一个循环的火焰、烟雾或魔法光圈 Flipbook，常见流程是：
  - 在 EmberGen / Houdini / AE 里模拟或手绘，渲染出序列帧；
  - 在 PS 或 TexturePacker 里拼图集，手动调 padding、裁边、对齐；
  - 进 UE 导入贴图，改压缩和贴图组，建材质实例填行列数；
  - 在 Niagara 里复制一个已有特效，换材质、调发射参数，摆到场景里看效果。
- **痛点**：
  - 原型阶段要的往往是「先有一个能看的火」。上面每一步都不难，但步骤多、容易错（行列数填错、padding 不够导致 mip 渗色、首尾接不上一跳一跳）。一个简单 Flipbook 从零到场景里播放，熟练的人也要 1–2 小时。
  - 帧数、行列、帧率这些信息散落在 PS 文件名、材质参数和 Niagara 模块里，改一个地方容易忘了另外两个。

这一阶段要做到：在面板里选预设、写一句描述，几分钟后场景里就有一个**首尾循环**的序列帧粒子。图集、MI、NS 都按规范命名，带 metadata，自动通过 P1 规范检查，每一步都有耗时记录。

## 2. 为什么这样设计

### 2.1 序列帧怎么出：两种方案的评估

本机为 RTX 2080 SUPER 8GB（low 档），桌面程序常驻约 3.3 GB 显存。

| | A. 视频模型（Wan2.1-T2V-1.3B，ComfyUI 原生支持） | **B. 程序化运动驱动 + 固定种子逐帧图生图（SDXL，已选）** |
|---|---|---|
| 显存 | 1.3B fp16 + umT5 文本编码器。8GB 需要分块或卸载到 CPU，同时开着 UE 很紧 | 只用 P2 已下载的 SDXL + ControlNet Union，和 P2 一样能跑 |
| 速度 | 估计 2080S 上 480p × 33 帧要 5–10 分钟（未实测） | 实测 512px × 16 帧 1.5–2 分钟（见第 4 节） |
| 运动 | 自然，但常带镜头运动，不像特效贴图 | 运动形状由程序生成的驱动帧决定（火焰上升、烟雾扩散、光圈旋转），完全可控 |
| 循环 | 首尾接不上，需要再做交叉淡化 | 驱动帧用傅里叶域相移的周期噪声，**天然首尾循环** |
| 背景 / Alpha | 背景不保证纯黑，需要抠图模型 | 驱动帧背景纯黑，再乘驱动遮罩，直接用亮度转 Alpha |
| 闪烁 | 少 | 主要风险。对策：整批同一个噪声种子（`LatentBatchSeedBehavior=fixed`）、denoise 0.42、ControlNet 深度锁形状 |
| 新增下载 | 约 3–6 GB | 无 |

**选 B 的理由**：8GB 能跑、能循环、背景干净。对游戏特效序列帧来说，这三条比「运动自然」更重要。

A 留给 mid 档机器（16GB 显卡）作为备选：把 `workflows.py` 里的 VFX 工作流换成 Wan2.1 的 T2V 工作流即可，后面的拼图集、导入、Niagara 不用改。AnimateDiff 也考虑过：SDXL 版质量差，SD1.5 版又要再下一套模型，所以没选。

**B 的小实验（2026-12-08，512px × 16 帧，帧间平均差 = 相邻帧像素差均值，越接近驱动帧越说明 AI 没有额外加闪烁）：**

| 预设 | 参数 | 每帧耗时 | 总耗时 | 帧间差（出图 / 驱动） | 观察 |
|---|---|---|---|---|---|
| 火焰 | denoise 0.5，cn 0.5，每批 4 帧 | 7.3 s | 116 s | 3.95 / 2.99 | 个别帧被画成灯笼、杯子 |
| 火焰 | denoise 0.42，cn 0.6，每批 8 帧 | 20.3 s | — | 3.22 / 2.99 | 闪烁明显变小；8 帧一批在 lowvram 下换页，反而更慢 |
| 烟雾 | 默认，每批 4 帧 | 14.3 s | 229 s | 5.00 / 4.81 | 驱动顶部被格子截断（已修） |
| 魔法光圈 | 默认，每批 4 帧 | 11.7 s | 187 s | 5.11 / 5.33 | 比驱动帧还稳 |

结论：默认 denoise 0.42、ControlNet 强度 0.6、每批 4 帧。

### 2.2 数据流

```
UE 面板（EUW_ArtFlow_VFX）                orchestrator :8765（队列串行）
  预设 + 一句描述 → POST /vfx ──────→  preflight        检查 ComfyUI；释放 meshgen 显存
                                       drive_frames     vfx_drive.py：numpy 周期噪声 → 16 帧驱动 + 遮罩 → 拼成网格上传
                                       comfyui_generate ──→ ComfyUI：ArtFlowSplitGrid 拆帧 → VAEEncode → 固定噪声
                                                             → ControlNet Union(depth) → KSampler（每批 4 帧）
                                       flipbook_pack    驱动遮罩压背景 → flipbook.py 拼图集 → PNG + flipbook.json + GIF
                                       write_exchange ──→ E:\ArtFlow\exchange\jobs\<id>\
slate tick 轮询 ←── GET /jobs/{id}
导入 /Game/ArtFlow/Generated/<日期>/<job_id>/VFX/：
  T_<名>_Flipbook_D（Effects 组、sRGB）→ MI_<名>（M_ArtFlow_SubUV，行列 / 帧数 / 帧率来自 flipbook.json）
  → 复制 NS_ArtFlow_SubUV_Template 为 NS_<名>，只改 User 参数 → 预览 NiagaraActor → P1 规范检查
```

### 2.3 拼图集脚本 `services/orchestrator/app/flipbook.py`

可以单独用：`python -m app.flipbook <帧目录> -o out.png --cols 4 --rows 4 --cell 256 --alpha luma`（容器内）。

| 步骤 | 做法 | 为什么 |
|---|---|---|
| Alpha | `luma`：取 RGB 最大通道，经黑点 0.03 / 白点 0.85 拉伸；另有 `key`（色键）、`alpha`（用原图 Alpha）、`none` | 取最大通道而不是亮度：纯蓝的魔法光、纯红的火焰按亮度公式会偏暗 |
| 裁边对齐 | `union`：所有帧共用一个包围盒（默认）；`centroid`：每帧按重心居中；`none` | 共用包围盒保证帧间不跳动；居中模式适合「本体不动，只有形状变」的素材 |
| 时域平滑 | 可选，0–0.33，和前后帧加权平均，循环时首尾相接 | 烟雾预设开 0.15，压掉 AI 的帧间闪烁 |
| 颜色模式 | `premultiplied`（Additive 用）：间隙保持纯黑；`straight`（Translucent 用）：反预乘后把颜色往透明区扩散 | Additive 下黑色等于不可见，padding 必须是黑的；Translucent 下透明像素的颜色会在 mip 和双线性过滤时渗出来，必须先扩散 |
| 排布 | 自动选列数（2 的幂，列 ≥ 行），单元格加 padding；总尺寸超过 `max_atlas` 时自动缩小单元格 | 16 帧 × 256px = 1024，正好卡在 P1 对 VFX 贴图的尺寸上限 |
| 元数据 | rows / cols / frames / fps / loop / cell / padding / 每帧包围盒 / 覆盖率 / 相邻帧差 / 首尾差 | UE 导入直接读这个 JSON，行列数不需要人填；相邻帧差和首尾差是质量指标 |

### 2.4 材质：帧切换放在 MI 里，不放在 Niagara 里

`M_ArtFlow_SubUV`（`materials/masters.py` 用代码生成，无光照、双面、Translucent，可用于 Niagara Sprite）：

- 两个 Custom HLSL 节点分别算当前帧和下一帧的 UV，按小数部分混合（FrameBlend），帧率低时也不会一跳一跳。
- 两种时间模式：
  - 粒子模式：帧号 = 粒子 RelativeTime × Frames × Loops。导入时 `Loops = 寿命 × 帧率 / 帧数`，让播放速度等于图集帧率。
  - 世界时间模式：`UseWorldTime=1`，帧号 = 时间 × FPS。光圈用这个，所有粒子同步。
- Emissive = 贴图 RGB × Tint × 粒子颜色 × EmissiveBoost × 粒子 Alpha；Opacity = 贴图 A × 粒子 Alpha。
- 火焰、光圈在 MI 上把 BlendMode 覆盖为 Additive，烟雾保持 Translucent。

**备选方案**：Niagara Sprite Renderer 自带 SubImage Size，配合 `SubUVAnimation` 模块。没选它，是因为那样行列数要写进 NS（渲染器属性 + 模块输入），而且换图集时 MI 和 NS 都要改。现在所有图集信息只在 MI 上，NS 只管「怎么发射」，一个 Niagara 模板可以配任意图集。代价是材质指令多一点（两个 Custom 节点 + 两次采样）。

### 2.5 Niagara：复制模板 + 改 User 参数

- 模板 `NS_ArtFlow_SubUV_Template` 由 `vfx/niagara.py` 通过 UE 5.8 的 Toolset Registry（`NiagaraToolset_System`）**用代码搭建**，不需要手动建：基于 Fountain 发射器，加 10 个 User 参数，把模块输入链接到 User 参数，渲染器材质绑定 `User.SpriteMaterial`。
- 每个特效：`duplicate_asset` 复制模板 → `AddUserVariables` 写 User 参数默认值（同名即替换）→ 打 `ArtFlow.Template` 标签。
- 预设的发射参数（`importers/vfx.py` 的 `PRESET_FX`）：

| 预设 | 发射率 | 寿命 | 尺寸 | 速度 / 锥角 | 重力 Z | 混合 | 时间模式 |
|---|---|---|---|---|---|---|---|
| fire | 14/s | 1 s | 120 | 40 / 8° | +60 | Additive | 粒子 |
| smoke | 6/s | 3 s | 160 | 50 / 15° | +20 | Translucent | 粒子 |
| magic_ring | 2/s | 1.5 s | 220 | 0 | 0 | Additive | 世界时间 |

**为什么不从代码生成整张 Niagara 图**：Niagara 的模块图很复杂，版本间变化大。只改 User 参数默认值是最稳定的接口，而且特效美术可以随时改模板（换形状、加光源、加碰撞），管线不受影响。

## 3. 用法

- **面板**：Tools → ArtFlow → 特效 Flipbook → Niagara（`EUW_ArtFlow_VFX`）。
  - 选预设和帧数，写一句英文描述（可空），点「生成特效」。
  - 完成后状态栏显示图集规格、首尾差、规范检查结果。
  - 「定位资产」在 Content Browser 里选中三件产物；「聚焦预览」选中场景里的预览 Actor。
- **Python**（编辑器内）：

  ```python
  from artflow import generate
  generate.start_vfx("fire", "campfire flames", seed=1234)                 # 默认 16 帧
  generate.start_vfx("smoke", "soft white smoke", frames=8, steps=15)      # 额外参数透传给 /vfx
  ```

- **HTTP**：`POST http://127.0.0.1:8765/vfx`，body 见 `GET /vfx/presets`。
- **自测**：
  - `.\scripts\Run-ArtFlow.ps1 -Mode UETest -Phase P4`（PowerShell（Windows），编辑器已打开）：8 帧光圈端到端，18 项检查，结果写 `Saved/ArtFlow/p4_selftest.json`。
  - `.\scripts\Run-ArtFlow.ps1 -Mode Smoke` 里含 P4 服务端冒烟（不经 UE）。
  - 三个演示特效：编辑器 Python 里 `from artflow import selftest_p4; selftest_p4.demo()`，结果写 `Saved/ArtFlow/p4_demo.json`。
- **单元测试**：`services/orchestrator/tests/test_p4.py`（容器内 pytest，共 57 项，含假 ComfyUI 的完整任务）。

## 4. 实测结果

测试机：RTX 2080 SUPER 8GB，ComfyUI `--lowvram`，UE 5.8 编辑器同时开着。2026-12-08 实测。

![三个演示特效在场景里播放：火焰、烟雾、魔法光圈](img/p4_demo_three_effects.png)

**三个演示特效**（16 帧，512px，20 步，seed 1234，同时排队、服务端串行执行；数据来自 `Saved/ArtFlow/p4_demo.json` 和 SQLite 耗时表）：

| 预设 | 描述 | comfyui_generate | 其余服务端步骤 | UE 导入 | 不含排队的总耗时 | 图集 | 相邻帧差 / 首尾差 | P1 检查 |
|---|---|---|---|---|---|---|---|---|
| fire | campfire flames | 82.7 s | 2.7 s | 1.6 s | **约 88 s** | 4×4，1024px，24 fps | 0.0121 / 0.0135 | 0 Error 0 Warning |
| smoke | soft white smoke | 121.1 s | 4.0 s | 1.4 s | **约 131 s** | 4×4，1024px，16 fps | 0.0082 / 0.0076 | 0 Error 0 Warning |
| magic_ring | summoning circle | 101.8 s | 3.5 s | 1.6 s | **约 113 s** | 4×4，1024px，20 fps | 0.0192 / 0.0208 | 0 Error 0 Warning |

- 时间几乎全花在 ComfyUI 出帧上（94–97%）。驱动帧生成、拼图集、UE 导入加起来不到 5 秒。
- 三个一起排队时，最后一个从点击到场景里播放用了 324 s（前面排队 211 s）。
- 首尾差和相邻帧差在同一量级，说明循环接缝和普通相邻两帧一样平滑，看不出跳变。
- 三个都在场景里正常循环播放（上图在 Simulate 模式下截取）。

**端到端自测**（`-Mode UETest -Phase P4`，8 帧，15 步，光圈）：18 项检查全部通过，UE 侧总耗时 55.9 s，其中 comfyui_generate 50.9 s，UE 导入 1.5 s。检查项包括：

- 目录、命名、metadata（Prompt / Seed / Workflow / JobId / Flipbook）；
- 贴图 2 的幂、不超过 1024、sRGB、Effects 组；
- MI 行列、帧数、帧率与 flipbook.json 一致，BlendMode 覆盖为 Additive；
- NS 的 User 参数齐全，SpriteMaterial 指向 MI，堆栈 0 Error 0 Warning；
- 预览 Actor 存在；P1 检查 0 Error 0 Warning；耗时记录齐全；Undo / Redo 预览 Actor。

**和手工流程对比**：手工做一个简单 Flipbook（序列帧 → 拼图 → 导入 → MI → Niagara）的耗时，要等 P7 由作者亲手计时，这里不写估计值。

## 5. 已知限制与失败案例

- **AI 偶尔「画成物体」**：denoise 偏高时，火焰个别帧会被画成灯笼、杯子（小实验第一组）。现在默认 0.42 + ControlNet 0.6 基本压住了，但换一个奇怪的描述还可能出现。对策：换种子，或调低 `denoise`。
- **闪烁**：逐帧图生图天生会比驱动帧多一点闪烁。烟雾默认开 0.15 的时域平滑；火焰和光圈靠 Additive 叠加本身能掩盖一部分。要做到电影级稳定，要换视频模型（方案 A）。
- **光圈是面向相机的精灵**：地面上「平躺」的魔法阵需要把渲染器改成 Velocity Aligned / Custom Facing 朝上，这一步没有自动化，可在模板里加一个变体。
- **8GB 显存下每批只能 4 帧**：每批 8 帧在 `--lowvram` 下会触发换页，单帧耗时从 7 秒涨到 20 秒。
- **撤销范围**（2026-12-08 实测）：
  - 预览 Actor 的摆放可以 Ctrl+Z / Redo（自测第 18 项）。
  - 贴图设置和 MI 参数在同一个事务里。
  - 贴图导入、`duplicate_asset` 复制 NS 不进事务，和 P2 / P3 一致：要删掉结果，删 job 目录即可。
  - NS 的 User 参数通过 Toolset 写入，Toolset 自带一步撤销。
- **编辑器在后台时粒子不播放**：UE 默认开着「后台时降低 CPU 占用」，编辑器不在前台时世界几乎不 tick。这时截图会以为特效没生成。实际排查过：关掉这个选项或切回编辑器窗口，就能看到正常播放。
- **Stack Issues 里有 3 条 Info**：Fountain 默认发射器的模块版本升级说明，不影响运行。
- **模板继承了 Fountain 的 ScaleColor 模块**：粒子颜色和 Alpha 随寿命淡出，这是想要的效果；如果美术希望完全由图集控制透明度，可以在模板里关掉它。

## 6. 在团队里推广的下一步

- **预设库**：把 `PRESET_FX` 和驱动帧生成器做成数据表（DataTable / YAML），由特效美术维护，新增「电流」「水花」等预设不用改代码。
- **多模板**：按用途给不同的 Niagara 模板（地面贴花式光圈、带光源的火、带碰撞的火花），模板契约不变，面板里选模板。
- **方案 A 接入**：在 mid / high 档机器或云端 GPU 上提供 Wan2.1 视频模型后端，同一套图集和导入流程，按机器能力自动选。
- **质量门槛**：`flipbook.json` 里已经有相邻帧差和首尾差，可以设阈值，超标时自动换种子重跑，或者让美术在审核页里挑（接 P6 的审核流程）。
- **度量**：P7 会对比「手工做一个简单 Flipbook」和管线生成的耗时。
