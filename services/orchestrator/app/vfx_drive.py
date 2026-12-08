"""P4 程序化「运动驱动帧」：给逐帧图生图提供形状和运动。

思路：扩散模型逐帧独立出图时不知道「上一帧长什么样」，直接 txt2img 每帧都会是一团新火焰。
所以运动由程序决定：用周期噪声做出火焰上升 / 烟雾翻滚 / 光圈旋转的低频形状序列，
再让 SDXL 以较低的 denoise「重绘细节」，每帧共享同一份初始噪声（固定种子），帧间差异只来自驱动帧本身。

关键性质：
- 首尾无缝循环：噪声场用 FFT 生成，天然在两个轴上周期；时间上的运动是「平移整数个周期」，
  在频域里乘相位做亚像素平移，第 N 帧严格等于第 0 帧。
- 背景纯黑、形状不碰边：方便后面亮度转 Alpha，也避免图集格子之间渗色。
- 纯 numpy + Pillow，CPU 上 16 帧 512² 不到 1 秒。

每种预设返回 RGB 帧（uint8，H×W×3）和一个软遮罩（float32，0~1），遮罩之后用来把生成结果
外面的杂物压黑（SDXL 偶尔会在黑背景上画出地面、星空之类）。
"""

from __future__ import annotations

import io
from dataclasses import dataclass

import numpy as np
from PIL import Image, ImageFilter

PRESETS = ("fire", "smoke", "magic_ring")


@dataclass
class DriveFrames:
    frames: list[np.ndarray]      # uint8 H×W×3
    masks: list[np.ndarray]       # float32 H×W，0~1，生成后用于压黑背景


# ------------------------------------------------------------------ 周期噪声
def _spectrum(size: int, beta: float, rng: np.random.Generator) -> np.ndarray:
    """1/f^beta 滤波后的白噪声频谱。逆 FFT 后得到在两个方向都周期的噪声场。"""
    fy = np.fft.fftfreq(size)[:, None]
    fx = np.fft.fftfreq(size)[None, :]
    f = np.sqrt(fx * fx + fy * fy)
    f[0, 0] = 1.0
    amp = 1.0 / f ** beta
    amp[0, 0] = 0.0
    # 去掉最高频，避免像素级闪烁（最后交给 SDXL 画细节）
    amp[f > 0.25] = 0.0
    white = rng.standard_normal((size, size)) + 1j * rng.standard_normal((size, size))
    return white * amp


def _shifted(spec: np.ndarray, dx: float, dy: float) -> np.ndarray:
    """频域相位平移（亚像素、周期），返回归一化到 0~1 的实数场。"""
    n = spec.shape[0]
    ky = np.fft.fftfreq(n)[:, None]
    kx = np.fft.fftfreq(n)[None, :]
    field = np.fft.ifft2(spec * np.exp(-2j * np.pi * (kx * dx + ky * dy))).real
    return field


def _norm(a: np.ndarray, lo: float | None = None, hi: float | None = None) -> np.ndarray:
    lo = a.min() if lo is None else lo
    hi = a.max() if hi is None else hi
    return np.clip((a - lo) / max(hi - lo, 1e-6), 0.0, 1.0)


def _smoothstep(e0: float, e1: float, x: np.ndarray) -> np.ndarray:
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3 - 2 * t)


def _ramp(t: np.ndarray, stops: list[tuple[float, tuple[int, int, int]]]) -> np.ndarray:
    """把 0~1 标量映射成颜色渐变（颜色查找表）。"""
    xs = np.array([s[0] for s in stops])
    out = np.zeros(t.shape + (3,), np.float32)
    for c in range(3):
        out[..., c] = np.interp(t, xs, [s[1][c] for s in stops])
    return out


def _grid(size: int) -> tuple[np.ndarray, np.ndarray]:
    """归一化坐标：x 向右、y 向上，范围 -1~1。"""
    v = (np.arange(size) + 0.5) / size * 2 - 1
    return np.meshgrid(v, -v)


