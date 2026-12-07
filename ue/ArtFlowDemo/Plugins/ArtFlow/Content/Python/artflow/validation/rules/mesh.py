"""静态网格规则 MESH-001 ~ MESH-017。

档位（prop_small / prop_medium / prop_large / hero / environment）决定三角面预算和尺寸范围，
判定顺序：metadata ArtFlow.AssetClass → 路径 → 包围盒长边（见 classify.mesh_tier）。
"""

from __future__ import annotations

import unreal

from .. import classify
from ..model import rule
from ._common import (is_translucent, max_extent_cm, mesh_subsystem, set_nanite_enabled, slot_materials,
                      static_lighting_enabled)

_SM = ("StaticMesh",)


def _nanite(mesh) -> bool:
    return bool(mesh.get_editor_property("nanite_settings").get_editor_property("enabled"))


def _lod_tris(mesh) -> list[int]:
    return [int(mesh.get_num_triangles(i)) for i in range(int(mesh.get_num_lods()))]


def _source_tris(mesh) -> int:
    """LOD0 源三角面数。Nanite 网格的渲染 LOD0 是 fallback 网格，要读 Nanite 数据。"""
    if _nanite(mesh):
        n = int(mesh.get_num_nanite_triangles())
        if n > 0:
            return n
    return int(mesh.get_num_triangles(0))


def tier_of(ctx):
    mesh = ctx.obj
    tier, source = classify.mesh_tier(ctx.object_path, ctx.metadata, max_extent_cm(mesh), ctx.cfg)
    return tier, source, (ctx.cfg.get("mesh.tiers") or {}).get(tier, {})


def _build_settings(mesh, lod=0):
    return mesh_subsystem().get_lod_build_settings(mesh, lod)


def _regenerate_lods(mesh, cfg) -> str:
    percents = cfg.get("mesh.lod_generate_percents") or [1.0, 0.5, 0.25]
    opts = unreal.StaticMeshReductionOptions()
    opts.set_editor_property("auto_compute_lod_screen_size", True)
    settings = []
    for p in percents:
        s = unreal.StaticMeshReductionSettings()
        s.set_editor_property("percent_triangles", float(p))
        settings.append(s)
    opts.set_editor_property("reduction_settings", settings)
    n = mesh_subsystem().set_lods(mesh, opts)
    if n < len(percents):
        raise RuntimeError(f"LOD 生成失败（得到 {n} 级）")
    return f"按 {percents} 重新生成 {n} 级 LOD（自动 Screen Size）"


# ---------------------------------------------------------------- 面数与 LOD

@rule("MESH-001", "mesh", "error", "LOD0 三角面数不超过档位预算", applies_to=_SM)
def mesh_tri_budget(ctx):
    tier, source, spec = tier_of(ctx)
    budget = int(spec.get("max_tris", 0))
    tris = _source_tris(ctx.obj)
    if budget and tris > budget:
        yield (f"LOD0 {tris} 三角面，超过 {tier} 档预算 {budget}（档位来源：{source}）",
               {"tris": tris, "budget": budget, "tier": tier})


@rule("MESH-002", "mesh", "error", "非 Nanite 网格 LOD 数量足够", applies_to=_SM, fix="undoable")
def mesh_lod_count(ctx):
    if _nanite(ctx.obj):
        return
    need = int(ctx.cfg.get("mesh.min_lods", 3))
    have = int(ctx.obj.get_num_lods())
    if have < need:
        yield f"只有 {have} 级 LOD，至少需要 {need} 级", {"have": have, "need": need}


@mesh_lod_count.fixer
def _fix_lod_count(ctx, issue):
    return _regenerate_lods(ctx.obj, ctx.cfg)


@rule("MESH-003", "mesh", "warning", "LOD 面数逐级递减", applies_to=_SM)
def mesh_lod_ratio(ctx):
    """每级 LOD 面数应明显少于上一级，否则切 LOD 只有开销没有收益。"""
    if _nanite(ctx.obj):
        return
    ratio = float(ctx.cfg.get("mesh.lod_max_ratio", 0.6))
    for lod, cur, prev in classify.lod_ratio_violations(_lod_tris(ctx.obj), ratio):
        yield f"LOD{lod} {cur} 面 > LOD{lod - 1} {prev} 面 × {ratio}", {"lod": lod}


