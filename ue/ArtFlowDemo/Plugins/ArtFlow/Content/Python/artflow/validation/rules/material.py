"""材质规则 MAT-001 ~ MAT-009。"""

from __future__ import annotations

import unreal

from .. import classify
from ..model import rule
from ._common import asset_class_of_package, is_translucent

_MI = ("MaterialInstanceConstant",)
_M = ("Material",)


def instance_chain(mi) -> list:
    """MI -> 父 -> … -> 根 Material。返回整条链（含自身）。防环：最多 32 层。"""
    chain, cur = [mi], mi
    for _ in range(32):
        if not isinstance(cur, unreal.MaterialInstance):
            break
        cur = cur.get_editor_property("parent")
        if cur is None:
            break
        chain.append(cur)
    return chain


def _mel():
    return unreal.MaterialEditingLibrary


# ---------------------------------------------------------------- 使用方式

@rule("MAT-001", "material", "error", "网格材质槽使用材质实例", applies_to=("StaticMesh",), fix="undoable")
def mat_mesh_uses_instance(ctx):
    """直接挂母版意味着改参数要改母版、触发整个项目的 shader 重编译，也没法按道具微调。"""
    approved = set(ctx.cfg.get("material.approved_masters") or [])
    for idx, slot in enumerate(ctx.obj.get_editor_property("static_materials")):
        mat = slot.get_editor_property("material_interface")
        if isinstance(mat, unreal.Material) and not mat.get_path_name().startswith("/Engine/"):
            can_fix = mat.get_path_name() in approved
            yield (f"材质槽 {idx} 直接使用母版 {mat.get_name()}" + ("" if can_fix else "（不在批准母版里，需人工处理）"),
                   {"slot": idx, "material": mat.get_path_name(), "auto": can_fix})


@mat_mesh_uses_instance.fixer
def _fix_mesh_uses_instance(ctx, issue):
    if not issue.data.get("auto"):
        raise RuntimeError("母版不在批准列表里，不自动建实例")
    mesh, idx = ctx.obj, int(issue.data["slot"])
    master = unreal.load_asset(issue.data["material"])
    base = ctx.name[3:] if ctx.name.startswith("SM_") else ctx.name
    name = f"MI_{base}" if len(mesh.get_editor_property("static_materials")) == 1 else f"MI_{base}_{idx}"
    tools = unreal.AssetToolsHelpers.get_asset_tools()
    path = f"{ctx.package_path}/{name}"
    mi = unreal.load_asset(path) if unreal.EditorAssetLibrary.does_asset_exist(path) else \
        tools.create_asset(name, ctx.package_path, unreal.MaterialInstanceConstant,
                           unreal.MaterialInstanceConstantFactoryNew())
    if mi is None:
        raise RuntimeError(f"创建 {path} 失败")
    _mel().set_material_instance_parent(mi, master)
    mesh.set_material(idx, mi)
    return f"新建 {name}（父 {master.get_name()}）并替换材质槽 {idx}（撤销会还原材质槽，新建的 MI 会留下）"


@rule("MAT-002", "material", "error", "实例的根母版在批准列表里", applies_to=_MI)
def mat_approved_master(ctx):
    """母版统一才能统一改光照模型、平台降级和 shader 预算。"""
    approved = set(ctx.cfg.get("material.approved_masters") or [])
    root = instance_chain(ctx.obj)[-1]
    if isinstance(root, unreal.MaterialInstance):
        yield "材质实例没有父材质"
    elif approved and root.get_path_name() not in approved:
        yield f"根母版 {root.get_name()} 不在批准列表里", {"root": root.get_path_name()}


@rule("MAT-003", "material", "warning", "实例继承深度不过深", applies_to=_MI)
def mat_depth(ctx):
    limit = int(ctx.cfg.get("material.max_instance_depth", 2))
    depth = len(instance_chain(ctx.obj)) - 1
    if depth > limit:
        names = " -> ".join(m.get_name() for m in instance_chain(ctx.obj))
        yield f"继承深度 {depth} 超过 {limit}：{names}", {"depth": depth}


