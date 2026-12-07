# 环境检测报告与选型

> 本页是人工分析和模型选型；每台机器的自动体检结果在 `docs/environment/<机器标签>.md`，由 `scripts/Run-ArtFlow.ps1 -Mode Doctor` 生成。
>
> 作者有两台机器，管线按显存自动选档位（`config/profiles/*.env`）：
>
> | 机器标签 | 显卡 | 显存 | 档位 | 状态 |
> |---|---|---|---|---|
> | office（公司） | RTX 2080 SUPER（Turing, sm_75） | 8 GB | low | 已检测，见 [environment/office.md](environment/office.md) |
> | home（家里） | RTX 5070 Ti（Blackwell, sm_120） | 16 GB | mid | 待在该机器上跑 Doctor |
>
> 镜像统一用 PyTorch 2.9.1 + CUDA 12.8：cu128 轮子同时包含 sm_75 和 sm_120 的内核，一份镜像两台机器通用（Blackwell 要求 CUDA 12.8 起）。
>
> 以下第 1 节是 office 机器的首次详细检测（2026-12-07）。

## 1. 检测结果

| 项目 | 结果 | 检测命令（执行环境） |
|---|---|---|
| 操作系统 | Windows 11 Pro 10.0.26100 | — |
| CPU / 内存 | i9-9900KF（8 核 16 线程）/ 47.9 GB | `Get-CimInstance`（PowerShell（Windows）） |
| 显卡 | **NVIDIA GeForce RTX 2080 SUPER，8 GB 显存**（Turing 架构，sm_75） | `nvidia-smi`（PowerShell（Windows）） |
| 显卡驱动 | 621.47，CUDA UMD 13.5 | 同上 |
| 检测时已占用显存 | **约 5.5 GB / 8 GB**（UE 5.1 编辑器、Chrome、VS、微信、壁纸引擎等桌面程序） | 同上 |
| WSL | WSL 2.7.14.0，内核 6.18.33.2，默认版本 2 | `wsl --status` / `wsl --version`（PowerShell（Windows）） |
| WSL 发行版 | `Video2Mimic`（默认，Running）、`docker-desktop`（Running）；**没有通用的 Ubuntu 发行版** | `wsl -l -v` |
| Docker | Docker Desktop 4.101.0，Engine 29.10.1，WSL2 后端，context `desktop-linux` | `docker version` |
| Docker 资源 | 16 CPU / 约 23.4 GB 内存（WSL2 默认上限，未配置 `.wslconfig`） | `docker info` |
| Docker 运行时 | 已有 `nvidia` 运行时 | `docker info` |
| Docker 数据目录 | `C:\ProgramData\DockerDesktop\vm-data`（在 C 盘） | Docker Desktop `settings-store.json` |
| Docker 网络 | 走系统代理 `http.docker.internal:3128`；未配置镜像加速源；从 Docker Hub 拉镜像正常 | `docker info` |
| **容器内 GPU 直通** | ✅ 通过：容器内看到 `RTX 2080 SUPER, 8192 MiB`，容器内驱动显示 620.85.01 / CUDA 13.5 | `docker run --rm --gpus all nvidia/cuda:12.4.1-base-ubuntu22.04 nvidia-smi`（PowerShell（Windows）→ 容器内） |
| UE 版本 | Launcher 安装：5.1.1、5.5.4、5.7.4、**5.8.3**（`G:\EPIC\UE_5.8`）；注册表中另有 4.26 / 5.2 / 5.4 / 5.6 | `LauncherInstalled.dat`、注册表 |
| UE 5.8 Agent 相关插件 | ✅ `ModelContextProtocol`（Unreal MCP，Experimental，有预编译 DLL）、`ToolsetRegistry`、`Toolsets/AllToolsets`、`PythonScriptPlugin` 都在 | 扫描 `Engine/Plugins/**/*.uplugin` |
| 磁盘剩余 | C: 431 GB · D: 1158 GB · E: 324 GB · G: 258 GB | `Win32_LogicalDisk` |
| 端口 | 8000 / 8090 / 8188 / 8190 / 8765 当前均未被占用 | `Get-NetTCPConnection` |
| 宿主机工具 | git、git-lfs 3.5.1 已装；Windows 全局有 Python 3.10（项目不使用） | `Get-Command` |
| 仓库状态 | `E:\UEProject\ArtFlow` 还不是 git 仓库 | — |

## 2. 结论与影响

1. **显存是整个项目最紧的约束。** 8 GB 本来就不大，平时桌面程序还常驻约 5.5 GB。UE 5.8 编辑器和 ComfyUI 同时跑时一定会抢显存。对策：
   - 演示前关掉不用的 GPU 程序（另开的 UE 5.1 编辑器、壁纸引擎、多余的浏览器窗口）；
   - ComfyUI 用 `--normalvram` 起步，不够再改 `--lowvram`；orchestrator 每个任务结束后调用 ComfyUI 的 `/free` 释放模型；
   - 生成类任务串行执行，同一时刻只让一个 GPU 服务占用显存（comfyui 和 meshgen 不同时加载模型）。
