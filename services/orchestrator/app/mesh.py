"""P3 图生 3D：meshgen / blender 客户端 + 贴图打包。

服务地址全部可配置（MESHGEN_URL / BLENDER_URL），meshgen 可以是本机容器，也可以是团队的高配 GPU 服务器
（同一个镜像，带 Bearer token）；orchestrator 通过 HTTP 下载 GLB，不依赖共享目录，所以远端也能用。
blender 只在本机跑（纯 CPU），通过共享卷 /work 交换文件。

法线约定（重点，面试常问）：
- glTF 规范和 Blender 烘焙出来的切线空间法线都是 OpenGL 约定：绿色通道 = +Y（朝上）；
- UE 用 DirectX 约定：绿色通道 = -Y。不处理的话凹凸会在 V 方向反过来（光照像是从下面打的）；
- 这里统一在打包时把 G 取反（G' = 1 - G），交换目录里的 T_*_N.png 一律是 DirectX 约定，
  manifest 写 normal_convention=directx，UE 导入时 flip_green_channel=False。只在一个地方翻转，避免翻两次。
"""

from __future__ import annotations

import asyncio
import io
import time
from typing import Any

import httpx
import numpy as np
from PIL import Image


class ServiceError(RuntimeError):
    pass


def _check(r: httpx.Response, what: str) -> Any:
    if r.status_code == 401:
        raise ServiceError(f"{what} 拒绝访问（401）：检查 .env 里的 MESHGEN_API_TOKEN 是否和服务器一致")
    if r.status_code >= 400:
        raise ServiceError(f"{what} 返回 {r.status_code}: {r.text[:300]}")
    return r


class MeshgenClient:
    def __init__(self, base_url: str, token: str = "", transport: httpx.AsyncBaseTransport | None = None,
                 timeout: float = 30.0) -> None:
        self.base_url = base_url.rstrip("/")
        self.headers = {"Authorization": f"Bearer {token}"} if token else {}
        self.transport, self.timeout = transport, timeout

    def _client(self, timeout: float | None = None) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.base_url, headers=self.headers,
                                 timeout=timeout or self.timeout, transport=self.transport)

    async def health(self) -> dict[str, Any]:
        async with self._client(5.0) as c:
            return _check(await c.get("/health"), "meshgen").json()

    async def submit(self, image: bytes, params: dict[str, Any]) -> str:
        import json
        async with self._client() as c:
            r = await c.post("/v1/generate", files={"image": ("concept.png", image, "image/png")},
                             data={"params": json.dumps(params)})
            return _check(r, "meshgen /v1/generate").json()["task_id"]

    async def status(self, task_id: str) -> dict[str, Any]:
        async with self._client() as c:
            return _check(await c.get(f"/v1/tasks/{task_id}"), "meshgen").json()

    async def cancel(self, task_id: str) -> None:
        async with self._client() as c:
            await c.post(f"/v1/tasks/{task_id}/cancel")

    async def file(self, task_id: str, name: str) -> bytes:
        async with self._client() as c:
            return _check(await c.get(f"/v1/tasks/{task_id}/{name}"), f"meshgen 下载 {name}").content

    async def free(self) -> None:
        async with self._client() as c:
            await c.post("/v1/free")


class BlenderClient:
    def __init__(self, base_url: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.base_url = base_url.rstrip("/")
        self.transport = transport

    def _client(self, timeout: float = 30.0) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.base_url, timeout=timeout, transport=self.transport)

    async def health(self) -> dict[str, Any]:
        async with self._client(5.0) as c:
            return _check(await c.get("/health"), "blender").json()

    async def submit(self, req: dict[str, Any]) -> str:
        async with self._client() as c:
            return _check(await c.post("/v1/process", json=req), "blender /v1/process").json()["task_id"]

    async def status(self, task_id: str) -> dict[str, Any]:
        async with self._client() as c:
            return _check(await c.get(f"/v1/tasks/{task_id}"), "blender").json()


async def poll(get_status, task_id: str, timeout_s: float, poll_s: float,
               check_cancel=lambda: None) -> dict[str, Any]:
    """轮询到终态；超时抛 ServiceError。check_cancel 抛异常即中止。"""
    deadline = time.monotonic() + timeout_s
    while True:
        check_cancel()
        st = await get_status(task_id)
        if st["status"] not in ("queued", "running"):
            return st
        if time.monotonic() > deadline:
            raise ServiceError(f"等待 {task_id} 超时（{timeout_s:.0f}s）")
        await asyncio.sleep(poll_s)


# ---------------------------------------------------------------- 贴图打包（Pillow）
def _load(data: bytes, mode: str, size: int | None = None) -> Image.Image:
    img = Image.open(io.BytesIO(data)).convert(mode)
    if size and img.size != (size, size):
        img = img.resize((size, size), Image.Resampling.LANCZOS)
    return img


def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=False)
    return buf.getvalue()


def normal_gl_to_dx(data: bytes) -> bytes:
    """OpenGL（Y+）→ DirectX（Y-）：只翻转绿色通道。"""
    img = _load(data, "RGB")
    r, g, b = img.split()
    g = g.point(lambda v: 255 - v)
    return _png(Image.merge("RGB", (r, g, b)))


def pack_orm(ao: bytes | None, size: int, roughness: float | bytes = 0.6,
             metallic: float | bytes = 0.0) -> bytes:
    """ORM：R = AO，G = Roughness，B = Metallic（与 M_ArtFlow_Prop 的采样一致，线性空间）。

    每个通道可以是一张灰度图（bytes）或一个常量（0–1）。只出形体的本地模型没有粗糙度 / 金属度信息，
    这两个通道用常量；母版材质里还有 RoughnessOffset / Metallic 参数可以在 MI 上微调。
    """
    def channel(src: float | bytes | None, default: float) -> Image.Image:
        if src is None:
            src = default
        if isinstance(src, (bytes, bytearray)):
            return _load(src, "L", size)
        v = int(round(float(np.clip(src, 0.0, 1.0)) * 255))
        return Image.new("L", (size, size), v)

    return _png(Image.merge("RGB", (channel(ao, 1.0), channel(roughness, 0.6), channel(metallic, 0.0))))


def basecolor(data: bytes, size: int) -> bytes:
    return _png(_load(data, "RGB", size))


def black_ratio(data: bytes, threshold: int = 10) -> float:
    """近黑像素占比。BaseColor 里大片纯黑通常意味着投影采到了透明背景或烘焙没覆盖（P3 首轮验收的问题）。"""
    a = np.asarray(Image.open(io.BytesIO(data)).convert("RGB"))
    return float((a.max(axis=2) < threshold).mean())
