"""P2 工作流：请求参数模型 + 把参数填进 API 格式工作流模板。

模板在 services/comfyui/workflows/*.json（容器内挂载为 /workflows），节点 id 与这里的常量对应。
改模板节点 id 时要同步改这里，tests/test_p2.py 会校验两边是否一致。
"""

from __future__ import annotations

import copy
import json
import re
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, field_validator

from . import texture_models
from .config import Settings

# 档位 IMAGE_MODEL_FAMILY → 工作流文件。Flux 版本尚未实现（需要 16GB 机器实测），先回退 SDXL。
WORKFLOWS = {
    "sdxl": {"concept": "concept_sdxl.json", "texture": "texture_sdxl.json",
             "concept_txt": "concept_txt_sdxl.json"},
}
FALLBACK_FAMILY = "sdxl"

_NAME_RE = re.compile(r"[^A-Za-z0-9_]")


def sanitize_asset_name(name: str) -> str:
    """资产名只保留字母数字下划线（与 P1 的 NAME-003 规则一致），去掉已有前缀 / 后缀交给 UE 侧命名。"""
    clean = _NAME_RE.sub("_", name.strip()).strip("_")
    clean = re.sub(r"_+", "_", clean)
    return clean[:40] or "Asset"


class ConceptParams(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000)
    negative: str = "blurry, low quality, watermark, text, signature, cropped, multiple objects"
    asset: str = "Prop"
    seed: int | None = None
    # 风格参考：None = 自动（refs 目录第一张，没有就用占位图）；"none" = 不用 IPAdapter；其他 = refs 里的文件名
    style_ref: str | None = None
    style_weight: float = Field(0.6, ge=0.0, le=2.0)
    depth_strength: float = Field(0.7, ge=0.0, le=2.0)
    lineart_strength: float = Field(0.5, ge=0.0, le=2.0)
    normal_strength: float = Field(0.0, ge=0.0, le=2.0)   # >0 时额外接一路法线 ControlNet
    width: int | None = Field(None, ge=512, le=2048)
    height: int | None = Field(None, ge=512, le=2048)
    steps: int | None = Field(None, ge=1, le=80)
    cfg: float = Field(6.0, ge=1.0, le=15.0)

    @field_validator("asset")
    @classmethod
    def _asset(cls, v: str) -> str:
        return sanitize_asset_name(v)


class TextureParams(BaseModel):
    prompt: str = Field(min_length=1, max_length=2000)
    negative: str = "perspective, shadows, vignette, border, frame, text, watermark, objects, blurry"
    asset: str = "Surface"
    seed: int | None = None
    width: int | None = Field(None, ge=512, le=2048)
    height: int | None = Field(None, ge=512, le=2048)
    # 底模：texture_models.yaml 里的 key；None = 档位默认底模
    model: str | None = None
    steps: int | None = Field(None, ge=1, le=80)              # None = 用该模型的推荐值
    cfg: float | None = Field(None, ge=1.0, le=15.0)          # None = 用该模型的推荐值
    compare_id: str | None = None                             # 多模型对比时由 /texture/compare 填
    normal_strength: float = Field(2.0, ge=0.0, le=10.0)
    roughness_base: float = Field(0.7, ge=0.0, le=1.0)
    # 自动在 prompt 前加「seamless tileable texture, top-down」等约束
    add_texture_hint: bool = True

    @field_validator("asset")
    @classmethod
    def _asset(cls, v: str) -> str:
        return sanitize_asset_name(v)


class RetextureParams(BaseModel):
    """给已有模型画多角度贴图：模型由客户端上传（FBX），不出模、不减面、不改 UV。
    字段名和 MeshParams 的贴图部分一致，共用 runner._multiview_basecolor。"""
    asset: str = "Prop"
    prompt: str = Field("", max_length=2000)
    source_job: str | None = None               # 概念图任务；也可以直接上传 image；都没有就只按描述画
    seed: int | None = None
    texture_size: int = Field(2048, ge=256, le=4096)
    texture_prompt: str = Field("", max_length=500)
    texture_style: str = "concept"
    texture_style_weight: float = Field(0.5, ge=0.0, le=2.0)

    @field_validator("asset")
    @classmethod
    def _asset(cls, v: str) -> str:
        return sanitize_asset_name(v)

    @field_validator("texture_size")
    @classmethod
    def _pow2(cls, v: int) -> int:
        if v & (v - 1):
            raise ValueError("texture_size 必须是 2 的幂")
        return v


