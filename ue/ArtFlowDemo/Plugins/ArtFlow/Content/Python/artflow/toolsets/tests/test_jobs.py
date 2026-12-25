"""ArtFlowJobTools 测试：计划的生成 / 确认 / 执行 / 撤销 / 回滚，规范检查，撤销保护，任务查询报错路径。

生成服务相关的成功路径（真的出图出模）不放在单元测试里，见 artflow/selftest_p5.py 与 docs/agent_prompts.md 的实测。
"""

from __future__ import annotations

import unreal

from .. import _common as C
from ..assets import ArtFlowAssetTools as A
from ..generate import ArtFlowGenerateTools as G
from ..jobs import ArtFlowJobTools as J
from ..types import ArtFlowParamChange
from . import _fixture
from ._base import ArtFlowToolTestCase

MEL = unreal.MaterialEditingLibrary
EAL = unreal.EditorAssetLibrary


def _change(name, kind, **kw) -> ArtFlowParamChange:
    c = ArtFlowParamChange()
    c.name, c.kind = name, kind
    for k, v in kw.items():
        setattr(c, k, v)
    return c


class PlanToolsTest(ArtFlowToolTestCase):

    def test_plan_set_mi_params_execute_then_undo(self):
        for mi in self.fx["mis"]:
            MEL.set_material_instance_scalar_parameter_value(mi, "Roughness", 0.5)
        plan = J.plan_set_mi_params(_fixture.ROOT, [_change("Roughness", "scalar", scalar=0.1),
                                                     _change("Tint", "vector", vector=unreal.LinearColor(0, 1, 0, 1))],
                                    None)
        self.assertEqual(plan.status, "pending")
        self.assertEqual(plan.step_count, 6)
        self.assertEqual(plan.affected, 3)
        # 生成计划不改任何东西
        self.assertAlmostEqual(MEL.get_material_instance_scalar_parameter_value(self.fx["mis"][0], "Roughness"), 0.5, 4)
        res = J.execute_plan(plan.plan_id, True)
        self.assertEqual(res.applied, 6)
        self.assertTrue(res.transaction)
        self.assertAlmostEqual(MEL.get_material_instance_scalar_parameter_value(self.fx["mis"][0], "Roughness"), 0.1, 4)
        J.undo_last_artflow_action()
        for mi in self.fx["mis"]:
            self.assertAlmostEqual(MEL.get_material_instance_scalar_parameter_value(mi, "Roughness"), 0.5, 4)

    def test_execute_plan_requires_confirm(self):
        plan = J.plan_set_mi_params(_fixture.ROOT, [_change("Roughness", "scalar", scalar=0.2)], None)
        with self.assertToolRaises("confirm=True"):
            J.execute_plan(plan.plan_id, False)
        self.assertEqual(J.get_plan(plan.plan_id).status, "pending")

    def test_execute_plan_rejects_non_pending(self):
        plan = J.plan_set_mi_params(_fixture.ROOT, [_change("Roughness", "scalar", scalar=0.2)], None)
        self.assertEqual(J.discard_plan(plan.plan_id), "discarded")
        with self.assertToolRaises("pending"):
            J.execute_plan(plan.plan_id, True)

    def test_discard_plan_raises_on_unknown(self):
        with self.assertToolRaises("找不到计划"):
            J.discard_plan("plan_nope")

    def test_plan_set_mi_params_skips_missing_param_with_note(self):
        plan = J.plan_set_mi_params(_fixture.ROOT, [_change("Roughness", "scalar", scalar=0.4),
                                                     _change("NoSuchParam", "scalar", scalar=1.0)], None)
        self.assertEqual(plan.step_count, 3)
        self.assertTrue(any("NoSuchParam" in n for n in plan.notes))
        J.discard_plan(plan.plan_id)

    def test_plan_with_no_steps_raises(self):
        with self.assertToolRaises("没有需要执行的步骤"):
            J.plan_set_mi_params(_fixture.ROOT, [_change("NoSuchParam", "scalar", scalar=1.0)], None)

    def test_plan_mesh_batch_execute(self):
        plan = J.plan_mesh_batch(_fixture.ROOT, 2, None, None, "AgentCube")
        self.assertEqual(plan.step_count, 1)
        J.execute_plan(plan.plan_id, True)
        self.assertEqual(self.fx["mesh"].get_num_lods(), 2)
        J.undo_last_artflow_action()
        self.assertEqual(self.fx["mesh"].get_num_lods(), 1)

    def test_plan_mesh_batch_raises_without_ops(self):
        with self.assertToolRaises("至少指定一项"):
            J.plan_mesh_batch(_fixture.ROOT, 0, None, None, None)

    def test_plan_place_in_grid_execute_then_undo(self):
        plan = J.plan_place_in_grid(_fixture.ROOT, _fixture.FAR, 2, 300.0, "StaticMesh", "AgentCube", True, 3)
        self.assertEqual(plan.step_count, 1)
        n0 = len([a for a in C.level_actors() if a.get_actor_label().startswith("SM_AgentCube")])
        J.execute_plan(plan.plan_id, True)
        n1 = len([a for a in C.level_actors() if a.get_actor_label().startswith("SM_AgentCube")])
        self.assertEqual(n1, n0 + 1)
        J.undo_last_artflow_action()
        n2 = len([a for a in C.level_actors() if a.get_actor_label().startswith("SM_AgentCube")])
        self.assertEqual(n2, n0)

    def test_plan_place_in_grid_defaults_to_static_mesh_via_json(self):
        """经 MCP 路径不传 asset_class：只摆静态网格，不把 MI / 贴图也摆出去（实测踩过的坑）。"""
        plan = self.call_json(J, "plan_place_in_grid", {"folder": _fixture.ROOT,
                                                        "origin": {"x": 0, "y": 0, "z": 0}})
        targets = [s["target"] for s in plan["steps"]]
        self.assertTrue(targets)
        classes = {unreal.load_asset(t).get_class().get_name() for t in targets}
        self.assertEqual(classes, {"StaticMesh"}, targets)
        J.discard_plan(plan["plan_id"])

    def test_plan_place_in_grid_raises_on_empty_folder(self):
        with self.assertToolRaises("没有符合条件"):
            J.plan_place_in_grid(_fixture.ROOT, _fixture.FAR, 2, 300.0, "SkeletalMesh", None, False, 0)

    def test_plan_actor_batch_delete_then_undo(self):
        actors = _fixture.spawn_actors(self.fx["mesh"], 7)
        labels = [a.get_actor_label() for a in actors]
        plan = J.plan_actor_batch(actors, "delete", None, None, None, False)
        self.assertEqual(plan.step_count, 7)
        J.execute_plan(plan.plan_id, True)
        alive = {a.get_actor_label() for a in C.level_actors()}
        self.assertFalse(set(labels) & alive)
        J.undo_last_artflow_action()
        alive = {a.get_actor_label() for a in C.level_actors()}
        self.assertTrue(set(labels) <= alive)

    def test_plan_actor_batch_raises_on_bad_operation(self):
        a = _fixture.spawn_actors(self.fx["mesh"], 1)
        with self.assertToolRaises("operation"):
            J.plan_actor_batch(a, "explode", None, None, None, False)

    def test_plan_fix_folder_rename_then_revert(self):
        # 故意起一个不合规的名字（缺 SM_ 前缀）
        bad = f"{_fixture.ROOT}/Fix/AgentBadName"
        EAL.make_directory(f"{_fixture.ROOT}/Fix")
        EAL.duplicate_asset("/Engine/BasicShapes/Cube", bad)
        plan = J.plan_fix_folder(f"{_fixture.ROOT}/Fix", ["NAME-001"], None, False)
        self.assertEqual(plan.revertable_steps, 1)
        res = J.execute_plan(plan.plan_id, True)
        self.assertEqual(res.applied, 1, list(res.errors))
        self.assertTrue(EAL.does_asset_exist(f"{_fixture.ROOT}/Fix/SM_AgentBadName"))
        J.revert_plan(plan.plan_id)
        data = EAL.find_asset_data(bad)
        self.assertEqual(str(data.asset_class_path.asset_name), "StaticMesh")
        self.assertEqual(J.get_plan(plan.plan_id).status, "reverted")

    def test_plan_fix_folder_raises_on_unknown_rule(self):
        with self.assertToolRaises("未知规则"):
            J.plan_fix_folder(_fixture.ROOT, ["XX-999"], None, False)

    def test_revert_plan_undoes_transaction(self):
        mi = self.fx["mis"][0]
        MEL.set_material_instance_scalar_parameter_value(mi, "Roughness", 0.5)
        plan = J.plan_set_mi_params(_fixture.ROOT, [_change("Roughness", "scalar", scalar=0.3)], None)
        J.execute_plan(plan.plan_id, True)
        self.assertAlmostEqual(MEL.get_material_instance_scalar_parameter_value(mi, "Roughness"), 0.3, 4)
        res = J.revert_plan(plan.plan_id, False)
        self.assertTrue(res.transaction)
        self.assertAlmostEqual(MEL.get_material_instance_scalar_parameter_value(mi, "Roughness"), 0.5, 4)
        self.assertEqual(J.get_plan(plan.plan_id).status, "reverted")

    def test_revert_plan_refuses_when_newer_artflow_change(self):
        plan = J.plan_set_mi_params(_fixture.ROOT, [_change("Roughness", "scalar", scalar=0.3)], None)
        J.execute_plan(plan.plan_id, True)
        # 之后又做了一次 ArtFlow 修改：计划的事务不在栈顶，不能静默跳过撤销
        A.set_mi_scalar([self.fx["mis"][0]], "Roughness", 0.7, False)
        with self.assertToolRaises("keep_fixes"):
            J.revert_plan(plan.plan_id, False)

    def test_revert_plan_full_rollback_with_rename(self):
        """修复 + 改名混合的计划：回滚后修复和名字都要还原（先撤事务再改名，顺序反了事务会被 UE 清掉）。"""
        bad = f"{_fixture.ROOT}/FixMix/AgentMixed"
        EAL.make_directory(f"{_fixture.ROOT}/FixMix")
        mesh = EAL.duplicate_asset("/Engine/BasicShapes/Cube", bad)
        unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem).remove_collisions(mesh)
        plan = J.plan_fix_folder(f"{_fixture.ROOT}/FixMix", ["NAME-001", "MESH-005"], None, True)
        self.assertEqual(plan.revertable_steps, 1)
        self.assertEqual(plan.undoable_steps, 1)
        J.execute_plan(plan.plan_id, True)
        sub = unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem)
        renamed = unreal.load_asset(f"{_fixture.ROOT}/FixMix/SM_AgentMixed")
        def coll(m):  # 和规则 MESH-005 一样：简单碰撞 + 凸包都算
            return sub.get_simple_collision_count(m) + sub.get_convex_collision_count(m)
        self.assertGreater(coll(renamed), 0)
        res = J.revert_plan(plan.plan_id, False)
        self.assertTrue(res.transaction)
        back = unreal.load_asset(bad)
        self.assertEqual(back.get_class().get_name(), "StaticMesh")
        self.assertEqual(coll(back), 0)


