# P1 资产规范检查（validation）

> 代码：`ue/ArtFlowDemo/Plugins/ArtFlow/Content/Python/artflow/validation/`
> 配置（三层，后者覆盖前者）：内置默认 `validation/config/default_rules.yaml` → 项目设置 `Config/ArtFlow/validation.yaml`（可选，TA 维护并提交；或环境变量 `ARTFLOW_VALIDATION_CONFIG`）→ 个人设置 `Saved/ArtFlow/Settings/validation.user.yaml`（「规则设置」面板生成，只在本机生效，不提交；或环境变量 `ARTFLOW_VALIDATION_USER_CONFIG`）
> 面板：规范检查 `/ArtFlow/UI/EUW_ArtFlow_Validator`、规则设置 `/ArtFlow/UI/EUW_ArtFlow_Rules`，菜单 **Tools > ArtFlow**

## 1. 解决美术的什么问题

- **谁在痛**：模型 / 贴图 / 材质美术交付资产，TA 和程序在后面兜底。
- **原来怎么做**：交付规范写在 Confluence 上，靠人记、靠 TA 抽查。常见的问题有这些：
  - 法线贴图开着 sRGB；ORM 贴图带了一个没用的 Alpha 通道，体积翻倍。
  - 道具三角面超预算、没有 LOD、碰撞直接用复杂碰撞。
  - 网格直接挂母版材质，Roughness 被调到 3。
  - 改名留下一堆 Redirector，个人目录的资产被正式资产引用。
- **痛在哪**：这些问题大多「编辑器里看着没事」，要到打包、真机或性能分析时才暴露。那时已经过去几周，返工成本最高。AI 生成资产（P2–P4）上量之后，人工抽查完全跟不上。
- **这个模块做的事**：
  - 51 条规则，扫描目录或选中资产，输出 HTML + CSV 报告。
  - 24 条规则能一键修复：19 条可撤销（包在一个事务里，Ctrl+Z 一次撤回），5 条不可撤销（默认不执行）。
  - 保存 `/Game/ArtFlow` 下的资产时自动检查（接入 Data Validation）。
  - P3 / P4 的自动导入流程完成后，也会直接调用 `validation.scan()` 做门禁。

## 2. 为什么这样设计

| 决策 | 备选 | 取舍 |
|---|---|---|
| 规则用 Python `@rule` 装饰器注册，check 是生成器，fixer 单独挂 | 每条规则一个类；或写成 UE 自带 Data Validation 的 C++ Validator | 一个函数就是一条规则，新增规则成本最低。规则表（id / 类别 / 严重度 / 修复方式）可以从注册表直接导出成文档。C++ 要编译，TA 改不动。 |
| 阈值全部放 YAML，项目覆盖文件深度合并 | 写死在代码里；用 UE DeveloperSettings | 三角面预算按资产档位分（prop_small / medium / large / hero / environment），贴图上限按用途分（默认 / hero / vfx / ui）。不同项目、不同平台要能只改一个文件。YAML 能评审、能 diff。PyYAML 已经 vendor 进插件，不往引擎的 Python 里 pip。 |
| 修复分三类：`undoable` / `irreversible` / 无 | 所有修复都直接做 | 改属性、改 LOD、建 MI 这类修复包在一个 `ScopedEditorTransaction` 里，能撤销。重命名、删空目录、修 Redirector 会改磁盘上的包，事务撤不回来，所以默认跳过，要显式勾选「允许不可撤销修复」才执行，并且会写操作日志 `Saved/ArtFlow/FixLogs/irreversible_<时间>.json`。 |
| 纯逻辑（配置 / 分类 / 注册 / 报告）和 `unreal` 解耦 | 全部写在编辑器脚本里 | 纯逻辑在 Docker 里用 `unittest` 跑（Smoke 的一部分）。规则在真实资产上的行为，用编辑器内的回归测试覆盖。 |
| 回归测试自己生成「故意不合规」资产，每个资产在 metadata 里写预期命中的规则 | 手工准备一套测试资产提交到仓库 | 生成脚本就是规则的「可执行说明书」。断言是「预期集合 == 实际集合」：漏检和误报都会失败，加规则时必须同时加用例。 |
| Data Validation：Python 子类化 `EditorValidatorBase`，运行时注册 | C++ Validator | 不用编译。只跑 `on_save=True` 的规则：材质编译统计、引用链遍历这些慢规则不在保存时跑；目录也只限 `/Game/ArtFlow`，不影响美术日常保存的手感。 |
| 面板：EUW 只放按名字约定的控件，逻辑都在 `artflow/ui.py` | 在蓝图里写逻辑 | UI 薄，可以随时重建。布局写在 `artflow/ui_build.py`，用 UMGToolSet 一键重建（见 [ui_panels.md](ui_panels.md)）。 |
| 个人设置：独立的「规则设置」面板，写 `Saved/` 下的个人文件，只存与项目默认不同的项 | 让美术直接改 YAML；用 UE 的 Editor Preferences / DeveloperSettings；个人设置也提交 | 美术不该碰 YAML 缩进和点路径。面板只暴露 24 个常用阈值（中文名 + 单位 + 输入校验：整数、范围、2 的幂、上下限不能颠倒），非法输入不能保存。只存差异，所以 TA 之后改了项目默认，没被个人改过的项会自动跟上。放 `Saved/` 天然不进版本控制，个人放宽不会影响别人；扫描摘要会提示「正在使用你的个人规则设置」，避免「我这里查出来和你不一样」说不清。DeveloperSettings 要写 C++，而且是 ini，同样不直观。 |
| 锁定规则（5 条）：个人设置不能关、不能降级 | 全部可配 | 丢失引用、非 2 的幂、sRGB 错误、Nanite + 半透明、采样器超限这几条一旦放过就会在打包或运行时出错，不是「风格偏好」。锁定在规则代码里声明（`@rule(..., locked="原因")`），引擎计算严重度时直接忽略配置，面板上显示为灰色并在提示里写原因。项目设置也改不了，真要改得改代码、走评审。 |
| 设置面板的数据模型（`validation/settings.py`）不依赖 `unreal` | 逻辑写在 UI 回调里 | 校验、差异计算、写文件都在纯 Python 里，有 12 个单元测试；UI 只负责把模型画出来。 |

