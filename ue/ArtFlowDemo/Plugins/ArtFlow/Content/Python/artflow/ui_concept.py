"""P2 面板：概念图 / 贴图生成（EUW_ArtFlow_Concept）。

EUW 由 Unreal MCP（UMGToolSet）创建，只放按名字约定的控件，逻辑全在这里 + artflow/generate.py。
需要的控件（名字必须一致，勾选 Is Variable）：
    PromptText (MultiLineEditableTextBox)   ① 物体描述，只给概念图用
    SurfaceText (MultiLineEditableTextBox)  ② 表面材质描述，只给无缝贴图和多模型对比用
    AssetText (EditableTextBox)              资产名，留空 = 用选中网格名（概念图）/ Surface（贴图）
    SeedText (EditableTextBox)               留空 = 随机
    StyleCombo (ComboBoxString)              风格参考：自动 / refs 目录里的文件 / 占位图 / 不用
    BtnRefreshRefs (Button)                  重新拉取风格参考和底模列表
    ModelCombo (ComboBoxString)              贴图底模（来自 GET /texture/models）
    BtnCompare (Button)                      多模型对比：每个底模各出一套
    BtnStage (Button)                        在场景里摆对比展台 / 切换材质
    BtnComparePage (Button)                  浏览器打开对比页
    BtnConcept (Button)                      截图并生成概念图
    BtnRetexture (Button)                    按概念图给选中的模型画贴图并贴上去
    BtnTexture (Button)                      生成无缝贴图
    BtnCancel (Button)                       取消当前任务
    BtnOpenFolder (Button)                   在 Content Browser 定位最近一次结果
    StatusText (TextBlock)                   状态
    PreviewImage (Image)                     最近一次结果预览
    HistoryList (ScrollBox)                  本次会话的任务记录（行由 Python 生成）
"""

from __future__ import annotations

import unreal

from . import client, generate
from .ui import _has_prop, find_child, spawn_panel
from .ui_events import bind_event, release_events

PANEL_ASSET = "/ArtFlow/UI/EUW_ArtFlow_Concept"
STYLE_AUTO, STYLE_PLACEHOLDER, STYLE_NONE = "自动（refs 第一张 / 占位图）", "占位图", "不用风格参考"

MODEL_DEFAULT = "默认底模"
_STATE: dict = {"widget": None, "run": None, "last_assets": [], "history": [], "models": {}, "compare": None,
                "concept_for": {}}          # 概念图任务号 → 截图时选中的网格，画贴图时用来判断是不是同一个物体
_KIND_TEXT = {"concept": "概念图", "texture": "贴图", "retexture": "模型贴图"}
_STATE_TEXT = {
    "capturing": "截图中", "uploading": "上传中", "queued": "排队中", "running": "生成中",
    "fetching": "取回结果", "importing": "导入中", "done": "完成", "failed": "失败", "cancelled": "已取消",
}


def _w(name):
    return find_child(_STATE["widget"], name)


def open_panel():
    widget = spawn_panel(PANEL_ASSET)
    if widget is None:
        return None
    _STATE["widget"] = widget
    release_events("concept")
    bind_event("concept", _w("BtnConcept").on_clicked, on_concept)
    bind_event("concept", _w("BtnTexture").on_clicked, on_texture)
    if _has_prop(widget, "BtnRetexture"):
        bind_event("concept", _w("BtnRetexture").on_clicked, on_retexture)
    bind_event("concept", _w("BtnCancel").on_clicked, on_cancel)
    bind_event("concept", _w("BtnRefreshRefs").on_clicked, refresh_lists)
    if _has_prop(widget, "ModelCombo"):
        bind_event("concept", _w("BtnCompare").on_clicked, on_compare)
        bind_event("concept", _w("BtnStage").on_clicked, on_stage)
        bind_event("concept", _w("BtnComparePage").on_clicked, on_compare_page)
    else:   # 面板资产是加底模选择之前建的：原有功能照常用
        unreal.log_warning("[ArtFlow] 面板资产是旧版，没有底模选择；运行 ui_build.build('Concept') 重建")
    bind_event("concept", _w("BtnOpenFolder").on_clicked, on_open_folder)
    from . import ui_style

    ui_style.style_tree(ui_style.root_of(_w("HistoryList")))
    refresh_lists()
    _render_history()
    if _STATE["last_assets"]:   # 重新打开面板时恢复上次的预览
        _show_preview(_STATE["last_assets"])
    return widget


def _set_status(text: str, tone: str = "warn") -> None:
    from . import ui_style

    ui_style.set_status(_STATE["widget"], text, tone)


def refresh_lists() -> None:
    refresh_refs()
    refresh_models()


# ---------------------------------------------------------------- 贴图底模
def refresh_models() -> None:
    if not _has_prop(_STATE["widget"], "ModelCombo"):
        return
    combo = _w("ModelCombo")

    def _done(r: dict) -> None:
        combo.clear_options()
        combo.add_option(MODEL_DEFAULT)
        _STATE["models"] = {}
        if r["ok"]:
            for m in r["value"]["models"]:
                label = m["label"] + ("（未下载）" if m["installed"] is False else "")
                _STATE["models"][label] = m
                combo.add_option(label)
        combo.set_selected_option(MODEL_DEFAULT)

    client.run_async(lambda: client.get_json("/texture/models", timeout=5.0), _done, name="ArtFlowModels")


