"""P2 测试：异步任务（/concept /texture）、取消、UE 回报、PBR 推导。用假 ComfyUI，不需要 GPU。"""

from __future__ import annotations

import io
import json
import time
from pathlib import Path

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from app import pbr, refs
from app.comfy import ComfyClient
from app.config import Settings
from app.main import create_app
from app.timings import TimingStore
from app.workflows import (C_IPA, C_SAMPLER, ConceptParams, TextureParams, build_concept,
                           build_texture, load_template, required_models, sanitize_asset_name)

REPO_WORKFLOWS = Path(__file__).resolve().parents[2] / "comfyui" / "workflows"
MODELS = {
    "CheckpointLoaderSimple": "sd_xl_base_1.0.safetensors",
    "ControlNetLoader": "controlnet-union-sdxl-promax.safetensors",
    "IPAdapterModelLoader": "ip-adapter-plus_sdxl_vit-h.safetensors",
    "CLIPVisionLoader": "CLIP-ViT-H-14-laion2B-s32B-b79K.safetensors",
}
JUGGERNAUT = "Juggernaut-XL_v9_RunDiffusionPhoto_v2.safetensors"
DREAMSHAPER = "DreamShaperXL_Turbo_v2_1.safetensors"
INPUT_KEYS = {"CheckpointLoaderSimple": "ckpt_name", "ControlNetLoader": "control_net_name",
              "IPAdapterModelLoader": "ipadapter_file", "CLIPVisionLoader": "clip_name"}


def png(w=64, h=64, seed=0, tileable=False) -> bytes:
    rng = np.random.default_rng(seed)
    if tileable:
        y, x = np.mgrid[0:h, 0:w]
        v = 0.5 + 0.25 * np.sin(2 * np.pi * x / w * 3) * np.cos(2 * np.pi * y / h * 2)
        arr = np.stack([v, v * 0.9, v * 0.8], -1)
    else:
        arr = rng.random((h, w, 3))
    buf = io.BytesIO()
    Image.fromarray((arr * 255).astype(np.uint8)).save(buf, format="PNG")
    return buf.getvalue()


@pytest.fixture
def workflows_dir() -> Path:
    return Path("/workflows") if Path("/workflows/concept_sdxl.json").exists() else REPO_WORKFLOWS


class FakeComfy:
    def __init__(self, missing_models=(), missing_nodes=(), hang=False, fail=False):
        self.missing_models, self.missing_nodes = set(missing_models), set(missing_nodes)
        self.hang, self.fail = hang, fail
        self.submitted: list[dict] = []
        self.uploads: list[tuple[str, str]] = []
        self.freed = 0
        self.interrupted = False
        self.prompt_state = "running"   # p1 在 ComfyUI 队列里的位置：running / pending
        self.deleted: list[str] = []
        self.out_png = png(64, 64, tileable=True)
        self.extra_ckpts: list[str] = []     # 除默认底模外还「下载」了哪些

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path.startswith("/object_info/"):
            cls = path.rsplit("/", 1)[1]
            if cls in self.missing_nodes:
                return httpx.Response(200, json={})
            inputs = {}
            if cls in INPUT_KEYS:
                opts = [] if MODELS[cls] in self.missing_models else [MODELS[cls]]
                if cls == "CheckpointLoaderSimple":
                    opts = opts + self.extra_ckpts
                inputs = {INPUT_KEYS[cls]: ["COMBO", {"options": opts}]}
            return httpx.Response(200, json={cls: {"input": {"required": inputs}}})
        if path == "/upload/image":
            body = request.content.decode("latin-1")
            name = body.split('filename="', 1)[1].split('"', 1)[0]
            sub = body.split('name="subfolder"', 1)[1].split("\r\n\r\n", 1)[1].split("\r\n", 1)[0]
            self.uploads.append((sub, name))
            return httpx.Response(200, json={"name": name, "subfolder": sub, "type": "input"})
        if path == "/prompt":
            self.submitted.append(json.loads(request.content)["prompt"])
            return httpx.Response(200, json={"prompt_id": "p1", "node_errors": {}})
        if path == "/history/p1":
            if self.hang and not self.interrupted and not self.deleted:
                return httpx.Response(200, json={})
            err = self.fail or self.interrupted
            return httpx.Response(200, json={"p1": {
                "status": {"status_str": "error" if err else "success", "completed": True,
                           "messages": [["execution_interrupted", {}]] if err else []},
                "outputs": {"43": {"images": [{"filename": "c.png", "subfolder": "artflow",
                                               "type": "output"}]}}}})
        if path == "/view":
            return httpx.Response(200, content=self.out_png)
        if path == "/free":
            self.freed += 1
            return httpx.Response(200)
        if path == "/interrupt":
            # 和真 ComfyUI 一样：/interrupt 只打断正在执行的那个，排队中的 p1 不受影响
            self.interrupted = self.interrupted or self.prompt_state == "running"
            return httpx.Response(200)
        if path == "/queue" and request.method == "GET":
            item = [0, "p1", {}, {}, []]
            # 已有结果（成功 / 失败 / 被打断）的 prompt 不在队列里，和真 ComfyUI 一致
            live = self.submitted and self.hang and not self.deleted and not self.interrupted
            return httpx.Response(200, json={
                "queue_running": [item] if live and self.prompt_state == "running" else [],
                "queue_pending": [item] if live and self.prompt_state == "pending" else []})
        if path == "/queue" and request.method == "POST":
            self.deleted += json.loads(request.content).get("delete", [])
            return httpx.Response(200)
        if path == "/system_stats":
            return httpx.Response(200, json={"system": {}, "devices": [{}]})
        return httpx.Response(404)


