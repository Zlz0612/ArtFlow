"""ArtFlow UE 侧 Python 工具库。

约束（见仓库 CLAUDE.md 第 2.2 节）：
- 只用标准库和 unreal 模块，不往引擎 Python 里 pip 装包；
- 写资产 / 改场景一律包在 unreal.ScopedEditorTransaction 里；
- 网络请求放后台线程，结果回到游戏线程（slate tick 回调）再处理。
"""

import unreal

__version__ = "0.4.0"


def log(msg: str) -> None:
    unreal.log(f"[ArtFlow] {msg}")


def log_warning(msg: str) -> None:
    unreal.log_warning(f"[ArtFlow] {msg}")


def on_editor_startup() -> None:
    """由 init_unreal.py 调用。"""
    log(f"v{__version__} loaded (UE {unreal.SystemLibrary.get_engine_version()})")

    from . import client

    # P1：保存时规范检查（Data Validation）与 Tools 菜单；失败只记日志，不影响其他功能
    try:
        from .validation import data_validation

        data_validation.register()
    except Exception as exc:  # noqa: BLE001
        log_warning(f"Data Validation 验证器注册失败：{exc!r}")
    try:
        from . import ui

        ui.register_menus()
    except Exception as exc:  # noqa: BLE001
        log_warning(f"菜单注册失败：{exc!r}")

    # P5：把 ArtFlow 工具注册到 ToolsetRegistry，经 Unreal MCP 开放给 LLM
    try:
        from . import toolsets

        n = toolsets.register()
        if n:
            log(f"Agent 工具已注册：{n} 个（5 个 Toolset）")
    except Exception as exc:  # noqa: BLE001
        log_warning(f"Agent 工具注册失败：{exc!r}")

    # P6：后台拉取器（审核通过的图自动入库）。开关存在 Saved/ArtFlow/autoimport.json，默认关闭
    try:
        from . import autoimport

        imp = autoimport.get()
        log(f"自动入库：{'已开启' if imp.enabled else '未开启'}（Tools > ArtFlow：需求单入库面板里切换）")
    except Exception as exc:  # noqa: BLE001
        log_warning(f"自动入库启动失败：{exc!r}")

    # 后台探测 orchestrator 是否在线，不阻塞编辑器启动；服务没开只是提示，不算错误
    def _report(result: dict) -> None:
        if result.get("ok"):
            body = result["body"]
            comfy = body.get("comfyui", {})
            log(f"orchestrator 在线：{client.get_base_url()}，档位={body.get('profile')}，"
                f"ComfyUI={'在线' if comfy.get('ok') else '离线'}")
        else:
            log_warning(f"orchestrator 不在线（{client.get_base_url()}）：{result.get('error')}。"
                        f"需要时运行 scripts/Run-ArtFlow.ps1 -Mode Run")

    client.check_health_async(_report)
