"""ArtFlow 资产处理工具：批量改材质实例、网格、贴图，以及存盘。

全部写工具：一个调用 = 一个 ScopedEditorTransaction（undo_last_artflow_action / Ctrl+Z 一次撤回）；
都有 dry_run；目标超过 20 个时报错并指向对应的 plan_* 工具。写工具不存盘，存盘只走 save_assets。
"""

from __future__ import annotations

import unreal

import toolset_registry

from . import _common as C
from . import ops
from .types import ArtFlowWriteResult

_PLAN_MI = "ArtFlowJobTools.plan_set_mi_params"
_PLAN_MESH = "ArtFlowJobTools.plan_mesh_batch"


@unreal.uclass()
class ArtFlowAssetTools(unreal.ToolsetDefinition):
    """批量修改资产：材质实例参数、静态网格的 LOD / Nanite / 简单碰撞 / 光照贴图 UV、贴图导入设置，以及存盘。
    每次调用一个可撤销事务（undo_last_artflow_action 或 Ctrl+Z），支持 dry_run 预演；一次最多 20 个资产，
    更多时先用 ArtFlowJobTools 的 plan_* 生成计划给用户确认。修改不会自动存盘。"""

    # ------------------------------------------------------------ 材质实例

    @toolset_registry.tool_call
    @staticmethod
    def set_mi_scalar(instances: list[unreal.MaterialInstanceConstant], name: str, value: float,
                      dry_run: bool = False) -> ArtFlowWriteResult:
        """把这些材质实例的一个标量参数设成同一个值。参数名不存在或类型不符时整批不改并报错（会列出可用参数名）。一次调用是一个撤销事务：Ctrl+Z 或 undo_last_artflow_action 可撤销。超过 20 个实例会报错，改用 plan_set_mi_params。

        Args:
            name: 参数名，大小写敏感，例如 Roughness / Metallic / EmissiveBoost。
            value: 无单位，取值范围由母版材质决定（粗糙度、金属度一般 0–1）。
        """
        objs = C.check_type(instances, unreal.MaterialInstanceConstant, "instances")
        return C.run_direct(f"设置 {name}={value:g}（{len(objs)} 个材质实例）", objs,
                            lambda s, mi: ops.mi_param(s, mi, name, "scalar", value), dry_run, _PLAN_MI)

    @toolset_registry.tool_call
    @staticmethod
    def set_mi_vector(instances: list[unreal.MaterialInstanceConstant], name: str, value: unreal.LinearColor,
                      dry_run: bool = False) -> ArtFlowWriteResult:
        """把这些材质实例的一个向量 / 颜色参数设成同一个值（线性空间 RGBA，0–1；大于 1 用于自发光）。一次调用是一个撤销事务：Ctrl+Z 或 undo_last_artflow_action 可撤销。超过 20 个实例会报错，改用 plan_set_mi_params。"""
        objs = C.check_type(instances, unreal.MaterialInstanceConstant, "instances")
        return C.run_direct(f"设置 {name}（{len(objs)} 个材质实例）", objs,
                            lambda s, mi: ops.mi_param(s, mi, name, "vector", value), dry_run, _PLAN_MI)

    @toolset_registry.tool_call
    @staticmethod
    def set_mi_texture(instances: list[unreal.MaterialInstanceConstant], name: str, texture: unreal.Texture,
                       dry_run: bool = False) -> ArtFlowWriteResult:
        """把这些材质实例的一个贴图参数换成同一张贴图。用于给 MI 换 BaseColor / Normal / ORM 等贴图。一次调用是一个撤销事务：Ctrl+Z 或 undo_last_artflow_action 可撤销。超过 20 个实例会报错，改用 plan_set_mi_params。"""
        if texture is None:
            raise ValueError("texture 为空")
        objs = C.check_type(instances, unreal.MaterialInstanceConstant, "instances")
        return C.run_direct(f"设置 {name}={texture.get_name()}（{len(objs)} 个材质实例）", objs,
                            lambda s, mi: ops.mi_param(s, mi, name, "texture", texture), dry_run, _PLAN_MI)

    # ------------------------------------------------------------ 静态网格

    @toolset_registry.tool_call
    @staticmethod
    def generate_lods(meshes: list[unreal.StaticMesh], lod_count: int = 3, reduction: list[float] | None = None,
                      dry_run: bool = False) -> ArtFlowWriteResult:
        """用引擎自带减面重新生成 LOD（会替换已有的 LOD1+）。屏幕尺寸自动计算。一次调用是一个撤销事务：Ctrl+Z 或 undo_last_artflow_action 可撤销。超过 20 个网格会报错，改用 plan_mesh_batch。

        Args:
            lod_count: 包括 LOD0 的总级数，1–8。
            reduction: LOD1、LOD2… 各自保留的三角面比例（相对 LOD0，0–1），缺省为每级减半（0.5, 0.25…）。
        """
        objs = C.check_type(meshes, unreal.StaticMesh, "meshes")
        red = list(reduction or [])
        return C.run_direct(f"生成 {lod_count} 级 LOD（{len(objs)} 个网格）", objs,
                            lambda s, m: ops.mesh_lods(s, m, lod_count, red), dry_run, _PLAN_MESH)

    @toolset_registry.tool_call
    @staticmethod
    def set_nanite(meshes: list[unreal.StaticMesh], enabled: bool, dry_run: bool = False) -> ArtFlowWriteResult:
        """开启或关闭静态网格的 Nanite（会触发网格重建，大网格要几秒）。一次调用是一个撤销事务：Ctrl+Z 或 undo_last_artflow_action 可撤销。超过 20 个网格会报错，改用 plan_mesh_batch。"""
        objs = C.check_type(meshes, unreal.StaticMesh, "meshes")
        return C.run_direct(f"Nanite={'开' if enabled else '关'}（{len(objs)} 个网格）", objs,
                            lambda s, m: ops.mesh_nanite(s, m, enabled), dry_run, _PLAN_MESH)

    @toolset_registry.tool_call
    @staticmethod
    def add_simple_collision(meshes: list[unreal.StaticMesh], shape: str = "box", replace: bool = True,
                             dry_run: bool = False) -> ArtFlowWriteResult:
        """给静态网格加一个按包围盒拟合的简单碰撞体。一次调用是一个撤销事务：Ctrl+Z 或 undo_last_artflow_action 可撤销。超过 20 个网格会报错，改用 plan_mesh_batch。

        Args:
            shape: box / sphere / capsule / kdop10x / kdop10y / kdop10z / kdop18 / kdop26。
            replace: True 先清掉已有简单碰撞；False 追加。
        """
        objs = C.check_type(meshes, unreal.StaticMesh, "meshes")
        return C.run_direct(f"添加 {shape} 碰撞（{len(objs)} 个网格）", objs,
                            lambda s, m: ops.mesh_collision(s, m, shape, replace), dry_run, _PLAN_MESH)

    @toolset_registry.tool_call
    @staticmethod
    def set_lightmap_uv(meshes: list[unreal.StaticMesh], dest_channel: int = 1, resolution: int = 64,
                        dry_run: bool = False) -> ArtFlowWriteResult:
        """让引擎从 UV0 自动生成光照贴图 UV 到 dest_channel，并设置光照贴图分辨率（像素，2 的幂）。一次调用是一个撤销事务：Ctrl+Z 或 undo_last_artflow_action 可撤销。超过 20 个网格会报错，改用 plan_mesh_batch。"""
        objs = C.check_type(meshes, unreal.StaticMesh, "meshes")
        return C.run_direct(f"光照贴图 UV{dest_channel}/{resolution}（{len(objs)} 个网格）", objs,
                            lambda s, m: ops.mesh_lightmap(s, m, dest_channel, resolution), dry_run, _PLAN_MESH)

    # ------------------------------------------------------------ 贴图

    @toolset_registry.tool_call
    @staticmethod
    def set_texture_settings(textures: list[unreal.Texture2D], srgb: bool | None = None,
                             compression: str | None = None, lod_group: str | None = None,
                             max_size: int = -1, dry_run: bool = False) -> ArtFlowWriteResult:
        """修改贴图导入设置，只改传了的项。Interchange 导入的贴图可能不支持撤销，结果的 non_transactional 会列出来。

        Args:
            compression: TextureCompressionSettings 枚举名：TC_DEFAULT（颜色）/ TC_NORMALMAP / TC_MASKS（ORM）/ TC_GRAYSCALE 等。
            lod_group: TextureGroup 枚举名，例如 TEXTUREGROUP_WORLD / TEXTUREGROUP_WORLD_NORMAL_MAP / TEXTUREGROUP_WORLD_SPECULAR。
            max_size: 最大尺寸（像素，2 的幂）；0=不限制；-1=不改。
        """
        objs = C.check_type(textures, unreal.Texture2D, "textures")
        return C.run_direct(f"修改贴图设置（{len(objs)} 张）", objs,
                            lambda s, t: ops.tex_settings(s, t, srgb, compression or "", lod_group or "", max_size),
                            dry_run, "ArtFlowJobTools.plan_fix_folder")

    # ------------------------------------------------------------ 存盘

    @toolset_registry.tool_call
    @staticmethod
    def save_assets(assets: list[unreal.Object] | None = None, all_dirty_under: str | None = None) -> list[str]:
        """把有未保存修改的资产写盘。写盘后 Ctrl+Z 仍能撤销编辑器里的修改，但磁盘文件要再存一次才会恢复。
        只在用户确认修改无误、要求保存时调用。

        Args:
            assets: 要保存的资产；只保存其中有修改的。
            all_dirty_under: 目录，例如 /Game/ArtFlow：保存该目录下所有有修改的资产。

        Returns:
            实际保存的包名。
        """
        targets = [a for a in (assets or []) if a is not None]
        if all_dirty_under:
            folder = C.require_folder(all_dirty_under)
            for path in unreal.EditorAssetLibrary.list_assets(folder, recursive=True, include_folder=False) or []:
                pkg = unreal.find_package(C.package_name(str(path))) if hasattr(unreal, "find_package") else None
                if pkg is not None and pkg.is_dirty():
                    obj = unreal.EditorAssetLibrary.load_asset(str(path))
                    if obj is not None:
                        targets.append(obj)
        if not targets:
            raise ValueError("没有指定要保存的资产（assets 或 all_dirty_under 至少给一个）")
        saved = []
        for obj in targets:
            pkg = obj.get_package()
            if pkg is not None and hasattr(pkg, "is_dirty") and not pkg.is_dirty():
                continue
            if unreal.EditorAssetLibrary.save_loaded_asset(obj, only_if_is_dirty=True):
                saved.append(C.package_name(obj.get_path_name()))
        C.log(f"save_assets：保存 {len(saved)} 个包")
        return sorted(set(saved))
