# P5 Agent：10 条可现场演示的指令

每条指令包括：说给 Claude Code 的原话、预期的工具调用序列，以及 2026-12-08 通过 Unreal MCP 实测的结果。

- 环境：UE 5.8.4，关卡 `/Game/Map/MainMap`（有 Floor 和 Cube_Test），orchestrator 档位 low，RTX 2080 SUPER 8 GB。
- 下文省略工具前缀：`Q.` = `artflow.toolsets.query.ArtFlowQueryTools`，`A.` = `...assets.ArtFlowAssetTools`，`S.` = `...scene.ArtFlowSceneTools`，`G.` = `...generate.ArtFlowGenerateTools`，`J.` = `...jobs.ArtFlowJobTools`。
- 演示前先运行 `demo_data.build()` 生成 MessyProps（见 [agent.md](agent.md) 第 3 节）。实测用的目录是 `MessyProps_164847`，因为当时 `MessyProps` 已经有内容。

| # | 类别 | 指令 | 结果 |
|---|---|---|---|
| 1 | 查询 | 选中物体的面数、LOD、碰撞 | 通过 |
| 2 | 批量改参数 | Generated 下所有 MI 的 Roughness 改成 0.6，再撤销 | 通过 |
| 3 | 规范检查 | 检查并修复 MessyProps，再全部还原 | 通过（实测中发现撤销栈问题并修复） |
| 4 | 场景摆放 | 按 5 列、3 m 间距网格摆放 Generated 里的网格 | 通过（实测中发现默认类过滤问题并修复） |
| 5 | 场景整理 | 随机朝向、缩放、贴地，抬高后撤销 | 通过 |
| 6 | 网格处理 | 先预演，再给 SM_Boulder 加 LOD 和盒体碰撞 | 通过 |
| 7 | 报告 | 最近任务各步骤耗时 | 通过 |
| 8 | 生成 | 无缝贴图 | 通过，135 s |
| 9 | 生成 | 选中物体出概念图 | 通过，104 s |
| 10 | 生成 | 魔法火焰特效并放进场景 | 通过，93 s |

---

## 1. 选中物体的面数、LOD、碰撞

> 「我选中的这个物体有多少三角面？有几级 LOD，有没有碰撞？」

前提：在视口里选中 Cube_Test。

```
Q.get_selection()                         → actors[0].mesh = /Engine/BasicShapes/Cube
Q.get_mesh_stats(mesh=/Engine/BasicShapes/Cube)
```

实测：`lod_triangles=[48]`（1 级 LOD，48 个三角面），`simple_collision_count=1`，尺寸 100×100×100 cm，光照贴图 UV1 / 64。

## 2. 批量改材质参数并撤销

> 「把 /Game/ArtFlow/Generated 下所有材质实例的 Roughness 改成 0.6。」……「撤销刚才的修改。」

```
J.plan_set_mi_params(folder=/Game/ArtFlow/Generated, changes=[{name: Roughness, kind: scalar, scalar: 0.6}])
   → 给用户看计划：16 个 MI，4 个特效 MI 没有 Roughness 参数已跳过（写在 notes 里）
J.execute_plan(plan_id, confirm=true)     ← 用户确认后
Q.get_material_instance_params(MI_AmmoCrate)   → Roughness = 0.6
J.undo_last_artflow_action()
Q.get_material_instance_params(MI_AmmoCrate)   → 覆盖被移除，回到母版默认值
```

实测：执行 16 / 16 成功，耗时 0.2 s；撤销后参数覆盖被移除。为什么走 plan：超过 20 个对象不能直接调用；这条虽然只有 16 个，但它是按目录批量操作，涉及多少个 MI 事先不知道，所以用 plan 先把数字和跳过的原因给用户看。

## 3. 检查并修复目录，再全部还原

> 「检查 MessyProps 目录有哪些不合规的，能自动修的都修掉，改名也一起做。」……「全部还原。」

