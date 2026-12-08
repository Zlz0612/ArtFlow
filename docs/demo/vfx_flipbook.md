# 演示脚本：P4 一句描述 → 场景里播放的序列帧特效（约 1 分钟）

**准备（录制前）：**

- 在 PowerShell（Windows）里运行 `.\scripts\Run-ArtFlow.ps1 -Mode Run`，确认 ComfyUI 和 orchestrator 都是 OK。
- 编辑器偏好设置 → General → Performance，**关掉「Use Less CPU when in Background」**。否则切到浏览器或录屏软件时，粒子会停住。
- 一个特效生成要 1.5–2 分钟（16 帧，实测 88–131 s）。录制时把这段剪掉，或者事先在编辑器 Python 里运行 `from artflow import selftest_p4; selftest_p4.demo()`，把三个特效都先跑好，现场只演示一个新生成。
- 打开 Tools → ArtFlow → 特效 Flipbook → Niagara，把面板停靠在视口右侧。
- 视口对准一块空地，最好是偏暗的地面（Additive 的火和光圈在暗背景上更明显）。

| 时间 | 画面 | 旁白要点 |
|---|---|---|
| 0:00–0:08 | 面板预设选 `fire`，描述写 `campfire flames`，帧数 16，点「生成特效」 | 「特效美术只选一个预设、写一句话。」 |
| 0:08–0:22 | 状态栏在排队中、生成中之间切换（剪辑加速）；旁边开 `exchange\jobs\<id>\preview.gif` 和 `drive_grid.png` | 「先用程序生成一组首尾循环的驱动帧：火焰往上走的噪声，背景纯黑。再用 SDXL 固定种子逐帧图生图，ControlNet 锁住形状，所以能循环、帧间不乱跳。」 |
| 0:22–0:35 | 导入完成：视口里火焰开始播放；面板状态栏显示「图集 4×4 · 16 帧 · 24 fps · 1024px · 首尾差 …」「规范检查：Error 0 · Warning 0」 | 「拼图集、导入、建材质实例、复制 Niagara 模板、摆预览，全部自动完成，导入后还跑了一遍规范检查。」 |
| 0:35–0:45 | 面板点「定位资产」，Content Browser 选中 T_ / MI_ / NS_；双击 MI 展示 Rows / Cols / Frames / FPS 参数 | 「行列数、帧率是从图集的 JSON 自动填进去的，不用人对。帧切换在材质里做，Niagara 只管怎么发射。」 |
| 0:45–0:53 | 双击 NS_ 打开 Niagara 编辑器，左侧 User Parameters：SpriteMaterial、SpawnRate、Lifetime…… | 「NS 是复制模板、只改 User 参数。特效美术改模板，管线不用动。」 |
| 0:53–1:00 | 镜头拉远，三个特效（火、烟、魔法光圈）并排播放；Ctrl+Z 一次，预览 Actor 消失，Ctrl+Y 回来 | 「火焰、烟雾、魔法光圈三个预设，从一句话到场景里播放，每个一两分钟，每一步耗时都有记录。」 |

**备用镜头：**

- 在 MI 上把 `UseWorldTime` 改成 1、`FPS` 改成 8，展示同一张图集换节奏。
- 打开 `flipbook.json`，展示 `frame_diff_mean`、`loop_seam_diff` 两个质量指标。

**注意：**

- 不要说「AI 生成视频」。运动是程序生成的，AI 负责画面质感。这是为 8GB 显存和循环需求做的取舍（见 vfx_flipbook.md 第 2.1 节）。
- 光圈是面向相机的精灵，不是平躺在地上的魔法阵。镜头平视拍效果最好。
