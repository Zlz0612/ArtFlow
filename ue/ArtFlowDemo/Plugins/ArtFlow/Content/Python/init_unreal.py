"""ArtFlow 插件启动入口。

UE 的 Python 插件会在编辑器启动时自动执行所有已挂载 Content/Python 目录下的 init_unreal.py。
这里只做两件事：导入 artflow 包、调用它的启动钩子。具体逻辑都在 artflow 包里。
"""

import unreal

try:
    import artflow

    artflow.on_editor_startup()
except Exception as exc:  # 启动失败只记日志，不能让编辑器起不来
    unreal.log_error(f"[ArtFlow] 加载失败: {exc!r}")
