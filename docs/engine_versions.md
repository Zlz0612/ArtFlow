# 多引擎版本：分支与兼容层

## 1. 分支怎么分

| 分支 | 引擎 | 和另一个分支的差别 |
|---|---|---|
| `ue5.8` | UE 5.8 | 公共代码都先提交到这里 |
| `ue5.9` | UE 5.9 | `ue5.8` 的全部内容 + `ArtFlowDemo.uproject` 的 `EngineAssociation` 改为 5.9 |

**代码只有一套**，两版引擎的接口差异都收在 `artflow/compat.py`；`Run-ArtFlow.ps1` 按 `.uproject` 的 `EngineAssociation` 找引擎，脚本也不分版本。分支隔离的是二进制资产：`.uasset` 不向下兼容，在 5.9 里保存过的资产 5.8 打不开。

合并方向只有一个：

- 公共改动（Python、脚本、服务、5.8 里做的资产）提交到 `ue5.8`，再合到 `ue5.9`。
- `ue5.9` **不要**合回 `ue5.8`，否则会带回 5.8 打不开的资产。在 5.9 里写的代码要回到 5.8，用 `git cherry-pick`，且那次提交里不能有 `.uasset` / `.umap`。

PowerShell（Windows），在 `ue5.9` 的检出里同步公共改动：

```powershell
git merge ue5.8
```

## 2. 两个版本同时用

不要在同一个目录里来回切分支（引擎会改 `Saved/`、`Intermediate/`，还可能把资产存成新版本）。给 5.9 单独开一份检出，PowerShell（Windows），仓库根目录：

```powershell
git worktree add ..\ArtFlow-ue5.9 ue5.9
```

```powershell
Copy-Item .env ..\ArtFlow-ue5.9\.env
```

- `.env` 里的 `UE_ROOT` 版本对不上时，脚本会提示并改为自动查找，不会拿错引擎。
- 两份工程同名，`scripts/ue_exec.py` 会核对工程目录，只连自己这份检出的编辑器。
- 两个编辑器同时开时，Unreal MCP 都用 8000 端口，后开的那个起不来。要同时用，就在其中一个的 Project Settings → Plugins → Model Context Protocol 里改端口，并改对应的 `.mcp.json`。
- 后端服务（ComfyUI、orchestrator 等）只需要一套，两边共用。

## 3. 5.8 → 5.9 的差异和处理

| 5.9 的变化 | 影响 | 处理 |
|---|---|---|
| `UMGToolSet` 插件移除，函数并入 `WidgetBlueprintEditorSubsystem`，`AddWidget` 改名 `CreateAndAddWidget` | `ui_build` 不能重建面板 | `compat.umg()` |
| `NiagaraToolset_System.SetRendererData` 的参数 `renderer` 改名 `rendererRef` | 新工程里搭不出 Niagara 模板 | `compat.niagara_renderer_arg()` |
| `MaterialEditingLibrary.get_statistics` 遇到编译失败的材质改为抛异常 | MAT-006 / MAT-007 查不出采样器超限 | `compat.material_statistics()` |
| `PythonTestRunner` 要先登记桥接类 | `AI.ArtFlow.Toolsets` 不出现在 Automation 里 | `compat.ensure_python_test_bridge()` |
| 工具 schema 把 docstring 的 `Args` 拆到各参数的 `description` | 只影响 P5 自测的「描述长度」判断 | 自测改为按描述 + 参数说明合计 |
| 自带 Python 3.11 → 3.13，路径多一层版本目录 | `-Mode UETest` / `Bench -WithUE` 找不到 python.exe | `Get-UEPython` |
| MCP 设置类换了模块 | 无：引擎自带重定向，工程里的自动启动配置照常生效 | — |

**安全提示**：5.9 的 All Toolsets 默认包含 `ShellToolset`，连上 Unreal MCP 的客户端可以通过它执行本机程序和 PowerShell 命令。MCP 只监听本机，但在 Claude Code 里对它的调用不要设成一律放行。

