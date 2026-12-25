# P5 Agent：用自然语言操作编辑器（48 个 ArtFlow 工具 + Unreal MCP）

> 代码：`ue/ArtFlowDemo/Plugins/ArtFlow/Content/Python/artflow/toolsets/`
> 演示指令与实测：[agent_prompts.md](agent_prompts.md)；录屏脚本：[demo/agent.md](demo/agent.md)

## 1. 解决美术的什么问题

TA 和美术每天有大量「意图很简单、操作很碎」的活：

- 把某个目录下所有材质实例的粗糙度统一改成 0.6；
- 外包交来一批资产，先检查规范，再把能自动修的都修掉；
- 把新生成的道具按网格摆进关卡给美术总监看，再随机朝向、贴地；
- 给几个网格补 LOD 和碰撞；
- 查一下上一批生成任务每一步花了多久。

原来的做法有两种。一是手点：打开每个 MI 改一个数，几十个就是几十次。二是找 TA 写一次性脚本：要排队，写完往往也没人维护。

这些活的共同点是：**说清楚只要一句话，执行却要几十次点击，而且一旦点错很难回退**。

P5 把 ArtFlow 的能力包成 48 个带描述和参数 schema 的工具，通过 UE 5.8 自带的 Unreal MCP 开放给 Claude Code 等 LLM 客户端。美术用一句中文描述要做的事，LLM 自己选工具、组参数，大批量或多步骤的修改先列出计划给人确认，所有改动都可以撤销。

## 2. 为什么这样设计

### 2.1 注册方式：Python ToolsetDefinition，不写 C++

动手前先在 5.8.4 里核实了 Python 注册工具的实际写法：

- 工具类用 `@unreal.uclass()` 继承 `unreal.ToolsetDefinition`；
- 每个工具是 `@toolset_registry.tool_call` + `@staticmethod`，并且必须写类型注解；
- 最后用 `toolset_registry.registration.Registration([...]).register()` 注册。

引擎自带的 `editor_toolset`（ActorTools、MaterialTools……）也是这么写的，所以**没有用 C++ 薄封装的必要**。Python 的好处是能直接复用 P1–P4 的规则引擎、导入器和生成客户端，改完热重载，不用重新编译。

注册在 `artflow.on_editor_startup()` 里完成，编辑器启动后日志里有一行「Agent 工具已注册：48 个（5 个 Toolset）」。

### 2.2 工具清单：5 组 48 个

| Toolset | 数量 | 内容 |
|---|---|---|
| `ArtFlowQueryTools` 查询 | 10 | 当前选择、按目录找资产、网格 / 贴图 / MI 指标、关卡 Actor、生成资产、规则列表、服务状态 |
| `ArtFlowAssetTools` 资产处理 | 9 | MI 标量 / 向量 / 贴图参数、LOD、Nanite、简单碰撞、光照贴图 UV、贴图设置、存盘 |
| `ArtFlowSceneTools` 场景操作 | 8 | 网格摆放、设变换、随机变换、贴地、换网格、换材质、删除、选中并聚焦 |
| `ArtFlowGenerateTools` 生成请求 | 6 | 概念图、无缝贴图、给选中模型画贴图、图生 3D、特效序列帧、特效预设 |
| `ArtFlowJobTools` 任务与报告 | 15 | 任务状态 / 列表 / 取消、耗时、规范检查、撤销、5 个 `plan_*`、`get_plan` / `discard_plan` / `execute_plan` / `revert_plan` |

和引擎自带工具的分工：通用操作（新建 MI、读写任意属性、导入文件）直接用引擎的 `MaterialInstanceTools` / `ObjectTools` / `AssetTools`，ArtFlow 不重复实现。最初计划里的 `create_material_instance` 就是因为和引擎工具重复而删掉的。ArtFlow 只做两类事：带美术规范语义的操作（规范检查、按母版改参数、贴地、按网格摆放），以及批量、可撤销、需要先出计划的操作。

### 2.3 工具描述是写给 LLM 看的

每个工具的描述都回答四个问题：**什么时候用、参数单位、会改什么、能不能撤销**。例如：