@rule("MESH-004", "mesh", "warning", "LOD Screen Size 逐级递减", applies_to=_SM, fix="undoable")
def mesh_lod_screen_size(ctx):
    mesh = ctx.obj
    if _nanite(mesh) or mesh.get_num_lods() < 2 or mesh.is_lod_screen_size_auto_computed():
        return
    sizes = [float(s) for s in mesh_subsystem().get_lod_screen_sizes(mesh)]
    bad = [i for i in range(1, len(sizes)) if not (0.0 < sizes[i] < sizes[i - 1])]
    if bad:
        yield f"Screen Size 未逐级递减：{[round(s, 3) for s in sizes]}", {"sizes": sizes}


@mesh_lod_screen_size.fixer
def _fix_screen_size(ctx, issue):
    return _regenerate_lods(ctx.obj, ctx.cfg)


# ---------------------------------------------------------------- 碰撞

@rule("MESH-005", "mesh", "error", "有简单碰撞且不用复杂碰撞代替", applies_to=_SM, fix="undoable")
def mesh_collision(ctx):
    """没有简单碰撞的道具角色会穿过去；Use Complex As Simple 会让物理逐三角形计算。"""
    mesh = ctx.obj
    body = mesh.get_editor_property("body_setup")
    count = int(mesh_subsystem().get_simple_collision_count(mesh)) + int(mesh_subsystem().get_convex_collision_count(mesh))
    flag = body.get_editor_property("collision_trace_flag") if body else None
    if flag == unreal.CollisionTraceFlag.CTF_USE_COMPLEX_AS_SIMPLE:
        yield "碰撞设置为 Use Complex As Simple", {"complex_as_simple": True, "count": count}
    elif count == 0:
        yield "没有简单碰撞", {"complex_as_simple": False, "count": 0}


@mesh_collision.fixer
def _fix_collision(ctx, issue):
    mesh = ctx.obj
    actions = []
    body = mesh.get_editor_property("body_setup")
    if body and body.get_editor_property("collision_trace_flag") == unreal.CollisionTraceFlag.CTF_USE_COMPLEX_AS_SIMPLE:
        body.modify()
        body.set_editor_property("collision_trace_flag", unreal.CollisionTraceFlag.CTF_USE_DEFAULT)
        actions.append("Collision Complexity -> Default")
    sub = mesh_subsystem()
    if sub.get_simple_collision_count(mesh) + sub.get_convex_collision_count(mesh) == 0:
        p = ctx.cfg.get("mesh.convex_fix") or {}
        ok = sub.set_convex_decomposition_collisions(mesh, int(p.get("hull_count", 4)),
                                                    int(p.get("max_hull_verts", 16)),
                                                    int(p.get("hull_precision", 100000)))
        if not ok:
            raise RuntimeError("凸包分解失败")
        actions.append(f"凸包分解生成 {sub.get_convex_collision_count(mesh)} 个凸包")
    return "；".join(actions) or "无需修改"


@rule("MESH-006", "mesh", "warning", "简单碰撞凸包数量不过多", applies_to=_SM)
def mesh_hull_count(ctx):
    limit = int(ctx.cfg.get("mesh.max_convex_hulls", 8))
    n = int(mesh_subsystem().get_convex_collision_count(ctx.obj))
    if n > limit:
        yield f"{n} 个凸包，超过 {limit}（物理开销随凸包数线性增长）", {"count": n}


# ---------------------------------------------------------------- UV 与光照贴图

@rule("MESH-007", "mesh", "error", "存在 UV0", applies_to=_SM)
def mesh_uv0(ctx):
    """注意：引擎构建时总会保留至少一个 UV 通道，「通道存在但全是 0」这种情况 Python 读不到 UV 值，查不出来。"""
    if int(mesh_subsystem().get_num_uv_channels(ctx.obj, 0)) < 1:
        yield "LOD0 没有 UV 通道"


@rule("MESH-008", "mesh", "error", "光照贴图 UV 有效（静态光照项目）", applies_to=_SM, fix="undoable")
def mesh_lightmap_uv(ctx):
    mesh = ctx.obj
    if _nanite(mesh) or not static_lighting_enabled(ctx):
        return
    sub = mesh_subsystem()
    channels = int(sub.get_num_uv_channels(mesh, 0))   # 源数据（MeshDescription）的 UV 通道数
    index = int(mesh.get_editor_property("light_map_coordinate_index"))
    bs = sub.get_lod_build_settings(mesh, 0)
    if bool(bs.get_editor_property("generate_lightmap_u_vs")):
        # Generate Lightmap UVs 在构建时写到 dst 通道，源数据里看不到这个通道
        src, dst = int(bs.get_editor_property("src_lightmap_index")), int(bs.get_editor_property("dst_lightmap_index"))
        if src >= channels:
            yield f"Generate Lightmap UVs 的源通道 UV{src} 不存在（只有 {channels} 个 UV 通道）", {"index": index}
            return
        if index == dst and dst > 0:
            return
        channels = max(channels, dst + 1)
    if index >= channels:
        yield f"Light Map Coordinate Index={index}，但只有 {channels} 个 UV 通道", {"index": index}
    elif index == 0:
        yield "光照贴图使用 UV0（贴图 UV 通常有重叠，烘焙会出错），应使用独立的 UV1", {"index": index}


