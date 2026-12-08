"""原子写操作：直接调用的写工具和 execute_plan 共用同一套实现（不重复写两遍）。

每个 op 的签名都是 op(scope, obj, **args) -> (target, action, undoable)：
- scope 为 None 表示 dry-run：只描述将要做什么，不改任何东西；
- scope 是 _common.WriteScope：先 scope.modify(obj) 登记进事务，再改。

计划里存的是 {"op": 名字, "target": 对象路径, "args": {...}}，执行时按名字在 OPS 里查函数，
所以计划可以落盘（JSON）留痕，也能在执行前原样展示给用户。
"""

from __future__ import annotations

import math
import random

import unreal

from . import _common as C

Result = tuple[str, str, bool]


def _mesh_sub():
    sub = unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem)
    return sub if sub is not None else unreal.EditorStaticMeshLibrary


def _undoable(scope, obj) -> bool:
    return True if scope is None else scope.modify(obj)


def _fmt(v) -> str:
    if isinstance(v, float):
        return f"{v:g}"
    if isinstance(v, unreal.LinearColor):
        return f"({v.r:g}, {v.g:g}, {v.b:g}, {v.a:g})"
    if isinstance(v, unreal.Object):
        return v.get_name()
    return str(v)


# ================================================================== 材质实例

def _mi_param_names(mi) -> dict[str, str]:
    """参数名 -> 类型（scalar / vector / texture），取自父材质链，用来提前发现拼错的参数名。"""
    mel = unreal.MaterialEditingLibrary
    out = {}
    for kind, fn in (("scalar", mel.get_scalar_parameter_names), ("vector", mel.get_vector_parameter_names),
                     ("texture", mel.get_texture_parameter_names)):
        for n in fn(mi) or []:
            out[str(n)] = kind
    return out


def mi_param(scope, mi, name: str, kind: str, value) -> Result:
    mel = unreal.MaterialEditingLibrary
    known = _mi_param_names(mi)
    if name not in known:
        raise ValueError(f"{mi.get_name()} 没有参数 {name!r}；可用参数：{', '.join(sorted(known)) or '无'}")
    if known[name] != kind:
        raise ValueError(f"{mi.get_name()} 的参数 {name} 是 {known[name]} 类型，不是 {kind}")
    if kind == "scalar":
        old = mel.get_material_instance_scalar_parameter_value(mi, name)
        value = float(value)
    elif kind == "vector":
        old = mel.get_material_instance_vector_parameter_value(mi, name)
    elif kind == "texture":
        old = mel.get_material_instance_texture_parameter_value(mi, name)
        if isinstance(value, str):
            value = C.load(value)
    else:
        raise ValueError(f"kind 只能是 scalar / vector / texture，收到 {kind!r}")
    action = f"{name}: {_fmt(old)} -> {_fmt(value)}"
    undoable = _undoable(scope, mi)
    if scope is not None:
        setter = {"scalar": mel.set_material_instance_scalar_parameter_value,
                  "vector": mel.set_material_instance_vector_parameter_value,
                  "texture": mel.set_material_instance_texture_parameter_value}[kind]
        setter(mi, name, value)
        mel.update_material_instance(mi)
    return mi.get_path_name(), action, undoable


# ================================================================== 静态网格

def mesh_lods(scope, mesh, lod_count: int, reduction: list[float]) -> Result:
    """reduction[i] 是 LOD i 保留的三角面比例（0–1）；LOD0 固定 1.0。"""
    if lod_count < 1 or lod_count > 8:
        raise ValueError("lod_count 取 1–8")
    pcts = [1.0] + [float(x) for x in reduction][: lod_count - 1]
    while len(pcts) < lod_count:
        pcts.append(round(pcts[-1] * 0.5, 4))
    if any(not 0 < p <= 1 for p in pcts):
        raise ValueError(f"reduction 每项取 (0, 1]，收到 {pcts}")
    old = int(mesh.get_num_lods())
    action = f"LOD {old} 级 -> {lod_count} 级（保留面数比例 {', '.join(f'{p:g}' for p in pcts)}）"
    undoable = _undoable(scope, mesh)
    if scope is not None:
        opt_cls = getattr(unreal, "StaticMeshReductionOptions", None) or unreal.EditorScriptingMeshReductionOptions
        set_cls = getattr(unreal, "StaticMeshReductionSettings", None) or unreal.EditorScriptingMeshReductionSettings
        settings = []
        for i, p in enumerate(pcts):
            s = set_cls()
            s.set_editor_property("percent_triangles", p)
            s.set_editor_property("screen_size", round(1.0 / (2 ** i), 4) if i else 1.0)
            settings.append(s)
        opts = opt_cls()
        opts.set_editor_property("auto_compute_lod_screen_size", True)
        opts.set_editor_property("reduction_settings", settings)
        n = _mesh_sub().set_lods(mesh, opts)
        if n != lod_count:
            raise RuntimeError(f"{mesh.get_name()} 生成 LOD 失败（返回 {n}）")
    return mesh.get_path_name(), action, undoable


