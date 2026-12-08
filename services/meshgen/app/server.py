"""meshgen HTTP 服务：图生 3D，可本机容器运行，也可单独部署到高配 GPU 服务器。

接口（v1，异步）：
- GET  /health                 后端、模型是否已加载、显存、是否需要 token
- POST /v1/generate            multipart：image(PNG/JPG) + params(JSON，见 GenParams + bg_mode) → 202 {task_id}
- GET  /v1/tasks/{id}          状态 queued / running / done / failed / cancelled + 统计
- GET  /v1/tasks/{id}/mesh.glb 结果网格（GLB，单位与朝向见 docs/meshgen.md）
- GET  /v1/tasks/{id}/input.png 抠图后的输入（排查用）
- POST /v1/tasks/{id}/cancel   取消（采样步之间生效）
- POST /v1/free                卸载模型、释放显存（orchestrator 在切到 ComfyUI 之前调用）

部署到别的机器：同一个镜像，设置 MESHGEN_API_TOKEN 后所有 /v1 接口要求
`Authorization: Bearer <token>`；ArtFlow 侧在 .env 里把 MESHGEN_URL 指过去即可（见 docs/meshgen.md）。

任务串行执行（一张卡同一时刻只跑一个生成），结果保存在 MESHGEN_WORK_DIR，保留最近 MESHGEN_KEEP_TASKS 个。
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import shutil
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import asdict, fields
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, UploadFile
from fastapi.responses import FileResponse
from PIL import Image

from . import __version__
from .background import remove_background
from .generator import CancelledError, GenParams, make_generator

log = logging.getLogger("meshgen")

MAX_UPLOAD = 20 * 1024 * 1024


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def create_app(generator: Any = None, work_dir: Path | None = None) -> FastAPI:
    generator = generator or make_generator()
    work_dir = Path(work_dir or os.environ.get("MESHGEN_WORK_DIR", "/work/meshgen"))
    work_dir.mkdir(parents=True, exist_ok=True)
    token = os.environ.get("MESHGEN_API_TOKEN", "").strip()
    keep_loaded = os.environ.get("MESHGEN_KEEP_LOADED", "false").lower() == "true"
    keep_tasks = int(os.environ.get("MESHGEN_KEEP_TASKS", "50"))

    tasks: dict[str, dict[str, Any]] = {}
    queue: asyncio.Queue[str] = asyncio.Queue()
    cancel: set[str] = set()
    gpu_lock = asyncio.Lock()   # 生成和 /v1/free 互斥

    def auth(authorization: str | None = Header(None)) -> None:
        if token and authorization != f"Bearer {token}":
            raise HTTPException(401, "需要 Authorization: Bearer <MESHGEN_API_TOKEN>")

    def prune() -> None:
        done = [t for t in tasks.values() if t["status"] in ("done", "failed", "cancelled")]
        for t in sorted(done, key=lambda t: t["created_at"])[:-keep_tasks or None]:
            shutil.rmtree(work_dir / t["task_id"], ignore_errors=True)
            tasks.pop(t["task_id"], None)

    def run_one(task: dict[str, Any]) -> None:
        tid = task["task_id"]
        tdir = work_dir / tid
        p = GenParams(**{f.name: task["params"][f.name] for f in fields(GenParams)
                         if f.name in task["params"]})
        t0 = time.perf_counter()
        img = Image.open(tdir / "source").copy()
        rgba, method = remove_background(img, task["params"].get("bg_mode", "auto"))
        rgba.save(tdir / "input.png")
        bg_s = round(time.perf_counter() - t0, 2)
        res = generator.generate(rgba, p, should_cancel=lambda: tid in cancel)
        t1 = time.perf_counter()
        res.mesh.export(tdir / "mesh.glb")
        b = res.mesh.bounds
        task["stats"] = {**res.stats, "bg_method": method, "bg_s": bg_s,
                         "export_s": round(time.perf_counter() - t1, 2),
                         "vertices": int(len(res.mesh.vertices)), "faces": int(len(res.mesh.faces)),
                         "watertight": bool(res.mesh.is_watertight),
                         "bbox_size": [round(float(x), 4) for x in (b[1] - b[0])],
                         "params": asdict(p)}

    async def worker() -> None:
        while True:
            tid = await queue.get()
            task = tasks.get(tid)
            if not task or task["status"] != "queued":
                continue
            task.update(status="running", started_at=_now())
            try:
                async with gpu_lock:
                    await asyncio.to_thread(run_one, task)
                task.update(status="done")
            except CancelledError:
                task.update(status="cancelled", error="已取消")
            except Exception as exc:  # noqa: BLE001
                log.exception("[ArtFlow] 任务 %s 失败", tid)
                msg = f"{type(exc).__name__}: {exc}"
                if "out of memory" in msg.lower():
                    msg += "（显存不足：关闭占显存的程序，或调小 octree_resolution / num_chunks）"
                task.update(status="failed", error=msg)
            finally:
                task["ended_at"] = _now()
                cancel.discard(tid)
                if not keep_loaded and queue.empty():
                    async with gpu_lock:
                        await asyncio.to_thread(generator.unload)
                prune()

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        w = asyncio.create_task(worker())
        yield
        w.cancel()

    app = FastAPI(title="ArtFlow meshgen", version=__version__, lifespan=lifespan)

    @app.get("/health")
    async def health() -> dict[str, Any]:
        gpu: dict[str, Any] = {}
        try:
            import torch
            if torch.cuda.is_available():
                free, total = torch.cuda.mem_get_info()
                gpu = {"name": torch.cuda.get_device_name(0), "vram_total_mb": total // 2**20,
                       "vram_free_mb": free // 2**20}
        except Exception as exc:  # noqa: BLE001
            gpu = {"error": str(exc)}
        return {"status": "ok", "service": "meshgen", "version": __version__,
                "backend": generator.name, "fake": generator.name.startswith("fake"),
                "loaded": getattr(generator, "pipeline", None) is not None,
                "offload": getattr(generator, "offload", None) or os.environ.get("MESHGEN_OFFLOAD", "auto"),
                "keep_loaded": keep_loaded, "auth_required": bool(token), "gpu": gpu,
                "queue": {"queued": queue.qsize(),
                          "running": [t["task_id"] for t in tasks.values() if t["status"] == "running"]}}

    @app.post("/v1/generate", status_code=202, dependencies=[Depends(auth)])
    async def generate(image: UploadFile = File(...), params: str = Form("{}")) -> dict[str, Any]:
        try:
            pdict = json.loads(params or "{}")
            GenParams(**{k: v for k, v in pdict.items() if k in {f.name for f in fields(GenParams)}})
        except (ValueError, TypeError) as exc:
            raise HTTPException(422, f"params 不合法：{exc}") from exc
        if pdict.get("bg_mode", "auto") not in ("auto", "alpha", "flood", "rembg", "none"):
            raise HTTPException(422, "bg_mode 只能是 auto / alpha / flood / rembg / none")
        data = await image.read(MAX_UPLOAD + 1)
        if len(data) > MAX_UPLOAD:
            raise HTTPException(413, "图片超过 20MB")
        try:
            Image.open(io.BytesIO(data)).verify()
        except Exception as exc:  # noqa: BLE001
            raise HTTPException(422, f"无法识别的图片：{exc}") from exc
        tid = f"mg_{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:6]}"
        (work_dir / tid).mkdir(parents=True)
        (work_dir / tid / "source").write_bytes(data)
        tasks[tid] = {"task_id": tid, "status": "queued", "params": pdict, "created_at": _now(),
                      "started_at": None, "ended_at": None, "error": None, "stats": {}}
        queue.put_nowait(tid)
        return tasks[tid]

    def get_task(tid: str) -> dict[str, Any]:
        if tid not in tasks:
            raise HTTPException(404, f"没有任务 {tid}")
        return tasks[tid]

    @app.get("/v1/tasks/{tid}", dependencies=[Depends(auth)])
    async def task_status(tid: str) -> dict[str, Any]:
        return get_task(tid)

    @app.get("/v1/tasks/{tid}/{name}", dependencies=[Depends(auth)])
    async def task_file(tid: str, name: str) -> FileResponse:
        get_task(tid)
        if name not in ("mesh.glb", "input.png"):
            raise HTTPException(404, name)
        path = work_dir / tid / name
        if not path.is_file():
            raise HTTPException(404, f"{name} 还没生成")
        return FileResponse(path)

    @app.post("/v1/tasks/{tid}/cancel", dependencies=[Depends(auth)])
    async def task_cancel(tid: str) -> dict[str, Any]:
        t = get_task(tid)
        if t["status"] == "queued":
            t.update(status="cancelled", error="已取消", ended_at=_now())
        elif t["status"] == "running":
            cancel.add(tid)
        return t

    @app.post("/v1/free", dependencies=[Depends(auth)])
    async def free() -> dict[str, Any]:
        async with gpu_lock:
            await asyncio.to_thread(generator.unload)
        return {"freed": True}

    return app


def create_default_app() -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="[ArtFlow] %(levelname)s %(name)s %(message)s")
    return create_app()
