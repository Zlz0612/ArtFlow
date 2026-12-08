# ArtFlow：AI 美术资产管线

把 ComfyUI、图生 3D、Blender 无头处理和 UE 5.8 编辑器串成一条可演示、可度量的美术资产管线；
编辑器工具通过 Unreal MCP 开放给 LLM Agent。

> 当前进度：**P6 Dify 工作流** 已完成（P0 环境、P1 规范检查、P2 ComfyUI + UE 面板、P3 Hunyuan3D + Blender 无头处理 + 自动导入、P4 序列帧 → 图集 → SubUV 材质 → Niagara、P5 47 个编辑器工具经 Unreal MCP 开放给 LLM，plan → confirm、可撤销；P6 Dify 需求单 → LLM 拆解 → 批量出图 → 审核页 → UE 后台自动入库）。各阶段计划见 [CLAUDE.md](CLAUDE.md) 第 5 节。

## 架构

```
Windows 宿主机
 ├─ UE 5.8 编辑器（ue/ArtFlowDemo）
 │   ├─ ArtFlow 插件：Python 工具库（Plugins/ArtFlow/Content/Python/artflow）
 │   └─ Unreal MCP   http://127.0.0.1:8000/mcp   ← Claude Code（.mcp.json）
 └─ Docker Desktop（WSL2 后端，GPU 直通）  services/compose.yaml
     ├─ comfyui        :8188  原画 / 贴图 / 序列帧
     ├─ meshgen        :8190  图生 3D（Hunyuan3D-2mini-turbo；可指向远程 GPU 服务器）
     ├─ blender        :8191  无头处理：清理 / 减面 / UV / 烘焙 / UCX 碰撞 / LOD / FBX（仅内部网络）
     └─ orchestrator   :8765  FastAPI：任务编排、耗时记录（SQLite）
```

演示 GIF：待 P2 起补充（放在 `docs/demo/`）。

## 快速开始

前提：Windows + Docker Desktop（WSL2）+ NVIDIA 驱动 + Git LFS + UE 5.8。
在仓库根目录执行（PowerShell）：

```powershell
.\scripts\Run-ArtFlow.ps1 -Mode Doctor
.\scripts\Run-ArtFlow.ps1 -Mode Build
.\scripts\Run-ArtFlow.ps1 -Mode Models
.\scripts\Run-ArtFlow.ps1 -Mode Smoke -WithUE
```

脚本会按显存自动选择档位（`config/profiles/`）：8 GB 显卡用 SDXL + 低显存模式、Hunyuan3D-2mini 子模型轮流进显存；16 GB 显卡计划用 Flux（P2 暂未实现，自动回退 SDXL）。
生成服务都可以改用别人的高配服务器：`.env` 里填 `COMFYUI_URL` / `MESHGEN_URL`（+ `MESHGEN_API_TOKEN`），详见 [docs/meshgen.md](docs/meshgen.md)。详见 [docs/setup.md](docs/setup.md)。

## 文档

- [docs/environment.md](docs/environment.md)：环境检测与模型选型
- [docs/setup.md](docs/setup.md)：P0 原理、用法、已知限制
- [docs/demo/setup.md](docs/demo/setup.md)：1 分钟演示脚本
- [docs/validation.md](docs/validation.md)：P1 资产规范检查（[演示](docs/demo/validation.md)）
- [docs/concept_texture.md](docs/concept_texture.md)：P2 概念图 / 无缝贴图（[演示](docs/demo/concept_texture.md)）
- [docs/comfyui.md](docs/comfyui.md)：ComfyUI 工作流、节点与模型版本
- [docs/mesh_pipeline.md](docs/mesh_pipeline.md)：P3 图生 3D → Blender → UE 入库（[演示](docs/demo/mesh_pipeline.md)）
- [docs/meshgen.md](docs/meshgen.md)：meshgen 服务：模型选型、显存实测、远程 GPU 服务器部署
- [docs/vfx_flipbook.md](docs/vfx_flipbook.md)：P4 特效 Flipbook：序列帧方案评估、拼图集、SubUV 材质、Niagara 模板（[演示](docs/demo/vfx_flipbook.md)，[模板契约 / 手动兜底](docs/vfx_niagara_template.md)）
- [docs/agent.md](docs/agent.md)：P5 Agent：Toolset 注册、事务 / dry_run / plan → confirm、改名与撤销栈的冲突（[演示](docs/demo/agent.md)，[10 条指令与实测](docs/agent_prompts.md)）
- [docs/dify_workflow.md](docs/dify_workflow.md)：P6 Dify 工作流：固定 schema + 带错误回填的重试、按 job_id 幂等、审核闸门、UE 拉取器与领取租约（[演示](docs/demo/dify_workflow.md)，[Dify 部署与首次配置](services/dify/README.md)）
