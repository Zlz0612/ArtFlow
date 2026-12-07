"""从一张无缝颜色图推导 PBR 贴图（法线 / 粗糙度 / AO → ORM），并给出接缝评分。

这是「启发式」推导，不是从真实几何烘焙：
- 高度 ≈ 亮度的高通分量（先减掉大尺度光照梯度，凹缝通常比凸面暗）；
- 法线 = 高度的梯度（Sobel），按 UE 的 DirectX 约定（绿色通道朝下为正）；
- 粗糙度 = 基础值 + 亮度细节的反相扰动（亮、平滑的地方略光滑）；
- AO = 高度比周围低的程度（腔体遮蔽）；金属度恒为 0（生成贴图大多是非金属）。

所有卷积 / 模糊都用 FFT 或 np.roll 做「循环」处理，保证推导出来的贴图同样可以无缝平铺。
"""

from __future__ import annotations

import io
from dataclasses import dataclass

import numpy as np
from PIL import Image


@dataclass(frozen=True)
class PbrOptions:
    normal_strength: float = 2.0     # 法线强度：梯度放大倍数
    height_blur_px: float = 1.2      # 求梯度前的轻微平滑，抑制噪点
    lowpass_px: float = 48.0         # 去除大尺度光照用的模糊半径
    roughness_base: float = 0.7
    roughness_range: float = 0.25    # 粗糙度在 base ± range/2 之间
    ao_strength: float = 1.5
    ao_radius_px: float = 12.0
    ao_min: float = 0.35


def _gaussian_wrap(img: np.ndarray, sigma: float) -> np.ndarray:
    """循环边界的高斯模糊（FFT 实现，天然周期）。"""
    if sigma <= 0:
        return img
    h, w = img.shape
    fy = np.fft.fftfreq(h)[:, None]
    fx = np.fft.fftfreq(w)[None, :]
    kernel = np.exp(-2 * (np.pi ** 2) * (sigma ** 2) * (fx ** 2 + fy ** 2))
    return np.real(np.fft.ifft2(np.fft.fft2(img) * kernel))


def _normalize(a: np.ndarray) -> np.ndarray:
    lo, hi = np.percentile(a, 1), np.percentile(a, 99)
    if hi - lo < 1e-6:
        return np.full_like(a, 0.5)
    return np.clip((a - lo) / (hi - lo), 0.0, 1.0)


def luminance(rgb: np.ndarray) -> np.ndarray:
    """rgb: HxWx3，0–1，sRGB 编码值；返回近似线性亮度。"""
    lin = np.power(rgb, 2.2)
    return lin @ np.array([0.2126, 0.7152, 0.0722])


def height_from_albedo(rgb: np.ndarray, opt: PbrOptions) -> np.ndarray:
    lum = luminance(rgb)
    high = lum - _gaussian_wrap(lum, opt.lowpass_px)
    return _normalize(_gaussian_wrap(high, opt.height_blur_px))


def normal_from_height(height: np.ndarray, strength: float) -> np.ndarray:
    """返回 HxWx3，0–1 编码的切线空间法线（DirectX：G = -dh/dy，y 轴朝图片下方）。"""
    def roll(a, dy, dx):
        return np.roll(np.roll(a, dy, axis=0), dx, axis=1)

    # Sobel（循环边界）
    dx = (roll(height, 1, -1) + 2 * roll(height, 0, -1) + roll(height, -1, -1)
          - roll(height, 1, 1) - 2 * roll(height, 0, 1) - roll(height, -1, 1)) / 8.0
    dy = (roll(height, -1, 1) + 2 * roll(height, -1, 0) + roll(height, -1, -1)
          - roll(height, 1, 1) - 2 * roll(height, 1, 0) - roll(height, 1, -1)) / 8.0
    scale = strength * max(height.shape) / 64.0
    nx, ny, nz = -dx * scale, -dy * scale, np.ones_like(height)
    length = np.sqrt(nx ** 2 + ny ** 2 + nz ** 2)
    n = np.stack([nx / length, ny / length, nz / length], axis=-1)
    return n * 0.5 + 0.5