def make_settings(tmp_path: Path, workflows_dir: Path, refs_dir: Path | None = None,
                  family: str = "sdxl") -> Settings:
    return Settings(
        comfyui_url="http://comfy.test", db_path=tmp_path / "t.db",
        exchange_dir=tmp_path / "exchange", workflows_dir=workflows_dir,
        machine="test", gpu_name="FakeGPU", gpu_vram_mb=8192, profile="low",
        smoke_ckpt="sd_xl_base_1.0.safetensors", smoke_width=512, smoke_height=512,
        smoke_steps=4, smoke_timeout_s=5, refs_dir=refs_dir or (tmp_path / "refs"),
        image_family=family, gen_width=512, gen_height=512, gen_steps=4,
        job_timeout_s=10, poll_s=0.01,
    )


@pytest.fixture
def env(tmp_path, workflows_dir):
    def _make(fake: FakeComfy, **kw):
        settings = make_settings(tmp_path, workflows_dir, **kw)
        store = TimingStore(settings.db_path, settings.machine, settings.gpu_name, settings.profile)
        app = create_app(settings, ComfyClient(settings.comfyui_url,
                                               transport=httpx.MockTransport(fake.handler)), store)
        return app, settings, store
    return _make


def wait_status(client, job_id, statuses=("done", "failed", "cancelled"), timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        job = client.get(f"/jobs/{job_id}").json()
        if job["status"] in statuses:
            return job
        time.sleep(0.02)
    raise AssertionError(f"任务没有在 {timeout}s 内结束：{job}")


def post_concept(client, params: dict, normal=False):
    files = {"depth": ("depth.png", png(seed=1), "image/png"),
             "lineart": ("lineart.png", png(seed=2), "image/png")}
    if normal:
        files["normal"] = ("normal.png", png(seed=3), "image/png")
    return client.post("/concept", data={"params": json.dumps(params)}, files=files)


# ---------------------------------------------------------------- 工作流模板
def test_templates_node_ids_match_builders(tmp_path, workflows_dir):
    s = make_settings(tmp_path, workflows_dir)
    c = load_template(s, "concept_sdxl.json")
    wf = build_concept(c, s, ConceptParams(prompt="chest", seed=5),
                       5, {"depth": "a/d.png", "lineart": "a/l.png"}, "a/s.png", "job_x")
    assert "_meta_artflow" not in wf
    assert wf[C_SAMPLER]["inputs"]["model"] == [C_IPA, 0]
    assert wf[C_SAMPLER]["inputs"]["seed"] == 5 and wf["40"]["inputs"]["width"] == 512
    assert {m[2] for m in required_models(wf)} == set(MODELS.values())
    # 所有连线都指向存在的节点
    for node in wf.values():
        for v in node["inputs"].values():
            if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str):
                assert v[0] in wf, v

    t = build_texture(load_template(s, "texture_sdxl.json"), s,
                      TextureParams(prompt="moss stone"), 9, "job_y")
    assert t["2"]["inputs"]["text"].startswith("seamless tileable texture")
    assert t["8"]["inputs"]["model"] == ["5", 0] and t["9"]["inputs"]["vae"] == ["6", 0]


