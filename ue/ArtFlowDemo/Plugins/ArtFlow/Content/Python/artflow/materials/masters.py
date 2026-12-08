"""ArtFlow 母版材质：用 Python 搭节点图，保证在任何新工程里都能一键重建。

M_ArtFlow_SubUV（P4 特效序列帧母版，见文件末尾）

M_ArtFlow_Prop（道具母版，P1 规范检查与 P3 自动导入共用）：
    参数  BaseColor(T, Color)  Normal(T, Normal，DirectX 约定)  ORM(T, Masks：R=AO G=Roughness B=Metallic)
          Tint(V, 颜色叠乘，默认白)  RoughnessOffset(S, 粗糙度偏移，-1~1，默认 0)
          Roughness(S, 粗糙度倍率)  Metallic(S, 金属度倍率)  Tiling(S)  EmissiveIntensity(S)
    粗糙度 = saturate(ORM.G × Roughness + RoughnessOffset)
          生成模型的粗糙度只是一个常量，美术最常做的调整是「整体再糙一点 / 再亮一点」，偏移比倍率直观。

版本：v1（P2）没有 Tint / RoughnessOffset；v2（P3）加上。母版 metadata ArtFlow.MasterVersion 记录版本。
升级策略：只重建「代码生成、没被手动改过」的母版（节点数和参数集合与 v1 完全一致）；
作者手动改过的母版不动，只打日志提示 —— MI 上设置不存在的参数是无害的空操作。
"""

from __future__ import annotations

import unreal

MATERIALS_DIR = "/Game/ArtFlow/Materials"
PROP_MASTER = f"{MATERIALS_DIR}/M_ArtFlow_Prop"
PROP_MASTER_VERSION = 2
_VERSION_TAG = "ArtFlow.MasterVersion"
# v1 代码生成的母版的「指纹」：12 个节点 + 这组参数名
_V1_PARAMS = {"BaseColor", "Normal", "ORM", "Roughness", "Metallic", "Tiling", "EmissiveIntensity"}
_V1_EXPRESSIONS = 12

_DEFAULT_COLOR = "/Engine/EngineMaterials/DefaultDiffuse"
_DEFAULT_NORMAL = "/Engine/EngineMaterials/DefaultNormal"
_DEFAULT_MASKS = "/Engine/EngineMaterials/DefaultDiffuse_TC_Masks"

MEL = unreal.MaterialEditingLibrary


def create_material(path: str) -> unreal.Material:
    folder, name = path.rsplit("/", 1)
    tools = unreal.AssetToolsHelpers.get_asset_tools()
    mat = tools.create_asset(name, folder, unreal.Material, unreal.MaterialFactoryNew())
    if mat is None:
        raise RuntimeError(f"创建材质失败：{path}")
    return mat


def add_expr(mat, cls, x, y, **props):
    expr = MEL.create_material_expression(mat, cls, x, y)
    for k, v in props.items():
        expr.set_editor_property(k, v)
    return expr


def connect(a, a_out, b, b_in):
    if not MEL.connect_material_expressions(a, a_out, b, b_in):
        raise RuntimeError(f"连线失败：{a.get_name()}.{a_out} -> {b.get_name()}.{b_in}")


def to_property(a, a_out, prop):
    if not MEL.connect_material_property(a, a_out, prop):
        raise RuntimeError(f"连线失败：{a.get_name()}.{a_out} -> {prop}")


def scalar_param(mat, name, default, x, y):
    return add_expr(mat, unreal.MaterialExpressionScalarParameter, x, y, parameter_name=name, default_value=default)


def texture_param(mat, name, texture_path, sampler, x, y):
    return add_expr(mat, unreal.MaterialExpressionTextureSampleParameter2D, x, y, parameter_name=name,
                    texture=unreal.load_asset(texture_path), sampler_type=sampler)


