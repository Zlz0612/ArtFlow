"""P4 特效 Flipbook：驱动帧、拼图集、/vfx 任务编排（假 ComfyUI）。

真实出图由 Run-ArtFlow.ps1 -Mode Smoke 的 P4 项在容器里验证；这里验证：
驱动帧的周期性 / 背景干净、图集排布 / padding / Alpha / 对齐、分块提交、产物与元数据、失败信息。
"""

from __future__ import annotations

import io
import json
from pathlib import Path

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import flipbook, vfx_drive
from app.comfy import ComfyClient
from app.main import create_app
from app.timings import TimingStore
from app.workflows import (V_CKPT, V_CN_APPLY, V_DRIVE_IMG, V_NEG, V_POS, V_SAMPLER, V_SAVE, V_SPLIT,
                           VFX_WORKFLOW, VfxParams, build_vfx_frames, load_template)
from tests.test_p2 import FakeComfy, make_settings, wait_status, workflows_dir  # noqa: F401


def blob_frame(cx: float, cy: float, size=128, radius=0.15, color=(255, 160, 40)) -> Image.Image:
    """黑底上一个柔和亮斑（模拟一帧特效）。cx / cy 是 0~1 的中心位置。"""
    y, x = np.mgrid[0:size, 0:size] / size
    v = np.clip(1 - np.sqrt((x - cx) ** 2 + (y - cy) ** 2) / radius, 0, 1)
    arr = v[..., None] * np.array(color, np.float32)
    return Image.fromarray(arr.astype(np.uint8))


def to_png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


# ------------------------------------------------------------------ 驱动帧
def test_fft_noise_is_periodic():
    rng = np.random.default_rng(0)
    spec = vfx_drive._spectrum(64, 1.5, rng)
    a = vfx_drive._shifted(spec, 0, 0)
    b = vfx_drive._shifted(spec, 64, 128)    # 平移整数个周期 = 原样
    assert np.allclose(a, b, atol=1e-9)
    c = vfx_drive._shifted(spec, 13.5, 0)
    assert not np.allclose(a, c)


@pytest.mark.parametrize("preset", vfx_drive.PRESETS)
def test_drive_frames_loop_and_black_border(preset):
    d16 = vfx_drive.generate(preset, 16, 128, seed=3)
    d8 = vfx_drive.generate(preset, 8, 128, seed=3)
    assert len(d16.frames) == 16 and d16.frames[0].shape == (128, 128, 3)
    # 时间轴一致：16 帧的第 2k 帧 = 8 帧的第 k 帧（说明运动只取决于 t，t=1 回到 t=0）
    for k in range(8):
        assert np.array_equal(d16.frames[2 * k], d8.frames[k])
    for f, m in zip(d16.frames, d16.masks):
        border = np.concatenate([f[:2].ravel(), f[-2:].ravel(), f[:, :2].ravel(), f[:, -2:].ravel()])
        assert border.max() <= 8, "形状碰到了格子边缘"
        assert f.max() > 100, "驱动帧几乎全黑"
        assert 0.0 <= m.min() and m.max() <= 1.0
    # 不同帧确实在动
    assert np.abs(d16.frames[0].astype(int) - d16.frames[4].astype(int)).mean() > 1.0


def test_drive_rejects_bad_args():
    with pytest.raises(ValueError):
        vfx_drive.generate("lightning", 8, 128, 0)
    with pytest.raises(ValueError):
        vfx_drive.generate("fire", 8, 100, 0)


def test_masked_suppresses_background():
    d = vfx_drive.generate("magic_ring", 4, 128, seed=1)
    noisy = np.full((128, 128, 3), 120, np.uint8)       # 整张灰：模拟模型在背景上画了东西
    out = np.asarray(vfx_drive.masked(to_png(Image.fromarray(noisy)), d.masks[0]))
    assert out[0, 0].max() == 0 and out[64, 64].max() == 0   # 角落和圆环中心都是背景
    assert out.max() > 100                                     # 圆环上保留


# ------------------------------------------------------------------ 拼图集
def test_auto_layout_pow2():
    assert flipbook.auto_layout(16) == (4, 4)
    assert flipbook.auto_layout(8) == (4, 2)
    assert flipbook.auto_layout(12) == (4, 4)
    assert flipbook.auto_layout(32) == (8, 4)
    assert flipbook.auto_layout(1) == (1, 1)


