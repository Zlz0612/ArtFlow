# ArtFlow：AI 美术资产管线（项目说明）

> 给 Claude Code 的项目说明，每次会话自动读取。具体任务由作者按阶段粘贴提示词，一次只做一个阶段。

## 1. 项目目的

- ArtFlow 是一个技术美术工具开发的演示项目，每个模块都要能现场演示、能讲清楚原理和取舍。
- 对标的能力范围：DCC 和 UE 中的美术工具开发与维护；AI 智能体在原画 / 建模 / 材质 / 动画 / 特效全链路落地；Agent 工作流串联多模型、集成到 DCC / 引擎工具链；可量化的降本增效指标；技术文档与推广；前沿 AI 技术的 POC 与产品化。
- 项目要把下面这些能力**真的做出来**。验收标准就是每一条都能现场演示：
  1. **原画 / 贴图**：ComfyUI 工作流（Flux + ControlNet 线稿 / 深度 + IPAdapter 风格参考）封装成服务；UE 面板里选中模型 → 截深度 / 法线 → 出概念图或贴图，自动回写 Content Browser。
  2. **建模 / 材质**：概念图 → Hunyuan3D 出模 → Blender 无头脚本减面、展 UV、生成 UCX 碰撞与 LOD → UE 自动导入并按母版建材质实例。
  3. **特效**：ComfyUI 出序列帧 → Python 拼 Flipbook 图集 → 自动生成 Niagara SubUV 材质实例与预览粒子。
  4. **Agent**：用 MCP 把 30+ 个编辑器 Python 工具开放给 LLM，自然语言完成批量改材质参数 / 摆放 / 生成 LOD / 规范检查；写操作走 Transaction 可撤销，多步任务设人工确认。
  5. **工作流**：Dify 串联「需求单 → LLM 拆解提示词 → ComfyUI 批量出图 → 美术勾选 → 自动入库」，节点失败可单独重跑。
  6. **资产规范检查**：40+ 条规则、一键修复、输出报告。
  7. **度量与文档**：每个环节记录前后耗时；自测 20 个道具，对比单资产从概念到引擎可用的耗时；配套使用文档与录屏教程。
- **数字必须来自真实测量。** 「约 3 小时 → 50 分钟」「−70%」只是目标值。跑完基准后以实测为准，并明确指出哪些数字要改。

## 2. 硬约束

### 2.1 环境：Docker / WSL2 优先

- 选择顺序：Docker（Docker Desktop + WSL2 后端）> WSL2 Ubuntu > Windows 项目内 `.venv` > 全局安装到 Windows（禁止；确有必要先说明原因，等作者同意）。不选上一级时用一句话说明原因。
- 必须留在 Windows 的：UE 编辑器与插件、UE 内的 Python 脚本、PowerShell 启动脚本。显卡驱动只在 Windows 上，容器通过 GPU 直通使用显卡，不要在容器或 WSL 里装驱动。
- 镜像固定版本号，不用 `latest`；CUDA 版本与 PyTorch 匹配。
- 模型、缓存这类大文件放 Docker named volume，不通过 `/mnt/e` 做重 IO。和 Windows 交换的只有成品小文件（见第 3 节交换目录）。
- 密钥放 `.env`（不提交），提供 `.env.example`。
- 提供 `scripts/Run-ArtFlow.ps1`（兼容 Windows PowerShell 5.1），至少支持 `-Mode Build | Smoke | Run | Stop`；另附 `run.sh`。每次改完镜像都跑一次 Smoke 并报告结果。
- 国内网络环境：Hugging Face 下载走可配置的 `HF_ENDPOINT`（例如 hf-mirror）或 ModelScope；pip 源、Docker 镜像源都做成 `.env` 配置项，不写死。
- 动手前先只读检测：`wsl --status`、`docker version`、容器内 `nvidia-smi`、显存大小、已安装的 UE 版本、磁盘剩余空间。结果写进回复和 `docs/environment.md`。
- 每段命令标注执行环境：`PowerShell（Windows）` / `WSL bash` / `容器内`。

### 2.2 UE 侧

