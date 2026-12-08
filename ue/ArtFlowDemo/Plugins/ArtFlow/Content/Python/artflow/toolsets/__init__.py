"""ArtFlow 的 AI Toolset：注册到 ToolsetRegistry，经 Unreal MCP 开放给 Claude Code 等客户端。

分组：
    query     ArtFlowQueryTools     只读查询
    assets    ArtFlowAssetTools     资产处理（材质实例 / 网格 / 贴图 / 存盘）
    scene     ArtFlowSceneTools     场景操作（摆放 / 变换 / 替换 / 删除）
    generate  ArtFlowGenerateTools  生成请求（异步，立即返回）
    jobs      ArtFlowJobTools       任务、规范检查、耗时、计划与撤销

注册时机：artflow.on_editor_startup()。开发期热重载：
    import toolset_registry, artflow.toolsets as t; toolset_registry.reload_module(t)
"""

from __future__ import annotations

import unreal

_registration = None


def toolset_classes() -> list:
    from . import assets, generate, jobs, query, scene
    return [query.ArtFlowQueryTools, assets.ArtFlowAssetTools, scene.ArtFlowSceneTools,
            generate.ArtFlowGenerateTools, jobs.ArtFlowJobTools]


def register() -> int:
    """注册全部 ArtFlow Toolset，返回工具总数。ToolsetRegistry 插件没启用时返回 0。"""
    global _registration
    if not getattr(unreal, "ToolsetRegistry", None) or not unreal.ToolsetRegistry.is_available():
        unreal.log_warning("[ArtFlow] ToolsetRegistry 不可用（插件没启用？），跳过 Agent 工具注册")
        return 0
    from toolset_registry.registration import Registration
    classes = toolset_classes()
    if _registration is not None:
        _registration.unregister()
    _registration = Registration(classes)
    _registration.register()
    try:  # 测试挂到 UE Automation（AI.ArtFlow.Toolsets），MCP 的 AutomationTestToolset 也能跑
        from . import tests
        tests.register_automation()
    except Exception as exc:  # noqa: BLE001  测试注册失败不影响工具本身
        unreal.log_warning(f"[ArtFlow] Toolset 测试注册失败：{exc!r}")
    return tool_count(classes)


def unregister() -> None:
    global _registration
    if _registration is not None:
        _registration.unregister()
        _registration = None


def tool_count(classes=None) -> int:
    import json
    n = 0
    for cls in classes or toolset_classes():
        schema = unreal.ToolsetRegistry.get_toolset_json_schema(cls.static_class()) or "{}"
        n += len(json.loads(schema).get("tools", []))
    return n
