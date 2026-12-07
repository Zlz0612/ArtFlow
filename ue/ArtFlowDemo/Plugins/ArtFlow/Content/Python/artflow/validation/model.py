"""规则模型：Rule / Issue / 注册表。不依赖 unreal，可在编辑器外测试。

一条规则 = 元数据（id、类别、严重度、适用资产类型、修复方式）+ check 函数 + 可选 fix 函数。

    @rule("TEX-003", "texture", "error", "sRGB 与用途一致", applies_to=("Texture2D",), fix="undoable")
    def tex_srgb(ctx):
        if ...:
            yield "期望 sRGB=False", {"expected": False}

    @tex_srgb.fixer
    def _fix(ctx, issue):
        ctx.obj.set_editor_property("srgb", issue.data["expected"])
        return "sRGB -> False"
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Callable, Iterable, Optional

SEVERITIES = ("error", "warning", "info")
CATEGORIES = ("naming", "directory", "general", "texture", "mesh", "material")

# 修复方式：
#   undoable   —— 在 ScopedEditorTransaction 里执行，Ctrl+Z 可撤销
#   irreversible —— 重命名 / 删除 / 修 Redirector 这类，引擎不进 Undo 栈；默认不勾选，执行时写反向操作日志
#   None       —— 只检查，不提供自动修复
FIX_MODES = ("undoable", "irreversible", None)

FOLDER = "__folder__"  # applies_to 里用它表示「按目录检查」的规则


@dataclass
class Issue:
    rule_id: str
    severity: str
    category: str
    asset: str            # 资产 object path（/Game/A/T_X.T_X）或目录路径（目录规则）
    asset_class: str
    message: str
    fix_mode: Optional[str] = None
    data: dict = field(default_factory=dict)

    @property
    def fixable(self) -> bool:
        return self.fix_mode is not None

    @property
    def key(self) -> str:
        return f"{self.rule_id}|{self.asset}"

    def to_dict(self) -> dict:
        d = asdict(self)
        d["fixable"] = self.fixable
        return d

    @classmethod
    def from_dict(cls, d: dict) -> "Issue":
        return cls(**{k: d[k] for k in ("rule_id", "severity", "category", "asset", "asset_class",
                                        "message", "fix_mode", "data") if k in d})


CheckFn = Callable[[Any], Iterable]   # yield (message, data) 或 message
FixFn = Callable[[Any, Issue], str]   # 返回修复描述，失败时 raise


@dataclass
class Rule:
    id: str
    category: str
    severity: str
    title: str
    check_fn: CheckFn
    applies_to: tuple = ("*",)     # 资产类名；"*" 表示全部资产；FOLDER 表示目录规则
    fix_mode: Optional[str] = None
    on_save: bool = True           # 保存时（Data Validation）是否运行：开销大的规则设 False
    description: str = ""
    fix_fn: Optional[FixFn] = None
    lock_reason: str = ""          # 非空表示锁定：背后是引擎 / 硬件硬限制，个人设置不能关闭、不能改严重度

    @property
    def locked(self) -> bool:
        return bool(self.lock_reason)

    def fixer(self, fn: FixFn) -> FixFn:
        if self.fix_mode is None:
            raise ValueError(f"{self.id} 声明为不可修复，不能挂 fixer")
        self.fix_fn = fn
        return fn

    def applies(self, class_name: str) -> bool:
        if FOLDER in self.applies_to or class_name == FOLDER:
            return FOLDER in self.applies_to and class_name == FOLDER
        return "*" in self.applies_to or class_name in self.applies_to

    def meta(self) -> dict:
        return {"id": self.id, "category": self.category, "severity": self.severity, "title": self.title,
                "applies_to": list(self.applies_to), "fix_mode": self.fix_mode, "on_save": self.on_save,
                "description": self.description, "locked": self.locked, "lock_reason": self.lock_reason}


_REGISTRY: dict[str, Rule] = {}


def rule(rule_id: str, category: str, severity: str, title: str, *, applies_to: tuple = ("*",),
         fix: Optional[str] = None, on_save: bool = True, description: str = "",
         locked: str = "") -> Callable[[CheckFn], Rule]:
    """locked：锁定原因（非空即锁定）。"""
    if severity not in SEVERITIES:
        raise ValueError(f"{rule_id}: 未知严重度 {severity}")
    if category not in CATEGORIES:
        raise ValueError(f"{rule_id}: 未知类别 {category}")
    if fix not in FIX_MODES:
        raise ValueError(f"{rule_id}: 未知修复方式 {fix}")

    def deco(fn: CheckFn) -> Rule:
        if rule_id in _REGISTRY:
            raise ValueError(f"规则 id 重复：{rule_id}")
        r = Rule(rule_id, category, severity, title, fn, tuple(applies_to), fix, on_save,
                 description or (fn.__doc__ or "").strip(), lock_reason=locked)
        _REGISTRY[rule_id] = r
        return r

    return deco


def all_rules() -> list[Rule]:
    return sorted(_REGISTRY.values(), key=lambda r: (CATEGORIES.index(r.category), r.id))


def get_rule(rule_id: str) -> Rule:
    return _REGISTRY[rule_id]


def clear_registry() -> None:
    """模块重载（开发期 reload）时先清空，避免重复注册报错。"""
    _REGISTRY.clear()


def effective_severity(r: Rule, cfg) -> str:
    if r.locked or not cfg:
        return r.severity
    sev = cfg.rule_override(r.id).get("severity")
    return sev if sev in SEVERITIES else r.severity


def is_enabled(r: Rule, cfg) -> bool:
    if r.locked or not cfg:
        return True   # 锁定的规则无论配置怎么写都运行
    return bool(cfg.rule_override(r.id).get("enabled", True))


def normalize_findings(found) -> list[tuple[str, dict]]:
    """check 函数可以 yield 字符串，或 (message, data) 元组。"""
    out = []
    for item in found or ():
        if isinstance(item, tuple):
            msg, data = item[0], (item[1] if len(item) > 1 else {}) or {}
        else:
            msg, data = str(item), {}
        out.append((msg, data))
    return out
