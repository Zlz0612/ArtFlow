"""规则配置加载：内置默认 → 项目设置 → 个人设置，三层深度合并，后者覆盖前者。

- 内置默认：插件里的 default_rules.yaml。
- 项目设置：<工程>/Config/ArtFlow/validation.yaml，可选，由 TA 维护并提交到版本控制。
- 个人设置：<工程>/Saved/ArtFlow/Settings/validation.user.yaml，「规则设置」面板写的就是这个文件，
  只在本机生效，不提交（Saved 目录本来就被忽略）。

本模块不依赖 unreal，便于在编辑器外做单元测试。
"""

from __future__ import annotations

import copy
import os
from pathlib import Path
from typing import Any, Optional

from .._vendor import yaml

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "config" / "default_rules.yaml"
ENV_OVERRIDE = "ARTFLOW_VALIDATION_CONFIG"
ENV_USER = "ARTFLOW_VALIDATION_USER_CONFIG"
USER_FILE_HEADER = ("# ArtFlow 规范检查：个人规则设置（由「规则设置」面板生成，只在本机生效，不要提交）\n"
                    "# 只记录与项目默认不同的项；删除本文件即恢复项目默认。\n")


def deep_merge(base: dict, override: dict) -> dict:
    """字典逐键递归合并，其余类型（含列表）整体替换。返回新字典。"""
    out = copy.deepcopy(base)
    for key, value in (override or {}).items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = deep_merge(out[key], value)
        else:
            out[key] = copy.deepcopy(value)
    return out


def _read_yaml(path: Path) -> dict:
    with open(path, "r", encoding="utf-8") as f:
        data = yaml.safe_load(f) or {}
    if not isinstance(data, dict):
        raise ValueError(f"配置文件顶层必须是映射：{path}")
    return data


class Config:
    """只读配置。用 cfg.get("mesh.tiers.prop_small.max_tris") 按点路径取值。"""

    def __init__(self, data: dict, sources: list[str], base_data: Optional[dict] = None,
                 user_data: Optional[dict] = None):
        self.data = data
        self.sources = sources
        self.base_data = base_data if base_data is not None else data   # 内置默认 + 项目设置（不含个人设置）
        self.user_data = user_data or {}                                  # 个人设置文件的原始内容

    def get(self, dotted: str, default: Any = None) -> Any:
        node: Any = self.data
        for part in dotted.split("."):
            if not isinstance(node, dict) or part not in node:
                return default
            node = node[part]
        return node

    def rule_override(self, rule_id: str) -> dict:
        return (self.data.get("rules") or {}).get(rule_id) or {}


def project_override_path() -> Optional[Path]:
    """工程级覆盖文件：环境变量优先，否则 <工程>/Config/ArtFlow/validation.yaml（在 UE 里才能定位工程）。"""
    env = os.environ.get(ENV_OVERRIDE)
    if env:
        return Path(env)
    try:
        import unreal  # noqa: WPS433  编辑器外没有 unreal 模块

        project_dir = Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_dir()))
        return project_dir / "Config" / "ArtFlow" / "validation.yaml"
    except ImportError:
        return None


def user_override_path() -> Optional[Path]:
    """个人设置文件：环境变量优先，否则 <工程>/Saved/ArtFlow/Settings/validation.user.yaml。"""
    env = os.environ.get(ENV_USER)
    if env:
        return Path(env)
    try:
        import unreal  # noqa: WPS433

        saved = Path(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_saved_dir()))
        return saved / "ArtFlow" / "Settings" / "validation.user.yaml"
    except ImportError:
        return None


def load_config(override_path: Optional[str | Path] = None, extra: Optional[dict] = None,
                user_path: Optional[str | Path] = None, include_user: bool = True) -> Config:
    """加载配置。override_path / user_path 为 None 时自动定位；extra 用于测试时临时覆盖。"""
    data = _read_yaml(DEFAULT_CONFIG_PATH)
    sources = [str(DEFAULT_CONFIG_PATH)]
    path = Path(override_path) if override_path else project_override_path()
    if path and path.is_file():
        data = deep_merge(data, _read_yaml(path))
        sources.append(str(path))
    base = data
    user: dict = {}
    upath = Path(user_path) if user_path else user_override_path()
    if include_user and upath and upath.is_file():
        user = _read_yaml(upath)
        data = deep_merge(data, user)
        sources.append(str(upath))
    if extra:
        data = deep_merge(data, extra)
        sources.append("<extra>")
    return Config(data, sources, base_data=base, user_data=user)


def save_user_config(user_data: dict, user_path: Optional[str | Path] = None) -> Optional[Path]:
    """写个人设置文件；内容为空时删除文件（等于恢复项目默认）。返回文件路径。"""
    upath = Path(user_path) if user_path else user_override_path()
    if upath is None:
        raise RuntimeError("无法定位个人设置文件（不在编辑器里时请设置环境变量 %s）" % ENV_USER)
    if not user_data:
        if upath.is_file():
            upath.unlink()
        return upath
    upath.parent.mkdir(parents=True, exist_ok=True)
    text = yaml.safe_dump(user_data, allow_unicode=True, sort_keys=False, default_flow_style=None)
    upath.write_text(USER_FILE_HEADER + text, encoding="utf-8")
    return upath


_CACHE: dict = {"key": None, "cfg": None}


def cached_config() -> Config:
    """按配置文件修改时间缓存（保存时验证会被频繁调用，不能每次都解析 YAML）。"""
    paths = [DEFAULT_CONFIG_PATH] + [p for p in (project_override_path(), user_override_path())
                                     if p and p.is_file()]
    key = tuple((str(p), p.stat().st_mtime) for p in paths)
    if _CACHE["key"] != key:
        _CACHE["cfg"], _CACHE["key"] = load_config(), key
    return _CACHE["cfg"]
