"""Dify 代码节点：校验 LLM 拆出的道具清单（固定 JSON schema：../schema/props.schema.json）。

在 Dify 的 Loop 节点里运行：LLM → 本节点 → 变量赋值。ok=1 时跳出循环；ok=0 时 errors 会回填到下一轮
LLM 的提示词里，让它照着错误改（最多 3 轮）。规则与 orchestrator 的 BatchItem 一致，
在这里先拦住，避免把不合格的数据打到出图服务上才发现。

约束：Dify 沙箱里只用标准库（json / re）；入口必须是 main()，返回 dict。
"""

import json
import re

NAME_RE = re.compile(r"^[A-Z][A-Za-z0-9]{1,31}$")
CJK_RE = re.compile(r"[㐀-鿿]")
SIZES = ("small", "medium", "large")
MAX_ITEMS = 12


def _extract_json(text: str):
    """LLM 常把 JSON 包在 ```json ... ``` 里，或者前后带一句话：取第一个 { 到最后一个 }。"""
    t = (text or "").strip()
    fence = re.search(r"```(?:json)?\s*(.*?)```", t, re.S)
    if fence:
        t = fence.group(1).strip()
    start, end = t.find("{"), t.rfind("}")
    if start < 0 or end <= start:
        raise ValueError("输出里没有 JSON 对象")
    return json.loads(t[start:end + 1])


def check(data) -> list:
    errors = []
    if not isinstance(data, dict):
        return ["顶层必须是 JSON 对象 {\"items\": [...], \"style\": \"...\"}"]
    items = data.get("items")
    if not isinstance(items, list) or not items:
        return ["缺少非空数组 items"]
    if len(items) > MAX_ITEMS:
        errors.append(f"items 最多 {MAX_ITEMS} 个，现在 {len(items)} 个")
    style = data.get("style", "")
    if not isinstance(style, str) or len(style) > 300 or CJK_RE.search(style or ""):
        errors.append("style 必须是 300 字符以内的英文")
    seen = set()
    for i, it in enumerate(items):
        p = f"items[{i}]"
        if not isinstance(it, dict):
            errors.append(f"{p} 必须是对象")
            continue
        name = it.get("name", "")
        if not isinstance(name, str) or not NAME_RE.match(name):
            errors.append(f"{p}.name='{name}' 必须是 PascalCase 英文（字母开头、只含字母数字、2–32 字符），如 WoodenStool")
        elif name.lower() in seen:
            errors.append(f"{p}.name='{name}' 重复")
        else:
            seen.add(name.lower())
        zh = it.get("name_zh", "")
        if not isinstance(zh, str) or not zh or len(zh) > 20:
            errors.append(f"{p}.name_zh 必须是 1–20 字的中文名")
        prompt = it.get("prompt", "")
        if not isinstance(prompt, str) or not 10 <= len(prompt) <= 600:
            errors.append(f"{p}.prompt 必须是 10–600 字符的英文描述")
        elif CJK_RE.search(prompt):
            errors.append(f"{p}.prompt 里有中文，出图模型只认英文")
        neg = it.get("negative", "")
        if not isinstance(neg, str) or len(neg) > 400:
            errors.append(f"{p}.negative 必须是 400 字符以内的字符串")
        if it.get("size", "medium") not in SIZES:
            errors.append(f"{p}.size 只能是 {'/'.join(SIZES)}")
        extra = set(it) - {"name", "name_zh", "prompt", "negative", "size"}
        if extra:
            errors.append(f"{p} 有多余字段 {sorted(extra)}")
    return errors


def main(llm_text: str) -> dict:
    try:
        data = _extract_json(llm_text)
    except (ValueError, json.JSONDecodeError) as exc:
        return {"ok": 0, "items_json": "", "style": "", "errors": f"不是合法 JSON：{exc}"}
    errors = check(data)
    if errors:
        return {"ok": 0, "items_json": "", "style": "", "errors": "\n".join(errors[:20])}
    items = [{"name": it["name"], "name_zh": it["name_zh"], "prompt": it["prompt"].strip(),
              "negative": it.get("negative", ""), "size": it.get("size", "medium")} for it in data["items"]]
    return {"ok": 1, "items_json": json.dumps(items, ensure_ascii=False), "style": data.get("style", ""),
            "errors": ""}
