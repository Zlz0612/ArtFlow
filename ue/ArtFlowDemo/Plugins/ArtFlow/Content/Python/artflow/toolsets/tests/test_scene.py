"""ArtFlowSceneTools 测试。"""

from __future__ import annotations

import unreal

from ..jobs import ArtFlowJobTools as J
from ..scene import ArtFlowSceneTools as S
from . import _fixture
from ._base import ArtFlowToolTestCase


def _labels_with(prefix: str) -> list[str]:
    sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    return [a.get_actor_label() for a in sub.get_all_level_actors() if a.get_actor_label().startswith(prefix)]


class SceneToolsTest(ArtFlowToolTestCase):

    def test_place_assets_in_grid_then_undo(self):
        before = len(_labels_with("SM_AgentCube"))
        res = S.place_assets_in_grid([self.fx["mesh"]] * 4, _fixture.FAR, 2, 250.0, False)
        self.assertEqual(len(res.created), 4)
        self.assertEqual(len(_labels_with("SM_AgentCube")), before + 4)
        J.undo_last_artflow_action()
        self.assertEqual(len(_labels_with("SM_AgentCube")), before)

    def test_place_assets_in_grid_dry_run(self):
        before = len(_labels_with("SM_AgentCube"))
        res = S.place_assets_in_grid([self.fx["mesh"]] * 3, _fixture.FAR, 3, 0.0, True)
        self.assertEqual(len(res.changes), 3)
        self.assertEqual(len(_labels_with("SM_AgentCube")), before)

    def test_place_assets_in_grid_limit(self):
        with self.assertToolRaises("plan_place_in_grid"):
            S.place_assets_in_grid([self.fx["mesh"]] * 21, _fixture.FAR, 5, 100.0, True)

    def test_set_actor_transforms_relative_then_undo(self):
        a = _fixture.spawn_actors(self.fx["mesh"], 1)[0]
        z0 = a.get_actor_location().z
        S.set_actor_transforms([a], unreal.Vector(0, 0, 50), None, None, True, False)
        self.assertAlmostEqual(a.get_actor_location().z, z0 + 50, places=2)
        J.undo_last_artflow_action()
        self.assertAlmostEqual(a.get_actor_location().z, z0, places=2)

    def test_set_actor_transforms_via_json(self):
        a = _fixture.spawn_actors(self.fx["mesh"], 1)[0]
        self.call_json(S, "set_actor_transforms",
                       {"actors": [self.ref(a)], "rotation": {"roll": 0, "pitch": 0, "yaw": 90}})
        self.assertAlmostEqual(a.get_actor_rotation().yaw, 90, places=1)

    def test_set_actor_transforms_raises_without_values(self):
        a = _fixture.spawn_actors(self.fx["mesh"], 1)[0]
        with self.assertToolRaises("至少给一个"):
            S.set_actor_transforms([a], None, None, None, False, False)

    def test_randomize_transforms_is_deterministic(self):
        a, b = _fixture.spawn_actors(self.fx["mesh"], 2)
        S.randomize_transforms([a], 360.0, 0.8, 1.2, 7, False)
        S.randomize_transforms([b], 360.0, 0.8, 1.2, 7, False)
        self.assertAlmostEqual(a.get_actor_rotation().yaw, b.get_actor_rotation().yaw, places=2)
        self.assertAlmostEqual(a.get_actor_scale3d().x, b.get_actor_scale3d().x, places=4)

    def test_randomize_transforms_raises_on_bad_scale(self):
        a = _fixture.spawn_actors(self.fx["mesh"], 1)[0]
        with self.assertToolRaises("scale_min"):
            S.randomize_transforms([a], 0.0, 2.0, 1.0, 0, False)

    def test_snap_actors_to_ground(self):
        floor = _fixture.spawn_floor()
        a = _fixture.spawn_actors(self.fx["mesh"], 1, z=800.0)[0]
        res = S.snap_actors_to_ground([a], False)
        origin, extent = a.get_actor_bounds(False)
        self.assertIn(floor.get_actor_label(), res.changes[0].action)
        self.assertAlmostEqual(origin.z - extent.z, floor.get_actor_location().z, delta=1.0)

    def test_snap_actors_to_ground_raises_without_ground(self):
        a = _fixture.spawn_actors(self.fx["mesh"], 1)[0]
        a.set_actor_location(unreal.Vector(-900000, -900000, -500000), False, False)
        with self.assertToolRaises("没有地面"):
            S.snap_actors_to_ground([a], False)

    def test_replace_actor_mesh(self):
        a = _fixture.spawn_actors(self.fx["mesh"], 1)[0]
        sphere = unreal.load_asset("/Engine/BasicShapes/Sphere")
        S.replace_actor_mesh([a], sphere, False)
        self.assertEqual(a.static_mesh_component.static_mesh.get_name(), "Sphere")

    def test_replace_actor_mesh_raises_on_none(self):
        a = _fixture.spawn_actors(self.fx["mesh"], 1)[0]
        with self.assertToolRaises("mesh"):
            S.replace_actor_mesh([a], None, False)

    def test_set_actor_material(self):
        a = _fixture.spawn_actors(self.fx["mesh"], 1)[0]
        S.set_actor_material([a], self.fx["mis"][0], 0, False)
        self.assertEqual(a.static_mesh_component.get_material(0).get_name(), "MI_AgentTest_0")

    def test_set_actor_material_raises_on_bad_slot(self):
        a = _fixture.spawn_actors(self.fx["mesh"], 1)[0]
        with self.assertToolRaises("材质槽"):
            S.set_actor_material([a], self.fx["mis"][0], 5, False)

    def test_delete_actors_then_undo(self):
        a = _fixture.spawn_actors(self.fx["mesh"], 1)[0]
        label = a.get_actor_label()
        S.delete_actors([a], False)
        self.assertNotIn(label, _labels_with(label))
        J.undo_last_artflow_action()
        self.assertIn(label, _labels_with(label))

    def test_delete_actors_limit_is_five(self):
        actors = _fixture.spawn_actors(self.fx["mesh"], 6)
        with self.assertToolRaises("plan_actor_batch"):
            S.delete_actors(actors, True)

    def test_select_and_focus(self):
        actors = _fixture.spawn_actors(self.fx["mesh"], 2)
        self.assertEqual(S.select_and_focus(actors), 2)

    def test_select_and_focus_raises_on_empty(self):
        with self.assertToolRaises():
            S.select_and_focus([])
