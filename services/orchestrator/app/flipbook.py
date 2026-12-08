"""P4 拼 Flipbook 图集：帧目录 / 帧列表 → 裁边对齐 → 抠图或亮度转 Alpha → N×M 排布 + padding → PNG + 元数据。

既是 orchestrator 的一个步骤（runner 调 pack()），也能单独用命令行跑（美术手上已有序列帧时）：
    容器内：python -m app.flipbook /exchange/frames/fire -o /exchange/fire_atlas.png --alpha luma --fps 24

各步骤的取舍：
- 裁边对齐 align：
    union    所有帧取公共包围盒，一起裁 —— 保留帧间的真实位移（火苗上窜、烟往上飘），默认。
    centroid 每帧按 Alpha 质心重新居中，帧尺寸取最大 —— 给视频模型这类有镜头漂移的素材用。
    none     不裁。
  包围盒会扩成正方形再加 margin，保证格子里的内容不贴边。
- Alpha alpha：
    luma   亮度转 Alpha，用 RGB 三通道的最大值而不是加权亮度：蓝色光圈的加权亮度很低，
           用最大值才不会把饱和的蓝色当成半透明。
    key    色键抠图：和 key_color 的距离越远越不透明（绿幕 / 白底素材）。
    alpha  源图已经带 Alpha（例如先经过 rembg），直接用。
    none   不透明。
- 颜色 color：
    premultiplied  RGB 保持原样（黑底素材本来就是预乘的），给 Additive 混合用（火焰、魔法）。
    straight       RGB 除以 Alpha 还原「真颜色」，给 Translucent 混合用（烟雾），否则半透明边缘发黑。
- padding：每个格子四周留 padding 像素的空白，mip 缩小和双线性过滤时不会采到隔壁格子。
  straight 模式下再把颜色往透明区「外扩」（Alpha 仍为 0），避免半透明边缘出现黑边；
  premultiplied 模式下透明区必须保持纯黑 —— Additive 混合会把 RGB 直接加到画面上，外扩反而会发光。
- 时间平滑 temporal_smooth：相邻帧按 [s, 1-2s, s] 加权（首尾环绕，所以不破坏循环），
  压掉逐帧生成的细节闪烁；代价是快速运动会有轻微拖影，默认 0。
"""

from __future__ import annotations

import argparse
import io
import json
import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from PIL import Image

ALPHA_MODES = ("luma", "key", "alpha", "none")
ALIGN_MODES = ("union", "centroid", "none")
COLOR_MODES = ("premultiplied", "straight")
IMAGE_EXTS = (".png", ".jpg", ".jpeg", ".tga", ".webp")


@dataclass
class PackOptions:
    cols: int = 0                 # 0 = 自动（按帧数取 2 的幂排布）
    rows: int = 0
    cell: int = 256               # 每格像素（2 的幂）
    padding: int = 4              # 每格四周的空白像素
    margin: float = 0.04          # 裁边后在包围盒外再留的比例
    align: str = "union"
    alpha: str = "luma"
    color: str = "premultiplied"
    key_color: tuple[int, int, int] = (0, 0, 0)
    black_point: float = 0.03     # 亮度低于它的当作完全透明（去掉生成图背景的底噪）
    white_point: float = 0.85     # 亮度高于它的当作完全不透明
    alpha_gamma: float = 1.0
    alpha_threshold: float = 0.02  # 计算包围盒时的 Alpha 阈值
    temporal_smooth: float = 0.0  # 0~0.33
    fps: float = 24.0
    loop: bool = True
    max_atlas: int = 2048         # 图集长边上限（P1 规则：普通 2048，VFX 目录 1024）
    extra: dict = field(default_factory=dict)

    def validate(self) -> None:
        if self.alpha not in ALPHA_MODES:
            raise ValueError(f"alpha 只能是 {ALPHA_MODES}")
        if self.align not in ALIGN_MODES:
            raise ValueError(f"align 只能是 {ALIGN_MODES}")
        if self.color not in COLOR_MODES:
            raise ValueError(f"color 只能是 {COLOR_MODES}")
        if self.cell <= 0 or self.cell & (self.cell - 1):
            raise ValueError("cell 必须是 2 的幂")
        if not 0 <= self.padding < self.cell // 4:
            raise ValueError("padding 必须在 0 到 cell/4 之间")
        if not 0 <= self.temporal_smooth <= 0.34:
            raise ValueError("temporal_smooth 必须在 0~0.33 之间")
        if self.fps <= 0:
            raise ValueError("fps 必须大于 0")


