# P6 Dify 工作流：需求单 → 结构化提示词 → 批量出图 → 审核 → 自动入库

> 演示脚本见 [demo/dify_workflow.md](demo/dify_workflow.md)；Dify 部署、启停、首次配置见 [services/dify/README.md](../services/dify/README.md)。

## 1. 解决美术的什么问题

- **谁在用**：原画 / 概念美术，以及给他们派活的策划和美术组长。
- **原来怎么做**：
  - 策划在需求单里写「酒馆场景要 6 个道具」；
  - 美术自己把需求拆成一张张图，在 WebUI 或 ComfyUI 里逐个写英文 prompt、逐个出图；
  - 挑出来的图手动拖进 UE，改贴图设置、建目录、命名。
- **痛点**：
  - 拆需求和写 prompt 是重复劳动，而且每个人写法不同，同一批道具风格对不上。
  - 出图是「人等机器」：一张一张提交，人守在旁边。
  - 挑图和入库之间没有记录：哪张是哪个需求、用什么 prompt 出的、谁通过的，过一周就说不清了。

这一阶段要做到：贴一段需求文字，LLM 自动拆成格式固定的提示词，批量出图；美术在一个网页上勾选「通过 / 打回」；通过的图几分钟内自动出现在 UE 的 Content Browser 里，带完整的来源 metadata，自动通过规范检查。每一步都有耗时记录。

## 2. 为什么这样设计

### 2.1 数据流

```
Dify :8090（编排）                          orchestrator :8765（状态 + 执行）             UE 编辑器（Windows）
 需求单 ─→ 记录开始时间
        ─→ Loop（最多 3 轮）
             LLM 拆成 JSON
             代码节点校验 schema ── 失败：错误写回循环变量，下一轮 LLM 照着改
        ─→ 拼请求（batch_id = workflow_run_id）
        ─→ HTTP POST /batch/concepts ─────────→ 按 batch_id + 序号建 job（幂等）
             （超时自动重试 3 次）                 串行出图：concept_txt_sdxl.json
        ←─ 审核链接 ←──────────────────────── review_url
                                               /review/{batch_id} 审核页
                                               美术勾选 → approved
                                               /imports/pending?source=review ←── 后台拉取器（每 10s）
                                               /imports/{id}/claim  ←──────────── 领取租约
                                                                                 取回 PNG（交换目录 / HTTP）
                                                                                 导入 + metadata + P1 检查
                                               /imports/{id}/report ←──────────── 回报 + ue_fetch / ue_autoimport 耗时
```

职责划分：

- **Dify 只负责编排**：拆需求、校验、调接口。
- **状态都在 orchestrator 的 SQLite 里**：批次、审核、租约、耗时。
- **UE 只拉不推**：orchestrator 不主动连 UE（CLAUDE.md 第 3 节）。

### 2.2 为什么用 Dify，而不是 orchestrator 里直接调 LLM

| | 在 orchestrator 里写 LLM 调用 | **Dify（已选）** |
|---|---|---|
| 改提示词 / 换模型 | 改代码、重建镜像 | 在画布上改，不用发版；换供应商只需在 LLM 节点里重新选模型 |
| 失败排查 | 翻日志 | 每次运行都有节点级的输入、输出和耗时；失败的节点标红，可以单独重跑 |
| 给非程序看 | 看不懂 | 画布本身就是流程文档，策划能看懂 |
| 代价 | 无 | 多一套服务（约 3.6GB 内存）；DSL 的格式跟着 Dify 版本走 |

Dify 在这里是「可视化、可调的编排层」，真正的业务状态不放在它里面。将来换成别的编排工具，或者直接用脚本调 `/batch/concepts`，orchestrator 和 UE 侧都不用改。`p6_smoke.py` 就是不经过 Dify、直接调接口的例子。

### 2.3 固定 JSON schema + 校验失败自动重试

- **schema**：[services/dify/schema/props.schema.json](../services/dify/schema/props.schema.json)。每个道具有：
  - `name`：PascalCase 英文，会成为资产名 `T_<name>_Concept_D`；
  - `name_zh`：中文名，审核页显示；
  - `prompt`：英文出图描述；
  - `negative`、`size`：可选。
- **两道校验**：
  - Dify 里的代码节点 [nodes/validate_props.py](../services/dify/nodes/validate_props.py)；
  - orchestrator 的 pydantic 模型 `BatchItem`。
  - 两边规则一致：PascalCase、不重名（忽略大小写）、prompt 里不能有中文、长度上限、不允许多余字段。
