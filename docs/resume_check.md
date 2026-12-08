# 简历条目逐条核对（对照 CLAUDE.md 第 1 节）

> 核对日期：2026-12-08。数字全部来自仓库里的实测记录，出处写在每一条后面。测试机是 office：RTX 2080 SUPER 8 GB，low 档，UE 5.8 编辑器同时开着。
> 状态：✅ 已实测达到 · 🟡 做到了但和简历写法有出入 · ❌ 还没达到 / 没测

## 总表

| # | 简历条目 | 状态 | 一句话 |
|---|---|---|---|
| 1 | 原画 / 贴图：Flux + ControlNet 线稿 / 深度 + IPAdapter，UE 面板一键出图并回写 | 🟡 | 链路全通，但模型是 **SDXL**，不是 Flux |
| 2 | 建模 / 材质：概念图 → Hunyuan3D → Blender 减面 / UV / UCX / LOD → UE 导入建 MI | ✅ | 20 个道具实测：19 个跑通，中位数 89 s |
| 3 | 特效：ComfyUI 序列帧 → 拼 Flipbook → Niagara SubUV | ✅ | 一句描述到场景里播放 93 s |
| 4 | Agent：MCP 开放 30+ 个编辑器工具，Transaction 可撤销，多步任务人工确认 | ✅ | 47 个工具；10 条演示指令全部通过 |
| 5 | 工作流：Dify 需求单 → LLM 拆解 → 批量出图 → 美术勾选 → 自动入库，节点失败可单独重跑 | ✅ | 6 张图的机器时间约 10 分钟 |
| 6 | 资产规范检查：40+ 条规则，一键修复，输出报告 | ✅ | 51 条规则，24 条可一键修复 |
| 7 | 度量：20 个道具自测，「约 3 小时 → 50 分钟」「−70%」 | ❌ | 机器时间已实测；**人工修整和人工基线都还没测**，这两个数字现在不能写 |

## 逐条

### 1. 原画 / 贴图 🟡

- **已实测**：
  - UE 里选中白模，SceneCapture 截深度、法线、线稿 → SDXL + ControlNet Union（深度 + 线稿）+ IPAdapter Plus 出概念图，自动导入 Content Browser 并写 metadata：UE 自测 54.5 s，其中生成 48.6 s。
  - 无缝贴图 + 推导法线 / ORM + 自动建 MI：经 MCP 调用 135 s。
  - 概念图经 MCP 调用 104 s。
  - 出处：[concept_texture.md](concept_texture.md) 第 4 节，[agent.md](agent.md) 第 4 节。
- **和简历不一致**：**Flux 没做**。8 GB 卡（Turing 架构，没有 fp8 / bf16）跑不动 Flux + ControlNet + IPAdapter，mid / high 档目前也回退 SDXL。
- **建议改成**：「ComfyUI 工作流（SDXL + ControlNet 深度 / 线稿 + IPAdapter 风格参考）封装成服务……」。想保留 Flux 的话，得先在 16 GB 的 home 机器上把 Flux 档做出来并实测。
- **补充说明**：法线 / 粗糙度是从 albedo 启发式推导的，不是模型生成的。面试被问到时如实说。

### 2. 建模 / 材质 ✅（P7 基准的主体）

- **已实测**：20 个道具（简单 7 / 中等 7 / 复杂 6），一个道具做完再做下一个。出处：[metrics.md](metrics.md)，[benchmark.md](benchmark.md) 第 4 节。
  - 跑通率：19 / 20 跑通，18 个一次通过，一共重试 3 次。跑通的 19 个导入后 P1 规范检查全部 0 Error / 0 Warning，都带 LOD0–2 和 UCX 碰撞。
  - **单个道具的机器时间**（概念图出图 → 引擎里可摆放）：
    - 中位数 **89 s（1.5 分钟）**，均值 1.6 分钟，最长 2.6 分钟；
    - 按档位的中位数：简单 1.60、中等 1.38、复杂 1.70 分钟。
  - 时间花在哪（中位数）：概念图 31 s、模型加载 23 s、出模 12 s、Blender 14 s、UE 导入 1.3–1.9 s。GPU 相关的步骤占 76%。
- **要注意的地方**：
  - Hunyuan3D 只用了 **2mini-turbo 的形体模型**；贴图是概念图投影烘焙的，不是 Hunyuan3D Paint。
  - 「跑通」不等于「能用」：重试用的投影 IoU 对细长物体会误判（StreetLamp 案例）。**可用率要等作者填完 `manual_fix.csv` 才知道。**
- **建议写法**：「概念图 → Hunyuan3D（2mini，形体）→ Blender 无头脚本……；20 个道具基准中 19 个自动跑通并通过规范检查，单资产机器时间中位数 1.5 分钟（8 GB 显卡）」。可用率和人工修整时间等实测后再补。

### 3. 特效 ✅

- **已实测**：
  - 一句描述 → 16 帧 512px 首尾循环序列帧 → 图集 → `M_ArtFlow_SubUV` MI → 复制 Niagara 模板 → 预览 Actor：93 s，规范检查 0 Error 0 Warning。
  - 出帧占总耗时的 94–97%。
  - 出处：[vfx_flipbook.md](vfx_flipbook.md) 第 4 节，[agent_prompts.md](agent_prompts.md) 第 10 条。
