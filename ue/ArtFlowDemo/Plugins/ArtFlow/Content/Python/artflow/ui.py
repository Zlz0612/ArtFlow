"""ArtFlow 编辑器 UI：Tools 菜单 + EUW 面板。

UI 要薄：EUW 资产里只放「按名字约定」的控件，没有任何蓝图逻辑；打开面板后由 Python 找到这些控件、
绑定按钮事件、动态生成问题列表。这样 EUW 可以随时重建（手动或 MCP 自动），逻辑只维护一份。

EUW_ArtFlow_Validator 需要的控件（名字必须一致，类型见括号）：
    PathText (EditableTextBox)        扫描目录
    BtnUseSelected (Button)            用 Content Browser 当前目录 / 选中目录填充 PathText
    BtnScan (Button)                   扫描并生成报告
    BtnSelectAll (Button)              勾选全部可修复问题
    BtnFix (Button)                    修复勾选的问题
    CbIrreversible (CheckBox)          允许不可撤销的修复（重命名 / 删空目录 / 修 Redirector）
    BtnOpenReport (Button)             用浏览器打开 HTML 报告
    BtnRules (Button，可选)             打开「规则设置」面板（artflow/ui_settings.py）
    SummaryText (TextBlock)            扫描 / 修复结果摘要
    IssueList (ScrollBox / VerticalBox) 问题列表容器（行由 Python 动态生成）
"""

from __future__ import annotations

import webbrowser

import unreal

from .ui_events import bind_event, release_events

PANEL_ASSET = "/ArtFlow/UI/EUW_ArtFlow_Validator"
PANEL_TAB_ID = "ArtFlowValidatorTab"
DEFAULT_SCAN_PATH = "/Game/ArtFlow"

_STATE: dict = {"widget": None, "rows": [], "issues": [], "bound": False}


def _log(msg: str) -> None:
    unreal.log(f"[ArtFlow] {msg}")


# ======================================================================== 面板

def spawn_panel(asset_path: str):
    """以编辑器标签页打开 EUW，返回控件实例。资产不存在时返回 None 并提示。"""
    bp = unreal.load_asset(asset_path)
    if bp is None:
        unreal.log_warning(f"[ArtFlow] 找不到 {asset_path}，请按 docs/validation.md 搭建面板；"
                           "也可以先用 Tools > ArtFlow 菜单里的扫描命令")
        return None
    sub = unreal.get_editor_subsystem(unreal.EditorUtilitySubsystem)
    if isinstance(bp, unreal.EditorUtilityWidgetBlueprint):   # 手动在 Content Browser 里建的 EUW
        widget = sub.spawn_and_register_tab(bp)
    else:   # 由 Unreal MCP（UMGToolSet）建的是「父类为 EditorUtilityWidget 的普通 Widget Blueprint」
        cls = unreal.EditorAssetLibrary.load_blueprint_class(asset_path)
        widget = sub.spawn_and_register_tab_generated_class(cls)
        if widget is None and sub.close_tab_by_id(f"{cls.get_path_name()}_ActiveTab"):
            # 新建 / 切换关卡时引擎会清空面板内容（EditorUtilitySubsystem::OnMapChanged），标签页却留着占位，
            # 再打开只会找到这个空壳并返回 None。关掉空壳再开一次。
            widget = sub.spawn_and_register_tab_generated_class(cls)
    if widget is None:
        raise RuntimeError(f"打开面板失败：{asset_path}")
    return widget


def open_panel():
    """打开规范检查面板并完成事件绑定。"""
    widget = spawn_panel(PANEL_ASSET)
    if widget is None:
        return None
    bind(widget)
    return widget


def find_child(widget, name):
    child = widget.get_editor_property(name) if _has_prop(widget, name) else None
    if child is None:
        raise LookupError(f"面板缺少控件 {name}（名字需与面板脚本顶部说明一致，并勾选 Is Variable）")
    return child


_w = find_child


def _has_prop(obj, name) -> bool:
    try:
        obj.get_editor_property(name)
        return True
    except Exception:  # noqa: BLE001
        return False


