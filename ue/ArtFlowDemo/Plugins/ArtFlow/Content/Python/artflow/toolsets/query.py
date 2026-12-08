"""ArtFlow 查询工具：只读，不改任何东西。"""

from __future__ import annotations

import os

import unreal

import toolset_registry

from . import _common as C
from .types import (ArtFlowActorSummary, ArtFlowAssetInfo, ArtFlowAssetSummary, ArtFlowMeshStats, ArtFlowMIParams,
                    ArtFlowRuleInfo, ArtFlowSelection, ArtFlowServiceStatus, ArtFlowTextureInfo)


def _asset_summary(path: str, name: str, cls: str) -> ArtFlowAssetSummary:
    s = ArtFlowAssetSummary()
    s.path, s.name, s.asset_class = path, name, cls
    return s


def _actor_summary(a) -> ArtFlowActorSummary:
    s = ArtFlowActorSummary()
    s.actor = a
    s.label = a.get_actor_label()
    s.actor_class = a.get_class().get_name()
    s.location_cm = a.get_actor_location()
    s.rotation_deg = a.get_actor_rotation()
    s.scale = a.get_actor_scale3d()
    comp = a.get_component_by_class(unreal.StaticMeshComponent)
    s.mesh = comp.static_mesh.get_path_name() if comp is not None and comp.static_mesh else ""
    return s


