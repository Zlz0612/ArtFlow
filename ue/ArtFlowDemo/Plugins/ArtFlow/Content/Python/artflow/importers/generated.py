"""把 orchestrator 的生成结果导入 Content Browser。

目标目录：/Game/ArtFlow/Generated/<YYYYMMDD>/<job_id>/
每张贴图：
- 按用途设置 sRGB / 压缩 / LOD 组（与 P1 规范检查的 texture.usages 一致，导入即合规）；
- 写 metadata：ArtFlow.Prompt / Seed / Workflow / JobId（P1 的 GEN-002 必需）+ StyleRef / Model 等；
贴图任务额外按 M_ArtFlow_Prop 母版建 MI_<Asset>，接上 BaseColor / Normal / ORM。
导入后对该目录跑一次 P1 规范检查，结果写进返回值。

可撤销范围（如实说明，2026-12-07 在 UE 5.8.4 实测）：
- AssetImportTask 新建资产本身不进事务，Ctrl+Z 删不掉导入的贴图；
- 「改贴图设置 / 建 MI 并接贴图参数」包在一个 ScopedEditorTransaction 里，Ctrl+Z 能撤销；
- metadata tag 存在包级的 MetaData 里，Python 的 set_metadata_tag 不进事务，撤销后 tag 仍在。
  metadata 是「来源记录」不是编辑操作，保留反而更安全；
要删掉一次生成的结果，直接删除 job 目录即可。

导入用旧版 TextureFactory 而不是默认的 Interchange：实测 UE 5.8 里 Interchange 导入的贴图没有
RF_Transactional 标记，modify() 不进事务，导致上面那个事务对贴图实际上撤不回来。
"""

from __future__ import annotations

import os
import time
from datetime import datetime

import unreal

GENERATED_ROOT = "/Game/ArtFlow/Generated"

_USAGE_SETTINGS = {
    "diffuse": {"srgb": True, "compression_settings": "TC_DEFAULT", "lod_group": "TEXTUREGROUP_WORLD"},
    "normal": {"srgb": False, "compression_settings": "TC_NORMALMAP",
               "lod_group": "TEXTUREGROUP_WORLD_NORMAL_MAP"},
    "orm": {"srgb": False, "compression_settings": "TC_MASKS", "lod_group": "TEXTUREGROUP_WORLD_SPECULAR"},
}
_MI_PARAMS = {"diffuse": "BaseColor", "normal": "Normal", "orm": "ORM"}


def job_folder(job_id: str, created_at: str | None = None) -> str:
    """日期取自 job_id（<kind>_<YYYYMMDD>_<HHMMSS>_<hex>），同一个任务重复导入落在同一目录。
    P6 批量任务的 job_id 是 batch_<id>_<序号>，日期改取任务的创建时间（created_at，ISO 格式）。"""
    parts = job_id.split("_")
    ok = len(parts) > 2 and parts[1].isdigit() and len(parts[1]) == 8
    if ok:
        day = parts[1]
    elif created_at and len(created_at) >= 10 and created_at[:4].isdigit():
        day = created_at[:10].replace("-", "")
    else:
        day = f"{datetime.now():%Y%m%d}"
    return f"{GENERATED_ROOT}/{day}/{job_id}"


def _apply_texture_settings(tex: unreal.Texture2D, usage: str) -> None:
    cfg = _USAGE_SETTINGS.get(usage)
    if not cfg:
        return
    tex.set_editor_property("srgb", cfg["srgb"])
    tex.set_editor_property("compression_settings",
                            getattr(unreal.TextureCompressionSettings, cfg["compression_settings"]))
    tex.set_editor_property("lod_group", getattr(unreal.TextureGroup, cfg["lod_group"]))


def _set_metadata(asset, meta: dict[str, str]) -> None:
    eal = unreal.EditorAssetLibrary
    for key, value in meta.items():
        # metadata 值有长度上限的风险很低，但 prompt 可能很长，截一下避免 Details 面板难看
        eal.set_metadata_tag(asset, key, str(value)[:2000])


