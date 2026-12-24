"""无缝贴图可选的底模：读 /workflows/texture_models.yaml，按 key 解析出 checkpoint 和它自己的采样参数。"""

from __future__ import annotations

from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import yaml

from .config import Settings

CONFIG_NAME = "texture_models.yaml"


@dataclass(frozen=True)
class TextureModel:
    key: str
    label: str
    tag: str                 # 进资产名，区分同一描述的不同模型版本
    ckpt: str
    steps: int
    cfg: float
    sampler: str = "dpmpp_2m"
    scheduler: str = "karras"
    style_prompt: str = ""

    def view(self) -> dict[str, Any]:
        return asdict(self)


def load(settings: Settings) -> dict[str, TextureModel]:
    """每次都重新读文件：改配置不用重启服务。文件不存在时返回空表（只剩默认模型可用）。"""
    path = Path(settings.workflows_dir) / CONFIG_NAME
    if not path.is_file():
        return {}
    raw = (yaml.safe_load(path.read_text("utf-8")) or {}).get("models") or {}
    models = {key: TextureModel(key=key, **cfg) for key, cfg in raw.items()}
    tags = [m.tag for m in models.values()]
    if len(set(tags)) != len(tags) or not all(t.isascii() and t.isalnum() for t in tags):
        raise ValueError(f"{CONFIG_NAME}：tag 必须互不相同且只含字母数字，当前 {tags}")
    return models


def resolve(settings: Settings, key: str | None) -> TextureModel:
    """key 为 None 时用档位的默认底模（settings.image_ckpt）；key 不存在抛 KeyError。"""
    models = load(settings)
    if key is not None:
        return models[key]
    for m in models.values():
        if m.ckpt == settings.image_ckpt:
            return m
    return TextureModel(key="default", label=settings.image_ckpt, tag="Default", ckpt=settings.image_ckpt,
                        steps=settings.gen_steps, cfg=6.5)


def tagged_asset(asset: str, model: TextureModel) -> str:
    """资产名带上模型 tag；已经带了就不重复加。总长度仍不超过 40（和 sanitize_asset_name 一致）。"""
    suffix = f"_{model.tag}"
    return asset if asset.endswith(suffix) else asset[:40 - len(suffix)].rstrip("_") + suffix