# ---------------------------------------------------------------- 风格参考
def refresh_refs() -> None:
    combo = _w("StyleCombo")

    def _done(r: dict) -> None:
        combo.clear_options()
        for opt in (STYLE_AUTO,):
            combo.add_option(opt)
        if r["ok"]:
            for name in r["value"].get("refs", []):
                combo.add_option(name)
            note = r["value"].get("fallback_note")
            if not r["value"].get("refs"):
                _set_status("E:\\ArtFlow\\refs 里还没有风格参考图，会先用占位图（权重自动降到 0.3）。", "info")
            if note:
                _set_status(note, "info")
        else:
            _set_status(f"orchestrator 不在线：{r['error']}\n运行 scripts/Run-ArtFlow.ps1 -Mode Run", "error")
        combo.add_option(STYLE_PLACEHOLDER)
        combo.add_option(STYLE_NONE)
        combo.set_selected_option(STYLE_AUTO)

    client.run_async(lambda: client.get_json("/refs", timeout=3.0), _done, name="ArtFlowRefs")


def _style_value() -> str | None:
    opt = str(_w("StyleCombo").get_selected_option() or "")
    if opt in ("", STYLE_AUTO):
        return None
    if opt == STYLE_PLACEHOLDER:
        return "placeholder"
    if opt == STYLE_NONE:
        return "none"
    return opt


# ---------------------------------------------------------------- 参数
def _common_params(surface: bool = False, need_prompt: bool = True) -> dict | None:
    """surface=True 取表面材质描述。旧版面板资产没有 SurfaceText，退回共用的 PromptText。"""
    split = _has_prop(_STATE["widget"], "SurfaceText")
    prompt = str(_w("SurfaceText" if surface and split else "PromptText").get_text()).strip()
    if not prompt and need_prompt:
        _set_status("先在 ② 填写表面材质描述，例如 old wooden planks。" if surface
                    else "先在 ① 填写物体描述，例如 weathered wooden treasure chest。")
        return None
    params: dict = {"prompt": prompt}
    asset = str(_w("AssetText").get_text()).strip()
    if asset:
        params["asset"] = asset
    seed = str(_w("SeedText").get_text()).strip()
    if seed:
        if not seed.isdigit():
            _set_status("Seed 只能填非负整数，留空表示随机。")
            return None
        params["seed"] = int(seed)
    return params


def _busy() -> bool:
    run = _STATE["run"]
    if run is None:
        run = _STATE["compare"]
    if run is not None and run.state not in ("done", "failed", "cancelled"):
        _set_status(f"上一个任务还在进行（{_STATE_TEXT.get(run.state, run.state)}），可以先点「取消」。")
        return True
    return False


# ---------------------------------------------------------------- 按钮
def on_concept() -> None:
    if _busy():
        return
    params = _common_params()
    if params is None:
        return
    style = _style_value()
    if style:
        params["style_ref"] = style
    run = generate.GenerationRun("concept", params, on_status=_on_status)
    _STATE["run"] = run
    run.concept_mesh = _selected_mesh()
    run.start()


def _selected_mesh() -> str | None:
    from . import retexture

    try:
        return retexture.selected_target().mesh
    except RuntimeError:
        return None


def _pick_concept(mesh: str) -> str | None:
    """画贴图参考哪张概念图：Content Browser 里选中的 > 本次会话给同一个模型出的最近一张。

    概念图导入后会被自动选中，所以选中的那张如果是给别的模型出的，不算数。"""
    owner = _STATE["concept_for"]
    for obj in unreal.EditorUtilityLibrary.get_selected_assets():
        if isinstance(obj, unreal.Texture2D):
            job = unreal.EditorAssetLibrary.get_metadata_tag(obj, "ArtFlow.JobId") or ""
            if job.startswith("concept_") and owner.get(job, mesh) in (mesh, None):
                return job
    return next((j for j, m in reversed(list(owner.items())) if m == mesh), None)


def on_retexture() -> None:
    from . import retexture

    if _busy():
        return
    try:
        mesh = retexture.selected_target().mesh
    except RuntimeError as exc:
        _set_status(str(exc))
        return
    job = _pick_concept(mesh)
    params = _common_params(need_prompt=job is None)
    if params is None:
        return
    style = _style_value() or "none"
    if job:
        # 选了具体的风格图就直接用它：实测比「先出带风格的概念图、再跟随概念图」的风格更明显
        if style in ("none", "placeholder"):
            style = "concept"
        params["source_job"] = job
    params["texture_style"] = style
    run = generate.GenerationRun("retexture", params, on_status=_on_status)
    run.ref_note = f"跟随概念图 {job}" if style == "concept" else f"按描述画，风格参考：{style}"
    _STATE["run"] = run
    run.start()