class MeshParams(BaseModel):
    """P3 图生 3D 参数。概念图二选一：上传图片，或 source_job 引用一个已完成的 P2 概念图任务。"""
    asset: str = "Prop"
    prompt: str = Field("", max_length=2000)    # 只用于记录（metadata），不参与生成
    source_job: str | None = None
    seed: int | None = None
    # meshgen（Hunyuan3D）
    steps: int = Field(5, ge=1, le=100)
    guidance_scale: float = Field(5.0, ge=0.0, le=20.0)
    octree_resolution: int = Field(256, ge=128, le=512)
    num_chunks: int = Field(8000, ge=1000, le=200000)
    bg_mode: str = Field("auto", pattern="^(auto|alpha|flood|rembg|none)$")
    # blender
    target_tris: int = Field(5000, ge=100, le=200000)
    target_height_m: float = Field(1.0, gt=0.01, le=100.0)
    lods: list[float] = Field(default_factory=lambda: [0.5, 0.25], max_length=6)
    collision: str = Field("convex", pattern="^(box|convex|decomp|none)$")
    max_hulls: int = Field(8, ge=1, le=64)
    texture_size: int = Field(1024, ge=256, le=4096)
    bake_samples: int = Field(16, ge=1, le=256)
    # ORM 的 G / B 通道常量（形体模型不出粗糙度 / 金属度）
    roughness: float = Field(0.6, ge=0.0, le=1.0)
    metallic: float = Field(0.0, ge=0.0, le=1.0)
    # BaseColor 来源：single = 概念图正面投影（快，侧面和背面是纯色）；
    # multiview = 从模型截四个视角，用 ComfyUI 重画后投回去（多一次 SDXL 采样，见 multiview.py）
    texture_mode: str = Field("single", pattern="^(single|multiview)$")
    texture_prompt: str = Field("", max_length=500)   # 只给多角度贴图用的画风 / 材质补充
    # 多角度贴图的风格参考："concept" = 用这次的概念图，保持原来的配色；"none" = 不用；其他 = refs 目录里的文件
    texture_style: str = "concept"
    texture_style_weight: float = Field(0.5, ge=0.0, le=2.0)

    @field_validator("asset")
    @classmethod
    def _asset(cls, v: str) -> str:
        return sanitize_asset_name(v)

    @field_validator("lods")
    @classmethod
    def _lods(cls, v: list[float]) -> list[float]:
        if any(not 0.0 < r < 1.0 for r in v) or v != sorted(v, reverse=True):
            raise ValueError("lods 必须是 (0,1) 之间、从大到小的比例，例如 [0.5, 0.25]")
        return v

    @field_validator("texture_size")
    @classmethod
    def _pow2(cls, v: int) -> int:
        if v & (v - 1):
            raise ValueError("texture_size 必须是 2 的幂（P1 规则 TEX-001）")
        return v


TEXTURE_HINT = "seamless tileable texture, top-down orthographic view, flat even lighting, "


def resolve_workflow(settings: Settings, kind: str) -> tuple[str, str | None]:
    """返回 (工作流文件名, 回退说明)。"""
    family = settings.image_family
    if family in WORKFLOWS:
        return WORKFLOWS[family][kind], None
    note = f"档位要求 {family}，该工作流尚未实现，回退 {FALLBACK_FAMILY}"
    return WORKFLOWS[FALLBACK_FAMILY][kind], note


def load_template(settings: Settings, filename: str) -> dict[str, Any]:
    return json.loads((Path(settings.workflows_dir) / filename).read_text("utf-8"))


def _strip_meta(wf: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in wf.items() if not k.startswith("_")}


