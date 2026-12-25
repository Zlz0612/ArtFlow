"""多角度贴图：Blender 导出的四视角数据 → 控制图拼图 → SDXL 一次画完 → 逐像素投回低模 UV。

为什么四个视角拼在一张图里画：分开画四次，木头颜色、铆钉样式每面都不一样，接缝处会很明显；
同一张图共享同一份去噪过程，画风自然统一，而且只跑一次采样。

为什么比「概念图正面投影」对得准：控制图（深度 + 线稿）就是从这个模型截出来的，画面和几何天然对齐；
正面投影用的是出模之前的概念图，视角和形体都只是大致相符（mesh_pipeline.md 第 5 节失败案例 2）。

输入 mv_views.npz 由 services/blender/scripts/process_mesh.py::step_views 生成，字段：
    depth   (4, ch, cw)     视线距离，未命中为 inf
    normal  (4, ch, cw, 3)  表面法线
    d, r, u (4, 3)          每个视角「指向观察者 / 右 / 上」的单位向量
    center (3,), ppm, ray_offset    投影中心、像素每米、射线起点到中心的距离
    grid    (rows, cols)    拼图布局，2×2 或 1×4
    pos (n, 3, 3)  nrm (n, 3, 3)  uv (n, 3, 2)   低模三角形的位置、法线、UV
只依赖 numpy 和 Pillow。
"""

from __future__ import annotations

import io
import re
from pathlib import Path
from typing import Any

import numpy as np
from PIL import Image

VIEW_NAMES = ("front", "right", "back", "left")
COS_LO, COS_HI = 0.15, 0.60          # 法线与视线夹角余弦：低于 LO 不采，高于 HI 全权重
WEIGHT_POWER = 4                     # 让最正对的视角占主导，减少两个视角混在一起的重影
MARGIN_PX = 16                       # UV 岛外扩边，防止低 mip 渗进底色

NEGATIVE = ("blurry, low quality, watermark, text, signature, cropped, people, face, scenery, cast shadow, "
            "strong highlights, different designs")
# 原提示词里关于「怎么拍」的描述和四视角拼图冲突，去掉只留物体本身
_CAMERA = re.compile(
    r"(three[- ]quarter|front|side|angled|top[- ]down|isometric|orthographic|straight-on|eye level|centered|"
    r"whole object|full object|single (isolated )?object|background|lighting|shadow|closed up|close-up)", re.I)


def load(path: Path) -> dict[str, Any]:
    with np.load(path) as z:
        return {k: z[k] for k in z.files}


def clean_prompt(prompt: str) -> str:
    parts = [s.strip() for s in re.split(r"[,，]", prompt or "")]
    return ", ".join(s for s in parts if s and not _CAMERA.search(s))


def build_prompt(prompt: str, asset: str, extra: str = "") -> str:
    """subject 优先用出模的描述；只有图片没有描述时，用资产名拆词兜底。"""
    subject = clean_prompt(prompt) or re.sub(r"(?<=[a-z0-9])(?=[A-Z])|_", " ", asset).lower()
    tail = f"{extra.strip().strip(',')}, " if extra.strip() else ""
    return (f"turnaround sheet of one {re.sub(r'^(an?|the) ', '', subject)}, same object shown from front, right side, "
            f"back and left side, {tail}hand crafted game prop, flat even lighting, no shadow, plain grey background")


# ---------------------------------------------------------------- 控制图
def _tile(cells, grid) -> np.ndarray:
    rows, cols = int(grid[0]), int(grid[1])
    return np.concatenate([np.concatenate(cells[r * cols:(r + 1) * cols], 1) for r in range(rows)], 0)


def _split(img: np.ndarray, grid) -> list[np.ndarray]:
    rows, cols = int(grid[0]), int(grid[1])
    h, w = img.shape[0] // rows, img.shape[1] // cols
    return [img[r * h:(r + 1) * h, c * w:(c + 1) * w] for r in range(rows) for c in range(cols)]


def _png(a: np.ndarray) -> bytes:
    buf = io.BytesIO()
    Image.fromarray((np.clip(a, 0, 1) * 255 + 0.5).astype(np.uint8)).convert("RGB").save(buf, "PNG")
    return buf.getvalue()