- 引擎：UE 5.8 或更新版本（自带实验性的 Unreal MCP 插件和 Toolset Registry）。本机没有就停下，让作者用 Epic Launcher 安装，不要在 5.5 上硬做 Agent 部分。
- 工程：`ue/ArtFlowDemo/ArtFlowDemo.uproject`。工具代码全部放在工程插件 `ue/ArtFlowDemo/Plugins/ArtFlow/`：Python 在 `Content/Python/artflow/`，入口是 `Content/Python/init_unreal.py`。
- UE Python 只用标准库和 `unreal` 模块：HTTP 用 `urllib`，不往引擎自带的 Python 里 pip 装包。
- 所有写资产、改场景的操作都包在 `unreal.ScopedEditorTransaction` 里，保证 Ctrl+Z 可撤销。批量操作先支持 `dry_run=True`。
- 耗时操作用 `unreal.ScopedSlowTask` 显示进度并允许取消。日志统一加前缀 `[ArtFlow]`。
- 网络请求不能卡住编辑器：请求放后台线程，或用 `unreal.register_slate_post_tick_callback` 轮询；改资产只能回到游戏线程做。
- UI 要薄：Editor Utility Widget 只放按钮和列表，逻辑全在 Python。UI 资产能通过 Unreal MCP 自动创建就自动创建；做不到就写出逐步手动搭建说明，**不要假装已经建好**。
- 不确定某个 Python API 在当前引擎版本里是否存在时，先在编辑器里用 `dir()` / `help()` 或查官方文档确认，再写代码。
- 资产命名：`SM_` `SK_` `T_`（后缀 `_D` `_N` `_ORM` `_M`）`M_` `MI_` `NS_` `EUW_`。生成内容放 `/Game/ArtFlow/Generated/<日期>/<job_id>/`，并用 metadata tag 记录 prompt、seed、工作流名、job_id。
- 端口：Unreal MCP 默认占用 `127.0.0.1:8000`，其他服务一律避开 8000。

### 2.3 工程习惯

- 一次只做一个阶段：先给计划（改哪些文件、加哪些服务、怎么验收），等作者确认后再动手。
- 每个阶段结束必须有：能跑的冒烟测试、`docs/<模块>.md`（原理、用法、已知限制）、`docs/demo/<模块>.md`（录 1 分钟演示的操作脚本）、一次 git commit。作者没要求就不 push。
- 需要作者手动做的事（在编辑器里点菜单、在 Launcher 安装、填 API Key）列成清单交给作者，不要假设已经做了。
- 跑不通的（显存不够、模型下载失败、API 不存在）直接说明原因并给替代方案。不伪造结果，不用空实现冒充完成。
- 代码注释和文档用中文，标识符用英文。

## 3. 架构

```
Windows 宿主机
 ├─ UE 5.8 编辑器（ArtFlowDemo）
 │   ├─ ArtFlow 插件：Python 工具库 + EUW 面板 + Toolset（注册到 Toolset Registry）
 │   └─ Unreal MCP   http://127.0.0.1:8000/mcp   ← Claude Code 等 MCP 客户端
 └─ Docker Desktop（WSL2 后端，GPU 直通）  services/compose.yaml
     ├─ comfyui        :8188  原画 / 贴图 / 序列帧
     ├─ meshgen        :8190  图生 3D（Hunyuan3D，按显存选版本；可切云 API）
     ├─ blender        无头处理：减面 / UV / 碰撞 / LOD / 导出 FBX
     ├─ orchestrator   :8765  FastAPI：任务编排、产物管理、审核页、耗时记录（SQLite）
     └─ dify           :8090  需求单工作流（官方 docker compose，独立目录）

交换目录：Windows  E:\ArtFlow\exchange  ↔  容器 /exchange（只放成品小文件）
```

- UE → 服务：UE Python 只调 orchestrator 的 HTTP 接口，由 orchestrator 再去调 ComfyUI / meshgen / blender。UE 不直接调 ComfyUI。
- 服务 → UE：orchestrator 不主动连 UE。UE 侧定时拉取 `/imports/pending`，导入后调用回报接口。
- 所有任务都有 `job_id`，每一步写一条耗时记录：`job_id, asset, step, started_at, ended_at, duration_s, ok, retries, manual_fix_s, note`。

## 4. 目录结构

```
ArtFlow/
├─ CLAUDE.md
├─ README.md                  总览、演示 GIF、快速开始
├─ .env.example  .gitignore  .gitattributes（Git LFS）
├─ scripts/  Run-ArtFlow.ps1  run.sh
├─ services/
│  ├─ compose.yaml
│  ├─ comfyui/       Dockerfile  workflows/*.json（API 格式）  custom_nodes/
│  ├─ meshgen/       Dockerfile  server.py
│  ├─ blender/       Dockerfile  scripts/process_mesh.py
│  ├─ orchestrator/  Dockerfile  app/  tests/
│  └─ dify/          README.md   artflow_workflow.yml（导出的 DSL）
├─ ue/ArtFlowDemo/   ArtFlowDemo.uproject
│  └─ Plugins/ArtFlow/Content/Python/artflow/
│        validation/ importers/ materials/ capture/ vfx/ toolsets/ client.py ui.py
├─ benchmarks/  props_20.yaml  results/  report.py
└─ docs/  environment.md  architecture.md  <模块>.md  demo/  metrics.md
```

- `.gitignore`：UE 的 `Binaries/ Intermediate/ Saved/ DerivedDataCache/`、模型、交换目录、`.env`、基准结果里的大文件。
- `.uasset .umap .fbx .glb .png .exr` 走 Git LFS。