@unreal.uclass()
class ArtFlowQueryTools(unreal.ToolsetDefinition):
    """ArtFlow 美术资产管线的只读查询：编辑器选择、按目录找资产、网格 / 贴图 / 材质实例的规范指标、
    关卡 Actor、ArtFlow 生成的资产、规范检查规则和生成服务状态。改东西之前先用这里的工具确认目标。"""

    @toolset_registry.tool_call
    @staticmethod
    def get_selection() -> ArtFlowSelection:
        """返回关卡里选中的 Actor 和 Content Browser 里选中的资产。用户说「选中的 / 这几个」时先调用它。"""
        sel = ArtFlowSelection()
        actors = unreal.get_editor_subsystem(unreal.EditorActorSubsystem).get_selected_level_actors() or []
        sel.actors = [_actor_summary(a) for a in actors[:C.QUERY_LIMIT]]
        assets = unreal.EditorUtilityLibrary.get_selected_asset_data() or []
        sel.assets = [_asset_summary(C.asset_data_path(d), str(d.asset_name), str(d.asset_class_path.asset_name))
                      for d in assets[:C.QUERY_LIMIT]]
        return sel

    @toolset_registry.tool_call
    @staticmethod
    def find_assets(folder: str, asset_class: str | None = None, name_contains: str | None = None,
                    recursive: bool = True) -> list[ArtFlowAssetSummary]:
        """按目录列资产，不加载资产。最多返回 500 条，按路径排序。

        Args:
            folder: Content Browser 目录，例如 /Game/ArtFlow。
            asset_class: 只要这个类，例如 StaticMesh / Texture2D / MaterialInstanceConstant / NiagaraSystem；空=全部。
            name_contains: 资产名包含的子串，不区分大小写；空=不过滤。
        """
        folder = C.require_folder(folder)
        found = C.find_asset_data(folder, asset_class or "", name_contains or "", recursive)
        if len(found) > C.QUERY_LIMIT:
            C.warn(f"find_assets 命中 {len(found)} 条，只返回前 {C.QUERY_LIMIT} 条")
        return [_asset_summary(C.asset_data_path(d), str(d.asset_name), str(d.asset_class_path.asset_name))
                for d in found[:C.QUERY_LIMIT]]

    @toolset_registry.tool_call
    @staticmethod
    def get_asset_info(asset: unreal.Object) -> ArtFlowAssetInfo:
        """返回资产的类型、磁盘大小、是否有未保存修改、直接依赖、被引用数和 metadata（含 ArtFlow 生成记录）。"""
        if asset is None:
            raise ValueError("asset 为空（refPath 指向的资产不存在？）")
        path = asset.get_path_name()
        pkg = C.package_name(path)
        info = ArtFlowAssetInfo()
        info.path, info.asset_class = path, asset.get_class().get_name()
        fname = unreal.Paths.convert_relative_path_to_full(
            unreal.SystemLibrary.get_project_content_directory() + pkg[len("/Game/"):] + ".uasset") \
            if pkg.startswith("/Game/") else ""
        info.disk_size_kb = round(os.path.getsize(fname) / 1024, 1) if fname and os.path.isfile(fname) else 0.0
        info.is_dirty = bool(asset.get_package().is_dirty()) if hasattr(asset.get_package(), "is_dirty") else False
        reg = C.asset_registry()
        opts = unreal.AssetRegistryDependencyOptions(include_soft_package_references=False,
                                                     include_hard_package_references=True,
                                                     include_searchable_names=False,
                                                     include_soft_management_references=False,
                                                     include_hard_management_references=False)
        info.dependencies = [str(p) for p in (reg.get_dependencies(pkg, opts) or []) if not str(p).startswith("/Script/")]
        info.referencer_count = len(reg.get_referencers(pkg, opts) or [])
        tags = unreal.EditorAssetLibrary.get_metadata_tag_values(asset) or {}
        info.metadata = {str(k): str(v) for k, v in tags.items()}
        return info

    @toolset_registry.tool_call
    @staticmethod
    def get_mesh_stats(mesh: unreal.StaticMesh) -> ArtFlowMeshStats:
        """返回静态网格每级 LOD 三角面数、UV 通道、光照贴图 UV、简单碰撞、Nanite、包围盒尺寸（cm）和 Pivot 偏移（cm）。"""
        if mesh is None:
            raise ValueError("mesh 为空")
        from .ops import _mesh_sub
        sub = _mesh_sub()
        s = ArtFlowMeshStats()
        s.path = mesh.get_path_name()
        s.lod_triangles = [int(mesh.get_num_triangles(i)) for i in range(int(mesh.get_num_lods()))]
        s.uv_channels = int(sub.get_num_uv_channels(mesh, 0))
        s.lightmap_uv_index = int(mesh.get_editor_property("light_map_coordinate_index"))
        s.lightmap_resolution = int(mesh.get_editor_property("light_map_resolution"))
        s.simple_collision_count = int(sub.get_simple_collision_count(mesh))
        s.collision_complexity = C.enum_name(sub.get_collision_complexity(mesh))
        s.nanite_enabled = bool(mesh.get_editor_property("nanite_settings").get_editor_property("enabled"))
        s.material_slots = len(mesh.get_editor_property("static_materials"))
        box = mesh.get_bounding_box()
        s.size_cm = box.max - box.min
        center = (box.max + box.min) * 0.5
        s.pivot_offset_cm = unreal.Vector(-center.x, -center.y, -box.min.z)
        return s

    @toolset_registry.tool_call
    @staticmethod
    def get_texture_info(texture: unreal.Texture2D) -> ArtFlowTextureInfo:
        """返回贴图源尺寸（像素）、是否 2 的幂、sRGB、压缩设置、LOD 组和最大尺寸限制。"""
        if texture is None:
            raise ValueError("texture 为空")
        t = ArtFlowTextureInfo()
        t.path = texture.get_path_name()
        t.width, t.height = int(texture.blueprint_get_size_x()), int(texture.blueprint_get_size_y())
        t.power_of_two = all(v > 0 and v & (v - 1) == 0 for v in (t.width, t.height))
        t.srgb = bool(texture.get_editor_property("srgb"))
        t.compression = C.enum_name(texture.get_editor_property("compression_settings"))
        t.lod_group = C.enum_name(texture.get_editor_property("lod_group"))
        t.max_texture_size = int(texture.get_editor_property("max_texture_size"))
        return t

    @toolset_registry.tool_call
    @staticmethod
    def get_material_instance_params(instance: unreal.MaterialInstanceConstant) -> ArtFlowMIParams:
        """返回材质实例的父材质，以及本实例覆盖了的标量 / 向量 / 贴图参数（没覆盖的参数沿用父材质，不列出）。"""
        if instance is None:
            raise ValueError("instance 为空")
        p = ArtFlowMIParams()
        p.path = instance.get_path_name()
        parent = instance.get_editor_property("parent")
        p.parent = parent.get_path_name() if parent else ""

        def _name(v):
            return str(v.get_editor_property("parameter_info").get_editor_property("name"))

        p.scalars = {_name(v): float(v.get_editor_property("parameter_value"))
                     for v in instance.get_editor_property("scalar_parameter_values")}
        p.vectors = {_name(v): v.get_editor_property("parameter_value")
                     for v in instance.get_editor_property("vector_parameter_values")}
        p.textures = {_name(v): (v.get_editor_property("parameter_value").get_path_name()
                                 if v.get_editor_property("parameter_value") else "")
                      for v in instance.get_editor_property("texture_parameter_values")}
        return p

    @toolset_registry.tool_call
    @staticmethod
    def list_level_actors(class_filter: str | None = None, name_contains: str | None = None,
                          selected_only: bool = False) -> list[ArtFlowActorSummary]:
        """列出当前关卡的 Actor（位置单位 cm，旋转单位度），最多 500 个。

        Args:
            class_filter: 类名，例如 StaticMeshActor / NiagaraActor；空=全部。
            name_contains: 标签包含的子串，不区分大小写。
        """
        sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
        actors = sub.get_selected_level_actors() if selected_only else C.level_actors()
        needle = (name_contains or "").lower()
        out = []
        for a in actors or []:
            if class_filter and a.get_class().get_name() != class_filter:
                continue
            if needle and needle not in a.get_actor_label().lower():
                continue
            out.append(_actor_summary(a))
            if len(out) >= C.QUERY_LIMIT:
                break
        return out

    @toolset_registry.tool_call
    @staticmethod
    def find_generated_assets(job_id: str | None = None, date: str | None = None) -> list[ArtFlowAssetSummary]:
        """列出 ArtFlow 生成并导入的资产（在 /Game/ArtFlow/Generated/<日期>/<job_id>/ 下）。

        Args:
            job_id: 只看这个任务；空=不限。
            date: YYYYMMDD，只看这一天；两个都空时列出全部（最多 500 条）。
        """
        from ..importers.generated import GENERATED_ROOT, job_folder
        if job_id:
            folder = job_folder(job_id)
        elif date:
            folder = f"{GENERATED_ROOT}/{date}"
        else:
            folder = GENERATED_ROOT
        if not unreal.EditorAssetLibrary.does_directory_exist(folder):
            return []
        return [_asset_summary(C.asset_data_path(d), str(d.asset_name), str(d.asset_class_path.asset_name))
                for d in C.find_asset_data(folder)[:C.QUERY_LIMIT]]

    @toolset_registry.tool_call
    @staticmethod
    def list_validation_rules(category: str | None = None) -> list[ArtFlowRuleInfo]:
        """列出资产规范检查规则及当前阈值（含个人设置覆盖）。

        Args:
            category: naming / directory / general / texture / mesh / material；空=全部。
        """
        from ..validation import rules  # noqa: F401  确保规则已注册
        from ..validation import settings
        from ..validation.config import cached_config
        from ..validation.model import all_rules, effective_severity, is_enabled
        cfg = cached_config()
        out = []
        for r in all_rules():
            if category and r.category != category:
                continue
            info = ArtFlowRuleInfo()
            info.id, info.category, info.title = r.id, r.category, r.title
            info.severity = effective_severity(r, cfg)
            info.fix_mode = r.fix_mode or ""
            info.enabled = is_enabled(r, cfg)
            vals = {}
            for it in settings.items_for_rule(r.id):
                v = settings.get_value(cfg.data, it.key)
                vals[it.label] = f"{settings.format_value(it, v)}{it.unit}" if v is not None else ""
            info.settings = vals
            out.append(info)
        return out

    @toolset_registry.tool_call
    @staticmethod
    def get_service_status() -> ArtFlowServiceStatus:
        """检查 orchestrator / ComfyUI / meshgen 是否在线（本机 HTTP，最多等 2 秒）。生成类工具之前先调用。"""
        from .. import client
        s = ArtFlowServiceStatus()
        s.orchestrator_url = client.get_base_url()
        try:
            body = client.get_json("/health", timeout=2.0)
        except Exception as exc:  # noqa: BLE001
            s.detail = f"orchestrator 不在线：{exc}。请运行 scripts/Run-ArtFlow.ps1 -Mode Run"
            return s
        s.orchestrator_ok = True
        s.profile = str(body.get("profile", ""))
        s.comfyui_ok = bool((body.get("comfyui") or {}).get("ok"))
        s.meshgen_ok = bool((body.get("meshgen") or {}).get("ok"))
        return s