def build_prop_master(mat: unreal.Material) -> None:
    st = unreal.MaterialSamplerType
    uv = add_expr(mat, unreal.MaterialExpressionTextureCoordinate, -1200, 0)
    tiling = scalar_param(mat, "Tiling", 1.0, -1200, 150)
    uv_mul = add_expr(mat, unreal.MaterialExpressionMultiply, -1000, 50)
    connect(uv, "", uv_mul, "A")
    connect(tiling, "", uv_mul, "B")

    base = texture_param(mat, "BaseColor", _DEFAULT_COLOR, st.SAMPLERTYPE_COLOR, -700, -300)
    normal = texture_param(mat, "Normal", _DEFAULT_NORMAL, st.SAMPLERTYPE_NORMAL, -700, 0)
    orm = texture_param(mat, "ORM", _DEFAULT_MASKS, st.SAMPLERTYPE_MASKS, -700, 300)
    for t in (base, normal, orm):
        connect(uv_mul, "", t, "UVs")

    tint = add_expr(mat, unreal.MaterialExpressionVectorParameter, -500, -200, parameter_name="Tint",
                    default_value=unreal.LinearColor(1.0, 1.0, 1.0, 1.0))
    tinted = add_expr(mat, unreal.MaterialExpressionMultiply, -300, -250)
    connect(base, "RGB", tinted, "A")
    connect(tint, "", tinted, "B")

    rough = scalar_param(mat, "Roughness", 1.0, -500, 450)
    rough_off = scalar_param(mat, "RoughnessOffset", 0.0, -500, 650)
    metal = scalar_param(mat, "Metallic", 1.0, -500, 750)
    emissive = scalar_param(mat, "EmissiveIntensity", 0.0, -500, -450)
    rough_mul = add_expr(mat, unreal.MaterialExpressionMultiply, -300, 350)
    rough_add = add_expr(mat, unreal.MaterialExpressionAdd, -150, 400)
    rough_sat = add_expr(mat, unreal.MaterialExpressionSaturate, 0, 400)
    metal_mul = add_expr(mat, unreal.MaterialExpressionMultiply, -300, 700)
    emis_mul = add_expr(mat, unreal.MaterialExpressionMultiply, -300, -400)
    connect(orm, "G", rough_mul, "A")
    connect(rough, "", rough_mul, "B")
    connect(rough_mul, "", rough_add, "A")
    connect(rough_off, "", rough_add, "B")
    connect(rough_add, "", rough_sat, "")
    connect(orm, "B", metal_mul, "A")
    connect(metal, "", metal_mul, "B")
    connect(tinted, "", emis_mul, "A")
    connect(emissive, "", emis_mul, "B")

    mp = unreal.MaterialProperty
    to_property(tinted, "", mp.MP_BASE_COLOR)
    to_property(normal, "RGB", mp.MP_NORMAL)
    to_property(orm, "R", mp.MP_AMBIENT_OCCLUSION)
    to_property(rough_sat, "", mp.MP_ROUGHNESS)
    to_property(metal_mul, "", mp.MP_METALLIC)
    to_property(emis_mul, "", mp.MP_EMISSIVE_COLOR)
    MEL.recompile_material(mat)


def _param_names(mat) -> set[str]:
    names = set()
    for fn in ("get_scalar_parameter_names", "get_vector_parameter_names", "get_texture_parameter_names"):
        names.update(str(n) for n in getattr(MEL, fn)(mat))
    return names


def master_version(mat) -> int:
    tag = unreal.EditorAssetLibrary.get_metadata_tag(mat, _VERSION_TAG)
    return int(tag) if tag and tag.isdigit() else 1


def _is_untouched_v1(mat) -> bool:
    return (_param_names(mat) == _V1_PARAMS
            and MEL.get_num_material_expressions(mat) == _V1_EXPRESSIONS)


def ensure_prop_master(save: bool = True) -> unreal.Material:
    """M_ArtFlow_Prop 不存在就创建；是代码生成且未改动的旧版本就原地升级；作者改过的不动。"""
    eal = unreal.EditorAssetLibrary
    if eal.does_asset_exist(PROP_MASTER):
        mat = unreal.load_asset(PROP_MASTER)
        ver = master_version(mat)
        if ver >= PROP_MASTER_VERSION:
            return mat
        if not _is_untouched_v1(mat):
            unreal.log_warning(f"[ArtFlow] {PROP_MASTER} 是 v{ver} 且被手动修改过，不自动升级到 "
                               f"v{PROP_MASTER_VERSION}（缺少 Tint / RoughnessOffset）。需要时删掉母版重建，"
                               "或手动加这两个参数后把 metadata ArtFlow.MasterVersion 改成 2")
            return mat
        # 原地重建：保留资产路径和引用（已有 MI 的父材质不变），不进事务 —— 母版升级不是用户编辑
        MEL.delete_all_material_expressions(mat)
        build_prop_master(mat)
        unreal.log(f"[ArtFlow] 已把 {PROP_MASTER} 从 v{ver} 升级到 v{PROP_MASTER_VERSION}")
    else:
        mat = create_material(PROP_MASTER)
        build_prop_master(mat)
        unreal.log(f"[ArtFlow] 已创建母版 {PROP_MASTER}")
    eal.set_metadata_tag(mat, _VERSION_TAG, str(PROP_MASTER_VERSION))
    if save:
        eal.save_loaded_asset(mat, only_if_is_dirty=False)
    return mat


# ====================================================================== P4：M_ArtFlow_SubUV
SUBUV_MASTER = f"{MATERIALS_DIR}/M_ArtFlow_SubUV"
SUBUV_MASTER_VERSION = 1
_DEFAULT_FLIPBOOK = "/Engine/EngineMaterials/DefaultWhiteGrid"