def bind(widget) -> None:
    """按控件名绑定事件。重复打开面板时会重新绑定到新实例。"""
    _STATE["widget"] = widget
    release_events("validator")
    path_text = _w(widget, "PathText")
    if not str(path_text.get_text()):
        path_text.set_text(unreal.Text(DEFAULT_SCAN_PATH))
    bind_event("validator", _w(widget, "BtnUseSelected").on_clicked, on_use_selected)
    bind_event("validator", _w(widget, "BtnScan").on_clicked, on_scan)
    bind_event("validator", _w(widget, "BtnSelectAll").on_clicked, on_select_all)
    bind_event("validator", _w(widget, "BtnFix").on_clicked, on_fix)
    bind_event("validator", _w(widget, "BtnOpenReport").on_clicked, on_open_report)
    if _has_prop(widget, "BtnRules") and widget.get_editor_property("BtnRules") is not None:
        bind_event("validator", _w(widget, "BtnRules").on_clicked, on_open_rules)
    from . import ui_style

    ui_style.style_tree(ui_style.root_of(_w(widget, "IssueList")))
    _set_summary("选择目录后点「扫描」。" + _personal_note())


def _set_summary(text: str, tone: str = "idle") -> None:
    from . import ui_style

    ui_style.set_status(_STATE["widget"], text, tone, name="SummaryText")


# ======================================================================== 事件

def on_use_selected() -> None:
    folders = unreal.EditorUtilityLibrary.get_selected_folder_paths() or []
    path = str(folders[0]) if folders else ""
    if not path:
        cb = unreal.EditorUtilityLibrary.get_current_content_browser_path()
        path = str(cb) if cb else DEFAULT_SCAN_PATH
    # 选中目录返回的是 /All/Game/... 形式的虚拟路径，去掉前缀
    if path.startswith("/All/"):
        path = path[4:]
    _w(_STATE["widget"], "PathText").set_text(unreal.Text(path))


def on_scan() -> None:
    from . import validation

    path = str(_w(_STATE["widget"], "PathText").get_text()).strip() or DEFAULT_SCAN_PATH
    out = validation.scan_and_report([p.strip() for p in path.split(";") if p.strip()])
    result = out["result"]
    _STATE["issues"] = list(result.issues)
    _fill_list(result.issues)
    c = result.counts()
    fixable = sum(1 for i in result.issues if i.fixable)
    tone = "error" if c["error"] else ("warn" if c["warning"] else "ok")
    _set_summary(f"{result.asset_count} 个资产 / {result.folder_count} 个目录 · Error {c['error']} · "
                 f"Warning {c['warning']} · Info {c['info']} · 可修复 {fixable} · 耗时 {result.duration_s:.1f}s"
                 + _personal_note(), tone)


def on_select_all() -> None:
    for row in _STATE["rows"]:
        if row["check"] is not None:
            row["check"].set_is_checked(True)


def on_fix() -> None:
    from . import validation

    chosen = [row["issue"] for row in _STATE["rows"] if row["check"] is not None and row["check"].is_checked()]
    if not chosen:
        _set_summary("没有勾选任何问题。", "warn")
        return
    allow_irr = _w(_STATE["widget"], "CbIrreversible").is_checked()
    fx = validation.fix(chosen, dry_run=False, allow_irreversible=allow_irr)
    skipped_irr = sum(1 for s in fx["skipped"] if "不可撤销" in s["reason"])
    msg = f"修复 {len(fx['applied'])} 项，失败 {len(fx['failed'])} 项"
    if skipped_irr:
        msg += f"，{skipped_irr} 项不可撤销修复被跳过（勾选「允许不可撤销修复」后再试）"
    if fx["transaction"]:
        msg += "。Ctrl+Z 可撤销本次修复"
    on_scan()   # 复检并刷新列表
    _set_summary(msg + "\n" + str(_w(_STATE["widget"], "SummaryText").get_text()),
                 "error" if fx["failed"] else "ok")


def _personal_note() -> str:
    """当前生效配置里有个人设置时给出提示，避免「我这里查出来和别人不一样」说不清。"""
    from .validation.config import load_config

    cfg = load_config()
    if not cfg.user_data:
        return ""
    return "\n（正在使用你的个人规则设置；在「规则设置」里可以查看或恢复默认）"


def on_open_rules() -> None:
    from . import ui_settings

    ui_settings.open_panel()


