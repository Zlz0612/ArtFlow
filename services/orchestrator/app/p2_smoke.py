"""P2 冒烟：在 orchestrator 容器里对自己发起一次真实的 /texture 和 /concept 任务（走 ComfyUI + GPU）。

用法（容器内）：python -m app.p2_smoke [--only concept|texture]
控制图是合成的：一个「箱子 + 球」的深度图和对应线稿，不依赖 UE。
输出一行 JSON 汇总（Run-ArtFlow.ps1 -Mode Smoke 解析），任一任务失败则退出码 1。
"""

from __future__ import annotations

import argparse
import io
import json
import sys
import time

import httpx
import numpy as np
from PIL import Image

BASE = "http://127.0.0.1:8765"


def synthetic_controls(size: int = 1024) -> dict[str, bytes]:
    y, x = np.mgrid[0:size, 0:size] / size
    depth = np.zeros((size, size))
    # 箱子（近处，平顶 + 轻微透视渐变）
    box = (x > 0.18) & (x < 0.62) & (y > 0.45) & (y < 0.85)
    depth[box] = 0.75 - (y[box] - 0.45) * 0.2
    # 球（更近）
    r2 = ((x - 0.68) / 0.18) ** 2 + ((y - 0.42) / 0.18) ** 2
    sphere = r2 < 1
    depth[sphere] = np.maximum(depth[sphere], 0.6 + 0.4 * np.sqrt(1 - r2[sphere]))
    # 线稿：深度不连续处（白线黑底，与 UE 截图一致）
    gx = np.abs(np.diff(depth, axis=1, prepend=0))
    gy = np.abs(np.diff(depth, axis=0, prepend=0))
    line = ((gx + gy) > 0.05).astype(np.float64)
    line = np.maximum(line, np.roll(line, 1, 0))
    line = np.maximum(line, np.roll(line, 1, 1))

    def to_png(a):
        buf = io.BytesIO()
        Image.fromarray((np.clip(a, 0, 1) * 255).astype(np.uint8)).convert("RGB").save(buf, "PNG")
        return buf.getvalue()

    return {"depth": to_png(depth), "lineart": to_png(line)}


def wait(client: httpx.Client, job_id: str, timeout_s: float) -> dict:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        job = client.get(f"/jobs/{job_id}").json()
        if job["status"] in ("done", "failed", "cancelled"):
            return job
        time.sleep(2)
    return {"job_id": job_id, "status": "timeout"}


def summarize(job: dict) -> dict:
    steps = {t["step"]: t["duration_s"] for t in job.get("timings", [])}
    return {"job_id": job["job_id"], "status": job["status"], "error": job.get("error"),
            "outputs": [o["path"] for o in job.get("outputs") or []],
            "generate_s": steps.get("comfyui_generate"), "total_server_s": job.get("total_server_s"),
            "notes": {t["step"]: t["note"] for t in job.get("timings", []) if t.get("note")}}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=["concept", "texture"])
    ap.add_argument("--timeout", type=float, default=1500)
    args = ap.parse_args()
    results = {}
    with httpx.Client(base_url=BASE, timeout=60) as client:
        if args.only in (None, "texture"):
            r = client.post("/texture", json={"prompt": "mossy medieval cobblestone pavement",
                                              "asset": "SmokeCobble", "seed": 1234})
            r.raise_for_status()
            results["texture"] = summarize(wait(client, r.json()["job_id"], args.timeout))
        if args.only in (None, "concept"):
            ctrl = synthetic_controls()
            params = {"prompt": "concept art of a weathered wooden crate and a brass orb, game props, "
                                "painterly, clean background", "asset": "SmokeCrate", "seed": 1234}
            r = client.post("/concept", data={"params": json.dumps(params)},
                            files={k: (f"{k}.png", v, "image/png") for k, v in ctrl.items()})
            r.raise_for_status()
            results["concept"] = summarize(wait(client, r.json()["job_id"], args.timeout))
    print(json.dumps(results, ensure_ascii=False))
    return 0 if all(v["status"] == "done" for v in results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())
