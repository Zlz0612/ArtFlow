"""Blender 无头网格处理：生成的高模 → 引擎可用的道具（在 Blender 4.2 内运行）。

用法（容器内）：
    blender -b --factory-startup -P process_mesh.py -- \
        --input mesh.glb --out-dir out --name SM_Crate \
        [--concept input.png] [--target-tris 5000] [--target-height-m 1.0] \
        [--lods 0.5,0.25] [--collision box|convex|decomp|none] [--max-hulls 8] \
        [--texture-size 1024] [--bake-samples 16] [--min-proj-iou 0.5] [--save-blend]

步骤（每步打印统计：三角面数、顶点数、包围盒尺寸（米）、UV 重叠比例）：
    import → clean → scale_pivot → decimate → uv → bake → collision → lods → export
输出（out-dir）：
    <name>.fbx              LOD0 + UCX_<name>_NN 碰撞体
    <name>_LOD1.fbx ...     其余 LOD（Blender 的 FBX 导出不支持 LOD Group，所以每级单独一个文件）
    bake_basecolor.png      BaseColor（sRGB）
    bake_normal_gl.png      切线空间法线，Blender 烘焙结果为 OpenGL 约定（Y+，绿色朝上）
                            —— 转 DirectX 由 orchestrator 的 Pillow 步骤做，这里不动
    bake_ao.png             环境光遮蔽（线性）
    report.json             每步统计和耗时

坐标约定：Blender Z 朝上、单位米；导出 FBX 用 FBX_SCALE_UNITS，UE 里 1 米 = 100 uu。
Pivot 在底面中心（Z=0 落地，XY 居中），UE 里直接摆在地面上。
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
import time
from pathlib import Path

import bmesh
import bpy
import numpy as np
from mathutils import Vector

REPORT: dict = {"steps": [], "warnings": []}


def log(msg: str) -> None:
    print(f"[ArtFlow] {msg}", flush=True)


def warn(msg: str) -> None:
    REPORT["warnings"].append(msg)
    log(f"警告：{msg}")


# ---------------------------------------------------------------- 统计
def tri_count(obj) -> int:
    obj.data.calc_loop_triangles()
    return len(obj.data.loop_triangles)


def bbox_size(obj) -> list[float]:
    co = np.empty(len(obj.data.vertices) * 3, np.float32)
    obj.data.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3)
    m = np.array(obj.matrix_world)[:3, :3]
    w = co @ m.T + np.array(obj.matrix_world.translation)
    return [round(float(x), 4) for x in (w.max(0) - w.min(0))] if len(w) else [0, 0, 0]


def uv_stats(obj, res: int = 256) -> dict:
    """把 UV 三角形栅格化到 res×res 网格，统计被覆盖两次以上的像素占比（=重叠比例）。

    重叠会导致烘焙互相覆盖、光照贴图串色；Smart UV 正常情况下应为 0（<0.5% 视为栅格化误差）。
    """
    me = obj.data
    if not me.uv_layers:
        return {"uv_layers": 0}
    me.calc_loop_triangles()
    uv = np.empty(len(me.loops) * 2, np.float32)
    me.uv_layers.active.data.foreach_get("uv", uv)
    uv = uv.reshape(-1, 2)
    tris = np.empty(len(me.loop_triangles) * 3, np.int32)
    me.loop_triangles.foreach_get("loops", tris)
    tri_uv = uv[tris.reshape(-1, 3)]                                 # T×3×2
    oob = float(((tri_uv < -1e-4) | (tri_uv > 1 + 1e-4)).any(axis=(1, 2)).mean()) if len(tri_uv) else 0.0
    cover = np.zeros((res, res), np.uint16)
    p = np.clip(tri_uv, 0, 1) * res - 0.5
    eps = 1e-6
    for a, b, c in p:
        x0, y0 = np.floor(np.minimum(np.minimum(a, b), c)).astype(int)
        x1, y1 = np.ceil(np.maximum(np.maximum(a, b), c)).astype(int)
        x0, y0, x1, y1 = max(x0, 0), max(y0, 0), min(x1, res - 1), min(y1, res - 1)
        if x1 < x0 or y1 < y0:
            continue
        ys, xs = np.mgrid[y0:y1 + 1, x0:x1 + 1]
        d = (b[1] - c[1]) * (a[0] - c[0]) + (c[0] - b[0]) * (a[1] - c[1])
        if abs(d) < 1e-12:
            continue
        l1 = ((b[1] - c[1]) * (xs - c[0]) + (c[0] - b[0]) * (ys - c[1])) / d
        l2 = ((c[1] - a[1]) * (xs - c[0]) + (a[0] - c[0]) * (ys - c[1])) / d
        inside = (l1 > eps) & (l2 > eps) & (1 - l1 - l2 > eps)
        cover[ys[inside], xs[inside]] += 1
    used = int((cover > 0).sum())
    over = int((cover > 1).sum())
    return {"uv_layers": len(me.uv_layers), "uv_coverage": round(used / res / res, 4),
            "uv_overlap": round(over / max(used, 1), 4), "uv_out_of_bounds": round(oob, 4)}


def record(step: str, t0: float, obj=None, **extra) -> dict:
    row = {"step": step, "duration_s": round(time.perf_counter() - t0, 2)}
    if obj is not None:
        row.update(tris=tri_count(obj), verts=len(obj.data.vertices), bbox_m=bbox_size(obj))
        if obj.data.uv_layers:
            row.update(uv_stats(obj))
    row.update(extra)
    REPORT["steps"].append(row)
    shown = {k: v for k, v in row.items() if k != "step"}
    log(f"[{step}] {json.dumps(shown, ensure_ascii=False)}")
    return row


# ---------------------------------------------------------------- 工具
def select_only(*objs, active=None) -> None:
    bpy.ops.object.select_all(action="DESELECT")
    for o in objs:
        o.select_set(True)
    bpy.context.view_layer.objects.active = active or objs[0]


def duplicate(obj, name: str):
    new = obj.copy()
    new.data = obj.data.copy()
    new.name = new.data.name = name
    bpy.context.collection.objects.link(new)
    return new


def apply_modifier(obj, mod) -> None:
    select_only(obj)
    bpy.ops.object.modifier_apply(modifier=mod.name)


def decimate_to(obj, target_tris: int) -> None:
    cur = tri_count(obj)
    if cur <= target_tris:
        return
    mod = obj.modifiers.new("Decimate", "DECIMATE")
    mod.decimate_type = "COLLAPSE"
    mod.ratio = target_tris / cur
    mod.use_collapse_triangulate = True
    apply_modifier(obj, mod)


def mesh_from_pydata(name: str, verts, faces):
    me = bpy.data.meshes.new(name)
    me.from_pydata([tuple(v) for v in verts], [], [tuple(f) for f in faces])
    me.update()
    obj = bpy.data.objects.new(name, me)
    bpy.context.collection.objects.link(obj)
    return obj


# ---------------------------------------------------------------- 步骤
def step_import(path: str):
    t0 = time.perf_counter()
    bpy.ops.wm.read_factory_settings(use_empty=True)
    if path.lower().endswith(".fbx"):
        bpy.ops.import_scene.fbx(filepath=path)
    else:
        bpy.ops.import_scene.gltf(filepath=path)
    # UE 导出的 FBX 可能带碰撞体，不能当成模型表面
    meshes = [o for o in bpy.context.scene.objects
              if o.type == "MESH" and not o.name.startswith(("UCX_", "UBX_", "USP_", "UCP_", "MCDCX_"))]
    if not meshes:
        raise RuntimeError(f"{path} 里没有网格")
    select_only(*meshes)
    if len(meshes) > 1:
        bpy.ops.object.join()
    obj = bpy.context.view_layer.objects.active
    # glTF 导入会带一个父级空物体 / 旋转：全部烘进顶点
    bpy.ops.object.parent_clear(type="CLEAR_KEEP_TRANSFORM")
    bpy.ops.object.transform_apply(location=True, rotation=True, scale=True)
    for o in list(bpy.context.scene.objects):
        if o is not obj:
            bpy.data.objects.remove(o)
    obj.name = "HIGH"
    record("import", t0, obj, has_texture=any(n.type == "TEX_IMAGE" for m in obj.data.materials if m
                                              and m.use_nodes for n in m.node_tree.nodes))
    return obj


def step_clean(obj, min_part_ratio: float) -> None:
    """合并重复点、删掉小碎片、统一法线朝外。

    小碎片：生成模型经常在主体外漂着几个小块（marching cubes 的噪声），按连通块的面数占比过滤。
    """
    t0 = time.perf_counter()
    bm = bmesh.new()
    bm.from_mesh(obj.data)
    size = max(bbox_size(obj)) or 1.0
    merged = len(bm.verts)
    bmesh.ops.remove_doubles(bm, verts=bm.verts, dist=size * 1e-5)
    merged -= len(bm.verts)
    # 连通块：并查集
    bm.verts.index_update()
    parent = list(range(len(bm.verts)))

    def find(i):
        while parent[i] != i:
            parent[i] = parent[parent[i]]
            i = parent[i]
        return i
    for e in bm.edges:
        a, b = find(e.verts[0].index), find(e.verts[1].index)
        if a != b:
            parent[a] = b
    comp_faces: dict[int, list] = {}
    for f in bm.faces:
        comp_faces.setdefault(find(f.verts[0].index), []).append(f)
    total = len(bm.faces)
    removed_parts = 0
    removed_faces = 0
    for faces in comp_faces.values():
        if len(faces) < total * min_part_ratio:
            removed_parts += 1
            removed_faces += len(faces)
            bmesh.ops.delete(bm, geom=faces, context="FACES")
    loose = [v for v in bm.verts if not v.link_faces]
    bmesh.ops.delete(bm, geom=loose, context="VERTS")
    bmesh.ops.recalc_face_normals(bm, faces=bm.faces)
    bm.to_mesh(obj.data)
    bm.free()
    obj.data.update()
    record("clean", t0, obj, merged_verts=merged, parts=len(comp_faces), removed_parts=removed_parts,
           removed_faces=removed_faces)


def step_scale_pivot(obj, target_height: float) -> float:
    """等比缩放到目标高度（Z），Pivot 放到底面中心。返回缩放系数。"""
    t0 = time.perf_counter()
    co = np.empty(len(obj.data.vertices) * 3, np.float32)
    obj.data.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3)
    lo, hi = co.min(0), co.max(0)
    height = float(hi[2] - lo[2]) or 1.0
    s = target_height / height
    center = np.array([(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, lo[2]], np.float32)
    co = (co - center) * s
    obj.data.vertices.foreach_set("co", co.ravel())
    obj.data.update()
    record("scale_pivot", t0, obj, scale=round(s, 5), source_height=round(height, 4))
    return s


def step_decimate(high, target_tris: int):
    t0 = time.perf_counter()
    low = duplicate(high, "LOW")
    decimate_to(low, target_tris)
    bm = bmesh.new()
    bm.from_mesh(low.data)
    bmesh.ops.triangulate(bm, faces=bm.faces)
    bm.to_mesh(low.data)
    bm.free()
    select_only(low)
    bpy.ops.object.shade_smooth_by_angle(angle=math.radians(60))
    record("decimate", t0, low, target_tris=target_tris)
    return low


def step_uv(obj, margin: float) -> None:
    t0 = time.perf_counter()
    select_only(obj)
    obj.data.uv_layers.new(name="UVMap")
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.uv.smart_project(angle_limit=math.radians(66), island_margin=margin, area_weight=0.0,
                             correct_aspect=True, scale_to_bounds=False)
    bpy.ops.uv.pack_islands(rotate=True, margin=margin)
    bpy.ops.object.mode_set(mode="OBJECT")
    row = record("uv", t0, obj, method="smart_project+pack")
    if row.get("uv_overlap", 0) > 0.005:
        warn(f"UV 重叠 {row['uv_overlap']:.1%}，烘焙会互相覆盖")


# ---------------------------------------------------------------- 烘焙
def _load_rgba(png: str) -> np.ndarray:
    img = bpy.data.images.load(png)
    w, h = img.size
    px = np.empty(w * h * 4, np.float32)
    img.pixels.foreach_get(px)                                   # Blender 像素从下往上
    bpy.data.images.remove(img)
    return px.reshape(h, w, 4)


def _push_pull_fill(rgb: np.ndarray, known: np.ndarray) -> np.ndarray:
    """把 known=False 的像素用最近的已知颜色填上（push-pull 金字塔）。

    meshgen 抠图后的概念图背景是 RGBA(0,0,0,0)；概念图是三分之四视角，而投影是正面平行投影，
    模型剪影总有一部分落在 alpha 外。不填的话，这些面会采到纯黑（P3 首轮验收里弹药箱 BaseColor 54% 是黑的）。
    """
    levels = []
    c, m = rgb * known[..., None], known.astype(np.float32)
    while min(c.shape[:2]) > 1:
        levels.append((c, m))
        h, w = c.shape[:2]
        h2, w2 = (h + 1) // 2, (w + 1) // 2
        cp = np.zeros((h2 * 2, w2 * 2, 3), np.float32)
        mp = np.zeros((h2 * 2, w2 * 2), np.float32)
        cp[:h, :w], mp[:h, :w] = c, m
        c = cp.reshape(h2, 2, w2, 2, 3).sum((1, 3))
        m = mp.reshape(h2, 2, w2, 2).sum((1, 3))
    col = c / np.maximum(m, 1e-8)[..., None]
    for c_l, m_l in reversed(levels):
        h, w = c_l.shape[:2]
        up = np.repeat(np.repeat(col, 2, 0), 2, 1)[:h, :w]
        col = np.where((m_l > 1e-8)[..., None], c_l / np.maximum(m_l, 1e-8)[..., None], up)
    return col


def _alpha_mask(px: np.ndarray, res: int = 128):
    h, w = px.shape[:2]
    a = px[..., 3] > 0.5
    ys, xs = np.nonzero(a)
    if len(xs) == 0:
        return None, None
    box = (xs.min() / w, ys.min() / h, (xs.max() + 1) / w, (ys.max() + 1) / h)
    crop = a[ys.min():ys.max() + 1, xs.min():xs.max() + 1]
    yi = (np.linspace(0, crop.shape[0] - 1, res)).astype(int)
    xi = (np.linspace(0, crop.shape[1] - 1, res)).astype(int)
    return box, crop[np.ix_(yi, xi)]


def _silhouette(co: np.ndarray, axis_u: int, res: int = 128) -> np.ndarray:
    u, v = co[:, axis_u], co[:, 2]
    u = (u - u.min()) / max(np.ptp(u), 1e-6)
    v = (v - v.min()) / max(np.ptp(v), 1e-6)
    grid = np.zeros((res, res), bool)
    grid[(v * (res - 1)).astype(int), (u * (res - 1)).astype(int)] = True
    # 顶点散点膨胀 2 像素，近似填满面
    for _ in range(2):
        g = grid.copy()
        g[1:] |= grid[:-1]; g[:-1] |= grid[1:]; g[:, 1:] |= grid[:, :-1]; g[:, :-1] |= grid[:, 1:]
        grid = g
    return grid


def _srgb_to_linear(c: np.ndarray) -> np.ndarray:
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def projection_weights(high, view: np.ndarray, cos_lo: float, cos_hi: float) -> tuple[np.ndarray, dict]:
    """每个顶点「该不该用概念图颜色」的权重 0–1。

    - 朝向：顶点法线与「指向观察者」方向的夹角余弦在 [cos_lo, cos_hi] 间平滑过渡；
      背面、侧面（掠射角）权重为 0 —— 平行投影在这些面上只会得到镜像或拉伸的颜色。
    - 遮挡：朝向观察者的顶点再往观察者方向打一条射线，打到自身其他部分说明被挡住
      （例如椅子后腿被前腿挡住），权重为 0 —— 否则它会拿到前面那个部件的颜色，看起来就是「错位」。
    """
    from mathutils.bvhtree import BVHTree

    me = high.data
    n = len(me.vertices)
    co = np.empty(n * 3, np.float32)
    me.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3)
    nrm = np.empty(n * 3, np.float32)
    me.vertices.foreach_get("normal", nrm)
    nrm = nrm.reshape(-1, 3)
    facing = nrm @ view
    w = np.clip((facing - cos_lo) / max(cos_hi - cos_lo, 1e-6), 0.0, 1.0)
    w = w * w * (3 - 2 * w)                                       # smoothstep，过渡更柔和

    bvh = BVHTree.FromPolygons([tuple(v) for v in co], [tuple(p.vertices) for p in me.polygons])
    eps = max(bbox_size(high)) * 1e-3
    d = Vector(view.tolist())
    occluded = 0
    cand = np.nonzero(w > 0)[0]
    for i in cand:
        hit = bvh.ray_cast(Vector(co[i].tolist()) + d * eps, d)
        if hit[0] is not None:
            w[i] = 0.0
            occluded += 1
    stats = {"projection_facing_ratio": round(float(len(cand)) / max(n, 1), 3),
             "projection_occluded_ratio": round(occluded / max(n, 1), 3),
             "projection_weighted_ratio": round(float(w.mean()), 3)}
    return w.astype(np.float32), stats


def project_concept(high, concept_png: str, min_iou: float = 0.5, cos_lo: float = 0.2,
                    cos_hi: float = 0.55) -> dict:
    """把概念图从正面平行投影到高模上（新建投影 UV + 材质），用于烘焙 BaseColor。

    正面方向：比较模型在 XZ / YZ 平面上的剪影与概念图 alpha 掩码（及其镜像）的 IoU，取最高的一组，
    自动确定「哪根轴是左右、要不要镜像」。

    只投到「朝向观察者且没被遮挡」的面上（projection_weights）；背面、侧面和被挡住的部分
    用概念图前景的平均色。早期版本是穿透投影：背面得到镜像的正面颜色、侧面拉伸、
    被挡住的部件拿到前面部件的颜色，引擎里看就是大面积「贴图错位」。
    """
    px = _load_rgba(concept_png)
    box, mask = _alpha_mask(px)
    if mask is None:
        warn("概念图没有前景，跳过投影")
        return {}
    co = np.empty(len(high.data.vertices) * 3, np.float32)
    high.data.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3)
    best = None
    for axis_u in (0, 1):
        sil = _silhouette(co, axis_u)
        for mirror in (False, True):
            m = mask[:, ::-1] if mirror else mask
            iou = float((sil & m).sum() / max((sil | m).sum(), 1))
            if best is None or iou > best[0]:
                best = (iou, axis_u, mirror)
    iou, axis_u, mirror = best
    if iou < 0.5:
        warn(f"模型剪影与概念图对不上（IoU={iou:.2f}），投影颜色可能错位")
    u = (co[:, axis_u] - co[:, axis_u].min()) / max(np.ptp(co[:, axis_u]), 1e-6)
    if mirror:
        u = 1 - u
    v = (co[:, 2] - co[:, 2].min()) / max(np.ptp(co[:, 2]), 1e-6)
    u = box[0] + u * (box[2] - box[0])
    v = box[1] + v * (box[3] - box[1])
    me = high.data
    loop_v = np.empty(len(me.loops), np.int32)
    me.loops.foreach_get("vertex_index", loop_v)
    uvl = me.uv_layers.new(name="Projection")
    uvl.data.foreach_set("uv", np.stack([u[loop_v], v[loop_v]], 1).ravel())
    mat = bpy.data.materials.new("M_Projection")
    mat.use_nodes = True
    nt = mat.node_tree
    bsdf = nt.nodes["Principled BSDF"]
    tex = nt.nodes.new("ShaderNodeTexImage")
    # 透明背景先用最近的前景色填满，再作为投影贴图（见 _push_pull_fill）
    h, w = px.shape[:2]
    filled = np.concatenate([_push_pull_fill(px[..., :3], px[..., 3] > 0.5), np.ones((h, w, 1), np.float32)], 2)
    img = bpy.data.images.new("ConceptFilled", w, h, alpha=True)
    img.pixels.foreach_set(filled.astype(np.float32).ravel())
    img.pack()
    tex.image = img
    tex.extension = "EXTEND"
    uvn = nt.nodes.new("ShaderNodeUVMap")
    uvn.uv_map = "Projection"
    nt.links.new(uvn.outputs["UV"], tex.inputs["Vector"])

    # 观察者方向：屏幕右向量 r（axis_u，镜像时取反）× 上向量 Z = 指向观察者的方向
    r = np.zeros(3, np.float32)
    r[axis_u] = -1.0 if mirror else 1.0
    view = np.cross(r, np.array([0.0, 0.0, 1.0], np.float32))
    w, wstats = projection_weights(high, view, cos_lo, cos_hi)
    mode = "facing_visible"
    if iou < min_iou:
        # 正面剪影都对不上（P3 板条椅 0.39）：投上去只会是错位色块，整件用平均色，细节交给法线 / AO
        w[:] = 0.0
        wstats["projection_weighted_ratio"] = 0.0
        mode = "fallback_only"
        warn(f"投影 IoU {iou:.2f} < {min_iou}，不投概念图，BaseColor 只用概念图平均色")
    attr = me.attributes.get("ProjWeight") or me.attributes.new("ProjWeight", "FLOAT", "POINT")
    attr.data.foreach_set("value", w)
    # 兜底色：概念图前景（alpha > 0.5）的平均色，sRGB → 线性
    fg = px[..., 3] > 0.5
    fallback = _srgb_to_linear(px[..., :3][fg].mean(0)) if fg.any() else np.array([0.5, 0.5, 0.5])
    rgb = nt.nodes.new("ShaderNodeRGB")
    rgb.outputs[0].default_value = (*[float(x) for x in fallback], 1.0)
    an = nt.nodes.new("ShaderNodeAttribute")
    an.attribute_type = "GEOMETRY"
    an.attribute_name = "ProjWeight"
    mix = nt.nodes.new("ShaderNodeMix")
    mix.data_type = "RGBA"
    # ShaderNodeMix 的输入按类型重复出现：0 Factor(float)，6 A(color)，7 B(color)；输出 2 Result(color)
    nt.links.new(an.outputs["Fac"], mix.inputs[0])
    nt.links.new(rgb.outputs[0], mix.inputs[6])
    nt.links.new(tex.outputs["Color"], mix.inputs[7])
    nt.links.new(mix.outputs[2], bsdf.inputs["Base Color"])
    me.materials.clear()
    me.materials.append(mat)
    return {"projection_axis": "XYZ"[axis_u], "projection_mirror": mirror, "projection_iou": round(iou, 3),
            "projection_mode": mode, "projection_cos": [cos_lo, cos_hi], "projection_min_iou": min_iou,
            "fallback_srgb": [round(float(x), 3) for x in px[..., :3][fg].mean(0)] if fg.any() else None,
            **wstats}


def _bake_target(low, size: int, name: str, non_color: bool):
    img = bpy.data.images.new(name, size, size, alpha=False, float_buffer=False)
    if non_color:
        img.colorspace_settings.name = "Non-Color"
    mat = low.data.materials[0]
    nt = mat.node_tree
    for n in nt.nodes:
        n.select = False
    node = nt.nodes.get("BAKE_TARGET") or nt.nodes.new("ShaderNodeTexImage")
    node.name = "BAKE_TARGET"
    node.image = img
    node.select = True
    nt.nodes.active = node
    return img


def step_bake(high, low, out_dir: Path, size: int, samples: int, concept: str | None,
              min_proj_iou: float = 0.5) -> dict:
    t0 = time.perf_counter()
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.cycles.device = "CPU"
    scene.cycles.samples = samples
    # 边缘外扩要足够大：低模 Smart UV 有几百个小岛，岛间是黑色空白，
    # margin 太小（早期 size//128 = 8px）时到了低 mip 黑边会渗进来，引擎里出现大片黑斑。
    # size//8（1024 → 128px）基本填满岛间空隙；EXTEND 比 ADJACENT_FACES 快得多。
    scene.render.bake.margin = max(16, size // 8)
    scene.render.bake.margin_type = "EXTEND"
    extrusion = max(bbox_size(low)) * 0.02
    mat = bpy.data.materials.new("M_Low")
    mat.use_nodes = True
    low.data.materials.clear()
    low.data.materials.append(mat)

    info: dict = {}
    has_tex = any(n.type == "TEX_IMAGE" for m in high.data.materials if m and m.use_nodes
                  for n in m.node_tree.nodes)
    if has_tex:
        info["basecolor_source"] = "mesh_texture"
    elif concept and os.path.isfile(concept):
        info.update(project_concept(high, concept, min_proj_iou))
        info["basecolor_source"] = "concept_projection"
    else:
        info["basecolor_source"] = "flat_grey"
    if not high.data.materials:
        high.data.materials.append(bpy.data.materials.new("M_High"))

    select_only(high, low, active=low)
    passes = [("normal", "NORMAL", True, {"normal_space": "TANGENT"}),
              ("ao", "AO", True, {})]
    if info["basecolor_source"] != "flat_grey":
        passes.insert(0, ("basecolor", "DIFFUSE", False, {"pass_filter": {"COLOR"}}))
    files = {}
    for key, kind, non_color, extra in passes:
        t = time.perf_counter()
        img = _bake_target(low, size, f"bake_{key}", non_color)
        bpy.ops.object.bake(type=kind, use_selected_to_active=True, cage_extrusion=extrusion,
                            margin=scene.render.bake.margin, margin_type="EXTEND", use_clear=True, **extra)
        fname = {"normal": "bake_normal_gl.png"}.get(key, f"bake_{key}.png")
        img.filepath_raw = str(out_dir / fname)
        img.file_format = "PNG"
        img.save()
        files[key] = fname
        log(f"  烘焙 {key} 完成 {time.perf_counter() - t:.1f}s")
    if info["basecolor_source"] == "flat_grey":
        img = bpy.data.images.new("bake_basecolor", 4, 4)
        img.pixels = [0.5, 0.5, 0.5, 1.0] * 16
        img.filepath_raw = str(out_dir / "bake_basecolor.png")
        img.file_format = "PNG"
        img.save()
        files["basecolor"] = "bake_basecolor.png"
        warn("没有贴图也没有概念图，BaseColor 用纯灰")
    info["normal_convention"] = "opengl"
    info["files"] = files
    record("bake", t0, None, size=size, samples=samples, cage_extrusion=round(extrusion, 4), **info)
    return info


# ---------------------------------------------------------------- 多角度贴图用的四视角数据
VIEW_PITCH_DEG = 25.0          # 带俯角：四个水平视角就能同时看到顶面


def step_check_uv(obj) -> None:
    """只画贴图模式：模型原样使用，UV 不合格就直接报错，不替用户改模型。"""
    t0 = time.perf_counter()
    if not obj.data.uv_layers:
        raise RuntimeError("这个模型没有 UV，先展 UV 再画贴图")
    obj.data.uv_layers.active_index = 0          # UV1 通常是光照贴图，材质用的是 UV0
    s = uv_stats(obj)
    record("check_uv", t0, obj, **s)
    if s["uv_out_of_bounds"] > 0.01:
        raise RuntimeError(f"UV 超出 0–1 范围（{s['uv_out_of_bounds']:.0%} 的面），这是平铺用的 UV，不能画专属贴图；先重新展 UV")
    if s["uv_overlap"] > 0.05:
        raise RuntimeError(f"UV 有 {s['uv_overlap']:.0%} 重叠，几个面会共用同一块贴图；先重新展 UV（引擎自带的方块、圆柱都属于这种）")


def _smooth_normals(me, poly: np.ndarray, loc: np.ndarray, fallback: np.ndarray) -> np.ndarray:
    """命中点的平滑法线（三个角的法线按重心坐标插值）。低模直接用面法线，弧面会在线稿里出现一条条棱。"""
    if any(p.loop_total != 3 for p in me.polygons):
        return fallback
    co = np.array([v.co for v in me.vertices], np.float32)
    vi = np.array([l.vertex_index for l in me.loops], np.int32).reshape(-1, 3)[poly]
    cn = np.array([c.vector for c in me.corner_normals], np.float32).reshape(-1, 3, 3)[poly]
    a, b, c = co[vi[:, 0]], co[vi[:, 1]], co[vi[:, 2]]
    e1, e2, q = b - a, c - a, loc - a
    d11, d12, d22 = (e1 * e1).sum(1), (e1 * e2).sum(1), (e2 * e2).sum(1)
    q1, q2 = (q * e1).sum(1), (q * e2).sum(1)
    den = d11 * d22 - d12 * d12
    ok = np.abs(den) > 1e-20
    den = np.where(ok, den, 1)
    w1, w2 = (d22 * q1 - d12 * q2) / den, (d11 * q2 - d12 * q1) / den
    n = cn[:, 0] * (1 - w1 - w2)[:, None] + cn[:, 1] * w1[:, None] + cn[:, 2] * w2[:, None]
    ln = np.linalg.norm(n, axis=1)
    ok &= ln > 1e-6
    return np.where(ok[:, None], n / np.maximum(ln, 1e-6)[:, None], fallback).astype(np.float32)


def step_views(high, low, out_dir: Path) -> dict:
    """从高模截前 / 右 / 后 / 左四个正交视角的深度和法线，连同低模的 UV 三角形存成 mv_views.npz。

    只产数据，不画图：拼控制图和投影在 orchestrator 的 multiview.py（那里有 Pillow，也方便单元测试）。
    用 BVH 射线而不是渲染器：无头容器没有 GPU / OpenGL，一百万条射线约 10 秒。
    """
    from mathutils.bvhtree import BVHTree

    t0 = time.perf_counter()
    me = high.data
    co = np.empty(len(me.vertices) * 3, np.float32)
    me.vertices.foreach_get("co", co)
    co = co.reshape(-1, 3)
    center = (co.min(0) + co.max(0)) / 2
    q = co - center
    pitch = math.radians(VIEW_PITCH_DEG)
    dirs, hx, hy, hz = [], 0.0, 0.0, 0.0
    for yaw in (0, 90, 180, 270):          # 0 = 从 -Y 看过去（Blender 的正面），逆时针
        t = math.radians(yaw)
        d = np.array([math.sin(t) * math.cos(pitch), -math.cos(t) * math.cos(pitch), math.sin(pitch)])
        r = np.array([math.cos(t), math.sin(t), 0.0])
        u = np.cross(d, r)
        hx, hy, hz = max(hx, np.abs(q @ r).max()), max(hy, np.abs(q @ u).max()), max(hz, np.abs(q @ d).max())
        dirs.append((d, r, u))
    # 布局按物体的高宽比选，让物体尽量占满格子；总像素都在 SDXL 的训练分辨率附近
    ratio = hy / max(hx, 1e-6)
    grid, cw, ch = ((1, 4), 304, 832) if ratio > 1.6 else ((2, 2), 608, 416) if ratio < 0.7 else ((2, 2), 512, 512)
    ppm = min(cw / (2 * hx), ch / (2 * hy)) / 1.08
    offset = float(hz) * 2 + 0.1
    bvh = BVHTree.FromPolygons([tuple(v) for v in co], [tuple(p.vertices) for p in me.polygons])
    depth = np.full((4, ch, cw), np.inf, np.float32)
    normal = np.zeros((4, ch, cw, 3), np.float32)
    poly = np.full((4, ch, cw), -1, np.int32)
    loc = np.zeros((4, ch, cw, 3), np.float32)
    xs, ys = (np.arange(cw) + 0.5 - cw / 2) / ppm, (ch / 2 - np.arange(ch) - 0.5) / ppm
    for k, (d, r, u) in enumerate(dirs):
        ray = Vector((-d).tolist())
        for j, y in enumerate(ys):
            row = center + u * y + d * offset
            for i, x in enumerate(xs):
                hit = bvh.ray_cast(Vector((row + r * x).tolist()), ray)
                if hit[0] is not None:
                    depth[k, j, i] = hit[3]
                    normal[k, j, i] = hit[1]
                    poly[k, j, i] = hit[2]
                    loc[k, j, i] = hit[0]
    if high is low:
        m = poly >= 0
        normal[m] = _smooth_normals(me, poly[m], loc[m], normal[m])

    lm = low.data
    lm.calc_loop_triangles()
    lco = np.empty(len(lm.vertices) * 3, np.float32)
    lm.vertices.foreach_get("co", lco)
    lco = lco.reshape(-1, 3)
    n = len(lm.loop_triangles)
    vi, li = np.empty(n * 3, np.int32), np.empty(n * 3, np.int32)
    lm.loop_triangles.foreach_get("vertices", vi)
    lm.loop_triangles.foreach_get("loops", li)
    uv = np.empty(len(lm.loops) * 2, np.float32)
    lm.uv_layers.active.data.foreach_get("uv", uv)
    nrm = np.array([c.vector for c in lm.corner_normals], np.float32)
    np.savez_compressed(out_dir / "mv_views.npz", depth=depth, normal=normal,
                        d=np.array([x[0] for x in dirs]), r=np.array([x[1] for x in dirs]),
                        u=np.array([x[2] for x in dirs]), center=center, ppm=ppm, ray_offset=offset, grid=grid,
                        pos=lco[vi].reshape(-1, 3, 3), nrm=nrm[li].reshape(-1, 3, 3),
                        uv=uv.reshape(-1, 2)[li].reshape(-1, 3, 2))
    info = {"file": "mv_views.npz", "grid": list(grid), "cell": [cw, ch], "pitch_deg": VIEW_PITCH_DEG,
            "hit_ratio": round(float(np.isfinite(depth).mean()), 3)}
    record("views", t0, None, **info)
    return info


# ---------------------------------------------------------------- 碰撞
def _hull_object(name: str, verts: np.ndarray):
    bm = bmesh.new()
    for v in verts:
        bm.verts.new(Vector(v))
    res = bmesh.ops.convex_hull(bm, input=bm.verts)
    drop = {g for g in res["geom_interior"] + res["geom_unused"] if isinstance(g, bmesh.types.BMVert)}
    bmesh.ops.delete(bm, geom=list(drop), context="VERTS")
    me = bpy.data.meshes.new(name)
    bm.to_mesh(me)
    bm.free()
    obj = bpy.data.objects.new(name, me)
    bpy.context.collection.objects.link(obj)
    return obj


def _decimate_hull(obj, max_verts: int) -> None:
    """凸包顶点过多时先减面再重新求凸包（UE 单个凸包上限 256 顶点，越少物理越快）。"""
    if len(obj.data.vertices) <= max_verts:
        return
    mod = obj.modifiers.new("D", "DECIMATE")
    mod.ratio = max_verts / len(obj.data.vertices)
    apply_modifier(obj, mod)
    co = np.array([v.co[:] for v in obj.data.vertices])
    me = obj.data
    tmp = _hull_object(obj.name + "_tmp", co)
    obj.data = tmp.data
    bpy.data.objects.remove(tmp)
    bpy.data.meshes.remove(me)


def step_collision(low, name: str, kind: str, max_hulls: int) -> list:
    t0 = time.perf_counter()
    co = np.array([v.co[:] for v in low.data.vertices], np.float64)
    hulls: list[np.ndarray] = []
    method = kind
    if kind == "box":
        lo, hi = co.min(0), co.max(0)
        hulls.append(np.array([[x, y, z] for x in (lo[0], hi[0]) for y in (lo[1], hi[1])
                               for z in (lo[2], hi[2])]))
    elif kind == "convex":
        hulls.append(co)
    elif kind == "decomp":
        try:
            import coacd
            coacd.set_log_level("error")
            faces = np.array([t.vertices[:] for t in low.data.loop_triangles], np.int32)
            parts = coacd.run_coacd(coacd.Mesh(co, faces), threshold=0.05, max_convex_hull=max_hulls,
                                    preprocess_mode="auto")
            hulls = [np.asarray(vs) for vs, _fs in parts]
            method = f"coacd(threshold=0.05,max={max_hulls})"
        except ImportError:
            warn("Blender Python 里没有 coacd，凸分解退化为「每个连通块一个凸包」")
            method = "loose_parts"
            bm = bmesh.new()
            bm.from_mesh(low.data)
            seen = set()
            for v in bm.verts:
                if v.index in seen:
                    continue
                stack, part = [v], []
                while stack:
                    x = stack.pop()
                    if x.index in seen:
                        continue
                    seen.add(x.index)
                    part.append(x.co[:])
                    stack.extend(e.other_vert(x) for e in x.link_edges)
                if len(part) >= 4:
                    hulls.append(np.array(part))
            bm.free()
    elif kind != "none":
        raise ValueError(f"未知碰撞类型 {kind}")
    objs = []
    for i, h in enumerate(hulls):
        o = _hull_object(f"UCX_{name}_{i:02d}", h)
        _decimate_hull(o, 64)
        objs.append(o)
    record("collision", t0, None, type=kind, method=method, hulls=len(objs),
           hull_verts=[len(o.data.vertices) for o in objs])
    return objs


# ---------------------------------------------------------------- LOD / 导出
def export_fbx(path: Path, objs) -> None:
    select_only(*objs)
    bpy.ops.export_scene.fbx(
        filepath=str(path), use_selection=True, object_types={"MESH"},
        apply_scale_options="FBX_SCALE_UNITS", axis_forward="-Z", axis_up="Y",
        mesh_smooth_type="FACE", use_tspace=True, use_mesh_modifiers=True,
        add_leaf_bones=False, bake_anim=False, path_mode="STRIP", embed_textures=False)


def step_lods(low, name: str, ratios: list[float], out_dir: Path) -> list[dict]:
    t0 = time.perf_counter()
    base = tri_count(low)
    lods = []
    for i, r in enumerate(ratios, start=1):
        o = duplicate(low, f"{name}_LOD{i}")
        decimate_to(o, max(int(base * r), 12))
        path = out_dir / f"{name}_LOD{i}.fbx"
        export_fbx(path, [o])
        lods.append({"lod": i, "ratio": r, "tris": tri_count(o), "file": path.name})
        bpy.data.objects.remove(o)
    record("lods", t0, None, lod0_tris=base, lods=lods)
    return lods


def parse_args(argv: list[str]) -> argparse.Namespace:
    ap = argparse.ArgumentParser(prog="process_mesh.py")
    ap.add_argument("--input", required=True)
    ap.add_argument("--out-dir", required=True)
    ap.add_argument("--name", required=True)
    ap.add_argument("--concept")
    ap.add_argument("--target-tris", type=int, default=5000)
    ap.add_argument("--target-height-m", type=float, default=1.0)
    ap.add_argument("--lods", default="0.5,0.25")
    ap.add_argument("--collision", default="convex", choices=["box", "convex", "decomp", "none"])
    ap.add_argument("--max-hulls", type=int, default=8)
    ap.add_argument("--texture-size", type=int, default=1024)
    ap.add_argument("--bake-samples", type=int, default=16)
    ap.add_argument("--uv-margin", type=float, default=0.004)
    ap.add_argument("--min-proj-iou", type=float, default=0.5,
                    help="概念图投影 IoU 低于它时不投影，BaseColor 只用平均色")
    ap.add_argument("--min-part-ratio", type=float, default=0.002)
    ap.add_argument("--views", action="store_true", help="导出四视角数据（多角度贴图用）")
    ap.add_argument("--texture-only", action="store_true", help="不改模型，只检查 UV 并导出四视角数据")
    ap.add_argument("--save-blend", action="store_true")
    return ap.parse_args(argv)


def main() -> int:
    argv = sys.argv[sys.argv.index("--") + 1:] if "--" in sys.argv else []
    a = parse_args(argv)
    out = Path(a.out_dir)
    out.mkdir(parents=True, exist_ok=True)
    REPORT.update(name=a.name, blender=bpy.app.version_string, args=vars(a))
    t_all = time.perf_counter()
    try:
        high = step_import(a.input)
        if a.texture_only:
            step_check_uv(high)
            REPORT["views"] = step_views(high, high, out)
            REPORT["ok"] = True
            return finish(out, t_all)
        step_clean(high, a.min_part_ratio)
        step_scale_pivot(high, a.target_height_m)
        low = step_decimate(high, a.target_tris)
        step_uv(low, a.uv_margin)
        REPORT["bake"] = step_bake(high, low, out, a.texture_size, a.bake_samples, a.concept,
                                    a.min_proj_iou)
        if a.views:
            REPORT["views"] = step_views(high, low, out)
        ucx = step_collision(low, a.name, a.collision, a.max_hulls)
        # 烘焙用的临时材质换成一个干净的槽，LOD 也从它复制 —— 否则 LOD 文件会多带一个材质槽（P1 MESH-016）
        low.name = low.data.name = a.name
        low.data.materials.clear()
        low.data.materials.append(bpy.data.materials.new(f"M_{a.name}"))
        lod_ratios = [float(x) for x in a.lods.split(",") if x.strip()]
        REPORT["lods"] = step_lods(low, a.name, lod_ratios, out)
        t0 = time.perf_counter()
        export_fbx(out / f"{a.name}.fbx", [low, *ucx])
        record("export", t0, low, file=f"{a.name}.fbx", ucx=len(ucx))
        if a.save_blend:
            bpy.ops.wm.save_as_mainfile(filepath=str(out / f"{a.name}.blend"))
        REPORT["final"] = {"tris": tri_count(low), "bbox_m": bbox_size(low), **uv_stats(low)}
        REPORT["ok"] = True
    except Exception as exc:  # noqa: BLE001
        import traceback
        traceback.print_exc()
        REPORT.update(ok=False, error=f"{type(exc).__name__}: {exc}")
    return finish(out, t_all)


def finish(out: Path, t_all: float) -> int:
    REPORT["total_s"] = round(time.perf_counter() - t_all, 2)
    (out / "report.json").write_text(json.dumps(REPORT, ensure_ascii=False, indent=2), "utf-8")
    log(f"完成 ok={REPORT['ok']} 用时 {REPORT['total_s']}s")
    return 0 if REPORT["ok"] else 1


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)