# 序列帧的取帧计算。为什么放在材质里而不是 Niagara 的 SubUV 模块：
#   图集的行列数 / 帧数 / 帧率全写在 MI 上（来自 flipbook.json），Niagara 模板不需要知道图集长什么样，
#   换一张图集只换 MI；同一个 MI 也能直接贴在普通 Mesh 上播放（UseWorldTime=1）。
# 帧号 T 的来源：粒子模式 = 归一化寿命 × 帧数 × 循环次数（每个粒子从第 0 帧开始，一生播完）；
#              世界时间模式 = Time × FPS（常驻的单个粒子 / Mesh 一直循环，例如地面光圈）。
_SUBUV_CODE = """float n = max(Frames, 1.0);
float f = fmod(floor(T) + Offset, n);
float col = fmod(f, Cols);
float row = floor(f / Cols);
return (UV + float2(col, row)) / float2(Cols, Rows);"""


def _custom(mat, x, y, code: str, inputs: list[str], desc: str):
    expr = MEL.create_material_expression(mat, unreal.MaterialExpressionCustom, x, y)
    expr.set_editor_property("code", code)
    expr.set_editor_property("description", desc)
    expr.set_editor_property("output_type", unreal.CustomMaterialOutputType.CMOT_FLOAT2)
    pins = []
    for n in inputs:
        pin = unreal.CustomInput()
        pin.set_editor_property("input_name", n)
        pins.append(pin)
    expr.set_editor_property("inputs", pins)
    return expr


