"""给关卡里选中的模型画贴图：导出选中模型 → 服务端截四视角、重画、投影 → 导入颜色贴图 → 建 MI 贴回同一个物体。

模型资产本身不改，只改关卡里这个组件的材质（材质槽覆盖），在一个事务里，Ctrl+Z 能换回原来的材质。
法线 / ORM 沿用模型资产自带的 M_ArtFlow_Prop 实例里的贴图；没有就用母版默认值。
要求 UV0 不重叠、在 0–1 内，由 Blender 侧检查（process_mesh.py step_check_uv），不合格直接报错。
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass

import unreal

from .importers import generated


@dataclass
class Target:
    """只存名字和路径，不存 Actor 引用：生成要几分钟，中途换关卡时留着引用会拖住旧关卡。"""
    mesh: str                              # 静态网格资产路径
    components: list[tuple[str, str]]      # [(Actor 名, 组件名)]
    asset_hint: str


def selected_target() -> Target:
    from .capture import scene_capture

    comps = []
    for a in scene_capture.selected_mesh_actors():
        comps += [(a, c) for c in a.get_components_by_class(unreal.StaticMeshComponent)
                  if c.get_editor_property("static_mesh")]
    if not comps:
        raise RuntimeError("先在关卡里选中一个静态网格模型")
    meshes = {c.get_editor_property("static_mesh").get_path_name() for _, c in comps}
    if len(meshes) > 1:
        raise RuntimeError(f"选中了 {len(meshes)} 种模型，一次只能画一个；拼出来的白模要先合并成一个网格")
    name = comps[0][1].get_editor_property("static_mesh").get_name()
    return Target(meshes.pop(), [(a.get_name(), c.get_name()) for a, c in comps], name.removeprefix("SM_"))


def export_fbx(mesh_path: str, filename: str) -> bytes:
    mesh = unreal.load_asset(mesh_path)
    opt = unreal.FbxExportOption()
    for k in ("collision", "level_of_detail", "vertex_color"):
        opt.set_editor_property(k, False)
    task = unreal.AssetExportTask()
    for k, v in (("object", mesh), ("filename", filename), ("exporter", unreal.StaticMeshExporterFBX()),
                 ("options", opt), ("automated", True), ("prompt", False), ("replace_identical", True)):
        task.set_editor_property(k, v)
    os.makedirs(os.path.dirname(filename), exist_ok=True)
    if not unreal.Exporter.run_asset_export_task(task) or not os.path.isfile(filename):
        raise RuntimeError(f"导出模型失败：{mesh_path}（查看 Output Log）")
    with open(filename, "rb") as f:
        return f.read()


def _own_maps(mesh) -> dict[str, unreal.Texture]:
    """模型资产自带的法线 / ORM。只认单材质槽、父材质是 ArtFlow 母版的情况，别的材质参数含义不确定。"""
    from .materials import masters

    slots = mesh.get_editor_property("static_materials")
    mi = mesh.get_material(0) if len(slots) == 1 else None
    if not isinstance(mi, unreal.MaterialInstanceConstant) or mi.get_base_material() != masters.ensure_prop_master():
        return {}
    get = unreal.MaterialEditingLibrary.get_material_instance_texture_parameter_value
    return {u: t for u, t in (("normal", get(mi, "Normal")), ("orm", get(mi, "ORM"))) if t}


def _find_components(target: Target) -> list:
    out = []
    for a in unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors():
        for name, comp in target.components:
            if a.get_name() != name:
                continue
            out += [c for c in a.get_components_by_class(unreal.StaticMeshComponent) if c.get_name() == comp
                    and c.get_editor_property("static_mesh")
                    and c.get_editor_property("static_mesh").get_path_name() == target.mesh]
    return out


def apply_material(target: Target, mi, label: str) -> int:
    """把 MI 贴到当初选中的组件上，返回贴了几个。物体已被删掉 / 换了关卡时返回 0。"""
    comps = _find_components(target)
    if comps:
        with unreal.ScopedEditorTransaction(f"ArtFlow: 给模型换上 {label}"):
            for c in comps:
                c.modify()
                for i in range(c.get_num_materials()):
                    c.set_material(i, mi)
    return len(comps)


def import_job(job: dict, local_files: dict[str, str], target: Target) -> dict:
    t0 = time.perf_counter()
    job_id, meta = job["job_id"], dict(job.get("metadata") or {})
    meta["ArtFlow.TargetMesh"] = target.mesh
    folder = generated.job_folder(job_id)
    out = next(o for o in job["outputs"] if o["role"] == "basecolor")
    local = local_files.get(out["file"])
    if not local or not os.path.isfile(local):
        raise RuntimeError(f"找不到产物文件 {out['file']}（{local}）")
    with unreal.ScopedSlowTask(2, f"ArtFlow：导入 {job_id}") as task:
        task.make_dialog(True)
        task.enter_progress_frame(1, "导入贴图、建材质实例")
        tex = generated.import_files([{"local": local, "name": out["name"]}], folder)[0]
        generated._apply_texture_settings(tex, "diffuse")
        generated._set_metadata(tex, meta)
        maps = {"diffuse": tex, **_own_maps(unreal.load_asset(target.mesh))}
        mi = generated.create_prop_instance(folder, job["asset"], maps, meta)
        unreal.EditorAssetLibrary.save_directory(folder, only_if_is_dirty=True, recursive=True)
        # 先存盘再贴：事务里只有「换材质」这一件事，Ctrl+Z 一次就回到白模
        applied = apply_material(target, mi, mi.get_name())
        task.enter_progress_frame(1, "规范检查")
        from . import validation as v

        result = v.scan([folder])
    assets = [mi.get_path_name().split(".")[0], tex.get_path_name().split(".")[0]]
    unreal.log(f"[ArtFlow] 已导入 {job_id} → {folder}，贴到 {applied} 个组件，沿用贴图 {sorted(set(maps) - {'diffuse'})}")
    return {"folder": folder, "assets": assets, "applied": applied, "duration_s": time.perf_counter() - t0,
            "validation": {"counts": result.counts(), "issues": [
                f"{i.severity} {i.rule_id} {i.asset.rsplit('/', 1)[-1]}: {i.message}" for i in result.issues]}}
