"""显存轮换：同一时刻只让一个子模型待在显存里。

Hunyuan3D-2mini-turbo 由三个子模型组成（fp16 权重合计约 4 GB）：
    conditioner  DINOv2-giant 图像编码器（最大，约 2.2 GB）   只在开头编码一次图像
    model        DiT 扩散模型（约 1.2 GB）                   采样阶段被调用 N 次（turbo 为 5 步）
    vae          形体 VAE + FlashVDM 解码器                  最后把 latent 解成网格

官方 gradio 的 --low_vram_mode 只对贴图模型做了 CPU offload，形体管线还是整个放在显存里；
8 GB 的卡加上 UE 编辑器常驻的 3 GB 左右，全部放进去会 OOM。

这里的做法：三个子模型平时都在 CPU 内存里，管线调用到谁就把谁搬进显存、把上一个搬出去。
三个阶段本来就是先后执行的，所以显存峰值从「三者之和」降到「最大的那一个 + 激活」，
代价是每次任务多几次 CPU↔GPU 拷贝（PCIe 3.0 上约 1–2 秒），对单次几十秒的任务可以接受。
DiT 在采样阶段被连续调用，只在第一次调用时搬入，不会每一步都搬。
"""

from __future__ import annotations

import functools
import logging
from typing import Any

import torch

log = logging.getLogger("meshgen.offload")


class GpuSlot:
    """记录当前占着显存的子模型；acquire(x) 时把别人请出去。"""

    def __init__(self, device: torch.device) -> None:
        self.device = device
        self.resident: torch.nn.Module | None = None
        self.moves = 0

    def acquire(self, module: torch.nn.Module) -> None:
        if self.resident is module:
            return
        if self.resident is not None:
            self.resident.to("cpu")
        torch.cuda.empty_cache()
        module.to(self.device)
        self.resident = module
        self.moves += 1

    def release(self) -> None:
        if self.resident is not None:
            self.resident.to("cpu")
            self.resident = None
        torch.cuda.empty_cache()


def _wrap(obj: Any, method: str, module: torch.nn.Module, slot: GpuSlot) -> None:
    original = getattr(obj, method)

    @functools.wraps(original)
    def wrapper(*args, **kwargs):
        slot.acquire(module)
        return original(*args, **kwargs)

    setattr(obj, method, wrapper)


def enable_module_offload(pipeline: Any, device: str = "cuda") -> GpuSlot:
    """pipeline 需已在 CPU 上加载完成（from_pretrained(device='cpu')）。

    改动点：
    - pipeline.device 改成 cuda：管线内部新建的张量（latents、timesteps）放在 GPU 上；
    - conditioner / model 的 forward、vae 的 forward 和 latents2mesh 调用前先搬进显存。
      FlashVDM 的体素解码在 latents2mesh 里，所以它也要包一层。
    """
    slot = GpuSlot(torch.device(device))
    pipeline.device = torch.device(device)
    # 实例属性覆盖 nn.Module.__call__ 查找不到，所以包 forward（__call__ 会转调 forward）
    _wrap(pipeline.conditioner, "forward", pipeline.conditioner, slot)
    _wrap(pipeline.model, "forward", pipeline.model, slot)
    _wrap(pipeline.vae, "forward", pipeline.vae, slot)
    _wrap(pipeline.vae, "latents2mesh", pipeline.vae, slot)
    log.info("[ArtFlow] 已启用子模型显存轮换（conditioner → model → vae）")
    return slot