def on_texture() -> None:
    if _busy():
        return
    params = _common_params(surface=True)
    if params is None:
        return
    params.setdefault("asset", "Surface")
    model = None
    if _has_prop(_STATE["widget"], "ModelCombo"):
        model = _STATE["models"].get(str(_w("ModelCombo").get_selected_option() or ""))
    if model:
        if model["installed"] is False:
            _set_status(f"{model['label']} 还没下载：运行 scripts/Run-ArtFlow.ps1 -Mode Models")
            return
        params["model"] = model["key"]
    run = generate.GenerationRun("texture", params, on_status=_on_status)
    _STATE["run"] = run
    run.start()


def on_compare() -> None:
    if _busy():
        return
    params = _common_params(surface=True)
    if params is None:
        return
    params.setdefault("asset", "Surface")
    _STATE["run"] = None
    _STATE["compare"] = generate.TextureCompare(params, on_status=_on_compare)
    _STATE["compare"].start()


def on_stage() -> None:
    cmp = _STATE["compare"]
    entries = cmp.materials() if cmp else []
    if not entries:
        _set_status("还没有对比结果：先点「多模型对比」，等至少一个底模导入完成。")
        return
    from . import compare_stage

    try:
        if compare_stage.is_showing(entries):
            _set_status(f"当前材质：{compare_stage.next_material()}", "ok")
        else:
            compare_stage.show(entries)
            _set_status(f"已在视口前方摆好展台，当前材质：{entries[0][0]}。再点一次切换下一个底模。", "ok")
    except Exception as exc:  # noqa: BLE001
        _set_status(f"摆放展台失败：{exc}", "error")


def on_compare_page() -> None:
    cmp = _STATE["compare"]
    if cmp and cmp.url:
        unreal.SystemLibrary.launch_url(cmp.url)
    else:
        _set_status("还没有对比结果：先点「多模型对比」。")


def on_cancel() -> None:
    run = _STATE["run"]
    cmp = _STATE["compare"]
    if run is None and cmp is not None and cmp.state == "running":
        cmp.cancel()
        return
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


# ---------------------------------------------------------------- 状态回调
def _on_compare(cmp: generate.TextureCompare, run) -> None:
    from . import ui_style

    lines = [f"[多模型对比] {_STATE_TEXT.get(cmp.state, cmp.state)}  {cmp.message}"]
    for r in cmp.runs:
        key = r.params.get("model")
        label = next((m["label"] for m in _STATE["models"].values() if m["key"] == key), key)
        detail = f"  {r.message}" if r.state in ("failed", "cancelled") else ""
        lines.append(f"{label}：{_STATE_TEXT.get(r.state, r.state)}{detail}")
    _set_status("\n".join(lines), ui_style.run_tone(cmp.state))
    if run is not None and run.state in ("done", "failed", "cancelled"):
        _STATE["history"].insert(0, run)
        if run.state == "done" and run.import_result:
            _STATE["last_assets"] = run.import_result["assets"]
            _show_preview(run.import_result["assets"])
        _render_history()


def _on_status(run: generate.GenerationRun) -> None:
    kind = _KIND_TEXT.get(run.kind, run.kind)
    from . import ui_style

    tone = ui_style.run_tone(run.state)
    head = f"[{kind}] {_STATE_TEXT.get(run.state, run.state)}"
    if run.job_id:
        head += f"  {run.job_id}"
    if getattr(run, "ref_note", None):
        head += f"\n{run.ref_note}"
    if run.kind == "concept" and run.state == "done":
        _STATE["concept_for"][run.job_id] = getattr(run, "concept_mesh", None)
    _set_status(f"{head}\n{run.message}", tone)
    if run.state in ("done", "failed", "cancelled"):
        _STATE["history"].insert(0, run)
        if run.state == "done" and run.import_result:
            _STATE["last_assets"] = run.import_result["assets"]
            _show_preview(run.import_result["assets"])
            v = (run.import_result.get("validation") or {}).get("counts")
            if v:
                _set_status(f"{head}\n{run.message}\n规范检查：Error {v['error']} · Warning {v['warning']} · Info {v['info']}", tone)
        _render_history()


def _show_preview(assets: list[str]) -> None:
    if _STATE["widget"] is None or not _has_prop(_STATE["widget"], "PreviewImage"):
        return
    from . import ui_style

    for path in assets:
        asset = unreal.load_asset(path)
        if isinstance(asset, unreal.Texture2D) and (path.endswith("_D") or path.endswith("_Concept_D")):
            ui_style.show_preview(_STATE["widget"], asset)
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
        title = _KIND_TEXT.get(run.kind, run.kind) + "  " + f"{run.job_id or '-'}"
        model = ((run.job or {}).get("metadata") or {}).get("ArtFlow.ModelName")
        if model:
            title += f"  {model}"
        detail = f"总 {run.elapsed_s:.0f}s · 服务端 {server or 0:.0f}s" + (f" · {steps}" if steps else "")
        ui_style.history_row(box, i, _STATE_TEXT.get(run.state, run.state), ui_style.run_tone(run.state),
                             title, detail, run.message)