# ---------------------------------------------------------------- concept_sdxl.json
C_CKPT, C_POS, C_NEG = "1", "2", "3"
C_DEPTH_IMG, C_LINE_IMG, C_STYLE_IMG = "10", "11", "12"
C_CN_LOADER, C_CN_DEPTH, C_CN_LINE, C_APPLY_DEPTH, C_APPLY_LINE = "20", "21", "22", "23", "24"
C_IPA_LOADER, C_CLIPV, C_IPA = "30", "31", "32"
C_LATENT, C_SAMPLER, C_SAVE = "40", "41", "43"
# 动态追加的法线 ControlNet 节点
C_NORMAL_IMG, C_CN_NORMAL, C_APPLY_NORMAL = "50", "51", "52"


def build_concept(template: dict[str, Any], settings: Settings, p: ConceptParams, seed: int,
                  images: dict[str, str], style_image: str | None, job_id: str) -> dict[str, Any]:
    """images: {"depth": 上传后的 ComfyUI 路径, "lineart": ..., "normal": ...（可选）}。
    style_image 为 None 时去掉 IPAdapter 分支，KSampler 直接接 checkpoint。"""
    wf = _strip_meta(copy.deepcopy(template))
    wf[C_CKPT]["inputs"]["ckpt_name"] = settings.image_ckpt
    wf[C_POS]["inputs"]["text"] = p.prompt
    wf[C_NEG]["inputs"]["text"] = p.negative
    wf[C_DEPTH_IMG]["inputs"]["image"] = images["depth"]
    wf[C_LINE_IMG]["inputs"]["image"] = images["lineart"]
    wf[C_CN_LOADER]["inputs"]["control_net_name"] = settings.controlnet_file
    wf[C_APPLY_DEPTH]["inputs"]["strength"] = p.depth_strength
    wf[C_APPLY_LINE]["inputs"]["strength"] = p.lineart_strength
    wf[C_LATENT]["inputs"].update(width=p.width or settings.gen_width,
                                  height=p.height or settings.gen_height)
    wf[C_SAMPLER]["inputs"].update(seed=seed, steps=p.steps or settings.gen_steps, cfg=p.cfg)
    wf[C_SAVE]["inputs"]["filename_prefix"] = f"artflow/{job_id}/concept"

    if style_image:
        wf[C_STYLE_IMG]["inputs"]["image"] = style_image
        wf[C_IPA_LOADER]["inputs"]["ipadapter_file"] = settings.ipadapter_file
        wf[C_CLIPV]["inputs"]["clip_name"] = settings.clip_vision_file
        wf[C_IPA]["inputs"]["weight"] = p.style_weight
    else:
        for nid in (C_STYLE_IMG, C_IPA_LOADER, C_CLIPV, C_IPA):
            wf.pop(nid)
        wf[C_SAMPLER]["inputs"]["model"] = [C_CKPT, 0]

    if p.normal_strength > 0 and images.get("normal"):
        wf[C_NORMAL_IMG] = {"class_type": "LoadImage", "inputs": {"image": images["normal"]}}
        wf[C_CN_NORMAL] = {"class_type": "SetUnionControlNetType",
                           "inputs": {"control_net": [C_CN_LOADER, 0], "type": "normal"}}
        wf[C_APPLY_NORMAL] = {"class_type": "ControlNetApplyAdvanced", "inputs": {
            "positive": [C_APPLY_LINE, 0], "negative": [C_APPLY_LINE, 1],
            "control_net": [C_CN_NORMAL, 0], "image": [C_NORMAL_IMG, 0],
            "strength": p.normal_strength, "start_percent": 0.0, "end_percent": 0.6,
            "vae": [C_CKPT, 2]}}
        wf[C_SAMPLER]["inputs"]["positive"] = [C_APPLY_NORMAL, 0]
        wf[C_SAMPLER]["inputs"]["negative"] = [C_APPLY_NORMAL, 1]
    return wf


# ---------------------------------------------------------------- texture_sdxl.json
T_CKPT, T_POS, T_NEG, T_LATENT, T_SAMPLER, T_SAVE = "1", "2", "3", "7", "8", "10"


