"""生成 Dify 工作流 DSL：artflow_workflow.yml（Dify 1.20.0，App DSL 0.7.0）。

为什么用脚本生成而不是只在 Dify 画布上拖：代码节点的 Python 放在 nodes/*.py 里，能在仓库里跑单元测试
（tests/test_dify_nodes.py），提示词和 schema 也能和 orchestrator 一起做代码评审；这里把它们拼进 DSL。
在 Dify 里调整画布后，再从 Dify「导出 DSL」覆盖 artflow_workflow.yml 即可（两种来源都能导入）。

执行环境：任意 Python 3.10+（不需要装包，YAML 用 UE 插件里自带的 PyYAML 副本）：
    python services/dify/build_dsl.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO / "ue/ArtFlowDemo/Plugins/ArtFlow/Content/Python/artflow/_vendor"))
import yaml  # noqa: E402

DSL_VERSION = "0.7.0"
# 默认模型：DeepSeek（国内直连、便宜、JSON 输出稳定）。用别的供应商时导入后在 LLM 节点里换模型即可
MODEL = {"provider": "langgenius/deepseek/deepseek", "name": "deepseek-v4-flash", "mode": "chat",
         "completion_params": {"temperature": 0.4, "max_tokens": 4096}}
MAX_ATTEMPTS = 3

START, CLOCK, LOOP, LOOP_START = "start", "clock", "decompose_loop", "decompose_loopstart"
LLM, VALIDATE, ASSIGN = "llm_decompose", "validate", "assign"
IF_OK, BUILD, HTTP, PARSE, END_OK, END_FAIL = "if_ok", "build_request", "submit_batch", "parse", "end_ok", "end_fail"

SYSTEM_PROMPT = """你是游戏美术组的资产策划。把美术需求单拆成「道具概念图」清单，交给 SDXL 出图。

只输出一个 JSON 对象，不要任何解释，不要 Markdown 代码块。格式（固定 schema）：
{"style": "<统一风格词，英文>", "items": [{"name": "<PascalCase 英文资产名>", "name_zh": "<中文名>", "prompt": "<英文出图描述>", "negative": "<可选，英文>", "size": "small|medium|large"}]}

