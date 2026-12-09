"""演示地图：把 /Game/ArtFlow/Generated 下所有生成资产按「分区 → 行 → 列」摆进 /Game/Map/MainMap。

用途：面试演示时一眼看全所有产出；也方便作者逐个检查生成质量。

布局（相机默认站在 -X 往 +X 看；列沿 +Y 展开，行沿 +X 往远处排）：
    分区 1  网格（mesh_* 任务的 SM_）        直接摆网格
    分区 2  特效（vfx_* 任务的 NS_）         摆 Niagara Actor，循环播放
    分区 3  无缝贴图（texture_* 任务的 MI_）  球体 + 竖板各一，看平铺和法线
    分区 4  概念图（concept_* / batch_* 的贴图）竖板展示，用不受光照影响的展示材质
每个分区有标题文字，每个格子下方有「资产名 / job_id」文字。
所有摆出来的 Actor 带 tag「ArtFlowShowcase」，放在 Outliner 的 ArtFlowShowcase/<分区> 文件夹下。

重复运行：先删掉上一次带 tag 的 Actor 再重摆（只删自己摆的，不碰地图里其他东西），新生成的资产自动补进来。
整次摆放是一个事务，Ctrl+Z 一次即可还原。展示材质 / 展示用 MI 放在 /Game/ArtFlow/Demo/Showcase/。

用法（编辑器 Python 控制台，或 scripts/ue_exec.py）：
    from artflow import showcase; showcase.build()            # 打开 MainMap、摆放、存盘
    showcase.build(dry_run=True)                               # 只打印会摆什么
"""

from __future__ import annotations

import unreal

from .toolsets import ops

MAP = "/Game/Map/MainMap"
GEN_ROOT = "/Game/ArtFlow/Generated"
SHOW_DIR = "/Game/ArtFlow/Demo/Showcase"
DISPLAY_MASTER = f"{SHOW_DIR}/M_ArtFlow_ImageDisplay"
TAG = "ArtFlowShowcase"

# 第一个分区第一行的中心。MainMap 的地板以原点为中心、80 m × 80 m；40 个网格时整个布局沿 X 约 56 m
# （-3600 → 2000），落在地板内。资产再多一倍会超出地板远端，到时把列数调大（build() 返回的 end_x 要 < 4000）。
ORIGIN = unreal.Vector(-3600.0, 0.0, 0.0)
SECTION_GAP = 600.0                     # 分区之间的空隙（cm）
LABEL_COLOR = unreal.Color(235, 235, 235, 255)
TITLE_COLOR = unreal.Color(255, 190, 60, 255)

EAL = unreal.EditorAssetLibrary
MEL = unreal.MaterialEditingLibrary


def _log(msg: str) -> None:
    unreal.log(f"[ArtFlow] showcase: {msg}")


# ================================================================== 收集资产

def _jobs() -> list[str]:
    """Generated/<日期>/<job_id> 目录，按日期、目录名排序（concept_/mesh_/vfx_ 目录名里带时间）。"""
    out = []
    for date_dir in sorted(EAL.list_assets(GEN_ROOT, recursive=False, include_folder=True)):
        if not date_dir.endswith("/"):
            continue
        for job_dir in sorted(EAL.list_assets(date_dir.rstrip("/"), recursive=False, include_folder=True)):
            if job_dir.endswith("/"):
                out.append(job_dir.rstrip("/"))
    return out


def _assets(job_dir: str, prefix: str) -> list[str]:
    """job 目录下（含子目录）名字以 prefix 开头的资产路径（去掉 .ObjectName 后缀）。"""
    paths = []
    for p in EAL.list_assets(job_dir, recursive=True, include_folder=False):
        name = p.rsplit("/", 1)[-1].split(".")[0]
        if name.startswith(prefix):
            paths.append(p.split(".")[0])
    return sorted(paths)


