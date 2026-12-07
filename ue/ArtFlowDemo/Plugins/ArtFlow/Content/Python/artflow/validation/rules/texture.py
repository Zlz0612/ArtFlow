"""贴图规则 TEX-001 ~ TEX-011。

用途（diffuse / normal / orm …）由路径和后缀推断，见 classify.texture_usage；判断不了用途的贴图跳过用途相关规则，
它本身会被 NAME-002 报出来。
"""

from __future__ import annotations

import unreal

from .. import classify
from ..model import rule
from ._common import enum_name, enum_value, texture_usage

_T2D = ("Texture2D",)
_DATA_WITH_ALPHA_WASTE = ("orm", "mask", "roughness", "height")


def texture_dims(ctx):
    """源图尺寸（像素）。优先读注册表 Dimensions 标签（导入尺寸），读不到再问对象。"""
    dims = classify.parse_dimensions(ctx.tag("Dimensions"))
    if dims:
        return dims
    obj = ctx.obj
    return int(obj.blueprint_get_size_x()), int(obj.blueprint_get_size_y())


def _usage_spec(ctx):
    usage = texture_usage(ctx)
    if not usage:
        return None, None
    return usage, (ctx.cfg.get("texture.usages") or {}).get(usage)


def _set(ctx, prop, value, label=None):
    old = ctx.obj.get_editor_property(prop)
    ctx.obj.set_editor_property(prop, value)
    return f"{label or prop}: {enum_name(old)} -> {enum_name(value)}"


# ---------------------------------------------------------------- 尺寸

@rule("TEX-001", "texture", "error", "尺寸为 2 的幂", applies_to=_T2D,
      locked="非 2 的幂的贴图不能流送、生成不了完整 mip，部分平台不能压缩")
def tex_pot(ctx):
    """非 2 的幂的贴图不能生成完整 mip、不能流送，部分平台压缩格式也不支持。"""
    if ctx.cfg.get("texture.pot_exempt_ui", True) and texture_usage(ctx) == "ui":
        return
    w, h = texture_dims(ctx)
    if classify.is_power_of_two(w) and classify.is_power_of_two(h):
        return
    if enum_name(ctx.prop("power_of_two_mode")) != "NONE":
        return  # 已设置 Pad/Stretch 到 2 的幂，构建结果合规
    yield f"尺寸 {w}x{h} 不是 2 的幂", {"size": [w, h]}


@rule("TEX-002", "texture", "error", "尺寸不超过分档上限", applies_to=_T2D, fix="undoable")
def tex_max_size(ctx):
    """按用途分档（道具 / Hero / VFX / UI）限制最大尺寸；修复只设置 Maximum Texture Size，不改源图。"""
    tier = classify.texture_size_tier(ctx.object_path, ctx.cfg)
    limit = int((ctx.cfg.get("texture.max_size") or {}).get(tier, 2048))
    w, h = texture_dims(ctx)
    longest = max(w, h)
    cap = int(ctx.prop("max_texture_size") or 0)
    effective = min(longest, cap) if cap > 0 else longest
    if effective > limit:
        yield (f"长边 {longest}px（生效 {effective}px）超过 {tier} 档上限 {limit}px",
               {"limit": limit, "size": [w, h], "tier": tier})


@tex_max_size.fixer
def _fix_max_size(ctx, issue):
    return _set(ctx, "max_texture_size", int(issue.data["limit"]), "Maximum Texture Size")


# ---------------------------------------------------------------- 用途相关设置

@rule("TEX-003", "texture", "error", "sRGB 与用途一致", applies_to=_T2D, fix="undoable",
      locked="数据贴图开 sRGB 会被 gamma 校正，法线、粗糙度数值全错")
def tex_srgb(ctx):
    """颜色贴图开 sRGB；法线 / ORM / 遮罩等数据贴图必须关，否则数值被 gamma 校正，粗糙度、法线全错。"""
    usage, spec = _usage_spec(ctx)
    if not spec:
        return
    actual = bool(ctx.prop("srgb"))
    if actual != bool(spec["srgb"]):
        yield f"{usage} 贴图应 sRGB={spec['srgb']}，当前 {actual}", {"expected": bool(spec["srgb"])}


