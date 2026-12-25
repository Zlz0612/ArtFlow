"""任务执行器：单 worker 串行执行生成任务。

为什么串行：8GB 显存的机器上 ComfyUI 同一时刻只能放下一套模型，并发提交只会互相挤占显存、
反复加载模型，总耗时反而更长。任务之间调用 ComfyUI /free，把显存还给 UE 编辑器。

每一步用 TimingStore.timed() 记录耗时，步骤名：
    queue_wait        提交 → worker 开始处理（排队时间）
    preflight         检查模型 / 节点是否就绪
    preprocess        （概念图）深度图自动拉伸对比度
    upload_inputs     控制图、风格参考图上传到 ComfyUI
    comfyui_generate  提交工作流 → 出图完成（含模型加载）
    download_outputs  从 ComfyUI 取回结果
    pbr_derive        （贴图）推导法线 / ORM + 接缝评分
    write_exchange    写到交换目录 + manifest.json
P3 图生 3D（kind=mesh）额外的步骤：
    meshgen_generate  提交 meshgen → 拿到网格（含模型加载、抠图；note 里有后端和显存峰值）
    meshgen_download  下载 GLB 和抠图后的输入
    blender_process   清理 / 减面 / UV / 烘焙 / 碰撞 / LOD / 导出 FBX（note 里有每步面数和 UV 重叠）
    texture_views     （多角度贴图）四视角深度 / 线稿拼成控制图并上传
    comfyui_generate  （多角度贴图）四视角一次画完
    texture_project   （多角度贴图）逐像素投回低模 UV（note 里有画到的像素占比）
    texture_pack      Pillow：法线 OpenGL→DirectX、打包 ORM、BaseColor 统一尺寸
P4 特效序列帧（kind=vfx）额外的步骤：
    drive_frames      程序化生成驱动帧（周期噪声，首尾循环）并以网格图上传
    comfyui_generate  分块图生图（note 里有每块耗时）；整批共享同一份初始噪声
    flipbook_pack     驱动遮罩压黑背景 → 裁边对齐 → 亮度转 Alpha → 拼图集 + 预览 GIF
P6 批量出图（kind=concept_txt）：preflight → upload_inputs（风格参考）→ comfyui_generate → download_outputs
    → write_exchange；审核等待记为 review_wait，UE 后台入库记为 ue_autoimport。
UE 侧的 ue_capture / ue_upload / ue_import 由 UE 通过 POST /jobs/{id}/timings 回报。
"""

from __future__ import annotations

import asyncio
import io
import json
import logging
import random
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx
from PIL import Image

from . import mesh as meshlib
from . import flipbook, multiview, pbr, refs, texture_models, vfx_drive
from .comfy import ComfyClient, ComfyError
from .config import Settings
from .jobs import JobStore, now_iso
from .timings import TimingStore
from .workflows import (VFX_WORKFLOW, ConceptParams, ConceptTxtParams, MeshParams, RetextureParams,
                        TextureParams, VfxParams,
                        build_concept, build_concept_txt, build_texture, build_vfx_frames, load_template,
                        required_models, resolve_workflow, texture_steps)

log = logging.getLogger("artflow.runner")

INPUT_ROLES = ("depth", "lineart", "normal")


class JobCancelled(Exception):
    pass


class PreflightError(Exception):
    """模型 / 节点缺失：给出可操作的提示。"""


def new_job_id(kind: str) -> str:
    # 只用字母数字下划线：job_id 会成为 UE 里的目录名，P1 的 DIR-005 不允许连字符
    return f"{kind}_{datetime.now():%Y%m%d_%H%M%S}_{uuid.uuid4().hex[:6]}"


def _parse_iso(s: str) -> datetime:
    return datetime.fromisoformat(s)


