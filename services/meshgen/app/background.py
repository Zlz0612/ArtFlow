"""抠图：把概念图变成带透明通道的 RGBA，Hunyuan3D 的预处理按 alpha 居中裁剪。

按顺序尝试：
1. 输入本身有透明区域 → 直接用（美术自己抠好的图最可靠）；
2. 边缘基本是纯色浅底（P2 / SDXL 出的「white background」概念图大多如此）→ 从四周做颜色泛洪，
   不需要任何模型，速度快，对硬边道具效果比 u2net 还干净；
3. 其他情况 → rembg（u2net），模型首次使用时下载到 U2NET_HOME（指向模型卷，下载一次）。
mode 可强制：auto | alpha | flood | rembg | none。
"""

from __future__ import annotations

import logging

import numpy as np
from PIL import Image, ImageFilter

log = logging.getLogger("meshgen.bg")

_rembg_session = None


def _has_transparency(img: Image.Image) -> bool:
    if img.mode != "RGBA":
        return False
    a = np.asarray(img.getchannel("A"))
    return bool((a < 250).mean() > 0.01)


def _border_stats(rgb: np.ndarray) -> tuple[np.ndarray, float]:
    border = np.concatenate([rgb[0], rgb[-1], rgb[:, 0], rgb[:, -1]]).astype(np.float32)
    return border.mean(axis=0), float(border.std(axis=0).mean())


def flood_mask(rgb: np.ndarray, tol: float = 28.0) -> np.ndarray:
    """从图片四边出发，把和边缘底色接近且连通的像素标成背景。返回前景 bool 掩码。

    用连通性而不是全局阈值：物体内部的白色区域（贴纸、高光）不和边缘相连，不会被抠掉。
    带开孔的物体（提手、镂空）孔里的背景和外面连通时会被正确抠掉；封闭的孔保留 —— 这是已知限制。
    """
    from scipy import ndimage

    bg_color, _ = _border_stats(rgb)
    dist = np.abs(rgb.astype(np.float32) - bg_color).max(axis=2)
    labels, _ = ndimage.label(dist < tol)          # 4 连通
    edge = np.unique(np.concatenate([labels[0], labels[-1], labels[:, 0], labels[:, -1]]))
    edge = edge[edge > 0]
    bg = np.isin(labels, edge)
    return ~bg


def _rembg(img: Image.Image) -> Image.Image:
    global _rembg_session
    from rembg import new_session, remove  # 延迟导入：flood 能解决时不加载 onnxruntime
    if _rembg_session is None:
        _rembg_session = new_session("u2net")
    return remove(img.convert("RGB"), session=_rembg_session)


def remove_background(img: Image.Image, mode: str = "auto") -> tuple[Image.Image, str]:
    """返回 (RGBA 图, 实际用的方法)。"""
    if mode == "none":
        return img.convert("RGBA"), "none"
    if mode in ("auto", "alpha") and _has_transparency(img):
        return img.convert("RGBA"), "alpha"
    if mode == "alpha":
        raise ValueError("mode=alpha 但输入图没有透明通道")
    rgb = np.asarray(img.convert("RGB"))
    if mode in ("auto", "flood"):
        bg_color, spread = _border_stats(rgb)
        if mode == "flood" or (spread < 12 and bg_color.min() > 200):
            fg = flood_mask(rgb)
            if mode == "flood" or 0.03 < fg.mean() < 0.95:
                alpha = Image.fromarray((fg * 255).astype(np.uint8)).filter(ImageFilter.MedianFilter(5))
                out = img.convert("RGB")
                out.putalpha(alpha)
                return out, "flood"
            log.info("[ArtFlow] 泛洪抠图前景占比 %.2f 不合理，改用 rembg", fg.mean())
    return _rembg(img), "rembg"
