# 演示脚本：P2 概念图 / 无缝贴图（约 1 分钟）

**准备（录制前）**：
- `.\scripts\Run-ArtFlow.ps1 -Mode Run`。服务启动后，先在面板里随便跑一张贴图把模型加载进显存，否则第一张图会多花几十秒。
- `E:\ArtFlow\refs\` 放 1–2 张风格参考图（手绘风最明显）。
- 关卡里用 BasicShapes 拼一个白模，比如石灯笼：立方体底座 + 圆柱 + 球。
- Tools → ArtFlow → 概念图 / 贴图生成，打开面板，停靠在视口右侧。

| 时间 | 画面 | 旁白要点 |
|---|---|---|
| 0:00–0:08 | 视口里是白模，框选三个网格，调一下视角 | 「原画拿到的通常是这种白模，要对着透视重新画。」 |
| 0:08–0:18 | 面板填描述 `stylized stone lantern with a glowing orb, painterly`，风格选一张 refs 图，点「截图并生成概念图」 | 「点一下，UE 用 SceneCapture 截出这个视角的深度和线稿，连同风格参考一起交给 ComfyUI。」 |
| 0:18–0:28 | 状态栏依次显示 截图中 → 排队中 → 生成中；拖动视口、点别的资产，编辑器不卡 | 「请求都在后台线程，编辑器照常用。生成在 Docker 里的 ComfyUI 上跑，这张卡只有 8 GB。」 |
| 0:28–0:38 | 完成后预览框出图；Content Browser 自动跳到 `Generated/<日期>/<job_id>`；打开贴图，Details 里展开 Asset Metadata，显示 Prompt / Seed / Workflow / JobId | 「大约 50 秒。形体和透视跟白模一致。prompt、seed、工作流都写进了 metadata，随时能复现。」 |
| 0:38–0:50 | 描述改成 `mossy cobblestone`，资产名填 `Cobble`，点「生成无缝贴图」；完成后出现 `T_Cobble_D / _N / _ORM` 和 `MI_Cobble`，把 MI 拖到一个平面上，把 UV 平铺调到 4 | 「贴图模式把模型的卷积改成环形填充，出来的图本身就是无缝的。法线、粗糙度、AO 从颜色图推导，直接按母版建好材质实例。」 |
| 0:50–1:00 | 面板历史列表显示每步耗时；状态栏显示「规范检查：Error 0 · Warning 0」 | 「每一步耗时都记在 orchestrator 里，导入后自动跑上一阶段的规范检查，进库就合规。」 |

**备用镜头**：
- 生成时打开 `http://127.0.0.1:8765/jobs`，展示 job 的步骤耗时 JSON。
- 打开 `E:\ArtFlow\exchange\jobs\<id>\manifest.json`。

**注意**：
- 不要演示 Ctrl+Z 撤销导入。导入本身不进事务，只能撤销贴图设置和 MI，讲不清楚反而减分。
- 面试官问到时，按 concept_texture.md 第 5 节如实回答。
