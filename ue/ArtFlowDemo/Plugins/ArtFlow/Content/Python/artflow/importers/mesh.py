"""P3：把图生 3D 的结果导入 UE —— 静态网格（含 UCX 碰撞、LOD）+ 贴图 + 按母版建 MI + 规范检查报告。

目标目录：/Game/ArtFlow/Generated/<YYYYMMDD>/<job_id>/，产物：
    SM_<Asset>          LOD0 来自 <SM>.fbx（UCX_ 碰撞一起导入），LOD1..N 来自 <SM>_LODn.fbx
    T_<Asset>_D/_N/_ORM 贴图（_N 在服务端已转成 DirectX 约定，导入时不翻绿通道）
    MI_<Asset>          父材质 M_ArtFlow_Prop（v2），接上三张贴图，槽 0 指向它

导入设置全部写在代码里（AssetImportTask.automated=True + FbxImportUI），不弹对话框：
- 不导入 FBX 里的材质 / 贴图（材质由 MI 负责）、不自动生成碰撞（用 UCX_）、每个 UCX 一个凸包；
- 生成光照贴图 UV（UV1）；导入法线、切线由 UE 用 MikkTSpace 重新计算 —— Blender 烘焙法线贴图也用
  MikkTSpace，两边切线基一致，法线贴图才不会出现接缝处的明暗错位（P1 MESH-017 也要求 MikkTSpace）；
- convert_scene_unit=True：按 FBX 文件里的单位换算成厘米。实测不开时 1 米高的模型导入只有 1 cm
  （Blender 的 FBX_SCALE_UNITS 写的是单位系数，旧版导入器默认不换算），P1 的 MESH-014 当场抓到了。

为什么用旧版 FBX 导入器而不是 Interchange：见 _legacy_fbx() 的说明（2026-12-08 在 UE 5.8 实测）。

可撤销范围（同 P2）：导入新建资产本身不进事务；「设置贴图属性 / 建 MI / 指定材质槽」在一个
ScopedEditorTransaction 里，Ctrl+Z 能撤销。要删掉一次生成的结果，直接删 job 目录。
"""

from __future__ import annotations

import os
import time
from contextlib import contextmanager

import unreal

from . import generated

_INTERCHANGE_FBX_CVAR = "Interchange.FeatureFlags.Import.FBX"


@contextmanager
def _legacy_fbx():
    """临时关掉 FBX 的 Interchange 导入，结束后恢复原值。

    UE 5.8 默认用 Interchange 导入 FBX，此时 AssetImportTask.options 里的 FbxImportUI 会被忽略，
    UCX 碰撞 / 光照贴图 UV / 法线导入方式只能靠 Interchange 的 Pipeline 资产配置，代码里很难固定；
    旧版导入器的选项是纯属性，写在代码里可以复现。P2 导入贴图时也遇到同类问题（不进事务）。
    """
    old = unreal.SystemLibrary.get_console_variable_bool_value(_INTERCHANGE_FBX_CVAR)
    unreal.SystemLibrary.execute_console_command(None, f"{_INTERCHANGE_FBX_CVAR} 0")
    try:
        yield
    finally:
        unreal.SystemLibrary.execute_console_command(None, f"{_INTERCHANGE_FBX_CVAR} {int(bool(old))}")


def fbx_options() -> unreal.FbxImportUI:
    ui = unreal.FbxImportUI()
    ui.set_editor_property("import_mesh", True)
    ui.set_editor_property("import_as_skeletal", False)
    ui.set_editor_property("import_animations", False)
    ui.set_editor_property("import_materials", False)
    ui.set_editor_property("import_textures", False)
    ui.set_editor_property("automated_import_should_detect_type", False)
    ui.set_editor_property("mesh_type_to_import", unreal.FBXImportType.FBXIT_STATIC_MESH)
    sm = ui.get_editor_property("static_mesh_import_data")
    sm.set_editor_property("combine_meshes", True)
    sm.set_editor_property("auto_generate_collision", False)
    sm.set_editor_property("one_convex_hull_per_ucx", True)
    sm.set_editor_property("generate_lightmap_u_vs", True)
    sm.set_editor_property("remove_degenerates", True)
    sm.set_editor_property("build_nanite", False)       # 道具走 LOD；Nanite 由 P1 MESH-011 按面数判断
    sm.set_editor_property("import_uniform_scale", 1.0)
    sm.set_editor_property("convert_scene", True)
    sm.set_editor_property("convert_scene_unit", True)
    sm.set_editor_property("normal_import_method", unreal.FBXNormalImportMethod.FBXNIM_IMPORT_NORMALS)
    return ui


def import_fbx(local: str, folder: str, name: str) -> unreal.StaticMesh:
    t = unreal.AssetImportTask()
    t.set_editor_property("filename", local)
    t.set_editor_property("destination_path", folder)
    t.set_editor_property("destination_name", name)
    t.set_editor_property("automated", True)
    t.set_editor_property("replace_existing", True)
    t.set_editor_property("save", False)
    t.set_editor_property("options", fbx_options())
    with _legacy_fbx():
        unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks([t])
    paths = list(t.get_editor_property("imported_object_paths") or [])
    meshes = [unreal.load_asset(p) for p in paths]
    meshes = [m for m in meshes if isinstance(m, unreal.StaticMesh)]
    if not meshes:
        raise RuntimeError(f"FBX 导入失败：{local}（查看 Output Log）")
    return meshes[0]


