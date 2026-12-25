# NS_ArtFlow_SubUV_Template：自动创建与手动兜底

正常情况下**不用手动建**。第一次导入特效（或在编辑器 Python 里运行 `from artflow.vfx import niagara; niagara.ensure_template()`）时，ArtFlow 会通过 UE（5.8 / 5.9）的 Toolset Registry（`NiagaraToolsets.NiagaraToolset_System`）用代码搭好模板。2026-12-08 在 UE 5.8 上实测：10 个 User 参数全部绑定，堆栈 0 Error 0 Warning（3 条 Info 是默认系统的版本升级提示，可忽略）。

下面两种情况才需要手动建：

- 你的引擎里没有启用 Niagara Toolsets（All Toolsets 插件未开）。此时 `niagara.available()` 返回 False，导入会报「模板不存在」。
- 你想按自己团队的规范重做模板，比如换发射形状、加碰撞、加光源。

手动建好的模板只要 **User 参数的名字和类型对得上**，ArtFlow 就会直接复用（`ensure_template()` 只检查参数，不会覆盖你的模板）。

## 契约：模板必须暴露这些 User 参数

| User 参数 | 类型 | 绑定到 | 默认值 |
|---|---|---|---|
| `SpriteMaterial` | Material Interface（对象） | Sprite Renderer → Material User Param Binding | `M_ArtFlow_SubUV` |
| `SpawnRate` | float | Emitter Update → Spawn Rate → Spawn Rate | 12 |
| `Lifetime` | float | Particle Spawn → Initialize Particle → Lifetime Min / Max | 1 |
| `SpriteSize` | float | Initialize Particle → Uniform Sprite Size Min / Max | 100 |
| `RandomRotation` | float | Initialize Particle → Sprite Rotation Angle Max | 0 |
| `Color` | Linear Color | Initialize Particle → Color | (1,1,1,1) |
| `SpawnRadius` | float | Shape Location → Sphere Radius | 8 |
| `Speed` | float | Add Velocity → Velocity Speed | 50 |
| `ConeAngle` | float | Add Velocity → Cone Angle | 10 |
| `Gravity` | Vector（Vector3f） | Particle Update → Gravity Force → Gravity | (0,0,0) |

帧号、行列、帧率**不在 Niagara 里**，全部由 MI（`M_ArtFlow_SubUV` 的实例）负责。所以模板不需要 SubImage Index 模块，也不需要设置 Sub UV 行列。

## 手动搭建步骤（约 10 分钟）

1. Content Browser 进入 `/Game/ArtFlow/VFX/`，右键 → FX → Niagara System → **New system from selected emitter(s)**。选 **Fountain**，命名为 `NS_ArtFlow_SubUV_Template`，然后双击打开。
2. 左侧 **Parameters** 面板 → User Exposed → `+`，按上表逐个添加 10 个参数，名字和类型要完全一致，并在右侧 Details 里填好默认值。`SpriteMaterial` 选类型 **Material Interface**。
3. 选中 Fountain 发射器，按上表把各模块输入绑定到 User 参数。做法是点输入框右侧的下拉箭头 → Link Inputs → User → 对应参数：
   - **Emitter Update → Spawn Rate**：Spawn Rate → `User.SpawnRate`。
   - **Particle Spawn → Initialize Particle**：
     - Lifetime Mode 设为 Random，Lifetime Min / Max 都绑到 `User.Lifetime`。
     - Sprite Size Mode 设为 Random Uniform，Uniform Sprite Size Min / Max 都绑到 `User.SpriteSize`。
     - Sprite Rotation Mode 设为 Random，Sprite Rotation Angle Max 绑到 `User.RandomRotation`。
     - Color 绑到 `User.Color`。
   - **Shape Location**：Shape Primitive 设为 Sphere，Sphere Radius 绑到 `User.SpawnRadius`。
   - **Add Velocity**：Velocity Mode 设为 In Cone，Velocity Speed 绑到 `User.Speed`，Cone Angle 绑到 `User.ConeAngle`。
   - **Particle Update → Gravity Force**：Gravity 绑到 `User.Gravity`。
4. 选中 **Sprite Renderer**：
   - Material 设为 `M_ArtFlow_SubUV`。
   - **Material User Param Binding** 选 `User.SpriteMaterial`。
   - Sort Mode 设为 View Distance（烟雾是半透明的，需要排序）。
5. 删掉 Fountain 里和颜色、尺寸相关的 **Scale Color / Scale Sprite Size** 等曲线模块（可选），避免和 MI 的淡入淡出叠加。
6. 编译并保存。Niagara 编辑器左下角的 Stack Issues 应该 0 Error。
7. 在 Python 里校验：

   ```python
   # UE 编辑器 Python 控制台
   from artflow.vfx import niagara
   print(niagara.missing_user_params(niagara.TEMPLATE))   # 期望 []
   ```

   返回空列表就说明 ArtFlow 能用这个模板了。

## 为什么用「复制模板 + 改 User 参数」

- **美术能控制模板**：特效美术在模板里调运动、形状、渲染设置，管线只改数值，两者互不干扰。
- **不用从代码生成 Niagara 图**：Niagara 的模块图很复杂，代码搭图的版本兼容性差。只写 User 参数默认值，是最稳定的接口。
- **产物可追溯**：每个 `NS_<名>` 上都有 `ArtFlow.Template` 标签指回模板，以后改模板可以批量找到所有派生特效。
