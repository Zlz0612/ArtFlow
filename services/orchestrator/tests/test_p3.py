"""P3 图生 3D：用假的 meshgen / blender（httpx.MockTransport）跑通 orchestrator 的任务流程。

真实的 Hunyuan3D / Blender 由 Run-ArtFlow.ps1 -Mode Smoke 在容器里验证；这里验证编排逻辑：
参数校验、source_job 引用、步骤耗时、法线翻转、ORM 打包、manifest、失败信息、鉴权提示。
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

from app import mesh as meshlib
from app.comfy import ComfyClient
from app.main import create_app
from app.timings import TimingStore
from tests.test_p2 import FakeComfy, make_settings, png, wait_status, workflows_dir  # noqa: F401  复用 P2 的假 ComfyUI


def solid_png(color, size=64, mode="RGB") -> bytes:
    buf = io.BytesIO()
    Image.new(mode, (size, size), color).save(buf, "PNG")
    return buf.getvalue()


class FakeMeshgen:
    def __init__(self, fail: str | None = None, status_code: int = 200) -> None:
        self.fail, self.status_code = fail, status_code
        self.submitted: list[dict] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        if self.status_code != 200:
            return httpx.Response(self.status_code, text="unauthorized")
        path = req.url.path
        if path == "/health":
            return httpx.Response(200, json={"backend": "fake-primitive", "fake": True, "offload": "none"})
        if path == "/v1/generate":
            body = req.read().decode("latin-1")
            self.submitted.append({"has_image": "concept.png" in body})
            return httpx.Response(202, json={"task_id": "mg_1", "status": "queued"})
        if path == "/v1/tasks/mg_1":
            if self.fail:
                return httpx.Response(200, json={"status": "failed", "error": self.fail})
            return httpx.Response(200, json={"status": "done", "stats": {
                "backend": "fake-primitive", "faces": 1000, "generate_s": 1.0, "load_s": 0.0,
                "peak_allocated_mb": 100, "peak_reserved_mb": 120, "bg_method": "flood"}})
        if path == "/v1/tasks/mg_1/mesh.glb":
            return httpx.Response(200, content=b"glTF-fake")
        if path == "/v1/tasks/mg_1/input.png":
            return httpx.Response(200, content=solid_png((10, 20, 30, 255), mode="RGBA"))
        return httpx.Response(404)


class FakeBlender:
    """收到任务后直接把「Blender 产物」写进共享工作目录。"""

    def __init__(self, work: Path) -> None:
        self.work = work
        self.requests: list[dict] = []

    def handler(self, req: httpx.Request) -> httpx.Response:
        path = req.url.path
        if path == "/health":
            return httpx.Response(200, json={"blender": "Blender 4.2.9", "coacd": True})
        if path == "/v1/process":
            r = json.loads(req.read())
            self.requests.append(r)
            out = self.work / r["job_dir"] / "blender"
            out.mkdir(parents=True, exist_ok=True)
            name = r["name"]
            (out / f"{name}.fbx").write_bytes(b"FBX")
            (out / f"{name}_LOD1.fbx").write_bytes(b"FBX1")
            (out / "bake_basecolor.png").write_bytes(solid_png((200, 100, 50), 32))
            # OpenGL 法线：G=200（偏 +Y）
            (out / "bake_normal_gl.png").write_bytes(solid_png((128, 200, 255), 64))
            (out / "bake_ao.png").write_bytes(solid_png((180, 180, 180), 64))
            report = {"ok": True, "steps": [{"step": "decimate", "duration_s": 0.1, "tris": 5000},
                                            {"step": "uv", "duration_s": 0.1, "uv_overlap": 0.0}],
                      "bake": {"basecolor_source": "concept_projection",
                               "files": {"basecolor": "bake_basecolor.png", "normal": "bake_normal_gl.png",
                                         "ao": "bake_ao.png"}},
                      "lods": [{"lod": 1, "ratio": 0.5, "tris": 2500, "file": f"{name}_LOD1.fbx"}],
                      "final": {"tris": 5000, "uv_overlap": 0.0}, "warnings": []}
            (out / "report.json").write_text(json.dumps(report))
            self.report = report
            return httpx.Response(202, json={"task_id": "bl_1"})
        if path == "/v1/tasks/bl_1":
            return httpx.Response(200, json={"status": "done", "report": self.report})
        return httpx.Response(404)


@pytest.fixture
def p3(tmp_path, workflows_dir):
    def _make(meshgen: FakeMeshgen | None = None):
        settings = make_settings(tmp_path, workflows_dir)
        object.__setattr__(settings, "work_dir", tmp_path / "work")
        store = TimingStore(settings.db_path, settings.machine, settings.gpu_name, settings.profile)
        mg = meshgen or FakeMeshgen()
        bl = FakeBlender(settings.work_dir)
        app = create_app(settings, ComfyClient(settings.comfyui_url,
                                               transport=httpx.MockTransport(FakeComfy().handler)), store,
                         meshlib.MeshgenClient("http://mg.test", transport=httpx.MockTransport(mg.handler)),
                         meshlib.BlenderClient("http://bl.test", transport=httpx.MockTransport(bl.handler)))
        return app, settings, mg, bl
    return _make


def post_mesh(client, params: dict, image: bytes | None = None):
    files = {"image": ("c.png", image, "image/png")} if image else None
    return client.post("/mesh", data={"params": json.dumps(params)}, files=files)


def test_normal_gl_to_dx_flips_green_only():
    out = Image.open(io.BytesIO(meshlib.normal_gl_to_dx(solid_png((128, 200, 255))))).getpixel((0, 0))
    assert out == (128, 55, 255)


def test_pack_orm_channels():
    orm = Image.open(io.BytesIO(meshlib.pack_orm(solid_png((100, 100, 100)), 16, 0.5, 1.0)))
    assert orm.size == (16, 16) and orm.getpixel((3, 3)) == (100, 128, 255)


def test_black_ratio():
    img = Image.new("RGB", (4, 4), (200, 180, 160))
    img.paste((0, 0, 0), (0, 0, 2, 4))
    buf = io.BytesIO()
    img.save(buf, "PNG")
    assert meshlib.black_ratio(buf.getvalue()) == 0.5


def test_mesh_job_end_to_end(p3):
    app, settings, mg, bl = p3()
    with TestClient(app) as c:
        r = post_mesh(c, {"asset": "Crate 01", "target_tris": 3000, "collision": "decomp"},
                      solid_png((255, 255, 255)))
        assert r.status_code == 202, r.text
        job = wait_status(c, r.json()["job_id"])
        assert job["status"] == "done", job.get("error")
        steps = [t["step"] for t in job["timings"]]
        for s in ("queue_wait", "preflight", "meshgen_generate", "meshgen_download", "blender_process",
                  "texture_pack", "write_exchange"):
            assert s in steps
        assert "fake 测试后端" in next(t["note"] for t in job["timings"] if t["step"] == "preflight")
        req = bl.requests[0]
        assert req["name"] == "SM_Crate_01" and req["params"]["collision"] == "decomp"
        assert req["params"]["target_tris"] == 3000 and req["params"]["lods"] == "0.5,0.25"
        roles = {o["role"]: o for o in job["outputs"]}
        assert roles["mesh"]["file"] == "SM_Crate_01.fbx" and roles["lod"]["lod"] == 1
        out_dir = settings.exchange_dir / "jobs" / job["job_id"]
        n = Image.open(out_dir / "T_Crate_01_N.png").getpixel((0, 0))
        assert n[1] == 55                                     # 已转成 DirectX
        orm = Image.open(out_dir / "T_Crate_01_ORM.png")
        assert orm.size == (1024, 1024) and orm.getpixel((0, 0)) == (180, 153, 0)
        manifest = json.loads((out_dir / "manifest.json").read_text("utf-8"))
        assert manifest["kind"] == "mesh" and manifest["mesh"]["normal_convention"] == "directx"
        meta = manifest["metadata"]
        assert meta["ArtFlow.NormalConvention"] == "directx" and meta["ArtFlow.JobId"] == job["job_id"]
        assert meta["ArtFlow.Workflow"].startswith("image_to_3d:")


def test_mesh_from_source_job(p3):
    app, settings, mg, bl = p3()
    with TestClient(app) as c:
        files = {"depth": ("d.png", png(), "image/png"), "lineart": ("l.png", png(seed=1), "image/png")}
        r = c.post("/concept", data={"params": json.dumps({"prompt": "wooden crate", "asset": "Crate",
                                                           "style_ref": "none"})}, files=files)
        concept = wait_status(c, r.json()["job_id"])
        assert concept["status"] == "done", concept.get("error")
        r = post_mesh(c, {"asset": "Crate", "source_job": concept["job_id"]})
        assert r.status_code == 202, r.text
        job = wait_status(c, r.json()["job_id"])
        assert job["status"] == "done", job.get("error")
        assert job["params"]["prompt"] == "wooden crate"


def test_mesh_rejects_bad_params(p3):
    app, *_ = p3()
    with TestClient(app) as c:
        assert post_mesh(c, {"asset": "X"}).status_code == 422                       # 没图也没 source_job
        assert post_mesh(c, {"lods": [0.25, 0.5]}, solid_png(0)).status_code == 422  # LOD 比例要递减
        assert post_mesh(c, {"texture_size": 1000}, solid_png(0)).status_code == 422
        assert post_mesh(c, {"collision": "sphere"}, solid_png(0)).status_code == 422
        assert post_mesh(c, {"source_job": "nope"}).status_code == 422


def test_meshgen_failure_surfaces_error(p3):
    app, *_ = p3(FakeMeshgen(fail="RuntimeError: CUDA out of memory（显存不足）"))
    with TestClient(app) as c:
        job = wait_status(c, post_mesh(c, {}, solid_png(0)).json()["job_id"])
        assert job["status"] == "failed" and "显存不足" in job["error"]
        assert any(t["step"] == "meshgen_generate" and not t["ok"] for t in job["timings"])


def test_meshgen_401_gives_token_hint(p3):
    app, *_ = p3(FakeMeshgen(status_code=401))
    with TestClient(app) as c:
        job = wait_status(c, post_mesh(c, {}, solid_png(0)).json()["job_id"])
        assert job["status"] == "failed" and "MESHGEN_API_TOKEN" in job["error"]
        h = c.get("/health").json()
        assert h["mesh"]["meshgen"]["ok"] is False and h["mesh"]["blender"]["ok"] is True