```
J.run_validation(folder=MessyProps)                         → 15 Error + 3 Warning，15 项可修
J.plan_fix_folder(folder=MessyProps, allow_irreversible=true)
   → 15 步：10 步 undoable（LOD / 碰撞 / 光照贴图 UV / 法线压缩），5 步 revertable（改名加 SM_ / T_ 前缀）
J.execute_plan(plan_id, confirm=true)
J.run_validation(folder=MessyProps)                         → 0 Error，3 Warning（Pivot，需要手动处理）
J.revert_plan(plan_id)                                       → 先撤销事务，再改回 5 个名字
J.run_validation(folder=MessyProps)                         → 回到最初的 15 Error + 3 Warning
```

实测：执行 15 / 15 成功，耗时 1.8 s；复检 0 Error；`revert_plan` 后的检查结果和修复前完全一致。

**实测中发现的问题**：第一次的实现是先开事务修复、再改名，再分别调用 `revert_plan` 和 `undo_last_artflow_action`。结果改名把撤销历史清空了，undo 被保护逻辑拒绝，名字回滚了，修复却还留着。现在改成执行时先改名、再开事务；`revert_plan` 负责完整回滚（见 [agent.md](agent.md) 2.5）。**不要**在 `revert_plan` 之前单独调用 undo。

## 4. 网格阵列摆放

> 「把 Generated 里的网格按 5 列、间距 3 米摆到场景里 (0, 10 m) 的位置，然后聚焦过去。」

```
J.plan_place_in_grid(folder=/Game/ArtFlow/Generated, origin={x:0, y:1000, z:0}, columns=5, spacing_cm=300)
   → 11 个 StaticMesh，5 列 × 3 行，占地约 15 m × 9 m
J.execute_plan(plan_id, confirm=true)
S.select_and_focus(actors=[新摆的 11 个])
```

实测：执行 11 / 11 成功，耗时 0.1 s；视口对准了这组网格。撤销放在第 5 条最后统一验证。

**实测中发现的问题**：第一次没传 `asset_class`，计划里出现了 93 个资产，把 MI、贴图、Niagara 也排了进去。原因是可选参数的默认值 `"StaticMesh"` 不会进 MCP schema，客户端不传时函数收到的是 `None`。已改为在函数体里兜底，并补了 JSON 路径的单元测试；那个错误的计划当场用 `discard_plan` 丢弃，没有执行。

## 5. 随机朝向、缩放、贴地，抬高后撤销

> 「给这些摆件随机朝向，缩放 0.9 到 1.1，然后贴到地面上。」……「整体抬高 50 厘米。」……「撤销刚才的抬高。」……「全部撤销，把摆的东西也去掉。」

```
S.randomize_transforms(actors=[11 个], yaw_range_deg=360, scale_min=0.9, scale_max=1.1, seed=7)
S.snap_actors_to_ground(actors=[11 个])                → 每个都落在 Floor 上（Z 约 -0.5 cm）
S.set_actor_transforms(actors=[11 个], location={z:50}, relative=true)
J.undo_last_artflow_action()                           → 撤销抬高：Z 回到 -0.5，朝向和缩放保留
J.undo_last_artflow_action() ×3                        → 依次撤销贴地、随机变换、网格摆放
Q.list_level_actors(class_filter=StaticMeshActor)      → 只剩 SkySphere / Floor / Cube_Test
```

实测：每一步 11 / 11 成功；4 次撤销严格按栈顺序执行，最后关卡回到摆放前的状态。

## 6. 先预演，再处理网格

> 「给 SM_Boulder 生成 3 级 LOD，加一个盒体碰撞。先告诉我会改什么。」……「可以，执行吧。」