def _stats(specs: list[np.ndarray], n_frames: int, motion) -> tuple[float, float]:
    """统计全序列噪声的范围，所有帧用同一个归一化区间，避免帧间亮度跳变。"""
    vals = np.concatenate([motion(specs, i / n_frames).ravel() for i in range(0, n_frames, max(1, n_frames // 4))])
    return float(np.percentile(vals, 1)), float(np.percentile(vals, 99))


# ------------------------------------------------------------------ 预设
def _fire(size: int, n: int, rng: np.random.Generator) -> DriveFrames:
    s1, s2 = _spectrum(size, 1.6, rng), _spectrum(size, 1.2, rng)
    x, y = _grid(size)

    def motion(specs, t):
        # 两层噪声向上滚动：慢层走 1 个周期，快层走 2 个周期，t=1 时都回到原位
        a = _shifted(specs[0], 0, size * t)
        b = _shifted(specs[1], size * 0.15 * np.sin(2 * np.pi * t), size * 2 * t)
        return a + 0.5 * b

    lo, hi = _stats([s1, s2], n, motion)
    frames, masks = [], []
    for i in range(n):
        t = i / n
        noise = _norm(motion([s1, s2], t), lo, hi)
        # 火焰轮廓：底部宽、往上收的水滴形，用噪声扰动宽度和高度
        wobble = (noise - 0.5) * 0.35
        hgt = (y + 0.85) / 1.55                      # 0 = 底部，1 = 顶部
        width = 0.34 * np.clip(1 - hgt, 0, 1) ** 0.8 + 0.03
        # 底部做成圆弧并淡出：越靠两侧底边越高，避免一条水平硬边
        base = _smoothstep(0.0, 0.16, hgt - 0.22 * (x / 0.34) ** 2)
        body = _smoothstep(width + 0.08, width - 0.06, np.abs(x + wobble * hgt)) * \
            base * _smoothstep(1.0, 0.55, hgt + wobble * 0.6)
        heat = np.clip(body * (0.55 + 0.65 * noise) * (1.15 - 0.6 * hgt), 0, 1)
        rgb = _ramp(heat, [(0.0, (0, 0, 0)), (0.25, (120, 12, 2)), (0.5, (230, 70, 8)),
                           (0.75, (255, 170, 40)), (1.0, (255, 245, 200))])
        frames.append(rgb.astype(np.uint8))
        masks.append(_smoothstep(0.0, 0.25, body).astype(np.float32))
    return DriveFrames(frames, masks)


def _smoke(size: int, n: int, rng: np.random.Generator) -> DriveFrames:
    s1, s2 = _spectrum(size, 1.9, rng), _spectrum(size, 1.4, rng)
    x, y = _grid(size)

    def motion(specs, t):
        a = _shifted(specs[0], size * 0.1 * np.sin(2 * np.pi * t), size * t)
        b = _shifted(specs[1], 0, size * 2 * t)
        return a + 0.4 * b

    lo, hi = _stats([s1, s2], n, motion)
    frames, masks = [], []
    for i in range(n):
        t = i / n
        noise = _norm(motion([s1, s2], t), lo, hi)
        # 烟柱：往上变宽的柔和柱体，顶部和底部淡出
        hgt = (y + 0.85) / 1.6
        width = 0.16 + 0.34 * hgt
        warp = (noise - 0.5) * 0.5
        column = _smoothstep(width, width * 0.35, np.abs(x + warp * hgt))
        # 底部圆弧淡出，顶部在格子边缘之前完全消散（不能被格子截断）
        fade = _smoothstep(0.0, 0.3, hgt - 0.3 * x * x) * _smoothstep(0.95, 0.55, hgt)
        density = np.clip(column * fade * (0.35 + 0.9 * noise), 0, 1)
        g = _ramp(density, [(0.0, (0, 0, 0)), (0.4, (70, 70, 74)), (0.8, (150, 150, 155)),
                            (1.0, (205, 205, 210))])
        frames.append(g.astype(np.uint8))
        masks.append(_smoothstep(0.0, 0.2, column * fade).astype(np.float32))
    return DriveFrames(frames, masks)


def _magic_ring(size: int, n: int, rng: np.random.Generator) -> DriveFrames:
    s1, s2 = _spectrum(size, 1.3, rng), _spectrum(size, 1.0, rng)
    x, y = _grid(size)
    r = np.sqrt(x * x + y * y)
    ang = (np.arctan2(y, x) / (2 * np.pi)) % 1.0           # 0~1，绕一圈
    # 极坐标采样索引：角度 → 噪声场 x，半径 → 噪声场 y（噪声在角度方向周期，圆环无接缝）
    ix = (ang * size).astype(np.int64) % size
    iy = np.clip(r / 1.0 * size * 0.5, 0, size - 1).astype(np.int64)

    def motion(specs, t):
        # 外层顺时针转一圈、内层逆时针转两圈；在极坐标里就是沿 x 平移
        a = _shifted(specs[0], size * t, 0)[iy, ix]
        b = _shifted(specs[1], -size * 2 * t, size * 0.5 * t)[iy, ix]
        return a + 0.6 * b

    lo, hi = _stats([s1, s2], n, motion)
    frames, masks = [], []
    for i in range(n):
        t = i / n
        noise = _norm(motion([s1, s2], t), lo, hi)
        ring = np.exp(-((r - 0.62) / 0.07) ** 2)
        inner = 0.55 * np.exp(-((r - 0.42) / 0.035) ** 2)
        # 符文感：12 条随时间旋转的辐条，只在两个圆环之间出现
        spokes = (0.5 + 0.5 * np.cos(2 * np.pi * (ang * 12 - t))) ** 8 * \
            _smoothstep(0.38, 0.45, r) * _smoothstep(0.6, 0.53, r)
        pulse = 0.85 + 0.15 * np.cos(2 * np.pi * t)
        energy = np.clip((ring * (0.5 + 0.8 * noise) + inner + 0.6 * spokes * noise) * pulse, 0, 1)
        rgb = _ramp(energy, [(0.0, (0, 0, 0)), (0.3, (40, 20, 120)), (0.6, (60, 120, 255)),
                             (0.85, (140, 230, 255)), (1.0, (240, 255, 255))])
        frames.append(rgb.astype(np.uint8))
        masks.append(_smoothstep(0.02, 0.2, np.clip(ring + inner + spokes, 0, 1) * 1.5).astype(np.float32))
    return DriveFrames(frames, masks)


_BUILDERS = {"fire": _fire, "smoke": _smoke, "magic_ring": _magic_ring}


def generate(preset: str, frames: int, size: int, seed: int) -> DriveFrames:
    if preset not in _BUILDERS:
        raise ValueError(f"未知特效预设 {preset}，可选 {PRESETS}")
    if size & (size - 1):
        raise ValueError("驱动帧尺寸必须是 2 的幂（FFT 噪声和图集排布都按 2 的幂设计）")
    rng = np.random.default_rng(seed)
    return _BUILDERS[preset](size, frames, rng)


def to_grid_png(frames: list[np.ndarray], cols: int) -> bytes:
    """把帧按行优先拼成一张网格图，一次上传给 ComfyUI，由 ArtFlowSplitGrid 节点拆回 batch。"""
    h, w = frames[0].shape[:2]
    rows = (len(frames) + cols - 1) // cols
    sheet = np.zeros((rows * h, cols * w, 3), np.uint8)
    for i, f in enumerate(frames):
        r, c = divmod(i, cols)
        sheet[r * h:(r + 1) * h, c * w:(c + 1) * w] = f
    buf = io.BytesIO()
    Image.fromarray(sheet).save(buf, "PNG")
    return buf.getvalue()


def masked(frame_png: bytes, mask: np.ndarray, dilate: float = 0.06) -> Image.Image:
    """用驱动帧遮罩（先放宽一点再羽化）压黑生成结果的背景：SDXL 有时会在黑底上加地面、火星、光斑，
    这些东西在序列里一闪一闪，比主体的细节闪烁更扎眼。主体边缘留了余量，不会被切掉。"""
    img = Image.open(io.BytesIO(frame_png)).convert("RGB")
    h, w = mask.shape
    if img.size != (w, h):
        img = img.resize((w, h), Image.LANCZOS)
    # 在 1/4 分辨率上做膨胀 + 羽化再放大：大核 MaxFilter 在原尺寸上很慢，遮罩本身又是低频的
    m = Image.fromarray((np.clip(mask, 0, 1) * 255).astype(np.uint8)).resize((w // 4, h // 4), Image.BILINEAR)
    r = max(1, int(w * dilate / 4))
    m = m.filter(ImageFilter.MaxFilter(r | 1)).filter(ImageFilter.GaussianBlur(r / 2)).resize((w, h), Image.BILINEAR)
    arr = np.asarray(img, np.float32) * (np.asarray(m, np.float32)[..., None] / 255.0)
    return Image.fromarray(arr.clip(0, 255).astype(np.uint8))


def preview_gif(frames: list[Image.Image], fps: float, size: int = 256) -> bytes:
    """预览动图（审核 / 文档用）：黑底、循环播放。"""
    small = [f.convert("RGB").resize((size, size), Image.LANCZOS) for f in frames]
    buf = io.BytesIO()
    small[0].save(buf, "GIF", save_all=True, append_images=small[1:], loop=0,
                  duration=max(20, int(round(1000 / fps))), optimize=False, disposal=2)
    return buf.getvalue()