@tex_srgb.fixer
def _fix_srgb(ctx, issue):
    return _set(ctx, "srgb", bool(issue.data["expected"]), "sRGB")


@rule("TEX-004", "texture", "error", "压缩格式与用途一致", applies_to=_T2D, fix="undoable")
def tex_compression(ctx):
    """法线要 BC5（TC_Normalmap），ORM 要 TC_Masks，UI 要 UserInterface2D；用错会出现法线块状、遮罩串色。"""
    usage, spec = _usage_spec(ctx)
    if not spec:
        return
    actual = enum_name(ctx.prop("compression_settings"))
    allowed = spec.get("compression") or []
    if allowed and actual not in allowed:
        yield f"{usage} 贴图压缩应为 {' / '.join(allowed)}，当前 {actual}", {"expected": allowed[0]}


@tex_compression.fixer
def _fix_compression(ctx, issue):
    return _set(ctx, "compression_settings",
                enum_value(unreal.TextureCompressionSettings, issue.data["expected"]), "Compression")


@rule("TEX-005", "texture", "error", "法线贴图绿通道约定（DirectX / OpenGL）", applies_to=_T2D, fix="undoable")
def tex_normal_convention(ctx):
    """UE 用 DirectX 约定（Y-）。OpenGL 约定的法线（后缀 _N_GL 或 metadata ArtFlow.NormalConvention=OpenGL）
    必须勾 Flip Green Channel，反之不能勾。像素内容无法可靠判断方向，所以只检查「标注」与「设置」一致。"""
    usage = texture_usage(ctx)
    if usage not in ("normal", "normal_gl"):
        return
    is_gl = usage == "normal_gl" or ctx.metadata.get("ArtFlow.NormalConvention", "").lower() == "opengl"
    flip = bool(ctx.prop("flip_green_channel"))
    if flip != is_gl:
        yield (f"标注为 {'OpenGL' if is_gl else 'DirectX'} 法线，Flip Green Channel 应为 {is_gl}，当前 {flip}",
               {"expected": is_gl})


@tex_normal_convention.fixer
def _fix_normal_convention(ctx, issue):
    return _set(ctx, "flip_green_channel", bool(issue.data["expected"]), "Flip Green Channel")


@rule("TEX-006", "texture", "warning", "Texture Group 与用途一致", applies_to=_T2D, fix="undoable")
def tex_lod_group(ctx):
    """Texture Group 决定各平台的尺寸上限和流送池分配，法线放进 World 组会和颜色贴图抢同一份预算。"""
    usage, spec = _usage_spec(ctx)
    if not spec:
        return
    actual = enum_name(ctx.prop("lod_group"))
    allowed = spec.get("lod_group") or []
    if allowed and actual not in allowed:
        yield f"{usage} 贴图的 Texture Group 应为 {' / '.join(allowed)}，当前 {actual}", {"expected": allowed[0]}


@tex_lod_group.fixer
def _fix_lod_group(ctx, issue):
    return _set(ctx, "lod_group", enum_value(unreal.TextureGroup, issue.data["expected"]), "Texture Group")


@rule("TEX-007", "texture", "warning", "Mip 设置与用途一致", applies_to=_T2D, fix="undoable")
def tex_mips(ctx):
    """3D 贴图没有 mip 会闪烁、浪费带宽；UI 贴图生成 mip 是浪费内存且会发糊。"""
    usage = texture_usage(ctx)
    if not usage:
        return
    mip = enum_name(ctx.prop("mip_gen_settings"))
    if usage == "ui" and mip != "TMGS_NO_MIPMAPS":
        yield f"UI 贴图应不生成 mip，当前 {mip}", {"expected": "TMGS_NO_MIPMAPS"}
    elif usage != "ui" and mip == "TMGS_NO_MIPMAPS":
        yield "3D 贴图没有 mip（远处闪烁、无法流送）", {"expected": "TMGS_FROM_TEXTURE_GROUP"}