def control_images(v: dict[str, Any]) -> tuple[bytes, bytes, tuple[int, int]]:
    """返回 (深度 PNG, 线稿 PNG, (宽, 高))。深度近白远黑，线稿黑底白线，和 UE 截图的约定一致。"""
    dep, nor = v["depth"], v["normal"]
    hit = np.isfinite(dep)
    if not hit.any():
        raise ValueError("四视角里没有渲染到模型")
    near, far = float(dep[hit].min()), float(dep[hit].max())
    edge_m = (far - near) * 0.02
    depths, lines = [], []
    for k in range(len(dep)):
        d = np.where(hit[k], dep[k], far + 10 * (far - near + 1e-3))
        depths.append(np.where(hit[k], 0.15 + 0.85 * (far - d) / max(far - near, 1e-6), 0.0))
        e = np.zeros(d.shape, bool)
        for axis in (0, 1):
            m = (np.abs(np.diff(d, axis=axis)) > edge_m) | ((np.diff(nor[k], axis=axis) ** 2).sum(-1) / 2 > 0.18)
            if axis == 0:
                e[1:] |= m
            else:
                e[:, 1:] |= m
        lines.append(e.astype(np.float32))
    sheet = _tile(depths, v["grid"])
    return _png(sheet), _png(_tile(lines, v["grid"])), (sheet.shape[1], sheet.shape[0])


def on_grey(png: bytes) -> bytes:
    """抠图后的概念图垫上中灰底再当风格参考：透明背景直接转 RGB 会变成纯黑，把画面带暗。"""
    im = Image.open(io.BytesIO(png)).convert("RGBA")
    bg = Image.new("RGBA", im.size, (150, 150, 150, 255))
    bg.alpha_composite(im)
    buf = io.BytesIO()
    bg.convert("RGB").save(buf, "PNG")
    return buf.getvalue()


def delight(cells: list[np.ndarray], v: dict[str, Any], strength: float = 0.5) -> tuple[list[np.ndarray], float]:
    """减弱画面里自带的明暗（圆杆背光侧发黑这类），返回 (处理后的画面, 去掉的明暗幅度)。

    BaseColor 不该带光照，否则进引擎会被再打一次光。提示词写了 flat lighting 也压不干净，
    但这里每个像素的法线是已知的：用二阶多项式拟合「亮度的对数 ~ 相机空间法线」，这部分只跟朝向有关，
    就是光照；木纹、铁箍这类固有色差异和朝向无关，会留在残差里。四个视角光照一致，合起来拟合更稳。
    """
    def basis(k):
        hit = np.isfinite(v["depth"][k])
        n = v["normal"][k][hit]
        x, y, z = (n @ v[a][k].astype(np.float32) for a in ("r", "u", "d"))
        return hit, np.stack([np.ones_like(x), x, y, z, x * x, y * y, x * y, x * z, y * z], 1)

    bases = [basis(k) for k in range(len(cells))]
    lum = [np.log(np.maximum(c[h] @ np.array([.2126, .7152, .0722], np.float32), 0.02))
           for c, (h, _) in zip(cells, bases)]
    a, y = np.concatenate([m for _, m in bases]), np.concatenate(lum)
    coef = np.linalg.solve(a.T @ a + 1e-3 * len(a) * np.eye(a.shape[1]), a.T @ y)
    fit = a @ coef
    ref = float(np.median(fit))
    out = []
    for c, (h, m) in zip(cells, bases):
        gain = np.exp(np.clip((ref - m @ coef) * strength, -0.35, 0.45))[:, None]    # 限幅，避免把噪点放大
        c, px = c.copy(), c[h]
        grey = px @ np.array([[.2126], [.7152], [.0722]], np.float32)
        # 暗部的饱和度本来就偏高，整体乘上去会发橙；一半按颜色乘、一半按灰度加
        c[h] = np.clip(np.where(gain > 1, px * (1 + gain) / 2 + grey * (gain - 1) / 2, px * gain), 0, 1)
        out.append(c)
    return out, round(float(np.percentile(fit, 95) - np.percentile(fit, 5)), 3)


