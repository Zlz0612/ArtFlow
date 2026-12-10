"""面板统一样式：配色、字号、圆角画刷，以及运行时动态生成的行 / 徽标 / 状态条。

- 静态布局（卡片、标题栏、按钮配色、输入框样式）由 artflow/ui_build.py 写进 EUW 资产，可随时重建。
- 动态内容（任务记录行、问题列表行、状态条颜色）在这里生成，和 ui_build 共用同一套配色。

颜色一律是线性空间的 LinearColor 分量（UMG 直接使用线性值）。
"""

from __future__ import annotations

import unreal

FONT_SIZE = 10
_UMG_DEFAULT_FONT = 24.0   # UMG 新建控件的默认字号；只有还是这个值的控件才统一成 FONT_SIZE

# ---------------------------------------------------------------- 配色（线性值）
BG = (0.012, 0.012, 0.012)          # 面板底色
HEADER = (0.006, 0.006, 0.006)      # 标题栏
CARD = (0.024, 0.024, 0.024)        # 卡片
CARD_LINE = (0.045, 0.045, 0.045)   # 卡片描边
ROW = (0.032, 0.032, 0.032)         # 列表行（交替色）
INPUT = (0.004, 0.004, 0.004)       # 输入框底
INPUT_LINE = (0.06, 0.06, 0.06)
TEXT = (0.80, 0.80, 0.80)
TITLE = (0.95, 0.95, 0.95)
MUTED = (0.30, 0.30, 0.30)
ACCENT = (0.01, 0.26, 0.72)         # 主按钮 / 进行中
ACCENT_HOVER = (0.02, 0.34, 0.90)
ACCENT_PRESS = (0.005, 0.18, 0.52)
BUTTON = (0.050, 0.050, 0.050)
BUTTON_HOVER = (0.080, 0.080, 0.080)
BUTTON_PRESS = (0.030, 0.030, 0.030)
OK = (0.10, 0.50, 0.12)
WARN = (0.85, 0.42, 0.03)
ERROR = (0.80, 0.09, 0.07)
INFO = (0.12, 0.36, 0.85)

TONES = {"idle": MUTED, "busy": ACCENT_HOVER, "ok": OK, "warn": WARN, "error": ERROR, "info": INFO}


def lc(rgb, a: float = 1.0) -> unreal.LinearColor:
    return unreal.LinearColor(rgb[0], rgb[1], rgb[2], a)


def sc(rgb, a: float = 1.0) -> unreal.SlateColor:
    return unreal.SlateColor(lc(rgb, a))


def rounded(rgb, radius: float = 4.0, outline=None, width: float = 1.0) -> unreal.SlateBrush:
    """圆角纯色画刷。"""
    b = unreal.SlateBrush()
    b.set_editor_property("draw_as", unreal.SlateBrushDrawType.ROUNDED_BOX)
    b.set_editor_property("tint_color", sc(rgb))
    o = unreal.SlateBrushOutlineSettings()
    o.set_editor_property("corner_radii", unreal.Vector4(radius, radius, radius, radius))
    o.set_editor_property("rounding_type", unreal.SlateBrushRoundingType.FIXED_RADIUS)
    if outline is not None:
        o.set_editor_property("color", sc(outline))
        o.set_editor_property("width", width)
    b.set_editor_property("outline_settings", o)
    return b


def font(base, size: float, bold: bool = False):
    base.set_editor_property("size", float(size))
    base.set_editor_property("typeface_font_name", "Bold" if bold else "Regular")
    return base


def set_text_style(t, size: float = FONT_SIZE, rgb=TEXT, bold: bool = False, wrap: bool = False) -> None:
    t.set_font(font(t.get_editor_property("font"), size, bold))
    t.set_color_and_opacity(sc(rgb))
    if wrap:
        t.set_auto_wrap_text(True)


MENU = (0.016, 0.016, 0.016)        # 下拉菜单底色


