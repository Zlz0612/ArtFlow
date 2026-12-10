"""声明式重建 ArtFlow 的 6 个 EUW 面板（布局 + 样式写进资产）。

为什么用脚本建：EUW 是二进制 .uasset，手工在 UMG 设计器里拖控件既难复现也难审查。这里用一份 Python
描述面板结构，通过编辑器自带的 UMGToolSet（Unreal MCP 用的同一套 C++ 接口）逐个加控件、设样式，
编译并保存。控件名与各面板脚本（ui.py / ui_concept.py / ...）顶部约定的一致，逻辑代码不用改。

用法（编辑器 Output Log，或 scripts/ue_exec.py）：
    from artflow import ui_build
    ui_build.build_all()                 # 重建 6 个面板并保存
    ui_build.build("Concept")            # 只重建一个
    ui_build.build("Concept", folder="/Game/ArtFlowScratch")   # 建到别的目录试样式

重建会删掉面板原有的整棵控件树（面板里没有蓝图逻辑，所以不会丢东西）；已打开的面板标签需要关掉重开。
"""

from __future__ import annotations

import unreal

from . import ui_style as S

FOLDER = "/ArtFlow/UI"
LABEL_W = 76.0

# ======================================================================== 节点描述


class N:
    """一个待创建的控件：类、名字、子节点、创建后的样式回调、在父容器里的槽位设置。"""

    def __init__(self, cls, name: str | None = None, children=(), init=None, slot: dict | None = None):
        self.cls, self.name, self.children, self.init = cls, name, list(children), init
        self.slot = dict(slot or {})

    def at(self, **slot) -> "N":
        self.slot.update(slot)
        return self


def _txt_init(size, rgb, bold, wrap, value):
    def init(w):
        w.set_editor_property("text", unreal.Text(value))
        f = w.get_editor_property("font")
        w.set_editor_property("font", S.font(f, size, bold))
        w.set_editor_property("color_and_opacity", S.sc(rgb))
        if wrap:
            w.set_editor_property("auto_wrap_text", True)
    return init


def txt(value: str, name=None, size=10, rgb=S.TEXT, bold=False, wrap=False) -> N:
    return N(unreal.TextBlock, name, init=_txt_init(size, rgb, bold, wrap, value))


def _button_style(w, kind: str) -> None:
    base, hover, press = {
        "primary": (S.ACCENT, S.ACCENT_HOVER, S.ACCENT_PRESS),
        "normal": (S.BUTTON, S.BUTTON_HOVER, S.BUTTON_PRESS),
    }[kind]
    st = w.get_editor_property("widget_style")
    st.set_editor_property("normal", S.rounded(base, 4, S.CARD_LINE if kind == "normal" else None))
    st.set_editor_property("hovered", S.rounded(hover, 4, S.INPUT_LINE if kind == "normal" else None))
    st.set_editor_property("pressed", S.rounded(press, 4))
    st.set_editor_property("disabled", S.rounded(S.BUTTON_PRESS, 4))
    st.set_editor_property("normal_padding", unreal.Margin(12, 4, 12, 4))
    st.set_editor_property("pressed_padding", unreal.Margin(12, 5, 12, 3))
    w.set_editor_property("widget_style", st)


def btn(name: str, label: str, kind="normal", tip="") -> N:
    def init(w):
        _button_style(w, kind)
        if tip:
            w.set_editor_property("tool_tip_text", unreal.Text(tip))
    lbl = txt(label, "Lbl" + name[3:], 10, S.TITLE if kind == "primary" else S.TEXT, bold=(kind == "primary"))
    return N(unreal.Button, name, [lbl.at(h="center", v="center")], init)


def _input_style(st, size=10):
    for key in ("background_image_normal", "background_image_hovered", "background_image_read_only"):
        st.set_editor_property(key, S.rounded(S.INPUT, 3, S.INPUT_LINE))
    st.set_editor_property("background_image_focused", S.rounded(S.INPUT, 3, S.ACCENT_HOVER))
    st.set_editor_property("foreground_color", S.sc(S.TEXT))
    st.set_editor_property("focused_foreground_color", S.sc(S.TITLE))
    st.set_editor_property("padding", unreal.Margin(6, 4, 6, 4))
    ts = st.get_editor_property("text_style")
    ts.set_editor_property("font", S.font(ts.get_editor_property("font"), size))
    ts.set_editor_property("color_and_opacity", S.sc(S.TEXT))
    st.set_editor_property("text_style", ts)
    return st