def test_pack_layout_padding_alpha_and_meta():
    frames = [blob_frame(0.3 + 0.03 * i, 0.5) for i in range(8)]
    png, meta = flipbook.pack(frames, flipbook.PackOptions(cell=64, padding=4, fps=12))
    atlas = np.asarray(Image.open(io.BytesIO(png)))
    assert atlas.shape == (128, 256, 4)
    assert (meta["cols"], meta["rows"], meta["frames"], meta["fps"]) == (4, 2, 8, 12)
    assert meta["duration_s"] == pytest.approx(8 / 12, abs=1e-3)
    a = atlas[..., 3]
    # padding：每格四周 4px 的 Alpha 必须是 0（mip / 双线性不会采到隔壁格子）
    for r in range(2):
        for c in range(4):
            cell = a[r * 64:(r + 1) * 64, c * 64:(c + 1) * 64]
            assert cell[:4].max() == 0 and cell[-4:].max() == 0
            assert cell[:, :4].max() == 0 and cell[:, -4:].max() == 0
            assert cell.max() > 200
    # premultiplied（Additive）：透明区必须纯黑，否则会叠加出光晕
    assert atlas[2, 2, :3].max() == 0
    # straight（Translucent）：颜色外扩到透明区，避免半透明边缘发黑
    png2, _ = flipbook.pack(frames, flipbook.PackOptions(cell=64, padding=4, color="straight"))
    atlas2 = np.asarray(Image.open(io.BytesIO(png2)))
    assert atlas2[2, 2, 3] == 0 and atlas2[2, 2, :3].max() > 100


def test_union_keeps_motion_centroid_recenters():
    frames = [blob_frame(0.25 + 0.5 * i / 7, 0.5, radius=0.1) for i in range(8)]

    def centers(opts):
        png, _ = flipbook.pack(frames, opts)
        atlas = np.asarray(Image.open(io.BytesIO(png)))[..., 3].astype(float)
        out = []
        for i in range(8):
            r, c = divmod(i, 4)
            cell = atlas[r * 64:(r + 1) * 64, c * 64:(c + 1) * 64]
            xs = np.arange(64)[None, :]
            out.append((cell * xs).sum() / cell.sum())
        return out

    u = centers(flipbook.PackOptions(cell=64, padding=2, align="union"))
    assert u[-1] - u[0] > 20                     # 亮斑从左移到右，位移保留
    c = centers(flipbook.PackOptions(cell=64, padding=2, align="centroid"))
    assert max(c) - min(c) < 2                   # 每帧都居中


def test_luma_alpha_uses_max_channel():
    blue = blob_frame(0.5, 0.5, color=(30, 60, 255))
    _, rgba_alpha = None, flipbook.compute_alpha(
        np.asarray(blue.convert("RGBA"), np.float32) / 255, flipbook.PackOptions())
    assert rgba_alpha.max() == pytest.approx(1.0)     # 饱和蓝色中心应该完全不透明


def test_straight_color_unpremultiplies():
    dim = blob_frame(0.5, 0.5, color=(100, 100, 100))
    pre, _ = flipbook.pack([dim] * 4, flipbook.PackOptions(cell=64, padding=2, color="premultiplied"))
    st, _ = flipbook.pack([dim] * 4, flipbook.PackOptions(cell=64, padding=2, color="straight"))
    a_pre = np.asarray(Image.open(io.BytesIO(pre)))
    a_st = np.asarray(Image.open(io.BytesIO(st)))
    edge = (a_st[..., 3] > 20) & (a_st[..., 3] < 120)
    assert a_st[edge][:, :3].mean() > a_pre[edge][:, :3].mean() + 30   # 半透明边缘不再发暗


def test_max_atlas_shrinks_cell():
    frames = [blob_frame(0.5, 0.5, size=256)] * 16
    _, meta = flipbook.pack(frames, flipbook.PackOptions(cell=512, padding=4, max_atlas=1024))
    assert meta["cell"] == 256 and meta["atlas_width"] == 1024


def test_temporal_smooth_wraps_for_loops():
    frames = [np.full((2, 2, 4), float(i), np.float32) for i in range(4)]
    out = flipbook.temporal_smooth(frames, 0.25, loop=True)
    assert out[0][0, 0, 0] == pytest.approx(0.25 * 3 + 0.5 * 0 + 0.25 * 1)