- 位置单位厘米，旋转单位度，颜色是线性 RGBA；
- 写工具的描述里都写了「一次调用是一个撤销事务：Ctrl+Z 或 undo_last_artflow_action 可撤销。超过 20 个 … 会报错，改用 plan_xxx」；
- 报错信息本身也是写给 LLM 的。比如参数名写错时，报错会列出这个 MI 的全部可用参数名，LLM 看了下一次就能改对；超过上限时，报错会直接告诉它该改用哪个 plan 工具。

冒烟测试会检查这些约定：描述不少于 40 字，15 个写工具都有 `dry_run` 参数，并且描述里写了撤销方式。

### 2.4 安全：事务、dry_run、plan → confirm

| 情况 | 做法 |
|---|---|
| 任何写操作 | 包在 `ScopedEditorTransaction` 里，一次工具调用 = 一个撤销事务。**MCP 调用 Toolset 工具时不会自动包事务**（只有 MCP 插件自己的工具会），所以 `_common.write_scope` 自己包。中途失败时，用 `undo_transaction` 把这次的半截修改整体回滚。 |
| 想先看看会改什么 | 写工具都支持 `dry_run=True`，返回每个对象改前和改后的值，不做任何修改。 |
| 超过 20 个对象（删除超过 5 个） | 直接调用会报错，必须改用 `plan_*`：先生成计划（不改任何东西），把步骤、影响对象数和 notes 给用户看；用户同意后再 `execute_plan(plan_id, confirm=True)`。计划 30 分钟后过期，同时落盘到 `Saved/ArtFlow/plans/`。 |
| 撤销 | `undo_last_artflow_action` 只在 ArtFlow 的事务仍在 undo 栈顶时才撤销；如果之后用户自己做过别的操作，它会拒绝并说明原因，不会误撤用户的操作。 |
| 改名 / 删空目录 | UE 不把这两类操作放进撤销栈。计划里把它们标为 `revertable`，执行时记录反向操作，用 `revert_plan` 回滚。 |

**为什么阈值是 20**：经验值。20 个以内用户能逐条看完 dry_run 的结果；超过 20 个时，一个计划摘要比逐条确认更有用。删除操作风险高，单独收紧到 5 个。

### 2.5 改名和撤销栈的冲突（实测后改的设计）

在 MessyProps 上实测「修复 + 改名然后全部还原」时发现：**UE 的 `rename_asset` 和删除资产都会清空整个编辑器撤销历史**（undo 计数 1 → 0）。最初的实现是先开事务做可撤销修复、再改名，结果事务刚提交就被清掉了，修复再也撤不回来。撤销保护如实拒绝了这次撤销，没有撤错东西，但用户看到的结果是名字回滚了、LOD 和碰撞却还留着。

改成了下面的顺序：

1. `execute_plan`：**先改名，再开事务做可撤销修复**。可撤销修复的目标路径按改名结果重新映射（`/a/Rock.Rock` → `/a/SM_Rock.SM_Rock`）。
2. `revert_plan`：**先撤销计划自己的事务，再把名字改回去**。改回名字时要删掉改名留下的 Redirector，这一步又会清空撤销历史，所以回滚结果里会明确提示这一点。如果计划的事务已经不在栈顶（之后又有别的 ArtFlow 修改），回滚会直接拒绝；只想回滚改名、保留修复时，传 `keep_fixes=True`。

这个场景有单元测试覆盖：`test_revert_plan_full_rollback_with_rename`。

### 2.6 生成类工具：立即返回，轮询状态

生成一张图要 1–2 分钟，而 Unreal MCP 在游戏线程上**串行**执行工具调用，如果同步等待，整个编辑器会卡住。所以 `request_*` 只负责提交任务，立即返回 `run_id`；网络请求在后台线程进行，导入由 slate tick 回到游戏线程完成（复用 P2–P4 的 `generate.start_*`）。LLM 用 `get_job_status` 查询进度。

另外两条约束：一次只发起一个生成任务，因为 8 GB 显存放不下两个模型并行；提交前先查一次服务状态，HTTP 超时 2 秒，服务不在线时立即报错，不让编辑器干等。

