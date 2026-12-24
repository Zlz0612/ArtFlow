"""P4 面板：一句描述 → 序列帧 → Flipbook → Niagara（EUW_ArtFlow_VFX）。

EUW 由 Unreal MCP（UMGToolSet）创建，只放按名字约定的控件，逻辑全在这里 + artflow/generate.py。
需要的控件（名字必须一致，勾选 Is Variable）：
    PresetCombo (ComboBoxString)      fire / smoke / magic_ring
    PromptText (EditableTextBox)      一句描述（可空，空 = 预设默认描述）
    AssetText / SeedText              资产名（空 = 预设默认 Fire / Smoke / MagicRing）/ 随机种子（空 = 随机）
    FramesCombo (ComboBoxString)      16 / 8 / 32
    BtnGenerate / BtnCancel / BtnOpenFolder / BtnSelectActor / BtnOpenReport
    StatusText (TextBlock)  PreviewImage (Image)  HistoryList (ScrollBox)
"""

from __future__ import annotations

import os

import unreal

from . import generate
from .ui import _has_prop, find_child, spawn_panel
from .ui_events import bind_event, release_events

PANEL_ASSET = "/ArtFlow/UI/EUW_ArtFlow_VFX"
PRESETS = ("fire", "smoke", "magic_ring")
FRAMES = ("16", "8", "32")

_STATE: dict = {"widget": None, "run": None, "last": None, "history": []}
_STATE_TEXT = {
    "uploading": "上传中", "queued": "排队中", "running": "生成中", "fetching": "取回结果",
    "importing": "导入中", "done": "完成", "failed": "失败", "cancelled": "已取消",
}


def _w(name):
    return find_child(_STATE["widget"], name)


def open_panel():
    widget = spawn_panel(PANEL_ASSET)
    if widget is None:
        return None
    _STATE["widget"] = widget
    release_events("vfx")
    for name, fn in (("BtnGenerate", on_generate), ("BtnCancel", on_cancel), ("BtnOpenFolder", on_open_folder),
                     ("BtnSelectActor", on_select_actor), ("BtnOpenReport", on_open_report)):
        bind_event("vfx", _w(name).on_clicked, fn)
    for combo, opts in (("PresetCombo", PRESETS), ("FramesCombo", FRAMES)):
        c = _w(combo)
        c.clear_options()
        for o in opts:
            c.add_option(o)
        c.set_selected_option(opts[0])
    from . import ui_style

    ui_style.style_tree(ui_style.root_of(_w("HistoryList")))
    _render_history()
    if (_STATE["last"] or {}).get("assets"):   # 重新打开面板时恢复上次的预览
        _show_preview((_STATE["last"] or {}).get("assets"))
    return widget


def _set_status(text: str, tone: str = "warn") -> None:
    from . import ui_style

    ui_style.set_status(_STATE["widget"], text, tone)


def _text(name: str) -> str:
    return str(_w(name).get_text()).strip()


def _busy() -> bool:
    run = _STATE["run"]
    if run is not None and run.state not in ("done", "failed", "cancelled"):
        _set_status(f"上一个任务还在进行（{_STATE_TEXT.get(run.state, run.state)}），可以先点「取消」。")
        return True
    return False


# ---------------------------------------------------------------- 按钮
def on_generate() -> None:
    if _busy():
        return
    preset = str(_w("PresetCombo").get_selected_option() or "fire")
    seed = _text("SeedText")
    if seed and not seed.isdigit():
        _set_status("Seed 只能填非负整数，留空表示随机。")
        return
    _STATE["run"] = generate.start_vfx(
        preset, _text("PromptText"), asset=_text("AssetText") or None, seed=int(seed) if seed else None,
        on_status=_on_status, frames=int(str(_w("FramesCombo").get_selected_option() or "16")))


def on_cancel() -> None:
    run = _STATE["run"]
    if run is None or run.state in ("done", "failed", "cancelled"):
        _set_status("当前没有进行中的任务。")
        return
    if not run.job_id:
        _set_status("任务还没提交到服务端，等提交完成后再取消。")
        return
    run.cancel()


def on_open_folder() -> None:
    res = _STATE["last"]
    if res:
        unreal.EditorAssetLibrary.sync_browser_to_objects(res["assets"])
    else:
        _set_status("还没有生成结果。")


def on_select_actor() -> None:
    res = _STATE["last"]
    label = (res or {}).get("actor")
    sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    actor = next((a for a in sub.get_all_level_actors() if label and a.get_actor_label() == label), None)
    if actor is None:
        _set_status("场景里没有预览 Actor（还没生成，或已被删除 / 撤销）。")
        return
    sub.set_selected_level_actors([actor])
    unreal.SystemLibrary.execute_console_command(None, "CAMERA ALIGN ACTIVEVIEWPORTONLY")


def on_open_report() -> None:
    html = (((_STATE["last"] or {}).get("validation") or {}).get("report") or {}).get("html")
    if html and os.path.isfile(html):
        import webbrowser

        webbrowser.open(str(html))
    else:
        _set_status("还没有检查报告（导入完成后自动生成）。")


# ---------------------------------------------------------------- 状态回调
def _on_status(run: generate.GenerationRun) -> None:
    from . import ui_style

    tone = ui_style.run_tone(run.state)
    head = f"[特效] {_STATE_TEXT.get(run.state, run.state)}"
    if run.job_id:
        head += f"  {run.job_id}"
    _set_status(f"{head}\n{run.message}", tone)
    if run.state not in ("done", "failed", "cancelled"):
        return
    _STATE["history"].insert(0, run)
    res = run.import_result
    if run.state == "done" and res:
        _STATE["last"] = res
        _show_preview(res["assets"])
        fb = res.get("flipbook") or {}
        lines = [head, run.message,
                 f"图集 {fb.get('cols')}×{fb.get('rows')} · {fb.get('frames')} 帧 · {fb.get('fps')} fps · "
                 f"{fb.get('atlas_width')}px · 首尾差 {fb.get('loop_seam_diff')}",
                 f"Niagara：{res['niagara'].rsplit('/', 1)[-1]}  预览 Actor：{res.get('actor') or '-'}"]
        v = (res.get("validation") or {}).get("counts")
        if v:
            lines.append(f"规范检查：Error {v['error']} · Warning {v['warning']} · Info {v['info']}")
        _set_status("\n".join(lines), tone)
    _render_history()


def _show_preview(assets: list[str]) -> None:
    if _STATE["widget"] is None or not _has_prop(_STATE["widget"], "PreviewImage"):
        return
    from . import ui_style

    for path in assets:
        if path.rsplit("/", 1)[-1].startswith("T_"):
            tex = unreal.load_asset(path)
            if isinstance(tex, unreal.Texture2D):
                ui_style.show_preview(_STATE["widget"], tex)
                return


def _render_history() -> None:
    if _STATE["widget"] is None:
        return
    from . import ui_style

    box = _w("HistoryList")
    box.clear_children()
    if not _STATE["history"]:
        ui_style.empty_hint(box, "本次会话还没有任务。")
        return
    for i, run in enumerate(_STATE["history"][:30]):
        steps = " · ".join(f"{x['step'][3:]} {x['duration_s']:.1f}s" for x in run.timings)
        server = (run.job or {}).get("total_server_s")
        title = f"{run.job_id or '-'}"
        detail = f"总 {run.elapsed_s:.0f}s · 服务端 {server or 0:.0f}s" + (f" · {steps}" if steps else "")
        ui_style.history_row(box, i, _STATE_TEXT.get(run.state, run.state), ui_style.run_tone(run.state),
                             title, detail, run.message)
