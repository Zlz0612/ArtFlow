"""「规则设置」面板背后的数据模型：哪些设置项能改、怎么校验、改了什么、怎么写回个人设置文件。

本模块不依赖 unreal（规则信息以 meta 字典传入），便于在编辑器外做单元测试。
面板（artflow/ui_settings.py）只负责显示和把用户输入交给这里。

设计取舍：
- 只开放常用的数值阈值（约 20 项），每项有中文名、单位、范围；路径匹配、贴图用途表这类复杂配置仍只在 YAML 里，
  避免美术改出整套规则都失效的配置。
- 写回时只记录「与项目默认不同」的项，所以项目默认以后调整了，没被个人改过的项会自动跟上。
- 锁定的规则（引擎 / 硬件硬限制）不能关、不能改严重度；即使有人手改了个人文件，model.is_enabled 也会忽略。
"""

from __future__ import annotations

import copy
from dataclasses import dataclass, field
from typing import Any, Optional

from .config import Config, deep_merge, save_user_config
from .model import SEVERITIES

SEVERITY_LABELS = {"error": "错误", "warning": "警告", "info": "提示"}
CATEGORY_LABELS = {"naming": "命名", "directory": "目录", "general": "通用", "texture": "贴图", "mesh": "网格",
                   "material": "材质"}


@dataclass(frozen=True)
class SettingItem:
    """一个可在面板上编辑的数值阈值。key 是配置点路径，列表元素用「#序号」，例如 mesh.lightmap_resolution#0。"""

    key: str
    label: str
    kind: str                      # "int" | "float"
    minimum: float
    maximum: float
    unit: str = ""
    pot: bool = False              # 必须是 2 的幂
    rule_ids: tuple = ()
    locked_reason: str = ""

    @property
    def locked(self) -> bool:
        return bool(self.locked_reason)


SETTINGS: tuple[SettingItem, ...] = (
    SettingItem("naming.max_name_length", "资产名最大长度", "int", 16, 128, "字符", rule_ids=("NAME-005",)),
    SettingItem("naming.max_package_path_length", "资产路径最大长度", "int", 64, 260, "字符", rule_ids=("NAME-005",)),
    SettingItem("texture.max_size.default", "贴图尺寸上限：普通", "int", 256, 8192, "px", pot=True, rule_ids=("TEX-002",)),
    SettingItem("texture.max_size.hero", "贴图尺寸上限：Hero", "int", 256, 8192, "px", pot=True, rule_ids=("TEX-002",)),
    SettingItem("texture.max_size.vfx", "贴图尺寸上限：特效", "int", 64, 4096, "px", pot=True, rule_ids=("TEX-002",)),
    SettingItem("texture.max_size.ui", "贴图尺寸上限：UI", "int", 64, 8192, "px", pot=True, rule_ids=("TEX-002",)),
    SettingItem("texture.vt_min_size", "建议开虚拟纹理的最小尺寸", "int", 1024, 16384, "px", pot=True,
                rule_ids=("TEX-010",)),
    SettingItem("mesh.tiers.prop_small.max_tris", "三角面预算：小道具", "int", 50, 1_000_000, "面", rule_ids=("MESH-001",)),
    SettingItem("mesh.tiers.prop_medium.max_tris", "三角面预算：中道具", "int", 50, 1_000_000, "面", rule_ids=("MESH-001",)),
    SettingItem("mesh.tiers.prop_large.max_tris", "三角面预算：大道具", "int", 50, 1_000_000, "面", rule_ids=("MESH-001",)),
    SettingItem("mesh.tiers.hero.max_tris", "三角面预算：Hero", "int", 50, 5_000_000, "面", rule_ids=("MESH-001",)),
    SettingItem("mesh.tiers.environment.max_tris", "三角面预算：环境", "int", 50, 5_000_000, "面", rule_ids=("MESH-001",)),
    SettingItem("mesh.min_lods", "最少 LOD 级数", "int", 1, 8, "级", rule_ids=("MESH-002",)),
    SettingItem("mesh.lod_max_ratio", "相邻 LOD 面数比上限", "float", 0.1, 0.95, "", rule_ids=("MESH-003",)),
    SettingItem("mesh.max_convex_hulls", "简单碰撞凸包上限", "int", 1, 64, "个", rule_ids=("MESH-006",)),
    SettingItem("mesh.lightmap_resolution#0", "光照贴图分辨率下限", "int", 4, 4096, "px", pot=True, rule_ids=("MESH-009",)),
    SettingItem("mesh.lightmap_resolution#1", "光照贴图分辨率上限", "int", 4, 4096, "px", pot=True, rule_ids=("MESH-009",)),
    SettingItem("mesh.max_uv_channels", "UV 通道上限", "int", 1, 8, "个", rule_ids=("MESH-010",)),
    SettingItem("mesh.nanite_tri_threshold", "建议开 Nanite 的面数", "int", 1000, 10_000_000, "面", rule_ids=("MESH-011",)),
    SettingItem("mesh.pivot_tolerance_cm", "Pivot 偏离容差", "float", 0.01, 100, "cm", rule_ids=("MESH-013",)),
    SettingItem("mesh.max_material_slots", "材质槽上限", "int", 1, 32, "个", rule_ids=("MESH-015",)),
    SettingItem("material.max_instance_depth", "材质实例继承深度上限", "int", 1, 8, "层", rule_ids=("MAT-003",)),
    SettingItem("material.max_pixel_instructions", "像素着色器指令上限", "int", 50, 5000, "条", rule_ids=("MAT-006",)),
    SettingItem("material.max_samplers", "采样器上限", "int", 16, 16, "个", rule_ids=("MAT-007",),
                locked_reason="DX11 / SM5 的硬件上限，超过直接编译失败"),
)

