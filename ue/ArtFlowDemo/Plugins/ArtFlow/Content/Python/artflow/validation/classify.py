"""资产分类：贴图用途、网格档位、命名检查等纯字符串逻辑。不依赖 unreal。"""

from __future__ import annotations

import re
from typing import Optional

VALID_NAME_RE = re.compile(r"^[A-Za-z0-9_]+$")


def asset_name_of(object_path: str) -> str:
    """'/Game/A/T_X.T_X' -> 'T_X'；目录或包名同样适用。"""
    tail = object_path.rstrip("/").rsplit("/", 1)[-1]
    return tail.split(".", 1)[0]


def package_of(object_path: str) -> str:
    return object_path.split(".", 1)[0]


def folder_of(object_path: str) -> str:
    return package_of(object_path).rsplit("/", 1)[0]


def path_matches(path: str, patterns) -> bool:
    """路径片段匹配（大小写不敏感），例如 '/UI/' 匹配 '/Game/ArtFlow/UI/T_Icon'。"""
    low = path.lower() + "/"
    return any(p.lower() in low for p in (patterns or ()))


# ---------------------------------------------------------------- 命名

def expected_prefixes(class_name: str, cfg) -> list[str]:
    return list((cfg.get("naming.prefixes") or {}).get(class_name) or [])


def has_valid_prefix(name: str, class_name: str, cfg) -> Optional[bool]:
    """None 表示该类型没有命名约定（不检查）。"""
    prefixes = expected_prefixes(class_name, cfg)
    if not prefixes:
        return None
    return any(name.startswith(p) for p in prefixes)


def suggest_prefixed_name(name: str, class_name: str, cfg) -> Optional[str]:
    prefixes = expected_prefixes(class_name, cfg)
    if not prefixes:
        return None
    base = name
    known = sorted({p for ps in (cfg.get("naming.prefixes") or {}).values() for p in ps}
                   | set(cfg.get("naming.strip_wrong_prefixes") or []), key=len, reverse=True)
    for p in known:
        if p.endswith("_") and base.startswith(p):
            base = base[len(p):]
            break
        if not p.endswith("_") and base.startswith(p + "_"):
            base = base[len(p) + 1:]
            break
    return prefixes[0] + base


def sanitize_name(name: str) -> str:
    """把非法字符替换成下划线并压缩连续下划线；全是非法字符时给出占位名。"""
    s = re.sub(r"[^A-Za-z0-9_]", "_", name)
    s = re.sub(r"_+", "_", s).strip("_")
    return s or "Renamed"


def matches_any(name: str, patterns) -> Optional[str]:
    for p in patterns or ():
        if re.search(p, name, re.IGNORECASE):
            return p
    return None


# ---------------------------------------------------------------- 贴图

def texture_suffix_usage(name: str, cfg) -> Optional[str]:
    """按后缀推断用途，最长后缀优先（_N_GL 先于 _N）。"""
    suffixes = cfg.get("naming.texture_suffixes") or {}
    for suf in sorted(suffixes, key=len, reverse=True):
        if name.endswith(suf):
            return suffixes[suf]
    return None


def texture_usage(object_path: str, cfg) -> Optional[str]:
    """贴图用途：UI / VFX 路径优先，其次按后缀。返回 None 表示无法判断（不做用途相关检查）。"""
    if path_matches(object_path, cfg.get("texture.ui_path_patterns")):
        return "ui"
    usage = texture_suffix_usage(asset_name_of(object_path), cfg)
    if path_matches(object_path, cfg.get("texture.vfx_path_patterns")) and usage in (None, "diffuse", "emissive"):
        return "vfx"
    return usage


def texture_size_tier(object_path: str, cfg) -> str:
    if path_matches(object_path, cfg.get("texture.ui_path_patterns")):
        return "ui"
    if path_matches(object_path, cfg.get("texture.vfx_path_patterns")):
        return "vfx"
    if path_matches(object_path, cfg.get("texture.hero_path_patterns")):
        return "hero"
    return "default"


def is_power_of_two(n: int) -> bool:
    return n > 0 and (n & (n - 1)) == 0


def parse_dimensions(tag: Optional[str]) -> Optional[tuple[int, int]]:
    """资产注册表 Dimensions 标签，形如 '2048x1024' 或 '2048x1024x1'。"""
    if not tag:
        return None
    m = re.match(r"^\s*(\d+)\s*x\s*(\d+)", str(tag))
    return (int(m.group(1)), int(m.group(2))) if m else None


# ---------------------------------------------------------------- 网格

def mesh_tier(object_path: str, metadata: dict, max_extent_cm: Optional[float], cfg) -> tuple[str, str]:
    """返回 (档位, 判定来源)。来源：metadata / path / size / default。"""
    tiers = cfg.get("mesh.tiers") or {}
    tag = cfg.get("mesh.tier_metadata_tag")
    value = (metadata or {}).get(tag) if tag else None
    if value and value in tiers:
        return value, "metadata"
    for pattern, tier in (cfg.get("mesh.tier_path_patterns") or {}).items():
        if path_matches(object_path, [pattern]) and tier in tiers:
            return tier, "path"
    if max_extent_cm is not None:
        auto = sorted(((t["auto_max_cm"], name) for name, t in tiers.items() if "auto_max_cm" in t))
        for limit, name in auto:
            if max_extent_cm <= limit:
                return name, "size"
        if auto:
            return auto[-1][1], "size"
    return "prop_medium", "default"


def lod_ratio_violations(tris_per_lod: list[int], max_ratio: float) -> list[tuple[int, int, int]]:
    """返回不满足递减比例的 (lod, 本级面数, 上一级面数)。"""
    bad = []
    for i in range(1, len(tris_per_lod)):
        prev, cur = tris_per_lod[i - 1], tris_per_lod[i]
        if prev > 0 and cur > prev * max_ratio:
            bad.append((i, cur, prev))
    return bad
