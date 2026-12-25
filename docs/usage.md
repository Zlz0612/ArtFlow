# ArtFlow 使用说明

> 面向第一次上手的人：装好环境后，按「全流程」从一句描述走到引擎里能直接摆放的道具。每个模块的原理和取舍见各自文档，录屏脚本见 `docs/demo/`。只想出图或录像，直接看 [operation_manual.md](operation_manual.md)。

## 0. 全流程一览

```
需求单 / 一句描述
   │  P6 Dify：LLM 拆成固定 JSON 提示词 → 批量出图 → 审核页勾选
   ▼
概念图 / 无缝贴图（P2，ComfyUI：SDXL + ControlNet 深度/线稿 + IPAdapter 风格参考）
   │  UE 面板也可直接发起：选中白模 → SceneCapture 截深度 / 法线 / 线稿 → 概念图
   ▼
图生 3D（P3，meshgen：Hunyuan3D-2mini）
   ▼
Blender 无头处理：清理 → 缩放到目标尺寸 → Pivot 底部中心 → 减面 → 展 UV
   → 概念图投影烘焙底色 + 高模烘法线 / AO → ORM 打包 → UCX 凸包碰撞 → LOD0–2 → FBX
   ▼
UE 自动导入（后台拉取 /imports/pending）→ 按 M_ArtFlow_Prop 建 MI → 写 metadata
   ▼
P1 规范检查（51 条规则，24 条一键修复）→ 进库即合规
   ▼
场景使用：P5 Agent 用自然语言批量改参数 / 摆放 / 修复，全部可撤销

特效支线（P4）：一句描述 → 程序驱动帧 + SDXL 逐帧图生图 → 循环序列帧
   → Pillow 拼图集 → M_ArtFlow_SubUV 的 MI → 复制 NS 模板改 User 参数 → 场景预览 Actor

度量（P7）：每一步写耗时记录（job_id / step / duration_s / retries / manual_fix_s），
   20 个道具基准 → benchmarks/report.py → docs/metrics.md
```

所有生成服务跑在 Docker 里（GPU 直通），UE 只和 orchestrator（`:8765`）通信；Claude Code 通过 Unreal MCP（`127.0.0.1:8000/mcp`）操作编辑器。

| 环节 | 入口 | 实测耗时（office，2080S 8 GB，热启动） |
|---|---|---|
| 概念图 | UE 面板 / Dify / 基准脚本 | 30–70 s |
| 出模（含模型加载） | UE 面板 / 基准脚本 | 30–65 s |
| Blender 处理 | 自动 | 12–37 s |
| UE 导入 + 建 MI + 规范检查 | 自动 | 约 2 s |
| 单个道具机器时间 | — | 中位数 1.7 分钟（20/20 跑通，见 [metrics.md](metrics.md)） |
| 特效 16 帧 | UE 面板 | 88–131 s |

> 人工基线目前是估计值，人工修整时间未填，所以「节省比例」还不能当实测结论，见 [metrics.md](metrics.md) 顶部的说明。

## 1. 第一次安装

前提：Windows 11、Docker Desktop（WSL2 后端）、NVIDIA 驱动、Git + Git LFS、UE 5.8（`ue5.8` 分支）或 5.9（`ue5.9` 分支），见 [engine_versions.md](engine_versions.md)。8 GB 显存可以跑（自动选 low 档）。

1. 克隆仓库（PowerShell（Windows））：

   ```powershell
   git clone https://github.com/Zlz0612/ArtFlow.git
   ```