### 规则清单（51 条：error 25 / warning 21 / info 5；锁定 5；可撤销修复 19、不可撤销修复 5）

阈值见 `default_rules.yaml`。`rules:` 段可以按 id 关闭规则或改严重度，例如 `rules: {TEX-011: {enabled: false}, MESH-013: {severity: error}}`。🔒 表示锁定规则：任何配置都不能关闭或改严重度。

| ID | 类别 | 严重度 | 检查内容 | 适用 | 自动修复 | 保存时检查 |
|---|---|---|---|---|---|---|
| NAME-001 | naming | error | 前缀与资产类型一致 | * | 不可撤销 | 是 |
| NAME-002 | naming | warning | 贴图后缀与用途一致 | Texture2D | — | 是 |
| NAME-003 | naming | error | 名称只含 [A-Za-z0-9_] | * | 不可撤销 | 是 |
| NAME-004 | naming | warning | 不是默认 / 临时名 | * | — | 是 |
| NAME-005 | naming | error | 名称与路径长度 | * | — | 是 |
| NAME-006 | naming | warning | 不带版本 / 状态后缀 | * | — | 是 |
| DIR-001 | directory | warning | 资产位于允许的根目录下 | * | — | 是 |
| DIR-002 | directory | warning | 没有遗留的 Redirector | ObjectRedirector | 不可撤销 | 是 |
| DIR-003 | directory | info | 没有空文件夹 | __folder__ | 不可撤销 | 是 |
| DIR-004 | directory | error | 正式资产不引用 Developers 目录 | * | — | 是 |
| DIR-005 | directory | error | 目录名只含 [A-Za-z0-9_] | __folder__ | — | 是 |
| GEN-001 | general | error | 没有丢失的硬引用 🔒 | * | — | 是 |
| GEN-002 | general | warning | Generated 资产带齐 metadata | * | — | 是 |
| GEN-003 | general | info | 导入源文件仍可找到 | Texture2D, StaticMesh, SkeletalMesh, AnimSequence | — | 是 |
| TEX-001 | texture | error | 尺寸为 2 的幂 🔒 | Texture2D | — | 是 |
| TEX-002 | texture | error | 尺寸不超过分档上限 | Texture2D | 可撤销 | 是 |
| TEX-003 | texture | error | sRGB 与用途一致 🔒 | Texture2D | 可撤销 | 是 |
| TEX-004 | texture | error | 压缩格式与用途一致 | Texture2D | 可撤销 | 是 |
| TEX-005 | texture | error | 法线贴图绿通道约定（DirectX / OpenGL） | Texture2D | 可撤销 | 是 |
| TEX-006 | texture | warning | Texture Group 与用途一致 | Texture2D | 可撤销 | 是 |
| TEX-007 | texture | warning | Mip 设置与用途一致 | Texture2D | 可撤销 | 是 |
| TEX-008 | texture | warning | 数据贴图没有多余的 Alpha | Texture2D | 可撤销 | 是 |
| TEX-009 | texture | warning | 3D 贴图允许流送 | Texture2D | 可撤销 | 是 |
| TEX-010 | texture | info | 虚拟纹理设置与项目一致 | Texture2D | 可撤销 | 是 |
| TEX-011 | texture | info | 没有孤立贴图 | Texture2D | — | 否 |
| MESH-001 | mesh | error | LOD0 三角面数不超过档位预算 | StaticMesh | — | 是 |
| MESH-002 | mesh | error | 非 Nanite 网格 LOD 数量足够 | StaticMesh | 可撤销 | 是 |
| MESH-003 | mesh | warning | LOD 面数逐级递减 | StaticMesh | — | 是 |
| MESH-004 | mesh | warning | LOD Screen Size 逐级递减 | StaticMesh | 可撤销 | 是 |
| MESH-005 | mesh | error | 有简单碰撞且不用复杂碰撞代替 | StaticMesh | 可撤销 | 是 |
| MESH-006 | mesh | warning | 简单碰撞凸包数量不过多 | StaticMesh | — | 是 |
| MESH-007 | mesh | error | 存在 UV0 | StaticMesh | — | 是 |
| MESH-008 | mesh | error | 光照贴图 UV 有效（静态光照项目） | StaticMesh | 可撤销 | 是 |
| MESH-009 | mesh | warning | 光照贴图分辨率合理 | StaticMesh | 可撤销 | 是 |
| MESH-010 | mesh | info | UV 通道数不过多 | StaticMesh | 不可撤销 | 是 |
| MESH-011 | mesh | warning | 高面数不透明网格开启 Nanite | StaticMesh | 可撤销 | 是 |
| MESH-012 | mesh | error | Nanite 网格不使用半透明材质 🔒 | StaticMesh | — | 是 |
| MESH-013 | mesh | warning | Pivot 在底部中心 | StaticMesh | — | 是 |
| MESH-014 | mesh | error | 尺度合理（抓单位错误） | StaticMesh | — | 是 |
| MESH-015 | mesh | warning | 材质槽数量不过多 | StaticMesh | — | 是 |
| MESH-016 | mesh | error | 材质槽没有空槽或默认材质 | StaticMesh | — | 是 |
| MESH-017 | mesh | warning | 使用 MikkTSpace 切线 | StaticMesh | 可撤销 | 是 |
| MAT-001 | material | error | 网格材质槽使用材质实例 | StaticMesh | 可撤销 | 是 |
| MAT-002 | material | error | 实例的根母版在批准列表里 | MaterialInstanceConstant | — | 是 |
| MAT-003 | material | warning | 实例继承深度不过深 | MaterialInstanceConstant | — | 是 |
| MAT-004 | material | error | 标量参数在合理范围内 | MaterialInstanceConstant | 可撤销 | 是 |
| MAT-005 | material | error | 贴图参数与贴图用途匹配 | MaterialInstanceConstant | — | 是 |
| MAT-006 | material | warning | 像素着色器指令数不超预算 | Material | — | 否 |
| MAT-007 | material | error | 采样器数量不超上限 🔒 | Material | — | 否 |
| MAT-008 | material | warning | 半透明母版只放在 VFX 目录 | Material | — | 是 |
| MAT-009 | material | error | 母版 Usage 标记齐全 | Material | 可撤销 | 否 |