@mesh_lightmap_uv.fixer
def _fix_lightmap_uv(ctx, issue):
    mesh = ctx.obj
    sub = mesh_subsystem()
    settings = sub.get_lod_build_settings(mesh, 0)
    settings.set_editor_property("generate_lightmap_u_vs", True)
    settings.set_editor_property("src_lightmap_index", 0)
    settings.set_editor_property("dst_lightmap_index", 1)
    sub.set_lod_build_settings(mesh, 0, settings)
    mesh.set_editor_property("light_map_coordinate_index", 1)
    return "开启 Generate Lightmap UVs（UV0 -> UV1），Light Map Coordinate Index=1"


@rule("MESH-009", "mesh", "warning", "光照贴图分辨率合理", applies_to=_SM, fix="undoable")
def mesh_lightmap_res(ctx):
    mesh = ctx.obj
    if _nanite(mesh) or not static_lighting_enabled(ctx):
        return
    lo, hi = ctx.cfg.get("mesh.lightmap_resolution") or [16, 256]
    res = int(mesh.get_editor_property("light_map_resolution"))
    if not classify.is_power_of_two(res) or not (lo <= res <= hi):
        yield f"Light Map Resolution={res}，应为 {lo}–{hi} 之间的 2 的幂", {"resolution": res}


@mesh_lightmap_res.fixer
def _fix_lightmap_res(ctx, issue):
    lo, hi = ctx.cfg.get("mesh.lightmap_resolution") or [16, 256]
    res = int(issue.data.get("resolution") or 0)
    target = int(ctx.cfg.get("mesh.lightmap_fix_resolution", 64))
    if res > 0:
        p = 1
        while p * 2 <= res:
            p *= 2
        target = min(max(p, lo), hi)
    ctx.obj.set_editor_property("light_map_resolution", target)
    return f"Light Map Resolution {res} -> {target}"


@rule("MESH-010", "mesh", "info", "UV 通道数不过多", applies_to=_SM, fix="irreversible")
def mesh_uv_count(ctx):
    """每多一个 UV 通道，每个顶点多 4–8 字节。
    修复归为不可撤销：删 UV 通道改的是 MeshDescription，UE 5.8 实测 Ctrl+Z 恢复不了。"""
    limit = int(ctx.cfg.get("mesh.max_uv_channels", 3))
    n = int(mesh_subsystem().get_num_uv_channels(ctx.obj, 0))
    if n > limit:
        yield f"{n} 个 UV 通道，超过 {limit}", {"count": n, "limit": limit}


@mesh_uv_count.fixer
def _fix_uv_count(ctx, issue):
    mesh, sub = ctx.obj, mesh_subsystem()
    limit = int(issue.data["limit"])
    keep_lm = int(mesh.get_editor_property("light_map_coordinate_index"))
    if keep_lm >= limit:
        raise RuntimeError(f"光照贴图使用 UV{keep_lm}，删除多余通道会破坏光照贴图，请先处理 MESH-008")
    removed = 0
    for lod in range(int(mesh.get_num_lods())):
        while int(sub.get_num_uv_channels(mesh, lod)) > limit:
            if not sub.remove_uv_channel(mesh, lod, int(sub.get_num_uv_channels(mesh, lod)) - 1):
                raise RuntimeError(f"删除 LOD{lod} 的 UV 通道失败")
            removed += 1
    return f"删除 {removed} 个多余 UV 通道"


# ---------------------------------------------------------------- Nanite

@rule("MESH-011", "mesh", "warning", "高面数不透明网格开启 Nanite", applies_to=_SM, fix="undoable")
def mesh_nanite_needed(ctx):
    mesh = ctx.obj
    threshold = int(ctx.cfg.get("mesh.nanite_tri_threshold", 20000))
    if _nanite(mesh):
        return
    tris = int(mesh.get_num_triangles(0))
    if tris >= threshold and not any(is_translucent(m) for m in slot_materials(mesh)):
        yield f"{tris} 三角面的不透明网格未开 Nanite（阈值 {threshold}）", {"tris": tris}