def on_open_report() -> None:
    from . import validation

    files = validation.last_report()
    if not files:
        _set_summary("还没有报告，先扫描。", "warn")
        return
    webbrowser.open(files["html"])


# ======================================================================== 列表

_SEV_TONE = {"error": "error", "warning": "warn", "info": "info"}
_SEV_LABEL = {"error": "ERROR", "warning": "WARN", "info": "INFO"}


def _fill_list(issues) -> None:
    """问题列表：[勾选] [严重度徽标] 资产名 / 规则号 · 说明 [修复方式]。"""
    from . import ui_style as S

    container = _w(_STATE["widget"], "IssueList")
    container.clear_children()
    _STATE["rows"] = []
    if not issues:
        S.empty_hint(container, "没有发现问题。")
        return
    order = {"error": 0, "warning": 1, "info": 2}
    for idx, issue in enumerate(sorted(issues, key=lambda i: (order[i.severity], i.rule_id, i.asset))):
        check = None
        if issue.fixable:
            check = unreal.new_object(unreal.CheckBox, outer=container)
            check.set_tool_tip_text(unreal.Text("可撤销修复" if issue.fix_mode == "undoable" else "不可撤销修复"))
            lead = check
        else:
            lead = unreal.new_object(unreal.Spacer, outer=container)
            lead.set_size(unreal.Vector2D(20, 1))
        name = issue.asset.rsplit("/", 1)[-1].split(".")[0]
        body = S.stack(container,
                       S.text(container, name, 10, S.TEXT, bold=True),
                       S.text(container, f"{issue.rule_id} · {issue.message}", 9, S.MUTED, wrap=True))
        cells = [(lead, 0.0), (S.badge(container, _SEV_LABEL[issue.severity], _SEV_TONE[issue.severity], 56), 0.0),
                 (body, 1.0)]
        if not issue.fixable:
            cells.append((S.badge(container, "需人工", "idle"), 0.0))
        elif issue.fix_mode == "irreversible":
            cells.append((S.badge(container, "不可撤销", "warn"), 0.0))
        S.list_row(container, idx, cells, tooltip=issue.asset)
        _STATE["rows"].append({"issue": issue, "check": check})


# ======================================================================== Tools 菜单

def register_menus() -> None:
    menus = unreal.ToolMenus.get()
    main = menus.find_menu("LevelEditor.MainMenu.Tools")
    if main is None:
        return
    section = "ArtFlow"
    main.add_section(section, unreal.Text("ArtFlow"))
    entries = [
        ("ArtFlowValidatorPanel", "ArtFlow：规范检查面板", "import artflow.ui as u; u.open_panel()"),
        ("ArtFlowConceptPanel", "ArtFlow：概念图 / 贴图生成", "import artflow.ui_concept as c; c.open_panel()"),
        ("ArtFlowMeshPanel", "ArtFlow：图生 3D → 入库", "import artflow.ui_mesh as m; m.open_panel()"),
        ("ArtFlowVfxPanel", "ArtFlow：特效 Flipbook → Niagara", "import artflow.ui_vfx as x; x.open_panel()"),
        ("ArtFlowInboxPanel", "ArtFlow：需求单入库（审核通过自动导入）", "import artflow.ui_inbox as i; i.open_panel()"),
        ("ArtFlowToggleAutoImport", "ArtFlow：开 / 关自动入库",
         "import artflow.autoimport as a; a.toggle()"),
        ("ArtFlowRulesPanel", "ArtFlow：规则设置（个人）", "import artflow.ui_settings as s; s.open_panel()"),
        ("ArtFlowScanContent", "ArtFlow：扫描 /Game/ArtFlow 并打开报告",
         "from artflow import validation as v; v.scan_and_report(['/Game/ArtFlow'], open_report=True)"),
        ("ArtFlowValidationSelftest", "ArtFlow：规范检查回归测试（会重建测试资产）",
         "from artflow.validation import selftest; selftest.run()"),
    ]
    for name, label, cmd in entries:
        entry = unreal.ToolMenuEntryExtensions.init_menu_entry(
            unreal.Name("ArtFlow"), unreal.Name(name), unreal.Text(label), unreal.Text(label),
            unreal.ToolMenuStringCommandType.PYTHON, unreal.Name(""), cmd)
        main.add_menu_entry(section, entry)
    menus.refresh_all_widgets()