### 2.7 备选方案

| 方案 | 没选的原因 |
|---|---|
| C++ `UFUNCTION(meta=(AICallable))` | Python 注册已能满足需求，还能直接复用 P1–P4 代码；C++ 每次改动都要编译。 |
| 只用引擎自带的 `ObjectTools.set_properties` 让 LLM 自己拼 | 太底层：没有规范语义，没有批量门槛，撤销粒度也不对。LLM 要做几十次调用，中途出错就停在半截。 |
| 自建 MCP Server（FastAPI + UE Remote Execution） | 5.8 已经有官方 MCP 和 Toolset Registry，自建等于重复造轮子；Remote Execution 也没有类型化的 schema。 |
| 只提供 `execute_python` 一个工具 | 能力最强，但不可审计、不可撤销，描述也没法写清楚。 |

## 3. 用法

1. 编辑器打开 ArtFlowDemo。Unreal MCP 监听 `http://127.0.0.1:8000/mcp`，仓库根目录的 `.mcp.json` 已经配置好。
2. 在仓库目录启动 Claude Code，用中文说要做的事。客户端通过 `list_toolsets` / `describe_toolset` / `call_tool` 找到并调用 `artflow.toolsets.*` 下的工具。
3. 演示数据：在编辑器 Python 控制台（或用 `scripts/ue_exec.py`）运行
   ```python
   from artflow.toolsets import demo_data; demo_data.build()
   ```
   会生成 `/Game/ArtFlow/Demo/MessyProps`：7 个资产、15 个可自动修复的 Error、3 个需要手动处理的 Warning。目录已有内容时，会建到 `MessyProps_<时分秒>`。
4. 冒烟测试（PowerShell（Windows））：
   ```powershell
   .\scripts\Run-ArtFlow.ps1 -Mode UETest -Phase P5
   ```
   检查注册数量、描述、`dry_run`、plan 工具是否齐全，再跑 88 个单元测试，结果写到 `Saved/ArtFlow/p5_selftest.json`。
5. 开发期修改工具代码后的热重载：`scripts/ue_exec.py -f scripts/ue_reload_toolsets.py`。

## 4. 实测结果（2026-12-08，UE 5.8.4，RTX 2080 SUPER 8 GB）

- 注册 5 个 Toolset、47 个工具；P5 冒烟测试通过：86 个单元测试全部通过，耗时约 9 秒。
- 10 条演示指令全部通过 MCP 实测，详见 [agent_prompts.md](agent_prompts.md)。
- 生成类耗时：无缝贴图 135 秒，概念图 104 秒，特效 93 秒。都是从提交到在 UE 里导入完成。
- 实测中发现并修复的问题：
  1. 修复 + 改名混合的计划撤不回来（见 2.5）；
  2. `plan_place_in_grid` 不传 `asset_class` 时把 MI、贴图也摆了出去：可选参数的默认值不会进 MCP schema（见 5.2）；
  3. `replace_actor_mesh` / `set_actor_material` 超过上限时，报错引导 LLM 去用不支持这两个操作的 `plan_actor_batch`；
  4. `list_jobs` 的 `step` 字段里实际放的是错误信息，已改名为 `error`。

## 5. 已知限制与失败案例

### 5.1 引擎行为（5.8.4 实测）

- **Toolset 调用不自动包事务**，要自己包（见 2.4）。
- **改名、删除资产会清空撤销历史**（见 2.5）。
- **Interchange 导入的资产 `modify()` 返回 False**，修改不进撤销栈。工具会把这类对象列在结果的 `non_transactional` 里，不会假装能撤销。`set_metadata_tag` 同样不进事务。
- **uclass 不能直接 `importlib.reload`**：重复定义的类会在注册表里留下旧条目，MCP 报 "Invalid Toolset Class"。热重载必须先按类名注销，再 `toolset_registry.reload_module`（见 `scripts/ue_reload_toolsets.py`）。热重载之后，MCP 的 AutomationTestToolset 会把 `AI.ArtFlow.Toolsets` 下的测试全部标为 Skipped，需要重启编辑器才能恢复。编辑器内直接 `tests.run()` 不受影响。
- 在 Python 里直接调用工具时，异常会被转成 script error 并返回默认值，只有走 `execute_tool` / MCP 时才能拿到错误信息。所以单元测试的报错路径都走 JSON 调用（`call_json_error`）。

