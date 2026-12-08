"""Dify 代码节点（nodes/*.py）和 DSL 生成的单元测试。

执行环境：容器内（Run-ArtFlow.ps1 -Mode Smoke）或任意 Python 3.10+：
    python -m unittest discover -s services/dify/tests -v
"""

from __future__ import annotations

import json
import sys
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / "nodes"))
sys.path.insert(0, str(HERE))

import build_dsl  # noqa: E402
import build_request  # noqa: E402
import parse_response  # noqa: E402
import validate_props  # noqa: E402

GOOD = {"style": "medieval fantasy, hand-painted",
        "items": [{"name": "Tankard", "name_zh": "木酒杯", "prompt": "a wooden beer tankard with iron hoops", "size": "small"},
                  {"name": "AleBarrel", "name_zh": "酒桶", "prompt": "an oak ale barrel on a cradle with a brass tap"}]}


class ValidateTest(unittest.TestCase):
    def test_good_plain_and_fenced(self):
        for text in (json.dumps(GOOD, ensure_ascii=False),
                     "好的，结果如下：\n```json\n" + json.dumps(GOOD, ensure_ascii=False) + "\n```"):
            r = validate_props.main(text)
            self.assertEqual(r["ok"], 1, r["errors"])
            items = json.loads(r["items_json"])
            self.assertEqual(items[1]["size"], "medium")          # 缺省补齐
            self.assertEqual(r["style"], GOOD["style"])

    def test_errors_are_actionable(self):
        bad = {"items": [{"name": "tankard", "name_zh": "", "prompt": "木头酒杯，带铁箍的那种样子", "size": "tiny", "x": 1},
                         {"name": "Tankard", "name_zh": "酒杯", "prompt": "a wooden tankard with hoops"},
                         {"name": "TANKARD", "name_zh": "酒杯", "prompt": "a wooden tankard with hoops"}]}
        r = validate_props.main(json.dumps(bad, ensure_ascii=False))
        self.assertEqual(r["ok"], 0)
        for frag in ("PascalCase", "name_zh", "中文", "size", "多余字段", "重复"):
            self.assertIn(frag, r["errors"])

    def test_not_json(self):
        r = validate_props.main("抱歉，我无法完成")
        self.assertEqual(r["ok"], 0)
        self.assertIn("JSON", r["errors"])

    def test_too_many(self):
        many = {"items": [{"name": f"Prop{i}", "name_zh": "道具", "prompt": "a simple wooden crate prop"} for i in range(13)]}
        self.assertIn("最多 12", validate_props.main(json.dumps(many))["errors"])


class BuildAndParseTest(unittest.TestCase):
    def test_build_request(self):
        items_json = validate_props.main(json.dumps(GOOD))["items_json"]
        r = build_request.main(items_json, "需要 2 个酒馆道具", "", "llm style", 2,
                               "6f1c2a9e-1111-2222-3333-444455556666", time.time() - 3, 2)
        body = json.loads(r["body"])
        self.assertEqual(body["batch_id"], "6f1c2a9e-1111-2222-3333-444455556666")
        self.assertEqual(body["style"], "llm style")              # 用户没填风格才用 LLM 的
        self.assertEqual(body["variants"], 2)
        self.assertEqual(r["count"], 4)
        self.assertGreaterEqual(body["llm"]["duration_s"], 3)
        self.assertEqual(json.loads(build_request.main(items_json, "", "user style", "x", None, "r", 0, 0)["body"])["style"],
                         "user style")

    def test_parse_response(self):
        body = json.dumps({"review_url": "http://127.0.0.1:8765/review/batch_x", "batch_id": "batch_x",
                           "counts": {"queued": 5, "running": 1}, "items": [{}] * 6, "deduplicated": False})
        r = parse_response.main(202, body)
        self.assertEqual(r["batch_id"], "batch_x")
        self.assertIn("6 张", r["summary"])
        with self.assertRaises(ValueError):
            parse_response.main(422, '{"detail": "bad"}')


class DslTest(unittest.TestCase):
    def test_graph_consistency(self):
        dsl = build_dsl.build()
        g = dsl["workflow"]["graph"]
        ids = {n["id"] for n in g["nodes"]}
        for e in g["edges"]:
            self.assertIn(e["source"], ids)
            self.assertIn(e["target"], ids)
        # 每个代码节点的 main() 参数和 DSL 里声明的输入变量一致
        import inspect
        for n in g["nodes"]:
            d = n["data"]
            if d["type"] == "code":
                ns: dict = {}
                exec(d["code"], ns)  # noqa: S102  仓库里自己的节点代码
                params = list(inspect.signature(ns["main"]).parameters)
                self.assertEqual(params, [v["variable"] for v in d["variables"]], d["title"])
        self.assertEqual(dsl["version"], build_dsl.DSL_VERSION)


if __name__ == "__main__":
    unittest.main()