- **重试的写法**：用 Dify 的 Loop 节点，不是简单地串三个 LLM。
  - 循环变量 `errors` 保存上一轮的错误清单，比如「items[2].name='tankard' 必须是 PascalCase」，并回填到下一轮的用户提示词里，LLM 会照着逐条改。这比原样再问一次有效。
  - `ok ≥ 1` 时跳出循环，最多 3 轮。
  - 3 轮都失败走「拆解失败」分支，输出最后一轮的错误。
- **两种重试分开**：
  - LLM 节点自己的 `retry_config`（2 次）只处理网络和限流类错误；
  - 格式错误由外层 Loop 处理。
- **为什么不用 Dify LLM 节点的 structured_output**：要看模型支不支持。DeepSeek 等国内模型对 JSON Schema 约束解码的支持不一致；代码校验对所有模型都成立。
- **代码节点在仓库里维护**：DSL 由 [build_dsl.py](../services/dify/build_dsl.py) 生成，代码节点的 Python 来自 `nodes/*.py`，有单元测试（`services/dify/tests`，7 个）。测试会检查 DSL 连线是否完整，以及每个代码节点 `main()` 的参数是否和 DSL 里声明的输入一致。生成的 DSL 已用 Dify 1.20.0 自带的节点数据模型（graphon）逐个校验过，13 个节点全部通过。

### 2.4 幂等：按 job_id 去重

- `job_id = batch_<batch_id>_<序号><变体字母>`，例如 `batch_6f1c2a9e..._03b`，由请求内容确定性地生成，不用随机数。
- **batch_id 的来源**：
  - Dify 传入自己的 `workflow_run_id`（去掉连字符）。同一次运行里，HTTP 节点超时重试会带同一个 batch_id，orchestrator 只返回已有任务，`deduplicated: true`，**不会重复出图**。所以 HTTP 节点可以放心开 3 次重试。
  - 不传 batch_id 时取请求内容的 sha256，同样内容再提交一次也会被去重。
- **同一个 batch_id、内容不同 → 409**。防止两份不同的需求单因为 id 撞了而互相覆盖。
- **逐个补建**：提交时只建还不存在的 job。提交到一半断掉，重发一次就能补齐。
- **seed**：确定性 seed = 基础 seed + 序号 × 101 + 变体 × 7。重复提交时出图参数完全一样。

### 2.5 审核是闸门；三种「单独重跑」

- 批次里的图 `review=pending`，只有 `approved` 才进 `/imports/pending`。P2–P4 面板发起的任务 `review` 为空，行为不变（有测试覆盖）。
- 审核页 `/review/{batch_id}`：
  - orchestrator 直接出一个静态 HTML，不依赖前端框架；
  - 缩略图网格 + 勾选 + 通过 / 打回（可写备注）/ 打回并重画；
  - 每 3 秒刷新一次，出图进度和 UE 入库进度都能直接看到。
- **单独重跑**（对应「节点失败可单独重跑」）：

  | 情况 | 怎么重跑 | 说明 |
  |---|---|---|
  | 出图失败 / 取消 | 审核页「重跑这张」 | 同一个 job_id、**同一个 seed** 重新排队（多半是偶发错误） |
  | 被打回 | 「打回并重画」或「重跑这张」 | 同一个 job_id、**换 seed**；`params.redraws` 计数 |
  | 入库失败 3 次 | 「重跑这张」 | 只把导入次数清零，图不重画 |
  | Dify 某个节点失败 | 在 Dify 运行记录里单独重跑那个节点 | 因为上面的幂等，重跑「提交批量出图」不会重复出图 |

### 2.6 UE 后台拉取器

- **定时**：用 slate post-tick 累计时间，默认每 10 秒拉一次，不用 Python 线程定时器。好处是回调本身就在游戏线程，可以直接碰 UE 对象。HTTP 请求放后台线程。
- **每个周期只导入一个任务**，导入时不弹进度对话框，不打断美术手上的操作。队列里还有任务时，半秒后开始下一轮。
- **领取租约**：`POST /imports/{id}/claim`，在 SQLite 里原子地完成「检查 + 写持有者」。
  - 两台编辑器同时开着也不会重复入库，后到的那台拿到 409，跳过这个任务。
  - 租约 10 分钟。编辑器崩了，别人过 10 分钟可以接手。
  - 同一个客户端再次领取视为续租。
- **失败处理**：导入失败要回报，失败次数加 1；3 次后不再出现在队列里，等人在审核页点「重跑这张」。
- **开关**：Inbox 面板的勾选框，或菜单「ArtFlow：开 / 关自动入库」。状态存在 `Saved/ArtFlow/autoimport.json`，默认关闭，重启编辑器后保持。PIE 运行时暂停。
- **目录**：`/Game/ArtFlow/Generated/<日期>/<job_id>/`。日期取任务创建时间，同一个任务重复导入会落在同一目录。
- **metadata**：除了 P2 已有的 Prompt / Seed / Workflow / JobId，又加了 `ArtFlow.BatchId`、`ArtFlow.Item`、`ArtFlow.ItemNote`（中文名）、`ArtFlow.Requirement`（需求原文，截取 500 字）。