def texture_steps(settings: Settings, p: TextureParams, model: texture_models.TextureModel) -> int:
    """显式指定 > 选了模型时用模型推荐值 > 档位的 GEN_STEPS（没选模型时保持原行为）。"""
    return p.steps or (model.steps if p.model else settings.gen_steps)


def build_texture(template: dict[str, Any], settings: Settings, p: TextureParams, seed: int,
                  job_id: str) -> dict[str, Any]:
    model = texture_models.resolve(settings, p.model)
    wf = _strip_meta(copy.deepcopy(template))
    wf[T_CKPT]["inputs"]["ckpt_name"] = model.ckpt
    wf[T_POS]["inputs"]["text"] = ((TEXTURE_HINT if p.add_texture_hint else "") + p.prompt
                                   + (f", {model.style_prompt}" if model.style_prompt else ""))
    wf[T_NEG]["inputs"]["text"] = p.negative
    wf[T_LATENT]["inputs"].update(width=p.width or settings.gen_width,
                                  height=p.height or settings.gen_height)
    wf[T_SAMPLER]["inputs"].update(seed=seed, steps=texture_steps(settings, p, model),
                                   cfg=p.cfg if p.cfg is not None else model.cfg,
                                   sampler_name=model.sampler, scheduler=model.scheduler)
    wf[T_SAVE]["inputs"]["filename_prefix"] = f"artflow/{job_id}/texture"
    return wf


# ---------------------------------------------------------------- P6 纯文本概念图（concept_txt_sdxl.json）
X_CKPT, X_POS, X_NEG, X_STYLE_IMG = "1", "2", "3", "12"
X_IPA_LOADER, X_CLIPV, X_IPA, X_LATENT, X_SAMPLER, X_SAVE = "30", "31", "32", "40", "41", "43"

# 批量出的是「道具概念图」，后面要能直接喂给 P3 图生 3D：单个物体、居中、完整、纯色背景
PROP_HINT = ("game prop concept art, single isolated object, centered, full object in frame, "
             "front view, straight-on orthographic, eye level, plain light grey background, soft studio lighting, ")
PROP_NEGATIVE = ("blurry, low quality, watermark, text, signature, cropped, cut off, multiple objects, "
                 "scene, room, environment, people, hands, busy background, "
                 # 图生 3D 之后要把概念图正面平行投影到模型上，斜视角会让颜色错位（mesh_pipeline.md 第 5 节）
                 "three-quarter view, angled view, isometric, top-down view")


class ConceptTxtParams(BaseModel):
    """P6 批量出图里的一张图。没有 UE 截图，只靠文字（+ 可选风格参考）。"""
    prompt: str = Field(min_length=1, max_length=2000)
    negative: str = PROP_NEGATIVE
    asset: str = "Prop"
    seed: int | None = None
    style_ref: str | None = None          # 同 ConceptParams：None = 自动，"none" = 不用
    style_weight: float = Field(0.5, ge=0.0, le=2.0)
    width: int | None = Field(None, ge=512, le=2048)
    height: int | None = Field(None, ge=512, le=2048)
    steps: int | None = Field(None, ge=1, le=80)
    cfg: float = Field(6.5, ge=1.0, le=15.0)
    add_prop_hint: bool = True
    # 批次信息：只用于记录和 metadata
    batch_id: str = ""
    item_index: int = 0
    variant: int = 0
    item_name: str = ""
    note_zh: str = ""

    @field_validator("asset")
    @classmethod
    def _asset(cls, v: str) -> str:
        return sanitize_asset_name(v)

    def full_prompt(self) -> str:
        return (PROP_HINT if self.add_prop_hint else "") + self.prompt