几个「为什么这样判」的说明：
- **网格档位（MESH-001 / 013 / 014）**：依次按这些来源决定档位：
  1. metadata `ArtFlow.AssetClass`
  2. 路径关键字
  3. 包围盒尺寸
  4. 默认值

  报告里会写明档位来自哪一种来源。
- **贴图用途**：UI 路径优先，然后看后缀（`_N` / `_N_GL` / `_ORM` …），再看是否在 VFX 路径下。用途决定 sRGB、压缩格式、Texture Group 和 Mip 的期望值。
- **TEX-010 虚拟纹理**：跟随项目 `r.VirtualTextures`。项目没开 VT 时，贴图开了 VT 就报问题；开了 VT 时，大于 `vt_min_size` 的贴图没开 VT 就报问题。
- **MAT-009 Usage**：沿「母版 ← MI ← 网格 / Niagara」的引用链，反推需要哪些 Usage 标记。缺标记时，编辑器里会现编 shader 所以看不出问题，cook 后就会显示默认材质。

## 3. 用法

**面板**（Tools > ArtFlow > 规范检查面板）：
1. 「用当前目录」，或者直接输入路径（多个路径用 `;` 分隔）。
2. 点「扫描」：每行带 ERROR / WARN / INFO 徽标，状态条按最高严重度变色，同时生成报告。
3. 勾选要修复的问题，或点「全选可修复」。
4. 点「修复勾选」：修复后自动复检，Ctrl+Z 撤销。

