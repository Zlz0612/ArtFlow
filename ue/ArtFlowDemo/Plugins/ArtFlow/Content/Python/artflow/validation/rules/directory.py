"""目录规则 DIR-001 ~ DIR-005。"""

from __future__ import annotations

import unreal

from .. import classify
from ..model import FOLDER, rule


@rule("DIR-001", "directory", "warning", "资产位于允许的根目录下")
def dir_allowed_root(ctx):
    """散落在 /Game 根目录或随手建的目录里的资产，后续很难归档、迁移和做权限管理。"""
    if ctx.class_name == "ObjectRedirector":
        return
    roots = ctx.cfg.get("directory.allowed_roots") or []
    if not any(ctx.package_name == r or ctx.package_name.startswith(r.rstrip("/") + "/") for r in roots):
        yield f"资产不在允许的根目录下（{', '.join(roots)}）"


@rule("DIR-002", "directory", "warning", "没有遗留的 Redirector", applies_to=("ObjectRedirector",),
      fix="irreversible")
def dir_redirector(ctx):
    """重命名 / 移动后留下的 Redirector 会拖慢加载，团队协作时容易出现「改了名但别人还引用旧路径」。"""
    refs = ctx.cache.referencers(ctx.package_name, soft=True)
    yield (f"遗留 Redirector，仍被 {len(refs)} 个包引用", {"referencers": refs})


@dir_redirector.fixer
def _fix_redirector(ctx, issue):
    # 引擎没有把 Fixup Redirectors 暴露给 Python：加载引用方（加载时会把指针解析到新资产），重存，再删 Redirector
    refs = ctx.cache.referencers(ctx.package_name, soft=True)
    resaved = []
    for pkg in refs:
        for path in unreal.EditorAssetLibrary.list_assets(pkg, recursive=False, include_folder=False) or [pkg]:
            obj = unreal.EditorAssetLibrary.load_asset(path)
            if obj is None:
                continue
            obj.modify()
            unreal.EditorAssetLibrary.save_loaded_asset(obj, only_if_is_dirty=False)
            resaved.append(path)
    ctx._obj = None
    if not unreal.EditorAssetLibrary.delete_asset(ctx.package_name):
        raise RuntimeError(f"引用方已重存，但删除 Redirector 失败：{ctx.package_name}")
    return f"重存 {len(resaved)} 个引用方并删除 Redirector {ctx.package_name}"


@rule("DIR-003", "directory", "info", "没有空文件夹", applies_to=(FOLDER,), fix="irreversible")
def dir_empty(ctx):
    if not unreal.EditorAssetLibrary.does_directory_exist(ctx.object_path):
        return  # 注册表缓存里还留着已删除目录的路径
    if not unreal.EditorAssetLibrary.does_directory_have_assets(ctx.object_path, recursive=True):
        yield "空文件夹"


@dir_empty.fixer
def _fix_empty(ctx, issue):
    if unreal.EditorAssetLibrary.does_directory_have_assets(ctx.object_path, recursive=True):
        raise RuntimeError("目录已不为空，跳过")
    if not unreal.EditorAssetLibrary.delete_directory(ctx.object_path):
        raise RuntimeError(f"删除目录失败：{ctx.object_path}")
    return f"删除空目录 {ctx.object_path}（撤销：重新创建该目录）"


@rule("DIR-004", "directory", "error", "正式资产不引用 Developers 目录")
def dir_developers_ref(ctx):
    """个人目录不进正式提交 / 不参与 cook，被正式资产引用就会在别人机器上丢引用。"""
    dev = ctx.cfg.get("directory.developers_root", "/Game/Developers").rstrip("/") + "/"
    if ctx.package_name.startswith(dev) or ctx.class_name == "ObjectRedirector":
        return
    bad = [d for d in ctx.cache.dependencies(ctx.package_name, soft=True) if d.startswith(dev)]
    if bad:
        yield f"引用了个人目录下的资产：{', '.join(bad[:5])}", {"dependencies": bad}


@rule("DIR-005", "directory", "error", "目录名只含 [A-Za-z0-9_]", applies_to=(FOLDER,))
def dir_name_charset(ctx):
    """只检查目录自身这一级的名字，避免父目录的问题在每个子目录重复报告。"""
    if not classify.VALID_NAME_RE.match(ctx.name):
        yield f"目录名「{ctx.name}」含非法字符（空格 / 中文 / 连字符等）"
