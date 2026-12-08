"""通过 Dify 的 Workflow API 跑一次「需求单 → LLM 拆解 → 批量出图」，可选等出图完成。

执行环境：PowerShell（Windows）里的任意 Python 3.10+，只用标准库。
需要：Dify 已启动（Run-ArtFlow.ps1 -Mode DifyUp）、工作流已导入并发布、LLM Key 已在 Dify 里填好、
      仓库根目录 .env 里填了 DIFY_APP_KEY（工作流「访问 API」页面生成的 app-xxx 密钥）。

    python scripts/dify_smoke.py --quick                       # 冒烟：2 个道具，只等 Dify 返回审核链接
    python scripts/dify_smoke.py --demo --wait                 # 演示：「需要 6 个中世纪酒馆道具」，等全部出图
    python scripts/dify_smoke.py --text "需要 4 个海盗船道具" --variants 2

输出一行 JSON（Run-ArtFlow.ps1 -Mode Smoke 解析）；失败退出码 1。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
DEMO_TEXT = "需要 6 个中世纪酒馆道具：吧台上和角落里会出现的小物件和家具，风格统一，适合放进同一个酒馆场景。"
QUICK_TEXT = "需要 2 个中世纪酒馆道具（冒烟测试）。"


def read_env(path: Path) -> dict:
    out = {}
    if path.is_file():
        for line in path.read_text("utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"')
    return out


def log(msg: str) -> None:
    """进度写到 stderr，stdout 只留最后一行 JSON（Run-ArtFlow.ps1 Smoke 会解析它）。"""
    print(f"[dify_smoke] {msg}", file=sys.stderr, flush=True)


def http(method: str, url: str, body=None, headers=None, timeout=60.0):
    data = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers={"Content-Type": "application/json", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, {"error": exc.read().decode("utf-8", "replace")[:1000]}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--quick", action="store_true")
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--text", default="")
    ap.add_argument("--style", default="")
    ap.add_argument("--variants", type=int, default=1)
    ap.add_argument("--wait", action="store_true", help="等 orchestrator 把这一批图全部出完")
    ap.add_argument("--timeout", type=float, default=3600)
    args = ap.parse_args()

    env = {**read_env(REPO / ".env"), **os.environ}
    key = env.get("DIFY_APP_KEY", "")
    if not key:
        print(json.dumps({"ok": False, "error": "缺少 DIFY_APP_KEY（.env）"}, ensure_ascii=False))
        return 1
    dify = env.get("DIFY_API_URL", f"http://127.0.0.1:{env.get('DIFY_PORT', '8090')}").rstrip("/")
    orch = f"http://127.0.0.1:{env.get('ORCHESTRATOR_PORT', '8765')}"
    text = args.text or (DEMO_TEXT if args.demo else QUICK_TEXT)

    t0 = time.time()
    log(f"调用 Dify 工作流（LLM 拆解需求单，通常 5–30 秒）：{dify}")
    status, res = http("POST", f"{dify}/v1/workflows/run",
                       {"inputs": {"requirement": text, "style": args.style, "variants": args.variants},
                        "response_mode": "blocking", "user": "artflow-smoke"},
                       {"Authorization": f"Bearer {key}"}, timeout=300)
    dify_s = round(time.time() - t0, 1)
    data = (res or {}).get("data", {})
    out = data.get("outputs") or {}
    result = {"ok": status == 200 and data.get("status") == "succeeded" and bool(out.get("review_url")),
              "http": status, "workflow_status": data.get("status"), "dify_s": dify_s,
              "run_id": data.get("workflow_run_id") or res.get("workflow_run_id"),
              "review_url": out.get("review_url"), "batch_id": out.get("batch_id"),
              "summary": out.get("summary"), "error": data.get("error") or out.get("error") or res.get("error")}
    if out.get("items_json"):
        result["items"] = [i["name"] for i in json.loads(out["items_json"])]

    if result["ok"]:
        log(f"Dify 完成（{dify_s}s）：{', '.join(result.get('items', []))}")
        log(f"审核页：{result['review_url']}")
    else:
        log(f"Dify 失败（{dify_s}s）：{result['error']}")

    if result["ok"] and args.wait:
        log("等待出图（8GB 卡每张约 40–90 秒；Ctrl+C 只停止等待，不影响出图）")
        deadline = time.time() + args.timeout
        last = None
        while time.time() < deadline:
            _, b = http("GET", f"{orch}/batch/{result['batch_id']}")
            c = (b or {}).get("counts", {})
            cur = (c.get("done"), c.get("failed"), c.get("running"), c.get("queued"))
            if c and cur != last:
                last = cur
                log(f"  {round(time.time() - t0)}s  完成 {c.get('done', 0)}  失败 {c.get('failed', 0)}"
                    f"  出图中 {c.get('running', 0)}  排队 {c.get('queued', 0)}")
            if c and not c.get("queued") and not c.get("running"):
                result["generated"] = c.get("done")
                result["failed"] = c.get("failed")
                break
            time.sleep(5)
        result["submit_to_generated_s"] = round(time.time() - t0, 1)
        result["ok"] = result.get("failed") == 0 and bool(result.get("generated"))
    print(json.dumps(result, ensure_ascii=False))
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
