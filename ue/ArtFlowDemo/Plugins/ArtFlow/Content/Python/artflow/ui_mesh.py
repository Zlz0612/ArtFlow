"""P3 面板：图生 3D → Blender → 入库（EUW_ArtFlow_Mesh）。

EUW 由 Unreal MCP（UMGToolSet）创建，只放按名字约定的控件，逻辑全在这里 + artflow/generate.py。
需要的控件（名字必须一致，勾选 Is Variable）：
    SourceText (EditableTextBox)      概念图来源：P2 任务号 concept_... 或本地 PNG/JPG 路径
    BtnUseSelection (Button)          用 Content Browser 选中的概念图贴图填 SourceText / AssetText
    AssetText (EditableTextBox)       资产名，留空 = 跟随概念图
    HeightText / TrisText / SeedText  目标高度（米）/ LOD0 三角面预算 / 随机种子（留空随机）
    CollisionCombo (ComboBoxString)   box / convex / decomp / none
    LodsText (EditableTextBox)        LOD1.. 的面数比例，逗号分隔，递减
    TexSizeCombo (ComboBoxString)     烘焙贴图尺寸
    BtnGenerate / BtnCancel / BtnOpenFolder / BtnOpenReport
    StatusText (TextBlock)  PreviewImage (Image)  HistoryList (ScrollBox)
"""

from __future__ import annotations

import os

import unreal

from . import generate
from .ui import _has_prop, find_child, spawn_panel
from .ui_events import bind_event, release_events

PANEL_ASSET = "/ArtFlow/UI/EUW_ArtFlow_Mesh"
COLLISIONS = ("convex", "box", "decomp", "none")
TEX_SIZES = ("1024", "512", "2048")

_STATE: dict = {"widget": None, "run": None, "last_assets": [], "last_report": None, "history": []}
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
    release_events("mesh")
    for name, fn in (("BtnGenerate", on_generate), ("BtnCancel", on_cancel), ("BtnUseSelection", on_use_selection),
                     ("BtnOpenFolder", on_open_folder), ("BtnOpenReport", on_open_report)):
        bind_event("mesh", _w(name).on_clicked, fn)
    for combo, opts in (("CollisionCombo", COLLISIONS), ("TexSizeCombo", TEX_SIZES)):
        c = _w(combo)
        c.clear_options()
        for o in opts:
            c.add_option(o)
        c.set_selected_option(opts[0])
    from . import ui_style

    ui_style.style_tree(ui_style.root_of(_w("HistoryList")))
    _render_history()
    if _STATE["last_assets"]:   # 重新打开面板时恢复上次的预览
        _show_preview(_STATE["last_assets"])
    return widget


def _set_status(text: str, tone: str = "warn") -> None:
    from . import ui_style

    ui_style.set_status(_STATE["widget"], text, tone)


def _text(name: str) -> str:
    return str(_w(name).get_text()).strip()


# ---------------------------------------------------------------- 参数
def _params() -> dict | None:
    src = _text("SourceText").strip('"')
    if not src:
        _set_status("先填概念图来源，或在 Content Browser 选中概念图后点「用选中贴图」。")
        return None
    params: dict = {}
    if src.startswith("concept_"):
        params["source_job"] = src
    elif os.path.isfile(src):
        params["image_path"] = src
    else:
        _set_status(f"概念图来源无效：既不是 concept_ 任务号，也不是存在的文件：{src}")
        return None
    asset = _text("AssetText")
    if asset:
        params["asset"] = asset
    try:
        params["target_height_m"] = float(_text("HeightText") or 1.0)
        params["target_tris"] = int(_text("TrisText") or 5000)
        lods = [float(x) for x in _text("LodsText").replace("，", ",").split(",") if x.strip()]
    except ValueError:
        _set_status("高度 / 三角面 / LOD 比例格式不对：例如 1.0、5000、0.5,0.25")
        return None
    if any(not 0 < x < 1 for x in lods) or lods != sorted(lods, reverse=True):
        _set_status("LOD 比例必须在 (0,1) 之间并且递减，例如 0.5,0.25")
        return None
    params["lods"] = lods
    seed = _text("SeedText")
    if seed:
        if not seed.isdigit():
            _set_status("Seed 只能填非负整数，留空表示随机。")
            return None
        params["seed"] = int(seed)
    params["collision"] = str(_w("CollisionCombo").get_selected_option() or "convex")
    params["texture_size"] = int(str(_w("TexSizeCombo").get_selected_option() or "1024"))
    return params


def _busy() -> bool:
    run = _STATE["run"]
    if run is not None and run.state not in ("done", "failed", "cancelled"):
        _set_status(f"上一个任务还在进行（{_STATE_TEXT.get(run.state, run.state)}），可以先点「取消」。")
        return True
    return False


# ---------------------------------------------------------------- 按钮
def on_use_selection() -> None:
    try:
        src = generate.mesh_source_from_selection()
    except RuntimeError as e:
        _set_status(str(e))
        return
    _w("SourceText").set_text(unreal.Text(src.get("source_job") or src.get("image_path")))
    _w("AssetText").set_text(unreal.Text(src.get("asset", "")))
    _set_status("已填入选中的概念图。")


def on_generate() -> None:
    if _busy():
        return
    params = _params()
    if params is None:
        return
    run = generate.GenerationRun("mesh", params, on_status=_on_status)
    _STATE["run"] = run
    run.start()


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
    if _STATE["last_assets"]:
        unreal.EditorAssetLibrary.sync_browser_to_objects(_STATE["last_assets"])
    else:
        _set_status("还没有生成结果。")


def on_open_report() -> None:
    rep = _STATE["last_report"]
    html = (rep or {}).get("html")
    if html and os.path.isfile(html):
        import webbrowser

        webbrowser.open(str(html))
    else:
        _set_status("还没有检查报告（导入完成后自动生成）。")


# ---------------------------------------------------------------- 状态回调
def _on_status(run: generate.GenerationRun) -> None:
    from . import ui_style

    tone = ui_style.run_tone(run.state)
    head = f"[图生 3D] {_STATE_TEXT.get(run.state, run.state)}"
    if run.job_id:
        head += f"  {run.job_id}"
    _set_status(f"{head}\n{run.message}", tone)
    if run.state not in ("done", "failed", "cancelled"):
        return
    _STATE["history"].insert(0, run)
    res = run.import_result
    if run.state == "done" and res:
        _STATE["last_assets"] = res["assets"]
        validation = res.get("validation") or {}
        _STATE["last_report"] = validation.get("report")
        _show_preview(res["assets"])
        lines = [head, run.message]
        if res.get("lod_tris"):
            lines.append("LOD 三角面：" + " / ".join(str(t) for t in res["lod_tris"]))
        if res.get("size_cm"):
            lines.append("尺寸(cm)：" + " × ".join(f"{x:.0f}" for x in res["size_cm"]))
        if res.get("collision"):
            lines.append(f"碰撞：{res['collision']}")
        v = validation.get("counts")
        if v:
            lines.append(f"规范检查：Error {v['error']} · Warning {v['warning']} · Info {v['info']}")
        _set_status("\n".join(lines), tone)
    _render_history()


def _show_preview(assets: list[str]) -> None:
    if _STATE["widget"] is None or not _has_prop(_STATE["widget"], "PreviewImage"):
        return
    from . import ui_style

    for path in assets:
        if path.split(".")[0].endswith("_D"):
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
