"""命名规则 NAME-001 ~ NAME-006。"""

from __future__ import annotations

from .. import classify
from ..model import rule
from ._common import rename_asset

_SKIP_CLASSES = ("ObjectRedirector",)


@rule("NAME-001", "naming", "error", "前缀与资产类型一致", fix="irreversible")
def name_prefix(ctx):
    """资产名前缀必须符合类型约定（映射表见配置 naming.prefixes）。"""
    if ctx.class_name in _SKIP_CLASSES:
        return
    ok = classify.has_valid_prefix(ctx.name, ctx.class_name, ctx.cfg)
    if ok is False:
        expected = classify.expected_prefixes(ctx.class_name, ctx.cfg)
        new_name = classify.suggest_prefixed_name(classify.sanitize_name(ctx.name), ctx.class_name, ctx.cfg)
        yield (f"{ctx.class_name} 应以 {' / '.join(expected)} 开头，建议改名为 {new_name}",
               {"new_name": new_name})


@name_prefix.fixer
def _fix_prefix(ctx, issue):
    # 先过一遍非法字符，避免与 NAME-003 互相打架
    new_name = classify.suggest_prefixed_name(classify.sanitize_name(ctx.name), ctx.class_name, ctx.cfg)
    return rename_asset(ctx, new_name)


@rule("NAME-002", "naming", "warning", "贴图后缀与用途一致", applies_to=("Texture2D",))
def name_texture_suffix(ctx):
    """贴图名必须以用途后缀结尾（_D/_N/_ORM/_M/_E/_H/_A…），UI 目录下的贴图豁免。"""
    if classify.path_matches(ctx.object_path, ctx.cfg.get("texture.ui_path_patterns")):
        return
    if classify.texture_suffix_usage(ctx.name, ctx.cfg) is None:
        suffixes = " ".join(sorted(ctx.cfg.get("naming.texture_suffixes") or {}))
        yield f"缺少用途后缀，无法判断是颜色 / 法线 / 遮罩贴图（可用后缀：{suffixes}）"


@rule("NAME-003", "naming", "error", "名称只含 [A-Za-z0-9_]", fix="irreversible")
def name_charset(ctx):
    """空格、中文、连字符等字符在部分平台 / 版本控制 / 打包工具里会出问题。"""
    if ctx.class_name in _SKIP_CLASSES:
        return
    if not classify.VALID_NAME_RE.match(ctx.name):
        new_name = classify.sanitize_name(ctx.name)
        yield f"名称含非法字符，建议改名为 {new_name}", {"new_name": new_name}


@name_charset.fixer
def _fix_charset(ctx, issue):
    new_name = classify.sanitize_name(ctx.name)
    ok = classify.has_valid_prefix(new_name, ctx.class_name, ctx.cfg)
    if ok is False:
        new_name = classify.suggest_prefixed_name(new_name, ctx.class_name, ctx.cfg)
    return rename_asset(ctx, new_name)


@rule("NAME-004", "naming", "warning", "不是默认 / 临时名")
def name_default(ctx):
    if ctx.class_name in _SKIP_CLASSES:
        return
    hit = classify.matches_any(ctx.name, ctx.cfg.get("naming.default_name_patterns"))
    if hit:
        yield f"名称像是编辑器默认名或临时副本（匹配 {hit}），请按内容命名"


@rule("NAME-005", "naming", "error", "名称与路径长度")
def name_length(ctx):
    """名称过长会让 cook 后的路径超过 Windows 260 字符限制，在部分平台打包失败。"""
    if ctx.class_name in _SKIP_CLASSES:
        return
    max_name = int(ctx.cfg.get("naming.max_name_length", 64))
    max_path = int(ctx.cfg.get("naming.max_package_path_length", 180))
    if len(ctx.name) > max_name:
        yield f"名称 {len(ctx.name)} 个字符，超过上限 {max_name}", {"length": len(ctx.name)}
    if len(ctx.package_name) > max_path:
        yield f"包路径 {len(ctx.package_name)} 个字符，超过上限 {max_path}", {"length": len(ctx.package_name)}


@rule("NAME-006", "naming", "warning", "不带版本 / 状态后缀")
def name_version(ctx):
    """版本应由版本控制管理，名字里的 _v2 / _final 会在引用里到处扩散。"""
    if ctx.class_name in _SKIP_CLASSES:
        return
    hit = classify.matches_any(ctx.name, ctx.cfg.get("naming.version_suffix_patterns"))
    if hit:
        yield f"名称带版本或状态后缀（匹配 {hit}）"

