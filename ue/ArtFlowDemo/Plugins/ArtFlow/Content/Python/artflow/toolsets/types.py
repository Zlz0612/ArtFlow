"""ArtFlow Toolset 的输入 / 输出结构体。

结构体名全局唯一（UE 反射要求），统一加 ArtFlow 前缀。字段的 ToolTip 会进 JSON schema 的 description，
只写名字和类型看不出来的东西：单位、取值、空值含义。
"""

from __future__ import annotations

import unreal


def _p(t, tip: str = "", **meta):
    m = dict(meta)
    if tip:
        m["ToolTip"] = tip
    return unreal.uproperty(t, meta=m) if m else unreal.uproperty(t)


# ------------------------------------------------------------------ 查询

@unreal.ustruct()
class ArtFlowAssetSummary(unreal.StructBase):
    """资产列表里的一项（不加载资产）。"""
    path = _p(str, "对象路径 /Game/X/A.A，可直接作为 refPath 传给其它工具")
    name = _p(str)
    asset_class = _p(str)


@unreal.ustruct()
class ArtFlowAssetInfo(unreal.StructBase):
    """单个资产的概况。"""
    path = _p(str)
    asset_class = _p(str)
    disk_size_kb = _p(float, "包文件大小，KB；未保存的新资产为 0")
    is_dirty = _p(bool, "有未保存的修改")
    dependencies = _p(unreal.Array(str), "直接硬引用的包")
    referencer_count = _p(int, "被多少个包硬引用")
    metadata = _p(unreal.Map(str, str), "资产 metadata tag；ArtFlow 生成的资产带 ArtFlow.Prompt / Seed / Workflow / JobId")


@unreal.ustruct()
class ArtFlowActorSummary(unreal.StructBase):
    """关卡里的一个 Actor。"""
    actor = _p(unreal.Actor)
    label = _p(str, "大纲视图里显示的名字")
    actor_class = _p(str)
    location_cm = _p(unreal.Vector, "世界坐标，厘米")
    rotation_deg = _p(unreal.Rotator, "世界旋转，度")
    scale = _p(unreal.Vector)
    mesh = _p(str, "StaticMeshActor 的网格对象路径，其他类型为空")


@unreal.ustruct()
class ArtFlowSelection(unreal.StructBase):
    """编辑器当前选择。"""
    actors = _p(unreal.Array(ArtFlowActorSummary), "关卡视口 / 大纲视图里选中的 Actor")
    assets = _p(unreal.Array(ArtFlowAssetSummary), "Content Browser 里选中的资产")


@unreal.ustruct()
class ArtFlowMeshStats(unreal.StructBase):
    """静态网格的规范相关指标。"""
    path = _p(str)
    lod_triangles = _p(unreal.Array(int), "每级 LOD 的三角面数，下标即 LOD 序号")
    uv_channels = _p(int, "LOD0 的 UV 通道数")
    lightmap_uv_index = _p(int, "光照贴图使用的 UV 通道")
    lightmap_resolution = _p(int)
    simple_collision_count = _p(int, "简单碰撞体数量（box / sphere / capsule / convex）；0 表示没有简单碰撞")
    collision_complexity = _p(str)
    nanite_enabled = _p(bool)
    material_slots = _p(int)
    size_cm = _p(unreal.Vector, "包围盒尺寸，厘米")
    pivot_offset_cm = _p(unreal.Vector, "Pivot 相对包围盒底面中心的偏移，厘米；全 0 表示 Pivot 在底部中心")


@unreal.ustruct()
class ArtFlowTextureInfo(unreal.StructBase):
    """贴图的规范相关设置。"""
    path = _p(str)
    width = _p(int, "源图宽，像素")
    height = _p(int, "源图高，像素")
    power_of_two = _p(bool)
    srgb = _p(bool)
    compression = _p(str, "TextureCompressionSettings 枚举名，例如 TC_DEFAULT / TC_NORMALMAP / TC_MASKS")
    lod_group = _p(str, "TextureGroup 枚举名")
    max_texture_size = _p(int, "0 表示不限制")


@unreal.ustruct()
class ArtFlowMIParams(unreal.StructBase):
    """材质实例的父材质和本实例覆盖的参数。"""
    path = _p(str)
    parent = _p(str, "父材质对象路径")
    scalars = _p(unreal.Map(str, float), "覆盖的标量参数")
    vectors = _p(unreal.Map(str, unreal.LinearColor), "覆盖的向量参数")
    textures = _p(unreal.Map(str, str), "覆盖的贴图参数：参数名 -> 贴图对象路径")


@unreal.ustruct()
class ArtFlowRuleInfo(unreal.StructBase):
    """一条资产规范规则。"""
    id = _p(str)
    category = _p(str, "naming / directory / general / texture / mesh / material")
    severity = _p(str, "当前生效的严重度：error / warning / info")
    title = _p(str)
    fix_mode = _p(str, "undoable=可 Ctrl+Z；irreversible=不进撤销栈；空=只检查不修复")
    enabled = _p(bool)
    settings = _p(unreal.Map(str, str), "该规则当前使用的阈值配置")


@unreal.ustruct()
class ArtFlowServiceStatus(unreal.StructBase):
    """生成服务的健康状态。"""
    orchestrator_url = _p(str)
    orchestrator_ok = _p(bool)
    profile = _p(str, "显存档位，例如 low / mid / high")
    comfyui_ok = _p(bool)
    meshgen_ok = _p(bool)
    detail = _p(str, "不在线时的错误信息")


