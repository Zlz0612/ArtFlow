# P7 度量：20 个道具的基准、人工基线与指标页

> 指标页（生成的，不要手改）：[metrics.md](metrics.md)；人工基线怎么计时：[baseline_howto.md](baseline_howto.md)；
> 演示脚本：[demo/metrics.md](demo/metrics.md)；简历条目逐条核对：[resume_check.md](resume_check.md)

## 1. 解决什么问题

- **谁关心**：美术组长、制作人，以及面试官。他们想知道的是「这套工具到底省了多少时间」，而不是「能跑通」。
- **原来怎么说**：
  - 工具演示里只挑最好看的一次结果，耗时一般是估算的；
  - 只算机器出图的时间，不算出了问题要重试、生成完还要人修的时间；
  - 没有人工基线，或者基线是拍脑袋的「一个道具大概 3 小时」。
- **痛点**：这样的数字经不起追问。问一句「失败了怎么算？」「人修了多久？」「基线谁做的？」就答不上来了，推广工具时也说服不了美术组长。

这一阶段要做到：用一个固定的 20 个道具的基准集，批量跑完整管线，把每一步耗时、重试次数、人工修整时间都记下来。再和作者亲手做的基线对比，生成一份能复现的指标页。数字的口径和局限写在同一页里。

## 2. 为什么这样设计

### 2.1 数据流

```
benchmarks/props_20.yaml
   │  Run-ArtFlow.ps1 -Mode Bench [-WithUE]
   ▼
orchestrator 容器：python -m app.bench run            每个道具：/concept_txt?internal=1 → /mesh（source_job）
   │  失败 / IoU 低 → 换 seed 重试（最多 2 次）          每步耗时照常写进 SQLite（和 P2–P6 同一张表）
   ▼  /exchange/bench/<run_id>/results.json（边跑边写，可 -Resume 续跑）
UE 编辑器：artflow.bench.start(run_id)                 逐个导入 → 建 MI → P1 检查 → 回报 ue_fetch / ue_import
   ▼  /exchange/bench/<run_id>/ue_import.json
orchestrator 容器：python -m app.bench export          重新拉耗时（含 ue_*）→ timings.csv；生成 / 合并 manual_fix.csv
   ▼  拷到 benchmarks/results/p7/<run_id>/（进 git）
作者：填 manual_fix.csv（人工修整）、benchmarks/baseline/timesheet.csv（人工基线）
   ▼  Run-ArtFlow.ps1 -Mode Report
benchmarks/report.py → docs/metrics.md + docs/img/metrics_*.png + <run>/summary.json
```

### 2.2 关键取舍

| 决定 | 备选 | 理由 |
|---|---|---|
| 按**几何难度**分档（凸形 / 有凹陷 / 有开孔） | 按题材分（武器、家具、植物） | 管线的难点在几何：开孔决定了碰撞要不要凸分解、IoU 会不会掉、UV 有多碎。按题材分，各档难度会混在一起 |
| **一个道具做完再做下一个** | 先批量出 20 张概念图，再批量出模 | 要测的是「单资产从概念到引擎」。批量模式换模型次数少，数字更好看，但那是吞吐量，不是单资产耗时。两种口径不能混用 |
| **失败的尝试也计入机器时间** | 只算最后一次成功的 | 重试花掉的 GPU 时间是真实成本。只算成功那次等于把失败藏起来了 |
| 重试条件 = 任务失败 **或** 投影 IoU < 0.4 | 只看任务成功与否 | 任务「成功」但模型和概念图对不上（IoU 低）时，贴图投影会错位，美术拿到也要重做。这是唯一能自动判断的「质量不合格」。**实测发现它对细长物体会误判**，见第 4 节失败案例 2 |
| 冷启动的道具**单列**，不进均值 | 混进均值 | 服务闲置很久后，第一次加载模型要从磁盘冷读（实测 209 s，热启动 22–28 s）。这是每天一次的成本，平摊进每个道具会夸大单资产耗时；但也不能删掉不提，所以单独列出 |
| 人工修整用 **CSV**，跑完自动预填 | 网页录入页写 SQLite | CSV 进 git、能 diff、Excel 直接打开；重跑 export 只补缺的行，不覆盖已填内容。一次基准只有 20 行，用不着网页 |
| 基线没测时**用估计值并显式标注** | 没有基线就不出对比 | 指标页要能先生成出来给人看，但估计值必须在页面顶部、表格、图上（斜线纹理 + 文字）都标出来，不能只靠颜色区分 |
| 概念图走 `/concept_txt?internal=1` | 复用 P6 的批次接口；用 `/smoke/comfyui` | 批次接口要过审核，不符合「单资产」；smoke 接口的耗时记录不完整。`internal` 的任务 review 标为 `internal`，永远不进任何待导入队列，不会被 UE 的收件箱或后台拉取器误导入 |
| report.py 在**容器里**跑，只读仓库里的文件 | 直接查 SQLite | 结果文件都在 git 里，任何人 clone 下来就能重新生成同一份报告；SQLite 在 Docker 卷里，换台机器就没了 |