def test_concept_without_style_removes_ipadapter(tmp_path, workflows_dir):
    s = make_settings(tmp_path, workflows_dir)
    wf = build_concept(load_template(s, "concept_sdxl.json"), s,
                       ConceptParams(prompt="x", normal_strength=0.4), 1,
                       {"depth": "d", "lineart": "l", "normal": "n"}, None, "j")
    assert C_IPA not in wf and wf[C_SAMPLER]["inputs"]["model"] == ["1", 0]
    assert wf["52"]["inputs"]["strength"] == 0.4          # 法线 ControlNet 动态接入
    assert wf[C_SAMPLER]["inputs"]["positive"] == ["52", 0]


def test_sanitize_asset_name():
    assert sanitize_asset_name(" old chest-01 ") == "old_chest_01"
    assert sanitize_asset_name("宝箱") == "Asset"


# ---------------------------------------------------------------- /concept
def test_concept_job_end_to_end(env):
    fake = FakeComfy()
    app, settings, store = env(fake)
    with TestClient(app) as client:
        r = post_concept(client, {"prompt": "wooden chest", "asset": "Chest", "seed": 11}, normal=True)
        assert r.status_code == 202, r.text
        job_id = r.json()["job_id"]
        assert job_id.startswith("concept_") and "-" not in job_id
        job = wait_status(client, job_id)
        assert job["status"] == "done", job["error"]
        out = job["outputs"][0]
        assert out["name"] == "T_Chest_Concept_D" and out["path"].endswith(".png")
        assert (settings.exchange_dir / out["path"]).exists()
        manifest = json.loads((settings.exchange_dir / "jobs" / job_id / "manifest.json").read_text("utf-8"))
        meta = manifest["metadata"]
        assert job["metadata"] == meta
        assert meta["ArtFlow.Seed"] == "11" and meta["ArtFlow.JobId"] == job_id
        assert meta["ArtFlow.Workflow"] == "concept_sdxl.json"
        assert meta["ArtFlow.StyleRef"] == refs.PLACEHOLDER        # refs 目录为空 → 占位图
        wf = fake.submitted[0]
        assert wf[C_IPA]["inputs"]["weight"] == refs.PLACEHOLDER_WEIGHT
        assert ("artflow/" + job_id, "style.png") in fake.uploads
        steps = [t["step"] for t in job["timings"]]
        for step in ("queue_wait", "preflight", "preprocess", "upload_inputs", "comfyui_generate",
                     "download_outputs", "write_exchange"):
            assert step in steps
        assert all(t["ok"] == 1 for t in job["timings"])
        assert fake.freed >= 1
        # 下载兜底接口
        f = client.get(out["url"])
        assert f.status_code == 200 and f.content == fake.out_png
        assert client.get(f"/jobs/{job_id}/files/..%2Ft.db").status_code == 404


def test_concept_uses_real_style_ref(env, tmp_path):
    refs_dir = tmp_path / "myrefs"
    refs_dir.mkdir()
    (refs_dir / "painterly.png").write_bytes(png(seed=9))
    fake = FakeComfy()
    app, _, _ = env(fake, refs_dir=refs_dir)
    with TestClient(app) as client:
        assert client.get("/refs").json()["default"] == "painterly.png"
        r = post_concept(client, {"prompt": "x", "style_ref": "nope.png"})
        assert r.status_code == 422
        job = wait_status(client, post_concept(client, {"prompt": "x", "style_weight": 0.8}).json()["job_id"])
        assert job["status"] == "done"
        assert fake.submitted[0][C_IPA]["inputs"]["weight"] == 0.8


def test_concept_rejects_bad_input(env):
    app, _, _ = env(FakeComfy())
    with TestClient(app) as client:
        r = client.post("/concept", data={"params": json.dumps({"prompt": "x"})},
                        files={"depth": ("d.png", b"notpng", "image/png"),
                               "lineart": ("l.png", png(), "image/png")})
        assert r.status_code == 422
        r = client.post("/concept", data={"params": json.dumps({"prompt": ""})},
                        files={"depth": ("d.png", png(), "image/png"),
                               "lineart": ("l.png", png(), "image/png")})
        assert r.status_code == 422


