"""orchestrator HTTP 入口。

P0 只有三个接口：
- GET  /health          自身状态 + ComfyUI 是否可达 + 机器 / 档位信息
- POST /smoke/comfyui   用冒烟工作流真实出一张图，写到交换目录，并记录耗时
- GET  /timings         查询耗时记录
"""

from __future__ import annotations

import copy
import json
import logging
import random
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

from . import __version__
from .comfy import ComfyClient, ComfyError, first_image
from .config import Settings
from .timings import TimingStore

log = logging.getLogger("artflow.orchestrator")

SMOKE_WORKFLOW = "smoke_txt2img.json"
DEFAULT_SMOKE_PROMPT = (
    "concept art of a weathered wooden treasure chest with iron bands, game prop, "
    "studio lighting, clean background"
)


class SmokeRequest(BaseModel):
    prompt: str = DEFAULT_SMOKE_PROMPT
    seed: int | None = None


def new_job_id(prefix: str) -> str:
    return f"{prefix}-{datetime.now():%Y%m%d-%H%M%S}-{uuid.uuid4().hex[:6]}"


def build_smoke_workflow(template: dict[str, Any], settings: Settings, prompt: str,
                         seed: int) -> dict[str, Any]:
    """按档位参数改写冒烟工作流（节点 id 与 workflows/smoke_txt2img.json 对应）。"""
    wf = copy.deepcopy(template)
    wf["4"]["inputs"]["ckpt_name"] = settings.smoke_ckpt
    wf["5"]["inputs"].update(width=settings.smoke_width, height=settings.smoke_height)
    wf["3"]["inputs"].update(seed=seed, steps=settings.smoke_steps)
    wf["6"]["inputs"]["text"] = prompt
    return wf


def create_app(settings: Settings | None = None, comfy: ComfyClient | None = None,
               store: TimingStore | None = None) -> FastAPI:
    settings = settings or Settings.from_env()
    comfy = comfy or ComfyClient(settings.comfyui_url)
    store = store or TimingStore(settings.db_path, settings.machine, settings.gpu_name,
                                 settings.profile)

    app = FastAPI(title="ArtFlow Orchestrator", version=__version__)

    @app.get("/health")
    async def health() -> dict[str, Any]:
        comfy_status: dict[str, Any] = {"url": settings.comfyui_url, "ok": False}
        try:
            stats = await comfy.system_stats()
            dev = (stats.get("devices") or [{}])[0]
            comfy_status.update(
                ok=True,
                version=stats.get("system", {}).get("comfyui_version"),
                device=dev.get("name"),
                vram_total_mb=round(dev.get("vram_total", 0) / 1024 / 1024),
                vram_free_mb=round(dev.get("vram_free", 0) / 1024 / 1024),
            )
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            comfy_status["error"] = f"{type(exc).__name__}: {exc}"
        return {
            "status": "ok",
            "service": "orchestrator",
            "version": __version__,
            "machine": settings.machine,
            "profile": settings.profile,
            "gpu": {"name": settings.gpu_name, "vram_mb": settings.gpu_vram_mb},
            "comfyui": comfy_status,
        }

    @app.post("/smoke/comfyui")
    async def smoke_comfyui(req: SmokeRequest | None = None) -> dict[str, Any]:
        req = req or SmokeRequest()
        job_id = new_job_id("smoke")
        seed = req.seed if req.seed is not None else random.randint(0, 2**31 - 1)

        # 先确认模型已下载，给出可操作的提示，而不是让 ComfyUI 报一串节点错误
        try:
            ckpts = await comfy.list_checkpoints()
        except httpx.HTTPError as exc:
            raise HTTPException(503, f"ComfyUI 不可达: {exc}") from exc
        if settings.smoke_ckpt not in ckpts:
            store.record(job_id=job_id, step="comfyui_txt2img", started_at="-", ended_at="-",
                         duration_s=0, ok=False, note=f"缺少模型 {settings.smoke_ckpt}")
            raise HTTPException(
                409,
                f"ComfyUI 里没有模型 {settings.smoke_ckpt}（现有: {ckpts}）。"
                f"先运行 Run-ArtFlow.ps1 -Mode Models 下载。",
            )

        template = json.loads((settings.workflows_dir / SMOKE_WORKFLOW).read_text("utf-8"))
        workflow = build_smoke_workflow(template, settings, req.prompt, seed)

        try:
            with store.timed(job_id, "comfyui_txt2img", asset="smoke") as t:
                prompt_id = await comfy.queue_prompt(workflow)
                outputs = await comfy.wait_for(prompt_id, settings.smoke_timeout_s)
                img = first_image(outputs)
                data = await comfy.get_image(img["filename"], img.get("subfolder", ""),
                                             img.get("type", "output"))
                t.note = (f"{settings.smoke_width}x{settings.smoke_height} "
                          f"steps={settings.smoke_steps} seed={seed}")
        except (ComfyError, httpx.HTTPError) as exc:
            raise HTTPException(502, f"出图失败: {exc}") from exc
        finally:
            # 低显存机器上释放模型，给 UE 编辑器腾显存；失败不影响结果
            try:
                await comfy.free()
            except httpx.HTTPError as exc:
                log.warning("调用 /free 失败: %s", exc)

        out_dir = settings.exchange_dir / "smoke"
        out_dir.mkdir(parents=True, exist_ok=True)
        png_path = out_dir / f"{job_id}.png"
        png_path.write_bytes(data)
        record = store.list(job_id)[0]
        meta = {
            "job_id": job_id, "workflow": SMOKE_WORKFLOW, "prompt": req.prompt, "seed": seed,
            "ckpt": settings.smoke_ckpt, "width": settings.smoke_width,
            "height": settings.smoke_height, "steps": settings.smoke_steps,
            "duration_s": record["duration_s"], "machine": settings.machine,
            "gpu": settings.gpu_name, "profile": settings.profile,
        }
        (out_dir / f"{job_id}.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2),
                                                "utf-8")
        return {**meta, "image": str(Path("smoke") / png_path.name).replace("\\", "/"),
                "bytes": len(data)}

    @app.get("/timings")
    async def timings(job_id: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        return store.list(job_id, limit)

    return app


def create_default_app() -> FastAPI:
    """容器入口：uvicorn --factory app.main:create_default_app。测试里直接调 create_app() 注入假 ComfyUI。"""
    logging.basicConfig(level=logging.INFO, format="[ArtFlow] %(levelname)s %(message)s")
    return create_app()
