"""P4：把 /vfx 任务的结果组装成场景里能播放的特效。

    T_<名>_Flipbook_D   图集贴图（Effects 贴图组、sRGB、带 Alpha）
    MI_<名>             M_ArtFlow_SubUV 的实例：行列 / 帧数 / 帧率 / 循环次数来自 flipbook.json，
                        Additive / Translucent 用 MI 的 BlendMode 覆盖
    NS_<名>             复制 NS_ArtFlow_SubUV_Template，只改 User 参数（材质、发射率、寿命、尺寸、速度……）
    预览 Actor          NiagaraActor，标签 ArtFlow_<名>，放在视口前方（Outliner 的 ArtFlow/VFX 文件夹）

目录：/Game/ArtFlow/Generated/<日期>/<job_id>/VFX/ —— 路径里带 /VFX/，P1 规范检查按特效贴图规则
（Effects 组、上限 1024）检查，而不是按道具贴图规则。

可撤销范围（2026-12-08 在 UE 5.8 实测，详见 docs/vfx_flipbook.md 第 5 节）：
- 贴图导入、复制 Niagara 资产本身不进事务（和 P2 / P3 一样：要删掉结果就删 job 目录）；
- 贴图设置、MI 参数、预览 Actor 包在一个 ScopedEditorTransaction 里，Ctrl+Z 一次撤销；
- NS 的 User 参数通过 Toolset 写入，Toolset 自带事务（单独一步撤销）。
"""

from __future__ import annotations

import json
import os
import time

import unreal

from . import generated

SUBFOLDER = "VFX"

# 每个预设在 Niagara 里的「手感」参数（User 参数默认值）。图集的帧数 / 帧率不在这里，来自 flipbook.json。
PRESET_FX: dict[str, dict] = {
    "fire": {"SpawnRate": 14.0, "Lifetime": 1.0, "SpriteSize": 120.0, "RandomRotation": 0.0,
             "SpawnRadius": 10.0, "Speed": 40.0, "ConeAngle": 8.0, "Gravity": (0.0, 0.0, 60.0),
             "Color": (1.0, 1.0, 1.0, 1.0), "_boost": 2.0, "_world_time": 0.0, "_lift": 40.0},
    "smoke": {"SpawnRate": 6.0, "Lifetime": 3.0, "SpriteSize": 160.0, "RandomRotation": 20.0,
              "SpawnRadius": 15.0, "Speed": 50.0, "ConeAngle": 15.0, "Gravity": (0.0, 0.0, 20.0),
              "Color": (0.85, 0.85, 0.85, 0.7), "_boost": 1.0, "_world_time": 0.0, "_lift": 60.0},
    # 光圈：少量不动的粒子，帧号用世界时间（所有粒子同步旋转，新旧粒子交叉淡入淡出）。
    # 发射率不低于 2：Spawn Rate 要累计满 1 个才出第一个粒子，1/s 时摆好后要等 1 秒才看得到。
    "magic_ring": {"SpawnRate": 2.0, "Lifetime": 1.5, "SpriteSize": 220.0, "RandomRotation": 0.0,
                   "SpawnRadius": 0.0, "Speed": 0.0, "ConeAngle": 0.0, "Gravity": (0.0, 0.0, 0.0),
                   "Color": (1.0, 1.0, 1.0, 1.0), "_boost": 2.0, "_world_time": 1.0, "_lift": 120.0},
}

_TEX_SETTINGS = {"srgb": True, "compression_settings": unreal.TextureCompressionSettings.TC_DEFAULT,
                 "lod_group": unreal.TextureGroup.TEXTUREGROUP_EFFECTS}


def vfx_folder(job_id: str) -> str:
    return f"{generated.job_folder(job_id)}/{SUBFOLDER}"


def mi_params(fb: dict, preset: str) -> dict[str, float]:
    """材质参数。粒子模式下一个粒子一生播 Loops 遍：Loops = 寿命 × 帧率 / 帧数（让播放速度等于图集帧率）。"""
    fx = PRESET_FX.get(preset, PRESET_FX["fire"])
    frames, fps = float(fb["frames"]), float(fb["fps"])
    return {"Rows": float(fb["rows"]), "Cols": float(fb["cols"]), "Frames": frames, "FPS": fps,
            "Loops": max(fx["Lifetime"] * fps / frames, 0.01), "UseWorldTime": fx["_world_time"],
            "EmissiveBoost": fx["_boost"], "FrameBlend": 1.0}


def effect_params(preset: str, material_path: str) -> dict:
    fx = PRESET_FX.get(preset, PRESET_FX["fire"])
    out = {k: v for k, v in fx.items() if not k.startswith("_")}
    out["SpriteMaterial"] = material_path
    return out


