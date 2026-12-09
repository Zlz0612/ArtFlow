"""P3 验收：三类概念图（硬表面 / 有机物 / 带开孔）各跑一遍完整的图生 3D。

用法（容器内）：python -m app.p3_acceptance [--only hard_surface,organic,openings] [--seed 7]
流程：ComfyUI（SDXL）按 prompt 出概念图 → POST /mesh → 等待完成 → 汇总。
结果写到 /exchange/p3_acceptance/results.json（概念图也拷一份），再由作者把 JSON 拷进 benchmarks/results/p3/。
UE 侧导入和规范检查由 UETest -Phase P3 接着做（读同一个 results.json 里的 job_id）。
"""

from __future__ import annotations

import argparse
import json
import shutil
import sys
import time
from pathlib import Path

import httpx

from .p2_smoke import BASE, wait
from .p3_smoke import summarize

STYLE = (", game prop, single object, centered, whole object in view, front view, straight-on orthographic, eye level, "
         "plain white background, soft even studio lighting, no cast shadow")

CASES = [
    {"case": "hard_surface", "asset": "AmmoCrate",
     "prompt": "a sci-fi metal ammo crate with panels, bolts and side handles" + STYLE,
     "mesh": {"target_height_m": 0.6, "target_tris": 2500, "collision": "box"}},
    {"case": "organic", "asset": "TreeStump",
     "prompt": "an old tree stump with exposed gnarled roots and patches of moss" + STYLE,
     "mesh": {"target_height_m": 0.7, "target_tris": 5000, "collision": "convex"}},
    {"case": "openings", "asset": "SlatChair",
     "prompt": "a simple wooden chair with an open slatted backrest and four thin legs" + STYLE,
     "mesh": {"target_height_m": 1.0, "target_tris": 5000, "collision": "decomp", "max_hulls": 8}},
]

OUT = Path("/exchange/p3_acceptance")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", default="")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--timeout", type=float, default=2400)
    a = ap.parse_args()
    only = {x for x in a.only.split(",") if x}
    OUT.mkdir(parents=True, exist_ok=True)
    results = []
    with httpx.Client(base_url=BASE, timeout=1800) as client:
        for c in CASES:
            if only and c["case"] not in only:
                continue
            t0 = time.monotonic()
            r = client.post("/smoke/comfyui", json={"prompt": c["prompt"], "seed": a.seed})
            r.raise_for_status()
            s = r.json()
            concept = Path("/exchange") / s["image"]
            shutil.copy(concept, OUT / f"{c['case']}_concept.png")
            params = {"asset": c["asset"], "prompt": c["prompt"], "seed": a.seed, **c["mesh"]}
            r = client.post("/mesh", data={"params": json.dumps(params)},
                            files={"image": ("concept.png", concept.read_bytes(), "image/png")})
            r.raise_for_status()
            job = wait(client, r.json()["job_id"], a.timeout)
            row = {"case": c["case"], "asset": c["asset"], "params": params,
                   "concept_image": s["image"], "concept_s": s.get("duration_s"),
                   "wall_s": round(time.monotonic() - t0, 1), **summarize(job)}
            if job["status"] == "done":
                rpt = json.loads((Path("/exchange") / "jobs" / job["job_id"] / "mesh_report.json")
                                 .read_text("utf-8"))
                row["blender_report"] = {"steps": rpt.get("steps"), "final": rpt.get("final"),
                                         "warnings": rpt.get("warnings"), "lods": rpt.get("lods"),
                                         "bake": {k: v for k, v in (rpt.get("bake") or {}).items()
                                                  if k != "files"}}
            results.append(row)
            print(json.dumps({k: row[k] for k in ("case", "job_id", "status", "error", "wall_s")},
                             ensure_ascii=False), flush=True)
    (OUT / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=2), "utf-8")
    print(json.dumps({"ok": all(r["status"] == "done" for r in results), "n": len(results)}))
    return 0 if all(r["status"] == "done" for r in results) else 1


if __name__ == "__main__":
    sys.exit(main())
