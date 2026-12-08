"""Dify 代码节点：把校验过的道具清单拼成 orchestrator POST /batch/concepts 的请求体。

- batch_id 用 Dify 的 workflow_run_id：同一次运行里 HTTP 节点重试（超时、网络抖动）会带同一个 batch_id，
  orchestrator 按 batch_id + 序号去重，不会重复出图；
- 用户填的风格词优先，没填才用 LLM 建议的；
- llm 字段把「拆解」这一步的耗时和重试次数带给 orchestrator 记进耗时表（step=llm_decompose）。
"""

import json
import time


def main(items_json: str, requirement: str, style_in: str, style_llm: str, variants: float,
         run_id: str, t0: float, attempts: float) -> dict:
    items = json.loads(items_json)
    try:
        v = int(variants or 1)
    except (TypeError, ValueError):
        v = 1
    body = {
        "batch_id": run_id,
        "requirement": requirement,
        "style": (style_in or "").strip() or (style_llm or "").strip(),
        "items": items,
        "variants": max(1, min(4, v)),
        "source": "dify",
        "llm": {"model": "dify", "attempts": max(1, int(attempts or 1)),
                "duration_s": round(max(0.0, time.time() - float(t0 or time.time())), 2)},
    }
    return {"body": json.dumps(body, ensure_ascii=False), "count": len(items) * body["variants"]}