def build_subuv_master(mat: unreal.Material) -> None:
    """参数：Flipbook(T) Rows Cols Frames FPS Loops UseWorldTime FrameBlend EmissiveBoost Tint(V)
    输出：Unlit；Emissive = 贴图 RGB × Tint × 粒子颜色 × EmissiveBoost；Opacity = 贴图 A × 粒子 Alpha × Tint.A。
    母版是 Translucent；Additive 由 MI 的 BlendMode 覆盖（火焰 / 魔法用 Additive，烟雾用 Translucent）。"""
    mat.set_editor_property("blend_mode", unreal.BlendMode.BLEND_TRANSLUCENT)
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_UNLIT)
    mat.set_editor_property("two_sided", True)
    mat.set_editor_property("used_with_niagara_sprites", True)
    mat.set_editor_property("used_with_particle_sprites", True)

    rows = scalar_param(mat, "Rows", 4.0, -1700, -200)
    cols = scalar_param(mat, "Cols", 4.0, -1700, -100)
    frames = scalar_param(mat, "Frames", 16.0, -1700, 0)
    fps = scalar_param(mat, "FPS", 24.0, -1700, 300)
    loops = scalar_param(mat, "Loops", 1.0, -1700, 150)
    use_world = scalar_param(mat, "UseWorldTime", 0.0, -1700, 450)
    blend = scalar_param(mat, "FrameBlend", 1.0, -1700, 600)
    boost = scalar_param(mat, "EmissiveBoost", 1.0, -500, -450)
    tint = add_expr(mat, unreal.MaterialExpressionVectorParameter, -500, -350, parameter_name="Tint",
                    default_value=unreal.LinearColor(1.0, 1.0, 1.0, 1.0))

    # T：粒子模式与世界时间模式按 UseWorldTime 插值（0 / 1 开关，不用 StaticSwitch，MI 改了不用重编 shader）
    rel = add_expr(mat, unreal.MaterialExpressionParticleRelativeTime, -1500, 50)
    t_part = add_expr(mat, unreal.MaterialExpressionMultiply, -1350, 50)
    t_part2 = add_expr(mat, unreal.MaterialExpressionMultiply, -1200, 80)
    connect(rel, "", t_part, "A")
    connect(frames, "", t_part, "B")
    connect(t_part, "", t_part2, "A")
    connect(loops, "", t_part2, "B")
    time = add_expr(mat, unreal.MaterialExpressionTime, -1500, 300)
    t_world = add_expr(mat, unreal.MaterialExpressionMultiply, -1350, 300)
    connect(time, "", t_world, "A")
    connect(fps, "", t_world, "B")
    t = add_expr(mat, unreal.MaterialExpressionLinearInterpolate, -1050, 200)
    connect(t_part2, "", t, "A")
    connect(t_world, "", t, "B")
    connect(use_world, "", t, "Alpha")

    uv = add_expr(mat, unreal.MaterialExpressionTextureCoordinate, -1050, -250)
    zero = add_expr(mat, unreal.MaterialExpressionConstant, -1050, -350, r=0.0)
    one = add_expr(mat, unreal.MaterialExpressionConstant, -1050, -420, r=1.0)
    uv_a = _custom(mat, -800, -300, _SUBUV_CODE, ["T", "Offset", "UV", "Frames", "Cols", "Rows"], "SubUV 当前帧")
    uv_b = _custom(mat, -800, -50, _SUBUV_CODE, ["T", "Offset", "UV", "Frames", "Cols", "Rows"], "SubUV 下一帧")
    for node, off in ((uv_a, zero), (uv_b, one)):
        connect(t, "", node, "T")
        connect(off, "", node, "Offset")
        connect(uv, "", node, "UV")
        connect(frames, "", node, "Frames")
        connect(cols, "", node, "Cols")
        connect(rows, "", node, "Rows")

    tex = add_expr(mat, unreal.MaterialExpressionTextureObjectParameter, -800, 250, parameter_name="Flipbook",
                   texture=unreal.load_asset(_DEFAULT_FLIPBOOK))
    sa = add_expr(mat, unreal.MaterialExpressionTextureSample, -550, -300)
    sb = add_expr(mat, unreal.MaterialExpressionTextureSample, -550, -50)
    for s, u in ((sa, uv_a), (sb, uv_b)):
        connect(u, "", s, "UVs")
        connect(tex, "", s, "Tex")

    # 帧间混合：frac(T) × FrameBlend；FrameBlend=0 就是硬切帧（像素风 / 低帧率风格化）
    frac = add_expr(mat, unreal.MaterialExpressionFrac, -800, 450)
    connect(t, "", frac, "")
    fb = add_expr(mat, unreal.MaterialExpressionMultiply, -550, 450)
    connect(frac, "", fb, "A")
    connect(blend, "", fb, "B")
    mix = add_expr(mat, unreal.MaterialExpressionLinearInterpolate, -300, -150)
    connect(sa, "RGBA", mix, "A")
    connect(sb, "RGBA", mix, "B")
    connect(fb, "", mix, "Alpha")

    pcolor = add_expr(mat, unreal.MaterialExpressionParticleColor, -500, 150)
    rgb = add_expr(mat, unreal.MaterialExpressionComponentMask, -100, -200, r=True, g=True, b=True, a=False)
    alpha = add_expr(mat, unreal.MaterialExpressionComponentMask, -100, 0, r=False, g=False, b=False, a=True)
    connect(mix, "", rgb, "")
    connect(mix, "", alpha, "")
    c1 = add_expr(mat, unreal.MaterialExpressionMultiply, 50, -250)
    c2 = add_expr(mat, unreal.MaterialExpressionMultiply, 200, -250)
    c3 = add_expr(mat, unreal.MaterialExpressionMultiply, 350, -250)
    connect(rgb, "", c1, "A")
    connect(tint, "", c1, "B")
    connect(c1, "", c2, "A")
    connect(pcolor, "RGB", c2, "B")
    connect(c2, "", c3, "A")
    connect(boost, "", c3, "B")
    # Additive 时 Opacity 不参与混合：把粒子 Alpha（淡入淡出）也乘进颜色，保证 Additive 也能淡出
    fade = add_expr(mat, unreal.MaterialExpressionMultiply, 200, 100)
    connect(pcolor, "A", fade, "A")
    connect(tint, "A", fade, "B")
    c4 = add_expr(mat, unreal.MaterialExpressionMultiply, 500, -250)
    connect(c3, "", c4, "A")
    connect(fade, "", c4, "B")
    op = add_expr(mat, unreal.MaterialExpressionMultiply, 350, 50)
    connect(alpha, "", op, "A")
    connect(fade, "", op, "B")

    mp = unreal.MaterialProperty
    to_property(c4, "", mp.MP_EMISSIVE_COLOR)
    to_property(op, "", mp.MP_OPACITY)
    MEL.recompile_material(mat)


def ensure_subuv_master(save: bool = True) -> unreal.Material:
    """不存在就创建；存在但没有版本标记（上次构建中途失败）或版本更低就原地重建（保留 MI 的父材质引用）。"""
    eal = unreal.EditorAssetLibrary
    if eal.does_asset_exist(SUBUV_MASTER):
        mat = unreal.load_asset(SUBUV_MASTER)
        tag = eal.get_metadata_tag(mat, _VERSION_TAG)
        if tag and tag.isdigit() and int(tag) >= SUBUV_MASTER_VERSION:
            return mat
        MEL.delete_all_material_expressions(mat)
    else:
        mat = create_material(SUBUV_MASTER)
    build_subuv_master(mat)
    eal.set_metadata_tag(mat, _VERSION_TAG, str(SUBUV_MASTER_VERSION))
    unreal.log(f"[ArtFlow] 已创建母版 {SUBUV_MASTER}")
    if save:
        eal.save_loaded_asset(mat, only_if_is_dirty=False)
    return mat
