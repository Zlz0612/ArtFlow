"""P2 生成流程（UE 侧）：选中模型 → 截图 → 上传 → 轮询 → 取回 → 导入 → 回报耗时。

线程模型（编辑器全程不卡）：
    截图 / 导入        游戏线程（必须碰 UE 对象；截图 ~0.2s，导入用 ScopedSlowTask 显示进度）
    上传 / 轮询 / 下载  后台线程（client.run_async），结果在 slate tick 回到游戏线程
    轮询节奏           slate post-tick 回调里累计时间，每 POLL_INTERVAL_S 发一次请求，上一次没回来不发下一次

UE 侧步骤耗时（ue_capture / ue_upload / ue_fetch / ue_import）在结束时 POST /jobs/{id}/timings，
和服务端步骤记在同一张表里，P7 直接汇总。

用法（Python 控制台 / 面板按钮）：
    from artflow import generate
    generate.start_concept("weathered wooden treasure chest, painterly")
    generate.start_texture("mossy cobblestone", asset="Cobble")
    generate.start_texture("mossy cobblestone", asset="Cobble", model="juggernaut")   # 指定底模
    generate.start_texture_compare("mossy cobblestone", asset="Cobble")               # 每个底模各出一套
    generate.start_mesh_from_selection(target_height_m=0.8)     # P3：选中一张概念图贴图 → 图生 3D
    generate.start_mesh(image_path="E:/ArtFlow/refs/crate.png", asset="Crate")
    generate.start_retexture("old wooden chest", source_job="concept_…")   # 给选中模型画贴图，直接贴回它身上
    generate.start_vfx("fire", "campfire flames")               # P4：一句描述 → 序列帧 → Flipbook → Niagara
"""

from __future__ import annotations

import os
import time
from datetime import datetime, timezone
from typing import Callable

import unreal

from . import client

POLL_INTERVAL_S = 2.0
TERMINAL = ("done", "failed", "cancelled")

# 正在进行的任务（防止被 GC，也给面板查当前状态）
RUNS: list["GenerationRun"] = []


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="milliseconds")


def _log(msg: str) -> None:
    unreal.log(f"[ArtFlow] {msg}")