@rule("MAT-004", "material", "error", "标量参数在合理范围内", applies_to=_MI, fix="undoable")
def mat_scalar_range(ctx):
    """Roughness > 1、Tiling = 0 这类值能编译过，但渲染结果错误，而且很难肉眼发现。"""
    ranges = ctx.cfg.get("material.scalar_ranges") or {}
    for pv in ctx.obj.get_editor_property("scalar_parameter_values") or []:
        name = str(pv.get_editor_property("parameter_info").get_editor_property("name"))
        if name not in ranges:
            continue
        lo, hi = ranges[name]
        value = float(pv.get_editor_property("parameter_value"))
        eps = 1e-5 * max(1.0, abs(lo), abs(hi))   # 参数按 float32 存储，0.01 读回是 0.0099999998
        if not (lo - eps <= value <= hi + eps):
            yield (f"{name}={value:g} 超出范围 [{lo}, {hi}]",
                   {"param": name, "value": value, "clamped": min(max(value, lo), hi)})


@mat_scalar_range.fixer
def _fix_scalar_range(ctx, issue):
    name, value = issue.data["param"], float(issue.data["clamped"])
    # 返回值在父材质未编译完时可能是 False 但实际已写入，所以以读回的值为准
    _mel().set_material_instance_scalar_parameter_value(ctx.obj, name, value)
    _mel().update_material_instance(ctx.obj)
    actual = _mel().get_material_instance_scalar_parameter_value(ctx.obj, name)
    if abs(float(actual) - value) > 1e-4:
        raise RuntimeError(f"设置 {name} 失败（读回 {actual}）")
    return f"{name}: {issue.data['value']:g} -> {value:g}"


@rule("MAT-005", "material", "error", "贴图参数与贴图用途匹配", applies_to=_MI)
def mat_texture_slots(ctx):
    """把颜色贴图放进 Normal 槽、法线放进 BaseColor 槽是最常见的「看着不对但说不出哪不对」。"""
    mapping = ctx.cfg.get("material.texture_param_usages") or {}
    for tv in ctx.obj.get_editor_property("texture_parameter_values") or []:
        name = str(tv.get_editor_property("parameter_info").get_editor_property("name"))
        tex = tv.get_editor_property("parameter_value")
        if name not in mapping or tex is None:
            continue
        usage = classify.texture_usage(tex.get_path_name(), ctx.cfg)
        if usage and usage not in mapping[name]:
            yield (f"参数 {name} 放了 {usage} 贴图 {tex.get_name()}（期望 {' / '.join(mapping[name])}）",
                   {"param": name, "texture": tex.get_path_name(), "usage": usage})


# ---------------------------------------------------------------- 母版

def _stats(ctx):
    if "stats" not in ctx.cache.extra.setdefault(ctx.object_path, {}):
        ctx.cache.extra[ctx.object_path]["stats"] = _mel().get_statistics(ctx.obj)
    return ctx.cache.extra[ctx.object_path]["stats"]


def _compiled(stats) -> bool:
    """着色器编译失败（例如采样器超限）时没有 shader map，统计返回 instructions=0、samplers=-1。"""
    return int(stats.get_editor_property("num_samplers")) >= 0


def _static_sampler_estimate(material) -> int:
    """不依赖编译的采样器估算：贴图采样节点里、使用贴图自带采样器的不同贴图数。"""
    textures = set()
    for expr in _mel().get_material_expressions(material) or []:
        if not isinstance(expr, unreal.MaterialExpressionTextureBase):
            continue
        tex = expr.get_editor_property("texture")
        if isinstance(expr, unreal.MaterialExpressionTextureSample):
            source = expr.get_editor_property("sampler_source")
            if source != unreal.SamplerSourceMode.SSM_FROM_TEXTURE_ASSET:
                continue  # 共享采样器（Wrap / Clamp WorldGroupSettings）不占独立采样器
        textures.add(tex.get_path_name() if tex else id(expr))
    return len(textures)