### 2.3 指标口径

- **机器时间** = 服务端每一步（不含排队）+ UE 取回和导入（含建 MI、P1 检查），**包括失败的尝试**。
- **管线合计** = 机器时间 + 人工修整。人工修整没填齐时标「＊下限」。
- **节省** = 1 − 管线合计 / 人工基线。
- **一次通过率**：第一次尝试就成功的道具数 / 总数。
- 管线里人要动手的部分（提交任务、看结果）只有几秒，算进人工修整时间里，不单列。

## 3. 用法

PowerShell（Windows），服务已经 `-Mode Run`，UE 编辑器打开 ArtFlowDemo：

```powershell
.\scripts\Run-ArtFlow.ps1 -Mode Bench -WithUE
```

其他用法：

- 只跑一部分：`-Tier simple` / `-Only s01,c02`。
- 中断后续跑：`-RunId <同一个 ID> -Resume`。已经成功的道具会跳过。
- 服务端跑完了，再单独补 UE 导入：`-SkipRun -WithUE -RunId <ID>`。
- WSL bash 下用 `scripts/run.sh bench [RUN_ID] [--tier ...]`（只跑服务端，UE 导入要用 PowerShell 版）。

跑完以后：

1. 在 UE 里逐个看 `/Game/ArtFlow/Generated/<日期>/<job_id>/` 下的道具，修到能直接摆进关卡。每个道具在 `benchmarks/results/p7/<RunId>/manual_fix.csv` 里填三列：
   - `manual_fix_min`：修了几分钟（只看不改就填 0）；
   - `usable`：y / n（n 表示修不好，要重做）；
   - `fixed_what`：改了什么。
2. （可选，强烈建议）按 [baseline_howto.md](baseline_howto.md) 手做 2–3 个道具计时，填 `benchmarks/baseline/timesheet.csv`。
3. 生成指标页：

   ```powershell
   .\scripts\Run-ArtFlow.ps1 -Mode Report
   ```

   默认取最新一轮正式基准（名字带 smoke 的轮次不算）；`-RunId` 可以指定某一轮。

## 4. 实测结果与失败案例（2026-12-08，office：RTX 2080 SUPER 8 GB，low 档）

完整数据和图在 [metrics.md](metrics.md)。要点如下：

- **19 / 20 跑通**，18 个一次通过，一共重试 3 次。跑通的 19 个导入 UE 后，P1 规范检查全部是 0 Error / 0 Warning。
- **单个道具的机器时间**（概念图 → 引擎里可摆放）：
  - 中位数 89 s（1.49 分钟），最长 156 s。
  - 按档位的中位数：简单 1.60、中等 1.38、复杂 1.70 分钟。
- **时间花在哪**（跑通的 19 个，取中位数）：
  - 概念图出图 31 s
  - meshgen 模型加载 23 s
  - 出模（抠图 + 生成 + 后处理）12 s
  - Blender 14 s
  - UE 导入只要 1.3–1.9 s

  GPU 相关的步骤合计占 76%。8 GB 卡每次出模都要重新加载模型，这 23 s 换成常驻显存就能省掉。