def import_files(files: list[dict], folder: str) -> list[unreal.Texture2D]:
    """files: [{"local": 本地路径, "name": 资产名}]。返回导入后的贴图对象（顺序一致）。"""
    tasks = []
    for f in files:
        t = unreal.AssetImportTask()
        t.set_editor_property("filename", f["local"])
        t.set_editor_property("destination_path", folder)
        t.set_editor_property("destination_name", f["name"])
        t.set_editor_property("automated", True)
        t.set_editor_property("replace_existing", True)
        t.set_editor_property("save", False)
        t.set_editor_property("factory", unreal.TextureFactory())
        tasks.append(t)
    unreal.AssetToolsHelpers.get_asset_tools().import_asset_tasks(tasks)
    out = []
    for f, t in zip(files, tasks):
        paths = list(t.get_editor_property("imported_object_paths") or [])
        if not paths:
            raise RuntimeError(f"导入失败：{f['local']}（查看 Output Log 里的 Interchange / 导入错误）")
        out.append(unreal.load_asset(paths[0]))
    return out


def create_prop_instance(folder: str, asset: str, textures: dict[str, unreal.Texture2D], meta: dict):
    from ..materials import masters

    parent = masters.ensure_prop_master()
    name = f"MI_{asset}"
    path = f"{folder}/{name}"
    eal = unreal.EditorAssetLibrary
    if eal.does_asset_exist(path):
        mi = unreal.load_asset(path)
    else:
        factory = unreal.MaterialInstanceConstantFactoryNew()
        mi = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            name, folder, unreal.MaterialInstanceConstant, factory)
    mel = unreal.MaterialEditingLibrary
    mel.set_material_instance_parent(mi, parent)
    for usage, tex in textures.items():
        param = _MI_PARAMS.get(usage)
        if param:
            mel.set_material_instance_texture_parameter_value(mi, param, tex)
    _set_metadata(mi, meta)
    return mi


def import_job(job: dict, local_files: dict[str, str], validate: bool = True, show_dialog: bool = True) -> dict:
    """job: GET /jobs/{id} 的返回；local_files: {输出文件名: 本地路径}（已下载 / 交换目录里的文件）。
    show_dialog=False：后台自动入库用，不弹进度对话框打断美术手上的操作。

    返回 {"folder", "assets", "duration_s", "validation": {...} | None}。必须在游戏线程调用。
    """
    t0 = time.perf_counter()
    job_id = job["job_id"]
    meta = dict(job.get("metadata") or {})
    folder = job_folder(job_id, job.get("created_at"))
    outputs = [o for o in job.get("outputs") or [] if o.get("usage") != "debug" and o.get("name")]
    if not outputs:
        raise RuntimeError(f"任务 {job_id} 没有可导入的产物")
    files = []
    for o in outputs:
        local = local_files.get(o["file"])
        if not local or not os.path.isfile(local):
            raise RuntimeError(f"找不到产物文件 {o['file']}（{local}）")
        files.append({"local": local, "name": o["name"], "usage": o["usage"]})

    with unreal.ScopedSlowTask(3, f"ArtFlow：导入 {job_id}") as task:
        if show_dialog:
            task.make_dialog(True)
        task.enter_progress_frame(1, "导入贴图")
        textures = import_files(files, folder)
        task.enter_progress_frame(1, "设置贴图属性 / metadata")
        by_usage: dict[str, unreal.Texture2D] = {}
        with unreal.ScopedEditorTransaction(f"ArtFlow: 设置 {job_id} 的贴图属性与 metadata"):
            for f, tex in zip(files, textures):
                if not tex.modify():
                    unreal.log_warning(f"[ArtFlow] {tex.get_name()} 不支持撤销（未标记 Transactional）")
                _apply_texture_settings(tex, f["usage"])
                _set_metadata(tex, meta)
                by_usage.setdefault(f["usage"], tex)
            mi = None
            if job.get("kind") == "texture":
                mi = create_prop_instance(folder, job["asset"], by_usage, meta)
        assets = [t.get_path_name().split(".")[0] for t in textures]
        if mi is not None:
            assets.append(mi.get_path_name().split(".")[0])
        unreal.EditorAssetLibrary.save_directory(folder, only_if_is_dirty=True, recursive=True)
        task.enter_progress_frame(1, "规范检查")
        validation = None
        if validate:
            from .. import validation as v

            result = v.scan([folder])
            validation = {"counts": result.counts(), "issues": [
                f"{i.severity} {i.rule_id} {i.asset.rsplit('/', 1)[-1]}: {i.message}" for i in result.issues]}

    unreal.log(f"[ArtFlow] 已导入 {job_id} → {folder}（{len(assets)} 个资产）")
    return {"folder": folder, "assets": assets, "duration_s": time.perf_counter() - t0,
            "validation": validation}