### 5.2 schema 生成的坑

- `str = ""`、`list = []` 仍会被标为 required；要写成 `X | None = None` 才是可选参数。
- 可选参数的默认值**不会**进 schema，客户端不传时函数收到的是 `None`。所以「默认只摆 StaticMesh」这类默认行为要写在函数体里，不能写在签名的默认值上。`plan_place_in_grid` 就因此踩过坑，现在有 JSON 路径的单元测试覆盖。
- bool / int / float 的默认值能正常进 schema。

### 5.3 失败案例：演示数据让编辑器卡死（已定位并修复）

生成演示数据时，编辑器连续 3 次无响应，第 1 次还崩溃过（EXCEPTION_ACCESS_VIOLATION）。排查过程：

1. 前两次只能从引擎日志看到最后一条是导入贴图，就误以为卡在贴图或母版上，于是把脚本拆成分步执行并逐步打日志，定位到 `testdata.make_uv_sphere`（P1 的测试工具）。
2. 当时看任务管理器，CPU 每 10 秒涨约 11 秒，被误读成「基本空闲、是死锁」，于是去怀疑异步加载队列。**这是错的**：这个数字说明有一个核一直在跑满。
3. 最后用 Python 自带的 `faulthandler.dump_traceback_later(20, repeat=True)`：主线程卡住超过 20 秒，就由看门狗线程把 Python 调用栈写进文件。抓到的调用栈一直停在 `make_uv_sphere` 第 181–182 行。

根因：`add_material(None)` 不会新增材质槽，而补齐槽位的 `while` 循环用的是 `slots[0]`。调用方不传 `slots` 时，`slots == [None]`，循环永远不结束。P1 的两处调用都传了真实的 MI，所以 P1 从来没有触发过；P5 演示数据是第一个不传 `slots` 的调用方。

修复：空槽位用引擎默认材质占位，构建完成后再置空；槽位数量对不上时直接报错，不再写这种可能无限循环的代码。

经验：**编辑器无响应时，先用 faulthandler 抓 Python 调用栈，再去猜引擎行为。** 这个办法只用标准库，不需要附加调试器，也不需要额外权限。

### 5.4 其他

- LLM 可能选错工具，比如明明该先 plan，却直接调用了写工具。工具层的门槛保证不会一次改超过 20 个对象，但 20 个以内的误操作要靠撤销兜底。
- 新生成的资产不进撤销栈（导入是新建资产）。要删除的话，用引擎 AssetTools 删除，或者手动删。
- MCP 串行执行工具调用，一次大批量计划执行期间（例如 100 个网格生成 LOD），编辑器会被占住；进度框可以取消。
- 计划只存在于当前编辑器会话里，重启编辑器后不能再执行或回滚（JSON 落盘只是留档）。

## 6. 在团队里推广的下一步

1. **权限分级**：按项目阶段或用户角色限制可用的 Toolset。比如外包账号只开放查询和规范检查，资产写操作必须由 TA 确认。
2. **审计日志**：把 `execute_plan` 的计划内容、确认人和结果写进 orchestrator 的 SQLite，和耗时记录放在一起，方便追溯「谁让 AI 改了什么」。
3. **团队技能库**：把高频指令（例如「外包验收」）写成 Unreal Agent Skill，把固定的调用序列和团队规范固化下来，减少 LLM 自由发挥。
4. **度量**：记录每条指令的工具调用数、是否走 plan、是否被撤销，作为 P7 的效率指标之一。用「撤销率」衡量 LLM 的理解准确度。
5. **跨 DCC**：同一套 plan → confirm 协议可以搬到 Blender / Maya 的 MCP 上，美术在哪个软件里都用同一种交互。