class JobToolsTest(ArtFlowToolTestCase):

    def test_run_validation_writes_reports(self):
        s = J.run_validation(_fixture.ROOT, None, ["naming"])
        self.assertGreater(s.asset_count, 0)
        self.assertTrue(s.html_report.endswith(".html"))

    def test_run_validation_raises_on_bad_category(self):
        with self.assertToolRaises("未知类别"):
            J.run_validation(_fixture.ROOT, None, ["shaders"])

    def test_undo_refuses_when_user_acted_after(self):
        from ..assets import ArtFlowAssetTools as A
        mi = self.fx["mis"][0]
        A.set_mi_scalar([mi], "Roughness", 0.77, False)
        # 模拟用户在编辑器里又做了一次操作
        with unreal.ScopedEditorTransaction("user edit"):
            mi.modify()
            MEL.set_material_instance_scalar_parameter_value(mi, "Tiling", 2.0) if "Tiling" in \
                [str(n) for n in MEL.get_scalar_parameter_names(mi)] else \
                MEL.set_material_instance_vector_parameter_value(mi, "Tint", unreal.LinearColor(0.5, 0.5, 0.5, 1))
        with self.assertToolRaises("别的操作"):
            J.undo_last_artflow_action()

    def test_get_job_status_raises_on_unknown(self):
        with self.assertToolRaises():
            J.get_job_status("concept_19990101_000000_000000")

    def test_cancel_job_raises_on_unknown(self):
        with self.assertToolRaises():
            J.cancel_job("concept_19990101_000000_000000")

    def test_list_jobs_and_timings(self):
        if not G._presets():
            self.skipTest("orchestrator 不在线")
        self.assertIsInstance(list(J.list_jobs(5, None)), list)
        self.assertIsInstance(list(J.get_timing_report(None, 5)), list)