@tex_mips.fixer
def _fix_mips(ctx, issue):
    return _set(ctx, "mip_gen_settings", enum_value(unreal.TextureMipGenSettings, issue.data["expected"]), "Mip Gen")


@rule("TEX-008", "texture", "warning", "数据贴图没有多余的 Alpha", applies_to=_T2D, fix="undoable")
def tex_alpha_waste(ctx):
    """ORM / 遮罩贴图带 Alpha 会从 BC1 变成 BC3 / BC7，显存翻倍而 Alpha 根本没被采样。"""
    usage = texture_usage(ctx)
    if usage not in _DATA_WITH_ALPHA_WASTE:
        return
    has_alpha = (ctx.tag("HasAlphaChannel") or "").lower() == "true"
    if has_alpha and not bool(ctx.prop("compression_no_alpha")):
        yield f"{usage} 贴图带 Alpha 通道且未勾 Compress Without Alpha", {}


@tex_alpha_waste.fixer
def _fix_alpha(ctx, issue):
    return _set(ctx, "compression_no_alpha", True, "Compress Without Alpha")


@rule("TEX-009", "texture", "warning", "3D 贴图允许流送", applies_to=_T2D, fix="undoable")
def tex_never_stream(ctx):
    """Never Stream 的贴图整张常驻显存，只应用于 UI 或特殊用途。"""
    if texture_usage(ctx) == "ui":
        return
    if bool(ctx.prop("never_stream")):
        yield "勾选了 Never Stream，整张贴图会常驻显存"


@tex_never_stream.fixer
def _fix_stream(ctx, issue):
    return _set(ctx, "never_stream", False, "Never Stream")


@rule("TEX-010", "texture", "info", "虚拟纹理设置与项目一致", applies_to=_T2D, fix="undoable")
def tex_virtual_texture(ctx):
    """项目开了 VT 时，超大贴图（默认 >= 4096）建议走 VT；项目没开 VT 却勾了 VT 的贴图会退化。"""
    setting = ctx.cfg.get("texture.project_vt", "auto")
    project_vt = setting if isinstance(setting, bool) else (ctx.cache.cvar("r.VirtualTextures") or "0") != "0"
    vt = bool(ctx.prop("virtual_texture_streaming"))
    longest = max(texture_dims(ctx))
    min_size = int(ctx.cfg.get("texture.vt_min_size", 4096))
    if vt and not project_vt:
        yield "项目未启用虚拟纹理，但贴图勾了 Virtual Texture Streaming", {"expected": False}
    elif project_vt and not vt and longest >= min_size and texture_usage(ctx) != "ui":
        yield f"长边 {longest}px，项目已启用 VT，建议开启 Virtual Texture Streaming", {"expected": True}


@tex_virtual_texture.fixer
def _fix_vt(ctx, issue):
    refs = ctx.cache.referencers(ctx.package_name, soft=False)
    if refs:
        # 切换 VT 会改变材质里采样器类型，直接改属性会让引用它的材质编译失败
        raise RuntimeError(f"被 {len(refs)} 个资产引用，请在 Content Browser 里用「Convert to Virtual Texture」"
                           "一并转换材质采样器")
    return _set(ctx, "virtual_texture_streaming", bool(issue.data["expected"]), "Virtual Texture Streaming")


@rule("TEX-011", "texture", "info", "没有孤立贴图", applies_to=_T2D, on_save=False)
def tex_orphan(ctx):
    """没被任何资产引用的贴图通常是导入后忘了用或替换后忘了删，会被打进包里白占体积（如果目录被 cook）。"""
    if texture_usage(ctx) == "ui":
        return  # UI 贴图常被 C++ / 配置按路径加载，注册表里看不到引用
    if not ctx.cache.referencers(ctx.package_name, soft=True):
        yield "没有任何资产引用这张贴图"
