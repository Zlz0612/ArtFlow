"""ArtFlowQueryTools 测试。"""

from __future__ import annotations

import unreal

from ..query import ArtFlowQueryTools as Q
from . import _fixture
from ._base import ArtFlowToolTestCase


class QueryToolsTest(ArtFlowToolTestCase):

    def test_get_selection_returns_selected_actor(self):
        a = _fixture.spawn_actors(self.fx["mesh"], 1)[0]
        unreal.get_editor_subsystem(unreal.EditorActorSubsystem).set_selected_level_actors([a])
        sel = Q.get_selection()
        self.assertIn(a.get_actor_label(), [s.label for s in sel.actors])

    def test_find_assets_filters_by_class(self):
        res = Q.find_assets(_fixture.ROOT, "MaterialInstanceConstant", None, True)
        self.assertEqual(len(res), 3)
        self.assertTrue(all(r.asset_class == "MaterialInstanceConstant" for r in res))

    def test_find_assets_name_filter_via_json(self):
        res = self.call_json(Q, "find_assets", {"folder": _fixture.ROOT, "name_contains": "agentcube"})
        self.assertEqual([r["name"] for r in res], ["SM_AgentCube"])

    def test_find_assets_raises_on_missing_folder(self):
        with self.assertToolRaises("目录不存在"):
            Q.find_assets("/Game/NoSuchFolder_xyz")

    def test_get_asset_info(self):
        # 磁盘大小和依赖信息只有存过盘的资产才有，先把夹具里的材质和 MI 存盘（tearDown 时整个目录会删掉）
        mi = self.fx["mis"][0]
        for asset in (self.fx["material"], mi):
            self.assertTrue(unreal.EditorAssetLibrary.save_loaded_asset(asset, only_if_is_dirty=False))
        folder = unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_content_dir()) + "ArtFlow/Tests/Agent/"
        unreal.AssetRegistryHelpers.get_asset_registry().scan_modified_asset_files([f"{folder}{mi.get_name()}.uasset"])
        info = Q.get_asset_info(mi)
        self.assertEqual(info.asset_class, "MaterialInstanceConstant")
        self.assertGreater(info.disk_size_kb, 0)
        self.assertTrue(info.dependencies)

    def test_get_asset_info_raises_on_none(self):
        with self.assertToolRaises("为空"):
            Q.get_asset_info(None)

    def test_get_mesh_stats(self):
        s = Q.get_mesh_stats(self.fx["mesh"])
        self.assertEqual(len(s.lod_triangles), 1)
        self.assertGreater(s.lod_triangles[0], 0)
        self.assertAlmostEqual(s.size_cm.x, 100.0, places=1)

    def test_get_mesh_stats_raises_on_none(self):
        with self.assertToolRaises():
            Q.get_mesh_stats(None)

    def test_get_texture_info(self):
        t = Q.get_texture_info(self.fx["texture"])
        self.assertTrue(t.power_of_two)
        self.assertTrue(t.srgb)

    def test_get_texture_info_raises_on_none(self):
        with self.assertToolRaises():
            Q.get_texture_info(None)

    def test_get_material_instance_params(self):
        mi = self.fx["mis"][0]
        unreal.MaterialEditingLibrary.set_material_instance_scalar_parameter_value(mi, "Roughness", 0.3)
        p = Q.get_material_instance_params(mi)
        self.assertTrue(p.parent.endswith("M_AgentTest"))
        self.assertAlmostEqual(p.scalars["Roughness"], 0.3, places=4)

    def test_get_material_instance_params_raises_on_none(self):
        with self.assertToolRaises():
            Q.get_material_instance_params(None)

    def test_list_level_actors_filters(self):
        _fixture.spawn_actors(self.fx["mesh"], 2)
        res = Q.list_level_actors("StaticMeshActor", _fixture.ACTOR_PREFIX, False)
        self.assertGreaterEqual(len(res), 2)
        self.assertTrue(all(r.mesh for r in res))

    def test_find_generated_assets_empty_for_unknown_job(self):
        self.assertEqual(list(Q.find_generated_assets("concept_19990101_000000_000000", None)), [])

    def test_list_validation_rules(self):
        rules = Q.list_validation_rules(None)
        self.assertGreaterEqual(len(rules), 40)
        self.assertTrue(all(r.category == "texture" for r in Q.list_validation_rules("texture")))

    def test_get_service_status_never_raises(self):
        s = Q.get_service_status()
        self.assertTrue(s.orchestrator_ok or s.detail)