class JobRunner:
    def __init__(self, settings: Settings, comfy: ComfyClient, jobs: JobStore,
                 store: TimingStore, meshgen: meshlib.MeshgenClient | None = None,
                 blender: meshlib.BlenderClient | None = None) -> None:
        self.settings, self.comfy, self.jobs, self.store = settings, comfy, jobs, store
        self.meshgen = meshgen or meshlib.MeshgenClient(settings.meshgen_url, settings.meshgen_token)
        self.blender = blender or meshlib.BlenderClient(settings.blender_url)
        self.queue: asyncio.Queue[str] = asyncio.Queue()
        self.current: str | None = None
        self._cancel: set[str] = set()
        self._task: asyncio.Task | None = None

    # ------------------------------------------------------------ 生命周期
    async def start(self) -> None:
        for job_id in self.jobs.recover_after_restart():
            self.queue.put_nowait(job_id)
        self._task = asyncio.create_task(self._loop(), name="artflow-runner")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass

    def job_dir(self, job_id: str) -> Path:
        return Path(self.settings.exchange_dir) / "jobs" / job_id

    # ------------------------------------------------------------ 提交 / 取消
    def submit(self, kind: str, params: dict[str, Any], inputs: dict[str, bytes] | None = None,
               job_id: str | None = None, batch_id: str | None = None, review: str | None = None) -> dict:
        """job_id 不传就自动生成；批量出图传确定性的 job_id（见 batch.py），调用方负责去重。"""
        job_id = job_id or new_job_id(kind)
        if params.get("seed") is None:
            params["seed"] = random.randint(0, 2**31 - 1)
        # 输入先落盘再入队：orchestrator 重启后 queued 任务还能继续跑
        if inputs:
            in_dir = self.job_dir(job_id) / "inputs"
            in_dir.mkdir(parents=True, exist_ok=True)
            for role, data in inputs.items():
                (in_dir / (role if "." in role else f"{role}.png")).write_bytes(data)
        job = self.jobs.create(job_id, kind, params.get("asset", ""), params, batch_id, review)
        self.queue.put_nowait(job_id)
        return job

    def requeue(self, job_id: str, params: dict[str, Any] | None = None) -> dict:
        """同一个 job_id 重新排队（批量出图的单张重跑 / 打回重画）。旧产物会被新结果覆盖。"""
        fields: dict[str, Any] = dict(status="queued", created_at=now_iso(), started_at=None, ended_at=None,
                                      error=None, outputs=[], workflow=None, imported_at=None,
                                      import_info=None, claimed_by=None, claimed_at=None,
                                      import_attempts=0, import_error=None)
        job = self.jobs.get(job_id)
        if job and job.get("batch_id"):
            fields.update(review="pending", reviewed_at=None)
        if params is not None:
            fields["params"] = params
        self.jobs.update(job_id, **fields)
        self.queue.put_nowait(job_id)
        return self.jobs.get(job_id)

    async def cancel(self, job_id: str) -> str:
        job = self.jobs.get(job_id)
        if job is None:
            raise KeyError(job_id)
        if job["status"] == "queued":
            self.jobs.update(job_id, status="cancelled", ended_at=now_iso(), error="用户取消")
            return "cancelled"
        if job["status"] == "running":
            self._cancel.add(job_id)
            try:
                await self.comfy.interrupt()
            except httpx.HTTPError as exc:
                log.warning("调用 /interrupt 失败: %s", exc)
            return "cancelling"
        return job["status"]

    def _check_cancel(self, job_id: str) -> None:
        if job_id in self._cancel:
            raise JobCancelled()

    # ------------------------------------------------------------ 主循环
    async def _loop(self) -> None:
        while True:
            job_id = await self.queue.get()
            try:
                await self.run_job(job_id)
            except Exception:  # noqa: BLE001  worker 不能因为单个任务挂掉
                log.exception("任务 %s 执行器异常", job_id)
            finally:
                self.queue.task_done()

    async def run_job(self, job_id: str) -> None:
        job = self.jobs.get(job_id)
        if job is None or job["status"] != "queued":
            return
        asset = job["asset"]
        started = now_iso()
        wait_s = (_parse_iso(started) - _parse_iso(job["created_at"])).total_seconds()
        self.store.record(job_id=job_id, step="queue_wait", asset=asset, started_at=job["created_at"],
                          ended_at=started, duration_s=max(wait_s, 0.0), ok=True)
        self.jobs.update(job_id, status="running", started_at=started)
        self.current = job_id
        try:
            if job["kind"] == "concept":
                outputs, workflow = await self._run_concept(job)
            elif job["kind"] == "texture":
                outputs, workflow = await self._run_texture(job)
            elif job["kind"] == "concept_txt":
                outputs, workflow = await self._run_concept_txt(job)
            elif job["kind"] == "mesh":
                outputs, workflow = await self._run_mesh(job)
            elif job["kind"] == "retexture":
                outputs, workflow = await self._run_retexture(job)
            elif job["kind"] == "vfx":
                outputs, workflow = await self._run_vfx(job)
            else:
                raise ValueError(f"未知任务类型 {job['kind']}")
            self.jobs.update(job_id, status="done", ended_at=now_iso(), outputs=outputs,
                             workflow=workflow)
        except JobCancelled:
            self.jobs.update(job_id, status="cancelled", ended_at=now_iso(), error="用户取消")
        except Exception as exc:  # noqa: BLE001
            status = "cancelled" if job_id in self._cancel else "failed"
            self.jobs.update(job_id, status=status, ended_at=now_iso(),
                             error=f"{type(exc).__name__}: {exc}")
            if status == "failed":
                log.warning("任务 %s 失败: %s", job_id, exc)
        finally:
            self.current = None
            self._cancel.discard(job_id)
            try:
                await self.comfy.free()
            except httpx.HTTPError as exc:
                log.warning("调用 /free 失败: %s", exc)

    # ------------------------------------------------------------ 公共步骤
    async def _preflight(self, job_id: str, asset: str, wf: dict[str, Any]) -> None:
        with self.store.timed(job_id, "preflight", asset):
            missing_nodes = []
            for cls in sorted({n["class_type"] for n in wf.values()}):
                if not await self.comfy.object_info(cls):
                    missing_nodes.append(cls)
            if missing_nodes:
                raise PreflightError(f"ComfyUI 缺少节点 {missing_nodes}：请重新构建 comfyui 镜像"
                                     "（Run-ArtFlow.ps1 -Mode Build）")
            missing = []
            for cls, key, filename in required_models(wf):
                options = await self.comfy.list_options(cls, key) or []
                if filename not in options:
                    missing.append(filename)
            if missing:
                raise PreflightError(f"ComfyUI 缺少模型 {missing}：先运行 Run-ArtFlow.ps1 -Mode Models")

    async def _queue_and_wait(self, job_id: str, wf: dict[str, Any], deadline: float) -> dict[str, Any]:
        """提交一个工作流并等它完成；分段等待，便于中途响应取消。"""
        prompt_id = await self.comfy.queue_prompt(wf)
        outputs = None
        try:
            while outputs is None:
                self._check_cancel(job_id)
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise ComfyError(f"等待 ComfyUI 超时（{self.settings.job_timeout_s:.0f}s）")
                try:
                    outputs = await self.comfy.wait_for(prompt_id, min(remaining, 5.0),
                                                        poll_s=self.settings.poll_s)
                except ComfyError as exc:
                    if "超时" not in str(exc):
                        raise
        except BaseException:
            # 超时 / 取消 / 出错：把自己的 prompt 从 ComfyUI 撤掉，不留给后面的任务排队
            try:
                how = await self.comfy.cancel_prompt(prompt_id)
                log.info("任务 %s 未完成，ComfyUI prompt %s 已撤销（%s）", job_id, prompt_id, how)
            except Exception as exc:  # noqa: BLE001
                log.warning("撤销 ComfyUI prompt %s 失败: %s", prompt_id, exc)
            raise
        self._check_cancel(job_id)
        return outputs

    @staticmethod
    def _output_images(outputs: dict[str, Any]) -> list[dict[str, Any]]:
        return [img for node in outputs.values() for img in node.get("images", [])
                if img.get("type") == "output"]

    async def _download(self, images: list[dict[str, Any]]) -> list[bytes]:
        return [await self.comfy.get_image(i["filename"], i.get("subfolder", ""), "output")
                for i in images]

    async def _generate(self, job_id: str, asset: str, wf: dict[str, Any], note: str) -> list[bytes]:
        with self.store.timed(job_id, "comfyui_generate", asset) as t:
            t.note = note
            outputs = await self._queue_and_wait(job_id, wf,
                                                 time.monotonic() + self.settings.job_timeout_s)
        with self.store.timed(job_id, "download_outputs", asset):
            images = self._output_images(outputs)
            if not images:
                raise ComfyError("工作流没有输出图片")
            return await self._download(images)

    def _write_exchange(self, job: dict, workflow: str, files: dict[str, bytes],
                        outputs: list[dict], meta: dict, extra: dict | None = None) -> list[dict]:
        with self.store.timed(job["job_id"], "write_exchange", job["asset"]):
            out_dir = self.job_dir(job["job_id"])
            out_dir.mkdir(parents=True, exist_ok=True)
            for name, data in files.items():
                (out_dir / name).write_bytes(data)
            for o in outputs:
                o["path"] = f"jobs/{job['job_id']}/{o['file']}"
            manifest = {"job_id": job["job_id"], "kind": job["kind"], "asset": job["asset"],
                        "workflow": workflow, "outputs": outputs, "metadata": meta,
                        "created_at": job["created_at"], "finished_at": now_iso(), **(extra or {})}
            (out_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2),
                                                   "utf-8")
        return outputs

    def _base_meta(self, job: dict, workflow: str, model_note: str | None) -> dict[str, str]:
        p = job["params"]
        meta = {
            "ArtFlow.Prompt": p["prompt"], "ArtFlow.Seed": str(p["seed"]),
            "ArtFlow.Workflow": workflow, "ArtFlow.JobId": job["job_id"],
            "ArtFlow.Model": self.settings.image_ckpt, "ArtFlow.Machine": self.settings.machine,
            "ArtFlow.Profile": self.settings.profile,
        }
        if model_note:
            meta["ArtFlow.Note"] = model_note
        return meta

    # ------------------------------------------------------------ 概念图
    async def _run_concept(self, job: dict) -> tuple[list[dict], str]:
        job_id, asset = job["job_id"], job["asset"]
        p = ConceptParams(**job["params"])
        workflow, fallback = resolve_workflow(self.settings, "concept")
        template = load_template(self.settings, workflow)
        style_name, style_bytes = refs.resolve(self.settings.refs_dir, p.style_ref)
        if style_name == refs.PLACEHOLDER and p.style_ref != refs.PLACEHOLDER:
            p.style_weight = min(p.style_weight, refs.PLACEHOLDER_WEIGHT)

        in_dir = self.job_dir(job_id) / "inputs"
        sub = f"artflow/{job_id}"
        # 先按「占位路径」构建一次工作流做 preflight，避免模型缺失时白白上传
        probe = build_concept(template, self.settings, p, p.seed, {r: "x.png" for r in INPUT_ROLES},
                              "x.png" if style_bytes else None, job_id)
        await self._preflight(job_id, asset, probe)

        with self.store.timed(job_id, "preprocess", asset) as t:
            controls = {r: (in_dir / f"{r}.png").read_bytes() for r in INPUT_ROLES
                        if (in_dir / f"{r}.png").exists()}
            if "depth" in controls:
                controls["depth"], t.note = await asyncio.to_thread(pbr.autolevel_depth, controls["depth"])

        with self.store.timed(job_id, "upload_inputs", asset) as t:
            uploaded = {}
            for role, data in controls.items():
                uploaded[role] = await self.comfy.upload_image(data, f"{role}.png", sub)
            if "depth" not in uploaded or "lineart" not in uploaded:
                raise ValueError("概念图任务需要 depth 和 lineart 两张控制图")
            style_path = None
            if style_bytes:
                style_path = await self.comfy.upload_image(style_bytes, "style.png", sub)
            t.note = f"{len(uploaded)} 张控制图 + 风格参考 {style_name or '无'}"

        wf = build_concept(template, self.settings, p, p.seed, uploaded, style_path, job_id)
        w = p.width or self.settings.gen_width
        h = p.height or self.settings.gen_height
        note = (f"{w}x{h} steps={p.steps or self.settings.gen_steps} seed={p.seed} "
                f"style={style_name or 'none'}@{p.style_weight if style_name else 0}")
        images = await self._generate(job_id, asset, wf, note)

        name = f"T_{asset}_Concept_D"
        meta = self._base_meta(job, workflow, fallback)
        meta["ArtFlow.StyleRef"] = style_name or "none"
        meta["ArtFlow.Controls"] = (f"depth={p.depth_strength} lineart={p.lineart_strength} "
                                    f"normal={p.normal_strength}")
        outputs = [{"role": "concept", "file": f"{name}.png", "name": name, "usage": "diffuse"}]
        files = {f"{name}.png": images[0]}
        return self._write_exchange(job, workflow, files, outputs, meta), workflow

    # ------------------------------------------------------------ P6 纯文本概念图（批量出图里的一张）
    async def _run_concept_txt(self, job: dict) -> tuple[list[dict], str]:
        job_id, asset = job["job_id"], job["asset"]
        p = ConceptTxtParams(**job["params"])
        workflow, fallback = resolve_workflow(self.settings, "concept_txt")
        template = load_template(self.settings, workflow)
        style_name, style_bytes = refs.resolve(self.settings.refs_dir, p.style_ref)
        if style_name == refs.PLACEHOLDER and p.style_ref != refs.PLACEHOLDER:
            # 没有真正的风格参考时，占位图只做很弱的统一，避免把灰色占位图的「风格」画进去
            p.style_weight = min(p.style_weight, refs.PLACEHOLDER_WEIGHT)
        probe = build_concept_txt(template, self.settings, p, p.seed, "x.png" if style_bytes else None, job_id)
        await self._preflight(job_id, asset, probe)

        style_path = None
        if style_bytes:
            with self.store.timed(job_id, "upload_inputs", asset) as t:
                style_path = await self.comfy.upload_image(style_bytes, "style.png", f"artflow/{job_id}")
                t.note = f"风格参考 {style_name}"
        wf = build_concept_txt(template, self.settings, p, p.seed, style_path, job_id)
        w, h = p.width or self.settings.gen_width, p.height or self.settings.gen_height
        note = (f"{w}x{h} steps={p.steps or self.settings.gen_steps} seed={p.seed} "
                f"style={style_name or 'none'}@{p.style_weight if style_name else 0}")
        images = await self._generate(job_id, asset, wf, note)

        name = f"T_{asset}_Concept_D"
        meta = self._base_meta(job, workflow, fallback)
        meta["ArtFlow.Prompt"] = p.full_prompt()
        meta["ArtFlow.StyleRef"] = style_name or "none"
        meta["ArtFlow.BatchId"] = p.batch_id
        meta["ArtFlow.Item"] = p.item_name or asset
        if p.note_zh:
            meta["ArtFlow.ItemNote"] = p.note_zh
        batch = self.jobs.get_batch(p.batch_id) if p.batch_id else None
        if batch and batch.get("requirement"):
            meta["ArtFlow.Requirement"] = batch["requirement"][:500]
        outputs = [{"role": "concept", "file": f"{name}.png", "name": name, "usage": "diffuse"}]
        files = {f"{name}.png": images[0]}
        return self._write_exchange(job, workflow, files, outputs, meta), workflow

    # ------------------------------------------------------------ 无缝贴图
    async def _run_texture(self, job: dict) -> tuple[list[dict], str]:
        job_id, asset = job["job_id"], job["asset"]
        p = TextureParams(**job["params"])
        workflow, fallback = resolve_workflow(self.settings, "texture")
        model = texture_models.resolve(self.settings, p.model)
        steps, cfg = texture_steps(self.settings, p, model), p.cfg if p.cfg is not None else model.cfg
        template = load_template(self.settings, workflow)
        wf = build_texture(template, self.settings, p, p.seed, job_id)
        await self._preflight(job_id, asset, wf)

        w = p.width or self.settings.gen_width
        h = p.height or self.settings.gen_height
        note = f"{w}x{h} model={model.key} steps={steps} cfg={cfg} seed={p.seed}"
        images = await self._generate(job_id, asset, wf, note)

        with self.store.timed(job_id, "pbr_derive", asset) as t:
            opt = pbr.PbrOptions(normal_strength=p.normal_strength, roughness_base=p.roughness_base)
            derived = await asyncio.to_thread(pbr.derive, images[0], opt)
            t.note = f"seam_score={derived['seam_score']}（≈1 无缝，>1.5 有明显接缝）"

        base = f"T_{asset}"
        outputs = [
            {"role": "basecolor", "file": f"{base}_D.png", "name": f"{base}_D", "usage": "diffuse"},
            {"role": "normal", "file": f"{base}_N.png", "name": f"{base}_N", "usage": "normal"},
            {"role": "orm", "file": f"{base}_ORM.png", "name": f"{base}_ORM", "usage": "orm"},
            {"role": "debug_height", "file": "height_debug.png", "name": "", "usage": "debug"},
        ]
        files = {f"{base}_D.png": images[0], f"{base}_N.png": derived["normal"],
                 f"{base}_ORM.png": derived["orm"], "height_debug.png": derived["height"]}
        meta = self._base_meta(job, workflow, fallback)
        meta["ArtFlow.SeamScore"] = str(derived["seam_score"])
        meta["ArtFlow.PbrMethod"] = "heuristic-from-albedo"
        # 记实际用的底模和采样参数，_base_meta 里写的是档位默认底模
        meta["ArtFlow.Model"] = model.ckpt
        meta["ArtFlow.ModelName"] = model.label
        meta["ArtFlow.Sampling"] = f"steps={steps} cfg={cfg} {model.sampler}/{model.scheduler}"
        if model.style_prompt:
            meta["ArtFlow.StylePrompt"] = model.style_prompt
        if p.compare_id:
            meta["ArtFlow.CompareId"] = p.compare_id
        return self._write_exchange(job, workflow, files, outputs, meta), workflow

    # ------------------------------------------------------------ 图生 3D
    async def _run_mesh(self, job: dict) -> tuple[list[dict], str]:
        job_id, asset = job["job_id"], job["asset"]
        p = MeshParams(**job["params"])
        st = self.settings
        concept = (self.job_dir(job_id) / "inputs" / "concept.png").read_bytes()
        work = Path(st.work_dir) / job_id
        work.mkdir(parents=True, exist_ok=True)
        name = f"SM_{asset}"

        with self.store.timed(job_id, "preflight", asset) as t:
            try:
                mh = await self.meshgen.health()
            except httpx.HTTPError as exc:
                raise meshlib.ServiceError(f"连不上 meshgen（{st.meshgen_url}）：{exc}。本机模式先 "
                                           "Run-ArtFlow.ps1 -Mode Run；远端模式检查 .env 的 MESHGEN_URL") from exc
            try:
                bh = await self.blender.health()
            except httpx.HTTPError as exc:
                raise meshlib.ServiceError(f"连不上 blender 服务（{st.blender_url}）：{exc}") from exc
            backend = mh.get("backend", "unknown")
            t.note = (f"meshgen={backend} url={st.meshgen_url} offload={mh.get('offload')} "
                      f"blender={bh.get('blender')} coacd={bh.get('coacd')}")
            if mh.get("fake"):
                t.note += " [fake 测试后端，结果不是真实生成]"
            # ComfyUI 和 meshgen 在同一张卡上时，先把 ComfyUI 的模型请出显存
            try:
                await self.comfy.free()
            except httpx.HTTPError:
                pass
        multi = p.texture_mode == "multiview"
        if multi:      # 缺模型 / 缺节点要在出模之前就报，别等跑了两分钟才失败
            await self._preflight(job_id, asset, self._multiview_workflow(p, job_id, 1024, 1024, {
                "depth": "x.png", "lineart": "x.png"}, None if p.texture_style == "none" else "x.png")[0])

        mg_task = None

        def check_cancel() -> None:
            self._check_cancel(job_id)

        with self.store.timed(job_id, "meshgen_generate", asset) as t:
            mg_task = await self.meshgen.submit(concept, {
                "seed": p.seed, "steps": p.steps, "guidance_scale": p.guidance_scale,
                "octree_resolution": p.octree_resolution, "num_chunks": p.num_chunks, "bg_mode": p.bg_mode})
            try:
                res = await meshlib.poll(self.meshgen.status, mg_task, st.mesh_timeout_s, st.poll_s * 2,
                                         check_cancel)
            except JobCancelled:
                await self.meshgen.cancel(mg_task)
                raise
            if res["status"] != "done":
                raise meshlib.ServiceError(f"meshgen 失败：{res.get('error')}")
            ms = res["stats"]
            t.note = (f"{ms.get('backend')} faces={ms.get('faces')} bg={ms.get('bg_method')}:{ms.get('bg_s')}s "
                      f"load={ms.get('load_s')}s gen={ms.get('generate_s')}s post={ms.get('postprocess_s')}s "
                      f"export={ms.get('export_s')}s offload={ms.get('offload')} "
                      f"peak_alloc={ms.get('peak_allocated_mb')}MB peak_reserved={ms.get('peak_reserved_mb')}MB "
                      f"device_used_after={ms.get('mem_after', {}).get('device_used_mb')}MB")

        with self.store.timed(job_id, "meshgen_download", asset):
            (work / "mesh.glb").write_bytes(await self.meshgen.file(mg_task, "mesh.glb"))
            (work / "input.png").write_bytes(await self.meshgen.file(mg_task, "input.png"))

        with self.store.timed(job_id, "blender_process", asset) as t:
            bl_task = await self.blender.submit({
                "job_dir": job_id, "input": "mesh.glb", "concept": "input.png", "name": name,
                "params": {"target_tris": p.target_tris, "target_height_m": p.target_height_m,
                           "lods": ",".join(str(r) for r in p.lods), "collision": p.collision,
                           "max_hulls": p.max_hulls, "texture_size": p.texture_size,
                           "bake_samples": p.bake_samples, "views": multi}})
            res = await meshlib.poll(self.blender.status, bl_task, st.mesh_timeout_s, st.poll_s * 2,
                                     check_cancel)
            report = res.get("report") or {}
            if res["status"] != "done":
                tail = " | ".join((res.get("log_tail") or [])[-4:])
                raise meshlib.ServiceError(f"Blender 处理失败：{res.get('error')}；日志末尾：{tail}")
            t.note = "; ".join(
                f"{r['step']}={r['duration_s']}s" + (f" tris={r['tris']}" if "tris" in r else "")
                + (f" uv_overlap={r['uv_overlap']}" if "uv_overlap" in r else "")
                for r in report.get("steps", []))

        bdir = work / "blender"
        bake = report.get("bake", {})
        files_in = bake.get("files", {})
        base_png = (bdir / files_in["basecolor"]).read_bytes()
        sheet = None
        if multi:
            base_png, sheet, mv_info = await self._multiview_basecolor(job_id, asset, p, bdir / "mv_views.npz",
                                                                       (work / "input.png").read_bytes())
            bake = {**bake, "basecolor_source": "multiview", "multiview": mv_info}
        with self.store.timed(job_id, "texture_pack", asset) as t:
            size = p.texture_size
            d = await asyncio.to_thread(meshlib.basecolor, base_png, size)
            n = await asyncio.to_thread(meshlib.normal_gl_to_dx, (bdir / files_in["normal"]).read_bytes())
            orm = await asyncio.to_thread(meshlib.pack_orm, (bdir / files_in["ao"]).read_bytes(), size,
                                          p.roughness, p.metallic)
            black = await asyncio.to_thread(meshlib.black_ratio, d)
            t.note = (f"{size}px normal: opengl→directx（翻转 G）ORM=AO烘焙/粗糙度{p.roughness}/金属度{p.metallic}"
                      f" basecolor={bake.get('basecolor_source')} basecolor_black={black:.1%}")
            if black > 0.2:
                t.note += "（偏高：检查概念图投影 / 烘焙覆盖）"

        tex = f"T_{asset}"
        outputs = [{"role": "mesh", "file": f"{name}.fbx", "name": name, "usage": "static_mesh"}]
        files = {f"{name}.fbx": (bdir / f"{name}.fbx").read_bytes()}
        for lod in report.get("lods", []):
            outputs.append({"role": "lod", "lod": lod["lod"], "file": lod["file"], "name": "",
                            "usage": "lod", "tris": lod["tris"]})
            files[lod["file"]] = (bdir / lod["file"]).read_bytes()
        outputs += [
            {"role": "basecolor", "file": f"{tex}_D.png", "name": f"{tex}_D", "usage": "diffuse"},
            {"role": "normal", "file": f"{tex}_N.png", "name": f"{tex}_N", "usage": "normal"},
            {"role": "orm", "file": f"{tex}_ORM.png", "name": f"{tex}_ORM", "usage": "orm"},
            {"role": "concept_input", "file": "concept_input.png", "name": "", "usage": "debug"},
            {"role": "mesh_report", "file": "mesh_report.json", "name": "", "usage": "debug"},
        ]
        files.update({f"{tex}_D.png": d, f"{tex}_N.png": n, f"{tex}_ORM.png": orm,
                      "concept_input.png": (work / "input.png").read_bytes(),
                      "mesh_report.json": (bdir / "report.json").read_bytes()})
        if sheet:
            outputs.append({"role": "multiview_sheet", "file": "multiview_sheet.png", "name": "", "usage": "debug"})
            files["multiview_sheet.png"] = sheet
        workflow = f"image_to_3d:{ms.get('backend')}+blender"
        source = job["params"].get("source_job") or "upload"
        meta = {
            "ArtFlow.Prompt": p.prompt or f"image-to-3d from {source}",
            "ArtFlow.Seed": str(p.seed), "ArtFlow.Workflow": workflow, "ArtFlow.JobId": job_id,
            "ArtFlow.Model": str(ms.get("backend")), "ArtFlow.Machine": st.machine,
            "ArtFlow.Profile": st.profile, "ArtFlow.SourceJob": source,
            "ArtFlow.NormalConvention": "directx",
            "ArtFlow.Collision": p.collision, "ArtFlow.TargetTris": str(p.target_tris),
            "ArtFlow.HeightM": str(p.target_height_m),
            "ArtFlow.BaseColorSource": str(bake.get("basecolor_source")),
            "ArtFlow.PeakVramMB": str(ms.get("peak_reserved_mb")),
        }
        if multi:
            meta.update({"ArtFlow.TexturePrompt": mv_info["prompt"], "ArtFlow.TextureStyle": mv_info["style"],
                         "ArtFlow.TextureModel": st.image_ckpt,
                         "ArtFlow.TexturePaintedRatio": str(mv_info["painted_ratio"])})
        extra = {"mesh": {"normal_convention": "directx", "lods": report.get("lods", []),
                          "final": report.get("final", {}), "warnings": report.get("warnings", []),
                          "meshgen_stats": ms, "bake": {k: v for k, v in bake.items() if k != "files"}}}
        return self._write_exchange(job, workflow, files, outputs, meta, extra), workflow

    # ------------------------------------------------------------ 给已有模型画贴图
    async def _run_retexture(self, job: dict) -> tuple[list[dict], str]:
        job_id, asset = job["job_id"], job["asset"]
        p = RetextureParams(**job["params"])
        st = self.settings
        in_dir = self.job_dir(job_id) / "inputs"
        concept = (in_dir / "concept.png").read_bytes() if (in_dir / "concept.png").is_file() else None
        work = Path(st.work_dir) / job_id
        work.mkdir(parents=True, exist_ok=True)
        (work / "model.fbx").write_bytes((in_dir / "model.fbx").read_bytes())
        await self._preflight(job_id, asset, self._multiview_workflow(p, job_id, 1024, 1024, {
            "depth": "x.png", "lineart": "x.png"}, None if p.texture_style == "none" else "x.png")[0])

        with self.store.timed(job_id, "blender_process", asset) as t:
            try:
                task = await self.blender.submit({"job_dir": job_id, "input": "model.fbx", "name": f"SM_{asset}",
                                                  "params": {"texture_only": True}})
            except httpx.HTTPError as exc:
                raise meshlib.ServiceError(f"连不上 blender 服务（{st.blender_url}）：{exc}") from exc
            res = await meshlib.poll(self.blender.status, task, st.mesh_timeout_s, st.poll_s * 2,
                                     lambda: self._check_cancel(job_id))
            if res["status"] != "done":
                raise meshlib.ServiceError(f"{res.get('error')}")
            steps = (res.get("report") or {}).get("steps", [])
            t.note = "; ".join(f"{r['step']}={r['duration_s']}s" for r in steps)
            uv = next((r for r in steps if r["step"] == "check_uv"), {})

        base, sheet, info = await self._multiview_basecolor(job_id, asset, p, work / "blender" / "mv_views.npz",
                                                            concept)
        tex = f"T_{asset}_D"
        outputs = [{"role": "basecolor", "file": f"{tex}.png", "name": tex, "usage": "diffuse"},
                   {"role": "multiview_sheet", "file": "multiview_sheet.png", "name": "", "usage": "debug"}]
        workflow = "retexture:multiview+blender"
        meta = {**self._base_meta(job, workflow, None), "ArtFlow.SourceJob": p.source_job or "",
                "ArtFlow.BaseColorSource": "multiview", "ArtFlow.TexturePrompt": info["prompt"],
                "ArtFlow.TextureStyle": info["style"], "ArtFlow.TexturePaintedRatio": str(info["painted_ratio"])}
        extra = {"retexture": {**info, "uv": {k: v for k, v in uv.items() if k.startswith("uv_")}}}
        return self._write_exchange(job, workflow, {f"{tex}.png": base, "multiview_sheet.png": sheet}, outputs,
                                    meta, extra), workflow

    def _multiview_workflow(self, p: MeshParams | RetextureParams, job_id: str, width: int, height: int,
                            images: dict[str, str], style: str | None) -> tuple[dict[str, Any], ConceptParams]:
        """多角度贴图复用概念图工作流（depth + lineart ControlNet，可选 IPAdapter），只换控制图和提示词。"""
        workflow, _ = resolve_workflow(self.settings, "concept")
        cp = ConceptParams(prompt=multiview.build_prompt(p.prompt, p.asset, p.texture_prompt),
                           negative=multiview.NEGATIVE, asset=p.asset, seed=p.seed, width=width, height=height,
                           style_weight=p.texture_style_weight, depth_strength=0.8, lineart_strength=0.6)
        return build_concept(load_template(self.settings, workflow), self.settings, cp, p.seed, images, style,
                             job_id), cp

    async def _multiview_basecolor(self, job_id: str, asset: str, p: MeshParams | RetextureParams, npz: Path,
                                   concept: bytes | None) -> tuple[bytes, bytes, dict[str, Any]]:
        """返回 (BaseColor PNG, 四视角拼图 PNG, 信息)。"""
        # 出模刚用完显卡，先让 meshgen 卸载，SDXL 才放得下
        try:
            await self.meshgen.free()
        except httpx.HTTPError as exc:
            log.warning("meshgen /v1/free 失败: %s", exc)
        with self.store.timed(job_id, "texture_views", asset) as t:
            views = await asyncio.to_thread(multiview.load, npz)
            depth, line, (w, h) = await asyncio.to_thread(multiview.control_images, views)
            sub = f"artflow/{job_id}"
            up = {"depth": await self.comfy.upload_image(depth, "mv_depth.png", sub),
                  "lineart": await self.comfy.upload_image(line, "mv_line.png", sub)}
            style_bytes = None
            if p.texture_style == "concept":
                style_bytes = await asyncio.to_thread(multiview.on_grey, concept)
            elif p.texture_style != "none":
                style_bytes = refs.resolve(self.settings.refs_dir, p.texture_style)[1]
            style = await self.comfy.upload_image(style_bytes, "mv_style.png", sub) if style_bytes else None
            t.note = f"{w}x{h} grid={'x'.join(str(int(x)) for x in views['grid'])} style={p.texture_style}"
        wf, cp = self._multiview_workflow(p, job_id, w, h, up, style)
        note = f"multiview {w}x{h} seed={p.seed} style={p.texture_style}@{p.texture_style_weight if style else 0}"
        sheet = (await self._generate(job_id, asset, wf, note))[0]
        with self.store.timed(job_id, "texture_project", asset) as t:
            png, stats = await asyncio.to_thread(multiview.project, views, sheet, p.texture_size)
            t.note = f"painted={stats['painted_ratio']:.1%} view_share={stats['view_share']}"
        self._check_cancel(job_id)
        return png, sheet, {**stats, "prompt": cp.prompt, "style": p.texture_style}

    # ------------------------------------------------------------ 特效序列帧
    async def _run_vfx(self, job: dict) -> tuple[list[dict], str]:
        job_id, asset = job["job_id"], job["asset"]
        p = VfxParams(**job["params"]).resolved()
        st = self.settings
        template = load_template(st, VFX_WORKFLOW)
        cols, rows = flipbook.auto_layout(p.frames)
        sub = f"artflow/{job_id}"
        probe = build_vfx_frames(template, st, p, p.seed, "x.png", cols, rows, 0, p.chunk, job_id)
        await self._preflight(job_id, asset, probe)

        with self.store.timed(job_id, "drive_frames", asset) as t:
            drive = await asyncio.to_thread(vfx_drive.generate, p.preset, p.frames, p.frame_size, p.drive_seed)
            grid = await asyncio.to_thread(vfx_drive.to_grid_png, drive.frames, cols)
            drive_path = await self.comfy.upload_image(grid, "drive.png", sub)
            t.note = f"{p.preset} {p.frames} 帧 {p.frame_size}px 网格 {cols}x{rows} drive_seed={p.drive_seed}"

        frames_png: list[bytes] = []
        with self.store.timed(job_id, "comfyui_generate", asset) as t:
            deadline = time.monotonic() + st.job_timeout_s
            chunk_notes = []
            for start in range(0, p.frames, p.chunk):
                count = min(p.chunk, p.frames - start)
                t0 = time.monotonic()
                wf = build_vfx_frames(template, st, p, p.seed, drive_path, cols, rows, start, count, job_id)
                outputs = await self._queue_and_wait(job_id, wf, deadline)
                images = sorted(self._output_images(outputs), key=lambda i: i["filename"])
                if len(images) != count:
                    raise ComfyError(f"第 {start} 帧起的分块应输出 {count} 张，实际 {len(images)} 张")
                frames_png += await self._download(images)
                chunk_notes.append(f"{time.monotonic() - t0:.1f}")
            t.note = (f"{p.frames} 帧 × {p.frame_size}px steps={p.steps} denoise={p.denoise} "
                      f"cn={p.control_strength} seed={p.seed} chunk={p.chunk} 每块耗时(s)={','.join(chunk_notes)}")

        with self.store.timed(job_id, "flipbook_pack", asset) as t:
            if p.mask_with_drive:
                frames = [await asyncio.to_thread(vfx_drive.masked, f, m) for f, m in zip(frames_png, drive.masks)]
            else:
                frames = [Image.open(io.BytesIO(f)).convert("RGB") for f in frames_png]
            opts = flipbook.PackOptions(
                cols=cols, rows=rows, cell=p.cell, padding=p.padding, alpha=p.alpha, color=p.color,
                temporal_smooth=p.temporal_smooth, fps=p.fps, loop=True, max_atlas=p.max_atlas,
                extra={"blend": p.blend, "preset": p.preset, "job_id": job_id})
            atlas, fmeta = await asyncio.to_thread(flipbook.pack, frames, opts)
            gif = await asyncio.to_thread(vfx_drive.preview_gif, frames, p.fps)
            t.note = (f"{fmeta['cols']}x{fmeta['rows']} cell={fmeta['cell']} atlas={fmeta['atlas_width']}"
                      f" alpha={p.alpha} color={p.color} smooth={p.temporal_smooth} "
                      f"相邻帧差={fmeta['frame_diff_mean']} 首尾差={fmeta['loop_seam_diff']}")

        tex = f"T_{asset}_Flipbook_D"
        outputs = [
            {"role": "flipbook", "file": f"{tex}.png", "name": tex, "usage": "vfx"},
            {"role": "flipbook_meta", "file": "flipbook.json", "name": "", "usage": "debug"},
            {"role": "preview", "file": "preview.gif", "name": "", "usage": "debug"},
            {"role": "drive", "file": "drive_grid.png", "name": "", "usage": "debug"},
        ]
        files = {f"{tex}.png": atlas, "flipbook.json": json.dumps(fmeta, ensure_ascii=False, indent=2).encode(),
                 "preview.gif": gif, "drive_grid.png": grid}
        job = {**job, "params": {**job["params"], "prompt": p.full_prompt()}}
        meta = self._base_meta(job, VFX_WORKFLOW, None)
        meta.update({
            "ArtFlow.VfxPreset": p.preset, "ArtFlow.DriveSeed": str(p.drive_seed),
            "ArtFlow.Flipbook": f"{fmeta['cols']}x{fmeta['rows']} frames={fmeta['frames']} fps={fmeta['fps']}",
            "ArtFlow.Blend": p.blend, "ArtFlow.Denoise": str(p.denoise),
        })
        extra = {"flipbook": fmeta}
        return self._write_exchange(job, VFX_WORKFLOW, files, outputs, meta, extra), VFX_WORKFLOW
