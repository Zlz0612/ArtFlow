"""多角度贴图：用解析求交的立方体验证控制图、投影方向、遮挡和补色，再用假服务跑通编排。"""

from __future__ import annotations

import io
import json

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import multiview as mv
from tests.test_p2 import wait_status, workflows_dir  # noqa: F401
from tests.test_p3 import FakeBlender, p3, post_mesh, solid_png  # noqa: F401

COLORS = {"front": (1, 0, 0), "right": (0, 1, 0), "back": (0, 0, 1), "left": (1, 1, 0)}


def cube_views(n: int = 256) -> dict:
    """边长 1、底面在 z=0 的立方体，约定与 process_mesh.py::step_views 相同（俯角 25°，0 = 从 -Y 看）。"""
    lo, hi, center = np.array([-.5, -.5, 0.]), np.array([.5, .5, 1.]), np.array([0, 0, .5])
    pitch, ds, rs, us = np.radians(25), [], [], []
    for yaw in (0, 90, 180, 270):
        t = np.radians(yaw)
        d = np.array([np.sin(t) * np.cos(pitch), -np.cos(t) * np.cos(pitch), np.sin(pitch)])
        r = np.array([np.cos(t), np.sin(t), 0.])
        ds.append(d), rs.append(r), us.append(np.cross(d, r))
    ppm, off = n / 2.0, 3.0
    depth, normal = np.full((4, n, n), np.inf, np.float32), np.zeros((4, n, n, 3), np.float32)
    s = (np.arange(n) + .5 - n / 2) / ppm
    for k in range(4):
        o = center + rs[k] * s[None, :, None] - us[k] * s[:, None, None] + ds[k] * off
        with np.errstate(divide="ignore", invalid="ignore"):
            t0, t1 = (lo - o) / -ds[k], (hi - o) / -ds[k]
        near = np.where(np.abs(ds[k]) < 1e-9, -np.inf, np.minimum(t0, t1))
        far = np.where(np.abs(ds[k]) < 1e-9, np.inf, np.maximum(t0, t1))
        tn, tf = near.max(-1), far.min(-1)
        m = tn < tf
        depth[k][m] = tn[m]
        ax = near.argmax(-1)
        normal[k][m] = (np.eye(3)[ax] * np.sign(ds[k]))[m]
    faces = {"front": (1, -1), "back": (1, 1), "left": (0, -1), "right": (0, 1), "bottom": (2, -1), "top": (2, 1)}
    pos, nrm, uv = [], [], []
    for i, (axis, sign) in enumerate(faces.values()):
        a, b = [x for x in range(3) if x != axis]
        quad = np.zeros((4, 3))
        quad[:, axis] = hi[axis] if sign > 0 else lo[axis]
        quad[:, a], quad[:, b] = [lo[a], hi[a], hi[a], lo[a]], [lo[b], lo[b], hi[b], hi[b]]
        x, y = i % 3 / 3 + .02, i // 3 / 2 + .02
        q = np.array([[x, y], [x + .29, y], [x + .29, y + .46], [x, y + .46]])
        for tri in ([0, 1, 2], [0, 2, 3]):
            pos.append(quad[tri]), uv.append(q[tri]), nrm.append(np.tile(np.eye(3)[axis] * sign, (3, 1)))
    return {"depth": depth, "normal": normal, "d": np.array(ds), "r": np.array(rs), "u": np.array(us),
            "center": center, "ppm": np.array(ppm), "ray_offset": np.array(off), "grid": np.array([2, 2]),
            "pos": np.array(pos, np.float32), "nrm": np.array(nrm, np.float32), "uv": np.array(uv, np.float32)}


def color_sheet(v, bg=(.5, .5, .5)) -> bytes:
    cells = []
    for k, name in enumerate(mv.VIEW_NAMES):
        hit = np.isfinite(v["depth"][k])[..., None]
        cells.append(np.where(hit, np.array(COLORS[name], float), np.array(bg)))
    return mv._png(mv._tile(cells, v["grid"]))


