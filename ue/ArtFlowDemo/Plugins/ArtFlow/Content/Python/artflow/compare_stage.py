"""多模型贴图对比的展台：同一组墙面 + 地面 + 球体，在固定机位下依次换上每个底模的材质。

墙和地各由 3×3 块平面拼成，每块正好铺一张贴图：块与块之间看不到缝，就说明贴图能平铺。
不改 MI 的 Tiling，看到的就是入库的那份材质。

    from artflow import compare_stage
    compare_stage.show([("Base", "/Game/.../MI_Cobble_Base"), ...])   # 摆在视口前方并对准，用第一套材质
    compare_stage.next_material()                                     # 换下一套
    compare_stage.clear()

摆放、切换、清除各是一个事务，Ctrl+Z 可撤销。Actor 带 tag「ArtFlowCompareStage」，只认自己摆的。
"""

from __future__ import annotations

import math

import unreal

TAG = "ArtFlowCompareStage"
TILE_CM, TILES = 150.0, 3
VIEW_DISTANCE_CM = 480.0      # 机位到展台中心的水平距离
VIEW_HEIGHT_CM, VIEW_PITCH = 200.0, -5.0

_STATE: dict = {"entries": [], "index": 0}


def _sub():
    return unreal.get_editor_subsystem(unreal.EditorActorSubsystem)


def actors() -> list:
    return [a for a in _sub().get_all_level_actors() if TAG in [str(t) for t in a.tags]]


def _tagged(actor, label: str):
    actor.set_actor_label(label)
    actor.set_folder_path(TAG)
    actor.tags = list(actor.tags) + [TAG]
    return actor


def _ground_z(x: float, y: float, fallback: float) -> float:
    from . import showcase

    z = showcase._ground_z(x, y)
    # 射线打到头顶的屋顶之类时不可信，退回视口下方
    return z if z < fallback + 170.0 else fallback


def _anchor() -> tuple[unreal.Vector, float]:
    """视口正前方的地面点，以及水平朝向（度）。"""
    loc, rot = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_level_viewport_camera_info()
    yaw = math.radians(rot.yaw)
    x, y = loc.x + math.cos(yaw) * VIEW_DISTANCE_CM, loc.y + math.sin(yaw) * VIEW_DISTANCE_CM
    return unreal.Vector(x, y, _ground_z(x, y, loc.z - 170.0)), rot.yaw


def show(entries: list[tuple[str, str]]) -> int:
    """entries: [(显示名, MI 路径)]。显示名用英文：TextRender 默认字体没有中文。返回摆放的 Actor 数。"""
    entries = [(n, p) for n, p in entries if unreal.EditorAssetLibrary.does_asset_exist(p)]
    if not entries:
        raise RuntimeError("没有可展示的材质实例")
    base, yaw_deg = _anchor()
    yaw = math.radians(yaw_deg)
    fwd = unreal.Vector(math.cos(yaw), math.sin(yaw), 0.0)
    right = unreal.Vector(-math.sin(yaw), math.cos(yaw), 0.0)
    up = unreal.Vector(0.0, 0.0, 1.0)
    base = base + up * 2.0     # 抬 2 cm，避免和地板 Z-fighting
    plane = unreal.load_asset("/Engine/BasicShapes/Plane")
    sphere = unreal.load_asset("/Engine/BasicShapes/Sphere")
    half = (TILES - 1) / 2.0
    # Plane 的 U 沿局部 X、V 沿局部 Y：让 X 朝右，贴图在墙上才是正的、地面上才朝观众
    wall_rot = unreal.MathLibrary.make_rot_from_xy(right, up * -1.0)
    floor_rot = unreal.Rotator(0.0, 0.0, yaw_deg + 90.0)
    scale = unreal.Vector(TILE_CM / 100.0, TILE_CM / 100.0, 1.0)
    with unreal.ScopedEditorTransaction("ArtFlow: 摆放贴图对比展台"):
        for a in actors():
            _sub().destroy_actor(a)
        for i in range(TILES):
            for j in range(TILES):
                side = right * ((i - half) * TILE_CM)
                floor = _sub().spawn_actor_from_object(
                    plane, base + side + fwd * ((j - half) * TILE_CM), floor_rot)
                wall = _sub().spawn_actor_from_object(
                    plane, base + side + fwd * (TILES * TILE_CM / 2.0) + up * ((j + 0.5) * TILE_CM),
                    wall_rot)
                for a, name in ((floor, "Floor"), (wall, "Wall")):
                    a.set_actor_scale3d(scale)
                    _tagged(a, f"Compare_{name}_{i}{j}")
        ball = _sub().spawn_actor_from_object(sphere, base + right * 110.0 + up * 60.0,
                                              unreal.Rotator(0.0, 0.0, yaw_deg))
        ball.set_actor_scale3d(unreal.Vector(1.2, 1.2, 1.2))
        _tagged(ball, "Compare_Sphere")
        text = _sub().spawn_actor_from_class(
            unreal.TextRenderActor, base + fwd * (TILES * TILE_CM / 2.0) + up * (TILES * TILE_CM + 8.0),
            unreal.Rotator(0.0, 0.0, yaw_deg + 180.0))
        text.text_render.set_world_size(34.0)
        text.text_render.set_horizontal_alignment(unreal.HorizTextAligment.EHTA_CENTER)
        text.text_render.set_vertical_alignment(unreal.VerticalTextAligment.EVRTA_TEXT_BOTTOM)
        _tagged(text, "Compare_Label")
        _STATE.update(entries=entries, index=0)
        _apply()
    _sub().set_selected_level_actors([])     # 不留选中描边，方便直接录屏
    # 视口对准展台（原来的相机可能太高或朝天，摆了也看不见）。机位固定，切换材质时画面不动
    unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).set_level_viewport_camera_info(
        base - fwd * VIEW_DISTANCE_CM + up * VIEW_HEIGHT_CM, unreal.Rotator(0.0, VIEW_PITCH, yaw_deg))
    return len(actors())


def _apply() -> None:
    name, path = _STATE["entries"][_STATE["index"]]
    mi = unreal.load_asset(path)
    for a in actors():
        if isinstance(a, unreal.StaticMeshActor):
            a.static_mesh_component.modify()
            a.static_mesh_component.set_material(0, mi)
        elif isinstance(a, unreal.TextRenderActor):
            a.text_render.modify()
            a.text_render.set_text(name)
    unreal.log(f"[ArtFlow] 对比展台：{name}（{path}）")


def next_material() -> str:
    """换下一套材质，返回显示名。"""
    if not _STATE["entries"] or not actors():
        raise RuntimeError("场景里没有对比展台")
    _STATE["index"] = (_STATE["index"] + 1) % len(_STATE["entries"])
    with unreal.ScopedEditorTransaction("ArtFlow: 切换对比材质"):
        _apply()
    return _STATE["entries"][_STATE["index"]][0]


def is_showing(entries: list[tuple[str, str]]) -> bool:
    return bool(actors()) and _STATE["entries"] == entries


def clear() -> int:
    old = actors()
    with unreal.ScopedEditorTransaction("ArtFlow: 清除贴图对比展台"):
        for a in old:
            _sub().destroy_actor(a)
    return len(old)