_BY_KEY = {s.key: s for s in SETTINGS}

# 成对的上下限：保存前检查下限 <= 上限
_PAIRS = (("mesh.lightmap_resolution#0", "mesh.lightmap_resolution#1"),)


def item(key: str) -> SettingItem:
    return _BY_KEY[key]


def items_for_rule(rule_id: str) -> list[SettingItem]:
    return [s for s in SETTINGS if rule_id in s.rule_ids]


# ------------------------------------------------------------------ 点路径读写（支持 #序号）

def _split(key: str) -> tuple[list[str], Optional[int]]:
    path, _, idx = key.partition("#")
    return path.split("."), (int(idx) if idx else None)


def get_value(data: dict, key: str) -> Any:
    parts, idx = _split(key)
    node: Any = data
    for p in parts:
        if not isinstance(node, dict) or p not in node:
            return None
        node = node[p]
    if idx is not None:
        return node[idx] if isinstance(node, list) and idx < len(node) else None
    return node


def _set_value(data: dict, key: str, value: Any, base: dict) -> None:
    """写到 data（个人设置）；列表元素需要整段写入，缺的元素从 base 补。"""
    parts, idx = _split(key)
    node = data
    for p in parts[:-1]:
        node = node.setdefault(p, {})
    if idx is None:
        node[parts[-1]] = value
        return
    current = node.get(parts[-1])
    if not isinstance(current, list):
        current = list(get_value(base, ".".join(parts)) or [])
    current = list(current)
    while len(current) <= idx:
        current.append(None)
    current[idx] = value
    node[parts[-1]] = current


def _prune(data: dict) -> dict:
    """去掉空字典。"""
    out = {}
    for k, v in data.items():
        if isinstance(v, dict):
            v = _prune(v)
            if not v:
                continue
        out[k] = v
    return out


# ------------------------------------------------------------------ 输入解析与校验

def format_value(s: SettingItem, value: Any) -> str:
    if value is None:
        return ""
    if s.kind == "int":
        return str(int(value))
    return f"{float(value):g}"