# ------------------------------------------------------------------ 排布
def _pow2_ceil(n: int) -> int:
    return 1 << max(0, math.ceil(math.log2(max(n, 1))))


def auto_layout(n: int) -> tuple[int, int]:
    """返回 (cols, rows)，两者都是 2 的幂，cols >= rows，容得下 n 帧且尽量接近正方形。
    2 的幂排布能让 UV 步长是精确的二进制小数（1/4、1/8），格子边界在任何 mip 级都对齐像素。"""
    if n <= 0:
        raise ValueError("没有帧")
    cols = _pow2_ceil(math.ceil(math.sqrt(n)))
    rows = _pow2_ceil(math.ceil(n / cols))
    return cols, rows


# ------------------------------------------------------------------ Alpha
def _to_float(img: Image.Image) -> np.ndarray:
    return np.asarray(img.convert("RGBA"), dtype=np.float32) / 255.0


def compute_alpha(rgba: np.ndarray, o: PackOptions) -> np.ndarray:
    rgb = rgba[..., :3]
    if o.alpha == "alpha":
        a = rgba[..., 3]
    elif o.alpha == "none":
        a = np.ones(rgb.shape[:2], np.float32)
    else:
        if o.alpha == "luma":
            v = rgb.max(axis=-1)
        else:
            key = np.array(o.key_color, np.float32) / 255.0
            v = np.sqrt(((rgb - key) ** 2).sum(-1) / 3.0)
        a = np.clip((v - o.black_point) / max(o.white_point - o.black_point, 1e-4), 0.0, 1.0)
        if o.alpha_gamma != 1.0:
            a = a ** o.alpha_gamma
    return a.astype(np.float32)


# ------------------------------------------------------------------ 裁边对齐
def _bbox(a: np.ndarray, thr: float) -> tuple[int, int, int, int] | None:
    ys, xs = np.nonzero(a > thr)
    if len(xs) == 0:
        return None
    return int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1


def _square_box(cx: float, cy: float, side: float) -> tuple[int, int, int, int]:
    half = side / 2.0
    return (int(round(cx - half)), int(round(cy - half)), int(round(cx + half)), int(round(cy + half)))


def crop_boxes(alphas: list[np.ndarray], o: PackOptions) -> list[tuple[int, int, int, int]]:
    """每帧的裁剪框（可以超出原图，超出部分补透明）。"""
    h, w = alphas[0].shape
    full = (0, 0, w, h)
    if o.align == "none":
        return [full] * len(alphas)
    boxes = [_bbox(a, o.alpha_threshold) for a in alphas]
    valid = [b for b in boxes if b]
    if not valid:
        return [full] * len(alphas)
    if o.align == "union":
        x0 = min(b[0] for b in valid); y0 = min(b[1] for b in valid)
        x1 = max(b[2] for b in valid); y1 = max(b[3] for b in valid)
        side = max(x1 - x0, y1 - y0) * (1 + 2 * o.margin)
        return [_square_box((x0 + x1) / 2, (y0 + y1) / 2, side)] * len(alphas)
    # centroid：各帧按 Alpha 质心居中，框的边长取所有帧里最大的「质心到包围盒边」距离的两倍
    centers, extent = [], 1.0
    yy, xx = np.mgrid[0:h, 0:w]
    for a, b in zip(alphas, boxes):
        s = float(a.sum())
        if b is None or s <= 1e-6:
            centers.append((w / 2, h / 2))
            continue
        cx, cy = float((a * xx).sum() / s), float((a * yy).sum() / s)
        centers.append((cx, cy))
        extent = max(extent, cx - b[0], b[2] - cx, cy - b[1], b[3] - cy)
    side = 2 * extent * (1 + 2 * o.margin)
    return [_square_box(cx, cy, side) for cx, cy in centers]


def _crop(rgba: np.ndarray, box: tuple[int, int, int, int]) -> np.ndarray:
    x0, y0, x1, y1 = box
    h, w = rgba.shape[:2]
    out = np.zeros((y1 - y0, x1 - x0, 4), np.float32)
    sx0, sy0, sx1, sy1 = max(x0, 0), max(y0, 0), min(x1, w), min(y1, h)
    if sx1 > sx0 and sy1 > sy0:
        out[sy0 - y0:sy1 - y0, sx0 - x0:sx1 - x0] = rgba[sy0:sy1, sx0:sx1]
    return out


