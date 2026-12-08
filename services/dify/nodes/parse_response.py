"""Dify 代码节点：解析 orchestrator 的批量出图响应，产出审核链接。

HTTP 节点本身不会因为 4xx / 5xx 失败，这里检查状态码，不对就抛异常让这个节点标红——
在 Dify 的运行记录里能直接看到 orchestrator 返回的错误，修好后可以单独重跑这一步。
"""

import json


def main(status_code: float, body: str) -> dict:
    code = int(status_code or 0)
    if code not in (200, 202):
        raise ValueError(f"orchestrator 返回 HTTP {code}：{(body or '')[:500]}")
    data = json.loads(body)
    c = data.get("counts", {})
    total = len(data.get("items", []))
    how = "（重复提交，已去重，没有重新出图）" if data.get("deduplicated") else ""
    summary = (f"已提交 {total} 张概念图{how}，正在出图 {c.get('queued', 0) + c.get('running', 0)} 张。"
               f"打开审核页勾选通过后，UE 会自动入库。")
    return {"review_url": data["review_url"], "batch_id": data["batch_id"], "summary": summary}
