"""ArtFlow 母版材质：用 Python 搭节点图，保证在任何新工程里都能一键重建。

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