```
Q.find_assets(folder=/Game/ArtFlow/Demo, asset_class=StaticMesh, name_contains=Boulder)
A.generate_lods(meshes=[SM_Boulder], lod_count=3, dry_run=true)          → 「LOD 1 级 -> 3 级（1, 0.5, 0.25）」
A.add_simple_collision(meshes=[SM_Boulder], shape=box, dry_run=true)    → 「简单碰撞 0 个 -> 1 个 box」
A.generate_lods(..., dry_run=false)
A.add_simple_collision(..., dry_run=false)
Q.get_mesh_stats(SM_Boulder)                                             → lod_triangles=[960, 480, 240]，collision=1
```

实测：结果符合预期；随后撤销两次，回到 `[960]` 和 0 个碰撞。原计划用 SM_AmmoCrate，但 P3 出的道具已经自带 LOD 和 UCX 碰撞，演示效果不明显，所以换成 MessyProps 里的 SM_Boulder。

## 7. 最近任务的耗时

> 「最近几个生成任务的状态是什么？DemoFire 那个特效各步骤花了多久？」

```
J.list_jobs(limit=5)
J.get_timing_report(job_id=vfx_20261208_050759_bd8860)
```

实测：返回 5 个任务（kind / status / 是否已导入 / error）。DemoFire 一共 9 个步骤：comfyui_generate 82.7 s（16 帧，分 4 块，每块 16–34 s），flipbook_pack 1.1 s，ue_import 1.6 s（导入后规范检查 0 Error），其余都不到 1 s。

## 8. 生成无缝贴图

> 「生成一张长满青苔的石板路无缝贴图，叫 MossyCobble。」

```
Q.get_service_status()                     → comfyui_ok = true
G.request_seamless_texture(prompt="mossy cobblestone path, stylized, top-down", asset_name=MossyCobble)
   → run_001（立即返回）
J.get_job_status(run_001)                  → queued … done
```

实测：总耗时 135 s；导入了 `T_MossyCobble_D / _N / _ORM` 和 `MI_MossyCobble`（按 M_ArtFlow_Prop 母版），放在 `/Game/ArtFlow/Generated/20261208/texture_20261208_085218_9e8223/`。

## 9. 对选中物体出概念图

> 「给我选中的这个物体出一张概念图：带黄铜包角的蒸汽朋克木箱。」

前提：选中 Cube_Test。

```
G.request_concept_art(prompt="steampunk wooden crate with brass fittings, game prop concept art")
   → run_002；工具内部对选中物体截深度图和线稿图作为 ControlNet 输入
J.get_job_status(run_002)
```

实测：总耗时 104 s；导入了 `T_Cube_Concept_D`。没有选中物体时会报错并提示先调用 `S.select_and_focus`（有单元测试覆盖）。

## 10. 魔法火焰特效

> 「做一个蓝色魔法火焰的特效，放在场景里我看看。」

```
G.list_vfx_presets()                       → [fire, magic_ring, smoke]
G.request_vfx_flipbook(preset=fire, prompt="magical blue arcane fire, glowing", asset_name=BlueMagicFire,
                       spawn_preview=true, preview_location={x:0, y:600, z:0})
J.get_job_status(run_003)
Q.list_level_actors(name_contains=BlueMagicFire)   → NiagaraActor「ArtFlow_BlueMagicFire」在 (0, 600, 40)
```

实测：总耗时 93 s；导入了 `T_BlueMagicFire_Flipbook_D`、`MI_BlueMagicFire`、`NS_BlueMagicFire`，导入后规范检查 0 Error 0 Warning，预览 Actor 已摆进场景。

---

## 演示时的注意事项

- **一次只发一个生成任务**：工具描述里已经写明，LLM 一般会遵守；如果用户一句话要求生成多个，LLM 应该排队，等上一个完成再发下一个。
- 生成期间编辑器可以正常操作，网络请求在后台线程；但 MCP 是串行的，LLM 在 `get_job_status` 之间不要做大批量写操作。
- 新生成的资产和摆放的预览 Actor 都**没有存盘**。演示完如果要保留，调用 `A.save_assets`，或者在编辑器里 Ctrl+S。
