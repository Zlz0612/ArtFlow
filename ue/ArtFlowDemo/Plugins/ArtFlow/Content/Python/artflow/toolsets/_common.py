"""ArtFlow Toolset 公共层：事务、规模门槛、撤销记录、路径与类型转换。

为什么要有这一层（实测 / 读源码得出，UE 5.8.3）：
- MCP 调 Toolset 工具时**不会**自动包事务（只有 MCP 自己的 ToolLibrary 工具会），写操作必须自己包；
- MCP 在游戏线程上串行执行工具调用，所以这里的全局状态（撤销记录、计划表）不需要加锁；
- Interchange 导入的资产可能没有 RF_Transactional，`modify()` 返回 False 时 Ctrl+Z 无效，
  不能冒充「可撤销」，要如实报告。
"""

from __future__ import annotations

import time
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Iterable, Iterator

import unreal

# 直接调用写工具时允许影响的对象上限；超过必须先 plan_* 再 execute_plan
DIRECT_LIMIT = 20
# 删除 Actor 更危险，门槛更低
DELETE_LIMIT = 5
# 查询类工具单次返回上限，防止把上千条结果塞给 LLM
QUERY_LIMIT = 500

TX_PREFIX = "ArtFlow: "


def log(msg: str) -> None:
    unreal.log(f"[ArtFlow] {msg}")


def warn(msg: str) -> None:
    unreal.log_warning(f"[ArtFlow] {msg}")


# ------------------------------------------------------------------ 规模门槛

def require_small(count: int, plan_tool: str, limit: int = DIRECT_LIMIT, what: str = "个对象") -> None:
    """直接调用的写工具影响面超过上限时抛错，并告诉 LLM 改用哪个 plan 工具。"""
    if count > limit:
        if not plan_tool:
            raise ValueError(f"本次会修改 {count} {what}，超过直接调用上限 {limit}。这个操作没有 plan 工具："
                             f"先告诉用户总数并征得同意，再按每批 ≤ {limit} 个分批调用。")
        raise ValueError(f"本次会修改 {count} {what}，超过直接调用上限 {limit}。"
                         f"请改用 {plan_tool} 生成计划，给用户确认后再 execute_plan(plan_id, confirm=True)。")


def require_nonempty(items: list, name: str) -> None:
    if not items:
        raise ValueError(f"{name} 不能为空")


# ------------------------------------------------------------------ 撤销记录

@dataclass
class UndoRecord:
    """一次 ArtFlow 写操作留下的撤销信息。"""
    title: str
    undo_count: int                     # 事务提交后的全局 undo 栈深度；不一致说明之后又有别的操作
    non_transactional: list[str] = field(default_factory=list)
    at: float = field(default_factory=time.time)


LAST_UNDO: list[UndoRecord] = []        # 栈，最近的在最后


def active_undo_count() -> int:
    return int(unreal.ToolsetLibrary.get_active_undo_count())


@dataclass
class WriteScope:
    """write_scope() 产出的上下文：登记要改的对象，记录哪些对象实际进了事务。"""
    title: str
    touched: int = 0
    non_transactional: list[str] = field(default_factory=list)
    created: list[str] = field(default_factory=list)

    def modify(self, obj) -> bool:
        """改对象前调用。返回该对象是否被记进事务（False = 这次修改 Ctrl+Z 撤不回来）。"""
        self.touched += 1
        recorded = bool(obj.modify())
        if not recorded:
            path = obj.get_path_name()
            if path not in self.non_transactional:
                self.non_transactional.append(path)
        return recorded


@contextmanager
def write_scope(title: str) -> Iterator[WriteScope]:
    """所有写操作的唯一入口：一个 ScopedEditorTransaction，结束后登记撤销记录。

    事务里抛异常时，ScopedEditorTransaction 仍会提交已经做的部分；这里用 ToolsetLibrary.undo_transaction
    把这半截事务撤掉（不留 redo），保证「要么全做、要么不做」。
    """
    full = TX_PREFIX + title
    before = active_undo_count()
    scope = WriteScope(full)
    failed = False
    try:
        with unreal.ScopedEditorTransaction(full):
            yield scope
    except Exception:
        failed = True
        raise
    finally:
        after = active_undo_count()
        if failed:
            if after > before:
                unreal.ToolsetLibrary.undo_transaction(False)
                warn(f"「{full}」中途失败，已回滚已做的部分")
        elif after > before:
            LAST_UNDO.append(UndoRecord(full, after, list(scope.non_transactional)))
            del LAST_UNDO[:-20]
            log(f"事务「{full}」已提交，Ctrl+Z 可撤销"
                + (f"；其中 {len(scope.non_transactional)} 个对象不支持撤销" if scope.non_transactional else ""))