def mesh_nanite(scope, mesh, enabled: bool) -> Result:
    old = bool(mesh.get_editor_property("nanite_settings").get_editor_property("enabled"))
    action = f"Nanite: {old} -> {enabled}"
    undoable = _undoable(scope, mesh)
    if scope is not None and old != enabled:
        from ..validation.rules._common import set_nanite_enabled
        set_nanite_enabled(mesh, enabled)
    return mesh.get_path_name(), action, undoable


_SHAPES = {"box": "BOX", "sphere": "SPHERE", "capsule": "CAPSULE", "kdop10x": "NDOP10_X",
           "kdop10y": "NDOP10_Y", "kdop10z": "NDOP10_Z", "kdop18": "NDOP18", "kdop26": "NDOP26"}


def mesh_collision(scope, mesh, shape: str, replace: bool) -> Result:
    key = shape.lower()
    if key not in _SHAPES:
        raise ValueError(f"shape 只能是 {' / '.join(_SHAPES)}，收到 {shape!r}")
    sub = _mesh_sub()
    old = int(sub.get_simple_collision_count(mesh))
    action = f"简单碰撞 {old} 个 -> " + (f"替换为 1 个 {key}" if replace else f"追加 1 个 {key}")
    undoable = _undoable(scope, mesh)
    if scope is not None:
        enum = getattr(unreal, "ScriptCollisionShapeType", None) or unreal.ScriptingCollisionShapeType
        if replace and old:
            sub.remove_collisions(mesh)
        if sub.add_simple_collisions(mesh, getattr(enum, _SHAPES[key])) < 0:
            raise RuntimeError(f"{mesh.get_name()} 添加碰撞失败")
    return mesh.get_path_name(), action, undoable


def mesh_lightmap(scope, mesh, dest_channel: int, resolution: int) -> Result:
    if resolution < 4 or resolution & (resolution - 1):
        raise ValueError("resolution 要是 2 的幂且 ≥ 4")
    old_idx = int(mesh.get_editor_property("light_map_coordinate_index"))
    old_res = int(mesh.get_editor_property("light_map_resolution"))
    action = f"光照贴图 UV{old_idx}/{old_res} -> 自动生成到 UV{dest_channel}/{resolution}"
    undoable = _undoable(scope, mesh)
    if scope is not None:
        sub = _mesh_sub()
        bs = sub.get_lod_build_settings(mesh, 0)
        bs.set_editor_property("generate_lightmap_u_vs", True)
        bs.set_editor_property("src_lightmap_index", 0)
        bs.set_editor_property("dst_lightmap_index", dest_channel)
        sub.set_lod_build_settings(mesh, 0, bs)
        mesh.set_editor_property("light_map_coordinate_index", dest_channel)
        mesh.set_editor_property("light_map_resolution", resolution)
    return mesh.get_path_name(), action, undoable


# ================================================================== 贴图

