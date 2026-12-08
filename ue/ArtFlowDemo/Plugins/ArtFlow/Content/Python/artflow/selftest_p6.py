"""P6 端到端自测：批量出图 → 审核通过 → 后台拉取器自动入库，结果写 Saved/ArtFlow/p6_selftest.json。

不经过 Dify / LLM（那一段由 scripts/dify_smoke.py 测），这里直接调 orchestrator：
    1. POST /batch/concepts（2 个道具、15 步）；再提交一次，确认去重
    2. 等出图完成 → POST /batch/{id}/review 全部通过（相当于美术在审核页点「通过」）
    3. 用 autoimport.pull_now() 驱动拉取器（不改面板上的开关设置），直到两张都入库
    4. 校验：资产目录 /Game/ArtFlow/Generated/<日期>/<job_id>/、贴图 sRGB、metadata（JobId / BatchId / Item / Prompt）、
       P1 规范检查 0 Error、orchestrator 侧 imported_at + ue_fetch / ue_autoimport 耗时、已入库任务不能再被领取
Run-ArtFlow.ps1 -Mode UETest -Phase P6 会调用 start()，然后轮询结果文件。
"""

from __future__ import annotations

import json
import os
import time

import unreal

from . import autoimport, client

RESULT_FILE = os.path.join(unreal.Paths.project_saved_dir(), "ArtFlow", "p6_selftest.json")
ITEMS = [
    {"name": "P6TestTankard", "name_zh": "测试酒杯", "size": "small",
     "prompt": "wooden beer tankard with iron hoops and a curved handle, worn edges"},
    {"name": "P6TestStool", "name_zh": "测试凳子", "size": "medium",
     "prompt": "rustic three-legged wooden tavern stool with a thick round seat"},
]
_S: dict = {}