def edit(name: str, hint="", value="", tip="") -> N:
    def init(w):
        w.set_editor_property("widget_style", _input_style(w.get_editor_property("widget_style")))
        w.set_editor_property("hint_text", unreal.Text(hint))
        if value:
            w.set_editor_property("text", unreal.Text(value))
        if tip:
            w.set_editor_property("tool_tip_text", unreal.Text(tip))
    return N(unreal.EditableTextBox, name, init=init)


def multiline(name: str, hint="", height=64.0) -> N:
    def init(w):
        w.set_editor_property("widget_style", _input_style(w.get_editor_property("widget_style")))
        w.set_editor_property("hint_text", unreal.Text(hint))
        w.set_editor_property("auto_wrap_text", True)
    return sized(N(unreal.MultiLineEditableTextBox, name, init=init), h=height)


def combo(name: str, tip="") -> N:
    def init(w):
        f = w.get_editor_property("font")
        w.set_editor_property("font", S.font(f, 10))
        if tip:
            w.set_editor_property("tool_tip_text", unreal.Text(tip))
    return N(unreal.ComboBoxString, name, init=init)


def check(name: str, tip="") -> N:
    def init(w):
        if tip:
            w.set_editor_property("tool_tip_text", unreal.Text(tip))
    return N(unreal.CheckBox, name, init=init)


def hbox(*children, name=None) -> N:
    return N(unreal.HorizontalBox, name, children)


def vbox(*children, name=None) -> N:
    return N(unreal.VerticalBox, name, children)


def spacer(w=0.0, h=0.0, fill=0.0) -> N:
    n = N(unreal.Spacer, init=lambda x: x.set_editor_property("size", unreal.Vector2D(w, h)))
    if fill:
        n.at(fill=fill)
    return n


def sized(child: N, w: float | None = None, h: float | None = None, name=None) -> N:
    def init(x):
        if w is not None:
            x.set_width_override(w)
        if h is not None:
            x.set_height_override(h)
    return N(unreal.SizeBox, name, [child], init)


def border(child: N, rgb, radius=4.0, pad=(0, 0, 0, 0), outline=None, name=None) -> N:
    def init(x):
        x.set_editor_property("background", S.rounded(rgb, radius, outline))
        x.set_editor_property("padding", unreal.Margin(*pad))
    return N(unreal.Border, name, [child], init)


# ======================================================================== 组合件

def label(text_: str) -> N:
    return sized(txt(text_, rgb=S.MUTED).at(v="center"), w=LABEL_W).at(v="center")


def field(label_text: str, widget: N, *extra: N) -> N:
    """一行表单：固定宽度标签 + 填充的输入控件 + 可选的按钮。"""
    items = [label(label_text), widget.at(fill=1.0, v="center")]
    items += [e.at(pad=(6, 0, 0, 0), v="center") for e in extra]
    return hbox(*items)


def pair(l1: str, w1: N, l2: str, w2: N) -> N:
    """一行放两个字段。"""
    return hbox(label(l1), w1.at(fill=1.0, v="center"), spacer(w=14),
                label(l2), w2.at(fill=1.0, v="center"))


def card(title: str, *rows: N, name=None, fill=False) -> N:
    items = [txt(title, size=9, rgb=S.MUTED, bold=True)]
    items += [r.at(pad=(0, 8, 0, 0)) for r in rows]
    body = vbox(*items)
    if fill:   # 最后一行（列表）占满卡片剩余高度
        body.children[-1].at(fill=1.0)
    c = border(body, S.CARD, 6, (12, 10, 12, 12), S.CARD_LINE, name=name)
    return c.at(fill=1.0) if fill else c


def actions(*buttons: N, split: int = 1) -> N:
    """按钮条：前 split 个靠左（主操作），其余靠右。"""
    items = [b.at(pad=(0, 0, 6, 0)) for b in buttons[:split]]
    items.append(spacer(fill=1.0))
    items += [b.at(pad=(6, 0, 0, 0)) for b in buttons[split:]]
    return hbox(*items)


def status_bar(initial: str, name="StatusText") -> N:
    stripe = border(spacer(), (1, 1, 1), 2, name="StatusAccent")
    stripe.init = _chain(stripe.init, lambda x: x.set_editor_property("brush_color", S.lc(S.MUTED)))
    accent = sized(stripe.at(v="fill"), w=4).at(v="fill")
    body = txt(initial, name, size=10, rgb=S.TEXT, wrap=True)
    return border(hbox(accent, body.at(fill=1.0, pad=(10, 0, 0, 0))), S.CARD, 6, (8, 8, 10, 8), S.CARD_LINE)