- **补充说明**：
  - 序列帧是「程序化噪声驱动帧 + 逐帧图生图」，不是视频模型。
  - 「抠图」用的是驱动遮罩 + 亮度转 Alpha，不是通用抠图模型。
  - 简历里的「Python 拼 Flipbook 图集」准确。
- **还没测**：手工做一个 Flipbook 的耗时，没有对比数字。

### 4. Agent ✅

- **已实测**：
  - 5 个 Toolset、**47 个工具**（≥ 30）。写操作都包在 `ScopedEditorTransaction` 里；超过 20 个对象必须先 `plan_*`，再 `execute_plan(confirm=True)`。
  - 10 条演示指令全部通过 MCP 实测，包括批量改 16 个 MI 参数（0.2 s）、检查并修复目录后整体还原、按网格摆放 11 个资产，都能撤销。
  - 出处：[agent.md](agent.md)，[agent_prompts.md](agent_prompts.md)。
- **建议改成**：「30+」可以直接写成「47 个」。可以补一句实测中发现「改名会清空撤销栈」，并改了执行顺序，这是面试的好素材。

### 5. 工作流 ✅

- **已实测**：
  - 需求单 → LLM（DeepSeek）拆成固定 JSON schema，带错误回填的最多 3 轮重试 → 批量出图 → 审核页 → UE 后台拉取器自动入库。
  - 按 `job_id` 幂等；Dify 节点、单张图、入库失败都能单独重跑。
  - 6 张图：「提交 → 最后一张入库」总共 7423 s，其中 6829 s 是图出完后在等人审核；**机器时间约 602 s**（LLM 7.9 s + 出图 580.5 s + 入库 13.6 s）。
  - 出处：[dify_workflow.md](dify_workflow.md) 第 4 节。
- **讲的时候**：要区分机器时间和人等待时间，不要把 7423 s 当成管线耗时。

### 6. 资产规范检查 ✅

- **已实测**：
  - **51 条规则**（error 25 / warning 21 / info 5），覆盖命名、贴图、网格、材质、目录。
  - 24 条可一键修复，其中 19 条可以 Ctrl+Z 撤销。输出 HTML + CSV 报告，并接入了 Data Validation（保存时检查）。
  - 测试资产里预置的问题全部检出，修复后复检 0 Error。扫描 79 个资产只要 0.06 s。
  - 出处：[validation.md](validation.md)。
- **额外证据**：P7 第一轮里，我自己给 5 个道具设错了面数和凸包参数，导入后的自动检查当场报了 2 个 Error 和 3 个 Warning（[benchmark.md](benchmark.md) 第 4 节）。
- **建议改成**：「40+」写成「51 条」。

### 7. 度量与文档 ❌（部分）

- **已实测**：20 个道具的机器时间、重试次数、每一步耗时（见第 2 条）。指标页能从仓库里的文件一键复现（`-Mode Report`）。
- **还没达到**：
  1. **人工修整时间**：`benchmarks/results/p7/p7_20261208_office/manual_fix.csv` 还是空的。
  2. **人工基线**：`benchmarks/baseline/timesheet.csv` 还不存在。指标页目前和「180 分钟」的估计值比，页面上已标明「基线为估计值」。
  3. **录屏 GIF**：一个都没录，README 里是占位。
- **「约 3 小时 → 50 分钟」「−70%」现在都不能用**：
  - 「3 小时」从来没有测过；
  - 「50 分钟」和实测对不上：机器时间只有约 1.5 分钟，加上人工修整，大概率远小于 50 分钟，但要等你填了才知道。
  - 「−70%」是从这两个数推出来的，同样不能用。
- **现在能写的**：「搭建 20 个道具的基准与可复现指标页，单资产机器时间中位数 1.5 分钟，19 / 20 自动跑通」。
- **你测完以后**：把 `-Mode Report` 生成的「管线合计」和「节省」两个数换进来。只测了部分档位的话，只引用标「实测」的那几档。

## 你需要做的（按优先级）

1. 在 UE 里看 19 个生成的道具（`/Game/ArtFlow/Generated/20261208/mesh_*`），每个修到能直接摆放，在 `manual_fix.csv` 里填 `manual_fix_min` / `usable` / `fixed_what`。**c06 StreetLamp 和 c01 SlatChair 请重点看**（IoU 误判，见 [benchmark.md](benchmark.md) 第 4 节）。
2. 按 [baseline_howto.md](baseline_howto.md) 手做 2–3 个道具并计时。
3. 运行 `.\scripts\Run-ArtFlow.ps1 -Mode Report`，然后按本页第 7 条改简历的数字。
4. 按各模块的 `docs/demo/*.md` 录屏，转成 GIF 放进 `docs/demo/gif/`。
5. 简历里 Flux 的写法，二选一：改成 SDXL；或者在 home 机器（16 GB）上补做 Flux 档并实测。