def tex_settings(scope, tex, srgb=None, compression: str = "", lod_group: str = "", max_size: int = -1) -> Result:
    parts, sets = [], []
    if srgb is not None:
        parts.append(f"sRGB {bool(tex.get_editor_property('srgb'))} -> {srgb}")
        sets.append(("srgb", bool(srgb)))
    if compression:
        enum = getattr(unreal.TextureCompressionSettings, compression, None)
        if enum is None:
            raise ValueError(f"未知压缩设置 {compression!r}（例：TC_DEFAULT / TC_NORMALMAP / TC_MASKS / TC_GRAYSCALE）")
        parts.append(f"压缩 {C.enum_name(tex.get_editor_property('compression_settings'))} -> {compression}")
        sets.append(("compression_settings", enum))
    if lod_group:
        enum = getattr(unreal.TextureGroup, lod_group, None)
        if enum is None:
            raise ValueError(f"未知 LOD 组 {lod_group!r}（例：TEXTUREGROUP_WORLD / TEXTUREGROUP_WORLD_NORMAL_MAP）")
        parts.append(f"LOD 组 {C.enum_name(tex.get_editor_property('lod_group'))} -> {lod_group}")
        sets.append(("lod_group", enum))
    if max_size >= 0:
        if max_size and max_size & (max_size - 1):
            raise ValueError("max_size 要是 2 的幂，0 表示不限制")
        parts.append(f"最大尺寸 {tex.get_editor_property('max_texture_size')} -> {max_size}")
        sets.append(("max_texture_size", int(max_size)))
    if not sets:
        raise ValueError("至少指定一项要改的设置")
    undoable = _undoable(scope, tex)
    if scope is not None:
        for k, v in sets:
            tex.set_editor_property(k, v)
    return tex.get_path_name(), "；".join(parts), undoable


# ================================================================== 场景

def _actor_sub():
    return unreal.get_editor_subsystem(unreal.EditorActorSubsystem)


def actor_ref(actor) -> str:
    return actor.get_path_name()


def resolve_actor(path: str):
    obj = unreal.find_object(None, path)
    if obj is None:
        raise ValueError(f"找不到 Actor：{path}（关卡切换过，或 Actor 已被删除）")
    return obj


def spawn(scope, asset, location: unreal.Vector, rotation: unreal.Rotator, label: str = "") -> Result:
    loc = f"({location.x:.0f}, {location.y:.0f}, {location.z:.0f})"
    if scope is None:
        return asset.get_path_name(), f"摆放到 {loc} cm，Yaw {rotation.yaw:g}°", True
    actor = _actor_sub().spawn_actor_from_object(asset, location, rotation)
    if actor is None:
        raise RuntimeError(f"无法摆放 {asset.get_name()}（不是可放进关卡的资产？）")
    if label:
        actor.set_actor_label(label)
    scope.touched += 1
    scope.created.append(actor.get_actor_label())
    return actor.get_actor_label(), f"摆放 {asset.get_name()} 到 {loc} cm", True


def actor_transform(scope, actor, location=None, rotation=None, scale=None, relative: bool = False) -> Result:
    old_l, old_r, old_s = actor.get_actor_location(), actor.get_actor_rotation(), actor.get_actor_scale3d()
    new_l, new_r, new_s = old_l, old_r, old_s
    if location is not None:
        new_l = old_l + location if relative else location
    if rotation is not None:
        new_r = unreal.Rotator(old_r.roll + rotation.roll, old_r.pitch + rotation.pitch, old_r.yaw + rotation.yaw) \
            if relative else rotation
    if scale is not None:
        new_s = unreal.Vector(old_s.x * scale.x, old_s.y * scale.y, old_s.z * scale.z) if relative else scale
    parts = []
    if new_l != old_l:
        parts.append(f"位置 {C.vec(old_l)} -> {C.vec(new_l)}")
    if new_r != old_r:
        parts.append(f"旋转 Yaw {old_r.yaw:.1f} -> {new_r.yaw:.1f}, Pitch {old_r.pitch:.1f} -> {new_r.pitch:.1f}, "
                     f"Roll {old_r.roll:.1f} -> {new_r.roll:.1f}")
    if new_s != old_s:
        parts.append(f"缩放 {C.vec(old_s)} -> {C.vec(new_s)}")
    undoable = _undoable(scope, actor)
    if scope is not None:
        root = actor.root_component
        if root is not None:
            scope.modify(root)
        actor.set_actor_location_and_rotation(new_l, new_r, False, False)
        actor.set_actor_scale3d(new_s)
    return actor.get_actor_label(), "；".join(parts) or "无变化", undoable


