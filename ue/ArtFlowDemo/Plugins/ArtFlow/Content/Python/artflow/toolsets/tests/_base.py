"""测试基类：夹具 + 「工具应当报错」断言 + 走 JSON 的调用（和 MCP 走的是同一条路径）。"""

from __future__ import annotations

import contextlib
import json
import unittest

import unreal
from toolset_registry.tool_call_impl import tool_raising_exceptions

from . import _fixture


class ArtFlowToolTestCase(unittest.TestCase):
    fx: dict = {}

    @classmethod
    def setUpClass(cls):
        cls.fx = _fixture.build()

    @classmethod
    def tearDownClass(cls):
        _fixture.cleanup()

    @contextlib.contextmanager
    def assertToolRaises(self, contains: str = ""):
        """工具里 raise 的异常会被 ufunction 包成 RuntimeError；contains 用来核对报错信息里有关键提示。"""
        with tool_raising_exceptions(), self.assertRaises(RuntimeError) as cm:
            yield cm
        if contains:
            self.assertIn(contains, str(cm.exception))

    def call_json(self, cls, tool: str, args: dict):
        """经 ToolsetRegistry.execute_tool 用 JSON 调用（MCP 也是这条路径），返回 returnValue；出错时 fail。"""
        name = f"{cls.__module__}.{cls.__name__}"
        r = unreal.ToolsetRegistry.execute_tool(name, tool, json.dumps(args, ensure_ascii=False))
        self.assertTrue(r.is_complete, f"{tool} 没有同步完成")
        self.assertFalse(r.error, f"{tool} 出错：{r.error}")
        return json.loads(r.value or "{}").get("returnValue")

    def call_json_error(self, cls, tool: str, args: dict) -> str:
        """同 call_json，但期望出错，返回错误信息。"""
        name = f"{cls.__module__}.{cls.__name__}"
        r = unreal.ToolsetRegistry.execute_tool(name, tool, json.dumps(args, ensure_ascii=False))
        self.assertTrue(r.error, f"{tool} 应当报错，但返回了 {r.value}")
        return r.error

    @staticmethod
    def ref(obj) -> dict:
        return {"refPath": obj.get_path_name()}
