"""计划（plan → 人工确认 → execute_plan）的存储与执行。

- 计划只在内存里（30 分钟过期），同时落盘到 Saved/ArtFlow/plans/<plan_id>.json 留痕；编辑器重启后计划失效。
- 一个计划 = 若干步，每步 {op, target, args, action, mode}：
    mode=undoable    在同一个 ScopedEditorTransaction 里执行，一次 Ctrl+Z 撤回整个计划；
    mode=revertable  引擎不进撤销栈（改名、删空目录），执行时记录反向操作，revert_plan 回滚；
    mode=irreversible 无法回滚（例如删 UV 通道），只有创建计划时显式允许才会出现。
- 规范修复（op=validation_fix）复用 P1 的 engine.fix，不重写修复逻辑。
"""

from __future__ import annotations

import json
import re
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import datetime

import unreal

from . import _common as C
from . import ops

TTL_S = 30 * 60
SHOW_STEPS = 100


@dataclass
class Plan:
    plan_id: str
    title: str
    kind: str
    steps: list[dict]
    affected: int
    notes: list[str] = field(default_factory=list)
    created: float = field(default_factory=time.time)
    status: str = "pending"
    result: dict = field(default_factory=dict)
    reverts: list[dict] = field(default_factory=list)   # 执行后才有：[{type: rename|mkdir, ...}]

    def expired(self) -> bool:
        return self.status == "pending" and time.time() - self.created > TTL_S

    def count(self, mode: str) -> int:
        return sum(1 for s in self.steps if s["mode"] == mode)


PLANS: dict[str, Plan] = {}


