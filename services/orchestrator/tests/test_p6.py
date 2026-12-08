"""P6 测试：批量出图的幂等提交、审核状态流转、待导入队列、领取租约、导入回报、单张重跑。
用 P2 的假 ComfyUI，不需要 GPU。"""

from __future__ import annotations

import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient

from app import batch as batchlib
from app.comfy import ComfyClient
from app.jobs import MAX_IMPORT_ATTEMPTS, JobStore
from app.main import create_app
from app.timings import TimingStore
from app.workflows import (X_IPA, X_SAMPLER, ConceptTxtParams, build_concept_txt, load_template,
                           required_models)
from tests.test_p2 import FakeComfy, make_settings, wait_status, workflows_dir  # noqa: F401

ITEMS = [
    {"name": "Tankard", "name_zh": "木酒杯", "prompt": "wooden beer tankard with iron hoops and a handle", "size": "small"},
    {"name": "AleBarrel", "name_zh": "酒桶", "prompt": "oak ale barrel lying on a wooden cradle, brass tap", "size": "large"},
    {"name": "Candle", "name_zh": "蜡烛台", "prompt": "iron candle holder with dripping wax candles", "size": "small"},
]


@pytest.fixture
def app_env(tmp_path, workflows_dir):
    settings = make_settings(tmp_path, workflows_dir)
    store = TimingStore(settings.db_path, settings.machine, settings.gpu_name, settings.profile)
    fake = FakeComfy()
    app = create_app(settings, ComfyClient(settings.comfyui_url, transport=httpx.MockTransport(fake.handler)), store)
    return app, settings, store, fake