# ---------------------------------------------------------------- 投影
def _neigh(a: np.ndarray, fill: float = 0):
    """3×3 邻域迭代（边缘补 fill）。"""
    p = np.pad(a, ((1, 1), (1, 1)) + ((0, 0),) * (a.ndim - 2), constant_values=fill)
    h, w = a.shape[:2]
    for dy in range(3):
        for dx in range(3):
            yield p[dy:dy + h, dx:dx + w]


def _grow(rgb: np.ndarray, known: np.ndarray, n: int) -> tuple[np.ndarray, np.ndarray]:
    """把已知像素的颜色向外扩 n 圈（每圈取邻域平均）。"""
    rgb, known = rgb.copy(), known.copy()
    for _ in range(n):
        s = sum(_neigh(rgb * known[..., None]))
        c = sum(_neigh(known.astype(np.float32)))
        new = ~known & (c > 0)
        if not new.any():
            break
        rgb[new] = s[new] / c[new][:, None]
        known |= new
    return rgb, known


def _erode_keep_thin(m: np.ndarray, px: int = 3) -> np.ndarray:
    """剪影内缩 px 像素，避开边缘混进来的背景色（SDXL 画的轮廓和控制图会差一两个像素）。
    按粗细自适应：细杆内缩 px 会整段消失，就退一级少缩一点，最细的保留原样。"""
    levels = [m]
    for _ in range(px):
        levels.append(np.logical_and.reduce(list(_neigh(levels[-1]))))
    keep = levels[-1]
    for k in range(px - 1, -1, -1):
        near = keep
        for _ in range(px - k + 1):
            near = np.logical_or.reduce(list(_neigh(near)))
        keep = keep | (levels[k] & ~near)
    return keep


def _bilinear(img: np.ndarray, x: np.ndarray, y: np.ndarray) -> np.ndarray:
    h, w = img.shape[:2]
    x, y = np.clip(x, 0, w - 1.001), np.clip(y, 0, h - 1.001)
    i, j = x.astype(np.int64), y.astype(np.int64)
    fx, fy = (x - i)[:, None], (y - j)[:, None]
    return ((img[j, i] * (1 - fx) + img[j, i + 1] * fx) * (1 - fy)
            + (img[j + 1, i] * (1 - fx) + img[j + 1, i + 1] * fx) * fy)


def _raster_uv(v: dict[str, Any], size: int) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """UV 光栅化：贴图每个像素对应的模型表面位置、法线、是否在 UV 岛内。"""
    pos = np.zeros((size, size, 3), np.float32)
    nrm = np.zeros((size, size, 3), np.float32)
    cov = np.zeros((size, size), bool)
    uv = v["uv"].astype(np.float64) * size
    uv[..., 1] = size - uv[..., 1]                       # UV 原点在左下，图片原点在左上
    lo = np.clip(np.floor(uv.min(1)).astype(int), 0, size)
    hi = np.clip(np.ceil(uv.max(1)).astype(int) + 1, 0, size)
    for k in range(len(uv)):
        (x0, y0), (x1, y1) = lo[k], hi[k]
        if x1 <= x0 or y1 <= y0:
            continue
        a, b, c = uv[k]
        det = (b[0] - a[0]) * (c[1] - a[1]) - (c[0] - a[0]) * (b[1] - a[1])
        if abs(det) < 1e-9:
            continue
        x, y = np.meshgrid(np.arange(x0, x1) + 0.5 - a[0], np.arange(y0, y1) + 0.5 - a[1])
        s = (x * (c[1] - a[1]) - (c[0] - a[0]) * y) / det
        t = ((b[0] - a[0]) * y - x * (b[1] - a[1])) / det
        m = (s >= -0.02) & (t >= -0.02) & (s + t <= 1.02)
        if not m.any():
            continue
        w = np.stack([1 - s - t, s, t], -1)[m]
        yy, xx = np.nonzero(m)
        pos[yy + y0, xx + x0] = w @ v["pos"][k]
        nrm[yy + y0, xx + x0] = w @ v["nrm"][k]
        cov[yy + y0, xx + x0] = True
    return pos, nrm, cov