def style_combo(w, size: float = FONT_SIZE) -> None:
    """下拉框：深色按钮 + 深色弹出菜单 + 浅色文字，悬停灰、选中蓝。

    UMG 默认是浅灰按钮黑字、弹出菜单黑底黑字，在编辑器里几乎看不清。
    样式只在控件构建时生效：动态创建的下拉框必须在加入控件树之前调用。
    """
    w.set_editor_property("font", font(w.get_editor_property("font"), size))
    w.set_editor_property("foreground_color", sc(TEXT))
    w.set_editor_property("content_padding", unreal.Margin(6, 2, 4, 2))

    ws = w.get_editor_property("widget_style")
    cbs = ws.get_editor_property("combo_button_style")
    bs = cbs.get_editor_property("button_style")
    bs.set_editor_property("normal", rounded(INPUT, 3, INPUT_LINE))
    bs.set_editor_property("hovered", rounded(BUTTON, 3, MUTED))
    bs.set_editor_property("pressed", rounded(INPUT, 3, ACCENT_HOVER))
    bs.set_editor_property("disabled", rounded(INPUT, 3, CARD_LINE))
    for key in ("normal_foreground", "hovered_foreground", "pressed_foreground"):
        bs.set_editor_property(key, sc(TEXT))
    bs.set_editor_property("disabled_foreground", sc(MUTED))
    cbs.set_editor_property("button_style", bs)
    arrow = cbs.get_editor_property("down_arrow_image")
    arrow.set_editor_property("tint_color", sc(TEXT))
    cbs.set_editor_property("down_arrow_image", arrow)
    cbs.set_editor_property("menu_border_brush", rounded(MENU, 4, INPUT_LINE))
    cbs.set_editor_property("menu_border_padding", unreal.Margin(3, 3, 3, 3))
    ws.set_editor_property("combo_button_style", cbs)
    ws.set_editor_property("menu_row_padding", unreal.Margin(8, 4, 8, 4))
    w.set_editor_property("widget_style", ws)

    it = w.get_editor_property("item_style")
    for key in ("even_row_background_brush", "odd_row_background_brush"):
        it.set_editor_property(key, rounded(MENU, 3))
    for key in ("even_row_background_hovered_brush", "odd_row_background_hovered_brush",
                "inactive_hovered_brush"):
        it.set_editor_property(key, rounded(BUTTON_HOVER, 3))
    for key in ("active_brush", "active_hovered_brush", "inactive_brush",
                "active_highlighted_brush", "inactive_highlighted_brush"):
        it.set_editor_property(key, rounded(ACCENT, 3))
    it.set_editor_property("text_color", sc(TEXT))
    it.set_editor_property("selected_text_color", sc(TITLE))
    w.set_editor_property("item_style", it)


def style_input_box(w, size: float = FONT_SIZE) -> None:
    """深色输入框（EditableTextBox）。"""
    w.set_editor_property("widget_style", input_style(w.get_editor_property("widget_style"), size))


def style_button(w, kind: str = "normal", pad=(12, 4, 12, 4)) -> None:
    """圆角按钮：primary 蓝底，normal 深灰描边。"""
    base, hover, press = {
        "primary": (ACCENT, ACCENT_HOVER, ACCENT_PRESS),
        "normal": (BUTTON, BUTTON_HOVER, BUTTON_PRESS),
    }[kind]
    st = w.get_editor_property("widget_style")
    st.set_editor_property("normal", rounded(base, 4, CARD_LINE if kind == "normal" else None))
    st.set_editor_property("hovered", rounded(hover, 4, INPUT_LINE if kind == "normal" else None))
    st.set_editor_property("pressed", rounded(press, 4))
    st.set_editor_property("disabled", rounded(BUTTON_PRESS, 4))
    l, t, r, b = pad
    st.set_editor_property("normal_padding", unreal.Margin(l, t, r, b))
    st.set_editor_property("pressed_padding", unreal.Margin(l, t + 1, r, b - 1))
    w.set_editor_property("widget_style", st)


def input_style(st, size=10):
    for key in ("background_image_normal", "background_image_hovered", "background_image_read_only"):
        st.set_editor_property(key, rounded(INPUT, 3, INPUT_LINE))
    st.set_editor_property("background_image_focused", rounded(INPUT, 3, ACCENT_HOVER))
    st.set_editor_property("foreground_color", sc(TEXT))
    st.set_editor_property("focused_foreground_color", sc(TITLE))
    st.set_editor_property("padding", unreal.Margin(6, 4, 6, 4))
    ts = st.get_editor_property("text_style")
    ts.set_editor_property("font", font(ts.get_editor_property("font"), size))
    ts.set_editor_property("color_and_opacity", sc(TEXT))
    st.set_editor_property("text_style", ts)
    return st


# ---------------------------------------------------------------- 字号统一（老逻辑，保留给动态控件）

def _children(w) -> list:
    if isinstance(w, unreal.PanelWidget):
        return list(w.get_all_children() or [])
    if isinstance(w, unreal.ContentWidget):
        c = w.get_content()
        return [c] if c is not None else []
    return []


def _resize(f, size: int):
    if abs(f.get_editor_property("size") - _UMG_DEFAULT_FONT) < 0.01:
        f.set_editor_property("size", float(size))
    return f


def style_widget(w, size: int = FONT_SIZE) -> None:
    """只把仍是 UMG 默认 24 号字的控件改成编辑器字号；ui_build 设过字号的控件保持不变。"""
    if isinstance(w, unreal.TextBlock):
        w.set_font(_resize(w.get_editor_property("font"), size))
    elif isinstance(w, unreal.EditableTextBox):
        style = w.get_editor_property("widget_style")
        ts = style.get_editor_property("text_style")
        ts.set_editor_property("font", _resize(ts.get_editor_property("font"), size))
        style.set_editor_property("text_style", ts)
        w.set_editor_property("widget_style", style)
    elif isinstance(w, unreal.ComboBoxString):
        w.set_editor_property("font", _resize(w.get_editor_property("font"), size))


