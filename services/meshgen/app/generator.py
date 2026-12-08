"""图生 3D 后端。

hunyuan3d-2mini-turbo  真实后端（腾讯 Hunyuan3D-2mini，步数蒸馏 turbo 版 + FlashVDM 解码）
fake                   测试后端：不加载模型，按图片前景的宽高比出一个圆角盒子。
                       只用于没有 GPU 的单元测试 / CI，health 里会明确标出来，不能拿来冒充生成结果。

为什么选 2mini-turbo（依据见 docs/meshgen.md）：
- 0.6B DiT + DINOv2-giant，fp16 权重约 4 GB；配合 offload.py 的显存轮换，8 GB 卡开着 UE 也能跑；
- turbo 版 5 步采样，FlashVDM 把体素解码从十几秒降到 1–2 秒；
- 2.0 / 2.1 全尺寸版形体效果更好，但显存 ≥ 10 GB；高配服务器可以改 MESHGEN_MODEL_REPO / SUBFOLDER。
"""

from __future__ import annotations

import gc
import logging
import os
import time
from dataclasses import dataclass, field
from typing import Any, Callable

import numpy as np
import trimesh
from PIL import Image

log = logging.getLogger("meshgen.generator")


@dataclass
class GenParams:
    seed: int = 1234
    steps: int = 5                    # turbo 版推荐 5 步；非 turbo 版 30–50
    guidance_scale: float = 5.0
    octree_resolution: int = 256      # 体素分辨率：256 够道具用，384 细节更多、显存和耗时都更高
    num_chunks: int = 8000            # 解码分块：越小显存越省、越慢
    max_faces: int = 200_000          # 生成后先粗减到这个面数（精减在 Blender 里做）
    remove_floaters: bool = True


@dataclass
class GenResult:
    mesh: trimesh.Trimesh
    stats: dict[str, Any] = field(default_factory=dict)


class CancelledError(Exception):
    pass


