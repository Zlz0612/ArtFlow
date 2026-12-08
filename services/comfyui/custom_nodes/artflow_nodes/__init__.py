"""ArtFlow 自定义节点：无缝贴图用的「循环 padding」。

原理：扩散模型和 VAE 里的卷积默认用 0 填充边界，生成的图左右 / 上下边缘互不相干，平铺时有接缝。
把所有 Conv2d 的 padding_mode 改成 circular 后，卷积在边界处会「绕回」读取对边的像素，
整张图在拓扑上变成一个环面，生成结果天然可平铺。

实现上没有直接改共享模型（ComfyUI 会跨任务缓存已加载的 checkpoint，直接改会污染后面的概念图任务），
而是用 ModelPatcher 的 object patch：每个卷积换成一个浅拷贝（共享权重，只改 padding_mode），
采样 / 解码时由 ComfyUI 装上，结束后自动还原。

节点：
    ArtFlowCircularModel   MODEL -> MODEL（UNet 卷积循环填充）
    ArtFlowCircularVAE     VAE   -> VAE  （VAE 卷积循环填充，解码时也无缝）
"""

from __future__ import annotations

import copy

import torch


def _circular_patches(root: torch.nn.Module, prefix: str = "") -> dict[str, torch.nn.Module]:
    """返回 {模块路径: 改成循环填充的浅拷贝}。路径相对于 root，供 add_object_patch 使用。"""
    patches = {}
    for name, module in root.named_modules():
        if isinstance(module, torch.nn.Conv2d) and module.padding_mode != "circular":
            clone = copy.copy(module)   # 浅拷贝：_parameters 字典与原模块共享，不额外占显存
            clone.padding_mode = "circular"
            patches[prefix + name] = clone
    return patches


class ArtFlowCircularModel:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"model": ("MODEL",)}}

    RETURN_TYPES = ("MODEL",)
    FUNCTION = "apply"
    CATEGORY = "ArtFlow"
    DESCRIPTION = "UNet 卷积改为循环填充，用于生成可平铺（无缝）贴图。"

    def apply(self, model):
        m = model.clone()
        for key, mod in _circular_patches(m.model.diffusion_model, "diffusion_model.").items():
            m.add_object_patch(key, mod)
        return (m,)


class ArtFlowCircularVAE:
    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {"vae": ("VAE",)}}

    RETURN_TYPES = ("VAE",)
    FUNCTION = "apply"
    CATEGORY = "ArtFlow"
    DESCRIPTION = "VAE 卷积改为循环填充，解码结果在边界处也连续。"

    def apply(self, vae):
        v = copy.copy(vae)
        v.patcher = vae.patcher.clone()
        for key, mod in _circular_patches(v.patcher.model).items():
            v.patcher.add_object_patch(key, mod)
        return (v,)


class ArtFlowSplitGrid:
    """P4：把一张 rows×cols 的网格图拆成 IMAGE batch（行优先），取 [start, start+count) 这几格。

    为什么不逐帧上传：16 帧要 16 次上传、16 个 LoadImage 节点；网格图只要一次上传，
    分块生成（显存不够时一次只跑 4 帧）也只是改 start / count。
    """

    @classmethod
    def INPUT_TYPES(cls):
        return {"required": {
            "image": ("IMAGE",),
            "rows": ("INT", {"default": 4, "min": 1, "max": 32}),
            "cols": ("INT", {"default": 4, "min": 1, "max": 32}),
            "start": ("INT", {"default": 0, "min": 0, "max": 1023}),
            "count": ("INT", {"default": 0, "min": 0, "max": 1024,
                              "tooltip": "0 = 从 start 取到最后"}),
        }}

    RETURN_TYPES = ("IMAGE",)
    FUNCTION = "split"
    CATEGORY = "ArtFlow"
    DESCRIPTION = "网格图 → 帧 batch（序列帧逐帧图生图用）。"

    def split(self, image, rows, cols, start, count):
        img = image[0]                                   # [H, W, C]
        h, w = img.shape[0] // rows, img.shape[1] // cols
        cells = [img[r * h:(r + 1) * h, c * w:(c + 1) * w] for r in range(rows) for c in range(cols)]
        end = len(cells) if count == 0 else min(len(cells), start + count)
        if start >= end:
            raise ValueError(f"start={start} 超出格子数 {len(cells)}")
        return (torch.stack(cells[start:end], dim=0),)


NODE_CLASS_MAPPINGS = {
    "ArtFlowCircularModel": ArtFlowCircularModel,
    "ArtFlowCircularVAE": ArtFlowCircularVAE,
    "ArtFlowSplitGrid": ArtFlowSplitGrid,
}
NODE_DISPLAY_NAME_MAPPINGS = {
    "ArtFlowCircularModel": "ArtFlow 循环填充（模型）",
    "ArtFlowCircularVAE": "ArtFlow 循环填充（VAE）",
    "ArtFlowSplitGrid": "ArtFlow 网格拆帧",
}
