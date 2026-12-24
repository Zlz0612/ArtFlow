"""「规则设置」面板：每个人在编辑器里调整自己的规则开关、严重度和常用阈值，只在本机生效。

和规范检查面板一样，UI 要薄：EUW_ArtFlow_Rules 只放按名字约定的控件，列表行由这里动态生成，
数据、校验、写文件全部在 artflow.validation.settings（纯逻辑，有单元测试）。

EUW_ArtFlow_Rules 需要的控件（名字必须一致）：
    SearchText (EditableTextBox)   按编号 / 名称 / 阈值名搜索
    CategoryCombo (ComboBoxString) 类别筛选
    CbOnlyModified (CheckBox)      只看与项目默认不同的规则
    InfoText (TextBlock)           当前设置概况
    RuleList (ScrollBox)           规则列表（行由 Python 生成）
    BtnSave / BtnDiscard / BtnResetAll / BtnOpenFolder (Button)
    StatusText (TextBlock)         操作结果 / 错误提示
"""

from __future__ import annotations

import functools
import os

import unreal

from . import ui_style
from .ui_events import bind_event, release_events

PANEL_ASSET = "/ArtFlow/UI/EUW_ArtFlow_Rules"
ALL_CATEGORIES = "全部类别"

_S: dict = {"widget": None, "model": None, "rows": {}, "on_saved": []}

_GREY = (0.55, 0.55, 0.55)
_MODIFIED = (1.0, 0.72, 0.25)
_NORMAL = (0.9, 0.9, 0.9)
_ERROR = (1.0, 0.35, 0.3)
_OK = (0.45, 0.85, 0.45)


def _color(widget, rgb) -> None:
    widget.set_color_and_opacity(unreal.SlateColor(unreal.LinearColor(rgb[0], rgb[1], rgb[2], 1.0)))


def _text(outer, text: str, rgb=_NORMAL, tooltip: str = ""):
    t = unreal.new_object(unreal.TextBlock, outer=outer)
    t.set_text(unreal.Text(text))
    _color(t, rgb)
    if tooltip:
        t.set_tool_tip_text(unreal.Text(tooltip))
    return t


def _fixed(outer, child, width: float):
    """固定宽度的格子，让各行的列对齐。"""
    box = unreal.new_object(unreal.SizeBox, outer=outer)
    box.set_width_override(width)
    box.add_child(child)
    return box


def _fill(slot) -> None:
    slot.set_size(unreal.SlateChildSize(1.0, unreal.SlateSizeRule.FILL))
    slot.set_vertical_alignment(unreal.VerticalAlignment.V_ALIGN_CENTER)


def _pad(slot, left=0.0, top=1.0, right=6.0, bottom=1.0) -> None:
    slot.set_padding(unreal.Margin(left, top, right, bottom))
    if isinstance(slot, unreal.HorizontalBoxSlot):
        slot.set_vertical_alignment(unreal.VerticalAlignment.V_ALIGN_CENTER)


# ======================================================================== 打开 / 绑定

def open_panel():
    from . import ui

    widget = ui.spawn_panel(PANEL_ASSET)
    if widget is None:
        return None
    bind(widget)
    return widget


def _w(name):
    from . import ui

    return ui.find_child(_S["widget"], name)


def bind(widget) -> None:
    from . import validation
    from .validation import settings
    from .validation.config import load_config

    _S["widget"] = widget
    release_events("rules")
    _S["model"] = settings.SettingsModel.from_config(load_config(), validation.rule_table())

    combo = _w("CategoryCombo")
    combo.clear_options()
    combo.add_option(ALL_CATEGORIES)
    for label in settings.CATEGORY_LABELS.values():
        combo.add_option(label)
    combo.set_selected_option(ALL_CATEGORIES)
    bind_event("rules", combo.on_selection_changed, lambda item, how: refresh())
    bind_event("rules", _w("SearchText").on_text_changed, lambda text: refresh())
    bind_event("rules", _w("CbOnlyModified").on_check_state_changed, lambda checked: refresh())
    bind_event("rules", _w("BtnSave").on_clicked, on_save)
    bind_event("rules", _w("BtnDiscard").on_clicked, on_discard)
    bind_event("rules", _w("BtnResetAll").on_clicked, on_reset_all)
    bind_event("rules", _w("BtnOpenFolder").on_clicked, on_open_folder)
    _status("")
    ui_style.style_tree(ui_style.root_of(_w("RuleList")))
    refresh()


# ======================================================================== 列表