class GenerationRun:
    """一次生成任务在 UE 侧的状态机。on_status(run) 在每次状态变化时（游戏线程）回调。"""

    def __init__(self, kind: str, params: dict, on_status: Callable[["GenerationRun"], None] | None = None,
                 auto_import: bool = True) -> None:
        self.kind, self.params = kind, params
        self.on_status = on_status
        self.auto_import = auto_import
        self.import_options: dict = {}     # 传给导入器的额外参数（P4：预览 Actor 的位置等）
        self.state = "init"          # capturing / uploading / queued / running / fetching / importing / done / failed / cancelled
        self.message = ""
        self.job: dict | None = None
        self.job_id: str | None = None
        self.capture = None
        self.target = None           # retexture：当初选中的模型
        self.import_result: dict | None = None
        self.timings: list[dict] = []
        self.t_start = time.time()
        self.t_end: float | None = None
        self._poll_handle = None
        self._poll_elapsed = 0.0
        self._poll_inflight = False

    # ------------------------------------------------------------ 状态
    def _set(self, state: str, message: str = "") -> None:
        self.state, self.message = state, message
        if state in TERMINAL and self.t_end is None:
            self.t_end = time.time()
        _log(f"[{self.job_id or self.kind}] {state} {message}".rstrip())
        if self.on_status:
            try:
                self.on_status(self)
            except Exception as exc:  # noqa: BLE001  UI 回调出错不能打断流程
                unreal.log_warning(f"[ArtFlow] 状态回调出错：{exc!r}")

    def _fail(self, message: str) -> None:
        self._stop_poll()
        self._set("failed", message)
        self._report_timings()
        if self in RUNS:
            RUNS.remove(self)

    def _timing(self, step: str, t0: float, ok: bool = True, note: str = "") -> None:
        t1 = time.time()
        self.timings.append({"step": step, "started_at": _iso(t0), "ended_at": _iso(t1),
                             "duration_s": round(t1 - t0, 3), "ok": ok, "note": note})

    @property
    def elapsed_s(self) -> float:
        return (self.t_end or time.time()) - self.t_start

    # ------------------------------------------------------------ 1. 截图（概念图）
    def start(self) -> "GenerationRun":
        RUNS.append(self)
        if self.kind == "concept":
            self._capture_and_upload()
        elif self.kind == "mesh":
            self._submit_mesh()
        elif self.kind == "retexture":
            self._submit_retexture()
        elif self.kind == "vfx":
            self._submit_json("/vfx", "提交特效序列帧任务")
        else:
            self._submit_texture()
        return self

    def _capture_and_upload(self) -> None:
        from .capture import scene_capture

        self._set("capturing", "截取深度 / 法线 / 线稿")
        t0 = time.time()
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        out_dir = os.path.join(unreal.Paths.project_saved_dir(), "ArtFlow", "captures", stamp)
        try:
            cap = scene_capture.capture(out_dir)
        except Exception as exc:  # noqa: BLE001
            self._fail(f"截图失败：{exc}")
            return
        self.capture = cap
        self.params.setdefault("asset", cap.asset_hint)
        self._timing("ue_capture", t0, note=f"{len(cap.actors)} 个 Actor, 相机距离 {cap.camera['distance']}cm")

        import json

        files = {}
        for role, path in cap.files.items():
            with open(path, "rb") as f:
                files[role] = (f"{role}.png", f.read(), "image/png")
        params_json = json.dumps(self.params, ensure_ascii=False)
        self._set("uploading", "上传控制图")
        t1 = time.time()

        def _done(r: dict) -> None:
            self._timing("ue_upload", t1, ok=r["ok"])
            if not r["ok"]:
                self._fail(f"提交失败：{r['error']}")
                return
            self._on_submitted(r["value"])

        client.run_async(lambda: client.post_multipart("/concept", {"params": params_json}, files), _done,
                         name="ArtFlowUploadConcept")

    # ------------------------------------------------------------ 1'. 提交贴图任务
    def _submit_texture(self) -> None:
        self._set("uploading", "提交贴图任务")
        t0 = time.time()

        def _done(r: dict) -> None:
            self._timing("ue_upload", t0, ok=r["ok"])
            if not r["ok"]:
                self._fail(f"提交失败：{r['error']}")
                return
            self._on_submitted(r["value"])

        client.run_async(lambda: client.post_json("/texture", self.params), _done, name="ArtFlowTexture")

    def _submit_json(self, path: str, label: str) -> None:
        self._set("uploading", label)
        t0 = time.time()

        def _done(r: dict) -> None:
            self._timing("ue_upload", t0, ok=r["ok"])
            if not r["ok"]:
                self._fail(f"提交失败：{r['error']}")
                return
            self._on_submitted(r["value"])

        client.run_async(lambda: client.post_json(path, self.params), _done, name="ArtFlowSubmit")

    # ------------------------------------------------------------ 1''. 提交图生 3D 任务
    def _submit_mesh(self) -> None:
        import json

        image_path = self.params.pop("image_path", None)
        files = {}
        if image_path:
            with open(image_path, "rb") as f:
                files["image"] = (os.path.basename(image_path), f.read(), "image/png")
        params_json = json.dumps(self.params, ensure_ascii=False)
        self._set("uploading", "提交图生 3D 任务")
        t0 = time.time()

        def _done(r: dict) -> None:
            self._timing("ue_upload", t0, ok=r["ok"])
            if not r["ok"]:
                self._fail(f"提交失败：{r['error']}")
                return
            self._on_submitted(r["value"])

        client.run_async(lambda: client.post_multipart("/mesh", {"params": params_json}, files), _done,
                         name="ArtFlowMesh")

    # ------------------------------------------------------------ 1'''. 导出选中模型，提交画贴图任务
    def _submit_retexture(self) -> None:
        import json

        from . import retexture

        self._set("capturing", "导出选中的模型")
        t0 = time.time()
        try:
            self.target = retexture.selected_target()
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            path = os.path.join(unreal.Paths.convert_relative_path_to_full(unreal.Paths.project_saved_dir()),
                                "ArtFlow", "captures", stamp, "model.fbx")
            data = retexture.export_fbx(self.target.mesh, path)
        except Exception as exc:  # noqa: BLE001
            self._fail(str(exc))
            return
        self.params.setdefault("asset", self.target.asset_hint)
        self._timing("ue_capture", t0, note=f"{self.target.mesh.rsplit('.', 1)[-1]} FBX {len(data) / 1e6:.1f}MB")
        params_json = json.dumps(self.params, ensure_ascii=False)
        files = {"model": ("model.fbx", data, "application/octet-stream")}
        self._set("uploading", "上传模型")
        t1 = time.time()

        def _done(r: dict) -> None:
            self._timing("ue_upload", t1, ok=r["ok"])
            if not r["ok"]:
                self._fail(f"提交失败：{r['error']}")
                return
            self._on_submitted(r["value"])

        client.run_async(lambda: client.post_multipart("/retexture", {"params": params_json}, files), _done,
                         name="ArtFlowRetexture")

    # ------------------------------------------------------------ 2. 轮询
    def _on_submitted(self, job: dict) -> None:
        self.job, self.job_id = job, job["job_id"]
        self._set(job["status"], "已提交，等待生成服务")
        self._poll_handle = unreal.register_slate_post_tick_callback(self._poll_tick)

    def _stop_poll(self) -> None:
        if self._poll_handle is not None:
            unreal.unregister_slate_post_tick_callback(self._poll_handle)
            self._poll_handle = None

    def _poll_tick(self, delta: float) -> None:
        self._poll_elapsed += delta
        if self._poll_inflight or self._poll_elapsed < POLL_INTERVAL_S:
            return
        self._poll_elapsed = 0.0
        self._poll_inflight = True
        client.run_async(lambda: client.get_json(f"/jobs/{self.job_id}", timeout=5.0), self._on_poll,
                         name="ArtFlowPoll")

    def _on_poll(self, r: dict) -> None:
        self._poll_inflight = False
        if self._poll_handle is None:     # 已停止（取消 / 失败）
            return
        if not r["ok"]:
            # 网络抖动不算失败，下一轮再试；面板上给出提示
            self._set(self.state, f"查询状态失败，稍后重试：{r['error']}")
            return
        job = r["value"]
        self.job = job
        status = job["status"]
        if status not in TERMINAL:
            step = (job.get("timings") or [{}])[-1].get("step", "")
            self._set(status, f"服务端步骤：{step}，已用 {self.elapsed_s:.0f}s")
            return
        self._stop_poll()
        if status == "done":
            if self.auto_import:
                self._fetch()
            else:
                self._finish("生成完成（未自动导入）")
        elif status == "cancelled":
            self._set("cancelled", "已取消")
            self._report_timings()
            RUNS.remove(self)
        else:
            self._fail(job.get("error") or "服务端失败")

    # ------------------------------------------------------------ 3. 取回文件
    def _fetch(self) -> None:
        self._set("fetching", "取回生成结果")
        t0 = time.time()
        job = self.job
        exchange = client.exchange_dir()

        def _work() -> dict:
            local, via = {}, "exchange"
            for o in job.get("outputs") or []:
                p = os.path.join(exchange, *o["path"].split("/"))
                if os.path.isfile(p):
                    local[o["file"]] = p
                else:   # 交换目录不在本机（或配置不同）：走 HTTP 下载
                    via = "http"
                    dest = os.path.join(unreal.Paths.project_saved_dir(), "ArtFlow", "downloads",
                                        job["job_id"], o["file"])
                    local[o["file"]] = client.download(o["url"], dest)
            return {"files": local, "via": via}

        def _done(r: dict) -> None:
            self._timing("ue_fetch", t0, ok=r["ok"], note=r["value"]["via"] if r["ok"] else r["error"])
            if not r["ok"]:
                self._fail(f"取回结果失败：{r['error']}")
                return
            self._import(r["value"]["files"])

        client.run_async(_work, _done, name="ArtFlowFetch")

    # ------------------------------------------------------------ 4. 导入（游戏线程）
    def _import(self, files: dict[str, str]) -> None:
        from .importers import generated
        from .importers import mesh as mesh_importer
        from .importers import vfx as vfx_importer

        self._set("importing", "导入 Content Browser")
        t0 = time.time()
        try:
            if self.job.get("kind") == "mesh":
                self.import_result = mesh_importer.import_mesh_job(self.job, files)
            elif self.job.get("kind") == "retexture":
                from . import retexture

                self.import_result = retexture.import_job(self.job, files, self.target)
            elif self.job.get("kind") == "vfx":
                self.import_result = vfx_importer.import_vfx_job(self.job, files, **self.import_options)
            else:
                self.import_result = generated.import_job(self.job, files)
        except Exception as exc:  # noqa: BLE001
            self._timing("ue_import", t0, ok=False, note=str(exc))
            self._fail(f"导入失败：{exc}")
            return
        res = self.import_result
        counts = (res.get("validation") or {}).get("counts", {})
        self._timing("ue_import", t0, note=f"{len(res['assets'])} 个资产，规范检查 {counts}")
        # 在 Content Browser 里定位到结果
        unreal.EditorAssetLibrary.sync_browser_to_objects(res["assets"])
        msg = f"已导入 {res['folder']}"
        if "applied" in res:
            msg = "材质已贴到选中的模型上，Ctrl+Z 可换回" if res["applied"] else \
                f"{msg}。原来选中的模型不在当前关卡里了，请手动把 MI 拖上去"
        self._finish(msg)

    def _finish(self, message: str) -> None:
        self._report_timings(imported=self.import_result)
        total = self.elapsed_s
        self._set("done", f"{message}（总耗时 {total:.0f}s）")
        if self in RUNS:
            RUNS.remove(self)

    # ------------------------------------------------------------ 5. 回报
    def _report_timings(self, imported: dict | None = None) -> None:
        if not self.job_id:
            return
        job_id, timings = self.job_id, list(self.timings)

        def _work():
            if timings:
                client.post_json(f"/jobs/{job_id}/timings", timings)
            if imported:
                client.post_json(f"/jobs/{job_id}/imported", {
                    "assets": imported["assets"],
                    "note": f"validation={(imported.get('validation') or {}).get('counts')}"})

        def _done(r: dict) -> None:
            if not r["ok"]:
                unreal.log_warning(f"[ArtFlow] 回报耗时失败（不影响结果）：{r['error']}")

        client.run_async(_work, _done, name="ArtFlowReport")

    # ------------------------------------------------------------ 取消
    def cancel(self) -> None:
        if not self.job_id or self.state in TERMINAL:
            return
        self._set(self.state, "正在取消…")

        def _done(r: dict) -> None:
            if not r["ok"]:
                unreal.log_warning(f"[ArtFlow] 取消失败：{r['error']}")

        client.run_async(lambda: client.post_json(f"/jobs/{self.job_id}/cancel", {}), _done,
                         name="ArtFlowCancel")