def import_lods(mesh: unreal.StaticMesh, lod_files: list[tuple[int, str]]) -> list[int]:
    """LOD1..N：每个 FBX 导入为对应 LOD 级。返回导入后各级三角面数。"""
    sub = unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem)
    with _legacy_fbx():
        for lod, path in sorted(lod_files):
            got = sub.import_lod(mesh, lod, path)
            if got != lod:
                raise RuntimeError(f"导入 LOD{lod} 失败（返回 {got}）：{path}")
    return [int(mesh.get_num_triangles(i)) for i in range(int(mesh.get_num_lods()))]


def use_mikktspace(mesh: unreal.StaticMesh) -> None:
    """每级 LOD 的构建设置都开 MikkTSpace（导入时 UE 默认值不一定是开的）。"""
    sub = unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem)
    for lod in range(int(mesh.get_num_lods())):
        bs = sub.get_lod_build_settings(mesh, lod)
        if not bs.get_editor_property("use_mikk_t_space"):
            bs.set_editor_property("use_mikk_t_space", True)
            sub.set_lod_build_settings(mesh, lod, bs)


def import_mesh_job(job: dict, local_files: dict[str, str], validate: bool = True) -> dict:
    """job: GET /jobs/{id}（kind=mesh）；local_files: {文件名: 本地路径}。必须在游戏线程调用。"""
    t0 = time.perf_counter()
    job_id = job["job_id"]
    meta = dict(job.get("metadata") or {})
    folder = generated.job_folder(job_id)
    outputs = job.get("outputs") or []

    def local(o):
        p = local_files.get(o["file"])
        if not p or not os.path.isfile(p):
            raise RuntimeError(f"找不到产物文件 {o['file']}（{p}）")
        return p

    mesh_out = next(o for o in outputs if o["role"] == "mesh")
    lod_outs = [o for o in outputs if o["role"] == "lod"]
    tex_outs = [o for o in outputs if o.get("usage") in ("diffuse", "normal", "orm") and o.get("name")]
    steps: dict[str, float] = {}

    with unreal.ScopedSlowTask(5, f"ArtFlow：导入 {job_id}") as task:
        task.make_dialog(True)
        task.enter_progress_frame(1, "导入贴图")
        s = time.perf_counter()
        tex_files = [{"local": local(o), "name": o["name"], "usage": o["usage"]} for o in tex_outs]
        textures = generated.import_files(tex_files, folder)
        steps["textures"] = time.perf_counter() - s

        task.enter_progress_frame(1, "导入网格（含 UCX 碰撞）")
        s = time.perf_counter()
        mesh = import_fbx(local(mesh_out), folder, mesh_out["name"])
        steps["mesh"] = time.perf_counter() - s

        task.enter_progress_frame(1, "导入 LOD")
        s = time.perf_counter()
        lod_tris = import_lods(mesh, [(o["lod"], local(o)) for o in lod_outs])
        use_mikktspace(mesh)
        steps["lods"] = time.perf_counter() - s

        task.enter_progress_frame(1, "贴图设置 / 材质实例 / metadata")
        by_usage: dict[str, unreal.Texture2D] = {}
        with unreal.ScopedEditorTransaction(f"ArtFlow: 设置 {job_id} 的贴图、材质实例与材质槽"):
            for f, tex in zip(tex_files, textures):
                tex.modify()
                generated._apply_texture_settings(tex, f["usage"])
                if f["usage"] == "normal":
                    # 服务端已转 DirectX（manifest normal_convention=directx），这里明确不翻转
                    tex.set_editor_property("flip_green_channel", False)
                generated._set_metadata(tex, meta)
                by_usage[f["usage"]] = tex
            mi = generated.create_prop_instance(folder, job["asset"], by_usage, meta)
            mesh.modify()
            mesh.set_material(0, mi)
            generated._set_metadata(mesh, meta)
        sub = unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem)
        collision = {"convex": int(sub.get_convex_collision_count(mesh)),
                     "simple": int(sub.get_simple_collision_count(mesh))}
        assets = [mesh.get_path_name().split(".")[0], mi.get_path_name().split(".")[0]] + \
                 [t.get_path_name().split(".")[0] for t in textures]
        unreal.EditorAssetLibrary.save_directory(folder, only_if_is_dirty=True, recursive=True)

        task.enter_progress_frame(1, "规范检查")
        validation = None
        if validate:
            from .. import validation as v

            rep = v.scan_and_report([folder], stem=f"p3_{job_id}")
            result = rep["result"]
            validation = {"counts": result.counts(), "report": rep["files"],
                          "issues": [f"{i.severity} {i.rule_id} {i.asset.rsplit('/', 1)[-1]}: {i.message}"
                                     for i in result.issues]}

    bbox = mesh.get_bounding_box()
    size_cm = [round(float(getattr(bbox.max, a) - getattr(bbox.min, a)), 1) for a in "xyz"]
    unreal.log(f"[ArtFlow] 已导入 {job_id} → {folder}：LOD 面数 {lod_tris}，碰撞 {collision}，尺寸 {size_cm}cm")
    return {"folder": folder, "assets": assets, "duration_s": time.perf_counter() - t0,
            "mesh": mesh.get_path_name().split(".")[0], "lod_tris": lod_tris, "collision": collision,
            "size_cm": size_cm, "steps_s": {k: round(v, 2) for k, v in steps.items()},
            "validation": validation}