def _visible_rules() -> list[dict]:
    from .validation import settings

    m = _S["model"]
    combo = str(_w("CategoryCombo").get_selected_option())
    query = str(_w("SearchText").get_text()).strip().lower()
    only_modified = _w("CbOnlyModified").is_checked()
    out = []
    for meta in m.rules:
        if combo != ALL_CATEGORIES and settings.CATEGORY_LABELS.get(meta["category"]) != combo:
            continue
        items = settings.items_for_rule(meta["id"])
        if query:
            hay = " ".join([meta["id"], meta["title"]] + [s.label for s in items]).lower()
            if query not in hay:
                continue
        if only_modified and not (m.is_rule_modified(meta["id"]) or any(m.is_item_modified(s.key) for s in items)):
            continue
        out.append(meta)
    return out


def refresh() -> None:
    """按筛选条件重建列表。"""
    container = _w("RuleList")
    container.clear_children()
    release_events("rules.rows")
    _S["rows"] = {}
    current_category = None
    for meta in _visible_rules():
        if meta["category"] != current_category:
            current_category = meta["category"]
            from .validation import settings

            header = ui_style.text(container, settings.CATEGORY_LABELS.get(current_category, current_category),
                                   9, ui_style.ACCENT_HOVER, bold=True)
            _pad(container.add_child(header), top=10.0, bottom=2.0)
        _add_rule_row(container, meta)
    ui_style.style_tree(container)
    _update_info()


def _add_rule_row(container, meta: dict) -> None:
    from .validation import settings

    m = _S["model"]
    rid = meta["id"]
    locked = bool(meta.get("locked"))
    state = m.rule_state(rid)
    tip = meta.get("description") or ""
    if locked:
        tip = f"已锁定：{meta.get('lock_reason')}\n\n{tip}"

    row = unreal.new_object(unreal.HorizontalBox, outer=container)
    cb = unreal.new_object(unreal.CheckBox, outer=row)
    cb.set_is_checked(state.enabled)
    cb.set_tool_tip_text(unreal.Text("启用 / 关闭这条规则"))
    if locked:
        cb.set_is_enabled(False)
    else:
        bind_event("rules.rows", cb.on_check_state_changed, functools.partial(_on_enabled, rid))
    _pad(row.add_child(cb))

    title = _text(row, f"{rid:9} {meta['title']}" + ("  [锁定]" if locked else ""), _NORMAL, tip)
    _fill(row.add_child(title))

    combo = unreal.new_object(unreal.ComboBoxString, outer=row)
    for sev in ("error", "warning", "info"):
        combo.add_option(settings.SEVERITY_LABELS[sev])
    combo.set_selected_option(settings.SEVERITY_LABELS[state.severity])
    ui_style.style_combo(combo)   # 下拉框样式只在构建时生效，必须在加入控件树之前设
    if locked:
        combo.set_is_enabled(False)
    else:
        bind_event("rules.rows", combo.on_selection_changed, functools.partial(_on_severity, rid))
    _pad(row.add_child(_fixed(row, combo, 90)))

    reset = unreal.new_object(unreal.Button, outer=row)
    ui_style.style_button(reset, "normal", pad=(8, 2, 8, 2))
    reset.add_child(_text(reset, "恢复默认"))
    reset.set_tool_tip_text(unreal.Text("这条规则和它的阈值恢复项目默认（保存后生效）"))
    bind_event("rules.rows", reset.on_clicked, functools.partial(_on_reset_rule, rid))
    _pad(row.add_child(reset))
    _pad(container.add_child(row), top=3.0)

    item_rows = {}
    for s in settings.items_for_rule(rid):
        item_rows[s.key] = _add_item_row(container, s)
    _S["rows"][rid] = {"title": title, "reset": reset, "items": item_rows, "locked": locked}
    _update_rule_row(rid)


def _add_item_row(container, s) -> dict:
    from .validation import settings

    m = _S["model"]
    row = unreal.new_object(unreal.HorizontalBox, outer=container)
    label = _text(row, s.label, _NORMAL, ("已锁定：" + s.locked_reason) if s.locked else "")
    _pad(row.add_child(_fixed(row, label, 220)), left=32.0)

    box = unreal.new_object(unreal.EditableTextBox, outer=row)
    ui_style.style_input_box(box)
    box.set_text(unreal.Text(settings.format_value(s, m.value(s.key))))
    if s.locked:
        box.set_is_read_only(True)
    else:
        bind_event("rules.rows", box.on_text_committed, functools.partial(_on_value, s.key))
    _pad(row.add_child(_fixed(row, box, 110)))
    _pad(row.add_child(_text(row, s.unit, _GREY)))
    hint = _text(row, "", _GREY)
    _fill(row.add_child(hint))
    _pad(container.add_child(row))
    return {"box": box, "hint": hint, "label": label}


