# ArtFlow：AI 美术资产管线

**把 ComfyUI、图生 3D、Blender 无头处理和 UE 编辑器（5.8 / 5.9）串成一条可演示、可度量的道具管线。从一句描述到引擎里能直接摆放的道具，全程有耗时记录；编辑器工具通过 Unreal MCP 开放给 LLM Agent。**

> **使用说明（全流程 + 每个面板怎么用）：[docs/usage.md](docs/usage.md)** · **出图与录像操作手册（照着点就能完成）：[docs/operation_manual.md](docs/operation_manual.md)**
>
> 指标页：**[docs/metrics.md](docs/metrics.md)**（20 个道具的实测基准，口径和局限写在同一页）· 简历条目核对：[docs/resume_check.md](docs/resume_check.md)

## 全流程

```
一句描述 / 需求单（P6 Dify：LLM 拆解 → 批量出图 → 审核页勾选）
  → 概念图 / 无缝贴图（P2 ComfyUI；也可在 UE 里选中白模截深度 / 线稿出图）
  → 图生 3D（P3 Hunyuan3D）→ Blender 无头：缩放、Pivot、减面、UV、烘焙、UCX 碰撞、LOD0–2
  → UE 自动导入、按母版建 MI、写 metadata → P1 规范检查（51 条规则）
  → P5 Agent：用自然语言批量改参数 / 摆放 / 修复，全部可撤销
特效支线（P4）：一句描述 → 循环序列帧 → 图集 → SubUV MI → Niagara 预览
度量（P7）：每步耗时入库 → 20 个道具基准 → docs/metrics.md
```

实测（RTX 2080 SUPER 8 GB，热启动）：20 个道具 20 个跑通、19 个一次通过，单道具机器时间中位数 1.7 分钟。人工基线和人工修整时间还没实测，节省比例暂不能引用，详见 [docs/metrics.md](docs/metrics.md)。

## 架构

```mermaid
flowchart LR
  subgraph WIN["Windows 宿主机"]
    direction TB
    UE["UE 5.8 / 5.9 编辑器 · ArtFlowDemo<br/>ArtFlow 插件：Python 工具库 + 面板<br/>规范检查 51 条 · 48 个 Toolset 工具"]
    MCP["Unreal MCP<br/>127.0.0.1:8000/mcp"]
    CC["Claude Code 等 MCP 客户端"]
    CC -- 自然语言 --> MCP --> UE
  end
  subgraph DOCKER["Docker Desktop（WSL2 后端，GPU 直通）"]
    direction TB
    ORCH["orchestrator :8765<br/>FastAPI · 任务编排 · 审核页<br/>耗时记录（SQLite）"]
    COMFY["comfyui :8188<br/>SDXL + ControlNet + IPAdapter"]
    MESH["meshgen :8190<br/>Hunyuan3D-2mini"]
    BL["blender<br/>减面 / UV / 烘焙 / UCX / LOD"]
    DIFY["dify :8090<br/>需求单 → LLM 拆解"]
    ORCH --> COMFY
    ORCH --> MESH
    ORCH --> BL
    DIFY -- 批量出图 --> ORCH
  end
  UE -- "HTTP（urllib，后台线程）" --> ORCH
  UE -. "定时拉取 /imports/pending" .-> ORCH
  EX[("交换目录<br/>E:\ArtFlow\exchange ↔ /exchange")]
  ORCH --- EX --- UE
```

- UE 只调 orchestrator，不直接调 ComfyUI；orchestrator 也不主动连 UE，由 UE 拉取待导入任务。
- 每个任务都有 `job_id`，每一步一条耗时记录（`job_id, asset, step, started_at, ended_at, duration_s, ok, retries, manual_fix_s, note`）。
- 生成服务可以换成团队的远程 GPU 服务器：在 `.env` 里填 `COMFYUI_URL` / `MESHGEN_URL`，见 [docs/meshgen.md](docs/meshgen.md)。

## 模块

每个模块都有原理文档（按「解决什么问题 → 为什么这样设计 → 已知限制 → 怎么产品化」写）和一份 1 分钟演示脚本。