def undo_last() -> tuple[bool, str]:
    """撤销最近一次 ArtFlow 事务。只有它仍在 undo 栈顶时才撤，避免误撤用户自己的操作。"""
    if not LAST_UNDO:
        return False, "没有可撤销的 ArtFlow 操作"
    rec = LAST_UNDO[-1]
    now = active_undo_count()
    if now != rec.undo_count:
        return False, (f"最近的 ArtFlow 操作「{rec.title}」之后编辑器里还有别的操作（undo 栈 {rec.undo_count} → {now}），"
                       "为避免撤错不自动撤销；请在编辑器里用 Edit → Undo History 手动处理")
    if not unreal.ToolsetLibrary.undo_transaction(True):
        return False, "编辑器当前不允许撤销（可能正在保存或 GC），请稍后重试"
    LAST_UNDO.pop()
    return True, rec.title


def run_direct(title: str, items: list, fn, dry_run: bool, plan_tool: str, limit: int = DIRECT_LIMIT):
    """直接调用的写工具的公共流程：门槛检查 → dry-run 描述 或 一个事务里逐个执行 → ArtFlowWriteResult。

    fn(scope_or_None, item) -> (target, action, undoable)，见 ops.py。
    """
    from .types import ArtFlowChange, ArtFlowWriteResult
    require_nonempty(items, "目标")
    require_small(len(items), plan_tool, limit)
    res = ArtFlowWriteResult()
    res.dry_run = dry_run
    changes = []
    if dry_run:
        results = [fn(None, x) for x in items]
        created, nontx, tx = [], [], ""
    else:
        with write_scope(title) as scope:
            results = [fn(scope, x) for x in items]
        created, nontx = list(scope.created), list(scope.non_transactional)
        tx = LAST_UNDO[-1].title if LAST_UNDO and LAST_UNDO[-1].title == TX_PREFIX + title else ""
    for target, action, undoable in results:
        c = ArtFlowChange()
        c.target, c.action = target, action
        c.undoable = bool(undoable) and target not in nontx
        changes.append(c)
    res.changes, res.created, res.non_transactional, res.transaction = changes, created, nontx, tx
    if dry_run:
        res.message = f"预演：将修改 {len(changes)} 项，未做任何改动。确认后用 dry_run=False 再调用一次。"
    else:
        res.message = (f"已修改 {len(changes)} 项。"
                       + (f"可用 undo_last_artflow_action 或 Ctrl+Z 撤销「{tx}」。" if tx else "")
                       + (f"其中 {len(nontx)} 个对象不支持撤销。" if nontx else "")
                       + "尚未存盘。")
    return res


# ------------------------------------------------------------------ 路径 / 对象

def object_path(obj) -> str:
    return obj.get_path_name() if obj else ""


def package_name(path: str) -> str:
    """/Game/A/B.B -> /Game/A/B"""
    return path.split(".", 1)[0]


def to_object_path(path: str) -> str:
    """/Game/A/B -> /Game/A/B.B；已经是对象路径则原样返回。"""
    path = path.strip()
    last = path.rsplit("/", 1)[-1]
    return path if "." in last else f"{path}.{last}"


def load(path: str):
    obj = unreal.EditorAssetLibrary.load_asset(to_object_path(path))
    if obj is None:
        raise ValueError(f"找不到资产：{path}")
    return obj


def require_folder(folder: str) -> str:
    folder = folder.rstrip("/")
    if not folder.startswith("/"):
        raise ValueError(f"目录要用 Content Browser 路径，例如 /Game/ArtFlow，收到：{folder!r}")
    if not unreal.EditorAssetLibrary.does_directory_exist(folder):
        raise ValueError(f"目录不存在：{folder}")
    return folder


def asset_registry():
    return unreal.AssetRegistryHelpers.get_asset_registry()


def find_asset_data(folder: str, asset_class: str = "", name_contains: str = "",
                    recursive: bool = True) -> list:
    """按目录 / 类名 / 名字子串找资产，返回 AssetData（不加载资产）。"""
    reg = asset_registry()
    reg.scan_paths_synchronous([folder], True)
    out = []
    needle = name_contains.lower()
    for d in reg.get_assets_by_path(folder, recursive=recursive) or []:
        cls = str(d.asset_class_path.asset_name)
        if asset_class and cls != asset_class:
            continue
        if needle and needle not in str(d.asset_name).lower():
            continue
        out.append(d)
    out.sort(key=lambda d: str(d.package_name))
    return out


def asset_data_path(d) -> str:
    return f"{d.package_name}.{d.asset_name}"


def check_type(objs: Iterable, cls, what: str) -> list:
    objs = list(objs)
    for o in objs:
        if o is None:
            raise ValueError(f"{what} 列表里有空引用（refPath 指向的资产不存在？）")
        if not isinstance(o, cls):
            raise ValueError(f"{o.get_path_name()} 不是 {cls.__name__}")
    return objs


def level_actors() -> list:
    return list(unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_all_level_actors() or [])


def find_actor_by_label(label: str):
    for a in level_actors():
        if a.get_actor_label() == label:
            return a
    return None


def enum_name(value) -> str:
    return getattr(value, "name", str(value).rsplit(".", 1)[-1])


def vec(v) -> list[float]:
    return [round(float(v.x), 3), round(float(v.y), 3), round(float(v.z), 3)]