2. **Turing 架构没有 bf16 / fp8 的硬件支持**：fp8 权重只能省下存储和加载空间，计算时还是会转成 fp16，速度没有优势；FlashAttention 2 也用不了（改用 PyTorch SDPA / xformers）。
3. GPU 直通、`nvidia` 运行时都正常，**走 Docker 方案没有障碍**，不需要在 WSL 里另装 Ubuntu。
4. Docker 数据在 C 盘，剩余 431 GB；模型放 named volume，预计总共 40–60 GB，空间够用。
5. UE 5.8.3 已安装且自带 Unreal MCP，**Agent 部分可以按计划在 5.8 上做**。

## 3. 后续阶段模型选型建议

| 环节 | 建议 | 理由 / 备选 |
|---|---|---|
| ComfyUI 主模型（P2 / P4） | **SDXL（fp16）为主**：SDXL base 或一个风格化 SDXL 微调模型 | 8 GB 能跑 1024² + ControlNet；在 2080S 上一张图约 20–40 s（待 P2 实测） |
| ControlNet | SDXL ControlNet Union（一个模型同时覆盖深度 / 线稿 / 法线） | 只加载一个模型，省显存；不用再分别下载 depth / lineart 两个 |
| 风格参考 | IPAdapter Plus（SDXL 版本）+ ComfyUI_IPAdapter_plus 节点 | 成熟、显存开销约 1 GB |
| 无缝贴图 | SDXL + 平铺（circular padding）节点；法线 / 粗糙度从高度图推导 | 不依赖专门的材质模型 |
| Flux | **不作为主力**；只在 P2 文档里作为「质量对比实验」：Flux.1-dev GGUF Q4 + T5 放 CPU | 8 GB 加上 Turing 没有 fp8 / bf16，单张预计 2–4 分钟，现场演示太慢；CLAUDE.md 里写的 Flux（fp8）在这台机器上不现实，简历措辞需要相应调整（见第 4 节） |
| 图生 3D（P3）本地 | **Hunyuan3D-2mini（仅生成形体）**，开启低显存 / CPU offload 模式 | 官方标注形体生成约 5–6 GB，8 GB 卡勉强能跑；Hunyuan3D-2.1 和 Paint（贴图）都要 16–24 GB 以上，这台机器跑不了 |
| 图生 3D 贴图 | 本地不做 Paint；用「概念图投影 + ComfyUI 补全」或直接走云 API 出带贴图的模型 | 本机显存不够 |
| **云 API 兜底** | **需要，而且建议作为 P3 的主路径之一**：腾讯混元 3D 云 API（国内可直连），备选 fal.ai / Replicate 上的 Hunyuan3D | meshgen 服务做成 `backend=local|cloud` 两种后端，统一接口；演示时用云端出带贴图的成品，本地 2mini 用来证明「可离线」 |
| LLM（P5 / P6） | Claude Code 通过 MCP 调用（P5）；Dify 里由作者自己配置 LLM Key（P6） | 本地显存放不下可用的 LLM |

所有显存和速度数字都是根据官方说明的估算，**以各阶段的实测为准**，实测后回来更新本表。

### 3.1 按档位的选型（对应 `config/profiles/*.env`）

| | low（<12 GB，office 2080S） | mid（12–20 GB，home 5070 Ti） | high（≥20 GB） |
|---|---|---|---|
| ComfyUI 显存模式 | `--lowvram` | `--normalvram` | `--highvram` |
| 概念图 / 贴图 | SDXL | Flux.1-dev fp8（Blackwell 有 fp8 硬件），SDXL 保留做快速方案 | Flux fp8 |
| 图生 3D | 云 API 主路径；本地 2mini 只出白模 | 本地 2mini 形体 + 贴图（P3 实测确认 16 GB 是否够），云 API 兜底 | 本地 Hunyuan3D-2.1 + Paint |

这样的好处是面试时能讲「同一条管线、按硬件自动降级」，并且 P7 的耗时记录带 `machine / gpu / profile` 字段，可以直接对比两台机器。

## 4. 需要作者留意的事

- CLAUDE.md 第 1 节写的「Flux + ControlNet」：公司机上主力是 SDXL，家里 5070 Ti 可以跑 Flux fp8。简历建议写「SDXL / Flux 按显存自动切换」，Flux 的数字以家里机器的实测为准。
- 「Hunyuan3D 出模」：公司机本地只能做 2mini 白模，带贴图依赖云 API；家里机器待 P3 实测。简历措辞建议写成「本地 / 云端双后端」。
- 默认 WSL 发行版是 `Video2Mimic`（别的项目在用）。本项目的 `run.sh` 只依赖 Docker CLI，不依赖某个具体发行版；不需要切换默认发行版。
