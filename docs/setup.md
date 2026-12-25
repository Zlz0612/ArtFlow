# P0 环境与骨架

## 1. 解决什么问题

AI 美术工具最常见的落地障碍不是模型本身，而是「在我电脑上能跑」：
CUDA / PyTorch / ComfyUI 插件版本互相打架，模型几十 GB 到处拷，美术同学的机器显存各不相同。
P0 要做到的是：**任何一台装了 Docker Desktop + NVIDIA 驱动 + UE 5.8 / 5.9 的 Windows 机器，五条命令就能把整条管线拉起来**，并且按显存自动选择合适的模型。

## 2. 为什么这样设计

| 决策 | 备选 | 取舍 |
|---|---|---|
| AI 服务全部进 Docker（WSL2 后端 + GPU 直通） | 在 Windows 上装 Python / ComfyUI 便携版 | 便携版上手快，但依赖混在宿主机，换机器、多人复制都容易出问题；Docker 镜像版本锁死，两台机器构建结果一致 |
| 一份镜像兼容两代显卡：PyTorch 2.9.1 + CUDA 12.8 | 每台机器各自一个镜像 | cu128 轮子同时带 sm_75（2080S）和 sm_120（5070 Ti）内核；Blackwell 至少要 CUDA 12.8 |
| 按显存自动选档位（`config/profiles/low|mid|high.env`） | 代码里写死模型 | 低配机器自动降级（SDXL + `--lowvram` + 3D 走云端），高配机器自动用 Flux / 本地 3D，代码不改 |
| 模型放 Docker named volume，按档位清单下载 | 放 Windows 盘再挂载进容器 | 通过 `/mnt/e` 读几 GB 的模型很慢；named volume 在 WSL2 的虚拟磁盘里，IO 快。代价是换机器要重新下载或用 `-Mode ExportModels` 拷过去 |
| UE 只和 orchestrator 通信 | UE 直接调 ComfyUI | 工作流细节、重试、耗时记录都集中在 orchestrator；UE 侧只用 `urllib`，不在引擎 Python 里装包 |
| 每条耗时记录带 `machine / gpu / profile` | 只记耗时 | P7 能直接对比「同一条管线在 8 GB 和 16 GB 机器上的差异」 |
| Unreal MCP 通过工程配置自动启动（`DefaultEditorPerProjectUserSettings.ini`） | 让作者每次手动点开 | 插件默认 `bAutoStartServer=False`；写进工程默认配置后，换机器打开工程就有 MCP |

## 3. 用法

所有命令在仓库根目录执行，执行环境：**PowerShell（Windows）**。

```powershell
.\scripts\Run-ArtFlow.ps1 -Mode Doctor      # 只读体检，写 docs/environment/<机器>.md
.\scripts\Run-ArtFlow.ps1 -Mode Build       # 构建镜像
.\scripts\Run-ArtFlow.ps1 -Mode Models      # 下载当前档位的模型（可重复执行）
.\scripts\Run-ArtFlow.ps1 -Mode Smoke -WithUE   # 冒烟测试（含 UE 无头 import artflow；P2 起含真实出图任务）
.\scripts\Run-ArtFlow.ps1 -Mode Smoke -Quick    # 跳过 P2 / P3 真实任务（约省 3–5 分钟）
.\scripts\Run-ArtFlow.ps1 -Mode UETest -Phase P2  # 编辑器开着时跑 P2 端到端自测（P1 为默认）
.\scripts\Run-ArtFlow.ps1 -Mode UETest -Phase P3  # 编辑器开着时跑 P3 图生 3D 端到端自测
.\scripts\Run-ArtFlow.ps1 -Mode Run / Stop / Logs
```

WSL bash 下对应：`scripts/run.sh doctor|build|models|run|smoke|stop|logs`（UE 检查只有 PowerShell 版）。

### 新机器上手