class TextureCompare:
    """多模型贴图对比：服务端一次建好 N 个任务（同描述、同 seed），这里给每个任务挂一个 GenerationRun。

    on_status(compare, run) 在任何一个子任务状态变化时回调；run 为 None 表示提交阶段。"""

    def __init__(self, params: dict, models: list[str] | None = None, on_status=None) -> None:
        self.params, self.models, self.on_status = params, models, on_status
        self.state, self.message = "init", ""
        self.compare_id = self.url = None
        self.runs: list[GenerationRun] = []

    def start(self) -> "TextureCompare":
        path = "/texture/compare" + (f"?models={','.join(self.models)}" if self.models else "")
        self._set("uploading", "提交对比任务")

        def _done(r: dict) -> None:
            if not r["ok"]:
                self._set("failed", f"提交失败：{r['error']}")
                return
            v = r["value"]
            self.compare_id, self.url = v["compare_id"], v["url"]
            self.runs = [GenerationRun("texture", dict(j["params"]), on_status=self._on_child) for j in v["jobs"]]
            self.state = "running"
            for run, job in zip(self.runs, v["jobs"]):
                RUNS.append(run)
                run._on_submitted(job)

        client.run_async(lambda: client.post_json(path, self.params), _done, name="ArtFlowCompare")
        return self

    def _set(self, state: str, message: str, run: "GenerationRun | None" = None) -> None:
        self.state, self.message = state, message
        if self.on_status:
            self.on_status(self, run)

    def _on_child(self, run: "GenerationRun") -> None:
        ended = [r for r in self.runs if r.state in TERMINAL]
        ok = sum(r.state == "done" for r in ended)
        if len(ended) < len(self.runs):
            self._set("running", f"已完成 {ok}/{len(self.runs)}", run)
        elif ok == len(self.runs):
            self._set("done", f"{ok} 个底模全部完成", run)
        else:
            state = "cancelled" if any(r.state == "cancelled" for r in ended) else "failed"
            self._set(state, f"{ok}/{len(self.runs)} 个底模完成", run)

    def materials(self) -> list[tuple[str, str]]:
        """[(底模 tag, MI 路径)]，给 compare_stage 用。tag 是资产名最后一段。"""
        out = []
        for r in self.runs:
            for path in (r.import_result or {}).get("assets", []):
                if path.rsplit("/", 1)[-1].startswith("MI_"):
                    out.append((path.rsplit("_", 1)[-1], path))
        return out

    def cancel(self) -> None:
        for r in self.runs:
            r.cancel()


