"""面板统一样式：UMG 控件默认 24 号字，放进编辑器面板太大；这里把整棵控件树统一成编辑器常用字号。

EUW 资产里不存样式（可以随时用 MCP 重建），样式在面板打开和列表刷新时由 Python 套用。
"""

from __future__ import annotations

import unreal

FONT_SIZE = 10
_INPUT_TEXT = unreal.LinearColor(0.05, 0.05, 0.05, 1.0)


def _children(w) -> list:
    if isinstance(w, unreal.PanelWidget):
        return list(w.get_all_children() or [])
    if isinstance(w, unreal.ContentWidget):
        c = w.get_content()
        return [c] if c is not None else []
    return []


def _font(font, size: int):
    font.set_editor_property("size", float(size))
    return font


def style_widget(w, size: int = FONT_SIZE) -> None:
    if isinstance(w, unreal.TextBlock):
        w.set_font(_font(w.get_editor_property("font"), size))
    elif isinstance(w, unreal.EditableTextBox):
        style = w.get_editor_property("widget_style")
        ts = style.get_editor_property("text_style")
        ts.set_editor_property("font", _font(ts.get_editor_property("font"), size))
        style.set_editor_property("text_style", ts)
        style.set_editor_property("foreground_color", unreal.SlateColor(_INPUT_TEXT))
        w.set_editor_property("widget_style", style)
    elif isinstance(w, unreal.ComboBoxString):
        w.set_editor_property("font", _font(w.get_editor_property("font"), size))


def style_tree(root, size: int = FONT_SIZE) -> int:
    """递归套用样式，返回处理的控件数。"""
    n, stack = 0, [root]
    while stack:
        w = stack.pop()
        if w is None:
            continue
        style_widget(w, size)
        n += 1
        stack.extend(_children(w))
    return n


def root_of(widget) -> object:
    """从任一控件往上找到控件树的根。"""
    top = widget
    while top.get_parent() is not None:
        top = top.get_parent()
    return top
