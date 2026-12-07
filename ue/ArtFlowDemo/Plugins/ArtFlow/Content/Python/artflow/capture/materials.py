"""截图用后处理材质 M_ArtFlow_CapturePass（插件内容 /ArtFlow/Capture/）。

一个材质、三种模式（标量参数 Mode）：
    0 深度  近白远黑，按物体包围盒的 NearDist / FarDist 归一化（ControlNet depth 约定）
    1 法线  视图空间法线，R=右 G=上 B=朝向相机（ControlNet normal 约定）
    2 线稿  深度不连续（轮廓）+ 法线夹角突变（折边），白线黑底（ControlNet lineart / canny 约定）
背景（没有物体的像素）一律输出黑色。

材质放在「色调映射之后」（BL_SCENE_COLOR_AFTER_TONEMAPPING），输出值就是最终像素值，
渲染目标用线性 RGBA8，导出的 PNG 不会再被 gamma 改动。

为什么用 Custom HLSL：线稿需要对邻域像素做 Sobel 式的比较，用节点连太繁琐，HLSL 十几行就清楚；
同时放一个 SceneTexture 节点接到 Custom 的输入上，确保材质声明了对场景纹理的依赖，
SceneTextureLookup 才能在 Custom 节点里编译通过。
"""

from __future__ import annotations

import unreal

CAPTURE_DIR = "/ArtFlow/Capture"
CAPTURE_MATERIAL = f"{CAPTURE_DIR}/M_ArtFlow_CapturePass"
MATERIAL_VERSION = 1   # 改了 HLSL 就加一，ensure_capture_material 会重建

MODE_DEPTH, MODE_NORMAL, MODE_LINEART = 0.0, 1.0, 2.0

MEL = unreal.MaterialEditingLibrary

# PPI 编号：SceneDepth=1，WorldNormal=8（SceneTextureLookup 的第二个参数）
HLSL = r"""
float2 uv = GetDefaultSceneTextureUV(Parameters, 1);
float2 px = View.BufferSizeAndInvSize.zw * LineWidth;
float bg = FarDist * 4.0;
float d = SceneTextureLookup(uv, 1, false).r;
float onObj = d < bg ? 1.0 : 0.0;
float3 n = SceneTextureLookup(uv, 8, false).rgb;
n = n / max(length(n), 1e-4);

if (Mode < 0.5)
{
    float v = onObj * (1.0 - saturate((d - NearDist) / max(FarDist - NearDist, 1.0)));
    return float3(v, v, v);
}
if (Mode < 1.5)
{
    float3 vn = mul(n, (float3x3)View.TranslatedWorldToView);
    float3 c = float3(vn.x * 0.5 + 0.5, vn.y * 0.5 + 0.5, -vn.z * 0.5 + 0.5);
    return c * onObj;
}

float edge = 0.0;
float2 offs[8] = { float2(1, 0), float2(-1, 0), float2(0, 1), float2(0, -1),
                   float2(1, 1), float2(-1, -1), float2(1, -1), float2(-1, 1) };
for (int i = 0; i < 8; i++)
{
    float2 u = uv + offs[i] * px;
    float dd = SceneTextureLookup(u, 1, false).r;
    float onN = dd < bg ? 1.0 : 0.0;
    // 轮廓：一边是物体一边是背景
    edge = max(edge, abs(onObj - onN));
    if (onObj * onN > 0.5)
    {
        // 自遮挡轮廓：相对深度跳变
        edge = max(edge, step(DepthThreshold, abs(dd - d) / max(d, 1.0)));
        // 折边：法线夹角
        float3 nn = SceneTextureLookup(u, 8, false).rgb;
        nn = nn / max(length(nn), 1e-4);
        edge = max(edge, step(NormalThreshold, 1.0 - dot(n, nn)));
    }
}
return float3(edge, edge, edge);
"""

SCALARS = {
    "Mode": 0.0, "NearDist": 100.0, "FarDist": 1000.0,
    "LineWidth": 1.0, "DepthThreshold": 0.02, "NormalThreshold": 0.25,
}


def _add(mat, cls, x, y, **props):
    expr = MEL.create_material_expression(mat, cls, x, y)
    for k, v in props.items():
        expr.set_editor_property(k, v)
    return expr


def build(mat: unreal.Material) -> None:
    mat.set_editor_property("material_domain", unreal.MaterialDomain.MD_POST_PROCESS)
    mat.set_editor_property("blendable_location", unreal.BlendableLocation.BL_SCENE_COLOR_AFTER_TONEMAPPING)

    custom = _add(mat, unreal.MaterialExpressionCustom, -300, 0, code=HLSL.strip(),
                  output_type=unreal.CustomMaterialOutputType.CMOT_FLOAT3,
                  description="ArtFlowCapturePass")
    names = list(SCALARS) + ["SceneTex"]
    inputs = []
    for n in names:
        ci = unreal.CustomInput()   # 这个结构体在 Python 里不接受关键字构造
        ci.set_editor_property("input_name", n)
        inputs.append(ci)
    custom.set_editor_property("inputs", inputs)

    y = -400
    for name, default in SCALARS.items():
        p = _add(mat, unreal.MaterialExpressionScalarParameter, -700, y, parameter_name=name,
                 default_value=default)
        if not MEL.connect_material_expressions(p, "", custom, name):
            raise RuntimeError(f"连线失败：{name} -> Custom")
        y += 110
    scene = _add(mat, unreal.MaterialExpressionSceneTexture, -700, y,
                 scene_texture_id=unreal.SceneTextureId.PPI_SCENE_DEPTH)
    if not MEL.connect_material_expressions(scene, "Color", custom, "SceneTex"):
        raise RuntimeError("连线失败：SceneTexture -> Custom")
    if not MEL.connect_material_property(custom, "", unreal.MaterialProperty.MP_EMISSIVE_COLOR):
        raise RuntimeError("连线失败：Custom -> EmissiveColor")
    MEL.recompile_material(mat)


def ensure_capture_material() -> unreal.Material:
    """材质不存在或版本过旧就（重）建并保存；返回材质。"""
    eal = unreal.EditorAssetLibrary
    if eal.does_asset_exist(CAPTURE_MATERIAL):
        mat = unreal.load_asset(CAPTURE_MATERIAL)
        if eal.get_metadata_tag(mat, "ArtFlow.CapturePassVersion") == str(MATERIAL_VERSION):
            return mat
        MEL.delete_all_material_expressions(mat)
    else:
        folder, name = CAPTURE_MATERIAL.rsplit("/", 1)
        mat = unreal.AssetToolsHelpers.get_asset_tools().create_asset(
            name, folder, unreal.Material, unreal.MaterialFactoryNew())
        if mat is None:
            raise RuntimeError(f"创建材质失败：{CAPTURE_MATERIAL}")
    build(mat)
    eal.set_metadata_tag(mat, "ArtFlow.CapturePassVersion", str(MATERIAL_VERSION))
    eal.save_loaded_asset(mat, only_if_is_dirty=False)
    unreal.log(f"[ArtFlow] 已创建截图材质 {CAPTURE_MATERIAL}（v{MATERIAL_VERSION}）")
    return mat
