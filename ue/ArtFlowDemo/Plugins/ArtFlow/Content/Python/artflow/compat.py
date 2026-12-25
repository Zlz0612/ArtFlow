"""引擎版本差异集中放这里，其他模块不要自己判断版本（当前支持 UE 5.8 / 5.9）。

原则：能探测接口是否存在就探测，探测不了的（例如 Toolset 工具的参数名）才比版本号。
差异清单和新增版本的步骤见 docs/engine_versions.md。
"""

from __future__ import annotations

import re

import unreal


def engine_version() -> tuple[int, int]:
    """(主版本, 次版本)，例如 (5, 9)。"""
    m = re.match(r"(\d+)\.(\d+)", unreal.SystemLibrary.get_engine_version())
    return int(m.group(1)), int(m.group(2))


# ------------------------------------------------------------------ UMG 控件树编辑
class _UmgToolSet:
    """UE 5.8：UMGToolSet 插件。函数没有开放成 Python 方法，只能用 call_method 按名字调。"""

    def __init__(self):
        self._t = unreal.get_default_object(unreal.UMGToolSet)

    def create_blueprint(self, folder: str, name: str, parent_class):
        return self._t.call_method("CreateWidgetBlueprint", (folder, name, parent_class.static_class()))

    def add_widget(self, bp, widget_class, name: str, parent=None):
        return self._t.call_method("AddWidget", (bp, widget_class.static_class(), name, parent, -1))

    def set_is_variable(self, bp, widget, flag: bool) -> None:
        self._t.call_method("ToggleWidgetAsVariable", (bp, widget, flag))

    def get_widgets(self, bp) -> list:
        return list(self._t.call_method("GetWidgets", (bp,)).get_editor_property("widgets"))

    def remove_widget(self, bp, widget) -> None:
        self._t.call_method("RemoveWidget", (bp, widget))

    def compile(self, bp) -> bool:
        return self._t.call_method("CompileWidgetBlueprint", (bp,)) is not False


class _UmgSubsystem:
    """UE 5.9：UMGToolSet 插件被移除，同一组函数并入 WidgetBlueprintEditorSubsystem，AddWidget 改名。"""

    def __init__(self):
        self._t = unreal.get_editor_subsystem(unreal.WidgetBlueprintEditorSubsystem)

    def create_blueprint(self, folder: str, name: str, parent_class):
        return self._t.create_widget_blueprint(folder, name, parent_class)

    def add_widget(self, bp, widget_class, name: str, parent=None):
        return self._t.create_and_add_widget(bp, widget_class, name, parent, -1)

    def set_is_variable(self, bp, widget, flag: bool) -> None:
        self._t.toggle_widget_as_variable(bp, widget, flag)

    def get_widgets(self, bp) -> list:
        return list(self._t.get_widgets(bp).get_editor_property("widgets"))

    def remove_widget(self, bp, widget) -> None:
        self._t.remove_widget(bp, widget)

    def compile(self, bp) -> bool:
        return self._t.compile_widget_blueprint(bp) is not False


def umg():
    """返回当前引擎的控件树编辑接口。add_widget / get_widgets 的元素都是 UMGWidgetInfo（widget / slot / ...）。"""
    if hasattr(unreal, "UMGToolSet"):
        return _UmgToolSet()
    if hasattr(getattr(unreal, "WidgetBlueprintEditorSubsystem", None), "create_and_add_widget"):
        return _UmgSubsystem()
    raise RuntimeError("[ArtFlow] 当前引擎没有可用的 UMG 编辑接口："
                       "5.8 需要启用 All Toolsets 插件，其他版本见 docs/engine_versions.md")


# ------------------------------------------------------------------ Niagara Toolset
def niagara_renderer_arg() -> str:
    """SetRendererData 里「哪个渲染器」的参数名：5.8 是 renderer，5.9 改成 rendererRef。"""
    return "rendererRef" if engine_version() >= (5, 9) else "renderer"


# ------------------------------------------------------------------ Python 测试接入 UE Automation
def ensure_python_test_bridge() -> None:
    """5.9 起 PythonTestRunner 要先登记桥接类，引擎自己的桥接模块在导入时登记。

    插件的 init_unreal.py 执行顺序不固定，所以注册测试前主动导入一次；5.8 没有这个模块，也不需要。"""
    try:
        import _unittest_runner.unittest_runner_bridge  # noqa: F401
    except ImportError:
        pass


# ------------------------------------------------------------------ 材质统计
def material_statistics(material):
    """返回 MaterialStatistics；着色器编译失败时返回 None。

    编译失败时 5.8 返回 instructions=0、samplers=-1 的空统计，5.9 改为抛 RuntimeError。
    其他异常（例如 -nullrhi 没有渲染器）照常抛出，不能当成「材质编译失败」报给用户。"""
    try:
        stats = unreal.MaterialEditingLibrary.get_statistics(material)
    except RuntimeError as exc:
        if "failed to compile" in str(exc):   # 引擎源码里写死的英文，不随编辑器语言变
            return None
        raise
    return stats if int(stats.get_editor_property("num_samplers")) >= 0 else None