def test_missing_model_fails_with_hint(env):
    fake = FakeComfy(missing_models={MODELS["ControlNetLoader"]})
    app, _, _ = env(fake)
    with TestClient(app) as client:
        job = wait_status(client, post_concept(client, {"prompt": "x"}).json()["job_id"])
        assert job["status"] == "failed" and "-Mode Models" in job["error"]
        assert not fake.submitted
        pre = [t for t in job["timings"] if t["step"] == "preflight"][0]
        assert pre["ok"] == 0


def test_missing_node_fails_with_hint(env):
    app, _, _ = env(FakeComfy(missing_nodes={"ArtFlowCircularModel"}))
    with TestClient(app) as client:
        job = wait_status(client, client.post("/texture", json={"prompt": "x"}).json()["job_id"])
        assert job["status"] == "failed" and "-Mode Build" in job["error"]


# ---------------------------------------------------------------- /texture
def test_texture_job_derives_pbr(env):
    fake = FakeComfy()
    app, settings, _ = env(fake)
    with TestClient(app) as client:
        r = client.post("/texture", json={"prompt": "mossy cobblestone", "asset": "Cobble"})
        assert r.status_code == 202
        job = wait_status(client, r.json()["job_id"])
        assert job["status"] == "done", job["error"]
        names = {o["name"] for o in job["outputs"] if o["usage"] != "debug"}
        assert names == {"T_Cobble_D", "T_Cobble_N", "T_Cobble_ORM"}
        for o in job["outputs"]:
            assert (settings.exchange_dir / o["path"]).exists()
        pbr_row = [t for t in job["timings"] if t["step"] == "pbr_derive"][0]
        assert "seam_score=" in pbr_row["note"]


def test_texture_default_model_keeps_previous_behaviour(env):
    """不选模型：底模、步数、CFG、采样器、资产名都和加模型选择之前一样。"""
    fake = FakeComfy()
    app, _, _ = env(fake)
    with TestClient(app) as client:
        job = wait_status(client, client.post("/texture", json={"prompt": "x", "asset": "Cobble"}).json()["job_id"])
        assert job["status"] == "done" and job["asset"] == "Cobble"
        wf = fake.submitted[0]
        assert wf["1"]["inputs"]["ckpt_name"] == "sd_xl_base_1.0.safetensors"
        s = wf["8"]["inputs"]
        assert (s["steps"], s["cfg"], s["sampler_name"], s["scheduler"]) == (4, 6.5, "dpmpp_2m", "karras")


def test_texture_model_uses_its_own_sampling(env):
    fake = FakeComfy()
    fake.extra_ckpts = [DREAMSHAPER]
    app, _, _ = env(fake)
    with TestClient(app) as client:
        r = client.post("/texture", json={"prompt": "x", "asset": "Cobble", "model": "dreamshaper"})
        job = wait_status(client, r.json()["job_id"])
        assert job["status"] == "done", job["error"]
        assert {o["name"] for o in job["outputs"] if o["usage"] != "debug"} == {
            "T_Cobble_DreamShaper_D", "T_Cobble_DreamShaper_N", "T_Cobble_DreamShaper_ORM"}
        assert job["metadata"]["ArtFlow.Model"] == DREAMSHAPER
        wf = fake.submitted[0]
        assert wf["1"]["inputs"]["ckpt_name"] == DREAMSHAPER
        assert wf["8"]["inputs"]["steps"] == 8 and wf["8"]["inputs"]["cfg"] == 2.0
        assert wf["8"]["inputs"]["model"] == ["5", 0]            # 仍然走循环填充节点
        # 显式参数优先于模型推荐值
        r = client.post("/texture", json={"prompt": "x", "model": "dreamshaper", "steps": 12, "cfg": 3})
        wait_status(client, r.json()["job_id"])
        assert fake.submitted[1]["8"]["inputs"]["steps"] == 12 and fake.submitted[1]["8"]["inputs"]["cfg"] == 3
        r = client.post("/texture", json={"prompt": "x", "model": "nope"})
        assert r.status_code == 422 and "juggernaut" in r.text