# ------------------------------------------------------------------ 写操作结果

@unreal.ustruct()
class ArtFlowChange(unreal.StructBase):
    """一项（将要 / 已经）发生的修改。"""
    target = _p(str, "对象路径或 Actor 标签")
    action = _p(str, "人能读懂的修改描述，含修改前后的值")
    undoable = _p(bool, "能否用 Ctrl+Z / undo_last_artflow_action 撤销")


@unreal.ustruct()
class ArtFlowWriteResult(unreal.StructBase):
    """写工具的返回值。"""
    dry_run = _p(bool, "True 表示只是预演，什么都没改")
    changes = _p(unreal.Array(ArtFlowChange))
    transaction = _p(str, "提交的撤销事务名；为空表示没有可撤销的修改")
    non_transactional = _p(unreal.Array(str), "已修改但不支持 Ctrl+Z 的对象")
    created = _p(unreal.Array(str), "新建的资产或 Actor")
    message = _p(str)


# ------------------------------------------------------------------ 生成 / 任务

@unreal.ustruct()
class ArtFlowRunInfo(unreal.StructBase):
    """一次生成任务的状态。"""
    run_id = _p(str, "UE 侧编号，发起后立即可用；job_id 要等提交到 orchestrator 后才有")
    job_id = _p(str)
    kind = _p(str, "concept / texture / mesh / vfx")
    state = _p(str, "capturing / uploading / queued / running / fetching / importing / done / failed / cancelled")
    message = _p(str)
    elapsed_s = _p(float, "已用时间，秒")
    folder = _p(str, "导入目录，完成后才有")
    assets = _p(unreal.Array(str), "导入的资产对象路径，完成后才有")


@unreal.ustruct()
class ArtFlowJobSummary(unreal.StructBase):
    """orchestrator 里的一个任务。"""
    job_id = _p(str)
    kind = _p(str)
    status = _p(str)
    error = _p(str, "失败原因；没失败时为空")
    asset = _p(str)
    created_at = _p(str, "ISO 8601，UTC")
    imported = _p(bool, "UE 是否已回报导入")


@unreal.ustruct()
class ArtFlowTiming(unreal.StructBase):
    """一条步骤耗时记录。"""
    job_id = _p(str)
    asset = _p(str)
    step = _p(str, "ue_* 为 UE 侧步骤，其余为服务端步骤")
    duration_s = _p(float, "秒")
    ok = _p(bool)
    retries = _p(int)
    note = _p(str)


@unreal.ustruct()
class ArtFlowIssue(unreal.StructBase):
    """规范检查发现的一个问题。"""
    rule_id = _p(str)
    severity = _p(str)
    asset = _p(str)
    message = _p(str)
    fix_mode = _p(str, "undoable / irreversible / 空=不能自动修复")


@unreal.ustruct()
class ArtFlowValidationSummary(unreal.StructBase):
    """一次规范检查的结果。"""
    report_id = _p(str)
    asset_count = _p(int)
    folder_count = _p(int)
    errors = _p(int)
    warnings = _p(int)
    infos = _p(int)
    fixable = _p(int, "能自动修复的问题数")
    issues = _p(unreal.Array(ArtFlowIssue), "按严重度排序，最多 50 条；完整列表看报告文件")
    truncated = _p(bool, "issues 是否被截断")
    html_report = _p(str, "HTML 报告的磁盘路径")
    csv_report = _p(str)


# ------------------------------------------------------------------ 计划

@unreal.ustruct()
class ArtFlowParamChange(unreal.StructBase):
    """材质实例的一个参数修改。kind 决定读 scalar / vector / texture 哪个字段。"""
    name = _p(str, "参数名，大小写敏感")
    kind = _p(str, "scalar / vector / texture")
    scalar = _p(float)
    vector = _p(unreal.LinearColor, "0–1 为常规颜色，大于 1 用于 HDR / 自发光")
    texture = _p(str, "贴图对象路径")


@unreal.ustruct()
class ArtFlowPlanStep(unreal.StructBase):
    """计划里的一步。"""
    index = _p(int)
    target = _p(str)
    action = _p(str)
    mode = _p(str, "undoable=Ctrl+Z 可撤销；revertable=不进撤销栈但 revert_plan 能回滚；irreversible=无法回滚")


@unreal.ustruct()
class ArtFlowPlan(unreal.StructBase):
    """一个待确认的计划。"""
    plan_id = _p(str)
    title = _p(str)
    status = _p(str, "pending / executed / reverted / discarded / expired / failed")
    step_count = _p(int)
    affected = _p(int, "受影响的资产或 Actor 数")
    undoable_steps = _p(int)
    revertable_steps = _p(int)
    irreversible_steps = _p(int)
    steps = _p(unreal.Array(ArtFlowPlanStep), "最多列 100 步")
    notes = _p(unreal.Array(str), "给用户看的提醒：跳过了什么、有什么风险")
    expires_in_s = _p(int, "距离过期的秒数")


@unreal.ustruct()
class ArtFlowPlanResult(unreal.StructBase):
    """execute_plan / revert_plan 的结果。"""
    plan_id = _p(str)
    status = _p(str)
    applied = _p(int)
    failed = _p(int)
    skipped = _p(int)
    transaction = _p(str, "Ctrl+Z 能撤销的事务名；为空表示没有可撤销部分")
    non_transactional = _p(unreal.Array(str), "已修改但 Ctrl+Z 撤不回的对象")
    errors = _p(unreal.Array(str))
    message = _p(str)