def style_tree(root, size: int = FONT_SIZE) -> int:
    """递归套用字号，返回处理的控件数。"""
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


# ---------------------------------------------------------------- 动态控件工厂

def text(outer, value: str, size: float = FONT_SIZE, rgb=TEXT, bold: bool = False, wrap: bool = False,
         tooltip: str = ""):
    t = unreal.new_object(unreal.TextBlock, outer=outer)
    t.set_text(unreal.Text(value))
    set_text_style(t, size, rgb, bold, wrap)
    if tooltip:
        t.set_tool_tip_text(unreal.Text(tooltip))
    return t


def badge(outer, label: str, tone: str, width: float = 0.0):
    """彩色小徽标（状态 / 严重度）。width>0 时固定宽度，让各行对齐。"""
    b = unreal.new_object(unreal.Border, outer=outer)
    b.set_brush(rounded(TONES.get(tone, MUTED), 3.0))
    b.set_padding(unreal.Margin(6, 1, 6, 1))
    b.set_horizontal_alignment(unreal.HorizontalAlignment.H_ALIGN_CENTER)
    b.set_vertical_alignment(unreal.VerticalAlignment.V_ALIGN_CENTER)
    b.add_child(text(b, label, 8, TITLE, bold=True))
    if width <= 0:
        return b
    box = unreal.new_object(unreal.SizeBox, outer=outer)
    box.set_width_override(width)
    box.add_child(b)
    return box


def hslot(slot, fill: float = 0.0, left=0.0, top=0.0, right=6.0, bottom=0.0, valign="center") -> None:
    slot.set_padding(unreal.Margin(left, top, right, bottom))
    if fill > 0:
        slot.set_size(unreal.SlateChildSize(fill, unreal.SlateSizeRule.FILL))
    v = {"center": unreal.VerticalAlignment.V_ALIGN_CENTER, "top": unreal.VerticalAlignment.V_ALIGN_TOP,
         "fill": unreal.VerticalAlignment.V_ALIGN_FILL}[valign]
    slot.set_vertical_alignment(v)


def list_row(container, index: int, cells: list, tooltip: str = ""):
    """列表行：交替底色的圆角条，cells 是 [(widget, fill)]；返回行里的 HorizontalBox。"""
    border = unreal.new_object(unreal.Border, outer=container)
    border.set_brush(rounded(ROW if index % 2 == 0 else CARD, 3.0))
    border.set_padding(unreal.Margin(6, 4, 6, 4))
    if tooltip:
        border.set_tool_tip_text(unreal.Text(tooltip))
    row = unreal.new_object(unreal.HorizontalBox, outer=border)
    for w, fill in cells:
        hslot(row.add_child(w), fill=fill)
    border.add_child(row)
    slot = container.add_child(border)
    slot.set_padding(unreal.Margin(0, 0, 0, 2))
    return row


def stack(outer, *children):
    """竖排几个控件（例如标题 + 说明）。"""
    v = unreal.new_object(unreal.VerticalBox, outer=outer)
    for c in children:
        v.add_child(c)
    return v


def history_row(container, index: int, state_label: str, tone: str, title: str, detail: str, tooltip: str = ""):
    """任务记录行：[状态徽标] 标题 / 明细两行。"""
    b = badge(container, state_label, tone, width=56)
    body = stack(container, text(container, title, 10, TEXT), text(container, detail, 9, MUTED, wrap=True))
    return list_row(container, index, [(b, 0.0), (body, 1.0)], tooltip)


def empty_hint(container, message: str) -> None:
    t = text(container, message, 9, MUTED, wrap=True)
    container.add_child(t).set_padding(unreal.Margin(4, 6, 4, 6))


# ---------------------------------------------------------------- 状态条 / 预览

RUN_TONE = {"done": "ok", "failed": "error", "cancelled": "warn"}


def run_tone(state: str) -> str:
    return RUN_TONE.get(state, "busy")


def set_status(widget, value: str, tone: str = "idle", name: str = "StatusText") -> None:
    """更新状态文字；面板有 StatusAccent（状态条左侧色块）时同时改颜色。"""
    if widget is None:
        return
    from .ui import _has_prop

    widget.get_editor_property(name).set_text(unreal.Text(value))
    if _has_prop(widget, "StatusAccent"):
        accent = widget.get_editor_property("StatusAccent")
        if accent is not None:
            accent.set_brush_color(lc(TONES.get(tone, MUTED)))


def show_preview(widget, tex) -> None:
    """把贴图放进 PreviewImage，并显示预览卡片（PreviewCard 默认折叠，避免一块白方块）。"""
    from .ui import _has_prop

    if widget is None or not _has_prop(widget, "PreviewImage"):
        return
    widget.get_editor_property("PreviewImage").set_brush_from_texture(tex, False)
    if _has_prop(widget, "PreviewCard") and widget.get_editor_property("PreviewCard") is not None:
        widget.get_editor_property("PreviewCard").set_visibility(unreal.SlateVisibility.SELF_HIT_TEST_INVISIBLE)
