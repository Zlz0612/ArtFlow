"""对选中的 Actor 截取深度 / 法线 / 线稿三张控制图。

流程（全部在游戏线程，单次约 1 秒内）：
1. 合并选中 Actor 的包围盒，沿「当前视口的朝向」后退到刚好装下包围球的距离（美术看到什么角度就截什么角度）；
2. 临时生成一个 transient 的 SceneCapture2D，ShowOnly 只拍选中物体；
3. 同一个后处理材质切换 Mode 参数拍三次，导出 PNG；
4. 销毁临时 Actor、恢复原来的选择。生成 / 销毁包在一个事务里并在结束时取消，
   所以 Ctrl+Z 历史里不会多出一条「生成 SceneCapture2D」。
"""

from __future__ import annotations

import math
import os
import time
from dataclasses import dataclass, field

import unreal

from . import materials

FOV_DEG = 30.0       # 窄视角，透视变形小，接近概念图常用的构图
FRAME_MARGIN = 1.08  # 包围球外再留一点边
WARMUP_TRIES = 3          # 截图材质没就绪时，最多等几轮着色器编译
PASSES = (("depth", materials.MODE_DEPTH), ("normal", materials.MODE_NORMAL),
          ("lineart", materials.MODE_LINEART))
# 截图时关掉的显示项：不影响 GBuffer，但会让输出带上额外的东西或变慢
_SHOW_FLAGS_OFF = ("AntiAliasing", "TemporalAA", "MotionBlur", "Bloom", "Fog", "VolumetricFog",
                   "Atmosphere", "Cloud", "LensFlares", "EyeAdaptation", "Grain", "Vignette")


class CaptureError(RuntimeError):
    pass


@dataclass
class CaptureResult:
    files: dict[str, str]                 # {"depth": 路径, "normal": ..., "lineart": ...}
    actors: list[str]
    asset_hint: str                       # 用来给生成结果命名：第一个网格资产名去掉 SM_ 前缀
    camera: dict = field(default_factory=dict)
    duration_s: float = 0.0


def _editor_world():
    return unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_editor_world()


def _actor_sub():
    return unreal.get_editor_subsystem(unreal.EditorActorSubsystem)


def selected_mesh_actors() -> list:
    """选中的 Actor 里带 PrimitiveComponent 的（静态网格、骨骼网格、蓝图组合都算）。"""
    out = []
    for a in _actor_sub().get_selected_level_actors():
        if a.get_components_by_class(unreal.PrimitiveComponent):
            out.append(a)
    return out


def asset_hint_for(actors) -> str:
    for a in actors:
        for comp in a.get_components_by_class(unreal.StaticMeshComponent):
            mesh = comp.get_editor_property("static_mesh")
            if mesh:
                name = mesh.get_name()
                return name[3:] if name.startswith("SM_") else name
    return actors[0].get_actor_label().replace(" ", "_") if actors else "Prop"


def combined_bounds(actors) -> tuple[unreal.Vector, float]:
    lo = [math.inf] * 3
    hi = [-math.inf] * 3
    for a in actors:
        origin, extent = a.get_actor_bounds(False)
        for i, (o, e) in enumerate(((origin.x, extent.x), (origin.y, extent.y), (origin.z, extent.z))):
            lo[i] = min(lo[i], o - e)
            hi[i] = max(hi[i], o + e)
    center = unreal.Vector((lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, (lo[2] + hi[2]) / 2)
    radius = math.sqrt(sum(((h - l) / 2) ** 2 for l, h in zip(lo, hi)))
    return center, max(radius, 1.0)


def view_direction() -> unreal.Vector:
    """当前关卡视口相机的朝向；拿不到时用 3/4 俯视。"""
    try:
        _loc, rot = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem).get_level_viewport_camera_info()
        return rot.get_forward_vector()
    except Exception:  # noqa: BLE001
        v = unreal.Vector(-1.0, 0.8, -0.6)
        return v / v.length()


def frame_camera(center: unreal.Vector, radius: float, direction: unreal.Vector) -> dict:
    dist = radius / math.sin(math.radians(FOV_DEG) / 2) * FRAME_MARGIN
    location = center - direction * dist
    return {"location": location, "rotation": unreal.MathLibrary.make_rot_from_x(direction), "distance": dist,
            "near": max(dist - radius, 1.0), "far": dist + radius}


def _setup_component(comp, rt, mid, actors) -> None:
    comp.set_editor_property("fov_angle", FOV_DEG)
    comp.set_editor_property("capture_every_frame", False)
    comp.set_editor_property("capture_on_movement", False)
    # 关键：不逐帧捕获时没有持久的 view state，后处理材质（blendables）会被整个跳过，
    # 输出就是普通的光照画面。实测 UE 5.8 必须打开这个开关，三张图才会走我们的材质。
    comp.set_editor_property("always_persist_rendering_state", True)
    comp.set_editor_property("primitive_render_mode",
                             unreal.SceneCapturePrimitiveRenderMode.PRM_USE_SHOW_ONLY_LIST)
    comp.clear_show_only_components()
    for a in actors:   # ShowOnlyActors 属性在 Python 里不可写（模板属性），改用函数
        comp.show_only_actor_components(a, True)
    comp.set_editor_property("capture_source", unreal.SceneCaptureSource.SCS_FINAL_COLOR_LDR)
    comp.set_editor_property("texture_target", rt)
    pps = comp.get_editor_property("post_process_settings")
    pps.set_editor_property("weighted_blendables", unreal.WeightedBlendables(
        array=[unreal.WeightedBlendable(weight=1.0, object=mid)]))
    comp.set_editor_property("post_process_settings", pps)
    comp.set_editor_property("post_process_blend_weight", 1.0)
    comp.set_editor_property("show_flag_settings", [
        unreal.EngineShowFlagsSetting(show_flag_name=n, enabled=False) for n in _SHOW_FLAGS_OFF])