@rule("MAT-006", "material", "warning", "像素着色器指令数不超预算", applies_to=_M, on_save=False)
def mat_instructions(ctx):
    limit = int(ctx.cfg.get("material.max_pixel_instructions", 400))
    if not _compiled(_stats(ctx)):
        return  # 编译失败由 MAT-007 报告
    n = int(_stats(ctx).get_editor_property("num_pixel_shader_instructions"))
    if n > limit:
        yield f"像素着色器 {n} 条指令，超过预算 {limit}", {"instructions": n}


@rule("MAT-007", "material", "error", "采样器数量不超上限", applies_to=_M, on_save=False,
      locked="超过 16 个采样器时着色器在 DX11 / SM5 上直接编译失败")
def mat_samplers(ctx):
    """超过 16 个采样器在 DX11 / 部分移动平台上直接编译失败（除非改用共享采样器）。"""
    limit = int(ctx.cfg.get("material.max_samplers", 16))
    if _compiled(_stats(ctx)):
        n = int(_stats(ctx).get_editor_property("num_samplers"))
        if n > limit:
            yield f"使用 {n} 个采样器，超过 {limit}", {"samplers": n}
        return
    n = _static_sampler_estimate(ctx.obj)
    if n > limit:
        yield f"着色器编译失败：贴图采样约 {n} 个独立采样器，超过 {limit}（改用共享采样器 Shared: Wrap）", {"samplers": n}
    else:
        yield "着色器编译失败（不是采样器超限，打开材质编辑器看具体错误）", {"samplers": n}


@rule("MAT-008", "material", "warning", "半透明母版只放在 VFX 目录", applies_to=_M)
def mat_blend_mode(ctx):
    """道具用半透明母版会带来排序问题、不能上 Nanite、overdraw 开销大。"""
    if is_translucent(ctx.obj) and not classify.path_matches(
            ctx.object_path, ctx.cfg.get("material.translucent_allowed_path_patterns")):
        yield f"半透明母版（{ctx.obj.get_blend_mode().name}）不在 VFX 目录下"


_USAGE_BY_USER_CLASS = {
    "SkeletalMesh": "MATUSAGE_SKELETAL_MESH",
    "NiagaraSystem": "MATUSAGE_NIAGARA_SPRITES",
}


@rule("MAT-009", "material", "error", "母版 Usage 标记齐全", applies_to=_M, fix="undoable", on_save=False)
def mat_usage_flags(ctx):
    """缺 Usage 标记时，cook 出的包里没有对应 shader 排列，运行时显示默认材质（编辑器里还看不出来）。"""
    needed = set()
    pending, seen = [ctx.package_name], set()
    while pending:   # 沿材质实例往下找所有使用者
        pkg = pending.pop()
        if pkg in seen:
            continue
        seen.add(pkg)
        for ref in ctx.cache.referencers(pkg, soft=False):
            cls = asset_class_of_package(ref)
            if cls == "MaterialInstanceConstant":
                pending.append(ref)
            elif cls in _USAGE_BY_USER_CLASS:
                needed.add(_USAGE_BY_USER_CLASS[cls])
            elif cls == "StaticMesh":
                mesh = unreal.load_asset(ref)
                if mesh and mesh.get_editor_property("nanite_settings").get_editor_property("enabled"):
                    needed.add("MATUSAGE_NANITE")
    if is_translucent(ctx.obj):
        needed.discard("MATUSAGE_NANITE")   # Nanite 不支持半透明，由 MESH-012 报告，补 Usage 没有意义
    missing = sorted(u for u in needed if not _mel().has_material_usage(ctx.obj, getattr(unreal.MaterialUsage, u)))
    if missing:
        yield f"被需要这些 Usage 的资产使用，但母版没有标记：{', '.join(missing)}", {"usages": missing}


@mat_usage_flags.fixer
def _fix_usage(ctx, issue):
    for u in issue.data["usages"]:
        usage = getattr(unreal.MaterialUsage, u)
        if hasattr(_mel(), "set_base_material_usage"):
            _mel().set_base_material_usage(ctx.obj, usage, True)
        else:
            _mel().set_material_usage(ctx.obj, usage)
        if not _mel().has_material_usage(ctx.obj, usage):
            raise RuntimeError(f"设置 {u} 失败")
    return f"标记 Usage：{', '.join(issue.data['usages'])}"