1. 安装 Docker Desktop（WSL2 后端）、NVIDIA 驱动、Git + Git LFS、UE 5.8（`ue5.8` 分支）或 5.9（`ue5.9` 分支），见 [engine_versions.md](engine_versions.md)。
2. `git clone` 仓库。
3. 第一次运行任一模式会从 `.env.example` 生成 `.env`：改 `ARTFLOW_MACHINE`（如 `home`）和 `EXCHANGE_DIR`。
4. 依次 Doctor → Build → Models → Smoke。
5. P2 风格参考图放 `REFS_DIR`（默认 `E:\ArtFlow
efs`），为空时用占位图。
5. 模型下载慢时，可以在已有机器上 `-Mode ExportModels`，用移动硬盘拷 tar 过去 `-Mode ImportModels -Archive <路径>`。

### 冒烟测试检查什么

| 步骤 | 内容 |
|---|---|
| 服务启动 | `docker compose up --wait`，两个服务的健康检查都通过 |
| 容器内 GPU | comfyui 容器里 `torch.cuda.is_available()` 为 True |
| 单元测试 | orchestrator 的 pytest（用假 ComfyUI，不占显卡） |
| 健康检查 | `GET /health` 里 ComfyUI 可达，返回显卡和空闲显存 |
| ComfyUI 出图 | `POST /smoke/comfyui`：真实跑一次 SDXL，图片和元数据写到交换目录 `smoke/<job_id>.png/json`，耗时写入 SQLite |
| UE（-WithUE） | `UnrealEditor-Cmd -run=pythonscript` 执行 `scripts/ue_smoke.py`，验证 `import artflow`、MCP / ToolsetRegistry 插件已启用 |

结果同时写到 `.artflow/smoke-last.json`。

### 实测记录（office：RTX 2080 SUPER 8 GB，档位 low，2026-12-07）

| 项目 | 实测 |
|---|---|
| 首次 Build（含拉基础镜像） | comfyui 镜像 9.29 GB，orchestrator 153 MB |
| 模型下载（SDXL base 6.94 GB，hf-mirror） | 611 s |
| SDXL 1024²、20 步、`--lowvram`，首张（含模型加载） | 53.6 s |
| 同上，第二次（模型已在系统内存缓存） | 25.2 s |
| UE 5.8 无头 `import artflow` | 首次约 57 s，之后约 30 s |
| 冒烟测试 6 项 | 全部通过 |
| Unreal MCP（编辑器打开 ArtFlowDemo，自动在 127.0.0.1:8000 启动） | Claude Code 调 `EditorAppToolset.GetSelectedActors` 查到选中的 `Cube_Test`（StaticMeshActor_2，位于 270, 310, 50） |

home（5070 Ti 16 GB，档位 mid）待在该机器上实测后补充。

### 接口（orchestrator :8765）

- `GET /health`
- `POST /smoke/comfyui`，body 可选 `{"prompt": "...", "seed": 123}`
- `GET /timings?job_id=...`

## 4. 已知限制

- **低显存机器**：office 机器 8 GB，且桌面程序常驻 5 GB 左右。演示前要关掉多余的 GPU 程序；ComfyUI 每个任务结束调用 `/free` 释放模型，但 UE 编辑器和 ComfyUI 同时满载时仍可能 OOM。
- Unreal MCP 在 commandlet（无头）模式下不会自动启动（日志：`Auto-start skipped when running as a commandlet`），所以 MCP 连通性只能在打开编辑器后验证，冒烟脚本不覆盖。
- UE 无头检查第一次运行约 1 分钟，之后约 30 秒。
- `run.sh` 依赖 WSL 发行版开启了 Docker Desktop 集成（Settings → Resources → WSL integration）。
- ComfyUI 锁定在 v0.9.2；升级时改 `.env` 的 `COMFYUI_REF` 后重新 Build，并跑 Smoke。

## 5. 推广到团队的下一步

- 把镜像推到团队私有镜像仓库，美术机器只 `pull` 不 `build`。
- 模型卷改成团队 NAS / 对象存储上的只读缓存，避免每台机器各下几十 GB。
- Doctor 的结果上报到一个汇总页，IT / TA 能看到全组机器的档位分布，决定哪些功能默认走云端。