def _update_rule_row(rid: str) -> None:
    from .validation import settings

    m = _S["model"]
    row = _S["rows"].get(rid)
    if not row:
        return
    modified = m.is_rule_modified(rid)
    any_item_modified = False
    for key, ir in row["items"].items():
        s = settings.item(key)
        err = m.errors.get(key)
        item_modified = m.is_item_modified(key)
        any_item_modified = any_item_modified or item_modified
        if err:
            ir["hint"].set_text(unreal.Text("✗ " + err))
            _color(ir["hint"], _ERROR)
        else:
            base = settings.format_value(s, m.base_value(key))
            ir["hint"].set_text(unreal.Text(f"项目默认 {base}" if item_modified else ""))
            _color(ir["hint"], _GREY)
        _color(ir["label"], _MODIFIED if item_modified else _NORMAL)
    _color(row["title"], _MODIFIED if (modified or any_item_modified) else (_GREY if row["locked"] else _NORMAL))
    row["reset"].set_is_enabled(modified or any_item_modified)


def _update_info() -> None:
    from .validation.config import user_override_path

    m = _S["model"]
    n = m.modified_count()
    path = user_override_path()
    head = f"个人设置：{n} 项与项目默认不同" if n else "个人设置：与项目默认一致"
    if m.has_unsaved():
        head += " · 有未保存的修改"
    _w("InfoText").set_text(unreal.Text(f"{head}\n只在本机生效，不会提交。文件：{path}"))


def _status(text: str, rgb=_NORMAL) -> None:
    t = _w("StatusText")
    t.set_text(unreal.Text(text))
    _color(t, rgb)


# ======================================================================== 事件

def _after_change(rid: str, err: str = "") -> None:
    _update_rule_row(rid)
    _update_info()
    if err:
        _status(err, _ERROR)
    else:
        _status("已修改，点「保存」后生效")


def _on_enabled(rid: str, checked: bool) -> None:
    _after_change(rid, _S["model"].set_rule(rid, enabled=checked))


def _on_severity(rid: str, selected: str, how) -> None:
    from .validation import settings

    if how == unreal.SelectInfo.DIRECT:
        return   # 代码里 set_selected_option 触发的，不是用户操作
    sev = {v: k for k, v in settings.SEVERITY_LABELS.items()}.get(str(selected))
    _after_change(rid, _S["model"].set_rule(rid, severity=sev))


def _on_value(key: str, text, commit_method) -> None:
    from .validation import settings

    rid = settings.item(key).rule_ids[0]
    err = _S["model"].set_text(key, str(text))
    if not err:
        # 规范化显示（例如 "1,024" -> "1024"）
        box = _S["rows"][rid]["items"][key]["box"]
        box.set_text(unreal.Text(settings.format_value(settings.item(key), _S["model"].value(key))))
    _after_change(rid, err and f"{settings.item(key).label}：{err}")


def _on_reset_rule(rid: str) -> None:
    from .validation import settings

    m = _S["model"]
    m.reset_rule(rid)
    for s in settings.items_for_rule(rid):
        m.reset_item(s.key)
    refresh()
    _status(f"{rid} 已恢复项目默认，点「保存」后生效")


def on_save() -> None:
    m = _S["model"]
    try:
        path = m.save()
    except ValueError as exc:
        _status(f"没有保存：{exc}", _ERROR)
        return
    refresh()
    msg = "已保存，下次扫描生效" if path and path.is_file() else "已保存：与项目默认一致（个人设置文件已删除）"
    _status(msg, _OK)
    unreal.log(f"[ArtFlow] 个人规则设置已保存：{path}")
    for cb in list(_S["on_saved"]):
        try:
            cb()
        except Exception as exc:  # noqa: BLE001
            unreal.log_warning(f"[ArtFlow] 规则设置保存后的回调失败：{exc}")


def on_discard() -> None:
    _S["model"].discard()
    refresh()
    _status("已放弃未保存的修改")


def on_reset_all() -> None:
    _S["model"].reset_all()
    refresh()
    _status("全部恢复为项目默认，点「保存」后生效")


def on_open_folder() -> None:
    from .validation.config import user_override_path

    folder = user_override_path().parent
    folder.mkdir(parents=True, exist_ok=True)
    os.startfile(str(folder))  # noqa: S606  只在 Windows 编辑器里用
