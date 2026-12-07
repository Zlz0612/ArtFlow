"""规则配置加载：默认 YAML + 工程覆盖文件，深度合并。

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

    def __init__(self, data: dict, sources: list[str]):
        self.data = data
        self.sources = sources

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


def load_config(override_path: Optional[str | Path] = None, extra: Optional[dict] = None) -> Config:
    """加载配置。override_path 为 None 时自动找工程覆盖文件；extra 用于测试时临时覆盖。"""
    data = _read_yaml(DEFAULT_CONFIG_PATH)
    sources = [str(DEFAULT_CONFIG_PATH)]
    path = Path(override_path) if override_path else project_override_path()
    if path and path.is_file():
        data = deep_merge(data, _read_yaml(path))
        sources.append(str(path))
    if extra:
        data = deep_merge(data, extra)
        sources.append("<extra>")
    return Config(data, sources)


_CACHE: dict = {"key": None, "cfg": None}


def cached_config() -> Config:
    """按配置文件修改时间缓存（保存时验证会被频繁调用，不能每次都解析 YAML）。"""
    override = project_override_path()
    paths = [DEFAULT_CONFIG_PATH] + ([override] if override and override.is_file() else [])
    key = tuple((str(p), p.stat().st_mtime) for p in paths)
    if _CACHE["key"] != key:
        _CACHE["cfg"], _CACHE["key"] = load_config(), key
    return _CACHE["cfg"]