def test_texture_compare_same_seed_every_model(env):
    fake = FakeComfy()
    app, _, _ = env(fake)
    with TestClient(app) as client:
        # 有底模没下载：整组都不提交
        r = client.post("/texture/compare", json={"prompt": "x"})
        assert r.status_code == 422 and "-Mode Models" in r.text and client.get("/jobs").json() == []
        fake.extra_ckpts = [DREAMSHAPER, JUGGERNAUT]
        assert all(m["installed"] for m in client.get("/texture/models").json()["models"])
        r = client.post("/texture/compare", json={"prompt": "mossy <b>stone</b>", "asset": "Cobble"})
        assert r.status_code == 202, r.text
        body = r.json()
        done = [wait_status(client, j["job_id"]) for j in body["jobs"]]
        assert [j["status"] for j in done] == ["done"] * 3
        assert {j["params"]["seed"] for j in done} == {body["seed"]}
        assert {w["1"]["inputs"]["ckpt_name"] for w in fake.submitted} == {
            MODELS["CheckpointLoaderSimple"], DREAMSHAPER, JUGGERNAUT}
        assert len({j["asset"] for j in done}) == 3
        data = client.get(f"/compare/{body['compare_id']}/data").json()
        assert [i["job_id"] for i in data["items"]] == [j["job_id"] for j in body["jobs"]]
        assert all(i["image_url"] and i["generate_s"] is not None for i in data["items"])
        assert client.get(f"/compare/{body['compare_id']}").status_code == 200
        assert client.get("/compare/cmp_nope").status_code == 404
        assert client.post("/texture/compare?models=juggernaut", json={"prompt": "x"}).status_code == 422


def test_tagged_asset_is_idempotent_and_bounded(tmp_path, workflows_dir):
    from app import texture_models as tm

    m = tm.resolve(make_settings(tmp_path, workflows_dir), "juggernaut")
    assert tm.tagged_asset(tm.tagged_asset("Cobble", m), m) == "Cobble_Juggernaut"
    assert len(tm.tagged_asset("A" * 40, m)) == 40


def test_flux_profile_falls_back_to_sdxl(env):
    fake = FakeComfy()
    app, settings, _ = env(fake, family="flux-fp8")
    with TestClient(app) as client:
        job = wait_status(client, client.post("/texture", json={"prompt": "x"}).json()["job_id"])
        assert job["status"] == "done" and job["workflow"] == "texture_sdxl.json"
        manifest = json.loads((settings.exchange_dir / "jobs" / job["job_id"] / "manifest.json").read_text("utf-8"))
        assert "回退" in manifest["metadata"]["ArtFlow.Note"]


# ---------------------------------------------------------------- 取消 / 回报 / 待导入
def test_cancel_running_job_interrupts_comfyui(env):
    fake = FakeComfy(hang=True)
    app, _, _ = env(fake)
    with TestClient(app) as client:
        job_id = client.post("/texture", json={"prompt": "x"}).json()["job_id"]
        wait_status(client, job_id, statuses=("running",))
        deadline = time.monotonic() + 5
        while not fake.submitted and time.monotonic() < deadline:
            time.sleep(0.02)
        assert client.post(f"/jobs/{job_id}/cancel").json()["status"] == "cancelling"
        job = wait_status(client, job_id)
        assert job["status"] == "cancelled" and fake.interrupted


def test_cancel_removes_own_pending_prompt_from_comfy_queue(env):
    """自己的 prompt 还在 ComfyUI 排队时取消：要从队列删掉，不能留着占 GPU。"""
    fake = FakeComfy(hang=True)
    fake.prompt_state = "pending"
    app, _, _ = env(fake)
    with TestClient(app) as client:
        job_id = client.post("/texture", json={"prompt": "x"}).json()["job_id"]
        wait_status(client, job_id, statuses=("running",))
        deadline = time.monotonic() + 5
        while not fake.submitted and time.monotonic() < deadline:
            time.sleep(0.02)
        client.post(f"/jobs/{job_id}/cancel")
        job = wait_status(client, job_id)
        assert job["status"] == "cancelled" and fake.deleted == ["p1"]


