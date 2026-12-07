"""ArtFlow 母版材质：用 Python 搭节点图，保证在任何新工程里都能一键重建。

M_ArtFlow_Prop（道具母版，P1 规范检查与 P3 自动导入共用）：
    参数  BaseColor(T, Color)  Normal(T, Normal)  ORM(T, Masks：R=AO G=Roughness B=Metallic)
          Roughness(S, 粗糙度倍率)  Metallic(S, 金属度倍率)  Tiling(S)  EmissiveIntensity(S)
"""

from __future__ import annotations

import unreal

MATERIALS_DIR = "/Game/ArtFlow/Materials"
PROP_MASTER = f"{MATERIALS_DIR}/M_ArtFlow_Prop"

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

    rough = scalar_param(mat, "Roughness", 1.0, -500, 450)
    metal = scalar_param(mat, "Metallic", 1.0, -500, 550)
    emissive = scalar_param(mat, "EmissiveIntensity", 0.0, -500, -450)
    rough_mul = add_expr(mat, unreal.MaterialExpressionMultiply, -300, 350)
    metal_mul = add_expr(mat, unreal.MaterialExpressionMultiply, -300, 500)
    emis_mul = add_expr(mat, unreal.MaterialExpressionMultiply, -300, -400)
    connect(orm, "G", rough_mul, "A")
    connect(rough, "", rough_mul, "B")
    connect(orm, "B", metal_mul, "A")
    connect(metal, "", metal_mul, "B")
    connect(base, "RGB", emis_mul, "A")
    connect(emissive, "", emis_mul, "B")

    mp = unreal.MaterialProperty
    to_property(base, "RGB", mp.MP_BASE_COLOR)
    to_property(normal, "RGB", mp.MP_NORMAL)
    to_property(orm, "R", mp.MP_AMBIENT_OCCLUSION)
    to_property(rough_mul, "", mp.MP_ROUGHNESS)
    to_property(metal_mul, "", mp.MP_METALLIC)
    to_property(emis_mul, "", mp.MP_EMISSIVE_COLOR)
    MEL.recompile_material(mat)


def ensure_prop_master(save: bool = True) -> unreal.Material:
    """M_ArtFlow_Prop 不存在就创建；已存在直接返回（不覆盖作者手动改过的版本）。"""
    if unreal.EditorAssetLibrary.does_asset_exist(PROP_MASTER):
        return unreal.load_asset(PROP_MASTER)
    mat = create_material(PROP_MASTER)
    build_prop_master(mat)
    if save:
        unreal.EditorAssetLibrary.save_loaded_asset(mat, only_if_is_dirty=False)
    unreal.log(f"[ArtFlow] 已创建母版 {PROP_MASTER}")
    return mat
