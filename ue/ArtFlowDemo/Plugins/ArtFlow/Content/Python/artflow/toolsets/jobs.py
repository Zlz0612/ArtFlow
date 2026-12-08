"""ArtFlow 任务与报告工具：生成任务状态、规范检查、耗时记录、撤销，以及计划（plan → 确认 → 执行）。"""

from __future__ import annotations

from datetime import datetime

import unreal

import toolset_registry

from . import _common as C
from . import ops, plans
from .types import (ArtFlowIssue, ArtFlowJobSummary, ArtFlowParamChange, ArtFlowPlan, ArtFlowPlanResult,
                    ArtFlowRunInfo, ArtFlowTiming, ArtFlowValidationSummary)

# 规范修复里「不进撤销栈、但 revert_plan 能回滚」的规则：改名、删空目录
REVERTABLE_RULES = {"NAME-001", "NAME-003", "DIR-003"}
REPORTS: dict[str, dict] = {}


def _orch(method: str, path: str, payload=None):
    from .. import client
    try:
        if method == "GET":
            return client.get_json(path, timeout=2.0)
        return client.post_json(path, payload or {}, timeout=3.0)
    except client.HttpError as exc:
        raise RuntimeError(f"orchestrator 返回 {exc}") from None
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"orchestrator 不在线（{client.get_base_url()}）：{exc}") from None


def _job_summary(j: dict) -> ArtFlowJobSummary:
    s = ArtFlowJobSummary()
    s.job_id, s.kind, s.status = j.get("job_id", ""), j.get("kind", ""), j.get("status", "")
    s.error = j.get("error") or ""
    s.asset = j.get("asset") or ""
    s.created_at = j.get("created_at", "")
    s.imported = bool(j.get("imported_at"))
    return s


def _mi_targets(folder: str, name_contains: str) -> list:
    folder = C.require_folder(folder)
    return [C.asset_data_path(d) for d in C.find_asset_data(folder, "MaterialInstanceConstant", name_contains)]


def _issue_struct(i: dict) -> ArtFlowIssue:
    s = ArtFlowIssue()
    s.rule_id, s.severity, s.asset, s.message = i["rule_id"], i["severity"], i["asset"], i["message"]
    s.fix_mode = i.get("fix_mode") or ""
    return s