def collect(latest_only: bool = True) -> dict[str, list[tuple[str, str]]]:
    """返回 {分区: [(资产路径, job_id), ...]}。

    latest_only=True（默认）：同名资产只摆最新一次生成的，旧版本仍在 Content Browser 里，只是不上地图。
    """
    sec = {"mesh": [], "vfx": [], "texture": [], "concept": []}
    for job_dir in _jobs():
        job = job_dir.rsplit("/", 1)[-1]
        kind = job.split("_", 1)[0]
        if kind == "mesh":
            sec["mesh"] += [(p, job) for p in _assets(job_dir, "SM_")]
        elif kind == "vfx":
            sec["vfx"] += [(p, job) for p in _assets(job_dir, "NS_")]
        elif kind == "texture":
            sec["texture"] += [(p, job) for p in _assets(job_dir, "MI_")]
        elif kind in ("concept", "batch"):
            sec["concept"] += [(p, job) for p in _assets(job_dir, "T_")]
        else:
            _log(f"跳过未知类型的任务目录：{job_dir}")
    if latest_only:
        sec = {k: _latest_per_name(v) for k, v in sec.items()}
    return sec


def _recency(path: str, job: str) -> tuple[str, str]:
    """新旧排序键：先比日期目录（/Generated/<日期>/<job>/），同一天再比 job_id（内含时分秒）。"""
    parts = path.split("/")
    i = parts.index("Generated") if "Generated" in parts else -1
    day = parts[i + 1] if 0 <= i < len(parts) - 1 else ""
    return day, job


def _latest_per_name(items: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """同名资产（如 SM_TreasureChest 重跑过三次）只留最新一版；顺序保持首次出现的顺序。"""
    best: dict[str, tuple[str, str]] = {}
    order: list[str] = []
    for path, job in items:
        name = path.rsplit("/", 1)[-1].split(".", 1)[0]
        if name not in best:
            order.append(name)
            best[name] = (path, job)
        elif _recency(path, job) > _recency(*best[name]):
            best[name] = (path, job)
    return [best[n] for n in order]


# ================================================================== 展示材质

def ensure_display_master() -> unreal.Material:
    """不受光照的贴图展示材质：Image(Texture) → Emissive。概念图挂在竖板上，不会因为背光而发黑。"""
    mat = unreal.load_asset(DISPLAY_MASTER)
    if mat is not None:
        return mat
    EAL.make_directory(SHOW_DIR)
    name = DISPLAY_MASTER.rsplit("/", 1)[-1]
    mat = unreal.AssetToolsHelpers.get_asset_tools().create_asset(name, SHOW_DIR, unreal.Material,
                                                                   unreal.MaterialFactoryNew())
    mat.set_editor_property("shading_model", unreal.MaterialShadingModel.MSM_UNLIT)
    tex = MEL.create_material_expression(mat, unreal.MaterialExpressionTextureSampleParameter2D, -400, 0)
    tex.set_editor_property("parameter_name", "Image")
    MEL.connect_material_property(tex, "RGB", unreal.MaterialProperty.MP_EMISSIVE_COLOR)
    MEL.recompile_material(mat)
    EAL.save_loaded_asset(mat)
    _log(f"已创建展示材质 {DISPLAY_MASTER}")
    return mat


def display_mi(tex: unreal.Texture) -> unreal.MaterialInstanceConstant:
    """每张概念图一个展示 MI（MI_Show_<贴图名>），已存在就复用。"""
    path = f"{SHOW_DIR}/MI_Show_{tex.get_name()}"
    mi = unreal.load_asset(path)
    if mi is None:
        mi = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            path.rsplit("/", 1)[-1], SHOW_DIR, unreal.MaterialInstanceConstant,
            unreal.MaterialInstanceConstantFactoryNew())
        MEL.set_material_instance_parent(mi, ensure_display_master())
        MEL.set_material_instance_texture_parameter_value(mi, "Image", tex)
        EAL.save_loaded_asset(mi)
    return mi


# ================================================================== 场景工具

def _actor_sub():
    return unreal.get_editor_subsystem(unreal.EditorActorSubsystem)


def _world():
    return unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()