- **Blender 的长尾在凸分解**：CartWheel 用 CoACD 拆 8 块凸包花了 61 s，是简单道具的 4 倍。
- **失败案例 1：板条椅（c01 SlatChair）是系统性失败。** 3 个 seed 的投影 IoU 分别是 0.394 / 0.392 / 0.389，几乎一样。
  - 问题不在随机性：镂空靠背在概念图里是「看得见背后」的，形体模型补成了实心面，轮廓就对不上了。
  - 换 seed 重试白白多花了 165 s。
  - 改进方向：IoU 连续两次几乎不变时，提前停止重试并标「需要人工」；或者对镂空类道具换用多视图出模。
- **失败案例 2：IoU 判反了（c06 StreetLamp）。**
  - 第一次 IoU 只有 0.08，被判失败。但那张概念图其实是完整、干净的白底路灯，出的模型尺寸也正常（0.55 × 0.55 × 2.5 m）。灯杆很细，在投影里只占几个像素，稍微错位 IoU 就塌了。
  - 换 seed 后 IoU 0.47，「通过」了。但这次的概念图是黑底，灯杆下半截出了画面：模型是一盏不完整的路灯被拉伸到 2.5 m 高（宽 2.2 m）。
  - 也就是说，**对细长物体，IoU 会把好结果判成失败，把坏结果判成通过**。这个道具在人工修整表里大概率要标 `usable=n`。
  - 改进方向：
    1. 背景不是白色、或者主体碰到画面边缘时直接判失败（这两条在概念图上就能便宜地检查）；
    2. 细长物体改用轮廓距离（Chamfer / 边界 F-score），不用面积 IoU。
  - c01 SlatChair 的低 IoU 可能也有同样的问题，需要作者在 UE 里看一眼再下结论。
- **冷启动**：冒烟轮 `p7_smoke_s02` 里，meshgen 模型加载用了 209 s（平时 22–28 s）。meshgen 闲置约 10 小时，权重已经不在 WSL2 的页缓存里。正式这一轮开始前已经预热过，均值里不含冷启动。
- **我自己犯的错：基准参数违反了 P1 预算。** 第一轮里：
  - OilLantern、TavernStool 的最长边 ≤ 60 cm，按 P1 归为小件（≤ 3000 面），我却写了 5000 面；
  - CartWheel、Bookshelf、WeaponRack 的凸包写了 10–12 块，超过 P1 上限 8 块。

  结果是导入后的检查报了 2 个 Error 和 3 个 Warning，正好说明导入后自动跑 P1 是有用的。改正 yaml 后重跑了这 5 个，作废的结果留在 `results.json` 的 `superseded` 里。
- **续跑 bug（已修）**：用 `-Resume -Only` 重跑几个道具时，第一版把没选中的失败道具（c01）的记录也删了。c01 已从 orchestrator 里的 6 个任务重建（`reconstructed` 字段写明了来源）；修复见 `bench.carry_over`，有回归测试。

**其他限制：**

- **IoU 只是代理指标**：它只比较轮廓，不看造型细节。IoU 高、但美术觉得难看的情况，只能靠 `usable` 列反映。
- **质量判断依赖作者一个人**：人工修整时间和 `usable` 都是作者自己填的，主观。
- **基线偏差**：见 [baseline_howto.md](baseline_howto.md) 第 4 节。
- **单机、单次**：没有跑多轮取方差，也没有在 16 GB 的 home 机器上跑（见第 5 节）。
- **只测静态道具**：不覆盖角色、骨骼网格和特效。

## 5. 如果在团队里推广

1. **每个生成结果都带 `manual_fix_s` 和「是否采用」**：在 UE 收件箱面板上加一个「我修了 N 分钟 / 不能用」的按钮，直接写进 SQLite。这样不需要专门跑基准，日常使用的数据就能汇总出采用率和修整时间。
2. **多机多档对比**：同一个 props_20 在 8 GB / 16 GB / 远程服务器上各跑一轮。报告按 machine 分组，给出「换显卡能省多少」的依据，用来做采购决策。
3. **回归基准**：换模型版本（例如 Hunyuan3D 2.1、Flux）前后各跑一轮，指标页对比一次通过率和机器时间，防止换了模型反而变差。
4. **基线由专职美术做**：请 2–3 位美术各做 2 个道具，取中位数，比作者自己做的更有说服力。
