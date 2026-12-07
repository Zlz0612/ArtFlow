"""orchestrator 单元测试：用 httpx.MockTransport 模拟 ComfyUI，不需要 GPU。"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.comfy import ComfyClient
from app.config import Settings
from app.main import build_smoke_workflow, create_app
from app.timings import TimingStore

REPO_WORKFLOWS = Path(__file__).resolve().parents[2] / "comfyui" / "workflows"
PNG_BYTES = b"\x89PNG\r\n\x1a\nfake"


def make_settings(tmp_path: Path, workflows_dir: Path) -> Settings:
    return Settings(
        comfyui_url="http://comfy.test", db_path=tmp_path / "t.db",
        exchange_dir=tmp_path / "exchange", workflows_dir=workflows_dir,
        machine="test", gpu_name="FakeGPU", gpu_vram_mb=8192, profile="low",
        smoke_ckpt="sd_xl_base_1.0.safetensors", smoke_width=512, smoke_height=512,
        smoke_steps=4, smoke_timeout_s=5,
    )


@pytest.fixture
def workflows_dir(tmp_path: Path) -> Path:
    # 容器里 /workflows 是挂载进来的；本地跑测试时用仓库里的文件
    src = Path("/workflows") if Path("/workflows/smoke_txt2img.json").exists() else REPO_WORKFLOWS
    return src


class FakeComfy:
    """记录收到的请求，按路径返回固定响应。"""

    def __init__(self, ckpts: list[str], fail_exec: bool = False) -> None:
        self.ckpts, self.fail_exec = ckpts, fail_exec
        self.submitted: dict | None = None
        self.freed = False

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/system_stats":
            return httpx.Response(200, json={
                "system": {"comfyui_version": "0.9.2"},
                "devices": [{"name": "cuda:0 FakeGPU", "vram_total": 8 * 1024**3,
                             "vram_free": 2 * 1024**3}]})
        if path == "/object_info/CheckpointLoaderSimple":
            return httpx.Response(200, json={"CheckpointLoaderSimple": {"input": {"required": {
                "ckpt_name": ["COMBO", {"options": self.ckpts}]}}}})
        if path == "/prompt":
            self.submitted = json.loads(request.content)["prompt"]
            return httpx.Response(200, json={"prompt_id": "p1", "node_errors": {}})
        if path == "/history/p1":
            status = {"status_str": "error" if self.fail_exec else "success", "completed": True,
                      "messages": []}
            return httpx.Response(200, json={"p1": {"status": status, "outputs": {
                "9": {"images": [{"filename": "a.png", "subfolder": "", "type": "output"}]}}}})
        if path == "/view":
            return httpx.Response(200, content=PNG_BYTES)
        if path == "/free":
            self.freed = True
            return httpx.Response(200)
        return httpx.Response(404)


def make_client(tmp_path, workflows_dir, fake: FakeComfy | None, down: bool = False):
    settings = make_settings(tmp_path, workflows_dir)

    def refuse(_req):
        raise httpx.ConnectError("refused")

    transport = httpx.MockTransport(refuse if down else fake.handler)
    store = TimingStore(settings.db_path, settings.machine, settings.gpu_name, settings.profile)
    app = create_app(settings, ComfyClient(settings.comfyui_url, transport=transport), store)
    return TestClient(app), settings, store


def test_health_reports_comfyui(tmp_path, workflows_dir):
    client, _, _ = make_client(tmp_path, workflows_dir, FakeComfy(["x.safetensors"]))
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["comfyui"]["ok"] is True
    assert body["comfyui"]["vram_total_mb"] == 8192
    assert body["profile"] == "low"


def test_health_when_comfyui_down(tmp_path, workflows_dir):
    client, _, _ = make_client(tmp_path, workflows_dir, None, down=True)
    body = client.get("/health").json()
    assert body["status"] == "ok"            # orchestrator 自己活着
    assert body["comfyui"]["ok"] is False
    assert "ConnectError" in body["comfyui"]["error"]


def test_smoke_writes_image_and_timing(tmp_path, workflows_dir):
    fake = FakeComfy(["sd_xl_base_1.0.safetensors"])
    client, settings, store = make_client(tmp_path, workflows_dir, fake)
    r = client.post("/smoke/comfyui", json={"prompt": "a barrel", "seed": 7})
    assert r.status_code == 200, r.text
    body = r.json()
    png = settings.exchange_dir / body["image"]
    assert png.read_bytes() == PNG_BYTES
    assert (png.with_suffix(".json")).exists()
    # 档位参数确实写进了工作流
    assert fake.submitted["5"]["inputs"]["width"] == 512
    assert fake.submitted["3"]["inputs"]["seed"] == 7
    assert fake.submitted["6"]["inputs"]["text"] == "a barrel"
    assert fake.freed
    rows = store.list(body["job_id"])
    assert len(rows) == 1 and rows[0]["ok"] == 1 and rows[0]["gpu"] == "FakeGPU"


def test_smoke_missing_model_gives_hint(tmp_path, workflows_dir):
    client, _, store = make_client(tmp_path, workflows_dir, FakeComfy([]))
    r = client.post("/smoke/comfyui")
    assert r.status_code == 409
    assert "-Mode Models" in r.json()["detail"]
    assert store.list()[0]["ok"] == 0


def test_smoke_exec_error_recorded(tmp_path, workflows_dir):
    fake = FakeComfy(["sd_xl_base_1.0.safetensors"], fail_exec=True)
    client, _, store = make_client(tmp_path, workflows_dir, fake)
    r = client.post("/smoke/comfyui")
    assert r.status_code == 502
    row = store.list()[0]
    assert row["ok"] == 0 and "ComfyError" in row["note"]
    assert fake.freed


def test_build_smoke_workflow_does_not_mutate_template(tmp_path, workflows_dir):
    template = json.loads((workflows_dir / "smoke_txt2img.json").read_text("utf-8"))
    before = json.dumps(template, sort_keys=True)
    build_smoke_workflow(template, make_settings(tmp_path, workflows_dir), "x", 1)
    assert json.dumps(template, sort_keys=True) == before
