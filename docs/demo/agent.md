# 演示脚本：P5 用一句话让 AI 检查、修复、摆放资产，并全部撤销（约 1 分钟）

**准备（录制前）：**

- 在 PowerShell（Windows）里运行 `.\scripts\Run-ArtFlow.ps1 -Mode Run`，确认 orchestrator 在线。只演示非生成类指令的话，ComfyUI 不在线也可以。
- 打开 ArtFlowDemo，加载 `/Game/Map/MainMap`。日志里应该有「Agent 工具已注册：47 个（5 个 Toolset）」。
- 在编辑器 Python 控制台运行 `from artflow.toolsets import demo_data; demo_data.build()`，记下返回的目录名，第一次运行是 `/Game/ArtFlow/Demo/MessyProps`。
- 屏幕左边放 Claude Code 终端（在仓库目录启动，`.mcp.json` 已经指向 `127.0.0.1:8000/mcp`），右边放 UE 编辑器，Content Browser 打开 MessyProps 目录。
- 提前跑一次 `.\scripts\Run-ArtFlow.ps1 -Mode UETest -Phase P5`，确认通过。
- 录屏时把 LLM 思考的时间剪掉，只保留工具调用和编辑器的变化。

| 时间 | 画面 | 旁白要点 |
|---|---|---|
| 0:00–0:08 | 在 Claude Code 里输入：「检查 MessyProps 目录有哪些不合规的，能自动修的都修掉，改名也一起做」 | 「美术不用记规则、不用开菜单，一句话。」 |
| 0:08–0:20 | 终端显示 `run_validation` 的结果：15 Error / 3 Warning；接着 `plan_fix_folder` 列出 15 步计划（10 步可撤销、5 步改名），停下来问「是否执行？」 | 「批量修改先出计划，不动任何东西。每一步改什么、能不能撤销，写得清清楚楚，等人点头。」 |
| 0:20–0:32 | 回复「执行」；Content Browser 里 Rock / Pebble 变成 SM_Rock / SM_Pebble，贴图加上 T_ 前缀；终端显示复检 0 Error | 「15 项一次修完，用时 2 秒。剩下 3 个 Pivot 警告不是机器该猜的，留给美术。」 |
| 0:32–0:45 | 输入「把 Generated 里的网格按 5 列、间距 3 米摆到场景里，随机朝向，然后贴地」；视口里 11 个道具排成阵列、转向、落地 | 「场景操作也一样：位置单位厘米，旋转单位度，工具描述里都写明了，LLM 不会搞错单位。」 |
| 0:45–0:55 | 输入「全部撤销」；道具依次消失；再输入「把 MessyProps 的修复也还原」，名字变回原样 | 「每次调用都是一个撤销事务；改名这种 UE 撤销不了的，由计划记下反向操作来回滚。」 |
| 0:55–1:00 | 切到 `docs/agent_prompts.md` 的结果表 | 「47 个工具、10 条演示指令全部实测通过，生成类指令同样能用一句话触发。」 |

**备用镜头：**

- 「把 Generated 下所有材质实例的 Roughness 改成 0.6」→ 展示 notes 里「4 个特效 MI 没有 Roughness 参数，已跳过」，说明 LLM 不会盲改。
- 「给 SM_Boulder 加 LOD 和盒体碰撞，先告诉我会改什么」→ 展示 dry_run 返回的改前和改后的值。
- 「做一个蓝色魔法火焰特效放在场景里」→ 约 1.5 分钟后场景里出现粒子（需要 ComfyUI 在线，一次只发一个生成任务）。

**注意：**

- 「全部撤销」在 MessyProps 的修复上要走 `revert_plan`：它会先撤销修复的事务，再把名字改回去。不要先用 Ctrl+Z 撤销再回滚改名：改名会清空 UE 的撤销历史，顺序反了，修复就撤不回来了（见 agent.md 2.5）。
- 如果演示前在编辑器里手动做过别的操作，`undo_last_artflow_action` 会拒绝撤销并说明原因，这是保护机制，不是故障，可以顺势讲一下。
- 再次演示前要重新运行 `demo_data.build()`。目录已有内容时会建到 `MessyProps_<时分秒>`，指令里的目录名要跟着改。
