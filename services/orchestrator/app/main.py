"""orchestrator HTTP 入口。

P0：
- GET  /health                 自身状态 + ComfyUI 是否可达 + 机器 / 档位信息
- POST /smoke/comfyui          用冒烟工作流真实出一张图（同步），写到交换目录，并记录耗时
- GET  /timings                查询耗时记录
P2（异步任务）：
- POST /concept                multipart：params(JSON) + depth / lineart / normal(可选) PNG → job
- POST /texture                JSON 参数 → job
- POST /texture/compare        同描述、同 seed，每个底模各提交一个贴图任务
- GET  /texture/models         可选底模、推荐参数、是否已下载
- GET  /compare/{id}           对比页（HTML）；数据来自 /compare/{id}/data
- GET  /jobs/{id}              状态、产物、每步耗时
- GET  /jobs                   最近任务
- POST /jobs/{id}/cancel       取消（排队中直接取消；执行中调 ComfyUI /interrupt）
- POST /jobs/{id}/timings      UE 回报自己那一侧的步骤耗时（截图 / 上传 / 导入）
- POST /jobs/{id}/imported     UE 导入完成回报
- GET  /jobs/{id}/files/{name} 下载产物（UE 读不到交换目录时的兜底）
- GET  /imports/pending        已完成、尚未入库的任务
- GET  /refs                   可用风格参考图
P3（图生 3D）：
- POST /retexture              multipart：params(JSON，RetextureParams) + model(FBX) + image(可选) → job；给已有模型画贴图
- POST /mesh                   multipart：params(JSON，MeshParams) + image(可选) → job
                               不传 image 时用 params.source_job 指向的 P2 概念图任务的结果
P4（特效序列帧）：
- POST /vfx                    JSON（VfxParams）→ job：驱动帧 → 逐帧图生图 → Flipbook 图集 + 元数据
- GET  /vfx/presets            可用预设及默认参数（UE 面板下拉框用）
P7（基准）：
- POST /concept_txt?internal=1  JSON（ConceptTxtParams）→ job：纯文字概念图（单张，不进批次）；
                               internal=1 时 review='internal'，不进任何待导入队列（基准里只当出模的输入）
P6（需求单批量出图 → 审核 → 自动入库）：
- POST /batch/concepts         JSON（BatchRequest）→ 批次；幂等：同 batch_id / 同内容重复提交返回已有任务
- GET  /batch                  最近的批次
- GET  /batch/{id}             批次状态 + 每张图（审核页数据源）
- POST /batch/{id}/review      通过 / 打回（可带备注、可顺带重画）
- POST /batch/{id}/items/{job_id}/retry   单张重跑（失败 / 打回 / 入库失败）
- GET  /review/{id}            审核页（HTML）
- GET  /jobs/{id}/thumb        缩略图（256px JPEG）
- GET  /imports/pending?source=review     审核通过、还没入库的任务（UE 后台拉取器用）
- POST /imports/{job_id}/claim            领取（租约），防止两台编辑器重复入库
- POST /imports/{job_id}/report           导入结果回报（成功 / 失败 + UE 侧耗时）
"""

from __future__ import annotations

import asyncio
import copy
import json
import re
import logging
import random
import uuid
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, HTMLResponse, Response
from PIL import Image
from pydantic import BaseModel, Field, ValidationError

from . import __version__, refs, texture_models
from . import batch as batchlib
from .compare_page import render_compare_page
from .review_page import render_review_page
from .comfy import ComfyClient, ComfyError, first_image
from .config import Settings
from .jobs import JobStore, now_iso
from .runner import JobRunner
from .timings import TimingStore
from .workflows import (VFX_PRESETS, ConceptParams, ConceptTxtParams, MeshParams, RetextureParams,
                        TextureParams, VfxParams,
                        resolve_workflow)

log = logging.getLogger("artflow.orchestrator")

SMOKE_WORKFLOW = "smoke_txt2img.json"
DEFAULT_SMOKE_PROMPT = (
    "concept art of a weathered wooden treasure chest with iron bands, game prop, "
    "studio lighting, clean background"
)


class SmokeRequest(BaseModel):
    prompt: str = DEFAULT_SMOKE_PROMPT
    seed: int | None = None