def build_concept_txt(template: dict[str, Any], settings: Settings, p: ConceptTxtParams, seed: int,
                      style_image: str | None, job_id: str) -> dict[str, Any]:
    wf = _strip_meta(copy.deepcopy(template))
    wf[X_CKPT]["inputs"]["ckpt_name"] = settings.image_ckpt
    wf[X_POS]["inputs"]["text"] = p.full_prompt()
    wf[X_NEG]["inputs"]["text"] = p.negative
    wf[X_LATENT]["inputs"].update(width=p.width or settings.gen_width,
                                  height=p.height or settings.gen_height)
    wf[X_SAMPLER]["inputs"].update(seed=seed, steps=p.steps or settings.gen_steps, cfg=p.cfg)
    wf[X_SAVE]["inputs"]["filename_prefix"] = f"artflow/{job_id}/concept"
    if style_image:
        wf[X_STYLE_IMG]["inputs"]["image"] = style_image
        wf[X_IPA_LOADER]["inputs"]["ipadapter_file"] = settings.ipadapter_file
        wf[X_CLIPV]["inputs"]["clip_name"] = settings.clip_vision_file
        wf[X_IPA]["inputs"]["weight"] = p.style_weight
    else:
        for nid in (X_STYLE_IMG, X_IPA_LOADER, X_CLIPV, X_IPA):
            wf.pop(nid)
        wf[X_SAMPLER]["inputs"]["model"] = [X_CKPT, 0]
    return wf


# ---------------------------------------------------------------- P4 特效序列帧（vfx_frames_sdxl.json）
VFX_WORKFLOW = "vfx_frames_sdxl.json"
V_CKPT, V_POS, V_NEG, V_DRIVE_IMG, V_SPLIT = "1", "2", "3", "10", "11"
V_CN_LOADER, V_CN_TYPE, V_CN_APPLY, V_SAMPLER, V_SAVE = "20", "21", "23", "41", "43"

# 预设：驱动帧形状 + 提示词约束 + 图集 / 材质的默认设置。参数来自 P4 小实验（docs/vfx_flipbook.md 第 2 节）
VFX_PRESETS: dict[str, dict[str, Any]] = {
    "fire": {
        "asset": "Fire",
        "prompt": "flames, burning fire, licking tongues of flame, bright orange and yellow fire, glowing hot core",
        "blend": "additive", "color": "premultiplied", "fps": 24.0, "temporal_smooth": 0.0,
    },
    "smoke": {
        "asset": "Smoke",
        "prompt": "soft grey smoke plume, volumetric billowing smoke, wispy edges",
        "blend": "translucent", "color": "straight", "fps": 16.0, "temporal_smooth": 0.15,
    },
    "magic_ring": {
        "asset": "MagicRing",
        "prompt": "glowing blue magic circle ring, arcane energy, glowing runes",
        "blend": "additive", "color": "premultiplied", "fps": 20.0, "temporal_smooth": 0.0,
    },
}
VFX_STYLE_SUFFIX = ", hand painted vfx texture, isolated on pure black background"
VFX_NEGATIVE = ("lantern, cup, pot, vase, torch, object, ground, floor, scene, landscape, text, "
                "watermark, frame, border, people")


