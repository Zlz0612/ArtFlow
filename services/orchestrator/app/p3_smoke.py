"""P3 冒烟 / 验收：真实跑一遍「概念图 → meshgen → Blender → 贴图打包」。

用法（容器内）：
    python -m app.p3_smoke                       # 先用 ComfyUI 出一张白底道具图，再图生 3D（冒烟用，小参数）
    python -m app.p3_smoke --image /exchange/p3_inputs/crate.png --asset Crate --target-tris 5000 \
        --height 0.8 --collision decomp           # 指定概念图（验收用）
输出一行 JSON 汇总（Run-ArtFlow.ps1 -Mode Smoke 解析），失败退出码 1。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

import httpx

from .p2_smoke import BASE, wait

SMOKE_PROMPT = ("a single wooden barrel with iron hoops, game prop, centered, whole object in view, "
                "front view, straight-on orthographic, eye level, plain white background, soft studio lighting, no shadow")


def summarize(job: dict) -> dict:
    t = {r["step"]: r for r in job.get("timings", [])}
    return {"job_id": job["job_id"], "status": job["status"], "error": job.get("error"),
            "total_server_s": job.get("total_server_s"),
            "steps": {k: round(v["duration_s"], 2) for k, v in t.items()},
            "meshgen": t.get("meshgen_generate", {}).get("note"),
            "blender": t.get("blender_process", {}).get("note"),
            "outputs": [o["path"] for o in job.get("outputs") or []]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--image", help="概念图路径（容器内）；不给则先用 ComfyUI 出一张")
    ap.add_argument("--asset", default="SmokeBarrel")
    ap.add_argument("--prompt", default="")
    ap.add_argument("--seed", type=int, default=1234)
    ap.add_argument("--target-tris", type=int, default=3000)
    ap.add_argument("--height", type=float, default=1.0)
    ap.add_argument("--collision", default="convex")
    ap.add_argument("--texture-size", type=int, default=512)
    ap.add_argument("--lods", default="0.5,0.25")
    ap.add_argument("--timeout", type=float, default=2400)
    a = ap.parse_args()
    result: dict = {}
    with httpx.Client(base_url=BASE, timeout=1800) as client:
        prompt = a.prompt
        if a.image:
            image = Path(a.image).read_bytes()
        else:
            r = client.post("/smoke/comfyui", json={"prompt": SMOKE_PROMPT, "seed": a.seed})
            r.raise_for_status()
            s = r.json()
            result["concept"] = {"image": s["image"], "duration_s": s.get("duration_s")}
            image = (Path("/exchange") / s["image"]).read_bytes()
            prompt = prompt or SMOKE_PROMPT
        params = {"asset": a.asset, "prompt": prompt, "seed": a.seed, "target_tris": a.target_tris,
                  "target_height_m": a.height, "collision": a.collision, "texture_size": a.texture_size,
                  "lods": [float(x) for x in a.lods.split(",") if x], "bake_samples": 8}
        r = client.post("/mesh", data={"params": json.dumps(params)},
                        files={"image": ("concept.png", image, "image/png")})
        r.raise_for_status()
        result["mesh"] = summarize(wait(client, r.json()["job_id"], a.timeout))
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["mesh"]["status"] == "done" else 1


if __name__ == "__main__":
    sys.exit(main())
