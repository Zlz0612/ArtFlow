"""ArtFlow Toolset 测试。

两种跑法：
1. 编辑器里经 Automation（MCP 的 AutomationTestToolset 也能跑）：测试名前缀 AI.ArtFlow.Toolsets；
2. 命令行把 run() 发进开着的编辑器：scripts/ue_exec.py -c "from artflow.toolsets import tests; tests.run()"
"""

from __future__ import annotations

_test_runner = None


def register_automation() -> None:
    """注册到 UE Automation（Session Frontend / AutomationTestToolset 可见）。"""
    global _test_runner
    import unreal

    from ... import compat
    compat.ensure_python_test_bridge()
    if _test_runner is None and hasattr(unreal, "PythonTestRunner"):
        _test_runner = unreal.PythonTestRunner.create(
            "AI.ArtFlow.Toolsets", unreal.PythonTestRunnerSearchOptions(root_module=__name__))


def run(pattern: str = "test_*.py", verbosity: int = 2) -> bool:
    """在当前编辑器里直接跑全部测试，返回是否全部通过。"""
    import importlib
    import sys
    import unittest

    # 每次重新导入测试模块，开发期改完测试不用重启编辑器
    # 包对象上的子模块属性也要删：否则 `from . import _fixture` 会直接拿到旧模块
    pkg = sys.modules.get(__name__) or importlib.import_module(__name__)
    for m in [m for m in sys.modules if m.startswith(__name__ + ".")]:
        del sys.modules[m]
        if hasattr(pkg, m.rsplit(".", 1)[1]):
            delattr(pkg, m.rsplit(".", 1)[1])
    suite = unittest.TestSuite()
    for name in ("test_query", "test_assets", "test_scene", "test_jobs"):
        mod = importlib.import_module(f"{__name__}.{name}")
        suite.addTests(unittest.defaultTestLoader.loadTestsFromModule(mod))
    result = unittest.TextTestRunner(stream=sys.stdout, verbosity=verbosity).run(suite)
    return result.wasSuccessful()
