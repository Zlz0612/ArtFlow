# 演示脚本：P0 环境与骨架（约 1 分钟）

**要讲清楚的一句话**：同一个仓库，在 8 GB 和 16 GB 显卡上一条命令拉起，自动选模型档位；UE 编辑器通过 MCP 对 AI 开放。

## 准备

- 服务已经 Build 并下载好模型；先 `-Mode Stop`，让演示从冷启动开始。
- 关掉多余的 GPU 程序；打开一个 PowerShell 窗口，字号调大。
- UE 5.8 打开 `ue/ArtFlowDemo/ArtFlowDemo.uproject`，Output Log 停靠在下方，场景里放一个 Cube。

## 分镜

| 时间 | 画面 | 操作 / 台词 |
|---|---|---|
| 0:00–0:10 | PowerShell | 运行 `.\scripts\Run-ArtFlow.ps1 -Mode Doctor`。「先体检：识别到 2080 SUPER 8 GB，自动选 low 档位；容器里能看到显卡，UE 5.8 和 MCP 插件都在。」 |
| 0:10–0:35 | PowerShell | 运行 `-Mode Smoke`。「冒烟测试会起服务、跑单元测试、真的出一张图。」等出图时切到 `config/profiles/low.env`，「低档位用 SDXL + lowvram，家里 16 GB 的机器会自动切到 mid 档位。」 |
| 0:35–0:45 | 资源管理器 | 打开交换目录 `smoke/`，展示生成的图和同名 json（prompt、seed、耗时、机器信息）。 |
| 0:45–1:00 | UE 编辑器 + Claude Code | Output Log 里有 `[ArtFlow] v0.1.0 loaded` 和 `orchestrator 在线`。选中 Cube，在 Claude Code 里问「我在 UE 里选中了什么？」，回答出 Actor 名。「编辑器通过 Unreal MCP 开放给 AI，后面 P5 的 30 多个工具都挂在这上面。」 |

## 备用方案

- 出图太慢（首张图包含模型加载）：提前跑一次让模型进系统缓存，或者在演示时直接展示上一次 `.artflow/smoke-last.json` 的结果。
- MCP 连不上：在 Output Log 搜 `LogModelContextProtocol`，确认看到服务器启动在 8000 端口。