def test_pack_validates_options():
    with pytest.raises(ValueError):
        flipbook.pack([blob_frame(0.5, 0.5)], flipbook.PackOptions(cell=100))
    with pytest.raises(ValueError):
        flipbook.pack([blob_frame(0.5, 0.5)] * 5, flipbook.PackOptions(cols=2, rows=2))
    with pytest.raises(ValueError):
        flipbook.pack([], flipbook.PackOptions())


def test_cli_writes_png_and_json(tmp_path):
    src = tmp_path / "frames"
    src.mkdir()
    for i in range(6):
        blob_frame(0.4 + 0.04 * i, 0.5).save(src / f"f{i:02d}.png")
    out = tmp_path / "out" / "atlas.png"
    assert flipbook.main([str(src), "-o", str(out), "--cell", "64", "--fps", "10"]) == 0
    meta = json.loads(out.with_suffix(".json").read_text("utf-8"))
    assert (meta["cols"], meta["rows"], meta["frames"]) == (4, 2, 6)
    assert Image.open(out).size == (256, 128)


# ------------------------------------------------------------------ 工作流模板
def test_vfx_template_node_ids(tmp_path, workflows_dir):
    s = make_settings(tmp_path, workflows_dir)
    tpl = load_template(s, VFX_WORKFLOW)
    p = VfxParams(preset="smoke", prompt="thick black smoke").resolved()
    wf = build_vfx_frames(tpl, s, p, 99, "artflow/j/drive.png", 4, 4, 8, 4, "job1")
    assert wf[V_CKPT]["class_type"] == "CheckpointLoaderSimple"
    assert wf[V_POS]["inputs"]["text"].startswith("thick black smoke, soft grey smoke")
    assert "black background" in wf[V_POS]["inputs"]["text"]
    assert "lantern" in wf[V_NEG]["inputs"]["text"]
    assert wf[V_DRIVE_IMG]["inputs"]["image"] == "artflow/j/drive.png"
    assert wf[V_SPLIT]["inputs"] == {"image": ["10", 0], "rows": 4, "cols": 4, "start": 8, "count": 4}
    assert wf[V_SAMPLER]["inputs"]["seed"] == 99 and wf[V_SAMPLER]["inputs"]["denoise"] == 0.42
    assert wf[V_SAVE]["inputs"]["filename_prefix"] == "artflow/job1/f008"
    assert wf["13"]["class_type"] == "LatentBatchSeedBehavior" and wf["13"]["inputs"]["seed_behavior"] == "fixed"
    assert not any(k.startswith("_") for k in wf)
    # ControlNet 强度为 0 时去掉整条 ControlNet 分支
    wf0 = build_vfx_frames(tpl, s, p.model_copy(update={"control_strength": 0}), 1, "d.png", 4, 4, 0, 4, "j")
    assert V_CN_APPLY not in wf0 and wf0[V_SAMPLER]["inputs"]["positive"] == [V_POS, 0]


def test_vfx_params_resolve_preset():
    p = VfxParams(preset="smoke").resolved()
    assert (p.asset, p.blend, p.color, p.fps, p.temporal_smooth) == ("Smoke", "translucent", "straight", 16.0, 0.15)
    q = VfxParams(preset="fire", asset="my fire!", fps=30, blend="translucent").resolved()
    assert (q.asset, q.fps, q.blend) == ("my_fire", 30, "translucent")


# ------------------------------------------------------------------ /vfx 任务（假 ComfyUI）
class FakeVfxComfy(FakeComfy):
    """每次 /prompt 按 ArtFlowSplitGrid 的 count 返回对应张数的图片。"""

    def __init__(self, short: bool = False, **kw):
        super().__init__(**kw)
        self.short = short
        self.frame_png = to_png(blob_frame(0.5, 0.5, size=128))

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/history/p1":
            wf = self.submitted[-1]
            count = wf["11"]["inputs"]["count"] - (1 if self.short else 0)
            start = wf["11"]["inputs"]["start"]
            imgs = [{"filename": f"f{start:03d}_{i:05d}_.png", "subfolder": "artflow", "type": "output"}
                    for i in range(count)]
            return httpx.Response(200, json={"p1": {"status": {"status_str": "success", "completed": True},
                                                    "outputs": {"43": {"images": imgs}}}})
        if path == "/view":
            return httpx.Response(200, content=self.frame_png)
        return super().handler(request)


