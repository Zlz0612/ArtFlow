"""面板事件绑定：保证回调不会被 UE 垃圾回收。

add_callable 会给 Python 函数建一个 UObject 代理，按钮的 delegate 只弱引用它。引擎只在「delegate 的 Python
包装对象还活着」时才替它保活（PythonScriptPlugin 的 PyReferenceCollector.cpp）；而 btn.on_clicked 每次返回的是
临时包装，用完就没了。下一次 GC 之后按钮点了没反应，is_bound() 却仍然返回 True。

所以绑定后留一份 delegate 的副本。不直接留 btn.on_clicked 本身：它指向按钮的内存，换关卡、关面板后会悬空。
"""

from __future__ import annotations

_KEEP: dict[str, list] = {}


def bind_event(scope: str, delegate, fn) -> None:
    """scope 用来成组释放：重新打开面板、重建列表之前调 release_events(scope)。

    先清空再绑：面板已经开着时再次打开，拿到的是同一个控件实例，不清空会点一次触发两次。
    面板资产里没有蓝图逻辑，每个事件只有这一个处理函数。"""
    delegate.clear()
    delegate.add_callable(fn)
    _KEEP.setdefault(scope, []).append(delegate.copy())


def release_events(scope: str) -> None:
    _KEEP.pop(scope, None)
