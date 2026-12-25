"""测试夹具：在 /Game/ArtFlow/Tests/Agent 下建一套临时资产，在关卡远处摆临时 Actor，测完全部删掉。"""

from __future__ import annotations

import itertools

import unreal

from ...materials import masters
from ...validation import testdata
from ...validation.config import load_config

ROOT = "/Game/ArtFlow/Tests/Agent"
ACTOR_PREFIX = "AgentTest_"
FAR = unreal.Vector(200000, 200000, 0)   # 远离演示区域，避免污染场景

EAL = unreal.EditorAssetLibrary
_seq = itertools.count()   # 每个测试 Actor 的位置和标签都不同，测试之间互不干扰


def _dup(src: str, dst: str):
    if EAL.does_asset_exist(dst):
        EAL.delete_asset(dst)
    obj = EAL.duplicate_asset(src, dst)
    if obj is None:
        raise RuntimeError(f"复制失败：{src} -> {dst}")
    return obj


def build() -> dict:
    cleanup()
    EAL.make_directory(ROOT)
    mat = masters.create_material(f"{ROOT}/M_AgentTest")
    tint = masters.add_expr(mat, unreal.MaterialExpressionVectorParameter, -600, -200, parameter_name="Tint",
                            default_value=unreal.LinearColor(1, 1, 1, 1))
    rough = masters.scalar_param(mat, "Roughness", 0.5, -600, 100)
    tex = masters.texture_param(mat, "BaseColor", "/Engine/EngineMaterials/DefaultDiffuse",
                                unreal.MaterialSamplerType.SAMPLERTYPE_COLOR, -900, -200)
    mul = masters.add_expr(mat, unreal.MaterialExpressionMultiply, -300, -200)
    masters.connect(tex, "RGB", mul, "A")
    masters.connect(tint, "", mul, "B")
    masters.to_property(mul, "", unreal.MaterialProperty.MP_BASE_COLOR)
    masters.to_property(rough, "", unreal.MaterialProperty.MP_ROUGHNESS)
    unreal.MaterialEditingLibrary.recompile_material(mat)

    tools = unreal.AssetToolsHelpers.get_asset_tools()
    mis = []
    for i in range(3):
        mi = tools.create_asset(f"MI_AgentTest_{i}", ROOT, unreal.MaterialInstanceConstant,
                                unreal.MaterialInstanceConstantFactoryNew())
        unreal.MaterialEditingLibrary.set_material_instance_parent(mi, mat)
        mis.append(mi)
    mesh = _dup("/Engine/BasicShapes/Cube", f"{ROOT}/SM_AgentCube")
    # 自己导一张合规贴图，不借用 P1 的测试资产：新检出的工程里还没有它们
    tex2d = testdata.make_texture(ROOT, "T_AgentTex_D", "diffuse", (1024, 1024), cfg=load_config())
    return {"material": mat, "mis": mis, "mesh": mesh, "texture": tex2d}


def spawn_actors(mesh, n: int, z: float = 500.0) -> list:
    sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    out = []
    for _ in range(n):
        k = next(_seq)
        a = sub.spawn_actor_from_object(mesh, FAR + unreal.Vector((k % 40) * 300, (k // 40) * 300 + 3000, z))
        a.set_actor_label(f"{ACTOR_PREFIX}{k}")
        out.append(a)
    return out


def spawn_floor() -> unreal.Actor:
    sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    floor = sub.spawn_actor_from_object(unreal.load_asset("/Engine/BasicShapes/Plane"), FAR)
    floor.set_actor_scale3d(unreal.Vector(1000, 1000, 1))   # 100 m 见方，盖住所有测试 Actor
    floor.set_actor_label(f"{ACTOR_PREFIX}Floor")
    return floor


def cleanup() -> None:
    sub = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    for a in sub.get_all_level_actors() or []:
        if a.get_actor_label().startswith(ACTOR_PREFIX) or a.get_actor_label().startswith("SM_AgentCube"):
            sub.destroy_actor(a)
    if EAL.does_directory_exist(ROOT):
        EAL.delete_directory(ROOT)