def test_ue_reports_and_pending_imports(env):
    app, _, store = env(FakeComfy())
    with TestClient(app) as client:
        job_id = client.post("/texture", json={"prompt": "x"}).json()["job_id"]
        wait_status(client, job_id)
        assert [j["job_id"] for j in client.get("/imports/pending").json()] == [job_id]
        t = {"step": "ue_import", "started_at": "2026-01-01T00:00:00+00:00",
             "ended_at": "2026-01-01T00:00:02+00:00", "duration_s": 2.0, "note": "3 assets"}
        assert client.post(f"/jobs/{job_id}/timings", json=[t]).status_code == 200
        assert client.post(f"/jobs/{job_id}/timings",
                           json=[{**t, "step": "comfyui_generate"}]).status_code == 422
        r = client.post(f"/jobs/{job_id}/imported", json={"assets": ["/Game/a"]})
        assert r.status_code == 200 and r.json()["imported_at"]
        assert client.post(f"/jobs/{job_id}/imported", json={"assets": []}).status_code == 200   # 幂等
        assert client.get("/imports/pending").json() == []
        job = client.get(f"/jobs/{job_id}").json()
        assert "ue_import" in [x["step"] for x in job["timings"]]
        assert job["total_server_s"] < sum(x["duration_s"] for x in job["timings"])


def test_restart_marks_running_failed_and_requeues(env, tmp_path, workflows_dir):
    from app.jobs import JobStore

    settings = make_settings(tmp_path, workflows_dir)
    js = JobStore(settings.db_path)
    js.create("texture_a", "texture", "A", {"prompt": "x", "seed": 1})
    js.update("texture_a", status="running")
    js.create("texture_b", "texture", "B", {"prompt": "y", "seed": 2})
    app, _, _ = env(FakeComfy())
    with TestClient(app) as client:
        assert client.get("/jobs/texture_a").json()["status"] == "failed"
        assert wait_status(client, "texture_b")["status"] == "done"


# ---------------------------------------------------------------- PBR
def test_normal_map_direction_directx():
    # 高度沿 x 递增的斜坡：法线应朝 -x（R < 0.5）；沿 y（向下）递增：DirectX 下 G < 0.5
    h = np.tile(np.linspace(0, 1, 64), (64, 1))
    n = pbr.normal_from_height(h, 1.0)
    assert n[32, 32, 0] < 0.5 and abs(n[32, 32, 1] - 0.5) < 1e-6 and n[32, 32, 2] > 0.5
    n2 = pbr.normal_from_height(h.T.copy(), 1.0)
    assert n2[32, 32, 1] < 0.5


def test_seam_score_detects_seams():
    tile = pbr.load_rgb(png(128, 128, tileable=True))
    assert pbr.seam_score(tile) < 1.5
    ramp = np.tile(np.linspace(0, 1, 128), (128, 1))
    seamy = np.stack([ramp] * 3, -1)
    assert pbr.seam_score(seamy) > 10


def test_derive_outputs_are_tileable():
    out = pbr.derive(png(128, 128, tileable=True))
    for key in ("normal", "orm"):
        img = pbr.load_rgb(out[key])
        assert img.shape == (128, 128, 3)
        assert pbr.seam_score(img) < 2.0
    orm = pbr.load_rgb(out["orm"])
    assert orm[..., 2].max() == 0.0                          # 金属度 0
    assert 0.3 <= orm[..., 0].min() and orm[..., 0].max() <= 1.0


def test_placeholder_is_deterministic():
    assert refs.placeholder_png() == refs.placeholder_png()
    assert refs.resolve(Path("/nonexistent"), None)[0] == refs.PLACEHOLDER
    assert refs.resolve(Path("/nonexistent"), "none") == (None, None)


def test_autolevel_depth_stretches_object_only():
    arr = np.zeros((32, 32), dtype=np.uint8)
    arr[8:24, 8:24] = np.linspace(100, 180, 16, dtype=np.uint8)[None, :]
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format="PNG")
    out, note = pbr.autolevel_depth(buf.getvalue())
    img = np.asarray(Image.open(io.BytesIO(out)).convert("L"))
    assert img[0, 0] == 0 and img[8:24, 8:24].max() == 255 and img[8:24, 8:24].min() == 51
    assert "→" in note