class ClientTiming(BaseModel):
    step: str = Field(pattern=r"^ue_[a-z_]+$")   # UE 侧步骤统一 ue_ 前缀，和服务端步骤区分
    started_at: str
    ended_at: str
    duration_s: float = Field(ge=0)
    ok: bool = True
    retries: int = 0
    manual_fix_s: float = 0.0
    note: str = ""


class ImportedReport(BaseModel):
    assets: list[str] = []
    note: str = ""


class ClaimRequest(BaseModel):
    client: str = Field(min_length=1, max_length=120)


class ImportReport(BaseModel):
    client: str = Field("", max_length=120)
    ok: bool
    assets: list[str] = []
    folder: str = ""
    note: str = Field("", max_length=500)
    error: str = Field("", max_length=2000)
    timings: list[ClientTiming] = []


_BATCH_ID_RE = re.compile(r"^batch_[A-Za-z0-9_]{1,40}$")
MAX_UPLOAD_BYTES = 16 * 1024 * 1024
MAX_MODEL_BYTES = 64 * 1024 * 1024
FBX_MAGIC = b"Kaydara FBX Binary"
PNG_MAGIC = bytes([0x89, 0x50, 0x4E, 0x47])
JPG_MAGIC = bytes([0xFF, 0xD8])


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
               store: TimingStore | None = None, meshgen=None, blender=None) -> FastAPI:
    settings = settings or Settings.from_env()
    comfy = comfy or ComfyClient(settings.comfyui_url)
    store = store or TimingStore(settings.db_path, settings.machine, settings.gpu_name,
                                 settings.profile)
    jobs = JobStore(settings.db_path)
    runner = JobRunner(settings, comfy, jobs, store, meshgen, blender)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        await runner.start()
        yield
        await runner.stop()

    app = FastAPI(title="ArtFlow Orchestrator", version=__version__, lifespan=lifespan)
    app.state.runner = runner

    async def mesh_services() -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key, client, url in (("meshgen", runner.meshgen, settings.meshgen_url),
                                 ("blender", runner.blender, settings.blender_url)):
            try:
                h = await client.health()
                out[key] = {"ok": True, "url": url,
                            **{k: h.get(k) for k in ("backend", "fake", "offload", "loaded", "gpu",
                                                     "auth_required", "blender", "coacd") if k in h}}
            except Exception as exc:  # noqa: BLE001
                out[key] = {"ok": False, "url": url, "error": f"{type(exc).__name__}: {exc}"[:200]}
        return out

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
            "image_family": settings.image_family,
            "mesh": await mesh_services(),
            "queue": {"running": runner.current, "queued": runner.queue.qsize()},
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

    # ================================================================ P2：异步任务
    def job_view(job: dict[str, Any]) -> dict[str, Any]:
        rows = sorted(store.list(job["job_id"], 500), key=lambda r: r["id"])
        view = {**job, "timings": rows,
                "total_server_s": round(sum(r["duration_s"] for r in rows
                                            if not r["step"].startswith("ue_")), 3)}
        for o in view.get("outputs") or []:
            o["url"] = f"/jobs/{job['job_id']}/files/{o['file']}"
        manifest = runner.job_dir(job["job_id"]) / "manifest.json"
        if job["status"] == "done" and manifest.is_file():
            view["metadata"] = json.loads(manifest.read_text("utf-8")).get("metadata", {})
        return view

    def get_job_or_404(job_id: str) -> dict[str, Any]:
        job = jobs.get(job_id)
        if job is None:
            raise HTTPException(404, f"没有任务 {job_id}")
        return job

    async def read_png(f: UploadFile | None, role: str, required: bool) -> bytes | None:
        if f is None:
            if required:
                raise HTTPException(422, f"缺少控制图 {role}")
            return None
        data = await f.read(MAX_UPLOAD_BYTES + 1)
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, f"{role} 超过 16MB")
        if not data.startswith(b"\x89PNG"):
            raise HTTPException(422, f"{role} 不是 PNG")
        return data

    @app.post("/concept", status_code=202)
    async def submit_concept(params: str = Form(...), depth: UploadFile = File(...),
                             lineart: UploadFile = File(...),
                             normal: UploadFile | None = File(None)) -> dict[str, Any]:
        try:
            p = ConceptParams.model_validate_json(params)
        except ValidationError as exc:
            raise HTTPException(422, json.loads(exc.json())) from exc
        if p.style_ref and p.style_ref not in ("none", refs.PLACEHOLDER) \
                and p.style_ref not in refs.list_refs(settings.refs_dir):
            raise HTTPException(422, f"风格参考图 {p.style_ref} 不存在，可用：{refs.list_refs(settings.refs_dir)}")
        inputs = {"depth": await read_png(depth, "depth", True),
                  "lineart": await read_png(lineart, "lineart", True)}
        n = await read_png(normal, "normal", False)
        if n:
            inputs["normal"] = n
        job = runner.submit("concept", p.model_dump(), inputs)
        return job_view(job)

    @app.post("/texture", status_code=202)
    async def submit_texture(p: TextureParams) -> dict[str, Any]:
        if p.model is not None:
            p.asset = texture_models.tagged_asset(p.asset, texture_model_or_422(p.model))
        return job_view(runner.submit("texture", p.model_dump()))

    def texture_model_or_422(key: str) -> texture_models.TextureModel:
        try:
            return texture_models.resolve(settings, key)
        except KeyError:
            raise HTTPException(422, f"没有底模 {key}，可用：{list(texture_models.load(settings))}") from None

    @app.get("/texture/models")
    async def list_texture_models() -> dict[str, Any]:
        try:
            installed = set(await comfy.list_checkpoints())
        except (httpx.HTTPError, ComfyError, KeyError):
            installed = None        # ComfyUI 不在线：不知道装没装，交给任务的 preflight 报错
        models = [{**m.view(), "installed": None if installed is None else m.ckpt in installed}
                  for m in texture_models.load(settings).values()]
        return {"models": models, "default": texture_models.resolve(settings, None).key}

    @app.post("/texture/compare", status_code=202)
    async def submit_texture_compare(p: TextureParams, models: str | None = None) -> dict[str, Any]:
        """models：逗号分隔的 key，不传就用全部。所有任务共用同一个 seed；执行器串行，每个模型只加载一次。"""
        keys = list(dict.fromkeys(k.strip() for k in models.split(",") if k.strip())) if models \
            else list(texture_models.load(settings))
        if len(keys) < 2:
            raise HTTPException(422, "对比至少需要两个底模")
        picked = [texture_model_or_422(k) for k in keys]
        try:
            installed = set(await comfy.list_checkpoints())
        except (httpx.HTTPError, ComfyError, KeyError) as exc:
            raise HTTPException(503, f"ComfyUI 不可达，无法确认底模是否已下载：{exc}") from exc
        # 先查齐再提交：不要跑完两个才发现第三个没下载
        if missing := [m.ckpt for m in picked if m.ckpt not in installed]:
            raise HTTPException(422, f"底模还没下载：{missing}，先运行 Run-ArtFlow.ps1 -Mode Models")
        seed = p.seed if p.seed is not None else random.randint(0, 2**31 - 1)
        compare_id = f"cmp_{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:6]}"
        out = []
        for m in picked:
            q = p.model_copy(update={"model": m.key, "seed": seed, "compare_id": compare_id,
                                     "asset": texture_models.tagged_asset(p.asset, m)})
            out.append(job_view(runner.submit("texture", q.model_dump())))
        return {"compare_id": compare_id, "seed": seed, "jobs": out,
                "url": f"{settings.public_url}/compare/{compare_id}"}

    def compare_jobs_or_404(compare_id: str) -> list[dict[str, Any]]:
        found = jobs.by_compare(compare_id) if re.fullmatch(r"cmp_[A-Za-z0-9_]+", compare_id) else []
        if not found:
            raise HTTPException(404, f"没有对比 {compare_id}")
        return found

    @app.get("/compare/{compare_id}/data")
    async def compare_data(compare_id: str) -> dict[str, Any]:
        items = []
        for job in compare_jobs_or_404(compare_id):
            v, known = job_view(job), texture_models.load(settings)
            m = known.get(job["params"]["model"])
            d = next((o for o in v.get("outputs") or [] if o["role"] == "basecolor"), None)
            meta = v.get("metadata") or {}
            items.append({
                "job_id": job["job_id"], "status": job["status"], "error": job.get("error"),
                "label": m.label if m else job["params"]["model"],
                "generate_s": next((t["duration_s"] for t in v["timings"]
                                    if t["step"] == "comfyui_generate" and t["ok"]), None),
                "sampling": meta.get("ArtFlow.Sampling"), "seam_score": meta.get("ArtFlow.SeamScore"),
                "style_prompt": meta.get("ArtFlow.StylePrompt", ""),
                "image_url": d["url"] if d else None})
        first = compare_jobs_or_404(compare_id)[0]["params"]
        return {"compare_id": compare_id, "prompt": first["prompt"], "seed": first["seed"], "items": items}

    @app.get("/compare/{compare_id}", response_class=HTMLResponse)
    async def compare_page(compare_id: str) -> HTMLResponse:
        compare_jobs_or_404(compare_id)
        return HTMLResponse(render_compare_page(compare_id))

    @app.post("/concept_txt", status_code=202)
    async def submit_concept_txt(p: ConceptTxtParams, internal: bool = False) -> dict[str, Any]:
        if p.style_ref and p.style_ref not in ("none", refs.PLACEHOLDER)                 and p.style_ref not in refs.list_refs(settings.refs_dir):
            raise HTTPException(422, f"风格参考图 {p.style_ref} 不存在，可用：{refs.list_refs(settings.refs_dir)}")
        return job_view(runner.submit("concept_txt", p.model_dump(), review="internal" if internal else None))

    def concept_bytes(p) -> bytes:
        """source_job 引用的概念图；描述没填时顺带沿用它的描述。"""
        src = jobs.get(p.source_job)
        if src is None or src["status"] != "done":
            raise HTTPException(422, f"source_job {p.source_job} 不存在或还没完成")
        pick = next((o for o in src.get("outputs") or [] if o.get("usage") == "diffuse"), None)
        if pick is None:
            raise HTTPException(422, f"source_job {p.source_job} 没有可用的图片产物")
        if not p.prompt:
            p.prompt = src["params"].get("prompt", "")
        return (runner.job_dir(p.source_job) / pick["file"]).read_bytes()

    async def image_bytes(image: UploadFile) -> bytes:
        data = await image.read(MAX_UPLOAD_BYTES + 1)
        if len(data) > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "image 超过 16MB")
        if not (data.startswith(PNG_MAGIC) or data.startswith(JPG_MAGIC)):
            raise HTTPException(422, "image 只支持 PNG / JPG")
        return data

    def check_texture_style(style: str) -> None:
        if style not in ("concept", "none", refs.PLACEHOLDER) and style not in refs.list_refs(settings.refs_dir):
            raise HTTPException(422, f"风格参考图 {style} 不存在，可用：{refs.list_refs(settings.refs_dir)}")

    @app.post("/retexture", status_code=202)
    async def submit_retexture(params: str = Form(...), model: UploadFile = File(...),
                               image: UploadFile | None = File(None)) -> dict[str, Any]:
        try:
            p = RetextureParams.model_validate_json(params)
        except ValidationError as exc:
            raise HTTPException(422, json.loads(exc.json())) from exc
        fbx = await model.read(MAX_MODEL_BYTES + 1)
        if len(fbx) > MAX_MODEL_BYTES:
            raise HTTPException(413, "模型超过 64MB，先减面")
        if not fbx.startswith(FBX_MAGIC):
            raise HTTPException(422, "model 只支持二进制 FBX")
        inputs = {"model.fbx": fbx}
        if image is not None:
            inputs["concept"] = await image_bytes(image)
        elif p.source_job:
            inputs["concept"] = concept_bytes(p)
        elif p.texture_style == "concept":
            raise HTTPException(422, "texture_style=concept 需要上传 image，或在 params 里给 source_job")
        check_texture_style(p.texture_style)
        return job_view(runner.submit("retexture", p.model_dump(), inputs))

    @app.post("/mesh", status_code=202)
    async def submit_mesh(params: str = Form(...),
                          image: UploadFile | None = File(None)) -> dict[str, Any]:
        try:
            p = MeshParams.model_validate_json(params)
        except ValidationError as exc:
            raise HTTPException(422, json.loads(exc.json())) from exc
        if image is not None:
            data = await image_bytes(image)
        elif p.source_job:
            data = concept_bytes(p)
        else:
            raise HTTPException(422, "需要上传 image，或在 params 里给 source_job")
        if p.texture_mode == "multiview":
            check_texture_style(p.texture_style)
        return job_view(runner.submit("mesh", p.model_dump(), {"concept": data}))

    @app.post("/vfx", status_code=202)
    async def submit_vfx(p: VfxParams) -> dict[str, Any]:
        # 先按预设补齐 asset / fps / 混合模式等，任务记录里保存的就是实际用到的值
        return job_view(runner.submit("vfx", p.resolved().model_dump()))

    @app.get("/vfx/presets")
    async def vfx_presets() -> dict[str, Any]:
        return {"presets": VFX_PRESETS, "defaults": VfxParams().model_dump()}

    @app.get("/jobs")
    async def list_jobs(status: str | None = None, limit: int = 20) -> list[dict[str, Any]]:
        return jobs.list(status, limit)

    @app.get("/jobs/{job_id}")
    async def get_job(job_id: str) -> dict[str, Any]:
        return job_view(get_job_or_404(job_id))

    @app.post("/jobs/{job_id}/cancel")
    async def cancel_job(job_id: str) -> dict[str, Any]:
        get_job_or_404(job_id)
        return {"job_id": job_id, "status": await runner.cancel(job_id)}

    @app.post("/jobs/{job_id}/timings")
    async def report_timings(job_id: str, items: list[ClientTiming]) -> dict[str, Any]:
        job = get_job_or_404(job_id)
        for t in items:
            store.record(job_id=job_id, step=t.step, asset=job["asset"], started_at=t.started_at,
                         ended_at=t.ended_at, duration_s=t.duration_s, ok=t.ok, retries=t.retries,
                         manual_fix_s=t.manual_fix_s, note=t.note)
        return {"job_id": job_id, "recorded": len(items)}

    @app.post("/jobs/{job_id}/imported")
    async def report_imported(job_id: str, report: ImportedReport) -> dict[str, Any]:
        job = get_job_or_404(job_id)
        if job["status"] != "done":
            raise HTTPException(409, f"任务状态是 {job['status']}，不能标记为已导入")
        # 幂等：重复回报只更新导入信息
        jobs.update(job_id, imported_at=job.get("imported_at") or now_iso(),
                    import_info=report.model_dump())
        return job_view(jobs.get(job_id))

    @app.get("/jobs/{job_id}/files/{name}")
    async def job_file(job_id: str, name: str) -> FileResponse:
        get_job_or_404(job_id)
        base = runner.job_dir(job_id).resolve()
        path = (base / name).resolve()
        if base not in path.parents or not path.is_file():
            raise HTTPException(404, f"没有文件 {name}")
        return FileResponse(path, media_type="image/png" if name.endswith(".png") else None)

    @app.get("/imports/pending")
    async def imports_pending(source: str | None = None) -> list[dict[str, Any]]:
        return [job_view(j) for j in jobs.pending_imports(source)]

    @app.post("/imports/{job_id}/claim")
    async def claim_import(job_id: str, req: ClaimRequest) -> dict[str, Any]:
        ok, job = jobs.claim(job_id, req.client, settings.import_lease_s)
        if job is None:
            raise HTTPException(404, f"没有任务 {job_id}")
        if not ok:
            why = ("已入库" if job.get("imported_at") else
                   f"已被 {job.get('claimed_by')} 领取" if job.get("claimed_by") else
                   f"状态 {job['status']} / 审核 {job.get('review')}，不在待导入队列")
            raise HTTPException(409, why)
        return job_view(job)

    @app.post("/imports/{job_id}/report")
    async def report_import(job_id: str, rep: ImportReport) -> dict[str, Any]:
        job = get_job_or_404(job_id)
        for t in rep.timings:
            store.record(job_id=job_id, step=t.step, asset=job["asset"], started_at=t.started_at,
                         ended_at=t.ended_at, duration_s=t.duration_s, ok=t.ok, retries=t.retries,
                         manual_fix_s=t.manual_fix_s, note=t.note)
        if rep.ok:
            # 幂等：重复回报只更新导入信息，imported_at 保持第一次的值
            jobs.update(job_id, imported_at=job.get("imported_at") or now_iso(),
                        import_info={"assets": rep.assets, "folder": rep.folder, "note": rep.note,
                                     "client": rep.client},
                        claimed_by=None, claimed_at=None, import_error=None)
        else:
            jobs.update(job_id, import_attempts=(job.get("import_attempts") or 0) + 1,
                        import_error=rep.error[:500] or "未知错误", claimed_by=None, claimed_at=None)
        return job_view(jobs.get(job_id))

    @app.get("/jobs/{job_id}/thumb")
    async def job_thumb(job_id: str) -> Response:
        job = get_job_or_404(job_id)
        out = next((o for o in job.get("outputs") or [] if o["file"].endswith(".png")), None)
        if out is None:
            raise HTTPException(404, "没有图片产物")
        src = runner.job_dir(job_id) / out["file"]
        thumb = runner.job_dir(job_id) / "_thumb.jpg"
        if not thumb.is_file() or thumb.stat().st_mtime < src.stat().st_mtime:
            def _make() -> None:
                with Image.open(src) as im:
                    im = im.convert("RGB")
                    im.thumbnail((384, 384))
                    im.save(thumb, "JPEG", quality=85)
            await asyncio.to_thread(_make)
        return FileResponse(thumb, media_type="image/jpeg", headers={"Cache-Control": "no-cache"})

    # ================================================================ P6：批量出图 + 审核
    def batch_or_404(batch_id: str) -> dict[str, Any]:
        b = jobs.get_batch(batch_id) if _BATCH_ID_RE.match(batch_id) else None
        if b is None:
            raise HTTPException(404, f"没有批次 {batch_id}")
        return b

    @app.post("/batch/concepts")
    async def submit_batch(req: batchlib.BatchRequest, response: Response) -> dict[str, Any]:
        try:
            batch_id, created, new_ids = batchlib.submit_batch(req, jobs, runner, store)
        except batchlib.BatchConflict as exc:
            raise HTTPException(409, str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        response.status_code = 202 if new_ids else 200
        view = batchlib.batch_view(jobs.get_batch(batch_id), jobs.batch_jobs(batch_id), settings.public_url)
        return {**view, "created": created, "new_jobs": new_ids, "deduplicated": not new_ids}

    @app.get("/batch")
    async def list_batches(limit: int = 20) -> list[dict[str, Any]]:
        return jobs.list_batches(limit)

    @app.get("/batch/{batch_id}")
    async def get_batch(batch_id: str) -> dict[str, Any]:
        batch = batch_or_404(batch_id)
        job_rows = jobs.batch_jobs(batch_id)
        timing_rows = [r for jid in [batch_id, *(j["job_id"] for j in job_rows)] for r in store.list(jid, 500)]
        return batchlib.batch_view(batch, job_rows, settings.public_url, timing_rows)

    @app.post("/batch/{batch_id}/review")
    async def review_batch(batch_id: str, action: batchlib.ReviewAction) -> dict[str, Any]:
        batch_or_404(batch_id)
        results = batchlib.apply_review(action, batch_id, jobs, runner, store)
        return {"batch_id": batch_id, "results": results}

    @app.post("/batch/{batch_id}/items/{job_id}/retry")
    async def retry_batch_item(batch_id: str, job_id: str) -> dict[str, Any]:
        batch_or_404(batch_id)
        try:
            return job_view(batchlib.retry_item(job_id, batch_id, jobs, runner))
        except KeyError as exc:
            raise HTTPException(404, f"批次里没有 {job_id}") from exc
        except ValueError as exc:
            raise HTTPException(409, str(exc)) from exc

    @app.get("/review/{batch_id}", response_class=HTMLResponse)
    async def review_page(batch_id: str) -> HTMLResponse:
        batch_or_404(batch_id)
        return HTMLResponse(render_review_page(batch_id))

    @app.get("/refs")
    async def list_style_refs() -> dict[str, Any]:
        available = refs.list_refs(settings.refs_dir)
        concept_wf, fallback = resolve_workflow(settings, "concept")
        return {"refs": available, "default": available[0] if available else refs.PLACEHOLDER,
                "placeholder_weight": refs.PLACEHOLDER_WEIGHT, "concept_workflow": concept_wf,
                "fallback_note": fallback}

    return app


def create_default_app() -> FastAPI:
    """容器入口：uvicorn --factory app.main:create_default_app。测试里直接调 create_app() 注入假 ComfyUI。"""
    logging.basicConfig(level=logging.INFO, format="[ArtFlow] %(levelname)s %(message)s")
    return create_app()