@unreal.uclass()
class ArtFlowJobTools(unreal.ToolsetDefinition):
    """ArtFlow 的任务与报告：查询 / 取消生成任务、跑资产规范检查出报告、查各步骤耗时、撤销最近一次 ArtFlow 修改。
    也负责「计划」：涉及超过 20 个对象或多步的修改先用 plan_* 生成计划（不改任何东西），把计划内容给用户看，
    用户明确同意后再 execute_plan(plan_id, confirm=True)；整个计划是一个事务，一次撤销即可还原。"""

    # ============================================================ 生成任务

    @toolset_registry.tool_call
    @staticmethod
    def get_job_status(run_or_job_id: str) -> ArtFlowRunInfo:
        """查询生成任务进度。传 request_* 返回的 run_id（推荐，含 UE 侧导入状态）或 orchestrator 的 job_id。
        state 为 done 时 assets 列出导入的资产；failed 时 message 是原因。生成要几分钟，间隔 20 秒以上再查。"""
        from .generate import RUN_INDEX, run_info
        run = RUN_INDEX.get(run_or_job_id)
        if run is None:
            run = next((r for r in RUN_INDEX.values() if r.job_id == run_or_job_id), None)
        if run is not None:
            return run_info(getattr(run, "run_id", run_or_job_id), run)
        j = _orch("GET", f"/jobs/{run_or_job_id}")
        info = ArtFlowRunInfo()
        info.job_id, info.kind, info.state = j["job_id"], j.get("kind", ""), j.get("status", "")
        info.message = j.get("error") or ("已导入 UE" if j.get("imported_at") else "")
        info.elapsed_s = float(j.get("total_server_s") or 0.0)
        imp = j.get("import_info") or {}
        if isinstance(imp, dict):
            info.folder = imp.get("folder", "")
            info.assets = [str(a) for a in imp.get("assets", [])]
        return info

    @toolset_registry.tool_call
    @staticmethod
    def list_jobs(limit: int = 20, status: str | None = None) -> list[ArtFlowJobSummary]:
        """列出 orchestrator 最近的生成任务，新的在前。

        Args:
            status: queued / running / done / failed / cancelled；空=全部。
        """
        q = f"/jobs?limit={max(1, min(limit, 200))}" + (f"&status={status}" if status else "")
        return [_job_summary(j) for j in _orch("GET", q)]

    @toolset_registry.tool_call
    @staticmethod
    def cancel_job(run_or_job_id: str) -> str:
        """取消一个排队中或运行中的生成任务（参数是 request_* 返回的 run_id 或 orchestrator 的 job_id）。已完成的任务取消无效，已导入的资产不会被删除。返回取消后的状态。"""
        from .generate import RUN_INDEX
        run = RUN_INDEX.get(run_or_job_id) or next(
            (r for r in RUN_INDEX.values() if r.job_id == run_or_job_id), None)
        if run is not None:
            run.cancel()
            return "cancelling"
        return str(_orch("POST", f"/jobs/{run_or_job_id}/cancel").get("status", ""))

    @toolset_registry.tool_call
    @staticmethod
    def get_timing_report(job_id: str | None = None, limit: int = 100) -> list[ArtFlowTiming]:
        """返回步骤耗时记录（秒），新的在前。ue_* 是 UE 侧步骤（截图 / 上传 / 下载 / 导入），其余是服务端步骤。

        Args:
            job_id: 只看这个任务；空=最近的记录。
        """
        q = f"/timings?limit={max(1, min(limit, 500))}" + (f"&job_id={job_id}" if job_id else "")
        out = []
        for r in _orch("GET", q):
            t = ArtFlowTiming()
            t.job_id, t.asset, t.step = r.get("job_id", ""), r.get("asset") or "", r.get("step", "")
            t.duration_s, t.ok = float(r.get("duration_s") or 0), bool(r.get("ok"))
            t.retries, t.note = int(r.get("retries") or 0), r.get("note") or ""
            out.append(t)
        return out

    # ============================================================ 规范检查

    @toolset_registry.tool_call
    @staticmethod
    def run_validation(folder: str, rule_ids: list[str] | None = None,
                       categories: list[str] | None = None) -> ArtFlowValidationSummary:
        """对目录跑资产规范检查（只读），生成 HTML / CSV 报告。要修复请用 plan_fix_folder。

        Args:
            rule_ids: 只跑这些规则，例如 ["TEX-001", "MESH-004"]；空=全部启用的规则。
            categories: 只跑这些类别：naming / directory / general / texture / mesh / material。
        """
        from ..validation import engine, report
        folder = C.require_folder(folder)
        ids = ArtFlowJobTools._rule_ids(rule_ids, categories)
        result = engine.scan([folder], rule_ids=ids, show_progress=True)
        data = result.to_dict()
        rid = f"report_{datetime.now():%Y%m%d_%H%M%S}"
        files = report.write_all(data, engine.saved_dir() / "Reports", rid)
        REPORTS[rid] = data
        issues = report.sorted_issues(data)
        s = ArtFlowValidationSummary()
        s.report_id, s.asset_count, s.folder_count = rid, data["asset_count"], data["folder_count"]
        c = data["counts"]
        s.errors, s.warnings, s.infos = c.get("error", 0), c.get("warning", 0), c.get("info", 0)
        s.fixable = sum(1 for i in issues if i.get("fix_mode"))
        s.issues = [_issue_struct(i) for i in issues[:50]]
        s.truncated = len(issues) > 50
        s.html_report, s.csv_report = files["html"], files["csv"]
        return s

    # ============================================================ 撤销

    @toolset_registry.tool_call
    @staticmethod
    def undo_last_artflow_action() -> str:
        """撤销最近一次由 ArtFlow 工具做的修改（等同于在编辑器里按一次 Ctrl+Z，但只在栈顶确实是 ArtFlow
        的事务时才撤，不会误撤用户自己的操作）。改名 / 删目录类修改用 revert_plan。返回被撤销的事务名。"""
        ok, msg = C.undo_last()
        if not ok:
            raise RuntimeError(msg)
        return msg

    # ============================================================ 计划

    @toolset_registry.tool_call
    @staticmethod
    def plan_set_mi_params(folder: str, changes: list[ArtFlowParamChange],
                           name_contains: str | None = None) -> ArtFlowPlan:
        """为目录下（含子目录）所有材质实例生成批量改参数的计划，不改任何东西。没有该参数的实例会被跳过并写进 notes。

        Args:
            changes: 要改的参数，每项按 kind 填 scalar / vector / texture 中对应的一个值。
            name_contains: 只处理名字含这个子串的材质实例。
        """
        C.require_nonempty(list(changes), "changes")
        targets = _mi_targets(folder, name_contains or "")
        steps, notes, affected = [], [], set()
        for path in targets:
            mi = C.load(path)
            for ch in changes:
                kind = ch.kind.lower()
                val = {"scalar": lambda: float(ch.scalar),
                       "vector": lambda: [ch.vector.r, ch.vector.g, ch.vector.b, ch.vector.a],
                       "texture": lambda: ch.texture}.get(kind)
                if val is None:
                    raise ValueError(f"changes 里 kind 只能是 scalar / vector / texture，收到 {ch.kind!r}")
                v = val()
                try:
                    preview = ch.vector if kind == "vector" else v
                    _, action, _ = ops.mi_param(None, mi, ch.name, kind, preview)
                except ValueError as exc:
                    notes.append(f"跳过 {mi.get_name()}：{exc}")
                    continue
                steps.append({"op": "mi_param", "target": path, "mode": "undoable", "action": action,
                              "args": {"name": ch.name, "kind": kind, "value": v}})
                affected.add(path)
        if not targets:
            notes.append(f"{folder} 下没有材质实例")
        plan = plans.create(f"批量改材质参数（{len(affected)} 个材质实例）", "mi_params", steps, len(affected), notes)
        return plans.to_struct(plan)

    @toolset_registry.tool_call
    @staticmethod
    def plan_mesh_batch(folder: str, lod_count: int = 0, collision_shape: str | None = None,
                        nanite: bool | None = None, name_contains: str | None = None) -> ArtFlowPlan:
        """为目录下所有静态网格生成批量处理计划（LOD / 简单碰撞 / Nanite），不改任何东西。只做传了的项。

        Args:
            lod_count: 重新生成的 LOD 总级数（每级面数减半）；0=不改 LOD。
            collision_shape: box / sphere / capsule / kdop18 等；空=不改碰撞。已有简单碰撞的网格跳过。
            nanite: True / False 开关 Nanite；空=不改。
        """
        folder = C.require_folder(folder)
        if not lod_count and not collision_shape and nanite is None:
            raise ValueError("lod_count / collision_shape / nanite 至少指定一项")
        from .ops import _mesh_sub
        steps, notes, affected = [], [], set()
        for d in C.find_asset_data(folder, "StaticMesh", name_contains or ""):
            path = C.asset_data_path(d)
            mesh = C.load(path)
            todo = []
            if lod_count:
                todo.append(("mesh_lods", {"lod_count": lod_count, "reduction": []}))
            if collision_shape:
                if _mesh_sub().get_simple_collision_count(mesh) > 0:
                    notes.append(f"跳过 {mesh.get_name()} 的碰撞：已有简单碰撞")
                else:
                    todo.append(("mesh_collision", {"shape": collision_shape, "replace": False}))
            if nanite is not None:
                todo.append(("mesh_nanite", {"enabled": bool(nanite)}))
            for op, args in todo:
                _, action, _ = getattr(ops, op)(None, mesh, **args)
                steps.append({"op": op, "target": path, "mode": "undoable", "action": action, "args": args})
                affected.add(path)
        plan = plans.create(f"批量处理网格（{len(affected)} 个）", "mesh_batch", steps, len(affected), notes)
        return plans.to_struct(plan)

    @toolset_registry.tool_call
    @staticmethod
    def plan_fix_folder(folder: str, rule_ids: list[str] | None = None, categories: list[str] | None = None,
                        allow_irreversible: bool = False) -> ArtFlowPlan:
        """检查目录并生成「一键修复」计划，不改任何东西。可 Ctrl+Z 的修复（贴图设置、光照贴图、Nanite 等）合进一个事务；
        改名、删空目录不进撤销栈，标为 revertable，执行后可用 revert_plan 回滚。

        Args:
            rule_ids: 只修这些规则；空=全部能自动修复的规则。
            categories: 只修这些类别。
            allow_irreversible: 是否包含无法回滚的修复（例如删多余 UV 通道、修 Redirector）；默认不包含，只写进 notes。
        """
        from ..validation import engine
        folder = C.require_folder(folder)
        ids = ArtFlowJobTools._rule_ids(rule_ids, categories)
        result = engine.scan([folder], rule_ids=ids, show_progress=True)
        steps, notes, affected = [], [], set()
        renamed = set()
        for i in sorted(result.issues, key=lambda x: (x.fix_mode != "undoable", x.rule_id)):
            if i.fix_mode is None:
                continue
            if i.fix_mode == "undoable":
                mode = "undoable"
            elif i.rule_id in REVERTABLE_RULES:
                if i.rule_id.startswith("NAME-"):
                    if i.asset in renamed:
                        notes.append(f"{i.asset} 有多条命名问题，本次只按 {i.rule_id} 之前的那条改名，执行后再检查一次")
                        continue
                    renamed.add(i.asset)
                mode = "revertable"
            elif allow_irreversible:
                mode = "irreversible"
            else:
                notes.append(f"未包含（无法回滚）：{i.rule_id} {i.asset} — {i.message}")
                continue
            steps.append({"op": "validation_fix", "target": i.asset, "mode": mode,
                          "action": f"{i.rule_id} {i.message}", "args": {"issue": i.to_dict()}})
            affected.add(i.asset)
        unfixable = sum(1 for i in result.issues if i.fix_mode is None)
        if unfixable:
            notes.append(f"另有 {unfixable} 个问题不能自动修复，需要美术手动处理（见 run_validation 报告）")
        notes.append("可撤销修复执行前会再确认对象是否支持撤销；Interchange 导入、不支持撤销的贴图会被跳过并在结果里列出")
        plan = plans.create(f"规范修复 {folder}（{len(steps)} 项）", "fix_folder", steps, len(affected), notes)
        return plans.to_struct(plan)

    @toolset_registry.tool_call
    @staticmethod
    def plan_place_in_grid(folder: str, origin: unreal.Vector, columns: int = 5, spacing_cm: float = 0.0,
                           asset_class: str | None = None, name_contains: str | None = None,
                           random_yaw: bool = False, seed: int = 0) -> ArtFlowPlan:
        """把目录下的资产按网格阵列摆进关卡的计划，不改任何东西。第 i 个放在
        origin + (i % columns, i // columns) * spacing_cm（cm，X 向右、Y 向前）。

        Args:
            spacing_cm: 间距，cm；0=按最大网格包围盒自动估算。
            asset_class: 只摆这个类的资产（类名，如 StaticMesh / NiagaraSystem）。不传 = StaticMesh；"*" = 任何类。
            random_yaw: 每个随机朝向（同 seed 结果相同）。
        """
        folder = C.require_folder(folder)
        # 可选参数的默认值不会进 MCP schema（客户端不传时这里收到 None），所以默认类在函数体里定
        cls_filter = "" if asset_class == "*" else (asset_class or "StaticMesh")
        found = C.find_asset_data(folder, cls_filter, name_contains or "")
        if not found:
            raise ValueError(f"{folder} 下没有符合条件的资产")
        objs = [C.load(C.asset_data_path(d)) for d in found]
        spacing = spacing_cm or ops.auto_spacing(objs)
        pos = ops.grid_positions(len(objs), origin, columns, spacing)
        yaws = [y for y, _ in ops.random_transforms(len(objs), 360.0 if random_yaw else 0.0, 1, 1, seed)]
        steps = []
        for obj, p, yaw in zip(objs, pos, yaws):
            steps.append({"op": "spawn", "target": obj.get_path_name(), "mode": "undoable",
                          "action": f"摆放 {obj.get_name()} 到 ({p.x:.0f}, {p.y:.0f}, {p.z:.0f}) cm"
                                    + (f"，Yaw {yaw:g}°" if random_yaw else ""),
                          "args": {"location": [p.x, p.y, p.z], "yaw": yaw}})
        rows = (len(objs) + columns - 1) // columns
        notes = [f"{columns} 列 × {rows} 行，间距 {spacing:g} cm，占地约 {columns * spacing / 100:.1f} m × {rows * spacing / 100:.1f} m"]
        plan = plans.create(f"网格摆放 {len(objs)} 个资产", "place_grid", steps, len(objs), notes)
        return plans.to_struct(plan)

    @toolset_registry.tool_call
    @staticmethod
    def plan_actor_batch(actors: list[unreal.Actor], operation: str, location: unreal.Vector | None = None,
                         rotation: unreal.Rotator | None = None, scale: unreal.Vector | None = None,
                         relative: bool = False) -> ArtFlowPlan:
        """对大批 Actor（超过直接调用上限时）生成计划，不改任何东西。

        Args:
            operation: transform（用 location / rotation / scale / relative，含义同 set_actor_transforms）/
                snap_to_ground / delete。
        """
        objs = C.check_type(actors, unreal.Actor, "actors")
        C.require_nonempty(objs, "actors")
        steps = []
        for a in objs:
            if operation == "transform":
                if location is None and rotation is None and scale is None:
                    raise ValueError("transform 需要 location / rotation / scale 至少一个")
                _, action, _ = ops.actor_transform(None, a, location, rotation, scale, relative)
                args = {"location": C.vec(location) if location is not None else None,
                        "rotation": [rotation.roll, rotation.pitch, rotation.yaw] if rotation is not None else None,
                        "scale": C.vec(scale) if scale is not None else None, "relative": relative}
                steps.append({"op": "actor_transform", "target": a.get_path_name(), "mode": "undoable",
                              "action": f"{a.get_actor_label()}：{action}", "args": args})
            elif operation == "snap_to_ground":
                _, action, _ = ops.snap_to_ground(None, a)
                steps.append({"op": "snap_to_ground", "target": a.get_path_name(), "mode": "undoable",
                              "action": f"{a.get_actor_label()}：{action}", "args": {}})
            elif operation == "delete":
                steps.append({"op": "delete_actor", "target": a.get_path_name(), "mode": "undoable",
                              "action": f"删除 {a.get_actor_label()}", "args": {}})
            else:
                raise ValueError("operation 只能是 transform / snap_to_ground / delete")
        plan = plans.create(f"{operation} {len(objs)} 个 Actor", f"actor_{operation}", steps, len(objs))
        return plans.to_struct(plan)

    @toolset_registry.tool_call
    @staticmethod
    def get_plan(plan_id: str) -> ArtFlowPlan:
        """返回计划的当前内容和状态：步骤列表、影响对象数、notes、status（pending / done / failed / reverted / discarded）。pending 计划 30 分钟后过期。只读。"""
        return plans.to_struct(plans.get(plan_id))

    @toolset_registry.tool_call
    @staticmethod
    def discard_plan(plan_id: str) -> str:
        """丢弃一个还没执行的 pending 计划。用户看完计划后不同意或要改参数时调用，然后用新参数重新 plan_*。不改任何资产。"""
        plan = plans.get(plan_id)
        if plan.status != "pending":
            raise ValueError(f"计划状态是 {plan.status}，只能丢弃 pending 的计划")
        plan.status = "discarded"
        plans._persist(plan)
        return "discarded"

    @toolset_registry.tool_call
    @staticmethod
    def execute_plan(plan_id: str, confirm: bool) -> ArtFlowPlanResult:
        """执行一个 pending 计划。只有在用户看过计划内容并明确同意后才能传 confirm=True。
        可撤销部分在一个事务里，任何一步失败会整体回滚；之后再执行改名等 revertable 步骤。修改不自动存盘。"""
        res = plans.execute(plan_id, confirm)
        return plans.to_result(plan_id, plans.get(plan_id).status, res)

    @toolset_registry.tool_call
    @staticmethod
    def revert_plan(plan_id: str, keep_fixes: bool = False) -> ArtFlowPlanResult:
        """完整回滚一个已执行的计划：先撤销它的事务（LOD / 碰撞 / 贴图设置等），再把改过的名字改回去、重建删掉的空目录。
        用户说「全部还原」「撤销刚才的修复」时用它，不要先单独调 undo_last_artflow_action。
        回滚改名会删除 Redirector，UE 会因此清空编辑器的撤销历史，之后 Ctrl+Z 无法再撤之前的操作。

        Args:
            keep_fixes: True 时只回滚改名 / 目录，保留可撤销的修复（例如用户只是不想改名）。
        """
        res = plans.revert(plan_id, keep_fixes)
        return plans.to_result(plan_id, plans.get(plan_id).status, res)

    # ============================================================ 内部

    @staticmethod
    def _rule_ids(rule_ids, categories) -> list[str] | None:
        from ..validation import rules  # noqa: F401
        from ..validation.model import CATEGORIES, all_rules
        ids = set(rule_ids or [])
        known = {r.id for r in all_rules()}
        bad = ids - known
        if bad:
            raise ValueError(f"未知规则 {sorted(bad)}；用 list_validation_rules 查看可用规则")
        if categories:
            badc = set(categories) - set(CATEGORIES)
            if badc:
                raise ValueError(f"未知类别 {sorted(badc)}，可用：{', '.join(CATEGORIES)}")
            ids |= {r.id for r in all_rules() if r.category in set(categories)}
        return sorted(ids) or None