# ------------------------------------------------------------------ 颜色外扩（padding 防渗色）
def _box_blur(a: np.ndarray, r: int) -> np.ndarray:
    """可分离的方框模糊（积分图），边界按「复制边缘」处理。"""
    if r <= 0:
        return a
    pad = [(r, r), (r, r)] + [(0, 0)] * (a.ndim - 2)
    p = np.pad(a, pad, mode="edge")
    c = np.cumsum(p, axis=0)
    c = np.concatenate([np.zeros_like(c[:1]), c], axis=0)
    p = (c[2 * r + 1:] - c[:-2 * r - 1]) / (2 * r + 1)
    c = np.cumsum(p, axis=1)
    c = np.concatenate([np.zeros_like(c[:, :1]), c], axis=1)
    return (c[:, 2 * r + 1:] - c[:, :-2 * r - 1]) / (2 * r + 1)


def bleed_color(rgb: np.ndarray, a: np.ndarray, passes: int = 4) -> np.ndarray:
    """把不透明区域的颜色扩散到透明区域：只改 Alpha≈0 的像素的 RGB，不改可见结果。
    按 Alpha 加权取平均，透明区拿到的是「实心部分」的颜色，而不是边缘那圈很淡的颜色。"""
    out = rgb.copy()
    w = np.where(a > 0.01, a, 0.0).astype(np.float32)
    acc_c, acc_w = out * w[..., None], w
    for i in range(passes):
        r = 2 ** i
        bc, bw = _box_blur(acc_c, r), _box_blur(acc_w, r)
        fill = (acc_w < 1e-3) & (bw > 1e-3)
        acc_c = np.where(fill[..., None], bc / np.maximum(bw, 1e-6)[..., None], acc_c)
        acc_w = np.where(fill, 1.0, acc_w)
    hole = a <= 0.01
    out[hole] = acc_c[hole] / np.maximum(acc_w[hole], 1e-6)[..., None]
    return out


# ------------------------------------------------------------------ 主流程
def load_frames(directory: str | Path) -> list[Image.Image]:
    files = sorted(p for p in Path(directory).iterdir() if p.suffix.lower() in IMAGE_EXTS)
    if not files:
        raise ValueError(f"{directory} 里没有图片（支持 {IMAGE_EXTS}）")
    return [Image.open(p) for p in files]


def temporal_smooth(frames: list[np.ndarray], s: float, loop: bool) -> list[np.ndarray]:
    if s <= 0 or len(frames) < 3:
        return frames
    n = len(frames)
    out = []
    for i in range(n):
        if loop:
            prev, nxt = frames[(i - 1) % n], frames[(i + 1) % n]
        else:
            prev, nxt = frames[max(i - 1, 0)], frames[min(i + 1, n - 1)]
        out.append(s * prev + (1 - 2 * s) * frames[i] + s * nxt)
    return out


