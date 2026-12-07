"""规则共用的编辑器操作。"""

from __future__ import annotations

import unreal

from .. import classify


def rename_asset(ctx, new_name: str) -> str:
    """同目录内重命名资产（引擎会自动修引用并留下 Redirector）。重名时追加 _1、_2…。"""
    if new_name == ctx.name:
        return "名称已符合，无需改名"
    base, n = new_name, 0
    target = f"{ctx.package_path}/{new_name}"
    while unreal.EditorAssetLibrary.does_asset_exist(target):
        n += 1
        new_name = f"{base}_{n}"
        target = f"{ctx.package_path}/{new_name}"
    if not unreal.EditorAssetLibrary.rename_asset(ctx.package_name, target):
        raise RuntimeError(f"重命名失败：{ctx.package_name} -> {target}")
    return f"重命名 {ctx.name} -> {new_name}（撤销：把 {target} 改回 {ctx.name}）"


def enum_name(value) -> str:
    """枚举值 -> 配置里用的名字，例如 TextureCompressionSettings.TC_NORMALMAP -> 'TC_NORMALMAP'。"""
    return getattr(value, "name", str(value).rsplit(".", 1)[-1])


def enum_value(enum_cls, name: str):
    return getattr(enum_cls, name)


def mesh_subsystem():
    """StaticMeshEditorSubsystem；命令行（-run=pythonscript）模式下拿不到时退回接口相同的旧版 EditorStaticMeshLibrary。"""
    sub = unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem)
    return sub if sub is not None else unreal.EditorStaticMeshLibrary


def set_nanite_enabled(mesh, enabled: bool) -> None:
    settings = mesh.get_editor_property("nanite_settings")
    settings.set_editor_property("enabled", enabled)
    sub = mesh_subsystem()
    if hasattr(sub, "set_nanite_settings"):
        sub.set_nanite_settings(mesh, settings, apply_changes=True)
    else:  # 旧版库没有这个函数：直接写属性（命令行调试用）
        mesh.set_editor_property("nanite_settings", settings)


def max_extent_cm(mesh) -> float:
    box = mesh.get_bounding_box()
    size = box.max - box.min
    return max(size.x, size.y, size.z)


def slot_materials(mesh) -> list:
    return [m.get_editor_property("material_interface") for m in mesh.get_editor_property("static_materials")]


def is_translucent(material) -> bool:
    if material is None:
        return False
    return material.get_blend_mode() in (unreal.BlendMode.BLEND_TRANSLUCENT, unreal.BlendMode.BLEND_ADDITIVE,
                                         unreal.BlendMode.BLEND_MODULATE, unreal.BlendMode.BLEND_ALPHA_COMPOSITE,
                                         unreal.BlendMode.BLEND_ALPHA_HOLDOUT,
                                         unreal.BlendMode.BLEND_TRANSLUCENT_COLORED_TRANSMITTANCE)


def static_lighting_enabled(ctx) -> bool:
    setting = ctx.cfg.get("mesh.static_lighting", "auto")
    if isinstance(setting, bool):
        return setting
    value = ctx.cache.cvar("r.AllowStaticLighting")
    return value is None or value != "0"


def texture_usage(ctx):
    return classify.texture_usage(ctx.object_path, ctx.cfg)


def asset_class_of_package(package_name: str) -> str:
    reg = unreal.AssetRegistryHelpers.get_asset_registry()
    datas = reg.get_assets_by_package_name(package_name) or []
    return str(datas[0].asset_class_path.asset_name) if datas else ""
