"""P7 基准的 UE 侧：把一轮基准里出好的道具逐个导入，建 MI、跑 P1 检查，并把 ue_* 耗时回报给 orchestrator。

容器侧 `python -m app.bench run` 跑完后，结果在 <交换目录>/bench/<run_id>/results.json。这里读它，
对每个成功的道具：
    后台线程：GET /jobs/{mesh_job} + 从交换目录定位产物（不在本机时走 HTTP 下载）  → ue_fetch
    游戏线程：importers.mesh.import_mesh_job（贴图 / 网格 / LOD / MI / metadata / P1 检查）→ ue_import
    后台线程：POST /jobs/{id}/timings、/jobs/{id}/imported
一个 slate tick 只推进一个道具，导入之间编辑器保持可操作。导入用的是 P3 的同一套代码，写操作都在事务里。

结果写两处：Saved/ArtFlow/bench_import.json（Run-ArtFlow.ps1 轮询它）和交换目录 bench/<run_id>/ue_import.json
（随结果一起拷进仓库，report.py 读）。
用法：import artflow.bench as b; b.start("p7_20261208_1500_office")
"""

from __future__ import annotations

import json
import os
import time
from typing import Any

import unreal

from . import client
from .autoimport import resolve_files

STATUS_FILE = os.path.join(unreal.Paths.project_saved_dir(), "ArtFlow", "bench_import.json")
_S: dict[str, Any] = {}


def _log(msg: str) -> None:
    unreal.log(f"[ArtFlow] 基准导入：{msg}")


def _iso(ts: float) -> str:
    from datetime import datetime, timezone

    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="milliseconds")


def _timing(step: str, t0: float, t1: float, ok: bool, note: str = "") -> dict:
    return {"step": step, "started_at": _iso(t0), "ended_at": _iso(t1), "duration_s": round(t1 - t0, 3),
            "ok": ok, "note": note[:500]}


def _write(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def _save() -> None:
    data = {"status": _S["status"], "run_id": _S["run_id"], "n": _S["n"], "done": len(_S["results"]),
            "results": _S["results"], "error": _S.get("error")}
    _write(STATUS_FILE, data)
    _write(_S["exchange_out"], data)


def start(run_id: str, force: bool = False) -> dict:
    """读 results.json，排好导入队列后立即返回；导入在 slate tick 里逐个进行。"""
    if _S.get("handle"):
        unreal.unregister_slate_post_tick_callback(_S["handle"])
    base = os.path.join(client.exchange_dir(), "bench", run_id)
    with open(os.path.join(base, "results.json"), encoding="utf-8") as f:
        results = json.load(f)
    out = os.path.join(base, "ue_import.json")
    current = {p["id"]: p.get("mesh_job") for p in results["props"]}
    previous = {}
    if os.path.isfile(out) and not force:
        with open(out, encoding="utf-8") as f:
            # 只保留和当前结果同一个 mesh_job 的导入记录：道具重跑过（换了 job）就要重新导入
            previous = {r["id"]: r for r in json.load(f).get("results", [])
                        if r.get("ok") and current.get(r["id"]) == r.get("mesh_job")}
    queue = [p for p in results["props"] if p.get("ok") and p.get("mesh_job") and p["id"] not in previous]
    _S.clear()
    _S.update(run_id=run_id, queue=queue, n=len(queue) + len(previous), results=list(previous.values()),
              busy=False, status="running", exchange_out=out, handle=None)
    _save()
    _log(f"{run_id}：待导入 {len(queue)} 个，已导入 {len(previous)} 个")
    _S["handle"] = unreal.register_slate_post_tick_callback(_tick)
    return {"status_file": STATUS_FILE, "queued": len(queue)}


def _tick(_delta: float) -> None:
    if _S.get("busy"):
        return
    if not _S["queue"]:
        unreal.unregister_slate_post_tick_callback(_S["handle"])
        _S["handle"] = None
        _S["status"] = "finished"
        _save()
        ok = sum(1 for r in _S["results"] if r.get("ok"))
        _log(f"完成：{ok} / {len(_S['results'])} 个导入成功")
        return
    _S["busy"] = True
    _fetch(_S["queue"].pop(0))


def _fetch(prop: dict) -> None:
    job_id = prop["mesh_job"]
    t0 = time.time()
    # unreal.Paths 只能在游戏线程访问：路径先在这里算好，再交给后台线程
    dl_dir = os.path.join(unreal.Paths.project_saved_dir(), "ArtFlow", "downloads")
    exchange = client.exchange_dir()

    def _work() -> dict:
        job = client.get_json(f"/jobs/{job_id}", timeout=10)
        files, via = resolve_files(job, exchange, client.download, dl_dir)
        return {"job": job, "files": files, "via": via}

    def _done(r: dict) -> None:
        fetch = _timing("ue_fetch", t0, time.time(), r["ok"], r["value"]["via"] if r["ok"] else r["error"])
        if not r["ok"]:
            _finish(prop, None, [fetch], f"取回失败：{r['error']}")
            return
        _import(prop, r["value"]["job"], r["value"]["files"], fetch)

    client.run_async(_work, _done, name="ArtFlowBenchFetch")


def _import(prop: dict, job: dict, files: dict, fetch: dict) -> None:
    from .importers import mesh as mesh_importer

    t0 = time.time()
    try:
        res = mesh_importer.import_mesh_job(job, files)
    except Exception as exc:  # noqa: BLE001
        _finish(prop, None, [fetch, _timing("ue_import", t0, time.time(), False, str(exc))], str(exc))
        return
    counts = (res.get("validation") or {}).get("counts", {})
    imp = _timing("ue_import", t0, time.time(), True, f"基准 {_S['run_id']}，{len(res['assets'])} 个资产，规范检查 {counts}")
    _finish(prop, res, [fetch, imp], "")


def _finish(prop: dict, res: dict | None, timings: list[dict], error: str) -> None:
    job_id = prop["mesh_job"]
    row = {"id": prop["id"], "asset": prop["asset"], "mesh_job": job_id, "ok": res is not None and not error,
           "error": error, "steps_s": {t["step"]: t["duration_s"] for t in timings}}
    if res:
        val = res.get("validation") or {}
        row.update(mesh=res["mesh"], folder=res["folder"], assets=res["assets"], lod_tris=res["lod_tris"],
                   collision=res["collision"], size_cm=res["size_cm"], import_steps_s=res["steps_s"],
                   validation_counts=val.get("counts"), validation_issues=val.get("issues"),
                   report=str((val.get("report") or {}).get("html") or ""))
    _S["results"] = [r for r in _S["results"] if r["id"] != prop["id"]] + [row]
    _S["results"].sort(key=lambda r: r["id"])
    _save()
    _log(f"{prop['id']} {prop['asset']}：{'成功' if row['ok'] else '失败 ' + error}")

    def _report() -> None:
        client.post_json(f"/jobs/{job_id}/timings", timings)
        if res:
            client.post_json(f"/jobs/{job_id}/imported", {"assets": res["assets"],
                                                          "note": f"bench={_S['run_id']} validation={row.get('validation_counts')}"})

    def _done(r: dict) -> None:
        if not r["ok"]:
            unreal.log_warning(f"[ArtFlow] 基准导入：回报耗时失败（不影响导入结果）：{r['error']}")
        _S["busy"] = False

    client.run_async(_report, _done, name="ArtFlowBenchReport")