def preview_card(size=256.0) -> N:
    img = sized(N(unreal.Image, "PreviewImage"), w=size, h=size).at(h="left")
    c = card("最近一次结果", img, name="PreviewCard")

    def collapse(x):
        x.set_editor_property("visibility", unreal.SlateVisibility.COLLAPSED)
    c.init = _chain(c.init, collapse)
    return c


def history_card(title="任务记录（本次会话）", name="HistoryList") -> N:
    return card(title, N(unreal.ScrollBox, name), fill=True)


def _chain(*fns):
    def run(x):
        for f in fns:
            if f:
                f(x)
    return run


def panel(title: str, subtitle: str, *sections: N) -> N:
    """面板骨架：标题栏 + 竖排的卡片。sections 里带 fill 的那一张占满剩余高度。"""
    stripe = sized(border(spacer(), S.ACCENT_HOVER, 2), w=4, h=30).at(v="center")
    head_text = vbox(txt(title, size=13, rgb=S.TITLE, bold=True),
                     txt(subtitle, size=9, rgb=S.MUTED, wrap=True).at(pad=(0, 2, 0, 0)))
    header = border(hbox(stripe, head_text.at(fill=1.0, pad=(10, 0, 0, 0))), S.HEADER, 0, (12, 10, 12, 10))
    content = vbox(*[s.at(pad=(0, 0, 0, 8)) for s in sections])
    body = vbox(header, content.at(fill=1.0, pad=(10, 10, 10, 2)))
    return border(body, S.BG, 0, name="Root")


# ======================================================================== 6 个面板

def spec_validator() -> N:
    return panel(
        "资产规范检查",
        "40+ 条规则覆盖命名 / 贴图 / 网格 / 材质 / 目录；勾选问题一键修复，修复可 Ctrl+Z 撤销。",
        card("扫描范围",
             field("目录", edit("PathText", "/Game/ArtFlow；多个目录用分号隔开", "/Game/ArtFlow"),
                   btn("BtnUseSelected", "用当前目录", tip="用 Content Browser 选中的目录或当前目录"),
                   btn("BtnScan", "扫描", "primary", "扫描并生成 HTML / CSV 报告"))),
        status_bar("选择目录后点「扫描」。", name="SummaryText"),
        card("问题列表",
             hbox(btn("BtnSelectAll", "全选可修复").at(pad=(0, 0, 8, 0), v="center"),
                  check("CbIrreversible", "重命名 / 删空目录 / 修 Redirector 不能 Ctrl+Z").at(v="center"),
                  txt("允许不可撤销的修复", rgb=S.MUTED).at(pad=(4, 0, 0, 0), v="center"),
                  spacer(fill=1.0),
                  btn("BtnOpenReport", "HTML 报告").at(pad=(6, 0, 0, 0)),
                  btn("BtnRules", "规则设置").at(pad=(6, 0, 0, 0)),
                  btn("BtnFix", "修复勾选项", "primary").at(pad=(6, 0, 0, 0))),
             N(unreal.ScrollBox, "IssueList"), fill=True),
    )


def spec_rules() -> N:
    return panel(
        "规则设置（个人）",
        "只影响本机的扫描结果，不会提交；与项目默认不同的规则显示为橙色。",
        card("筛选",
             hbox(edit("SearchText", "搜索规则编号 / 名称 / 阈值").at(fill=1.0, v="center"),
                  sized(combo("CategoryCombo"), w=140).at(pad=(8, 0, 0, 0), v="center"),
                  check("CbOnlyModified").at(pad=(12, 0, 0, 0), v="center"),
                  txt("只看改过的", rgb=S.MUTED).at(pad=(4, 0, 0, 0), v="center")),
             txt("", "InfoText", size=9, rgb=S.MUTED, wrap=True)),
        card("规则", N(unreal.ScrollBox, "RuleList"), fill=True),
        hbox(btn("BtnSave", "保存", "primary").at(pad=(0, 0, 6, 0)),
             btn("BtnDiscard", "放弃修改").at(pad=(0, 0, 6, 0)),
             btn("BtnResetAll", "全部恢复默认").at(pad=(0, 0, 6, 0)),
             btn("BtnOpenFolder", "打开设置文件夹").at(pad=(0, 0, 6, 0)),
             txt("", "StatusText", wrap=True).at(fill=1.0, v="center", pad=(6, 0, 0, 0))),
    )


