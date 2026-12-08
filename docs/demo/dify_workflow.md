# 演示脚本：P6 一段需求文字 → 审核 → 自动进 UE（约 1 分钟）

**准备（录制前）：**

- 在 PowerShell（Windows）里运行 `.\scripts\Run-ArtFlow.ps1 -Mode Run`，再运行 `.\scripts\Run-ArtFlow.ps1 -Mode DifyUp`。
- 确认 Dify 已经完成首次配置：管理员账号、DeepSeek Key、导入并发布 `artflow_workflow.yml`（见 services/dify/README.md）。
- 提前跑一次 `python scripts\dify_smoke.py --quick --wait`，确认整条链路是通的，ComfyUI 模型也已加载进显存。否则第一张图会多出约 30 秒的加载时间。
- UE 里打开 ArtFlowDemo，菜单 Tools → ArtFlow → **需求单入库**，勾选「自动入库」，间隔填 5 秒。Content Browser 停在 `/Game/ArtFlow/Generated/`。
- 屏幕布局：左边浏览器（Dify → 审核页），右边 UE。
- 出图要几分钟（6 张约 5 分钟，`variants=2` 约 10 分钟），录屏时把等待部分加速或剪掉，画面上保留审核页的进度数字。

| 时间 | 画面 | 旁白要点 |
|---|---|---|
| 0:00–0:08 | Dify 应用页，需求单粘贴「需要 6 个中世纪酒馆道具：…」，风格留空，变体数填 2，点运行 | 「策划写的就是一段中文，不用懂 prompt。」 |
| 0:08–0:18 | 运行记录展开：LLM 节点输出 JSON → 校验节点 ok=1（第 1 轮）→ 提交批量出图 → 输出 review_url | 「LLM 拆成固定格式的 JSON，代码校验；格式不对会带着错误清单让它重写，最多 3 轮。提交接口是幂等的，网络重试不会重复出图。」 |
| 0:18–0:30 | 点开审核链接：12 张缩略图陆续从「排队 / 出图中」变成图片，顶部计数在走 | 「出图在本机 GPU 上串行跑，审核页每 3 秒刷新，美术可以边出边审。」 |
| 0:30–0:42 | 勾选 6 张，点「通过」；对一张不满意的点「打回并重画」，写备注「不要靠背」 | 「通过的才会入库；打回的同一个 job 换 seed 重画，备注留在库里，以后可以拿来改提示词。」 |
| 0:42–0:55 | 切到 UE：Inbox 面板列表一条条出现「已入库 T_Tankard_A_Concept_D …」，Content Browser 里出现日期 / job 目录 | 「编辑器后台每 5 秒拉一次，一次只导一张，不弹窗、不打断手上的活；两台电脑同时开也不会重复导入。」 |
| 0:55–1:00 | 选中一张贴图 → 右键 Asset Actions → Show Metadata：BatchId、Item、Requirement、Prompt、Seed | 「每张图都能追溯回是哪张需求单、哪条 prompt、谁通过的；审核页顶部把总耗时拆成机器时间和等审核时间：机器只用了约 10 分钟，剩下都是人在等。」 |

**备用镜头：**

- **幂等**：在 Dify 运行记录里对「提交批量出图」节点单独重跑。返回 `deduplicated: true`，ComfyUI 队列没有新任务。
- **单张失败重跑**：在审核页对出图失败的那张点「重跑这张」。同一个 job_id、同一个 seed 重新排队，其他图不受影响。
- **不经过 Dify**：在 PowerShell（Windows）里运行 `docker exec artflow-orchestrator-1 python -m app.p6_smoke --demo`，用内置的 6 个酒馆道具直接提交。LLM Key 还没配好时可以拿它演示后半段。

**注意：**

- Dify 首次运行如果报 LLM 节点找不到模型（例如 `Model deepseek-chat not exist`），是 DeepSeek 插件还没装，或者插件的模型列表变了；在节点里重新选一次模型、再发布即可。
- 已经入库的图在审核页不能「打回」（会提示去 UE 里删）。这是为了不让库和 UE 的状态对不上，可以顺势讲一下。
- 演示完想清空重来：在 UE 里删掉 Generated 下当天的目录即可。重新运行 Dify 会得到新的 batch_id，不会和上一次冲突。
