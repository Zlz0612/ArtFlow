"""P7 基准：按 benchmarks/props_20.yaml 逐个道具跑完整管线，记录每步耗时和重试次数。

用法（容器内，一般由 Run-ArtFlow.ps1 -Mode Bench 调用）：
    python -m app.bench run    --set /benchmarks/props_20.yaml [--tier simple] [--only s01,c02] [--run-id ID] [--resume]
    python -m app.bench export --run-id ID

run：每个道具按「出概念图 → 出模（meshgen + Blender + 贴图打包）」串行执行，一个道具做完再做下一个，
    和美术「一个道具从概念到引擎」的真实顺序一致（批量先出 20 张概念图再出模会少换几次模型，耗时更好看，
    但那不是单资产的耗时）。
    失败或概念图投影 IoU 低于 retry.min_iou 时换 seed 重试（概念图和模型一起重出），最多 retry.max_retries 次。
    失败的尝试也算进机器时间：重试花掉的 GPU 时间是真实成本。
    结果边跑边写 /exchange/bench/<run_id>/results.json，--resume 跳过已经成功的道具（断了可以续跑）。
    --resume 同时给 --only 时，--only 里的道具即使已经成功也重跑（例如改了基准参数），
    旧结果移到 results.json 的 superseded 里并写明 --rerun-reason，不会悄悄覆盖。
export：UE 侧导入完成后执行。重新拉每个任务的耗时（这时已经有 ue_* 步骤），写 timings.csv；
    生成 / 补全 manual_fix.csv（已存在时只补缺的行，不覆盖作者填过的内容）。

只用 orchestrator 的 HTTP 接口，不直接碰数据库：基准测的就是对外的那条管线。
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
import yaml
from PIL import Image

BASE = "http://127.0.0.1:8765"
EXCHANGE = Path("/exchange")
BENCH_DIR = EXCHANGE / "bench"
SEED_STEP = 1000           # 第 n 次重试用 seed + n × 1000
MANUAL_FIX_COLUMNS = ["prop_id", "tier", "asset", "mesh_job", "ue_mesh", "manual_fix_min", "usable", "fixed_what"]


# ------------------------------------------------------------------ 基准集
def load_set(path: str | Path) -> dict[str, Any]:
    data = yaml.safe_load(Path(path).read_text("utf-8"))
    ids = [p["id"] for p in data["props"]]
    if len(ids) != len(set(ids)):
        raise ValueError("props 里有重复的 id")
    for p in data["props"]:
        if p["tier"] not in ("simple", "medium", "complex"):
            raise ValueError(f"{p['id']}: tier 只能是 simple / medium / complex")
    return data


def select(data: dict[str, Any], tier: str = "", only: str = "") -> list[dict[str, Any]]:
    tiers = {t for t in tier.split(",") if t}
    ids = {i for i in only.split(",") if i}
    return [p for p in data["props"] if (not tiers or p["tier"] in tiers) and (not ids or p["id"] in ids)]


def concept_params(data: dict[str, Any], prop: dict[str, Any], seed: int) -> dict[str, Any]:
    # 不加 PROP_HINT、不用风格参考：和 P3 验收的概念图条件一致（白底、单物体），方便交叉核对
    return {"prompt": prop["prompt"] + data.get("style_suffix", ""), "asset": prop["asset"], "seed": seed,
            "style_ref": "none", "add_prop_hint": False}


def mesh_params(data: dict[str, Any], prop: dict[str, Any], seed: int, source_job: str) -> dict[str, Any]:
    d = data.get("defaults", {})
    out = {"asset": prop["asset"], "source_job": source_job, "seed": seed,
           "target_height_m": prop["target_height_m"], "target_tris": prop["target_tris"],
           "collision": prop["collision"], "lods": prop.get("lods", d.get("lods", [0.5, 0.25])),
           "texture_size": prop.get("texture_size", d.get("texture_size", 1024))}
    if "max_hulls" in prop:
        out["max_hulls"] = prop["max_hulls"]
    return out


# ------------------------------------------------------------------ 结果整理（纯函数，单元测试覆盖）
def step_durations(job: dict[str, Any]) -> dict[str, float]:
    """同名步骤累加（重跑同一个 job 时会有多条）。"""
    out: dict[str, float] = {}
    for r in job.get("timings") or []:
        out[r["step"]] = round(out.get(r["step"], 0.0) + float(r["duration_s"]), 3)
    return out


def mesh_quality(report: dict[str, Any] | None) -> dict[str, Any]:
    if not report:
        return {}
    final, bake = report.get("final") or {}, report.get("bake") or {}
    return {"iou": bake.get("projection_iou"), "tris": final.get("tris"), "bbox_m": final.get("bbox_m"),
            "uv_coverage": final.get("uv_coverage"), "uv_overlap": final.get("uv_overlap"),
            "lod_tris": [final.get("tris")] + [x.get("tris") for x in report.get("lods") or []],
            "warnings": report.get("warnings") or []}


def judge(mesh_job: dict[str, Any] | None, quality: dict[str, Any], min_iou: float) -> tuple[bool, str]:
    """一次尝试算不算成功，以及不成功的原因。"""
    if mesh_job is None:
        return False, "概念图失败"
    if mesh_job.get("status") != "done":
        return False, f"出模 {mesh_job.get('status')}：{(mesh_job.get('error') or '')[:200]}"
    iou = quality.get("iou")
    if iou is not None and iou < min_iou:
        return False, f"投影 IoU {iou:.2f} < {min_iou}"
    return True, ""


def summarize_prop(prop: dict[str, Any], attempts: list[dict[str, Any]]) -> dict[str, Any]:
    """把一个道具的所有尝试汇总成一行：机器时间含失败尝试。"""
    machine = 0.0
    steps: dict[str, float] = {}
    for a in attempts:
        for part in ("concept_steps", "mesh_steps"):
            for k, v in (a.get(part) or {}).items():
                if k == "queue_wait":   # 基准串行提交，排队时间≈0；不计入，避免和别的任务撞车时被放大
                    continue
                steps[k] = round(steps.get(k, 0.0) + v, 3)
                machine += v
    final = attempts[-1] if attempts else {}
    return {"id": prop["id"], "tier": prop["tier"], "asset": prop["asset"], "anchor": prop.get("anchor"),
            "params": {k: prop[k] for k in ("target_height_m", "target_tris", "collision", "max_hulls") if k in prop},
            "ok": bool(final.get("ok")), "retries": max(len(attempts) - 1, 0),
            "first_pass": bool(attempts) and bool(attempts[0].get("ok")),
            "concept_job": final.get("concept_job"), "mesh_job": final.get("mesh_job"),
            "seed": final.get("seed"), "quality": final.get("quality") or {},
            "server_steps_s": steps, "server_s": round(machine, 2),
            "wall_s": round(sum(a.get("wall_s", 0.0) for a in attempts), 1),
            "attempts": attempts}


def carry_over(existing: list[dict[str, Any]], selected: set[str], rerun: set[str]) -> tuple[list[dict[str, Any]], set[str]]:
    """续跑时哪些旧行保留、哪些道具跳过。这次选中的：成功且不在 rerun 里的跳过，其余去掉旧行重跑；
    没选中的道具原样保留，包括失败记录（只重跑几个道具时，不能把别的道具的失败记录弄丢）。"""
    done = {p["id"] for p in existing if p.get("ok") and p["id"] not in rerun}
    return [p for p in existing if p["id"] in done or p["id"] not in selected], done & selected


def merge_manual_fix(existing: list[dict[str, str]], props: list[dict[str, Any]]) -> list[dict[str, str]]:
    """已有行保留作者填的三列，只刷新自动列（mesh_job / ue_mesh）；新道具补空行。"""
    by_id = {r.get("prop_id"): r for r in existing}
    out = []
    for p in props:
        old = by_id.get(p["id"], {})
        ue_mesh = ((p.get("ue") or {}).get("mesh")) or old.get("ue_mesh", "")
        out.append({"prop_id": p["id"], "tier": p["tier"], "asset": p["asset"],
                    "mesh_job": p.get("mesh_job") or "", "ue_mesh": ue_mesh,
                    "manual_fix_min": old.get("manual_fix_min", ""), "usable": old.get("usable", ""),
                    "fixed_what": old.get("fixed_what", "")})
    return out


# ------------------------------------------------------------------ 执行
def wait(client: httpx.Client, job_id: str, timeout_s: float) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        job = client.get(f"/jobs/{job_id}").json()
        if job["status"] in ("done", "failed", "cancelled"):
            return job
        time.sleep(2)
    client.post(f"/jobs/{job_id}/cancel")
    job = client.get(f"/jobs/{job_id}").json()
    job["status"], job["error"] = "timeout", f"超过 {timeout_s:.0f}s 未完成，已取消"
    return job


def thumb(src: Path, dest: Path, size: int = 256) -> None:
    im = Image.open(src).convert("RGB")
    im.thumbnail((size, size))
    dest.parent.mkdir(parents=True, exist_ok=True)
    im.save(dest, "JPEG", quality=85)


def attempt(client: httpx.Client, data: dict[str, Any], prop: dict[str, Any], seed: int,
            min_iou: float, timeout_s: float) -> dict[str, Any]:
    t0 = time.monotonic()
    a: dict[str, Any] = {"seed": seed}
    r = client.post("/concept_txt", params={"internal": "1"}, json=concept_params(data, prop, seed))
    r.raise_for_status()
    cj = wait(client, r.json()["job_id"], timeout_s)
    a.update(concept_job=cj["job_id"], concept_status=cj["status"], concept_steps=step_durations(cj))
    mj = None
    quality: dict[str, Any] = {}
    if cj["status"] == "done":
        r = client.post("/mesh", data={"params": json.dumps(mesh_params(data, prop, seed, cj["job_id"]))})
        r.raise_for_status()
        mj = wait(client, r.json()["job_id"], timeout_s)
        a.update(mesh_job=mj["job_id"], mesh_status=mj["status"], mesh_steps=step_durations(mj),
                 meshgen_note=next((t["note"] for t in mj.get("timings") or []
                                    if t["step"] == "meshgen_generate"), ""))
        rpt = EXCHANGE / "jobs" / mj["job_id"] / "mesh_report.json"
        if mj["status"] == "done" and rpt.is_file():
            quality = mesh_quality(json.loads(rpt.read_text("utf-8")))
    else:
        a["error"] = cj.get("error")
    ok, why = judge(mj, quality, min_iou)
    a.update(ok=ok, reason=why, quality=quality, wall_s=round(time.monotonic() - t0, 1))
    if mj and mj.get("error"):
        a["error"] = mj["error"][:500]
    return a


def write_json(path: Path, obj: Any) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), "utf-8")
    tmp.replace(path)


def cmd_run(a: argparse.Namespace) -> int:
    data = load_set(a.set)
    props = select(data, a.tier, a.only)
    if not props:
        print(json.dumps({"ok": False, "error": "没有选中任何道具"}, ensure_ascii=False))
        return 2
    retry = data.get("retry", {})
    max_retries, min_iou = int(retry.get("max_retries", 2)), float(retry.get("min_iou", 0.0))
    base_seed = int(data.get("defaults", {}).get("seed", 7))

    with httpx.Client(base_url=BASE, timeout=120) as client:
        health = client.get("/health").json()
        run_id = a.run_id or f"p7_{datetime.now():%Y%m%d_%H%M}_{health.get('machine', 'unknown')}"
        out = BENCH_DIR / run_id
        out.mkdir(parents=True, exist_ok=True)
        path = out / "results.json"
        results = json.loads(path.read_text("utf-8")) if (a.resume and path.is_file()) else None
        if results is None:
            results = {"run_id": run_id, "set": Path(a.set).name, "started_at": datetime.now().astimezone().isoformat(),
                       "machine": health.get("machine"), "profile": health.get("profile"), "gpu": health.get("gpu"),
                       "orchestrator": health.get("version"),
                       "meshgen": {k: (health.get("mesh") or {}).get("meshgen", {}).get(k)
                                   for k in ("backend", "offload", "url")},
                       "retry": {"max_retries": max_retries, "min_iou": min_iou},
                       "baseline_estimate": data.get("baseline_estimate"), "props": []}
        rerun = {p["id"] for p in props} if a.only else set()
        if rerun:
            old = [p for p in results["props"] if p["id"] in rerun]
            if old and not a.rerun_reason:
                print(json.dumps({"ok": False, "error": "重跑已有结果的道具要写 --rerun-reason"}, ensure_ascii=False))
                return 2
            stamp = datetime.now().astimezone().isoformat()
            results.setdefault("superseded", []).extend(
                {**p, "superseded_at": stamp, "reason": a.rerun_reason} for p in old)
        selected = {p["id"] for p in props}
        results["props"], done = carry_over(results["props"], selected, rerun)
        print(json.dumps({"event": "start", "run_id": run_id, "n": len(props), "skip": sorted(done)},
                         ensure_ascii=False), flush=True)

        for i, prop in enumerate(props, 1):
            if prop["id"] in done:
                continue
            attempts = []
            seed = int(prop.get("seed", base_seed))
            for n in range(max_retries + 1):
                at = attempt(client, data, prop, seed + n * SEED_STEP, min_iou, a.timeout)
                attempts.append(at)
                print(json.dumps({"event": "attempt", "i": i, "n": len(props), "id": prop["id"],
                                  "asset": prop["asset"], "try": n + 1, "ok": at["ok"], "reason": at["reason"],
                                  "wall_s": at["wall_s"]}, ensure_ascii=False), flush=True)
                if at["ok"]:
                    break
            row = summarize_prop(prop, attempts)
            if row["concept_job"]:
                src = EXCHANGE / "jobs" / row["concept_job"] / f"T_{prop['asset']}_Concept_D.png"
                if src.is_file():
                    thumb(src, out / "thumbs" / f"{prop['id']}_{prop['asset']}.jpg")
            results["props"] = [p for p in results["props"] if p["id"] != prop["id"]] + [row]
            results["props"].sort(key=lambda p: p["id"])
            write_json(path, results)

        results["ended_at"] = datetime.now().astimezone().isoformat()
        write_json(path, results)
    ok = [p for p in results["props"] if p["ok"]]
    print(json.dumps({"event": "done", "run_id": run_id, "ok": len(ok), "n": len(results["props"]),
                      "this_run": len(props),
                      "results": f"bench/{run_id}/results.json"}, ensure_ascii=False), flush=True)
    this = [p for p in results["props"] if p["id"] in {x["id"] for x in props}]
    return 0 if all(p["ok"] for p in this) else 1


def cmd_export(a: argparse.Namespace) -> int:
    out = BENCH_DIR / a.run_id
    path = out / "results.json"
    results = json.loads(path.read_text("utf-8"))
    rows: list[dict[str, Any]] = []
    with httpx.Client(base_url=BASE, timeout=60) as client:
        for p in results["props"]:
            for at in p["attempts"]:
                for key in ("concept_job", "mesh_job"):
                    jid = at.get(key)
                    if not jid:
                        continue
                    job = client.get(f"/jobs/{jid}").json()
                    for r in job.get("timings") or []:
                        rows.append({"prop_id": p["id"], "tier": p["tier"], "asset": p["asset"], "job_id": jid,
                                     "final": jid in (p.get("concept_job"), p.get("mesh_job")),
                                     **{k: r.get(k) for k in ("step", "started_at", "ended_at", "duration_s", "ok",
                                                              "retries", "note", "machine", "gpu", "profile")}})
                    if jid == p.get("mesh_job"):
                        ue_steps = {r["step"]: r["duration_s"] for r in job.get("timings") or []
                                    if r["step"].startswith("ue_")}
                        info = job.get("import_info") or {}
                        p["ue"] = {**(p.get("ue") or {}), "steps_s": ue_steps,
                                   "imported_at": job.get("imported_at"),
                                   "assets": info.get("assets") or (p.get("ue") or {}).get("assets") or []}
                        mesh = next((x for x in p["ue"]["assets"] if x.rsplit("/", 1)[-1].startswith("SM_")), "")
                        if mesh:
                            p["ue"]["mesh"] = mesh
    write_json(path, results)
    cols = ["prop_id", "tier", "asset", "job_id", "final", "step", "started_at", "ended_at", "duration_s", "ok",
            "retries", "note", "machine", "gpu", "profile"]
    buf = io.StringIO()
    w = csv.DictWriter(buf, cols, lineterminator="\n")
    w.writeheader()
    w.writerows(rows)
    (out / "timings.csv").write_text(buf.getvalue(), "utf-8")

    mf = out / "manual_fix.csv"
    existing = list(csv.DictReader(io.StringIO(mf.read_text("utf-8-sig")))) if mf.is_file() else []
    merged = merge_manual_fix(existing, results["props"])
    buf = io.StringIO()
    w = csv.DictWriter(buf, MANUAL_FIX_COLUMNS, lineterminator="\r\n")
    w.writeheader()
    w.writerows(merged)
    mf.write_text("﻿" + buf.getvalue(), "utf-8")   # 带 BOM：Excel 直接双击打开中文不乱码
    imported = sum(1 for p in results["props"] if (p.get("ue") or {}).get("imported_at"))
    print(json.dumps({"event": "exported", "run_id": a.run_id, "timing_rows": len(rows),
                      "imported": imported, "n": len(results["props"])}, ensure_ascii=False), flush=True)
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m app.bench")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--set", default="/benchmarks/props_20.yaml")
    r.add_argument("--tier", default="")
    r.add_argument("--only", default="")
    r.add_argument("--run-id", default="")
    r.add_argument("--resume", action="store_true")
    r.add_argument("--rerun-reason", default="")
    r.add_argument("--timeout", type=float, default=1800)
    e = sub.add_parser("export")
    e.add_argument("--run-id", required=True)
    a = ap.parse_args(argv)
    return cmd_run(a) if a.cmd == "run" else cmd_export(a)


if __name__ == "__main__":
    sys.exit(main())
