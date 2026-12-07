"""ComfyUI HTTP API 的最小客户端（只用到 P0 需要的接口）。

ComfyUI 接口说明：
- POST /prompt            提交 API 格式工作流，返回 prompt_id；节点参数错误会在 node_errors 里返回
- GET  /history/{id}      任务完成后才有记录，含输出图片的 filename / subfolder / type
- GET  /view              下载输出图片
- POST /free              卸载模型、释放显存（低显存机器上每个任务结束都调用）
- GET  /object_info/{cls} 查询节点可选值，这里用来确认 checkpoint 是否已下载
"""

from __future__ import annotations

import asyncio
import time
import uuid
from typing import Any

import httpx


class ComfyError(RuntimeError):
    pass


class ComfyClient:
    def __init__(self, base_url: str, transport: httpx.AsyncBaseTransport | None = None,
                 timeout: float = 30.0) -> None:
        self.base_url = base_url.rstrip("/")
        self._transport = transport
        self._timeout = timeout
        self.client_id = f"artflow-{uuid.uuid4().hex[:8]}"

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(base_url=self.base_url, transport=self._transport,
                                 timeout=self._timeout)

    async def system_stats(self) -> dict[str, Any]:
        async with self._client() as c:
            r = await c.get("/system_stats")
            r.raise_for_status()
            return r.json()

    async def list_checkpoints(self) -> list[str]:
        async with self._client() as c:
            r = await c.get("/object_info/CheckpointLoaderSimple")
            r.raise_for_status()
            info = r.json()["CheckpointLoaderSimple"]["input"]["required"]["ckpt_name"]
            # 新版 ComfyUI 是 ["COMBO", {"options": [...]}]，旧版是 [[...]]
            if isinstance(info[0], list):
                return list(info[0])
            return list(info[1].get("options", []))

    async def queue_prompt(self, workflow: dict[str, Any]) -> str:
        async with self._client() as c:
            r = await c.post("/prompt", json={"prompt": workflow, "client_id": self.client_id})
            if r.status_code >= 400:
                raise ComfyError(f"提交工作流失败 HTTP {r.status_code}: {r.text[:500]}")
            data = r.json()
            if data.get("node_errors"):
                raise ComfyError(f"工作流节点错误: {data['node_errors']}")
            return data["prompt_id"]

    async def wait_for(self, prompt_id: str, timeout_s: float, poll_s: float = 1.0) -> dict[str, Any]:
        """轮询 /history 直到任务完成，返回 outputs。"""
        deadline = time.monotonic() + timeout_s
        async with self._client() as c:
            while time.monotonic() < deadline:
                r = await c.get(f"/history/{prompt_id}")
                r.raise_for_status()
                entry = r.json().get(prompt_id)
                if entry:
                    status = entry.get("status", {})
                    if status.get("status_str") == "error":
                        raise ComfyError(f"ComfyUI 执行失败: {status.get('messages')}")
                    if status.get("completed", True):
                        return entry.get("outputs", {})
                await asyncio.sleep(poll_s)
        raise ComfyError(f"等待 ComfyUI 超时（{timeout_s:.0f}s），prompt_id={prompt_id}")

    async def get_image(self, filename: str, subfolder: str, folder_type: str) -> bytes:
        async with self._client() as c:
            r = await c.get("/view", params={"filename": filename, "subfolder": subfolder,
                                             "type": folder_type})
            r.raise_for_status()
            return r.content

    async def free(self) -> None:
        async with self._client() as c:
            r = await c.post("/free", json={"unload_models": True, "free_memory": True})
            r.raise_for_status()


def first_image(outputs: dict[str, Any]) -> dict[str, str]:
    for node_out in outputs.values():
        for img in node_out.get("images", []):
            return img
    raise ComfyError("工作流没有输出图片")