def parse_value(s: SettingItem, text: str) -> tuple[Optional[float], str]:
    """把输入框文字转成值。返回 (值, 错误信息)；错误信息为空表示合法。"""
    raw = (text or "").strip().replace(",", "").replace("，", "")
    if not raw:
        return None, "不能为空"
    try:
        value: Any = float(raw)
    except ValueError:
        return None, "请输入数字"
    if s.kind == "int":
        if value != int(value):
            return None, "请输入整数"
        value = int(value)
    if not (s.minimum <= value <= s.maximum):
        return None, f"范围 {format_value(s, s.minimum)}–{format_value(s, s.maximum)}"
    if s.pot and (int(value) <= 0 or int(value) & (int(value) - 1)):
        return None, "必须是 2 的幂（256、512、1024…）"
    return value, ""


# ------------------------------------------------------------------ 面板的数据模型

@dataclass
class RuleState:
    enabled: bool
    severity: str


@dataclass
class SettingsModel:
    """一次编辑会话：基准（内置默认 + 项目设置）、已保存的个人设置、未保存的修改。"""

    base: dict                                    # 内置默认 + 项目设置
    rules: list[dict]                             # model.Rule.meta() 列表
    saved_user: dict = field(default_factory=dict)
    pending_values: dict = field(default_factory=dict)    # key -> value
    pending_rules: dict = field(default_factory=dict)     # rule_id -> RuleState
    errors: dict = field(default_factory=dict)            # key -> 错误信息（输入不合法时）

    @classmethod
    def from_config(cls, cfg: Config, rule_metas: list[dict]) -> "SettingsModel":
        return cls(base=copy.deepcopy(cfg.base_data), rules=list(rule_metas),
                   saved_user=copy.deepcopy(cfg.user_data))

    # ---- 当前生效值（基准 → 已保存个人设置 → 未保存修改）
    def _merged(self) -> dict:
        return deep_merge(self.base, self.saved_user)

    def base_value(self, key: str) -> Any:
        return get_value(self.base, key)

    def value(self, key: str) -> Any:
        if key in self.pending_values:
            return self.pending_values[key]
        return get_value(self._merged(), key)

    def rule_meta(self, rule_id: str) -> dict:
        for m in self.rules:
            if m["id"] == rule_id:
                return m
        raise KeyError(rule_id)

    def _rule_state_in(self, data: dict, meta: dict) -> RuleState:
        ov = ((data.get("rules") or {}).get(meta["id"]) or {})
        sev = ov.get("severity") if ov.get("severity") in SEVERITIES else meta["severity"]
        return RuleState(bool(ov.get("enabled", True)), sev)

    def base_rule_state(self, rule_id: str) -> RuleState:
        return self._rule_state_in(self.base, self.rule_meta(rule_id))

    def rule_state(self, rule_id: str) -> RuleState:
        meta = self.rule_meta(rule_id)
        if meta.get("locked"):
            return RuleState(True, meta["severity"])
        if rule_id in self.pending_rules:
            return self.pending_rules[rule_id]
        return self._rule_state_in(self._merged(), meta)

    # ---- 修改
    def set_text(self, key: str, text: str) -> str:
        """输入框提交时调用。返回错误信息（空字符串表示已接受）。"""
        s = item(key)
        if s.locked:
            return f"已锁定：{s.locked_reason}"
        value, err = parse_value(s, text)
        if err:
            self.errors[key] = err
            return err
        self.errors.pop(key, None)
        self.pending_values[key] = value
        return ""

    def set_rule(self, rule_id: str, enabled: Optional[bool] = None, severity: Optional[str] = None) -> str:
        meta = self.rule_meta(rule_id)
        if meta.get("locked"):
            return f"已锁定：{meta.get('lock_reason')}"
        if severity is not None and severity not in SEVERITIES:
            return f"未知严重度 {severity}"
        cur = self.rule_state(rule_id)
        self.pending_rules[rule_id] = RuleState(cur.enabled if enabled is None else bool(enabled),
                                                cur.severity if severity is None else severity)
        return ""

    def reset_item(self, key: str) -> None:
        """单项恢复项目默认（未保存，保存后生效）。"""
        self.errors.pop(key, None)
        self.pending_values[key] = self.base_value(key)

    def reset_rule(self, rule_id: str) -> None:
        self.pending_rules[rule_id] = self.base_rule_state(rule_id)

    def reset_all(self) -> None:
        self.errors.clear()
        for s in SETTINGS:
            self.pending_values[s.key] = self.base_value(s.key)
        for m in self.rules:
            self.pending_rules[m["id"]] = self.base_rule_state(m["id"])

    def discard(self) -> None:
        self.pending_values.clear()
        self.pending_rules.clear()
        self.errors.clear()

    # ---- 状态
    def is_item_modified(self, key: str) -> bool:
        """与项目默认不同（不管是否已保存）。"""
        return self.value(key) != self.base_value(key)

    def is_rule_modified(self, rule_id: str) -> bool:
        return self.rule_state(rule_id) != self.base_rule_state(rule_id)

    def has_unsaved(self) -> bool:
        return self.to_user_data() != _prune(copy.deepcopy(self.saved_user))

    def modified_count(self) -> int:
        return (sum(1 for s in SETTINGS if self.is_item_modified(s.key))
                + sum(1 for m in self.rules if self.is_rule_modified(m["id"])))

    def validate(self) -> list[str]:
        problems = [f"{item(k).label}：{e}" for k, e in self.errors.items()]
        for lo_key, hi_key in _PAIRS:
            lo, hi = self.value(lo_key), self.value(hi_key)
            if lo is not None and hi is not None and lo > hi:
                problems.append(f"{item(lo_key).label}（{lo}）不能大于{item(hi_key).label}（{hi}）")
        return problems

    # ---- 写回
    def to_user_data(self) -> dict:
        """生成个人设置：只包含与基准不同的项。保留个人文件里面板不管的其他键（例如 TA 教美术手写的高级项）。"""
        out = copy.deepcopy(self.saved_user)
        for s in SETTINGS:
            parts, idx = _split(s.key)
            # 先清掉这一项，再按需要写回
            node = out
            for p in parts[:-1]:
                node = node.get(p) if isinstance(node, dict) else None
                if node is None:
                    break
            if isinstance(node, dict) and parts[-1] in node:
                if idx is None:
                    del node[parts[-1]]
                else:
                    lst = node[parts[-1]]
                    if isinstance(lst, list) and idx < len(lst):
                        lst[idx] = get_value(self.base, s.key)
                    if lst == get_value(self.base, ".".join(parts)):
                        del node[parts[-1]]
        for s in SETTINGS:
            if s.locked:
                continue
            value = self.value(s.key)
            if value is not None and value != self.base_value(s.key):
                _set_value(out, s.key, value, self.base)
        rules_out = {}
        for m in self.rules:
            if m.get("locked"):
                continue
            state, base = self.rule_state(m["id"]), self.base_rule_state(m["id"])
            diff = {}
            if state.enabled != base.enabled:
                diff["enabled"] = state.enabled
            if state.severity != base.severity:
                diff["severity"] = state.severity
            if diff:
                rules_out[m["id"]] = diff
        known = {m["id"] for m in self.rules}
        others = {k: v for k, v in (out.get("rules") or {}).items() if k not in known}
        out.pop("rules", None)
        if rules_out or others:
            out["rules"] = {**others, **rules_out}
        return _prune(out)

    def save(self, user_path=None):
        """校验通过后写个人设置文件，返回路径。"""
        problems = self.validate()
        if problems:
            raise ValueError("；".join(problems))
        data = self.to_user_data()
        path = save_user_config(data, user_path)
        self.saved_user = copy.deepcopy(data)
        self.pending_values.clear()
        self.pending_rules.clear()
        return path