def at(img, col, row):
    """UV 图集里第 col 列、第 row 行（从下往上）那个面的中心像素。"""
    n = img.width
    return tuple(c / 255 for c in img.getpixel((int((col / 3 + .165) * n), int((1 - (row / 2 + .25)) * n))))


def test_project_puts_each_view_on_its_own_face():
    v = cube_views()
    png, stats = mv.project(v, color_sheet(v), 128)
    img = Image.open(io.BytesIO(png))
    assert img.size == (128, 128)
    for face, (col, row) in {"front": (0, 0), "back": (1, 0), "left": (2, 0), "right": (0, 1)}.items():
        assert at(img, col, row) == pytest.approx(COLORS[face], abs=.05), face
    # 只有底面四个视角都看不到
    assert stats["painted_ratio"] == pytest.approx(5 / 6, abs=.03)


def test_background_does_not_leak_into_edges():
    v = cube_views()
    png, _ = mv.project(v, color_sheet(v, bg=(1, 0, 1)), 128)
    a = np.asarray(Image.open(io.BytesIO(png)), float) / 255
    front = a[128 - 58:128 - 6, 4:38]          # 正面这个岛，纯红；背景的品红会让蓝色通道升高
    assert front[..., 2].max() < .1


def test_delight_removes_shading_but_keeps_albedo():
    v = cube_views()
    n = v["normal"]
    shade = [.45 + .5 * np.clip(n[k] @ v["u"][k], 0, 1) for k in range(4)]            # 从上往下打光
    albedo = np.where(np.arange(256)[None, :] % 32 < 16, .9, .5)                      # 和朝向无关的条纹
    cells = [np.repeat((s * albedo)[..., None], 3, 2).astype(np.float32) for s in shade]
    out, removed = mv.delight(cells, v)
    hit = np.isfinite(v["depth"][0])
    top, side = (hit & (n[0][..., 2] > .9)), (hit & (n[0][..., 1] < -.9))

    def ratio(c):
        return c[top].mean() / c[side].mean()
    assert removed > .3
    assert abs(ratio(out[0]) - 1) < .7 * abs(ratio(cells[0]) - 1)                     # 顶面和侧面的亮度差明显变小
    light, dark = side & (albedo > .8), side & (albedo < .6)
    assert out[0][light].mean() / out[0][dark].mean() == pytest.approx(.9 / .5, rel=.05)  # 条纹对比不变


def test_control_images():
    v = cube_views()
    depth, line, size = mv.control_images(v)
    assert size == (512, 512)
    d, e = (np.asarray(Image.open(io.BytesIO(x)).convert("L")) for x in (depth, line))
    assert d[0, 0] == 0 and d[128, 128] > 100          # 背景黑、物体亮
    assert 0 < (e > 128).mean() < .2                 # 有线，但不是满屏
    v["depth"][:] = np.inf
    with pytest.raises(ValueError):
        mv.control_images(v)


def test_thin_parts_survive_erosion():
    m = np.zeros((20, 20), bool)
    m[:, 3] = True                                   # 1px 宽的细杆
    m[5:15, 8:18] = True
    e = mv._erode_keep_thin(m)
    assert e[10, 3] and e[10, 12] and not e[10, 8]


def test_prompt_cleaning():
    p = mv.build_prompt("a wooden chair with thin legs, game prop, front view, plain white background", "X", "anime")
    assert "wooden chair with thin legs" in p and "front view" not in p and "white background" not in p
    assert "anime" in p
    assert "oil lantern" in mv.build_prompt("", "OilLantern")


@pytest.fixture
def blender_views(monkeypatch):
    """假 Blender 在请求了 views 时写出立方体的四视角数据。"""
    orig = FakeBlender.handler

    def handler(self, req):
        res = orig(self, req)
        want = self.requests[-1]["params"] if req.url.path == "/v1/process" else {}
        if want.get("views") or want.get("texture_only"):
            np.savez(self.work / self.requests[-1]["job_dir"] / "blender" / "mv_views.npz", **cube_views())
        return res
    monkeypatch.setattr(FakeBlender, "handler", handler)


