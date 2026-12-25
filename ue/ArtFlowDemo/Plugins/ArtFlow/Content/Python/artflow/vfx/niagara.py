"""P4 Niagara：模板 NS_ArtFlow_SubUV_Template 的生成，以及「复制模板 + 改 User 参数 + 摆预览 Actor」。

为什么统一走「复制模板 + 改 User 参数」而不是每次用代码拼一个新系统：
- 模板由技美维护，美术可以在 Niagara 编辑器里直接调（加湍流、改颜色曲线），所有生成的特效都继承这套行为；
- 生成流程只碰 User 参数这一层「公开接口」，不依赖模板内部的模块结构，模板改了代码也不用跟着改；
- 复制出来的是独立资产，美术可以接着手调，不影响模板和其他特效。

实现方式：UE 5.8 / 5.9 的 Niagara 编辑没有 Python API，但 NiagaraToolsets 插件把 Niagara 编辑操作注册到了
Toolset Registry（Unreal MCP 用的也是它），Python 可以通过 unreal.ToolsetRegistry.execute_tool 调同一组工具。
所以模板也能用代码重建（ensure_template），不是只能在编辑器里手搭 —— 手动搭建的步骤另见
docs/vfx_niagara_template.md（模板被改坏、或换了没有 NiagaraToolsets 的引擎版本时用）。

模板结构（以引擎 DefaultSystem 的 Fountain 发射器为底）：
    User.SpriteMaterial  精灵材质（MI_<名>，父材质 M_ArtFlow_SubUV）→ 渲染器 MaterialUserParamBinding
    User.SpawnRate       每秒发射数                    → SpawnRate
    User.Lifetime        粒子寿命（秒）                → InitializeParticle.Lifetime Min / Max
    User.SpriteSize      精灵尺寸（cm）                → InitializeParticle.Uniform Sprite Size Min / Max
    User.RandomRotation  随机旋转上限（度；火焰 0，否则火苗会倒过来）→ InitializeParticle.Sprite Rotation Angle Max
    User.Color           粒子颜色（乘到材质上）        → InitializeParticle.Color
    User.SpawnRadius     发射球半径（cm）              → ShapeLocation.Sphere Radius
    User.Speed           初速度（cm/s）                → AddVelocity.Velocity Speed
    User.ConeAngle       速度锥角（度）                → AddVelocity.Cone Angle
    User.Gravity         恒定加速度（cm/s²，火焰 / 烟向上为正）→ GravityForce.Gravity
淡入淡出沿用 Fountain 自带的 ScaleColor 透明度曲线。
"""

from __future__ import annotations

import json

import unreal

from .. import compat

TOOLSET = "NiagaraToolsets.NiagaraToolset_System"
VFX_DIR = "/Game/ArtFlow/VFX"
TEMPLATE = f"{VFX_DIR}/NS_ArtFlow_SubUV_Template"
TEMPLATE_VERSION = 1
BASE_SYSTEM = "/Niagara/DefaultAssets/DefaultSystem.DefaultSystem"
EMITTER = "Fountain"
_VERSION_TAG = "ArtFlow.TemplateVersion"

FLOAT = "/Script/Niagara.NiagaraFloat"
COLOR = "/Script/CoreUObject.LinearColor"
VEC3 = "/Script/CoreUObject.Vector3f"
MATERIAL = "/Script/Engine.MaterialInterface"

# name -> (类型, 默认值, 说明)
USER_PARAMS: dict[str, tuple[str, object, str]] = {
    "SpriteMaterial": (MATERIAL, "/Game/ArtFlow/Materials/M_ArtFlow_SubUV", "精灵材质（M_ArtFlow_SubUV 的 MI）"),
    "SpawnRate": (FLOAT, 12.0, "每秒发射粒子数"),
    "Lifetime": (FLOAT, 1.0, "粒子寿命（秒）"),
    "SpriteSize": (FLOAT, 100.0, "精灵尺寸（cm）"),
    "RandomRotation": (FLOAT, 0.0, "随机旋转上限（度）"),
    "Color": (COLOR, (1.0, 1.0, 1.0, 1.0), "粒子颜色"),
    "SpawnRadius": (FLOAT, 8.0, "发射球半径（cm）"),
    "Speed": (FLOAT, 50.0, "初速度（cm/s）"),
    "ConeAngle": (FLOAT, 10.0, "速度锥角（度）"),
    "Gravity": (VEC3, (0.0, 0.0, 0.0), "恒定加速度（cm/s²）"),
}

# (脚本, 模块, 输入名, User 参数)
BINDINGS = [
    ("EmitterUpdateScript", "SpawnRate", "SpawnRate", "SpawnRate"),
    ("ParticleSpawnScript", "InitializeParticle", "Lifetime Min", "Lifetime"),
    ("ParticleSpawnScript", "InitializeParticle", "Lifetime Max", "Lifetime"),
    ("ParticleSpawnScript", "InitializeParticle", "Uniform Sprite Size Min", "SpriteSize"),
    ("ParticleSpawnScript", "InitializeParticle", "Uniform Sprite Size Max", "SpriteSize"),
    ("ParticleSpawnScript", "InitializeParticle", "Sprite Rotation Angle Max", "RandomRotation"),
    ("ParticleSpawnScript", "InitializeParticle", "Color", "Color"),
    ("ParticleSpawnScript", "ShapeLocation", "Sphere Radius", "SpawnRadius"),
    ("ParticleSpawnScript", "AddVelocity", "Velocity Speed", "Speed"),
    ("ParticleSpawnScript", "AddVelocity", "Cone Angle", "ConeAngle"),
    ("ParticleUpdateScript", "GravityForce", "Gravity", "Gravity"),
]