## 5. 阶段与验收

| 阶段 | 内容 | 验收 |
|---|---|---|
| P0 环境与骨架 | 检测环境并给出模型选型建议；仓库骨架、compose（先只有 comfyui 和 orchestrator 健康检查）、Run 脚本；UE 5.8 空工程 + ArtFlow 插件骨架；启用 Python 脚本插件、Unreal MCP、All Toolsets，生成 `.mcp.json`。 | 容器里能看到 GPU；ComfyUI 出一张图；UE 里 `import artflow` 成功；Claude Code 能通过 Unreal MCP 查到当前选中的 Actor。 |
| P1 资产规范检查 | 规则引擎（每条规则：id、类别、严重度、check、可选 fix），40+ 条，覆盖命名、贴图（2 的幂、尺寸上限、sRGB 与压缩设置、法线贴图格式）、网格（三角面预算、UV 通道、光照贴图 UV、LOD、碰撞、Nanite、Pivot、尺度）、材质（是否用母版实例、参数范围）、目录。规则阈值可配置。扫描选中资产或目录 → HTML + CSV 报告 → 一键修复（可撤销）。尽量接入 Data Validation。附一个生成「故意不合规」测试资产的脚本。 | 测试资产里预置的问题全部检出；修复后复检 0 错误；Ctrl+Z 能撤销修复。 |
| P2 概念图 / 贴图 | ComfyUI 工作流：① 深度 + 线稿 ControlNet + IPAdapter 风格参考出概念图；② 无缝贴图并推导法线 / 粗糙度。按显存选 Flux（fp8）或 SDXL。UE：对选中模型用 SceneCapture 截深度 / 法线 / 线稿 → orchestrator → ComfyUI → 结果导入 Content Browser 并写 metadata。 | 面板上点一次按钮，几分钟内在 Content Browser 看到结果，耗时有记录。 |
| P3 图生 3D → UE | meshgen 封装 Hunyuan3D（按显存选版本，另做云 API 后端兜底）；Blender 无头脚本：清理、减面到目标面数、展 UV、按目标尺寸缩放、Pivot 到底部中心、UCX_ 凸包碰撞、LOD0–2、导出 FBX 和贴图；Pillow 打包 ORM；UE 自动导入、按 `M_ArtFlow_Prop` 母版建 MI，导入后自动跑 P1 检查。 | 一张概念图 → 引擎里可直接摆放、带碰撞和 LOD、通过规范检查的道具；全链路耗时有记录。 |
| P4 特效 Flipbook | ComfyUI 出序列帧；抠图或亮度转 Alpha；Pillow 拼 N×M 图集（含 padding 和元数据）；UE 导入贴图、按 `M_ArtFlow_SubUV` 建 MI；Niagara 统一走「复制模板 `NS_ArtFlow_SubUV_Template` + 改 User 参数」，并摆一个预览 Actor。 | 一句描述 → 场景里播放的序列帧粒子。 |
| P5 Agent | 用 Toolset Registry 注册 30+ 个 ArtFlow 工具（查询、资产处理、场景操作、生成请求、任务与报告），每个工具写清楚描述和参数 schema；写操作带事务；多步或大批量任务先 `plan_*` 返回计划，再 `execute_plan(plan_id, confirm=True)` 执行。附 `docs/agent_prompts.md`：10 条可现场演示的指令。 | 在 Claude Code 里用自然语言完成批量改 MI 参数、检查并修复目录、按网格摆放资产，并且都能撤销。 |
| P6 Dify 工作流 | 官方 compose 自托管（端口 8090）；需求单 → LLM 拆成结构化提示词（固定 JSON schema）→ orchestrator 批量出图 → 审核页勾选 → 进入待导入队列 → UE 自动入库。接口幂等，按 job_id 去重，失败节点可单独重跑。导出 DSL 到仓库；LLM Key 由作者在 Dify 里填。 | 一段需求文字 → 审核页 → 勾选后几分钟内出现在 UE 里。 |
| P7 度量与文档 | 20 个道具的基准集；批量跑完整管线，记录每步耗时、重试次数和人工修整时间；人工基线由作者亲手做 2–3 个道具计时（没做就在指标页明确标注「基线为估计值」）；`report.py` 生成 `docs/metrics.md`；README 补架构图、GIF 位置、快速开始。最后对照第 1 节逐条核对，列出实测结果和与目标值不符的地方。 | 一份可复现、能直接对外讲解的指标页。 |

## 6. 文档的讲解视角

每个模块文档都按这个顺序写，便于对外讲解：

1. 解决美术的什么问题（哪个工种、原来怎么做、痛在哪）。
2. 为什么这样设计（考虑过哪些备选方案，取舍是什么）。
3. 已知限制和失败案例。
4. 如果在团队里推广，下一步怎么产品化。