def wait_batch_done(client, batch_id, timeout=15.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        b = client.get(f"/batch/{batch_id}").json()
        if b["counts"]["queued"] == 0 and b["counts"]["running"] == 0:
            return b
        time.sleep(0.05)
    raise AssertionError(f"批次没有在 {timeout}s 内出完：{b['counts']}")


def submit(client, **kw):
    body = {"requirement": "需要 3 个中世纪酒馆道具", "style": "medieval fantasy, hand painted",
            "items": ITEMS, "seed": 100, **kw}
    return client.post("/batch/concepts", json=body)


# ---------------------------------------------------------------- 工作流模板
def test_concept_txt_template(tmp_path, workflows_dir):
    s = make_settings(tmp_path, workflows_dir)
    t = load_template(s, "concept_txt_sdxl.json")
    p = ConceptTxtParams(prompt="wooden tankard", asset="Tankard")
    wf = build_concept_txt(t, s, p, 3, "x/style.png", "job_t")
    assert wf[X_SAMPLER]["inputs"]["model"] == [X_IPA, 0]
    assert wf["2"]["inputs"]["text"].startswith("game prop concept art") and "wooden tankard" in wf["2"]["inputs"]["text"]
    assert wf["43"]["inputs"]["filename_prefix"] == "artflow/job_t/concept"
    for node in wf.values():
        for v in node["inputs"].values():
            if isinstance(v, list) and len(v) == 2 and isinstance(v[0], str):
                assert v[0] in wf, v
    plain = build_concept_txt(t, s, p, 3, None, "job_t")
    assert X_IPA not in plain and plain[X_SAMPLER]["inputs"]["model"] == ["1", 0]
    assert {m[0] for m in required_models(plain)} == {"CheckpointLoaderSimple"}


# ---------------------------------------------------------------- 请求校验
def test_batch_request_validation():
    with pytest.raises(ValueError):
        batchlib.BatchRequest(items=[{**ITEMS[0], "name": "tankard mug"}])       # 不是 PascalCase
    with pytest.raises(ValueError):
        batchlib.BatchRequest(items=[ITEMS[0], {**ITEMS[1], "name": "TanKard"}])  # 重名（忽略大小写）
    r = batchlib.BatchRequest(items=ITEMS)
    assert r.digest() == batchlib.BatchRequest(items=ITEMS, source="dify", llm={"model": "x"}).digest()
    assert batchlib.normalize_batch_id("1f0e-77aa-bb", "d") == "batch_1f0e77aabb"
    assert batchlib.normalize_batch_id(None, "abcdef0123456789") == "batch_abcdef012345"


def test_batch_rejects_bad_payload_422(app_env):
    app, *_ = app_env
    with TestClient(app) as client:
        r = client.post("/batch/concepts", json={"items": [{"name": "x", "prompt": "short"}]})
        assert r.status_code == 422


# ---------------------------------------------------------------- 提交 + 幂等
def test_batch_submit_idempotent(app_env):
    app, settings, store, fake = app_env
    with TestClient(app) as client:
        r = submit(client, batch_id="run-1234", variants=2,
                   llm={"model": "deepseek-chat", "attempts": 2, "duration_s": 4.2})
        assert r.status_code == 202, r.text
        b = r.json()
        assert b["batch_id"] == "batch_run1234" and b["created"] and len(b["new_jobs"]) == 6
        assert b["new_jobs"][0] == "batch_run1234_01a" and b["new_jobs"][1] == "batch_run1234_01b"
        assert b["review_url"] == f"{settings.public_url}/review/batch_run1234"

        # 重复提交（Dify 的 HTTP 节点重试）：不新建任何任务
        r2 = submit(client, batch_id="run-1234", variants=2)
        assert r2.status_code == 200 and r2.json()["deduplicated"] and not r2.json()["created"]
        # 同一个 batch_id、不同内容 → 409
        r3 = submit(client, batch_id="run-1234", variants=1)
        assert r3.status_code == 409

        done = wait_batch_done(client, "batch_run1234")
        assert done["counts"]["done"] == 6 and done["counts"]["pending_review"] == 6
        assert len(fake.submitted) == 6                       # 只出了 6 张，没有重复出图
        # 变体资产名带后缀，风格词接在 prompt 后面，seed 确定
        it = {x["job_id"]: x for x in done["items"]}
        assert it["batch_run1234_02b"]["asset"] == "AleBarrel_B"
        assert it["batch_run1234_01a"]["prompt"].endswith("medieval fantasy, hand painted")
        assert it["batch_run1234_01a"]["seed"] == 100
        # LLM 耗时记在批次上
        llm = [t for t in store.list("batch_run1234") if t["step"] == "llm_decompose"]
        assert llm and llm[0]["retries"] == 1 and llm[0]["duration_s"] == pytest.approx(4.2)


def test_batch_without_id_dedups_by_content(app_env):
    app, *_ = app_env
    with TestClient(app) as client:
        a = submit(client).json()
        b = submit(client, source="dify").json()
        assert a["batch_id"] == b["batch_id"] and b["deduplicated"]


def test_metadata_and_manifest(app_env):
    app, settings, *_ = app_env
    with TestClient(app) as client:
        bid = submit(client, batch_id="meta").json()["batch_id"]
        wait_batch_done(client, bid)
        job = client.get(f"/jobs/{bid}_01a").json()
        assert job["outputs"][0]["name"] == "T_Tankard_Concept_D"
        m = job["metadata"]
        assert m["ArtFlow.BatchId"] == bid and m["ArtFlow.Item"] == "Tankard"
        assert m["ArtFlow.Requirement"].startswith("需要 3 个") and m["ArtFlow.ItemNote"] == "木酒杯"
        assert m["ArtFlow.Workflow"] == "concept_txt_sdxl.json"
        assert client.get(f"/jobs/{bid}_01a/thumb").headers["content-type"] == "image/jpeg"
        page = client.get(f"/review/{bid}")
        assert page.status_code == 200 and bid in page.text
        assert client.get("/review/batch_nope").status_code == 404
        assert client.get("/review/..%2Fx").status_code == 404


# ---------------------------------------------------------------- 审核 → 待导入
def test_review_gates_pending_imports(app_env):
    app, settings, store, fake = app_env
    with TestClient(app) as client:
        bid = submit(client, batch_id="rv").json()["batch_id"]
        wait_batch_done(client, bid)
        # 没审核前：两种 pending 都看不到批次任务
        assert client.get("/imports/pending?source=review").json() == []
        assert all(j.get("batch_id") != bid for j in client.get("/imports/pending").json())

        r = client.post(f"/batch/{bid}/review", json={"approve": [f"{bid}_01a", f"{bid}_02a"],
                                                      "reject": [f"{bid}_03a"], "note": "太现代"})
        assert all(x["ok"] for x in r.json()["results"])
        pend = client.get("/imports/pending?source=review").json()
        assert {j["job_id"] for j in pend} == {f"{bid}_01a", f"{bid}_02a"}
        assert any(t["step"] == "review_wait" for t in store.list(f"{bid}_01a"))
        b = client.get(f"/batch/{bid}").json()
        assert b["counts"]["approved"] == 2 and b["counts"]["rejected"] == 1
        assert next(x for x in b["items"] if x["job_id"] == f"{bid}_03a")["review_note"] == "太现代"
        # 不属于该批次的 id
        bad = client.post(f"/batch/{bid}/review", json={"approve": ["concept_x"]}).json()["results"][0]
        assert not bad["ok"]


def test_reject_with_redraw_requeues_same_job_id(app_env):
    app, settings, store, fake = app_env
    with TestClient(app) as client:
        bid = submit(client, batch_id="rd").json()["batch_id"]
        wait_batch_done(client, bid)
        old_seed = client.get(f"/jobs/{bid}_01a").json()["params"]["seed"]
        client.post(f"/batch/{bid}/review", json={"reject": [f"{bid}_01a"], "redraw": True, "note": "换个造型"})
        job = wait_status(client, f"{bid}_01a")
        assert job["status"] == "done" and job["review"] == "pending"
        assert job["params"]["seed"] != old_seed and job["params"]["redraws"] == 1
        assert len(fake.submitted) == 4


# ---------------------------------------------------------------- 领取 + 回报
def test_claim_lease_and_report(app_env):
    app, settings, store, fake = app_env
    with TestClient(app) as client:
        bid = submit(client, batch_id="cl").json()["batch_id"]
        wait_batch_done(client, bid)
        jid = f"{bid}_01a"
        # 没审核不能领
        assert client.post(f"/imports/{jid}/claim", json={"client": "ue-A"}).status_code == 409
        client.post(f"/batch/{bid}/review", json={"approve": [jid]})
        assert client.post(f"/imports/{jid}/claim", json={"client": "ue-A"}).status_code == 200
        assert client.post(f"/imports/{jid}/claim", json={"client": "ue-A"}).status_code == 200   # 续租
        r = client.post(f"/imports/{jid}/claim", json={"client": "ue-B"})
        assert r.status_code == 409 and "ue-A" in r.json()["detail"]

        # 导入失败：计次、释放租约，B 可以接手
        rep = client.post(f"/imports/{jid}/report", json={"client": "ue-A", "ok": False, "error": "磁盘满"}).json()
        assert rep["import_attempts"] == 1 and rep["claimed_by"] is None
        assert client.post(f"/imports/{jid}/claim", json={"client": "ue-B"}).status_code == 200
        timing = {"step": "ue_autoimport", "started_at": "2026-01-01T00:00:00+00:00",
                  "ended_at": "2026-01-01T00:00:02+00:00", "duration_s": 2.0}
        ok = client.post(f"/imports/{jid}/report", json={"client": "ue-B", "ok": True, "assets": ["/Game/x/T"],
                                                         "folder": "/Game/x", "timings": [timing]}).json()
        assert ok["imported_at"] and ok["import_info"]["client"] == "ue-B"
        assert any(t["step"] == "ue_autoimport" for t in store.list(jid))
        assert client.get("/imports/pending?source=review").json() == []
        # 已入库：不能再领、不能打回
        assert client.post(f"/imports/{jid}/claim", json={"client": "ue-A"}).status_code == 409
        res = client.post(f"/batch/{bid}/review", json={"reject": [jid]}).json()["results"][0]
        assert not res["ok"]
        # 重复回报幂等
        again = client.post(f"/imports/{jid}/report", json={"client": "ue-B", "ok": True}).json()
        assert again["imported_at"] == ok["imported_at"]


def test_claim_expired_lease(tmp_path):
    jobs = JobStore(tmp_path / "j.db")
    jobs.create("batch_x_01a", "concept_txt", "A", {}, "batch_x", "approved")
    jobs.update("batch_x_01a", status="done")
    assert jobs.claim("batch_x_01a", "ue-A", 600)[0]
    assert not jobs.claim("batch_x_01a", "ue-B", 600)[0]
    assert jobs.claim("batch_x_01a", "ue-B", 0)[0]           # 租约过期，B 接手


def test_import_failures_drop_out_then_retry(app_env):
    app, *_ = app_env
    with TestClient(app) as client:
        bid = submit(client, batch_id="if").json()["batch_id"]
        wait_batch_done(client, bid)
        jid = f"{bid}_02a"
        client.post(f"/batch/{bid}/review", json={"approve": [jid]})
        for _ in range(MAX_IMPORT_ATTEMPTS):
            client.post(f"/imports/{jid}/report", json={"ok": False, "error": "boom"})
        assert client.get("/imports/pending?source=review").json() == []
        assert client.get(f"/batch/{bid}").json()["counts"]["import_failed"] == 1
        r = client.post(f"/batch/{bid}/items/{jid}/retry")
        assert r.status_code == 200 and r.json()["import_attempts"] == 0
        assert [j["job_id"] for j in client.get("/imports/pending?source=review").json()] == [jid]


def test_failed_item_retry_keeps_seed(app_env):
    app, settings, store, fake = app_env
    fake.fail = True
    with TestClient(app) as client:
        bid = submit(client, batch_id="fl").json()["batch_id"]
        b = wait_batch_done(client, bid)
        assert b["counts"]["failed"] == 3
        seed = client.get(f"/jobs/{bid}_01a").json()["params"]["seed"]
        fake.fail = False
        r = client.post(f"/batch/{bid}/items/{bid}_01a/retry")
        assert r.status_code == 200
        job = wait_status(client, f"{bid}_01a")
        assert job["status"] == "done" and job["params"]["seed"] == seed
        # 正常完成、待审的图不需要「重跑」以外的操作：approved 的不能重跑
        client.post(f"/batch/{bid}/review", json={"approve": [f"{bid}_01a"]})
        assert client.post(f"/batch/{bid}/items/{bid}_01a/retry").status_code == 409


def test_legacy_jobs_unaffected(app_env):
    """P2 面板发起的任务（review 为 NULL）仍然出现在不带 source 的 /imports/pending 里。"""
    app, settings, *_ = app_env
    with TestClient(app) as client:
        r = client.post("/texture", json={"prompt": "mossy stone", "asset": "Moss"})
        jid = r.json()["job_id"]
        wait_status(client, jid)
        assert jid in {j["job_id"] for j in client.get("/imports/pending").json()}
        assert jid not in {j["job_id"] for j in client.get("/imports/pending?source=review").json()}


def test_old_db_gets_migrated(tmp_path):
    import sqlite3
    db = tmp_path / "old.db"
    with sqlite3.connect(db) as c:
        c.execute("CREATE TABLE jobs (job_id TEXT PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL, "
                  "asset TEXT, params TEXT NOT NULL, created_at TEXT NOT NULL, started_at TEXT, ended_at TEXT, "
                  "error TEXT, outputs TEXT, workflow TEXT, imported_at TEXT, import_info TEXT)")
        c.execute("INSERT INTO jobs (job_id, kind, status, asset, params, created_at) VALUES "
                  "('concept_1', 'concept', 'done', 'A', ?, '2026-01-01T00:00:00+00:00')", (json.dumps({}),))
    jobs = JobStore(db)
    assert jobs.get("concept_1")["review"] is None
    assert [j["job_id"] for j in jobs.pending_imports()] == ["concept_1"]


# ---------------------------------------------------------------- 审核页耗时拆分
def _iso(t: float) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(t, timezone.utc).isoformat()


def _row(job_id, step, a, b):
    return {"job_id": job_id, "step": step, "started_at": _iso(a), "ended_at": _iso(b), "duration_s": b - a}


def test_time_breakdown_splits_review_wait():
    """按真实批次的形状：第 1 张出完开始等审核，后面还在出图 → 那段算机器；全部出完后等审核 → 人等待。"""
    T = 1_000_000.0
    batch = {"created_at": _iso(T)}
    jobs = [{"job_id": "j1", "status": "done", "review": "approved", "ended_at": _iso(T + 100), "imported_at": _iso(T + 1010)},
            {"job_id": "j2", "status": "done", "review": "approved", "ended_at": _iso(T + 200), "imported_at": _iso(T + 1012)}]
    rows = [{"job_id": "b", "step": "llm_decompose", "started_at": _iso(T - 8), "ended_at": _iso(T), "duration_s": 7.5},
            _row("j1", "comfyui_generate", T, T + 100), _row("j1", "review_wait", T + 100, T + 1000),
            _row("j1", "ue_autoimport", T + 1009, T + 1010),
            _row("j2", "queue_wait", T, T + 100),
            _row("j2", "comfyui_generate", T + 100, T + 200), _row("j2", "review_wait", T + 200, T + 1000),
            _row("j2", "ue_autoimport", T + 1011, T + 1012)]
    t = batchlib.time_breakdown(batch, jobs, rows, now=T + 5000)
    assert t["finished"] is True
    assert t["elapsed_s"] == 1012.0
    assert t["review_wait_s"] == 800.0          # 200 → 1000：两张都出完、机器空闲
    assert t["machine_s"] == 212.0
    assert t["llm_s"] == 7.5


def test_time_breakdown_open_wait_grows():
    """还没审的图：等待按「出完 → 现在」计，批次未完成时总耗时也算到现在。"""
    T = 2_000_000.0
    batch = {"created_at": _iso(T)}
    jobs = [{"job_id": "j1", "status": "done", "review": "pending", "ended_at": _iso(T + 60), "imported_at": None}]
    rows = [_row("j1", "comfyui_generate", T, T + 60)]
    t = batchlib.time_breakdown(batch, jobs, rows, now=T + 360)
    assert t["finished"] is False
    assert (t["elapsed_s"], t["review_wait_s"], t["machine_s"]) == (360.0, 300.0, 60.0)


def test_batch_view_has_time(app_env):
    app, *_ = app_env
    with TestClient(app) as client:
        assert submit(client, batch_id="batch_time1").status_code == 202
        b = wait_batch_done(client, "batch_time1")
        t = b["time"]
        assert set(t) == {"elapsed_s", "review_wait_s", "machine_s", "llm_s", "finished"}
        assert t["finished"] is False and t["machine_s"] >= 0 and t["review_wait_s"] >= 0
