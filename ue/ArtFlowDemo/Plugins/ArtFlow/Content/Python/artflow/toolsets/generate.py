"""ArtFlow 生成请求工具：发起概念图 / 贴图 / 图生 3D / 特效任务。

这些工具只「发起」，立即返回 run_id，不在游戏线程上等待生成：
上传、轮询、下载在后台线程，导入在 slate tick 回到游戏线程（复用 artflow.generate 的 GenerationRun）。
LLM 用 ArtFlowJobTools.get_job_status(run_id) 查进度。生成的新资产不进撤销栈，删除整个 job 目录即可清理。
"""

from __future__ import annotations

import itertools

import unreal

import toolset_registry

from . import _common as C
from .types import ArtFlowRunInfo

# run_id -> GenerationRun。GenerationRun 自己的 RUNS 列表在结束时会移除，这里保留到编辑器关闭供查询
RUN_INDEX: dict[str, object] = {}
_counter = itertools.count(1)


def _register(run) -> str:
    rid = f"run_{next(_counter):03d}"
    RUN_INDEX[rid] = run
    run.run_id = rid
    return rid


def run_info(rid: str, run) -> ArtFlowRunInfo:
    info = ArtFlowRunInfo()
    info.run_id, info.kind = rid, run.kind
    info.job_id = run.job_id or ""
    info.state, info.message = run.state, run.message
    info.elapsed_s = round(run.elapsed_s, 1)
    res = run.import_result or {}
    info.folder = res.get("folder", "")
    info.assets = [str(a) for a in res.get("assets", [])]
    return info


def _service_or_raise() -> None:
    from .. import client
    try:
        client.get_json("/health", timeout=2.0)
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"orchestrator 不在线（{client.get_base_url()}）：{exc}。"
                           "请让用户运行 scripts/Run-ArtFlow.ps1 -Mode Run 后重试") from None


def _seed(seed: int) -> int | None:
    return None if seed < 0 else seed