def pack(frames: list[Image.Image], o: PackOptions | None = None) -> tuple[bytes, dict]:
    """返回 (图集 PNG bytes, 元数据 dict)。"""
    o = o or PackOptions()
    o.validate()
    n = len(frames)
    if n == 0:
        raise ValueError("没有帧")
    cols, rows = (o.cols, o.rows) if o.cols and o.rows else auto_layout(n)
    if cols * rows < n:
        raise ValueError(f"{cols}×{rows} 放不下 {n} 帧")
    cell = o.cell
    # 图集超过上限时自动缩小格子（保持 2 的幂），而不是让 P1 报尺寸超限
    while max(cols, rows) * cell > o.max_atlas and cell > 16:
        cell //= 2
    size0 = frames[0].size
    rgbas = [_to_float(f if f.size == size0 else f.resize(size0, Image.LANCZOS)) for f in frames]
    rgbas = temporal_smooth(rgbas, o.temporal_smooth, o.loop)
    alphas = [compute_alpha(x, o) for x in rgbas]
    boxes = crop_boxes(alphas, o)

    inner = cell - 2 * o.padding
    atlas = np.zeros((rows * cell, cols * cell, 4), np.float32)
    coverage = []
    for i, (rgba, a, box) in enumerate(zip(rgbas, alphas, boxes)):
        rgb = rgba[..., :3]
        if o.color == "straight" and o.alpha in ("luma", "key"):
            rgb = np.clip(rgb / np.maximum(a, 1e-3)[..., None], 0.0, 1.0)
        layer = np.concatenate([rgb, a[..., None]], axis=-1)
        crop = _crop(layer, box)
        img = Image.fromarray((np.clip(crop, 0, 1) * 255 + 0.5).astype(np.uint8), "RGBA")
        img = img.resize((inner, inner), Image.LANCZOS)
        cell_arr = np.zeros((cell, cell, 4), np.float32)
        cell_arr[o.padding:o.padding + inner, o.padding:o.padding + inner] = np.asarray(img, np.float32) / 255.0
        ca = cell_arr[..., 3]
        if o.color == "straight":
            cell_arr[..., :3] = bleed_color(cell_arr[..., :3], ca)
        coverage.append(round(float((ca > o.alpha_threshold).mean()), 4))
        r, c = divmod(i, cols)
        atlas[r * cell:(r + 1) * cell, c * cell:(c + 1) * cell] = cell_arr

    buf = io.BytesIO()
    Image.fromarray((np.clip(atlas, 0, 1) * 255 + 0.5).astype(np.uint8), "RGBA").save(buf, "PNG", optimize=True)
    # 首尾差：循环素材首尾帧应该接得上（数值越小越连贯，和相邻帧平均差同量级就算无缝）
    diffs = [float(np.abs(rgbas[i][..., :3] - rgbas[(i + 1) % n][..., :3]).mean()) for i in range(n)]
    meta = {
        "version": 1,
        "rows": rows, "cols": cols, "frames": n, "fps": o.fps, "loop": o.loop,
        "duration_s": round(n / o.fps, 4),
        "cell": cell, "padding": o.padding,
        "atlas_width": cols * cell, "atlas_height": rows * cell,
        "order": "row_major_top_left",
        "alpha_mode": o.alpha, "color_mode": o.color, "align": o.align,
        "temporal_smooth": o.temporal_smooth,
        "source_size": list(size0),
        "crop_boxes": [list(b) for b in boxes] if o.align == "centroid" else [list(boxes[0])],
        "coverage": coverage,
        "frame_diff_mean": round(sum(diffs[:-1]) / max(len(diffs) - 1, 1), 4),
        "loop_seam_diff": round(diffs[-1], 4),
        **o.extra,
    }
    return buf.getvalue(), meta


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="序列帧 → Flipbook 图集（PNG + JSON 元数据）")
    ap.add_argument("frames_dir")
    ap.add_argument("-o", "--output", required=True, help="输出 PNG 路径；同名 .json 为元数据")
    ap.add_argument("--cols", type=int, default=0)
    ap.add_argument("--rows", type=int, default=0)
    ap.add_argument("--cell", type=int, default=256)
    ap.add_argument("--padding", type=int, default=4)
    ap.add_argument("--margin", type=float, default=0.04)
    ap.add_argument("--align", choices=ALIGN_MODES, default="union")
    ap.add_argument("--alpha", choices=ALPHA_MODES, default="luma")
    ap.add_argument("--color", choices=COLOR_MODES, default="premultiplied")
    ap.add_argument("--key-color", default="0,0,0", help="色键颜色 R,G,B")
    ap.add_argument("--black-point", type=float, default=0.03)
    ap.add_argument("--white-point", type=float, default=0.85)
    ap.add_argument("--smooth", type=float, default=0.0, help="时间平滑 0~0.33")
    ap.add_argument("--fps", type=float, default=24.0)
    ap.add_argument("--no-loop", action="store_true")
    ap.add_argument("--max-atlas", type=int, default=2048)
    args = ap.parse_args(argv)
    opts = PackOptions(cols=args.cols, rows=args.rows, cell=args.cell, padding=args.padding,
                       margin=args.margin, align=args.align, alpha=args.alpha, color=args.color,
                       key_color=tuple(int(v) for v in args.key_color.split(",")),
                       black_point=args.black_point, white_point=args.white_point,
                       temporal_smooth=args.smooth, fps=args.fps, loop=not args.no_loop,
                       max_atlas=args.max_atlas)
    png, meta = pack(load_frames(args.frames_dir), opts)
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_bytes(png)
    out.with_suffix(".json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), "utf-8")
    print(json.dumps({k: meta[k] for k in ("rows", "cols", "frames", "fps", "cell", "atlas_width",
                                            "atlas_height", "loop_seam_diff")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