@mesh_nanite_needed.fixer
def _fix_nanite(ctx, issue):
    set_nanite_enabled(ctx.obj, True)
    return "开启 Nanite"


@rule("MESH-012", "mesh", "error", "Nanite 网格不使用半透明材质", applies_to=_SM,
      locked="Nanite 不支持半透明，运行时这部分不会按预期渲染")
def mesh_nanite_translucent(ctx):
    """Nanite 不支持半透明，这些材质槽会退回 fallback 网格或渲染异常。"""
    mesh = ctx.obj
    if not _nanite(mesh):
        return
    bad = [m.get_name() for m in slot_materials(mesh) if is_translucent(m)]
    if bad:
        yield f"开启了 Nanite，但材质槽使用半透明材质：{', '.join(bad)}", {"materials": bad}


# ---------------------------------------------------------------- 变换与尺度

@rule("MESH-013", "mesh", "warning", "Pivot 在底部中心", applies_to=_SM)
def mesh_pivot(ctx):
    """摆放道具时 Pivot 在底部中心才能直接贴地、按网格对齐。Python 改不了网格顶点原点，交给 DCC（P3 的 Blender 脚本）。"""
    box = ctx.obj.get_bounding_box()
    tol = float(ctx.cfg.get("mesh.pivot_tolerance_cm", 1.0))
    cx, cy = (box.min.x + box.max.x) / 2, (box.min.y + box.max.y) / 2
    if abs(box.min.z) > tol or abs(cx) > tol or abs(cy) > tol:
        yield (f"Pivot 不在底部中心：包围盒底面中心相对原点偏移 ({cx:.1f}, {cy:.1f}, {box.min.z:.1f}) cm",
               {"offset": [cx, cy, box.min.z]})


@rule("MESH-014", "mesh", "error", "尺度合理（抓单位错误）", applies_to=_SM)
def mesh_scale(ctx):
    """常见事故：从 DCC 以米为单位导出，进 UE 后小了 100 倍。"""
    tier, source, spec = tier_of(ctx)
    size = max_extent_cm(ctx.obj)
    lo, hi = (spec.get("size_cm") if source != "size" else None) or ctx.cfg.get("mesh.sanity_size_cm") or [2, 20000]
    if not (lo <= size <= hi):
        yield (f"包围盒长边 {size:.1f} cm，不在 {tier} 档合理范围 {lo}–{hi} cm（档位来源：{source}）",
               {"size_cm": size, "range": [lo, hi]})


# ---------------------------------------------------------------- 材质槽与切线

@rule("MESH-015", "mesh", "warning", "材质槽数量不过多", applies_to=_SM)
def mesh_slot_count(ctx):
    """每个材质槽是一次 draw call（非 Nanite）。"""
    limit = int(ctx.cfg.get("mesh.max_material_slots", 4))
    n = len(ctx.obj.get_editor_property("static_materials"))
    if n > limit:
        yield f"{n} 个材质槽，超过 {limit}", {"count": n}


@rule("MESH-016", "mesh", "error", "材质槽没有空槽或默认材质", applies_to=_SM)
def mesh_slot_material(ctx):
    forbidden = set(ctx.cfg.get("mesh.forbidden_materials") or [])
    for idx, slot in enumerate(ctx.obj.get_editor_property("static_materials")):
        mat = slot.get_editor_property("material_interface")
        name = str(slot.get_editor_property("material_slot_name"))
        if mat is None:
            yield f"材质槽 {idx}（{name}）为空，运行时显示 WorldGrid", {"slot": idx}
        elif mat.get_path_name() in forbidden:
            yield f"材质槽 {idx}（{name}）使用引擎默认材质 {mat.get_name()}", {"slot": idx}


@rule("MESH-017", "mesh", "warning", "使用 MikkTSpace 切线", applies_to=_SM, fix="undoable")
def mesh_mikk(ctx):
    """烘焙器（Substance、Marmoset、Blender）都用 MikkTSpace；切线算法不一致会让法线贴图出现接缝和明暗错误。"""
    settings = _build_settings(ctx.obj)
    if not bool(settings.get_editor_property("use_mikk_t_space")):
        yield "LOD0 构建设置未开启 Use MikkTSpace"


@mesh_mikk.fixer
def _fix_mikk(ctx, issue):
    sub = mesh_subsystem()
    for lod in range(int(ctx.obj.get_num_lods())):
        settings = sub.get_lod_build_settings(ctx.obj, lod)
        settings.set_editor_property("use_mikk_t_space", True)
        sub.set_lod_build_settings(ctx.obj, lod, settings)
    return "所有 LOD 开启 Use MikkTSpace"