# ---------------------------------------------------------------- 便捷入口

def start_concept(prompt: str, asset: str | None = None, style_ref: str | None = None, seed: int | None = None,
                  on_status=None, **extra) -> GenerationRun:
    params = {"prompt": prompt, **extra}
    if asset:
        params["asset"] = asset
    if style_ref:
        params["style_ref"] = style_ref
    if seed is not None:
        params["seed"] = seed
    return GenerationRun("concept", params, on_status).start()


def start_texture(prompt: str, asset: str = "Surface", seed: int | None = None, on_status=None,
                  **extra) -> GenerationRun:
    params = {"prompt": prompt, "asset": asset, **extra}
    if seed is not None:
        params["seed"] = seed
    return GenerationRun("texture", params, on_status).start()


def start_texture_compare(prompt: str, asset: str = "Surface", seed: int | None = None,
                          models: list[str] | None = None, on_status=None, **extra) -> TextureCompare:
    """同一描述、同一 seed，每个底模各出一套贴图 + MI。models 不传 = texture_models.yaml 里的全部。"""
    params = {"prompt": prompt, "asset": asset, **extra}
    if seed is not None:
        params["seed"] = seed
    return TextureCompare(params, models, on_status).start()


def start_retexture(prompt: str = "", source_job: str | None = None, asset: str | None = None,
                    seed: int | None = None, texture_style: str | None = None, on_status=None,
                    **extra) -> GenerationRun:
    """给关卡里选中的模型画四视角贴图，完成后直接贴回它身上。

    source_job 给了概念图任务就默认跟随它的配色；texture_style = none / refs 文件名 / concept。"""
    if not prompt and not source_job:
        raise ValueError("prompt 和 source_job 至少给一个")
    params = {"prompt": prompt, "texture_style": texture_style or ("concept" if source_job else "none"), **extra}
    for k, v in (("source_job", source_job), ("asset", asset), ("seed", seed)):
        if v is not None:
            params[k] = v
    return GenerationRun("retexture", params, on_status).start()