### 2.7 出图：纯文本概念图工作流

P2 的概念图依赖 UE 截的深度图和线稿，需求单里没有模型可截，所以新加了 `concept_txt_sdxl.json`：SDXL + 可选的 IPAdapter 风格参考，不用 ControlNet。

- **提示词**：自动在前面加「game prop concept art, single isolated object, centered, plain light grey background …」，负面词去掉场景、人物、多物体。
- **目的**：出来的图是「单个道具、纯色背景」，后面可以直接接 P3 的图生 3D（抠图更干净）。
- **风格统一**：统一风格词（用户填的优先，没填用 LLM 建议的）接在每个 prompt 后面；`refs/` 里有风格参考图时，也会经 IPAdapter 统一画风。

### 2.8 部署

Dify 官方 compose 放在 `services/dify/upstream/`，原样复制，ArtFlow 的差异全在 `compose.override.yaml` 和 `dify.env.template` 里：固定了三个用 latest 的镜像、数据改放 named volume、端口只绑 127.0.0.1、SSRF 白名单。细节见 [services/dify/README.md](../services/dify/README.md)。升级 Dify 时整体替换 `upstream/`。

## 3. 用法

1. `.\scripts\Run-ArtFlow.ps1 -Mode Run`（ComfyUI + orchestrator），`.\scripts\Run-ArtFlow.ps1 -Mode DifyUp`（Dify）。
2. 首次使用要在 Dify 里建账号、填 LLM Key、导入 DSL，见 services/dify/README.md 的「首次使用」。
3. UE：Tools → ArtFlow → **需求单入库（审核通过自动导入）**，勾选「自动入库」。
4. Dify 里运行工作流，需求单写「需要 6 个中世纪酒馆道具」，得到 `review_url`。
5. 打开审核页，等图出完后勾选、通过。UE 里的 Inbox 面板会依次显示「已入库」，「定位最近入库」可以跳到 Content Browser。

不经过 Dify 时，直接调接口即可：

```powershell
Invoke-RestMethod http://127.0.0.1:8765/batch/concepts -Method Post -ContentType 'application/json; charset=utf-8' -Body ([Text.Encoding]::UTF8.GetBytes('{"requirement":"测试","items":[{"name":"Tankard","name_zh":"酒杯","prompt":"wooden beer tankard with iron hoops"}]}'))
```

**测试**：

| 层 | 命令 | 内容 |
|---|---|---|
| orchestrator 单元测试 | `-Mode Smoke` 里的 pytest（P6 共 14 个） | 幂等 / 409 / 按内容去重、审核闸门、打回重画、租约（含过期）、导入失败计次与重跑、旧库迁移、P2 任务不受影响 |
| UE 纯逻辑 | `python -m unittest discover -s tests/ue_python` | 设置读写、挑任务、取文件（交换目录 / HTTP）、目录日期 |
| Dify 节点 | `python -m unittest discover -s services/dify/tests` | schema 校验、拼请求、解析响应、DSL 连线与参数一致 |
| 真实出图 | `docker exec artflow-orchestrator-1 python -m app.p6_smoke` | 2 张真实出图 + 重复提交去重 + 通过 → 待导入 |
| UE 端到端 | `.\scripts\Run-ArtFlow.ps1 -Mode UETest -Phase P6` | 出图 → 通过 → 拉取器入库 → 19 项校验 |
| Dify 端到端 | `python scripts\dify_smoke.py --quick` | 需要 `DIFY_APP_KEY` |

## 4. 实测结果（2026-12-08，RTX 2080 SUPER 8GB，low 档，SDXL 1024²）