| 阶段 | 模块 | 一句话 | 演示 GIF | 文档 |
|---|---|---|---|---|
| P0 | 环境与骨架 | Docker + GPU 直通，按显存自动选档位，UE 插件骨架 + Unreal MCP | `docs/demo/gif/setup.gif`（待录制） | [setup](docs/setup.md) · [演示](docs/demo/setup.md) · [环境](docs/environment.md) |
| P1 | 资产规范检查 | 51 条规则，HTML / CSV 报告，24 条一键修复（19 条可 Ctrl+Z） | `docs/demo/gif/validation.gif`（待录制） | [validation](docs/validation.md) · [演示](docs/demo/validation.md) |
| P2 | 概念图 / 贴图 | 选中白模 → 截深度 / 法线 / 线稿 → 概念图 → 给这个白模画贴图；一句话 → 无缝贴图 + MI | `docs/demo/gif/concept_texture.gif`（待录制） | [concept_texture](docs/concept_texture.md) · [演示](docs/demo/concept_texture.md) · [给模型画贴图](docs/retexture.md) |
| P3 | 图生 3D → UE | 概念图 → Hunyuan3D → Blender 减面 / UV / UCX / LOD → 自动导入建 MI | `docs/demo/gif/mesh_pipeline.gif`（待录制） | [mesh_pipeline](docs/mesh_pipeline.md) · [演示](docs/demo/mesh_pipeline.md) · [多角度贴图](docs/multiview_texture.md) |
| P4 | 特效 Flipbook | 一句描述 → 循环序列帧 → 图集 → SubUV 材质 → Niagara 预览 | `docs/demo/gif/vfx_flipbook.gif`（待录制） | [vfx_flipbook](docs/vfx_flipbook.md) · [演示](docs/demo/vfx_flipbook.md) |
| P5 | Agent | 48 个编辑器工具经 Unreal MCP 开放给 LLM；写操作走事务，批量先 plan 再 confirm | `docs/demo/gif/agent.gif`（待录制） | [agent](docs/agent.md) · [演示](docs/demo/agent.md) · [10 条指令](docs/agent_prompts.md) |
| P6 | Dify 工作流 | 需求单 → LLM 拆成固定 JSON → 批量出图 → 审核页勾选 → UE 后台自动入库 | `docs/demo/gif/dify_workflow.gif`（待录制） | [dify_workflow](docs/dify_workflow.md) · [演示](docs/demo/dify_workflow.md) |
| P7 | 度量与文档 | 20 个道具的基准、人工修整与人工基线、可复现的指标页 | `docs/demo/gif/metrics.gif`（待录制） | [benchmark](docs/benchmark.md) · [演示](docs/demo/metrics.md) · [指标页](docs/metrics.md) |

> GIF 还没录。按各模块的演示脚本录 1 分钟视频，转成 GIF 放到 `docs/demo/gif/` 下对应的文件名，再把上表的「待录制」换成 `![](docs/demo/gif/xxx.gif)`。现有的静态截图：[P3 验收](docs/img/p3_acceptance.png)、[P4 三个特效](docs/img/p4_demo_three_effects.png)。

## 快速开始

前提：Windows 11 + Docker Desktop（WSL2 后端）+ NVIDIA 驱动 + Git LFS + UE 5.8（`ue5.8` 分支）或 5.9（`ue5.9` 分支）。两个版本怎么分支、怎么同时用见 [docs/engine_versions.md](docs/engine_versions.md)。8 GB 显存可以跑（low 档）。

在仓库根目录执行（PowerShell（Windows））：

```powershell
.\scripts\Run-ArtFlow.ps1 -Mode Doctor
```

```powershell
.\scripts\Run-ArtFlow.ps1 -Mode Build
```

```powershell
.\scripts\Run-ArtFlow.ps1 -Mode Models
```

```powershell
.\scripts\Run-ArtFlow.ps1 -Mode Run
```

```powershell
.\scripts\Run-ArtFlow.ps1 -Mode Smoke -WithUE
```

1. **Doctor**：只读体检（GPU、WSL、Docker、容器内 GPU、UE、磁盘、端口），结果写到 `docs/environment/<机器>.md`。
2. **Build / Models**：构建镜像，按档位下载模型到 Docker 卷。国内网络在 `.env` 里配 `HF_ENDPOINT`、pip 源和镜像加速前缀。
3. **Run**：启动服务，等待健康检查通过。
4. **Smoke**：单元测试，加上 P2–P6 的真实出图 / 出模任务；`-WithUE` 时还会检查编辑器里能 `import artflow`。
5. 打开 `ue/ArtFlowDemo/ArtFlowDemo.uproject`，菜单 **Tools → ArtFlow** 里是各个面板。Claude Code 通过仓库里的 `.mcp.json` 连 Unreal MCP。

