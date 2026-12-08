"""P5 演示数据：生成一个「美术交上来的乱目录」/Game/ArtFlow/Demo/MessyProps，给 Agent 演示「检查并修复」。

内容（每个都故意违反几条 P1 规则，且大部分能自动修复）：
    Rock_D / Rock_N / Rock_ORM   贴图缺 T_ 前缀；法线贴图开着 sRGB、用了默认压缩；ORM 开着 sRGB
    Rock / Pebble                网格缺 SM_ 前缀；没有 LOD、没有简单碰撞、没生成光照贴图 UV（复制自引擎球体）
    SM_Boulder                   名字对，但没有 LOD 和碰撞
    MI_Rock                      按 M_ArtFlow_Prop 母版的材质实例（合规，作对照）

用法（编辑器 Python 控制台，或 scripts/ue_exec.py）：
    from artflow.toolsets import demo_data; demo_data.build()
重复运行不会删旧目录：已有内容时建到新目录 MessyProps_<时分秒>，返回值里有实际路径。
（实测：同一次编辑器会话里 delete_directory 后立刻在原路径重建同名资产，编辑器会卡死在
 FlushAsyncLoading —— 被删的旧包还排在异步加载队列里。所以换目录，不原地重建。）
"""

from __future__ import annotations

import time

import unreal

from ..materials import masters
from ..validation import testdata
from ..validation.config import load_config

ROOT = "/Game/ArtFlow/Demo/MessyProps"
EAL = unreal.EditorAssetLibrary


def _sphere(root: str, name: str) -> unreal.StaticMesh:
    """复制引擎自带的球体，去掉碰撞、关掉光照贴图 UV（故意不合规）。

    不用 testdata.make_uv_sphere：实测在 P5 会话里它会让编辑器在 build_from_static_mesh_descriptions
    处卡死（原因未定位，见 docs/agent.md「已知限制」），复制现成网格稳定。"""
    mesh = EAL.duplicate_asset("/Engine/BasicShapes/Sphere", f"{root}/{name}")
    if mesh is None:
        raise RuntimeError(f"复制引擎球体失败：{root}/{name}")
    _step(f"{name}：已复制，去碰撞、关光照贴图 UV")
    sub = unreal.get_editor_subsystem(unreal.StaticMeshEditorSubsystem)
    sub.remove_collisions(mesh)
    bs = sub.get_lod_build_settings(mesh, 0)
    bs.set_editor_property("generate_lightmap_u_vs", False)
    sub.set_lod_build_settings(mesh, 0, bs)
    mesh.set_editor_property("light_map_coordinate_index", 0)
    return mesh


def _step(msg: str) -> None:
    unreal.log(f"[ArtFlow] demo_data: {msg}")


def pick_root() -> str:
    """ROOT 空着就用 ROOT，否则用带时间戳的新目录（不原地删了重建，见模块说明）。"""
    if not EAL.does_directory_exist(ROOT) or not EAL.list_assets(ROOT, recursive=True, include_folder=False):
        return ROOT
    return f"{ROOT}_{time.strftime('%H%M%S')}"


def build_textures(root: str, cfg=None) -> list:
    """第 1 步：导入三张故意设置错的贴图。"""
    cfg = cfg or load_config()
    EAL.make_directory(root)
    _step("导入 Rock_D")
    base = testdata.make_texture(root, "Rock_D", "diffuse", (512, 512), cfg=cfg)
    _step("导入 Rock_N")
    nrm = testdata.make_texture(root, "Rock_N", "normal", (512, 512), cfg=cfg)
    nrm.set_editor_property("srgb", True)
    nrm.set_editor_property("compression_settings", unreal.TextureCompressionSettings.TC_DEFAULT)
    _step("导入 Rock_ORM")
    orm = testdata.make_texture(root, "Rock_ORM", "orm", (512, 512), cfg=cfg)
    orm.set_editor_property("srgb", True)
    _step("贴图完成")
    return [base, nrm, orm]


def build_material(root: str) -> unreal.MaterialInstanceConstant:
    """第 2 步：按现有母版建 MI。直接加载母版，不触发母版升级 / 重建。"""
    master = unreal.load_asset(masters.PROP_MASTER)
    if master is None:
        master = masters.ensure_prop_master(save=True)
    _step("母版已加载，建 MI_Rock")
    tex = {k: unreal.load_asset(f"{root}/{n}") for k, n in
           (("BaseColor", "Rock_D"), ("Normal", "Rock_N"), ("ORM", "Rock_ORM"))}
    mi = testdata.make_mi(f"{root}/MI_Rock", master, tex)
    _step("MI 完成")
    return mi


def build_meshes(root: str) -> list:
    """第 3 步：三个没有 LOD / 碰撞 / 光照贴图 UV 的网格，材质槽指向 MI_Rock。"""
    mi = unreal.load_asset(f"{root}/MI_Rock")
    meshes = []
    for name in ("Rock", "Pebble", "SM_Boulder"):
        _step(f"建网格 {name}")
        m = _sphere(root, name)
        _step(f"{name}：设材质")
        # 注意：改 static_materials 数组元素再写回不生效（结构体是拷贝），要用 set_material
        m.set_material(0, mi)
        meshes.append(m)
    _step("网格完成")
    return meshes


def save_all(root: str) -> None:
    for a in EAL.list_assets(root, recursive=True, include_folder=False):
        EAL.save_asset(a, only_if_is_dirty=False)
    _step("已存盘")


def build(save: bool = True) -> list[str]:
    """一次跑完全部步骤。卡顿排查时可以分别调用 build_textures / build_material / build_meshes / save_all。"""
    cfg = load_config()
    root = pick_root()
    objs = [*build_textures(root, cfg), build_material(root), *build_meshes(root)]
    if save:
        save_all(root)
    paths = [o.get_path_name() for o in objs]
    unreal.log(f"[ArtFlow] 演示数据已生成：{root}（{len(paths)} 个资产）")
    return paths