def _ground_z(x: float, y: float) -> float:
    """从高处往下打射线找地面（地形或地板），找不到按 0。只用于摆放前定高度，所以不用忽略自身。"""
    channel = (unreal.TraceTypeQuery.ECC_VISIBILITY if "ECC_VISIBILITY" in dir(unreal.TraceTypeQuery)
               else unreal.TraceTypeQuery.TRACE_TYPE_QUERY1)
    hit = unreal.SystemLibrary.line_trace_single(_world(), unreal.Vector(x, y, 50000.0),
                                                 unreal.Vector(x, y, -50000.0), channel, False, [],
                                                 unreal.DrawDebugTrace.NONE, True)
    if hit is None:
        return 0.0
    t = hit.to_tuple()
    return t[5].z if t[0] else 0.0


def _finish(actor: unreal.Actor, label: str, folder: str) -> unreal.Actor:
    actor.set_actor_label(label)
    actor.set_folder_path(f"{TAG}/{folder}")
    tags = list(actor.tags)
    tags.append(TAG)
    actor.tags = tags
    return actor


def _text(text: str, loc: unreal.Vector, folder: str, size: float = 18.0,
          color: unreal.Color = LABEL_COLOR) -> unreal.Actor:
    """面朝 -X（相机方向）的文字。TextRender 默认朝 +X，所以 Yaw 180。"""
    actor = _actor_sub().spawn_actor_from_class(unreal.TextRenderActor, loc, unreal.Rotator(0.0, 0.0, 180.0))
    comp = actor.text_render
    comp.set_text(text)
    comp.set_world_size(size)
    comp.set_text_render_color(color)
    comp.set_horizontal_alignment(unreal.HorizTextAligment.EHTA_CENTER)
    comp.set_vertical_alignment(unreal.VerticalTextAligment.EVRTA_TEXT_BOTTOM)
    return _finish(actor, f"Label_{text.splitlines()[0][:40]}", folder)


def _plane(mat, loc: unreal.Vector, size_cm: float, folder: str, label: str) -> unreal.Actor:
    """竖直的展示板，正面朝 -X。引擎 Plane 是 100×100、法线 +Z；Pitch 90 把法线转到 -X。"""
    plane = unreal.load_asset("/Engine/BasicShapes/Plane")
    actor = _actor_sub().spawn_actor_from_object(plane, loc, unreal.Rotator(0.0, 90.0, 0.0))
    actor.set_actor_scale3d(unreal.Vector(size_cm / 100.0, size_cm / 100.0, 1.0))
    comp = actor.static_mesh_component
    comp.set_material(0, mat)
    comp.set_cast_shadow(False)
    return _finish(actor, label, folder)


def clear() -> int:
    """删掉上一次摆的展示 Actor（只认 tag）。"""
    old = [a for a in _actor_sub().get_all_level_actors() if TAG in [str(t) for t in a.tags]]
    for a in old:
        _actor_sub().destroy_actor(a)
    return len(old)


def _short(job: str) -> str:
    return job if len(job) <= 30 else job[:30] + "..."


# ================================================================== 分区布局

class _Cursor:
    """记录当前分区从哪个 X 开始。"""

    def __init__(self, x: float):
        self.x = x


def _section(cur: _Cursor, key: str, title: str, items, columns: int, spacing: float, place) -> int:
    """一个分区：标题 + 行列网格。place(asset, x, y, ground_z, folder) 摆单个格子。返回摆放个数。"""
    if not items:
        return 0
    rows = (len(items) + columns - 1) // columns
    width = (columns - 1) * spacing
    gz = _ground_z(cur.x, 0.0)
    _text(f"{title} ({len(items)})", unreal.Vector(cur.x - spacing * 0.6, 0.0, gz + 10.0), key, 45.0, TITLE_COLOR)
    n = 0
    with unreal.ScopedSlowTask(len(items), f"ArtFlow 演示地图：{title}") as task:
        task.make_dialog(True)
        for i, (path, job) in enumerate(items):
            if task.should_cancel():
                raise RuntimeError("用户取消")
            task.enter_progress_frame(1, path.rsplit("/", 1)[-1])
            r, c = divmod(i, columns)
            x, y = cur.x + r * spacing, -width / 2 + c * spacing
            g = _ground_z(x, y)
            asset = unreal.load_asset(path)
            if asset is None:
                _log(f"加载失败，跳过：{path}")
                continue
            place(asset, x, y, g, key)
            _text(f"{asset.get_name()}\n{_short(job)}", unreal.Vector(x - spacing * 0.35, y, g + 2.0), key, 20.0)
            n += 1
    cur.x += (rows - 1) * spacing + SECTION_GAP + spacing
    return n