def _fill_by_space(p: np.ndarray, col: np.ndarray, ok: np.ndarray) -> np.ndarray:
    """没画到的点取三维空间里最近一带的颜色（体素由细到粗）。
    不能按 UV 邻近补：Smart UV 里挨着的两个岛，在模型上可能毫不相干。"""
    col, todo = col.copy(), ~ok
    base = p - p.min(0)
    extent = max(float(base.max()), 1e-6)
    for frac in (1 / 64, 1 / 32, 1 / 16, 1 / 8, 1 / 4, 1 / 2, 2):
        if not todo.any():
            break
        g = np.floor(base / (extent * frac)).astype(np.int64)
        key = (g[:, 0] * 4096 + g[:, 1]) * 4096 + g[:, 2]
        uniq, inv = np.unique(key[ok], return_inverse=True)
        cnt = np.bincount(inv)
        mean = np.stack([np.bincount(inv, col[ok][:, c]) for c in range(3)], 1) / cnt[:, None]
        at = np.clip(np.searchsorted(uniq, key[todo]), 0, len(uniq) - 1)
        found = uniq[at] == key[todo]
        idx = np.nonzero(todo)[0][found]
        col[idx] = mean[at[found]]
        todo[idx] = False
    return col


def project(v: dict[str, Any], sheet: bytes, size: int) -> tuple[bytes, dict[str, Any]]:
    """把四视角拼图投到低模 UV 上，返回 (BaseColor PNG, 统计)。"""
    dep = v["depth"]
    n_view, ch, cw = dep.shape
    rows, cols = int(v["grid"][0]), int(v["grid"][1])
    im = Image.open(io.BytesIO(sheet)).convert("RGB")
    if im.size != (cw * cols, ch * rows):
        im = im.resize((cw * cols, ch * rows), Image.Resampling.LANCZOS)
    cells, shading = delight(_split(np.asarray(im, np.float32) / 255, v["grid"]), v)

    pos, nrm, cov = _raster_uv(v, size)
    if not cov.any():
        raise ValueError("低模没有有效的 UV")
    p, n = pos[cov], nrm[cov]
    n = n / np.maximum(np.linalg.norm(n, axis=1, keepdims=True), 1e-6)
    ppm, off = float(v["ppm"]), float(v["ray_offset"])
    q = p - v["center"].astype(np.float32)
    tol = 0.0125 * max(ch, cw) / ppm                     # 遮挡容差：低模和高模表面本来就有一点偏差

    col = np.zeros((len(p), 3), np.float32)
    ws = np.zeros(len(p), np.float32)
    share = []
    for k in range(n_view):
        d, r, u = (v[a][k].astype(np.float32) for a in ("d", "r", "u"))
        x, y = q @ r * ppm + cw / 2, ch / 2 - q @ u * ppm
        xi, yi = np.clip(x.astype(int), 0, cw - 1), np.clip(y.astype(int), 0, ch - 1)
        hit = np.isfinite(dep[k])
        rgb, _ = _grow(cells[k], _erode_keep_thin(hit), 8)
        # 深度取 3×3 最小值：紧挨着前方部件轮廓的点也算被挡住，否则会沾上前面部件的颜色
        front = np.minimum.reduce(list(_neigh(dep[k], np.inf)))
        near = front[yi, xi]
        vis = np.isfinite(near) & ((off - q @ d) < near + tol)
        w = np.clip((n @ d - COS_LO) / (COS_HI - COS_LO), 0, 1)
        w = np.where(vis, w * w * (3 - 2 * w), 0) ** WEIGHT_POWER
        col += _bilinear(rgb, x - 0.5, y - 0.5) * w[:, None]
        ws += w
        share.append(round(float((w > 1e-4).mean()), 3))
    ok = ws > 1e-4
    if not ok.any():
        raise ValueError("四个视角都没有投到模型上")
    col[ok] /= ws[ok][:, None]
    col = _fill_by_space(p, col, ok)

    out = np.zeros((size, size, 3), np.float32)
    out[cov] = col
    out, known = _grow(out, cov, MARGIN_PX)
    out[~known] = col[ok].mean(0)
    return _png(out), {"painted_ratio": round(float(ok.mean()), 3), "view_share": dict(zip(VIEW_NAMES, share)),
                       "shading_removed": shading, "grid": f"{rows}x{cols}", "sheet": f"{cw * cols}x{ch * rows}"}