class GenerateToolsTest(ArtFlowToolTestCase):
    """只测参数校验路径；真正的生成见 selftest_p5 / agent_prompts 实测。"""

    def test_request_concept_art_raises_on_empty_prompt(self):
        with self.assertToolRaises("prompt"):
            G.request_concept_art("  ", None, -1)

    def test_request_concept_art_raises_without_selection(self):
        unreal.get_editor_subsystem(unreal.EditorActorSubsystem).select_nothing()
        with self.assertToolRaises("没有选中"):
            G.request_concept_art("a crate", None, -1)

    def test_request_seamless_texture_raises_on_empty_name(self):
        with self.assertToolRaises("不能为空"):
            G.request_seamless_texture("moss", "", -1)

    def test_request_model_texture_raises_without_input(self):
        with self.assertToolRaises("至少给一个"):
            G.request_model_texture()

    def test_request_model_texture_raises_without_selection(self):
        unreal.get_editor_subsystem(unreal.EditorActorSubsystem).select_nothing()
        with self.assertToolRaises("先在关卡里选中"):
            G.request_model_texture("old chest")

    def test_request_mesh_from_image_raises_without_source(self):
        with self.assertToolRaises("至少给一个"):
            G.request_mesh_from_image(None, None, None, 1.0, 5000)

    def test_request_vfx_flipbook_raises_on_unknown_preset(self):
        if not G._presets():
            self.skipTest("orchestrator 不在线，无法校验预设")
        with self.assertToolRaises("未知特效预设"):
            G.request_vfx_flipbook("lava_tsunami", None, None, False, None)

    def test_list_vfx_presets(self):
        if not G._presets():
            with self.assertToolRaises("orchestrator"):
                G.list_vfx_presets()
        else:
            self.assertIn("fire", list(G.list_vfx_presets()))
