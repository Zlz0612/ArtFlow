"""开发期：在开着的编辑器里热重载 ArtFlow 的 Agent 工具（改完 artflow/toolsets 下的代码后用）。

执行环境：编辑器内（通过 scripts/ue_exec.py 发进去；5.9 的路径是 Python3\\3.13\\Win64）：
    & "$env:UE_ROOT\\Engine\\Binaries\\ThirdParty\\Python3\\Win64\\python.exe" scripts\\ue_exec.py -f scripts\\ue_reload_toolsets.py

为什么不能直接 importlib.reload：Toolset 是 uclass，重复定义后注册表里会留下指向旧类的条目，
MCP 调用会报 "Invalid Toolset Class"。这里先按类名注销所有 ArtFlow Toolset，再用引擎的
toolset_registry.reload_module 重载并重新注册。
"""

import sys

import toolset_registry
import unreal

for cls in list(unreal.ToolsetDefinition.__subclasses__()):
    if cls.__name__.startswith("ArtFlow"):
        try:
            unreal.ToolsetRegistry.unregister_toolset_class(cls)
        except Exception:  # noqa: BLE001  已经失效的旧类注销不掉，忽略
            pass

import artflow.toolsets  # noqa: E402

toolset_registry.reload_module(artflow.toolsets)
# 测试模块不含 Toolset 类，直接丢掉，下次 tests.run() 时重新导入
for name in [m for m in sys.modules if m.startswith("artflow.toolsets.tests")]:
    del sys.modules[name]
# 包对象上的 tests 属性也要删，否则 register() 里的 `from . import tests` 拿到旧模块，
# Automation 测试注册到旧模块上，MCP 的 AutomationTestToolset 就找不到 AI.ArtFlow.Toolsets
if hasattr(artflow.toolsets, "tests"):
    delattr(artflow.toolsets, "tests")
import artflow.toolsets as t  # noqa: E402

print(f"[ArtFlow] Agent 工具已重新注册：{t.register()} 个")