**规则设置（个人）**（规范检查面板上的「规则设置」按钮，或 Tools > ArtFlow > 规则设置（个人））：
1. 顶部可以按编号 / 名称搜索、按类别筛选、只看改过的规则。
2. 每条规则一行：勾选框开关、下拉框改严重度（错误 / 警告 / 提示）、「恢复默认」。规则下面缩进的是它的阈值，改完按回车或切走焦点生效。
3. 改过的项显示为橙色，旁边写「项目默认 X」；输入不合法时显示红色原因，此时不能保存。
4. 「保存」写个人设置文件，下次扫描生效；「放弃修改」回到上次保存；「全部恢复默认」后保存会删除个人设置文件；「打开设置文件夹」打开 `Saved/ArtFlow/Settings/`。
5. 锁定规则显示为灰色、控件不可用，鼠标悬停能看到锁定原因。

**Python**（编辑器 Output Log 的 Python 模式，或 `scripts/ue_exec.py`）：

```python
from artflow import validation as v
out = v.scan_and_report(["/Game/ArtFlow"], open_report=True)    # 扫描并生成 HTML / CSV / JSON 报告
v.fix_last(dry_run=True)                                         # 先看会改什么
v.fix_last(dry_run=False)                                        # 执行可撤销修复（一个事务）
v.fix_last(dry_run=False, allow_irreversible=True)               # 连同重命名 / 删空目录 / 修 Redirector
```

报告位置：`Saved/ArtFlow/Reports/validation_<时间>.html|csv|json`。

**回归测试**：Tools > ArtFlow > 规范检查回归测试，或者在 PowerShell（Windows）里执行：

```powershell
.\scripts\Run-ArtFlow.ps1 -Mode UETest
```

测试流程如下：
1. 重建测试资产：`/Game/ArtFlow/Tests/Validation`、`/Game/ArtFlowTests_Stray`、`/Game/Developers/ArtFlowTests`。
2. 检出，与清单对比（漏检 / 误报）。
3. 执行可撤销修复。
4. 复检，可撤销修复应已全部消失。
5. 撤销。
6. 复检，问题应全部回来。
7. 执行不可撤销修复。
8. 复检。

结果写到 `Saved/ArtFlow/validation_selftest.json`。测试资产在 `.gitignore` 里，不进仓库。

**保存时检查**：插件启动时自动注册 Validator。保存 `/Game/ArtFlow` 下的资产时，error 会让保存时的验证失败（Message Log 里能看到），warning 只提示。需要在 Editor Preferences 里确认 **Validate Assets On Save** 已开启（Data Validation 插件的默认设置）。

## 4. 实测结果

2026-12-07，UE 5.8 编辑器内（RTX 2080 SUPER 8GB），执行 `Run-ArtFlow.ps1 -Mode UETest`。原始结果在 `Saved/ArtFlow/validation_selftest.json`。

