"""P7 测试：基准集解析、单次尝试的判定、结果汇总、manual_fix.csv 合并，以及 /concept_txt?internal=1 不进待导入队列。"""

from __future__ import annotations

from pathlib import Path

import httpx
from fastapi.testclient import TestClient

from app import bench
from app.comfy import ComfyClient
from app.main import create_app
from app.timings import TimingStore
from tests.test_p2 import FakeComfy, make_settings, wait_status, workflows_dir  # noqa: F401



def test_props_set_is_valid():
    here = Path(__file__).resolve()
    candidates = [Path("/benchmarks/props_20.yaml")]
    if len(here.parents) > 3:   # 在仓库里直接跑（不在容器里）
        candidates.append(here.parents[3] / "benchmarks" / "props_20.yaml")
    for path in candidates:
        if path.is_file():
            data = bench.load_set(path)
            break
    else:
        import pytest
        pytest.skip("找不到 props_20.yaml（容器里没挂 /benchmarks）")
    props = data["props"]
    assert len(props) == 20
    tiers = {t: sum(p["tier"] == t for p in props) for t in ("simple", "medium", "complex")}
    assert all(n >= 5 for n in tiers.values()), tiers
    assert len(bench.select(data, tier="complex")) == tiers["complex"]
    assert [p["id"] for p in bench.select(data, only="s01,c01")] == ["s01", "c01"]
    p = props[0]
    cp = bench.concept_params(data, p, 7)
    assert cp["style_ref"] == "none" and not cp["add_prop_hint"] and cp["prompt"].endswith("no cast shadow")
    mp = bench.mesh_params(data, next(x for x in props if x.get("max_hulls")), 7, "c1")
    assert mp["collision"] == "decomp" and "max_hulls" in mp and mp["source_job"] == "c1"


def test_judge():
    assert bench.judge(None, {}, 0.4) == (False, "概念图失败")
    assert not bench.judge({"status": "failed", "error": "OOM"}, {}, 0.4)[0]
    assert not bench.judge({"status": "done"}, {"iou": 0.3}, 0.4)[0]
    assert bench.judge({"status": "done"}, {"iou": 0.43}, 0.4) == (True, "")
    assert bench.judge({"status": "done"}, {}, 0.4)[0]       # 没有 IoU（没烘焙）不卡


def test_summarize_counts_failed_attempts():
    prop = {"id": "s01", "tier": "simple", "asset": "Crate", "target_tris": 2500}
    a1 = {"ok": False, "seed": 7, "concept_job": "c1", "mesh_job": "m1", "wall_s": 100.0,
          "concept_steps": {"queue_wait": 9.0, "comfyui_generate": 30.0},
          "mesh_steps": {"meshgen_generate": 50.0}}
    a2 = {"ok": True, "seed": 1007, "concept_job": "c2", "mesh_job": "m2", "wall_s": 90.0, "quality": {"iou": 0.8},
          "concept_steps": {"comfyui_generate": 31.0}, "mesh_steps": {"meshgen_generate": 40.0, "blender_process": 15.0}}
    row = bench.summarize_prop(prop, [a1, a2])
    assert row["ok"] and row["retries"] == 1 and not row["first_pass"]
    assert row["server_s"] == 166.0                      # 不含 queue_wait
    assert row["server_steps_s"]["comfyui_generate"] == 61.0
    assert row["mesh_job"] == "m2" and row["wall_s"] == 190.0


def test_merge_manual_fix_keeps_author_input():
    props = [{"id": "s01", "tier": "simple", "asset": "Crate", "mesh_job": "m9", "ue": {"mesh": "/Game/x/SM_Crate"}},
             {"id": "s02", "tier": "simple", "asset": "Barrel", "mesh_job": "m2"}]
    old = [{"prop_id": "s01", "mesh_job": "m1", "manual_fix_min": "12", "usable": "y", "fixed_what": "补背面"}]
    out = bench.merge_manual_fix(old, props)
    assert out[0]["manual_fix_min"] == "12" and out[0]["fixed_what"] == "补背面"
    assert out[0]["mesh_job"] == "m9" and out[0]["ue_mesh"] == "/Game/x/SM_Crate"
    assert out[1]["manual_fix_min"] == "" and list(out[1]) == bench.MANUAL_FIX_COLUMNS


def test_concept_txt_internal_not_pending(tmp_path, workflows_dir):
    settings = make_settings(tmp_path, workflows_dir)
    store = TimingStore(settings.db_path, settings.machine, settings.gpu_name, settings.profile)
    fake = FakeComfy()
    app = create_app(settings, ComfyClient(settings.comfyui_url, transport=httpx.MockTransport(fake.handler)), store)
    with TestClient(app) as client:
        body = {"prompt": "a wooden barrel", "asset": "Barrel", "seed": 7, "style_ref": "none", "add_prop_hint": False}
        internal = client.post("/concept_txt", params={"internal": "1"}, json=body).json()
        normal = client.post("/concept_txt", json=body).json()
        wait_status(client, internal["job_id"])
        wait_status(client, normal["job_id"])
        pending = {j["job_id"] for j in client.get("/imports/pending").json()}
        assert internal["job_id"] not in pending and normal["job_id"] in pending
        assert client.post(f"/imports/{internal['job_id']}/claim", json={"client": "t"}).status_code == 409
        steps = {t["step"] for t in client.get(f"/jobs/{internal['job_id']}").json()["timings"]}
        assert "comfyui_generate" in steps


def test_carry_over_keeps_unselected_failures():
    rows = [{"id": "s01", "ok": True}, {"id": "c01", "ok": False}, {"id": "m03", "ok": True}]
    # 只重跑 m03：c01 的失败记录必须保留（回归：第一版把它丢了）
    kept, skip = bench.carry_over(rows, selected={"m03"}, rerun={"m03"})
    assert [r["id"] for r in kept] == ["s01", "c01"] and skip == set()
    # 普通续跑（全选、不 rerun）：成功的跳过，失败的去掉旧行重跑
    kept, skip = bench.carry_over(rows, selected={"s01", "c01", "m03"}, rerun=set())
    assert [r["id"] for r in kept] == ["s01", "m03"] and skip == {"s01", "m03"}
