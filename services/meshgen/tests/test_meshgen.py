"""meshgen 单元测试：用 fake 后端跑通接口，不需要 GPU / 模型（容器内：pytest）。"""

from __future__ import annotations

import io
import json
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

from app.background import flood_mask, remove_background
from app.generator import FakeGenerator
from app.server import create_app


def concept_png(bg=(255, 255, 255), hole=False) -> bytes:
    img = Image.new("RGB", (256, 256), bg)
    d = ImageDraw.Draw(img)
    d.rectangle((60, 40, 196, 220), fill=(120, 80, 40))
    if hole:
        d.rectangle((100, 90, 156, 150), fill=bg)       # 与外部不连通的「封闭孔」
    d.rectangle((70, 50, 90, 70), fill=(255, 255, 255))  # 物体内部的白色高光，不能被抠掉
    buf = io.BytesIO()
    img.save(buf, "PNG")
    return buf.getvalue()


def test_flood_keeps_inner_white():
    rgb = np.asarray(Image.open(io.BytesIO(concept_png())))
    fg = flood_mask(rgb)
    assert fg[60, 80]          # 内部高光仍是前景
    assert not fg[5, 5]        # 角落是背景
    assert 0.3 < fg.mean() < 0.5


def test_remove_background_auto_uses_flood_for_white_bg():
    rgba, method = remove_background(Image.open(io.BytesIO(concept_png())), "auto")
    assert method == "flood" and rgba.mode == "RGBA"


def test_remove_background_keeps_existing_alpha():
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    img.paste((200, 0, 0, 255), (16, 16, 48, 48))
    _, method = remove_background(img, "auto")
    assert method == "alpha"


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("MESHGEN_API_TOKEN", "secret")
    with TestClient(create_app(FakeGenerator(), tmp_path)) as c:
        yield c


def wait_done(client, tid, headers):
    for _ in range(100):
        t = client.get(f"/v1/tasks/{tid}", headers=headers).json()
        if t["status"] not in ("queued", "running"):
            return t
        time.sleep(0.05)
    raise AssertionError("任务超时")


def test_generate_roundtrip_with_token(client):
    h = {"Authorization": "Bearer secret"}
    assert client.get("/health").json()["auth_required"] is True
    r = client.post("/v1/generate", files={"image": ("c.png", concept_png(), "image/png")},
                    data={"params": json.dumps({"seed": 1})})
    assert r.status_code == 401
    r = client.post("/v1/generate", headers=h, files={"image": ("c.png", concept_png(), "image/png")},
                    data={"params": json.dumps({"seed": 1})})
    assert r.status_code == 202
    t = wait_done(client, r.json()["task_id"], h)
    assert t["status"] == "done", t
    assert t["stats"]["fake"] is True and t["stats"]["faces"] > 0
    glb = client.get(f"/v1/tasks/{t['task_id']}/mesh.glb", headers=h)
    assert glb.status_code == 200 and glb.content[:4] == b"glTF"


def test_rejects_bad_params(client):
    h = {"Authorization": "Bearer secret"}
    r = client.post("/v1/generate", headers=h, files={"image": ("c.png", concept_png(), "image/png")},
                    data={"params": json.dumps({"bg_mode": "magic"})})
    assert r.status_code == 422
    r = client.post("/v1/generate", headers=h, files={"image": ("c.png", b"notanimage", "image/png")})
    assert r.status_code == 422