def _write(data: dict) -> None:
    os.makedirs(os.path.dirname(RESULT_FILE), exist_ok=True)
    with open(RESULT_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def start(timeout_s: float = 1800) -> dict:
    _write({"status": "running", "started": time.time()})
    body = {"batch_id": f"uetest{int(time.time())}", "requirement": "P6 UE 自测：2 个酒馆道具",
            "style": "medieval fantasy, hand-painted", "items": ITEMS, "seed": 6, "steps": 15, "source": "ue_selftest"}
    _S.clear()
    _S.update(t0=time.time(), timeout=timeout_s, phase="submit", acc=0.0, busy=False, body=body, checks=[])
    _S["handle"] = unreal.register_slate_post_tick_callback(_tick)
    return {"result_file": RESULT_FILE}


def _check(name: str, ok: bool, detail="") -> None:
    _S["checks"].append({"check": name, "pass": bool(ok), "detail": detail})


def _finish(error: str = "") -> None:
    unreal.unregister_slate_post_tick_callback(_S["handle"])
    checks = _S["checks"]
    ok = not error and checks and all(c["pass"] for c in checks)
    _write({"status": "finished", "ok": bool(ok), "error": error, "checks": checks,
            "summary": {"job_id": ",".join(_S.get("job_ids", [])), "elapsed_s": round(time.time() - _S["t0"], 1),
                        "total_server_s": _S.get("server_s"), "folder": _S.get("folders")}})
    unreal.log(f"[ArtFlow] P6 自测{'通过' if ok else '未通过'}：{RESULT_FILE}")


def _bg(fn, then) -> None:
    _S["busy"] = True

    def _done(r: dict) -> None:
        _S["busy"] = False
        if not r["ok"]:
            _finish(f"{_S['phase']} 失败：{r['error']}")
            return
        then(r["value"])

    client.run_async(fn, _done, name="ArtFlowP6Selftest")


def _tick(delta: float) -> None:
    if _S.get("busy"):
        return
    if time.time() - _S["t0"] > _S["timeout"]:
        _finish(f"超时（阶段 {_S['phase']}）")
        return
    _S["acc"] += delta
    phase = _S["phase"]
    if phase == "submit":
        def _submit():
            first = client.post_json("/batch/concepts", _S["body"], timeout=30)
            again = client.post_json("/batch/concepts", _S["body"], timeout=30)
            return first, again

        def _then(v):
            first, again = v
            _S["bid"] = first["batch_id"]
            _S["job_ids"] = [it["job_id"] for it in first["items"]]
            _check("批次提交", len(_S["job_ids"]) == 2, first["batch_id"])
            _check("重复提交去重", again["deduplicated"] and not again["new_jobs"], again.get("new_jobs"))
            _S["phase"] = "wait"
        _bg(_submit, _then)
    elif phase == "wait" and _S["acc"] >= 3:
        _S["acc"] = 0.0

        def _then(b):
            c = b["counts"]
            if c["queued"] or c["running"]:
                return
            done = [it["job_id"] for it in b["items"] if it["status"] == "done"]
            _check("出图完成", len(done) == 2, c)
            if len(done) != 2:
                _finish("出图失败")
                return
            _S["phase"] = "approve"
        _bg(lambda: client.get_json(f"/batch/{_S['bid']}", timeout=10), _then)
    elif phase == "approve":
        def _then(r):
            _check("审核通过", all(x["ok"] for x in r["results"]), r["results"])
            _S["phase"] = "import"
            _S["t_import"] = time.time()
        _bg(lambda: client.post_json(f"/batch/{_S['bid']}/review", {"approve": _S["job_ids"]}), _then)
    elif phase == "import" and _S["acc"] >= 1:
        _S["acc"] = 0.0
        imp = autoimport.get()
        done = {h["job_id"] for h in imp.history if h["ok"]}
        failed = [h for h in imp.history if not h["ok"] and h["job_id"] in _S["job_ids"]]
        if failed:
            _check("自动入库", False, failed[0]["message"])
            _finish("自动入库失败")
            return
        if all(j in done for j in _S["job_ids"]):
            _check("自动入库", True, f"{time.time() - _S['t_import']:.1f}s")
            _S["phase"] = "verify"
        elif not imp.busy:
            imp.pull_now()
    elif phase == "verify":
        # 先切阶段再发请求：_verify 里的规范检查会开 ScopedSlowTask，它会推进 slate tick 让本函数重入
        _S["phase"] = "verifying"
        _bg(lambda: [client.get_json(f"/jobs/{j}", timeout=10) for j in _S["job_ids"]], _verify)


def _verify(jobs: list[dict]) -> None:
    from .importers import generated

    eal = unreal.EditorAssetLibrary
    imp = autoimport.get()
    folders = []
    for job in jobs:
        jid = job["job_id"]
        h = next(x for x in imp.history if x["job_id"] == jid and x["ok"])
        folder = generated.job_folder(jid, job.get("created_at"))
        folders.append(folder)
        _check(f"{jid} 目录", h["folder"] == folder, h["folder"])
        tex_path = f"{folder}/{job['outputs'][0]['name']}"
        tex = unreal.load_asset(tex_path)
        _check(f"{jid} 贴图存在", isinstance(tex, unreal.Texture2D), tex_path)
        if isinstance(tex, unreal.Texture2D):
            _check(f"{jid} sRGB", bool(tex.get_editor_property("srgb")))
            meta = {k: eal.get_metadata_tag(tex, k) for k in
                    ("ArtFlow.JobId", "ArtFlow.BatchId", "ArtFlow.Item", "ArtFlow.Prompt", "ArtFlow.Seed")}
            _check(f"{jid} metadata", meta["ArtFlow.JobId"] == jid and meta["ArtFlow.BatchId"] == _S["bid"]
                   and meta["ArtFlow.Item"] in ("P6TestTankard", "P6TestStool") and meta["ArtFlow.Prompt"]
                   and meta["ArtFlow.Seed"], meta)
        steps = {t["step"] for t in job["timings"]}
        _check(f"{jid} 已回报入库", bool(job.get("imported_at")) and job.get("review") == "approved",
               job.get("import_info"))
        _check(f"{jid} 耗时记录", {"comfyui_generate", "review_wait", "ue_fetch", "ue_autoimport"} <= steps,
               sorted(steps))
    _S["folders"] = folders
    _S["server_s"] = sum(j.get("total_server_s") or 0 for j in jobs)
    from . import validation as v

    counts = v.scan(folders).counts()
    _check("P1 规范检查 0 Error", counts.get("error", 0) == 0, counts)

    def _claim():
        try:
            client.post_json(f"/imports/{_S['job_ids'][0]}/claim", {"client": "someone-else"})
            return "claimed"
        except client.HttpError as exc:
            return exc.status

    def _then(code):
        _check("已入库不能再领取", code == 409, code)
        _finish()

    _bg(_claim, _then)
