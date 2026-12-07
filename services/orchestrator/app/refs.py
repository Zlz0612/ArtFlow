"""风格参考图：E:\\ArtFlow\\refs（容器内 /refs，只读）。

目录为空时用程序生成的占位图（柔和的暖冷色块 + 笔触噪声），IPAdapter 权重同时降到 0.3，
并在 metadata 里标 style_ref=placeholder，避免把占位图的效果误当成「风格参考」的效果。
"""

from __future__ import annotations

import io
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
PLACEHOLDER = "placeholder"
PLACEHOLDER_WEIGHT = 0.3


def list_refs(refs_dir: Path) -> list[str]:
    d = Path(refs_dir)
    if not d.is_dir():
        return []
    return sorted(p.name for p in d.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTS)


def placeholder_png(size: int = 512, seed: int = 7) -> bytes:
    """确定性的占位风格图：对角暖→冷渐变 + 大笔触色块 + 细噪声。"""
    rng = np.random.default_rng(seed)
    y, x = np.mgrid[0:size, 0:size] / size
    warm, cool = np.array([0.86, 0.62, 0.42]), np.array([0.32, 0.42, 0.58])
    t = np.clip((x + y) / 2, 0, 1)[..., None]
    img = warm * (1 - t) + cool * t
    for _ in range(40):
        cx, cy, r = rng.random(), rng.random(), rng.uniform(0.04, 0.15)
        color = rng.uniform(0.2, 0.9, 3)
        mask = (((x - cx) / r) ** 2 + ((y - cy) / (r * 0.4)) ** 2) < 1
        img[mask] = img[mask] * 0.5 + color * 0.5
    img += rng.normal(0, 0.03, img.shape)
    pil = Image.fromarray((np.clip(img, 0, 1) * 255).astype(np.uint8)).filter(ImageFilter.GaussianBlur(1.5))
    buf = io.BytesIO()
    pil.save(buf, format="PNG")
    return buf.getvalue()


def resolve(refs_dir: Path, requested: str | None) -> tuple[str | None, bytes | None]:
    """返回 (风格参考名, 图片字节)。

    requested=None → refs 目录第一张，没有就用占位图；"none" → (None, None) 表示不用 IPAdapter；
    其他 → refs 目录里的同名文件，找不到抛 FileNotFoundError。
    """
    if requested and requested.lower() == "none":
        return None, None
    if requested == PLACEHOLDER:
        return PLACEHOLDER, placeholder_png()
    available = list_refs(refs_dir)
    if requested:
        if requested not in available:
            raise FileNotFoundError(f"风格参考图 {requested} 不在 {refs_dir}（现有: {available}）")
        return requested, (Path(refs_dir) / requested).read_bytes()
    if available:
        return available[0], (Path(refs_dir) / available[0]).read_bytes()
    return PLACEHOLDER, placeholder_png()