class ToolError(RuntimeError):
    pass


def _ref(path: str) -> dict:
    """/Game/A/B → {"refPath": "/Game/A/B.B"}"""
    if "." not in path.rsplit("/", 1)[-1]:
        path = f"{path}.{path.rsplit('/', 1)[-1]}"
    return {"refPath": path}


def call(tool: str, payload: dict):
    """调用 NiagaraToolset_System 的一个工具，返回 returnValue；出错抛 ToolError（带工具名和参数摘要）。"""
    r = unreal.ToolsetRegistry.execute_tool(TOOLSET, tool, json.dumps(payload, ensure_ascii=False))
    if not r.is_complete:
        raise ToolError(f"{tool} 没有同步完成")
    if r.error:
        raise ToolError(f"{tool} 失败：{r.error}")
    return json.loads(r.value or "{}").get("returnValue")


def available() -> bool:
    return bool(getattr(unreal, "ToolsetRegistry", None)) and unreal.ToolsetRegistry.is_toolset_registered(TOOLSET)


def _stack_ref(system: str, script: str = "", module: str = "", inputs: list[str] | None = None,
               renderer: int = -1) -> dict:
    return {"system": _ref(system), "emitterName": EMITTER, "scriptName": script, "moduleName": module,
            "rendererIndex": renderer, "inputNameStack": inputs or []}


def _value(type_path: str, value) -> dict:
    if type_path == FLOAT:
        return {"struct": {"refPath": FLOAT}, "value": {"value": float(value)}}
    if type_path == COLOR:
        r, g, b, a = value
        return {"struct": {"refPath": COLOR}, "value": {"r": r, "g": g, "b": b, "a": a}}
    if type_path == VEC3:
        x, y, z = value
        return {"struct": {"refPath": "/Script/CoreUObject.Vector"}, "value": {"x": x, "y": y, "z": z}}
    if type_path == MATERIAL:
        return {"struct": {"refPath": "/Script/NiagaraEditor.NiagaraExt_VariableValue_Object"},
                "value": {"objectClass": {"refPath": MATERIAL}, "object": _ref(str(value))}}
    raise ValueError(type_path)


def set_user_params(system: str, values: dict[str, object]) -> None:
    """把 User 参数的默认值写到 Niagara 系统资产上（AddUserVariables 同名即替换）。"""
    unknown = set(values) - set(USER_PARAMS)
    if unknown:
        raise ValueError(f"模板没有这些 User 参数：{sorted(unknown)}")
    variables = []
    for name, value in values.items():
        type_path, _, desc = USER_PARAMS[name]
        variables.append({"name": f"User.{name}", "description": desc,
                          "type": {"classStructOrEnum": {"refPath": type_path}},
                          "defaultValue": _value(type_path, value)})
    call("AddUserVariables", {"system": _ref(system), "variablesToAdd": variables})


def get_user_params(system: str) -> dict[str, dict]:
    out = call("GetUserVariables", {"system": _ref(system)}) or {}
    return {v["name"].removeprefix("User."): v["defaultValue"].get("value")
            for v in out.get("userVariables", [])}


def stack_issues(system: str) -> list[dict]:
    """模块堆栈里的错误 / 警告（例如绑定的 User 参数类型不对）。同步返回；编译错误要看编辑器里的 Niagara 面板。"""
    r = unreal.ToolsetRegistry.execute_tool(TOOLSET, "GetStackIssues", json.dumps({"system": _ref(system)}))
    if not r.is_complete or r.error:
        return [{"severity": "unknown", "message": r.error or "GetStackIssues 未同步完成"}]
    out = json.loads(r.value or "{}").get("returnValue") or {}
    return out.get("issues", []) if isinstance(out, dict) else out


# ------------------------------------------------------------------ 模板
def build_template(path: str = TEMPLATE) -> None:
    """从引擎 DefaultSystem（Fountain 发射器）复制出模板，加 User 参数，把模块输入绑到 User 参数上。"""
    folder, name = path.rsplit("/", 1)
    call("CreateNiagaraSystem", {"assetName": name, "assetPath": folder, "templateSystem": {"refPath": BASE_SYSTEM}})
    set_user_params(path, {k: v[1] for k, v in USER_PARAMS.items()})
    for script, module, input_name, user in BINDINGS:
        type_path = USER_PARAMS[user][0]
        call("SetStackInputData", {
            "stackInputRef": _stack_ref(path, script, module, [input_name]),
            "inputData": {"struct": {"refPath": "/Script/NiagaraEditor.NiagaraExt_StackInputData_Linked"},
                          "value": {"linkedVariable": {"name": f"User.{user}",
                                                       "type": {"classStructOrEnum": {"refPath": type_path}}}}}})
    # 渲染器：材质走 User 参数；默认材质也指向母版（User 参数为空时不会显示成默认灰方块）
    props = {"MaterialUserParamBinding": {"parameter": {"name": "User.SpriteMaterial"}},
             "Material": _ref(USER_PARAMS["SpriteMaterial"][1]),
             "SortMode": "ViewDistance"}
    call("SetRendererData", {compat.niagara_renderer_arg(): _stack_ref(path, renderer=0),
                             "rendererData": {"propertyValues": json.dumps(props)}})