def _cuda_mem() -> dict[str, int]:
    import torch
    if not torch.cuda.is_available():
        return {}
    free, total = torch.cuda.mem_get_info()
    return {"device_total_mb": total // 2**20, "device_used_mb": (total - free) // 2**20}


class Hunyuan3DGenerator:
    def __init__(self, repo: str, subfolder: str, offload: str, flashvdm: bool) -> None:
        self.repo, self.subfolder, self.flashvdm = repo, subfolder, flashvdm
        self.offload_cfg = offload
        self.pipeline = None
        self.slot = None
        self.offload = None   # 解析后的实际模式：none | module

    @property
    def name(self) -> str:
        return f"{self.repo.split('/')[-1].lower()}:{self.subfolder}"

    def _resolve_offload(self) -> str:
        import torch
        if self.offload_cfg in ("none", "module"):
            return self.offload_cfg
        total = torch.cuda.get_device_properties(0).total_memory / 2**30
        return "module" if total < 12 else "none"

    def load(self) -> float:
        if self.pipeline is not None:
            return 0.0
        import torch
        from hy3dgen.shapegen import Hunyuan3DDiTFlowMatchingPipeline

        from .offload import enable_module_offload

        t0 = time.perf_counter()
        self.offload = self._resolve_offload()
        device = "cpu" if self.offload == "module" else "cuda"
        pipe = Hunyuan3DDiTFlowMatchingPipeline.from_pretrained(
            self.repo, subfolder=self.subfolder, use_safetensors=True, device=device,
            dtype=torch.float16)
        if self.flashvdm:
            # mc_algo='mc'：skimage 的 marching cubes，CPU 上跑，不需要编译 diso
            pipe.enable_flashvdm(mc_algo="mc")
        if self.offload == "module":
            self.slot = enable_module_offload(pipe)
        self.pipeline = pipe
        dt = time.perf_counter() - t0
        log.info("[ArtFlow] 模型加载完成 %s offload=%s 用时 %.1fs", self.name, self.offload, dt)
        return dt

    def unload(self) -> None:
        if self.pipeline is None:
            return
        import torch
        if self.slot:
            self.slot.release()
        self.pipeline = None
        self.slot = None
        gc.collect()
        torch.cuda.empty_cache()
        log.info("[ArtFlow] 模型已卸载，显存已释放")

    def generate(self, rgba: Image.Image, p: GenParams,
                 should_cancel: Callable[[], bool] = lambda: False) -> GenResult:
        import torch
        from hy3dgen.shapegen import DegenerateFaceRemover, FaceReducer, FloaterRemover

        stats: dict[str, Any] = {"backend": self.name, "mem_before": _cuda_mem()}
        stats["load_s"] = round(self.load(), 2)
        stats["offload"] = self.offload
        torch.cuda.reset_peak_memory_stats()

        def callback(step, _t, _out):
            if should_cancel():
                raise CancelledError()

        t0 = time.perf_counter()
        with torch.inference_mode():
            mesh = self.pipeline(
                image=rgba, num_inference_steps=p.steps, guidance_scale=p.guidance_scale,
                generator=torch.Generator().manual_seed(p.seed), octree_resolution=p.octree_resolution,
                num_chunks=p.num_chunks, output_type="trimesh", callback=callback, callback_steps=1,
                enable_pbar=False)[0]
        torch.cuda.synchronize()
        stats["generate_s"] = round(time.perf_counter() - t0, 2)
        stats["peak_allocated_mb"] = torch.cuda.max_memory_allocated() // 2**20
        stats["peak_reserved_mb"] = torch.cuda.max_memory_reserved() // 2**20
        stats["mem_after"] = _cuda_mem()
        if self.slot:
            stats["offload_moves"] = self.slot.moves

        t1 = time.perf_counter()
        raw_faces = len(mesh.faces)
        if p.remove_floaters:
            mesh = FloaterRemover()(mesh)
        mesh = DegenerateFaceRemover()(mesh)
        if len(mesh.faces) > p.max_faces:
            mesh = FaceReducer()(mesh, max_facenum=p.max_faces)
        stats["postprocess_s"] = round(time.perf_counter() - t1, 2)
        stats["raw_faces"] = raw_faces
        return GenResult(mesh=mesh, stats=stats)


class FakeGenerator:
    """测试后端：按前景的宽高比生成圆角盒子，形状确定、秒出。"""

    name = "fake-primitive"
    offload = "none"

    def load(self) -> float:
        return 0.0

    def unload(self) -> None:
        pass

    def generate(self, rgba: Image.Image, p: GenParams,
                 should_cancel: Callable[[], bool] = lambda: False) -> GenResult:
        a = np.asarray(rgba.getchannel("A")) > 127
        ys, xs = np.nonzero(a) if a.any() else (np.array([0, 1]), np.array([0, 1]))
        w, h = np.ptp(xs) + 1, np.ptp(ys) + 1
        aspect = h / max(w, 1)
        mesh = trimesh.creation.box(extents=(1.0, 0.6, aspect))
        mesh = mesh.subdivide().subdivide()
        return GenResult(mesh=mesh, stats={"backend": self.name, "generate_s": 0.0, "load_s": 0.0,
                                           "raw_faces": len(mesh.faces), "fake": True})


def make_generator() -> Any:
    backend = os.environ.get("MESHGEN_BACKEND", "hunyuan3d").strip()
    if backend == "fake":
        log.warning("[ArtFlow] meshgen 使用 fake 测试后端：输出不是真实生成结果")
        return FakeGenerator()
    return Hunyuan3DGenerator(
        repo=os.environ.get("MESHGEN_MODEL_REPO", "tencent/Hunyuan3D-2mini"),
        subfolder=os.environ.get("MESHGEN_MODEL_SUBFOLDER", "hunyuan3d-dit-v2-mini-turbo"),
        offload=os.environ.get("MESHGEN_OFFLOAD", "auto"),
        flashvdm=os.environ.get("MESHGEN_FLASHVDM", "true").lower() == "true",
    )
