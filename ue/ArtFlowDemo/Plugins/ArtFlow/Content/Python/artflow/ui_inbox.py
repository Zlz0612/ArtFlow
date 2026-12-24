"""P6 面板：需求单入库（EUW_ArtFlow_Inbox）。

EUW 由 Unreal MCP（UMGToolSet）创建，只放按名字约定的控件，逻辑全在这里 + artflow/autoimport.py。
需要的控件（名字必须一致，勾选 Is Variable）：
    CbAutoImport (CheckBox)          自动入库开关（状态存在 Saved/ArtFlow/autoimport.json）
    IntervalText (EditableTextBox)   拉取间隔（秒，最小 3）
    BtnPullNow (Button)              立即拉取一次（不管开关）
    BtnOpenReview (Button)           浏览器打开最近一个批次的审核页
    BtnOpenFolder (Button)           在 Content Browser 定位最近一次入库的资产
    StatusText (TextBlock)           当前状态
    HistoryList (ScrollBox)          本次会话的入库记录（行由 Python 生成）
"""

from __future__ import annotations

import webbrowser

import unreal

from . import autoimport, client
from .ui import _has_prop, find_child, spawn_panel
from .ui_events import bind_event, release_events

PANEL_ASSET = "/ArtFlow/UI/EUW_ArtFlow_Inbox"

_STATE: dict = {"widget": None}


def _w(name):
    return find_child(_STATE["widget"], name)


def open_panel():
    widget = spawn_panel(PANEL_ASSET)
    if widget is None:
        return None
    _STATE["widget"] = widget
    release_events("inbox")
    imp = autoimport.get()
    cb = _w("CbAutoImport")
    cb.set_is_checked(imp.enabled)
    bind_event("inbox", cb.on_check_state_changed, _on_toggle)
    _w("IntervalText").set_text(unreal.Text(f"{imp.interval_s:g}"))
    bind_event("inbox", _w("IntervalText").on_text_committed, _on_interval)
    bind_event("inbox", _w("BtnPullNow").on_clicked, lambda: autoimport.get().pull_now())
    bind_event("inbox", _w("BtnOpenReview").on_clicked, on_open_review)
    bind_event("inbox", _w("BtnOpenFolder").on_clicked, on_open_folder)
    if _refresh not in imp.listeners:
        imp.listeners.append(_refresh)
    from . import ui_style

    ui_style.style_tree(ui_style.root_of(_w("HistoryList")))
    _refresh(imp)
    return widget


def _on_toggle(checked: bool) -> None:
    autoimport.get().set_enabled(checked)


def _on_interval(text, _method=None) -> None:
    try:
        autoimport.get().set_interval(float(str(text)))
    except ValueError:
        pass
    _w("IntervalText").set_text(unreal.Text(f"{autoimport.get().interval_s:g}"))


def on_open_review() -> None:
    def _done(r: dict) -> None:
        if not r["ok"] or not r["value"]:
            _set_status("还没有批次（先在 Dify 里提交需求单）" if r["ok"] else f"orchestrator 不可达：{r['error']}")
            return
        webbrowser.open(f"{client.get_base_url()}/review/{r['value'][0]['batch_id']}")

    client.run_async(lambda: client.get_json("/batch?limit=1"), _done, name="ArtFlowLatestBatch")


def on_open_folder() -> None:
    for h in autoimport.get().history:
        if h["ok"] and h["assets"]:
            unreal.EditorAssetLibrary.sync_browser_to_objects(h["assets"])
            return
    _set_status("本次会话还没有入库记录。")


def _set_status(text: str, tone: str = "warn") -> None:
    from . import ui_style

    ui_style.set_status(_STATE["widget"], text, tone)


def _refresh(imp: "autoimport.AutoImporter") -> None:
    w = _STATE["widget"]
    if w is None:
        return
    from . import ui_style

    head = "自动入库：开" if imp.enabled else "自动入库：关"
    _set_status(f"{head}（每 {imp.interval_s:g}s）  {imp.status}", "ok" if imp.enabled else "idle")
    if not _has_prop(w, "HistoryList"):
        return
    box = _w("HistoryList")
    box.clear_children()
    if not imp.history:
        ui_style.empty_hint(box, "本次会话还没有入库记录。")
        return
    for i, h in enumerate(imp.history):
        ui_style.history_row(box, i, "入库" if h["ok"] else "失败", "ok" if h["ok"] else "error",
                             f"{h['asset'] or '-'}  ·  {h['job_id']}", f"{h['time']} · {h['message'][:80]}",
                             f"{h['folder']}\n{h['message']}")
