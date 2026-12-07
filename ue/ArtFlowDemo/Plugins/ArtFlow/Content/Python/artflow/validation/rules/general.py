"""通用规则 GEN-001 ~ GEN-003。"""

from __future__ import annotations

import os

import unreal

from ..model import rule

_MOUNTS_TO_CHECK = ("/Game/",)


@rule("GEN-001", "general", "error", "没有丢失的硬引用",
      locked="丢失引用的资产打包后直接报错或显示默认资源")
def gen_missing_refs(ctx):
    """被引用的包已经不存在（删资产时没修引用、或漏提交）。运行时表现为默认材质 / 空网格。"""
    if ctx.class_name == "ObjectRedirector":
        return
    reg = unreal.AssetRegistryHelpers.get_asset_registry()
    missing = []
    for dep in ctx.cache.dependencies(ctx.package_name, soft=False):
        if not dep.startswith(_MOUNTS_TO_CHECK):
            continue
        if not (reg.get_assets_by_package_name(dep) or []) and not unreal.EditorAssetLibrary.does_asset_exist(dep):
            missing.append(dep)
    if missing:
        yield f"引用的包不存在：{', '.join(missing[:5])}", {"missing": missing}


@rule("GEN-002", "general", "warning", "Generated 资产带齐 metadata")
def gen_generated_metadata(ctx):
    """AI 生成的资产必须能追溯 prompt / seed / 工作流 / job_id，否则无法复现，也说不清版权来源。"""
    marker = ctx.cfg.get("general.generated_marker", "/Generated/")
    if marker not in ctx.package_name + "/" or ctx.class_name == "ObjectRedirector":
        return
    required = ctx.cfg.get("general.required_generated_metadata") or []
    missing = [k for k in required if not ctx.metadata.get(k)]
    if missing:
        yield f"缺少 metadata：{', '.join(missing)}", {"missing": missing}


@rule("GEN-003", "general", "info", "导入源文件仍可找到",
      applies_to=("Texture2D", "StaticMesh", "SkeletalMesh", "AnimSequence"))
def gen_source_file(ctx):
    """源文件丢了就没法重新导入；仅提示，因为源文件可能在别人的机器或资产库里。"""
    import_data = ctx.prop("asset_import_data")
    if import_data is None:
        return
    files = [f for f in (import_data.extract_filenames() or []) if f]
    if files and not any(os.path.isfile(f) for f in files):
        yield f"导入源文件不存在：{files[0]}", {"files": list(files)}