| 项 | 结果 |
|---|---|
| Dify 1.20.0 常驻内存 | 约 3.6GB（14 个容器；不含向量库） |
| SSRF 白名单 | Dify → `host.docker.internal:8765` 200；→ `192.168.1.1` 403 |
| 批量出图 2 张（15 步） | 第 1 张 69.7s（含模型加载），第 2 张 38.4s；批次总计 111.5s |
| 重复提交 | `deduplicated=true`，没有新建任务，ComfyUI 只出了 2 张 |
| UE 端到端（`-Phase P6`） | 19 项全部通过：提交 → 两张入库 82.3s（含出图）；审核通过 → 两张入库约 10s；规范检查 0 Error 0 Warning；已入库任务再领取返回 409 |
| 单张入库耗时 | ue_fetch < 0.1s（交换目录）；ue_autoimport 约 1–2s（导入 + metadata + P1 检查） |
| 「6 个中世纪酒馆道具」：Dify 段（deepseek-v4-flash） | 7.9s 拆出 6 个道具（Tankard / WineBottle / CandleLantern / WoodenStool / AleBarrel / HangingSign），第 1 轮校验就通过 |
| 同上：出图 | 6/6 成功，0 失败；6 张出完共 580.5s（25 步）。第 1 张 221.5s（换模型后重新加载），其余 5 张 51.6–128.4s，稳定后约 52–66s/张 |
| 同上：审核 → 进 UE | 一次通过 6 张；从点「通过」到最后一张入库 13.6s。每张 ue_fetch 约 0.03s、ue_autoimport 约 0.35s（含 metadata 和 P1 检查），其余时间是拉取间隔 |
| 同上：全流程 | 审核页显示「提交→最后一张入库 7423.3s」，其中 6828.9s 是图出完后等人审核的时间（review_wait）。**扣掉人等待，机器时间约 602s（约 10 分钟）**：Dify 7.9s + 出图 580.5s + 入库 13.6s |

> 讲指标时要区分两种时间：「机器时间」（约 10 分钟，主要花在本机 8GB 卡串行出图上）和「人等待时间」（review_wait，取决于美术什么时候去审）。审核页顶部会把两者分开显示：「提交→最后一张入库 2时4分 = 机器 9分54秒 + 等审核 1时54分 · 另有 LLM 拆解 7.5s」。
>
> 等审核的算法：各图 review_wait 区间的并集，减去出图 / 排队 / 入库步骤的区间（步骤间小于 2 秒的空隙视为连续）。边出图边审核的那段算机器时间；还没审的图按「出完 → 现在」实时累加。已知偏差：审核通过后如果 UE 的自动入库是关着的，等人打开开关的时间会算进机器时间。

## 5. 已知限制与失败案例

- **LLM Key 和 Dify 账号要手动配**：DSL 里只写了模型名，没有带插件依赖（`dependencies: []`）。导入后如果没装对应供应商，LLM 节点会标红，要在节点里重新选模型。
- **新建资产不进撤销栈**：和 P2 一样，`AssetImportTask` 新建的贴图 Ctrl+Z 删不掉，只有贴图设置那一步在事务里。要删掉一次入库的结果，直接删除 job 目录。审核页对已入库的图会拒绝「打回」，提示去 UE 里删。
- **没有右下角弹窗通知**：UE Python 没有暴露 Slate Notification。入库结果写在 Output Log（`[ArtFlow] 自动入库：…`）和 Inbox 面板的列表里。
- **吞吐受限于串行出图**：8GB 卡上每张 25 步约 40–60s，6 张约 5 分钟，`variants=2` 翻倍。批次很大时，审核页可以边出图边审。
- **LLM 质量**：拆解结果偶尔会有两个道具太像（比如两种杯子），只能靠提示词里的「彼此在外形上要有区分度」和人工打回。schema 只能保证格式，保证不了创意。
- **失败案例（已修）**：第一次写 UE 自测时，每项检查都执行了两遍。原因是规范检查里的 `ScopedSlowTask` 会推进 slate tick，自测状态机在 verify 阶段被重入。修复方法是先切阶段再发请求。后台拉取器在导入期间 `busy` 一直为真，不受这个问题影响。以后写 tick 驱动的状态机都要注意：**任何会开 SlowTask 的调用都可能让 tick 重入**。
- **租约是「尽力而为」**：编辑器在导入中途崩溃时，资产可能已经部分写入，但没有回报。租约过期后别人再导入，`replace_existing=True` 会覆盖同一目录，结果一致。

## 6. 在团队里推广的下一步

- **接入团队真实的需求来源**：Dify 的开始节点换成 Webhook 触发，接飞书 / Jira 的需求单，`review_url` 回帖到需求单下。审核页加登录，记录审核人。
- **通过后自动出模**：审核页增加「通过并出模」，approved 的概念图直接提交 P3 `/mesh`（`source_job` 已支持），走完 Blender → 入库 → 规范检查。
- **审核数据回流**：打回备注和重画次数已经在库里，可以按道具类型统计打回率，反过来改进 system prompt；被通过的 prompt 沉淀成团队的提示词库。
- **并发与多卡**：orchestrator 的队列现在是单 worker 串行。多台 GPU 机器时，改成按 worker 领取 job（和 UE 的租约同一个思路）。
- **规范前移**：需求单里可以写目标面数、贴图尺寸，LLM 拆解时一起输出，后面 P3 / P1 直接用作阈值。