def ensure_template(save: bool = True) -> unreal.NiagaraSystem:
    """模板不存在就用代码搭一个；存在就直接用（作者手动改过的模板不会被覆盖）。"""
    from ..materials import masters

    eal = unreal.EditorAssetLibrary
    if eal.does_asset_exist(TEMPLATE):
        ns = unreal.load_asset(TEMPLATE)
        if eal.get_metadata_tag(ns, _VERSION_TAG):
            return ns
        # 没有版本标记：上次搭到一半中断了（或是手动搭的）。不覆盖，只检查 User 参数是否齐全
        missing = missing_user_params(TEMPLATE)
        if missing:
            raise RuntimeError(f"{TEMPLATE} 存在但缺少 User 参数 {missing}：删掉它让 ArtFlow 重建，"
                               "或按 docs/vfx_niagara_template.md 补上")
    else:
        if not available():
            raise RuntimeError(f"{TEMPLATE} 不存在，且当前引擎没有 {TOOLSET}（无法自动搭建）。"
                               "请按 docs/vfx_niagara_template.md 手动创建模板")
        masters.ensure_subuv_master()
        build_template(TEMPLATE)
        ns = unreal.load_asset(TEMPLATE)
    # 编译状态查询（GetSystemCompileState）是异步的，不能在游戏线程里同步等；编译结果由自测异步检查
    eal.set_metadata_tag(ns, _VERSION_TAG, str(TEMPLATE_VERSION))
    eal.set_metadata_tag(ns, "ArtFlow.Note", "由 artflow.vfx.niagara.ensure_template 生成；可以手动调整，"
                         "但不要删改 User 参数（生成流程只认这些名字）")
    if save:
        eal.save_loaded_asset(ns, only_if_is_dirty=False)
    unreal.log(f"[ArtFlow] Niagara 模板就绪 {TEMPLATE}")
    return ns


def missing_user_params(system: str) -> list[str]:
    have = set(get_user_params(system))
    return [n for n in USER_PARAMS if n not in have]


# ------------------------------------------------------------------ 复制 + 改参数
def create_effect(folder: str, name: str, values: dict[str, object]) -> unreal.NiagaraSystem:
    """复制模板到 folder/name，然后把 values 写成这个副本的 User 参数默认值。已存在则直接改参数（重复导入幂等）。"""
    eal = unreal.EditorAssetLibrary
    ensure_template()
    missing = missing_user_params(TEMPLATE)
    if missing:
        raise RuntimeError(f"模板 {TEMPLATE} 缺少 User 参数 {missing}（被手动删改过？）"
                           "删掉模板让 ArtFlow 重建，或按 docs/vfx_niagara_template.md 补上")
    path = f"{folder}/{name}"
    if not eal.does_asset_exist(path):
        if not eal.duplicate_asset(TEMPLATE, path):
            raise RuntimeError(f"复制模板失败：{TEMPLATE} → {path}")
    set_user_params(path, values)
    ns = unreal.load_asset(path)
    eal.set_metadata_tag(ns, "ArtFlow.Template", TEMPLATE)
    return ns


def preview_location() -> unreal.Vector:
    """默认摆在当前视口相机前方 4 米处的地面高度上。"""
    sub = unreal.get_editor_subsystem(unreal.UnrealEditorSubsystem)
    loc, rot = sub.get_level_viewport_camera_info()
    fwd = rot.get_forward_vector()
    p = loc + fwd * 400.0
    return unreal.Vector(p.x, p.y, max(p.z - 150.0, 0.0))


def spawn_preview(system: unreal.NiagaraSystem, label: str, location: unreal.Vector | None = None):
    """摆一个 NiagaraActor 预览；同名标签的旧预览先删掉（重复导入不会越摆越多）。必须在事务里调用。"""
    actors = unreal.get_editor_subsystem(unreal.EditorActorSubsystem)
    for a in actors.get_all_level_actors():
        if isinstance(a, unreal.NiagaraActor) and a.get_actor_label() == label:
            actors.destroy_actor(a)
    loc = location if location is not None else preview_location()
    actor = actors.spawn_actor_from_class(unreal.NiagaraActor, loc, unreal.Rotator(0, 0, 0))
    comp = actor.get_editor_property("niagara_component")
    comp.set_asset(system)
    actor.set_actor_label(label)
    actor.set_folder_path("ArtFlow/VFX")
    comp.activate(True)
    return actor
