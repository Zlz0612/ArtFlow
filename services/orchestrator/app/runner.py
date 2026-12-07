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
UE 侧的 ue_capture / ue_upload / ue_import 由 UE 通过 POST /jobs/{id}/timings 回报。
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from . import pbr, refs
from .comfy import ComfyClient, ComfyError
from .config import Settings
from .jobs import JobStore, now_iso
from .timings import TimingStore
from .workflows import (ConceptParams, TextureParams, build_concept, build_texture, load_template,
                        required_models, resolve_workflow)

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
                 store: TimingStore) -> None:
        self.settings, self.comfy, self.jobs, self.store = settings, comfy, jobs, store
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
    def submit(self, kind: str, params: dict[str, Any], inputs: dict[str, bytes] | None = None) -> dict:
        job_id = new_job_id(kind)
        if params.get("seed") is None:
            params["seed"] = random.randint(0, 2**31 - 1)
        # 输入先落盘再入队：orchestrator 重启后 queued 任务还能继续跑
        if inputs:
            in_dir = self.job_dir(job_id) / "inputs"
            in_dir.mkdir(parents=True, exist_ok=True)
            for role, data in inputs.items():
                (in_dir / f"{role}.png").write_bytes(data)
        job = self.jobs.create(job_id, kind, params.get("asset", ""), params)
        self.queue.put_nowait(job_id)
        return job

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

    async def _generate(self, job_id: str, asset: str, wf: dict[str, Any], note: str) -> list[bytes]:
        with self.store.timed(job_id, "comfyui_generate", asset) as t:
            t.note = note
            prompt_id = await self.comfy.queue_prompt(wf)
            deadline = time.monotonic() + self.settings.job_timeout_s
            outputs = None
            # 分段等待，便于中途响应取消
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
            self._check_cancel(job_id)
        with self.store.timed(job_id, "download_outputs", asset):
            images = [img for node in outputs.values() for img in node.get("images", [])
                      if img.get("type") == "output"]
            if not images:
                raise ComfyError("工作流没有输出图片")
            return [await self.comfy.get_image(i["filename"], i.get("subfolder", ""), "output")
                    for i in images]

    def _write_exchange(self, job: dict, workflow: str, files: dict[str, bytes],
                        outputs: list[dict], meta: dict) -> list[dict]:
        with self.store.timed(job["job_id"], "write_exchange", job["asset"]):
            out_dir = self.job_dir(job["job_id"])
            out_dir.mkdir(parents=True, exist_ok=True)
            for name, data in files.items():
                (out_dir / name).write_bytes(data)
            for o in outputs:
                o["path"] = f"jobs/{job['job_id']}/{o['file']}"
            manifest = {"job_id": job["job_id"], "kind": job["kind"], "asset": job["asset"],
                        "workflow": workflow, "outputs": outputs, "metadata": meta,
                        "created_at": job["created_at"], "finished_at": now_iso()}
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

    # ------------------------------------------------------------ 无缝贴图
    async def _run_texture(self, job: dict) -> tuple[list[dict], str]:
        job_id, asset = job["job_id"], job["asset"]
        p = TextureParams(**job["params"])
        workflow, fallback = resolve_workflow(self.settings, "texture")
        template = load_template(self.settings, workflow)
        wf = build_texture(template, self.settings, p, p.seed, job_id)
        await self._preflight(job_id, asset, wf)

        w = p.width or self.settings.gen_width
        h = p.height or self.settings.gen_height
        note = f"{w}x{h} steps={p.steps or self.settings.gen_steps} seed={p.seed}"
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
        return self._write_exchange(job, workflow, files, outputs, meta), workflow
