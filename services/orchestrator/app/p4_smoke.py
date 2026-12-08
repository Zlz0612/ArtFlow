"""P4 冒烟 / 演示：在 orchestrator 容器里对自己发起真实的 /vfx 任务（走 ComfyUI + GPU）。

用法（容器内）：
    python -m app.p4_smoke                         # 冒烟：魔法光圈 8 帧、15 步（约 1–2 分钟）
    python -m app.p4_smoke --demo                  # 演示：火焰 / 烟雾 / 魔法光圈各 16 帧（每个 2–4 分钟）
    python -m app.p4_smoke --preset smoke --frames 16 --prompt "thick dark smoke"
输出一行 JSON 汇总（Run-ArtFlow.ps1 -Mode Smoke 解析），任一任务失败则退出码 1。
"""

from __future__ import annotations

import argparse
import json
import sys

import httpx

from .p2_smoke import BASE, wait


def summarize(job: dict) -> dict:
    steps = {t["step"]: t["duration_s"] for t in job.get("timings", [])}
    fb = (job.get("metadata") or {}).get("ArtFlow.Flipbook")
    return {"job_id": job["job_id"], "asset": job.get("asset"), "status": job["status"], "error": job.get("error"),
            "flipbook": fb, "generate_s": steps.get("comfyui_generate"), "pack_s": steps.get("flipbook_pack"),
            "total_server_s": job.get("total_server_s"),
            "outputs": [o["path"] for o in job.get("outputs") or []],
            "notes": {t["step"]: t["note"] for t in job.get("timings", []) if t.get("note")}}


DEMO = [
    {"preset": "fire", "prompt": "campfire flames", "seed": 1234},
    {"preset": "smoke", "prompt": "soft white smoke", "seed": 1234},
    {"preset": "magic_ring", "prompt": "summoning circle", "seed": 1234},
]


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true", help="火焰 / 烟雾 / 魔法光圈各出一个（16 帧）")
    ap.add_argument("--preset", default="magic_ring", choices=["fire", "smoke", "magic_ring"])
    ap.add_argument("--prompt", default="")
    ap.add_argument("--frames", type=int, default=8)
    ap.add_argument("--steps", type=int, default=15)
    ap.add_argument("--seed", type=int, default=1234)
    ap.add_argument("--timeout", type=float, default=1800)
    args = ap.parse_args()
    if args.demo:
        reqs = DEMO
    else:
        reqs = [{"preset": args.preset, "prompt": args.prompt, "frames": args.frames, "steps": args.steps,
                 "seed": args.seed, "asset": f"Smoke{args.preset.title().replace('_', '')}"}]
    results = {}
    with httpx.Client(base_url=BASE, timeout=60) as client:
        # 依次提交、依次等待：orchestrator 本来就串行，这样每个任务的 queue_wait 也更好读
        for req in reqs:
            r = client.post("/vfx", json=req)
            r.raise_for_status()
            results[req["preset"]] = summarize(wait(client, r.json()["job_id"], args.timeout))
    print(json.dumps(results, ensure_ascii=False))
    return 0 if all(v["status"] == "done" for v in results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