| 项 | 结果 |
|---|---|
| 测试资产 | 79 个资产 + 2 个目录用例，预置 73 个问题，覆盖 49 / 51 条规则（未覆盖的 2 条见第 5 节） |
| 检出 | 73 / 73，**漏检 0，误报 0**，规则运行异常 0 |
| 可撤销修复 | 尝试 24 项，执行 23 项，失败 0；1 项（Interchange 导入的贴图）被正确识别为不可撤销并跳过 |
| 修复后复检 | 已修复的问题 **0 个残留**，没有引入新问题。剩余 16 个 error：13 个来自不提供自动修复的规则，需要人工处理（例如面数超预算、尺寸非 2 的幂、丢失引用）；3 个属于不可撤销修复（重命名） |
| Ctrl+Z | 一次撤销后，22 / 22 个被修复的问题键全部恢复（23 项修复里有两项是同一 MI 上的两个参数） |
| 不可撤销修复 | 6 项（重命名 3、删空目录 1、删多余 UV 通道 1、Interchange 贴图 1）全部成功，复检残留 0，并写了操作日志 |
| 扫描耗时 | 79 个资产 / 13 个目录，0.06 s（不含首次加载资产的时间） |
| 回归测试总耗时 | 约 43 s，大部分时间花在导入贴图、构建网格和编译材质上 |
| 保存时检查 | `is_asset_valid(..., SAVE)`：不合规贴图返回 INVALID 并列出 TEX-003 / TEX-004，合规贴图返回 VALID |
| 面板 | 在编辑器里打开、绑定、扫描、列出 67 行、全选可修复（23 项），全部正常 |
| 规则设置面板 | 打开后 51 条规则 / 81 行。改阈值（输入「2,000」规范成 2000）、非法输入（1000 不是 2 的幂）标红并拒绝保存、关规则、降严重度、锁定规则改不动，保存后个人文件只有 4 项差异。用 `/Game/ArtFlow/Tests` 对比：有个人设置时 TEX-011 0 条、TEX-002 为 warning、小道具预算 2000，摘要带「正在使用你的个人规则设置」；全部恢复默认并保存后文件被删除，TEX-011 回到 17 条、TEX-002 回到 error、预算回到 3000。测试通过直接调用面板的事件处理函数完成，没有模拟键鼠 |
| 回归测试与个人设置隔离 | 回归测试只读内置默认 + 项目设置。放一个关掉 TEX-011 的个人设置文件再跑，四步全部通过 |

**这些数字不能直接写进简历**：它们说明规则引擎在测试集上是正确的，不是效率数据。耗时对比在 P7 用 20 个真实道具测。

## 5. 已知限制与失败案例