def _plans_dir():
    from ..validation.engine import saved_dir
    d = saved_dir() / "plans"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _persist(plan: Plan) -> None:
    try:
        (_plans_dir() / f"{plan.plan_id}.json").write_text(
            json.dumps(asdict(plan), ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    except OSError as exc:
        C.warn(f"计划落盘失败：{exc}")


def create(title: str, kind: str, steps: list[dict], affected: int, notes: list[str] | None = None) -> Plan:
    if not steps:
        raise ValueError("没有需要执行的步骤（目标为空，或全部已经符合要求）")
    pid = f"plan_{datetime.now():%H%M%S}_{uuid.uuid4().hex[:6]}"
    plan = Plan(pid, title, kind, steps, affected, list(notes or []))
    PLANS[pid] = plan
    for old in [p for p in PLANS.values() if p.expired()]:
        old.status = "expired"
    _persist(plan)
    C.log(f"计划 {pid}「{title}」：{len(steps)} 步，影响 {affected} 个对象，等待确认")
    return plan


def get(plan_id: str) -> Plan:
    plan = PLANS.get(plan_id)
    if plan is None:
        raise ValueError(f"找不到计划 {plan_id}（编辑器重启后计划会失效，请重新生成）")
    if plan.expired():
        plan.status = "expired"
    return plan


def to_struct(plan: Plan):
    from .types import ArtFlowPlan, ArtFlowPlanStep
    s = ArtFlowPlan()
    s.plan_id, s.title, s.status = plan.plan_id, plan.title, plan.status
    s.step_count, s.affected = len(plan.steps), plan.affected
    s.undoable_steps = plan.count("undoable")
    s.revertable_steps = plan.count("revertable")
    s.irreversible_steps = plan.count("irreversible")
    steps = []
    for i, st in enumerate(plan.steps[:SHOW_STEPS]):
        ps = ArtFlowPlanStep()
        ps.index, ps.target, ps.action, ps.mode = i, st["target"], st["action"], st["mode"]
        steps.append(ps)
    s.steps = steps
    notes = list(plan.notes)
    if len(plan.steps) > SHOW_STEPS:
        notes.append(f"只列出前 {SHOW_STEPS} 步，完整计划见 Saved/ArtFlow/plans/{plan.plan_id}.json")
    s.notes = notes
    s.expires_in_s = max(0, int(TTL_S - (time.time() - plan.created))) if plan.status == "pending" else 0
    return s


# ================================================================== 步骤 → op 调用

def _vec(v) -> unreal.Vector:
    return unreal.Vector(*[float(x) for x in v])


def _run_step(scope, step: dict):
    op, args, target = step["op"], dict(step.get("args") or {}), step["target"]
    if op == "mi_param":
        val = args["value"]
        if args["kind"] == "vector":
            val = unreal.LinearColor(*[float(x) for x in val])
        return ops.mi_param(scope, C.load(target), args["name"], args["kind"], val)
    if op in ("mesh_lods", "mesh_nanite", "mesh_collision", "mesh_lightmap", "tex_settings"):
        return getattr(ops, op)(scope, C.load(target), **args)
    if op == "spawn":
        res = ops.spawn(scope, C.load(target), _vec(args["location"]), unreal.Rotator(0, 0, float(args.get("yaw", 0))),
                        args.get("label", ""))
        if scope is not None and args.get("scale", 1.0) != 1.0:
            actor = C.find_actor_by_label(res[0])
            if actor is not None:
                actor.set_actor_scale3d(unreal.Vector(*[float(args["scale"])] * 3))
        return res
    if op == "actor_transform":
        a = ops.resolve_actor(target)
        rot = args.get("rotation")
        return ops.actor_transform(scope, a,
                                   _vec(args["location"]) if args.get("location") is not None else None,
                                   unreal.Rotator(*rot) if rot is not None else None,
                                   _vec(args["scale"]) if args.get("scale") is not None else None,
                                   bool(args.get("relative", False)))
    if op == "snap_to_ground":
        return ops.snap_to_ground(scope, ops.resolve_actor(target))
    if op == "delete_actor":
        return ops.delete_actor(scope, ops.resolve_actor(target))
    raise ValueError(f"未知步骤类型 {op}")


# ================================================================== 执行 / 回滚

_RENAME_RE = re.compile(r"把 (\S+) 改回 (\S+?)）")


def _remap_step(step: dict, renamed: dict) -> dict:
    """资产先被改了名时，把可撤销修复的目标换成新路径（/a/Rock.Rock -> /a/SM_Rock.SM_Rock）。"""
    issue = step["args"]["issue"]
    pkg = issue["asset"].split(".", 1)[0]
    if pkg not in renamed:
        return step
    new_pkg = renamed[pkg]
    return {**step, "args": {**step["args"],
                             "issue": {**issue, "asset": f"{new_pkg}.{new_pkg.rsplit('/', 1)[1]}"}}}


def execute(plan_id: str, confirm: bool) -> dict:
    plan = get(plan_id)
    if plan.status != "pending":
        raise ValueError(f"计划 {plan_id} 状态是 {plan.status}，只能执行 pending 的计划")
    if not confirm:
        raise ValueError("execute_plan 需要 confirm=True。请先把计划内容给用户看，得到明确同意后再执行。")

    res = {"applied": 0, "failed": 0, "skipped": 0, "transaction": "", "non_transactional": [], "errors": []}
    normal = [s for s in plan.steps if s["op"] != "validation_fix"]
    vfix = [s for s in plan.steps if s["op"] == "validation_fix"]
    t0 = time.perf_counter()

    # 顺序：先做改名 / 删空目录，再开事务做可撤销部分。
    # UE 的 rename_asset / 删除资产会清空整个撤销历史（实测 undo 计数 1 → 0），
    # 反过来做的话，刚提交的事务马上就撤不掉了。
    # 1) 不进撤销栈的部分：逐项执行，记录反向操作；改了名的资产，后面可撤销修复要用新路径
    renamed: dict[str, str] = {}   # 旧包路径 -> 新包路径
    rest = [s for s in vfix if s["mode"] != "undoable"]
    if rest:
        rep = _fix_issues(rest, allow_irreversible=True)
        res["applied"] += len(rep["applied"])
        res["failed"] += len(rep["failed"])
        res["errors"] += [f"{f['issue']}: {f['error']}" for f in rep["failed"]]
        for a in rep["applied"]:
            m = _RENAME_RE.search(a["action"])
            rule_id, asset = a["issue"].split("|", 1)
            if m:
                old_pkg = f"{m.group(1).rsplit('/', 1)[0]}/{m.group(2)}"
                plan.reverts.append({"type": "rename", "from": m.group(1), "to": old_pkg})
                renamed[old_pkg] = m.group(1)
            elif rule_id == "DIR-003":
                plan.reverts.append({"type": "mkdir", "path": asset})
            else:
                res["non_transactional"].append(asset)

    # 2) 可撤销部分：一个事务，任何一步失败整体回滚（write_scope 负责）
    undoable_vfix = [_remap_step(s, renamed) for s in vfix if s["mode"] == "undoable"]
    if normal or undoable_vfix:
        try:
            with unreal.ScopedSlowTask(len(normal) + 1, f"ArtFlow 执行计划：{plan.title}") as task:
                task.make_dialog(True)
                with C.write_scope(plan.title) as scope:
                    for st in normal:
                        if task.should_cancel():
                            raise RuntimeError("用户在进度框里取消了执行")
                        task.enter_progress_frame(1, st["action"][:80])
                        _run_step(scope, st)
                        res["applied"] += 1
                    if undoable_vfix:
                        task.enter_progress_frame(1, "规范修复")
                        rep = _fix_issues(undoable_vfix, allow_irreversible=False)
                        res["applied"] += len(rep["applied"])
                        res["failed"] += len(rep["failed"])
                        res["skipped"] += len(rep["skipped"])
                        res["errors"] += [f"{f['issue']}: {f['error']}" for f in rep["failed"]]
                        res["errors"] += [f"跳过 {s['issue']}: {s['reason']}" for s in rep["skipped"]]
            res["non_transactional"] += list(scope.non_transactional)
            if C.LAST_UNDO and C.LAST_UNDO[-1].title == C.TX_PREFIX + plan.title:
                res["transaction"] = C.LAST_UNDO[-1].title
        except Exception as exc:  # noqa: BLE001
            plan.status = "failed"
            plan.result = {**res, "errors": res["errors"] + [f"{type(exc).__name__}: {exc}"],
                           "message": "可撤销部分执行失败并已回滚"
                                      + ("；改名 / 删目录已执行，可用 revert_plan 回滚" if plan.reverts else "")}
            _persist(plan)
            raise RuntimeError(f"计划执行失败，可撤销部分已回滚：{exc}") from exc

    plan.status = "executed"
    res["message"] = (f"执行完成：成功 {res['applied']}，失败 {res['failed']}，跳过 {res['skipped']}，"
                      f"耗时 {time.perf_counter() - t0:.1f}s。"
                      + (f"Ctrl+Z 或 undo_last_artflow_action 可撤销事务「{res['transaction']}」。" if res["transaction"] else "")
                      + (f"另有 {len(plan.reverts)} 项改名 / 删目录不进撤销栈，用 revert_plan 回滚。" if plan.reverts else "")
                      + "修改尚未存盘，确认无误后再调用 save_assets。")
    plan.result = res
    _persist(plan)
    return res


def revert(plan_id: str, keep_fixes: bool = False) -> dict:
    """完整回滚一个已执行的计划：先撤销计划自己的事务，再倒序回滚改名 / 删空目录。

    顺序不能反：回滚改名要删掉改名留下的 Redirector，而 UE 删除资产会清空整个撤销栈，
    先回滚改名的话事务就再也撤不掉了（实测）。keep_fixes=True 时只回滚改名，保留可撤销的修复。
    """
    plan = get(plan_id)
    if plan.status != "executed" and not (plan.status == "failed" and plan.reverts):
        raise ValueError(f"计划 {plan_id} 状态是 {plan.status}，只能回滚已执行的计划")
    tx = (plan.result or {}).get("transaction", "")
    undone = ""
    if tx and not keep_fixes:
        if C.LAST_UNDO and C.LAST_UNDO[-1].title == tx:
            ok, info = C.undo_last()
            if not ok:
                raise ValueError(f"计划的事务撤不掉：{info}。只想回滚改名、保留修复时传 keep_fixes=True")
            undone = tx
        else:
            raise ValueError(f"事务「{tx}」已经不在 ArtFlow 撤销记录的栈顶（已被撤销，或之后又有别的 ArtFlow 修改）。"
                             "只想回滚改名、保留修复时传 keep_fixes=True")
    if not plan.reverts and not undone:
        raise ValueError("这个计划没有需要回滚的部分")
    eal = unreal.EditorAssetLibrary
    done, errors = (1 if undone else 0), []
    for r in reversed(plan.reverts):
        try:
            if r["type"] == "rename":
                # 改名后旧路径上留着 Redirector，先删掉它再改回去
                if eal.does_asset_exist(r["to"]):
                    data = eal.find_asset_data(r["to"])
                    if str(data.asset_class_path.asset_name) == "ObjectRedirector":
                        eal.delete_asset(r["to"])
                if not eal.rename_asset(r["from"], r["to"]):
                    raise RuntimeError("rename_asset 返回 False")
            elif r["type"] == "mkdir":
                eal.make_directory(r["path"])
            done += 1
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{r}: {exc}")
    plan.status = "reverted" if not errors else "executed"
    parts = [f"已撤销事务「{undone}」"] if undone else []
    if plan.reverts:
        parts.append(f"回滚改名 / 目录 {done - (1 if undone else 0)} 项")
    msg = "，".join(parts) + (f"，失败 {len(errors)} 项" if errors else "")
    if plan.reverts:
        msg += "。注意：回滚改名删除了 Redirector，编辑器的撤销历史已被 UE 清空"
    plan.result = {**plan.result, "revert": {"done": done, "errors": errors, "undone": undone}}
    _persist(plan)
    C.log(f"计划 {plan_id} {msg}")
    return {"applied": done, "failed": len(errors), "errors": errors, "message": msg, "transaction": undone}


def _fix_issues(steps: list[dict], allow_irreversible: bool) -> dict:
    from ..validation import engine
    issues = [s["args"]["issue"] for s in steps]
    return engine.fix(issues, dry_run=False, allow_irreversible=allow_irreversible, show_progress=False)


def to_result(plan_id: str, status: str, res: dict):
    from .types import ArtFlowPlanResult
    r = ArtFlowPlanResult()
    r.plan_id, r.status = plan_id, status
    r.applied, r.failed, r.skipped = res.get("applied", 0), res.get("failed", 0), res.get("skipped", 0)
    r.transaction = res.get("transaction", "")
    r.non_transactional = list(res.get("non_transactional", []))
    r.errors = list(res.get("errors", []))[:50]
    r.message = res.get("message", "")
    return r