def roughness_from_albedo(rgb: np.ndarray, opt: PbrOptions) -> np.ndarray:
    lum = luminance(rgb)
    detail = _normalize(lum - _gaussian_wrap(lum, opt.lowpass_px / 2))
    r = opt.roughness_base + (0.5 - detail) * opt.roughness_range
    return np.clip(r, 0.05, 1.0)


def ao_from_height(height: np.ndarray, opt: PbrOptions) -> np.ndarray:
    cavity = np.maximum(_gaussian_wrap(height, opt.ao_radius_px) - height, 0.0)
    return np.clip(1.0 - cavity * opt.ao_strength * 2.0, opt.ao_min, 1.0)


def seam_score(rgb: np.ndarray) -> float:
    """接缝评分：跨边界的相邻像素差（最后一列→第一列、最后一行→第一行）/ 边界两侧紧邻的相邻像素差。

    只和边界附近比，不和全图平均比，避免图案本身在边界处变化快 / 慢造成误判。
    ≈1 表示边界和两侧一样连续（无缝）；明显大于 1（经验上 >1.5）说明平铺时能看到接缝。
    """
    lum = luminance(rgb)

    def ratio(a: np.ndarray) -> float:   # a 的第 1 维是要检查的方向
        cross = np.abs(a[:, 0] - a[:, -1]).mean()
        near = (np.abs(a[:, 1] - a[:, 0]).mean() + np.abs(a[:, -1] - a[:, -2]).mean()) / 2
        return cross / (near + 1e-4)

    return float(max(ratio(lum), ratio(lum.T)))


def load_rgb(png: bytes) -> np.ndarray:
    return np.asarray(Image.open(io.BytesIO(png)).convert("RGB"), dtype=np.float64) / 255.0


def to_png(arr: np.ndarray) -> bytes:
    data = np.clip(np.round(arr * 255.0), 0, 255).astype(np.uint8)
    buf = io.BytesIO()
    Image.fromarray(data).save(buf, format="PNG")
    return buf.getvalue()


def derive(albedo_png: bytes, opt: PbrOptions | None = None) -> dict:
    """返回 {"normal": png, "orm": png, "height": png, "seam_score": float}。"""
    opt = opt or PbrOptions()
    rgb = load_rgb(albedo_png)
    height = height_from_albedo(rgb, opt)
    normal = normal_from_height(height, opt.normal_strength)
    rough = roughness_from_albedo(rgb, opt)
    ao = ao_from_height(height, opt)
    orm = np.stack([ao, rough, np.zeros_like(ao)], axis=-1)
    return {
        "normal": to_png(normal),
        "orm": to_png(orm),
        "height": to_png(height),
        "seam_score": round(seam_score(rgb), 3),
    }


def autolevel_depth(png: bytes, low: float = 0.2) -> tuple[bytes, str]:
    """把深度控制图里「物体」像素（非 0）拉伸到 [low, 1]，背景保持 0。

    UE 截图按包围球归一化，最近的表面通常只到 0.7 左右，对比度不够；拉满后 ControlNet 对前后关系更敏感。
    返回 (新 PNG, 说明)。
    """
    img = np.asarray(Image.open(io.BytesIO(png)).convert("L"), dtype=np.float64) / 255.0
    mask = img > (1.0 / 255.0)
    if mask.sum() < 16:
        return png, "物体像素过少，未处理"
    lo, hi = img[mask].min(), img[mask].max()
    if hi - lo < 1e-3:
        return png, "深度无变化，未处理"
    out = np.zeros_like(img)
    out[mask] = low + (img[mask] - lo) / (hi - lo) * (1.0 - low)
    buf = io.BytesIO()
    Image.fromarray((out * 255).round().astype(np.uint8)).convert("RGB").save(buf, format="PNG")
    return buf.getvalue(), f"depth {lo:.2f}–{hi:.2f} → {low:.2f}–1.00"