@unreal.uclass()
class ArtFlowGenerateTools(unreal.ToolsetDefinition):
    """调用 ArtFlow 的本地 AI 生成服务（ComfyUI / Hunyuan3D / Blender），结果自动导入
    /Game/ArtFlow/Generated/<日期>/<job_id>/ 并写 prompt / seed 等 metadata。所有工具立即返回 run_id，
    生成在后台进行（概念图约 1 分钟，图生 3D 约 2–4 分钟，特效约 2 分钟），用 ArtFlowJobTools.get_job_status
    查进度。显存有限，一次只发起一个生成任务，等上一个 done 再发下一个。新资产不进撤销栈。"""

    @toolset_registry.tool_call
    @staticmethod
    def request_concept_art(prompt: str, style_ref: str | None = None, seed: int = -1) -> ArtFlowRunInfo:
        """对关卡里当前选中的静态网格 Actor 截深度 / 法线 / 线稿，用 SDXL + ControlNet 生成概念图贴图。
        需要先选中至少一个 StaticMeshActor（可先用 ArtFlowSceneTools.select_and_focus）。

        Args:
            prompt: 英文描述效果最好，例如 "weathered wooden treasure chest, painterly"。
            style_ref: 风格参考图名（orchestrator /refs 列表里的文件名）；空=不用。
            seed: 随机种子；-1=随机。
        """
        if not prompt.strip():
            raise ValueError("prompt 不能为空")
        from ..capture import scene_capture
        if not scene_capture.selected_mesh_actors():
            raise ValueError("关卡里没有选中静态网格 Actor，概念图需要它来截深度和线稿")
        _service_or_raise()
        from .. import generate
        run = generate.start_concept(prompt, style_ref=style_ref or None, seed=_seed(seed))
        return run_info(_register(run), run)

    @toolset_registry.tool_call
    @staticmethod
    def request_seamless_texture(prompt: str, asset_name: str, seed: int = -1,
                                 model: str | None = None) -> ArtFlowRunInfo:
        """生成一套无缝平铺贴图（BaseColor + 推导的 Normal / ORM），并按 M_ArtFlow_Prop 母版建材质实例。

        Args:
            prompt: 表面描述，例如 "mossy cobblestone"。
            asset_name: 资产基名（PascalCase），生成 T_<名>_D / _N / _ORM 和 MI_<名>。
            seed: 随机种子；-1=随机。
            model: 底模，决定画风：sdxl_base（中性）/ juggernaut（写实）/ dreamshaper（手绘风格化）；
                空=默认底模。指定后资产名会加上底模后缀。
        """
        if not prompt.strip() or not asset_name.strip():
            raise ValueError("prompt 和 asset_name 都不能为空")
        _service_or_raise()
        from .. import generate
        run = generate.start_texture(prompt, asset=asset_name, seed=_seed(seed), **({"model": model} if model else {}))
        return run_info(_register(run), run)

    @toolset_registry.tool_call
    @staticmethod
    def request_mesh_from_image(source: unreal.Texture2D | None = None, source_job_id: str | None = None,
                                asset_name: str | None = None, target_height_m: float = 1.0,
                                target_tris: int = 5000, multiview_texture: bool = True,
                                texture_style: str = "concept", texture_prompt: str | None = None) -> ArtFlowRunInfo:
        """图生 3D：概念图 → Hunyuan3D 出模 → Blender 减面、展 UV、UCX 碰撞、LOD → 导入为 SM_ 并建 MI，导入后自动规范检查。

        Args:
            source: 一张概念图贴图（P2 生成的或任意导入的贴图）；与 source_job_id 二选一。
            source_job_id: P2 概念图任务的 job_id（concept_ 开头）。
            asset_name: 资产基名；空=从贴图名推断。
            target_height_m: 模型最终高度，米。
            target_tris: LOD0 目标三角面数。
            multiview_texture: True=从模型截四个视角重画贴图，前后左右都有细节（多花一两分钟）；
                False=只把概念图投到正面，快，但侧面和背面是纯色。
            texture_style: 多角度贴图的风格参考。concept=跟随概念图，none=不用，或 refs 目录里的文件名。
            texture_prompt: 多角度贴图的画风补充，英文，例如 "anime cel shaded, bold ink outlines"；可空。
        """
        from .. import generate
        if source is not None:
            job = unreal.EditorAssetLibrary.get_metadata_tag(source, "ArtFlow.JobId") or ""
            if job.startswith("concept_"):
                kw = {"source_job": job}
            else:
                data = source.get_editor_property("asset_import_data")
                src = data.get_first_filename() if data else ""
                if not src:
                    raise ValueError(f"{source.get_name()} 不是 ArtFlow 概念图，也找不到导入源文件")
                kw = {"image_path": src}
            name = asset_name or source.get_name().removeprefix("T_").removesuffix("_D").removesuffix("_Concept")
        elif source_job_id:
            kw, name = {"source_job": source_job_id}, asset_name
        else:
            raise ValueError("source 和 source_job_id 至少给一个")
        if target_height_m <= 0 or target_tris < 100:
            raise ValueError("target_height_m > 0 且 target_tris ≥ 100")
        _service_or_raise()
        run = generate.start_mesh(asset=name or None, target_height_m=target_height_m, target_tris=target_tris,
                                  texture_mode="multiview" if multiview_texture else "single",
                                  texture_style=texture_style or "concept", texture_prompt=texture_prompt or "", **kw)
        return run_info(_register(run), run)

    @toolset_registry.tool_call
    @staticmethod
    def request_model_texture(prompt: str | None = None, source_job_id: str | None = None,
                              asset_name: str | None = None, texture_style: str | None = None,
                              seed: int = -1) -> ArtFlowRunInfo:
        """给关卡里当前选中的模型画一套合身的颜色贴图（四个视角重画后投影到它的 UV），建 MI 并直接贴到它身上。
        模型资产不变，只换关卡里这个物体的材质，用户可以 Ctrl+Z 换回。需要先选中一个 StaticMeshActor；
        模型的 UV 不能重叠或平铺，引擎自带的方块、圆柱不行。

        Args:
            prompt: 物体的英文描述，例如 "old wooden treasure chest"；给了 source_job_id 时可空。
            source_job_id: 概念图任务的 job_id（concept_ 开头），默认跟随它的配色。
            asset_name: 资产基名，生成 T_<名>_D 和 MI_<名>；空=用模型名。
            texture_style: 风格参考：concept=跟随概念图，none=不用，或 refs 目录里的文件名；空=自动。
            seed: 随机种子；-1=随机。
        """
        if not (prompt or "").strip() and not source_job_id:
            raise ValueError("prompt 和 source_job_id 至少给一个")
        from .. import generate, retexture
        try:
            retexture.selected_target()
        except RuntimeError as exc:
            raise ValueError(str(exc)) from None
        _service_or_raise()
        run = generate.start_retexture((prompt or "").strip(), source_job=source_job_id or None,
                                       asset=asset_name or None, seed=_seed(seed), texture_style=texture_style or None)
        return run_info(_register(run), run)

    @toolset_registry.tool_call
    @staticmethod
    def request_vfx_flipbook(preset: str, prompt: str | None = None, asset_name: str | None = None,
                             spawn_preview: bool = True,
                             preview_location: unreal.Vector | None = None) -> ArtFlowRunInfo:
        """生成特效序列帧 → 拼 Flipbook 图集 → SubUV 材质实例 → 复制 Niagara 模板改参数，可选在场景里摆预览 Actor。

        Args:
            preset: 特效类型，见 list_vfx_presets（例如 fire / smoke / magic_ring）。
            prompt: 一句补充描述，例如 "blue magic flames"；空=用预设默认描述。
            preview_location: 预览 Actor 位置，cm；空=视口前方。
        """
        presets = ArtFlowGenerateTools._presets()
        if presets and preset not in presets:
            raise ValueError(f"未知特效预设 {preset!r}，可用：{', '.join(presets)}")
        _service_or_raise()
        from .. import generate
        run = generate.start_vfx(preset, prompt or "", asset=asset_name or None, spawn_preview=spawn_preview,
                                 preview_location=preview_location)
        return run_info(_register(run), run)

    @toolset_registry.tool_call
    @staticmethod
    def list_vfx_presets() -> list[str]:
        """返回 request_vfx_flipbook 可用的特效预设名（例如火焰、魔法圈、烟雾）。用户描述的特效不确定该选哪个预设时先调它；只读，需要 orchestrator 在线。"""
        presets = ArtFlowGenerateTools._presets()
        if not presets:
            raise RuntimeError("拿不到预设列表：orchestrator 不在线？")
        return presets

    @staticmethod
    def _presets() -> list[str]:
        from .. import client
        try:
            body = client.get_json("/vfx/presets", timeout=2.0)
        except Exception:  # noqa: BLE001
            return []
        if isinstance(body, dict):
            body = body.get("presets", body)
        return sorted(body.keys() if isinstance(body, dict) else [str(p) for p in body])