def spec_concept() -> N:
    return panel(
        "概念图 / 贴图生成",
        "选中白模 → 截深度 / 线稿 → ComfyUI 出概念图；或一句描述生成无缝 D / N / ORM 贴图和材质实例。",
        card("描述",
             multiline("PromptText", "weathered wooden treasure chest with iron bands, painterly, game prop")),
        card("参数",
             pair("资产名", edit("AssetText", "留空 = 选中网格名 / Surface"), "Seed", edit("SeedText", "留空 = 随机")),
             field("风格参考", combo("StyleCombo"), btn("BtnRefreshRefs", "刷新", tip="重新读取 refs 目录"))),
        actions(btn("BtnConcept", "截图并生成概念图", "primary", "需要先在关卡里选中模型"),
                btn("BtnTexture", "生成无缝贴图", "primary", "不需要选中模型"),
                btn("BtnCancel", "取消"), btn("BtnOpenFolder", "定位结果"), split=2),
        status_bar("在关卡里选中模型，填写描述后点「截图并生成概念图」；贴图不需要选中模型。"),
        preview_card(),
        history_card(),
    )


def spec_mesh() -> N:
    return panel(
        "图生 3D → 入库",
        "概念图 → Hunyuan3D → Blender 清理 / 减面 / UV / 碰撞 / LOD → 自动导入、建材质实例并跑规范检查。",
        card("输入",
             field("概念图", edit("SourceText", "P2 任务号 concept_... 或本地 PNG / JPG 路径"),
                   btn("BtnUseSelection", "用选中贴图", tip="Content Browser 里选中概念图贴图")),
             field("资产名", edit("AssetText", "留空 = 跟随概念图"))),
        card("处理参数",
             pair("高度 (m)", edit("HeightText", value="1.0"), "三角面", edit("TrisText", value="5000",
                                                                            tip="LOD0 三角面预算")),
             pair("碰撞", combo("CollisionCombo"), "LOD 比例", edit("LodsText", value="0.5,0.25",
                                                                  tip="LOD1.. 面数比例，逗号分隔，递减")),
             pair("贴图尺寸", combo("TexSizeCombo"), "Seed", edit("SeedText", "留空 = 随机"))),
        actions(btn("BtnGenerate", "生成并导入", "primary"),
                btn("BtnCancel", "取消"), btn("BtnOpenFolder", "定位结果"), btn("BtnOpenReport", "检查报告")),
        status_bar("就绪：填好概念图来源后点「生成并导入」，全程约 2–4 分钟。"),
        preview_card(),
        history_card(),
    )


def spec_vfx() -> N:
    return panel(
        "特效 Flipbook → Niagara",
        "一句描述 → 序列帧 → 拼图集 → SubUV 材质实例 + Niagara 系统 + 场景预览 Actor。",
        card("描述",
             pair("预设", combo("PresetCombo"), "帧数", combo("FramesCombo")),
             field("描述", edit("PromptText", "一句英文描述，例如 campfire flames；留空 = 预设默认")),
             pair("资产名", edit("AssetText", "留空 = Fire / Smoke / MagicRing"), "Seed",
                  edit("SeedText", "留空 = 随机"))),
        actions(btn("BtnGenerate", "生成特效", "primary"),
                btn("BtnCancel", "取消"), btn("BtnOpenFolder", "定位资产"),
                btn("BtnSelectActor", "聚焦预览"), btn("BtnOpenReport", "检查报告")),
        status_bar("就绪：选预设、写一句描述后点「生成特效」，约 2 分钟。"),
        preview_card(),
        history_card(),
    )


def spec_inbox() -> N:
    return panel(
        "需求单入库",
        "Dify 需求单 → 审核页勾选通过 → 这里自动导入 /Game/ArtFlow/Generated/<日期>/<job_id>/。",
        card("自动入库",
             hbox(check("CbAutoImport", "状态保存在 Saved/ArtFlow/autoimport.json").at(v="center"),
                  txt("开启自动入库", bold=True).at(pad=(6, 0, 0, 0), v="center"),
                  spacer(fill=1.0),
                  txt("拉取间隔（秒）", rgb=S.MUTED).at(pad=(0, 0, 8, 0), v="center"),
                  sized(edit("IntervalText", "10"), w=64).at(v="center"))),
        actions(btn("BtnPullNow", "立即拉取", "primary", "不管开关，马上拉一次待导入队列"),
                btn("BtnOpenReview", "打开审核页"), btn("BtnOpenFolder", "定位最近入库")),
        status_bar("自动入库：关"),
        history_card("入库记录（本次会话）"),
    )