- **Interchange 导入的贴图不能撤销**（实测发现）：UE 5.8 默认用 Interchange 导入贴图，导入出来的对象没有 `RF_Transactional`，改它的属性时事务里什么都记不下，Ctrl+Z 无效；编辑器自己的 Details 面板也一样。用旧版 `TextureFactory` 导入的贴图或新建的资产没有这个问题。处理方式：修复前用 `Modify()` 的返回值判断对象有没有被记进事务；没被记进的话，这一项修复就改按「不可撤销」处理（默认跳过并说明原因），不冒充可撤销。回归测试里专门有一张 Interchange 贴图来验证这个判断。
- **删除 UV 通道（MESH-010）归为不可撤销**：它改的是 MeshDescription，实测 Ctrl+Z 恢复不了。
- **MESH-007（缺少 UV0）没有测试用例**：引擎构建网格时总会保留至少一个 UV 通道，在编辑器里造不出没有 UV 的网格。「有通道但 UV 全是 0」这种情况 Python 读不到 UV 值，也查不出来。
- **材质编译失败的检测**：采样器超过 16 个时着色器直接编译失败，`get_statistics` 返回指令数 0、采样器数 -1。MAT-007 发现这种情况后，改为静态统计材质图里贴图采样节点用到的不同贴图数（使用共享采样器的节点不计），并报告「编译失败：采样器超限」。不是采样器导致的编译失败也会单独报出来。
- **参数是 float32**：0.01 存进去读回来是 0.0099999998，范围比较时带了相对误差容限，否则修复后复检会把它当成又越界了。
- **注册表依赖要等保存后才更新**：重命名在内存里修好了引用，但资产注册表里的依赖关系要等引用方保存后才更新。没保存之前，GEN-001（丢失引用）和 TEX-011（孤立贴图）会误报。所以回归测试在重命名后会把引用方重存一次。
- **面板卡死过一次，没能复现**（2026-12-07）：同一个编辑器会话里先跑了两遍回归测试，期间 Slate 触发过一次 ensure（`SWidget.cpp:815`，控件可见性失效检查）；之后打开面板、扫描、填好 67 行时编辑器失去响应，也没有留下崩溃报告。重启后分步排查：只开面板、写路径框、英文 5 行、中文 5 行、真实扫描 71 行、全选，再把上次的脚本原样在同一帧里跑一遍，最后先跑完整回归测试再开面板，以上都没有卡死。字体、输入法、动态生成列表行这几个因素都已排除。如果再出现，需要保留现场，用 Visual Studio 附加到进程看主线程调用栈。
- **面板打开时重新编译 EUW 会导致崩溃**（2026-12-07 实测）：规则设置面板开着的时候，通过 MCP 改了 `EUW_ArtFlow_Rules` 并编译保存，随后再次打开面板，编辑器在 Python 调用里访问空指针崩溃（`EXCEPTION_ACCESS_VIOLATION`，调用栈 CoreUObject ← PythonScriptPlugin）。原因是编译时旧的控件实例被重新实例化，再次打开时访问到了失效对象。美术正常使用不会编译面板资产，这只影响开发；改面板资产前先关掉对应标签页。
- **编辑器 UMG 默认 24 号字**：面板静态控件的字号由 `artflow/ui_build.py` 写进资产；`artflow/ui_style.py` 只把仍是默认 24 号的动态控件改成 10 号。下拉框（ComboBoxString）的字体和配色只在构建时生效，动态生成的下拉框必须先调 `ui_style.style_combo` 再加入控件树；面板里静态的下拉框样式写在资产里。
- **验收要在开着的编辑器里跑**：无头命令行（`-run=pythonscript -NullRHI`）下不能生成 LOD、读不到 Alpha 通道和材质统计、也不能撤销。
- **DIR-002 Redirector 用例不一定能构造出来**：UE5 重命名时，只要引用方都能加载，就会就地修好引用并删掉 Redirector。回归测试会如实检查引擎有没有留下 Redirector；没留下时把这个用例记为跳过（写在结果的 `notes` 里），不硬造。
- **Python 没有 Fixup Redirectors 接口**：DIR-002 的修复是手工实现的，先加载并重存所有引用方，再删除 Redirector。被锁定或签出失败的包会导致修复失败，并在结果里报告。
- **不可撤销修复**：重命名和删目录改的是磁盘上的包，Ctrl+Z 撤不回来。这类修复默认关闭，执行时会写操作日志。
- **MAT-001 修复会新建 MI**：撤销只会还原网格的材质槽，新建出来的 MI 资产会留下（之后 TEX-011 / 孤立检查可能会扫到它）。
- **MESH-001 是检查，不自动减面**：自动减面会改变美术的拓扑，交给 P3 的 Blender 管线或美术自己处理。
- **MAT-006 / 007 依赖材质编译**：首次扫描时 shader 还没编完，可能读到 0。这两条不在保存时跑。
- **EUW 由 MCP 创建**：资产类型是「父类为 EditorUtilityWidget 的 Widget Blueprint」，不是 Content Browser 右键新建的 EUW，所以右键菜单里没有「Run Editor Utility Widget」，要从 Tools 菜单打开。重建用 `artflow.ui_build.build_all()`，控件名见各面板脚本顶部的说明。

## 6. 在团队里推广的下一步

1. **CI 门禁**：用 `UnrealEditor-Cmd -run=pythonscript` 在提交前或夜间扫描变更资产，把 CSV 推到 IM 群。需要 GPU 的规则（LOD、材质统计）放在带显卡的构建机上跑。
2. **规则分级上线**：新规则先以 info 上线一周，观察误报率，再升级到 warning / error。YAML 里只需要改 `severity`。
3. **豁免机制**：用资产 metadata `ArtFlow.Waive=<规则 id>` 加上理由和审批人，报告里单独列出所有豁免项。
4. **度量**：按周统计各规则的命中数和修复率，找出最常犯的问题，反过来改模板资产和美术培训内容。
5. **和 DCC 前移**：把命名、面数、UV 这些规则同步到 Blender / Maya 的导出插件里，在导出前就拦住问题。