其他常用命令：

- 在编辑器里跑某个阶段的端到端回归：`-Mode UETest -Phase P1…P6`
- 跑 20 个道具的基准：`-Mode Bench -WithUE`
- 生成指标页：`-Mode Report`
- 演示地图：编辑器 Python 控制台执行 `from artflow import showcase; showcase.build()`，把 `/Game/ArtFlow/Generated` 下的网格、特效、无缝贴图、概念图按分区和行列摆进 `/Game/Map/MainMap`，每格标注资产名和 job_id。同名资产（重跑过的道具）只摆最新一版；要连旧版一起看，用 `showcase.build(latest_only=False)`。可重跑（只替换自己摆的 Actor），Ctrl+Z 一次还原
- 启停 Dify：`-Mode DifyUp / DifyDown`
- 停止服务：`-Mode Stop`

WSL bash 下用 `scripts/run.sh`（不含 UE 相关的步骤）。详见 [docs/setup.md](docs/setup.md)。

## 目录

```
ArtFlow/
├─ CLAUDE.md                     项目说明与阶段计划
├─ .env.example                  本机配置模板（.env 不提交）
├─ config/profiles/              按显存分档：low / mid / high
├─ scripts/
│  ├─ Run-ArtFlow.ps1            一键脚本（Doctor / Build / Run / Smoke / UETest / Bench / Report / Dify…，兼容 PS 5.1）
│  ├─ run.sh                     WSL bash 版
│  └─ ue_exec.py …               把 Python 发到打开的编辑器里执行（回归测试用）
├─ services/
│  ├─ compose.yaml               comfyui / meshgen / blender / orchestrator / models
│  ├─ comfyui/workflows/         ComfyUI 工作流（API 格式）
│  ├─ meshgen/                   Hunyuan3D 封装（module offload）
│  ├─ blender/scripts/           无头处理：清理 / 减面 / UV / 烘焙 / 碰撞 / LOD / 导出
│  ├─ orchestrator/app/          FastAPI：任务、耗时、审核页、批量出图、基准驱动（bench.py）
│  └─ dify/                      Dify 自托管覆盖配置 + 工作流 DSL
├─ ue/ArtFlowDemo/
│  └─ Plugins/ArtFlow/Content/Python/artflow/
│     ├─ validation/             P1 规则引擎、规则、报告、Data Validation 接入
│     ├─ capture/                P2 SceneCapture 截深度 / 法线 / 线稿
│     ├─ importers/              贴图 / 网格 / 特效导入
│     ├─ materials/ vfx/         母版材质、Niagara 模板
│     ├─ toolsets/               P5 Toolset（48 个工具）
│     ├─ autoimport.py           P6 后台拉取器
│     ├─ bench.py                P7 基准的 UE 侧导入
│     └─ client.py ui*.py        HTTP 客户端、面板
├─ benchmarks/
│  ├─ props_20.yaml              20 个道具（简单 7 / 中等 7 / 复杂 6）
│  ├─ baseline/                  人工基线计时表模板
│  ├─ results/                   每轮结果（p3/ 验收、p7/<run_id>/ 基准）
│  └─ report.py                  生成 docs/metrics.md
├─ tests/ue_python/              UE 侧纯逻辑的单元测试（mock unreal，在容器里跑）
└─ docs/                         模块文档、demo/ 演示脚本、metrics.md 指标页
```

## 文档索引

- 使用说明：[usage.md](docs/usage.md) · 出图与录像操作手册：[operation_manual.md](docs/operation_manual.md)
- 环境与选型：[environment.md](docs/environment.md) · [setup.md](docs/setup.md) · [comfyui.md](docs/comfyui.md) · [meshgen.md](docs/meshgen.md)
- 模块：见上面的「模块」表
- 度量：[metrics.md](docs/metrics.md) · [benchmark.md](docs/benchmark.md) · [baseline_howto.md](docs/baseline_howto.md) · [resume_check.md](docs/resume_check.md)
- 特效模板契约 / 手动兜底：[vfx_niagara_template.md](docs/vfx_niagara_template.md)