@pytest.mark.parametrize("style", ["concept", "none"])
def test_multiview_job(p3, blender_views, style):
    app, settings, _, bl = p3()
    with TestClient(app) as c:
        r = post_mesh(c, {"asset": "Chest", "prompt": "old chest", "texture_mode": "multiview", "texture_size": 256,
                          "texture_style": style}, solid_png((255, 255, 255)))
        assert r.status_code == 202, r.text
        job = wait_status(c, r.json()["job_id"])
        assert job["status"] == "done", job.get("error")
    steps = [t["step"] for t in job["timings"]]
    assert steps.index("blender_process") < steps.index("texture_views") < steps.index("comfyui_generate") \
        < steps.index("texture_project") < steps.index("texture_pack")
    assert bl.requests[0]["params"]["views"] is True
    out = settings.exchange_dir / "jobs" / job["job_id"]
    man = json.loads((out / "manifest.json").read_text("utf-8"))
    assert man["metadata"]["ArtFlow.BaseColorSource"] == "multiview"
    assert man["metadata"]["ArtFlow.TextureStyle"] == style
    assert (out / "multiview_sheet.png").is_file()
    assert Image.open(out / "T_Chest_D.png").size == (256, 256)


def test_single_mode_stays_default(p3):
    app, _, _, bl = p3()
    with TestClient(app) as c:
        job = wait_status(c, post_mesh(c, {"asset": "Chest"}, solid_png((9, 9, 9))).json()["job_id"])
    assert job["status"] == "done" and bl.requests[0]["params"]["views"] is False
    assert "texture_views" not in [t["step"] for t in job["timings"]]


def test_rejects_unknown_style(p3):
    app, *_ = p3()
    with TestClient(app) as c:
        r = post_mesh(c, {"asset": "A", "texture_mode": "multiview", "texture_style": "nope.png"}, solid_png((9, 9, 9)))
        assert r.status_code == 422 and "nope.png" in r.text
        assert post_mesh(c, {"asset": "A", "texture_mode": "x"}, solid_png((9, 9, 9))).status_code == 422


# ---------------------------------------------------------------- 给已有模型画贴图
FBX = b"Kaydara FBX Binary  \x00fake"


def post_retexture(c, params, model=FBX, image=None):
    files = {"model": ("m.fbx", model, "application/octet-stream")}
    if image:
        files["image"] = ("c.png", image, "image/png")
    return c.post("/retexture", data={"params": json.dumps(params)}, files=files)


@pytest.mark.parametrize("params,image", [
    ({"texture_style": "concept"}, solid_png((200, 120, 40))), ({"texture_style": "none"}, None)])
def test_retexture_job(p3, blender_views, params, image):
    app, settings, mg, bl = p3()
    with TestClient(app) as c:
        r = post_retexture(c, {"asset": "Chest", "prompt": "old chest", "texture_size": 256, **params}, image=image)
        assert r.status_code == 202, r.text
        job = wait_status(c, r.json()["job_id"])
        assert job["status"] == "done", job.get("error")
    assert job["kind"] == "retexture"
    assert bl.requests[0]["params"] == {"texture_only": True} and bl.requests[0]["input"] == "model.fbx"
    assert "meshgen_generate" not in [t["step"] for t in job["timings"]]          # 不重新出模
    importable = [o["name"] for o in job["outputs"] if o["name"]]
    assert importable == ["T_Chest_D"]                                            # 只交付颜色贴图
    out = settings.exchange_dir / "jobs" / job["job_id"]
    assert (out / "inputs" / "model.fbx").read_bytes() == FBX
    assert Image.open(out / "T_Chest_D.png").size == (256, 256)


def test_retexture_validation(p3):
    app, *_ = p3()
    with TestClient(app) as c:
        assert "FBX" in post_retexture(c, {"texture_style": "none"}, model=b"glTF").text
        assert post_retexture(c, {"texture_style": "concept"}).status_code == 422          # 没给概念图
        assert post_retexture(c, {"source_job": "concept_x"}).status_code == 422
        assert post_retexture(c, {"texture_style": "nope.png"}).status_code == 422
        assert post_retexture(c, {"texture_style": "none", "texture_size": 1000}).status_code == 422
