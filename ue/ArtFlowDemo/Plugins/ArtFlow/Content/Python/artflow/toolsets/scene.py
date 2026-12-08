"""ArtFlow 场景操作工具：摆放、变换、贴地、替换网格 / 材质、删除。

单位：位置 cm，旋转度。每次调用一个可撤销事务，支持 dry_run。
一次超过 20 个 Actor（删除超过 5 个）要先 plan_* 再确认执行。
"""

from __future__ import annotations

import unreal

import toolset_registry

from . import _common as C
from . import ops
from .types import ArtFlowWriteResult

_PLAN_GRID = "ArtFlowJobTools.plan_place_in_grid"
_PLAN_ACTORS = "ArtFlowJobTools.plan_actor_batch"


def _actors(actors) -> list:
    return C.check_type(actors, unreal.Actor, "actors")


@unreal.uclass()
class ArtFlowSceneTools(unreal.ToolsetDefinition):
    """在当前关卡里摆放和整理 Actor：按网格阵列摆放资产、设置或随机化变换、贴地、替换网格或材质、删除、
    选中并聚焦。位置单位厘米，旋转单位度。每次调用一个可撤销事务，支持 dry_run；一次超过 20 个 Actor
    （删除超过 5 个）时先用 ArtFlowJobTools 的 plan_* 生成计划给用户确认。"""

    @toolset_registry.tool_call
    @staticmethod
    def place_assets_in_grid(assets: list[unreal.Object], origin: unreal.Vector, columns: int = 5,
                             spacing_cm: float = 0.0, dry_run: bool = False) -> ArtFlowWriteResult:
        """把资产（静态网格、蓝图、Niagara 系统等）逐个放进关卡，按行优先排成网格：第 i 个在
        origin + (i % columns, i // columns) * spacing_cm（X 向右、Y 向前）。一次调用是一个撤销事务：Ctrl+Z 或 undo_last_artflow_action 可撤销。撤销后新摆的 Actor 消失。超过 20 个资产会报错，改用 plan_place_in_grid。

        Args:
            origin: 第一个的位置，cm。
            spacing_cm: 间距，cm；0 = 按最大网格包围盒自动估算。
        """
        objs = [a for a in assets if a is not None]
        if len(objs) != len(assets):
            raise ValueError("assets 里有空引用")
        spacing = spacing_cm or ops.auto_spacing(objs)
        pos = ops.grid_positions(len(objs), origin, columns, spacing)
        items = list(zip(objs, pos))
        return C.run_direct(f"网格摆放 {len(objs)} 个资产", items,
                            lambda s, it: ops.spawn(s, it[0], it[1], unreal.Rotator(0, 0, 0)), dry_run, _PLAN_GRID)

    @toolset_registry.tool_call
    @staticmethod
    def set_actor_transforms(actors: list[unreal.Actor], location: unreal.Vector | None = None,
                             rotation: unreal.Rotator | None = None, scale: unreal.Vector | None = None,
                             relative: bool = False, dry_run: bool = False) -> ArtFlowWriteResult:
        """设置 Actor 的位置 / 旋转 / 缩放，没传的项不改。一次调用是一个撤销事务：Ctrl+Z 或 undo_last_artflow_action 可撤销。超过 20 个 Actor 会报错，改用 plan_actor_batch(operation="transform")。

        Args:
            relative: False=设成给定值；True=位置相加、旋转相加、缩放相乘（用于「整体上移 50cm」「都转 90 度」）。
        """
        objs = _actors(actors)
        if location is None and rotation is None and scale is None:
            raise ValueError("location / rotation / scale 至少给一个")
        return C.run_direct(f"变换 {len(objs)} 个 Actor", objs,
                            lambda s, a: ops.actor_transform(s, a, location, rotation, scale, relative),
                            dry_run, _PLAN_ACTORS)

    @toolset_registry.tool_call
    @staticmethod
    def randomize_transforms(actors: list[unreal.Actor], yaw_range_deg: float = 360.0, scale_min: float = 1.0,
                             scale_max: float = 1.0, seed: int = 0, dry_run: bool = False) -> ArtFlowWriteResult:
        """给每个 Actor 设一个随机朝向和统一缩放，让散布的道具不重复。同样的 seed 结果相同。一次调用是一个撤销事务：Ctrl+Z 或 undo_last_artflow_action 可撤销。超过 20 个 Actor 会报错，改用 plan_actor_batch。

        Args:
            yaw_range_deg: Yaw 在 [-range/2, range/2] 内随机；0 = 不改朝向。
            scale_min: 统一缩放下限（相对 1.0，不是相对当前缩放）。
        """
        objs = _actors(actors)
        rnd = ops.random_transforms(len(objs), yaw_range_deg, scale_min, scale_max, seed)
        items = list(zip(objs, rnd))

        def _fn(s, it):
            a, (yaw, sc) = it
            r = a.get_actor_rotation()
            rot = unreal.Rotator(r.roll, r.pitch, yaw) if yaw_range_deg > 0 else None
            return ops.actor_transform(s, a, None, rot, unreal.Vector(sc, sc, sc), False)

        return C.run_direct(f"随机变换 {len(objs)} 个 Actor（seed={seed}）", items, _fn, dry_run, _PLAN_ACTORS)

    @toolset_registry.tool_call
    @staticmethod
    def snap_actors_to_ground(actors: list[unreal.Actor], dry_run: bool = False) -> ArtFlowWriteResult:
        """把 Actor 竖直下移（或上移），让包围盒底面落到正下方最近的碰撞表面上。下方没有地面时整批不改并报错。一次调用是一个撤销事务：Ctrl+Z 或 undo_last_artflow_action 可撤销。超过 20 个 Actor 会报错，改用 plan_actor_batch(operation="snap_to_ground")。"""
        objs = _actors(actors)
        return C.run_direct(f"贴地 {len(objs)} 个 Actor", objs, ops.snap_to_ground, dry_run, _PLAN_ACTORS)

    @toolset_registry.tool_call
    @staticmethod
    def replace_actor_mesh(actors: list[unreal.Actor], mesh: unreal.StaticMesh,
                           dry_run: bool = False) -> ArtFlowWriteResult:
        """把这些 Actor 的 StaticMeshComponent 换成另一个静态网格，位置和材质覆盖保持不变。一次调用是一个撤销事务：Ctrl+Z 或 undo_last_artflow_action 可撤销。一次最多 20 个 Actor，更多时先征得用户同意再分批调用。"""
        if mesh is None:
            raise ValueError("mesh 为空")
        objs = _actors(actors)
        return C.run_direct(f"替换网格为 {mesh.get_name()}（{len(objs)} 个 Actor）", objs,
                            lambda s, a: ops.actor_mesh(s, a, mesh), dry_run, "")

    @toolset_registry.tool_call
    @staticmethod
    def set_actor_material(actors: list[unreal.Actor], material: unreal.MaterialInterface, slot: int = 0,
                           dry_run: bool = False) -> ArtFlowWriteResult:
        """覆盖这些 Actor 网格组件某个材质槽的材质（只改关卡里的 Actor，不改网格资产）。一次调用是一个撤销事务：Ctrl+Z 或 undo_last_artflow_action 可撤销。一次最多 20 个 Actor，更多时先征得用户同意再分批调用。"""
        if material is None:
            raise ValueError("material 为空")
        objs = _actors(actors)
        return C.run_direct(f"材质槽 {slot} -> {material.get_name()}（{len(objs)} 个 Actor）", objs,
                            lambda s, a: ops.actor_material(s, a, slot, material), dry_run, "")

    @toolset_registry.tool_call
    @staticmethod
    def delete_actors(actors: list[unreal.Actor], dry_run: bool = False) -> ArtFlowWriteResult:
        """从关卡删除 Actor（可撤销）。一次超过 5 个必须走 plan_actor_batch 给用户确认。"""
        objs = _actors(actors)
        return C.run_direct(f"删除 {len(objs)} 个 Actor", objs, ops.delete_actor, dry_run, _PLAN_ACTORS,
                            limit=C.DELETE_LIMIT)

    @toolset_registry.tool_call
    @staticmethod
    def select_and_focus(actors: list[unreal.Actor]) -> int:
        """在编辑器里选中这些 Actor 并让视口对准它们，方便用户查看结果。不修改任何数据。

        Returns:
            选中的 Actor 数。
        """
        objs = _actors(actors)
        C.require_nonempty(objs, "actors")
        unreal.get_editor_subsystem(unreal.EditorActorSubsystem).set_selected_level_actors(objs)
        unreal.get_editor_subsystem(unreal.LevelEditorSubsystem).editor_invalidate_viewports()
        try:
            unreal.SystemLibrary.execute_console_command(None, "CAMERA ALIGN ACTIVEVIEWPORTONLY")
        except Exception:  # noqa: BLE001  聚焦失败不影响选中
            pass
        return len(objs)
