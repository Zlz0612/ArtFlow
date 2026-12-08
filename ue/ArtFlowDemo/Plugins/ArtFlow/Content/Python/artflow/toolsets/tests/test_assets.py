"""ArtFlowAssetTools 测试：每个写工具验证 dry-run 不改、真改生效、撤销还原、以及报错路径。"""

from __future__ import annotations

import unreal

from .. import _common as C
from ..assets import ArtFlowAssetTools as A
from ..jobs import ArtFlowJobTools as J
from ._base import ArtFlowToolTestCase

MEL = unreal.MaterialEditingLibrary


class AssetToolsTest(ArtFlowToolTestCase):

    def _rough(self, mi) -> float:
        return MEL.get_material_instance_scalar_parameter_value(mi, "Roughness")

    def test_set_mi_scalar_dry_run_changes_nothing(self):
        mi = self.fx["mis"][0]
        before = self._rough(mi)
        res = A.set_mi_scalar([mi], "Roughness", 0.9, True)
        self.assertTrue(res.dry_run)
        self.assertEqual(self._rough(mi), before)

    def test_set_mi_scalar_then_undo(self):
        mis = self.fx["mis"]
        for mi in mis:
            MEL.set_material_instance_scalar_parameter_value(mi, "Roughness", 0.5)
        res = A.set_mi_scalar(mis, "Roughness", 0.8, False)
        self.assertEqual(len(res.changes), 3)
        self.assertTrue(res.transaction)
        self.assertTrue(all(abs(self._rough(m) - 0.8) < 1e-4 for m in mis))
        J.undo_last_artflow_action()
        self.assertTrue(all(abs(self._rough(m) - 0.5) < 1e-4 for m in mis))

    def test_set_mi_scalar_via_json(self):
        mi = self.fx["mis"][1]
        res = self.call_json(A, "set_mi_scalar", {"instances": [self.ref(mi)], "name": "Roughness", "value": 0.25})
        self.assertFalse(res["dry_run"])
        self.assertAlmostEqual(self._rough(mi), 0.25, places=4)

    def test_set_mi_scalar_raises_on_unknown_param(self):
        with self.assertToolRaises("可用参数"):
            A.set_mi_scalar([self.fx["mis"][0]], "Roughnes", 0.1, False)

    def test_set_mi_scalar_raises_on_wrong_kind(self):
        with self.assertToolRaises("vector"):
            A.set_mi_scalar([self.fx["mis"][0]], "Tint", 0.1, False)

    def test_direct_limit_points_to_plan(self):
        with self.assertToolRaises("plan_set_mi_params"):
            A.set_mi_scalar([self.fx["mis"][0]] * 21, "Roughness", 0.1, True)

    def test_set_mi_vector(self):
        mi = self.fx["mis"][0]
        A.set_mi_vector([mi], "Tint", unreal.LinearColor(1, 0, 0, 1), False)
        self.assertAlmostEqual(MEL.get_material_instance_vector_parameter_value(mi, "Tint").g, 0.0, places=4)

    def test_set_mi_vector_raises_on_scalar_param(self):
        with self.assertToolRaises("scalar"):
            A.set_mi_vector([self.fx["mis"][0]], "Roughness", unreal.LinearColor(1, 0, 0, 1), False)

    def test_set_mi_texture(self):
        mi = self.fx["mis"][2]
        A.set_mi_texture([mi], "BaseColor", self.fx["texture"], False)
        self.assertEqual(MEL.get_material_instance_texture_parameter_value(mi, "BaseColor").get_name(), "T_AgentTex_D")

    def test_set_mi_texture_raises_on_none_texture(self):
        with self.assertToolRaises("texture"):
            A.set_mi_texture([self.fx["mis"][2]], "BaseColor", None, False)

    def test_generate_lods_then_undo(self):
        mesh = self.fx["mesh"]
        self.assertEqual(mesh.get_num_lods(), 1)
        A.generate_lods([mesh], 3, None, False)
        self.assertEqual(mesh.get_num_lods(), 3)
        J.undo_last_artflow_action()
        self.assertEqual(mesh.get_num_lods(), 1)

    def test_generate_lods_raises_on_bad_count(self):
        with self.assertToolRaises("1–8"):
            A.generate_lods([self.fx["mesh"]], 9, None, False)

    def test_set_nanite(self):
        mesh = self.fx["mesh"]
        A.set_nanite([mesh], True, False)
        self.assertTrue(mesh.get_editor_property("nanite_settings").get_editor_property("enabled"))
        A.set_nanite([mesh], False, False)

    def test_set_nanite_raises_on_wrong_type(self):
        # 类型由反射层校验，进工具函数之前就失败，不会改任何东西。
        # 不走 call_json_error：测试本身经 MCP 的 AutomationTestToolset 运行时，嵌套 execute_tool 的参数错误
        # 会冒泡成外层 MCP 调用的错误（测试全过，RunTests 却报错）。MCP 路径的参数错误已在 agent_prompts.md 实测。
        with self.assertRaises(TypeError):
            A.set_nanite([self.fx["texture"]], True)

    def test_add_simple_collision_replace(self):
        mesh = self.fx["mesh"]
        A.add_simple_collision([mesh], "sphere", True, False)
        from ..ops import _mesh_sub
        self.assertEqual(_mesh_sub().get_simple_collision_count(mesh), 1)

    def test_add_simple_collision_raises_on_bad_shape(self):
        with self.assertToolRaises("shape"):
            A.add_simple_collision([self.fx["mesh"]], "cone", True, False)

    def test_set_lightmap_uv(self):
        mesh = self.fx["mesh"]
        A.set_lightmap_uv([mesh], 1, 128, False)
        self.assertEqual(mesh.get_editor_property("light_map_resolution"), 128)

    def test_set_lightmap_uv_raises_on_non_pot(self):
        with self.assertToolRaises("2 的幂"):
            A.set_lightmap_uv([self.fx["mesh"]], 1, 100, False)

    def test_set_texture_settings_reports_undoability(self):
        tex = self.fx["texture"]
        res = A.set_texture_settings([tex], False, "TC_MASKS", None, -1, False)
        self.assertFalse(tex.get_editor_property("srgb"))
        self.assertEqual(len(res.changes), 1)
        # 复制出来的贴图是否 Transactional 取决于来源；结果必须如实标出
        self.assertEqual(res.changes[0].undoable, tex.get_path_name() not in list(res.non_transactional))
        A.set_texture_settings([tex], True, "TC_DEFAULT", None, -1, False)

    def test_set_texture_settings_raises_on_bad_enum(self):
        with self.assertToolRaises("未知压缩设置"):
            A.set_texture_settings([self.fx["texture"]], None, "TC_NOPE", None, -1, False)

    def test_save_assets(self):
        mi = self.fx["mis"][0]
        A.set_mi_scalar([mi], "Roughness", 0.42, False)
        saved = A.save_assets([mi], None)
        self.assertIn(C.package_name(mi.get_path_name()), list(saved))

    def test_save_assets_raises_without_targets(self):
        with self.assertToolRaises("没有指定"):
            A.save_assets(None, None)