## 4. 验证

2026-12-25，RTX 2080 SUPER 8 GB，UE 5.8.4 与 5.9.0。在工程副本里无头运行（`-RenderOffscreen`，面板和 Niagara 两项用 `-NullRHI`），两版跑同一套脚本：

| 项 | 5.8.4 | 5.9.0 |
|---|---|---|
| P1 规范检查全流程（检出 → 修复 → 撤销 → 不可撤销修复） | 通过，检出 30 / 22 / 23 | 通过，检出 30 / 22 / 23 |
| P1 可撤销修复 | 修复 23 项，撤销后 22 项问题全部还原 | 同左 |
| P5 Agent 自测（48 个工具，88 个用例，后端在线） | 88 个全部通过 | 同左 |
| `ui_build` 重建 6 个面板 | 控件树与仓库里的面板一致，都能打开 | 同左 |
| 从零搭 Niagara 模板并生成特效 | 10 个 User 参数齐全 | 同左 |
| 两个母版材质编译 | 像素指令 282 / 161，采样器 6 / 6 | 同左 |
| 选中模型截图（深度 / 法线 / 线稿） | 正常 | 深度、法线与 5.8 逐像素一致，线稿差约 500 像素 |
| 两个同名工程同时打开，`ue_exec.py` 各连 3 次 | 全部连对 | 全部连对 |

连着后端服务的端到端自测，在 5.9.0 的全新检出里跑（同一台机器，8 GB 显存 low 档，orchestrator 0.10.0）：

| 阶段 | 结果 | UE 侧总耗时 |
|---|---|---|
| P2 概念图 / 无缝贴图 | 通过 | 88 s / 123 s |
| P3 图生 3D（LOD 3000 / 1500 / 750，1 个 UCX） | 通过 | 125 s |
| P4 特效 Flipbook（8 帧） | 通过 | 56 s |
| P6 批量出图 → 审核 → 自动入库（2 张） | 通过 | 104 s |
| 给选中模型画贴图（四视角） | 通过：材质原地换上，Ctrl+Z 换回，重做恢复，模型资产不变 | 233 s |

耗时是模型冷热混合的单次结果，只用来说明能跑通，不能和 `metrics.md` 里的基准比较。

5.8 无头跑完自测、退出进程时会在引擎插件（`ToolsetRegistry` / `SemanticSearch`）里崩溃，退出码 3。改动前就有，发生在结果写完之后，不影响测试结论；5.9 没有出现。

## 5. 已知限制

- 5.9 上的测试都是无头运行，没有人工点过面板按钮；Dify 需求单那一段与引擎版本无关，没有在 5.9 上重测。
- 内存：编辑器和本机的出图、出模服务一起跑，实测最多占掉约 28 GB 内存（含 WSL 的文件缓存）。48 GB 的机器上如果还开着另一个大工程的编辑器，会把内存耗尽，先关掉再跑。
- 5.7 及更早的版本没有 Toolset Registry，Agent 部分不能用，不在支持范围内。

## 6. 以后加新版本（例如 5.10）

1. 从最新的分支拉 `ue5.10`，把 `EngineAssociation` 改成 `5.10`。
2. 在新引擎里跑 `-Mode Smoke -WithUE`、`-Mode UETest`（P1）、`-Mode UETest -Phase P5`，再执行一次 `ui_build.build_all(folder="/Game/ArtFlowScratch")`，并删掉 `NS_ArtFlow_SubUV_Template` 后运行 `niagara.ensure_template()`。**要带渲染器跑**：`-NullRHI` 下材质不编译，MAT 规则的问题测不出来。
3. 报错的地方加到 `compat.py`，优先探测接口是否存在，探测不了才比 `engine_version()`；改动提交到 `ue5.8`，再逐个分支往上合并。