def create_subuv_instance(folder: str, asset: str, tex: unreal.Texture2D, fb: dict, preset: str, meta: dict):
    from ..materials import masters

    parent = masters.ensure_subuv_master()
    name = f"MI_{asset}"
    path = f"{folder}/{name}"
    eal, mel = unreal.EditorAssetLibrary, unreal.MaterialEditingLibrary
    if eal.does_asset_exist(path):
        mi = unreal.load_asset(path)
    else:
        mi = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            name, folder, unreal.MaterialInstanceConstant, unreal.MaterialInstanceConstantFactoryNew())
    mi.modify()
    mel.set_material_instance_parent(mi, parent)
    mel.set_material_instance_texture_parameter_value(mi, "Flipbook", tex)
    for k, v in mi_params(fb, preset).items():
        mel.set_material_instance_scalar_parameter_value(mi, k, v)
    # BlendMode 覆盖：Additive（火 / 魔法）不需要排序、叠加越多越亮；Translucent（烟）按 Alpha 遮挡
    ov = mi.get_editor_property("base_property_overrides")
    additive = fb.get("blend", "additive") == "additive"
    ov.set_editor_property("override_blend_mode", True)
    ov.set_editor_property("blend_mode", unreal.BlendMode.BLEND_ADDITIVE if additive
                           else unreal.BlendMode.BLEND_TRANSLUCENT)
    mi.set_editor_property("base_property_overrides", ov)
    mel.update_material_instance(mi)
    generated._set_metadata(mi, meta)
    return mi


def import_vfx_job(job: dict, local_files: dict[str, str], validate: bool = True, spawn_preview: bool = True,
                   location=None) -> dict:
    """job: GET /jobs/{id}；local_files: {产物文件名: 本地路径}。必须在游戏线程调用。

    返回 {"folder", "assets", "niagara", "material", "actor", "duration_s", "validation", "flipbook", "preset"}。
    """
    from ..vfx import niagara

    t0 = time.perf_counter()
    job_id, asset = job["job_id"], job["asset"]
    meta = dict(job.get("metadata") or {})
    folder = vfx_folder(job_id)
    outs = {o["role"]: o for o in job.get("outputs") or []}
    if "flipbook" not in outs or "flipbook_meta" not in outs:
        raise RuntimeError(f"任务 {job_id} 缺少图集或 flipbook.json")
    atlas_local = local_files.get(outs["flipbook"]["file"])
    meta_local = local_files.get(outs["flipbook_meta"]["file"])
    for p in (atlas_local, meta_local):
        if not p or not os.path.isfile(p):
            raise RuntimeError(f"找不到产物文件 {p}")
    with open(meta_local, encoding="utf-8") as f:
        fb = json.load(f)
    preset = fb.get("preset") or job.get("params", {}).get("preset", "fire")
    meta["ArtFlow.Flipbook"] = f"{fb['cols']}x{fb['rows']} frames={fb['frames']} fps={fb['fps']}"

    with unreal.ScopedSlowTask(5, f"ArtFlow：导入特效 {job_id}") as task:
        task.make_dialog(True)
        task.enter_progress_frame(1, "导入图集")
        tex = generated.import_files([{"local": atlas_local, "name": outs["flipbook"]["name"]}], folder)[0]

        task.enter_progress_frame(1, "贴图设置 / 材质实例 / 预览 Actor")
        with unreal.ScopedEditorTransaction(f"ArtFlow: 导入特效 {job_id}"):
            tex.modify()
            for k, v in _TEX_SETTINGS.items():
                tex.set_editor_property(k, v)
            generated._set_metadata(tex, meta)
            mi = create_subuv_instance(folder, asset, tex, fb, preset, meta)

        task.enter_progress_frame(1, "复制 Niagara 模板并改 User 参数")
        mi_path = mi.get_path_name().split(".")[0]
        ns = niagara.create_effect(folder, f"NS_{asset}", effect_params(preset, mi_path))
        generated._set_metadata(ns, meta)

        actor = None
        if spawn_preview:
            # 精灵以粒子位置为中心：预览点抬高半个精灵左右，避免一半埋在地面下
            base = location if location is not None else niagara.preview_location()
            location = unreal.Vector(base.x, base.y, base.z + PRESET_FX.get(preset, PRESET_FX["fire"])["_lift"])
            with unreal.ScopedEditorTransaction(f"ArtFlow: 摆放特效预览 {asset}"):
                actor = niagara.spawn_preview(ns, f"ArtFlow_{asset}", location)

        assets = [p.split(".")[0] for p in (tex.get_path_name(), mi.get_path_name(), ns.get_path_name())]
        unreal.EditorAssetLibrary.save_directory(folder, only_if_is_dirty=True, recursive=True)

        task.enter_progress_frame(1, "规范检查")
        validation = None
        if validate:
            from .. import validation as v

            rep = v.scan_and_report([folder], stem=f"p4_{job_id}")
            result = rep["result"]
            validation = {"counts": result.counts(), "report": rep["files"], "issues": [
                f"{i.severity} {i.rule_id} {i.asset.rsplit('/', 1)[-1]}: {i.message}" for i in result.issues]}
        task.enter_progress_frame(1)

    unreal.log(f"[ArtFlow] 已导入特效 {job_id} → {folder}（{preset}，{meta['ArtFlow.Flipbook']}）")
    return {"folder": folder, "assets": assets, "niagara": assets[2], "material": assets[1],
            "actor": actor.get_actor_label() if actor else None,
            "duration_s": time.perf_counter() - t0, "validation": validation, "flipbook": fb, "preset": preset}