def snap_to_ground(scope, actor, max_drop_cm: float = 100000.0) -> Result:
    """向下射线找地面，让包围盒底面贴地。忽略自身。"""
    origin, extent = actor.get_actor_bounds(False)
    bottom = origin.z - extent.z
    loc = actor.get_actor_location()
    start = unreal.Vector(origin.x, origin.y, bottom + 1.0)
    end = unreal.Vector(origin.x, origin.y, bottom - max_drop_cm)
    world = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()
    channel = (unreal.TraceTypeQuery.ECC_VISIBILITY if "ECC_VISIBILITY" in dir(unreal.TraceTypeQuery)
               else unreal.TraceTypeQuery.TRACE_TYPE_QUERY1)
    hit = unreal.SystemLibrary.line_trace_single(world, start, end, channel, False, [actor],
                                                 unreal.DrawDebugTrace.NONE, True)
    impact, ground = _impact(hit)
    if impact is None:
        raise RuntimeError(f"{actor.get_actor_label()} 下方 {max_drop_cm:.0f} cm 内没有地面")
    dz = impact.z - bottom
    new = unreal.Vector(loc.x, loc.y, loc.z + dz)
    undoable = _undoable(scope, actor)
    if scope is not None:
        if actor.root_component is not None:
            scope.modify(actor.root_component)
        actor.set_actor_location(new, False, False)
    return actor.get_actor_label(), f"Z {loc.z:.1f} -> {new.z:.1f}（移动 {dz:+.1f} cm，落在 {ground} 上）", undoable


def _impact(hit):
    """line_trace_single 的 Python 返回值：没命中是 None，命中是 HitResult（字段经 to_tuple 读）。
    返回 (命中点, 命中的 Actor 标签)。"""
    if hit is None:
        return None, ""
    t = hit.to_tuple()  # (blocking_hit, initial_overlap, time, distance, location, impact_point, ..., hit_actor, ...)
    if not t[0]:
        return None, ""
    actor = next((x for x in t if isinstance(x, unreal.Actor)), None)
    return t[5], (actor.get_actor_label() if actor else "?")


def actor_mesh(scope, actor, mesh) -> Result:
    comp = actor.get_component_by_class(unreal.StaticMeshComponent)
    if comp is None:
        raise ValueError(f"{actor.get_actor_label()} 没有 StaticMeshComponent")
    old = comp.static_mesh
    undoable = _undoable(scope, comp)
    if scope is not None:
        comp.set_static_mesh(mesh)
    return actor.get_actor_label(), f"网格 {_fmt(old)} -> {mesh.get_name()}", undoable


def actor_material(scope, actor, slot: int, material) -> Result:
    comp = actor.get_component_by_class(unreal.MeshComponent)
    if comp is None:
        raise ValueError(f"{actor.get_actor_label()} 没有网格组件")
    n = comp.get_num_materials()
    if not 0 <= slot < n:
        raise ValueError(f"{actor.get_actor_label()} 只有 {n} 个材质槽（0–{n - 1}）")
    old = comp.get_material(slot)
    undoable = _undoable(scope, comp)
    if scope is not None:
        comp.set_material(slot, material)
    return actor.get_actor_label(), f"材质槽 {slot}: {_fmt(old)} -> {material.get_name()}", undoable


def delete_actor(scope, actor) -> Result:
    label = actor.get_actor_label()
    if scope is None:
        return label, "删除", True
    scope.touched += 1
    if not _actor_sub().destroy_actor(actor):
        raise RuntimeError(f"删除 {label} 失败")
    return label, "删除", True


# ================================================================== 网格摆放布局（纯计算，计划和直接调用共用）

def grid_positions(n: int, origin: unreal.Vector, columns: int, spacing_cm: float) -> list[unreal.Vector]:
    if columns < 1:
        raise ValueError("columns ≥ 1")
    if spacing_cm <= 0:
        raise ValueError("spacing_cm > 0")
    return [unreal.Vector(origin.x + (i % columns) * spacing_cm, origin.y + (i // columns) * spacing_cm, origin.z)
            for i in range(n)]


def random_transforms(n: int, yaw_range_deg: float, scale_min: float, scale_max: float, seed: int):
    if scale_min <= 0 or scale_max < scale_min:
        raise ValueError("要求 0 < scale_min ≤ scale_max")
    rng = random.Random(seed)
    out = []
    for _ in range(n):
        yaw = rng.uniform(-yaw_range_deg / 2, yaw_range_deg / 2) if yaw_range_deg > 0 else 0.0
        s = rng.uniform(scale_min, scale_max)
        out.append((round(yaw, 2), round(s, 4)))
    return out


def auto_spacing(assets) -> float:
    """按最大的网格包围盒估一个不重叠的间距（cm），留 30% 余量。"""
    longest = 100.0
    for a in assets:
        if isinstance(a, unreal.StaticMesh):
            box = a.get_bounding_box()
            size = box.max - box.min
            longest = max(longest, math.hypot(size.x, size.y))
    return round(longest * 1.3, -1)