@pytest.fixture
def vfx_env(tmp_path, workflows_dir):
    def _make(fake):
        settings = make_settings(tmp_path, workflows_dir)
        store = TimingStore(settings.db_path, settings.machine, settings.gpu_name, settings.profile)
        app = create_app(settings, ComfyClient(settings.comfyui_url, transport=httpx.MockTransport(fake.handler)),
                         store)
        return app, settings
    return _make


def test_vfx_job_end_to_end(vfx_env):
    fake = FakeVfxComfy()
    app, settings = vfx_env(fake)
    with TestClient(app) as client:
        r = client.post("/vfx", json={"preset": "fire", "prompt": "green ghost fire", "frame_size": 256,
                                      "frames": 8, "chunk": 4, "cell": 64})
        assert r.status_code == 202, r.text
        job = wait_status(client, r.json()["job_id"])
        assert job["status"] == "done", job.get("error")
        assert job["asset"] == "Fire" and job["kind"] == "vfx"
        assert len(fake.submitted) == 2                        # 8 帧 / 每块 4 帧
        assert [w["11"]["inputs"]["start"] for w in fake.submitted] == [0, 4]
        assert fake.uploads and fake.uploads[0][1] == "drive.png"
        assert fake.freed >= 1
        steps = [t["step"] for t in job["timings"]]
        for s in ("queue_wait", "preflight", "drive_frames", "comfyui_generate", "flipbook_pack", "write_exchange"):
            assert s in steps
        names = {o["file"]: o for o in job["outputs"]}
        assert names["T_Fire_Flipbook_D.png"]["usage"] == "vfx"
        out_dir = settings.exchange_dir / "jobs" / job["job_id"]
        atlas = Image.open(out_dir / "T_Fire_Flipbook_D.png")
        assert atlas.size == (256, 128) and atlas.mode == "RGBA"
        meta = json.loads((out_dir / "flipbook.json").read_text("utf-8"))
        assert (meta["cols"], meta["rows"], meta["frames"], meta["fps"], meta["blend"]) == (4, 2, 8, 24.0, "additive")
        assert Image.open(out_dir / "preview.gif").n_frames == 8
        manifest = json.loads((out_dir / "manifest.json").read_text("utf-8"))
        assert manifest["flipbook"]["cell"] == 64
        md = job["metadata"]
        assert md["ArtFlow.VfxPreset"] == "fire" and md["ArtFlow.Flipbook"].startswith("4x2 frames=8")
        assert md["ArtFlow.Prompt"].startswith("green ghost fire, flames")
        assert md["ArtFlow.JobId"] == job["job_id"] and md["ArtFlow.Seed"]
        pending = client.get("/imports/pending").json()
        assert any(j["job_id"] == job["job_id"] for j in pending)


def test_vfx_presets_endpoint(vfx_env):
    app, _ = vfx_env(FakeVfxComfy())
    with TestClient(app) as client:
        body = client.get("/vfx/presets").json()
        assert set(body["presets"]) == {"fire", "smoke", "magic_ring"}
        assert body["defaults"]["frames"] == 16


@pytest.mark.parametrize("bad", [{"preset": "lightning"}, {"frame_size": 300}, {"frames": 2}, {"cell": 100}])
def test_vfx_rejects_bad_params(vfx_env, bad):
    app, _ = vfx_env(FakeVfxComfy())
    with TestClient(app) as client:
        assert client.post("/vfx", json=bad).status_code == 422


def test_vfx_chunk_count_mismatch_fails(vfx_env):
    app, _ = vfx_env(FakeVfxComfy(short=True))
    with TestClient(app) as client:
        r = client.post("/vfx", json={"frames": 4, "chunk": 4, "frame_size": 256, "cell": 64})
        job = wait_status(client, r.json()["job_id"])
        assert job["status"] == "failed" and "应输出 4 张" in job["error"]


def test_vfx_missing_split_node_hint(vfx_env):
    app, _ = vfx_env(FakeVfxComfy(missing_nodes={"ArtFlowSplitGrid"}))
    with TestClient(app) as client:
        r = client.post("/vfx", json={"frames": 4, "frame_size": 256, "cell": 64})
        job = wait_status(client, r.json()["job_id"])
        assert job["status"] == "failed" and "ArtFlowSplitGrid" in job["error"] and "Build" in job["error"]
