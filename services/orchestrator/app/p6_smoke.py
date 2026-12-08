"""P6 冒烟 / 演示：不经过 LLM，用一份固定的「中世纪酒馆道具」清单走 orchestrator 的批量出图 → 审核 → 待导入。

用法（容器内）：
    python -m app.p6_smoke                 # 冒烟：2 个道具、15 步，自动全部通过（约 1 分钟）
    python -m app.p6_smoke --demo          # 演示数据：6 个酒馆道具、默认步数，不自动审核（留给人在审核页点）
    python -m app.p6_smoke --approve       # 跑完后自动通过全部（不经过审核页，测 UE 自动入库用）
它也验证幂等：同一个请求连续提交两次，第二次必须 deduplicated=true、不新建任务。
输出一行 JSON 汇总（Run-ArtFlow.ps1 -Mode Smoke 解析），失败则退出码 1。
"""

from __future__ import annotations

import argparse
import json
import sys
import time

import httpx

from .p2_smoke import BASE

TAVERN = [
    {"name": "Tankard", "name_zh": "木酒杯", "size": "small",
     "prompt": "wooden beer tankard made of dark oak staves bound with two hammered iron hoops, curved handle, foam rim stains, worn edges"},
    {"name": "AleBarrel", "name_zh": "麦酒桶", "size": "large",
     "prompt": "oak ale barrel lying on a wooden cradle, iron hoops, brass tap at the front, chalk tally marks, dark wet stains"},
    {"name": "TavernStool", "name_zh": "三脚凳", "size": "medium",
     "prompt": "rustic three-legged wooden tavern stool, round thick seat with knife scratches, legs joined by rough rungs"},
    {"name": "CandleHolder", "name_zh": "铁烛台", "size": "small",
     "prompt": "wrought iron candle holder with three arms, thick beeswax candles with heavy wax drips, soot on the iron"},
    {"name": "BreadBoard", "name_zh": "面包砧板", "size": "small",
     "prompt": "round wooden cutting board with a rustic loaf of bread, a wedge of cheese and a small knife, crumbs"},
    {"name": "WallLantern", "name_zh": "壁挂油灯", "size": "small",
     "prompt": "medieval iron oil lantern with a hanging hook, four glass panes clouded with soot, small flame inside"},
]
STYLE = "medieval fantasy tavern, hand-painted stylized game art, warm palette"


def wait_batch(client: httpx.Client, batch_id: str, timeout: float) -> dict:
    deadline = time.monotonic() + timeout
    while True:
        b = client.get(f"/batch/{batch_id}").json()
        c = b["counts"]
        if c["queued"] == 0 and c["running"] == 0:
            return b
        if time.monotonic() > deadline:
            raise TimeoutError(f"批次 {batch_id} 超时：{c}")
        time.sleep(3)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--approve", action="store_true")
    ap.add_argument("--variants", type=int, default=1)
    ap.add_argument("--timeout", type=float, default=3600)
    args = ap.parse_args()
    items = TAVERN if args.demo else TAVERN[:2]
    body = {"batch_id": f"smoke{int(time.time())}" if not args.demo else f"demo{int(time.time())}",
            "requirement": "需要 6 个中世纪酒馆道具（冒烟测试固定清单，不经过 LLM）",
            "style": STYLE, "items": items, "variants": args.variants, "seed": 20261208, "source": "p6_smoke"}
    if not args.demo:
        body["steps"] = 15
    with httpx.Client(base_url=BASE, timeout=60) as client:
        t0 = time.monotonic()
        first = client.post("/batch/concepts", json=body)
        first.raise_for_status()
        again = client.post("/batch/concepts", json=body).json()     # 幂等：重复提交
        bid = first.json()["batch_id"]
        b = wait_batch(client, bid, args.timeout)
        gen_s = time.monotonic() - t0
        done = [it["job_id"] for it in b["items"] if it["status"] == "done"]
        if (args.approve or not args.demo) and done:
            client.post(f"/batch/{bid}/review", json={"approve": done})
        pending = [j["job_id"] for j in client.get("/imports/pending?source=review").json() if j.get("batch_id") == bid]
        steps = {}
        for it in b["items"]:
            for t in client.get(f"/timings?job_id={it['job_id']}").json():
                if t["step"] == "comfyui_generate":
                    steps[it["job_id"]] = round(t["duration_s"], 1)
    result = {"batch_id": bid, "review_url": b["review_url"], "items": len(b["items"]), "done": len(done),
              "failed": [it["job_id"] for it in b["items"] if it["status"] != "done"],
              "dedup_ok": bool(again.get("deduplicated")) and not again.get("new_jobs"),
              "pending_after_approve": len(pending), "batch_wall_s": round(gen_s, 1), "generate_s": steps}
    print(json.dumps(result, ensure_ascii=False))
    ok = result["done"] == result["items"] and result["dedup_ok"]
    if args.approve or not args.demo:
        ok = ok and result["pending_after_approve"] == result["done"]
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