2. 第一次运行任一模式会从 `.env.example` 生成 `.env`。至少改 `ARTFLOW_MACHINE`、`EXCHANGE_DIR`；国内网络配 `HF_ENDPOINT`（如 hf-mirror）、pip 源和 Docker 镜像前缀。
3. 依次执行（仓库根目录，PowerShell（Windows））：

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
   .\scripts\Run-ArtFlow.ps1 -Mode Smoke -WithUE
   ```

   Doctor 只读体检并写 `docs/environment/<机器>.md`；Build 构建镜像；Models 按档位下载模型到 Docker 卷；Smoke 跑单元测试和真实出图 / 出模任务。
4. 风格参考图放到 `REFS_DIR`（默认 `E:\ArtFlow\refs`），没有时用占位图。
5. 用当前分支对应的 UE 版本打开 `ue/ArtFlowDemo/ArtFlowDemo.uproject`。Output Log 里出现 `[ArtFlow] ... loaded` 和「orchestrator 在线」即正常；Unreal MCP 随工程自动启动。
6. （可选，P6）`-Mode DifyUp` 启动 Dify，按 [services/dify/README.md](../services/dify/README.md) 建管理员、填 LLM Key、导入并发布 `artflow_workflow.yml`。

## 2. 日常启动与停止

| 操作 | 命令（PowerShell（Windows）） |
|---|---|
| 启动服务 | `.\scripts\Run-ArtFlow.ps1 -Mode Run` |
| 停止服务 | `.\scripts\Run-ArtFlow.ps1 -Mode Stop` |
| 看日志 | `.\scripts\Run-ArtFlow.ps1 -Mode Logs` |
| 冒烟（跳过真实出模） | `.\scripts\Run-ArtFlow.ps1 -Mode Smoke -Quick` |
| 启停 Dify | `-Mode DifyUp` / `-Mode DifyDown` |
| 编辑器内端到端回归 | `-Mode UETest -Phase P1`…`P6`（编辑器需开着） |

WSL bash 下用 `scripts/run.sh doctor|build|models|run|smoke|stop|logs`（不含 UE 步骤）。

演示前建议先跑一张图 / 一个模型，把权重加载进显存；服务闲置很久后第一次出模会多出约 3 分钟冷启动。

## 3. 编辑器里的面板（Tools → ArtFlow）

| 菜单项 | 做什么 | 怎么用 |
|---|---|---|
| 规范检查面板 | P1：扫描目录，列出 Error / Warning，一键修复 | 填路径 → 扫描 → 打开报告（HTML / CSV）→ 全选可修复 → 修复勾选；Ctrl+Z 一次撤回全部可撤销修复。改名 / 删目录这类不可撤销修复需单独勾选 |
| 规则设置（个人） | 改阈值、关掉个别规则，只存本机 `Saved/` | 搜规则 → 改值 → 保存；带「已锁定」的规则不能关 |
| 扫描 /Game/ArtFlow 并打开报告 | 一键全量检查 | 直接点 |
| 概念图 / 贴图生成 | P2 | **概念图**：在视口选中白模、调好角度，在 ① 填物体描述、选风格图，点「截图并生成概念图」。**给白模画贴图**：保持选中，点「给选中模型画贴图」，白模原地换上合身的材质，Ctrl+Z 换回（见 [retexture.md](retexture.md)）。**无缝贴图**：在 ② 填表面材质描述（写材质，不写物体），点「生成无缝贴图」，得到 `T_<名>_D/_N/_ORM` 和 `MI_<名>`；「贴图底模」可选写实 / 手绘等模型。**多模型对比**：② 的同一描述每个底模各出一套，「打开对比页」并排看，「场景对比 / 切换材质」在视口里固定机位换材质 |
| 图生 3D → 入库 | P3 | Content Browser 选中概念图 → 「用选中贴图」（或指定 PNG）→ 填高度（米）、三角面预算、碰撞类型、LOD 比例，贴图方式默认「多角度」（四面都有细节，风格来源可选，见 [multiview_texture.md](multiview_texture.md)）→ 「生成并导入」。完成后面板显示 LOD 面数、碰撞和规范检查结果 |
| 特效 Flipbook → Niagara | P4 | 选预设（fire / smoke / magic_ring）、写一句描述、选帧数 → 「生成特效」。自动生成 `T_` 图集、`MI_`、`NS_` 并在视口摆预览 Actor（Ctrl+Z 可撤） |
| 需求单入库 | P6：后台自动导入审核通过的图 | 勾「自动入库」、设间隔（如 5 秒）；列表显示每条入库记录 |
| 开 / 关自动入库 | 快捷开关 | 直接点 |
| 规范检查回归测试 | 重建「故意不合规」测试资产并跑一遍 | 会覆盖 `/Game/ArtFlow/Tests`，只在验证时用 |

面板统一布局：标题栏 → 参数卡片 → 蓝色主按钮 → 状态条（左侧色块：蓝 = 进行中，绿 = 完成，红 = 失败）→ 结果预览 → 任务记录。面板布局由脚本生成，改法见 [ui_panels.md](ui_panels.md)。

生成结果统一放在 `/Game/ArtFlow/Generated/<日期>/<job_id>/`，每个资产的 Asset Metadata 里有 Prompt、Seed、Workflow、JobId，可追溯、可复现。

> 运行粒子预览时，建议在编辑器偏好设置里关掉「Use Less CPU when in Background」，否则切到别的窗口粒子会停。

## 4. 用 Dify 从需求单批量出图（P6）

1. `-Mode Run` 和 `-Mode DifyUp` 都已启动，UE 里「需求单入库」面板已勾选自动入库。
2. 打开 Dify（`http://127.0.0.1:8090`）的 ArtFlow 应用，粘贴一段中文需求（如「需要 6 个中世纪酒馆道具：…」），可选风格和变体数，运行。
3. LLM 输出固定 JSON → 校验节点（不合格带错误清单重写，最多 3 轮）→ 提交批量出图，返回审核页链接。
4. 在审核页勾选满意的图点「通过」；不满意的「打回并重画」（同 job 换 seed，可写备注）；失败的单张「重跑这张」。
5. 通过的图几秒内出现在 UE 的 Content Browser。提交接口按 `job_id` 去重，重复运行不会重复出图。