class VfxParams(BaseModel):
    """P4 特效序列帧。prompt 是「一句描述」，会接在预设的基础描述后面；为空时只用预设描述。"""
    preset: str = Field("fire", pattern="^(fire|smoke|magic_ring)$")
    prompt: str = Field("", max_length=1000)
    negative: str = VFX_NEGATIVE
    asset: str = ""                       # 空 = 用预设名（Fire / Smoke / MagicRing）
    seed: int | None = None               # 扩散采样种子：所有帧共用
    drive_seed: int = Field(7, ge=0)      # 驱动帧噪声种子：换一个就是另一段运动
    frames: int = Field(16, ge=4, le=64)
    frame_size: int = Field(512, ge=256, le=1024)
    chunk: int = Field(4, ge=1, le=16)    # 每次提交给 ComfyUI 的帧数；8GB 卡上 4 最快（实测 8 会换页变慢）
    steps: int = Field(20, ge=4, le=60)
    cfg: float = Field(6.0, ge=1.0, le=15.0)
    denoise: float = Field(0.42, ge=0.1, le=1.0)
    control_strength: float = Field(0.6, ge=0.0, le=2.0)
    # 图集
    cell: int = Field(256, ge=64, le=1024)
    padding: int = Field(4, ge=0, le=32)
    max_atlas: int = Field(1024, ge=256, le=4096)   # P1：VFX 目录的贴图上限 1024
    fps: float | None = Field(None, gt=0, le=120)
    temporal_smooth: float | None = Field(None, ge=0.0, le=0.33)
    alpha: str = Field("luma", pattern="^(luma|key|none)$")
    color: str | None = Field(None, pattern="^(premultiplied|straight)$")
    blend: str | None = Field(None, pattern="^(additive|translucent)$")
    mask_with_drive: bool = True          # 用驱动帧的形状遮罩压黑背景里多出来的东西

    @field_validator("asset")
    @classmethod
    def _asset(cls, v: str) -> str:
        return sanitize_asset_name(v) if v.strip() else ""

    @field_validator("frame_size", "cell", "max_atlas")
    @classmethod
    def _pow2(cls, v: int) -> int:
        if v & (v - 1):
            raise ValueError("必须是 2 的幂")
        return v

    def resolved(self) -> "VfxParams":
        """把 None / 空值按预设补齐，返回新对象（写进任务参数，记录真实用到的值）。"""
        pre = VFX_PRESETS[self.preset]
        return self.model_copy(update={
            "asset": self.asset or pre["asset"],
            "fps": self.fps if self.fps is not None else pre["fps"],
            "temporal_smooth": (self.temporal_smooth if self.temporal_smooth is not None
                                else pre["temporal_smooth"]),
            "color": self.color or pre["color"],
            "blend": self.blend or pre["blend"],
        })

    def full_prompt(self) -> str:
        base = VFX_PRESETS[self.preset]["prompt"]
        extra = self.prompt.strip()
        return (f"{extra}, {base}" if extra else base) + VFX_STYLE_SUFFIX


def build_vfx_frames(template: dict[str, Any], settings: Settings, p: VfxParams, seed: int,
                     drive_image: str, grid_cols: int, grid_rows: int, start: int, count: int,
                     job_id: str) -> dict[str, Any]:
    """一个分块的工作流：从驱动网格图里取 [start, start+count) 帧做图生图。"""
    wf = _strip_meta(copy.deepcopy(template))
    wf[V_CKPT]["inputs"]["ckpt_name"] = settings.image_ckpt
    wf[V_POS]["inputs"]["text"] = p.full_prompt()
    wf[V_NEG]["inputs"]["text"] = p.negative
    wf[V_DRIVE_IMG]["inputs"]["image"] = drive_image
    wf[V_SPLIT]["inputs"].update(rows=grid_rows, cols=grid_cols, start=start, count=count)
    wf[V_CN_LOADER]["inputs"]["control_net_name"] = settings.controlnet_file
    wf[V_CN_APPLY]["inputs"]["strength"] = p.control_strength
    wf[V_SAMPLER]["inputs"].update(seed=seed, steps=p.steps, cfg=p.cfg, denoise=p.denoise)
    wf[V_SAVE]["inputs"]["filename_prefix"] = f"artflow/{job_id}/f{start:03d}"
    if p.control_strength <= 0:
        for nid in (V_CN_LOADER, V_CN_TYPE, V_CN_APPLY):
            wf.pop(nid)
        wf[V_SAMPLER]["inputs"]["positive"] = [V_POS, 0]
        wf[V_SAMPLER]["inputs"]["negative"] = [V_NEG, 0]
    return wf


def required_models(wf: dict[str, Any]) -> list[tuple[str, str, str]]:
    """从工作流里找出要用到的模型文件：[(节点类, 输入名, 文件名)]，提交前逐个检查是否已下载。"""
    keys = {"CheckpointLoaderSimple": "ckpt_name", "ControlNetLoader": "control_net_name",
            "IPAdapterModelLoader": "ipadapter_file", "CLIPVisionLoader": "clip_name"}
    out = []
    for node in wf.values():
        key = keys.get(node["class_type"])
        if key:
            out.append((node["class_type"], key, node["inputs"][key]))
    return out
