"""ComfyUI HTTP API 的最小客户端。

ComfyUI 接口说明：
- POST /prompt            提交 API 格式工作流，返回 prompt_id；节点参数错误会在 node_errors 里返回
- GET  /history/{id}      任务完成后才有记录，含输出图片的 filename / subfolder / type
- GET  /view              下载输出图片
- POST /free              卸载模型、释放显存（低显存机器上每个任务结束都调用）
- GET  /object_info/{cls} 查询节点可选值，这里用来确认模型是否已下载、节点是否已安装
- POST /upload/image      上传输入图（深度 / 线稿 / 风格参考），存到 ComfyUI 的 input 目录
- POST /interrupt         中断正在执行的任务（取消用）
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

    async def object_info(self, node_class: str) -> dict[str, Any]:
        """节点不存在时 ComfyUI 返回 {}。"""
        async with self._client() as c:
            r = await c.get(f"/object_info/{node_class}")
            r.raise_for_status()
            return r.json().get(node_class, {})

    async def list_options(self, node_class: str, input_name: str) -> list[str] | None:
        """返回某个节点下拉框的可选值；节点没装返回 None。"""
        info = await self.object_info(node_class)
        if not info:
            return None
        spec = {**info["input"].get("required", {}), **info["input"].get("optional", {})}[input_name]
        return list(spec[0]) if isinstance(spec[0], list) else list(spec[1].get("options", []))

    async def upload_image(self, data: bytes, name: str, subfolder: str) -> str:
        """上传图片，返回 LoadImage 节点可用的路径（subfolder/name）。"""
        async with self._client() as c:
            r = await c.post("/upload/image",
                             files={"image": (name, data, "image/png")},
                             data={"subfolder": subfolder, "type": "input", "overwrite": "true"})
            if r.status_code >= 400:
                raise ComfyError(f"上传 {name} 失败 HTTP {r.status_code}: {r.text[:300]}")
            body = r.json()
        sub = body.get("subfolder") or ""
        return f"{sub}/{body['name']}" if sub else body["name"]

    async def interrupt(self) -> None:
        async with self._client() as c:
            r = await c.post("/interrupt")
            r.raise_for_status()

    async def cancel_prompt(self, prompt_id: str) -> str:
        """按 prompt_id 撤销：排队中就从队列删掉，正在执行才 /interrupt。

        只调 /interrupt 会打断「当前在跑的那个」，不一定是自己的；超时任务留在队列里会一直占着
        GPU，后面的重试只能干等（2026-12-09 显存溢出时队列堆到 7 个，基准跑了 3 小时没出图）。
        """
        async with self._client() as c:
            q = (await c.get("/queue")).json()
            running = {r[1] for r in q.get("queue_running", [])}
            pending = {r[1] for r in q.get("queue_pending", [])}
            if prompt_id in pending:
                (await c.post("/queue", json={"delete": [prompt_id]})).raise_for_status()
                return "deleted"
            if prompt_id in running:
                (await c.post("/interrupt")).raise_for_status()
                return "interrupted"
            return "gone"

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