没配 LLM Key 时可以绕过 Dify 直接提交内置示例（PowerShell（Windows））：

```powershell
docker exec artflow-orchestrator-1 python -m app.p6_smoke --demo
```

## 5. 用 Claude Code 操作编辑器（P5 Agent）

1. 编辑器打开 ArtFlowDemo，Output Log 里应有「Agent 工具已注册：48 个（5 个 Toolset）」。
2. 在仓库根目录启动 Claude Code，`.mcp.json` 已指向 `127.0.0.1:8000/mcp`。
3. 直接用中文下指令，例如：
   - 「检查 MessyProps 目录有哪些不合规的，能自动修的都修掉，改名也一起做」
   - 「把 Generated 下所有材质实例的 Roughness 改成 0.6」
   - 「把 Generated 里的网格按 5 列、间距 3 米摆到场景里，随机朝向，然后贴地」
   - 「全部撤销」
4. 批量或多步操作会先返回计划（`plan_*`），确认后才执行（`execute_plan(plan_id, confirm=True)`）；每次写操作是一个撤销事务，改名这类 UE 无法 Ctrl+Z 的操作由 `revert_plan` 按记录回滚。

练习用的脏数据：编辑器 Python 控制台执行 `from artflow.toolsets import demo_data; demo_data.build()`，生成 `/Game/ArtFlow/Demo/MessyProps`（目录已有内容时建成 `MessyProps_<时分秒>`）。10 条实测过的指令见 [agent_prompts.md](agent_prompts.md)。

## 6. 演示地图

编辑器 Python 控制台：

```python
from artflow import showcase; showcase.build()
```

把 `/Game/ArtFlow/Generated` 下的网格、特效、无缝贴图、概念图按分区摆进 `/Game/Map/MainMap`，每格标注资产名和 job_id；同名资产只摆最新一版（`showcase.build(latest_only=False)` 连旧版一起摆）。可重跑，Ctrl+Z 一次还原。

## 7. 跑基准、出指标页（P7）

| 操作 | 命令（PowerShell（Windows）） |
|---|---|
| 跑 20 个道具 | `.\scripts\Run-ArtFlow.ps1 -Mode Bench -WithUE` |
| 只跑一个（演示用，RunId 带 demo 不会混入正式结果） | `.\scripts\Run-ArtFlow.ps1 -Mode Bench -Only c02 -RunId demo_c02 -WithUE` |
| 中断后续跑 | 加 `-Resume -RunId <同一个 ID>` |
| 生成指标页 | `.\scripts\Run-ArtFlow.ps1 -Mode Report` |

跑完后在 `benchmarks/results/p7/<run_id>/manual_fix.csv` 填每个道具的人工修整分钟数；人工基线按 [baseline_howto.md](baseline_howto.md) 亲手做 2–3 个道具计时后填入，再 `-Mode Report`。不填的话指标页会明确标注「基线为估计值」。

## 8. 常见问题

| 现象 | 处理 |
|---|---|
| 显存不足 / OOM | 关掉其他占显存的程序；8 GB 卡上 UE 和 ComfyUI 同时满载可能 OOM，确认 `.env` 档位为 low |
| 第一次出模特别慢 | 冷启动加载权重（实测约 209 s），之后 20–30 s |
| Claude Code 连不上 MCP | 编辑器必须开着（无头模式下 MCP 不启动）；Output Log 搜 `LogModelContextProtocol` 确认 8000 端口 |
| 带开孔的物体（椅子、栅栏）贴图错位 | 已知限制，见 [mesh_pipeline.md](mesh_pipeline.md) 第 5 节；演示用简单形体 |
| Dify 报找不到模型 | 在 LLM 节点重新选一次模型并发布 |
| 改名后 Ctrl+Z 撤不回修复 | UE 的改名会清空撤销历史；通过 Agent 的 `revert_plan` 回滚，见 [agent.md](agent.md) 2.5 |

## 9. 文档索引

- 环境：[setup.md](setup.md) · [environment.md](environment.md) · [comfyui.md](comfyui.md) · [meshgen.md](meshgen.md)
- 模块：[validation.md](validation.md) · [concept_texture.md](concept_texture.md) · [mesh_pipeline.md](mesh_pipeline.md) · [vfx_flipbook.md](vfx_flipbook.md) · [agent.md](agent.md) · [dify_workflow.md](dify_workflow.md)
- 度量：[metrics.md](metrics.md) · [benchmark.md](benchmark.md) · [resume_check.md](resume_check.md)
- 录屏脚本：[demo/](demo/)