规则：
1. 需求里写了数量就严格按数量；没写就给 6 个。最多 12 个。
2. name：PascalCase 英文，字母开头、只含字母数字、2–32 字符，不要 T_ / SM_ 前缀，同一批不重复。例：Tankard、AleBarrel、WallTorch。
3. prompt：英文，40–80 个词，只描述这一个物体：外形轮廓、主要材质、磨损 / 做旧、关键细节、颜色。不要写场景、人物、背景、镜头和画质词（系统会自动加「单个道具、居中、纯色背景」）。
4. 同一批道具要能放进同一个场景：时代、材质语言、做旧程度一致；彼此在外形上要有区分度。
5. style：一句英文风格词，例如 "medieval fantasy, hand-painted stylized, warm palette"。
6. size：small=手持物件，medium=家具 / 半人高，large=大型摆件。"""

USER_PROMPT = """需求单：
{{#%s.requirement#}}

用户指定的风格（可能为空，为空时由你在 style 里给出）：{{#%s.style#}}

上一轮输出的问题（第一轮为空；不为空时逐条改正，其余保持不变）：
{{#%s.errors#}}""" % (START, START, LOOP)


def code_of(name: str) -> str:
    src = (HERE / "nodes" / f"{name}.py").read_text("utf-8")
    return src


def node(id_: str, data: dict, x: int, y: int, parent: str | None = None, **extra) -> dict:
    n = {"data": {"desc": "", "selected": False, **data}, "id": id_, "position": {"x": x, "y": y},
         "positionAbsolute": {"x": x, "y": y}, "sourcePosition": "right", "targetPosition": "left",
         "type": "custom", "width": 244, "height": 90}
    if parent:
        n["parentId"] = parent
        n["zIndex"] = 1002
        n["data"].update(isInLoop=True, loop_id=parent)
    n.update(extra)
    return n


def edge(src: str, dst: str, st: str, tt: str, handle: str = "source", in_loop: str | None = None) -> dict:
    data = {"isInIteration": False, "isInLoop": bool(in_loop), "sourceType": st, "targetType": tt}
    if in_loop:
        data["loop_id"] = in_loop
    return {"data": data, "id": f"{src}-{handle}-{dst}-target", "source": src, "sourceHandle": handle,
            "target": dst, "targetHandle": "target", "type": "custom", "zIndex": 1002 if in_loop else 0}


def code_node(id_, title, name, variables, outputs, x, y, parent=None, retry=False):
    data = {"title": title, "type": "code", "code_language": "python3", "code": code_of(name),
            "variables": [{"variable": v, "value_selector": sel, "value_type": t} for v, sel, t in variables],
            "outputs": {k: {"type": t, "children": None} for k, t in outputs.items()}}
    if retry:
        data["retry_config"] = {"enabled": True, "max_retries": 1, "retry_interval": 1000}
    return node(id_, data, x, y, parent)


def build() -> dict:
    nodes = [
        node(START, {"title": "需求单", "type": "start", "variables": [
            {"variable": "requirement", "label": "需求单（自然语言）", "type": "paragraph", "required": True,
             "max_length": 4000, "options": []},
            {"variable": "style", "label": "统一风格（英文，可空）", "type": "text-input", "required": False,
             "max_length": 300, "options": []},
            {"variable": "variants", "label": "每个道具出几张（1–4）", "type": "number", "required": False,
             "options": []},
        ]}, 30, 300),
        code_node(CLOCK, "记录开始时间", "clock", [], {"t0": "number"}, 330, 300),
        node(LOOP, {"title": "LLM 拆解（schema 校验失败自动重试）", "type": "loop", "start_node_id": LOOP_START,
                    "loop_count": MAX_ATTEMPTS, "logical_operator": "and",
                    "break_conditions": [{"id": "ok-ge-1", "comparison_operator": "≥", "value": "1",
                                          "varType": "number", "variable_selector": [LOOP, "ok"]}],
                    "loop_variables": [
                        {"id": "lv-ok", "label": "ok", "var_type": "number", "value_type": "constant", "value": "0"},
                        {"id": "lv-items", "label": "items_json", "var_type": "string", "value_type": "constant", "value": ""},
                        {"id": "lv-style", "label": "style", "var_type": "string", "value_type": "constant", "value": ""},
                        {"id": "lv-errors", "label": "errors", "var_type": "string", "value_type": "constant", "value": ""},
                        {"id": "lv-attempts", "label": "attempts", "var_type": "number", "value_type": "constant", "value": "0"},
                    ], "width": 1000, "height": 260}, 630, 300, width=1000, height=260, zIndex=1),
        {"data": {"desc": "", "isInLoop": True, "selected": False, "title": "", "type": "loop-start"},
         "draggable": False, "height": 48, "id": LOOP_START, "parentId": LOOP, "position": {"x": 60, "y": 90},
         "positionAbsolute": {"x": 690, "y": 390}, "selectable": False, "sourcePosition": "right",
         "targetPosition": "left", "type": "custom-loop-start", "width": 44, "zIndex": 1002},
        node(LLM, {"title": "拆成结构化提示词", "type": "llm", "model": MODEL,
                   "prompt_template": [{"role": "system", "text": SYSTEM_PROMPT},
                                       {"role": "user", "text": USER_PROMPT}],
                   "vision": {"enabled": False, "configs": {"variable_selector": []}},
                   "memory": {"enabled": False, "window": {"enabled": False, "size": 10}},
                   "context": {"enabled": False, "variable_selector": []},
                   "structured_output": {"enabled": False},
                   # 网络 / 限流类错误由节点自身重试；格式错误由外层 Loop 带着错误信息重试
                   "retry_config": {"enabled": True, "max_retries": 2, "retry_interval": 2000}},
             160, 70, LOOP),
        code_node(VALIDATE, "校验 JSON schema", "validate_props", [("llm_text", [LLM, "text"], "string")],
                  {"ok": "number", "items_json": "string", "style": "string", "errors": "string"}, 460, 70, LOOP),
        node(ASSIGN, {"title": "写回循环变量", "type": "assigner", "version": "2", "items": [
            {"variable_selector": [LOOP, "ok"], "input_type": "variable", "operation": "over-write", "value": [VALIDATE, "ok"]},
            {"variable_selector": [LOOP, "items_json"], "input_type": "variable", "operation": "over-write", "value": [VALIDATE, "items_json"]},
            {"variable_selector": [LOOP, "style"], "input_type": "variable", "operation": "over-write", "value": [VALIDATE, "style"]},
            {"variable_selector": [LOOP, "errors"], "input_type": "variable", "operation": "over-write", "value": [VALIDATE, "errors"]},
            {"variable_selector": [LOOP, "attempts"], "input_type": "constant", "operation": "+=", "value": 1},
        ]}, 740, 70, LOOP),
        node(IF_OK, {"title": "拆解成功？", "type": "if-else", "cases": [
            {"case_id": "true", "id": "true", "logical_operator": "and", "conditions": [
                {"id": "c-ok", "comparison_operator": "≥", "value": "1", "varType": "number",
                 "variable_selector": [LOOP, "ok"]}]}]}, 1700, 300),
        code_node(BUILD, "拼批量出图请求", "build_request", [
            ("items_json", [LOOP, "items_json"], "string"), ("requirement", [START, "requirement"], "string"),
            ("style_in", [START, "style"], "string"), ("style_llm", [LOOP, "style"], "string"),
            ("variants", [START, "variants"], "number"), ("run_id", ["sys", "workflow_run_id"], "string"),
            ("t0", [CLOCK, "t0"], "number"), ("attempts", [LOOP, "attempts"], "number"),
        ], {"body": "string", "count": "number"}, 2000, 200),
        node(HTTP, {"title": "POST /batch/concepts（幂等）", "type": "http-request", "method": "post",
                    "url": "{{#env.ORCHESTRATOR_URL#}}/batch/concepts",
                    "authorization": {"type": "no-auth", "config": None},
                    "headers": "Content-Type:application/json", "params": "",
                    "body": {"type": "json", "data": [{"key": "", "type": "text", "value": "{{#%s.body#}}" % BUILD}]},
                    "timeout": {"connect": 10, "read": 60, "write": 30},
                    # 超时 / 连接失败自动重试：batch_id 不变，orchestrator 去重，重试安全
                    "retry_config": {"enabled": True, "max_retries": 3, "retry_interval": 2000}},
             2300, 200),
        code_node(PARSE, "取审核链接", "parse_response", [("status_code", [HTTP, "status_code"], "number"),
                                                          ("body", [HTTP, "body"], "string")],
                  {"review_url": "string", "batch_id": "string", "summary": "string"}, 2600, 200),
        node(END_OK, {"title": "返回审核链接", "type": "end", "outputs": [
            {"variable": "review_url", "value_selector": [PARSE, "review_url"], "value_type": "string"},
            {"variable": "batch_id", "value_selector": [PARSE, "batch_id"], "value_type": "string"},
            {"variable": "summary", "value_selector": [PARSE, "summary"], "value_type": "string"},
            {"variable": "items_json", "value_selector": [LOOP, "items_json"], "value_type": "string"},
        ]}, 2900, 200),
        node(END_FAIL, {"title": "拆解失败", "type": "end", "outputs": [
            {"variable": "error", "value_selector": [LOOP, "errors"], "value_type": "string"},
            {"variable": "attempts", "value_selector": [LOOP, "attempts"], "value_type": "number"},
        ]}, 2000, 420),
    ]
    edges = [
        edge(START, CLOCK, "start", "code"),
        edge(CLOCK, LOOP, "code", "loop"),
        edge(LOOP_START, LLM, "loop-start", "llm", in_loop=LOOP),
        edge(LLM, VALIDATE, "llm", "code", in_loop=LOOP),
        edge(VALIDATE, ASSIGN, "code", "assigner", in_loop=LOOP),
        edge(LOOP, IF_OK, "loop", "if-else"),
        edge(IF_OK, BUILD, "if-else", "code", handle="true"),
        edge(IF_OK, END_FAIL, "if-else", "end", handle="false"),
        edge(BUILD, HTTP, "code", "http-request"),
        edge(HTTP, PARSE, "http-request", "code"),
        edge(PARSE, END_OK, "code", "end"),
    ]
    return {
        "app": {"name": "ArtFlow 需求单 → 批量概念图", "mode": "workflow", "icon": "🎨", "icon_background": "#FFEAD5",
                "description": "美术需求单 → LLM 拆成结构化提示词（固定 JSON schema，失败自动重试）→ orchestrator 批量出图 → 返回审核链接",
                "use_icon_as_answer_icon": False},
        "kind": "app",
        "version": DSL_VERSION,
        "dependencies": [],
        "workflow": {
            "conversation_variables": [],
            "environment_variables": [{
                "id": "env-orchestrator-url", "name": "ORCHESTRATOR_URL", "value_type": "string",
                "value": "http://host.docker.internal:8765",
                "description": "orchestrator 地址（从 Dify 容器访问宿主机）。SSRF 代理已在 services/dify/dify.env.template 放行 host.docker.internal",
            }],
            "features": {"file_upload": {"enabled": False}, "opening_statement": "", "retriever_resource": {"enabled": False},
                         "sensitive_word_avoidance": {"enabled": False}, "speech_to_text": {"enabled": False},
                         "suggested_questions": [], "suggested_questions_after_answer": {"enabled": False},
                         "text_to_speech": {"enabled": False, "language": "", "voice": ""}},
            "graph": {"nodes": nodes, "edges": edges, "viewport": {"x": 0, "y": 0, "zoom": 0.6}},
        },
    }


def main() -> None:
    out = HERE / "artflow_workflow.yml"
    text = yaml.safe_dump(build(), allow_unicode=True, sort_keys=False, width=120)
    out.write_text("# 由 services/dify/build_dsl.py 生成；在 Dify 里改过后可直接用「导出 DSL」覆盖本文件\n" + text, "utf-8")
    print(f"wrote {out} ({len(text)} bytes)")


if __name__ == "__main__":
    main()