SPECS = {
    "Validator": spec_validator, "Rules": spec_rules, "Concept": spec_concept,
    "Mesh": spec_mesh, "VFX": spec_vfx, "Inbox": spec_inbox,
}


# ======================================================================== 构建

_ALIGN_H = {"left": unreal.HorizontalAlignment.H_ALIGN_LEFT, "center": unreal.HorizontalAlignment.H_ALIGN_CENTER,
            "right": unreal.HorizontalAlignment.H_ALIGN_RIGHT, "fill": unreal.HorizontalAlignment.H_ALIGN_FILL}
_ALIGN_V = {"top": unreal.VerticalAlignment.V_ALIGN_TOP, "center": unreal.VerticalAlignment.V_ALIGN_CENTER,
            "bottom": unreal.VerticalAlignment.V_ALIGN_BOTTOM, "fill": unreal.VerticalAlignment.V_ALIGN_FILL}


def _apply_slot(slot, spec: dict) -> None:
    if slot is None:
        return
    if "pad" in spec and hasattr(slot, "set_padding"):
        slot.set_padding(unreal.Margin(*spec["pad"]))
    if "fill" in spec and hasattr(slot, "set_size"):
        slot.set_size(unreal.SlateChildSize(spec["fill"], unreal.SlateSizeRule.FILL))
    if "h" in spec and hasattr(slot, "set_horizontal_alignment"):
        slot.set_horizontal_alignment(_ALIGN_H[spec["h"]])
    if "v" in spec and hasattr(slot, "set_vertical_alignment"):
        slot.set_vertical_alignment(_ALIGN_V[spec["v"]])


class _Builder:
    def __init__(self, bp):
        self.bp = bp
        self.tool = unreal.get_default_object(unreal.UMGToolSet)
        self.counter = 0

    def add(self, node: N, parent) -> None:
        named = node.name is not None
        if not named:
            self.counter += 1
            node.name = f"_{node.cls.__name__}{self.counter}"
        info = self.tool.call_method("AddWidget", (self.bp, node.cls.static_class(), node.name, parent, -1))
        w = info.get_editor_property("widget")
        if w is None:
            raise RuntimeError(f"[ArtFlow] 加控件失败：{node.name}（{node.cls.__name__}）")
        if str(w.get_name()) != node.name:
            raise RuntimeError(f"[ArtFlow] 控件名冲突：想要 {node.name}，实际 {w.get_name()}")
        self.tool.call_method("ToggleWidgetAsVariable", (self.bp, w, named))
        if node.init:
            node.init(w)
        _apply_slot(info.get_editor_property("slot"), node.slot)
        for child in node.children:
            self.add(child, w)


def _load_or_create(name: str, folder: str):
    path = f"{folder}/EUW_ArtFlow_{name}"
    bp = unreal.load_asset(path) if unreal.EditorAssetLibrary.does_asset_exist(path) else None
    tool = unreal.get_default_object(unreal.UMGToolSet)
    if bp is None:
        bp = tool.call_method("CreateWidgetBlueprint", (folder, f"EUW_ArtFlow_{name}", unreal.EditorUtilityWidget.static_class()))
        if bp is None:
            raise RuntimeError(f"[ArtFlow] 创建 {path} 失败")
    return bp, path


def build(name: str, folder: str = FOLDER, save: bool = True) -> str:
    """重建一个面板，返回资产路径。"""
    bp, path = _load_or_create(name, folder)
    tool = unreal.get_default_object(unreal.UMGToolSet)
    tree = tool.call_method("GetWidgets", (bp,))
    widgets = list(tree.get_editor_property("widgets"))
    if widgets:   # 第一个就是根；删根即删整棵树
        tool.call_method("RemoveWidget", (bp, widgets[0].get_editor_property("widget")))
    _Builder(bp).add(SPECS[name](), None)
    ok = tool.call_method("CompileWidgetBlueprint", (bp,))
    if ok is False:
        raise RuntimeError(f"[ArtFlow] 编译 {path} 失败")
    if save:
        unreal.EditorAssetLibrary.save_asset(path, only_if_is_dirty=False)
    unreal.log(f"[ArtFlow] 已重建面板 {path}")
    return path


def build_all(folder: str = FOLDER, save: bool = True) -> list[str]:
    return [build(n, folder, save) for n in SPECS]
