# 演示脚本：P1 资产规范检查（约 1 分钟）

**准备**（录制前）：编辑器里打开 ArtFlowDemo，在 Output Log 的 Python 模式下执行 `from artflow.validation import testdata; testdata.generate()`，重建一套「故意不合规」的测试资产。回归测试跑完后资产会处于修复过的状态，所以每次录制前都要重新生成。

| 时间 | 画面 | 旁白要点 |
|---|---|---|
| 0:00–0:08 | Content Browser 打开 `/Game/ArtFlow/Tests/Validation/NonCompliant`，点开 `T_SrgbWrong_N`，可以看到 sRGB 是勾着的 | 「这些都是故意做坏的资产：法线开了 sRGB、ORM 带 Alpha、道具没 LOD、网格直接挂母版材质。编辑器里看着都没事。」 |
| 0:08–0:20 | Tools > ArtFlow > 规范检查面板，路径填 `/Game/ArtFlow/Tests`，点「扫描」 | 「51 条规则，按交付标准分成命名、目录、贴图、网格、材质几类，阈值都写在 YAML 里，比如三角面预算按道具大小分档。」 |
| 0:20–0:30 | 滚动问题列表（红色 error、黄色 warning），点「打开报告」，在浏览器里按类别筛选 | 「HTML 报告能筛选、排序，CSV 可以直接丢给美术组长。」 |
| 0:30–0:42 | 点「全选可修复」→「修复勾选」，摘要显示修复数量，复检后 error 变少 | 「可撤销的修复全部在一个事务里。改名、删目录这类不可撤销的默认不做，要单独勾选。」 |
| 0:42–0:50 | 按 Ctrl+Z，再点「扫描」，问题全部回来 | 「一次 Ctrl+Z 全部撤回。」 |
| 0:50–1:00 | 修改 `/Game/ArtFlow` 下某张贴图的 sRGB 后保存，Message Log 弹出 ArtFlow 的验证错误 | 「保存时也会自动检查，接的是引擎的 Data Validation。」 |