def _place_mesh(asset, x, y, g, folder):
    box = asset.get_bounding_box()
    # P3 管线把 Pivot 放在底部中心；这里仍按包围盒底面贴地，兼容 Pivot 不规范的网格
    loc = unreal.Vector(x, y, g - box.min.z)
    _finish(_actor_sub().spawn_actor_from_object(asset, loc, unreal.Rotator(0, 0, 0)), asset.get_name(), folder)


def _place_vfx(asset, x, y, g, folder):
    _finish(_actor_sub().spawn_actor_from_object(asset, unreal.Vector(x, y, g + 20.0), unreal.Rotator(0, 0, 0)),
            asset.get_name(), folder)


def _place_texture(asset, x, y, g, folder):
    sphere = unreal.load_asset("/Engine/BasicShapes/Sphere")
    a = _actor_sub().spawn_actor_from_object(sphere, unreal.Vector(x, y - 70.0, g + 60.0), unreal.Rotator(0, 0, 0))
    a.set_actor_scale3d(unreal.Vector(1.2, 1.2, 1.2))
    a.static_mesh_component.set_material(0, asset)
    _finish(a, f"{asset.get_name()}_Sphere", folder)
    _plane(asset, unreal.Vector(x, y + 70.0, g + 70.0), 120.0, folder, f"{asset.get_name()}_Panel")


def _place_concept(asset, x, y, g, folder):
    _plane(display_mi(asset), unreal.Vector(x, y, g + 130.0), 220.0, folder, asset.get_name())


SECTIONS = [
    # key, 标题（英文：TextRender 默认字体不含中文，中文会显示成方块）, 列数, 间距 cm, 摆放函数
    # 2026-12-09 重跑基准后网格到 60 个，6 列会超出地板远端（end_x 4100 > 4000），改成 10 列 / 概念图 9 列
    ("mesh", "Image-to-3D Meshes", 10, None, _place_mesh),  # None：按最大网格包围盒算间距
    ("vfx", "VFX Flipbooks", 5, 450.0, _place_vfx),
    ("texture", "Tileable Materials", 6, 350.0, _place_texture),
    ("concept", "Concept Art", 9, 300.0, _place_concept),
]


# ================================================================== 入口

def open_map() -> None:
    world = _world()
    if world is not None and world.get_outermost().get_name() == MAP:
        return
    if unreal.EditorLoadingAndSavingUtils.get_dirty_map_packages():
        raise RuntimeError("当前关卡有未保存的修改，先手动保存或丢弃，再运行（避免切关卡时弹窗卡住）")
    if not unreal.get_editor_subsystem(unreal.LevelEditorSubsystem).load_level(MAP):
        raise RuntimeError(f"打开 {MAP} 失败")
    _log(f"已打开 {MAP}")


def build(dry_run: bool = False, save: bool = True, latest_only: bool = True) -> dict:
    sec = collect(latest_only)
    summary = {k: len(v) for k, v in sec.items()}
    _log(f"收集到：{summary}")
    if dry_run:
        for key, title, *_ in SECTIONS:
            for path, job in sec[key]:
                print(f"  [{title}] {path}  ({job})")
        return summary
    open_map()
    if sec["concept"]:
        ensure_display_master()
    with unreal.ScopedEditorTransaction("ArtFlow: 摆放演示地图") as _:
        removed = clear()
        cur = _Cursor(ORIGIN.x)
        placed = {}
        for key, title, columns, spacing, place in SECTIONS:
            if spacing is None:
                spacing = max(300.0, ops.auto_spacing([unreal.load_asset(p) for p, _ in sec[key]]))
            placed[key] = _section(cur, key, title, sec[key], columns, spacing, place)
    _log(f"移除旧展示 Actor {removed} 个；本次摆放 {placed}")
    if save:
        unreal.get_editor_subsystem(unreal.LevelEditorSubsystem).save_current_level()
        _log("MainMap 已保存")
    return {"removed": removed, "placed": placed, "end_x": cur.x}