def _material_active(world, comp, rt, mid) -> bool:
    """截图材质是否真的生效：让它依次输出全白、全黑，读回一个像素核对。

    白：NearDist / FarDist 取极大值，所有像素都算「在物体上、比近平面还近」；黑：FarDist=0，所有像素都算背景。"""
    mid.set_scalar_parameter_value("Mode", materials.MODE_DEPTH)
    for near, far, white in ((1e20, 1e21, True), (0.0, 0.0, False)):
        mid.set_scalar_parameter_value("NearDist", near)
        mid.set_scalar_parameter_value("FarDist", far)
        comp.capture_scene()
        c = unreal.RenderingLibrary.read_render_target_pixel(world, rt, 2, 2)
        if not all((v > 250) if white else (v < 5) for v in (c.r, c.g, c.b)):
            return False
    return True


def _wait_material(world, comp, rt, mid) -> None:
    """编辑器启动后第一次截图时，材质的着色器还没就绪，引擎会用默认材质代替且不报错，
    三张控制图都变成普通光照画面。这里等到材质生效为止，等不到就报错，不把错图交给 ComfyUI。"""
    for _ in range(WARMUP_TRIES):
        if _material_active(world, comp, rt, mid):
            return
        unreal.log("[ArtFlow] 截图材质还没编译好，等待着色器编译")
        unreal.AutomationLibrary.finish_loading_before_screenshot()
    if not _material_active(world, comp, rt, mid):
        raise CaptureError(f"截图材质没有生效，控制图不可用：检查 {materials.CAPTURE_MATERIAL} 是否编译报错")


def capture(out_dir: str, size: int = 1024, actors=None, line_width: float = 1.5) -> CaptureResult:
    """截三张控制图到 out_dir，返回 CaptureResult。actors 为空时取当前选中。"""
    t0 = time.perf_counter()
    actors = list(actors) if actors else selected_mesh_actors()
    if not actors:
        raise CaptureError("没有选中带网格的 Actor：先在关卡里选中一个模型")
    os.makedirs(out_dir, exist_ok=True)
    world = _editor_world()
    mat = materials.ensure_capture_material()

    center, radius = combined_bounds(actors)
    cam = frame_camera(center, radius, view_direction())
    rt = unreal.RenderingLibrary.create_render_target2d(
        world, size, size, unreal.TextureRenderTargetFormat.RTF_RGBA8, unreal.LinearColor(0, 0, 0, 1))
    mid = unreal.MaterialLibrary.create_dynamic_material_instance(world, mat)

    sub = _actor_sub()
    prev_selection = sub.get_selected_level_actors()
    files: dict[str, str] = {}
    tx = unreal.SystemLibrary.begin_transaction("ArtFlow", "ArtFlow capture (temporary)", None)
    capture_actor = None
    try:
        capture_actor = sub.spawn_actor_from_class(unreal.SceneCapture2D, cam["location"],
                                                   cam["rotation"], transient=True)
        if capture_actor is None:
            raise CaptureError("生成临时 SceneCapture2D 失败")
        comp = capture_actor.get_component_by_class(unreal.SceneCaptureComponent2D)
        _setup_component(comp, rt, mid, actors)
        _wait_material(world, comp, rt, mid)
        for name, value in (("NearDist", cam["near"]), ("FarDist", cam["far"]), ("LineWidth", line_width)):
            mid.set_scalar_parameter_value(name, value)
        for name, mode in PASSES:
            mid.set_scalar_parameter_value("Mode", mode)
            comp.capture_scene()
            unreal.RenderingLibrary.export_render_target(world, rt, out_dir, f"{name}.png")
            path = os.path.join(out_dir, f"{name}.png")
            if not os.path.isfile(path):
                raise CaptureError(f"导出 {name} 失败：{path} 不存在")
            files[name] = path
    finally:
        if capture_actor is not None:
            sub.destroy_actor(capture_actor)
        unreal.SystemLibrary.cancel_transaction(tx)
        sub.set_selected_level_actors(prev_selection)

    return CaptureResult(
        files=files, actors=[a.get_actor_label() for a in actors], asset_hint=asset_hint_for(actors),
        camera={"distance": round(cam["distance"], 1), "near": round(cam["near"], 1),
                "far": round(cam["far"], 1), "fov": FOV_DEG, "radius": round(radius, 1)},
        duration_s=time.perf_counter() - t0)