def start_mesh(source_job: str | None = None, image_path: str | None = None, asset: str | None = None,
               on_status=None, **extra) -> GenerationRun:
    """图生 3D。概念图二选一：source_job（P2 概念图任务）或 image_path（本地 PNG / JPG）。

    extra 透传给 orchestrator 的 MeshParams：target_tris / target_height_m / lods / collision / texture_size 等。
    """
    if not source_job and not image_path:
        raise ValueError("需要 source_job 或 image_path")
    params = dict(extra)
    if source_job:
        params["source_job"] = source_job
    if image_path:
        params["image_path"] = image_path
    if asset:
        params["asset"] = asset
    return GenerationRun("mesh", params, on_status).start()


def mesh_source_from_selection() -> dict:
    """从 Content Browser 选中的贴图推断概念图来源：
    优先读 metadata ArtFlow.JobId（P2 生成的概念图）→ source_job；否则用贴图的导入源文件 → image_path。"""
    eal = unreal.EditorAssetLibrary
    for obj in unreal.EditorUtilityLibrary.get_selected_assets():
        if not isinstance(obj, unreal.Texture2D):
            continue
        asset = obj.get_name()
        for prefix in ("T_",):
            asset = asset[len(prefix):] if asset.startswith(prefix) else asset
        for suffix in ("_Concept_D", "_D"):
            asset = asset[:-len(suffix)] if asset.endswith(suffix) else asset
        job = eal.get_metadata_tag(obj, "ArtFlow.JobId")
        if job and job.startswith("concept_"):
            return {"source_job": job, "asset": asset}
        data = obj.get_editor_property("asset_import_data")
        src = data.get_first_filename() if data else ""
        if src and os.path.isfile(src):
            return {"image_path": src, "asset": asset}
        raise RuntimeError(f"{obj.get_name()} 既不是 ArtFlow 生成的概念图，也找不到导入源文件")
    raise RuntimeError("请先在 Content Browser 里选中一张概念图贴图")


def start_mesh_from_selection(on_status=None, **extra) -> GenerationRun:
    src = mesh_source_from_selection()
    return start_mesh(on_status=on_status, **{**src, **extra})


def start_vfx(preset: str = "fire", prompt: str = "", asset: str | None = None, seed: int | None = None,
              on_status=None, spawn_preview: bool = True, preview_location=None, **extra) -> GenerationRun:
    """P4 特效：preset = fire / smoke / magic_ring，prompt 是一句描述（可空）。
    extra 透传给 orchestrator 的 VfxParams：frames / frame_size / denoise / fps / blend 等。
    导入后复制 Niagara 模板、改 User 参数，并在 preview_location（默认视口前方）摆一个预览 Actor。"""
    params = {"preset": preset, "prompt": prompt, **extra}
    if asset:
        params["asset"] = asset
    if seed is not None:
        params["seed"] = seed
    run = GenerationRun("vfx", params, on_status)
    run.import_options = {"spawn_preview": spawn_preview, "location": preview_location}
    return run.start()


def cancel_all() -> None:
    for run in list(RUNS):
        run.cancel()
